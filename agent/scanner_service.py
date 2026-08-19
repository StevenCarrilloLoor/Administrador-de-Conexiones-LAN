"""Servicio de escaneo periodico.

Orquesta el ciclo: descubrir -> persistir (upsert) -> calcular diferencias
(altas/bajas/cambios de IP) -> generar eventos y alertas -> aplicar reglas ->
notificar en vivo.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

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
        self._last_scan_at = now
        self._last_error = None

        current_macs = {d.mac for d in discovered}
        summary = {
            "new": [], "reconnected": [], "disconnected": [],
            "ip_changed": [], "online_count": 0,
            "scanned_subnets": [s.as_dict() for s in subnets] + (
                self.routed_presence.status.get("routes", [])
                if self.routed_presence is not None else []
            ),
            "timestamp": now.isoformat(),
        }

        for d in discovered:
            res = self.devices.upsert_seen(
                mac=d.mac, ip=d.ip, hostname=d.hostname, vendor=d.vendor,
                device_type=d.device_type, is_random_mac=d.is_random_mac, seen_at=now,
            )
            label = d.hostname or d.vendor or d.mac
            if res.is_new:
                self.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
                # Los moviles modernos rotan su MAC por privacidad: cada rotacion
                # parece un equipo nuevo. Se registra igual (es informacion real),
                # pero sin gritar: severidad informativa y sin notificacion push,
                # para que las alertas de verdad no queden sepultadas. [ruido]
                if d.is_random_mac:
                    self.alerts.add(
                        "new_device",
                        f"Nueva direccion MAC privada en la red: {label} ({d.ip} / {d.mac}). "
                        "Suele ser un movil que rota su MAC, no necesariamente un equipo distinto.",
                        device_id=res.device_id, severity="info", ts=now,
                    )
                else:
                    self.alerts.add(
                        "new_device",
                        f"Dispositivo nuevo detectado: {label} ({d.ip} / {d.mac})",
                        device_id=res.device_id, severity="warning", ts=now,
                    )
                    self._notify(
                        "Dispositivo nuevo en la red",
                        f"Se detecto un equipo nuevo: {label} ({d.ip} / {d.mac}).",
                    )
                summary["new"].append({"id": res.device_id, "mac": d.mac,
                                       "ip": d.ip, "label": label,
                                       "random_mac": bool(d.is_random_mac)})
            else:
                if d.mac not in self._online_macs:
                    self.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
                    summary["reconnected"].append({"id": res.device_id, "mac": d.mac,
                                                   "ip": d.ip, "label": label})
                if res.ip_changed:
                    self.events.add(
                        res.device_id,
                        "ip_changed",
                        detail=f"{res.previous_ip} -> {res.new_ip}",
                        ts=now,
                    )
                    summary["ip_changed"].append({"id": res.device_id, "mac": d.mac,
                                                  "from": res.previous_ip, "to": res.new_ip})

        # Bajas confirmadas: una sola respuesta perdida no corta la sesion. Se
        # conserva como online hasta superar el mismo TTL que usa la API/UI.
        confirmed_online = set(current_macs)
        gone = self._online_macs - current_macs
        for mac in gone:
            dev = previous_by_mac.get(mac) or self.devices.get_by_mac(mac)
            if dev:
                last_seen = parse_iso(dev.get("last_seen"))
                age = (now - last_seen).total_seconds() if last_seen else float("inf")
                if age <= self.online_ttl:
                    confirmed_online.add(mac)
                    continue
                label = dev.get("custom_name") or dev.get("hostname") or mac
                self.events.add(dev["id"], "disconnected", ts=now)
                summary["disconnected"].append({"id": dev["id"], "mac": mac,
                                                "label": label})
                if dev.get("is_watched"):
                    msg = f"El equipo vigilado '{label}' ({mac}) se desconecto de la red."
                    self.alerts.add("device_down", msg, device_id=dev["id"],
                                    severity="warning", ts=now)
                    self._notify("Equipo vigilado caido", msg)

        self._online_macs = confirmed_online
        summary["online_count"] = len(confirmed_online)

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

    def _load_online_baseline(self, now: Optional[datetime] = None) -> None:
        """Reconstruye presencia al arrancar sin inventar reconexiones por reinicio."""
        if self._baseline_loaded:
            return
        current = now or datetime.now(timezone.utc)
        for row in self.devices.all():
            last_seen = parse_iso(row.get("last_seen"))
            if last_seen and (current - last_seen).total_seconds() <= self.online_ttl:
                self._online_macs.add(str(row["mac"]))
        self._baseline_loaded = True

    def online_macs(self) -> set[str]:
        return set(self._online_macs)
