"""Convierte reglas persistidas en sesiones reales de control de red."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Callable

from db.database import Database
from db.repositories import DeviceRepository, RuleRepository

from .arp_cutter import ArpCutController, normalize_mac

log = logging.getLogger("lanmanager.rules")


def schedule_is_active(rule: dict, now: datetime) -> bool:
    """Evalua una regla usando la hora local del equipo que ejecuta el agente."""
    start = rule.get("schedule_start")
    end = rule.get("schedule_end")
    if not start or not end:
        return False

    raw_days = rule.get("days_of_week")
    if raw_days:
        try:
            days = {int(value) for value in str(raw_days).split(",")}
        except (TypeError, ValueError):
            return False
        if now.weekday() not in days:
            return False

    current = now.strftime("%H:%M")
    if start == end:
        return True
    if start < end:
        return start <= current < end
    return current >= start or current < end


class RuleEnforcer:
    """Reconcilia el estado deseado de las reglas con los cortes ARP activos."""

    def __init__(
        self,
        db: Database,
        *,
        cutter: ArpCutController | None = None,
        control_allowed: bool | Callable[[], bool] = True,
        now_provider: Callable[[], datetime] = datetime.now,
    ):
        self.devices = DeviceRepository(db)
        self.rules = RuleRepository(db)
        self.cutter = cutter or ArpCutController()
        self.control_allowed = control_allowed
        self.now_provider = now_provider
        self._lock = threading.RLock()
        self._last_result: dict = {
            "status": "inactive",
            "message": "No hay reglas de bloqueo activas.",
            "active_device_ids": [],
            "pending": [],
            "restored": [],
        }

    def _is_allowed(self) -> bool:
        return bool(self.control_allowed() if callable(self.control_allowed) else self.control_allowed)

    def _desired(self, now: datetime) -> tuple[dict[int, list[int]], list[dict]]:
        devices = self.devices.all()
        by_group: dict[str, list[int]] = {}
        for device in devices:
            group = device.get("device_group")
            if group:
                by_group.setdefault(str(group), []).append(int(device["id"]))

        desired: dict[int, list[int]] = {}
        empty_targets: list[dict] = []
        for rule in self.rules.all(active_only=True):
            rule_type = rule.get("rule_type")
            should_block = rule_type == "block" or (
                rule_type == "schedule" and schedule_is_active(rule, now)
            )
            if not should_block:
                continue

            targets: list[int] = []
            if rule.get("device_id") is not None:
                targets = [int(rule["device_id"])]
            elif rule.get("device_group"):
                targets = by_group.get(str(rule["device_group"]), [])
            if not targets:
                empty_targets.append({
                    "rule_id": int(rule["id"]),
                    "reason": "La regla no tiene dispositivos disponibles.",
                })
            for device_id in targets:
                desired.setdefault(device_id, []).append(int(rule["id"]))
        return desired, empty_targets

    @property
    def status(self) -> dict:
        with self._lock:
            result = dict(self._last_result)
        result["sessions"] = list(self.cutter.active_targets().values())
        return result

    def reconcile(self, now: datetime | None = None) -> dict:
        with self._lock:
            current_time = now or self.now_provider()
            desired, pending = self._desired(current_time)
            devices = {int(row["id"]): row for row in self.devices.all()}

            if not self._is_allowed():
                restored = self.cutter.stop_all()
                for row in devices.values():
                    if row.get("is_blocked"):
                        self.devices.set_blocked(int(row["id"]), False)
                for device_id in sorted(desired):
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": "El control activo requiere ejecutar la aplicacion como administrador.",
                    })
                self._last_result = {
                    "status": "unavailable" if desired else "inactive",
                    "message": (
                        "El control activo requiere privilegios de administrador."
                        if desired else "No hay reglas de bloqueo activas."
                    ),
                    "desired_device_ids": sorted(desired),
                    "active_device_ids": [],
                    "pending": pending,
                    "restored": restored,
                }
                return dict(self._last_result)

            desired_macs: set[str] = set()
            active_device_ids: list[int] = []
            for device_id in sorted(desired):
                device = devices.get(device_id)
                if not device:
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": "El dispositivo ya no existe en el inventario.",
                    })
                    continue
                ip = device.get("ip")
                mac = normalize_mac(device.get("mac"))
                if not ip or not mac:
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": "El dispositivo no tiene una IP/MAC utilizable.",
                    })
                    continue

                desired_macs.add(mac)
                result = self.cutter.start(str(ip), mac)
                if result.get("status") in {"active", "already_active"}:
                    active_device_ids.append(device_id)
                    self.devices.set_blocked(device_id, True)
                else:
                    self.devices.set_blocked(device_id, False)
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": result.get("message") or "No se pudo iniciar el bloqueo.",
                    })

            restored: list[dict] = []
            for mac, session in self.cutter.active_targets().items():
                if mac not in desired_macs:
                    restored.append(self.cutter.stop(target_mac=mac))

            active_set = set(active_device_ids)
            for device_id, device in devices.items():
                if device_id not in active_set and device.get("is_blocked"):
                    self.devices.set_blocked(device_id, False)

            if desired and not pending:
                status = "applied"
                message = "Todas las reglas activas se aplicaron correctamente."
            elif active_device_ids and pending:
                status = "partial"
                message = "Algunas reglas se aplicaron y otras quedaron pendientes."
            elif desired or pending:
                status = "pending"
                message = "Las reglas quedaron guardadas, pero el bloqueo no pudo aplicarse todavia."
            else:
                status = "inactive"
                message = "No hay reglas de bloqueo activas."

            self._last_result = {
                "status": status,
                "message": message,
                "desired_device_ids": sorted(desired),
                "active_device_ids": sorted(active_device_ids),
                "pending": pending,
                "restored": restored,
            }
            if pending:
                log.warning("Reglas pendientes de aplicar: %s", pending)
            return dict(self._last_result)

    def stop_all(self) -> list[dict]:
        with self._lock:
            results = self.cutter.stop_all()
            for device in self.devices.all():
                if device.get("is_blocked"):
                    self.devices.set_blocked(int(device["id"]), False)
            self._last_result = {
                "status": "inactive",
                "message": "Control detenido y conexiones restauradas.",
                "desired_device_ids": [],
                "active_device_ids": [],
                "pending": [],
                "restored": results,
            }
            return results
