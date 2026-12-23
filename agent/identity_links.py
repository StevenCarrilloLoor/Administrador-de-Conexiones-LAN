"""Vinculos de identidad: "probablemente el mismo equipo", con evidencia.

Un mismo equipo fisico aparece varias veces en el inventario cuando cambia de
MAC: los moviles usan una MAC privada distinta en cada red Wi-Fi, un portatil
tiene tarjeta de cable y Wi-Fi, un router tiene interfaz WAN y LAN. En la
captura real, "IPHONE MARINA" figura con tres MAC privadas en tres redes y
"MARINA_LEGION" con dos MAC en dos redes.

``find_related`` propone agrupaciones SOLO a partir de evidencia observada
(nombres anunciados por el propio equipo, numero de serie, el nombre que puso
el usuario, MAC contiguas del mismo fabricante) y las corrobora o veta con el
resto (modelo, fabricante anunciado, tipo, puertos, presencia simultanea). No
hay coincidencias aproximadas ni suposiciones: dos registros sin una senal
compartida nunca se agrupan. Es una funcion pura: no toca la red ni la base.
"""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Mapping, Optional, Union

from db.repositories import parse_iso

from .device_type import familia_de_tipo

# Ayudantes del motor de identidad (mismo bloque): asi un nombre que la
# identificacion no considera informativo tampoco sirve para vincular.
from .en_palabras import MESES
from .identity_service import (
    _ALIAS_DEL_ROUTER,
    _modelo,
    _name_value,
    _norm_key,
    _serial_like,
    informative_name,
    reclassify_profile,
)
from .oui import brand_of, is_locally_administered, short_vendor

MIN_LINK_CONFIDENCE = 60
# Dos registros solo "coexisten" si sus intervalos de presencia se solapan mas
# que esto: un movil que rota su MAC privada deja la vieja y estrena la nueva
# con segundos de diferencia, y eso no es coexistir.
COEXISTENCE_TOLERANCE_SECONDS = 300
# Un nombre compartido por mas registros que esto no identifica a nadie.
MAX_HOLDERS_PER_NAME = 8
# Diferencia maxima entre MAC globales para considerarlas "contiguas"
# (WAN/LAN de un router, cable/Wi-Fi de un portatil: +1..+4 habitualmente).
MAX_MAC_DELTA = 4
# Con una de las dos siendo la puerta de enlace de su red: es como se ve un
# router por dentro y por fuera. No llega a los 85 de «usar su nombre» ni a los 80 de
# «un bloqueado ha vuelto»: ese aviso aconseja bloquear, y aqui seria el propio router.
BASE_ROUTER_POR_FUERA = 78

# Fuerza base de cada senal positiva.
_BASE = {"serie": 97, "direccion-real": 97, "misma-tarjeta": 90, "unico": 88,
         "anunciado": 85, "dns": 80, "usuario": 75, "mac-contigua": 68}
_KIND_LABEL = {
    "serie": "Mismo numero de serie",
    "direccion-real": "Misma dirección de fábrica",
    "misma-tarjeta": "Misma tarjeta de red",
    "unico": "Mismo nombre de equipo anunciado",
    "anunciado": "Mismo nombre anunciado",
    "dns": "Mismo nombre en el DNS local",
    "usuario": "Mismo nombre que le asignaste",
    "mac-contigua": "Direcciones físicas seguidas y del mismo fabricante",
}

_USER_TYPE_SOURCES = {
    "Nombre asignado por el usuario",
    "Heuristica OUI confirmada por el nombre del usuario",
}
_COMMON_WEB_PORTS = {80, 443}


@dataclass
class _Node:
    id: int
    names: dict[str, tuple[str, str, str]] = field(default_factory=dict)  # clave -> (clase, texto, fuente)
    customs: dict[str, str] = field(default_factory=dict)                # clave -> texto
    serials: set[str] = field(default_factory=set)
    model_key: Optional[str] = None
    model: Optional[str] = None
    brand: Optional[str] = None         # fabricante ANUNCIADO (no el OUI)
    family: Optional[str] = None
    family_conf: int = 0
    family_independent: bool = False    # el tipo no sale del nombre del usuario
    ports: frozenset = frozenset()
    subnet: Optional[str] = None
    ip: Optional[str] = None
    interval: Optional[tuple[datetime, datetime]] = None
    oui: Optional[int] = None
    mac_int: Optional[int] = None
    reales: frozenset = frozenset()     # direcciones de fabrica que el equipo dijo tener
    puede_ser_apple: bool = False
    cola: Optional[int] = None          # los 5 ultimos octetos de su direccion
    puerta: bool = False                # fue la puerta de enlace de su red
    marca: Optional[str] = None         # la anunciada o, si no, la del prefijo


@dataclass
class _Candidate:
    a: int
    b: int
    kind: str
    base: int
    evidence: list[str]
    token: str  # valor de la senal mas fuerte, para la clave estable del grupo


def _link_key(value: object, de_persona: bool = False) -> Optional[str]:
    """Clave de comparacion: sin acentos, sin dominio local, separadores unificados."""
    text = _name_value(value, de_persona)
    if not text:
        return None
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    key = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return key or None


def _subnet(ip: object) -> Optional[str]:
    try:
        address = ipaddress.ip_address(str(ip or ""))
    except ValueError:
        return None
    if address.version != 4:
        return None
    return str(ipaddress.ip_network(f"{address}/24", strict=False))


def _mac_parts(mac: object) -> tuple[Optional[int], Optional[int]]:
    hexchars = re.sub(r"[^0-9A-Fa-f]", "", str(mac or ""))
    if len(hexchars) != 12 or is_locally_administered(hexchars):
        return None, None
    value = int(hexchars, 16)
    return value >> 24, value


_ANUNCIO_DE_APPLE = re.compile(r"((?:[0-9a-f]{2}:){5}[0-9a-f]{2})@", re.I)


def direcciones_anunciadas(profile: dict) -> frozenset:
    """La direccion de fabrica que un iPhone o iPad dice en su propio anuncio.

    Es lo unico guardado que no cambia aunque el telefono estrene direccion en
    cada red. Va antes de la @; lo de detras es otra direccion, la de la red. Es
    un dato de la persona: no se escribe en frases, claves ni registros.
    """
    halladas = set()
    for item in profile.get("services") or []:
        if isinstance(item, dict) and str(item.get("name") or "").lower().startswith("_apple-mobdev2."):
            anuncio = _ANUNCIO_DE_APPLE.match(str(item.get("instance") or ""))
            value = _mac_parts(anuncio.group(1))[1] if anuncio else None
            if value and not value >> 40 & 1:
                halladas.add(value)
    return frozenset(halladas)


def _cola(mac: object) -> Optional[int]:
    """Los 5 ultimos octetos. Con casi todo a cero la invento un programa, no es de una tarjeta."""
    hexchars = re.sub(r"[^0-9A-Fa-f]", "", str(mac or ""))
    value = int(hexchars[2:], 16) if len(hexchars) == 12 else 0
    return value if value >> 24 else None


def _tcp_ports(profile: dict) -> frozenset:
    ports = set()
    for value in profile.get("open_ports") or []:
        try:
            ports.add(int(value))
        except (TypeError, ValueError):
            continue
    for item in profile.get("services") or []:
        if isinstance(item, dict) and str(item.get("protocol") or "").lower() == "tcp":
            try:
                port = int(item.get("port") or 0)
            except (TypeError, ValueError):
                continue
            if 0 < port < 65536:
                ports.add(port)
    return frozenset(ports)


def _name_class(source: object) -> str:
    text = str(source or "").lower()
    if text.startswith(("netbios", "mdns", "dns-sd (instancia)")):
        return "unico"
    if text.startswith("dns inverso"):
        return "dns"
    return "anunciado"


def _serials_from(raw: dict, model: Optional[str]) -> set[str]:
    """Numeros de serie que el equipo anuncio (nombre "modelo-serie" o instancia DNS-SD)."""
    serials: set[str] = set()
    model_text = str(model or "")
    for item in raw.get("evidence") or []:
        if not isinstance(item, dict) or item.get("kind") != "name":
            continue
        value = str(item.get("value") or "")
        if model_text and value.lower().startswith(model_text.lower()):
            tail = value[len(model_text):].strip(" -_/")
            if tail and _serial_like(tail):
                serials.add(tail.upper())
    for item in raw.get("services") or []:
        instance = str((item or {}).get("instance") or "") if isinstance(item, dict) else ""
        if instance and _serial_like(instance):
            serials.add(instance.upper())
    return serials


def _build_node(device: dict, raw_profile: Optional[dict]) -> _Node:
    raw = raw_profile or {}
    # Incluso sin perfil: la fila aporta tipo por OUI/hostname y nombre de usuario.
    profile = reclassify_profile(device, raw)
    node = _Node(id=int(device["id"]))
    model = profile.get("model") or _modelo(raw.get("model"))
    manufacturers = (profile.get("manufacturer"), device.get("vendor"))

    def add_name(value: object, source: str) -> None:
        de_persona = source == _ALIAS_DEL_ROUTER
        if not informative_name(value, manufacturers=manufacturers, model=model, de_persona=de_persona):
            return
        key = _link_key(value, de_persona)
        if not key:
            return
        cls = _name_class(source)
        current = node.names.get(key)
        if current is None or _BASE[cls] > _BASE[current[0]]:
            node.names[key] = (cls, str(_name_value(value, de_persona)), source)

    for item in profile.get("evidence") or []:
        if item.get("kind") == "name":
            add_name(item.get("value"), str(item.get("source") or ""))
    add_name(device.get("hostname"), "DNS inverso")
    for item in raw.get("services") or []:
        if isinstance(item, dict) and str(item.get("name") or "").startswith("_"):
            instance = item.get("instance")
            if instance and not _serial_like(str(instance)):
                add_name(instance, "DNS-SD (instancia)")
    # El nombre del usuario tambien debe distinguir: "Dahua" o "router" no.
    custom = device.get("custom_name")
    custom_key = _link_key(custom, de_persona=True)
    if custom_key and informative_name(custom, manufacturers=manufacturers, model=model, de_persona=True):
        node.customs[custom_key] = str(_name_value(custom, de_persona=True))
    node.serials = _serials_from(raw, model)
    if model:
        node.model = str(model)
        node.model_key = _norm_key(model) or None
    manufacturer_item = next((item for item in profile.get("evidence") or []
                              if item.get("kind") == "manufacturer"), None)
    if manufacturer_item and manufacturer_item.get("source") != "OUI MAC":
        value = str(manufacturer_item.get("value") or "")
        node.brand = brand_of(value) or short_vendor(value)
    type_item = next((item for item in profile.get("evidence") or []
                      if item.get("kind") == "type"), None)
    if type_item:
        node.family = familia_de_tipo(type_item.get("value"))
        node.family_conf = int(type_item.get("confidence") or 0)
        node.family_independent = type_item.get("source") not in _USER_TYPE_SOURCES
    node.ports = _tcp_ports(raw)
    node.ip = str(device.get("ip") or "") or None
    node.subnet = _subnet(device.get("ip"))
    first, last = parse_iso(device.get("first_seen")), parse_iso(device.get("last_seen"))
    if first and last:
        node.interval = (min(first, last), max(first, last))
    node.oui, node.mac_int = _mac_parts(device.get("mac"))
    node.cola = _cola(device.get("mac"))
    node.puerta = device.get("device_type") == "Router / Gateway"
    node.marca = node.brand or short_vendor(device.get("vendor"))
    node.reales = direcciones_anunciadas(raw)
    # Un repetidor puede dar por suyo el anuncio de un telefono de otra red.
    vendor = str(device.get("vendor") or "")
    node.puede_ser_apple = (
        (not vendor or is_locally_administered(str(device.get("mac") or "")) or brand_of(vendor) == "Apple")
        and node.brand in (None, "Apple") and familia_de_tipo(device.get("device_type")) != "red")
    return node


def _lazo_directo(a: _Node, b: _Node) -> str:
    """La senal que los hace el mismo aparato aunque el resto no cuadre; "" si no hay."""
    if a.serials & b.serials:
        return "serie"
    if a.puede_ser_apple and b.puede_ser_apple and (
            a.reales & b.reales or a.mac_int in b.reales or b.mac_int in a.reales):
        return "direccion-real"
    # Quien crea su propia red Wi-Fi le pone la direccion de su tarjeta con el
    # principio cambiado. Dos de fabrica con ese final son de dos fabricantes.
    if a.cola is not None and a.cola == b.cola and (a.mac_int is None or b.mac_int is None):
        return "misma-tarjeta"
    return ""


def _coexist(a: _Node, b: _Node) -> bool:
    """Ambos presentes a la vez en la misma red: dos equipos distintos (salvo multi-tarjeta)."""
    if not a.subnet or a.subnet != b.subnet or not a.interval or not b.interval:
        return False
    overlap = (min(a.interval[1], b.interval[1]) - max(a.interval[0], b.interval[0]))
    return overlap.total_seconds() > COEXISTENCE_TOLERANCE_SECONDS


def _placeholder(holders: list[_Node], protocol_unique: bool) -> bool:
    """Un nombre que llevan A LA VEZ dos equipos de la misma red no identifica.

    Es lo que separa "IPHONE MARINA" (tres MAC, cada una en su red y en su
    momento) de "Telefono X" (un rotulo que el usuario puso a muchos moviles
    conectados a la vez). Un nombre unico por protocolo (NetBIOS, mDNS) no
    puede repetirse en una red: si coincide, es el mismo equipo con dos tarjetas.
    """
    if len(holders) > MAX_HOLDERS_PER_NAME:
        return True
    if protocol_unique:
        return False
    return any(_coexist(a, b) for i, a in enumerate(holders) for b in holders[i + 1:])


def _veto(a: _Node, b: _Node, kind: str) -> Optional[str]:
    """Evidencia que demuestra que NO son el mismo equipo."""
    if a.serials and b.serials and not (a.serials & b.serials):
        return "numeros de serie distintos"
    if kind in ("serie", "direccion-real", "misma-tarjeta"):
        return None
    if a.model_key and b.model_key and a.model_key not in b.model_key \
            and b.model_key not in a.model_key:
        return f"modelos distintos ({a.model} / {b.model})"
    if a.brand and b.brand and a.brand.lower() != b.brand.lower():
        return f"fabricantes anunciados distintos ({a.brand} / {b.brand})"
    if (a.family and b.family and a.family != b.family
            and a.family_conf >= 85 and b.family_conf >= 85):
        return "tipos de equipo incompatibles"
    return None


def _score(candidate: _Candidate, a: _Node, b: _Node) -> tuple[int, list[str]]:
    """Confianza final del vinculo y notas de corroboracion."""
    score = candidate.base
    notes: list[str] = []
    if candidate.kind != "mac-contigua":
        if a.model_key and a.model_key == b.model_key:
            score += 5
            notes.append(f"mismo modelo {a.model}")
        if (a.family and a.family == b.family
                and a.family_independent and b.family_independent):
            score += 3
            notes.append("mismo tipo de equipo")
        shared = (a.ports & b.ports) - _COMMON_WEB_PORTS
        union = a.ports | b.ports
        if shared and len(a.ports & b.ports) * 2 >= len(union):
            score += 3
            notes.append("mismos puertos abiertos (" + ", ".join(map(str, sorted(shared))) + ")")
    if a.family and b.family and a.family != b.family:
        score -= 8
        notes.append("tipos detectados distintos (inferencia debil)")
    if candidate.kind != "direccion-real" and _coexist(a, b):
        score -= 5
        notes.append("presentes a la vez en la misma red (equipo con dos interfaces)")
    elif a.subnet and b.subnet and a.subnet != b.subnet:
        notes.append("vistos en redes distintas")
    cap = 99 if candidate.kind == "serie" else 97
    return max(0, min(cap, score)), notes


def _router_por_fuera(a: _Node, b: _Node) -> Optional[str]:
    """La frase si una de las dos filas es el router que daba una red y la otra, su lado de fuera.

    En pasado y con la fecha: solo consta que lo hacia cuando se vio. La red se nombra si
    su direccion era la de un router; si no, la guardada puede ser de otra red donde estuvo despues.
    """
    if a.puerta == b.puerta:
        return None
    dentro, fuera = (a, b) if a.puerta else (b, a)
    router = " ".join(filter(None, ("router", dentro.marca or fuera.marca, dentro.model or fuera.model)))
    if str(dentro.ip).rsplit(".", 1)[-1] not in ("1", "254"):
        return f"parece el mismo {router}, visto por dentro y por fuera"
    red = dentro.subnet.rsplit(".", 1)[0] + ".x"
    frase = f"parece el {router} que repartía la red {red}, visto por fuera"
    if dentro.interval:
        dia = dentro.interval[1].astimezone()
        frase += f"; lo repartía la última vez que se vio ahí, el {dia.day} {MESES[dia.month - 1]} de {dia.year}"
    return frase


def _candidates(nodes: dict[int, _Node]) -> dict[tuple[int, int], _Candidate]:
    found: dict[tuple[int, int], _Candidate] = {}

    def offer(a: int, b: int, kind: str, evidence: str, token: str, base: int = 0) -> None:
        pair = (min(a, b), max(a, b))
        base = base or _BASE[kind]
        current = found.get(pair)
        if current is None:
            found[pair] = _Candidate(pair[0], pair[1], kind, base, [evidence], token)
            return
        if base > current.base:
            current.kind, current.base, current.token = kind, base, token
            current.evidence.insert(0, evidence)
        elif evidence not in current.evidence:
            current.evidence.append(evidence)

    # Indices por senal: solo se comparan registros que comparten algo.
    by_name: dict[str, list[_Node]] = {}
    by_custom: dict[str, list[_Node]] = {}
    by_serial: dict[str, list[_Node]] = {}
    by_oui: dict[int, list[_Node]] = {}
    by_real: dict[int, list[_Node]] = {}
    by_cola: dict[int, list[_Node]] = {}
    for node in nodes.values():
        for real in node.reales | {node.mac_int} - {None}:
            by_real.setdefault(real, []).append(node)
        if node.cola is not None:
            by_cola.setdefault(node.cola, []).append(node)
        for key in node.names:
            by_name.setdefault(key, []).append(node)
        for key in node.customs:
            by_custom.setdefault(key, []).append(node)
        for serial in node.serials:
            by_serial.setdefault(serial, []).append(node)
        if node.oui is not None:
            by_oui.setdefault(node.oui, []).append(node)

    for key, holders in by_name.items():
        if len(holders) < 2:
            continue
        unique = all(node.names[key][0] == "unico" for node in holders)
        if _placeholder(holders, unique):
            continue
        for i, a in enumerate(holders):
            for b in holders[i + 1:]:
                cls = min((a.names[key][0], b.names[key][0]), key=lambda c: _BASE[c])
                text = a.names[key][1]
                offer(a.id, b.id, cls, f"los dos dicen llamarse «{text}»", key)
    for key, holders in by_custom.items():
        if len(holders) < 2 or _placeholder(holders, False):
            continue
        for i, a in enumerate(holders):
            for b in holders[i + 1:]:
                offer(a.id, b.id, "usuario", f"a los dos les pusiste «{a.customs[key]}»", key)
    for serial, holders in by_serial.items():
        for i, a in enumerate(holders):
            for b in holders[i + 1:]:
                offer(a.id, b.id, "serie", f"número de serie {serial}", serial.lower())
    for kind, indice, evidence in (
            ("direccion-real", by_real, "la dijo el propio equipo al anunciarse en la red"),
            ("misma-tarjeta", by_cola,
             "sus direcciones solo cambian al principio, como hace un aparato que crea su propia red Wi-Fi")):
        for holders in indice.values():
            for i, a in enumerate(holders):
                for b in holders[i + 1:]:
                    if _lazo_directo(a, b) == kind:
                        offer(a.id, b.id, kind, evidence, f"{min(a.id, b.id)}-{max(a.id, b.id)}")
    for holders in by_oui.values():
        if len(holders) < 2:
            continue
        ordered = sorted(holders, key=lambda node: node.mac_int)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                delta = b.mac_int - a.mac_int
                if delta > MAX_MAC_DELTA:
                    break
                if not a.subnet or not b.subnet or a.subnet == b.subnet:
                    continue
                # Varias interfaces son propias de equipos de red (WAN/LAN) o
                # de un mismo tipo de equipo (cable + Wi-Fi).
                if not ("red" in (a.family, b.family)
                        or (a.family and a.family == b.family)):
                    continue
                por_fuera = _router_por_fuera(a, b)
                offer(a.id, b.id, "mac-contigua",
                      por_fuera or f"se llevan {delta}, como las de dos tarjetas de un mismo aparato",
                      f"{min(a.id, b.id)}-{max(a.id, b.id)}", BASE_ROUTER_POR_FUERA if por_fuera else 0)
    return found


def find_related(devices: Iterable[dict],
                 profiles: Union[Mapping[int, dict], Iterable[dict], None] = None,
                 *, min_confidence: int = MIN_LINK_CONFIDENCE) -> list[dict]:
    """Agrupa registros que probablemente son el mismo equipo fisico.

    Parametros
    ----------
    devices:
        Filas de ``DeviceRepository.all()`` (o equivalentes). Se usan ``id``,
        ``mac``, ``ip``, ``hostname``, ``vendor``, ``device_type``,
        ``custom_name``, ``first_seen`` y ``last_seen``.
    profiles:
        Perfiles de identidad como los devuelve
        ``DeviceProfileRepository.map_all()`` (``{device_id: perfil}``) o una
        lista de perfiles con ``device_id``. Puede faltar: entonces solo se
        usan los datos de la fila. Se reevaluan con las reglas actuales
        (``reclassify_profile``) sin modificar los originales.
    min_confidence:
        Confianza minima de un vinculo para proponerlo (por defecto 60).

    Devuelve
    --------
    Lista de grupos (solo los de 2 o mas registros), ordenada por confianza
    descendente. Cada grupo es un dict con:

    - ``key`` (str): identificador estable del grupo, ``"<senal>:<valor>@<id>"``
      (p. ej. ``"usuario:iphone-marina@22"``); no contiene MAC.
    - ``reason`` (str): explicacion legible de la senal mas fuerte y lo que la
      corrobora, en castellano.
    - ``confidence`` (int 0-100): la del vinculo MAS DEBIL necesario para unir
      el grupo (el grupo vale lo que su eslabon mas flojo).
    - ``device_ids`` (list[int]): ids de ``devices`` del grupo, ordenados.
    - ``links`` (list[dict]): cada vinculo usado, con ``device_ids`` (par),
      ``kind``, ``reason``, ``confidence`` y ``evidence`` (list[str]).

    Senales positivas (lo unico que puede crear un vinculo): numero de serie
    (97), direccion de fabrica que el propio iPhone o iPad anuncio (97), misma
    tarjeta con el principio de la direccion cambiado (90), nombre unico por
    protocolo NetBIOS/mDNS/instancia DNS-SD (88),
    nombre anunciado por SSDP/ONVIF/SNMP/router/web (85), nombre en el DNS
    local (80), nombre que asigno el usuario (75) y MAC globales contiguas del
    mismo fabricante en redes distintas, si uno es equipo de red o ambos son
    del mismo tipo (68; 80 si uno era la puerta de enlace de su red).
    Corroboran: mismo modelo (+5), mismo tipo no derivado
    del nombre del usuario (+3), mismos puertos poco comunes (+3). Penalizan:
    tipos distintos (-8) y presencia simultanea en la misma red (-5).

    Vetos (nunca se agrupan; los tres primeros vinculos solo admiten el de la
    serie): numeros de serie distintos, modelos distintos,
    fabricantes ANUNCIADOS distintos (el OUI no cuenta: un PC puede tener
    tarjetas de dos fabricantes), tipos incompatibles con confianza >= 85 en
    ambos, y nombres que llevan a la vez dos equipos de la misma red (rotulos
    como "Telefono X"), salvo nombres unicos por protocolo. La union es
    transitiva solo si ningun par del grupo resultante tiene un veto.
    """
    rows = [row for row in devices if row is not None and row.get("id") is not None]
    if isinstance(profiles, Mapping):
        profile_map = {int(key): value for key, value in profiles.items() if value}
    else:
        profile_map = {int(item["device_id"]): item for item in profiles or []
                       if item and item.get("device_id") is not None}
    nodes = {int(row["id"]): _build_node(row, profile_map.get(int(row["id"]))) for row in rows}

    edges = []
    for (a_id, b_id), candidate in _candidates(nodes).items():
        a, b = nodes[a_id], nodes[b_id]
        if _veto(a, b, candidate.kind):
            continue
        confidence, notes = _score(candidate, a, b)
        if confidence < min_confidence:
            continue
        edges.append((confidence, candidate, notes))
    # Kruskal por confianza descendente: el grupo queda unido por los vinculos
    # mas fuertes posibles, y su confianza es la del mas debil de ellos.
    edges.sort(key=lambda item: (-item[0], item[1].a, item[1].b))
    parent = {node_id: node_id for node_id in nodes}
    members = {node_id: [node_id] for node_id in nodes}
    used: dict[int, list[tuple[int, _Candidate, list[str]]]] = {}

    def root(node_id: int) -> int:
        while parent[node_id] != node_id:
            parent[node_id] = parent[parent[node_id]]
            node_id = parent[node_id]
        return node_id

    for confidence, candidate, notes in edges:
        ra, rb = root(candidate.a), root(candidate.b)
        if ra == rb:
            continue
        if any(_veto(nodes[x], nodes[y], _lazo_directo(nodes[x], nodes[y]))
               for x in members[ra] for y in members[rb]):
            continue
        if len(members[ra]) < len(members[rb]):
            ra, rb = rb, ra
        parent[rb] = ra
        members[ra].extend(members.pop(rb))
        used.setdefault(ra, []).extend(used.pop(rb, []))
        used[ra].append((confidence, candidate, notes))

    clusters = []
    for group_root, links in used.items():
        ids = sorted(members[group_root])
        links.sort(key=lambda item: (-item[0], item[1].a, item[1].b))
        best_conf, best, best_notes = links[0]
        signal = {"unico": "nombre", "anunciado": "nombre", "dns": "nombre"}.get(best.kind, best.kind)
        reason = f"{_KIND_LABEL[best.kind]}: " + "; ".join(best.evidence)
        if best_notes:
            reason += "; " + "; ".join(best_notes)
        if len(links) > 1:
            extra = sorted({_KIND_LABEL[item[1].kind].lower() for item in links[1:]}
                           - {_KIND_LABEL[best.kind].lower()})
            if extra:
                reason += "; además: " + ", ".join(extra)
        clusters.append({
            "key": f"{signal}:{best.token}@{ids[0]}",
            "reason": reason,
            "confidence": min(item[0] for item in links),
            "device_ids": ids,
            "links": [
                {
                    "device_ids": [candidate.a, candidate.b],
                    "kind": candidate.kind,
                    "reason": _KIND_LABEL[candidate.kind],
                    "confidence": confidence,
                    "evidence": [*candidate.evidence, *notes],
                }
                for confidence, candidate, notes in links
            ],
        })
    clusters.sort(key=lambda item: (-item["confidence"], -len(item["device_ids"]), item["key"]))
    return clusters
