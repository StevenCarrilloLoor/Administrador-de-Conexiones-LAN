"""Cómo se llama a un equipo, en la lista y en los avisos.

En un solo sitio: con dos funciones la ficha decía «Xiaomi · Teléfono» y el aviso, «android-3» o «MAC aleatoria · Móvil».
"""
from __future__ import annotations

import re
from typing import Any, Optional

from db.repositories import DeviceProfileRepository

from . import apple_models
from .en_palabras import con_tildes
from .identity_explain import categoria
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
    if marca == "MAC aleatoria":        # una MAC privada no es una marca: se dice la categoria, sin esa jerga
        return categoria(tipo) or ""
    # El tipo inferido viene con parentesis explicativos y alternativas separadas por barra ("Red (router/AP TP-Link)",
    # "Router / Gateway"). En un titulo que se recorta, la primera palabra ya dice lo que hace falta.
    corto = str(tipo or "")
    if re.match(r"red \(", corto, re.I):       # «Red» suelto no dice que aparato es
        corto = "Router" if re.search(r"router|gateway|mesh", corto) else "Equipo de red"
    corto = con_tildes(corto.split("(")[0].split("/")[0].strip(" ·"))
    if marca and corto and marca.lower() in corto.lower():
        return corto
    return " · ".join(p for p in (marca, corto) if p)


def nombre_de(db: Any, fila: dict) -> str:
    """El nombre de la lista para la fila de `devices` de un aviso, con su perfil leído de la base."""
    perfil = DeviceProfileRepository(db).get(int(fila["id"])) if fila.get("id") is not None else None
    return visible_name(fila, perfil)


# Prefijos de catalogo que solo abrevian la marca: en "Dahua DHI-NVR2108HS-I2" el
# "DHI-" repite "Dahua". El fabricante vende ese equipo como "NVR2108HS-I2".
_PREFIJOS_DE_MARCA: dict[str, tuple[str, ...]] = {
    "dahua": ("DHI-", "DH-"),
}
# Numero de serie o MAC pegados al modelo: "DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J"
# (mayusculas y digitos) o "80afcad00384@m1300" (MAC en hexadecimal).
_SERIE_RE = re.compile(r"[A-Z0-9]{6,}")
_HEX_RE = re.compile(r"[0-9A-Fa-f]{6,}")


def _parece_serie(texto: str) -> bool:
    if sum(ch.isdigit() for ch in texto) < 2:
        return False
    return bool(_SERIE_RE.fullmatch(texto) or _HEX_RE.fullmatch(texto))


def _clave(texto: Any) -> str:
    """Forma comparable de un nombre: minusculas y solo letras y digitos."""
    return "".join(ch for ch in str(texto or "").casefold() if ch.isalnum())


def _marca(row: dict, profile: dict) -> str | None:
    marca = short_vendor(profile.get("manufacturer") or row.get("vendor"))
    # "MAC aleatoria" describe la direccion, no a un fabricante.
    if marca and marca.casefold() == "mac aleatoria":
        return None
    return marca


def model_name(row: dict, profile: dict | None = None) -> str | None:
    """Marca + modelo legible ("Dahua NVR2108HS-I2"); None si no hay modelo."""
    profile = profile or {}
    modelo = str(profile.get("model") or "").strip()
    if not modelo:
        return None
    if comercial := apple_models.comercial(modelo):
        return comercial
    marca = _marca(row, profile)
    if not marca:
        return modelo
    for prefijo in _PREFIJOS_DE_MARCA.get(marca.casefold(), ()):
        if modelo.upper().startswith(prefijo) and len(modelo) > len(prefijo):
            modelo = modelo[len(prefijo):]
            break
    # "TP-Link EC220" ya lleva la marca: no se antepone dos veces.
    if _clave(marca) in _clave(modelo):
        return modelo
    return f"{marca} {modelo}"


def _nombre_poco_informativo(nombre: str, row: dict, profile: dict) -> bool:
    """El nombre detectado no dice mas que la marca o es el modelo en bruto.

    Pasa con las camaras Dahua, que por ONVIF anuncian como nombre "Dahua" a
    secas (o el modelo con el numero de serie pegado) mientras publican el modelo
    exacto en otro campo. Solo se considera cuando HAY modelo con que mejorarlo.
    """
    modelo = str(profile.get("model") or "").strip()
    if not modelo:
        return False
    clave = _clave(nombre)
    if not clave:
        return True
    marcas = {
        _clave(valor) for valor in (
            profile.get("manufacturer"), row.get("vendor"),
            short_vendor(profile.get("manufacturer")), short_vendor(row.get("vendor")),
        ) if valor
    }
    if clave in marcas:
        return True
    if clave == _clave(modelo):
        return True
    # El modelo con un numero de serie o una MAC delante o detras.
    texto = nombre.strip()
    posicion = texto.upper().find(modelo.upper())
    if posicion >= 0:
        resto = (texto[:posicion] + " " + texto[posicion + len(modelo):]).strip(" -_#:/@.")
        if resto and _parece_serie(resto):
            return True
    return False


def _detected_visible(row: dict, profile: dict) -> str | None:
    detected = str(profile.get("detected_name") or "").strip()
    if not detected:
        return None
    if _nombre_poco_informativo(detected, row, profile):
        return model_name(row, profile) or detected
    return detected


def display_name(row: dict, profile: dict | None = None) -> str:
    """Nombre legible del dispositivo cuando el equipo no anuncia ninguno.

    Antes se componia "192.168.100.30 · HUAWEI TECHNOLOGIES CO.,LTD", que en la
    interfaz se recortaba a "192.168.100.30..." y no identificaba nada: la IP ya
    se muestra en su propia linea, asi que el titulo repetia el unico dato que no
    hacia falta repetir.

    Ahora el titulo responde a "que es esto": marca y tipo («Huawei · Router»), y
    el ultimo octeto de la IP como distintivo corto para separar varios equipos
    iguales ("Tuya · IoT · .82"). Si se conoce el modelo exacto, va en lugar de
    marca y tipo ("Dahua IPC-HDW1239T1-LED-S5 · .51"). Si no hay ni marca ni
    tipo, se cae a la MAC, que al menos es estable. [legibilidad]
    """
    preferred = row.get("custom_name") or nombre_de_red(row.get("hostname"))
    if preferred:
        return str(preferred)

    profile = profile or {}
    ip = row.get("ip")
    sufijo = f".{str(ip).rsplit('.', 1)[-1]}" if ip and "." in str(ip) else None

    por_modelo = model_name(row, profile)
    if por_modelo:
        return " · ".join([por_modelo] + ([sufijo] if sufijo else []))

    partes = marca_y_tipo(profile.get("manufacturer") or row.get("vendor"), profile.get("detected_type") or row.get("device_type"))
    if partes or sufijo:
        return " · ".join(filter(None, (partes or "Sin identificar", sufijo)))
    return str(row.get("mac") or "Desconocido")


def _name_score(profile: dict) -> int:
    return max((
        int(item.get("confidence") or 0)
        for item in (profile.get("evidence") or [])
        if item.get("kind") == "name"
    ), default=0)


def visible_name(row: dict, profile: dict | None = None) -> str:
    """El `display_name` que publica la API, reutilizable fuera de la lista.

    Prioridad: nombre manual > nombre detectado con evidencia fuerte > nombre DNS
    > nombre detectado debil > nombre deducido (`display_name`). Un nombre
    detectado que es solo la marca se sustituye por marca + modelo.
    """
    profile = profile or {}
    if row.get("custom_name"):
        return str(row["custom_name"])
    detected = _detected_visible(row, profile)
    # Un alias DHCP/mDNS/UPnP bien enlazado es mas informativo que un DNS
    # inverso debil. El nombre manual conserva siempre la prioridad absoluta.
    if detected and _name_score(profile) >= 75:
        return detected
    host = nombre_de_red(row.get("hostname"))
    if host:
        return str(host)
    if detected:
        return detected
    return display_name(row, profile)
