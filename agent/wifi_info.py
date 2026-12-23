"""El Wi-Fi que ve esta PC: su propia conexion, las redes vecinas y los canales.

Lee la API nativa de Windows (wlanapi.dll) en vez del texto de `netsh`, que sale
en el idioma del sistema y sin ancho de canal ni ocupacion. Es solo LECTURA: no
conecta, no cambia nada y no pide un barrido salvo que se le diga (scan=True).

Desde Windows 11 24H2 estas lecturas exigen el permiso de UBICACION: sin el,
Windows responde "acceso denegado" y aqui se dice eso, no "no hay redes".

El analisis (canales, seguridad, red gemela) es puro y se prueba sin Wi-Fi.
"""
from __future__ import annotations

import ctypes
import logging
import re
import struct
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from db.repositories import iso

log = logging.getLogger("lanmanager.wifi")

ERROR_ACCESS_DENIED = 5
ERROR_NOT_FOUND = 1168
ERROR_SERVICE_NOT_ACTIVE = 1062
ERROR_NDIS_DOT11_POWER_STATE_INVALID = 0x80342002
ERROR_INVALID_STATE = 5023


# --------------------------------------------------------------------------- #
# Lo que se sabe de una red
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Red:
    ssid: str
    bssid: str
    rssi_dbm: int
    signal_pct: int
    freq_mhz: int
    channel: Optional[int]
    band: Optional[str]                  # '2.4' | '5' | '6'
    width_mhz: int = 20
    center_mhz: Optional[int] = None     # centro del canal completo
    security: str = "desconocida"        # abierta|wep|wpa|wpa2|wpa2/wpa3|wpa3|empresa|desconocida
    stations: Optional[int] = None       # equipos conectados, si el router lo declara
    busy_pct: Optional[int] = None       # ocupacion del canal, si el router la declara

    def como_dict(self) -> dict:
        return asdict(self)


def banda(freq_mhz: int) -> Optional[str]:
    if 2400 <= freq_mhz <= 2500:
        return "2.4"
    if 5150 <= freq_mhz < 5925:
        return "5"
    if 5925 <= freq_mhz <= 7125:
        return "6"
    return None


def canal(freq_mhz: int) -> Optional[int]:
    if freq_mhz == 2484:
        return 14
    if 2412 <= freq_mhz <= 2472:
        return (freq_mhz - 2407) // 5
    if 5150 <= freq_mhz < 5925:
        return (freq_mhz - 5000) // 5
    if freq_mhz == 5935:
        return 2
    if 5925 <= freq_mhz <= 7125:
        return (freq_mhz - 5950) // 5
    return None


def frecuencia(canal_: int, banda_: str) -> int:
    if banda_ == "2.4":
        return 2484 if canal_ == 14 else 2407 + 5 * canal_
    return (5000 if banda_ == "5" else 5950) + 5 * canal_


def senal_en_palabras(pct: Optional[int]) -> Optional[str]:
    if pct is None:
        return None
    return ("excelente" if pct >= 80 else "buena" if pct >= 60 else
            "justa" if pct >= 40 else "mala")


# --------------------------------------------------------------------------- #
# Elementos de la baliza (IE): ancho, seguridad y ocupacion
# --------------------------------------------------------------------------- #
def elementos(datos: bytes) -> list[tuple[int, bytes]]:
    """[(id, contenido)]. Un elemento cortado termina la lectura, sin lanzar."""
    salida, i = [], 0
    while i + 2 <= len(datos):
        ident, largo = datos[i], datos[i + 1]
        contenido = datos[i + 2:i + 2 + largo]
        if len(contenido) < largo:
            break
        salida.append((ident, contenido))
        i += 2 + largo
    return salida


def _suites(datos: bytes, inicio: int) -> tuple[list[bytes], int]:
    if inicio + 2 > len(datos):
        return [], inicio
    n = struct.unpack_from("<H", datos, inicio)[0]
    fin = inicio + 2 + 4 * n
    return [datos[j:j + 4] for j in range(inicio + 2, min(fin, len(datos) - 3), 4)], fin


def seguridad(ies: list[tuple[int, bytes]], privacidad: bool) -> str:
    """Que pide la red para entrar, segun lo que anuncia ella misma."""
    akm: set[int] = set()
    rsn = next((c for i, c in ies if i == 48), None)
    if rsn is not None and len(rsn) >= 8:
        _pares, tras = _suites(rsn, 6)            # version(2) + cifrado de grupo(4)
        for suite in _suites(rsn, tras)[0]:
            if suite[:3] == b"\x00\x0f\xac":
                akm.add(suite[3])
    wpa1 = any(i == 221 and c[:4] == b"\x00\x50\xf2\x01" for i, c in ies)
    if akm:
        personal3 = bool(akm & {8, 9, 24, 25})
        personal2 = bool(akm & {2, 4, 6})
        if akm & {1, 3, 5, 11, 12, 13} and not (personal2 or personal3):
            return "empresa"
        if 18 in akm and not (personal2 or personal3):
            return "abierta cifrada"              # OWE: sin clave, pero cifrada
        if personal3:
            return "wpa2/wpa3" if personal2 else "wpa3"
        if personal2:
            return "wpa/wpa2" if wpa1 else "wpa2"
    if rsn is not None:
        return "wpa2"
    if wpa1:
        return "wpa"
    return "wep" if privacidad else "abierta"


def ancho_y_centro(ies: list[tuple[int, bytes]], freq_mhz: int) -> tuple[int, int]:
    """(ancho en MHz, frecuencia central del bloque). Sin datos, 20 MHz."""
    base = banda(freq_mhz)
    ancho, centro = 20, freq_mhz
    ht = next((c for i, c in ies if i == 61), None)
    if ht is not None and len(ht) >= 2 and ht[1] & 0x04:
        desplazamiento = {1: 10, 3: -10}.get(ht[1] & 0x03)
        if desplazamiento is not None:
            ancho, centro = 40, freq_mhz + desplazamiento
    vht = next((c for i, c in ies if i == 192), None)
    if base == "5" and vht is not None and len(vht) >= 3 and vht[0] >= 1:
        seg0, seg1 = vht[1], vht[2]
        if seg1 and abs(seg1 - seg0) == 8:
            ancho, centro = 160, frecuencia(seg1, "5")
        elif seg0:
            ancho, centro = (160 if vht[0] == 2 else 80), frecuencia(seg0, "5")
    if base == "6":
        for i, c in ies:                          # HE Operation, con el bloque de 6 GHz
            if i != 255 or not c or c[0] != 36 or len(c) < 7:
                continue
            parametros = int.from_bytes(c[1:4], "little")
            if not parametros & (1 << 17):
                continue
            pos = 7 + (3 if parametros & (1 << 14) else 0) + (1 if parametros & (1 << 15) else 0)
            if len(c) >= pos + 5:
                ancho = {0: 20, 1: 40, 2: 80, 3: 160}[c[pos + 1] & 0x03]
                seg0, seg1 = c[pos + 2], c[pos + 3]
                centro = frecuencia(seg1 if ancho == 160 and seg1 else seg0, "6")
    return ancho, centro


def carga(ies: list[tuple[int, bytes]]) -> tuple[Optional[int], Optional[int]]:
    """(equipos conectados, % de ocupacion del canal) que declara el router."""
    bss = next((c for i, c in ies if i == 11), None)
    if bss is None or len(bss) < 3:
        return None, None
    return struct.unpack_from("<H", bss)[0], round(100 * bss[2] / 255)


def red_desde_baliza(*, ssid: bytes, bssid: bytes, rssi: int, calidad: int, freq_khz: int,
                     capacidades: int, ies: bytes) -> Red:
    lista = elementos(ies)
    mhz = round(freq_khz / 1000)
    ancho, centro = ancho_y_centro(lista, mhz)
    equipos, ocupado = carga(lista)
    return Red(
        ssid=ssid.decode("utf-8", "replace").strip("\x00"),
        bssid=":".join(f"{b:02X}" for b in bssid), rssi_dbm=int(rssi),
        signal_pct=max(0, min(100, int(calidad))), freq_mhz=mhz, channel=canal(mhz),
        band=banda(mhz), width_mhz=ancho, center_mhz=centro,
        security=seguridad(lista, bool(capacidades & 0x0010)),
        stations=equipos, busy_pct=ocupado)


# --------------------------------------------------------------------------- #
# Analisis de canales
# --------------------------------------------------------------------------- #
CANALES_24 = (1, 6, 11)                     # los tres que no se pisan entre si
CANALES_5 = (36, 40, 44, 48, 149, 153, 157, 161)     # sin DFS: no obligan a callarse por un radar


def _bloque_5(canal_: int, ancho: int) -> Optional[int]:
    """Centro (canal) del bloque de `ancho` MHz que empieza en `canal_`; None si no empieza ahi."""
    if ancho <= 20:
        return canal_
    saltos = {40: 2, 80: 4}.get(ancho)          # con 160 no hay dos bloques sin DFS que comparar
    base = 36 if canal_ < 100 else 149
    if saltos is None or ((canal_ - base) // 4) % saltos:
        return None
    return canal_ + 2 * (saltos - 1)


def _mismo_aparato(a: Red, b: Red) -> bool:
    """Dos emisoras del MISMO router (red de invitados, malla, nombre oculto).

    Comparten canal y casi toda la MAC, y llegan igual de fuertes. Contarlas
    como "redes de tus vecinos" recomendaba huir del propio router.
    """
    if a.freq_mhz != b.freq_mhz or abs(a.rssi_dbm - b.rssi_dbm) > 10:
        return False
    iguales = sum(x == y for x, y in zip(a.bssid.split(":"), b.bssid.split(":")))
    return iguales >= 4


def _peso(rssi_dbm: int) -> float:
    """Cuanto estorba una red segun lo fuerte que llega: 0 a -90 dBm, 1 a -50."""
    return max(0.0, min(1.0, (rssi_dbm + 90) / 40.0))


def _solape(a_centro: float, a_ancho: float, b_centro: float, b_ancho: float) -> float:
    """Fraccion del canal A que pisa el canal B."""
    izquierda = max(a_centro - a_ancho / 2, b_centro - b_ancho / 2)
    derecha = min(a_centro + a_ancho / 2, b_centro + b_ancho / 2)
    return max(0.0, derecha - izquierda) / a_ancho


def _en_canal(centro: int, ancho: int, vecinas: Iterable[Red]) -> tuple[float, list[Red]]:
    """(estorbo, las redes ajenas que pisan ese canal con fuerza suficiente, de mas fuerte a menos)."""
    total, pisan = 0.0, []
    for red in vecinas:
        parte = _solape(centro, ancho, red.center_mhz or red.freq_mhz, max(20, red.width_mhz))
        estorbo = parte * _peso(red.rssi_dbm)
        total += estorbo
        if estorbo > 0.05:
            pisan.append(red)
    return round(total, 2), sorted(pisan, key=lambda r: -r.rssi_dbm)


def carga_de_canal(centro: int, ancho: int, vecinas: Iterable[Red]) -> tuple[float, int]:
    """(estorbo, cuantas redes ajenas pisan ese canal)."""
    total, pisan = _en_canal(centro, ancho, vecinas)
    return total, len(pisan)


def _nombres(redes: list[Red]) -> list[Optional[str]]:
    """None = esa red oculta su nombre."""
    return [r.ssid or None for r in redes]


def analizar(actual: Optional[dict], redes: list[Red]) -> dict:
    """Que tal esta el canal de tu Wi-Fi y si merece la pena cambiarlo.

    Solo se recomienda un cambio cuando mejora de forma clara: cambiar de canal
    obliga a entrar en el router y por una diferencia minima no compensa.
    """
    vacio = {"current_channel": None, "channels": [], "recommendation": None, "warnings": []}
    if not actual or not actual.get("bssid"):
        return {**vacio, "nearby": len(redes)}
    mia = next((r for r in redes if r.bssid == actual["bssid"]), None)
    ssid = actual.get("ssid") or ""
    # Tus propios nodos (mismo nombre) no son vecinos: no los puedes "evitar".
    ajenas = [r for r in redes if r.bssid != actual["bssid"] and (not ssid or r.ssid != ssid)
              and not (mia and _mismo_aparato(mia, r))]
    avisos = _gemelas(ssid, mia, redes)
    if mia is None or mia.band is None:
        return {**vacio, "nearby": len(ajenas), "warnings": avisos}
    misma = [r for r in ajenas if r.band == mia.band]
    estorbo, pisan = _en_canal(mia.center_mhz or mia.freq_mhz, mia.width_mhz, misma)
    cuantas = len(pisan)
    # (canal que se elige en el router, centro real del bloque que ocuparia)
    if mia.band == "2.4":
        candidatos, ancho = [(c, c) for c in CANALES_24], 20
    else:
        ancho = mia.width_mhz
        candidatos = [(c, b) for c in CANALES_5 if (b := _bloque_5(c, ancho)) is not None] \
            if mia.band == "5" else []
    canales = []
    for c, centro in candidatos:
        e, suyas = _en_canal(frecuencia(centro, mia.band), ancho, misma)
        canales.append({"channel": c, "load": e, "networks": len(suyas), "names": _nombres(suyas),
                        "current": c == mia.channel})
    recomendacion = None
    if canales:
        propio = carga_de_canal(frecuencia(mia.channel, "2.4"), 20, misma)[0] \
            if mia.band == "2.4" else estorbo
        mejor = min(canales, key=lambda c: (c["load"], c["channel"]))
        if mejor["channel"] != mia.channel and propio - mejor["load"] >= 0.5 \
                and mejor["load"] <= propio * 0.6:
            recomendacion = {
                "channel": mejor["channel"], "from_channel": mia.channel,
                "text": (f"Tu Wi‑Fi usa el canal {mia.channel}, donde también emiten "
                         f"{cuantas} {'red' if cuantas == 1 else 'redes'} de tus vecinos. "
                         f"En el canal {mejor['channel']} hay {mejor['networks']}. Cámbialo en la "
                         "configuración inalámbrica del router.")}
    return {"current_channel": {"channel": mia.channel, "band": mia.band, "width_mhz": mia.width_mhz,
                                "load": estorbo, "networks": cuantas, "names": _nombres(pisan), "busy_pct": mia.busy_pct,
                                "stations": mia.stations},
            "channels": canales, "recommendation": recomendacion, "warnings": avisos,
            "nearby": len(ajenas)}


_CLAVE_FUERTE = re.compile(r"wpa2|wpa3|empresa")


def _gemelas(ssid: str, mia: Optional[Red], redes: list[Red]) -> list[dict]:
    """Otra red con TU nombre y sin contraseña, y una seguridad propia floja. `seen_at` lo pone leer()."""
    avisos = []
    if mia is not None and ssid:
        falsas = [r for r in redes if r.ssid == ssid and r.bssid != mia.bssid
                  and r.security in ("abierta", "wep")]
        # Una por emisora: decir «es mía» de la primera callaba también a la que pusiera otro después.
        for falsa in falsas if _CLAVE_FUERTE.search(mia.security) else ():
            avisos.append({
                "key": "red_gemela", "severity": "alta", "bssid": falsa.bssid, "seen_at": None,
                "title": f"Hay otra red llamada «{ssid}» y sin contraseña",
                "text": "Tu red pide contraseña y esta no: puede que la hayan puesto para que te conectes por error."
                        + (f" Su antena se anuncia como {falsa.bssid}." if len(falsas) > 1 else ""),
                "action": f"Si no es tuya, no entres. En los equipos que la hayan usado, borra «{ssid}» de las redes "
                          "guardadas. También se borrará la tuya: ten a mano la contraseña de tu Wi‑Fi."})
    if mia is not None and mia.security in ("abierta", "wep", "wpa"):
        como = {"abierta": "no pide contraseña", "wep": "usa WEP, que se rompe en minutos",
                "wpa": "usa WPA, una protección retirada"}[mia.security]
        avisos.append({
            "key": "wifi_debil", "severity": "alta", "bssid": mia.bssid, "seen_at": None,
            "title": f"La red «{ssid}» {como}",
            "text": "Cualquiera cerca puede entrar o leer lo que pasa por ella.",
            "action": "Pon WPA2 o WPA3 con una contraseña larga en la configuración inalámbrica del router."})
    return avisos


# --------------------------------------------------------------------------- #
# Lectura de Windows (wlanapi.dll)
# --------------------------------------------------------------------------- #
class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                ("d4", ctypes.c_ubyte * 8)]


class _SSID(ctypes.Structure):
    _fields_ = [("largo", ctypes.c_ulong), ("ssid", ctypes.c_ubyte * 32)]

    def bytes_(self) -> bytes:
        return bytes(self.ssid[:min(32, self.largo)])


class _INTERFAZ(ctypes.Structure):
    _fields_ = [("guid", _GUID), ("descripcion", ctypes.c_wchar * 256), ("estado", ctypes.c_int)]


class _ASOCIACION(ctypes.Structure):
    _fields_ = [("ssid", _SSID), ("tipo", ctypes.c_int), ("bssid", ctypes.c_ubyte * 6),
                ("phy", ctypes.c_int), ("phy_indice", ctypes.c_ulong), ("calidad", ctypes.c_ulong),
                ("rx_kbps", ctypes.c_ulong), ("tx_kbps", ctypes.c_ulong)]


class _CONEXION(ctypes.Structure):
    _fields_ = [("estado", ctypes.c_int), ("modo", ctypes.c_int), ("perfil", ctypes.c_wchar * 256),
                ("asociacion", _ASOCIACION), ("segura", ctypes.c_int), ("onex", ctypes.c_int),
                ("auth", ctypes.c_int), ("cifrado", ctypes.c_int)]


class _BSS(ctypes.Structure):
    _fields_ = [("ssid", _SSID), ("phy_id", ctypes.c_ulong), ("bssid", ctypes.c_ubyte * 6),
                ("tipo", ctypes.c_int), ("phy", ctypes.c_int), ("rssi", ctypes.c_long),
                ("calidad", ctypes.c_ulong), ("en_dominio", ctypes.c_ubyte),
                ("periodo", ctypes.c_ushort), ("marca", ctypes.c_ulonglong),
                ("marca_pc", ctypes.c_ulonglong), ("capacidades", ctypes.c_ushort),
                ("freq_khz", ctypes.c_ulong), ("n_tasas", ctypes.c_ulong),
                ("tasas", ctypes.c_ushort * 126), ("ie_pos", ctypes.c_ulong),
                ("ie_largo", ctypes.c_ulong)]


_OP_CONEXION, _OP_CANAL, _OP_RSSI = 7, 8, 0x10000102
_CONECTADA = 1
_PHY = {4: "802.11a", 5: "802.11b", 6: "802.11g", 7: "Wi‑Fi 4", 8: "Wi‑Fi 5", 10: "Wi‑Fi 6",
        11: "Wi‑Fi 7"}


class WifiError(Exception):
    """No se pudo leer el Wi-Fi. `code` dice por que, para explicarlo."""

    def __init__(self, code: str, detalle: str = ""):
        super().__init__(detalle or code)
        self.code = code


def _comprobar(codigo: int, donde: str) -> None:
    if codigo == 0:
        return
    if codigo == ERROR_ACCESS_DENIED:
        raise WifiError("sin_permiso", f"{donde}: acceso denegado")
    if codigo == ERROR_SERVICE_NOT_ACTIVE:
        raise WifiError("sin_servicio", f"{donde}: servicio WLAN parado")
    if codigo & 0xFFFFFFFF == ERROR_NDIS_DOT11_POWER_STATE_INVALID:
        raise WifiError("apagado", f"{donde}: Wi-Fi apagado")
    raise WifiError("error", f"{donde}: codigo {codigo}")


class _Wlan:
    """Una sesion con wlanapi.dll. Solo Windows."""

    def __enter__(self) -> "_Wlan":
        if sys.platform != "win32":
            raise WifiError("no_windows")
        try:
            self.dll = ctypes.WinDLL("wlanapi.dll")
        except OSError as exc:              # Windows Server sin la funcion Wi-Fi
            raise WifiError("sin_servicio", str(exc)) from exc
        self.dll.WlanFreeMemory.argtypes = [ctypes.c_void_p]
        self.dll.WlanFreeMemory.restype = None
        self.mango = ctypes.c_void_p()
        version = ctypes.c_ulong()
        _comprobar(self.dll.WlanOpenHandle(2, None, ctypes.byref(version),
                                           ctypes.byref(self.mango)), "WlanOpenHandle")
        return self

    def __exit__(self, *_exc) -> None:
        self.dll.WlanCloseHandle(self.mango, None)

    def interfaces(self) -> list[_INTERFAZ]:
        puntero = ctypes.c_void_p()
        _comprobar(self.dll.WlanEnumInterfaces(self.mango, None, ctypes.byref(puntero)),
                   "WlanEnumInterfaces")
        try:
            cuantas = ctypes.c_ulong.from_address(puntero.value).value
            tabla = (_INTERFAZ * cuantas).from_address(puntero.value + 8)
            return [_INTERFAZ.from_buffer_copy(i) for i in tabla]
        finally:
            self.dll.WlanFreeMemory(puntero)

    def consultar(self, guid: _GUID, opcode: int, tipo):
        largo, puntero, clase = ctypes.c_ulong(), ctypes.c_void_p(), ctypes.c_int()
        _comprobar(self.dll.WlanQueryInterface(
            self.mango, ctypes.byref(guid), opcode, None, ctypes.byref(largo),
            ctypes.byref(puntero), ctypes.byref(clase)), f"WlanQueryInterface({opcode})")
        try:
            return tipo.from_buffer_copy(ctypes.string_at(puntero.value, ctypes.sizeof(tipo)))
        finally:
            self.dll.WlanFreeMemory(puntero)

    def barrer(self, guid: _GUID) -> None:
        _comprobar(self.dll.WlanScan(self.mango, ctypes.byref(guid), None, None, None), "WlanScan")

    def redes(self, guid: _GUID) -> list[Red]:
        puntero = ctypes.c_void_p()
        _comprobar(self.dll.WlanGetNetworkBssList(
            self.mango, ctypes.byref(guid), None, 3, False, None, ctypes.byref(puntero)),
            "WlanGetNetworkBssList")
        try:
            cuantas = ctypes.c_ulong.from_address(puntero.value + 4).value
            salida = []
            for n in range(cuantas):
                inicio = puntero.value + 8 + n * ctypes.sizeof(_BSS)
                b = _BSS.from_address(inicio)
                salida.append(red_desde_baliza(
                    ssid=b.ssid.bytes_(), bssid=bytes(b.bssid), rssi=b.rssi, calidad=b.calidad,
                    freq_khz=b.freq_khz, capacidades=b.capacidades,
                    ies=ctypes.string_at(inicio + b.ie_pos, b.ie_largo) if b.ie_largo else b""))
            return salida
        finally:
            self.dll.WlanFreeMemory(puntero)


def _guid_texto(g: _GUID) -> str:
    return str(uuid.UUID(fields=(g.d1, g.d2, g.d3, g.d4[0], g.d4[1],
                                 int.from_bytes(bytes(g.d4[2:]), "big"))))


def _conexion(wlan: _Wlan, interfaz: _INTERFAZ) -> dict:
    c = wlan.consultar(interfaz.guid, _OP_CONEXION, _CONEXION)
    a = c.asociacion
    try:
        rssi: Optional[int] = wlan.consultar(interfaz.guid, _OP_RSSI, ctypes.c_long).value
    except WifiError:
        rssi = None
    try:
        num: Optional[int] = wlan.consultar(interfaz.guid, _OP_CANAL, ctypes.c_ulong).value
    except WifiError:
        num = None
    pct = int(a.calidad)
    return {"ssid": a.ssid.bytes_().decode("utf-8", "replace"),
            "bssid": ":".join(f"{b:02X}" for b in a.bssid), "signal_pct": pct,
            "signal_text": senal_en_palabras(pct), "rssi_dbm": rssi, "channel": num,
            "rx_mbps": round(a.rx_kbps / 1000, 1), "tx_mbps": round(a.tx_kbps / 1000, 1),
            "standard": _PHY.get(a.phy), "secured": bool(c.segura)}


# Por que no se puede leer y que hacer, en palabras.
MOTIVOS = {
    "sin_permiso": (
        "Windows no deja leer el Wi‑Fi",
        "Desde Windows 11 24H2, ver la señal y las redes cercanas exige el permiso de ubicación. No se usa "
        "para nada más.",
        "Abre Configuración → Privacidad y seguridad → Ubicación y activa «Servicios de ubicación» y "
        "«Permitir que las aplicaciones de escritorio accedan a la ubicación»."),
    "sin_adaptador": ("Esta PC no tiene Wi‑Fi",
                      "Aquí no se puede medir la señal. Todo lo demás funciona igual. Para medirla, abre la aplicación "
                      "en un portátil.", ""),
    "desconectado": ("El Wi‑Fi de esta PC no está conectado",
                     "Puede que vaya por cable o que no tenga ninguna conexión.",
                     "Conéctate a tu Wi‑Fi para medir su señal."),
    "apagado": ("El Wi‑Fi de esta PC está apagado", "", "Enciéndelo desde la barra de tareas."),
    "sin_servicio": ("El servicio Wi‑Fi de Windows no está en marcha", "",
                     "Inicia el servicio «Configuración automática de WLAN»."),
    "no_windows": ("Solo disponible en Windows", "", ""),
    "error": ("No se pudo leer el Wi‑Fi", "", "Vuelve a intentarlo."),
}


def _fallo(code: str) -> dict:
    titulo, porque, hacer = MOTIVOS.get(code, MOTIVOS["error"])
    return {"available": False, "reason": code, "title": titulo, "explanation": porque,
            "action": hacer, "connection": None}


def _elegir(interfaces: list[_INTERFAZ]) -> Optional[_INTERFAZ]:
    if not interfaces:
        return None
    return next((i for i in interfaces if i.estado == _CONECTADA), interfaces[0])


_lectura = threading.Lock()


def senal() -> dict:
    """Solo la conexion propia: rapida (milisegundos), para el medidor en vivo."""
    try:
        with _lectura, _Wlan() as wlan:
            interfaz = _elegir(wlan.interfaces())
            if interfaz is None:
                return _fallo("sin_adaptador")
            if interfaz.estado != _CONECTADA:
                return _fallo("desconectado")
            return {"available": True, "reason": None, "connection": _conexion(wlan, interfaz)}
    except WifiError as exc:
        return _fallo(exc.code)
    except Exception:
        log.exception("Fallo la lectura de la senal Wi-Fi")
        return _fallo("error")


# Cuando se buscaron las redes: (reloj, hora). Solo se sabe si lo pidio la app: Windows
# tambien busca por su cuenta y no dice cuando.
TARDA_EN_BUSCAR = 4.0             # lo que Windows da de plazo a la tarjeta
BUSQUEDA_VALE = 15 * 60.0         # pasado esto, lo que ensena Windows ya es de otra busqueda
RECIEN_BUSCADO = 60.0             # leida despues, la lista ya puede traer redes que no encontro esa busqueda
_busqueda: dict[str, Any] = {"en_marcha": None, "hecha": None, "vistas": None}
_reloj = time.monotonic


def _hora() -> str:
    return iso(datetime.now(timezone.utc))


def _cuando_se_busco(ahora: float) -> dict:
    """{searched_at, searching}. searched_at None = no se sabe; nunca la hora de la lectura."""
    marcha = _busqueda["en_marcha"]
    if marcha and ahora - marcha[0] >= TARDA_EN_BUSCAR:
        _busqueda.update(hecha=marcha, en_marcha=None)
    hecha = _busqueda["hecha"]
    return {"searched_at": hecha[1] if hecha and ahora - hecha[0] <= BUSQUEDA_VALE else None,
            "searching": _busqueda["en_marcha"] is not None}


def _las_encontro(redes: list, ahora: float) -> set[str]:
    """Las redes que encontro la ultima busqueda: Windows suma despues otras por su cuenta, y esas no son de esa hora."""
    hecha = _busqueda["hecha"]
    if hecha is None:
        return set()
    de, vistas = _busqueda.get("vistas") or (None, set())
    if de != hecha:                       # la primera lectura despues de buscar
        vistas = {r.bssid for r in redes} if ahora - hecha[0] <= TARDA_EN_BUSCAR + RECIEN_BUSCADO else set()
        _busqueda["vistas"] = (hecha, vistas)
    return vistas


def _sin_leer(code: str) -> dict:
    return {**_fallo(code), "networks": [], "analysis": analizar(None, []), "searched_at": None, "searching": False}


def leer(*, scan: bool = False) -> dict:
    """Conexion propia, redes vecinas y analisis de canales.

    `scan=True` pide a Windows un barrido nuevo (termina solo, en unos 4 s; la
    lista sale en la lectura siguiente). Sin el se usa lo que Windows ya vio.
    """
    try:
        with _lectura, _Wlan() as wlan:
            interfaz = _elegir(wlan.interfaces())
            if interfaz is None:
                return _sin_leer("sin_adaptador")
            if scan:
                wlan.barrer(interfaz.guid)
                _cuando_se_busco(_reloj())             # la anterior, si ya termino, cuenta
                # Pedida otra a medias, la que corre sigue siendo la primera.
                _busqueda["en_marcha"] = _busqueda["en_marcha"] or (_reloj(), _hora())
            conexion = _conexion(wlan, interfaz) if interfaz.estado == _CONECTADA else None
            buscado = _cuando_se_busco(_reloj())       # antes de leer la lista: que no presuma de lo que no trae
            redes = wlan.redes(interfaz.guid)
            suyas = _las_encontro(redes, _reloj())
    except WifiError as exc:
        return _sin_leer(exc.code)
    except Exception:
        log.exception("Fallo la lectura del Wi-Fi")
        return _sin_leer("error")
    redes.sort(key=lambda r: -r.rssi_dbm)
    base = {"available": True, "reason": None, "adapter": interfaz.descripcion,
            "connection": conexion, "networks": [r.como_dict() for r in redes],
            "analysis": analizar(conexion, redes), **buscado}
    for aviso in base["analysis"]["warnings"]:
        aviso["seen_at"] = buscado["searched_at"] if aviso.get("bssid") in suyas else None
    if conexion is None:
        base.update({k: v for k, v in _fallo("desconectado").items()
                     if k in ("reason", "title", "explanation", "action")})
    return base


def nombre_de_red() -> Optional[str]:
    """SSID al que esta conectada esta PC; None por cable o si no se sabe."""
    lectura = senal()
    return (lectura["connection"] or {}).get("ssid") or None if lectura.get("connection") else None


def senal_pct() -> Optional[int]:
    """Porcentaje de senal para la vigilancia de internet. None si no se sabe."""
    lectura = senal()
    return lectura["connection"]["signal_pct"] if lectura.get("connection") else None
