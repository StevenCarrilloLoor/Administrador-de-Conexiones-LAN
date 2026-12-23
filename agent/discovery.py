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
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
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


def resolve_hostname(ip: str) -> Optional[str]:
    """DNS inverso. Devuelve None si no resuelve.

    NOTA sobre el tiempo de espera: aqui NO se toca `socket.setdefaulttimeout()`.
    Esa funcion cambia un ajuste GLOBAL de todo el proceso, y esta resolucion se
    ejecuta desde decenas de hilos a la vez, asi que unos pisaban el valor de
    otros y el `finally` podia dejar restaurado un valor ajeno. Peor aun: el
    ajuste se filtraba a los sockets que crean en paralelo el descubrimiento
    mDNS/SSDP, el sondeo SNMP y las huellas HTTP, cambiandoles su espera sin que
    ninguno lo pidiera.

    Ademas era inutil: `gethostbyaddr()` delega en el resolvedor del sistema
    operativo, que no consulta ese valor. El limite real de tiempo se aplica
    donde si se puede: como plazo del conjunto, en `discover()`. [correccion]
    """
    try:
        name, _, _ = socket.gethostbyaddr(ip)
    except (OSError, UnicodeError):
        return None
    if name.lower().rstrip(".") in {
        "localhost", "host.docker.internal", "gateway.docker.internal",
    }:
        return None
    return name


def _resolve_timed(ip: str) -> tuple[Optional[str], float]:
    """resolve_hostname y el instante (monotono) en que termino la consulta."""
    name = resolve_hostname(ip)
    return name, time.monotonic()


class _HostnameCache:
    """DNS inverso con memoria entre ciclos.

    Antes cada escaneo (cada 30 s) volvia a preguntar el nombre de TODOS los
    equipos, y los que no contestaban dentro del plazo se abandonaban y se
    volvian a preguntar en el ciclo siguiente, otra vez sin esperar lo bastante:
    un equipo cuyo PTR tarda mas que el plazo NUNCA obtenia nombre, y el ciclo
    pagaba el plazo completo una y otra vez. En el registro real, 568 de 1481
    escaneos (38 %) agotaron el plazo de 4 s con hasta 23 equipos sin responder.

    Ahora:
    * los resultados se guardan por (IP, MAC): 30 min si hay nombre y 10 min si
      no lo hay. Si la IP pasa a otra MAC se vuelve a preguntar;
    * una consulta que no llego a tiempo NO se repite: sigue en vuelo en un
      grupo de hilos compartido y, cuando contesta, su resultado queda guardado
      para el ciclo siguiente;
    * el tamano esta acotado.
    """

    POSITIVE_TTL = 30 * 60.0
    NEGATIVE_TTL = 10 * 60.0
    MAX_ENTRIES = 4096

    def __init__(self):
        self._lock = threading.RLock()
        self._entries: dict[str, tuple[str, Optional[str], float]] = {}
        self._inflight: dict[str, tuple[str, Future]] = {}
        self._pool: Optional[ThreadPoolExecutor] = None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._inflight.clear()

    def _store(self, ip: str, mac: str, future: Future) -> None:
        """Guarda el resultado de una consulta (callback del Future).

        La caducidad se cuenta desde que TERMINO la consulta, medido en su
        propio hilo: wait() puede volver antes de que corra este callback, y
        contar desde aqui alargaba la vida de la entrada lo que tardara en
        correr (con el reloj de las pruebas, una media hora entera). Y solo se
        guarda si la consulta sigue esperada: tras clear(), o si la IP ya se
        pregunto para otra MAC, su resultado ya no es de nadie.
        """
        try:
            name, done_at = future.result()
        except Exception:
            name, done_at = None, time.monotonic()
        ttl = self.POSITIVE_TTL if name else self.NEGATIVE_TTL
        with self._lock:
            if self._inflight.get(ip, (None, None))[1] is not future:
                return
            del self._inflight[ip]
            self._entries[ip] = (mac, name, done_at + ttl)
            if len(self._entries) > self.MAX_ENTRIES:
                now = time.monotonic()
                vivos = {k: v for k, v in self._entries.items() if v[2] > now}
                if len(vivos) > self.MAX_ENTRIES:
                    # Se quedan los que caducan mas tarde (los mas recientes).
                    vivos = dict(sorted(vivos.items(), key=lambda kv: kv[1][2])[
                        -self.MAX_ENTRIES:])
                self._entries = vivos

    def resolve(self, devices: list["DiscoveredDevice"], deadline: float) -> int:
        """Rellena ``hostname``; devuelve cuantos quedaron sin respuesta a tiempo."""
        now = time.monotonic()
        waiting: dict[Future, list[DiscoveredDevice]] = {}
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=32,
                                                thread_name_prefix="lanmanager-dns")
            for dev in devices:
                cached = self._entries.get(dev.ip)
                if cached and cached[0] == dev.mac and cached[2] > now:
                    dev.hostname = cached[1]
                    continue
                inflight = self._inflight.get(dev.ip)
                if inflight is None or inflight[0] != dev.mac:
                    future = self._pool.submit(_resolve_timed, dev.ip)
                    inflight = (dev.mac, future)
                    self._inflight[dev.ip] = inflight
                    # Si ya termino, el callback corre AQUI mismo: por eso el
                    # cerrojo es reentrante.
                    future.add_done_callback(
                        lambda done, ip=dev.ip, mac=dev.mac: self._store(ip, mac, done))
                waiting.setdefault(inflight[1], []).append(dev)
        if not waiting:
            return 0
        done, pending = wait(list(waiting), timeout=max(0.0, float(deadline)))
        for future in done:
            try:
                name = future.result()[0]
            except Exception:
                name = None
            for dev in waiting[future]:
                dev.hostname = name
        return sum(len(waiting[future]) for future in pending)


_HOSTNAMES = _HostnameCache()


def clear_hostname_cache() -> None:
    """Olvida los nombres guardados (para pruebas o tras cambiar de red)."""
    _HOSTNAMES.clear()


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


# Estados de la tabla de vecinos que Windows recuerda sin haberlos confirmado
# ahora: pueden estar o no, y se confirman con SendARP (ver discover).
_ESTADOS_DUDOSOS = ("stale", "delay", "probe")


# Estados de un vecino (NL_NEIGHBOR_STATE), por su numero, con el nombre que les da
# netsh en ingles.
_ESTADOS_DE_VECINO = ("unreachable", "incomplete", "probe", "delay", "stale", "reachable",
                      "permanent")
# MIB_IPNET_ROW2, lo que se usa: familia e IPv4 (en 0 y 4), indice del adaptador (28),
# MAC (40), su largo (72) y estado (76). La tabla lleva delante la cuenta, en 8 bytes.
_FILA_DE_VECINO = struct.Struct("<H2x4s20xI8x6s26xIi8x")
_FILAS_DE_VECINOS_MAX = 1_000_000
_NETSH_VECINO = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+"
    r"([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+"
    r"(\S+)\s*$"
)


def _filas_de_vecinos(bufer: bytes, indice: int) -> list[dict]:
    """[{ip, mac, state}] de un adaptador, desde una MIB_IPNET_TABLE2 en bytes."""
    if len(bufer) < 8:
        raise ValueError("tabla de vecinos sin cabecera")
    fin = 8 + struct.unpack_from("<I", bufer)[0] * _FILA_DE_VECINO.size
    if len(bufer) < fin:
        raise ValueError("tabla de vecinos cortada")
    filas = []
    for familia, ip, adaptador, mac, largo, estado in _FILA_DE_VECINO.iter_unpack(bufer[8:fin]):
        if (familia == socket.AF_INET and adaptador == indice and largo == 6
                and 0 <= estado < len(_ESTADOS_DE_VECINO)):
            filas.append({"ip": socket.inet_ntoa(ip), "mac": normalize_mac(mac.hex()),
                          "state": _ESTADOS_DE_VECINO[estado]})
    return filas


def _tabla_nativa(indice: int) -> Optional[list[dict]]:
    """Los vecinos IPv4 de un adaptador segun GetIpNetTable2 (None si Windows no los da).

    Solo lee la tabla de esta PC: no envia nada a la red.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    tabla = ctypes.c_void_p()
    try:
        iphlpapi = ctypes.windll.iphlpapi
        codigo = iphlpapi.GetIpNetTable2(ctypes.c_ushort(socket.AF_INET), ctypes.byref(tabla))
        if codigo == 1168:                       # ERROR_NOT_FOUND: no hay ningun vecino
            return []
        if codigo != 0:
            raise OSError(codigo, f"GetIpNetTable2 devolvio el codigo {codigo}")
        try:
            cuantas = struct.unpack("<I", ctypes.string_at(tabla, 4))[0]
            if cuantas > _FILAS_DE_VECINOS_MAX:
                raise ValueError(f"la tabla dice tener {cuantas} filas")
            bufer = ctypes.string_at(tabla, 8 + cuantas * _FILA_DE_VECINO.size)
        finally:
            iphlpapi.FreeMibTable(tabla)
        return _filas_de_vecinos(bufer, indice)
    except Exception as exc:
        log.debug("No se pudo leer la tabla de vecinos nativa: %s", exc)
        return None


def _filas_de_netsh(output: str) -> list[dict]:
    """[{ip, mac, state}] del texto de ``netsh ... show neighbors``."""
    filas = []
    for line in output.splitlines():
        match = _NETSH_VECINO.match(line)
        if match:
            filas.append({"ip": match.group(1), "mac": normalize_mac(match.group(2)),
                          "state": match.group(3).lower()})
    return filas


def _tabla_de_netsh(indice: int) -> Optional[list[dict]]:
    try:
        result = subprocess.run(
            ["netsh", "interface", "ipv4", "show", "neighbors", f"interface={int(indice)}"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("netsh no devolvio la tabla de vecinos: %s", exc)
        return None
    return _filas_de_netsh(result.stdout or "") if result.returncode == 0 else None


def leer_vecinos(indice: int) -> Optional[list[dict]]:
    """Vecinos IPv4 de un adaptador, [{ip, mac, state}]; None si no se pudieron leer.

    Es el unico lector: la tabla nativa, y netsh solo de respaldo. netsh da los estados
    con palabras y aqui solo se entienden en ingles: en un Windows en otro idioma puede
    no salir ninguno confirmado (y entonces discover() pregunta a toda la red).
    """
    filas = _tabla_nativa(indice)
    return filas if filas is not None else _tabla_de_netsh(indice)


def _parse_windows_neighbors(output: str, cidr: str,
                             estados: tuple = ("reachable",)) -> list[dict]:
    """Los vecinos utilizables (ver _vecinos_de) del texto de ``netsh``."""
    return _vecinos_de(_filas_de_netsh(output), cidr, estados)


def _vecinos_de(filas: list[dict], cidr: str, estados: tuple = ("reachable",)) -> list[dict]:
    """Los vecinos de `filas` (ver leer_vecinos) utilizables en la red `cidr`.

    A diferencia de ``arp -a``, aqui consta el estado NUD de cada entrada.
    Solo cuenta ``Reachable``: Windows lo acaba de confirmar. ``Stale`` es una MAC
    de antes SIN confirmar ahora, y ``Delay``/``Probe`` son comprobaciones a
    medias (un ``Stale`` al que se le envia algo pasa a ``Delay`` 5 s antes de
    volver a preguntar). Aceptarlos contaba como "en linea" a cualquiera que
    estuviera en la cache: el 2026-10-15, con Npcap ciego, el panel mostro como
    conectadas solo las dos impresoras a las que la PC habia impreso. Tampoco
    ``Permanent``: una entrada fijada a mano no prueba que el equipo este.
    """
    network = ipaddress.ip_network(cidr, strict=False)
    found: dict[str, dict] = {}
    for fila in filas:
        if fila["state"] not in estados:
            continue
        try:
            address = ipaddress.ip_address(fila["ip"])
        except ValueError:
            continue
        mac = fila["mac"]
        if (
            address not in network
            or address in (network.network_address, network.broadcast_address)
            or not mac
            or mac in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}
            or int(mac.split(":", 1)[0], 16) & 1
        ):
            continue
        found[str(address)] = {"ip": str(address), "mac": mac}
    return list(found.values())


def _windows_interface_index(iface: Optional[str]) -> Optional[int]:
    """Convierte el identificador Npcap/Scapy al índice de interfaz de Windows."""
    if not iface:
        return None
    try:
        from scapy.all import conf
        device = conf.ifaces.dev_from_networkname(str(iface))
        value = getattr(device, "index", None)
        return int(value) if value is not None else None
    except Exception:
        return None


def _best_interface_index(ip: Optional[str]) -> Optional[int]:
    """Indice de la interfaz por la que Windows enviaria a `ip` (GetBestInterface)."""
    if sys.platform != "win32" or not ip:
        return None
    try:
        import ctypes
        destino = struct.unpack("<I", socket.inet_aton(str(ip)))[0]
        indice = ctypes.c_ulong(0)
        if ctypes.windll.iphlpapi.GetBestInterface(destino, ctypes.byref(indice)) != 0:
            return None
        return int(indice.value) or None
    except Exception:
        return None


def windows_neighbor_scan_subnet(
    cidr: str,
    local_ip: str,
    *,
    iface: Optional[str] = None,
    settle_seconds: float = 0.8,
    gateway: Optional[str] = None,
    dudosos: Optional[list] = None,
) -> list[dict]:
    """Descubrimiento auxiliar mediante la pila de red de Windows.

    Algunas combinaciones de Wi-Fi y Npcap transmiten el ARP de Scapy pero no
    entregan sus respuestas al capturador. Se envia un datagrama minimo a cada
    host para que Windows resuelva ARP y luego se lee la tabla de vecinos.

    Devuelve SOLO los vecinos confirmados ahora (Reachable). Si se pasa la lista
    `dudosos`, se le anaden los que Windows recuerda sin haberlos confirmado
    (Stale, Delay, Probe; o todo `arp -a` si no hay otra tabla, porque `arp -a`
    no dice el estado): pueden estar o no, y discover() los confirma con SendARP.
    """
    if sys.platform != "win32":
        return []
    network = ipaddress.ip_network(cidr, strict=False)
    if network.num_addresses > 4096:
        return []

    def touch(address) -> None:
        if str(address) == local_ip:
            return
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except OSError:
            return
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

    # La tabla que se lee es la del adaptador por el que Windows ha enviado los
    # datagramas de arriba, que no tiene por que ser el que barre Npcap: con el
    # cable y el Wi-Fi en la misma red, los paquetes salian por uno y se leia la
    # tabla del otro (solo quedaban MAC antiguas).
    destino = gateway or next((str(h) for h in network.hosts() if str(h) != local_ip), None)
    interface_index = _best_interface_index(destino) or _windows_interface_index(iface)
    filas = leer_vecinos(interface_index) if interface_index is not None else None
    if filas is not None:
        if dudosos is not None:
            dudosos.extend(_vecinos_de(filas, str(network), _ESTADOS_DUDOSOS))
        return _vecinos_de(filas, str(network))

    try:
        result = subprocess.run(
            ["arp", "-a", "-N", local_ip],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("arp -a no devolvio la tabla de vecinos de %s: %s", cidr, exc)
        return []
    # `arp -a` no publica el estado de cada entrada: nada de ahi esta confirmado.
    if dudosos is not None:
        dudosos.extend(_parse_windows_arp(result.stdout, str(network)))
    return []


# Confirmacion por la pila de Windows (SendARP). Una IP que no contesta tiene
# ocupado su hilo unos 3-4 s (3,2 s medido el 2026-10-16); con 128 hilos una /24
# entera cuesta unos 8 s (medido por cable en la red del usuario: 51 equipos en
# 8,4 s). Hay plazo total y tope
# de direcciones; si no da tiempo a preguntar a todas, la red no se da por
# observada en ese barrido (ver cobertura_completa).
SENDARP_WORKERS = 128
SENDARP_BUDGET = 15.0
SENDARP_MAX_HOSTS = 1024
# Para confirmar solo a unos cuantos: los dudosos de la tabla de Windows y los
# conocidos que faltan (en paralelo). Ver _plazo_de_confirmacion.
SENDARP_DOUBTFUL_BUDGET = 6.0

# Senal para cortar los barridos SendARP en curso al cerrar la aplicacion.
_PARAR = threading.Event()


def interrumpir_barridos() -> None:
    """Corta los barridos SendARP en curso (al cerrar la aplicacion)."""
    _PARAR.set()


def reanudar_barridos() -> None:
    _PARAR.clear()


# Codigos de SendARP que significan "nadie contesto". 67 (ERROR_BAD_NET_NAME):
# medido el 2026-10-16 en Windows 11 con IP vacias de la red y de fuera de ella
# (3,2 s). 31 (ERROR_GEN_FAILURE): asi lo documentan versiones antiguas de
# Windows; no medido. Cualquier otro (p. ej. 1231, sin ruta: medido) es un fallo
# de la pregunta, que no prueba ausencia.
_SENDARP_SIN_RESPUESTA = {67, 31}


def _sendarp(ip: str, origen: Optional[str] = None) -> Optional[str]:
    """MAC que contesta en `ip` segun SendARP de Windows (None si nadie).

    A diferencia de leer la tabla de vecinos, pregunta de verdad: con una IP
    ausente tarda unos 3 s en rendirse, y en la medicion del 2026-10-16 no
    devolvio la MAC que Windows tenia en cache como Stale de un movil que en ese
    momento no contesto. Elige solo el adaptador por el que hay ruta, salvo que se
    le de `origen`: la IP de esta PC en el adaptador por el que preguntar. Si la
    pregunta falla (un codigo que no es "sin respuesta"), lanza OSError: quien
    llama no lo cuenta como ausencia.
    """
    import ctypes
    destino = struct.unpack("<I", socket.inet_aton(ip))[0]
    desde = struct.unpack("<I", socket.inet_aton(origen))[0] if origen else 0
    buffer = (ctypes.c_ubyte * 8)()
    largo = ctypes.c_ulong(8)
    codigo = ctypes.windll.iphlpapi.SendARP(destino, desde, ctypes.byref(buffer),
                                            ctypes.byref(largo))
    if codigo in _SENDARP_SIN_RESPUESTA:
        return None
    if codigo != 0:
        raise OSError(codigo, f"SendARP devolvio el codigo {codigo}")
    if largo.value < 6:
        return None
    return normalize_mac(":".join(f"{b:02X}" for b in buffer[:6]))


# {red: IP por la que sigue el proximo barrido entero}, solo si al ultimo no le dio tiempo
# a todas. Empezando siempre por el principio, las del final no se preguntarian nunca.
_SIGUIENTE: dict[str, str] = {}


def windows_sendarp_scan_subnet(
    cidr: str,
    local_ip: str,
    *,
    gateway: Optional[str] = None,
    own_macs: Optional[set] = None,
    budget: float = SENDARP_BUDGET,
    workers: int = SENDARP_WORKERS,
    max_hosts: int = SENDARP_MAX_HOSTS,
    ips: Optional[list] = None,
    resumen: Optional[dict] = None,
    prioridad: Optional[list] = None,
) -> list[dict]:
    """Pregunta con SendARP a cada IP de la subred (o solo a `ips`).

    Es el recurso cuando Npcap no recibe respuestas (pasa con algunos Wi-Fi): no
    depende de la captura, sino de la pila de red de Windows. Se pregunta primero
    al router y despues a las IP de `prioridad` (los equipos ya conocidos): en una
    red grande en la que no da tiempo a todas, al menos a ellos se les pregunta
    siempre, y el resto sigue por donde se quedo el barrido anterior. Las MAC de
    esta PC se descartan (con el cable y el Wi-Fi en la misma red, Windows contesta
    por la IP del otro adaptador aunque este desconectado).

    Los hilos son daemon y dejan de tomar direcciones al vencer el plazo o al
    cerrar la aplicacion: ni el ciclo ni el cierre esperan a las que siguen
    preguntando. `resumen`, si se pasa, recibe cuantas se preguntaron, cuantas
    quedaron sin preguntar o sin respuesta a tiempo y si la cobertura fue
    completa: con la cobertura a medias, no contestar no prueba ausencia.
    """
    if sys.platform != "win32":
        return []
    if _PARAR.is_set():
        # La aplicacion se esta cerrando: ni una pregunta.
        if resumen is not None:
            resumen.update(total=0, preguntadas=0, sin_preguntar=0, sin_respuesta=0,
                           fallidas=0, completa=False, motivo="parada")
        return []
    network = ipaddress.ip_network(cidr, strict=False)
    if ips is None:
        hosts = [str(h) for h in network.hosts() if str(h) != str(local_ip)]
        if _SIGUIENTE.get(cidr) in hosts:
            sitio = hosts.index(_SIGUIENTE[cidr])
            hosts = hosts[sitio:] + hosts[:sitio]
    else:
        hosts = []
        for ip in ips:
            try:
                dentro = ipaddress.ip_address(str(ip)) in network
            except ValueError:
                continue
            if dentro and str(ip) != str(local_ip) and str(ip) not in hosts:
                hosts.append(str(ip))
    primero: list[str] = []
    if prioridad:
        primero = [ip for ip in dict.fromkeys(str(p) for p in prioridad if p) if ip in set(hosts)]
        resto = set(primero)
        hosts = primero + [ip for ip in hosts if ip not in resto]
    if gateway and gateway in hosts:
        hosts.remove(gateway)
        hosts.insert(0, gateway)
    total = len(hosts)
    orden = hosts
    if total > max_hosts:
        log.info("SendARP en %s: se preguntan las %d primeras de %d direcciones",
                 cidr, max_hosts, total)
        hosts = hosts[:max_hosts]
    propias = {normalize_mac(m) for m in (own_macs or set())}
    invalidas = {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}

    cola: "queue.Queue[str]" = queue.Queue()
    for ip in hosts:
        cola.put(ip)
    cuenta = {"preguntadas": 0, "terminadas": 0, "fallidas": 0}
    encontrados: dict[str, dict] = {}
    cerrojo = threading.Lock()
    corte = threading.Event()

    def trabajador() -> None:
        # Paran con `corte`, que se levanta al vencer el plazo o al cerrar la
        # aplicacion (el bucle de abajo vigila _PARAR).
        while not corte.is_set():
            try:
                ip = cola.get_nowait()
            except queue.Empty:
                return
            with cerrojo:
                cuenta["preguntadas"] += 1
            try:
                mac = _sendarp(ip)
                fallo = False
            except Exception:
                # Una pregunta que falla no es "no contesta": no prueba ausencia.
                mac, fallo = None, True
            with cerrojo:
                cuenta["terminadas"] += 1
                cuenta["fallidas"] += fallo
                if not corte.is_set() and mac and mac not in propias and mac not in invalidas:
                    encontrados.setdefault(ip, {"ip": ip, "mac": mac})

    hilos: list[threading.Thread] = []
    limite = time.monotonic() + max(0.0, float(budget))
    try:
        for _ in range(min(max(1, int(workers)), len(hosts))):
            hilo = threading.Thread(target=trabajador, name="lanmanager-sendarp", daemon=True)
            hilo.start()
            hilos.append(hilo)
        for hilo in hilos:
            while hilo.is_alive() and not _PARAR.is_set():
                restante = limite - time.monotonic()
                if restante <= 0:
                    break
                hilo.join(min(0.2, restante))
            if _PARAR.is_set() or time.monotonic() >= limite:
                break
    finally:
        # Siempre, aunque falle arrancar un hilo: los ya arrancados paran. Y en
        # el mismo cerrojo que las cuentas, para que una respuesta que llegue
        # justo al cortar no cuente como terminada sin estar en la lista.
        with cerrojo:
            corte.set()
            preguntadas, terminadas = cuenta["preguntadas"], cuenta["terminadas"]
            fallidas = cuenta["fallidas"]
            filas = list(encontrados.values())
    sin_preguntar = total - preguntadas
    sin_respuesta = preguntadas - terminadas
    completa = sin_preguntar == 0 and sin_respuesta == 0 and fallidas == 0
    if completa:
        motivo = None
    elif _PARAR.is_set():
        motivo = "parada"
    elif fallidas:
        motivo = "fallo"
    elif sin_respuesta or preguntadas < len(hosts):
        motivo = "plazo"
    else:
        motivo = "limite"
    if ips is None and completa:
        _SIGUIENTE.pop(cidr, None)
    elif ips is None and len(primero) < terminadas < total:
        # Las terminadas y no las preguntadas: las que quedaron en el aire se repiten.
        _SIGUIENTE[cidr] = orden[terminadas]
    if not completa:
        log.info("SendARP en %s: de %d direcciones, %d sin preguntar, %d sin respuesta a "
                 "tiempo y %d con fallo (%s); en este barrido no se dan bajas en esa red",
                 cidr, total, sin_preguntar, sin_respuesta, fallidas, motivo)
    if resumen is not None:
        resumen.update(total=total, preguntadas=preguntadas, sin_preguntar=sin_preguntar,
                       sin_respuesta=sin_respuesta, fallidas=fallidas, completa=completa,
                       motivo=motivo)
    return filas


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


def _macs_reclamadas() -> set[str]:
    """MACs de esta PC que usa ahora mismo un bloqueo activo (ver arp_cutter)."""
    try:
        from .arp_cutter import all_claimed_local_macs  # import diferido: evita el ciclo
        return set(all_claimed_local_macs())
    except Exception:
        return set()


def macs_propias() -> set[str]:
    """Todas las MAC de esta PC: las de sus adaptadores y las que usa un bloqueo.

    Las del bloqueo se suman aparte por si la lista de adaptadores falla: una
    respuesta firmada con ellas sigue siendo un paquete de esta PC.
    """
    macs = {normalize_mac(m) for m in _local_macs() | _macs_reclamadas()}
    return {m for m in macs if m and m != "00:00:00:00:00:00"}


def _sin_ecos_propios(entries: list[dict], sub: ActiveSubnet,
                      propias: set[str]) -> tuple[list[dict], int]:
    """Quita las respuestas firmadas con una MAC de esta PC en una IP que no es la suya.

    Mientras hay un bloqueo activo esta PC envia paquetes con la IP del router y
    con la del equipo bloqueado, firmados con su propia MAC, y el barrido directo
    los capta como si fueran respuestas. Uso real del 17-oct-2026: la PC aparecia
    en la IP del router, la IP del router (o la del movil bloqueado) desaparecia
    del barrido, la red quedo 98 veces "sin observar" y el bloqueo de los moviles
    se quito y se puso unas 165 veces en 6,2 h. Esta PC solo puede estar en su
    propia IP. Devuelve tambien cuantas respuestas se quitaron.
    """
    if not propias:
        return entries, 0
    propia_ip = str(getattr(sub, "local_ip", "") or "")
    limpias = [item for item in entries
               if normalize_mac(item.get("mac")) not in propias
               or str(item.get("ip")) == propia_ip]
    return limpias, len(entries) - len(limpias)


def _ips_bloqueadas() -> set[str]:
    """IP de los equipos que esta PC bloquea ahora mismo (ver arp_cutter)."""
    try:
        from . import arp_cutter  # import diferido: evita el ciclo
        return {str(objetivo.get("target_ip")) for control in list(arp_cutter._LIVE_CONTROLLERS)
                for objetivo in control.active_targets().values()}
    except Exception:
        return set()


def _con_varias_ip(sub: ActiveSubnet, entries: list[dict]) -> dict[str, list[str]]:
    """{MAC: [IP]} de quien contesta en varias direcciones de `sub`.

    La lista de equipos va por MAC: los que estan detras de un repetidor que contesta
    por ellos salen como uno solo. No cuentan el router (puede tener varias direcciones
    propias), las direcciones de un bloqueo activo ni esta PC, que ya llega sin sus ecos.
    """
    bloqueadas = _ips_bloqueadas()
    por_mac: dict[str, set[str]] = {}
    for item in entries:
        por_mac.setdefault(item["mac"], set()).add(str(item["ip"]))
    varias = {}
    for mac, ips in por_mac.items():
        if mac and str(getattr(sub, "gateway", None)) not in ips:
            ips = ips - bloqueadas
            if len(ips) > 1:
                varias[mac] = sorted(ips, key=ipaddress.ip_address)
    return varias


class _VariasIp:
    """Quien lleva un rato contestando en varias direcciones a la vez.

    Una vez no dice nada: tras un cambio de direccion Windows recuerda la vieja cerca
    de un minuto. Tiene que repetirse en varios barridos y durar (pulsar «Escanear»
    muchas veces seguidas no es durar), sin huecos largos entre uno y otro.
    """
    VECES = 3
    DURA = 120.0
    OLVIDO = 600.0

    def __init__(self):
        self._lock = threading.Lock()
        self._vistas: dict[tuple[str, str], tuple[float, float, int]] = {}

    def anotar(self, cidr: str, varias: dict[str, list[str]], ahora: float) -> list[dict]:
        with self._lock:
            self._vistas = {k: v for k, v in self._vistas.items() if ahora - v[1] <= self.OLVIDO}
            filas = []
            for mac, ips in varias.items():
                desde, _, veces = self._vistas.get((cidr, mac), (ahora, ahora, 0))
                self._vistas[cidr, mac] = (desde, ahora, veces + 1)
                filas.append({"mac": mac, "ips": ips, "repeated": (
                    veces + 1 >= self.VECES and ahora - desde >= self.DURA)})
            return filas


_VARIAS_IP = _VariasIp()


def _ahora() -> float:
    return time.monotonic()


def _ip_principal(ips: list[str], contestaron: set[str], gateway: Optional[str],
                  conocida: Optional[str]) -> str:
    """Con que direccion sale quien contesta en varias.

    Tiene que ser siempre la misma: si dependiera del orden de las respuestas, el equipo
    pareceria cambiar de direccion cada poco. La del router manda (sin ella la red
    pareceria no tener router). Las que contestaron ahora van antes que las que solo
    recuerda Windows: quien acaba de cambiar de direccion sale ya con la nueva.
    """
    if gateway in ips:
        return gateway
    candidatas = [ip for ip in ips if ip in contestaron] or ips
    return conocida if conocida in candidatas else min(candidatas, key=ipaddress.ip_address)


def _tablas_por_adaptador() -> dict[str, dict[str, str]]:
    from .arp_defense import read_arp_tables  # import diferido: evita el ciclo
    return read_arp_tables()


def _otra_red_igual(sub: ActiveSubnet, entries: list[dict],
                    propias: set[str]) -> Optional[dict]:
    """El adaptador que esta en OTRA red con las mismas direcciones que `sub`.

    Con el cable en un router y el Wi-Fi en otro que reparte lo mismo solo se barre una.
    Que los routers tengan direcciones distintas no prueba que sean dos redes (hay casas
    con el .1 y el .254 en la misma): se compara su MAC, leida por cada adaptador, y si
    el router de una se ve tambien desde la otra, es la misma. None si no hay o no se sabe.
    """
    otros = getattr(sub, "same_range", ())
    if not otros or _PARAR.is_set():
        return None
    try:
        tablas = {local: {ip: normalize_mac(mac) for ip, mac in tabla.items()}
                  for local, tabla in _tablas_por_adaptador().items()}
        aqui = {**tablas.get(str(sub.local_ip), {}), **{str(e["ip"]): e["mac"] for e in entries}}
        router = aqui.get(str(sub.gateway))
        for otro in otros:
            por_el = tablas.get(str(otro.local_ip), {})
            suyo = por_el.get(str(otro.gateway))
            if not router or not suyo or {router, suyo} & propias:
                continue
            if suyo in aqui.values() or router in por_el.values():
                continue
            # La tabla de un adaptador recien apagado sigue ahi un rato: tiene que
            # contestar su router, y no el de `sub`.
            if _sendarp(str(otro.gateway), str(otro.local_ip)) != suyo:
                continue
            if (str(otro.gateway) != str(sub.gateway)
                    and _sendarp(str(sub.gateway), str(otro.local_ip)) == router):
                continue
            return {"iface": str(otro.iface), "local_ip": otro.local_ip,
                    "gateway": otro.gateway, "description": otro.description}
    except Exception as exc:
        log.debug("No se pudo comparar el router de cada adaptador en %s: %s", sub.cidr, exc)
    return None


# Lo que vio el ultimo barrido TERMINADO de cada red (para explicarlo en el panel
# y para que el escaner no de bajas en una red barrida a medias). Lo que va
# anotando un barrido en curso se guarda aparte y sustituye entero a lo anterior
# al terminar: mientras se barre (hasta ~25 s con Npcap ciego) se sigue viendo el
# barrido anterior completo, y no una red si y otra no.
_ULTIMOS: dict[str, dict] = {}
_EN_CURSO: dict[int, dict[str, dict]] = {}
_ULTIMOS_LOCK = threading.Lock()
# [ultimo barrido empezado, ultimo terminado]
_GENERACION = [0, 0]


def _nuevo_barrido() -> int:
    with _ULTIMOS_LOCK:
        _GENERACION[0] += 1
        _EN_CURSO[_GENERACION[0]] = {}
        return _GENERACION[0]


def _descartar_barrido(gen: int) -> None:
    """Olvida lo que anoto un barrido que fallo antes de terminar."""
    with _ULTIMOS_LOCK:
        _EN_CURSO.pop(gen, None)


def _terminar_barrido(gen: int) -> None:
    """Publica lo que anoto el barrido `gen`. Uno mas viejo que el ya publicado
    (dos barridos a la vez) se descarta, igual que lo que dejo a medias un
    barrido que fallo antes de terminar."""
    with _ULTIMOS_LOCK:
        registros = _EN_CURSO.pop(gen, {})
        if gen < _GENERACION[1]:
            return
        _GENERACION[1] = gen
        for viejo in [g for g in _EN_CURSO if g < gen]:
            _EN_CURSO.pop(viejo)
        _ULTIMOS.clear()
        _ULTIMOS.update(registros)


def ultimos_barridos() -> list[dict]:
    """Lo que vio el ultimo barrido terminado de cada red fisica (las de otros
    sitios, no)."""
    with _ULTIMOS_LOCK:
        return [dict(v) for v in _ULTIMOS.values()]


def macs_con_varias_ip() -> set[str]:
    """MAC que en el ultimo barrido contestaron en varias direcciones a la vez."""
    return {fila["mac"] for v in ultimos_barridos() for fila in v.get("multi_ip") or ()}


# Por que un barrido no llego a todas las direcciones, en palabras (el escaner lo
# usa como motivo de la red "ciega" y el panel como aviso).
_MOTIVOS_INCOMPLETO = {
    "plazo": "no dio tiempo a preguntar a todas las direcciones del barrido",
    "limite": (f"la red es demasiado grande: en cada barrido se pregunta solo a "
               f"{SENDARP_MAX_HOSTS} direcciones"),
    "parada": "el barrido se cortó al cerrar la aplicación",
    "fallo": "falló la consulta a Windows",
}


def explicar_incompleto(registro: dict) -> str:
    """Motivo en palabras (en minuscula) de un barrido incompleto."""
    motivo = registro.get("incomplete_reason") or "plazo"
    texto = _MOTIVOS_INCOMPLETO.get(motivo, _MOTIVOS_INCOMPLETO["plazo"])
    if motivo == "fallo" and registro.get("incomplete_detail"):
        texto += f" ({registro['incomplete_detail']})"
    return texto


def motivo_incompleto(cidr: str) -> Optional[str]:
    """Por que el ultimo barrido terminado de `cidr` quedo a medias (None si no)."""
    with _ULTIMOS_LOCK:
        v = _ULTIMOS.get(str(cidr))
        v = dict(v) if v is not None else None
    if v is None or v.get("complete", True):
        return None
    return explicar_incompleto(v)


def cobertura_completa(cidr: str) -> bool:
    """Si el ultimo barrido terminado de `cidr` llego a preguntar a todas sus
    direcciones. Sin registro de esa red (un descubrimiento simulado en las
    pruebas) se da por completa; discover() siempre anota cada red que barre."""
    with _ULTIMOS_LOCK:
        v = _ULTIMOS.get(str(cidr))
        return v is None or bool(v.get("complete", True))


def _anotar_barrido(sub: ActiveSubnet, entries: list[dict], direct: int, windows: int,
                    sendarp: int, ciego: bool, *, completa: bool = True,
                    sin_preguntar: int = 0, sin_respuesta: int = 0, dudosos: int = 0,
                    fallidas: int = 0, motivo: Optional[str] = None,
                    detalle: Optional[str] = None, gen: Optional[int] = None,
                    varias_ip: Optional[list] = None, otra_red: Optional[dict] = None) -> None:
    """Anota lo que vio un barrido de `sub`. Con `gen`, queda en espera hasta que
    ese barrido termine; sin el, se publica al momento."""
    ips = {item.get("ip") for item in entries}
    gateway = getattr(sub, "gateway", None)
    otros = len(ips - {gateway, sub.local_ip})
    registro = {
        "cidr": sub.cidr, "description": getattr(sub, "description", "") or "",
        "iface": str(getattr(sub, "iface", "") or ""),
        "full_cidr": getattr(sub, "full_cidr", None),
        "local_ip": sub.local_ip, "gateway": gateway,
        "direct": direct, "windows": windows, "doubtful": dudosos, "sendarp": sendarp,
        "total": len(ips), "gateway_seen": bool(gateway) and gateway in ips,
        "others": otros, "npcap_blind": ciego, "complete": completa,
        "not_asked": sin_preguntar, "unanswered": sin_respuesta, "failed": fallidas,
        "incomplete_reason": None if completa else (motivo or "plazo"),
        "incomplete_detail": None if completa else detalle,
        "multi_ip": varias_ip or [], "other_network": otra_red,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    with _ULTIMOS_LOCK:
        destino = _ULTIMOS if gen is None else _EN_CURSO.get(gen)
        if destino is not None:
            destino[sub.cidr] = registro


def _motivo_de_interrupcion(exc: BaseException) -> tuple[str, Optional[str]]:
    """Un RuntimeError a mitad de barrido: "parada" si la aplicacion se esta
    cerrando, "fallo" (con su texto) si no."""
    if _PARAR.is_set() or sys.is_finalizing() or "interpreter shutdown" in str(exc):
        return "parada", None
    return "fallo", (str(exc) or type(exc).__name__)[:200]


def _plazo_de_confirmacion(cuantos: int) -> float:
    """Plazo para confirmar a `cuantos`. Cada tanda de ausentes ocupa todos los hilos unos
    3 s: con el plazo de una sola, con mas ausentes que hilos no se terminaria nunca de
    preguntar y esa red se quedaria sin bajas para siempre."""
    tandas = max(1, -(-cuantos // SENDARP_WORKERS))
    return min(SENDARP_BUDGET, SENDARP_DOUBTFUL_BUDGET * tandas)


def _conocidos_que_faltan(sub: ActiveSubnet, conocidos: Optional[list],
                          by_ip: dict[str, dict], contestaron: set[str]) -> list[str]:
    """IP de los equipos conocidos de ESTA red fisica que todavia no contestaron.

    Y la de quien contesto en otra mientras Windows sigue confirmando la suya: sin
    preguntar no se sabe si cambio de direccion o si Npcap solo oyo una de las varias que
    tiene, y daba un cambio falso cada vez que se perdia una respuesta.

    El rango no dice que sean de aqui (medio mundo usa el mismo): se compara la MAC del
    router con el que se les vio con la que contesta ahora. Si una de las dos no se sabe,
    se pregunta igual: sobra una pregunta, no falta un equipo.
    """
    network = ipaddress.ip_network(sub.cidr, strict=False)
    router = normalize_mac((by_ip.get(str(getattr(sub, "gateway", None))) or {}).get("mac"))
    oidas = {by_ip[ip]["mac"] for ip in contestaron}
    faltan = []
    for fila in conocidos or ():
        ip = str(fila.get("ip") or "")
        try:
            dentro = ipaddress.ip_address(ip) in network
        except ValueError:
            continue
        if not dentro or ip in contestaron or ip == str(sub.local_ip):
            continue
        if ip in by_ip and by_ip[ip]["mac"] not in oidas:
            continue
        anotado = normalize_mac(fila.get("gateway_mac"))
        if not anotado or not router or anotado == router:
            faltan.append(ip)
    return faltan


def _npcap_ciego(sub: ActiveSubnet, directos: list[dict]) -> bool:
    """Si el barrido directo no sirvio en esta subred: nadie contesto, o su
    router (que siempre contesta) no aparece."""
    if not directos:
        return True
    gateway = getattr(sub, "gateway", None)
    if not gateway:
        return False
    try:
        dentro = ipaddress.ip_address(str(gateway)) in ipaddress.ip_network(sub.cidr, strict=False)
    except ValueError:
        return False
    return dentro and all(item.get("ip") != str(gateway) for item in directos)


def discover(
    subnets: Optional[list[ActiveSubnet]] = None,
    resolve_hostnames: bool = True,
    timeout: float = 3.0,
    hostname_deadline: float = 4.0,
    prioridad: Optional[list] = None,
    conocidos: Optional[list] = None,
) -> list[DiscoveredDevice]:
    """Descubre dispositivos en todas las subredes activas y los enriquece.

    `conocidos`: los equipos vistos hace poco, como {mac, ip, gateway_mac} (la MAC del
    router con el que se les vio, o None). A los de cada red que no contesten se les
    pregunta uno a uno: que Npcap no oiga a alguien no prueba que se haya ido.
    """
    if subnets is None:
        subnets = list_active_subnets()

    oui = shared_lookup()
    # Las de los adaptadores y las que usa un bloqueo activo (ver _sin_ecos_propios).
    self_macs = macs_propias()
    generacion = _nuevo_barrido()

    # Escaneo ARP por subred, deduplicando por MAC (una MAC puede verse en varias)
    by_mac: dict[str, DiscoveredDevice] = {}
    gateways = {s.gateway for s in subnets if s.gateway}

    def escanear(sub: ActiveSubnet) -> tuple[ActiveSubnet, list[dict], set[str]]:
        """Barre una subred y combina Npcap con la pila de Windows. Devuelve tambien
        las IP que contestaron ahora (las demas solo las recuerda Windows).

        Una captura directa puede encontrar el gateway y varios equipos y aun así
        perder parte del segmento (ocurría sobre todo al barrer Wi-Fi y Ethernet
        en paralelo). Por eso Windows ya no es solo un último recurso: se combina
        siempre, pero usando su estado NUD para no aceptar vecinos inalcanzables.

        Y si Windows tampoco confirma a nadie, no queda con qué contrastar a Npcap: con
        el router y cinco equipos oídos de veintiséis la red se daba por mirada entera.
        """
        try:
            entries = arp_scan_subnet(sub.cidr, iface=sub.iface, timeout=timeout)
        except Exception as exc:
            log.warning("Escaneo ARP directo fallo en %s: %s", sub.cidr, exc)
            entries = []
        # Antes de decidir si Npcap esta ciego: un eco propio en la IP del router
        # no prueba que Npcap oyera al router.
        entries, ecos = _sin_ecos_propios(entries, sub, self_macs)
        direct_count = len(entries)
        contestaron = {item["ip"] for item in entries}
        ciego = _npcap_ciego(sub, entries)
        neighbors: list[dict] = []
        confirmados: list[dict] = []
        dudosos: list[dict] = []
        cobertura: dict = {}
        otra_red = None
        if sys.platform == "win32":
            by_ip = {item["ip"]: item for item in entries}
            # Hasta que SendARP de su informe la cobertura es incompleta: si la
            # tabla o SendARP fallaran, no se darian bajas a quien no se pregunto.
            cobertura.update(completa=False, motivo="fallo")
            interrumpido = None
            try:
                neighbors = windows_neighbor_scan_subnet(
                    sub.cidr, sub.local_ip, iface=sub.iface, gateway=sub.gateway,
                    dudosos=dudosos,
                )
                neighbors, ecos_vecinos = _sin_ecos_propios(neighbors, sub, self_macs)
                ecos += ecos_vecinos
                for item in neighbors:
                    by_ip.setdefault(item["ip"], item)
            except RuntimeError as exc:
                interrumpido = exc
            except Exception as exc:
                # Se sigue con SendARP: es lo unico que queda para contrastar.
                log.warning("La tabla de vecinos de Windows fallo en %s: %s", sub.cidr, exc)
            try:
                if interrumpido is not None:
                    pass
                elif ciego or not neighbors:
                    # Npcap ciego en este adaptador (no oyo a nadie, o no oyo al
                    # router de la red), o una tabla de Windows que no confirma a
                    # nadie (sin contar los ecos propios de un bloqueo): se
                    # pregunta IP a IP a toda la subred.
                    confirmados = windows_sendarp_scan_subnet(
                        sub.cidr, sub.local_ip, gateway=sub.gateway, own_macs=self_macs,
                        resumen=cobertura, prioridad=prioridad,
                    )
                else:
                    # Npcap funciona, pero puede perder algun equipo: se confirman
                    # los que Windows recuerda sin confirmar (antes contaban como
                    # presentes sin preguntar) y los conocidos de esta red a los que
                    # nadie oyo (antes recibian la baja sin preguntar).
                    pendientes = list(dict.fromkeys(
                        [d["ip"] for d in dudosos if d["ip"] not in by_ip]
                        + _conocidos_que_faltan(sub, conocidos, by_ip, contestaron)))
                    if pendientes:
                        confirmados = windows_sendarp_scan_subnet(
                            sub.cidr, sub.local_ip, own_macs=self_macs, ips=pendientes,
                            budget=_plazo_de_confirmacion(len(pendientes)), resumen=cobertura,
                        )
                    else:
                        cobertura.update(completa=True, motivo=None)
                for item in confirmados:
                    by_ip.setdefault(item["ip"], item)
            except RuntimeError as exc:
                interrumpido = exc
            except Exception as exc:
                log.warning(
                    "Descubrimiento auxiliar de Windows fallo en %s: %s",
                    sub.cidr, exc,
                )
                cobertura.update(completa=False, motivo="fallo",
                                 detalle=(str(exc) or type(exc).__name__)[:200])
            if interrumpido is not None:
                # Al cerrar la aplicacion en mitad de un barrido, el interprete ya
                # no admite hilos nuevos: no es un fallo de la red. Otro
                # RuntimeError (no poder crear un hilo) si lo es.
                motivo, detalle = _motivo_de_interrupcion(interrumpido)
                (log.debug if motivo == "parada" else log.warning)(
                    "Descubrimiento auxiliar interrumpido en %s: %s", sub.cidr, interrumpido)
                cobertura.update(completa=False, motivo=motivo, detalle=detalle)
            contestaron.update(item["ip"] for item in confirmados)
            entries = list(by_ip.values())
            otra_red = _otra_red_igual(sub, entries, self_macs)
            log.info(
                "Descubrimiento combinado en %s: directo=%d, Windows=%d, dudosos=%d, "
                "SendARP=%d, total=%d%s",
                sub.cidr, direct_count, len(neighbors), len(dudosos), len(confirmados),
                len(entries),
                f", ecos propios descartados={ecos}" if ecos else "",
            )
        _anotar_barrido(sub, entries, direct_count, len(neighbors), len(confirmados), ciego,
                        completa=bool(cobertura.get("completa", True)),
                        sin_preguntar=int(cobertura.get("sin_preguntar", 0)),
                        sin_respuesta=int(cobertura.get("sin_respuesta", 0)),
                        fallidas=int(cobertura.get("fallidas", 0)),
                        motivo=cobertura.get("motivo"), detalle=cobertura.get("detalle"),
                        dudosos=len(dudosos), gen=generacion, otra_red=otra_red,
                        varias_ip=_VARIAS_IP.anotar(
                            sub.cidr, _con_varias_ip(sub, entries), _ahora()))
        return sub, entries, contestaron

    # Las subredes se barren EN PARALELO. En serie, cada interfaz sumaba su propio
    # timeout completo (y el respaldo de Windows anade casi un segundo mas), asi
    # que un equipo con Ethernet y Wi-Fi activos tardaba el doble en cada ciclo.
    # El limite es bajo: son pocas interfaces fisicas y cada barrido ya satura su
    # propio adaptador. Con una sola subred se evita crear el pool. [rendimiento]
    try:
        if len(subnets) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(subnets))) as pool:
                resultados = list(pool.map(escanear, subnets))
        else:
            resultados = [escanear(sub) for sub in subnets]
    except BaseException:
        _descartar_barrido(generacion)
        raise
    _terminar_barrido(generacion)

    ya_tenian = {normalize_mac(fila.get("mac")): fila.get("ip") for fila in conocidos or ()}
    for sub, entries, contestaron in resultados:
        por_mac: dict[str, list[str]] = {}
        for e in entries:
            por_mac.setdefault(e["mac"], []).append(e["ip"])
        for mac, ips in por_mac.items():
            if not mac or mac in by_mac:
                continue
            ip = _ip_principal(ips, contestaron, sub.gateway, ya_tenian.get(mac))
            dev = DiscoveredDevice(
                mac=mac, ip=ip, iface=sub.iface,
                is_gateway=(ip in gateways),
                is_self=(mac in self_macs),
                is_random_mac=is_locally_administered(mac),
            )
            dev.vendor = oui.lookup(mac)
            by_mac[mac] = dev

    devices = list(by_mac.values())

    # Resolucion de hostname en paralelo (I/O bound) con PLAZO DE CONJUNTO.
    # `gethostbyaddr` no admite un tiempo maximo propio: si el DNS de la red no
    # contesta, cada consulta puede tardar segundos. Se espera un plazo razonable
    # y lo que no llegue se deja sin hostname (un dato opcional) en vez de
    # retrasar el escaneo entero. Lo que llegue tarde queda en la cache para el
    # ciclo siguiente (ver _HostnameCache).
    if resolve_hostnames and devices:
        pendientes = _HOSTNAMES.resolve(devices, hostname_deadline)
        if pendientes:
            log.info("Resolucion de nombres incompleta: %d sin responder a tiempo",
                     pendientes)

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
