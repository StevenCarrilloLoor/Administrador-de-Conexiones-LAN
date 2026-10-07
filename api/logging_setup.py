"""Logging estructurado a archivo (requisito 7.3).

Dos destinos:
  * app.log    -> log general de la aplicacion (rotativo)
  * audit.log  -> auditoria de acciones sensibles (bloqueo/desbloqueo/reglas),
                  con marca de tiempo, en formato clave=valor facil de parsear.
Ambos tambien salen por consola (si hay consola disponible).
"""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

_AUDIT_LOGGER = "lanmanager.audit"
# Marca los handlers que instala ESTE modulo, para no borrar handlers ajenos
# (p. ej. el de launcher.log que agrega el launcher). [B3]
_OWNED = "_lanmgr_owned"


def _is_frozen() -> bool:
    try:
        import apppaths
        return bool(apppaths.is_frozen())
    except Exception:
        return False


def _console_handler(fmt: logging.Formatter):
    """StreamHandler para la salida por consola.

    Devuelve None (sin handler) cuando no hay stream real (en el .exe windowed
    stderr puede ser None) [M5] y tambien cuando la app esta CONGELADA: ahi stdout
    y stderr apuntan a logs\\console.log, y sumar un handler de consola duplicaria
    cada linea de app.log y audit.log en ese archivo, que ademas no rota. app.log y
    audit.log ya conservan todo; console.log queda para Uvicorn y los tracebacks. [EM6]
    """
    if _is_frozen():
        return None
    stream = sys.stderr if sys.stderr is not None else sys.stdout
    if stream is None:
        return None
    h = logging.StreamHandler(stream)
    h.setFormatter(fmt)
    setattr(h, _OWNED, True)
    return h


def _clear_owned(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        if getattr(h, _OWNED, False):
            logger.removeHandler(h)


def setup_logging(log_dir: str, level: int = logging.INFO) -> None:
    d = Path(log_dir)
    d.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    root = logging.getLogger("lanmanager")
    root.setLevel(level)
    _clear_owned(root)  # NO borra handlers de terceros (launcher.log)

    app_file = RotatingFileHandler(d / "app.log", maxBytes=2_000_000,
                                   backupCount=5, encoding="utf-8")
    app_file.setFormatter(fmt)
    setattr(app_file, _OWNED, True)
    root.addHandler(app_file)

    console = _console_handler(fmt)
    if console is not None:
        root.addHandler(console)

    # Auditoria: archivo dedicado, no propaga al root para no duplicar
    audit = logging.getLogger(_AUDIT_LOGGER)
    audit.setLevel(logging.INFO)
    audit.propagate = False
    _clear_owned(audit)
    audit_file = RotatingFileHandler(d / "audit.log", maxBytes=2_000_000,
                                     backupCount=10, encoding="utf-8")
    audit_file.setFormatter(logging.Formatter("%(message)s"))
    setattr(audit_file, _OWNED, True)
    audit.addHandler(audit_file)
    ac = _console_handler(logging.Formatter("%(message)s"))
    if ac is not None:
        audit.addHandler(ac)


# Un valor que contenga espacios, "=", comillas o caracteres de control (salto de
# linea incluido) va entre comillas: sin ellas un nombre con "\n" partia la
# entrada en dos lineas y desde el login publico se podia escribir una linea
# "ts=... action=..." falsa; y "Camara de la sala group=x" ya era ambiguo.
_NEEDS_QUOTES = re.compile(r'[\s="\x00-\x1f\x7f-\x9f\ud800-\udfff]')
# json.dumps(ensure_ascii=False) escapa \x00-\x1f, pero deja tal cual DEL, los
# controles C1 (\x85 es "siguiente linea"), los separadores U+2028/U+2029, que
# algunos visores y str.splitlines() tratan como salto de linea, y los sustitutos
# sueltos, que el archivo UTF-8 no puede guardar (la linea se perderia entera).
_JSON_UNESCAPED = re.compile(r"[\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def _audit_value(value) -> str:
    """Valor listo para una linea clave=valor: tal cual o entre comillas (JSON)."""
    text = str(value)
    if text and not _NEEDS_QUOTES.search(text):
        return text
    quoted = json.dumps(text, ensure_ascii=False)
    return _JSON_UNESCAPED.sub(lambda m: f"\\u{ord(m.group()):04x}", quoted)


def audit(action: str, **fields) -> None:
    """Registra una accion auditable en formato clave=valor, una por linea.

    Los valores con espacios, "=", comillas o caracteres de control se escriben
    entre comillas dobles con el escapado de JSON (json.loads los recupera).
    """
    ts = datetime.now(timezone.utc).isoformat()
    parts = [f"ts={ts}", f"action={_audit_value(action)}"]
    for k, v in fields.items():
        parts.append(f"{k}={_audit_value(v)}")
    logging.getLogger(_AUDIT_LOGGER).info(" ".join(parts))
