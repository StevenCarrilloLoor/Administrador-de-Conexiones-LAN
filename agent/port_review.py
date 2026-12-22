"""Revision de puertos: que tiene abierto cada equipo de la casa, si es un riesgo y como se cierra.

Solo abre y cierra la conexion, y lee el saludo que el propio equipo manda sin que se
le pida nada. No envia datos, no prueba contrasenas y no busca fallos: dice que puerta
esta abierta, no que se pueda forzar.

Tres respuestas que no son lo mismo:
  abierto  acepto la conexion;
  cerrado  la rechazo: el equipo esta ahi y ese puerto no;
  mudo     no contesto. Con el equipo respondiendo a otras cosas, es que algo lo tapa;
           con el equipo callado del todo, no se sabe nada y se conserva lo anterior.
"""
from __future__ import annotations

import ctypes
import errno
import ipaddress
import logging
import re
import select
import socket
import struct
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from db.repositories import iso, parse_iso

log = logging.getLogger("lanmanager.ports")

ABIERTO, CERRADO, MUDO = "abierto", "cerrado", "mudo"

# --------------------------------------------------------------------------- #
# Que significa cada puerto
# --------------------------------------------------------------------------- #
_CAMARA = r"c[aá]mara|nvr|dvr|grabador|videoport|cctv"
_IMPRESORA = r"impresora|multifunci|printer"
_PC = r"\bpc\b|computador|port[aá]til|laptop|windows|\bmac\b"
_SERVIDOR = r"\bnas\b|servidor|server"
_ROUTER = r"router|gateway|punto de acceso|repetidor|switch"

_BASE = ("Una base de datos abierta a toda la red: quien entre puede leerla o borrarla. Haz que escuche solo en su "
         "propio equipo (127.0.0.1) o ciérrala en su cortafuegos, y ponle contraseña.")
_COMPARTIR = ("Quien esté en tu red puede intentar abrir sus carpetas. Comprueba que ninguna se comparta sin contraseña "
              "y, si no compartes nada, apaga «Compartir archivos e impresoras».")

# Los seis de siempre: la identificacion los mira cada 15 minutos (identity_service.COMMON_PORTS).
PUERTOS = {
    23: ("alta", "Telnet: control remoto sin cifrar",
         "Quien esté en tu red puede leer la contraseña al usarlo, y es la puerta que buscan los virus de cámaras y "
         "routers. Desactívalo en la configuración del equipo."),
    5555: ("alta", "Depuración de Android (ADB) abierta",
           "Permite instalar aplicaciones y controlar el equipo desde la red, muchas veces sin contraseña. Apaga "
           "«Depuración por red» en las opciones de desarrollador."),
    21: ("media", "FTP: archivos sin cifrar",
         "Los archivos y la contraseña viajan a la vista. Usa SFTP o apágalo si no lo utilizas."),
    5900: ("media", "VNC: pantalla compartida",
           "Deja ver y manejar la pantalla. Ponle una contraseña larga o apágalo cuando no lo uses."),
    3389: ("media", "Escritorio remoto de Windows",
           "Normal si lo usas; si no, apágalo en Configuración → Sistema → Escritorio remoto."),
    1883: ("baja", "MQTT sin cifrar (domótica)",
           "Los sensores y órdenes de la casa viajan a la vista dentro de tu red. Pon usuario y contraseña al servidor."),
}
# puerto -> (gravedad, que es, por que importa y que hacer, en que tipo de equipo es normal)
RIESGOS: dict[int, tuple[str, str, str, Optional[str]]] = {
    **{p: (*datos, None) for p, datos in PUERTOS.items()},
    2323: ("alta", "Telnet en un puerto alternativo",
           "Control remoto sin cifrar, y la puerta que buscan los virus de cámaras y routers. Desactívalo en la "
           "configuración del equipo.", None),
    9530: ("alta", "Puerta de servicio de algunos grabadores",
           "En grabadores con chip HiSilicon permite encender el control remoto sin permiso. Actualiza su programa "
           "interno; si el fabricante ya no lo mantiene, cámbialo o quítalo de la red.", None),
    512: ("alta", "Órdenes remotas sin cifrar (rexec)", "Es un servicio antiguo e inseguro. Desactívalo.", None),
    513: ("alta", "Acceso remoto sin cifrar (rlogin)", "Es un servicio antiguo e inseguro. Desactívalo.", None),
    514: ("alta", "Órdenes remotas sin cifrar (rsh)", "Es un servicio antiguo e inseguro. Desactívalo.", None),
    2375: ("alta", "Docker sin contraseña",
           "Quien llegue a este puerto controla el equipo entero. Quita la opción de escuchar por TCP en Docker o "
           "limítala a 127.0.0.1.", None),
    6379: ("alta", "Base de datos Redis", _BASE, None),
    9200: ("alta", "Base de datos Elasticsearch", _BASE, None),
    11211: ("alta", "Memoria compartida (Memcached)", _BASE, None),
    27017: ("alta", "Base de datos MongoDB", _BASE, None),
    1433: ("media", "Base de datos SQL Server", _BASE, None),
    1521: ("media", "Base de datos Oracle", _BASE, None),
    3306: ("media", "Base de datos MySQL", _BASE, None),
    5432: ("media", "Base de datos PostgreSQL", _BASE, None),
    1080: ("media", "Proxy SOCKS",
           "Otros pueden navegar usando este equipo. Si no lo pusiste tú, busca qué programa lo abrió y quítalo.", None),
    3128: ("media", "Proxy web",
           "Otros pueden navegar usando este equipo. Si no lo pusiste tú, busca qué programa lo abrió y quítalo.", None),
    1723: ("media", "VPN antigua (PPTP)", "Su cifrado está roto desde hace años. Cámbiala por WireGuard u OpenVPN.", None),
    873: ("media", "Copia de archivos (rsync)",
          "Puede dejar leer carpetas sin contraseña. Ponle usuario y clave, o apágalo.", None),
    2049: ("media", "Carpetas compartidas (NFS)",
           "Suele fiarse de cualquiera de la red. Limita qué equipos pueden entrar, o apágalo.", None),
    5901: ("media", "VNC: pantalla compartida",
           "Deja ver y manejar la pantalla. Ponle una contraseña larga o apágalo cuando no lo uses.", None),
    5985: ("media", "Administración remota de Windows",
           "Permite dar órdenes a esa PC. Si no lo usas, en PowerShell como administrador: Disable-PSRemoting -Force.", None),
    5986: ("media", "Administración remota de Windows",
           "Permite dar órdenes a esa PC. Si no lo usas, en PowerShell como administrador: Disable-PSRemoting -Force.", None),
    10000: ("media", "Panel de administración (Webmin)",
            "Controla el servidor entero. Ponlo al día y limita desde dónde se entra.", None),
    34567: ("media", "Control del grabador de cámaras",
            "Muchos salen de fábrica sin contraseña. Ponle una larga y actualiza su programa interno.", None),
    37777: ("media", "Control de cámaras Dahua",
            "Las versiones antiguas tienen fallos conocidos. Actualiza su programa interno y usa una contraseña larga.", None),
    135: ("baja", "Servicios internos de Windows (RPC)", _COMPARTIR, _PC),
    139: ("baja", "Carpetas compartidas (NetBIOS)", _COMPARTIR, f"{_PC}|{_SERVIDOR}|{_IMPRESORA}"),
    445: ("baja", "Carpetas compartidas (SMB)", _COMPARTIR, f"{_PC}|{_SERVIDOR}|{_IMPRESORA}"),
    22: ("baja", "Control remoto cifrado (SSH)",
         "Es seguro con una contraseña larga o una clave. Si no sabías que estaba, apágalo en su configuración.",
         f"{_SERVIDOR}|{_ROUTER}"),
    554: ("baja", "Vídeo en directo (RTSP)",
          "Comprueba que pida contraseña: ábrelo con VLC (Medio → Abrir ubicación de red → rtsp:// y su IP). "
          "Si se ve sin pedirla, ponle una.", None),
    7547: ("baja", "Gestión del proveedor (TR-069)",
           "La usa tu proveedor para configurar el router. Si el router es tuyo, desactívala en su configuración.", None),
}

NOMBRES: dict[int, str] = {
    25: "Correo (SMTP)", 53: "Nombres de páginas (DNS)", 80: "Página web", 81: "Página web", 82: "Página web",
    88: "Página web", 443: "Página web segura", 515: "Impresión", 548: "Carpetas de Mac (AFP)", 631: "Impresión",
    1400: "Altavoz Sonos", 1883: "Domótica (MQTT)", 3000: "Televisor LG o servicio web", 3001: "Televisor LG",
    3689: "Música de iTunes", 5000: "Panel web o NAS", 5001: "Panel web seguro o NAS", 5060: "Telefonía por internet",
    5357: "Detección de equipos de Windows", 6466: "Mando de Android TV", 6467: "Mando de Android TV", 7000: "AirPlay",
    7100: "AirPlay", 8000: "Página web o cámara", 8001: "Televisor Samsung", 8002: "Televisor Samsung",
    8008: "Google Cast", 8009: "Google Cast", 8060: "Roku", 8080: "Página web", 8081: "Página web", 8096: "Jellyfin",
    8123: "Home Assistant", 8443: "Página web segura", 8883: "Domótica cifrada (MQTT)", 8888: "Página web",
    9000: "Página web", 9100: "Impresión", 9197: "Televisor Samsung", 32400: "Plex", 49152: "UPnP", 62078: "iPhone o iPad",
}

CONOCIDOS: tuple[int, ...] = tuple(sorted(RIESGOS.keys() | NOMBRES.keys()))
GRAVES: tuple[int, ...] = tuple(sorted(p for p, r in RIESGOS.items() if r[0] == "alta"))
WEB = {80, 81, 82, 88, 443, 5000, 5001, 8000, 8080, 8081, 8096, 8123, 8443, 8888, 9000, 10000, 32400}
NIVELES = ("rapida", "completa")
# Sin una sola respuesta hasta aqui, el equipo se calla a proposito: seguir hasta el
# 65535 serian minutos para no saber nada.
BASTA_SI_CALLA = 1024


def evaluar(puerto: int, tipo: object = None) -> dict:
    """{port, service, severity, normal, action}. severity None = no es un riesgo conocido."""
    riesgo = RIESGOS.get(int(puerto))
    if riesgo is None:
        return {"port": int(puerto), "service": NOMBRES.get(int(puerto)), "severity": None, "normal": False,
                "action": "" if int(puerto) in NOMBRES else
                "No sabemos qué programa lo usa. Si el equipo es tuyo, míralo en su configuración."}
    gravedad, que, hacer, normal_en = riesgo
    normal = bool(normal_en and re.search(normal_en, str(tipo or ""), re.I))
    return {"port": int(puerto), "service": que, "severity": None if normal else gravedad, "normal": normal,
            "action": hacer}


# --------------------------------------------------------------------------- #
# Las sondas (lo unico que toca la red)
# --------------------------------------------------------------------------- #
_SIO_TCP_INITIAL_RTO = 0x98000011
_EN_CURSO = {errno.EINPROGRESS, errno.EWOULDBLOCK, getattr(errno, "WSAEWOULDBLOCK", 10035)}
_RECHAZO = {errno.ECONNREFUSED, getattr(errno, "WSAECONNREFUSED", 10061)}


def _sin_reintentos(s: socket.socket) -> None:
    """Windows insiste tres veces ante un rechazo: 2,03 s por puerto cerrado frente a 0,3 ms sin insistir."""
    if sys.platform != "win32":
        return
    try:
        # TCP_INITIAL_RTO_PARAMETERS {Rtt = por defecto, MaxSynRetransmissions = ninguna}
        datos = ctypes.create_string_buffer(struct.pack("<HBx", 0xFFFF, 0xFE), 4)
        leidos = ctypes.c_ulong()
        ctypes.WinDLL("ws2_32").WSAIoctl(ctypes.c_size_t(s.fileno()), ctypes.c_ulong(_SIO_TCP_INITIAL_RTO), datos, 4,
                                         None, 0, ctypes.byref(leidos), None, None)
    except (OSError, AttributeError):
        pass                              # solo es mas lento


def probar_puertos(ip: str, puertos: Iterable[int], *, espera: float = 1.0, a_la_vez: int = 32,
                   por_segundo: float = 1500.0, insistir: bool = False, seguir: Callable[[], bool] = lambda: True,
                   avance: Callable[[int], None] = lambda n: None) -> dict[int, str]:
    """{puerto: abierto|cerrado|mudo}. Con ritmo limitado: un aparato pequeño se ahoga con miles a la vez."""
    cola, vivos, salida = deque(int(p) for p in puertos), {}, {}
    inicio, enviados = time.monotonic(), 0

    def cerrar(s: socket.socket, estado: str) -> None:
        salida[vivos.pop(s)[0]] = estado
        s.close()

    try:
        while (cola or vivos) and seguir():
            while cola and len(vivos) < a_la_vez and enviados < (time.monotonic() - inicio) * por_segundo + a_la_vez:
                puerto = cola.popleft()
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.setblocking(False)
                if not insistir:
                    _sin_reintentos(s)
                codigo = s.connect_ex((ip, puerto))
                enviados += 1
                vivos[s] = (puerto, time.monotonic() + espera)
                if codigo not in _EN_CURSO:
                    cerrar(s, ABIERTO if codigo == 0 else CERRADO if codigo in _RECHAZO else MUDO)
            if not vivos:
                time.sleep(0.002)         # solo falta que toque el siguiente
                continue
            lista = list(vivos)
            tope = max(0.0, min(v[1] for v in vivos.values()) - time.monotonic())
            _, listos, fallidos = select.select([], lista, lista, min(tope, 0.02 if cola else 0.25))
            for s in {*listos, *fallidos}:
                codigo = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                cerrar(s, CERRADO if codigo in _RECHAZO else MUDO if codigo or s not in listos else ABIERTO)
            ahora = time.monotonic()
            for s in [s for s, (_, limite) in vivos.items() if limite <= ahora]:
                cerrar(s, MUDO)
            avance(len(salida))
    finally:
        for s in vivos:
            s.close()
    return salida


def leer_saludo(ip: str, puerto: int, *, espera: float = 0.8) -> Optional[str]:
    """Lo que el equipo dice al conectarse, sin pedirselo (SSH, FTP y otros dicen programa y version)."""
    try:
        with socket.create_connection((ip, int(puerto)), timeout=espera) as s:
            s.settimeout(espera)
            datos = s.recv(160)
    except OSError:
        return None
    texto = " ".join("".join(c if c.isprintable() else " " for c in datos.decode("latin-1")).split())
    return texto[:100] if len(re.findall(r"[A-Za-z0-9]", texto)) >= 3 else None


class RespondeATodo(RuntimeError):
    """Acepta conexiones en cualquier puerto: hay algo delante y no se puede saber que hay detras."""


def revisar_equipo(ip: str, nivel: str = "rapida", *, extra: Iterable[int] = (), probar: Optional[Callable] = None,
                   saludo: Optional[Callable] = None, seguir: Callable[[], bool] = lambda: True,
                   avance: Callable[[int, int], None] = lambda hechos, total: None) -> dict:
    """{states, banners, answered, checked, complete, silent}."""
    probar, saludo = probar or probar_puertos, saludo or leer_saludo
    primeros = sorted({*CONOCIDOS, *(int(p) for p in extra)})
    resto = [p for p in range(1, 65536) if p not in set(primeros)] if nivel == "completa" else []
    total = len(primeros) + len(resto)
    estados: dict[int, str] = {}
    hechos = lambda n: avance(len(estados) + n, total)  # noqa: E731
    estados.update(probar(ip, primeros, seguir=seguir, avance=hechos))
    contesta = lambda: any(e != MUDO for e in estados.values())  # noqa: E731
    if sum(e == ABIERTO for e in estados.values()) > len(primeros) // 2:
        raise RespondeATodo(ip)           # ningun aparato de casa tiene cuarenta servicios a la vez
    # Un paquete perdido parece un puerto tapado. Lo que importa se pregunta otra vez, con paciencia.
    dudosos = [p for p in primeros if estados.get(p) == MUDO and (contesta() or p in GRAVES or p in extra)]
    if dudosos and seguir():
        estados.update(probar(ip, dudosos, espera=2.6, insistir=True, seguir=seguir))
    callado = False
    if resto and seguir():
        bajos = [p for p in resto if p <= BASTA_SI_CALLA]
        estados.update(probar(ip, bajos, seguir=seguir, avance=hechos))
        callado = not contesta()
        if not callado and seguir():
            # Un Windows con cortafuegos calla en casi todos: de 32 en 32 serian 34 minutos; asi, unos dos.
            estados.update(probar(ip, resto[len(bajos):], espera=0.7, a_la_vez=400, seguir=seguir, avance=hechos))
    abiertos = [p for p, e in estados.items() if e == ABIERTO]
    saludos = {}
    for p in abiertos[:24]:
        if seguir() and (texto := saludo(ip, p)):
            saludos[p] = texto
    return {"states": estados, "banners": saludos, "answered": contesta(), "checked": len(estados),
            "complete": seguir() and not callado and len(estados) == total, "silent": callado}


# --------------------------------------------------------------------------- #
# Lo que se recuerda
# --------------------------------------------------------------------------- #
class PortRepository:
    def __init__(self, db):
        self.db = db

    def registro(self, device_id: Optional[int] = None) -> dict[int, dict[int, dict]]:
        """{equipo: {puerto: fila}}."""
        salida: dict[int, dict[int, dict]] = {}
        q, params = "SELECT * FROM device_ports", ()
        if device_id is not None:
            q, params = q + " WHERE device_id = ?", (int(device_id),)
        with self.db.connect() as c:
            for r in c.execute(q + " ORDER BY port", params):
                salida.setdefault(int(r["device_id"]), {})[int(r["port"])] = dict(r)
        return salida

    def revisiones(self) -> dict[int, dict]:
        with self.db.connect() as c:
            return {int(r["device_id"]): dict(r) for r in c.execute("SELECT * FROM port_reviews")}

    def guardar(self, device_id: int, estados: dict[int, str], now: datetime, *, banners: dict[int, str] | None = None,
                nivel: Optional[str] = None, contesta: Optional[bool] = None, completa: bool = False) -> list[int]:
        """Anota lo visto y devuelve los puertos que se han abierto DESDE la revision anterior.

        En la primera revision todo es nuevo para la app, no para el equipo: no
        se devuelve ninguno. Un equipo callado del todo no cierra nada, y lo visto
        antes no corrige a lo comprobado despues.
        """
        device_id, marca, banners = int(device_id), iso(now), banners or {}
        contesta = any(e != MUDO for e in estados.values()) if contesta is None else contesta
        nuevos = []
        with self.db.connect() as c:
            def cambio(puerto: int, kind: str, antes: Optional[str], despues: Optional[str]) -> None:
                # Alterna con el contrario: la identificacion tambien anota aperturas.
                ultimo = c.execute("SELECT kind FROM device_changes WHERE device_id = ? AND kind IN"
                                   " ('port_open', 'port_closed') AND COALESCE(after, before) = ?"
                                   " ORDER BY timestamp DESC, id DESC LIMIT 1", (device_id, str(puerto))).fetchone()
                if ultimo is None or ultimo["kind"] != kind:
                    c.execute("INSERT INTO device_changes (device_id, timestamp, kind, before, after)"
                              " VALUES (?, ?, ?, ?, ?)", (device_id, marca, kind, antes, despues))

            if c.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone() is None:
                return []
            antes = {int(r["port"]): dict(r) for r in c.execute(
                "SELECT * FROM device_ports WHERE device_id = ?", (device_id,))}
            previa = c.execute("SELECT * FROM port_reviews WHERE device_id = ?", (device_id,)).fetchone()
            for puerto, estado in estados.items():
                fila = antes.get(puerto)
                if fila is not None and fila["last_checked"] > marca:
                    continue
                if estado == ABIERTO:
                    seguia = fila is not None and fila["state"] == ABIERTO
                    # Solo es nuevo si la revision anterior tambien lo miro.
                    mirado = previa is not None and previa["answered_at"] and (
                        puerto in CONOCIDOS or previa["level"] == "completa" and previa["complete"])
                    if not seguia and (fila is not None or mirado):
                        nuevos.append(puerto)
                        cambio(puerto, "port_open", None, str(puerto))
                    c.execute(
                        "INSERT INTO device_ports (device_id, port, state, first_seen, last_open, last_checked, banner)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id, port) DO UPDATE SET state = excluded.state,"
                        " first_seen = CASE WHEN device_ports.state = 'abierto' THEN device_ports.first_seen"
                        " ELSE excluded.first_seen END, last_open = excluded.last_open,"
                        " last_checked = excluded.last_checked, closed_at = NULL,"
                        " banner = COALESCE(excluded.banner, device_ports.banner)",
                        (device_id, puerto, ABIERTO, marca, marca, marca, banners.get(puerto)))
                elif fila is not None and contesta:
                    if fila["state"] == ABIERTO:
                        cambio(puerto, "port_closed", str(puerto), None)
                    # Cerrado o tapado: desde aqui ya no se puede entrar por el.
                    c.execute("UPDATE device_ports SET state = ?, last_checked = ?,"
                              " closed_at = CASE WHEN state = 'abierto' THEN ? ELSE closed_at END"
                              " WHERE device_id = ? AND port = ?", (estado, marca, marca, device_id, puerto))
            if nivel:
                c.execute("INSERT INTO port_reviews (device_id, level, reviewed_at, checked, answered, complete,"
                          " answered_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
                          " ON CONFLICT(device_id) DO UPDATE SET level = excluded.level,"
                          " reviewed_at = excluded.reviewed_at, checked = excluded.checked,"
                          " answered = excluded.answered, complete = excluded.complete,"
                          " answered_at = COALESCE(excluded.answered_at, port_reviews.answered_at)",
                          (device_id, nivel, marca, len(estados), int(contesta), int(completa),
                           marca if contesta else None))
        return sorted(nuevos)


def abiertos(perfil: Optional[dict], filas: Optional[dict[int, dict]]) -> dict[int, Optional[str]]:
    """{puerto: visto abierto por ultima vez}: lo revisado y lo que vio la identificacion despues."""
    filas = filas or {}
    salida = {p: f["last_open"] for p, f in filas.items() if f["state"] == ABIERTO}
    visto = (perfil or {}).get("last_identified")
    cuando = parse_iso(visto)
    for p in {int(x) for x in (perfil or {}).get("open_ports") or []} - salida.keys():
        fila = filas.get(p)
        if fila is None or (cuando and (revisado := parse_iso(fila["last_checked"])) and cuando > revisado):
            salida[p] = visto
    return dict(sorted(salida.items()))


# --------------------------------------------------------------------------- #
# El servicio
# --------------------------------------------------------------------------- #
class RevisionEnMarcha(RuntimeError):
    """Ya hay una revision en marcha."""


def ip_de_casa(ip: object) -> bool:
    """Solo direcciones privadas: esto no es para mirar equipos de internet."""
    try:
        d = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    return d.version == 4 and d.is_private and not (d.is_loopback or d.is_link_local or d.is_unspecified or d.is_multicast)


class PortReviewService:
    """Revisa equipos en segundo plano, recuerda el resultado y avisa de lo que se abre."""
    EQUIPOS_A_LA_VEZ = 4
    REPASO = timedelta(minutes=10)      # lo que la identificacion dejo de ver se vuelve a preguntar
    SEMANA = timedelta(days=7)

    def __init__(self, db, *, objetivos: Callable[[Optional[list[int]]], tuple[list[dict], list[dict]]],
                 perfiles: Callable[[], dict], automatica: Callable[[], bool] = lambda: False,
                 avisar: Callable[[dict, list[dict]], None] = lambda equipo, riesgos: None,
                 difundir: Callable[[dict], None] = lambda m: None, revisar: Optional[Callable] = None,
                 probar: Optional[Callable] = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        """`objetivos(ids)` -> (equipos, saltados): solo los que se pueden mirar ahora desde esta PC.
        Equipo: {id, name, ip, type, network, registered}; saltado: {device_id, name, reason}."""
        self.repo = PortRepository(db)
        self._objetivos, self._perfiles, self._automatica = objetivos, perfiles, automatica
        self._avisar, self._difundir, self._now = avisar, difundir, now
        self._revisar, self._probar = revisar or revisar_equipo, probar or probar_puertos
        self._turno, self._parar, self._fin = threading.Lock(), threading.Event(), threading.Event()
        self._hilo: Optional[threading.Thread] = None
        self._candado = threading.Lock()
        self._estado: dict = {"running": False, "level": None, "total": 0, "done": 0, "current": [], "skipped": [],
                              "started_at": None, "finished_at": None, "cancelled": False, "failed": []}

    # -- estado ------------------------------------------------------------------
    def estado(self) -> dict:
        with self._candado:
            return {**self._estado, "current": [dict(c) for c in self._estado["current"]]}

    def _cambiar(self, **cambios) -> None:
        with self._candado:
            self._estado.update(cambios)
        self._difundir({"type": "port_review", "data": self.estado()})

    # -- revisar -----------------------------------------------------------------
    def iniciar(self, ids: Optional[list[int]] = None, nivel: str = "rapida") -> dict:
        if nivel not in NIVELES:
            raise ValueError("El nivel tiene que ser «rapida» o «completa».")
        if nivel == "completa" and (ids is None or len(set(ids)) != 1):
            raise ValueError("La revisión completa se hace equipo a equipo: elige uno.")
        if not self._turno.acquire(blocking=False):
            raise RevisionEnMarcha("Ya hay una revisión de puertos en marcha.")
        en_marcha = False
        try:
            equipos, saltados = self._objetivos(ids)
            equipos = [e for e in equipos if ip_de_casa(e["ip"])]
            self._parar.clear()
            self._cambiar(running=bool(equipos), level=nivel, total=len(equipos), done=0, current=[], skipped=saltados,
                          started_at=iso(self._now()), finished_at=None if equipos else iso(self._now()),
                          cancelled=False, failed=[])
            if equipos:
                self._hilo = hilo = threading.Thread(target=self._trabajar, args=(equipos, nivel), daemon=True,
                                                     name="puertos")
                hilo.start()
                en_marcha = True
        finally:
            if not en_marcha:
                self._turno.release()
        return self.estado()

    def _trabajar(self, equipos: list[dict], nivel: str) -> None:
        try:
            registro = self.repo.registro()
            with ThreadPoolExecutor(max_workers=self.EQUIPOS_A_LA_VEZ) as pool:
                list(pool.map(lambda e: self._uno(e, nivel, registro.get(int(e["id"]), {})), equipos))
        finally:
            self._cambiar(running=False, current=[], cancelled=self._parar.is_set(), finished_at=iso(self._now()))
            self._hilo = None
            self._turno.release()

    def _sigue(self) -> bool:
        return not (self._parar.is_set() or self._fin.is_set())

    def _uno(self, equipo: dict, nivel: str, previos: dict[int, dict]) -> None:
        if not self._sigue():
            return
        ficha = {"device_id": int(equipo["id"]), "name": equipo["name"], "checked": 0, "total": None}
        with self._candado:
            self._estado["current"].append(ficha)
        ultimo = [0.0]

        def avance(hechos: int, total: int) -> None:
            ficha.update(checked=hechos, total=total)
            if time.monotonic() - ultimo[0] >= 1.0:
                ultimo[0] = time.monotonic()
                self._difundir({"type": "port_review", "data": self.estado()})
        try:
            r = self._revisar(equipo["ip"], nivel, extra=[p for p, f in previos.items() if f["state"] == ABIERTO],
                              seguir=self._sigue, avance=avance)
            if self._sigue():             # una revision a medias no prueba nada
                self._anotar(equipo, r["states"], banners=r["banners"], nivel=nivel, contesta=r["answered"],
                             completa=r["complete"])
        except Exception as exc:
            motivo = "falló a la mitad; el detalle está en el registro de la aplicación"
            if isinstance(exc, RespondeATodo):
                motivo = ("acepta conexiones en cualquier puerto: hay un cortafuegos o un antivirus delante, y así no "
                          "se puede saber qué tiene abierto de verdad")
            else:
                log.exception("La revision de puertos de %s fallo", equipo["ip"])
            with self._candado:
                self._estado["failed"].append({"device_id": ficha["device_id"], "name": ficha["name"],
                                               "reason": motivo})
        finally:
            with self._candado:
                self._estado["current"].remove(ficha)
                self._estado["done"] += 1
            self._difundir({"type": "port_review", "data": self.estado()})

    def _anotar(self, equipo: dict, estados: dict[int, str], *, visto: Optional[datetime] = None, **kw) -> None:
        nuevos = self.repo.guardar(int(equipo["id"]), estados, visto or self._now(), **kw)
        riesgos = [r for p in nuevos if (r := evaluar(p, equipo.get("type")))["severity"] in ("alta", "media")]
        if riesgos:
            self._avisar(equipo, riesgos)

    def cancelar(self) -> dict:
        self._parar.set()                 # iniciar() lo quita: no afecta a la siguiente
        return self.estado()

    def detener(self, espera: float = 3.0) -> None:
        self._fin.set()
        hilo = self._hilo
        if hilo is not None:
            hilo.join(espera)

    # -- un solo puerto: «ya lo cerre, compruebalo» ------------------------------
    def comprobar(self, equipo: dict, puerto: int) -> dict:
        """{port, state, answered, fixed}. fixed None = no contesto a nada: no se sabe."""
        estados, contesta = self._preguntar(equipo["ip"], [int(puerto)])
        self._anotar(equipo, estados, contesta=contesta)
        estado = estados.get(int(puerto), MUDO)
        return {"port": int(puerto), "state": estado, "answered": contesta,
                "fixed": estado != ABIERTO if contesta else None}

    def _preguntar(self, ip: str, puertos: list[int]) -> tuple[dict[int, str], bool]:
        """Con paciencia. ¿Tapado o apagado? Antes de decir que esta arreglado se llama a otras puertas."""
        estados = self._probar(ip, puertos, espera=2.6, insistir=True)
        contesta = any(e != MUDO for e in estados.values()) or any(
            e != MUDO for e in self._probar(ip, [80, 443, 445, 22, 9]).values())
        return estados, contesta

    # -- tareas periodicas ---------------------------------------------------------
    def repasar(self) -> int:
        """Apunta lo que vio la identificacion y vuelve a preguntar por lo que dejo de ver.

        Que un puerto falte en un sondeo no prueba que se cerrara: pudo perderse
        el paquete. Asi un arreglo de verdad se da por bueno solo, y uno falso no.
        """
        fichas = {int(e["id"]): e for e in self._objetivos(None)[0]}
        for device_id, perfil in self._perfiles().items():
            if perfil.get("open_ports") and (visto := parse_iso(perfil.get("last_identified"))):
                self._anotar(fichas.get(int(device_id), {"id": device_id}),
                             {int(p): ABIERTO for p in perfil["open_ports"]}, visto=visto)
        ahora, dudosos = self._now(), {}
        for device_id, filas in self.repo.registro().items():
            viejos = [p for p, f in filas.items() if f["state"] == ABIERTO
                      and ahora - parse_iso(f["last_checked"]) >= self.REPASO]
            if viejos:
                dudosos[device_id] = viejos
        if not dudosos or not self._turno.acquire(blocking=False):
            return 0
        try:
            equipos = [fichas[i] for i in dudosos if i in fichas and ip_de_casa(fichas[i]["ip"])]
            for equipo in equipos:
                if self._fin.is_set():
                    break
                estados, contesta = self._preguntar(equipo["ip"], dudosos[int(equipo["id"])])
                self._anotar(equipo, estados, contesta=contesta)
            return len(equipos)
        finally:
            self._turno.release()

    def cubiertos(self) -> list[int]:
        """A quien mira la automatica: los equipos que su dueño registro a mano, y solo en
        una red donde ya hizo una revision. El portatil tambien se conecta a la de un cafe
        o la universidad, y mirar a todo el que aparezca seria pesado. Lo demas, a mano.
        """
        hechas, presentes = self.repo.revisiones(), self._objetivos(None)[0]
        conocidas = {e["network"] for e in presentes if int(e["id"]) in hechas and e.get("network")}
        return [int(e["id"]) for e in presentes if e.get("registered") and e.get("network") in conocidas]

    def semanal(self) -> bool:
        """Revisa lo que cubre la automatica y lleva una semana sin revisar, si esta encendida."""
        if not self._automatica():
            return False
        hechas, ahora = self.repo.revisiones(), self._now()
        toca = [i for i in self.cubiertos() if i not in hechas
                or ahora - parse_iso(hechas[i]["reviewed_at"]) >= self.SEMANA]
        try:
            return bool(toca and self.iniciar(toca)["total"])
        except RevisionEnMarcha:
            return False
