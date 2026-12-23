"""Presencia de equipos conocidos situados detras de otro router IPv4.

ARP solo funciona dentro del mismo segmento Ethernet. En instalaciones con un
segundo router (por ejemplo, un Cudy cuya WAN esta en 192.168.0.x y cuya LAN se
autoajusto a 10.1.1.x), los clientes internos no pueden responder al barrido ARP
de la PC principal. Sin embargo, si el router permite enrutar hacia esa LAN, una
ruta IPv4 temporal y una sonda TCP permiten comprobar equipos YA conocidos sin
inventar MAC ni confundir la MAC del router con la del cliente.

Las rutas creadas aqui no son persistentes y se retiran al cerrar la aplicacion.
No se crean dispositivos nuevos a partir de una IP: solo se refresca presencia
de filas que ya tienen una MAC real guardada.

Hay routers que contestan ellos mismos por lo que tienen detras: medido en uno
que acepta el 443 para CUALQUIER direccion, exista o no. Por eso cada ronda
pregunta tambien a direcciones que nadie usa (los senuelos): el puerto que
contesta por ellas no prueba nada y no cuenta para nadie.
"""
from __future__ import annotations

import atexit
import ipaddress
import json
import logging
import random
import socket
import subprocess
import sys
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from .discovery import DiscoveredDevice
from .interfaces import is_virtual_description, list_active_subnets

log = logging.getLogger("lanmanager.routed")
_SCAPY_PROBE_LOCK = threading.Lock()

PROBE_PORTS = (62078, 443, 80)
# Direcciones sin dueno conocido a las que se pregunta en cada ronda. Con dos
# que acepten basta: una sola podria ser un equipo que aun no se conoce.
DECOYS = 3
DECOYS_NEEDED = 2
# Un puerto mentiroso lo sigue siendo un rato aunque en una ronda se pierda la
# respuesta de los senuelos: si no, los equipos aparecerian y desaparecerian.
FALSE_PORT_TTL = 3600.0
# Si la ruta no se pudo poner (sin permisos, tarjeta desconectada), cada cuanto
# se vuelve a intentar sin que nadie lo pida.
ROUTE_RETRY = 300.0

# Red de seguridad, igual que la del control ARP. Este modulo instala rutas IPv4
# REALES en la tabla del sistema operativo: si el proceso muere sin pasar por el
# apagado ordenado (cierre forzado, corte de energia, error fatal), esas rutas se
# quedarian puestas y el usuario tendria trafico desviado hacia un gateway que ya
# no las atiende, sin saber por que ni de donde salio.
_LIVE_SERVICES: "weakref.WeakSet[RoutedPresenceService]" = weakref.WeakSet()


def remove_all_routes() -> int:
    """Retira las rutas temporales de todos los servicios vivos.

    Devuelve cuantos servicios se limpiaron. Es idempotente y NUNCA lanza: se
    ejecuta durante el apagado del interprete, donde una excepcion dejaria la
    tabla de rutas a medio limpiar.
    """
    limpiados = 0
    for servicio in list(_LIVE_SERVICES):
        try:
            if servicio.active_route_count():
                servicio.stop()
                limpiados += 1
        except Exception:  # pragma: no cover - camino de apagado
            try:
                log.exception("Fallo al retirar rutas temporales durante el apagado")
            except Exception:
                pass
    return limpiados


atexit.register(remove_all_routes)


def _tcp_flags_prove_host(flags: int) -> bool:
    """Solo SYN+ACK prueba un servicio detrás de un router/firewall.

    Un RST no basta: muchos routers generan rechazos con la IP destino como
    origen incluso para direcciones inexistentes de su LAN interna.
    """
    return int(flags) & 0x12 == 0x12


@dataclass(frozen=True)
class RoutedSubnet:
    cidr: str
    gateway: str

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.ip_network(self.cidr, strict=False)

    def as_dict(self) -> dict:
        return {
            "cidr": str(self.network),
            "gateway": self.gateway,
            "kind": "routed",
            "host_count": max(0, self.network.num_addresses - 2),
        }


@dataclass(frozen=True)
class RouteInterface:
    """Interfaz LAN fisica por la que se alcanza el siguiente salto."""

    index: int
    local_ip: str
    name: str
    description: str = ""
    prefix_length: int = 32
    is_virtual: bool = False

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "local_ip": self.local_ip,
            "name": self.name,
            "description": self.description,
            "prefix_length": self.prefix_length,
            "is_virtual": self.is_virtual,
        }


def list_route_interfaces() -> list[RouteInterface]:
    """Enumera adaptadores IPv4 activos, incluidos VPN, para eleccion manual."""
    if sys.platform != "win32":
        return []
    script = (
        "$items = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
        "ForEach-Object { $a = Get-NetAdapter -InterfaceIndex $_.InterfaceIndex "
        "-ErrorAction SilentlyContinue; if ($a -and $a.Status -eq 'Up') { "
        "[PSCustomObject]@{ index=$_.InterfaceIndex; name=$_.InterfaceAlias; "
        "description=$a.InterfaceDescription; local_ip=$_.IPAddress; "
        "prefix_length=$_.PrefixLength } } }; "
        "$items | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            timeout=8.0,
            **_hidden_subprocess_kwargs(),
        )
        if result.returncode != 0 or not result.stdout.strip():
            return []
        payload = json.loads(result.stdout)
        rows = payload if isinstance(payload, list) else [payload]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return []

    interfaces: dict[int, RouteInterface] = {}
    for row in rows:
        try:
            address = ipaddress.ip_address(str(row.get("local_ip", "")))
            if (
                not isinstance(address, ipaddress.IPv4Address)
                or address.is_loopback
                or address.is_link_local
                or address.is_multicast
                or address.is_unspecified
            ):
                continue
            index = int(row["index"])
            name = str(row.get("name") or f"Interfaz {index}")
            description = str(row.get("description") or "")
            interfaces[index] = RouteInterface(
                index=index,
                local_ip=str(address),
                name=name,
                description=description,
                prefix_length=max(0, min(32, int(row.get("prefix_length", 32)))),
                is_virtual=is_virtual_description(f"{name} {description}"),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(
        interfaces.values(),
        key=lambda item: (item.is_virtual, item.name.casefold(), item.index),
    )


def resolve_physical_interface(spec: RoutedSubnet) -> Optional[RouteInterface]:
    """Elige una interfaz fisica cuya subred contenga el gateway configurado.

    Es importante no dejar esta eleccion a ``route.exe``: una VPN puede publicar
    una ruta mas especifica o de menor metrica y hacer que Windows asocie el
    siguiente salto con el adaptador virtual, aunque Ethernet/Wi-Fi esten activos.
    ``list_active_subnets`` ya excluye VPN, Hyper-V, Radmin, Tailscale, etc.
    """
    gateway = ipaddress.ip_address(spec.gateway)
    candidates = []
    for subnet in list_active_subnets(include_virtual=False):
        try:
            if gateway not in ipaddress.ip_network(subnet.cidr, strict=False):
                continue
            from scapy.all import conf  # import diferido

            device = conf.ifaces.dev_from_networkname(str(subnet.iface))
            index = int(device.index)
            candidates.append(RouteInterface(
                index=index,
                local_ip=str(subnet.local_ip),
                name=str(getattr(device, "name", None) or subnet.iface),
                description=str(subnet.description or ""),
                prefix_length=ipaddress.ip_network(subnet.cidr, strict=False).prefixlen,
                is_virtual=False,
            ))
        except Exception:
            continue
    # list_active_subnets ya prefiere el enlace fisico con gateway y menor
    # metrica cuando hay Ethernet y Wi-Fi en la misma LAN. El orden estable
    # mantiene esa decision y el indice solo desempata casos excepcionales.
    return min(candidates, key=lambda item: item.index) if candidates else None


def parse_routed_subnets(value: str | None) -> list[RoutedSubnet]:
    """Analiza ``CIDR@gateway`` separados por coma, punto y coma o salto.

    Solo se aceptan redes IPv4 privadas de hasta 4096 direcciones y gateways
    privados. Es una defensa contra errores de configuracion que pudieran hacer
    que el escaner sondeara Internet o una red enorme por accidente.
    """
    raw = str(value or "").replace(";", ",").replace("\n", ",")
    result: list[RoutedSubnet] = []
    seen: set[tuple[str, str]] = set()
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        if "@" not in item:
            raise ValueError(
                f"Red enrutada invalida {item!r}; usa CIDR@gateway, "
                "por ejemplo 10.1.1.0/24@192.168.0.100."
            )
        cidr, gateway = (part.strip() for part in item.split("@", 1))
        try:
            network = ipaddress.ip_network(cidr, strict=False)
            next_hop = ipaddress.ip_address(gateway)
        except ValueError as exc:
            raise ValueError(f"Red enrutada invalida {item!r}: {exc}") from exc
        if not isinstance(network, ipaddress.IPv4Network) or not isinstance(
            next_hop, ipaddress.IPv4Address
        ):
            raise ValueError("Las redes enrutadas solo admiten IPv4.")
        if not network.is_private or not next_hop.is_private:
            raise ValueError("La red enrutada y su gateway deben ser direcciones privadas.")
        if network.num_addresses > 4096:
            raise ValueError("La red enrutada no puede superar 4096 direcciones.")
        key = (str(network), str(next_hop))
        if key in seen:
            continue
        seen.add(key)
        result.append(RoutedSubnet(*key))
    return result


def _hidden_subprocess_kwargs() -> dict:
    kwargs = {"capture_output": True, "text": True, "errors": "replace", "check": False}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs


def _route_line_matches(
    output: str,
    spec: RoutedSubnet,
    local_ip: str | None = None,
) -> bool:
    wanted = (str(spec.network.network_address), str(spec.network.netmask), spec.gateway)
    for line in str(output or "").splitlines():
        fields = line.split()
        if (
            len(fields) >= 4
            and tuple(fields[:3]) == wanted
            and (local_ip is None or fields[3] == local_ip)
        ):
            return True
    return False


def tcp_presence_probe(
    ip: str,
    *,
    ports: tuple[int, ...] = PROBE_PORTS,
    timeout: float = 0.35,
) -> dict:
    """Comprueba presencia TCP; solo una conexion aceptada prueba el host.

    En Windows se intenta primero mediante Npcap. Algunas VPN insertan filtros
    en la pila Winsock: el ``connect_ex`` termina en timeout aunque la respuesta
    real del equipo haya regresado por Ethernet. Scapy/Npcap observa esa
    respuesta en la interfaz correcta y evita el falso negativo.

    Un rechazo (RST, ``ECONNREFUSED``) NO cuenta como presencia en ninguno de
    los dos caminos: el router intermedio puede fabricarlo para direcciones que
    no existen en su LAN (ver ``_tcp_flags_prove_host``). Antes el camino
    Winsock si lo aceptaba, y un equipo que ya se habia ido de la red enrutada
    seguia "presente" mientras el router contestara por el.
    """
    started = time.perf_counter()
    if sys.platform == "win32":
        raw = _scapy_tcp_presence_probe(ip, ports=ports, timeout=timeout)
        if raw.get("reachable") or not raw.get("unavailable"):
            return raw

    last_error: Optional[int] = None
    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(max(0.1, float(timeout)))
            code = int(sock.connect_ex((str(ip), int(port))))
            last_error = code
            if code == 0:
                elapsed = max(0.1, (time.perf_counter() - started) * 1000)
                return {
                    "reachable": True,
                    "latency_ms": round(elapsed, 2),
                    "packet_loss_pct": 0.0,
                    "source": "tcp-routed",
                    "port": int(port),
                    "result": "open",
                }
        except OSError as exc:
            last_error = getattr(exc, "winerror", None) or exc.errno
        finally:
            sock.close()
    return {
        "reachable": False,
        "latency_ms": None,
        "packet_loss_pct": 100.0,
        "source": "tcp-routed",
        "error_code": last_error,
    }


def _scapy_tcp_presence_probe(
    ip: str,
    *,
    ports: tuple[int, ...],
    timeout: float,
) -> dict:
    """Sonda SYN enrutada de solo presencia; no abre una sesion de aplicacion."""
    with _SCAPY_PROBE_LOCK:
        return _scapy_tcp_presence_probe_unlocked(ip, ports=ports, timeout=timeout)


def _scapy_tcp_presence_probe_unlocked(
    ip: str,
    *,
    ports: tuple[int, ...],
    timeout: float,
) -> dict:
    started = time.perf_counter()
    try:
        from scapy.all import IP, TCP, RandShort, send, sr1
    except Exception as exc:
        return {
            "reachable": False,
            "source": "tcp-routed-raw",
            "unavailable": True,
            "error": f"Npcap/Scapy no disponible: {exc}",
        }

    last_error = None
    for port in ports:
        sport = int(RandShort())
        try:
            answer = sr1(
                IP(dst=str(ip)) / TCP(sport=sport, dport=int(port), flags="S"),
                timeout=max(0.1, float(timeout)),
                retry=0,
                verbose=False,
            )
        except Exception as exc:
            last_error = str(exc)
            continue
        if answer is None or IP not in answer or str(answer[IP].src) != str(ip):
            continue
        if TCP not in answer:
            last_error = answer.summary()
            continue
        flags = int(answer[TCP].flags)
        # Solo SYN+ACK prueba que el servicio esta realmente detras del router.
        # Un RST puede haber sido fabricado por el firewall del siguiente salto.
        if _tcp_flags_prove_host(flags):
            try:
                send(
                    IP(dst=str(ip)) / TCP(
                        sport=sport,
                        dport=int(port),
                        flags="R",
                        seq=int(answer[TCP].ack),
                    ),
                    verbose=False,
                )
            except Exception:
                pass
            elapsed = max(0.1, (time.perf_counter() - started) * 1000)
            return {
                "reachable": True,
                "latency_ms": round(elapsed, 2),
                "packet_loss_pct": 0.0,
                "source": "tcp-routed-raw",
                "port": int(port),
                "result": "open",
            }
        last_error = "Conexion rechazada; puede ser una respuesta del firewall intermedio."
    return {
        "reachable": False,
        "latency_ms": None,
        "packet_loss_pct": 100.0,
        "source": "tcp-routed-raw",
        "error": last_error,
    }


def _scapy_open_ports_many(
    ips: Iterable[str],
    *,
    ports: tuple[int, ...] = PROBE_PORTS,
    timeout: float = 0.45,
) -> Optional[dict[str, dict[int, float]]]:
    """{ip: {puerto que acepta: ms}} en una sola captura, para evitar carreras de
    Npcap. None si no se pudo sondear."""
    try:
        from scapy.all import IP, TCP, RandShort, send, sr
    except Exception:
        return None
    targets = list(dict.fromkeys(str(ip) for ip in ips))
    if not targets:
        return {}
    packets = [
        IP(dst=ip) / TCP(sport=int(RandShort()), dport=int(port), flags="S")
        for ip in targets for port in ports
    ]
    started = time.perf_counter()
    try:
        with _SCAPY_PROBE_LOCK:
            answered, _ = sr(
                packets,
                timeout=max(0.1, float(timeout)),
                retry=0,
                verbose=False,
            )
            found: dict[str, dict[int, float]] = {}
            resets = []
            for sent, answer in answered:
                target = str(sent[IP].dst)
                if IP not in answer or TCP not in answer or str(answer[IP].src) != target:
                    continue
                if not _tcp_flags_prove_host(int(answer[TCP].flags)):
                    continue
                port = int(sent[TCP].dport)
                try:
                    latency = max(
                        0.1,
                        (float(answer.time) - float(sent.sent_time)) * 1000,
                    )
                except (AttributeError, TypeError, ValueError):
                    latency = max(0.1, (time.perf_counter() - started) * 1000)
                found.setdefault(target, {})[port] = round(latency, 2)
                resets.append(
                    IP(dst=target) / TCP(
                        sport=int(sent[TCP].sport),
                        dport=port,
                        flags="R",
                        seq=int(answer[TCP].ack),
                    )
                )
            if resets:
                try:
                    send(resets, verbose=False)
                except Exception:
                    pass
            return found
    except Exception:
        log.debug("Sonda TCP en lote no disponible", exc_info=True)
        return None


def pick_decoys(spec: RoutedSubnet, known: Iterable[str], *, count: int = DECOYS,
                rng: Optional[random.Random] = None) -> list[str]:
    """Direcciones de esa red que nadie conocido usa: ni equipos vistos alguna
    vez, ni las que suele quedarse el router (la primera y la ultima)."""
    network = spec.network
    used = {str(ip) for ip in known} | {
        spec.gateway, str(network.network_address), str(network.broadcast_address),
        str(network.network_address + 1), str(network.broadcast_address - 1),
    }
    free = [ip for ip in map(str, network) if ip not in used]
    return (rng or random).sample(free, min(count, len(free)))


Runner = Callable[..., subprocess.CompletedProcess]
Probe = Callable[[str], dict]
InterfaceResolver = Callable[[RoutedSubnet], Optional[RouteInterface]]
InterfaceProvider = Callable[[], list[RouteInterface]]


class RoutedPresenceService:
    """Gestiona rutas temporales y refresca equipos conocidos alcanzables."""

    def __init__(
        self,
        specs: Iterable[RoutedSubnet] = (),
        *,
        runner: Runner = subprocess.run,
        probe: Probe = tcp_presence_probe,
        interface_resolver: InterfaceResolver = resolve_physical_interface,
        interfaces_provider: InterfaceProvider = list_route_interfaces,
        interface_preference: str = "auto",
        platform: Optional[str] = None,
        interfaces_ttl: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
    ):
        self.specs = list(specs)
        self.runner = runner
        self.probe = probe
        self.interface_resolver = interface_resolver
        self.interfaces_provider = interfaces_provider
        self.interface_preference = self._normalise_preference(interface_preference)
        self.platform = platform or sys.platform
        self._owned: set[tuple[str, str]] = set()
        self._installed: set[tuple[str, str]] = set()
        self._bindings: dict[tuple[str, str], RouteInterface] = {}
        self._errors: dict[tuple[str, str], str] = {}
        # Puertos que contestan por direcciones que nadie usa: {red: {puerto: hasta}}.
        self._false_ports: dict[tuple[str, str], dict[int, float]] = {}
        # Redes en las que algun equipo ha contestado de verdad: solo en ellas
        # el silencio de otro quiere decir algo.
        self._answered: set[tuple[str, str]] = set()
        self._rng = rng or random.Random()
        self._interface_missing = False
        self._network_mark: Optional[frozenset] = None
        self._retry_at = 0.0
        # start/stop/cambio de interfaz pueden llegar a la vez desde la API, el
        # arranque y la retirada de emergencia. Sin exclusion, dos cambios de
        # interfaz seguidos podian intercalar PRINT/ADD/DELETE y dejar
        # `_bindings` apuntando a otra interfaz que la de la ruta real: el
        # DELETE posterior fallaba y la ruta sobrevivia al proceso.
        self._routes_lock = threading.RLock()
        # Enumerar adaptadores lanza PowerShell (Get-NetIPAddress + Get-NetAdapter)
        # y tarda 2,3-2,9 s medido en la PC real; GET /api/network/routed-interface
        # lo hacia en CADA peticion. Se recuerda `interfaces_ttl` segundos y se
        # invalida cuando el usuario cambia la preferencia (puede acabar de
        # activar el adaptador que elige). Instalar o retirar las rutas propias no
        # cambia la lista de adaptadores ni la recomendacion (solo cuentan los
        # segmentos directos), y "selected" se calcula siempre en vivo.
        self._interfaces_ttl = max(0.0, float(interfaces_ttl))
        self._clock = clock
        self._cache_lock = threading.Lock()
        self._interfaces_cache: Optional[tuple[float, list[RouteInterface]]] = None
        self._recommended_cache: Optional[tuple[float, Optional[RouteInterface]]] = None
        # Alta para la retirada de emergencia al salir (ver remove_all_routes).
        _LIVE_SERVICES.add(self)

    def invalidate_interfaces(self) -> None:
        """Olvida la enumeracion de adaptadores guardada."""
        with self._cache_lock:
            self._interfaces_cache = None
            self._recommended_cache = None

    def _interfaces(self) -> list[RouteInterface]:
        with self._cache_lock:
            cached = self._interfaces_cache
            if cached is not None and cached[0] > self._clock():
                return list(cached[1])
        items = list(self.interfaces_provider())
        if items:
            # Una lista vacia suele ser un fallo pasajero de PowerShell: no se
            # guarda, para no esconder los adaptadores durante todo el plazo.
            with self._cache_lock:
                self._interfaces_cache = (self._clock() + self._interfaces_ttl, items)
        return list(items)

    def _recommended(self) -> Optional[RouteInterface]:
        if not self.specs:
            return None
        with self._cache_lock:
            cached = self._recommended_cache
            if cached is not None and cached[0] > self._clock():
                return cached[1]
        recommended = self.interface_resolver(self.specs[0])
        with self._cache_lock:
            self._recommended_cache = (self._clock() + self._interfaces_ttl, recommended)
        return recommended

    @staticmethod
    def _normalise_preference(value: str | int | None) -> str:
        text = str(value if value is not None else "auto").strip()
        return "auto" if not text or text.casefold() == "auto" else text

    def _select_interface(self, spec: RoutedSubnet) -> Optional[RouteInterface]:
        if self.interface_preference == "auto":
            if self.specs and spec == self.specs[0]:
                return self._recommended()
            return self.interface_resolver(spec)
        chosen = self._preferred()
        self._interface_missing = chosen is None
        if chosen is not None:
            return chosen
        # El numero que Windows da a una tarjeta cambia (actualizar el
        # controlador, enchufarla en otro sitio) y la VPN elegida puede estar
        # apagada. Antes la red se quedaba sin mirar y solo lo decia Ajustes.
        log.warning("La interfaz elegida (%s) no esta disponible: se usa la automatica",
                    self.interface_preference)
        return self.interface_resolver(spec)

    def _preferred(self) -> Optional[RouteInterface]:
        # El nombre manda sobre el numero: es lo que no cambia.
        return self._match(self.interface_preference, (
            lambda i: i.name.casefold(), lambda i: str(i.index), lambda i: i.local_ip))

    def _match(self, wanted: str, keys: Iterable[Callable]) -> Optional[RouteInterface]:
        wanted = wanted.casefold()
        items = self._interfaces()
        return next((item for key in keys for item in items if key(item) == wanted), None)

    def interface_options(self) -> list[dict]:
        recommended = self._recommended()
        selected_binding = next(iter(self._bindings.values()), None)
        return [
            {
                **item.as_dict(),
                "recommended": bool(recommended and item.index == recommended.index),
                "selected": bool(selected_binding and item.index == selected_binding.index),
            }
            for item in self._interfaces()
        ]

    def set_interface_preference(self, value: str | int | None) -> dict:
        preference = self._normalise_preference(value)
        # El usuario puede acabar de activar el adaptador que elige: se valida
        # contra una enumeracion fresca, que luego aprovecha start().
        if preference != "auto":
            preference = self.lasting_preference(preference)
        else:
            self.invalidate_interfaces()
        with self._routes_lock:
            self.stop()
            self.interface_preference = preference
            self._errors.clear()
            self._interface_missing = False
            self.start()
        return self.status

    def lasting_preference(self, value: str | int | None) -> str:
        """Lo elegido, dicho de forma que siga valiendo manana: el nombre de la
        tarjeta, que no cambia; el numero lo reparte Windows. No cambia nada;
        ValueError si esa tarjeta no esta."""
        wanted = self._normalise_preference(value)
        if wanted == "auto":
            return wanted
        self.invalidate_interfaces()
        chosen = self._match(wanted, (lambda i: str(i.index), lambda i: i.name.casefold()))
        if chosen is None:
            raise ValueError(f"La tarjeta de red «{wanted}» no está conectada.")
        # Un nombre que config.ini leeria a medias o que son solo cifras no sirve.
        name = chosen.name.strip()
        usable = name and not name.isdigit() and not set(name) & set(";#%\n\r")
        return name if usable else str(chosen.index)

    def follow_network(self, subnets: Iterable) -> bool:
        """Rehace las rutas si la PC cambio de red, y reintenta la que no se pudo
        poner. Devuelve si hizo algo. La llama el escaner en cada ciclo.

        Antes la ruta se ponia solo al arrancar: al pasar del cable al Wi-Fi, o si
        la red tardaba en estar lista, la red de detras quedaba sin mirar hasta
        reiniciar la aplicacion.
        """
        if not self.specs or self.platform != "win32":
            return False
        mark = frozenset((str(getattr(s, "local_ip", "")), str(getattr(s, "cidr", ""))) for s in subnets or ())
        if not mark:
            return False                # sin red no hay por donde: se espera
        changed = self._network_mark is not None and mark != self._network_mark
        self._network_mark = mark
        pending = any(self._key(spec) not in self._installed for spec in self.specs)
        if not changed and not (pending and self._clock() >= self._retry_at):
            return False
        self._retry_at = self._clock() + ROUTE_RETRY
        self.invalidate_interfaces()
        with self._routes_lock:
            if changed:
                self.stop()
                # En otra red puede haber otro router con la misma direccion.
                self._false_ports.clear()
                self._answered.clear()
            self._errors.clear()
            self.start()
        return True

    @staticmethod
    def _key(spec: RoutedSubnet) -> tuple[str, str]:
        return (str(spec.network), spec.gateway)

    def _run(self, command: list[str], timeout: float = 8.0):
        return self.runner(command, timeout=timeout, **_hidden_subprocess_kwargs())

    def start(self) -> None:
        with self._routes_lock:
            self._start_locked()

    def _start_locked(self) -> None:
        if not self.specs:
            return
        if self.platform != "win32":
            for spec in self.specs:
                self._errors[self._key(spec)] = "Las rutas automaticas requieren Windows."
            return
        for spec in self.specs:
            key = self._key(spec)
            try:
                binding = self._select_interface(spec)
                if binding is None:
                    raise RuntimeError(
                        f"No esta disponible la interfaz {self.interface_preference!r} "
                        f"para alcanzar {spec.gateway}."
                    )
                check = self._run(["route", "PRINT", str(spec.network.network_address)])
                if _route_line_matches(check.stdout, spec, binding.local_ip):
                    self._installed.add(key)
                    self._bindings[key] = binding
                    log.info(
                        "Ruta enrutada ya disponible: %s via %s por %s (IF %d, %s)",
                        *key, binding.name, binding.index, binding.local_ip,
                    )
                    continue
                command = [
                    "route", "ADD", str(spec.network.network_address),
                    "MASK", str(spec.network.netmask), spec.gateway, "METRIC", "5",
                    "IF", str(binding.index),
                ]
                added = self._run(command)
                if added.returncode != 0:
                    detail = (added.stderr or added.stdout or "route ADD fallo").strip()
                    raise RuntimeError(detail)
                self._installed.add(key)
                self._owned.add(key)
                self._bindings[key] = binding
                log.info(
                    "Ruta temporal creada: %s via %s por %s (IF %d, %s)",
                    *key, binding.name, binding.index, binding.local_ip,
                )
            except Exception as exc:
                self._errors[key] = str(exc)
                log.warning("No se pudo preparar la red enrutada %s via %s: %s", *key, exc)

    def active_route_count(self) -> int:
        """Rutas instaladas POR ESTA aplicacion que siguen puestas."""
        return len(self._owned)

    def stop(self) -> None:
        with self._routes_lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self.platform != "win32":
            return
        survivors: set[tuple[str, str]] = set()
        for spec in self.specs:
            key = self._key(spec)
            if key not in self._owned:
                continue
            binding = self._bindings.get(key)
            try:
                command = [
                    "route", "DELETE", str(spec.network.network_address),
                    "MASK", str(spec.network.netmask), spec.gateway,
                ]
                if binding is not None:
                    command.extend(["IF", str(binding.index)])
                deleted = self._run(command)
                if deleted.returncode == 0:
                    log.info("Ruta temporal retirada: %s via %s", *key)
                    continue
                log.warning(
                    "No se pudo retirar la ruta temporal %s via %s: %s",
                    *key, (deleted.stderr or deleted.stdout or "error").strip(),
                )
            except Exception:
                log.exception("Fallo al retirar la ruta temporal %s via %s", *key)
            if self._still_installed(spec, binding):
                survivors.add(key)
        # Antes se olvidaban TODAS, tambien las que no se pudieron borrar: la
        # retirada de emergencia (atexit) ya no las veia y la ruta sobrevivia
        # al proceso. Las que siguen puestas se conservan como propias para que
        # el siguiente stop() o la retirada al salir lo vuelvan a intentar.
        self._owned = survivors
        self._installed.clear()
        self._bindings = {key: self._bindings[key] for key in survivors
                          if key in self._bindings}
        if survivors:
            log.warning("Quedan %d ruta(s) temporal(es) por retirar; se reintentara",
                        len(survivors))

    def _still_installed(self, spec: RoutedSubnet,
                         binding: Optional[RouteInterface]) -> bool:
        """Comprueba si una ruta cuyo borrado fallo sigue en la tabla."""
        try:
            check = self._run(["route", "PRINT", str(spec.network.network_address)])
            return _route_line_matches(
                check.stdout, spec, binding.local_ip if binding else None,
            )
        except Exception:
            # Sin poder comprobarlo, lo prudente es seguir considerandola propia.
            return True

    def matching_spec(self, ip: str | None) -> Optional[RoutedSubnet]:
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return None
        for spec in self.specs:
            if self._key(spec) in self._installed and address in spec.network:
                return spec
        return None

    def false_ports(self, spec: RoutedSubnet) -> set[int]:
        """Los puertos en los que ese router contesta por cualquiera."""
        now = self._clock()
        return {port for port, until in self._false_ports.get(self._key(spec), {}).items() if until > now}

    def _judge_decoys(self, spec: RoutedSubnet, accepted: Iterable[Iterable[int]]) -> set[int]:
        """Apunta que puertos aceptaron por direcciones que nadie usa y da los
        que no valen en esta red."""
        votes: dict[int, int] = {}
        total = 0
        for ports in accepted:
            total += 1
            for port in ports:
                votes[port] = votes.get(port, 0) + 1
        needed = min(DECOYS_NEEDED, total)
        known = self._false_ports.setdefault(self._key(spec), {})
        for port, count in votes.items():
            if count >= needed:
                if port not in known:
                    log.warning("El router %s contesta en el puerto %d por direcciones que nadie usa: "
                                "ese puerto no dice quien esta en %s", spec.gateway, port, spec.cidr)
                known[port] = self._clock() + FALSE_PORT_TTL
        return self.false_ports(spec)

    def _probe_ports(self, ip: str, ports: tuple[int, ...]) -> dict:
        """La sonda de siempre, sin los puertos que no prueban nada."""
        if not ports:
            return {"reachable": False, "source": "tcp-routed"}
        if self.probe is tcp_presence_probe:
            return self.probe(str(ip), ports=ports)
        result = self.probe(str(ip))
        port = result.get("port")
        return {**result, "reachable": False} if port is not None and port not in ports else result

    def probe_ip(self, ip: str) -> dict:
        spec = self.matching_spec(ip)
        if spec is None:
            return {"reachable": False, "source": "tcp-routed", "not_routed": True}
        false = self.false_ports(spec)
        return self._probe_ports(ip, tuple(p for p in PROBE_PORTS if p not in false))

    def _check_batch(self, candidates: list[dict], decoys: dict) -> Optional[list[tuple[dict, dict]]]:
        """Todos a la vez por Npcap; None si no se puede y hay que ir uno a uno."""
        if self.platform != "win32" or self.probe is not tcp_presence_probe:
            return None
        ips = [str(row["ip"]) for row in candidates]
        opened = _scapy_open_ports_many([*ips, *(ip for group in decoys.values() for ip in group)])
        if opened is None:
            return None
        false = {self._key(spec): self._judge_decoys(
                    spec, [opened.get(ip, {}) for ip in decoys.get(self._key(spec), ())])
                 for spec in self.specs if self._key(spec) in decoys}
        checked = []
        for row in candidates:
            spec = self.matching_spec(row["ip"])
            real = [port for port in PROBE_PORTS if port in opened.get(str(row["ip"]), {})
                    and port not in false.get(self._key(spec), ())] if spec else []
            checked.append((row, {
                "reachable": bool(real), "port": real[0] if real else None,
                "latency_ms": opened[str(row["ip"])][real[0]] if real else None,
                "source": "tcp-routed-raw-batch",
            }))
        return checked

    def _check_one_by_one(self, candidates: list[dict], decoys: dict) -> list[tuple[dict, dict]]:
        jobs = [(spec, ip) for spec in self.specs for ip in decoys.get(self._key(spec), ())]

        def ask_decoy(job):
            _, ip = job
            if self.probe is tcp_presence_probe:
                return [port for port in PROBE_PORTS if self.probe(ip, ports=(port,)).get("reachable")]
            result = self.probe(ip)
            # Una sonda que no dice por que puerto entro vale por todos.
            port = result.get("port")
            return [] if not result.get("reachable") else list(PROBE_PORTS) if port is None else [port]

        with ThreadPoolExecutor(max_workers=min(24, len(candidates) + len(jobs))) as pool:
            answers = list(pool.map(ask_decoy, jobs))
            false = {self._key(spec): self._judge_decoys(
                        spec, [ports for (sp, _), ports in zip(jobs, answers) if sp == spec])
                     for spec in self.specs if self._key(spec) in decoys}

            def check(row: dict):
                spec = self.matching_spec(row["ip"])
                bad = false.get(self._key(spec), set()) if spec else set()
                return row, self._probe_ports(str(row["ip"]), tuple(p for p in PROBE_PORTS if p not in bad))

            return list(pool.map(check, candidates))

    def probe_known(self, rows: Iterable[dict]) -> list[DiscoveredDevice]:
        rows = list(rows)
        # Varias filas pueden compartir la ultima IP conocida (en la base real,
        # 8 IPs con 17 filas: moviles que rotaron la MAC y DHCP que reasigno la
        # direccion). La sonda solo prueba que ALGO contesta en esa IP: se
        # atribuye a la fila vista mas recientemente, la unica cuya relacion
        # IP-MAC sigue vigente. Antes se refrescaban todas y las MAC viejas
        # "reconectaban" como fantasmas mientras la IP siguiera viva.
        latest_by_ip: dict[str, dict] = {}
        for row in rows:
            ip = row.get("ip")
            if self.matching_spec(ip) is None:
                continue
            current = latest_by_ip.get(str(ip))
            if current is None or str(row.get("last_seen") or "") > str(
                current.get("last_seen") or ""
            ):
                latest_by_ip[str(ip)] = row
        candidates = list(latest_by_ip.values())
        if not candidates:
            return []

        known_ips = {str(row.get("ip")) for row in rows if row.get("ip")}
        specs = {spec for row in candidates if (spec := self.matching_spec(row["ip"]))}
        decoys = {self._key(spec): pick_decoys(spec, known_ips, rng=self._rng) for spec in specs}
        found: list[DiscoveredDevice] = []
        checked = self._check_batch(candidates, decoys)
        if checked is None:
            checked = self._check_one_by_one(candidates, decoys)

        for row, result in checked:
            if not result.get("reachable"):
                continue
            spec = self.matching_spec(row.get("ip"))
            if spec is not None:
                self._answered.add(self._key(spec))
            found.append(DiscoveredDevice(
                mac=str(row["mac"]),
                ip=str(row["ip"]),
                iface=f"routed:{spec.gateway if spec else 'unknown'}",
                vendor=row.get("vendor"),
                hostname=row.get("hostname"),
                device_type=row.get("device_type"),
                is_random_mac=bool(row.get("is_random_mac")),
            ))
        if found:
            log.info(
                "Presencia en redes enrutadas: %d de %d equipo(s) conocido(s)",
                len(found), len(candidates),
            )
        return found

    @property
    def status(self) -> dict:
        routes = []
        for spec in self.specs:
            key = self._key(spec)
            binding = self._bindings.get(key)
            routes.append({
                **spec.as_dict(),
                "installed": key in self._installed,
                "managed": key in self._owned,
                "error": self._errors.get(key),
                # Puertos en los que el router contesta por cualquiera, y si
                # algun equipo de detras ha contestado de verdad: sin eso, que
                # uno calle no dice nada de el.
                "false_ports": sorted(self.false_ports(spec)),
                "answers": key in self._answered,
                "interface_index": binding.index if binding else None,
                "interface_ip": binding.local_ip if binding else None,
                "interface_name": binding.name if binding else None,
            })
        return {
            "enabled": bool(self.specs),
            "interface_preference": self.interface_preference,
            "interface_missing": self._interface_missing and self.interface_preference != "auto",
            "routes": routes,
            "installed_count": sum(bool(item["installed"]) for item in routes),
        }

    def active_specs(self) -> list[RoutedSubnet]:
        return [spec for spec in self.specs if self._key(spec) in self._installed]
