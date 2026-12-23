"""Enumeracion de interfaces de red activas y sus subredes IPv4.

Se apoya en la tabla de rutas de scapy (multiplataforma). Devuelve una subred por
interfaz FISICA con IP local, para escanear la LAN real (Fase 1).

Excluye adaptadores VIRTUALES o de VPN (Radmin, Hamachi, VMware, Hyper-V, TAP, etc.),
porque esas redes contienen equipos ajenos y hacen que el propio equipo aparezca
duplicado (una vez por adaptador). Ver `_VIRTUAL_PATTERNS`.
"""
from __future__ import annotations

import ipaddress
import logging
import threading
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger("lanmanager.interfaces")

# Subcadenas (en minusculas) de descripciones de adaptadores a EXCLUIR del escaneo.
_VIRTUAL_PATTERNS = (
    "radmin", "hamachi", "zerotier", "tailscale", "wireguard", "openvpn",
    "nordlynx", "proton", "tap-windows", "tap adapter", "vpn",
    "virtual", "vmware", "virtualbox", "hyper-v", "vethernet",
    "loopback", "bluetooth", "wan miniport", "teredo", "isatap", "6to4",
    "pseudo-interface", "docker", "wi-fi direct", "vswitch",
)


@dataclass
class ActiveSubnet:
    iface: str            # nombre/ID de la interfaz
    local_ip: str         # IP de la PC en esa subred
    cidr: str             # subred a escanear, p. ej. 192.168.0.0/24
    gateway: Optional[str]  # gateway si se conoce
    host_count: int       # cantidad de hosts direccionables
    description: str = ""  # descripcion del adaptador (Windows)
    down: str = ""        # por que no se llega a ella (una ruta configurada que no esta puesta)
    # Los otros adaptadores con router propio y las mismas direcciones: no se barren.
    # Suelen estar en la misma red; si es otra, discovery lo avisa.
    same_range: tuple["ActiveSubnet", ...] = ()
    full_cidr: Optional[str] = None  # la red entera, si `cidr` es solo un trozo de ella

    def as_dict(self) -> dict:
        return {
            "iface": str(self.iface),
            "local_ip": self.local_ip,
            "cidr": self.cidr,
            "gateway": self.gateway,
            "host_count": self.host_count,
            "description": self.description,
        }


def _iface_name(iface) -> str:
    for attr in ("name", "description"):
        val = getattr(iface, attr, None)
        if val:
            return str(val)
    return str(iface)


def is_virtual_description(desc: Optional[str]) -> bool:
    d = (desc or "").lower()
    return any(p in d for p in _VIRTUAL_PATTERNS)


def ip_to_description() -> dict[str, str]:
    """Mapa IP-local -> descripcion del adaptador (Windows). {} en otros SO o si falla."""
    out: dict[str, str] = {}
    try:
        from scapy.arch.windows import get_windows_if_list  # solo Windows
        for it in get_windows_if_list():
            desc = str(it.get("description") or it.get("name") or "")
            for ip in (it.get("ips") or []):
                out[str(ip)] = desc
    except Exception:
        pass
    return out


_REFRESH_LOCK = threading.Lock()
_last_signature: Optional[frozenset] = None


def _refresh_if_network_changed(conf, descriptions: dict[str, str]) -> bool:
    """Recarga las tablas de Scapy si cambiaron las IP locales.

    Scapy lee la tabla de rutas y la lista de interfaces UNA vez, al importarse,
    y no las vuelve a leer nunca. Si la PC cambia de red con la aplicacion
    abierta (este usuario alterna 192.168.100.x, 192.168.0.x y 10.1.1.x), el
    escaner seguia barriendo la subred antigua con la IP antigua hasta
    reiniciar, y la red nueva no se escaneaba nunca. En Windows ademas la IP de
    cada interfaz va cacheada en ``conf.ifaces``: refrescar solo las rutas no
    basta.

    Comparar el mapa IP -> adaptador (que ya se consulta en cada llamada) es
    barato; las recargas, que son mas caras, solo ocurren cuando de verdad
    cambia algo. Solo LEE tablas del sistema: no emite trafico ni cambia nada.
    """
    global _last_signature
    signature = frozenset(descriptions.items())
    with _REFRESH_LOCK:
        previous, _last_signature = _last_signature, signature
        if previous is None or previous == signature:
            return False
        for owner, method in ((getattr(conf, "ifaces", None), "reload"),
                              (getattr(conf, "route", None), "resync")):
            refresh = getattr(owner, method, None)
            if not callable(refresh):
                continue
            try:
                refresh()
            except Exception:
                log.warning("No se pudo recargar %s de Scapy", method, exc_info=True)
        log.info("Cambio de red detectado: tablas de interfaces y rutas recargadas")
        return True


def _is_on_link(gateway, local_ip) -> bool:
    """Una ruta SIN siguiente salto es un segmento conectado directamente.

    Una ruta con gateway (la temporal de una red enrutada, una ruta estatica o
    una que empuja una VPN) lleva a una red detras de otro router: ARP no la
    alcanza, y barrerla solo generaba trafico inutil hacia ese router.
    """
    return str(gateway or "0.0.0.0") in ("0.0.0.0", "", str(local_ip))


def list_active_subnets(max_prefixlen_hosts: int = 4096,
                        include_virtual: bool = False) -> list[ActiveSubnet]:
    """Devuelve subredes IPv4 locales candidatas a escanear (solo fisicas por defecto).

    Filtra loopback (127/8), link-local (169.254/16), rutas de host (/31,/32), rutas
    con siguiente salto (redes detras de otro router) y —salvo include_virtual=True—
    adaptadores virtuales/VPN (por descripcion).
    """
    from scapy.all import conf  # import diferido: solo cuando se usa

    descriptions = ip_to_description()
    _refresh_if_network_changed(conf, descriptions)
    candidates: dict[str, list[tuple[tuple[int, int, int], ActiveSubnet]]] = {}
    gateways: dict[str, tuple[str, int]] = {}

    def route_metric(value) -> int:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 2**31 - 1

    # Primera pasada: detectar el gateway preferido por interfaz (destino
    # 0.0.0.0). Windows puede conservar rutas de un adaptador desconectado.
    for net, msk, gw, iface, outip, metric in conf.route.routes:
        try:
            if net == 0 and msk == 0 and gw not in ("0.0.0.0", "::"):
                name = _iface_name(iface)
                candidate = (str(gw), route_metric(metric))
                current = gateways.get(name)
                if current is None or candidate[1] < current[1]:
                    gateways[name] = candidate
        except Exception:
            continue

    for net, msk, gw, iface, outip, metric in conf.route.routes:
        try:
            if msk == 0:
                continue  # ruta por defecto
            network_int = net & msk
            net_addr = ipaddress.IPv4Address(network_int)
            netmask = ipaddress.IPv4Address(msk)
            if net_addr.is_loopback or net_addr.is_link_local or net_addr.is_multicast:
                continue
            if outip in (None, "0.0.0.0"):
                continue
            if not _is_on_link(gw, outip):
                continue
            out_ip = ipaddress.IPv4Address(outip)
            if out_ip.is_loopback or out_ip.is_link_local:
                continue

            # Excluir adaptadores virtuales / VPN por descripcion
            desc = descriptions.get(str(out_ip), "") or getattr(iface, "description", "") or ""
            if not include_virtual and is_virtual_description(desc):
                continue

            network = ipaddress.IPv4Network(f"{net_addr}/{netmask}", strict=False)
            # Descartar rutas de host/broadcast (/31, /32): no son subredes LAN utiles.
            if network.prefixlen >= 31:
                continue
            full_cidr = None
            if network.num_addresses > max_prefixlen_hosts:
                # Reducir a un /24 alrededor de la IP local para subredes gigantes
                full_cidr = str(network)
                network = ipaddress.IPv4Network(f"{outip}/24", strict=False)
            name = _iface_name(iface)
            sub = ActiveSubnet(
                iface=name,
                local_ip=str(out_ip),
                cidr=str(network),
                gateway=gateways.get(name, (None, 0))[0],
                host_count=max(network.num_addresses - 2, 0),
                description=desc,
                full_cidr=full_cidr,
            )
            default_route = gateways.get(name)
            # Si dos adaptadores anuncian la misma subred (por ejemplo Ethernet
            # activo y una ruta Wi-Fi residual), conservar el candidato con
            # gateway y menor metrica. No depender del orden de Scapy.
            score = (
                0 if default_route else 1,
                default_route[1] if default_route else 2**31 - 1,
                route_metric(metric),
            )
            candidates.setdefault(sub.cidr, []).append((score, sub))
        except Exception:
            continue

    results = []
    # Primero la red por la que se sale a internet (la de menor metrica): quien pregunta «cual es el router» mira la
    # primera, y con cable y Wi-Fi a la vez el orden de la tabla de rutas no lo dice.
    en_orden = [sorted(same, key=lambda item: item[0]) for same in candidates.values()]
    for same in sorted(en_orden, key=lambda same: same[0][0][:2]):
        best, *rest = [sub for _, sub in same]
        # Sin ruta por defecto es la que Windows conserva de un adaptador apagado.
        best.same_range = tuple(sub for sub in rest
                                if sub.gateway and sub.local_ip != best.local_ip)
        results.append(best)
    return results
