"""Servicio de escaneo periodico.

Orquesta el ciclo: descubrir -> persistir (upsert) -> calcular diferencias
(altas/bajas/cambios de IP) -> generar eventos y alertas -> aplicar reglas ->
notificar en vivo.
"""
from __future__ import annotations

import ipaddress
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional

from apscheduler.schedulers.background import BackgroundScheduler

from db.database import Database
from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DeviceRepository,
    parse_iso,
)

from .discovery import DiscoveredDevice, discover
from .interfaces import list_active_subnets

log = logging.getLogger("lanmanager.scanner")

BroadcastFn = Callable[[dict], None]


class _BatchDatabase:
    """Sustituto de ``Database`` que agrupa un lote en UNA transaccion.

    Los repositorios solo usan ``db.connect()``. Con la base normal cada llamada
    abre una conexion y hace su propio commit, y en Windows cerrar una conexion
    que escribio cuesta ~5 ms: el ciclo de escaneo de 96 equipos abria 97
    conexiones y tardaba ~1 s solo en persistir. Aqui todas las operaciones del
    lote comparten la conexion y cada una es un SAVEPOINT: si una falla se
    deshace solo ella (la misma atomicidad por operacion de antes) y el resto
    del lote sigue adelante. [rendimiento]
    """

    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection
        self._depth = 0

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self._depth += 1
        name = f"lote_{self._depth}"
        self._connection.execute(f"SAVEPOINT {name}")
        try:
            yield self._connection
        except BaseException:
            try:
                self._connection.execute(f"ROLLBACK TO {name}")
                self._connection.execute(f"RELEASE {name}")
            except sqlite3.Error:
                # La transaccion ya no existe (SQLite la aborto entera): el
                # error original es el que hay que propagar, no este.
                pass
            raise
        else:
            self._connection.execute(f"RELEASE {name}")
        finally:
            self._depth -= 1


@dataclass
class _Batch:
    connection: sqlite3.Connection
    devices: DeviceRepository
    events: ConnectionEventRepository
    alerts: AlertRepository


@dataclass
class _Cycle:
    """Estado de UN ciclo de escaneo mientras se persiste."""
    now: datetime
    summary: dict
    # Avisos pendientes: salen DESPUES del commit (ver _do_scan).
    notifications: list = field(default_factory=list)
    # Subredes en fase de inventario inicial y altas acumuladas en cada una.
    inventory: dict = field(default_factory=dict)
    inventory_new: dict = field(default_factory=dict)
    inventory_state: dict = field(default_factory=dict)


# Una subred entra en "inventario inicial" la primera vez que se escanea y sigue
# en esa fase mientras todos sus equipos conocidos se hayan visto por primera vez
# hace menos de este plazo. Cubre los barridos iniciales incompletos: el primer
# ARP de una red recien unida rara vez contesta todo el mundo a la primera.
INVENTORY_WINDOW = timedelta(minutes=5)


class ScannerService:
    def __init__(
        self,
        db: Database,
        interval_seconds: int = 30,
        broadcast: Optional[BroadcastFn] = None,
        scan_timeout: float = 3.0,
        retention_days: int = 30,
        notifier=None,
        defense=None,
        rule_enforcer=None,
        identity_service=None,
        health_service=None,
        online_ttl: int = 90,
        metrics_retention_days: int = 7,
        health_interval: int = 60,
        routed_presence=None,
    ):
        self.db = db
        self.interval = max(5, int(interval_seconds))
        self.broadcast = broadcast
        self.scan_timeout = scan_timeout
        self.retention_days = max(1, int(retention_days))
        self.metrics_retention_days = max(1, int(metrics_retention_days))
        self.health_interval = max(15, int(health_interval))
        self.routed_presence = routed_presence
        self.notifier = notifier
        self.defense = defense
        self.rule_enforcer = rule_enforcer
        self.identity_service = identity_service
        self.health_service = health_service
        self.online_ttl = max(0, int(online_ttl))

        self.devices = DeviceRepository(db)
        self.events = ConnectionEventRepository(db)
        self.alerts = AlertRepository(db)

        self._online_macs: set[str] = set()
        self._baseline_loaded = False
        self._reconciliation: dict = {}
        # Alerta resumen del inventario inicial de cada subred: {cidr: (id, total, privadas)}.
        self._inventory_alerts: dict[str, tuple[int, int, int]] = {}
        self._lock = threading.Lock()
        self._scheduler: Optional[BackgroundScheduler] = None
        self._last_scan_at: Optional[datetime] = None
        self._last_error: Optional[str] = None
        self._scanning = False
        # Gateways que ya dispararon una alerta en el episodio actual. Evita una
        # alerta idéntica cada dos minutos mientras la tabla ARP siga alterada.
        self._spoofed_gateways: set[str] = set()

    # -- ciclo de vida -------------------------------------------------------
    def start(self, *, scan_enabled: bool = True) -> None:
        if self._scheduler is not None:
            return
        self._load_online_baseline()
        if self.routed_presence is not None:
            # Debe ocurrir antes del primer escaneo inmediato: las sondas TCP
            # necesitan que Windows conozca el siguiente salto de la red remota.
            self.routed_presence.start()
        self._scheduler = BackgroundScheduler(daemon=True)
        if scan_enabled:
            self._scheduler.add_job(
                self.scan_once, "interval", seconds=self.interval,
                id="periodic_scan", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc),
            )
        # Cada 6 h en vez de 24: las metricas de salud entran a razon de una fila
        # por equipo y por minuto, asi que esperar un dia entero dejaba crecer la
        # base mucho mas de lo necesario entre purgas. [retencion]
        self._scheduler.add_job(
            self.prune_now, "interval", hours=6,
            id="retention_prune", max_instances=1, coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        if self.defense is not None:
            self._scheduler.add_job(
                self.defense_check, "interval", minutes=2,
                id="defense_check", max_instances=1, coalesce=True,
            )
        if self.rule_enforcer is not None:
            self._scheduler.add_job(
                self.enforce_rules, "interval", seconds=5,
                id="rule_enforcement", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc),
            )
        if self.health_service is not None:
            self._scheduler.add_job(
                self.refresh_health, "interval", seconds=self.health_interval,
                id="device_health", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=4),
            )
        if self.identity_service is not None:
            self._scheduler.add_job(
                self.identify_devices, "interval", minutes=15,
                id="device_identity", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=8),
            )
        self._scheduler.start()
        log.info(
            "ScannerService iniciado (escaneo_automatico=%s, intervalo=%ss, retencion=%sd)",
            scan_enabled, self.interval, self.retention_days,
        )

    def prune_now(self) -> dict:
        try:
            ev = self.events.prune_older_than(self.retention_days)
            al = self.alerts.prune_older_than(self.retention_days)
            al += self.alerts.prune_excess()
            metrics = (
                self.health_service.metrics.prune_older_than(self.metrics_retention_days)
                if self.health_service else 0
            )
            # VACUUM reescribe la base entera con un bloqueo exclusivo: solo vale la
            # pena cuando hay espacio real que recuperar, no tras borrar unas filas.
            compacted = self.db.maybe_vacuum() if (ev or al or metrics) else False
            log.info(
                "Retencion: %d eventos, %d alertas y %d metricas purgados (compactado=%s)",
                ev, al, metrics, compacted,
            )
            return {"events_pruned": ev, "alerts_pruned": al,
                    "metrics_pruned": metrics, "compacted": compacted}
        except Exception as exc:
            log.exception("Fallo en la purga de retencion: %s", exc)
            return {"error": str(exc)}

    @contextmanager
    def _batch(self) -> Iterator[_Batch]:
        """Repositorios que escriben todos en una sola transaccion.

        ``BEGIN IMMEDIATE`` toma el bloqueo de escritura al empezar: un lote que
        empieza leyendo y luego escribe podria recibir SQLITE_BUSY sin esperar
        (el busy_timeout no aplica al promocionar una lectura en WAL). El
        bloqueo dura lo que tarda el lote en memoria (milisegundos): la red ya
        se consulto antes de abrirlo.
        """
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            batch_db = _BatchDatabase(connection)
            yield _Batch(
                connection=connection,
                devices=DeviceRepository(batch_db),
                events=ConnectionEventRepository(batch_db),
                alerts=AlertRepository(batch_db),
            )

    def _notify(self, title: str, message: str) -> None:
        if self.notifier is not None:
            try:
                self.notifier.notify(title, message)
            except Exception:
                log.exception("Fallo al enviar notificacion")

    def defense_check(self) -> dict:
        if self.defense is None:
            return {}
        try:
            gateways = list(dict.fromkeys(
                str(subnet.gateway)
                for subnet in list_active_subnets()
                if subnet.gateway
            ))
            if not gateways:
                return {}
            results = []
            for gateway in gateways:
                result = self.defense.check(gateway)
                results.append(result)
                if result.get("spoofed") and gateway not in self._spoofed_gateways:
                    msg = (
                        f"Posible ARP spoofing del gateway {gateway}: la MAC cambio "
                        f"de {result.get('baseline')} a {result.get('current')}."
                    )
                    self.alerts.add("arp_spoof_detected", msg, severity="critical")
                    self._notify("ALERTA de seguridad", msg)
                    log.warning(msg)
                    self._spoofed_gateways.add(gateway)
                elif not result.get("spoofed"):
                    self._spoofed_gateways.discard(gateway)
            # Conserva los campos históricos para clientes que esperaban un solo
            # gateway y añade el detalle completo para equipos con cable + Wi-Fi.
            response = dict(results[0])
            response["spoofed"] = any(item.get("spoofed") for item in results)
            response["gateways"] = results
            return response
        except Exception as exc:
            log.exception("Fallo en defense_check: %s", exc)
            return {"error": str(exc)}

    def stop(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
        if self.rule_enforcer is not None:
            self.rule_enforcer.stop_all()
        if self.routed_presence is not None:
            self.routed_presence.stop()
        log.info("ScannerService detenido")

    def enforce_rules(self) -> dict:
        if self.rule_enforcer is None:
            return {}
        try:
            return self.rule_enforcer.reconcile()
        except Exception as exc:
            log.exception("Fallo al reconciliar reglas de control: %s", exc)
            return {"status": "error", "message": str(exc)}

    def refresh_health(self) -> dict:
        if self.health_service is None:
            return {}
        return self.health_service.refresh()

    def identify_devices(self, device_ids=None) -> dict:
        if self.identity_service is None:
            return {}
        return self.identity_service.refresh(device_ids)

    @property
    def status(self) -> dict:
        result = {
            "interval_seconds": self.interval,
            "last_scan_at": self._last_scan_at.isoformat() if self._last_scan_at else None,
            "online_count": len(self._online_macs),
            "last_error": self._last_error,
            "scanning": self._scanning,
            "startup_reconciliation": dict(self._reconciliation),
        }
        if self.routed_presence is not None:
            result["routed_presence"] = self.routed_presence.status
        return result

    # -- escaneo -------------------------------------------------------------
    def scan_once(self) -> dict:
        with self._lock:
            if self._scanning:
                return {"skipped": True, "reason": "escaneo en curso"}
            self._scanning = True
        try:
            scan_result = self._do_scan()
            # Reaplica inmediatamente si el objetivo obtuvo una IP nueva.
            self.enforce_rules()
            changed = [item["id"] for key in ("new", "reconnected", "ip_changed")
                       for item in scan_result.get(key, []) if item.get("id") is not None]
            if changed and self.identity_service is not None and self._scheduler is not None:
                self._scheduler.add_job(
                    self.identify_devices, "date",
                    run_date=datetime.now(timezone.utc) + timedelta(seconds=1),
                    args=[sorted(set(changed))], id="identity_after_scan",
                    replace_existing=True, max_instances=1,
                )
            return scan_result
        except Exception as exc:  
            self._last_error = str(exc)
            log.exception("Fallo en scan_once: %s", exc)
            return {"error": str(exc)}
        finally:
            self._scanning = False

    def _do_scan(self) -> dict:
        subnets = list_active_subnets()
        known_rows = self.devices.all()
        discovered: list[DiscoveredDevice] = discover(
            subnets=subnets, timeout=self.scan_timeout
        )
        if self.routed_presence is not None:
            # Una red enrutada no publica las MAC de sus clientes en la WAN.
            # Solo refrescamos filas cuya MAC ya se obtuvo en un escaneo local
            # anterior y preferimos siempre una observacion ARP local real.
            local_macs = {item.mac for item in discovered}
            for item in self.routed_presence.probe_known(known_rows):
                if item.mac not in local_macs:
                    discovered.append(item)
                    local_macs.add(item.mac)
        now = datetime.now(timezone.utc)
        self._load_online_baseline(now)
        previous_by_mac = {str(row["mac"]): row for row in known_rows}

        current_macs = {d.mac for d in discovered}
        summary = {
            "new": [], "reconnected": [], "disconnected": [],
            "ip_changed": [], "online_count": 0, "failed": 0,
            "scanned_subnets": [s.as_dict() for s in subnets] + (
                self.routed_presence.status.get("routes", [])
                if self.routed_presence is not None else []
            ),
            "timestamp": now.isoformat(),
        }
        # Las notificaciones salen DESPUES del commit: un aviso de algo que luego
        # se deshizo por un fallo de la base seria una mentira, y enviar por red
        # dentro de la transaccion retendria el bloqueo de escritura.
        cycle = _Cycle(now=now, summary=summary,
                       inventory=self._inventory_networks(subnets, known_rows, now))
        notifications = cycle.notifications
        confirmed_online = set(current_macs)

        with self._batch() as batch:
            for d in discovered:
                try:
                    self._persist_seen(batch, d, cycle)
                except Exception:
                    # Un equipo con datos inesperados no puede tumbar el ciclo
                    # entero: su SAVEPOINT ya se deshizo y los demas siguen.
                    # Su estado de presencia se queda como estaba.
                    summary["failed"] += 1
                    if d.mac not in self._online_macs:
                        confirmed_online.discard(d.mac)
                    log.exception("No se pudo registrar %s (%s)", d.mac, d.ip)
            self._record_inventory(batch, cycle)

            # Bajas confirmadas: una sola respuesta perdida no corta la sesion. Se
            # conserva como online hasta superar el mismo TTL que usa la API/UI.
            gone = self._online_macs - current_macs
            for mac in gone:
                try:
                    dev = previous_by_mac.get(mac) or batch.devices.get_by_mac(mac)
                    if dev:
                        last_seen = parse_iso(dev.get("last_seen"))
                        age = (now - last_seen).total_seconds() if last_seen else float("inf")
                        if age <= self.online_ttl:
                            confirmed_online.add(mac)
                            continue
                        self._persist_gone(batch, dev, mac, cycle)
                except Exception:
                    # Si no se pudo registrar la baja, sigue en linea para
                    # reintentarlo en el proximo ciclo en vez de perderla.
                    summary["failed"] += 1
                    confirmed_online.add(mac)
                    log.exception("No se pudo registrar la baja de %s", mac)

        # El estado en memoria solo avanza si la transaccion llego a confirmarse.
        self._inventory_alerts = {
            cidr: state
            for cidr, state in {**self._inventory_alerts, **cycle.inventory_state}.items()
            if cidr in cycle.inventory
        }
        self._online_macs = confirmed_online
        self._last_scan_at = now
        self._last_error = None
        summary["online_count"] = len(confirmed_online)
        for title, message in notifications:
            self._notify(title, message)

        log.info(
            "Escaneo: %d en linea (nuevos=%d, reconectados=%d, bajas=%d, ip_cambiada=%d)",
            len(confirmed_online), len(summary["new"]), len(summary["reconnected"]),
            len(summary["disconnected"]), len(summary["ip_changed"]),
        )

        if self.broadcast:
            try:
                self.broadcast({"type": "scan", "data": summary})
            except Exception:
                log.exception("Fallo al difundir el resultado del escaneo")

        return summary

    @staticmethod
    def _inventory_networks(subnets, known_rows: list[dict], now: datetime) -> dict:
        """Subredes locales en fase de inventario inicial.

        Al arrancar por primera vez, o cuando la PC se une a una red nueva, TODOS
        los equipos son "nuevos": en la base real el primer escaneo genero 26
        alertas de una vez y el primer escaneo de 192.168.0.x otras 15 (45 de las
        96 alertas new_device caen en el primer minuto de cada red). Una alerta
        por equipo ahi no avisa de nada: es el inventario. Una subred esta en
        esta fase si no tiene equipos conocidos o si todos se vieron por primera
        vez hace menos de INVENTORY_WINDOW.
        """
        networks = {}
        for subnet in subnets or ():
            try:
                networks[str(subnet.cidr)] = ipaddress.ip_network(str(subnet.cidr), strict=False)
            except (AttributeError, ValueError):
                continue
        if not networks:
            return {}
        oldest: dict[str, datetime] = {}
        for row in known_rows:
            try:
                address = ipaddress.ip_address(str(row.get("ip")))
            except ValueError:
                continue
            first_seen = parse_iso(row.get("first_seen")) or now - INVENTORY_WINDOW
            for cidr, network in networks.items():
                if address in network and (cidr not in oldest or first_seen < oldest[cidr]):
                    oldest[cidr] = first_seen
        return {
            cidr: network for cidr, network in networks.items()
            if cidr not in oldest or now - oldest[cidr] < INVENTORY_WINDOW
        }

    @staticmethod
    def _inventory_cidr(cycle: _Cycle, ip: Optional[str]) -> Optional[str]:
        if not cycle.inventory or not ip:
            return None
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return None
        return next((cidr for cidr, network in cycle.inventory.items()
                     if address in network), None)

    def _record_inventory(self, batch: _Batch, cycle: _Cycle) -> None:
        """Una alerta informativa por subred inventariada, sin notificacion push.

        Si el inventario de la misma red continua en ciclos siguientes (barrido
        inicial incompleto), se actualiza el texto de esa misma alerta en vez de
        crear otra: una red nueva = una alerta.
        """
        for cidr, items in cycle.inventory_new.items():
            previous_id, previous_total, previous_private = self._inventory_alerts.get(
                cidr, (None, 0, 0))
            total = previous_total + len(items)
            private = previous_private + sum(1 for item in items if item["random_mac"])
            message = (
                f"Inventario inicial de {cidr}: {total} equipo(s)"
                + (f", {private} con MAC privada" if private else "")
                + ". No se avisa uno por uno; los equipos que aparezcan a partir de "
                "ahora si generaran su propia alerta."
            )
            alert_id = None
            if previous_id is not None:
                updated = batch.connection.execute(
                    "UPDATE alerts SET message = ?, timestamp = ? WHERE id = ?",
                    (message, cycle.now.isoformat(), previous_id),
                ).rowcount
                alert_id = previous_id if updated else None
            if alert_id is None:
                alert_id = batch.alerts.add("new_device", message, severity="info",
                                            ts=cycle.now)
            # Se aplica a memoria tras el commit (ver _do_scan).
            cycle.inventory_state[cidr] = (alert_id, total, private)
            log.info("Inventario inicial de %s: %d equipo(s)", cidr, total)

    def _persist_seen(self, batch: _Batch, d: DiscoveredDevice, cycle: _Cycle) -> None:
        """Registra una observacion: alta, reconexion y cambio de IP."""
        now, summary, notifications = cycle.now, cycle.summary, cycle.notifications
        res = batch.devices.upsert_seen(
            mac=d.mac, ip=d.ip, hostname=d.hostname, vendor=d.vendor,
            device_type=d.device_type, is_random_mac=d.is_random_mac, seen_at=now,
        )
        label = d.hostname or d.vendor or d.mac
        if res.is_new:
            batch.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
            item = {"id": res.device_id, "mac": d.mac, "ip": d.ip, "label": label,
                    "random_mac": bool(d.is_random_mac)}
            inventory_cidr = self._inventory_cidr(cycle, d.ip)
            if inventory_cidr is not None:
                # Parte del inventario inicial de su red: va en la alerta
                # resumen (ver _record_inventory), no en una propia.
                item["baseline"] = True
                cycle.inventory_new.setdefault(inventory_cidr, []).append(item)
                summary["new"].append(item)
                return
            # Los moviles modernos rotan su MAC por privacidad: cada rotacion
            # parece un equipo nuevo. Se registra igual (es informacion real),
            # pero sin gritar: severidad informativa y sin notificacion push,
            # para que las alertas de verdad no queden sepultadas. [ruido]
            if d.is_random_mac:
                batch.alerts.add(
                    "new_device",
                    f"Nueva direccion MAC privada en la red: {label} ({d.ip} / {d.mac}). "
                    "Suele ser un movil que rota su MAC, no necesariamente un equipo distinto.",
                    device_id=res.device_id, severity="info", ts=now,
                )
            else:
                batch.alerts.add(
                    "new_device",
                    f"Dispositivo nuevo detectado: {label} ({d.ip} / {d.mac})",
                    device_id=res.device_id, severity="warning", ts=now,
                )
                notifications.append((
                    "Dispositivo nuevo en la red",
                    f"Se detecto un equipo nuevo: {label} ({d.ip} / {d.mac}).",
                ))
            summary["new"].append(item)
            return
        if d.mac not in self._online_macs:
            batch.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
            summary["reconnected"].append({"id": res.device_id, "mac": d.mac,
                                           "ip": d.ip, "label": label})
        if res.ip_changed:
            batch.events.add(
                res.device_id,
                "ip_changed",
                detail=f"{res.previous_ip} -> {res.new_ip}",
                ts=now,
            )
            summary["ip_changed"].append({"id": res.device_id, "mac": d.mac,
                                          "from": res.previous_ip, "to": res.new_ip})

    def _persist_gone(self, batch: _Batch, dev: dict, mac: str, cycle: _Cycle) -> None:
        """Registra una baja confirmada y, si el equipo es vigilado, su alerta."""
        now = cycle.now
        label = dev.get("custom_name") or dev.get("hostname") or mac
        batch.events.add(dev["id"], "disconnected", ts=now)
        cycle.summary["disconnected"].append({"id": dev["id"], "mac": mac, "label": label})
        if dev.get("is_watched"):
            msg = f"El equipo vigilado '{label}' ({mac}) se desconecto de la red."
            batch.alerts.add("device_down", msg, device_id=dev["id"],
                             severity="warning", ts=now)
            cycle.notifications.append(("Equipo vigilado caido", msg))

    def _load_online_baseline(self, now: Optional[datetime] = None) -> None:
        """Reconstruye presencia al arrancar sin inventar reconexiones por reinicio.

        Un equipo visto dentro del TTL sigue en linea y no recibe otro alta. El
        resto de sesiones que quedaron abiertas se cierran antes del primer
        escaneo (ver _reconcile_sessions): si no, el alta que emite el escaner al
        volver a verlo queda detras de otra alta sin baja en medio, y la sesion
        anterior se estiraba sobre todo el tiempo que la aplicacion estuvo
        cerrada.
        """
        if self._baseline_loaded:
            return
        current = now or datetime.now(timezone.utc)
        rows = self.devices.all()
        try:
            self._reconciliation = self._reconcile_sessions(rows, current)
        except Exception:
            # Reparar el historial es una mejora, no un requisito para escanear.
            log.exception("No se pudo reconciliar el historial de presencia al arrancar")
        for row in rows:
            last_seen = parse_iso(row.get("last_seen"))
            if last_seen and (current - last_seen).total_seconds() <= self.online_ttl:
                self._online_macs.add(str(row["mac"]))
        self._baseline_loaded = True

    def _reconcile_sessions(self, rows: list[dict], now: datetime) -> dict:
        """Cierra las sesiones abiertas que nadie observo terminar.

        Dos casos, ambos con un ``disconnected`` fechado en la ULTIMA OBSERVACION
        conocida y marcado como inferido en su detalle:

        * Sesion abierta al arrancar: el equipo no se ve desde hace mas que el
          TTL, asi que su sesion termino en ``last_seen`` (mientras la
          aplicacion estaba cerrada). Sin esto, el alta del primer escaneo
          quedaba detras de otra alta sin baja.
        * Altas duplicadas que dejaron versiones anteriores (420 en la base real
          del usuario, concentradas en los arranques): entre las dos altas la
          ultima observacion es el ultimo evento o la ultima muestra de salud del
          equipo (que solo existe si su ``last_seen`` ARP estaba dentro del TTL;
          el resultado ICMP no se mira). Si la siguiente alta llega dentro de la
          ventana de confirmacion (TTL + intervalo) no hubo hueco real y no se
          toca nada. Es idempotente: tras repararlas ya no quedan duplicadas.
        """
        tolerance = self.online_ttl + self.interval
        by_id = {int(row["id"]): row for row in rows}
        repaired = closed = 0
        with self._batch() as batch:
            duplicates = batch.connection.execute(
                """
                SELECT device_id, previous_ts, timestamp FROM (
                    SELECT device_id, event_type, timestamp,
                           LAG(event_type) OVER w AS previous_type,
                           LAG(timestamp) OVER w AS previous_ts
                      FROM connection_events
                     WHERE event_type IN ('connected', 'disconnected')
                    WINDOW w AS (PARTITION BY device_id ORDER BY timestamp, id)
                )
                 WHERE event_type = 'connected' AND previous_type = 'connected'
                """
            ).fetchall()
            for device_id, opened_at, reopened_at in duplicates:
                evidence = [opened_at]
                for table in ("connection_events", "device_metrics"):
                    found = batch.connection.execute(
                        f"SELECT MAX(timestamp) FROM {table}"
                        " WHERE device_id = ? AND timestamp >= ? AND timestamp < ?",
                        (device_id, opened_at, reopened_at),
                    ).fetchone()[0]
                    if found:
                        evidence.append(found)
                last = max(filter(None, (parse_iso(value) for value in evidence)), default=None)
                reopened = parse_iso(reopened_at)
                if last is None or reopened is None:
                    continue
                if (reopened - last).total_seconds() <= tolerance:
                    continue
                batch.events.add(
                    int(device_id), "disconnected", ts=last,
                    detail="Inferido: sin observaciones hasta el siguiente arranque",
                )
                repaired += 1

            latest = batch.connection.execute(
                """
                SELECT device_id, timestamp FROM (
                    SELECT device_id, event_type, timestamp,
                           ROW_NUMBER() OVER (
                               PARTITION BY device_id ORDER BY timestamp DESC, id DESC
                           ) AS rn
                      FROM connection_events
                     WHERE event_type IN ('connected', 'disconnected')
                )
                 WHERE rn = 1 AND event_type = 'connected'
                """
            ).fetchall()
            for device_id, opened_at in latest:
                row = by_id.get(int(device_id))
                opened = parse_iso(opened_at)
                last_seen = parse_iso(row.get("last_seen")) if row else None
                end = max(filter(None, (opened, last_seen)), default=None)
                if end is None or (now - end).total_seconds() <= self.online_ttl:
                    continue
                batch.events.add(
                    int(device_id), "disconnected", ts=end,
                    detail="Inferido al arrancar: ultima observacion antes del cierre",
                )
                closed += 1
        if repaired or closed:
            log.info(
                "Historial de presencia reconciliado: %d sesiones abiertas cerradas en su "
                "ultima observacion y %d huecos sin observar reparados", closed, repaired,
            )
        return {"closed_open_sessions": closed, "repaired_gaps": repaired}

    def online_macs(self) -> set[str]:
        return set(self._online_macs)
