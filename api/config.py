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
    port: int = 8080
    scan_interval: int = 30
    online_ttl: int = 90
    scan_timeout: float = 3.0
    auto_scan: bool = True
    retention_days: int = 30
    metrics_retention_days: int = 7
    health_interval: int = 60
    auth_required: bool = True
    db_path: str = field(default_factory=lambda: str(apppaths.db_path()))
    log_dir: str = field(default_factory=lambda: str(apppaths.log_dir()))
    dashboard_dir: str = field(default_factory=lambda: str(apppaths.dashboard_dir()))

    @classmethod
    def load(cls) -> "Config":
        cfg = configparser.ConfigParser()
        if CONFIG_FILE.exists():
            cfg.read(CONFIG_FILE, encoding="utf-8")
        for sec in ("server", "scan"):
            if not cfg.has_section(sec):
                cfg.add_section(sec)

        def as_bool(v) -> bool:
            return str(v).strip().lower() in ("1", "true", "yes", "on", "si")

        return cls(
            host=str(_get(cfg, "server", "host", "127.0.0.1")).strip() or "127.0.0.1",
            port=_as_int(_get(cfg, "server", "port", 8080),
                         key="server.port", default=8080, minimum=1, maximum=65535),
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
            health_interval=_as_int(_get(cfg, "scan", "health_interval", 60),
                                    key="scan.health_interval", default=60,
                                    minimum=15, maximum=86400),
            auth_required=as_bool(_get(cfg, "server", "auth_required", "true")),
            db_path=_get(cfg, "server", "db_path", str(apppaths.db_path())),
            log_dir=_get(cfg, "server", "log_dir", str(apppaths.log_dir())),
            dashboard_dir=str(apppaths.dashboard_dir()),
        )

    @property
    def exposed_on_lan(self) -> bool:
        return self.host not in ("127.0.0.1", "localhost", "::1")
