"""Motor de descubrimiento: escaneo ARP de la LAN + enriquecimiento.

Devuelve dispositivos observados en el segmento local. El enriquecimiento
(fabricante, hostname, tipo) se hace sobre datos reales:
  * MAC/IP    -> respuesta ARP real del dispositivo
  * vendor    -> base OUI IEEE (offline)
  * hostname  -> DNS inverso real (con timeout)
  * tipo      -> heuristica etiquetada como inferencia
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .device_type import infer_device_type
from .interfaces import ActiveSubnet, list_active_subnets
from .oui import is_locally_administered, normalize_mac, shared_lookup

log = logging.getLogger("lanmanager.discovery")


@dataclass
class DiscoveredDevice:
    mac: str
    ip: str
    iface: str
    vendor: Optional[str] = None
    hostname: Optional[str] = None
    device_type: Optional[str] = None
    is_gateway: bool = False
    is_self: bool = False
    is_random_mac: bool = False
    seen_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def as_dict(self) -> dict:
        d = {
            "mac": self.mac, "ip": self.ip, "iface": self.iface,
            "vendor": self.vendor, "hostname": self.hostname,
            "device_type": self.device_type, "is_gateway": self.is_gateway,
            "is_self": self.is_self, "is_random_mac": self.is_random_mac,
        }
        return d


def resolve_hostname(ip: str, timeout: float = 0.6) -> Optional[str]:
    """DNS inverso con timeout. Devuelve None si no resuelve."""
    prev = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        name, _, _ = socket.gethostbyaddr(ip)
        if name.lower().rstrip(".") in {
            "localhost", "host.docker.internal", "gateway.docker.internal",
        }:
            return None
        return name
    except Exception:
        return None
    finally:
        socket.setdefaulttimeout(prev)


def arp_scan_subnet(cidr: str, iface: Optional[str] = None,
                    timeout: float = 3.0, retry: int = 1) -> list[dict]:
    """Escaneo ARP de una subred. Devuelve [{ip, mac}]. Requiere Npcap/root."""
    from scapy.all import ARP, Ether, srp  # import diferido

    ether = Ether(dst="ff:ff:ff:ff:ff:ff")
    arp = ARP(pdst=cidr)
    kwargs = dict(timeout=timeout, retry=retry, verbose=False)
    if iface:
        kwargs["iface"] = iface
    answered, _ = srp(ether / arp, **kwargs)
    found = []
    for _, received in answered:
        found.append({"ip": received.psrc, "mac": normalize_mac(received.hwsrc)})
    return found


def _parse_windows_arp(output: str, cidr: str) -> list[dict]:
    """Extrae vecinos IPv4 unicast de la salida de ``arp -a``."""
    network = ipaddress.ip_network(cidr, strict=False)
    pattern = re.compile(
        r"\b(\d{1,3}(?:\.\d{1,3}){3})\s+"
        r"([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\b"
    )
    found: dict[str, dict] = {}
    for line in output.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        try:
            address = ipaddress.ip_address(match.group(1))
        except ValueError:
            continue
        mac = normalize_mac(match.group(2))
        if (
            address not in network
            or address in (network.network_address, network.broadcast_address)
            or not mac
            or mac in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}
        ):
            continue
        # El bit menos significativo del primer octeto identifica direcciones
        # multicast; no representan un dispositivo individual.
        if int(mac.split(":", 1)[0], 16) & 1:
            continue
        found[str(address)] = {"ip": str(address), "mac": mac}
    return list(found.values())


def windows_neighbor_scan_subnet(
    cidr: str,
    local_ip: str,
    *,
    settle_seconds: float = 0.8,
) -> list[dict]:
    """Descubrimiento auxiliar mediante la pila de red de Windows.

    Algunas combinaciones de Wi-Fi y Npcap transmiten el ARP de Scapy pero no
    entregan sus respuestas al capturador. En ese caso se envía un datagrama
    mínimo a cada host para que Windows resuelva ARP y luego se consulta
    exclusivamente la tabla de vecinos de la interfaz local indicada.
    """
    if sys.platform != "win32":
        return []
    network = ipaddress.ip_network(cidr, strict=False)
    if network.num_addresses > 4096:
        return []

    def touch(address) -> None:
        if str(address) == local_ip:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.05)
            sock.sendto(b"\0", (str(address), 9))
        except OSError:
            pass
        finally:
            sock.close()

    with ThreadPoolExecutor(max_workers=64) as pool:
        list(pool.map(touch, network.hosts()))
    time.sleep(max(0.0, min(float(settle_seconds), 2.0)))

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        ["arp", "-a", "-N", local_ip],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=5,
        check=False,
        creationflags=creationflags,
    )
    return _parse_windows_arp(result.stdout, str(network))


def _local_macs() -> set[str]:
    """MACs de las propias interfaces, para marcar el equipo que corre el agente."""
    macs: set[str] = set()
    try:
        from scapy.all import get_if_list, get_if_hwaddr
        for name in get_if_list():
            try:
                macs.add(normalize_mac(get_if_hwaddr(name)))
            except Exception:
                continue
    except Exception:
        pass
    return {m for m in macs if m and m != "00:00:00:00:00:00"}


def discover(
    subnets: Optional[list[ActiveSubnet]] = None,
    resolve_hostnames: bool = True,
    timeout: float = 3.0,
) -> list[DiscoveredDevice]:
    """Descubre dispositivos en todas las subredes activas y los enriquece."""
    if subnets is None:
        subnets = list_active_subnets()

    oui = shared_lookup()
    self_macs = _local_macs()

    # Escaneo ARP por subred, deduplicando por MAC (una MAC puede verse en varias)
    by_mac: dict[str, DiscoveredDevice] = {}
    gateways = {s.gateway for s in subnets if s.gateway}

    for sub in subnets:
        try:
            entries = arp_scan_subnet(sub.cidr, iface=sub.iface, timeout=timeout)
        except Exception as exc:
            log.warning("Escaneo ARP directo fallo en %s: %s", sub.cidr, exc)
            entries = []
        gateway_seen = bool(
            sub.gateway and any(item.get("ip") == sub.gateway for item in entries)
        )
        if sys.platform == "win32" and (len(entries) <= 1 or not gateway_seen):
            try:
                neighbors = windows_neighbor_scan_subnet(sub.cidr, sub.local_ip)
                by_ip = {item["ip"]: item for item in entries}
                for item in neighbors:
                    by_ip.setdefault(item["ip"], item)
                entries = list(by_ip.values())
                log.info(
                    "Descubrimiento auxiliar de Windows en %s: %d vecino(s)",
                    sub.cidr, len(neighbors),
                )
            except Exception as exc:
                log.warning(
                    "Descubrimiento auxiliar de Windows fallo en %s: %s",
                    sub.cidr, exc,
                )
        for e in entries:
            mac, ip = e["mac"], e["ip"]
            if not mac:
                continue
            if mac in by_mac:
                continue
            dev = DiscoveredDevice(
                mac=mac, ip=ip, iface=sub.iface,
                is_gateway=(ip in gateways),
                is_self=(mac in self_macs),
                is_random_mac=is_locally_administered(mac),
            )
            dev.vendor = oui.lookup(mac)
            by_mac[mac] = dev

        # Asegurar que el propio equipo aparezca aunque no responda a su ARP
        if sub.local_ip and sub.gateway:
            pass  # el host local suele responder; ver _local_macs para marcarlo

    devices = list(by_mac.values())

    # Resolucion de hostname en paralelo (I/O bound)
    if resolve_hostnames and devices:
        with ThreadPoolExecutor(max_workers=min(32, len(devices))) as pool:
            names = list(pool.map(lambda d: resolve_hostname(d.ip), devices))
        for dev, name in zip(devices, names):
            dev.hostname = name

    # Inferencia de tipo (etiquetada como suposicion)
    for dev in devices:
        dev.device_type = infer_device_type(dev.vendor, dev.hostname, dev.is_gateway)

    # Orden estable: gateway primero, luego por IP
    def sort_key(d: DiscoveredDevice):
        try:
            octets = tuple(int(x) for x in d.ip.split("."))
        except Exception:
            octets = (999,)
        return (not d.is_gateway, octets)

    devices.sort(key=sort_key)
    return devices
