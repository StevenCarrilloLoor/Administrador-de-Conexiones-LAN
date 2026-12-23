"""Explicar la identidad en lenguaje llano: por que se cree lo que se cree y,
cuando no se sabe, por que y que hacer.

Funciones puras (no tocan la red ni la base): reciben la fila de `devices` y el
perfil de `device_profiles` ya decodificado, y devuelven texto para la interfaz.
No inventan nada: si no hay evidencia, lo dicen. El dueno no sabe como funciona
por dentro, asi que "HTTP 80" se traduce a "su pagina web".
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

from agent import apple_models
from agent.device_type import infer_device_type
from agent.oui import short_vendor

# Traduccion de la fuente tecnica de cada evidencia a algo que entienda el dueno.
_FUENTE_LLANA = {
    "OUI MAC": "su fabricante",
    "Nombre asignado por el usuario": "el nombre que le pusiste",
    "Heuristica OUI": "su fabricante",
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
    "DHCP (sistema del equipo)": "lo que dice al conectarse",
    "DHCP del router (MAC exacta)": "lo que dice el router de él",
    "Alias del router (MAC exacta)": "el nombre que tiene en el router",
    "Dahua (descubrimiento propio)": "lo que contesta el propio aparato cuando se le pregunta",
}

# Que hacer segun por que no se sabe que es.
_SIGUIENTE_PASO = {
    "mac_privada_sin_senales": (
        "Tiene dirección cambiante: no dice su marca ni qué es. ¿Será de casa? Apaga "
        "el Wi‑Fi de los móviles de uno en uno, espera dos minutos y mira en "
        "Dispositivos si {equipo} queda «Sin conexión»."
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
        "Está sin conexión: solo se le vio pasar. Cuando vuelva a conectarse se "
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


# El tipo que da el motor, dicho como lo diría una persona. En orden: gana el primero.
# Lo que no este aqui sale tal cual, entre comillas.
_TIPO_LLANO = tuple((re.compile(patron, re.I), frase) for patron, frase in (
    (r"^esta pc$", "esta PC"),
    (r"^(?:movil|móvil) \((.+)\)$", r"un móvil \1"),
    (r"^(?:movil|móvil)$|^samsung \(movil\)$", "un móvil"),
    (r"^tel[eé]fono / tablet$", "un móvil o una tableta"),
    (r"^apple \((mac|ipad|iphone)\)$", r"un \1"),
    (r"^apple \(iphone/ipod\)$", "un iPhone o un iPod"),
    (r"^apple \(iphone/.*mac", "un iPhone, un iPad o un Mac"),
    (r"^apple \(iphone/ipad", "un iPhone o un iPad"),
    # Va antes que el de «Apple TV»: puede ser un Mac.
    (r"^apple \(receptor airplay\)$", "un Apple TV, un HomePod o un Mac"),
    (r"^altavoz o tv", "una tele o un altavoz"),
    (r"apple ?tv", "un Apple TV"),
    (r"^(samsung|hisense) \((?:movil/tv|tv/movil)\)$", "un móvil o una tele"),
    (r"^tv / movil", "un móvil o una tele"),
    (r"^huawei \(movil/red\)$", "un móvil o un equipo de red"),
    (r"^xiaomi \(movil/iot\)$", "un móvil o un aparato de casa conectado"),
    (r"^(?:amazon \(|iot / (?:amazon )?echo)", "un altavoz Echo u otro aparato de Amazon"),
    (r"^google \(", "un móvil o un aparato de Google para la tele o la casa"),
    (r"^iot / tv box", "un aparato para ver la tele"),
    (r"^tv / streaming \((.+)\)$", r"una tele o un aparato para verla (\1)"),
    (r"^(?:tv / streaming|tv / multimedia|roku|google cast)$", "una tele o un aparato para verla"),
    (r"^tv / electrodomestico", "una tele o un electrodoméstico"),
    (r"^tv / iot", "una tele o un aparato de casa conectado"),
    (r"^(?:smart )?tv(?: \(.+\))?$|^samsungtv$", "una tele"),
    (r"^red \(mesh (.+)\)$", r"un router o un repetidor \1"),
    (r"^red \((?:router/ap )(.+)\)$", r"un router o un punto de acceso \1"),
    (r"^red \((?:router|gateway)\)$|^router / (?:gateway|red|modem|ont)$|^router$", "un router"),
    (r"^red \((.+)\)$", r"un equipo de red \1"),
    (r"^router / access point$|^tp-link ap$", "un router o un punto de acceso"),
    (r"^(?:camara|cámara) / iot", "una cámara o un aparato de casa conectado"),
    (r"^(?:camara|cámara) / timbre$", "una cámara o un timbre con cámara"),
    (r"^(?:camara|cámara)/grabador|^grabador", "un grabador de cámaras"),
    (r"^(?:camara|cámara)(?: |$)", "una cámara"),
    (r"^videoportero", "un videoportero"),
    (r"^seguridad", "una alarma"),
    (r"^altavoz / audio \((.+)\)$", r"un altavoz \1"),
    (r"^(?:altavoz|sonos$|airtunes)", "un altavoz"),
    (r"^consola \((.+)\)$", r"una consola \1"),
    (r"^consola / red$", "una consola o un equipo de red"),
    (r"^consola|^game console$", "una consola"),
    (r"^impresora / camara$", "una impresora o una cámara"),
    (r"^impresora", "una impresora"),
    (r"^nas(?: /|$)", "un disco de red (NAS)"),
    (r"^sbc / raspberry pi$", "una Raspberry Pi"),
    (r"^pc / impresora", "una PC o una impresora"),
    (r"^pc / router", "una PC o un router"),
    (r"^pc / shield", "una PC o un aparato para ver la tele"),
    (r"^pc (?:\(windows\)|/ servidor windows)$", "una PC con Windows"),
    (r"^pc / servidor \(linux\)$", "una PC con Linux"),
    (r"^(?:pc|computadora)(?: |$)", "una PC"),
    (r"^reloj", "un reloj conectado"),
    (r"^iot \(puente (.+)\)$", r"el puente de unas luces \1"),
    (r"^iot(?: |$)", "un aparato de casa conectado"),
    (r"^(apple|samsung|huawei|xiaomi|google|amazon|hisense)(?: /.*)?$", r"un equipo de \1"),
))


@lru_cache(maxsize=512)
def tipo_llano(tipo: str) -> str:
    """«Movil (Android)» → «un móvil Android»; un tipo desconocido, entre comillas."""
    for patron, frase in _TIPO_LLANO:
        hallado = patron.search(tipo.strip())
        if hallado:
            return hallado.expand(frase).replace("/", " o ")
    return f"«{tipo}»"


# Lo que dice cada fuente de un TIPO, como razon suelta. El fabricante va aparte.
_LO_DICE = {
    "DHCP (sistema del equipo)": "lo dice al conectarse",
    "DHCP (nombre que da el equipo)": "lo dice el nombre que da al conectarse",
    "DHCP del router (MAC exacta)": "lo dice el router",
    "Tabla de clientes del router": "lo dice el router",
    "Alias del router (MAC exacta)": "lo dice el nombre que tiene en el router",
    "DNS inverso": "lo dice el nombre que tiene en la red",
    "mDNS/Bonjour": "lo anuncia en la red",
    "SSDP/UPnP": "lo anuncia en la red",
    "WS-Discovery/ONVIF": "se anuncia como cámara",
    "NetBIOS": "lo dice su nombre de Windows",
    "SNMP sysName": "lo dice su configuración",
    "SNMP sysDescr": "lo dice su configuración",
    "Dahua (descubrimiento propio)": "lo dice el propio aparato cuando se le pregunta",
    "Servicios de red": "lo indican los servicios que ofrece",
    "Familia del modelo": "lo dice su modelo",
    "Puerta de enlace de la red": "por él sale a internet la red",
    "Adaptador de esta PC": "es un adaptador de esta computadora",
    "Nombre de esta PC": "tiene el nombre de esta computadora",
    "Nombre asignado por el usuario": "lo dice el nombre que le pusiste",
    "Heuristica OUI confirmada por el nombre del usuario": "lo dice el nombre que le pusiste",
}
_LO_DICE_PREFIJO = (("HTTP", "lo dice su página web"), ("Huella web", "lo dice su página web"),
                    ("DNS-SD", "lo anuncia en la red"), ("Tipo declarado en el router", "lo dice el router"))


def _lo_dice(source: object) -> Optional[str]:
    texto = str(source or "")
    return _LO_DICE.get(texto) or next((f for p, f in _LO_DICE_PREFIJO if texto.startswith(p)), None)


def _marca(row: dict, profile: dict) -> Optional[str]:
    """La marca corta, o None si no se sabe (una direccion cambiante no la dice)."""
    marca = str(short_vendor(profile.get("manufacturer") or row.get("vendor")) or "").strip()
    return None if not marca or marca.lower().startswith(("mac aleatoria", "unknown", "desconocido")) else marca


def summary(row: dict, profile: dict) -> Optional[str]:
    """Frase llana de por que se cree que es lo que es, o None si no hay nada.

    «Creemos que es un móvil Android: lo dice al conectarse, y su fabricante es
    Samsung.» Primero va lo que sostiene el tipo, de mas a menos confianza, y luego
    el fabricante y el modelo: son hechos que ayudan, no la prueba.
    """
    profile = profile or {}
    tipo = profile.get("detected_type")
    evidence = sorted((item for item in (profile.get("evidence") or []) if item.get("value")
                       and item.get("kind") in {"type", "manufacturer", "model", "name"}),
                      key=lambda item: int(item.get("confidence") or 0), reverse=True)
    if not tipo and not evidence:
        return None

    def valor(kind: str) -> Optional[str]:
        return next((str(item["value"]) for item in evidence if item["kind"] == kind), None)
    marca = _marca({}, {"manufacturer": valor("manufacturer")}) or _marca(row, profile)
    modelo = apple_models.comercial(valor("model")) or valor("model")
    if not tipo:
        if marca:
            return f"Solo se sabe que su fabricante es {marca}" + (f" y su modelo, {modelo}." if modelo else ".")
        if modelo:
            return f"Solo se sabe que su modelo es {modelo}."
        nombre = valor("name")
        return f"No se sabe qué es: solo que se llama «{nombre}»." if nombre else None
    de_tipo = [item for item in evidence if item["kind"] == "type"]
    que = tipo_llano(str(tipo))
    # Un tipo que sale solo del fabricante o del nombre en la red (50) es una conjetura: se dice asi.
    if max((int(item.get("confidence") or 0) for item in de_tipo), default=0) < 60:
        return f"Podría ser {que}: {_en_que_se_apoya(row, marca, modelo)}."
    # «Nombre/modelo» mira los dos juntos: solo se cita lo que de verdad se conoce.
    nombre = valor("name") or (row or {}).get("hostname")
    propias = {"Nombre/modelo": "lo dicen su nombre y su modelo" if nombre and modelo else
               "lo dice su modelo" if modelo else "lo dice su nombre"}
    razones = list(dict.fromkeys(filter(None, (
        propias.get(str(item.get("source"))) or _lo_dice(item.get("source")) for item in de_tipo))))[:2]
    if marca:
        razones.append(f"su fabricante es {marca}")
    if modelo and len(razones) < 3 and "lo dice su modelo" not in razones:
        razones.append(f"su modelo es {modelo}")
    return f"Creemos que es {que}" + (f": {_unir(razones)}." if razones else ".")


def _en_que_se_apoya(row: dict, marca: Optional[str], modelo: Optional[str]) -> str:
    """La pista de una conjetura, que puede ser el fabricante o el nombre con el que se presenta."""
    por_nombre = infer_device_type(None, str((row or {}).get("hostname") or "")) is not None
    hechos = [t for t in (marca and f"su fabricante es {marca}",
                          modelo and (f"su modelo, {modelo}" if marca and not por_nombre else f"su modelo es {modelo}")) if t]
    if por_nombre:
        return _unir(["lo dice el nombre que tiene en la red", *hechos]) if hechos else \
            "solo lo dice el nombre que tiene en la red"
    return f"solo se sabe que {' y '.join(hechos)}" if hechos else "no hay nada que lo confirme"


def _unir(partes: list[str]) -> str:
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + ", y " + partes[-1]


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


def next_step(reason: Optional[str], equipo: Optional[str] = None) -> Optional[str]:
    """Que hacer; `equipo` es el nombre con el que sale en la lista, para buscarlo ahi."""
    paso = _SIGUIENTE_PASO.get(reason or "")
    return paso and paso.replace("{equipo}", f"«{equipo}»" if equipo else "este equipo")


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
