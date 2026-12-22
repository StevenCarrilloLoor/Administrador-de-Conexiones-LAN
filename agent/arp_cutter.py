"""Control activo de acceso a Internet mediante aislamiento ARP en la LAN.

El controlador envenena de forma reversible las entradas ARP entre un dispositivo
y su gateway. Esta tecnica solo afecta IPv4 y solo funciona dentro del mismo
segmento de red. Todas las sesiones conservan los datos necesarios para restaurar
las entradas correctas al quitar una regla o cerrar la aplicacion.
"""
from __future__ import annotations

import atexit
import ipaddress
import logging
import subprocess
import sys
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

from .interfaces import ActiveSubnet, list_active_subnets

log = logging.getLogger("lanmanager.arp_control")

# Red de seguridad: si el proceso termina por cualquier via (cierre desde la
# bandeja, Ctrl+C, cierre de la consola, error fatal), un dispositivo bloqueado
# NO puede quedarse sin internet. Se restauran las entradas ARP de todas las
# sesiones vivas antes de que el interprete destruya los hilos daemon.
_LIVE_CONTROLLERS: "weakref.WeakSet[ArpCutController]" = weakref.WeakSet()


def restore_all_sessions() -> int:
    """Restaura los bloqueos ARP de todos los controladores vivos.

    Devuelve cuantas sesiones se restauraron. Es idempotente (si no queda ninguna
    activa no hace nada) y nunca lanza: se ejecuta en el peor momento posible, el
    apagado del interprete, donde una excepcion dejaria la red a medio restaurar.
    """
    restored = 0
    for controller in list(_LIVE_CONTROLLERS):
        try:
            restored += len(controller.stop_all())
        except Exception:  # pragma: no cover - camino de apagado
            try:
                log.exception("Fallo la restauracion ARP durante el apagado")
            except Exception:
                pass
    return restored


atexit.register(restore_all_sessions)


def normalize_mac(value: str | None) -> str | None:
    if not value:
        return None
    compact = "".join(ch for ch in value if ch.isalnum()).upper()
    if len(compact) != 12 or any(ch not in "0123456789ABCDEF" for ch in compact):
        return None
    return ":".join(compact[i:i + 2] for i in range(0, 12, 2))


class ArpBackend(Protocol):
    """Operaciones de capa 2, separadas para poder probar sin tocar la red real."""

    def resolve_mac(self, ip: str, iface: str, timeout: float = 2.0) -> Optional[str]: ...

    def interface_mac(self, iface: str) -> str: ...

    def send_reply(
        self,
        *,
        iface: str,
        destination_ip: str,
        destination_mac: str,
        claimed_ip: str,
        claimed_mac: str,
    ) -> None: ...


class ScapyArpBackend:
    @staticmethod
    def _parse_windows_neighbor(output: str, ip: str) -> Optional[str]:
        """Extrae una MAC unicast exacta de ``netsh ... show neighbors``.

        En Windows/Npcap algunas tarjetas Wi-Fi pueden enviar la solicitud ARP
        de Scapy pero no entregar la respuesta a la captura. La pila de Windows
        sí conserva el vecino resuelto; se acepta únicamente la fila de la IP
        exacta y una MAC unicast válida.
        """
        for raw_line in (output or "").splitlines():
            fields = raw_line.split()
            if len(fields) < 2 or fields[0] != ip:
                continue
            mac = normalize_mac(fields[1])
            if not mac or mac == "00:00:00:00:00:00":
                return None
            if int(mac.split(":", 1)[0], 16) & 1:
                return None
            return mac
        return None

    def _windows_neighbor_mac(
        self,
        ip: str,
        iface: str,
        *,
        timeout: float,
        prime: bool,
    ) -> Optional[str]:
        if sys.platform != "win32":
            return None
        try:
            from scapy.all import conf

            device = conf.ifaces.dev_from_networkname(iface)
            interface_index = int(device.index)
        except Exception:
            return None

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        def read_neighbor() -> Optional[str]:
            try:
                result = subprocess.run(
                    [
                        "netsh", "interface", "ipv4", "show", "neighbors",
                        f"interface={interface_index}",
                    ],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=max(2.0, timeout + 1.0),
                    creationflags=flags,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            if result.returncode != 0:
                return None
            return self._parse_windows_neighbor(result.stdout, ip)

        mac = read_neighbor()
        if mac is not None or not prime:
            return mac

        # Aunque el dispositivo rechace ICMP, intentar enviarle un ping obliga
        # a Windows a resolver primero su vecino de capa 2.
        try:
            subprocess.run(
                ["ping", "-n", "1", "-w", str(max(250, int(timeout * 1000))), ip],
                capture_output=True,
                timeout=max(2.0, timeout + 1.0),
                creationflags=flags,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        return read_neighbor()

    def resolve_mac(self, ip: str, iface: str, timeout: float = 2.0) -> Optional[str]:
        from scapy.all import ARP, Ether, srp

        # Preferir el vecino que Windows ya verificó. Es especialmente
        # importante en Wi-Fi, donde Npcap puede no devolver respuestas ARP.
        cached = self._windows_neighbor_mac(
            ip, iface, timeout=timeout, prime=False,
        )
        if cached is not None:
            return cached

        answered, _ = srp(
            Ether(dst="ff:ff:ff:ff:ff:ff") / ARP(pdst=ip),
            timeout=timeout,
            retry=1,
            iface=iface,
            verbose=False,
        )
        if answered:
            return normalize_mac(str(answered[0][1].hwsrc))
        return self._windows_neighbor_mac(
            ip, iface, timeout=timeout, prime=True,
        )

    def interface_mac(self, iface: str) -> str:
        from scapy.all import get_if_hwaddr

        mac = normalize_mac(str(get_if_hwaddr(iface)))
        if not mac:
            raise RuntimeError(f"No se pudo obtener la MAC de la interfaz {iface!r}.")
        return mac

    def send_reply(
        self,
        *,
        iface: str,
        destination_ip: str,
        destination_mac: str,
        claimed_ip: str,
        claimed_mac: str,
    ) -> None:
        from scapy.all import ARP, Ether, sendp

        frame = Ether(src=claimed_mac, dst=destination_mac) / ARP(
            op=2,
            pdst=destination_ip,
            hwdst=destination_mac,
            psrc=claimed_ip,
            hwsrc=claimed_mac,
        )
        sendp(frame, iface=iface, verbose=False)


@dataclass
class CutSession:
    target_ip: str
    target_mac: str
    gateway_ip: str
    gateway_mac: str
    local_ip: str
    local_mac: str
    iface: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None
    last_error: Optional[str] = None
    restore_error: Optional[str] = None

    def public(self) -> dict:
        return {
            "target_ip": self.target_ip,
            "target_mac": self.target_mac,
            "gateway_ip": self.gateway_ip,
            "iface": self.iface,
            "last_error": self.last_error,
        }


class ArpCutController:
    """Mantiene y restaura bloqueos ARP identificados por la MAC del objetivo."""

    def __init__(
        self,
        *,
        backend: Optional[ArpBackend] = None,
        subnet_provider: Callable[[], list[ActiveSubnet]] = list_active_subnets,
        interval_seconds: float = 1.5,
        restore_repetitions: int = 5,
        restore_spacing_seconds: float = 0.05,
        sleeper: Callable[[float], None] = time.sleep,
        own_macs_provider: Optional[Callable[[], set[str]]] = None,
        ownership_confirmations: int = 1,
    ):
        self.backend = backend or ScapyArpBackend()
        self.subnet_provider = subnet_provider
        self.interval = max(0.1, float(interval_seconds))
        self.restore_repetitions = max(1, int(restore_repetitions))
        # Separar los envios de la rafaga de restauracion un poco para que no se
        # pierdan en un mismo instante y los switches intermedios tengan tiempo de
        # actualizar su tabla. Acotado: pocas repeticiones * decenas de ms.
        self.restore_spacing = max(0.0, float(restore_spacing_seconds))
        self._sleep = sleeper
        # Proveedor de MAC propias (interfaces locales + bloqueos propios activos).
        # Una lectura ARP que devuelve una de ellas como "nuevo propietario" del
        # objetivo es nuestro propio envenenamiento, no un cambio real: no derriba
        # un bloqueo. Por defecto se consulta a la defensa (local_interface_macs).
        self._own_macs_provider = own_macs_provider
        # Un cambio de propietario de la IP (MAC ajena distinta de la esperada) debe
        # verse en varias lecturas consecutivas antes de cancelar un bloqueo, como
        # hace ArpDefense; asi una lectura intermitente de Wi-Fi no lo derriba.
        self.ownership_confirmations = max(1, int(ownership_confirmations))
        self._ownership_pending: dict[str, tuple[str, int]] = {}
        self._sessions: dict[str, CutSession] = {}
        self._lock = threading.RLock()
        # Alta en el registro global para la restauracion de emergencia al salir.
        _LIVE_CONTROLLERS.add(self)

    def _own_macs(self) -> set[str]:
        """MAC que pertenecen a ESTE equipo (interfaces + bloqueos propios activos).

        Ver una de ellas al resolver el objetivo es el efecto de nuestro propio
        envenenamiento (nos anunciamos como gateway y como el objetivo con la MAC
        local) o un equipo con cable y Wi-Fi: nunca un cambio real de propietario.
        """
        macs: set[str] = set()
        if self._own_macs_provider is not None:
            try:
                macs |= {m for m in (normalize_mac(x) for x in self._own_macs_provider()) if m}
            except Exception:  # pragma: no cover - el proveedor no debe romper el control
                pass
        else:
            try:
                from agent.arp_defense import local_interface_macs
                macs |= {m for m in (normalize_mac(x) for x in local_interface_macs()) if m}
            except Exception:  # pragma: no cover - defensivo (Scapy ausente en CI)
                pass
        with self._lock:
            for session in self._sessions.values():
                if session.local_mac:
                    macs.add(session.local_mac)
        return macs

    def _context_for(self, target_ip: str) -> ActiveSubnet:
        try:
            target = ipaddress.IPv4Address(target_ip)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"IPv4 objetivo invalida: {target_ip!r}") from exc

        for subnet in self.subnet_provider():
            try:
                if target in ipaddress.IPv4Network(subnet.cidr, strict=False):
                    if not subnet.gateway:
                        raise ValueError(f"La interfaz {subnet.iface} no tiene gateway IPv4.")
                    if target_ip == subnet.local_ip:
                        raise ValueError("No se puede bloquear la propia computadora.")
                    if target_ip == subnet.gateway:
                        raise ValueError("No se puede bloquear el router/gateway.")
                    return subnet
            except ValueError:
                raise
            except Exception:
                continue
        raise ValueError(f"{target_ip} no pertenece a una LAN fisica activa de esta computadora.")

    def start(self, target_ip: str, target_mac: str | None = None) -> dict:
        try:
            context = self._context_for(target_ip)
            expected_mac = normalize_mac(target_mac)

            # [control-CO1] Corto-circuito ANTES de resolver por red: una sesion ya
            # viva para esta MAC esperada y esta IP es la verdad y NO se vuelve a
            # resolver. Re-resolver en cada reconciliacion (cada 5 s) era el origen
            # del defecto: una lectura ARP intermitente que devolvia None o una MAC
            # propia derribaba un bloqueo sano y el equipo recuperaba internet a
            # rafagas. Una sesion activa solo se derriba al quitar la regla o cerrar.
            if expected_mac is not None:
                with self._lock:
                    existing = self._sessions.get(expected_mac)
                if existing and existing.target_ip == target_ip and not existing.stop_event.is_set():
                    self._ownership_pending.pop(expected_mac, None)
                    return {
                        "status": "already_active",
                        "message": f"El bloqueo de {target_ip} ya estaba activo.",
                        "session": existing.public(),
                    }

            resolved_mac = normalize_mac(self.backend.resolve_mac(target_ip, context.iface))
            if resolved_mac is None:
                raise RuntimeError(f"No se pudo resolver la MAC de {target_ip}.")
            if expected_mac is not None and resolved_mac != expected_mac:
                if resolved_mac in self._own_macs():
                    # [control-CO1] La lectura devolvio una MAC PROPIA (interfaz de
                    # este equipo o la MAC con la que un bloqueo propio se anuncia
                    # como gateway). Es nuestro propio envenenamiento, no un cambio
                    # de propietario: se mantiene la MAC esperada y NO se cancela.
                    self._ownership_pending.pop(expected_mac, None)
                else:
                    # MAC ajena distinta de la esperada: puede ser un cambio real de
                    # propietario de la IP, pero una sola lectura no basta (en Wi-Fi
                    # la resolucion es intermitente). Se exige verla en varias
                    # lecturas consecutivas antes de cancelar el bloqueo.
                    candidate, count = self._ownership_pending.get(expected_mac, (None, 0))
                    count = count + 1 if candidate == resolved_mac else 1
                    self._ownership_pending[expected_mac] = (resolved_mac, count)
                    if count < self.ownership_confirmations:
                        raise RuntimeError(
                            f"La IP {target_ip} se vio con {resolved_mac}, distinta de "
                            f"{expected_mac}; sin confirmar ({count}/{self.ownership_confirmations})."
                        )
                    # Confirmado: la IP cambio de propietario. Detener la sesion
                    # anterior antes de informar el conflicto para no afectar al
                    # nuevo equipo.
                    self._ownership_pending.pop(expected_mac, None)
                    self.stop(target_mac=expected_mac)
                    raise RuntimeError(
                        f"La IP {target_ip} ahora pertenece a {resolved_mac}, no a {expected_mac}; "
                        "se canceló el bloqueo para no afectar a otro equipo."
                    )
            elif expected_mac is not None:
                self._ownership_pending.pop(expected_mac, None)
            mac = expected_mac or resolved_mac

            with self._lock:
                existing = self._sessions.get(mac)
            if existing and existing.target_ip == target_ip and not existing.stop_event.is_set():
                return {
                    "status": "already_active",
                    "message": f"El bloqueo de {target_ip} ya estaba activo.",
                    "session": existing.public(),
                }
            if existing:
                stopped = self.stop(target_mac=mac)
                if stopped["status"] == "error":
                    return stopped

            gateway_mac = self.backend.resolve_mac(str(context.gateway), context.iface)
            if gateway_mac is None:
                raise RuntimeError(f"No se pudo resolver la MAC del gateway {context.gateway}.")
            local_mac = normalize_mac(self.backend.interface_mac(context.iface))
            if local_mac is None:
                raise RuntimeError(f"No se pudo resolver la MAC local de {context.iface}.")

            session = CutSession(
                target_ip=target_ip,
                target_mac=mac,
                gateway_ip=str(context.gateway),
                gateway_mac=gateway_mac,
                local_ip=context.local_ip,
                local_mac=local_mac,
                iface=context.iface,
            )

            # El primer envio es sincrono: solo informamos exito si Scapy pudo enviar.
            # Si falla a mitad (por ejemplo, despues de modificar solo al objetivo),
            # restauramos ambos extremos antes de devolver el error.
            try:
                self._poison_once(session)
            except Exception:
                try:
                    self._restore(session)
                except Exception:
                    log.exception(
                        "Tambien fallo la restauracion tras un inicio parcial para %s",
                        target_ip,
                    )
                raise
            thread = threading.Thread(
                target=self._poison_loop,
                args=(session,),
                name=f"arp-block-{mac.replace(':', '')}",
                daemon=True,
            )
            session.thread = thread
            with self._lock:
                self._sessions[mac] = session
            try:
                thread.start()
            except Exception:
                with self._lock:
                    if self._sessions.get(mac) is session:
                        self._sessions.pop(mac, None)
                try:
                    self._restore(session)
                except Exception:
                    log.exception(
                        "Fallo la restauracion despues de no poder iniciar el hilo para %s",
                        target_ip,
                    )
                raise
            log.info(
                "Bloqueo ARP iniciado: objetivo=%s/%s gateway=%s interfaz=%s",
                target_ip, mac, context.gateway, context.iface,
            )
            return {
                "status": "active",
                "message": f"Bloqueo IPv4 activo para {target_ip}.",
                "session": session.public(),
            }
        except Exception as exc:
            if self._red_presente(target_ip):
                log.exception("No se pudo iniciar el bloqueo ARP de %s", target_ip)
            else:
                # [H2] La red o la interfaz ya no esta activa (p. ej. la Wi-Fi se
                # reasocia): negarse es lo correcto, no un fallo. Se registra sin
                # traza y sin ERROR para no ensuciar el registro.
                log.info("No se inicia el bloqueo de %s: su red ya no esta activa (%s)",
                         target_ip, exc)
            return {"status": "error", "message": str(exc)}

    def _red_presente(self, target_ip: str) -> bool:
        """Si la IP objetivo sigue dentro de una LAN fisica activa de esta PC.

        Un fallo con la red ausente es esperado (ver [H2]); uno con la red
        presente es un problema de verdad. Reutiliza la misma comprobacion que
        decide si se puede bloquear.
        """
        try:
            self._context_for(target_ip)
            return True
        except Exception:
            return False

    def _poison_once(self, session: CutSession) -> None:
        # El objetivo cree que el gateway esta en la MAC de esta computadora.
        self.backend.send_reply(
            iface=session.iface,
            destination_ip=session.target_ip,
            destination_mac=session.target_mac,
            claimed_ip=session.gateway_ip,
            claimed_mac=session.local_mac,
        )
        # El gateway cree que el objetivo esta en la MAC de esta computadora.
        self.backend.send_reply(
            iface=session.iface,
            destination_ip=session.gateway_ip,
            destination_mac=session.gateway_mac,
            claimed_ip=session.target_ip,
            claimed_mac=session.local_mac,
        )

    def _poison_loop(self, session: CutSession) -> None:
        try:
            while not session.stop_event.wait(self.interval):
                try:
                    self._poison_once(session)
                    session.last_error = None
                except Exception as exc:
                    session.last_error = str(exc)
                    if self._red_presente(session.target_ip):
                        log.exception("Fallo al mantener el bloqueo ARP de %s", session.target_ip)
                    else:
                        # [H2] La red se fue mientras se mantenia el bloqueo: no es
                        # un fallo. El bucle sigue y se reanuda cuando vuelva.
                        log.info("Se pausa el bloqueo de %s: su red ya no esta activa (%s)",
                                 session.target_ip, exc)
        finally:
            try:
                self._restore(session)
            except Exception as exc:
                session.restore_error = str(exc)
                log.exception("Fallo al restaurar ARP para %s", session.target_ip)
            finally:
                with self._lock:
                    if self._sessions.get(session.target_mac) is session:
                        self._sessions.pop(session.target_mac, None)

    def _restore(self, session: CutSession) -> None:
        # Los dos anuncios correctivos: el objetivo vuelve a apuntar al gateway
        # real y el gateway vuelve a apuntar al objetivo real.
        sides = (
            dict(
                iface=session.iface,
                destination_ip=session.target_ip,
                destination_mac=session.target_mac,
                claimed_ip=session.gateway_ip,
                claimed_mac=session.gateway_mac,
            ),
            dict(
                iface=session.iface,
                destination_ip=session.gateway_ip,
                destination_mac=session.gateway_mac,
                claimed_ip=session.target_ip,
                claimed_mac=session.target_mac,
            ),
        )
        attempted = 0
        failed = 0
        last_exc: Optional[BaseException] = None
        for repetition in range(self.restore_repetitions):
            for side in sides:
                attempted += 1
                try:
                    self.backend.send_reply(**side)
                except Exception as exc:
                    # Un envio que falla NO debe abortar el resto de la rafaga: lo
                    # importante es que la entrada correcta se reanuncie al menos
                    # una vez por ambos lados.
                    failed += 1
                    last_exc = exc
                    log.warning(
                        "Fallo un envio de restauracion ARP para %s (%d/%d): %s",
                        session.target_ip, attempted, self.restore_repetitions * 2, exc,
                    )
            if repetition < self.restore_repetitions - 1 and self.restore_spacing > 0:
                self._sleep(self.restore_spacing)
        # Solo es un fallo real de restauracion si NINGUN envio salio: con al menos
        # uno, la red del dispositivo ya quedo restaurada.
        if attempted and failed == attempted and last_exc is not None:
            raise last_exc

    def stop(self, *, target_mac: str | None = None, target_ip: str | None = None) -> dict:
        mac = normalize_mac(target_mac)
        with self._lock:
            session = self._sessions.get(mac) if mac else next(
                (s for s in self._sessions.values() if s.target_ip == target_ip), None
            )
        if session is None:
            return {"status": "not_active", "message": "El bloqueo ya estaba desactivado."}

        session.stop_event.set()
        if session.thread and session.thread is not threading.current_thread():
            session.thread.join(timeout=max(5.0, self.interval + 3.0))
            if session.thread.is_alive():
                return {
                    "status": "error",
                    "message": f"El hilo de bloqueo de {session.target_ip} no se detuvo a tiempo.",
                }
        if session.restore_error:
            return {"status": "error", "message": session.restore_error}
        log.info("Bloqueo ARP retirado y red restaurada: %s", session.target_ip)
        return {"status": "restored", "message": f"Conexion restaurada para {session.target_ip}."}

    def stop_all(self) -> list[dict]:
        with self._lock:
            targets = list(self._sessions)
        return [self.stop(target_mac=mac) for mac in targets]

    def active_targets(self) -> dict[str, dict]:
        with self._lock:
            return {
                mac: session.public()
                for mac, session in self._sessions.items()
                if not session.stop_event.is_set()
            }

    def claimed_local_macs(self) -> set[str]:
        """MACs locales que este controlador usa ahora mismo para envenenar.

        Mientras hay un bloqueo activo esta computadora se anuncia como gateway
        (y como el objetivo) usando la MAC de su propia interfaz. La defensa
        anti-spoofing las excluye: ver una MAC propia en la entrada del gateway
        es el efecto de un bloqueo nuestro, nunca un atacante externo.
        """
        with self._lock:
            return {
                session.local_mac
                for session in self._sessions.values()
                if session.local_mac and not session.stop_event.is_set()
            }


# Compatibilidad para integraciones antiguas. La aplicacion usa una instancia propia.
_default_controller = ArpCutController()


def toggle_cut(target_ip: str, action: bool, target_mac: str | None = None) -> dict:
    if action:
        return _default_controller.start(target_ip, target_mac)
    return _default_controller.stop(target_mac=target_mac, target_ip=target_ip)


def stop_all() -> list[dict]:
    return _default_controller.stop_all()


def all_claimed_local_macs() -> set[str]:
    """Union de las MAC locales en uso por CUALQUIER bloqueo activo del proceso.

    La defensa anti-spoofing la consulta para no confundir el envenenamiento
    propio (nos anunciamos como gateway con nuestra MAC) con un ataque externo.
    """
    macs: set[str] = set()
    for controller in list(_LIVE_CONTROLLERS):
        try:
            macs |= controller.claimed_local_macs()
        except Exception:  # pragma: no cover - defensivo; nunca debe romper la defensa
            pass
    return macs
