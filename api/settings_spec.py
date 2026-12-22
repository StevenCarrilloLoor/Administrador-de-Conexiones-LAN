"""Los ajustes de config.ini contados para el panel: que son, limites y ayuda.

Una sola tabla: de aqui salen el formulario, la validacion y la escritura. Los
limites son los mismos que aplica Config.load (una prueba lo comprueba).
"""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from typing import Any, Optional

from . import config as config_mod
from .config import Config


@dataclass(frozen=True)
class Ajuste:
    section: str
    key: str
    attr: str                   # atributo de Config
    group: str
    label: str
    help: str
    kind: str                   # 'bool' | 'int' | 'choice'
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    unit: str = ""
    choices: tuple = ()


AJUSTES = (
    Ajuste("server", "host", "host", "Acceso", "Quién puede abrir el panel",
           "«Toda la red» permite verlo desde el móvil. Siempre pide la contraseña.",
           "choice", choices=(("127.0.0.1", "Solo esta PC"), ("0.0.0.0", "Toda la red"))),
    Ajuste("server", "port", "port", "Acceso", "Puerto del panel",
           "El número al final de la dirección. Cámbialo solo si otro programa ya lo usa.",
           "int", 1, 65535),
    Ajuste("server", "auth_required", "auth_required", "Acceso", "Pedir contraseña",
           "Sin contraseña, cualquiera que llegue al panel puede cortar internet a los demás.", "bool"),
    Ajuste("scan", "auto_scan", "auto_scan", "Vigilancia", "Buscar equipos automáticamente",
           "Si lo apagas, solo se actualiza al pulsar «Escanear ahora» y no hay avisos.", "bool"),
    Ajuste("scan", "interval", "scan_interval", "Vigilancia", "Cada cuánto se buscan equipos",
           "Más a menudo detecta antes quién llega; más espaciado gasta menos.", "int", 5, 86400, "segundos"),
    Ajuste("scan", "online_ttl", "online_ttl", "Vigilancia", "Cuánto se espera para dar a alguien por ido",
           "Los móviles dejan de contestar a ratos. Si lo bajas mucho, parecerá que entran y salen.",
           "int", 35, 86400, "segundos"),
    Ajuste("scan", "health_interval", "health_interval", "Vigilancia", "Cada cuánto se mide la respuesta",
           "La medición de latencia de cada equipo conectado.", "int", 15, 86400, "segundos"),
    Ajuste("scan", "down_grace", "down_grace", "Avisos", "Margen antes de avisar de una caída",
           "Cuánto debe seguir ausente un equipo vigilado para avisarte. Evita avisos por un parpadeo.",
           "int", 0, 3600, "segundos"),
    Ajuste("scan", "down_rearm", "down_rearm", "Avisos", "Descanso entre avisos del mismo equipo",
           "Tras un aviso, cuánto debe estar estable para volver a avisar de él.", "int", 0, 86400, "segundos"),
    Ajuste("scan", "retention_days", "retention_days", "Historial", "Días de historial detallado",
           "Conexiones, desconexiones y alertas ya leídas.", "int", 1, 3650, "días"),
    Ajuste("scan", "metrics_retention_days", "metrics_retention_days", "Historial",
           "Días de mediciones", "Latencia y conexión a internet, medición a medición. Es lo que más ocupa.",
           "int", 1, 365, "días"),
    Ajuste("scan", "daily_retention_days", "daily_retention_days", "Historial",
           "Días del resumen por jornada", "La barra de 30 y 90 días. Ocupa muy poco.", "int", 30, 3650, "días"),
    Ajuste("server", "backup_keep", "backup_keep", "Historial", "Copias de seguridad que se guardan",
           "Una al día. Con 0 no se hacen.", "int", 0, 365, "copias"),
)
POR_CLAVE = {a.key: a for a in AJUSTES}


def _del_archivo(ajuste: Ajuste, cfg_archivo: Config) -> Any:
    return getattr(cfg_archivo, ajuste.attr)


def describir(en_marcha: Config) -> dict:
    """Cada ajuste con el valor en uso, el guardado y de donde sale.

    `pending`: guardado pero sin aplicar hasta reiniciar. `locked`: lo fija una
    variable de entorno y cambiarlo aqui no serviria de nada.
    """
    guardado = Config.load()
    filas = []
    for a in AJUSTES:
        usado, archivo = getattr(en_marcha, a.attr), _del_archivo(a, guardado)
        fila = {"key": a.key, "group": a.group, "label": a.label, "help": a.help, "kind": a.kind,
                "value": archivo, "running": usado, "default": getattr(Config, a.attr, None),
                "pending": usado != archivo, "locked": f"LANMGR_{a.key.upper()}" in os.environ,
                "unit": a.unit}
        if a.kind == "int":
            fila.update(minimum=a.minimum, maximum=a.maximum)
        if a.kind == "choice":
            fila["choices"] = [{"value": v, "label": t} for v, t in a.choices]
            if archivo not in [v for v, _ in a.choices]:
                fila["choices"].append({"value": archivo, "label": str(archivo)})
        filas.append(fila)
    return {"settings": filas, "restart_required": any(f["pending"] for f in filas),
            "file": str(config_mod.CONFIG_FILE)}


def validar(cambios: dict) -> dict[tuple[str, str], str]:
    """{(seccion, clave): texto} listo para escribir, o ValueError que dice que corregir."""
    salida: dict[tuple[str, str], str] = {}
    for clave, valor in cambios.items():
        a = POR_CLAVE.get(clave)
        if a is None:
            raise ValueError(f"No existe el ajuste «{clave}».")
        if f"LANMGR_{a.key.upper()}" in os.environ:
            raise ValueError(f"«{a.label}» lo fija la variable LANMGR_{a.key.upper()} de Windows: "
                             "quítala para poder cambiarlo aquí.")
        if a.kind == "bool":
            if not isinstance(valor, bool):
                raise ValueError(f"«{a.label}» tiene que ser sí o no.")
            texto = "true" if valor else "false"
        elif a.kind == "int":
            if isinstance(valor, bool) or not isinstance(valor, int):
                raise ValueError(f"«{a.label}» tiene que ser un número entero.")
            if not a.minimum <= valor <= a.maximum:
                raise ValueError(f"«{a.label}» tiene que estar entre {a.minimum} y {a.maximum}.")
            texto = str(valor)
        else:
            if valor not in [v for v, _ in a.choices]:
                raise ValueError(f"«{a.label}» no admite «{valor}».")
            texto = str(valor)
        salida[(a.section, a.key)] = texto
    return salida


def comprobar_acceso(cambios: dict) -> None:
    """Abrir el panel a toda la red SIN contraseña no se permite desde aqui."""
    guardado = Config.load()
    host = cambios.get("host", guardado.host)
    clave = cambios.get("auth_required", guardado.auth_required)
    if host not in ("127.0.0.1", "localhost", "::1") and not clave:
        raise ValueError("Para que se pueda abrir desde otros equipos hace falta la contraseña: "
                         "cualquiera en tu red podría cortar internet a los demás.")


def comprobar_ritmo(cambios: dict) -> None:
    """La espera para dar a alguien por ido no puede ser menor que lo que se tarda en mirar."""
    if not {"interval", "online_ttl"} & set(cambios):
        return
    guardado = Config.load()
    cada = cambios.get("interval", guardado.scan_interval)
    espera, minimo = cambios.get("online_ttl", guardado.online_ttl), config_mod.espera_minima(cada)
    if espera < minimo:
        raise ValueError(f"Buscando cada {cada} segundos, «{POR_CLAVE['online_ttl'].label}» tiene que ser de al "
                         f"menos {minimo}: con menos, quien sigue conectado saldría como desconectado.")


def comprobar_puerto(cambios: dict) -> None:
    """Con el puerto ocupado, la aplicacion no volveria a abrirse."""
    guardado = Config.load()
    puerto = cambios.get("port", guardado.port)
    if puerto == guardado.port:
        return
    host = cambios.get("host", guardado.host)
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        try:
            s.bind((host, puerto))
        except OSError as exc:
            raise ValueError(f"El puerto {puerto} no se puede usar: lo tiene otro programa o lo reserva "
                             "Windows. Elige otro.") from exc


def guardar(cambios: dict) -> None:
    textos = validar(cambios)
    comprobar_acceso(cambios)
    comprobar_ritmo(cambios)
    comprobar_puerto(cambios)
    Config.save_values(textos)


