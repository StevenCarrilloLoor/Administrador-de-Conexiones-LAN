"""Lectura y analisis del Wi-Fi (agent/wifi_info.py), sin tarjeta inalambrica.

Las balizas se construyen a mano con los bytes que manda un router.
"""
from __future__ import annotations

import ctypes
import struct

import pytest

import agent.wifi_info as w


def ie(ident: int, contenido: bytes) -> bytes:
    return bytes([ident, len(contenido)]) + contenido


def rsn(*akm: int) -> bytes:
    suite = b"\x00\x0f\xac"
    return ie(48, b"\x01\x00" + suite + b"\x04" + b"\x01\x00" + suite + b"\x04"
              + struct.pack("<H", len(akm)) + b"".join(suite + bytes([a]) for a in akm) + b"\x00\x00")


WPA1 = ie(221, b"\x00\x50\xf2\x01" + b"\x01\x00")


def red(canal=6, banda="2.4", rssi=-50, ssid="Vecino", bssid="AA:AA:AA:AA:AA:01", ancho=20,
        centro=None, security="wpa2", **kw) -> w.Red:
    mhz = w.frecuencia(canal, banda)
    return w.Red(ssid=ssid, bssid=bssid, rssi_dbm=rssi, signal_pct=min(100, 2 * (rssi + 100)),
                 freq_mhz=mhz, channel=canal, band=banda, width_mhz=ancho,
                 center_mhz=centro or mhz, security=security, **kw)


# --------------------------------------------------------------------------- #
# Frecuencias y balizas
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("mhz, banda, canal", [
    (2412, "2.4", 1), (2437, "2.4", 6), (2462, "2.4", 11), (2484, "2.4", 14),
    (5180, "5", 36), (5580, "5", 116), (5825, "5", 165), (5955, "6", 1), (6115, "6", 33),
])
def test_canal_y_banda_van_y_vuelven(mhz, banda, canal):
    assert (w.banda(mhz), w.canal(mhz)) == (banda, canal)
    assert w.frecuencia(canal, banda) == mhz


def test_frecuencia_rara_no_inventa_canal():
    assert w.banda(3600) is None and w.canal(3600) is None


@pytest.mark.parametrize("ies, privada, esperado", [
    (b"", False, "abierta"), (b"", True, "wep"), (WPA1, True, "wpa"),
    (rsn(2), True, "wpa2"), (WPA1 + rsn(2), True, "wpa/wpa2"), (rsn(2, 8), True, "wpa2/wpa3"),
    (rsn(8), True, "wpa3"), (rsn(1), True, "empresa"), (rsn(18), False, "abierta cifrada"),
])
def test_seguridad_que_anuncia_la_red(ies, privada, esperado):
    assert w.seguridad(w.elementos(ies), privada) == esperado


def test_un_elemento_cortado_no_rompe_la_lectura():
    assert w.elementos(ie(0, b"casa") + b"\x30\x20\x01") == [(0, b"casa")]
    assert w.seguridad(w.elementos(b"\x30\x02\x01\x00"), True) == "wpa2"      # RSN a medias
    assert w.elementos(b"\x07") == []


def test_ancho_y_centro_de_40_80_y_160():
    ht_arriba = ie(61, bytes([1, 0x05]) + b"\x00" * 20)
    ht_abajo = ie(61, bytes([6, 0x07]) + b"\x00" * 20)
    assert w.ancho_y_centro(w.elementos(ht_arriba), 2412) == (40, 2422)
    assert w.ancho_y_centro(w.elementos(ht_abajo), 2437) == (40, 2427)
    assert w.ancho_y_centro(w.elementos(ie(192, b"\x01\x7a\x00\x00\x00")), 5580) == (80, 5610)
    assert w.ancho_y_centro(w.elementos(ie(192, b"\x01\x2a\x32\x00\x00")), 5180) == (160, 5250)
    assert w.ancho_y_centro([], 2437) == (20, 2437)


def test_ocupacion_que_declara_el_router():
    assert w.carga(w.elementos(ie(11, struct.pack("<HBH", 7, 128, 0)))) == (7, 50)
    assert w.carga([]) == (None, None)            # no lo dice: no se inventa


def test_la_estructura_mide_lo_que_pide_windows():
    # Un relleno distinto leeria basura de la memoria sin dar error.
    assert ctypes.sizeof(w._BSS) == 360 and ctypes.sizeof(w._INTERFAZ) == 532
    assert ctypes.sizeof(w._CONEXION) == 604


# --------------------------------------------------------------------------- #
# Recomendacion de canal
# --------------------------------------------------------------------------- #
MIA = red(6, rssi=-45, ssid="Casa", bssid="10:00:00:00:00:01")
YO = {"ssid": "Casa", "bssid": MIA.bssid}


def test_recomienda_el_canal_libre_cuando_el_tuyo_esta_lleno():
    vecinas = [red(6, rssi=-55, bssid=f"AA:BB:CC:DD:{n:02X}:01") for n in range(4)] + \
              [red(1, rssi=-60, bssid="AA:BB:CC:EE:00:01")]
    a = w.analizar(YO, [MIA, *vecinas])
    assert a["recommendation"]["channel"] == 11 and "canal 6" in a["recommendation"]["text"]
    assert a["current_channel"]["networks"] == 4 and a["nearby"] == 5


def test_no_recomienda_cambiar_por_una_diferencia_minima():
    vecinas = [red(6, rssi=-82, bssid="AA:BB:CC:DD:00:01"), red(1, rssi=-84, bssid="AA:BB:CC:DD:00:02")]
    assert w.analizar(YO, [MIA, *vecinas])["recommendation"] is None


def test_las_emisoras_del_propio_router_no_son_vecinos():
    # Medido en un router real: la red de invitados emite en el mismo canal, con
    # casi la misma MAC, y se recomendaba cambiar de canal para "huir" de ella.
    invitados = red(6, rssi=-47, ssid="Casa-Invitados", bssid="10:00:00:00:00:02")
    oculta = red(6, rssi=-46, ssid="", bssid="16:00:00:00:00:01")
    malla = red(6, rssi=-60, ssid="Casa", bssid="99:88:77:66:55:44")
    a = w.analizar(YO, [MIA, invitados, oculta, malla])
    assert a["nearby"] == 0 and a["recommendation"] is None


def test_en_5_ghz_compara_bloques_del_mismo_ancho():
    mia = red(116, "5", -40, "Casa", "10:00:00:00:00:01", ancho=80, centro=5610)
    vecina = red(116, "5", -50, "Otra", "AA:BB:CC:DD:EE:01", ancho=80, centro=5610)
    baja = red(44, "5", -50, "Otra2", "AA:BB:CC:DD:EF:01")
    a = w.analizar({"ssid": "Casa", "bssid": mia.bssid}, [mia, vecina, baja])
    assert [c["channel"] for c in a["channels"]] == [36, 149]      # bloques de 80, no canales sueltos
    # La del 44 pisa el bloque 36-48: el libre de verdad es el 149.
    assert a["recommendation"]["channel"] == 149


def test_sin_conexion_no_opina():
    a = w.analizar(None, [red()])
    assert a["recommendation"] is None and a["current_channel"] is None and a["nearby"] == 1


# --------------------------------------------------------------------------- #
# Avisos de seguridad
# --------------------------------------------------------------------------- #
def test_avisa_de_otra_red_con_tu_nombre_y_sin_clave():
    falsa = red(1, ssid="Casa", bssid="DE:AD:00:00:00:01", security="abierta")
    aviso, = w.analizar(YO, [MIA, falsa])["warnings"]
    assert aviso["key"] == "red_gemela" and "«Casa»" in aviso["title"]
    # Un repetidor tuyo con la misma seguridad no es una red gemela.
    assert w.analizar(YO, [MIA, red(1, ssid="Casa", bssid="DE:AD:00:00:00:02")])["warnings"] == []


def test_cada_red_gemela_es_un_aviso_aparte():
    """Con un solo aviso, decir «es mía» de la primera callaba también a la que pusiera otro."""
    dos = [red(1, ssid="Casa", bssid=f"DE:AD:00:00:00:0{i}", security=s) for i, s in ((1, "abierta"), (2, "wep"))]
    a, b = w.analizar(YO, [MIA, *dos])["warnings"]
    assert (a["bssid"], b["bssid"]) == ("DE:AD:00:00:00:01", "DE:AD:00:00:00:02")
    assert a["bssid"] in a["text"] and b["bssid"] in b["text"], "con dos iguales, hay que poder distinguirlas"
    assert "se anuncia como" not in w.analizar(YO, [MIA, dos[0]])["warnings"][0]["text"]


@pytest.mark.parametrize("tipo, avisa", [("abierta", True), ("wep", True), ("wpa", True),
                                         ("wpa/wpa2", False), ("wpa2", False), ("wpa3", False)])
def test_avisa_si_tu_propia_red_es_debil(tipo, avisa):
    mia = red(6, rssi=-45, ssid="Casa", bssid=MIA.bssid, security=tipo)
    claves = [a["key"] for a in w.analizar(YO, [mia])["warnings"]]
    assert claves == (["wifi_debil"] if avisa else [])


# --------------------------------------------------------------------------- #
# Cuando no se puede leer
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("codigo, motivo", [
    (w.ERROR_ACCESS_DENIED, "sin_permiso"), (w.ERROR_SERVICE_NOT_ACTIVE, "sin_servicio"),
    (w.ERROR_NDIS_DOT11_POWER_STATE_INVALID, "apagado"), (87, "error"),
])
def test_cada_fallo_de_windows_se_explica(monkeypatch, codigo, motivo):
    class Falso:
        def __enter__(self):
            w._comprobar(codigo, "prueba")

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(w, "_Wlan", Falso)
    r = w.leer()
    assert r["available"] is False and r["reason"] == motivo and r["title"] and r["networks"] == []
    assert w.senal_pct() is None


def test_sin_permiso_de_ubicacion_no_dice_que_no_hay_redes(monkeypatch):
    monkeypatch.setattr(w, "_Wlan", lambda: (_ for _ in ()).throw(w.WifiError("sin_permiso")))
    r = w.leer()
    assert "Ubicación" in r["action"] and "no hay" not in r["title"].lower()


def test_senal_en_palabras():
    assert [w.senal_en_palabras(p) for p in (95, 70, 45, 10, None)] == \
        ["excelente", "buena", "justa", "mala", None]
