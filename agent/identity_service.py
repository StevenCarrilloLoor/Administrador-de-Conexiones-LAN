"""Identificacion avanzada y auditable de dispositivos de la LAN.

Combina anuncios estandar (mDNS/DNS-SD, SSDP/UPnP y NetBIOS), servicios TCP
comunes y las pistas ya conocidas. Cada conclusion conserva su fuente y nivel
de confianza; si no hay evidencia suficiente no inventa nombre ni modelo.
"""
from __future__ import annotations

import ipaddress
import http.client
import json
import logging
import re
import secrets
import select
import socket
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional
from urllib.parse import unquote, urlparse

from db.database import Database
from db.repositories import (
    DeviceProfileRepository,
    DeviceRepository,
    SettingsRepository,
    parse_iso,
)
from . import apple_models, dahua_discovery
from .device_events import cambios_de_perfil, guardar_cambios, puertos_desde
from .http_fingerprint import (
    HardDeadline, contexto_de_aparato, eligible_private_ip, fingerprint_web_services, read_bounded, router_luci,
)
from .device_type import familia_de_tipo, infer_device_type
from .evidence_memory import (
    callado, chocan, confirmar, da_senales, elegir_tipo, fusionar_servicios, puntos, sigue_abierto, silencio, sin_repetir,
    ultima_vez, vigencia,
)
from .nombres import ANDROID_DE_FABRICA, NOMBRES_DE_NADIE
from .passive_listener import nombre_generico, sistema_por_vendor_class
from .oui import brand_of, contains_word, normalize_mac, short_vendor

log = logging.getLogger("lanmanager.identity")

MDNS_GROUP = ("224.0.0.251", 5353)
SSDP_GROUP = ("239.255.255.250", 1900)
WSD_GROUP = ("239.255.255.250", 3702)

# Tope de respuestas multicast por ronda: un equipo que inunda la red no debe
# convertir una ronda de 1,2 s en una cola de parseo sin fin.
MAX_MULTICAST_RESPONSES = 2048
# Las interfaces se consultan una vez y se comparten entre mDNS, SSDP y WSD,
# que arrancan a la vez.
MULTICAST_IFACE_TTL = 30.0

UPNP_DESCRIPTION_LIMIT = 512 * 1024
UPNP_DESCRIPTION_TOTAL = 3.0
# Una descripcion UPnP es estatica: se reutiliza durante 30 min (la
# identificacion periodica corre cada 15). Un fallo se recuerda solo 2 min.
UPNP_CACHE_TTL = 30 * 60
UPNP_CACHE_FAIL_TTL = 2 * 60
UPNP_CACHE_MAX = 512

MDNS_SERVICE_TYPES = (
    "_device-info._tcp.local",
    "_workstation._tcp.local",
    "_http._tcp.local",
    "_https._tcp.local",
    "_ipp._tcp.local",
    "_printer._tcp.local",
    "_googlecast._tcp.local",
    "_airplay._tcp.local",
    "_raop._tcp.local",
    "_apple-mobdev2._tcp.local",
    "_hap._tcp.local",
    "_smb._tcp.local",
    "_ssh._tcp.local",
    # M10: la MISMA pregunta de cada ronda, con mas tipos. Apple TV/HomePod/Mac
    # (rpMd = modelo), Google/Android TV, Fire TV, Spotify, ESPHome, Hue,
    # Shelly, Sonos, Matter y escaneres/impresoras seguras.
    "_companion-link._tcp.local",
    "_androidtvremote2._tcp.local",
    "_amzn-wplay._tcp.local",
    "_spotify-connect._tcp.local",
    "_esphomelib._tcp.local",
    "_hue._tcp.local",
    "_shelly._tcp.local",
    "_sonos._tcp.local",
    "_matter._tcp.local",
    "_ipps._tcp.local",
    "_scanner._tcp.local",
    # El Cudy que dirige su malla.
    "_cmagent._tcp.local",
)

# Solo conservamos claves DNS-SD que describen al equipo. Se excluyen IDs,
# claves publicas, tokens y otros campos que no ayudan a la identidad.
DNS_SD_IDENTITY_KEYS = {
    "fn", "name", "hostname", "model", "md", "am", "ty", "product",
    "manufacturer", "mfg", "usb_mfg", "usb_mdl",
    # M10: rpmd (modelo Apple en _companion-link), mdl (modelo de escaner),
    # friendly_name (ESPHome) y dn (nombre de un equipo Matter). Los ids que
    # rotan a proposito (rphn, rpha) y los ids estables (id, deviceid) NO entran
    # aqui: no son nombres y los segundos seran anclas, no evidencia de nombre.
    "rpmd", "mdl", "friendly_name", "dn",
}

COMMON_PORTS = {
    21: "FTP",
    22: "SSH",
    23: "Telnet",
    53: "DNS",
    80: "HTTP",
    139: "NetBIOS",
    443: "HTTPS",
    445: "SMB",
    515: "Impresion LPD",
    554: "Video RTSP",
    631: "Impresion IPP",
    1883: "MQTT",
    3389: "Escritorio remoto",
    5000: "Panel NAS/servicio web",
    5001: "Panel NAS seguro",
    5555: "Depuracion de Android (ADB)",
    5900: "Pantalla compartida (VNC)",
    7000: "AirPlay",
    8000: "HTTP/SDK de camara",
    8008: "Google Cast",
    8009: "Google Cast",
    8080: "HTTP alternativo",
    8443: "HTTPS alternativo",
    8883: "MQTT seguro",
    9100: "Impresion RAW",
    37777: "Camara/grabador Dahua",
    62078: "Apple Lockdown / Wi-Fi Sync",
}


def _clean(value: object, limit: int = 160) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).replace("\x00", " ").split()).strip(" .-")
    return text[:limit] or None


# Lo que un televisor se llama a si mismo mientras nadie le pone nombre: no lo
# distingue de otro, pero si dice que es (ver _tipo_de_nombre_de_fabrica).
_TELE_SIN_NOMBRE = re.compile(r"^(?:(?:smart|android|google)[ -]?)?tv$", re.I)


# Ese nombre lo escribio alguien en el router: «TV» es como llama a su tele.
_ALIAS_DEL_ROUTER = "Alias del router (MAC exacta)"
# El de la fila del equipo. Lo dijo el DNS algun dia y la columna no se vacia: que siga ahi no es que hoy lo repita nadie.
_NOMBRE_DE_LA_FILA = "DNS inverso"


def _generic_name(value: str | None, de_persona: bool = False) -> bool:
    text = (value or "").lower().rstrip(".")
    if not de_persona and (_TELE_SIN_NOMBRE.match(text) or ANDROID_DE_FABRICA.match(text)):
        return True
    return not text or text in NOMBRES_DE_NADIE or text in {
        "router", "unknown", "desconocido",
        # Nombres de fabrica que describen el tipo, no al equipo concreto.
        "ipc", "ipcam", "ip camera", "network camera", "camera", "webcam",
        "nvr", "dvr", "xvr", "mediarenderer", "media renderer",
    }


def parse_ssdp_headers(payload: bytes | str) -> dict[str, str]:
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
    lines = text.replace("\r\n", "\n").split("\n")
    result = {"_status": lines[0].strip() if lines else ""}
    for line in lines[1:]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        result[key.strip().lower()] = value.strip()
    return result


def parse_upnp_description(xml_data: bytes | str) -> dict[str, str]:
    raw = xml_data.encode("utf-8") if isinstance(xml_data, str) else xml_data
    root = ET.fromstring(raw)

    def first(name: str) -> Optional[str]:
        node = root.find(f".//{{*}}{name}")
        return _clean(node.text if node is not None else None)

    return {
        key: value for key, value in {
            "friendly_name": first("friendlyName"),
            "manufacturer": first("manufacturer"),
            "model": first("modelName") or first("modelNumber"),
            "device_type": first("deviceType"),
            "serial": first("serialNumber"),
        }.items() if value
    }


def _fetch_local_description(location: str, expected_ip: str,
                             timeout: float = 1.2,
                             total_timeout: float = UPNP_DESCRIPTION_TOTAL) -> dict[str, str]:
    """Descarga la descripcion UPnP del propio equipo que respondio al SSDP.

    Solo se acepta un LOCATION con la IP literal del que respondio: un nombre
    de host obligaba a resolver por DNS (sin limite de tiempo y filtrando a un
    servidor externo nombres que dicta cualquier equipo de la LAN). El
    intercambio completo tiene un tope de ``total_timeout`` segundos.
    """
    parsed = urlparse(location)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return {}
    try:
        expected = ipaddress.ip_address(expected_ip)
        host = ipaddress.ip_address(parsed.hostname)
        if host != expected or not expected.is_private:
            return {}
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        if parsed.scheme == "https":
            connection = http.client.HTTPSConnection(
                expected_ip, port, timeout=timeout, context=contexto_de_aparato(),
            )
        else:
            connection = http.client.HTTPConnection(expected_ip, port, timeout=timeout)
        total = max(timeout, total_timeout)
        deadline = time.monotonic() + total
        try:
            with HardDeadline(connection, total) as guard:
                connection.request("GET", target, headers={
                    "Host": expected_ip + (f":{parsed.port}" if parsed.port else ""),
                    "User-Agent": "LANManager/2.0",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                })
                response = connection.getresponse()
                if response.status < 200 or response.status >= 300:
                    return {}
                data = read_bounded(response, UPNP_DESCRIPTION_LIMIT, deadline)
        finally:
            connection.close()
        if (len(data) > UPNP_DESCRIPTION_LIMIT or guard.fired
                or time.monotonic() >= deadline):
            log.debug("Descripcion UPnP truncada o lenta en %s", location)
            return {}
        return parse_upnp_description(data)
    except ValueError:
        # LOCATION con nombre de host, puerto invalido o IP mal formada.
        return {}
    except Exception:
        log.debug("Descripcion UPnP no disponible en %s", location, exc_info=True)
        return {}


_upnp_cache: dict[tuple[str, str, str], tuple[float, dict[str, str]]] = {}
_upnp_cache_lock = threading.Lock()


def _usn_uuid(usn: str | None) -> str:
    """Parte ``uuid:...`` del USN: identifica al equipo en todas sus respuestas."""
    return str(usn or "").split("::", 1)[0].strip().lower()


def _describe_cached(ip: str, location: str, usn: str | None = None) -> dict[str, str]:
    """Descripcion UPnP con cache por (IP, LOCATION, uuid).

    El uuid entra en la clave para que otro equipo que herede la IP y publique
    la misma ruta generica ("/rootDesc.xml") no reciba la ficha del anterior.
    """
    key = (ip, location, _usn_uuid(usn))
    now = time.monotonic()
    with _upnp_cache_lock:
        hit = _upnp_cache.get(key)
        if hit is not None and hit[0] > now:
            return dict(hit[1])
    result = _fetch_local_description(location, ip)
    expires = time.monotonic() + (UPNP_CACHE_TTL if result else UPNP_CACHE_FAIL_TTL)
    with _upnp_cache_lock:
        if len(_upnp_cache) >= UPNP_CACHE_MAX:
            current = time.monotonic()
            for stale in [k for k, (until, _) in _upnp_cache.items() if until <= current]:
                del _upnp_cache[stale]
            while len(_upnp_cache) >= UPNP_CACHE_MAX:
                del _upnp_cache[min(_upnp_cache, key=lambda k: _upnp_cache[k][0])]
        _upnp_cache[key] = (expires, dict(result))
    return result


def clear_upnp_cache() -> None:
    with _upnp_cache_lock:
        _upnp_cache.clear()


# --------------------------------------------------------------------------- #
# Multicast por cada interfaz
# --------------------------------------------------------------------------- #
# Windows envia el multicast solo por la interfaz de menor metrica. En un PC
# con dos redes (cable + Wi-Fi), mDNS, SSDP y WS-Discovery quedaban ciegos en
# la otra: en la captura real, 9 camaras Dahua de 192.168.0.x no volvieron a
# aportar evidencia WS-Discovery desde el 26-07 aunque se re-identificaron a
# diario, mientras 10.1.1.x si respondia. Ahora la consulta sale por cada
# interfaz fisica activa (sin VPN ni adaptadores virtuales) y se escuchan
# todas a la vez durante la misma ventana.
_iface_cache: tuple[float, tuple[str, ...]] | None = None
_iface_lock = threading.Lock()


def _udp_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)


def _wait_readable(sockets: list, timeout: float) -> list:
    readable, _, _ = select.select(sockets, [], [], timeout)
    return readable


def _multicast_interfaces() -> tuple[str, ...]:
    """IPv4 locales de las interfaces fisicas activas, con cache corta."""
    global _iface_cache
    with _iface_lock:
        now = time.monotonic()
        if _iface_cache is not None and _iface_cache[0] > now:
            return _iface_cache[1]
        addresses: list[str] = []
        try:
            from .interfaces import list_active_subnets
            for subnet in list_active_subnets():
                value = str(getattr(subnet, "local_ip", "") or "")
                try:
                    address = ipaddress.ip_address(value)
                except ValueError:
                    continue
                if (address.version == 4 and address.is_private
                        and not address.is_loopback and value not in addresses):
                    addresses.append(value)
        except Exception:
            log.debug("No se pudieron listar las interfaces para multicast",
                      exc_info=True)
        _iface_cache = (now + MULTICAST_IFACE_TTL, tuple(addresses))
        return _iface_cache[1]


def _open_multicast_sockets(ttl: Optional[int]) -> list:
    sockets = []
    for local_ip in _multicast_interfaces():
        sock = None
        try:
            sock = _udp_socket()
            sock.bind((local_ip, 0))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                            socket.inet_aton(local_ip))
            if ttl:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
            sockets.append(sock)
        except OSError:
            log.debug("Interfaz %s no disponible para multicast", local_ip,
                      exc_info=True)
            if sock is not None:
                sock.close()
    if not sockets:
        # Sin interfaces conocidas: un socket por defecto (comportamiento previo).
        sock = _udp_socket()
        if ttl:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
            except OSError:
                log.debug("No se pudo fijar el TTL multicast", exc_info=True)
        sockets.append(sock)
    return sockets


def _multicast_exchange(payloads: Iterable[bytes], group: tuple[str, int],
                        timeout: float, *, ttl: Optional[int] = None
                        ) -> list[tuple[bytes, tuple]]:
    """Envia ``payloads`` al grupo por cada interfaz y recoge las respuestas.

    Devuelve ``(payload, direccion)`` en orden de llegada. Las respuestas se
    procesan DESPUES de la ventana de escucha: nada lento (descargas, parseo)
    puede comerse el tiempo de recepcion y perder equipos.
    """
    payloads = list(payloads)
    responses: list[tuple[bytes, tuple]] = []
    sockets: list = []
    try:
        sockets = _open_multicast_sockets(ttl)
        active = []
        for sock in sockets:
            sent = False
            for payload in payloads:
                try:
                    sock.sendto(payload, group)
                    sent = True
                except OSError:
                    log.debug("Envio multicast a %s fallido", group, exc_info=True)
            if sent:
                active.append(sock)
        deadline = time.monotonic() + max(0.1, timeout)
        while active and len(responses) < MAX_MULTICAST_RESPONSES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                readable = _wait_readable(active, min(remaining, 0.25))
            except (OSError, ValueError):
                log.debug("Espera multicast interrumpida", exc_info=True)
                break
            for sock in readable:
                try:
                    payload, address = sock.recvfrom(65535)
                except OSError:
                    # Windows entrega aqui un ICMP "port unreachable" previo.
                    continue
                responses.append((payload, address))
    except OSError:
        log.debug("Multicast no disponible para %s", group, exc_info=True)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
    return responses


def ssdp_discover(timeout: float = 1.2) -> dict[str, list[dict]]:
    """Descubre equipos UPnP y obtiene su descripcion XML local de forma acotada.

    Antes la descripcion se descargaba DENTRO del bucle de recepcion: cada
    equipo lento consumia la ventana de 1,2 s y las respuestas que quedaban en
    cola al vencer se perdian. Ahora se escucha la ventana completa y despues
    se descargan las descripciones en paralelo (maximo 8) y con cache.
    """
    request = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 1\r\n"
        "ST: ssdp:all\r\n\r\n"
    ).encode("ascii")
    results: dict[str, list[dict]] = {}
    seen: set[tuple[str, str]] = set()
    pending: dict[tuple[str, str], tuple[str, list[dict]]] = {}
    for payload, address in _multicast_exchange([request], SSDP_GROUP, timeout):
        ip = address[0]
        headers = parse_ssdp_headers(payload)
        location = headers.get("location", "")
        marker = (ip, location or headers.get("usn", ""))
        if marker in seen:
            continue
        seen.add(marker)
        item = {
            "server": _clean(headers.get("server")),
            "service_type": _clean(headers.get("st") or headers.get("nt")),
            "usn": _clean(headers.get("usn")),
            "location": location or None,
        }
        results.setdefault(ip, []).append(item)
        if location:
            pending.setdefault((ip, location), (headers.get("usn", ""), []))[1].append(item)
    if pending:
        with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
            futures = {
                pool.submit(_describe_cached, ip, location, usn): items
                for (ip, location), (usn, items) in pending.items()
            }
            for future in as_completed(futures):
                try:
                    description = future.result()
                except Exception:
                    log.debug("Descripcion UPnP descartada", exc_info=True)
                    continue
                for item in futures[future]:
                    item.update(description)
    return {
        ip: [{k: v for k, v in item.items() if v} for item in items]
        for ip, items in results.items()
    }


def _dns_name(data: bytes, offset: int, depth: int = 0) -> tuple[str, int]:
    if depth > 20:
        raise ValueError("compresion DNS excesiva")
    labels: list[str] = []
    next_offset = offset
    jumped = False
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            if not jumped:
                next_offset = offset
            break
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                raise ValueError("puntero DNS truncado")
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            suffix, _ = _dns_name(data, pointer, depth + 1)
            if suffix:
                labels.append(suffix)
            if not jumped:
                next_offset = offset + 2
            jumped = True
            break
        offset += 1
        if length > 63 or offset + length > len(data):
            raise ValueError("etiqueta DNS invalida")
        labels.append(data[offset:offset + length].decode("utf-8", "replace"))
        offset += length
        if not jumped:
            next_offset = offset
    return ".".join(labels).rstrip("."), next_offset


def _encode_dns_name(name: str) -> bytes:
    parts = []
    for label in name.rstrip(".").split("."):
        raw = label.encode("utf-8")
        if not raw or len(raw) > 63:
            raise ValueError("nombre DNS invalido")
        parts.append(bytes([len(raw)]) + raw)
    return b"".join(parts) + b"\x00"


def build_mdns_query(names: Iterable[str]) -> bytes:
    names = list(names)
    header = struct.pack("!HHHHHH", 0, 0, len(names), 0, 0, 0)
    # QCLASS con bit QU: pide respuesta unicast al puerto efimero.
    return header + b"".join(_encode_dns_name(name) + struct.pack("!HH", 12, 0x8001)
                             for name in names)


def parse_dns_records(data: bytes) -> list[dict]:
    if len(data) < 12:
        return []
    _, _, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
    offset = 12
    try:
        for _ in range(qd):
            _, offset = _dns_name(data, offset)
            offset += 4
        records = []
        for _ in range(an + ns + ar):
            name, offset = _dns_name(data, offset)
            if offset + 10 > len(data):
                break
            rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", data[offset:offset + 10])
            offset += 10
            start, end = offset, offset + rdlen
            if end > len(data):
                break
            value: object = data[start:end]
            if rtype == 1 and rdlen == 4:
                value = socket.inet_ntoa(data[start:end])
            elif rtype in {12, 5}:
                value, _ = _dns_name(data, start)
            elif rtype == 33 and rdlen >= 6:
                _, _, port = struct.unpack("!HHH", data[start:start + 6])
                target, _ = _dns_name(data, start + 6)
                value = {"port": port, "target": target}
            elif rtype == 16:
                values, pos = [], start
                while pos < end:
                    size = data[pos]
                    pos += 1
                    values.append(data[pos:pos + size].decode("utf-8", "replace"))
                    pos += size
                value = values
            records.append({
                "name": name, "type": rtype, "class": rclass & 0x7FFF,
                "ttl": ttl, "value": value,
            })
            offset = end
        return records
    except (ValueError, struct.error, UnicodeError):
        return []


def _service_from_instance(instance: str) -> Optional[str]:
    lower = instance.lower()
    pos = lower.find("._")
    return lower[pos + 1:] if pos >= 0 else None


def parse_dns_sd_txt(values: Iterable[str]) -> dict[str, str]:
    """Extrae propiedades descriptivas de un TXT DNS-SD.

    RFC 6763 define pares ``clave=valor`` y exige ignorar claves desconocidas.
    Aplicamos una lista permitida para no persistir identificadores o secretos
    accidentales publicados por un dispositivo.
    """
    result: dict[str, str] = {}
    for raw in values:
        text = str(raw)
        key, separator, value = text.partition("=")
        key = key.strip().lower()
        if not separator or key not in DNS_SD_IDENTITY_KEYS or key in result:
            continue
        cleaned = _clean(value, 200)
        if cleaned:
            result[key] = cleaned
    return result


_MALLA_CUDY = "_cmagent._tcp.local"
_FUENTE_MALLA = "DNS-SD (malla de Cudy)"


def _propiedades(instancia: str, valores: Iterable[str]) -> dict[str, str]:
    """El TXT de un anuncio. Del de la malla de Cudy, solo la version: lo demas es una direccion.

    Puede venir en una cadena por dato o todo en una, separado por «;».
    """
    if not instancia.lower().endswith("." + _MALLA_CUDY):
        return parse_dns_sd_txt(valores)
    for trozo in ";".join(map(str, valores)).split(";"):
        clave, _, valor = trozo.partition("=")
        if clave.strip().lower() == "version" and re.fullmatch(r"[\w.\-]{1,30}", valor.strip()):
            return {"version": valor.strip()}
    return {}


def _mdns_service(entry: dict, service: str, instance: str | None = None,
                  port: int = 0, properties: dict | None = None) -> None:
    item = entry["services"].setdefault(service, {"name": service})
    if instance and service != _MALLA_CUDY:         # de ese anuncio solo se guarda la version
        item["instance"] = instance
    if port:
        item["port"] = int(port)
        item["protocol"] = "tcp"
    if properties:
        item["properties"] = dict(properties)


def mdns_discover(timeout: float = 1.2) -> dict[str, dict]:
    """Recoge nombres, servicios y TXT descriptivo de DNS-SD/mDNS."""
    packet = build_mdns_query(MDNS_SERVICE_TYPES)
    by_ip: dict[str, dict] = {}
    instance_services: dict[str, str] = {}
    instance_targets: dict[str, tuple[str, int]] = {}
    for payload, address in _multicast_exchange([packet], MDNS_GROUP, timeout):
        try:
            _process_mdns_packet(payload, address[0], by_ip,
                                 instance_services, instance_targets)
        except (ValueError, TypeError, AttributeError, KeyError):
            # Un anuncio malformado se descarta solo; antes anulaba la ronda entera.
            log.debug("Respuesta mDNS invalida de %s", address[0], exc_info=True)
    return {
        ip: {"names": sorted(data["names"]),
             "services": sorted(data["services"].values(), key=lambda item: item["name"])}
        for ip, data in by_ip.items()
    }


def _process_mdns_packet(payload: bytes, source_ip: str, by_ip: dict[str, dict],
                         instance_services: dict[str, str],
                         instance_targets: dict[str, tuple[str, int]]) -> None:
    """Incorpora una respuesta mDNS al mapa por IP (estado compartido de la ronda)."""
    records = parse_dns_records(payload)
    ip_for_host = {
        str(record["name"]).lower(): str(record["value"])
        for record in records if record["type"] == 1
    }
    srv_for_instance = {
        str(record["name"]).lower(): record["value"]
        for record in records
        if record["type"] == 33 and isinstance(record["value"], dict)
    }
    txt_for_instance = {
        str(record["name"]).lower(): _propiedades(str(record["name"]), record["value"])
        for record in records
        if record["type"] == 16 and isinstance(record["value"], list)
    }
    by_ip.setdefault(source_ip, {"names": set(), "services": {}})

    def ajeno(anuncio: str, target_ip: str) -> bool:
        # Quien dirige la malla solo cuenta si lo dice el mismo, no otro que lo repite.
        return target_ip != source_ip and anuncio.lower().endswith(_MALLA_CUDY)

    for record in records:
        name, value, rtype = str(record["name"]), record["value"], record["type"]
        if name.lower().rstrip(".").endswith((".in-addr.arpa", ".ip6.arpa")):
            continue                        # de quien es una direccion: no es un servicio
        if rtype == 12 and isinstance(value, str):
            service = name.lower()
            instance_key = value.lower()
            instance_services[instance_key] = service
            instance_name = value.split("._", 1)[0].replace("\\032", " ")
            srv = srv_for_instance.get(instance_key, {})
            target = str(srv.get("target", "")).lower()
            target_ip = ip_for_host.get(
                target, instance_targets.get(instance_key, (source_ip, 0))[0]
            )
            port = int(srv.get("port") or
                       instance_targets.get(instance_key, ("", 0))[1] or 0)
            if target:
                instance_targets[instance_key] = (target_ip, port)
            if ajeno(name, target_ip):
                continue
            target_entry = by_ip.setdefault(
                target_ip, {"names": set(), "services": {}}
            )
            if instance_name:
                target_entry["names"].add(instance_name)
            _mdns_service(
                target_entry, service, instance_name, port,
                txt_for_instance.get(instance_key),
            )
        elif rtype == 33 and isinstance(value, dict):
            instance_key = name.lower()
            target = str(value.get("target", "")).lower()
            target_ip = ip_for_host.get(target, source_ip)
            port = int(value.get("port") or 0)
            instance_targets[instance_key] = (target_ip, port)
            if ajeno(name, target_ip):
                continue
            target_entry = by_ip.setdefault(target_ip, {"names": set(), "services": {}})
            host_name = target.removesuffix(".local")
            if host_name:
                target_entry["names"].add(host_name)
            service = instance_services.get(instance_key) or _service_from_instance(name)
            if service:
                instance_name = name.split("._", 1)[0].replace("\\032", " ")
                _mdns_service(
                    target_entry, service, instance_name, port,
                    txt_for_instance.get(instance_key),
                )
        elif rtype == 16 and isinstance(value, list):
            instance_key = name.lower()
            properties = _propiedades(name, value)
            target_ip, port = instance_targets.get(instance_key, (source_ip, 0))
            if ajeno(name, target_ip):
                continue
            target_entry = by_ip.setdefault(
                target_ip, {"names": set(), "services": {}}
            )
            service = instance_services.get(instance_key) or _service_from_instance(name)
            if service:
                instance_name = name.split("._", 1)[0].replace("\\032", " ")
                _mdns_service(
                    target_entry, service, instance_name, port, properties,
                )
        elif rtype == 1 and isinstance(value, str):
            host_name = name.removesuffix(".local")
            target_entry = by_ip.setdefault(value, {"names": set(), "services": {}})
            if host_name:
                target_entry["names"].add(host_name)


def build_wsd_probe(legacy: bool = False, message_id: str | None = None) -> bytes:
    """Construye un Probe WS-Discovery sin filtro (WSD y ONVIF)."""
    addressing = (
        "http://schemas.xmlsoap.org/ws/2004/08/addressing"
        if legacy else
        "http://www.w3.org/2005/08/addressing"
    )
    discovery = (
        "http://schemas.xmlsoap.org/ws/2005/04/discovery"
        if legacy else
        "http://docs.oasis-open.org/ws-dd/ns/discovery/2009/01"
    )
    target = (
        "urn:schemas-xmlsoap-org:ws:2005:04:discovery"
        if legacy else
        "urn:docs-oasis-open-org:ws-dd:ns:discovery:2009:01"
    )
    action = f"{discovery}/Probe"
    mid = message_id or f"urn:uuid:{uuid.uuid4()}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        f'xmlns:a="{addressing}" '
        f'xmlns:d="{discovery}">'
        "<s:Header>"
        f"<a:Action>{action}</a:Action>"
        f"<a:MessageID>{mid}</a:MessageID>"
        f"<a:To>{target}</a:To>"
        "</s:Header><s:Body><d:Probe/></s:Body></s:Envelope>"
    ).encode("utf-8")


def _xml_texts(node: ET.Element, local_name: str) -> list[str]:
    values = []
    for child in node.iter():
        if child.tag.rsplit("}", 1)[-1] == local_name:
            value = _clean(child.text, 2048)
            if value:
                values.append(value)
    return values


# ONVIF guarda el sitio con su clase delante ("location/floor/2"). El pais no es
# un sitio de la casa: las camaras lo traen de fabrica ("location/country/china"),
# y leido como «Ubicacion» parecia que estuvieran conectadas a China.
_CLASE_DE_SITIO = re.compile(r"^(country|city|building|floor|room)(?: +(.*))?$")
_SITIO_LLANO = {"building": "edificio ", "floor": "piso "}
_SITIOS_DE_FABRICA = {"china", "hangzhou", "shenzhen"}


def _ubicacion(value: object) -> Optional[str]:
    """Donde dice que esta, sin la clase de sitio; None si es lo que trae de fabrica."""
    text = _clean(value)
    clase = _CLASE_DE_SITIO.match(text or "")
    if clase:
        text = None if clase[1] == "country" else _clean(clase[2])
        text = text and _SITIO_LLANO.get(clase[1], "") + text
    return None if not text or text.lower() in _SITIOS_DE_FABRICA else text


def _wsd_scope_value(scopes: Iterable[str], category: str) -> Optional[str]:
    marker = f"/{category.lower()}/"
    for scope in scopes:
        lower = scope.lower()
        position = lower.find(marker)
        if position < 0:
            continue
        value = unquote(scope[position + len(marker):]).replace("/", " ")
        cleaned = _ubicacion(value) if category == "location" else _clean(value, 160)
        if cleaned and cleaned.lower() not in {"unknown", "device"}:
            return cleaned
    return None


def parse_wsd_response(payload: bytes | str) -> list[dict]:
    """Extrae tipos, scopes y endpoints de ProbeMatches WSD/ONVIF."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else payload
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError):
        return []
    matches = [
        node for node in root.iter()
        if node.tag.rsplit("}", 1)[-1] == "ProbeMatch"
    ]
    results = []
    for match in matches:
        scopes = []
        for text in _xml_texts(match, "Scopes"):
            scopes.extend(text.split())
        types = []
        for text in _xml_texts(match, "Types"):
            types.extend(text.split())
        xaddrs = []
        for text in _xml_texts(match, "XAddrs"):
            xaddrs.extend(text.split())
        addresses = _xml_texts(match, "Address")
        item = {
            "endpoint": addresses[0] if addresses else None,
            "types": sorted(set(types)),
            "scopes": sorted(set(scopes)),
            "xaddrs": sorted(set(xaddrs)),
            "name": _wsd_scope_value(scopes, "name"),
            "hardware": _wsd_scope_value(scopes, "hardware"),
            "location": _wsd_scope_value(scopes, "location"),
        }
        results.append({key: value for key, value in item.items() if value})
    return results


def wsd_discover(timeout: float = 1.2) -> dict[str, list[dict]]:
    """Descubre WSD/DPWS y ONVIF por multicast local, sin autenticarse."""
    results: dict[str, list[dict]] = {}
    seen: set[tuple[str, str]] = set()
    probes = [build_wsd_probe(legacy=False), build_wsd_probe(legacy=True)]
    for payload, address in _multicast_exchange(probes, WSD_GROUP, timeout, ttl=2):
        ip = address[0]
        try:
            if not ipaddress.ip_address(ip).is_private:
                continue
        except ValueError:
            continue
        for item in parse_wsd_response(payload):
            marker = (
                ip,
                str(item.get("endpoint") or
                    " ".join(item.get("xaddrs", [])) or
                    " ".join(item.get("types", []))),
            )
            if marker in seen:
                continue
            seen.add(marker)
            results.setdefault(ip, []).append(item)
    return results


def _netbios_encoded_name() -> bytes:
    raw = b"*" + b"\x00" * 15
    encoded = bytearray()
    for byte in raw:
        encoded.extend((65 + (byte >> 4), 65 + (byte & 0x0F)))
    return bytes([32]) + bytes(encoded) + b"\x00"


def parse_netbios_node_status(data: bytes) -> Optional[str]:
    if len(data) < 12:
        return None
    try:
        qd, an = struct.unpack("!HH", data[4:8])
        offset = 12
        for _ in range(qd):
            _, offset = _dns_name(data, offset)
            offset += 4
        for _ in range(an):
            _, offset = _dns_name(data, offset)
            rtype, _, _, rdlen = struct.unpack("!HHIH", data[offset:offset + 10])
            offset += 10
            end = offset + rdlen
            if rtype == 0x21 and offset < len(data):
                count = data[offset]
                pos = offset + 1
                candidates = []
                for _ in range(count):
                    if pos + 18 > end:
                        break
                    name = data[pos:pos + 15].decode("ascii", "ignore").strip()
                    suffix = data[pos + 15]
                    flags = struct.unpack("!H", data[pos + 16:pos + 18])[0]
                    if name and not (flags & 0x8000):
                        candidates.append((0 if suffix == 0x00 else 1, name))
                    pos += 18
                if candidates:
                    return sorted(candidates)[0][1]
            offset = end
    except (ValueError, struct.error):
        return None
    return None


def _unicast_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def _request_id(bits: int) -> int:
    # Aleatorio de verdad: el reloj hacia predecible el identificador y un
    # equipo de la LAN podia colar una respuesta falsa (nombre o sysDescr).
    return secrets.randbits(bits)


def _udp_exchange(ip: str, port: int, payload: bytes, timeout: float,
                  accept) -> Optional[bytes]:
    """Envia ``payload`` y espera la primera respuesta VALIDA del propio equipo.

    Antes se abandonaba al primer datagrama recibido: uno ajeno (otra IP u otra
    transaccion) hacia perder la respuesta buena que llegaba despues. Ahora se
    descartan y se sigue esperando hasta agotar el mismo plazo total.
    """
    sock = _unicast_socket()
    try:
        deadline = time.monotonic() + max(0.05, timeout)
        sock.sendto(payload, (ip, port))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            sock.settimeout(remaining)
            data, address = sock.recvfrom(65535)
            if address and address[0] == ip and accept(data):
                return data
    except OSError:
        return None
    finally:
        sock.close()


def dahua_info(ip: str, timeout: float = 0.8) -> list[dict]:
    """Lo que un equipo Dahua contesta de si mismo. Una pregunta, sin clave y solo dentro de casa."""
    if not eligible_private_ip(ip):
        return []
    datos = _udp_exchange(ip, dahua_discovery.PUERTO, dahua_discovery.SONDA, timeout,
                          lambda data: bool(dahua_discovery.leer(data)))
    return dahua_discovery.observaciones(dahua_discovery.leer(datos)) if datos else []


def netbios_name(ip: str, timeout: float = 0.45) -> Optional[str]:
    transaction = _request_id(16)
    query = struct.pack("!HHHHHH", transaction, 0, 1, 0, 0, 0)
    query += _netbios_encoded_name() + struct.pack("!HH", 0x21, 1)
    payload = _udp_exchange(
        ip, 137, query, timeout,
        lambda data: len(data) >= 2 and struct.unpack("!H", data[:2])[0] == transaction,
    )
    return _clean(parse_netbios_node_status(payload)) if payload else None


SNMP_SYSTEM_OIDS = {
    "1.3.6.1.2.1.1.1.0": "description",
    "1.3.6.1.2.1.1.2.0": "object_id",
    "1.3.6.1.2.1.1.5.0": "name",
}


def _ber_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _ber_tlv(tag: int, payload: bytes) -> bytes:
    return bytes([tag]) + _ber_length(len(payload)) + payload


def _ber_integer(value: int) -> bytes:
    raw = int(value).to_bytes(max(1, (int(value).bit_length() + 7) // 8), "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _ber_tlv(0x02, raw)


def _ber_oid(oid: str) -> bytes:
    parts = [int(part) for part in oid.split(".")]
    if len(parts) < 2 or parts[0] not in {0, 1, 2}:
        raise ValueError("OID invalido")
    values = [parts[0] * 40 + parts[1], *parts[2:]]
    payload = bytearray()
    for value in values:
        if value < 0:
            raise ValueError("OID invalido")
        encoded = [value & 0x7F]
        value >>= 7
        while value:
            encoded.append(0x80 | (value & 0x7F))
            value >>= 7
        payload.extend(reversed(encoded))
    return _ber_tlv(0x06, bytes(payload))


def build_snmp_get(request_id: int, community: str = "public") -> bytes:
    varbinds = b"".join(
        _ber_tlv(0x30, _ber_oid(oid) + _ber_tlv(0x05, b""))
        for oid in SNMP_SYSTEM_OIDS
    )
    pdu = _ber_tlv(
        0xA0,
        _ber_integer(request_id) + _ber_integer(0) + _ber_integer(0) +
        _ber_tlv(0x30, varbinds),
    )
    return _ber_tlv(
        0x30,
        _ber_integer(1) + _ber_tlv(0x04, community.encode("ascii")) + pdu,
    )


def _ber_read(data: bytes, offset: int = 0) -> tuple[int, bytes, int]:
    if offset + 2 > len(data):
        raise ValueError("BER truncado")
    tag = data[offset]
    offset += 1
    size = data[offset]
    offset += 1
    if size & 0x80:
        count = size & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            raise ValueError("longitud BER invalida")
        size = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    end = offset + size
    if end > len(data):
        raise ValueError("BER truncado")
    return tag, data[offset:end], end


def _ber_int_value(payload: bytes) -> int:
    return int.from_bytes(payload or b"\x00", "big", signed=bool(payload and payload[0] & 0x80))


def _ber_oid_value(payload: bytes) -> str:
    values, current = [], 0
    for byte in payload:
        current = (current << 7) | (byte & 0x7F)
        if not byte & 0x80:
            values.append(current)
            current = 0
    if current or not values:
        raise ValueError("OID BER invalido")
    first_value = values.pop(0)
    first = 0 if first_value < 40 else 1 if first_value < 80 else 2
    second = first_value - first * 40
    return ".".join(str(value) for value in (first, second, *values))


def _snmp_value(tag: int, payload: bytes) -> Optional[str]:
    if tag == 0x04:
        text = payload.decode("utf-8", "replace")
        return _clean(text, 300)
    if tag == 0x06:
        try:
            return _ber_oid_value(payload)
        except ValueError:
            return None
    if tag in {0x02, 0x41, 0x42, 0x43, 0x46}:
        return str(_ber_int_value(payload))
    return None


def parse_snmp_response(data: bytes, expected_request_id: int | None = None) -> dict[str, str]:
    """Decodifica una respuesta SNMP v1/v2c acotada al grupo system."""
    try:
        tag, message, end = _ber_read(data)
        if tag != 0x30 or end != len(data):
            return {}
        offset = 0
        _, _, offset = _ber_read(message, offset)  # version
        _, _, offset = _ber_read(message, offset)  # community
        pdu_tag, pdu, offset = _ber_read(message, offset)
        if pdu_tag != 0xA2:
            return {}
        pdu_offset = 0
        tag, request_raw, pdu_offset = _ber_read(pdu, pdu_offset)
        if tag != 0x02:
            return {}
        request_id = _ber_int_value(request_raw)
        if expected_request_id is not None and request_id != expected_request_id:
            return {}
        _, error_raw, pdu_offset = _ber_read(pdu, pdu_offset)
        _, _, pdu_offset = _ber_read(pdu, pdu_offset)
        if _ber_int_value(error_raw) != 0:
            return {}
        list_tag, varbind_list, _ = _ber_read(pdu, pdu_offset)
        if list_tag != 0x30:
            return {}
        values: dict[str, str] = {}
        cursor = 0
        while cursor < len(varbind_list):
            bind_tag, binding, cursor = _ber_read(varbind_list, cursor)
            if bind_tag != 0x30:
                continue
            inner = 0
            oid_tag, oid_raw, inner = _ber_read(binding, inner)
            value_tag, value_raw, _ = _ber_read(binding, inner)
            if oid_tag != 0x06:
                continue
            oid = _ber_oid_value(oid_raw)
            value = _snmp_value(value_tag, value_raw)
            if oid in SNMP_SYSTEM_OIDS and value:
                values[SNMP_SYSTEM_OIDS[oid]] = value
        return values
    except (ValueError, UnicodeError):
        return {}


def snmp_system_info(ip: str, timeout: float = 0.45) -> dict[str, str]:
    """Lee el grupo system publico de SNMP; no cambia configuracion."""
    request_id = _request_id(31)
    packet = build_snmp_get(request_id)
    payload = _udp_exchange(
        ip, 161, packet, timeout,
        lambda data: bool(parse_snmp_response(data, request_id)),
    )
    return parse_snmp_response(payload, request_id) if payload else {}


def probe_open_ports(ip: str, ports: Iterable[int] = COMMON_PORTS,
                     timeout: float = 0.35, workers: int = 8) -> list[int]:
    """Solo completa el handshake TCP; no autentica ni envia comandos.

    Los puertos se prueban en paralelo. Antes se recorrian en serie: con 20
    puertos y 0,16 s de espera cada uno, un solo equipo que no respondiera
    consumia mas de 3 segundos, y la identificacion de toda la red se iba a
    minutos. Al repartirlos, el tiempo pasa a depender del puerto mas lento.

    El paralelismo se mantiene bajo (8) a proposito: abrir decenas de conexiones
    simultaneas contra un equipo domestico o un IoT modesto provoca descartes y
    devolveria falsos "cerrado". Con menos concurrencia se puede ademas dar mas
    margen de espera por puerto, que es lo que de verdad reduce los falsos
    negativos en Wi-Fi.
    """
    puertos = sorted({int(port) for port in ports})
    if not puertos:
        return []

    def intentar(port: int) -> Optional[int]:
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return port
        except OSError:
            return None

    abiertos: list[int] = []
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), len(puertos)))) as pool:
        for resultado in pool.map(intentar, puertos):
            if resultado is not None:
                abiertos.append(resultado)
    return sorted(abiertos)


def _txt(services: list[dict], anuncios: tuple[str, ...], clave: str) -> str:
    """Lo que dice de si mismo, en esa clave del TXT, quien anuncia uno de esos servicios."""
    return next((str(valor).lower() for item in services
                 if any(anuncio in str(item.get("name", "")).lower() for anuncio in anuncios)
                 and (valor := (item.get("properties") or {}).get(clave))), "")


# Los de Google sin pantalla. El «Google Home Hub» (hoy Nest Hub) si la tiene.
_ALTAVOZ_DE_GOOGLE = re.compile(r"^(?:google home(?! hub)|(?:google )?nest (?:mini|audio))\b")


def _type_from_services(services: list[dict], ports: list[int],
                        fabricante: object = None) -> tuple[Optional[str], int]:
    names = " ".join(str(item.get("name", "")).lower() for item in services)
    port_set = set(ports)
    if (any(token in names for token in ("_ipp.", "_printer.", "_ipps.", "_scanner."))
            or port_set & {515, 631}):
        return "Impresora", 88
    if "_googlecast." in names:
        if _ALTAVOZ_DE_GOOGLE.match(_txt(services, ("_googlecast.",), "md")):
            return "Altavoz / Audio (Google)", 90
        return "TV / Streaming (Google Cast)", 90
    if "_androidtvremote2." in names:
        return "TV / Streaming (Android/Google TV)", 90
    if "_amzn-wplay." in names:
        return "TV / Streaming (Fire TV)", 90
    # Anuncios de una marca y un tipo concretos (M10).
    if "_esphomelib." in names:
        return "IoT (ESPHome)", 92
    if "_hue." in names:
        return "IoT (puente Philips Hue)", 92
    if "_shelly." in names:
        return "IoT (Shelly)", 92
    if "_sonos." in names:
        return "Altavoz / Audio (Sonos)", 92
    # Google Cast abre los dos y ningun equipo de Apple los abre: una tele que habla
    # ademas AirPlay no es de Apple. El 8009 solo es tambien de servidores web.
    if {8008, 8009} <= port_set:
        return "TV / Streaming (Google Cast)", 84
    # Quien abre el 7000 siendo de Apple recibe AirPlay: un Apple TV, un HomePod o un
    # Mac. Con el 62078 podria ser un iPhone.
    receptor_de_apple = brand_of(str(fabricante or "")) == "Apple" and 62078 not in port_set
    # De los tres, solo el Mac comparte archivos, pantalla o consola.
    if receptor_de_apple and (7000 in port_set or "_airplay." in names or "_raop." in names) and (
            port_set & {22, 445, 3283, 5900} or any(n in names for n in ("_smb.", "_rfb.", "_ssh.", "_sftp-ssh."))):
        return "Apple (Mac)", 82
    if "_airplay." in names or "_raop." in names:
        marca = _txt(services, ("_airplay.", "_raop."), "manufacturer")
        if marca and "apple" not in marca:
            # 82 las dos: una tele que crea su propia red es puerta de enlace en
            # ella, y con menos de 80 saldria como router.
            return ("TV / Streaming (AirPlay)" if port_set & {8008, 8009} or "_hap." in names
                    else "Altavoz o TV (AirPlay)"), 82
        return ("Apple (receptor AirPlay)" if receptor_de_apple else "Apple / AirPlay"), 82
    if "_apple-mobdev2." in names:
        return "Apple (iPhone/iPad)", 94
    # Mac, Apple TV, HomePod y a veces iPhone/iPad: Apple seguro, el modelo
    # concreto lo dice su clave rpMd (va al modelo y de ahi a "Familia/Nombre").
    if "_companion-link." in names:
        return "Apple (iPhone/iPad/Mac)", 84
    if 62078 in port_set:
        return "Apple (iPhone/iPad probable)", 76
    if receptor_de_apple and (7000 in port_set or any(
            str((item.get("details") or {}).get("server") or "").startswith("AirTunes") for item in services)):
        return "Apple (receptor AirPlay)", 78
    if "_hap." in names:
        return "IoT / Hogar inteligente", 84
    if "_matter." in names:
        return "IoT (Matter)", 84
    if 554 in port_set and port_set & {80, 443, 8000, 8080}:
        return "Camara IP", 86
    # Un router con un disco USB comparte archivos igual que una PC. Lo delatan la marca
    # y que reparta nombres (53) ademas de su pagina; una PC con un adaptador de esa
    # marca no hace las dos cosas.
    de_marca = infer_device_type(_clean(fabricante))
    if 53 in port_set and port_set & {80, 443} and 3389 not in port_set and familia_de_tipo(de_marca) == "red":
        return de_marca, 82
    # RDP, o NetBIOS + SMB juntos, son de Windows. SMB solo (445) lo abren
    # tambien NAS, macOS y Samba: queda como "Computadora / Servidor".
    if 3389 in port_set or {139, 445} <= port_set:
        return "PC / Servidor Windows", 78
    # 9100 (RAW/JetDirect) es tambien el puerto de node_exporter de Prometheus:
    # apunta a impresora, pero sin la certeza de IPP (631) o LPD (515).
    if 9100 in port_set:
        return "Impresora (probable)", 66
    # 5000/5001 no identifican un NAS por si solos: tambien los usan AirPlay,
    # servicios de desarrollo y aplicaciones moviles. Un NAS requiere nombre,
    # modelo o anuncio explicito (Synology/QNAP/DiskStation, etc.).
    if 445 in port_set or "_workstation." in names or "_smb." in names:
        return "Computadora / Servidor", 72
    # Spotify Connect lo anuncian altavoces, TV, barras y consolas: pista floja.
    if "_spotify-connect." in names:
        return "Altavoz / Audio", 70
    return None, 0


_PC_POR_NETBIOS = "Computadora / Servidor"


def _no_es_pc(tipo: Optional[str]) -> bool:
    """Que un texto nombra otra cosa. Un disco de red es de la familia de las PC, pero no lo es."""
    return bool(tipo) and (tipo == "NAS / Servidor" or familia_de_tipo(tipo) != "computadora")


def _tipo_por_netbios(nombre: object, fabricante: object, services: list[dict], ports: Iterable[int],
                      otros_nombres: Iterable[object] = ()) -> tuple[Optional[str], int]:
    """Contestar por NetBIOS es de computadoras; de cual, no se sabe (Linux tambien lo hace).

    Hablan igual una impresora, un disco de red y un router que comparte uno: con
    cualquier senal de que sea otra cosa no se dice nada. ``otros_nombres``: el que
    le puso la persona, el del DNS y el modelo; si dicen que es una tele, lo es.
    """
    if set(ports) & {515, 631, 9100, 5000, 5001}:
        return None, 0
    de_marca = (infer_device_type(_clean(fabricante)) or "").lower()
    # «PC / impresora HP» o «PC / router ASUS» se quedan en la duda, que es lo cierto.
    if de_marca and not de_marca.startswith("equipo con") and (
            not re.search(r"\b(?:pc|mac)\b", de_marca) or re.search(r"impresora|router", de_marca)):
        return None, 0
    for texto in map(_clean, (nombre, *otros_nombres)):
        if _no_es_pc(_type_from_text(texto)[0]) or _no_es_pc(infer_device_type(None, texto)):
            return None, 0
    for item in services:
        for texto in (item.get("instance"), *(item.get("details") or {}).values()):
            if isinstance(texto, str) and _no_es_pc(_type_from_text(texto)[0]):
                return None, 0
    return _PC_POR_NETBIOS, 72


def _word(token: str) -> str:
    """Patron: el token como palabra completa."""
    return rf"(?<![a-z0-9]){token}(?![a-z0-9])"


def _edge(token: str) -> str:
    """Patron: el token tocando al menos un borde ("MyNAS", "NAS01"; no "Panasonic")."""
    return rf"(?:(?<![a-z]){token}|{token}(?![a-z]))"


# (patron, etiqueta, confianza). Orden: de lo mas especifico a lo generico.
# Antes eran subcadenas: "nas" convertia "Panasonic" en NAS y "echo" a
# "EchoStar" en un altavoz de Amazon. Las categorias genericas que salen de
# palabras sueltas (telefono, tablet, consola...) llevan confianza baja (70):
# rellenan huecos, pero no pisan una evidencia tecnica mas concreta.
_TEXT_TYPE_HINTS = tuple((re.compile(pattern, re.I), label, confidence) for pattern, label, confidence in (
    (_edge("nvr") + "|" + _edge("ivss"), "Grabador NVR", 92),
    (_edge("dvr") + "|" + _edge("xvr"), "Grabador DVR/XVR", 92),
    (r"camera|ipcam|hikvision|dahua|imou|foscam|amcrest|" + _word("eufy") + "|"
     + _word("wyze") + "|" + _word("c[aá]mara"), "Camara IP", 92),
    # "epson" y "brother" como PALABRA: "Brothers-Laptop" no es impresora (D1).
    (r"printer|impresora|laserjet|deskjet|officejet|pixma|ecotank|ricoh|kyocera|lexmark|"
     + _word("epson") + "|" + _word("brother"), "Impresora", 92),
    (r"chromecast|google cast|google tv|android tv|smart ?tv|roku|fire tv|webos|tizen|"
     r"bravia|vizio|skyworth|vidaa|aquos|" + _word("tcl"), "TV / Streaming", 90),
    (r"chromebook|chrome ?os", "Chromebook (ChromeOS)", 86),
    (r"iphone", "Apple (iPhone)", 90),
    (r"ipad", "Apple (iPad)", 90),
    (r"macbook|imac|mac ?mini|mac ?studio|mac ?pro", "Apple (Mac)", 88),
    (r"router|gateway|internetgatewaydevice", "Router / Gateway", 92),
    (_edge("nas") + "|diskstation|synology|qnap|truenas|unraid", "NAS / Servidor", 90),
    (r"ubuntu|debian|fedora|proxmox|raspbian|" + _word("linux"), "PC / servidor (Linux)", 72),
    (r"desktop|laptop|windows", "PC (Windows)", 82),
    (_word("echo") + "|alexa", "IoT / Amazon Echo", 88),
    (r"voip|" + _word("ip ?phone") + "|" + _word("tel[eé]fono ip"), "Telefono IP (VoIP)", 86),
    (r"televisor|" + _word("tele") + "|" + _word("tv"), "TV / Streaming", 70),
    (r"tel[eé]fono|celular|smartphone|" + _word("m[oó]vil") + "|" + _word("phone"), "Movil", 70),
    (r"tablet", "Tablet", 70),
    (r"playstation|xbox|nintendo", "Consola de juegos", 86),
    (r"consola", "Consola de juegos", 70),
    (r"port[aá]til|computadora|ordenador|" + _word("pc"), "PC / portatil", 70),
))


# Un televisor que recibe video por la red suele poner de modelo el programa con
# el que lo hace. No es su modelo, y «Windows» en ese texto lo volvia una PC.
_MODELO_DE_FABRICA = re.compile(r"^(?:windows media (?:player|connect)\b.*|(?:dlna|upnp)\b.*|"
                                r"(?:digital )?media ?(?:renderer|server|player))$", re.I)


def _modelo(value: object) -> Optional[str]:
    """El modelo anunciado; None si es el nombre de un reproductor de fabrica."""
    text = _clean(value)
    return None if text and _MODELO_DE_FABRICA.match(text) else text


def _type_from_text(text: str | None) -> tuple[Optional[str], int]:
    lower = (text or "").lower()
    if not lower:
        return None, 0
    for pattern, label, confidence in _TEXT_TYPE_HINTS:
        if pattern.search(lower):
            return label, confidence
    return None, 0


def _mdns_identity_candidates(mdns: dict) -> tuple[list[tuple[int, str, str]],
                                                      list[tuple[int, str, str]],
                                                      list[tuple[int, str, str]]]:
    names, manufacturers, models = [], [], []
    for service in mdns.get("services", []):
        properties = service.get("properties") or {}
        source = f"DNS-SD TXT ({service.get('name', 'mDNS')})"
        for key in ("fn", "name", "hostname", "friendly_name", "dn"):
            value = _clean(properties.get(key))
            if value:       # el de fabrica no se quita aqui: aun dice que es
                names.append((90, value, source))
        for key in ("manufacturer", "mfg", "usb_mfg"):
            value = _clean(properties.get(key))
            if value:
                manufacturers.append((88, value, source))
        for key in ("model", "md", "am", "ty", "product", "usb_mdl", "rpmd", "mdl"):
            value = _modelo(properties.get(key))
            if value:
                models.append((91, value, source))
    return names, manufacturers, models


def _type_from_wsd(items: list[dict]) -> tuple[Optional[str], int]:
    text = " ".join(
        " ".join(str(value) for value in item.get("types", []))
        for item in items
    ).lower()
    if "networkvideotransmitter" in text:
        return "Camara IP / ONVIF", 96
    if "tds:device" in text:
        return "Dispositivo ONVIF", 90
    if "printdevice" in text or "printer" in text:
        return "Impresora", 94
    if "scandevice" in text or "scanner" in text:
        return "Escaner", 92
    if "computer" in text:
        return "PC / Servidor Windows", 84
    return None, 0


_MANUFACTURER_HINTS = (
    ("hikvision", "Hikvision"),
    ("dahua", "Dahua Technology"),
    ("tp-link", "TP-Link"),
    ("synology", "Synology"),
    ("qnap", "QNAP"),
    ("cisco", "Cisco"),
    ("hewlett packard", "HP"),
    ("epson", "Epson"),
    ("brother", "Brother"),
    ("canon", "Canon"),
    ("huawei", "Huawei"),
    ("ubiquiti", "Ubiquiti"),
    ("mikrotik", "MikroTik"),
    ("xerox", "Xerox"),
    ("samsung", "Samsung"),
    ("apple", "Apple"),
    ("netgear", "NETGEAR"),
    ("axis", "Axis Communications"),
)


def _manufacturer_from_text(text: str | None) -> Optional[str]:
    lower = (text or "").lower()
    # Como palabra: "axis" no esta en "taxis" ni "canon" en "Canonical".
    return next((label for token, label in _MANUFACTURER_HINTS
                 if token in lower and contains_word(lower, token)), None)


# --------------------------------------------------------------------------- #
# Nombres informativos
# --------------------------------------------------------------------------- #
# Un nombre solo es util si distingue al equipo. La captura real tenia como
# "nombre" la marca ("Dahua" en 7 camaras y el NVR, via WS-Discovery), el
# modelo ("M1300" en la malla Cudy), modelo + numero de serie
# ("DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J") y la MAC con el modelo
# ("80afcad00384@m1300"). Nada de eso es un nombre: se descarta y la interfaz
# compone "marca · tipo · .IP", que si identifica.
_LOCAL_SUFFIXES = (".home.arpa", ".localdomain", ".local", ".lan", ".home",
                   ".domain")
_HEX_RUN = re.compile(r"[0-9a-f]{12}", re.I)
# La IP entre parentesis tras el nombre es la de hoy: la pone el programa que anuncia.
_IP_AL_FINAL = re.compile(r"\s*\(\d{1,3}(?:\.\d{1,3}){3}\)$")
_SERIAL_TOKEN = re.compile(r"^[A-Z0-9]{8,}$")


def _strip_local_suffix(name: str) -> str:
    """Quita el dominio de busqueda local: "MARINA_LEGION.lan" -> "MARINA_LEGION"."""
    lower = name.lower()
    for suffix in _LOCAL_SUFFIXES:
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def _name_value(value: object, de_persona: bool = False) -> Optional[str]:
    cleaned = _clean(value)
    # Lo generico se descarta ANTES de quitar el dominio: "host.docker.internal"
    # no debe convertirse en un nombre "host.docker".
    cleaned = _IP_AL_FINAL.sub("", cleaned or "")
    if not cleaned or _generic_name(cleaned, de_persona):
        return None
    return _clean(_strip_local_suffix(cleaned))


def _tipo_de_nombre_de_fabrica(name: object) -> tuple[Optional[str], int]:
    """El tipo que dice un nombre que no vale como nombre: «Smart TV» es una tele."""
    text = _IP_AL_FINAL.sub("", _clean(name) or "")
    if ANDROID_DE_FABRICA.match(text):
        # Una caja de tele da el mismo que un movil: vale poco, como su «android-dhcp».
        return infer_device_type(None, "android"), 72
    return _type_from_text(text) if _TELE_SIN_NOMBRE.match(text) else (None, 0)


def _norm_key(text: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _serial_like(text: str) -> bool:
    """Token tipo numero de serie: 8+ mayusculas/digitos, con ambos."""
    value = text.strip()
    if not _SERIAL_TOKEN.match(value.upper()) or not value.isalnum():
        return False
    digits = sum(char.isdigit() for char in value)
    return digits >= 3 and len(value) - digits >= 3


def informative_name(name: object, *, manufacturers: Iterable[object] = (),
                     model: object = None, de_persona: bool = False) -> bool:
    """True si ``name`` identifica al equipo y no es marca, modelo ni serie.

    ``de_persona``: lo escribio alguien, asi que «TV» no es el nombre de fabrica.
    """
    value = _name_value(name, de_persona)
    if not value or _generic_name(value, de_persona):
        return False
    key = _norm_key(value)
    if len(key) < 2:
        return False
    if _HEX_RUN.search(re.sub(r"[:\-.]", "", value)) or _serial_like(value):
        return False
    brand = brand_of(value)
    if brand and key == _norm_key(brand):
        return False
    for manufacturer in manufacturers:
        if not manufacturer:
            continue
        if key == _norm_key(manufacturer) or key == _norm_key(short_vendor(str(manufacturer))):
            return False
    model_text = _clean(model)
    if model_text:
        model_key = _norm_key(model_text)
        if model_key and key == model_key:
            return False
        if value.lower().startswith(model_text.lower()):
            tail = value[len(model_text):].strip(" -_/")
            if not tail or _serial_like(tail):
                return False
    return True


# --------------------------------------------------------------------------- #
# Familia del modelo: afina el tipo (NVR/DVR, videoportero, PTZ)
# --------------------------------------------------------------------------- #
# ONVIF anuncia "NetworkVideoTransmitter" tanto en camaras como en grabadores
# y videoporteros: el NVR Dahua DHI-NVR2108HS-I2 de la captura quedaba como
# "Camara IP / ONVIF". El codigo de modelo de Dahua y Hikvision si distingue
# la familia; solo se usa para AFINAR, nunca para inventar un tipo sin modelo.
MODEL_FAMILY_CONFIDENCE = 97
_SURVEILLANCE_CONTEXT = (
    "dahua", "hikvision", "imou", "ezviz", "uniview", "reolink", "hanwha",
    "tiandy", "vivotek", "axis", "camara", "onvif", "videovigilancia",
)
_MODEL_FAMILIES = tuple((re.compile(pattern), label, needs_context) for pattern, label, needs_context in (
    (r"(?:^|[-_ /])(?:NVR|IVSS)\d", "Grabador NVR", False),
    (r"(?:^|[-_ /])(?:XVR|HCVR|DVR)\d", "Grabador DVR/XVR", False),
    (r"^I?DS-[789]\d{3,4}N", "Grabador NVR", False),
    (r"^I?DS-[789]\d{3,4}H", "Grabador DVR/XVR", False),
    (r"(?:^|[-_ /])VTO\d", "Videoportero (exterior)", True),
    (r"^DS-K[VDB]\d", "Videoportero (exterior)", False),
    (r"(?:^|[-_ /])VTH\d", "Videoportero (monitor interior)", True),
    (r"^DS-KH\d", "Videoportero (monitor interior)", False),
    (r"(?:^|[-_ /])(?:SD|PTZ)\d", "Camara IP PTZ", True),
    (r"^I?DS-2D[EFY]", "Camara IP PTZ", False),
))


# Malla, router, repetidor, viaje, punto de acceso y 4G. Los WU y WE de la marca son
# adaptadores: el equipo es la PC que los lleva.
_RED_DE_CUDY = re.compile(r"(?:M|WR|RE|TR|AP|LT)\d{3,5}[A-Z]?(?![A-Z0-9])")


def type_from_model(model: object, context: object = "") -> tuple[Optional[str], int]:
    """Tipo exacto que revela el codigo de modelo, o (None, 0).

    Las familias ambiguas fuera del mundo de la videovigilancia ("SD", "VTO")
    solo se aplican con contexto: marca de videovigilancia, prefijo de modelo
    Dahua/Hikvision o un tipo previo de camara/ONVIF.
    """
    text = str(model or "").upper().strip()
    if not text:
        return None, 0
    apple = apple_models.familia(model)
    if apple:
        return apple, MODEL_FAMILY_CONFIDENCE
    lower_context = str(context or "").lower()
    if contains_word(lower_context, "cudy") and _RED_DE_CUDY.match(text):
        return infer_device_type("Cudy"), 90
    surveillance = (text.startswith(("DH-", "DHI-", "DS-", "IDS-"))
                    or any(token in lower_context for token in _SURVEILLANCE_CONTEXT))
    for pattern, label, needs_context in _MODEL_FAMILIES:
        if needs_context and not surveillance:
            continue
        if pattern.search(text):
            return label, MODEL_FAMILY_CONFIDENCE
    return None, 0


# Fuentes de tipo que se recalculan a partir de datos ya guardados (nombre,
# modelo, servicios, fabricante); el resto (SSDP, ONVIF, SNMP, router, web)
# solo se puede renovar sondeando.
_CONFIRMED_OUI_SOURCE = "Heuristica OUI confirmada por el nombre del usuario"
_DERIVED_TYPE_SOURCES = {
    "Servicios de red", "Nombre/modelo", "Heuristica OUI",
    "Nombre asignado por el usuario", "Familia del modelo", _CONFIRMED_OUI_SOURCE,
}
# Palabra clave de cada categoria generica que puede salir de un nombre de usuario.
_GENERIC_CUSTOM_HEADS = {
    "Movil": "movil", "TV / Streaming": "tv", "Tablet": "tablet",
    "Consola de juegos": "consola", "PC / portatil": "pc",
}


def _is_derived_type_source(source: object) -> bool:
    text = str(source or "")
    return text in _DERIVED_TYPE_SOURCES or text.startswith("Fabricante (")


def _custom_type(custom_name: object) -> tuple[Optional[str], int]:
    """Tipo que se deduce del nombre que puso el usuario.

    Un nombre concreto ("IPHONE MARINA", "CAMARA DE ARRIBA") es la evidencia
    mas fuerte (94). Una categoria generica ("Telefono X", "Consola?") rellena
    el hueco con la confianza de la pista (70) sin pisar algo mas concreto.
    """
    label, score = _type_from_text(_clean(custom_name))
    if not label:
        return None, 0
    return label, max(94, score) if score >= 82 else score


def _derived_type_candidates(device: dict, detected_name: Optional[str],
                             model: Optional[str], manufacturer: Optional[str],
                             manufacturer_source: Optional[str],
                             services: list[dict], ports: Iterable[int],
                             context: str = "") -> list[tuple[int, str, str]]:
    """Candidatos de tipo calculables sin red (comunes a sondeo y reclasificacion)."""
    candidates: list[tuple[int, str, str]] = []
    custom_type, custom_score = _custom_type(device.get("custom_name"))
    # La heuristica OUI se recalcula con las reglas actuales: el device_type
    # guardado en la fila puede venir de una version anterior. Un gateway
    # conserva su etiqueta (la fila es lo unico que sabe que lo es).
    stored_oui_type = _clean(device.get("device_type"))
    oui_type = (stored_oui_type if stored_oui_type == "Router / Gateway" else
                infer_device_type(_clean(device.get("vendor")), _clean(device.get("hostname")))
                or stored_oui_type)
    if custom_type:
        head = _GENERIC_CUSTOM_HEADS.get(custom_type)
        if (custom_score < 82 and head and oui_type
                and contains_word(oui_type.lower(), head)):
            # "Consola?" + Sony Interactive -> "Consola (PlayStation)": el nombre
            # generico del usuario confirma la etiqueta concreta, no la sustituye.
            candidates.append((custom_score + 1, oui_type, _CONFIRMED_OUI_SOURCE))
        else:
            candidates.append((custom_score, custom_type, "Nombre asignado por el usuario"))
    value, score = _type_from_services(services, list(ports), manufacturer)
    if value:
        candidates.append((score, value, "Servicios de red"))
    # Solo nombres/modelos concretos pueden elevar la confianza. El fabricante
    # o una etiqueta generica como "Apple (iPhone/Mac/iPad)" no distinguen modelo.
    value, score = _type_from_text(" ".join(filter(None, (
        detected_name, model, device.get("hostname"),
    ))))
    if value:
        candidates.append((score, value, "Nombre/modelo"))
    value, score = type_from_model(model, " ".join(filter(None, (
        manufacturer, device.get("vendor"), device.get("device_type"), context,
    ))))
    if value:
        candidates.append((score, value, "Familia del modelo"))
    # Un fabricante visto en un anuncio o banner (no solo en el prefijo de la
    # MAC) dice mas que la heuristica OUI: p. ej. una MAC privada que sirve la
    # interfaz web de TP-Link es un equipo de red TP-Link.
    if manufacturer and manufacturer_source and manufacturer_source != "OUI MAC":
        inferred = infer_device_type(str(manufacturer), None)
        if inferred:
            candidates.append((60, inferred, f"Fabricante ({manufacturer_source})"))
    if oui_type == "Router / Gateway":
        # La fila sabe que es el gateway (lo marco el barrido): es evidencia
        # fuerte, no una heuristica. Debe ganar al fabricante de su web (60),
        # pero un servicio/modelo/nombre concreto de TV u otro (>= 86) o "Esta
        # PC" (99) siguen por encima. [M3] Que su modelo o sus servicios digan que es
        # un router lo confirma: no le quita el nombre.
        de_red = [score for score, value, _ in candidates if familia_de_tipo(value) == "red"]
        candidates.append((max([80, *(score + 1 for score in de_red)]), "Router / Gateway",
                           "Puerta de enlace de la red"))
    elif oui_type:
        candidates.append((50, oui_type, "Heuristica OUI"))
    return candidates


_PROFILE_FIELDS = {
    "name": "detected_name",
    "manufacturer": "manufacturer",
    "model": "model",
    "type": "detected_type",
}


_CONFIANZA_SIN_TIPO = 64


def confianza_global(evidencias: Iterable[dict]) -> int:
    """La confianza de la ficha: la de que es el equipo.

    La del dato mas seguro decia «Confianza alta» de un equipo del que solo se
    sabia bien el nombre. Sin tipo no pasa de 64: se sabe algo, no que es.
    """
    evidencias = list(evidencias)
    tipo = next((item for item in evidencias if item.get("kind") == "type"), None)
    return puntos(tipo) if tipo else min(_CONFIANZA_SIN_TIPO, max(map(puntos, evidencias), default=0))


# Tipos que salen de algo que ya no se guarda (los servicios caducan): el dato
# se conserva como recuerdo, y pierde si algo de hoy lo contradice.
_FUENTE_SERVICIOS = "Servicios de red"
_DIA = timedelta(days=1)


def _mismo_valor(kind: str, a: object, b: object) -> bool:
    """Si dos valores dicen lo mismo con otras letras: no se contradicen."""
    x, y = _norm_key(a), _norm_key(b)
    if not x or not y:
        return not x and not y
    if kind == "manufacturer":
        marca_a, marca_b = brand_of(str(a)), brand_of(str(b))
        if marca_a and marca_b:
            return marca_a == marca_b
    return x in y or y in x if kind in ("manufacturer", "model") else x == y


def _gana_lo_guardado(kind: str, viejos: list[dict], nuevos: list[dict], ahora: datetime) -> bool:
    if not viejos:
        return False
    if not nuevos:
        return True
    viejo, nuevo = max(viejos, key=puntos), max(nuevos, key=puntos)
    if puntos(viejo) <= puntos(nuevo):
        return False
    if _mismo_valor(kind, viejo.get("value"), nuevo.get("value")):
        return True
    # El prefijo de la MAC ya estaba ahi cuando el aparato dijo su marca (un
    # televisor lleva la tarjeta de otro fabricante): no es una noticia.
    if kind == "manufacturer" and nuevo.get("source") == "OUI MAC":
        return True
    return vigencia(viejo, ahora) > puntos(nuevo)


def _sin_lo_de_fabrica(evidencia: Iterable[dict]) -> list[dict]:
    """La evidencia guardada sin lo que una version anterior tomo por un dato.

    Hay que quitarlo tambien de aqui: lo guardado solo pierde frente a algo nuevo
    del mismo tipo, y una camara que hoy calla conservaria «country china» siempre.
    """
    salida, era_reproductor, es_microsoft = [], False, False
    for item in evidencia:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        kind, value = item.get("kind"), item.get("value")
        if kind == "manufacturer":
            es_microsoft = es_microsoft or "microsoft" in str(value).lower()
        elif kind in ("location", "model"):
            item["value"] = _ubicacion(value) if kind == "location" else _modelo(value)
            if not item["value"]:
                era_reproductor = era_reproductor or kind == "model"
                continue
        elif (kind == "name" and item.get("source") != _ALIAS_DEL_ROUTER
              and (tipo := _tipo_de_nombre_de_fabrica(value))[0]):
            item.update(kind="type", value=tipo[0], confidence=tipo[1])
        salida.append(item)
    if era_reproductor and not es_microsoft:
        # La PC que salio de leer «Windows Media Player» se va con ese modelo.
        salida = [item for item in salida if (item.get("kind"), item.get("source"), item.get("value"))
                  != ("type", "SSDP/UPnP", "PC (Windows)")]
    return salida


def _puntos_de_tipo(dato: dict, nombre: Optional[dict], modelo: Optional[dict],
                    hostname: object, ahora: datetime) -> int:
    """Lo que vale hoy un tipo: el que sale de un nombre o de un modelo viejos
    es tan viejo como ellos."""
    fuente = dato.get("source")
    if fuente == "Familia del modelo" and modelo:
        return puntos(dato) * vigencia(modelo, ahora) // max(1, puntos(modelo))
    if fuente == "Nombre/modelo":
        if _type_from_text(_clean(hostname))[0] == dato.get("value"):
            return puntos(dato)
        origen = [item for item in (nombre, modelo) if item]
        if origen:
            return max(puntos(dato) * vigencia(item, ahora) // max(1, puntos(item)) for item in origen)
    return vigencia(dato, ahora)


def _recuerdo_de_servicios(previos: Iterable[dict], servicios_de_antes: Iterable[dict],
                           caduco: bool, fabricante: object = None) -> Optional[dict]:
    """El tipo que dieron unos puertos que ya no contestan, si las reglas de hoy
    lo seguirian dando con ellos. Un tipo de una regla ya corregida no se recuerda."""
    for item in previos:
        if item.get("kind") != "type" or item.get("source") != _FUENTE_SERVICIOS:
            continue
        if item.get("recalled"):
            return item
        antes = list(servicios_de_antes)
        if caduco and _type_from_services(antes, sorted(_tcp_ports_from_services(antes)),
                                          fabricante)[0] == item.get("value"):
            return dict(item, recalled=True)
    return None


def _fecha_por_servicios(item: dict, perfil: dict, guardados: list[dict]) -> dict:
    """Un tipo que sale de servicios callados es tan viejo como la ultima vez que contestaron los que hacen falta
    para darlo: rehacerlo en cada ronda no lo renueva. Con la fecha de lo guardado no bastaba: en cuanto otro tipo
    le ganaba dejaba de estar guardado, volvia con fecha de hoy y el equipo cambiaba de tipo cada pocas semanas."""
    servicios = [s for s in perfil.get("services") or [] if isinstance(s, dict)]
    abiertos = {int(p) for p in perfil.get("open_ports") or [] if str(p).isdigit()}

    def lo_dicen(cuales: list[dict]) -> bool:
        return _type_from_services(cuales, sorted(abiertos | _tcp_ports_from_services(cuales)),
                                   perfil.get("manufacturer"))[0] == item["value"]
    # Tambien si esta dormido: sus puertos siguen guardados sin contar silencios, pero hoy no los ha visto nadie.
    for fecha in sorted({str(s["seen_at"]) for s in servicios if s.get("seen_at")}, reverse=True):
        juntos = [s for s in servicios if not s.get("missed") or str(s.get("seen_at") or "") >= fecha]
        if lo_dicen(juntos):
            return {**item, "observed_at": fecha, **silencio(juntos)}
    if lo_dicen([s for s in servicios if not s.get("missed")]):
        return item
    for previo in guardados:
        if (previo.get("source"), previo.get("value")) == (item["source"], item["value"]):
            return {**item, **{k: previo[k] for k in ("observed_at", "missed", "asked_at", "away") if previo.get(k)}}
    return item


def _tipo_final(device: dict, perfil: dict, guardados: list[dict], ahora: datetime) -> Optional[dict]:
    """El tipo que mejor explica TODO lo que se sabe hoy, venga de esta ronda o no.

    `guardados`: los tipos que ya habia. Los que se deducen (nombre, modelo,
    servicios, fabricante) se vuelven a deducir; los demas entran con lo que les quede.
    """
    evidencia = perfil.get("evidence") or []
    uno = {kind: next((item for item in evidencia if item.get("kind") == kind), None)
           for kind in ("name", "manufacturer", "model")}
    propios = [item for item in guardados
               if not _is_derived_type_source(item.get("source")) or item.get("recalled")]
    puertos = {int(p) for p in perfil.get("open_ports") or [] if str(p).isdigit()}
    puertos |= _tcp_ports_from_services(perfil.get("services") or []) & set(COMMON_PORTS)
    # Que se sepa su nombre por NetBIOS es que contesto. Vale lo que valga ese nombre,
    # y solo mientras nada diga que es una impresora o un disco de red.
    nombre = uno["name"] if (uno["name"] or {}).get("source") == "NetBIOS" else None
    pc, puntos_pc = _tipo_por_netbios((nombre or {}).get("value"), perfil.get("manufacturer") or device.get("vendor"),
                                      perfil.get("services") or [], puertos,
                                      (device.get("custom_name"), device.get("hostname"), perfil.get("model")))
    if not pc:
        propios = [i for i in propios if (i.get("source"), i.get("value")) != ("NetBIOS", _PC_POR_NETBIOS)]
    # La familia que ya salio del modelo tambien es contexto: «SD…» solo se da por camara si algo dice que lo es, y al
    # quedarse con «Camara PTZ» se perdia el anuncio que lo decia.
    contexto = " ".join(str(item.get("value") or "") for item in (
        *propios, *(i for i in guardados if i.get("source") == "Familia del modelo")))
    candidatos = [(vigencia(item, ahora), item) for item in propios if item.get("value")]
    for score, label, source in _derived_type_candidates(
            device, perfil.get("detected_name"), perfil.get("model"), perfil.get("manufacturer"),
            (uno["manufacturer"] or {}).get("source"), perfil.get("services") or [], sorted(puertos), contexto):
        visto = ahora.isoformat()
        if source == "Familia del modelo" and uno["model"]:
            visto = uno["model"].get("observed_at") or visto
        item = {"kind": "type", "source": source, "value": label, "confidence": score, "observed_at": visto}
        if source == _FUENTE_SERVICIOS:
            viejo = _fecha_por_servicios(item, perfil, guardados)
            if vigencia(viejo, ahora) < score:
                # Ya ha perdido fuerza: compite tambien lo que dicen los servicios que no la han perdido. Con el 139 callado
                # y el 445 abierto sigue siendo un ordenador, y sin esto pasaba unos dias por router hasta que el 139
                # caducaba. No vale mirar solo los de esta ronda: un anuncio que falta una vez cambiaba el tipo, y volvia.
                vivos = [s for s in perfil.get("services") or [] if isinstance(s, dict) and sigue_abierto(s, ahora)]
                abiertos = {int(p) for p in perfil.get("open_ports") or [] if str(p).isdigit()} | _tcp_ports_from_services(vivos)
                hoy, puntos_hoy = _type_from_services(vivos, sorted(abiertos), perfil.get("manufacturer"))
                if hoy and hoy != label:
                    vivo = _fecha_por_servicios({**item, "value": hoy, "confidence": puntos_hoy}, perfil, guardados)
                    candidatos.append((vigencia(vivo, ahora), vivo))
            item = viejo
        candidatos.append((_puntos_de_tipo(item, uno["name"], uno["model"], device.get("hostname"), ahora), item))
    if nombre and pc:
        candidatos.append((puntos_pc * vigencia(nombre, ahora) // max(1, puntos(nombre)),
                           {**nombre, "kind": "type", "value": pc, "confidence": puntos_pc}))
    return elegir_tipo(candidatos)


def merge_profiles(previous: dict | None, fresh: dict, device: Optional[dict] = None,
                   now: Optional[datetime] = None) -> dict:
    """Junta lo de esta ronda con lo guardado, dato a dato.

    Una ausencia transitoria de anuncios no hace desaparecer un nombre o modelo
    ya observado; un dato viejo que hoy se contradice, si (evidence_memory). Las
    marcas de tiempo viven en cada evidencia para que la interfaz pueda mostrar
    cuando fue vista realmente.

    Coherencia de la fusion:
    - un nombre previo que las reglas actuales no consideran informativo
      (marca, modelo, serie, MAC) no sobrevive solo por tener mas puntuacion;
    - el tipo se decide al final, con el nombre, el modelo y los servicios que
      quedaron: si el modelo revela una familia (NVR, videoportero, PTZ), lo
      afina aunque el anuncio que lo trajo no se repitiera;
    - si el tipo pasa a ser otro aparato (de PC a router), el nombre y el modelo
      que vinieron con el anterior se van con el;
    - la evidencia secundaria (sistema, ubicacion, conexion) se fusiona por
      tipo: lo nuevo sustituye a lo viejo del mismo tipo, sin borrar el resto.
    """
    if not previous:
        cuando = now or datetime.now(timezone.utc)
        servicios, _ = fusionar_servicios((), fresh.get("services") or [], cuando, True)
        return dict(fresh, services=servicios)
    fresh_evidence = list(fresh.get("evidence") or [])
    ahora = now or max((visto for item in fresh_evidence if (visto := parse_iso(item.get("observed_at")))),
                       default=datetime.now(timezone.utc))
    despierto = da_senales(fresh)
    previous_evidence = _sin_lo_de_fabrica(previous.get("evidence") or [])
    output = dict(fresh)
    chosen: dict[str, list[dict]] = {}
    antes = [item for item in previous.get("services") or [] if isinstance(item, dict)]
    # Con algun servicio fechado, este perfil ya paso por una ronda que apunta los silencios: lo que no lleva ninguno se
    # vio en la ultima en que el equipo contesto.
    apuntados = any(item.get("seen_at") for item in antes)

    def calla(item: dict) -> dict:
        return sin_repetir(item, despierto, ahora, ultima_vez(item) if apuntados else None)

    for kind in ("manufacturer", "model", "name"):
        field = _PROFILE_FIELDS[kind]
        old_items = [item for item in previous_evidence if item.get("kind") == kind]
        new_items = [item for item in fresh_evidence if item.get("kind") == kind]
        if kind == "name":
            valid = []
            for item in old_items:
                de_persona = item.get("source") == _ALIAS_DEL_ROUTER
                value = _name_value(item.get("value"), de_persona)
                if informative_name(value, manufacturers=(output.get("manufacturer"),),
                                    model=output.get("model"), de_persona=de_persona):
                    valid.append(dict(item, value=value))
            old_items = valid
        if _gana_lo_guardado(kind, old_items, new_items, ahora):
            dicho = new_items[0] if new_items and new_items[0].get("source") != _NOMBRE_DE_LA_FILA else {}
            chosen[kind] = [confirmar(item, ahora) if dicho and _mismo_valor(
                kind, dicho.get("value"), item.get("value")) else calla(item) for item in old_items]
            output[field] = max(old_items, key=puntos).get("value")
        else:
            chosen[kind] = new_items
            output[field] = fresh.get(field)

    output["services"], caduco = fusionar_servicios(antes, fresh.get("services") or [], ahora, despierto)

    old_types = [item for item in previous_evidence if item.get("kind") == "type"]
    new_types = [item for item in fresh_evidence if item.get("kind") == "type"]
    repetidos = {(item.get("source"), item.get("value")) for item in new_types}
    recuerdo = _recuerdo_de_servicios(old_types, antes, caduco, output.get("manufacturer"))
    guardados = [calla(recuerdo if recuerdo and item.get("source") == _FUENTE_SERVICIOS else item)
                 for item in old_types if (item.get("source"), item.get("value")) not in repetidos]
    output["evidence"] = [item for kind in ("name", "manufacturer", "model") for item in chosen[kind]]
    tipo = _tipo_final(device or {}, output, [*new_types, *guardados], ahora)
    if device is None and old_types:
        # Sin la fila del equipo no se puede rehacer lo que sale de ella (el
        # nombre que puso la persona, el fabricante): se compara tal cual.
        tipo = elegir_tipo([(vigencia(item, ahora), item) for item in
                            [*([tipo] if tipo else []), *map(calla, old_types)]])
    chosen["type"] = [tipo] if tipo else []
    output["detected_type"] = tipo.get("value") if tipo else None

    # Otro aparato contesto un dia por este (un router que dejaba pasar a lo que
    # tenia detras, una IP que cambio de mano): lo que vino con el se va con el.
    anterior = max(old_types, key=puntos) if old_types else None
    if anterior and tipo and chocan(anterior.get("value"), tipo.get("value")):
        limite = parse_iso(anterior.get("observed_at"))
        for kind in ("name", "model"):
            de_entonces = [item for item in chosen[kind] if callado(item) and limite is not None
                           and (visto := parse_iso(ultima_vez(item))) and visto <= limite + _DIA]
            if de_entonces and len(de_entonces) == len(chosen[kind]):
                chosen[kind] = [item for item in fresh_evidence if item.get("kind") == kind]
                output[_PROFILE_FIELDS[kind]] = fresh.get(_PROFILE_FIELDS[kind])

    selected: list[dict] = []
    for kind in _PROFILE_FIELDS:
        selected.extend(chosen[kind])
    main_kinds = set(_PROFILE_FIELDS)
    extra_kinds: list[str] = []
    if not any(item.get("name") == _MALLA_CUDY for item in output["services"]):
        # Lo dirigia cuando lo anunciaba; al caducar el anuncio, ya no se sabe.
        previous_evidence = [item for item in previous_evidence if item.get("source") != _FUENTE_MALLA]
    for item in [*fresh_evidence, *previous_evidence]:
        kind = str(item.get("kind"))
        if kind not in main_kinds and kind not in extra_kinds:
            extra_kinds.append(kind)
    for kind in extra_kinds:
        fresh_items = [item for item in fresh_evidence if item.get("kind") == kind]
        selected.extend(fresh_items or [
            item for item in previous_evidence if item.get("kind") == kind
        ])
    output["evidence"] = selected
    output["confidence"] = confianza_global(selected)
    return output


def _tcp_ports_from_services(services: Iterable[dict]) -> set[int]:
    ports = set()
    for item in services or []:
        if not isinstance(item, dict) or str(item.get("protocol") or "").lower() != "tcp":
            continue
        try:
            port = int(item.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < port < 65536:
            ports.add(port)
    return ports


def _mac_local_variants(mac: object) -> set[str]:
    """La MAC y su hermana con el bit 'localmente administrado' (0x02) cambiado.

    Un adaptador puede anunciarse con su MAC de fabrica y, para Wi-Fi Direct o un
    punto de acceso, con la misma salvo ese bit. Son la misma tarjeta fisica.
    """
    n = normalize_mac(str(mac or ""))
    if len(n) != 17:
        return {n} if n else set()
    try:
        first = int(n[:2], 16)
    except ValueError:
        return {n}
    return {n, f"{first ^ 0x02:02X}{n[2:]}"}


def _expandir_propias(own: object) -> frozenset[str]:
    macs: set[str] = set()
    for m in own or ():
        macs |= _mac_local_variants(m)
    return frozenset(macs)


def _es_propia(mac: object, own: frozenset[str]) -> bool:
    return bool(own) and bool(_mac_local_variants(mac) & own)


def _nombre_de_esta_pc() -> Optional[str]:
    """El nombre de esta computadora tal como lo da el sistema."""
    try:
        import socket
        return _name_value(socket.gethostname())
    except Exception:
        return None


def self_profile(device: dict) -> dict:
    """Perfil limpio de un equipo que es ESTA computadora.

    No se sondea (seria sondearse a si misma) y no hereda datos de otra MAC que
    comparta su IP: solo su nombre y, si el prefijo lo da, su fabricante.

    El nombre sale de la propia PC, no del hostname guardado en la fila: ese
    viene del DNS inverso de la IP en que se la vio, y el fallo de los ecos del
    bloqueo (H1) llego a guardar ahi "cmcc.wifi", el nombre del router. Va como
    evidencia fuerte para que el nombre visible sea este y no ese DNS ajeno; el
    que puso el usuario sigue mandando (visible_name lo mira antes).
    """
    manufacturer = _clean(device.get("vendor"))
    if manufacturer and manufacturer.lower().startswith("mac aleatoria"):
        manufacturer = None
    name = _name_value(device.get("custom_name")) or _nombre_de_esta_pc()
    evidence = [{"kind": "type", "source": "Adaptador de esta PC",
                 "value": "Esta PC", "confidence": 99}]
    if name:
        evidence.append({"kind": "name", "source": "Nombre de esta PC",
                         "value": name, "confidence": 99})
    if manufacturer:
        evidence.append({"kind": "manufacturer", "source": "OUI MAC",
                         "value": manufacturer, "confidence": 52})
    return {
        "detected_name": name, "manufacturer": manufacturer, "model": None,
        "detected_type": "Esta PC", "confidence": 99, "evidence": evidence,
        "services": [], "open_ports": [],
    }


def reclassify_profile(device: dict, profile: dict,
                       own_macs: Optional[frozenset[str]] = None) -> dict:
    """Reevalua un perfil guardado con las reglas actuales, SIN tocar la red.

    Sirve para que las mejoras de clasificacion alcancen tambien a los equipos
    que no estan en linea (su ultimo sondeo puede tener semanas). Conserva la
    evidencia de anuncios (SSDP, ONVIF, SNMP, router, web) tal cual y recalcula
    lo derivable: nombre informativo, tipo por servicios, por nombre/modelo,
    por familia de modelo, por fabricante y por el nombre del usuario.
    Devuelve un perfil con las mismas claves que guarda el repositorio.
    """
    if own_macs and _es_propia(device.get("mac"), own_macs):
        return self_profile(device)
    evidence = _sin_lo_de_fabrica(profile.get("evidence") or [])
    seen_at = profile.get("last_identified")
    manufacturer = profile.get("manufacturer")
    model = _modelo(profile.get("model"))
    manufacturer_items = [item for item in evidence if item.get("kind") == "manufacturer"]
    model_items = [item for item in evidence if item.get("kind") == "model"]
    manufacturer_source = (manufacturer_items[0].get("source")
                           if manufacturer_items else None)

    names: list[dict] = []
    for item in evidence:
        if item.get("kind") != "name":
            continue
        de_persona = item.get("source") == _ALIAS_DEL_ROUTER
        value = _name_value(item.get("value"), de_persona)
        if informative_name(value, manufacturers=(manufacturer, device.get("vendor")),
                            model=model, de_persona=de_persona):
            names.append(dict(item, value=value))
    hostname = _name_value(device.get("hostname"))
    if hostname and informative_name(hostname, manufacturers=(manufacturer, device.get("vendor")),
                                     model=model):
        names.append({"kind": "name", "source": "DNS inverso", "value": hostname,
                      "confidence": 58, **({"observed_at": seen_at} if seen_at else {})})
    names.sort(key=lambda item: int(item.get("confidence") or 0), reverse=True)
    name_items = names[:1]
    detected_name = name_items[0]["value"] if name_items else None

    services = list(profile.get("services") or [])
    cuando = parse_iso(seen_at) or datetime.now(timezone.utc)
    base = {**profile, "detected_name": detected_name, "model": model, "services": services,
            "evidence": [*name_items, *manufacturer_items, *model_items]}
    tipo = _tipo_final(device, base, [item for item in evidence if item.get("kind") == "type"], cuando)
    if tipo and not seen_at:
        tipo = {k: v for k, v in tipo.items() if k != "observed_at" or tipo in evidence}
    type_items = [tipo] if tipo else []

    extras = [item for item in evidence if item.get("kind") not in _PROFILE_FIELDS]
    new_evidence = [*name_items, *manufacturer_items, *model_items, *type_items, *extras]
    return {
        "detected_name": detected_name,
        "manufacturer": manufacturer,
        "model": model,
        "detected_type": type_items[0]["value"] if type_items else None,
        "confidence": confianza_global(new_evidence),
        "evidence": new_evidence,
        "services": services,
        "open_ports": list(profile.get("open_ports") or []),
    }


def _identity_signature(profile: dict) -> tuple:
    return (
        profile.get("detected_name"), profile.get("manufacturer"), profile.get("model"),
        profile.get("detected_type"), int(profile.get("confidence") or 0),
        tuple((item.get("kind"), item.get("source"), item.get("value"),
               int(item.get("confidence") or 0))
              for item in profile.get("evidence") or []),
    )


_PROFILE_UPSERT_SQL = """
    INSERT INTO device_profiles
        (device_id, detected_name, manufacturer, model, detected_type,
         confidence, evidence_json, services_json, open_ports_json,
         last_identified)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(device_id) DO UPDATE SET
        detected_name=excluded.detected_name,
        manufacturer=excluded.manufacturer,
        model=excluded.model,
        detected_type=excluded.detected_type,
        confidence=excluded.confidence,
        evidence_json=excluded.evidence_json,
        services_json=excluded.services_json,
        open_ports_json=excluded.open_ports_json,
        last_identified=excluded.last_identified
"""


def store_profiles(db: Database, items: Iterable[tuple],
                   identified_at: datetime,
                   changes: Optional[dict[int, list]] = None) -> int:
    """Guarda todos los perfiles de una ronda en UNA transaccion.

    ``items`` son ``(device_id, perfil)`` o ``(device_id, perfil, momento)``;
    sin momento propio se usa ``identified_at``.

    Mismo efecto por fila que ``DeviceProfileRepository.upsert`` (misma
    sentencia, mismo recorte de confianza y misma serializacion), pero sin
    abrir dos conexiones y confirmar una vez por equipo: con 96 equipos de la
    captura real la escritura pasaba de ~1,1 s a unos milisegundos. Si el
    repositorio gana un ``upsert_many``, esta funcion debe delegar en el.
    """
    rows = []
    for entry in items:
        device_id, profile = entry[0], entry[1]
        moment = entry[2] if len(entry) > 2 and entry[2] is not None else identified_at
        rows.append((
            int(device_id), profile.get("detected_name"), profile.get("manufacturer"),
            profile.get("model"), profile.get("detected_type"),
            max(0, min(100, int(profile.get("confidence") or 0))),
            json.dumps(profile.get("evidence") or [], ensure_ascii=False),
            json.dumps(profile.get("services") or [], ensure_ascii=False),
            json.dumps(profile.get("open_ports") or []),
            moment.astimezone(timezone.utc).isoformat(),
        ))
    if not rows:
        return 0
    with db.connect() as conn:
        conn.executemany(_PROFILE_UPSERT_SQL, rows)
        for device_id, cambios in (changes or {}).items():
            guardar_cambios(conn, device_id, cambios, identified_at)
    return len(rows)


# Las que se pasan al barrido de una vez: un anuncio puede traer cuantas quiera.
MAX_SIN_VER = 64


class IdentityService:
    def __init__(self, db: Database, online_ttl: int = 90,
                 router_clients_provider=None, local_macs_provider=None,
                 anchors_provider=None):
        self.devices = DeviceRepository(db)
        self.profiles = DeviceProfileRepository(db)
        self.online_ttl = max(15, int(online_ttl))
        self.router_clients_provider = router_clients_provider
        # MACs de esta PC (y sus variantes con bit local): no se sondea a si
        # misma ni se deja contaminar por otra MAC que comparta su IP. [M1/M2]
        self.local_macs_provider = local_macs_provider
        # Anclas que la escucha pasiva guardo por equipo ({device_id: [...]}).
        self.anchors_provider = anchors_provider
        # Se llama con los ids identificados al acabar cada ronda (p. ej. para ver
        # si un equipo nuevo es uno bloqueado que cambio de direccion).
        self.after_refresh: Optional[Callable[[list[int]], object]] = None
        self._last_refresh: Optional[str] = None
        self._last_error: Optional[str] = None
        self._running = False
        self._run_lock = threading.Lock()
        # Parada cooperativa (ver stop): una ronda en curso al cerrar la app no
        # guarda perfiles despues del cierre.
        self._stop = threading.Event()
        self._sin_ver: set[str] = set()

    def oidos_sin_ver(self) -> list[str]:
        """Direcciones que contestaron a mDNS, SSDP o WS-Discovery sin estar en linea.

        Una vez cada una: el barrido siguiente les pregunta, y solo entra quien le conteste
        con su MAC. Un anuncio no basta, porque puede llevar la direccion de otro.
        """
        oidos, self._sin_ver = self._sin_ver, set()
        return sorted(oidos)[:MAX_SIN_VER]

    def _own_macs(self) -> frozenset[str]:
        if not self.local_macs_provider:
            return frozenset()
        try:
            return _expandir_propias(self.local_macs_provider() or ())
        except Exception:
            log.debug("No se pudo leer la lista de MAC propias", exc_info=True)
            return frozenset()

    def stop(self) -> None:
        """Pide a una ronda de identificacion en curso que no guarde nada mas.

        Los sondeos que aun no han empezado se cancelan y no se escribe ningun
        perfil; una escritura que ya habia empezado termina entera.
        """
        self._stop.set()

    def _stopped(self) -> dict:
        return {"status": "stopped", "message": "La aplicacion se esta cerrando.",
                "scanned": 0, "identified": 0, "reclassified": 0}

    @property
    def status(self) -> dict:
        return {
            "running": self._running,
            "last_refresh": self._last_refresh,
            "last_error": self._last_error,
        }

    def _profile(self, device: dict, mdns: dict, ssdp: list[dict],
                 wsd: list[dict], nb_name: Optional[str], ports: list[int],
                 snmp: dict, web: Optional[dict] = None,
                 router_client: Optional[dict] = None,
                 passive: Optional[list[dict]] = None) -> dict:
        if _es_propia(device.get("mac"), self._own_macs()):
            return self_profile(device)
        web = web or {}
        router_client = router_client or {}
        evidence: list[dict] = []
        services = list(mdns.get("services", []))
        services.extend(web.get("services") or [])
        if wsd:
            service_name = (
                "ONVIF / WS-Discovery"
                if any("onvif" in " ".join(item.get("scopes", [])).lower()
                       or "networkvideotransmitter" in
                       " ".join(item.get("types", [])).lower() for item in wsd)
                else "WS-Discovery"
            )
            services.append({"name": service_name, "protocol": "udp", "port": 3702})
        if snmp:
            services.append({"name": "SNMP (solo lectura)", "protocol": "udp", "port": 161})
        for port in ports:
            services.append({"name": COMMON_PORTS.get(port, f"TCP {port}"),
                             "port": port, "protocol": "tcp"})

        mdns_names, mdns_manufacturers, mdns_models = _mdns_identity_candidates(mdns)

        # Fabricante y modelo se resuelven antes que el nombre: deciden si un
        # nombre anunciado es informativo o solo repite la marca o el modelo.
        manufacturer_candidates: list[tuple[int, str, str]] = []
        manufacturer_candidates.extend(mdns_manufacturers)
        for item in ssdp:
            value = _clean(item.get("manufacturer"))
            if value:
                manufacturer_candidates.append((92, value, "SSDP/UPnP"))
        snmp_manufacturer = _manufacturer_from_text(snmp.get("description"))
        if snmp_manufacturer:
            manufacturer_candidates.append((78, snmp_manufacturer, "SNMP sysDescr"))
        vendor = _clean(device.get("vendor"))
        if vendor and not vendor.lower().startswith(("mac aleatoria", "desconocido")):
            manufacturer_candidates.append((52, vendor, "OUI MAC"))
        for item in web.get("observations") or []:
            if item.get("kind") == "manufacturer":
                value = _clean(item.get("value"))
                if value:
                    manufacturer_candidates.append((
                        int(item.get("confidence") or 0), value,
                        str(item.get("source") or "Huella web"),
                    ))
        manufacturer_candidates.sort(reverse=True)
        manufacturer = manufacturer_candidates[0][1] if manufacturer_candidates else None
        manufacturer_source = manufacturer_candidates[0][2] if manufacturer_candidates else None

        model_candidates: list[tuple[int, str, str]] = []
        model_candidates.extend(mdns_models)
        for item in ssdp:
            value = _modelo(item.get("model"))
            if value:
                model_candidates.append((96, value, "SSDP/UPnP"))
        for item in wsd:
            value = _clean(item.get("hardware"))
            if value:
                model_candidates.append((93, value, "WS-Discovery/ONVIF"))
        for item in web.get("observations") or []:
            if item.get("kind") == "model":
                value = _clean(item.get("value"))
                if value:
                    model_candidates.append((
                        int(item.get("confidence") or 0), value,
                        str(item.get("source") or "Huella web"),
                    ))
        model_candidates.sort(reverse=True)
        model = model_candidates[0][1] if model_candidates else None

        names: list[tuple[int, str, str]] = []
        for item in ssdp:
            names.append((95, item.get("friendly_name"), "SSDP/UPnP"))
        names.extend(mdns_names)
        for name in mdns.get("names", []):
            names.append((84, name, "mDNS/Bonjour"))
        for item in wsd:
            names.append((92, item.get("name"), "WS-Discovery/ONVIF"))
        names.append((82, snmp.get("name"), "SNMP sysName"))
        names.append((88, nb_name, "NetBIOS"))
        names.append((95, router_client.get("user_alias"), _ALIAS_DEL_ROUTER))
        names.append((88, router_client.get("hostname"), "DHCP del router (MAC exacta)"))
        # Escucha pasiva (frente P): el nombre que el propio equipo da al pedir IP.
        # Un generico ("iPhone", "android-...") no es un nombre, pero dice que es.
        type_candidates: list[tuple[int, str, str]] = []
        for anchor in passive or ():
            score = {"dhcp_hostname": 88, "dhcp_fqdn": 86}.get(anchor.get("kind"))
            dicho = str(anchor.get("value") or "")
            if anchor.get("kind") == "dhcp_fqdn":
                dicho = dicho.split(".")[0]
            if score and not nombre_generico(dicho):
                names.append((score, dicho, "DHCP (nombre que da el equipo)"))
            elif score and (value := infer_device_type(None, dicho)):
                # Una caja de tele con Android da el mismo que un movil: lo que su «android-dhcp».
                type_candidates.append((72 if "Android" in value else 84, value, "DHCP (nombre que da el equipo)"))
        for item in web.get("observations") or []:
            if item.get("kind") == "name":
                names.append((
                    int(item.get("confidence") or 0), item.get("value"),
                    str(item.get("source") or "Huella web"),
                ))
        names.append((58, device.get("hostname"), _NOMBRE_DE_LA_FILA))
        for _, raw, source in names:
            value, score = _tipo_de_nombre_de_fabrica(raw)
            if value and source != _NOMBRE_DE_LA_FILA:       # el hostname ya se mira con el resto del texto
                type_candidates.append((score, value, source))
        brand_context = (manufacturer, device.get("vendor"))
        names = [
            (score, value, source)
            for score, value, source in (
                (score, _name_value(raw, source == _ALIAS_DEL_ROUTER), source) for score, raw, source in names
            )
            if value and informative_name(value, manufacturers=brand_context, model=model,
                                          de_persona=source == _ALIAS_DEL_ROUTER)
        ]
        names.sort(reverse=True)
        detected_name = names[0][1] if names else None
        if names:
            evidence.append({"kind": "name", "source": names[0][2],
                             "value": names[0][1], "confidence": names[0][0]})
        if manufacturer_candidates:
            evidence.append({
                "kind": "manufacturer", "source": manufacturer_source,
                "value": manufacturer, "confidence": manufacturer_candidates[0][0],
            })
        if model_candidates:
            evidence.append({
                "kind": "model", "source": model_candidates[0][2],
                "value": model, "confidence": model_candidates[0][0],
            })

        for item in ssdp:
            # «Windows Media Player» solo habla del aparato si es de Microsoft.
            es_microsoft = "microsoft" in str(item.get("manufacturer") or "").lower()
            joined = " ".join(str(value or "") for value in (
                item.get("friendly_name"), item.get("model") if es_microsoft else _modelo(item.get("model")),
                item.get("device_type"), item.get("server")))
            value, score = _type_from_text(joined)
            if value:
                type_candidates.append((score, value, "SSDP/UPnP"))
        value, score = _type_from_wsd(wsd)
        if value:
            type_candidates.append((score, value, "WS-Discovery/ONVIF"))
        value, score = _type_from_text(snmp.get("description"))
        if value:
            type_candidates.append((min(score, 88), value, "SNMP sysDescr"))
        if nb_name:
            value, score = _tipo_por_netbios(nb_name, manufacturer, services, ports,
                                             (device.get("custom_name"), device.get("hostname"), model))
            if value:
                type_candidates.append((score, value, "NetBIOS"))
        router_type = _clean(
            router_client.get("user_device_type") or router_client.get("device_type")
        )
        if router_type and router_type.lower() not in {"unknown", "other", "desconocido"}:
            inferred, inferred_score = _type_from_text(router_type)
            type_candidates.append((
                max(80, min(90, inferred_score or 84)),
                inferred or router_type,
                "Tipo declarado en el router (MAC exacta)",
            ))
        for item in web.get("observations") or []:
            if item.get("kind") == "type":
                value = _clean(item.get("value"))
                if value:
                    type_candidates.append((
                        int(item.get("confidence") or 0), value,
                        str(item.get("source") or "Huella web"),
                    ))
        sistema_dhcp = None
        for anchor in passive or ():
            if anchor.get("kind") != "dhcp_vendor_class":
                continue
            sistema, tipo_dhcp, conf_dhcp = sistema_por_vendor_class(anchor.get("value"))
            sistema_dhcp = sistema_dhcp or sistema
            if tipo_dhcp:
                type_candidates.append((conf_dhcp, tipo_dhcp, "DHCP (sistema del equipo)"))
        type_candidates.extend(_derived_type_candidates(
            device, detected_name, model, manufacturer, manufacturer_source,
            services, ports, " ".join(label for _, label, _ in type_candidates),
        ))
        type_candidates.sort(reverse=True)
        detected_type = type_candidates[0][1] if type_candidates else None
        if type_candidates:
            evidence.append({"kind": "type", "source": type_candidates[0][2],
                             "value": detected_type, "confidence": type_candidates[0][0]})
        description = _clean(snmp.get("description"), 300)
        if description:
            evidence.append({
                "kind": "system", "source": "SNMP sysDescr",
                "value": description, "confidence": 72,
            })
        if sistema_dhcp:
            evidence.append({
                "kind": "system", "source": "DHCP (sistema del equipo)",
                "value": sistema_dhcp, "confidence": 72,
            })
        evidence.extend(dict(item) for item in web.get("observations") or [] if item.get("kind") == "system")
        malla = next((item for item in mdns.get("services", []) if item.get("name") == _MALLA_CUDY), None)
        if malla and brand_of(vendor or "") == "Cudy":
            version = (malla.get("properties") or {}).get("version")
            evidence.append({
                "kind": "system", "source": _FUENTE_MALLA, "confidence": 72,
                "value": "parece el que dirige su malla" + (f" (versión {version})" if version else ""),
            })
        location = next(
            (sitio for item in wsd if (sitio := _ubicacion(item.get("location")))),
            None,
        )
        if location:
            evidence.append({
                "kind": "location", "source": "WS-Discovery/ONVIF",
                "value": location, "confidence": 72,
            })
        if router_client:
            connection = " ".join(filter(None, (
                _clean(router_client.get("port")),
                _clean(router_client.get("port_id")),
            )))
            if connection:
                evidence.append({
                    "kind": "connection", "source": "Tabla de clientes del router",
                    "value": connection, "confidence": 78,
                })

        # Deduplicar servicios que aparezcan por mDNS y por puerto.
        unique_services = []
        seen = set()
        for item in services:
            marker = (
                str(item.get("name")), int(item.get("port") or 0),
                str(item.get("instance") or ""),
            )
            if marker not in seen:
                seen.add(marker)
                unique_services.append(item)
        return {
            "detected_name": detected_name,
            "manufacturer": manufacturer,
            "model": model,
            "detected_type": detected_type,
            "confidence": confianza_global(evidence),
            "evidence": evidence,
            "services": unique_services,
            "open_ports": ports,
        }

    def refresh(self, device_ids: Optional[Iterable[int]] = None) -> dict:
        if self._stop.is_set():
            return self._stopped()
        if not self._run_lock.acquire(blocking=False):
            return {"status": "busy", "message": "La identificacion ya esta en curso."}
        self._running = True
        started = datetime.now(timezone.utc)
        try:
            selected = set(int(value) for value in device_ids) if device_ids is not None else None
            cutoff = started - timedelta(seconds=self.online_ttl)
            # Primero se elige el ocupante mas reciente de cada IP entre los
            # equipos realmente en linea. Solo despues se aplica device_ids:
            # nunca se sondea una IP historica que ahora pertenece a otra MAC.
            by_ip: dict[str, tuple[datetime, dict]] = {}
            all_rows = self.devices.all()
            for row in all_rows:
                seen_at = parse_iso(row.get("last_seen"))
                if not row.get("ip") or seen_at is None or seen_at < cutoff:
                    continue
                ip = str(row["ip"])
                current = by_ip.get(ip)
                marker = (seen_at, int(row["id"]))
                if current is None or marker > (current[0], int(current[1]["id"])):
                    by_ip[ip] = (seen_at, row)
            devices = [
                pair[1] for pair in by_ip.values()
                if selected is None or int(pair[1]["id"]) in selected
            ]
            if not devices:
                reclassified = (self._reclassify_stored(all_rows, started)
                                if selected is None else 0)
                self._last_refresh = started.isoformat()
                self._last_error = None
                return {
                    "status": "ok", "scanned": 0, "identified": 0,
                    "reclassified": reclassified,
                    "message": "No hay dispositivos en linea elegibles para identificar.",
                }

            with ThreadPoolExecutor(max_workers=3) as pool:
                discovery = {
                    "mDNS": pool.submit(mdns_discover),
                    "SSDP": pool.submit(ssdp_discover),
                    "WS-Discovery": pool.submit(wsd_discover),
                }
                maps: dict[str, dict] = {}
                for protocol, future in discovery.items():
                    try:
                        maps[protocol] = future.result() or {}
                    except Exception:
                        # Un protocolo roto no anula la identificacion: los
                        # otros dos y los sondeos por equipo siguen valiendo.
                        log.warning("Descubrimiento %s fallido", protocol, exc_info=True)
                        maps[protocol] = {}
                mdns_map, ssdp_map, wsd_map = maps["mDNS"], maps["SSDP"], maps["WS-Discovery"]
                self._sin_ver |= {ip for mapa in maps.values() for ip in mapa} - by_ip.keys()
            if self._stop.is_set():
                return self._stopped()

            router_map = {}
            if self.router_clients_provider:
                try:
                    router_map = self.router_clients_provider() or {}
                except Exception:
                    log.debug("No se pudo leer la cache del router", exc_info=True)

            # A esta PC no se la sondea (seria sondearse a si misma); su perfil se
            # resuelve sin red mas abajo. [M1]
            own = self._own_macs()
            to_probe = [row for row in devices if not _es_propia(row.get("mac"), own)]
            anchors_map: dict = {}
            if self.anchors_provider:
                try:
                    anchors_map = self.anchors_provider() or {}
                except Exception:
                    log.debug("No se pudieron leer las anclas pasivas", exc_info=True)
            probes: dict[int, tuple[Optional[str], list[int], dict, dict]] = {}
            with ThreadPoolExecutor(max_workers=min(16, max(1, len(to_probe) or 1))) as pool:
                futures = {
                    pool.submit(self._sondear, row): int(row["id"])
                    for row in to_probe
                }
                for future in as_completed(futures):
                    if self._stop.is_set():
                        for pendiente in futures:
                            pendiente.cancel()
                        break
                    device_id = futures[future]
                    try:
                        probes[device_id] = future.result()
                    except Exception:
                        log.warning("Sondeo de identidad fallido para el equipo %s",
                                    device_id, exc_info=True)
                        probes[device_id] = (None, [], {}, {})

            if self._stop.is_set():
                return self._stopped()
            # Una sola lectura de perfiles en vez de una consulta por equipo.
            previous_map = self.profiles.map_all()
            identified = 0
            to_store: list[tuple[int, dict]] = []
            for device in devices:
                device_id, ip = int(device["id"]), str(device["ip"])
                nb_name, ports, snmp, web = probes.get(
                    device_id, (None, [], {}, {})
                )
                client = router_map.get(normalize_mac(str(device.get("mac") or "")), {})
                fresh = self._profile(
                    device, mdns_map.get(ip, {}), ssdp_map.get(ip, []),
                    wsd_map.get(ip, []), nb_name, ports, snmp, web, client,
                    passive=anchors_map.get(device_id),
                )
                observed_at = started.isoformat()
                for item in fresh["evidence"]:
                    item["observed_at"] = observed_at
                previous = previous_map.get(device_id)
                if previous:
                    previous_at = previous.get("last_identified")
                    for item in previous.get("evidence", []):
                        item.setdefault("observed_at", previous_at)
                profile = merge_profiles(previous, fresh, device=device, now=started)
                to_store.append((device_id, profile))
                if profile["detected_name"] or profile["detected_type"] or profile["model"]:
                    identified += 1
            desde = puertos_desde(SettingsRepository(self.profiles.db), COMMON_PORTS, started)
            store_profiles(self.profiles.db, to_store, started, changes={
                device_id: cambios for device_id, perfil in to_store
                if (cambios := cambios_de_perfil(previous_map.get(device_id), perfil, desde))})
            # En una ronda completa, los perfiles de equipos que no estan en
            # linea se reevaluan con las reglas actuales (sin red).
            reclassified = 0
            if selected is None:
                reclassified = self._reclassify_stored(
                    all_rows, started, previous_map,
                    exclude={device_id for device_id, _ in to_store},
                )
            self._last_refresh = started.isoformat()
            self._last_error = None
            if self.after_refresh is not None:
                try:
                    self.after_refresh([device_id for device_id, _ in to_store])
                except Exception:
                    log.exception("Fallo la revision posterior a la identificacion")
            return {
                "status": "ok", "scanned": len(devices), "identified": identified,
                "reclassified": reclassified,
                "message": f"Identificacion completada: {identified}/{len(devices)} con pistas utiles.",
            }
        except Exception as exc:
            self._last_error = str(exc)
            log.exception("Fallo la identificacion avanzada")
            return {"status": "error", "message": str(exc), "scanned": 0, "identified": 0}
        finally:
            self._running = False
            self._run_lock.release()

    def _reclassify_stored(self, rows: list[dict], fallback_time: datetime,
                           profiles_map: Optional[dict[int, dict]] = None,
                           exclude: Iterable[int] = ()) -> int:
        """Reevalua sin red los perfiles guardados; solo escribe los que cambian.

        Conserva el ``last_identified`` de cada perfil: reclasificar no es
        volver a identificar.
        """
        if profiles_map is None:
            profiles_map = self.profiles.map_all()
        skip = set(exclude)
        own = self._own_macs()
        rows_by_id = {int(row["id"]): row for row in rows}
        updates: list[tuple[int, dict, datetime]] = []
        for device_id, stored in profiles_map.items():
            row = rows_by_id.get(int(device_id))
            if row is None or int(device_id) in skip:
                continue
            try:
                updated = reclassify_profile(row, stored, own_macs=own)
            except Exception:
                log.warning("No se pudo reclasificar el perfil %s", device_id, exc_info=True)
                continue
            if _identity_signature(updated) != _identity_signature(stored):
                when = parse_iso(stored.get("last_identified")) or fallback_time
                updates.append((int(device_id), updated, when))
        store_profiles(self.profiles.db, updates, fallback_time)
        return len(updates)

    def reclassify_stored(self) -> dict:
        """Aplica las reglas actuales a todos los perfiles guardados, sin red."""
        if not self._run_lock.acquire(blocking=False):
            return {"status": "busy", "message": "La identificacion ya esta en curso."}
        try:
            count = self._reclassify_stored(self.devices.all(), datetime.now(timezone.utc))
            return {"status": "ok", "reclassified": count}
        finally:
            self._run_lock.release()

    def _sondear(self, row: dict) -> tuple[Optional[str], list[int], dict, dict]:
        """_probe_one y, ademas, lo que solo entienden los equipos de una marca."""
        ip = str(row["ip"])
        # Hay integraciones y tests cuyo _probe_one devuelve solo (NetBIOS, puertos).
        nb_name, ports, snmp, web = (*self._probe_one(ip), {}, {})[:4]
        marca = brand_of(str(row.get("vendor") or ""))
        propias = dahua_info(ip) if 37777 in ports or marca == "Dahua" else []
        # Una peticion mas como mucho: donde la portada nombro LuCI o, en un Cudy, en su primera web.
        puerto = web.get("luci_port")
        if not puerto and marca == "Cudy" and web.get("services"):
            puerto = web["services"][0].get("port")
        if puerto:
            propias = [*propias, *router_luci(ip, puerto, marca == "Cudy")]
        if propias:
            web = {**web, "observations": [*(web.get("observations") or []), *propias]}
        return nb_name, ports, snmp, web

    @staticmethod
    def _probe_one(ip: str) -> tuple[Optional[str], list[int], dict, dict]:
        with ThreadPoolExecutor(max_workers=3) as pool:
            nb = pool.submit(netbios_name, ip)
            ports = pool.submit(probe_open_ports, ip)
            snmp = pool.submit(snmp_system_info, ip)
            nb_result, port_result, snmp_result = nb.result(), ports.result(), snmp.result()
        try:
            web = fingerprint_web_services(ip, port_result)
        except Exception:
            # Antes un fallo aqui descartaba tambien NetBIOS, puertos y SNMP.
            log.warning("Huella web fallida en %s", ip, exc_info=True)
            web = {}
        return nb_result, port_result, snmp_result, web
