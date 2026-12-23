"""Trozos de frase que comparten varias pantallas: la hora como la diría una persona y las
minúsculas en mitad de una frase.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, tzinfo
from typing import Optional, Union

from db.repositories import parse_iso

MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()


def dia_y_hora(t: datetime, ahora: datetime, tz: Optional[tzinfo] = None, *, hoy: str = "hoy a las ") -> str:
    """«hoy a las 14:20», «ayer a las 23:10» o «el 16 dic a las 08:00», en la hora de esta PC (o la de `tz`)."""
    local, dia = t.astimezone(tz), ahora.astimezone(tz).date()
    if local.date() == dia:
        return f"{hoy}{local:%H:%M}"
    if local.date() == dia - timedelta(days=1):
        return f"ayer a las {local:%H:%M}"
    anio = f" de {local.year}" if local.year != dia.year else ""
    return f"el {local.day} {MESES[local.month - 1]}{anio} a las {local:%H:%M}"


def cuando(marca: Union[datetime, str, None], ahora: datetime) -> Optional[str]:
    """Lo mismo a partir de lo que guarda la base. None si no se sabe."""
    t = parse_iso(marca) if isinstance(marca, str) else marca
    return None if t is None else dia_y_hora(t, ahora)


# Las marcas con que empiezan los tipos que pone la app («Apple (iPhone)», «Samsung (movil/TV)»).
_MARCAS = {"amazon", "apple", "axis", "chromebook", "dahua", "google", "hisense", "huawei", "lenovo", "microsoft", "roku",
           "samsung", "sonos", "sony", "windows", "xiaomi"}


def minuscula(texto: str) -> str:
    """La primera letra en minúscula, salvo en siglas y marcas: «Cámara IP» → «cámara IP»; «PC», «IoT» y «Apple», igual."""
    primera = re.split(r"[^\w]", texto, maxsplit=1)[0]
    propia = any(c.isupper() for c in primera[1:]) or primera.lower() in _MARCAS
    return texto if propia else texto[:1].lower() + texto[1:]


def con_tildes(tipo: str) -> str:
    """Los tipos se guardan sin tildes («Camara IP») y así se comparan; en un nombre que se lee, van con ellas."""
    for sin, con in (("Camara", "Cámara"), ("Telefono", "Teléfono"), ("Movil", "Móvil"), ("movil", "móvil")):
        tipo = re.sub(rf"\b{sin}", con, tipo)
    return tipo


def varios(n: int, uno: str, muchos: str) -> str:
    """«1 equipo» o «3 equipos»: con el número delante y sin «(s)»."""
    return f"{n} {uno if n == 1 else muchos}"


def mayuscula(texto: str) -> str:
    """Solo la primera letra, sin tocar el resto (str.capitalize estropea «PC» y los nombres)."""
    return texto[:1].upper() + texto[1:]
