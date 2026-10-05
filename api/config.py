"""Configuracion de la aplicacion.

Prioridad: variables de entorno (LANMGR_*) > config.ini > valores por defecto.
Las rutas se resuelven via apppaths para funcionar igual como codigo fuente
(`python main.py`) y como ejecutable empaquetado (AdministradorLAN.exe).
"""
from __future__ import annotations

import configparser
import os
import sys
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
            f"'{key}' debe ser un numero entero (valor recibido: {value!r})."
        ) from exc
    return max(minimum, min(maximum, number))


def _as_float(value, *, key: str, minimum: float, maximum: float) -> float:
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"'{key}' debe ser un numero (valor recibido: {value!r})."
        ) from exc
    return max(minimum, min(maximum, number))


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

        def as_bool(v) -> bool:
            return str(v).strip().lower() in ("1", "true", "yes", "on", "si")

        return cls(
            host=str(_get(cfg, "server", "host", "127.0.0.1")).strip() or "127.0.0.1",
            port=_as_int(_get(cfg, "server", "port", DEFAULT_PORT),
                         key="server.port", default=DEFAULT_PORT, minimum=1, maximum=65535),
            scan_interval=_as_int(_get(cfg, "scan", "interval", 30),
                                  key="scan.interval", default=30, minimum=5, maximum=86400),
            online_ttl=_as_int(_get(cfg, "scan", "online_ttl", 90),
                               key="scan.online_ttl", default=90, minimum=10, maximum=86400),
            scan_timeout=_as_float(_get(cfg, "scan", "timeout", 3.0),
                                   key="scan.timeout", minimum=0.5, maximum=60.0),
            auto_scan=as_bool(_get(cfg, "scan", "auto_scan", "true")),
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
            auth_required=as_bool(_get(cfg, "server", "auth_required", "true")),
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
