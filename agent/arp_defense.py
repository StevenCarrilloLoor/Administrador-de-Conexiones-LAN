"""Defensa propia anti-ARP-spoofing (Fase 3) — PURAMENTE DEFENSIVA.

Monitorea la entrada ARP del gateway EN ESTE equipo. Si la MAC del gateway cambia
de forma inesperada (sintoma de que alguien intenta envenenar tu tabla ARP para
hacerte man-in-the-middle), lo detecta, alerta y —si se pide— fija la entrada ARP
local de forma estatica para protegerte.

No envia paquetes forjados ni ataca a nadie: solo lee/escribe la tabla ARP de tu
propia maquina (`arp -a` / `arp -s`) y observa la red.
"""
from __future__ import annotations

import atexit
import json
import logging
import re
import socket
import subprocess
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("lanmanager.arp_defense")

_ARP_LINE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9A-Fa-f]{2}(?:[-:][0-9A-Fa-f]{2}){5})")
# "Interfaz: 192.168.1.10 --- 0x5": desde ahi, la tabla de ese adaptador.
_ARP_IFACE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+-+\s+0x[0-9A-Fa-f]+")


def _no_window_kwargs() -> dict:
    """creationflags para que los subprocesos de consola (arp, ...) no abran una
    ventana visible en el .exe windowed (console=False), que no hereda consola y
    donde Windows crearia una nueva para cada hijo. [EM2]"""
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _norm(mac: Optional[str]) -> Optional[str]:
    """Normaliza una MAC a MAYUSCULAS con ':' . None/invalida -> None."""
    if not mac:
        return None
    compact = "".join(ch for ch in str(mac) if ch.isalnum()).upper()
    if len(compact) != 12 or any(ch not in "0123456789ABCDEF" for ch in compact):
        return None
    return ":".join(compact[i:i + 2] for i in range(0, 12, 2))


# --------------------------------------------------------------------------- #
# MACs propias (interfaces locales + bloqueos ARP activos)
# --------------------------------------------------------------------------- #
# Las interfaces fisicas cambian rara vez; cachearlas evita rehacer la consulta
# a Scapy en cada ronda de vigilancia (cada ~2 min). Las MAC de los bloqueos
# activos NO se cachean: entran y salen con cada regla.
_IFACE_CACHE: Optional[tuple[float, set[str]]] = None
_IFACE_CACHE_TTL = 30.0
_IFACE_LOCK = threading.Lock()


def _interface_macs_cached() -> set[str]:
    global _IFACE_CACHE
    now = time.monotonic()
    with _IFACE_LOCK:
        if _IFACE_CACHE is not None and now - _IFACE_CACHE[0] < _IFACE_CACHE_TTL:
            return set(_IFACE_CACHE[1])
    macs: set[str] = set()
    try:
        from agent.discovery import _local_macs
        macs = {m for m in (_norm(x) for x in _local_macs()) if m}
    except Exception:  # pragma: no cover - Scapy ausente (CI/Linux)
        macs = set()
    with _IFACE_LOCK:
        _IFACE_CACHE = (now, set(macs))
    return macs


def local_interface_macs() -> set[str]:
    """MACs que pertenecen a ESTE equipo: sus interfaces y los bloqueos activos.

    La defensa las trata como "propias": que la entrada ARP del gateway apunte a
    una de ellas es el sintoma de un bloqueo nuestro o de un equipo con cable y
    Wi-Fi en la misma subred, no de un atacante externo.
    """
    macs = _interface_macs_cached()
    try:
        from agent.arp_cutter import all_claimed_local_macs
        macs = macs | {m for m in (_norm(x) for x in all_claimed_local_macs()) if m}
    except Exception:  # pragma: no cover - defensivo
        pass
    return macs


def read_arp_tables() -> dict[str, dict[str, str]]:
    """{IP de esta PC: {ip: MAC}}: una tabla por adaptador (`arp -a`).

    Con cable y Wi-Fi (o una VPN) en dos redes distintas que usan el mismo
    192.168.1.1, cada una tiene su router: juntarlas confunde uno con otro.
    """
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True,
                             errors="replace", timeout=10, **_no_window_kwargs())
        tables: dict[str, dict[str, str]] = {}
        local = ""
        for line in (out.stdout or "").splitlines():
            m = _ARP_LINE.search(line)
            if m:
                tables.setdefault(local, {})[m.group(1)] = m.group(2).replace("-", ":").upper()
            elif i := _ARP_IFACE.search(line):
                local = i.group(1)
                tables.setdefault(local, {})
        return tables
    except Exception as exc:
        log.warning("No se pudo leer la tabla ARP: %s", exc)
        return {}


def read_arp_table() -> dict[str, str]:
    """La tabla ARP de todos los adaptadores junta: {ip: MAC_normalizada}."""
    return {ip: mac for table in read_arp_tables().values() for ip, mac in table.items()}


def _local_ip_towards(ip: str) -> Optional[str]:
    """La IP de esta PC por la que Windows saldria hacia `ip`. No envia nada: solo consulta las rutas."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((ip, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def gateway_mac(gateway_ip: str) -> Optional[str]:
    tables = read_arp_tables()
    seen = {local: table[gateway_ip] for local, table in tables.items() if gateway_ip in table}
    if len(set(seen.values())) > 1:
        # Dos redes con la misma IP de router: vale la del adaptador por el que se sale.
        # Leer la otra parecia una suplantacion.
        return seen.get(_local_ip_towards(gateway_ip) or "") or list(seen.values())[-1]
    return next(iter(seen.values()), None)


# --------------------------------------------------------------------------- #
# Entradas ARP estaticas fijadas por la defensa (arp -s)
# --------------------------------------------------------------------------- #
# Una entrada estatica es un cambio PERSISTENTE del sistema: sobrevive al cierre
# del proceso y, si el gateway cambia de MAC de forma legitima (router nuevo,
# failover HSRP/VRRP, nueva NIC), deja a ESTE equipo sin salida. Por eso se
# registra lo fijado y se retira en el cierre ordenado, en la restauracion de
# emergencia y en atexit, igual que los cortes ARP y las rutas temporales. [CI2]
_PINNED_GATEWAYS: dict[str, str] = {}
_PINNED_LOCK = threading.Lock()


def pinned_mac(gateway_ip: str) -> Optional[str]:
    """MAC fijada estaticamente para ``gateway_ip`` en este proceso, o None."""
    with _PINNED_LOCK:
        return _PINNED_GATEWAYS.get(gateway_ip)


def pin_gateway(gateway_ip: str, mac: str) -> tuple[bool, str]:
    """Fija una entrada ARP estatica local para el gateway (requiere admin)."""
    try:
        mac_dash = mac.replace(":", "-").lower()
        subprocess.run(["arp", "-s", gateway_ip, mac_dash],
                       capture_output=True, text=True, errors="replace",
                       timeout=10, check=True, **_no_window_kwargs())
        with _PINNED_LOCK:
            _PINNED_GATEWAYS[gateway_ip] = _norm(mac) or mac
        return True, f"ARP fijada: {gateway_ip} -> {mac}"
    except Exception as exc:
        return False, str(exc)


def unpin_gateway(gateway_ip: str) -> tuple[bool, str]:
    """Retira la entrada ARP estatica del gateway (`arp -d`). Requiere admin."""
    try:
        subprocess.run(["arp", "-d", gateway_ip],
                       capture_output=True, text=True, errors="replace",
                       timeout=10, check=True, **_no_window_kwargs())
        with _PINNED_LOCK:
            _PINNED_GATEWAYS.pop(gateway_ip, None)
        return True, f"ARP desfijada: {gateway_ip}"
    except Exception as exc:
        return False, str(exc)


def remove_all_pins() -> int:
    """Retira TODAS las entradas ARP estaticas fijadas por la defensa.

    Idempotente (sin nada fijado no hace nada) y nunca lanza: corre en el cierre
    y en atexit, donde una excepcion dejaria el sistema a medio restaurar.
    """
    with _PINNED_LOCK:
        gateways = list(_PINNED_GATEWAYS)
    removed = 0
    for gateway_ip in gateways:
        try:
            ok, _ = unpin_gateway(gateway_ip)
            if ok:
                removed += 1
        except Exception:  # pragma: no cover - camino de apagado
            try:
                log.exception("Fallo al retirar la ARP fijada de %s durante el apagado", gateway_ip)
            except Exception:
                pass
    return removed


atexit.register(remove_all_pins)


class ArpDefense:
    """Vigila la MAC del gateway y detecta envenenamiento. Guarda la MAC de
    referencia en settings ('arp_baseline_<ip>').

    Dos salvaguardas evitan los falsos positivos mas comunes, sin perder ataques
    reales:

    * **MAC propia.** Si la entrada del gateway apunta a una interfaz de ESTE
      equipo (o a la MAC con la que un bloqueo propio se anuncia como gateway),
      no es un ataque: es nuestro propio envenenamiento o un equipo con cable y
      Wi-Fi en la misma subred. Se informa aparte y nunca dispara alerta.
    * **Confirmacion en varias lecturas.** Una MAC ajena distinta de la
      referencia debe verse en `confirm_reads` lecturas seguidas antes de
      declararla suplantacion. Asi un parpadeo aislado de la tabla ARP (p. ej.
      un failover VRRP/HSRP) no genera una alerta critica; un ataque sostenido
      se confirma en la siguiente ronda. El valor por defecto es 1 (deteccion
      inmediata, comportamiento historico); la aplicacion lo sube a 2.
    """

    def __init__(
        self,
        settings,
        gateway_ip: Optional[str] = None,
        *,
        local_macs_provider: Optional[Callable[[], set[str]]] = None,
        confirm_reads: int = 1,
    ):
        self.settings = settings
        self.gateway_ip = gateway_ip
        self._local_macs_provider = local_macs_provider or local_interface_macs
        self.confirm_reads = max(1, int(confirm_reads))
        # gateway_ip -> (mac_candidata, lecturas_consecutivas)
        self._pending: dict[str, tuple[str, int]] = {}
        self._lock = threading.Lock()

    def _key(self, ip: str) -> str:
        return f"arp_baseline_{ip}"

    def _local_macs(self) -> set[str]:
        try:
            return {m for m in (_norm(x) for x in self._local_macs_provider()) if m}
        except Exception:  # pragma: no cover - el proveedor nunca debe romper la defensa
            log.debug("No se pudieron obtener las MAC locales", exc_info=True)
            return set()

    def set_baseline(self, gateway_ip: str, mac: Optional[str] = None) -> Optional[str]:
        mac = _norm(mac) or _norm(gateway_mac(gateway_ip))
        if mac:
            self.settings.set(self._key(gateway_ip), mac)
            with self._lock:
                self._pending.pop(gateway_ip, None)
        return mac

    # -- redes conocidas --------------------------------------------------------
    # La referencia va por IP del router, y 192.168.1.1 es la de media ciudad: sin
    # recordar las redes ya vistas, volver de casa de un amigo parecia un ataque.
    MAX_REDES, MAX_MIEMBROS = 12, 64

    def _lista(self, key: str) -> list[str]:
        try:
            valor = json.loads(self.settings.get(key) or "[]")
            return [str(x) for x in valor] if isinstance(valor, list) else []
        except (TypeError, ValueError):
            return []

    def known_routers(self, gateway_ip: str) -> list[str]:
        return self._lista(f"arp_known_{gateway_ip}")

    def routers_de_otras_redes(self) -> list[tuple[str, str]]:
        """(ip, MAC) de cada router al que esta PC estuvo conectada alguna vez, el de ahora incluido."""
        pares = {(ip, mac) for ip, mac in self.settings.with_prefix("arp_baseline_").items() if mac}
        pares |= {(ip, mac) for ip in self.settings.with_prefix("arp_known_") for mac in self.known_routers(ip)}
        return sorted(pares)

    def accept_network(self, gateway_ip: str, mac: str) -> None:
        """Da por buena esa MAC como router de OTRA red con la misma IP de router."""
        mac = _norm(mac)
        if not mac:
            return
        previa = self.settings.get(self._key(gateway_ip))
        conocidas = [m for m in (*self.known_routers(gateway_ip), previa, mac) if m]
        unicas = list(dict.fromkeys(reversed(conocidas)))[:self.MAX_REDES]
        self.settings.set(f"arp_known_{gateway_ip}", json.dumps(unicas[::-1]))
        self.set_baseline(gateway_ip, mac)

    def network_name(self, router_mac: str) -> Optional[str]:
        """Nombre del Wi-Fi con el que se vio a ese router por ultima vez."""
        return self.settings.get(f"arp_ssid_{router_mac}") or None

    def remember_name(self, router_mac: str, ssid: Optional[str]) -> None:
        if ssid and ssid != self.network_name(router_mac):
            self.settings.set(f"arp_ssid_{router_mac}", ssid)

    def members(self, router_mac: str) -> list[str]:
        """MAC fijas vistas alguna vez detras de ese router."""
        return self._lista(f"arp_members_{router_mac}")

    def remember_members(self, router_mac: str, macs) -> None:
        previas = self.members(router_mac)
        nuevas = [m for m in sorted({str(m).upper() for m in macs}) if m not in previas]
        if nuevas:
            self.settings.set(f"arp_members_{router_mac}",
                              json.dumps((previas + nuevas)[-self.MAX_MIEMBROS:]))

    def check(self, gateway_ip: str, observe: bool = True) -> dict:
        """Compara la MAC actual del gateway con la de referencia.

        Devuelve siempre {gateway, baseline, current, spoofed, first_run} y
        ademas {current_is_local, self_inflicted, pending_confirmation,
        observations, detail}. Si no hay referencia, la establece con la MAC
        actual (primer arranque), salvo que esa MAC sea propia.

        Con ``observe=False`` la llamada es de SOLO LECTURA: compara y devuelve el
        estado sin avanzar el contador de confirmacion ni fijar la referencia. La
        usa el panel (GET /api/defense), para que abrir Ajustes o pulsar
        "Comprobar ahora" no adelante la confirmacion que dispara la alerta: solo
        las rondas del escaner cuentan para confirmar. [contrato-CO7]
        """
        current = _norm(gateway_mac(gateway_ip))
        local = self._local_macs()
        current_is_local = bool(current) and current in local

        def result(**extra) -> dict:
            base = {
                "gateway": gateway_ip,
                "current_is_local": current_is_local,
                "self_inflicted": False,
                "pending_confirmation": False,
                "observations": 0,
                "detail": "",
            }
            base.update(extra)
            return base

        with self._lock:
            baseline = self.settings.get(self._key(gateway_ip))

            if not baseline:
                # Primer arranque: fijar referencia, pero NUNCA con una MAC propia
                # (seria registrar un bloqueo nuestro como "el router de verdad").
                if current and not current_is_local:
                    if observe:
                        self.settings.set(self._key(gateway_ip), current)
                    baseline = current
                    detail = ""
                elif current_is_local:
                    detail = ("La lectura inicial del gateway es una MAC de este "
                              "equipo; no se fija como referencia.")
                else:
                    detail = "No se pudo leer la MAC del gateway."
                if observe:
                    self._pending.pop(gateway_ip, None)
                return result(baseline=baseline, current=current, spoofed=False,
                              first_run=True, detail=detail)

            # Ya hay referencia.
            if not current or current == baseline:
                if observe:
                    self._pending.pop(gateway_ip, None)
                return result(baseline=baseline, current=current, spoofed=False,
                              first_run=False)

            if current_is_local:
                # Auto-envenenamiento o equipo multi-interfaz: no es un ataque.
                if observe:
                    self._pending.pop(gateway_ip, None)
                return result(
                    baseline=baseline, current=current, spoofed=False, first_run=False,
                    self_inflicted=True,
                    detail=("La MAC del gateway coincide con una interfaz de este "
                            "equipo (bloqueo propio o conexion por cable y Wi-Fi a "
                            "la vez): no es una suplantacion externa."),
                )

            if current in self.known_routers(gateway_ip):
                # Otra de las redes en las que esta PC ya estuvo.
                if observe:
                    self.settings.set(self._key(gateway_ip), current)
                    self._pending.pop(gateway_ip, None)
                return result(baseline=current, current=current, spoofed=False, first_run=False,
                              detail="Esta PC está en otra de sus redes conocidas.")

            # MAC ajena distinta de la referencia: confirmar antes de alertar.
            candidate, count = self._pending.get(gateway_ip, (None, 0))
            if observe:
                count = count + 1 if candidate == current else 1
                self._pending[gateway_ip] = (current, count)
                confirmed = count >= self.confirm_reads
                if confirmed:
                    detail = (f"La MAC del gateway cambio de {baseline} a {current} y se "
                              f"confirmo en {count} lecturas.")
                else:
                    detail = (f"Cambio de MAC del gateway a {current} sin confirmar "
                              f"({count}/{self.confirm_reads} lecturas).")
                return result(
                    baseline=baseline, current=current, spoofed=confirmed, first_run=False,
                    pending_confirmation=not confirmed, observations=count, detail=detail,
                )
            # observe=False: NO se avanza el contador. Se refleja el estado ya
            # alcanzado por las rondas del escaner (si ya confirmaron, se informa),
            # pero esta lectura del panel no suma ni reinicia observaciones.
            if candidate == current:
                confirmed = count >= self.confirm_reads
                observations = count
            else:
                confirmed = False
                observations = 0
            detail = (f"Lectura del panel: la MAC del gateway ({current}) difiere de "
                      f"la referencia ({baseline}); esta consulta no cuenta para la "
                      f"confirmacion.")
            return result(
                baseline=baseline, current=current, spoofed=confirmed, first_run=False,
                pending_confirmation=not confirmed, observations=observations, detail=detail,
            )
