"""Trozos de frase que comparten varias pantallas: la hora como la diría una persona y las
minúsculas en mitad de una frase.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Union

from db.repositories import parse_iso

MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()


def cuando(marca: Union[datetime, str, None], ahora: datetime) -> Optional[str]:
    """«hoy a las 19:20», «ayer a las 19:20» o «el 19 dic a las 18:05», en la hora de esta PC. None si no se sabe."""
    t = parse_iso(marca) if isinstance(marca, str) else marca
    if t is None:
        return None
    t, hoy = t.astimezone(), ahora.astimezone().date()
    if t.date() == hoy:
        dia = "hoy"
    elif t.date() == hoy - timedelta(days=1):
        dia = "ayer"
    else:
        dia = f"el {t.day} {MESES[t.month - 1]}" + ("" if t.year == hoy.year else f" de {t.year}")
    return f"{dia} a las {t:%H:%M}"


def minuscula(texto: str) -> str:
    """La primera letra en minúscula, salvo en las siglas: «Cámara IP» → «cámara IP», «PC con Windows» se queda."""
    return texto if len(texto) > 1 and texto[1].isupper() else texto[:1].lower() + texto[1:]


def mayuscula(texto: str) -> str:
    """Solo la primera letra, sin tocar el resto (str.capitalize estropea «PC» y los nombres)."""
    return texto[:1].upper() + texto[1:]
