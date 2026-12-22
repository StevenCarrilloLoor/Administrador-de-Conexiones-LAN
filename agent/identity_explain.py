"""Explicar la identidad en lenguaje llano: por que se cree lo que se cree y,
cuando no se sabe, por que y que hacer.

Funciones puras (no tocan la red ni la base): reciben la fila de `devices` y el
perfil de `device_profiles` ya decodificado, y devuelven texto para la interfaz.
No inventan nada: si no hay evidencia, lo dicen. El dueno no sabe como funciona
por dentro, asi que "HTTP 80" se traduce a "su pagina web".
"""
from __future__ import annotations

import re
from typing import Optional

# Traduccion de la fuente tecnica de cada evidencia a algo que entienda el dueno.
_FUENTE_LLANA = {
    "OUI MAC": "el prefijo de su MAC (su fabricante)",
    "Nombre asignado por el usuario": "el nombre que le pusiste",
    "Heuristica OUI": "el prefijo de su MAC (su fabricante)",
    "Heuristica OUI confirmada por el nombre del usuario": "el nombre que le pusiste",
    "DNS inverso": "el DNS de la red",
    "mDNS/Bonjour": "lo que anuncia en la red (Bonjour)",
    "SSDP/UPnP": "lo que anuncia en la red (UPnP)",
    "WS-Discovery/ONVIF": "lo que anuncia como cámara (ONVIF)",
    "NetBIOS": "su nombre de Windows (NetBIOS)",
    "SNMP sysName": "su configuración (SNMP)",
    "SNMP sysDescr": "su configuración (SNMP)",
    "HTTP 80": "su página web",
    "HTTP 443": "su página web segura",
    "Servicios de red": "los servicios que ofrece",
    "Familia del modelo": "su modelo",
    "Nombre/modelo": "su nombre y modelo",
    "Puerta de enlace de la red": "ser la puerta de enlace de la red",
    "Adaptador de esta PC": "ser un adaptador de esta computadora",
    "Nombre de esta PC": "el nombre de esta computadora",
    "Tabla de clientes del router": "lo que dice el router de él",
    "DHCP (nombre que da el equipo)": "el nombre que da al conectarse",
    "DHCP (sistema del equipo)": "el sistema que dice al conectarse",
    "DHCP del router (MAC exacta)": "lo que dice el router de él",
    "Alias del router (MAC exacta)": "el nombre que tiene en el router",
}

# Que hacer segun por que no se sabe que es.
_SIGUIENTE_PASO = {
    "mac_privada_sin_senales": (
        "Este equipo oculta su fabricante a propósito (MAC privada) y no anuncia "
        "nada. Ponle un nombre tú; o apaga su Wi-Fi un momento y mira cuál "
        "desaparece de la lista."
    ),
    "no_responde": (
        "Responde en la red pero no dice qué es. Ponle un nombre tú, o revisa el "
        "router para ver con qué nombre se conectó."
    ),
    "solo_fabricante": (
        "Solo se conoce su fabricante. Pulsa «Identificar de nuevo» con el "
        "equipo encendido, o ponle un nombre tú."
    ),
    "fuera_de_linea": (
        "Está fuera de línea: solo se le vio pasar. Cuando vuelva a conectarse se "
        "intentará identificar de nuevo."
    ),
}


_FUENTES_DEDUCIDAS = frozenset({"OUI MAC", "Heuristica OUI"})
_FUENTES_DEL_USUARIO = frozenset({"Nombre asignado por el usuario",
                                  "Heuristica OUI confirmada por el nombre del usuario"})


def fuente_llana(source: object) -> str:
    """La fuente de una evidencia en palabras del dueño («su página web»)."""
    texto = str(source or "")
    if texto in _FUENTE_LLANA:
        return _FUENTE_LLANA[texto]
    if texto.startswith("DNS-SD"):
        return "lo que anuncia en la red (Bonjour)"
    if texto.startswith("Fabricante ("):
        return "el fabricante que anuncia"
    if texto.startswith("Tipo declarado en el router"):
        return "lo que dice el router de él"
    return texto


def grupo_evidencia(source: object) -> str:
    """'tuyo' (lo escribió el usuario), 'deduce' (solo del fabricante) o 'vio'."""
    texto = str(source or "")
    if texto in _FUENTES_DEL_USUARIO:
        return "tuyo"
    if texto in _FUENTES_DEDUCIDAS:
        return "deduce"
    return "vio"


def _real_name(row: dict, profile: dict) -> Optional[str]:
    """El nombre no deducido: manual, anunciado por el equipo, DNS, o None."""
    for value in (row.get("custom_name"), profile.get("detected_name"),
                  row.get("hostname")):
        text = str(value or "").strip()
        if text:
            return text
    return None


def name_source(row: dict, profile: dict) -> str:
    """De donde sale el nombre que se muestra: 'tuyo' | 'anunciado' | 'dns' | 'deducido'.

    Misma prioridad que `visible_name` de la API. 'deducido' = no hay nombre
    propio y el titulo se arma con marca y tipo (una conjetura, no un hecho).
    """
    profile = profile or {}
    if str(row.get("custom_name") or "").strip():
        return "tuyo"
    detected = str(profile.get("detected_name") or "").strip()
    name_conf = max((int(item.get("confidence") or 0)
                     for item in (profile.get("evidence") or [])
                     if item.get("kind") == "name"), default=0)
    if detected and name_conf >= 75:
        return "anunciado"
    if str(row.get("hostname") or "").strip():
        return "dns"
    if detected:
        return "anunciado"
    return "deducido"


def summary(row: dict, profile: dict) -> Optional[str]:
    """Frase llana de por que se cree que es lo que es, o None si no hay nada.

    Usa las evidencias de mas confianza (tipo, fabricante, modelo, nombre),
    traduciendo la fuente. No repite la misma fuente dos veces.
    """
    profile = profile or {}
    tipo = profile.get("detected_type")
    evidence = [item for item in (profile.get("evidence") or [])
                if item.get("kind") in {"type", "manufacturer", "model", "name"}
                and item.get("value")]
    if not tipo and not evidence:
        return None
    evidence.sort(key=lambda item: int(item.get("confidence") or 0), reverse=True)
    razones, vistas = [], set()
    for item in evidence[:4]:
        fuente = str(item.get("source") or "")
        llano = _FUENTE_LLANA.get(fuente)
        if not llano or llano in vistas:
            continue
        vistas.add(llano)
        razones.append(llano)
        if len(razones) >= 3:
            break
    if tipo:
        type_conf = max((int(item.get("confidence") or 0)
                         for item in evidence if item.get("kind") == "type"), default=0)
        # Un tipo que sale solo del fabricante (50) es una conjetura: se dice asi.
        verbo = "Creemos que es" if type_conf >= 60 else "Podría ser"
        cabeza = f"{verbo} «{tipo}»"
    else:
        marca = profile.get("manufacturer") or row.get("vendor")
        cabeza = f"Parece de «{marca}»" if marca else "No se sabe bien qué es"
    if not razones:
        return cabeza + "."
    return cabeza + " por " + _unir(razones) + "."


def _unir(partes: list[str]) -> str:
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def unknown_reason(row: dict, profile: dict, *, online: bool = True) -> Optional[str]:
    """Por que no se sabe que es; None si SI se tiene una identidad util.

    'Util' = nombre propio (manual/anunciado/DNS), modelo, un tipo elegido por
    el dueno, o un tipo concreto detectado (no la mera etiqueta del fabricante
    ni 'Esta PC', que ya se explican solos).
    """
    profile = profile or {}
    if (_real_name(row, profile) or profile.get("model")
            or str(row.get("custom_type") or "").strip()):
        return None
    tipo = str(profile.get("detected_type") or "")
    if tipo and tipo not in ("", "Esta PC"):
        # Un tipo que no sea solo la marca (confianza de red >= 66) ya identifica.
        type_conf = max((int(item.get("confidence") or 0)
                         for item in (profile.get("evidence") or [])
                         if item.get("kind") == "type"), default=0)
        if type_conf >= 66:
            return None
    tiene_servicios = bool(profile.get("services") or profile.get("open_ports"))
    tiene_fabricante = bool(
        (profile.get("manufacturer") or row.get("vendor"))
        and not str(profile.get("manufacturer") or row.get("vendor") or "")
        .lower().startswith(("mac aleatoria", "unknown", "desconocido"))
    )
    if not online:
        return "fuera_de_linea"
    if row.get("is_random_mac") and not tiene_servicios:
        return "mac_privada_sin_senales"
    if tiene_servicios:
        return "no_responde"
    if tiene_fabricante:
        return "solo_fabricante"
    return "no_responde"


def next_step(reason: Optional[str]) -> Optional[str]:
    return _SIGUIENTE_PASO.get(reason or "")


# Categoria corta de un tipo, con los MISMOS patrones y en el MISMO orden que
# `classify` del panel (dashboard/app.js): asi el titulo y el icono dicen lo
# mismo. Lo fija tests/test_panel_identidad.py comparando ambos sobre todas las
# etiquetas de tipo del motor; antes «Game console», «TP-Link AP» o «AirTunes»
# caian en categorias distintas.
_CATEGORIAS = (
    (re.compile(r"c[aá]mara|camera|hikvision|dahua|rtsp|onvif|nvr|dvr|timbre|doorbell"), "Cámara"),
    (re.compile(r"playstation|\bps[345]\b|xbox|nintendo|steam deck|consola|game console"), "Consola"),
    (re.compile(r"impresora|printer|laserjet|deskjet|officejet|epson|brother"), "Impresora"),
    (re.compile(r"router|gateway|access point|\bap\b|switch|mesh|repetidor|extender|red \(|tp-link|cudy"), "Router"),
    (re.compile(r"smart tv|\btv\b|televisor|roku|chromecast|fire ?tv|apple ?tv|streaming|airplay|airtunes"
                r"|google ?cast"), "TV"),
    (re.compile(r"altavoz|speaker|homepod|echo|sonos"), "Altavoz"),
    (re.compile(r"iphone|ipad|android|tel[eé]fono|m[oó]vil|smartphone|tablet|\breloj\b|watch"), "Teléfono"),
    # NAS antes: su etiqueta es «NAS / Servidor» y «servidor» lo volvia Computadora.
    (re.compile(r"\bnas\b|synology|qnap|storage|almacenamiento|servidor de archivos"), "NAS"),
    (re.compile(r"laptop|notebook|desktop|comput|windows|\bpc\b|\bmac\b|macbook|imac|servidor|raspberry"),
     "Computadora"),
    (re.compile(r"iot|smart home|tuya|enchufe|sensor|bombilla|termostato|hogar"), "Dispositivo IoT"),
)


def categoria(texto: Optional[str]) -> Optional[str]:
    """«Teléfono», «Cámara»… a partir del tipo detectado; None si no encaja."""
    bajo = str(texto or "").lower()
    if not bajo:
        return None
    return next((nombre for patron, nombre in _CATEGORIAS if patron.search(bajo)), None)
