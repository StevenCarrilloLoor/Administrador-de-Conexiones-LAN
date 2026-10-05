"""Configuracion de la aplicacion.

Prioridad: variables de entorno (LANMGR_*) > config.ini > valores por defecto.
Las rutas se resuelven via apppaths para funcionar igual como codigo fuente
(`python main.py`) y como ejecutable empaquetado (AdministradorLAN.exe).
"""
from __future__ import annotations

import configparser
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# apppaths es un modulo de nivel raiz; garantizar que la raiz este en sys.path.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import apppaths  # noqa: E402

CONFIG_FILE = apppaths.config_file()
DEFAULT_PORT = 18765


def _get(cfg, section, key, fallback):
    env_key = f"LANMGR_{key.upper()}"
    if env_key in os.environ:
        return os.environ[env_key]
    if cfg.has_option(section, key):
        return cfg.get(section, key)
    return fallback


def _received(key: str, value) -> str:
    """Texto "(valor recibido: ..., en ...)" comun a todos los errores.

    Dice DONDE corregirlo: una variable de entorno gana al archivo, asi que
    mandar a revisar config.ini cuando el valor malo viene de LANMGR_* hace
    perder el tiempo. `key` es "seccion.clave" y la variable se forma solo con
    la clave (ver `_get`).
    """
    env_key = f"LANMGR_{key.rsplit('.', 1)[-1].upper()}"
    origin = (f"la variable de entorno {env_key}" if env_key in os.environ
              else "config.ini")
    text = f"(valor recibido: {value!r}, en {origin})."
    raw = str(value)
    # configparser NO quita los comentarios que van detras de un valor: en
    # `auth_required = true ; no tocar` el valor es la linea entera. Es el
    # descuido mas habitual, asi que el error lo explica.
    if ";" in raw or "#" in raw:
        text += (" Si lo que sigue a ';' o '#' es un comentario, ponlo en su "
                 "propia linea: detras de un valor no se admite.")
    # Una linea que empieza con espacios se lee como continuacion de la anterior.
    if "\n" in raw:
        text += (" El valor ocupa varias lineas: una linea que empieza con "
                 "espacios se toma como continuacion de la anterior.")
    return text


def _as_int(value, *, key: str, default: int, minimum: int, maximum: int) -> int:
    """Convierte y ACOTA un entero de configuracion.

    Un valor fuera de rango (scan_interval=0 saturaria la red; port=99999 no
    existe) se corrige al limite mas cercano en vez de romper el arranque; un
    valor no numerico si es un error explicito y comprensible.
    """
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"'{key}' debe ser un numero entero {_received(key, value)}"
        ) from exc
    return max(minimum, min(maximum, number))


def _as_float(value, *, key: str, minimum: float, maximum: float) -> float:
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"'{key}' debe ser un numero {_received(key, value)}"
        ) from exc
    return max(minimum, min(maximum, number))


# Respuestas admitidas en un booleano, ya en minusculas y sin tildes (ver _as_bool).
_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "si"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _as_bool(value, *, key: str) -> bool:
    """Booleano ESTRICTO: lo que no se reconoce es un error, nunca un `False`.

    Antes habia una lista de verdaderos y TODO lo demas valia False sin avisar.
    En `auth_required` eso es fallar abierto: `sí` (con tilde, la grafia
    correcta), `true ; no tocar`, un valor vacio o LANMGR_AUTH_REQUIRED vacia
    dejaban el panel y la API sin contraseña, y en `auto_scan` apagaban el
    escaneo. Ahora se comparan dos listas cerradas y cualquier otra cosa aborta
    el arranque con el mismo tipo de mensaje que un entero mal escrito.

    Se comparan sin distinguir mayusculas ni tildes: "Sí", "SI" y "sí" son la
    misma respuesta.
    """
    text = unicodedata.normalize("NFKD", str(value).strip().casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ValueError(
        f"'{key}' debe ser true o false {_received(key, value)}"
    )


# Una direccion IP (v4 o v6, con zona) o un nombre de equipo: sin espacios,
# comillas ni signos de comentario.
_HOST_RE = re.compile(r"[A-Za-z0-9._:%\-]+")


def _as_host(value, *, key: str) -> str:
    """Direccion de escucha. Vacia = solo esta PC (el valor mas prudente).

    `host = 0.0.0.0 ; LAN` se aceptaba entero, comentario incluido. Ese texto no
    es una direccion (socket.getaddrinfo lo rechaza con "getaddrinfo failed"),
    asi que el fallo aparecia mas tarde, al enlazar, y sin mencionar config.ini.
    """
    text = str(value).strip()
    if not text:
        return "127.0.0.1"
    if not _HOST_RE.fullmatch(text):
        raise ValueError(
            f"'{key}' debe ser una direccion IP o un nombre de equipo, sin "
            f"espacios ni comillas {_received(key, value)}"
        )
    return text


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    scan_interval: int = 30
    online_ttl: int = 90
    scan_timeout: float = 3.0
    auto_scan: bool = True
    retention_days: int = 30
    metrics_retention_days: int = 7
    # Presencia y salud agregadas por dia (barra de 30/90 dias): una fila por
    # equipo y dia, asi que puede guardarse mucho mas tiempo que el detalle.
    daily_retention_days: int = 400
    health_interval: int = 60
    # Histeresis del aviso "equipo vigilado caido" (ver ScannerService).
    down_grace: int = 180
    down_rearm: int = 600
    routed_subnets: str = ""
    routed_interface: str = "auto"
    auth_required: bool = True
    db_path: str = field(default_factory=lambda: str(apppaths.db_path()))
    log_dir: str = field(default_factory=lambda: str(apppaths.log_dir()))
    dashboard_dir: str = field(default_factory=lambda: str(apppaths.dashboard_dir()))

    @classmethod
    def load(cls) -> "Config":
        # `interpolation=None`: por defecto configparser trata '%' como sintaxis y
        # revienta con InterpolationSyntaxError ante un valor tan normal como una
        # ruta con '%APPDATA%' o una carpeta llamada '100% datos'. Aqui no se usa
        # interpolacion en ningun sitio, asi que se desactiva y el '%' es literal.
        cfg = configparser.ConfigParser(interpolation=None)
        if CONFIG_FILE.exists():
            cfg.read(CONFIG_FILE, encoding="utf-8")
        for sec in ("server", "scan"):
            if not cfg.has_section(sec):
                cfg.add_section(sec)

        return cls(
            host=_as_host(_get(cfg, "server", "host", "127.0.0.1"), key="server.host"),
            port=_as_int(_get(cfg, "server", "port", DEFAULT_PORT),
                         key="server.port", default=DEFAULT_PORT, minimum=1, maximum=65535),
            scan_interval=_as_int(_get(cfg, "scan", "interval", 30),
                                  key="scan.interval", default=30, minimum=5, maximum=86400),
            online_ttl=_as_int(_get(cfg, "scan", "online_ttl", 90),
                               key="scan.online_ttl", default=90, minimum=10, maximum=86400),
            scan_timeout=_as_float(_get(cfg, "scan", "timeout", 3.0),
                                   key="scan.timeout", minimum=0.5, maximum=60.0),
            auto_scan=_as_bool(_get(cfg, "scan", "auto_scan", "true"),
                               key="scan.auto_scan"),
            retention_days=_as_int(_get(cfg, "scan", "retention_days", 30),
                                   key="scan.retention_days", default=30, minimum=1, maximum=3650),
            metrics_retention_days=_as_int(
                _get(cfg, "scan", "metrics_retention_days", 7),
                key="scan.metrics_retention_days", default=7, minimum=1, maximum=365),
            daily_retention_days=_as_int(
                _get(cfg, "scan", "daily_retention_days", 400),
                key="scan.daily_retention_days", default=400, minimum=30, maximum=3650),
            health_interval=_as_int(_get(cfg, "scan", "health_interval", 60),
                                    key="scan.health_interval", default=60,
                                    minimum=15, maximum=86400),
            down_grace=_as_int(_get(cfg, "scan", "down_grace", 180),
                               key="scan.down_grace", default=180, minimum=0, maximum=3600),
            down_rearm=_as_int(_get(cfg, "scan", "down_rearm", 600),
                               key="scan.down_rearm", default=600, minimum=0, maximum=86400),
            routed_subnets=str(
                _get(cfg, "scan", "routed_subnets", "")
            ).strip(),
            routed_interface=str(
                _get(cfg, "scan", "routed_interface", "auto")
            ).strip() or "auto",
            auth_required=_as_bool(_get(cfg, "server", "auth_required", "true"),
                                   key="server.auth_required"),
            db_path=_get(cfg, "server", "db_path", str(apppaths.db_path())),
            log_dir=_get(cfg, "server", "log_dir", str(apppaths.log_dir())),
            dashboard_dir=str(apppaths.dashboard_dir()),
        )

    @property
    def exposed_on_lan(self) -> bool:
        return self.host not in ("127.0.0.1", "localhost", "::1")

    @classmethod
    def save_routed_interface(cls, value: str) -> None:
        """Guarda la interfaz elegida CONSERVANDO el resto del archivo.

        Reescribir el archivo con `ConfigParser.write()` borraba todos los
        comentarios, incluidas las explicaciones que trae la plantilla y las notas
        que el usuario hubiera dejado: al cambiar un desplegable del panel, el
        `config.ini` se quedaba pelado. Por eso se edita la LINEA concreta y se
        deja intacto todo lo demas.
        """
        limpio = str(value).strip() or "auto"
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)

        lineas: list[str] = []
        if CONFIG_FILE.exists():
            lineas = CONFIG_FILE.read_text(encoding="utf-8").splitlines()

        seccion = None
        indice_clave = None
        fin_de_scan = None
        for numero, linea in enumerate(lineas):
            desnuda = linea.strip()
            if desnuda.startswith("[") and desnuda.endswith("]"):
                if seccion == "scan" and fin_de_scan is None:
                    fin_de_scan = numero
                seccion = desnuda[1:-1].strip().lower()
                continue
            # Un comentario que contenga la clave no es la clave.
            if desnuda.startswith((";", "#")) or "=" not in desnuda:
                continue
            if seccion == "scan" and desnuda.split("=", 1)[0].strip().lower() == "routed_interface":
                indice_clave = numero

        if indice_clave is not None:
            lineas[indice_clave] = f"routed_interface = {limpio}"
        elif seccion is not None or lineas:
            nueva = f"routed_interface = {limpio}"
            if fin_de_scan is not None:
                lineas.insert(fin_de_scan, nueva)
            elif any(l.strip().lower() == "[scan]" for l in lineas):
                lineas.append(nueva)
            else:
                if lineas and lineas[-1].strip():
                    lineas.append("")
                lineas.extend(["[scan]", nueva])
        else:
            lineas = ["[scan]", f"routed_interface = {limpio}"]

        temp = CONFIG_FILE.with_suffix(CONFIG_FILE.suffix + ".tmp")
        temp.write_text(chr(10).join(lineas) + chr(10), encoding="utf-8")
        temp.replace(CONFIG_FILE)
