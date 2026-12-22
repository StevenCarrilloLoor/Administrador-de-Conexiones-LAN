"""Configuracion de la aplicacion.

Prioridad: variables de entorno (LANMGR_*) > config.ini > valores por defecto.
Las rutas se resuelven via apppaths para funcionar igual como codigo fuente
(`python main.py`) y como ejecutable empaquetado (AdministradorLAN.exe).
"""
from __future__ import annotations

import codecs
import configparser
import logging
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

log = logging.getLogger("lanmanager.config")

CONFIG_FILE = apppaths.config_file()
DEFAULT_PORT = 18765


class ConfigError(ValueError):
    """Un valor de config.ini (o de una variable LANMGR_*) no es valido.

    Hereda de ValueError para no cambiar a quien ya lo capturaba asi, pero deja
    distinguir "el usuario escribio algo mal" de un fallo inesperado del
    programa: main.py y el lanzador solo presentan como problema de
    configuracion lo que es de esta clase; lo demas se muestra con su traza.
    """


# Un comentario escrito DETRAS de un valor (`db_path = D:\lan.db ; mi base`):
# configparser no los quita y acabaria formando parte del valor.
_COMENTARIO_EN_LINEA = re.compile(r"\s[;#]")


def _sin_comentario(value, *, key: str) -> str:
    """Devuelve el valor sin espacios a los lados o rechaza un comentario en linea.

    Para claves de texto libre (rutas, nombre de interfaz): una ruta o un nombre
    de interfaz de Windows no llevan " ;" ni " #", asi que su presencia es casi
    siempre un comentario que se habria colado en el valor sin avisar.
    """
    text = str(value).strip()
    if _COMENTARIO_EN_LINEA.search(text):
        raise ConfigError(
            f"'{key}' parece llevar un comentario en la misma linea ({text!r}). "
            "Escribe los comentarios en su propia linea, empezando por ';' o '#'."
        )
    return text


def _read_config_text() -> tuple[str, bool]:
    """Texto de config.ini y si empezaba por BOM; ("", False) si no existe.

    Se decodifica como utf-8-sig. El Bloc de notas antiguo y `Out-File` /
    `Set-Content -Encoding utf8` de PowerShell 5.1 anteponen un BOM invisible;
    leido como "utf-8" a secas quedaba pegado a la primera linea y configparser
    decia que el archivo "no tiene cabeceras de seccion" citando una linea que,
    a la vista, era una cabecera correcta.
    """
    if not CONFIG_FILE.exists():
        return "", False
    try:
        data = CONFIG_FILE.read_bytes()
    except OSError as exc:
        raise ConfigError(f"No se pudo leer {CONFIG_FILE.name}: {exc}") from exc
    consejo = "Abrelo con el Bloc de notas y guardalo con codificacion UTF-8."
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"{CONFIG_FILE.name} no esta guardado en UTF-8 (byte {exc.start}). {consejo}"
        ) from exc
    if "\x00" in text:
        # UTF-16 sin BOM: cada letra va seguida de un byte nulo, que es UTF-8
        # valido pero no es texto. Sin esto configparser se queja de lineas
        # sueltas con un caracter invisible, que no orienta a nadie.
        raise ConfigError(
            f"{CONFIG_FILE.name} no esta guardado en UTF-8 (parece UTF-16). {consejo}"
        )
    # Saltos de linea uniformes, como los deja el modo texto al leer.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, data.startswith(codecs.BOM_UTF8)


def _parse_error(exc: configparser.Error, text: str) -> str:
    """Traduce un error de configparser a una frase que diga que linea tocar."""
    name = CONFIG_FILE.name
    lines = text.split("\n")

    def quoted(lineno) -> str:
        try:
            return repr(lines[int(lineno) - 1].strip())
        except (IndexError, TypeError, ValueError):
            return "?"

    lineno = getattr(exc, "lineno", None)
    if isinstance(exc, configparser.DuplicateOptionError):
        return (f"{name}: la clave '{exc.option}' esta repetida en la seccion "
                f"[{exc.section}] (linea {lineno}). Deja una sola.")
    if isinstance(exc, configparser.DuplicateSectionError):
        return (f"{name}: la seccion [{exc.section}] aparece mas de una vez "
                f"(linea {lineno}). Junta sus claves bajo una sola cabecera.")
    if isinstance(exc, configparser.MissingSectionHeaderError):
        return (f"{name}: la linea {lineno} ({quoted(lineno)}) esta antes de la "
                "primera seccion. Cada ajuste va debajo de [server] o de [scan].")
    if isinstance(exc, configparser.ParsingError):
        numbers = [item[0] for item in getattr(exc, "errors", []) if item][:3]
        if numbers:
            detail = "; ".join(f"linea {n}: {quoted(n)}" for n in numbers)
            return (f"{name}: hay lineas que no se entienden ({detail}). "
                    "Cada ajuste se escribe como clave = valor.")
    return f"{name} no se pudo leer: {exc}"


def _load_parser(text: str | None = None) -> configparser.ConfigParser:
    """Lee config.ini y devuelve un parser con las secciones en minusculas.

    configparser distingue mayusculas en el nombre de la seccion: `[Server]` y
    `[Scan]` se ignoraban sin aviso (valian los valores por defecto), mientras
    que `save_routed_interface` si reconocia `[Scan]` y guardaba ahi una
    interfaz que luego nadie leia. Sus errores (clave o seccion repetida, linea
    suelta) no son ValueError y salian como traza cruda; aqui se convierten.

    Con `text` se lee ese texto en lugar del archivo: `save_routed_interface`
    comprueba asi lo que va a escribir antes de sustituir config.ini.
    """
    # `interpolation=None`: por defecto configparser trata '%' como sintaxis y
    # revienta con InterpolationSyntaxError ante un valor tan normal como una
    # ruta con '%APPDATA%' o una carpeta llamada '100% datos'. Aqui no se usa
    # interpolacion en ningun sitio, asi que se desactiva y el '%' es literal.
    cfg = configparser.ConfigParser(interpolation=None)
    if text is None:
        text, _ = _read_config_text()
    raw = configparser.ConfigParser(interpolation=None)
    try:
        raw.read_string(text, source=CONFIG_FILE.name)
    except configparser.Error as exc:
        raise ConfigError(_parse_error(exc, text)) from exc
    for option, value in raw.defaults().items():
        cfg[configparser.DEFAULTSECT][option] = value
    for name in raw.sections():
        section = name.strip().lower()
        if cfg.has_section(section):
            raise ConfigError(
                f"{CONFIG_FILE.name}: la seccion [{section}] aparece mas de una "
                f"vez (una de ellas escrita [{name}]). Junta sus claves bajo una "
                "sola cabecera."
            )
        cfg.add_section(section)
        for option, value in raw.items(name):
            cfg.set(section, option, value)
    for section in ("server", "scan"):
        if not cfg.has_section(section):
            cfg.add_section(section)
    return cfg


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
        raise ConfigError(
            f"'{key}' debe ser un numero entero {_received(key, value)}"
        ) from exc
    return max(minimum, min(maximum, number))


def _as_float(value, *, key: str, minimum: float, maximum: float) -> float:
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ConfigError(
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
    raise ConfigError(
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
        raise ConfigError(
            f"'{key}' debe ser una direccion IP o un nombre de equipo, sin "
            f"espacios ni comillas {_received(key, value)}"
        )
    return text


def url_host(host: str) -> str:
    """Direccion lista para ir en una URL: una IPv6 literal, entre corchetes.

    `_as_host` admite IPv6 (`::1`, `fe80::1%12`), pero `http://::1:18765/` no es
    una URL: el navegador no la abre y urlsplit no sabe sacar el puerto. Hay
    que escribir `http://[::1]:18765/` (RFC 3986). Un nombre de equipo o una
    IPv4 nunca llevan ':', asi que se devuelven tal cual.
    """
    text = str(host or "").strip().strip("[]")
    return f"[{text}]" if ":" in text else text


# %VARIABLE% al estilo de Windows. Solo se sustituye si la variable existe, asi
# que un '%' suelto ("100% datos") sigue siendo literal.
_ENV_REF = re.compile(r"%([A-Za-z_][A-Za-z0-9_()]*)%")


def _as_path(value) -> str:
    """Ruta de datos lista para usar: %VARIABLES% resueltas y nunca relativa.

    Una ruta relativa (`db_path = data/lanmanager.db`, el ejemplo de la
    plantilla) dependia del directorio de trabajo: lanzada desde una tarea
    programada o un acceso directo con otro "Iniciar en", SQLite no podia abrir
    el archivo o, peor, creaba una base nueva y vacia en otra carpeta. Ahora
    cuelga de la carpeta de la aplicacion (junto al .exe o la raiz del proyecto).
    """
    text = _ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(0)),
                        str(value).strip())
    if Path(text).is_absolute():
        return text
    return os.path.normpath(apppaths.app_dir() / text)


def _default_path(factory, *, key: str) -> str:
    """Ruta por defecto que da apppaths, que crea su carpeta junto a la app.

    Si esa carpeta no admite escritura (la app copiada a una ubicacion
    protegida o de solo lectura) el OSError no es ValueError: en `python main.py`
    salia como traza, antes de que existiera ningun registro donde mirarlo.
    """
    try:
        return str(factory())
    except OSError as exc:
        raise ConfigError(
            f"No se pudo crear la carpeta por defecto de '{key}' junto a la "
            f"aplicacion ({exc}). Mueve el programa a una carpeta en la que "
            f"puedas escribir, o indica '{key}' en config.ini."
        ) from exc


def _ensure_db_folder(db_path: str) -> None:
    """Crea la carpeta de la base si falta: SQLite no lo hace y respondia
    "unable to open database file" sin decir que faltaba el directorio."""
    key = "server.db_path"
    path = Path(db_path)
    try:
        if path.is_dir():
            raise ConfigError(
                f"'{key}' debe ser un archivo, no una carpeta {_received(key, db_path)}"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(
            f"'{key}': no se pudo crear la carpeta {str(path.parent)!r} ({exc})."
        ) from exc


def _check_routed_subnets(value: str) -> None:
    """Valida scan.routed_subnets al cargar la configuracion.

    Antes el error (por ejemplo `10.1.1.0/24` sin `@gateway`) saltaba en
    create_app, con la aplicacion a medio montar y fuera del aviso de "ERROR de
    configuracion" de main.py.
    """
    if not value:
        return
    # Import diferido: sin redes enrutadas no hace falta cargar ese modulo.
    from agent.routed_presence import parse_routed_subnets
    key = "scan.routed_subnets"
    try:
        parse_routed_subnets(value)
    except ValueError as exc:
        raise ConfigError(
            f"'{key}' no es valido: {exc} {_received(key, value)}"
        ) from exc


# Un equipo se vuelve a ver, como pronto, en la busqueda siguiente: con menos espera
# que eso, todo el que sigue encendido saldria «sin conexion» entre dos busquedas (y
# se le soltarian los bloqueos). El margen es lo que puede tardar la propia busqueda.
MARGEN_BUSQUEDA = 30


def espera_minima(scan_interval: int) -> int:
    return scan_interval + MARGEN_BUSQUEDA


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    scan_interval: int = 30
    online_ttl: int = 90
    scan_timeout: float = 3.0
    auto_scan: bool = True
    # Escucha PASIVA de DHCP (lo que cada equipo dice de si mismo al conectarse).
    # No envia nada, pero escucha la red de forma continua: nace apagada.
    passive_dhcp: bool = False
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
    # Copias diarias de la base que se conservan en backups\ (0 = sin copias).
    backup_keep: int = 7
    db_path: str = field(default_factory=lambda: str(apppaths.db_path()))
    log_dir: str = field(default_factory=lambda: str(apppaths.log_dir()))
    dashboard_dir: str = field(default_factory=lambda: str(apppaths.dashboard_dir()))

    @classmethod
    def load(cls) -> "Config":
        """Carga la configuracion o lanza ConfigError con un mensaje para el usuario.

        Todo lo que puede estar mal escrito se comprueba AQUI, para que main.py
        y el lanzador del .exe lo muestren como un error de configuracion y no
        como una traza a mitad del arranque.
        """
        cfg = _load_parser()

        # Vacio = ruta por defecto. Solo entonces se pide a apppaths, que crea
        # su carpeta: con una ruta propia no se deja un `data` vacio de recuerdo.
        raw_db = _sin_comentario(_get(cfg, "server", "db_path", ""), key="server.db_path")
        db_path = (_as_path(raw_db) if raw_db
                   else _default_path(apppaths.db_path, key="server.db_path"))
        _ensure_db_folder(db_path)
        raw_logs = _sin_comentario(_get(cfg, "server", "log_dir", ""), key="server.log_dir")
        log_dir = (_as_path(raw_logs) if raw_logs
                   else _default_path(apppaths.log_dir, key="server.log_dir"))

        routed_subnets = str(_get(cfg, "scan", "routed_subnets", "")).strip()
        _check_routed_subnets(routed_subnets)

        scan_interval = _as_int(_get(cfg, "scan", "interval", 30),
                                key="scan.interval", default=30, minimum=5, maximum=86400)
        online_ttl = _as_int(_get(cfg, "scan", "online_ttl", 90),
                             key="scan.online_ttl", default=90, minimum=35, maximum=86400)
        if online_ttl < espera_minima(scan_interval):
            log.warning("scan.online_ttl = %d es menos de lo que se tarda en volver a mirar (interval = %d): "
                        "se usa %d", online_ttl, scan_interval, espera_minima(scan_interval))
            online_ttl = espera_minima(scan_interval)

        return cls(
            host=_as_host(_get(cfg, "server", "host", "127.0.0.1"), key="server.host"),
            port=_as_int(_get(cfg, "server", "port", DEFAULT_PORT),
                         key="server.port", default=DEFAULT_PORT, minimum=1, maximum=65535),
            scan_interval=scan_interval,
            online_ttl=online_ttl,
            scan_timeout=_as_float(_get(cfg, "scan", "timeout", 3.0),
                                   key="scan.timeout", minimum=0.5, maximum=60.0),
            auto_scan=_as_bool(_get(cfg, "scan", "auto_scan", "true"),
                               key="scan.auto_scan"),
            passive_dhcp=_as_bool(_get(cfg, "scan", "passive_dhcp", "false"),
                                  key="scan.passive_dhcp"),
            retention_days=_as_int(_get(cfg, "scan", "retention_days", 30),
                                   key="scan.retention_days", default=30, minimum=1, maximum=3650),
            metrics_retention_days=_as_int(
                _get(cfg, "scan", "metrics_retention_days", 7),
                key="scan.metrics_retention_days", default=7, minimum=1, maximum=365),
            daily_retention_days=_as_int(
                _get(cfg, "scan", "daily_retention_days", 400),
                key="scan.daily_retention_days", default=400, minimum=30, maximum=3650),
            backup_keep=_as_int(
                _get(cfg, "server", "backup_keep", 7),
                key="server.backup_keep", default=7, minimum=0, maximum=365),
            health_interval=_as_int(_get(cfg, "scan", "health_interval", 60),
                                    key="scan.health_interval", default=60,
                                    minimum=15, maximum=86400),
            down_grace=_as_int(_get(cfg, "scan", "down_grace", 180),
                               key="scan.down_grace", default=180, minimum=0, maximum=3600),
            down_rearm=_as_int(_get(cfg, "scan", "down_rearm", 600),
                               key="scan.down_rearm", default=600, minimum=0, maximum=86400),
            routed_subnets=routed_subnets,
            routed_interface=_sin_comentario(
                _get(cfg, "scan", "routed_interface", "auto"), key="scan.routed_interface",
            ) or "auto",
            auth_required=_as_bool(_get(cfg, "server", "auth_required", "true"),
                                   key="server.auth_required"),
            db_path=db_path,
            log_dir=log_dir,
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
        nuevo, tenia_bom = cls._routed_interface_text(value)
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = CONFIG_FILE.with_suffix(CONFIG_FILE.suffix + ".tmp")
        # Se respeta el BOM si el archivo lo traia: es lo que el editor del
        # usuario espera encontrar al volver a abrirlo.
        temp.write_text(nuevo, encoding="utf-8-sig" if tenia_bom else "utf-8")
        temp.replace(CONFIG_FILE)

    @classmethod
    def check_routed_interface(cls, value: str) -> None:
        """Lanza ConfigError si guardar `value` dejaria config.ini sin cargar.

        No escribe nada. PUT /api/network/routed-interface lo usa ANTES de
        aplicar la interfaz: si no, con un config.ini que ya no se podia
        guardar respondia 400 pero la interfaz nueva quedaba aplicada en memoria
        (y el panel la mostraba como activa) hasta el siguiente arranque.
        """
        cls._routed_interface_text(value)

    @classmethod
    def _routed_interface_text(cls, value: str) -> tuple[str, bool]:
        """Texto de config.ini con la interfaz cambiada, ya comprobado, y si
        el archivo llevaba BOM. Lanza ConfigError si no se podria leer."""
        limpio = str(value).strip() or "auto"
        # La misma regla que aplica load() a esta clave: lo que no podria leer
        # al arrancar tampoco se escribe.
        _sin_comentario(limpio, key="scan.routed_interface")
        # Misma lectura que load(): con BOM, la primera cabecera llegaba como
        # BOM + "[scan]", no se reconocia y se añadia una seccion [scan] repetida.
        texto, tenia_bom = _read_config_text()
        nuevo = cls._con_linea(texto, "scan", "routed_interface", limpio)
        # Antes de sustituir el archivo, el texto nuevo se lee con el mismo
        # cargador que Config.load y se comprueba que [scan] da la interfaz
        # pedida. Si no, no se escribe nada: un config.ini que no carga impide
        # abrir la aplicacion, y es mejor un error ahora, con el archivo intacto.
        try:
            comprobado = _load_parser(nuevo)
        except ConfigError as exc:
            raise ConfigError(
                f"No se guardo la interfaz: {CONFIG_FILE.name} quedaria sin poder "
                f"leerse ({exc}). El archivo no se ha modificado; corrigelo a mano "
                "y vuelve a intentarlo."
            ) from exc
        if comprobado.get("scan", "routed_interface", fallback=None) != limpio:
            raise ConfigError(
                f"No se guardo la interfaz: con el cambio, {CONFIG_FILE.name} no "
                f"leeria 'routed_interface = {limpio}' en la seccion [scan] (una "
                "linea que empieza con espacios se toma como continuacion de la "
                "anterior). El archivo no se ha modificado; revisa esa seccion a mano."
            )
        return nuevo, tenia_bom

    @classmethod
    def save_values(cls, cambios: dict[tuple[str, str], str]) -> None:
        """Guarda varias claves en config.ini conservando comentarios y notas.

        Todo o nada: el texto nuevo se lee con el cargador del arranque ANTES de
        sustituir el archivo. Un ajuste desde el panel no puede dejar la app sin
        poder abrirse.
        """
        texto, tenia_bom = _read_config_text()
        for (seccion, clave), valor in cambios.items():
            limpio = str(valor).strip()
            _sin_comentario(limpio, key=f"{seccion}.{clave}")
            texto = cls._con_linea(texto, seccion, clave, limpio)
        try:
            leido = _load_parser(texto)
        except ConfigError as exc:
            raise ConfigError(f"No se guardó: {CONFIG_FILE.name} quedaría sin poder leerse ({exc}). "
                              "El archivo no se ha modificado.") from exc
        for (seccion, clave), valor in cambios.items():
            if leido.get(seccion, clave, fallback=None) != str(valor).strip():
                raise ConfigError(f"No se guardó «{clave}»: revisa a mano la sección [{seccion}] de "
                                  f"{CONFIG_FILE.name}. El archivo no se ha modificado.")
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = CONFIG_FILE.with_suffix(CONFIG_FILE.suffix + ".tmp")
        temp.write_text(texto, encoding="utf-8-sig" if tenia_bom else "utf-8")
        temp.replace(CONFIG_FILE)

    @staticmethod
    def _con_linea(texto: str, seccion_: str, clave_: str, valor: str) -> str:
        """`texto` con `clave_ = valor` en su seccion; el resto, intacto."""
        nueva = f"{clave_} = {valor}"
        lineas: list[str] = texto.splitlines()

        seccion = None
        indice_clave = None
        fin_de_seccion = None
        vista = False
        for numero, linea in enumerate(lineas):
            desnuda = linea.strip()
            # Un comentario que contenga la clave no es la clave.
            if not desnuda or desnuda.startswith((";", "#")):
                continue
            # Cabeceras y claves con las MISMAS expresiones que configparser.
            # Antes solo contaba una cabecera terminada en ']' y una clave con
            # '=': "[scan] ; ajustes" o "routed_interface: 12" (validas para
            # configparser) no se veian y se añadia una seccion o una clave
            # repetida que impedia el siguiente arranque.
            cabecera = configparser.ConfigParser.SECTCRE.match(desnuda)
            if cabecera:
                if seccion == seccion_ and fin_de_seccion is None:
                    fin_de_seccion = numero
                seccion = cabecera.group("header").strip().lower()
                if seccion == seccion_:
                    vista = True
                continue
            clave = configparser.ConfigParser.OPTCRE.match(desnuda)
            if (clave and seccion == seccion_
                    and clave.group("option").strip().lower() == clave_):
                indice_clave = numero

        if indice_clave is not None:
            lineas[indice_clave] = nueva
        elif seccion is not None or lineas:
            if fin_de_seccion is not None:
                lineas.insert(fin_de_seccion, nueva)
            elif vista:
                # [scan] ya existe (aunque se escribiera "[ scan ]") y es la ultima
                # seccion: la clave va al final, DENTRO de ella. Compararla como
                # texto literal "[scan]" añadia una seccion repetida que luego
                # hacia abortar el arranque.
                lineas.append(nueva)
            else:
                if lineas and lineas[-1].strip():
                    lineas.append("")
                lineas.extend([f"[{seccion_}]", nueva])
        else:
            lineas = [f"[{seccion_}]", nueva]
        return chr(10).join(lineas) + chr(10)
