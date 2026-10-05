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
import select
import socket
import ssl
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import unquote, urljoin, urlparse

from db.database import Database
from db.repositories import (
    DeviceProfileRepository,
    DeviceRepository,
    parse_iso,
)
from .http_fingerprint import HardDeadline, fingerprint_web_services, read_bounded
from .oui import normalize_mac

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
)

# Solo conservamos claves DNS-SD que describen al equipo. Se excluyen IDs,
# claves publicas, tokens y otros campos que no ayudan a la identidad.
DNS_SD_IDENTITY_KEYS = {
    "fn", "name", "hostname", "model", "md", "am", "ty", "product",
    "manufacturer", "mfg", "usb_mfg", "usb_mdl",
}

COMMON_PORTS = {
    22: "SSH",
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
    7000: "AirPlay",
    8008: "Google Cast",
    8009: "Google Cast",
    8080: "HTTP alternativo",
    8443: "HTTPS alternativo",
    8883: "MQTT seguro",
    9100: "Impresion RAW",
    62078: "Apple Lockdown / Wi-Fi Sync",
}


def _clean(value: object, limit: int = 160) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).replace("\x00", " ").split()).strip(" .-")
    return text[:limit] or None


def _generic_name(value: str | None) -> bool:
    text = (value or "").lower().rstrip(".")
    return not text or text in {
        "localhost", "host.docker.internal", "gateway.docker.internal",
        "router", "unknown", "desconocido",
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
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            connection = http.client.HTTPSConnection(
                expected_ip, port, timeout=timeout, context=context,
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


def _mdns_service(entry: dict, service: str, instance: str | None = None,
                  port: int = 0, properties: dict | None = None) -> None:
    item = entry["services"].setdefault(service, {"name": service})
    if instance:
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
        str(record["name"]).lower(): parse_dns_sd_txt(record["value"])
        for record in records
        if record["type"] == 16 and isinstance(record["value"], list)
    }
    entry = by_ip.setdefault(source_ip, {"names": set(), "services": {}})
    for record in records:
        name, value, rtype = str(record["name"]), record["value"], record["type"]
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
            properties = parse_dns_sd_txt(value)
            target_ip, port = instance_targets.get(instance_key, (source_ip, 0))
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


def _wsd_scope_value(scopes: Iterable[str], category: str) -> Optional[str]:
    marker = f"/{category.lower()}/"
    for scope in scopes:
        lower = scope.lower()
        position = lower.find(marker)
        if position < 0:
            continue
        value = unquote(scope[position + len(marker):]).replace("/", " ")
        cleaned = _clean(value, 160)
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


def netbios_name(ip: str, timeout: float = 0.45) -> Optional[str]:
    transaction = int(time.time_ns()) & 0xFFFF
    query = struct.pack("!HHHHHH", transaction, 0, 1, 0, 0, 0)
    query += _netbios_encoded_name() + struct.pack("!HH", 0x21, 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(timeout)
        sock.sendto(query, (ip, 137))
        payload, _ = sock.recvfrom(65535)
        if len(payload) >= 2 and struct.unpack("!H", payload[:2])[0] == transaction:
            return _clean(parse_netbios_node_status(payload))
    except OSError:
        return None
    finally:
        sock.close()
    return None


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
    request_id = int(time.time_ns() & 0x7FFFFFFF)
    packet = build_snmp_get(request_id)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(timeout)
        sock.sendto(packet, (ip, 161))
        payload, address = sock.recvfrom(65535)
        if address[0] != ip:
            return {}
        return parse_snmp_response(payload, request_id)
    except OSError:
        return {}
    finally:
        sock.close()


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


def _type_from_services(services: list[dict], ports: list[int]) -> tuple[Optional[str], int]:
    names = " ".join(str(item.get("name", "")).lower() for item in services)
    port_set = set(ports)
    if any(token in names for token in ("_ipp.", "_printer.")) or port_set & {515, 631, 9100}:
        return "Impresora", 88
    if "_googlecast." in names:
        return "TV / Streaming (Google Cast)", 90
    if "_airplay." in names or "_raop." in names:
        return "Apple / AirPlay", 82
    if "_apple-mobdev2." in names:
        return "Apple (iPhone/iPad)", 94
    if 62078 in port_set:
        return "Apple (iPhone/iPad probable)", 76
    if "_hap." in names:
        return "IoT / Hogar inteligente", 84
    if 554 in port_set and port_set & {80, 443, 8000, 8080}:
        return "Camara IP", 86
    if port_set & {445, 3389}:
        return "PC / Servidor Windows", 78
    # 5000/5001 no identifican un NAS por si solos: tambien los usan AirPlay,
    # servicios de desarrollo y aplicaciones moviles. Un NAS requiere nombre,
    # modelo o anuncio explicito (Synology/QNAP/DiskStation, etc.).
    if "_workstation." in names or "_smb." in names:
        return "Computadora / Servidor", 72
    return None, 0


def _type_from_text(text: str | None) -> tuple[Optional[str], int]:
    lower = (text or "").lower()
    hints = (
        (("camera", "hikvision", "dahua", "ipcam"), "Camara IP", 92),
        (("printer", "impresora", "epson", "brother"), "Impresora", 92),
        (("chromecast", "google cast", "roku", "fire tv"), "TV / Streaming", 90),
        (("iphone",), "Apple (iPhone)", 90),
        (("ipad",), "Apple (iPad)", 90),
        (("macbook", "imac"), "Apple (Mac)", 88),
        (("router", "gateway", "internetgatewaydevice"), "Router / Gateway", 92),
        (("nas", "diskstation", "synology", "qnap"), "NAS / Servidor", 90),
        (("desktop", "laptop", "windows"), "PC (Windows)", 82),
        (("echo", "alexa"), "IoT / Amazon Echo", 88),
    )
    for tokens, label, confidence in hints:
        if any(token in lower for token in tokens):
            return label, confidence
    return None, 0


def _mdns_identity_candidates(mdns: dict) -> tuple[list[tuple[int, str, str]],
                                                      list[tuple[int, str, str]],
                                                      list[tuple[int, str, str]]]:
    names, manufacturers, models = [], [], []
    for service in mdns.get("services", []):
        properties = service.get("properties") or {}
        source = f"DNS-SD TXT ({service.get('name', 'mDNS')})"
        for key in ("fn", "name", "hostname"):
            value = _clean(properties.get(key))
            if value and not _generic_name(value):
                names.append((90, value, source))
        for key in ("manufacturer", "mfg", "usb_mfg"):
            value = _clean(properties.get(key))
            if value:
                manufacturers.append((88, value, source))
        for key in ("model", "md", "am", "ty", "product", "usb_mdl"):
            value = _clean(properties.get(key))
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
    return next((label for token, label in _MANUFACTURER_HINTS if token in lower), None)


_PROFILE_FIELDS = {
    "name": "detected_name",
    "manufacturer": "manufacturer",
    "model": "model",
    "type": "detected_type",
}


def merge_profiles(previous: dict | None, fresh: dict) -> dict:
    """Conserva por campo la evidencia mas fuerte en vez de borrarla.

    Una ausencia transitoria de anuncios no debe hacer desaparecer un nombre o
    modelo ya observado. Las marcas de tiempo viven en cada evidencia para que
    la interfaz pueda mostrar cuando fue vista realmente.
    """
    if not previous:
        return fresh
    previous_evidence = list(previous.get("evidence") or [])
    fresh_evidence = list(fresh.get("evidence") or [])
    selected: list[dict] = []
    output = dict(fresh)

    for kind, field in _PROFILE_FIELDS.items():
        old_items = [item for item in previous_evidence if item.get("kind") == kind]
        new_items = [item for item in fresh_evidence if item.get("kind") == kind]
        old_score = max((int(item.get("confidence") or 0) for item in old_items), default=0)
        new_score = max((int(item.get("confidence") or 0) for item in new_items), default=0)
        if old_score > new_score:
            selected.extend(old_items)
            output[field] = previous.get(field)
        else:
            selected.extend(new_items)
            output[field] = fresh.get(field)

    main_kinds = set(_PROFILE_FIELDS)
    fresh_extra = [item for item in fresh_evidence if item.get("kind") not in main_kinds]
    previous_extra = [
        item for item in previous_evidence if item.get("kind") not in main_kinds
    ]
    selected.extend(fresh_extra or previous_extra)

    services = []
    markers = set()
    for item in [*(fresh.get("services") or []), *(previous.get("services") or [])]:
        marker = (
            str(item.get("name", "")),
            int(item.get("port") or 0),
            str(item.get("instance", "")),
        )
        if marker not in markers:
            markers.add(marker)
            services.append(item)
    output["services"] = services
    output["evidence"] = selected
    output["confidence"] = max(
        (int(item.get("confidence") or 0) for item in selected), default=0
    )
    return output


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


def store_profiles(db: Database, items: Iterable[tuple[int, dict]],
                   identified_at: datetime) -> int:
    """Guarda todos los perfiles de una ronda en UNA transaccion.

    Mismo efecto por fila que ``DeviceProfileRepository.upsert`` (misma
    sentencia, mismo recorte de confianza y misma serializacion), pero sin
    abrir dos conexiones y confirmar una vez por equipo: con 96 equipos de la
    captura real la escritura pasaba de ~1,1 s a unos milisegundos. Si el
    repositorio gana un ``upsert_many``, esta funcion debe delegar en el.
    """
    when = identified_at.astimezone(timezone.utc).isoformat()
    rows = [
        (int(device_id), profile.get("detected_name"), profile.get("manufacturer"),
         profile.get("model"), profile.get("detected_type"),
         max(0, min(100, int(profile.get("confidence") or 0))),
         json.dumps(profile.get("evidence") or [], ensure_ascii=False),
         json.dumps(profile.get("services") or [], ensure_ascii=False),
         json.dumps(profile.get("open_ports") or []), when)
        for device_id, profile in items
    ]
    if not rows:
        return 0
    with db.connect() as conn:
        conn.executemany(_PROFILE_UPSERT_SQL, rows)
    return len(rows)


class IdentityService:
    def __init__(self, db: Database, online_ttl: int = 90,
                 router_clients_provider=None):
        self.devices = DeviceRepository(db)
        self.profiles = DeviceProfileRepository(db)
        self.online_ttl = max(15, int(online_ttl))
        self.router_clients_provider = router_clients_provider
        self._last_refresh: Optional[str] = None
        self._last_error: Optional[str] = None
        self._running = False
        self._run_lock = threading.Lock()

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
                 router_client: Optional[dict] = None) -> dict:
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

        names: list[tuple[int, str, str]] = []
        mdns_names, mdns_manufacturers, mdns_models = _mdns_identity_candidates(mdns)
        for item in ssdp:
            name = _clean(item.get("friendly_name"))
            if name and not _generic_name(name):
                names.append((95, name, "SSDP/UPnP"))
        names.extend(mdns_names)
        for name in mdns.get("names", []):
            name = _clean(name)
            if name and not _generic_name(name):
                names.append((84, name, "mDNS/Bonjour"))
        for item in wsd:
            name = _clean(item.get("name"))
            if name and not _generic_name(name):
                names.append((92, name, "WS-Discovery/ONVIF"))
        snmp_name = _clean(snmp.get("name"))
        if snmp_name and not _generic_name(snmp_name):
            names.append((82, snmp_name, "SNMP sysName"))
        if nb_name and not _generic_name(nb_name):
            names.append((88, nb_name, "NetBIOS"))
        router_alias = _clean(router_client.get("user_alias"))
        router_hostname = _clean(router_client.get("hostname"))
        if router_alias and not _generic_name(router_alias):
            names.append((95, router_alias, "Alias del router (MAC exacta)"))
        if router_hostname and not _generic_name(router_hostname):
            names.append((88, router_hostname, "DHCP del router (MAC exacta)"))
        for item in web.get("observations") or []:
            if item.get("kind") == "name":
                value = _clean(item.get("value"))
                if value and not _generic_name(value):
                    names.append((
                        int(item.get("confidence") or 0), value,
                        str(item.get("source") or "Huella web"),
                    ))
        hostname = _clean(device.get("hostname"))
        if hostname and not _generic_name(hostname):
            names.append((58, hostname.removesuffix(".local"), "DNS inverso"))
        names.sort(reverse=True)
        detected_name = names[0][1] if names else None
        if names:
            evidence.append({"kind": "name", "source": names[0][2],
                             "value": names[0][1], "confidence": names[0][0]})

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
        if manufacturer_candidates:
            evidence.append({
                "kind": "manufacturer", "source": manufacturer_candidates[0][2],
                "value": manufacturer, "confidence": manufacturer_candidates[0][0],
            })

        model_candidates: list[tuple[int, str, str]] = []
        model_candidates.extend(mdns_models)
        for item in ssdp:
            value = _clean(item.get("model"))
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
        if model_candidates:
            evidence.append({
                "kind": "model", "source": model_candidates[0][2],
                "value": model, "confidence": model_candidates[0][0],
            })

        type_candidates: list[tuple[int, str, str]] = []
        custom_type, custom_score = _type_from_text(device.get("custom_name"))
        if custom_type:
            type_candidates.append((
                max(94, custom_score), custom_type,
                "Nombre asignado por el usuario",
            ))
        for item in ssdp:
            joined = " ".join(str(item.get(key, "")) for key in
                              ("friendly_name", "model", "device_type", "server"))
            value, score = _type_from_text(joined)
            if value:
                type_candidates.append((score, value, "SSDP/UPnP"))
        value, score = _type_from_wsd(wsd)
        if value:
            type_candidates.append((score, value, "WS-Discovery/ONVIF"))
        value, score = _type_from_text(snmp.get("description"))
        if value:
            type_candidates.append((min(score, 88), value, "SNMP sysDescr"))
        value, score = _type_from_services(services, ports)
        if value:
            type_candidates.append((score, value, "Servicios de red"))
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
        # Solo nombres/modelos concretos pueden elevar la confianza. El fabricante
        # o una etiqueta generica como "Apple (iPhone/Mac/iPad)" no distinguen modelo.
        value, score = _type_from_text(" ".join(filter(None, (
            detected_name, model, device.get("hostname"),
        ))))
        if value:
            type_candidates.append((score, value, "Nombre/modelo"))
        if device.get("device_type"):
            type_candidates.append((50, str(device["device_type"]), "Heuristica OUI"))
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
        location = next(
            (_clean(item.get("location")) for item in wsd if _clean(item.get("location"))),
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

        confidence = max([item["confidence"] for item in evidence] or [0])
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
            "confidence": confidence,
            "evidence": evidence,
            "services": unique_services,
            "open_ports": ports,
        }

    def refresh(self, device_ids: Optional[Iterable[int]] = None) -> dict:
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
            for row in self.devices.all():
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
                self._last_refresh = started.isoformat()
                self._last_error = None
                return {
                    "status": "ok", "scanned": 0, "identified": 0,
                    "message": "No hay dispositivos en linea elegibles para identificar.",
                }

            with ThreadPoolExecutor(max_workers=3) as pool:
                mdns_future = pool.submit(mdns_discover)
                ssdp_future = pool.submit(ssdp_discover)
                wsd_future = pool.submit(wsd_discover)
                mdns_map = mdns_future.result()
                ssdp_map = ssdp_future.result()
                wsd_map = wsd_future.result()

            router_map = {}
            if self.router_clients_provider:
                try:
                    router_map = self.router_clients_provider() or {}
                except Exception:
                    log.debug("No se pudo leer la cache del router", exc_info=True)

            probes: dict[int, tuple[Optional[str], list[int], dict, dict]] = {}
            with ThreadPoolExecutor(max_workers=min(16, max(1, len(devices)))) as pool:
                futures = {
                    pool.submit(self._probe_one, str(row["ip"])): int(row["id"])
                    for row in devices
                }
                for future in as_completed(futures):
                    device_id = futures[future]
                    try:
                        result = future.result()
                        # Compatibilidad con integraciones/tests anteriores que
                        # devolvian solo (NetBIOS, puertos).
                        probes[device_id] = (
                            result[0],
                            result[1],
                            result[2] if len(result) >= 3 else {},
                            result[3] if len(result) >= 4 else {},
                        )
                    except Exception:
                        log.warning("Sondeo de identidad fallido para el equipo %s",
                                    device_id, exc_info=True)
                        probes[device_id] = (None, [], {}, {})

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
                )
                observed_at = started.isoformat()
                for item in fresh["evidence"]:
                    item["observed_at"] = observed_at
                previous = previous_map.get(device_id)
                if previous:
                    previous_at = previous.get("last_identified")
                    for item in previous.get("evidence", []):
                        item.setdefault("observed_at", previous_at)
                profile = merge_profiles(previous, fresh)
                to_store.append((device_id, profile))
                if profile["detected_name"] or profile["detected_type"] or profile["model"]:
                    identified += 1
            store_profiles(self.profiles.db, to_store, started)
            self._last_refresh = started.isoformat()
            self._last_error = None
            return {
                "status": "ok", "scanned": len(devices), "identified": identified,
                "message": f"Identificacion completada: {identified}/{len(devices)} con pistas utiles.",
            }
        except Exception as exc:
            self._last_error = str(exc)
            log.exception("Fallo la identificacion avanzada")
            return {"status": "error", "message": str(exc), "scanned": 0, "identified": 0}
        finally:
            self._running = False
            self._run_lock.release()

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
