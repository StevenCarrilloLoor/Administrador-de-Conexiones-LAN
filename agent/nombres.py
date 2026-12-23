"""Cuándo un nombre de red dice de quién es el equipo, y cómo llamarlo en un aviso cuando no lo dice.

Aparte y sin dependencias: lo usan la identificación, el escáner, los avisos y la API, y con dos listas la ficha decía
«Xiaomi · Teléfono» y el aviso, «android-3».
"""
from __future__ import annotations

import re
from typing import Optional

from .en_palabras import con_tildes
from .oui import short_vendor

# Nombres del DNS que no dicen ni que es el equipo. El ultimo se lo ponen a si mismos muchos routers.
NOMBRES_DE_NADIE = {"localhost", "host.docker.internal", "gateway.docker.internal", "cmcc.wifi"}

# El que Android trae puesto («android-3», «Android_1f2e3d4c…»): dice que es, no cual.
ANDROID_DE_FABRICA = re.compile(r"^android(?:[-_ ]?(?:\d{1,3}|[0-9a-f]{8,}))?$", re.I)


def es_de_fabrica(nombre: object) -> bool:
    """«android-3», «android-1f2e3d4c.lan»: lo pone el sistema, no dice de quien es."""
    return bool(ANDROID_DE_FABRICA.match(str(nombre or "").strip().rstrip(".").split(".")[0]))


def nombre_de_red(valor: Optional[str]) -> Optional[str]:
    """None para el que no dice nada del equipo. «tv» si dice, aunque haya dos."""
    return valor if valor and valor.lower().rstrip(".") not in NOMBRES_DE_NADIE and not es_de_fabrica(valor) else None


def marca_y_tipo(vendor: Optional[str], tipo: Optional[str]) -> str:
    """«Xiaomi · Teléfono», sin repetir la marca si el tipo ya la lleva. Vacío si no se sabe ninguna de las dos."""
    marca = short_vendor(vendor)
    corto = con_tildes(str(tipo or "").split("(")[0].split("/")[0].strip(" ·"))
    partes = [p for p in (marca, corto) if p]
    if len(partes) == 2 and partes[0].lower() in partes[1].lower():
        partes = [partes[1]]
    if len(partes) == 2 and partes[1].lower() in partes[0].lower():
        partes = [partes[0]]
    return " · ".join(partes)


def en_un_aviso(fila: dict) -> str:
    """Cómo se llama en un aviso al equipo de esa fila de `devices`."""
    if nombre := fila.get("custom_name") or nombre_de_red(fila.get("hostname")):
        return str(nombre)
    # Con un nombre de fabrica se dice que es; sin ninguno, la direccion, que al menos lo distingue.
    return (fila.get("hostname") and marca_y_tipo(fila.get("vendor"), fila.get("custom_type") or fila.get("device_type"))
            or str(fila.get("mac") or ""))
