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
from typing import Callable, Iterable, NamedTuple, Optional

from db.repositories import iso, parse_iso

from .en_palabras import cuando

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

# Que se le pide a la persona, y de ahi salen los botones:
CERRAR = "cerrar"          # se cierra, y la app puede comprobarlo
PROTEGER = "proteger"      # sigue abierto y bien puesto: solo lo sabe quien lo hizo
ROUTER = "router"          # se borra una regla del router, y se le puede preguntar


class Riesgo(NamedTuple):
    """Un puerto que es un riesgo, contado para quien no sabe de puertos.

    `titulo` y `varios` dicen que pasa ({equipo}: su nombre; {equipos}: «3 camaras»). El
    nombre de verdad va aparte, en pequeño. En `pasos`, "" es el de llegar a su pagina. {donde}: «su página», o
    «su configuración» si no se conoce ninguna.
    """
    gravedad: str
    servicio: str                        # como sale en las listas
    titulo: str
    varios: str
    porque: str
    hacer: str
    normal_en: Optional[str] = None      # en que tipo de equipo no es un riesgo
    modo: str = CERRAR
    bien: bool = False                   # hay quien lo tiene abierto a proposito: «Esta bien asi»
    tecnico: Optional[str] = None        # si no es el mismo que `servicio`
    hacer_varios: Optional[str] = None
    pasos: tuple[str, ...] = ()
    si_sigue: Optional[str] = None       # que decir cuando se comprueba y sigue abierto
    del_todo: Optional[str] = None       # tras quitar la regla del router, como se cierra tambien en casa


_MANEJAR = ("{equipo} se puede manejar desde tu red", "{equipos} se pueden manejar desde tu red")
_CONTROL = ("{equipo} deja entrar a su control", "{equipos} dejan entrar a su control")
_PANTALLA = ("{equipo} deja entrar a su pantalla", "{equipos} dejan entrar a su pantalla")
_ADMINISTRAR = ("{equipo} se puede administrar desde tu red", "{equipos} se pueden administrar desde tu red")
_DATOS = ("{equipo} tiene una base de datos abierta a tu red", "{equipos} tienen una base de datos abierta a tu red")
_CARPETAS = ("{equipo} puede estar compartiendo carpetas", "{equipos} pueden estar compartiendo carpetas")
_NAVEGAR = ("Otros pueden navegar con la conexión de {equipo}", "Otros pueden navegar con la conexión de {equipos}")

_TELNET = dict(
    porque="Cuando alguien entra por ahí, su contraseña queda a la vista de cualquiera en tu red. Además, es por donde "
           "entran los virus de cámaras y routers.",
    hacer="Busca «Telnet» en {donde}, en Red o en Seguridad, y apágalo. Si no aparece, actualiza su programa interno "
          "o quítale internet.",
    pasos=("", "Busca «Telnet» en Red o en Seguridad y apágalo.",
           "Si no aparece, actualiza su programa interno o quítale internet."),
    si_sigue="Si «Telnet» no aparece en {donde}, actualiza su programa interno o quítale internet.",
    del_todo="Para cerrarlo del todo, apaga «Telnet» en {donde}.", tecnico="Telnet")
_VNC = dict(porque="Deja ver y manejar la pantalla.",
            hacer="Ponle una contraseña larga o apágalo cuando no lo uses.")
_ANTIGUO = dict(porque="Es un servicio antiguo e inseguro.", hacer="Desactívalo en su configuración.")
_BASE = dict(porque="Quien entre puede leerla o borrarla.",
             hacer="Haz que escuche solo en su propio equipo (127.0.0.1) o ciérrala en su cortafuegos, y ponle contraseña.")
_COMPARTIR = dict(porque="Quien esté en tu red puede intentar abrir sus carpetas.",
                  hacer="Comprueba que ninguna se comparta sin contraseña y, si no compartes nada, apaga «Compartir "
                        "archivos e impresoras».", modo=PROTEGER)
_PROXY = dict(porque="Otros pueden navegar usando este equipo.",
              hacer="Si no lo pusiste tú, busca qué programa lo abrió y quítalo.")
_WINRM = dict(porque="Permite dar órdenes a esa PC.",
              hacer="Si no lo usas, en PowerShell como administrador: Disable-PSRemoting -Force.", bien=True)

# Los seis de siempre: la identificacion los mira cada 15 minutos (identity_service.COMMON_PORTS).
PUERTOS: tuple[int, ...] = (23, 5555, 21, 5900, 3389, 1883)

FICHAS: dict[int, Riesgo] = {
    23: Riesgo("alta", "Telnet: control remoto sin cifrar", *_MANEJAR, **_TELNET),
    5555: Riesgo("alta", "Depuración de Android (ADB) abierta", *_MANEJAR,
                 "Permite instalar aplicaciones y controlar el equipo desde la red, muchas veces sin contraseña.",
                 "Apaga «Depuración por red» en las opciones de desarrollador.", tecnico="Depuración de Android (ADB)"),
    21: Riesgo("media", "FTP: archivos sin cifrar", *_CARPETAS, "Los archivos y la contraseña viajan a la vista.",
               "Usa SFTP o apágalo si no lo utilizas.", bien=True, tecnico="FTP"),
    5900: Riesgo("media", "Pantalla compartida (VNC)", *_PANTALLA, **_VNC),
    3389: Riesgo("media", "Escritorio remoto de Windows", "{equipo} deja entrar a su escritorio",
                 "{equipos} dejan entrar a su escritorio", "Es normal si lo usas.",
                 "Si no lo usas, apágalo en {equipo}: Configuración → Sistema → Escritorio remoto.", bien=True,
                 hacer_varios="Si no lo usas, apágalo en cada una de esas PC: Configuración → Sistema → Escritorio remoto."),
    1883: Riesgo("baja", "MQTT sin cifrar (domótica)", "Las órdenes de tu domótica viajan a la vista",
                 "Las órdenes de tu domótica viajan a la vista en {equipos}",
                 "Los sensores y órdenes de la casa viajan a la vista dentro de tu red.",
                 "Pon usuario y contraseña al servidor de domótica, que es {equipo}.", modo=PROTEGER,
                 hacer_varios="Pon usuario y contraseña a cada servidor de domótica.", tecnico="Domótica (MQTT)"),
    2323: Riesgo("alta", "Telnet en un puerto alternativo", *_MANEJAR, **_TELNET),
    9530: Riesgo("alta", "Puerta de servicio de algunos grabadores", *_MANEJAR,
                 "En grabadores con chip HiSilicon permite encender el control remoto sin permiso.",
                 "Actualiza su programa interno; si el fabricante ya no lo mantiene, cámbialo o quítalo de la red."),
    512: Riesgo("alta", "Órdenes remotas sin cifrar (rexec)", *_MANEJAR, **_ANTIGUO),
    513: Riesgo("alta", "Acceso remoto sin cifrar (rlogin)", *_MANEJAR, **_ANTIGUO),
    514: Riesgo("alta", "Órdenes remotas sin cifrar (rsh)", *_MANEJAR, **_ANTIGUO),
    2375: Riesgo("alta", "Docker sin contraseña", *_MANEJAR, "Quien llegue a este puerto controla el equipo entero.",
                 "Quita la opción de escuchar por TCP en Docker o limítala a 127.0.0.1."),
    6379: Riesgo("alta", "Base de datos Redis", *_DATOS, **_BASE),
    9200: Riesgo("alta", "Base de datos Elasticsearch", *_DATOS, **_BASE),
    11211: Riesgo("alta", "Memoria compartida (Memcached)", *_DATOS, **_BASE),
    27017: Riesgo("alta", "Base de datos MongoDB", *_DATOS, **_BASE),
    1433: Riesgo("media", "Base de datos SQL Server", *_DATOS, bien=True, **_BASE),
    1521: Riesgo("media", "Base de datos Oracle", *_DATOS, bien=True, **_BASE),
    3306: Riesgo("media", "Base de datos MySQL", *_DATOS, bien=True, **_BASE),
    5432: Riesgo("media", "Base de datos PostgreSQL", *_DATOS, bien=True, **_BASE),
    1080: Riesgo("media", "Proxy SOCKS", *_NAVEGAR, **_PROXY),
    3128: Riesgo("media", "Proxy web", *_NAVEGAR, **_PROXY),
    1723: Riesgo("media", "VPN antigua (PPTP)", "{equipo} usa una VPN antigua", "{equipos} usan una VPN antigua",
                 "Su cifrado está roto desde hace años.", "Cámbiala por WireGuard u OpenVPN."),
    873: Riesgo("media", "Copia de archivos (rsync)", *_CARPETAS, "Puede dejar leer carpetas sin contraseña.",
                "Ponle usuario y clave, o apágalo.", modo=PROTEGER),
    2049: Riesgo("media", "Carpetas compartidas (NFS)", *_CARPETAS, "Suele fiarse de cualquiera de la red.",
                 "Limita qué equipos pueden entrar, o apágalo.", modo=PROTEGER),
    5901: Riesgo("media", "Pantalla compartida (VNC)", *_PANTALLA, **_VNC),
    5985: Riesgo("media", "Administración remota de Windows", *_ADMINISTRAR, **_WINRM),
    5986: Riesgo("media", "Administración remota de Windows", *_ADMINISTRAR, **_WINRM),
    10000: Riesgo("media", "Panel de administración (Webmin)", *_ADMINISTRAR, "Controla el servidor entero.",
                  "Ponlo al día y limita desde dónde se entra.", modo=PROTEGER),
    34567: Riesgo("media", "Control del grabador de cámaras", *_CONTROL, "Muchos salen de fábrica sin contraseña.",
                  "Ponle una contraseña larga y actualiza su programa interno.", modo=PROTEGER),
    37777: Riesgo("media", "Control de cámaras Dahua", _CONTROL[0], "{equipos} Dahua dejan entrar a su control",
                  "Las versiones antiguas tienen fallos conocidos.",
                  "Actualiza su programa interno y usa una contraseña larga.", modo=PROTEGER),
    135: Riesgo("baja", "Servicios internos de Windows (RPC)", *_CARPETAS, normal_en=_PC, **_COMPARTIR),
    139: Riesgo("baja", "Carpetas compartidas (NetBIOS)", *_CARPETAS, normal_en=f"{_PC}|{_SERVIDOR}|{_IMPRESORA}",
                **_COMPARTIR),
    445: Riesgo("baja", "Carpetas compartidas (SMB)", *_CARPETAS, normal_en=f"{_PC}|{_SERVIDOR}|{_IMPRESORA}",
                **_COMPARTIR),
    22: Riesgo("baja", "Control remoto cifrado (SSH)", *_ADMINISTRAR, "Es seguro con una contraseña larga o una clave.",
               "Si no sabías que estaba, apágalo en su configuración.", f"{_SERVIDOR}|{_ROUTER}", bien=True),
    554: Riesgo("baja", "Vídeo en directo (RTSP)", "Comprueba que el vídeo de {equipo} pida contraseña",
                "Comprueba que el vídeo de {equipos} pida contraseña", "",
                "En el programa VLC, abre Medio → Abrir ubicación de red y escribe {rtsp}. Si el vídeo sale sin pedir "
                "contraseña, ponle una en {donde}.", modo=PROTEGER,
                hacer_varios="En el programa VLC, abre Medio → Abrir ubicación de red y escribe rtsp:// y la dirección que "
                             "sale junto a su nombre. Si el vídeo sale sin pedir contraseña, ponle una en {donde}."),
    7547: Riesgo("baja", "Gestión del proveedor (TR-069)", "Tu proveedor puede configurar {equipo}",
                 "Tu proveedor puede configurar {equipos}", "La usa tu proveedor para configurar el router.",
                 "Si el router es tuyo, desactívala en su configuración.", bien=True),
}
# puerto -> (gravedad, que es, que hacer, en que tipo de equipo es normal): lo justo para decidir.
RIESGOS: dict[int, tuple[str, str, str, Optional[str]]] = {
    p: (r.gravedad, r.servicio, r.hacer, r.normal_en) for p, r in FICHAS.items()}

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
# Por cual se entra a la pagina de un equipo si tiene varias; las demas, en su orden.
_PRIMERAS = (80, 443, 8080, 8443)
NIVELES = ("rapida", "completa")
# Sin una sola respuesta hasta aqui, el equipo se calla a proposito: seguir hasta el
# 65535 serian minutos para no saber nada.
BASTA_SI_CALLA = 1024


def direccion_web(ip: str, puerto: int) -> str:
    return f"http{'s' if puerto in (443, 5001, 8443) else ''}://{ip}:{puerto}/"


def pagina(ip: Optional[str], puertos: Iterable[int]) -> Optional[str]:
    """La pagina de un equipo, por el mejor de sus puertos web abiertos. None = no tiene, o no se conoce."""
    webs = sorted(WEB & set(puertos), key=lambda p: (_PRIMERAS.index(p) if p in _PRIMERAS else 99, p))
    return direccion_web(ip, webs[0]) if ip and webs else None


# (que tipos, como se llaman varios, «todas» o «todos»). Lo que puede ser otra cosa («PC / impresora HP») es un equipo.
# «PC / Servidor Windows» sí es una PC: es como llama la app a cualquiera con el escritorio remoto abierto.
_VARIOS = ((re.compile(r"c[aá]mara(?!.*(grabador|nvr|dvr))", re.I), "cámaras", "todas"),
           (re.compile(r"(?!.*(impresora|router|\bnas\b|shield|consola))"
                       r".*(\bpc\b|computador|port[aá]til|laptop|windows)", re.I), "PC", "todas"))


def cuantos(tipos: list) -> tuple[str, str]:
    """(«3 cámaras», «todas»). Si no son todos de la misma clase, «3 equipos» y «todos»."""
    for patron, nombre, todos in _VARIOS:
        if all(patron.match(str(t or "")) for t in tipos):
            return f"{len(tipos)} {nombre}", todos
    return f"{len(tipos)} equipos", "todos"


def botones(modo: Optional[str], bien: Optional[str] = None, *, todos: Optional[str] = None) -> dict:
    """{check, accept}: el que lo comprueba y el que lo da por bueno. None = no se ofrece.

    `bien`: el texto del segundo cuando no lo decide `modo`. `todos`: «todas» o «todos» si vale para un grupo.
    """
    if modo == PROTEGER:
        return {"check": None, "accept": f"Ya lo hice en {todos}" if todos else "Ya lo hice"}
    return {"check": {CERRAR: f"Ya lo cerré en {todos}, compruébalo" if todos else "Ya lo cerré, compruébalo",
                      ROUTER: "Ya lo borré, pregunta al router"}.get(modo), "accept": bien}


def _abrir(equipos: list[dict], todos: str) -> str:
    """El primer paso. Dónde está el botón lo sabe la pantalla cuando es uno solo; con varios, junto a cada nombre."""
    con = sum(bool(e.get("page_url")) for e in equipos)
    if len(equipos) == 1:
        return "Abre su página." if con else "Entra en su configuración."
    cada = "cada una" if todos == "todas" else "cada uno"
    if not con:
        return f"Entra en la configuración de {cada}."
    return f"Abre la página de {cada} (botón junto a su nombre)." + (
        "" if con == len(equipos) else " Si no tiene botón, entra en su configuración.")


def _donde(*paginas: Optional[str]) -> str:
    """Dónde se cambia: si de alguno no se conoce su página, no se manda a ella."""
    return "su página" if paginas and all(paginas) else "su configuración"


def cerrar_del_todo(puerto: int, page_url: Optional[str] = None) -> Optional[str]:
    """Tras quitar la regla del router, cómo se cierra también en casa. None = no hay frase propia."""
    r = FICHAS.get(int(puerto))
    return r.del_todo.format(donde=_donde(page_url)) if r and r.del_todo else None


def explicar(puerto: int, equipos: list[dict]) -> dict:
    """{title, technical, text, action, steps, mode, buttons} de un puerto con riesgo, para un equipo o para varios iguales.

    equipos: [{name, ip, type, page_url}]. text = por qué importa («» si no hay nada que añadir); action = qué hacer,
    en una frase; steps = lo mismo paso a paso, o [].
    """
    r, varios, uno = FICHAS[int(puerto)], len(equipos) > 1, equipos[0]
    grupo, todos = cuantos([e.get("type") for e in equipos])
    ip = uno.get("ip")
    pon = lambda t: t.format(equipo=uno.get("name") or "el equipo", equipos=grupo,  # noqa: E731
                             rtsp=f"rtsp://{ip}" if ip else "rtsp:// y su dirección",
                             donde=_donde(*(e.get("page_url") for e in equipos)))
    return {"title": pon(r.varios if varios else r.titulo), "technical": tecnico(puerto), "text": r.porque,
            "action": pon(r.hacer_varios if varios and r.hacer_varios else r.hacer),
            "steps": [p or _abrir(equipos, todos) for p in r.pasos], "mode": r.modo,
            "buttons": botones(r.modo, ("Están bien así" if varios else "Está bien así") if r.bien else None,
                               todos=todos if varios else None)}


def nombre_tecnico(puerto: int) -> Optional[str]:
    """«Telnet». None = no se conoce."""
    r = FICHAS.get(int(puerto))
    return (r.tecnico or r.servicio) if r else NOMBRES.get(int(puerto))


def tecnico(puerto: int) -> str:
    """«Telnet, puerto 23»: el nombre de verdad, para la letra pequeña."""
    nombre = nombre_tecnico(puerto)
    return f"{nombre}, puerto {puerto}" if nombre else f"Puerto {puerto}"


def evaluar(puerto: int, tipo: object = None, *, nombre: Optional[str] = None, ip: Optional[str] = None,
            page_url: Optional[str] = None) -> dict:
    """{port, service, severity, normal, title, technical, text, action, steps, mode, buttons}.

    severity None = no es un riesgo conocido: entonces title y mode también son None.
    """
    puerto = int(puerto)
    r = FICHAS.get(puerto)
    normal = bool(r and r.normal_en and re.search(r.normal_en, str(tipo or ""), re.I))
    base = {"port": puerto, "service": r.servicio if r else NOMBRES.get(puerto),
            "severity": None if r is None or normal else r.gravedad, "normal": normal}
    if r is None:
        return {**base, "title": None, "technical": tecnico(puerto), "text": "",
                "action": "" if puerto in NOMBRES else
                "No sabemos qué programa lo usa. Si el equipo es tuyo, míralo en su configuración.",
                "steps": [], "mode": None, "buttons": botones(None)}
    cuento = explicar(puerto, [{"name": nombre, "ip": ip, "type": tipo, "page_url": page_url}])
    return {**base, **cuento, **({"title": None, "mode": None, "buttons": botones(None)} if normal else {})}


def resultado(puerto: int, nombre: str, arreglado: Optional[bool], page_url: Optional[str] = None) -> dict:
    """{title, text, note}: qué se le dice a quien pulsó «Ya lo cerré, compruébalo»."""
    if arreglado is None:
        return {"title": "No se sabe", "note": "",
                "text": f"{nombre} no contestó: no se sabe si el puerto {puerto} quedó cerrado. Prueba otra vez con el "
                        "equipo encendido."}
    if arreglado:
        return {"title": "Cerrado", "text": f"{nombre}: el puerto {puerto} ya está cerrado.",
                "note": "Queda guardado en «Ya cerrado» con su fecha."}
    r = FICHAS.get(int(puerto))
    return {"title": "Sigue abierto", "text": f"{nombre}: el puerto {puerto} sigue abierto.",
            "note": "" if r is None else r.si_sigue.format(donde=_donde(page_url)) if r.si_sigue else
            explicar(puerto, [{"name": nombre, "page_url": page_url}])["action"]}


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
    """{states, banners, answered, checked, complete, silent}.

    answered y no complete: dejo de contestar a mitad; solo se cuenta lo que dijo.
    """
    probar, saludo = probar or probar_puertos, saludo or leer_saludo
    primeros = sorted({*CONOCIDOS, *(int(p) for p in extra)})
    resto = [p for p in range(1, 65536) if p not in set(primeros)] if nivel == "completa" else []
    total = len(primeros) + len(resto)
    estados: dict[int, str] = {}
    hechos = lambda n: avance(len(estados) + n, total)  # noqa: E731
    contesta = lambda: any(e != MUDO for e in estados.values())  # noqa: E731

    def pasada(puertos: list[int], **k) -> None:
        dormia = bool(estados) and not contesta()
        estados.update(probar(ip, puertos, seguir=seguir, **k))
        if dormia and contesta() and seguir():
            # Ha despertado a mitad: lo que callo mientras dormia no esta tapado, no se sabe.
            otra_vez = [p for p, e in estados.items() if e == MUDO]
            estados.update(probar(ip, otra_vez, espera=2.6, insistir=True, seguir=seguir,
                                  a_la_vez=32 if len(otra_vez) < 200 else 400))
    pasada(primeros, avance=hechos)
    if sum(e == ABIERTO for e in estados.values()) > len(primeros) // 2:
        raise RespondeATodo(ip)           # ningun aparato de casa tiene cuarenta servicios a la vez
    # Un paquete perdido parece un puerto tapado. Lo que importa se pregunta otra vez, con paciencia.
    dudosos = [p for p in primeros if estados.get(p) == MUDO and (contesta() or p in GRAVES or p in extra)]
    if dudosos and seguir():
        pasada(dudosos, espera=2.6, insistir=True)
    callado = False
    if resto and seguir():
        bajos = [p for p in resto if p <= BASTA_SI_CALLA]
        pasada(bajos, avance=hechos)
        callado = not contesta()
        if not callado and seguir():
            # Un Windows con cortafuegos calla en casi todos: de 32 en 32 serian 34 minutos; asi, unos dos.
            pasada(resto[len(bajos):], espera=0.7, a_la_vez=400, avance=hechos)
    # ¿Tapado o dormido? Si ya no contesta ni donde contestaba, los que callaron no dicen nada.
    dormido = False
    vivos = sorted((p for p, e in estados.items() if e != MUDO), key=lambda p: estados[p] != ABIERTO)[:3]
    if vivos and len(vivos) < len(estados) and MUDO in estados.values() and seguir():
        dormido = all(e == MUDO for e in probar(ip, vivos, espera=2.6, insistir=True, seguir=seguir).values())
        if dormido:
            estados = {p: e for p, e in estados.items() if e != MUDO}
    abiertos = [p for p, e in estados.items() if e == ABIERTO]
    saludos = {}
    for p in abiertos[:24]:
        if seguir():
            saludos[p] = saludo(ip, p)    # None: se le escucho y no dijo nada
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

    # -- redes revisadas a mano, calendario y avisos por dar ---------------------
    def redes(self) -> set[str]:
        with self.db.connect() as c:
            return {r["network"] for r in c.execute("SELECT network FROM port_networks")}

    def anotar_red(self, network: str, now: datetime) -> None:
        with self.db.connect() as c:
            c.execute("INSERT OR REPLACE INTO port_networks (network, reviewed_at) VALUES (?, ?)", (network, iso(now)))

    def a_mano(self) -> set[int]:
        with self.db.connect() as c:
            return {int(r["device_id"]) for r in c.execute("SELECT device_id FROM port_by_hand")}

    def anotar_a_mano(self, device_id: int, now: datetime) -> None:
        with self.db.connect() as c:
            c.execute("INSERT OR REPLACE INTO port_by_hand (device_id, reviewed_at) SELECT id, ? FROM devices"
                      " WHERE id = ?", (iso(now), int(device_id)))

    def proximas(self) -> dict[int, Optional[datetime]]:
        """{equipo: cuando le toca otra vez a la automatica}."""
        with self.db.connect() as c:
            return {int(r["device_id"]): parse_iso(r["next_at"]) for r in c.execute("SELECT * FROM port_schedule")}

    def programar(self, device_id: int, cuando: datetime) -> None:
        with self.db.connect() as c:
            c.execute("INSERT OR REPLACE INTO port_schedule (device_id, next_at) SELECT id, ? FROM devices WHERE id = ?",
                      (iso(cuando), int(device_id)))

    def por_avisar(self) -> dict[int, list[int]]:
        salida: dict[int, list[int]] = {}
        with self.db.connect() as c:
            for r in c.execute("SELECT device_id, port FROM port_alerts ORDER BY device_id, port"):
                salida.setdefault(int(r["device_id"]), []).append(int(r["port"]))
        return salida

    def avisado(self, device_id: int, puertos: Iterable[int]) -> None:
        with self.db.connect() as c:
            c.executemany("DELETE FROM port_alerts WHERE device_id = ? AND port = ?",
                          [(int(device_id), int(p)) for p in puertos])

    def guardar(self, device_id: int, estados: dict[int, str], now: datetime, *,
                banners: dict[int, Optional[str]] | None = None, nivel: Optional[str] = None,
                contesta: Optional[bool] = None, completa: bool = False, ahora: Optional[datetime] = None) -> list[int]:
        """Anota lo visto y devuelve los puertos que se han abierto DESDE la revision anterior.

        En la primera revision todo es nuevo para la app, no para el equipo: no
        se devuelve ninguno. Un equipo callado del todo no cierra nada, y lo visto
        antes (`now` es cuando se empezo a mirar) no corrige a lo comprobado
        despues. `ahora` descarta las marcas del futuro que dejo un reloj mal puesto.
        `banners`: lo que dijo cada puerto al que se escucho; None = no dijo nada.
        """
        device_id, marca, banners = int(device_id), iso(now), banners or {}
        tope = iso(ahora) if ahora is not None else None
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
                if fila is not None and fila["last_checked"] > marca and (tope is None or fila["last_checked"] <= tope):
                    continue
                if estado == ABIERTO:
                    seguia = fila is not None and fila["state"] == ABIERTO
                    # Solo es nuevo si la revision anterior tambien lo miro.
                    mirado = previa is not None and previa["answered_at"] and (
                        puerto in CONOCIDOS or previa["level"] == "completa" and previa["complete"])
                    if not seguia and (fila is not None or mirado):
                        nuevos.append(puerto)
                        cambio(puerto, "port_open", None, str(puerto))
                        c.execute("INSERT OR IGNORE INTO port_alerts (device_id, port) VALUES (?, ?)", (device_id, puerto))
                    c.execute(
                        "INSERT INTO device_ports (device_id, port, state, first_seen, last_open, last_checked, banner)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id, port) DO UPDATE SET state = excluded.state,"
                        " first_seen = CASE WHEN device_ports.state = 'abierto' THEN device_ports.first_seen"
                        " ELSE excluded.first_seen END, last_open = excluded.last_open,"
                        " last_checked = excluded.last_checked, closed_at = NULL,"
                        " banner = CASE WHEN ? OR device_ports.state != 'abierto' THEN excluded.banner"
                        " ELSE device_ports.banner END",
                        (device_id, puerto, ABIERTO, marca, marca, marca, banners.get(puerto), puerto in banners))
                elif fila is not None and contesta:
                    if fila["state"] == ABIERTO:
                        cambio(puerto, "port_closed", str(puerto), None)
                        c.execute("DELETE FROM port_alerts WHERE device_id = ? AND port = ?", (device_id, puerto))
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
                           marca if contesta and completa else None))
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


class CambioDeRed(RuntimeError):
    """Esa direccion ya no es, o ya no se sabe si es, la del equipo que se queria mirar."""


def ip_de_casa(ip: object) -> bool:
    """Solo direcciones privadas: esto no es para mirar equipos de internet."""
    try:
        d = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    return d.version == 4 and d.is_private and not (d.is_loopback or d.is_link_local or d.is_unspecified or d.is_multicast)


class _Guardia:
    """El `seguir` de un equipo: cada pocos segundos comprueba que esta PC sigue donde estaba.

    Una revision completa dura minutos. Si en ese rato la PC cambia de red, las
    mismas direcciones son de otra gente; y si se suspende, todo lo que estaba
    esperando respuesta pareceria callado.
    """
    CADA, DORMIDA = 5.0, 30.0           # segundos

    def __init__(self, servicio: "PortReviewService", equipo: dict):
        self._s, self._equipo = servicio, equipo
        self.motivo: Optional[str] = None
        self.de_la_pc = False
        self._ultima = self._mirada = servicio._reloj()

    def mirar(self) -> bool:
        self._mirada = self._s._reloj()
        if not self.motivo and (r := self._s._cambio(self._equipo)):
            self.motivo, self.de_la_pc = r
        return self.motivo is None

    def __call__(self) -> bool:
        ahora = self._s._reloj()
        if not self.motivo and ahora - self._ultima > self.DORMIDA:
            self.motivo, self.de_la_pc = "Esta PC se suspendió a mitad.", True
        self._ultima = ahora
        if self.motivo is None and ahora - self._mirada >= self.CADA:
            self.mirar()
        return self.motivo is None and self._s._sigue()


PESO = {"alta": 0, "media": 1, "baja": 2, None: 3}
CORTADA = "La revisión se cortó a la mitad. Prueba otra vez."


def _peor(equipo: dict, estados: dict[int, str]) -> Optional[str]:
    """La gravedad peor de lo que tiene abierto, con la misma cuenta que su ficha: lo dado por
    bueno no cuenta y lo que el router deja entrar desde internet manda. None = ninguna."""
    fuera, buenos = equipo.get("by_rule") or {}, equipo.get("accepted") or ()
    return min((fuera[p] if p in fuera else None if p in buenos else evaluar(p, equipo.get("type"))["severity"]
                for p, e in estados.items() if e == ABIERTO), key=PESO.get, default=None)


class PortReviewService:
    """Revisa equipos en segundo plano, recuerda el resultado y avisa de lo que se abre.

    Lo que hace sin que nadie lo pida (`repasar` y `semanal`) solo alcanza a los
    equipos registrados o revisados a mano, y solo en redes revisadas a mano.
    """
    EQUIPOS_A_LA_VEZ = 4
    CALLADO = timedelta(hours=1)        # a quien no contesta, el repaso no le insiste antes
    MANANA, SEMANA = timedelta(days=1), timedelta(days=7)

    def __init__(self, db, *, objetivos: Callable[[Optional[list[int]]], tuple[list[dict], list[dict]]],
                 perfiles: Callable[[], dict], automatica: Callable[[], bool] = lambda: False,
                 avisar: Callable[[dict, list[dict]], None] = lambda equipo, riesgos: None,
                 difundir: Callable[[dict], None] = lambda m: None, revisar: Optional[Callable] = None,
                 probar: Optional[Callable] = None,
                 cambio: Callable[[dict], Optional[tuple[str, bool]]] = lambda equipo: None,
                 reloj: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        """`objetivos(ids)` -> (equipos, saltados): solo los que se pueden mirar ahora desde esta PC.
        Equipo: {id, name, ip, type, network, registered, accepted, by_rule}; saltado: {device_id, name, type,
        reason, action, code}. accepted: puertos dados por buenos; by_rule: {puerto: gravedad} de lo que se
        abre a internet.
        `cambio(equipo)` -> None, o (por que ya no se le puede seguir mirando, es cosa de esta PC)."""
        self.repo = PortRepository(db)
        self._objetivos, self._perfiles, self._automatica = objetivos, perfiles, automatica
        self._avisar, self._difundir, self._now = avisar, difundir, now
        self._revisar, self._probar = revisar or revisar_equipo, probar or probar_puertos
        self._cambio, self._reloj = cambio, reloj
        self._repasando, self._callados = threading.Lock(), {}
        self._turno, self._parar, self._fin = threading.Lock(), threading.Event(), threading.Event()
        self._hilo: Optional[threading.Thread] = None
        self._candado = threading.Lock()
        self._estado: dict = {"running": False, "level": None, "total": 0, "done": 0, "devices": [], "skipped": [],
                              "started_at": None, "finished_at": None, "cancelled": False, "failed": [],
                              "automatic": False, "interrupted": None, "interrupted_at": None}

    # -- estado ------------------------------------------------------------------
    def estado(self) -> dict:
        """`devices`: todos los de esta revision, en su orden, con su `status`:
        espera | mirando | hecho | fallo | sin_mirar (se paro antes). `current`: los que se miran ahora."""
        with self._candado:
            e = {**self._estado, "devices": [dict(d) for d in self._estado["devices"]],
                 "failed": [dict(f) for f in self._estado["failed"]]}
        e["current"] = [{k: d[k] for k in ("device_id", "name", "checked", "total")}
                        for d in e["devices"] if d["status"] == "mirando"]
        for f in e["failed"]:
            f["detail"] = self._detalle(f["at"])
        e["interrupted_detail"] = self._detalle(e.pop("interrupted_at"))
        return e

    def _detalle(self, cuando_fallo: Optional[str]) -> Optional[str]:
        """Donde mirar un fallo de la app. Se compone al pedirlo: «hoy» deja de ser verdad mañana."""
        if not cuando_fallo:
            return None
        return (f"El fallo de {cuando(cuando_fallo, self._now())} está apuntado en el archivo app.log, en la carpeta logs "
                "de la aplicación.").replace("El fallo de el ", "El fallo del ")

    def _cambiar(self, **cambios) -> None:
        with self._candado:
            self._estado.update(cambios)
        self._difundir({"type": "port_review", "data": self.estado()})

    # -- revisar -----------------------------------------------------------------
    def iniciar(self, ids: Optional[list[int]] = None, nivel: str = "rapida", *, a_mano: bool = True) -> dict:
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
            fichas = [{"device_id": int(e["id"]), "name": e["name"], "type": e.get("type"), "status": "espera",
                       "checked": 0, "total": None, "answered": None, "worst": None} for e in equipos]
            self._cambiar(running=bool(equipos), level=nivel, total=len(equipos), done=0, devices=fichas,
                          skipped=saltados, started_at=iso(self._now()),
                          finished_at=None if equipos else iso(self._now()), cancelled=False, failed=[],
                          automatic=not a_mano, interrupted=None, interrupted_at=None)
            if equipos:
                hilo = threading.Thread(target=self._trabajar, args=(equipos, nivel, a_mano), daemon=True,
                                        name="puertos")
                self._hilo = hilo
                hilo.start()
                en_marcha = True
        finally:
            if not en_marcha:
                self._hilo = None
                if self.estado()["running"]:      # no se pudo crear el hilo
                    self._cambiar(running=False, finished_at=iso(self._now()))
                self._turno.release()
        return self.estado()

    def _trabajar(self, equipos: list[dict], nivel: str, a_mano: bool) -> None:
        try:
            self._identificado({int(e["id"]) for e in equipos})
            registro = self.repo.registro()
            with ThreadPoolExecutor(max_workers=self.EQUIPOS_A_LA_VEZ) as pool:
                hechos = list(pool.map(lambda e: self._uno(e, nivel, registro.get(int(e["id"]), {}), a_mano), equipos))
            if self._parar.is_set() and not a_mano:
                # La paro alguien: mañana se sigue, no dentro de media hora.
                for equipo, hecho in zip(equipos, hechos):
                    if not hecho:
                        self.repo.programar(equipo["id"], self._now() + self.MANANA)
        except Exception:
            log.exception("La revision de puertos no pudo continuar")
            self._cambiar(interrupted=CORTADA, interrupted_at=iso(self._now()))
        finally:
            with self._candado:
                for d in self._estado["devices"]:
                    if d["status"] == "espera":
                        d["status"] = "sin_mirar"
            self._cambiar(running=False, cancelled=self._parar.is_set(), finished_at=iso(self._now()))
            self._hilo = None
            self._turno.release()

    def _sigue(self) -> bool:
        return not (self._parar.is_set() or self._fin.is_set() or self._estado["interrupted"])

    def _ficha(self, equipo: dict) -> dict:
        return next(d for d in self._estado["devices"] if d["device_id"] == int(equipo["id"]))

    def _falla(self, equipo: dict, motivo: str, *, de_la_app: bool = False) -> None:
        with self._candado:
            self._ficha(equipo)["status"] = "fallo"
            self._estado["failed"].append({"device_id": int(equipo["id"]), "name": equipo["name"], "reason": motivo,
                                           "at": iso(self._now()) if de_la_app else None})

    def _uno(self, equipo: dict, nivel: str, previos: dict[int, dict], a_mano: bool) -> bool:
        """Revisa un equipo. Falso si se quedo sin mirar (se paro o cambio la red)."""
        if not self._sigue():
            if self._estado["interrupted"]:
                self._falla(equipo, self._estado["interrupted"])
            return False
        ficha = self._ficha(equipo)
        with self._candado:
            ficha["status"] = "mirando"
        ultimo = [0.0]

        def avance(hechos: int, total: int) -> None:
            ficha.update(checked=hechos, total=total)
            if time.monotonic() - ultimo[0] >= 1.0:
                ultimo[0] = time.monotonic()
                self._difundir({"type": "port_review", "data": self.estado()})
        guardia, inicio = _Guardia(self, equipo), self._now()
        try:
            r = guardia.mirar() and self._revisar(
                equipo["ip"], nivel, extra=[p for p, f in previos.items() if f["state"] == ABIERTO],
                seguir=guardia, avance=avance)
            if not guardia.mirar():       # otra vez antes de guardar: lo ultimo pudo ser de otro
                self._falla(equipo, guardia.motivo)
                if guardia.de_la_pc:
                    with self._candado:
                        self._estado["interrupted"] = guardia.motivo
                return False
            if not self._sigue():         # una revision a medias no prueba nada
                if self._estado["interrupted"]:
                    self._falla(equipo, self._estado["interrupted"])
                return False
            # Con la hora de INICIO: si alguien comprueba un puerto mientras tanto, manda lo suyo.
            self._anotar(equipo, r["states"], visto=inicio, banners=r["banners"], nivel=nivel, contesta=r["answered"],
                         completa=r["complete"])
            with self._candado:
                ficha.update(status="hecho", answered=bool(r["answered"]), worst=_peor(equipo, r["states"]))
            if a_mano:
                self.repo.anotar_a_mano(equipo["id"], self._now())
                if equipo.get("network"):
                    self.repo.anotar_red(equipo["network"], self._now())
            entera = r["answered"] and r["complete"]
            if entera or not a_mano:
                self.repo.programar(equipo["id"], self._now() + (self.SEMANA if entera else self.MANANA))
        except Exception as exc:
            if isinstance(exc, RespondeATodo):
                self._falla(equipo, "Acepta conexiones en cualquier puerto: hay un cortafuegos o un antivirus delante, y "
                                    "así no se puede saber qué tiene abierto de verdad.")
            else:
                log.exception("La revision de puertos de %s fallo", equipo["ip"])
                self._falla(equipo, CORTADA, de_la_app=True)
            if not a_mano:
                self.repo.programar(equipo["id"], self._now() + self.SEMANA)
        finally:
            with self._candado:
                if ficha["status"] == "mirando":            # se paro a mitad: no se sabe nada de el
                    ficha["status"] = "sin_mirar"
                self._estado["done"] += 1
            self._difundir({"type": "port_review", "data": self.estado()})
        return True

    def _anotar(self, equipo: dict, estados: dict[int, str], *, visto: datetime, **kw) -> None:
        """`visto`: cuando se EMPEZO a mirar. Si alguien comprueba un puerto mientras tanto, manda lo suyo."""
        self._identificado({int(equipo["id"])})
        self.repo.guardar(int(equipo["id"]), estados, visto, ahora=self._now(), **kw)
        self._dar_avisos([equipo])

    def _identificado(self, ids: Optional[set[int]] = None) -> dict[int, datetime]:
        """Apunta los puertos que vio la identificacion, con la hora en que los vio: {equipo: cuando}.

        Siempre ANTES de guardar algo mas nuevo. Apuntado despues, un puerto que se
        acaba de ver cerrado seguiria en rojo, y luego avisaria de que «se ha abierto».
        """
        ahora, vistos = self._now(), {}
        for device_id, perfil in self._perfiles().items():
            i, visto = int(device_id), parse_iso(perfil.get("last_identified"))
            # Del futuro: el reloj estuvo mal puesto.
            if (ids is not None and i not in ids) or visto is None or visto > ahora + timedelta(minutes=1):
                continue
            vistos[i] = visto
            if perfil.get("open_ports"):
                self.repo.guardar(i, {int(p): ABIERTO for p in perfil["open_ports"]}, visto, ahora=ahora)
        return vistos

    def _dar_avisos(self, equipos: Iterable[dict]) -> None:
        """Los puertos recien abiertos se apuntan junto al resultado: si el aviso falla, se repite."""
        pendientes = self.repo.por_avisar()
        for equipo in equipos:
            puertos = pendientes.get(int(equipo["id"]))
            # Sin su ficha no se sabe que tipo de equipo es, ni por tanto que es normal en el.
            if not puertos or "type" not in equipo:
                continue
            riesgos = [r for p in puertos if (r := evaluar(p, equipo["type"], nombre=equipo.get("name"),
                                                           ip=equipo.get("ip")))["severity"] in ("alta", "media")]
            try:
                if riesgos:
                    self._avisar(equipo, riesgos)
                self.repo.avisado(equipo["id"], puertos)
            except Exception:
                log.exception("No se pudo avisar de los puertos de %s; se intentara otra vez", equipo.get("name"))

    def cancelar(self) -> dict:
        self._parar.set()                 # iniciar() lo quita: no afecta a la siguiente
        if self._estado["running"]:
            self._cambiar(cancelled=True)
        return self.estado()

    def detener(self, espera: float = 3.0) -> None:
        self._fin.set()
        hilo = self._hilo
        if hilo is not None:
            hilo.join(espera)

    # -- un solo puerto: «ya lo cerre, compruebalo» ------------------------------
    def comprobar(self, equipo: dict, puerto: int) -> dict:
        """{port, state, answered, fixed}. fixed None = no contesto a nada: no se sabe."""
        inicio = self._now()
        estados, contesta = self._preguntar(equipo, [int(puerto)])
        self._anotar(equipo, estados, visto=inicio, contesta=contesta)
        estado = estados.get(int(puerto), MUDO)
        return {"port": int(puerto), "state": estado, "answered": contesta,
                "fixed": estado != ABIERTO if contesta else None}

    def _preguntar(self, equipo: dict, puertos: list[int]) -> tuple[dict[int, str], bool]:
        """Con paciencia. ¿Tapado o apagado? Antes de decir que esta arreglado se llama a otras puertas.

        CambioDeRed si esa direccion ya no es la suya, antes de llamar o al acabar.
        """
        if r := self._cambio(equipo):
            raise CambioDeRed(r[0])
        ip, inicio = equipo["ip"], self._reloj()
        contesta = lambda estados: any(e != MUDO for e in estados.values())  # noqa: E731
        estados = self._probar(ip, puertos, espera=2.6, insistir=True)
        hay_alguien = contesta(estados)
        if not hay_alguien and contesta(self._probar(ip, [80, 443, 445, 22, 9])):
            # Muchas camaras se reinician al cambiar un ajuste: quiza estaba arrancando.
            hay_alguien, estados = True, self._probar(ip, puertos, espera=2.6, insistir=True)
        if r := self._cambio(equipo):
            raise CambioDeRed(r[0])
        if self._reloj() - inicio > _Guardia.DORMIDA:
            raise CambioDeRed("Esta PC se suspendió a mitad.")
        return estados, hay_alguien

    # -- tareas periodicas ---------------------------------------------------------
    def repasar(self) -> int:
        """Apunta lo que vio la identificacion y vuelve a preguntar por lo que dejo de ver.

        Que un puerto falte en un sondeo no prueba que se cerrara: pudo perderse
        el paquete. Asi un arreglo de verdad se da por bueno solo, y uno falso no.
        Solo se pregunta por los puertos que la identificacion mira y a los
        equipos que alguien registro o reviso, en una red revisada a mano: los
        demas quedan como estaban hasta que alguien los revise.
        """
        if not self._repasando.acquire(blocking=False):
            return 0
        try:
            return self._repasar()
        finally:
            self._repasando.release()

    def _repasar(self) -> int:
        from .identity_service import COMMON_PORTS
        vistos = self._identificado()
        self._reintentar_avisos()
        a_mano, redes, registro = self.repo.a_mano(), self.repo.redes(), self.repo.registro()
        preguntados = 0
        for equipo in self._objetivos(None)[0]:
            i, ahora = int(equipo["id"]), self._now()
            if not (equipo.get("registered") or i in a_mano) or equipo.get("network") not in redes:
                continue
            # Lo que la identificacion si vio lleva ya su fecha: lo anterior a ella es lo que echo en falta.
            # Y una fecha del futuro la dejo un reloj adelantado: no dice nada.
            dudosos = [p for p, f in registro.get(i, {}).items() if f["state"] == ABIERTO and p in COMMON_PORTS
                       and i in vistos and not vistos[i] <= parse_iso(f["last_checked"]) <= ahora]
            callado = self._callados.get(i)
            if not dudosos or not ip_de_casa(equipo["ip"]) or (
                    callado and timedelta(0) <= ahora - callado < self.CALLADO):
                continue
            if self._fin.is_set() or self._turno.locked():
                break                     # hay alguien esperando una revision: esto puede ir despues
            try:
                estados, contesta = self._preguntar(equipo, dudosos)
            except CambioDeRed as exc:
                log.info("Repaso de puertos detenido: %s", exc)
                break
            preguntados += 1
            if not contesta:
                self._callados[i] = ahora
            self._anotar(equipo, estados, visto=ahora, contesta=contesta)
        return preguntados

    def _reintentar_avisos(self) -> None:
        pendientes = list(self.repo.por_avisar())
        if pendientes:
            si, no = self._objetivos(pendientes)
            self._dar_avisos([*si, *({"id": n["device_id"], **n} for n in no)])

    def red_revisada(self) -> bool:
        """¿Alguien hizo ya una revision a mano en la red de ahora?"""
        redes = self.repo.redes()
        return any(e.get("network") in redes for e in self._objetivos(None)[0])

    def cubiertos(self) -> list[int]:
        """A quien mira la automatica: los equipos que su dueño registro a mano, y solo en
        una red donde ya hizo una revision. El portatil tambien se conecta a la de un cafe
        o la universidad, y mirar a todo el que aparezca seria pesado. Lo demas, a mano.
        """
        redes = self.repo.redes()
        return [int(e["id"]) for e in self._objetivos(None)[0] if e.get("registered") and e.get("network") in redes]

    def semanal(self) -> bool:
        """Revisa lo que cubre la automatica y ya le toca, si esta encendida."""
        if not self._automatica():
            return False
        proximas, ahora = self.repo.proximas(), self._now()

        def toca(i: int) -> bool:
            cuando = proximas.get(i)
            # Mas de una semana por delante: lo apunto un reloj adelantado.
            return cuando is None or cuando <= ahora or cuando - ahora > self.SEMANA + self.MANANA
        ids = [i for i in self.cubiertos() if toca(i)]
        try:
            return bool(ids and self.iniciar(ids, a_mano=False)["total"])
        except RevisionEnMarcha:
            return False
