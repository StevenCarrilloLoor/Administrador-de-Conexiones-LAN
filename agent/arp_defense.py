"""Defensa propia anti-ARP-spoofing (Fase 3) — PURAMENTE DEFENSIVA.

Monitorea la entrada ARP del gateway EN ESTE equipo. Si la MAC del gateway cambia
de forma inesperada (sintoma de que alguien intenta envenenar tu tabla ARP para
hacerte man-in-the-middle), lo detecta, alerta y —si se pide— fija la entrada ARP
local de forma estatica para protegerte.

No envia paquetes forjados ni ataca a nadie: solo lee/escribe la tabla ARP de tu
propia maquina (`arp -a` / `arp -s`) y observa la red.
"""
from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("lanmanager.arp_defense")

_ARP_LINE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9A-Fa-f]{2}(?:[-:][0-9A-Fa-f]{2}){5})")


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


def read_arp_table() -> dict[str, str]:
    """Lee la tabla ARP local (`arp -a`). Devuelve {ip: MAC_normalizada}."""
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10)
        table: dict[str, str] = {}
        for line in out.stdout.splitlines():
            m = _ARP_LINE.search(line)
            if m:
                ip = m.group(1)
                mac = m.group(2).replace("-", ":").upper()
                table[ip] = mac
        return table
    except Exception as exc:
        log.warning("No se pudo leer la tabla ARP: %s", exc)
        return {}


def gateway_mac(gateway_ip: str) -> Optional[str]:
    return read_arp_table().get(gateway_ip)


def pin_gateway(gateway_ip: str, mac: str) -> tuple[bool, str]:
    """Fija una entrada ARP estatica local para el gateway (requiere admin)."""
    try:
        mac_dash = mac.replace(":", "-").lower()
        subprocess.run(["arp", "-s", gateway_ip, mac_dash],
                       capture_output=True, text=True, timeout=10, check=True)
        return True, f"ARP fijada: {gateway_ip} -> {mac}"
    except Exception as exc:
        return False, str(exc)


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

    def check(self, gateway_ip: str) -> dict:
        """Compara la MAC actual del gateway con la de referencia.

        Devuelve siempre {gateway, baseline, current, spoofed, first_run} y
        ademas {current_is_local, self_inflicted, pending_confirmation,
        observations, detail}. Si no hay referencia, la establece con la MAC
        actual (primer arranque), salvo que esa MAC sea propia.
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
                    self.settings.set(self._key(gateway_ip), current)
                    baseline = current
                    detail = ""
                elif current_is_local:
                    detail = ("La lectura inicial del gateway es una MAC de este "
                              "equipo; no se fija como referencia.")
                else:
                    detail = "No se pudo leer la MAC del gateway."
                self._pending.pop(gateway_ip, None)
                return result(baseline=baseline, current=current, spoofed=False,
                              first_run=True, detail=detail)

            # Ya hay referencia.
            if not current or current == baseline:
                self._pending.pop(gateway_ip, None)
                return result(baseline=baseline, current=current, spoofed=False,
                              first_run=False)

            if current_is_local:
                # Auto-envenenamiento o equipo multi-interfaz: no es un ataque.
                self._pending.pop(gateway_ip, None)
                return result(
                    baseline=baseline, current=current, spoofed=False, first_run=False,
                    self_inflicted=True,
                    detail=("La MAC del gateway coincide con una interfaz de este "
                            "equipo (bloqueo propio o conexion por cable y Wi-Fi a "
                            "la vez): no es una suplantacion externa."),
                )

            # MAC ajena distinta de la referencia: confirmar antes de alertar.
            candidate, count = self._pending.get(gateway_ip, (None, 0))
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
