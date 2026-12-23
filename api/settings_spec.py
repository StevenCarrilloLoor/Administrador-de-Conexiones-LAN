"""Los ajustes de config.ini contados para el panel: que son, limites y ayuda.

Una sola tabla: de aqui salen el formulario, la validacion y la escritura. Los
limites son los mismos que aplica Config.load (una prueba lo comprueba).
"""
from __future__ import annotations

import errno
import os
import socket
from dataclasses import dataclass
from typing import Optional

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
    minor: bool = False         # casi nadie lo toca: el panel lo pone detras y en pequeño


# Deciden quién puede abrir el panel: solo desde esta PC, para que un móvil con la
# contraseña no pueda quitarla ni abrir el panel a toda la red.
SOLO_LOCAL = {"host", "port", "auth_required"}


class AjusteInvalido(ValueError):
    """Un cambio que no se puede guardar. `campo`: la clave junto a la que se
    pinta (None si no es de ningun ajuste). `tecnico`: la letra pequeña, si hay."""

    def __init__(self, texto: str, campo: Optional[str] = None, tecnico: Optional[str] = None):
        super().__init__(texto)
        self.campo, self.tecnico = campo, tecnico


AJUSTES = (
    Ajuste("server", "host", "host", "Acceso", "Quién puede abrir el panel",
           "«Toda la red» permite verlo desde el móvil, siempre con contraseña.",
           "choice", choices=(("127.0.0.1", "Solo esta PC"), ("0.0.0.0", "Toda la red"))),
    Ajuste("server", "port", "port", "Acceso", "Puerto del panel",
           "El número al final de la dirección. Cámbialo solo si otro programa ya lo usa.",
           "int", 1, 65535, minor=True),
    Ajuste("server", "auth_required", "auth_required", "Acceso", "Pedir contraseña",
           "Sin contraseña, cualquiera que llegue al panel puede cortar internet a los demás.", "bool"),
    Ajuste("scan", "auto_scan", "auto_scan", "Vigilancia", "Buscar equipos automáticamente",
           "Si lo apagas, solo se actualiza al pulsar «Escanear ahora» y no hay avisos.", "bool"),
    Ajuste("scan", "interval", "scan_interval", "Vigilancia", "Cada cuánto se buscan equipos",
           "Con menos tiempo se ve antes quién llega; con más, la PC trabaja menos.",
           "int", 5, 86400, "segundos"),
    Ajuste("scan", "online_ttl", "online_ttl", "Vigilancia", "Cuánto se espera para dar un equipo por desconectado",
           "Los móviles dejan de contestar a ratos. Si lo bajas mucho, parecerá que entran y salen. Para las "
           "personas se esperan al menos 15 minutos. El mínimo son 30 más que el tiempo entre búsquedas.",
           "int", 35, 86400, "segundos", minor=True),
    Ajuste("scan", "health_interval", "health_interval", "Vigilancia", "Cada cuánto se mide la respuesta",
           "Cuánto tarda en responder cada equipo conectado.", "int", 15, 86400, "segundos", minor=True),
    Ajuste("scan", "down_grace", "down_grace", "Avisos", "Margen antes de avisar de una caída",
           "Cuánto debe seguir sin conexión un equipo vigilado para avisarte. Así no te avisa por un "
           "corte de unos segundos.",
           "int", 0, 3600, "segundos"),
    Ajuste("scan", "down_rearm", "down_rearm", "Avisos", "Descanso entre avisos del mismo equipo",
           "Después de avisarte, cuánto tiene que seguir en línea sin caerse para avisarte otra vez.",
           "int", 0, 86400, "segundos", minor=True),
    Ajuste("scan", "retention_days", "retention_days", "Historial", "Días de historial detallado",
           "Conexiones, desconexiones y alertas ya leídas.", "int", 1, 3650, "días"),
    Ajuste("scan", "metrics_retention_days", "metrics_retention_days", "Historial",
           "Días de mediciones",
           "Cada medida de internet y de lo que tarda en responder cada equipo. Es lo que más ocupa.",
           "int", 1, 365, "días", minor=True),
    Ajuste("scan", "daily_retention_days", "daily_retention_days", "Historial",
           "Días del resumen diario", "Lo que se ve en Análisis, Presencia, a 30 y 90 días. Ocupa muy poco.",
           "int", 30, 3650, "días", minor=True),
    Ajuste("server", "backup_keep", "backup_keep", "Historial", "Copias de seguridad que se guardan",
           "Una al día. Con 0 no se hacen.", "int", 0, 365, "copias"),
)
POR_CLAVE = {a.key: a for a in AJUSTES}


def con_puntos(n: int) -> str:
    """12345 -> «12.345». Con cuatro cifras, sin punto: 3600."""
    return f"{n:,}".replace(",", ".") if abs(n) > 9999 else str(n)


def _duracion(segundos: int) -> str:
    """Un maximo en segundos dicho en grande: «1 día», «1 hora», o "" si no sale redondo."""
    for tamano, uno, varios in ((86400, "día", "días"), (3600, "hora", "horas"), (60, "minuto", "minutos")):
        if segundos >= tamano and segundos % tamano == 0:
            n = segundos // tamano
            return f"{n} {uno if n == 1 else varios}"
    return ""


def _minimo(a: Ajuste, guardado: Config) -> Optional[int]:
    """El minimo que de verdad se acepta. El de la espera depende de cada cuanto se
    busca: enseñar el 35 fijo prometia un valor que luego se rechazaba."""
    return _espera_minima(guardado.scan_interval) if a.key == "online_ttl" else a.minimum


def _espera_minima(cada: int) -> int:
    # Buscando una vez al dia, la espera minima pasaria del maximo y no habria valor posible.
    return min(config_mod.espera_minima(cada), POR_CLAVE["online_ttl"].maximum)


def _limites(a: Ajuste, minimo: Optional[int]) -> Optional[str]:
    """«De 1 a 365 días.», para enseñarlo siempre y no solo cuando falla."""
    if a.kind != "int":
        return None
    en_grande = _duracion(a.maximum) if a.unit == "segundos" else ""
    return (f"De {con_puntos(minimo)} a {con_puntos(a.maximum)}" + (f" {a.unit}" if a.unit else "")
            + (f" ({en_grande})" if en_grande else "") + ".")


def fijado_por_windows(clave: str) -> Optional[str]:
    """La letra pequeña de un ajuste que fija una variable de entorno; None si no."""
    variable = f"LANMGR_{clave.upper()}"
    return f"El ajuste es la variable de entorno {variable}." if variable in os.environ else None


def _bloqueo(a: Ajuste, guardado: Config) -> tuple[Optional[str], Optional[str]]:
    """(por que no se puede cambiar, letra pequeña), o (None, None) si se puede."""
    fijo = fijado_por_windows(a.key)
    if fijo:
        return "Lo fija un ajuste de Windows: quítalo para poder cambiarlo aquí.", fijo
    # Solo cuando esta puesta: apagada (config.ini a mano) hay que poder encenderla.
    if a.key == "auth_required" and guardado.auth_required and guardado.exposed_on_lan:
        return "Con «Toda la red» no se puede quitar.", None
    return None, None


def describir(en_marcha: Config) -> dict:
    """Cada ajuste con el valor en uso, el guardado y de donde sale.

    `pending`: guardado pero sin aplicar hasta cerrar y abrir. `locked`: no se
    puede cambiar desde aqui, y `locked_reason` dice por que. `limits`: los limites
    en una frase (None si no es un numero). `minor`: casi nadie lo toca.
    `local_only`: solo desde la PC donde esta instalada.
    """
    guardado = Config.load()
    filas = []
    for a in AJUSTES:
        usado, archivo = getattr(en_marcha, a.attr), getattr(guardado, a.attr)
        (motivo, tecnico), minimo = _bloqueo(a, guardado), _minimo(a, guardado)
        fila = {"key": a.key, "group": a.group, "label": a.label, "help": a.help, "kind": a.kind,
                "value": archivo, "running": usado, "default": getattr(Config, a.attr, None),
                "pending": usado != archivo, "locked": motivo is not None,
                "locked_reason": motivo, "locked_detail": tecnico, "unit": a.unit,
                "limits": _limites(a, minimo), "minor": a.minor, "local_only": a.key in SOLO_LOCAL}
        if a.kind == "int":
            fila.update(minimum=minimo, maximum=a.maximum)
        if a.kind == "choice":
            fila["choices"] = [{"value": v, "label": t} for v, t in a.choices]
            if archivo not in [v for v, _ in a.choices]:
                fila["choices"].append({"value": archivo, "label": str(archivo)})
        filas.append(fila)
    return {"settings": filas, "restart_required": any(f["pending"] for f in filas),
            "file": str(config_mod.CONFIG_FILE)}


def validar(cambios: dict) -> dict[tuple[str, str], str]:
    """{(seccion, clave): texto} listo para escribir, o AjusteInvalido con que corregir y en que campo."""
    salida: dict[tuple[str, str], str] = {}
    guardado = Config.load()
    for clave, valor in cambios.items():
        a = POR_CLAVE.get(clave)
        if a is None:
            raise AjusteInvalido(f"No existe el ajuste «{clave}».")
        if fijado_por_windows(a.key):
            motivo, tecnico = _bloqueo(a, guardado)
            raise AjusteInvalido(motivo, a.key, tecnico)
        if a.kind == "bool":
            if not isinstance(valor, bool):
                raise AjusteInvalido(f"«{a.label}» tiene que ser sí o no.", a.key)
            texto = "true" if valor else "false"
        elif a.kind == "int":
            if isinstance(valor, bool) or not isinstance(valor, int):
                raise AjusteInvalido(f"«{a.label}» tiene que ser un número entero.", a.key)
            if not a.minimum <= valor <= a.maximum:
                raise AjusteInvalido(f"«{a.label}» tiene que estar entre {con_puntos(a.minimum)} y "
                                     f"{con_puntos(a.maximum)}.", a.key)
            texto = str(valor)
        else:
            if valor not in [v for v, _ in a.choices]:
                raise AjusteInvalido(f"«{a.label}» no admite «{valor}».", a.key)
            texto = str(valor)
        salida[(a.section, a.key)] = texto
    return salida


def comprobar_acceso(cambios: dict) -> None:
    """Abrir el panel a toda la red SIN contraseña no se permite desde aqui."""
    guardado = Config.load()
    host = cambios.get("host", guardado.host)
    clave = cambios.get("auth_required", guardado.auth_required)
    if host not in ("127.0.0.1", "localhost", "::1") and not clave:
        raise AjusteInvalido("Para que se pueda abrir desde otros equipos hace falta la contraseña: "
                             "cualquiera en tu red podría cortar internet a los demás.",
                             "auth_required" if "auth_required" in cambios else "host")


def comprobar_ritmo(cambios: dict) -> None:
    """La espera para dar a alguien por ido no puede ser menor que lo que se tarda en mirar."""
    if not {"interval", "online_ttl"} & set(cambios):
        return
    guardado = Config.load()
    cada = cambios.get("interval", guardado.scan_interval)
    espera, minimo = cambios.get("online_ttl", guardado.online_ttl), _espera_minima(cada)
    if espera < minimo:
        raise AjusteInvalido(f"Buscando cada {con_puntos(cada)} segundos, «{POR_CLAVE['online_ttl'].label}» "
                             f"tiene que ser de al menos {con_puntos(minimo)}: con menos, quien sigue conectado "
                             "saldría como desconectado.",
                             "online_ttl" if "online_ttl" in cambios else "interval")


def comprobar_puerto(cambios: dict) -> None:
    """Con el puerto ocupado, la aplicacion no volveria a abrirse."""
    guardado = Config.load()
    puerto = cambios.get("port", guardado.port)
    if puerto != guardado.port:
        comprobar_puerto_libre(cambios.get("host", guardado.host), puerto)


def comprobar_puerto_libre(host: str, puerto: int) -> None:
    """Que se podría abrir ahí. Con puerto 0 solo se comprueba la dirección."""
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        try:
            s.bind((host, puerto))
        except OSError as exc:
            if exc.errno in (errno.EADDRNOTAVAIL, getattr(errno, "WSAEADDRNOTAVAIL", None)):
                raise AjusteInvalido(f"Esta PC no tiene ahora la dirección {host}, que es donde está puesto que se "
                                     f"abra el panel. Elige otra opción en «{POR_CLAVE['host'].label}».",
                                     "host") from exc
            raise AjusteInvalido(f"El puerto {puerto} no se puede usar: lo tiene otro programa o lo reserva "
                                 "Windows. Elige otro.", "port") from exc


def guardar(cambios: dict) -> None:
    textos = validar(cambios)
    comprobar_acceso(cambios)
    comprobar_ritmo(cambios)
    comprobar_puerto(cambios)
    Config.save_values(textos)


