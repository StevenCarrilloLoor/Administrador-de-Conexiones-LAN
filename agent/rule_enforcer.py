"""Convierte reglas persistidas en sesiones reales de control de red."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from db.database import Database
from db.repositories import DeviceRepository, RuleRepository, parse_iso

from .arp_cutter import ArpCutController, normalize_mac

log = logging.getLogger("lanmanager.rules")


def schedule_is_active(rule: dict, now: datetime) -> bool:
    """Evalua una regla usando la hora local del equipo que ejecuta el agente.

    Los horarios que cruzan la medianoche (p. ej. 22:00-07:00) se interpretan como
    una sola franja que EMPIEZA el dia seleccionado. Por eso el tramo posterior a
    medianoche se valida contra el dia ANTERIOR: "bloquear el sabado de 22:00 a
    07:00" cubre la madrugada del domingo, que es lo que el usuario pidio, y no se
    aplica en la madrugada del propio sabado. [horarios nocturnos]
    """
    start = rule.get("schedule_start")
    end = rule.get("schedule_end")
    if not start or not end:
        return False

    days: set[int] | None = None
    raw_days = rule.get("days_of_week")
    if raw_days:
        try:
            days = {int(value) for value in str(raw_days).split(",")}
        except (TypeError, ValueError):
            return False
        if not days:
            return False

    def day_selected(weekday: int) -> bool:
        return days is None or weekday in days

    today = now.weekday()
    current = now.strftime("%H:%M")

    if start == end:                     # franja de 24 h
        return day_selected(today)
    if start < end:                      # franja dentro del mismo dia
        return day_selected(today) and start <= current < end
    # Franja nocturna: antes de medianoche cuenta hoy; despues, el dia anterior.
    if current >= start:
        return day_selected(today)
    if current < end:
        return day_selected((today - 1) % 7)
    return False


def next_schedule_change(rule: dict, now: datetime, horizon_days: int = 8) -> Optional[dict]:
    """Devuelve cuando una regla de horario cambiara de estado y a cual.

    Resultado: {"at": datetime, "will_block": bool, "currently_blocking": bool} o
    None si no hay cambio previsible dentro de `horizon_days` (p. ej. una franja
    de 24 h todos los dias, que nunca se libera, o una regla sin horario).

    Permite que la interfaz muestre "se desbloquea a las 07:00" o "se bloqueara el
    sabado a las 22:00". Solo evalua los instantes donde el estado PUEDE cambiar
    (medianoche, inicio y fin de franja), no minuto a minuto. [proximo cambio]
    """
    start = rule.get("schedule_start")
    end = rule.get("schedule_end")
    if not start or not end:
        return None
    try:
        sh, sm = (int(x) for x in str(start).split(":"))
        eh, em = (int(x) for x in str(end).split(":"))
    except (TypeError, ValueError):
        return None

    current = schedule_is_active(rule, now)
    base = now.replace(second=0, microsecond=0)
    candidates: set[datetime] = set()
    for day in range(horizon_days + 1):
        midnight = (base + timedelta(days=day)).replace(hour=0, minute=0)
        candidates.add(midnight)                                   # cambio de dia
        candidates.add(midnight.replace(hour=sh, minute=sm))       # inicio de franja
        candidates.add(midnight.replace(hour=eh, minute=em))       # fin de franja

    for probe in sorted(candidates):
        if probe <= now:
            continue
        if schedule_is_active(rule, probe) != current:
            return {
                "at": probe,
                "will_block": not current,
                "currently_blocking": current,
            }
    return None


class RuleEnforcer:
    """Reconcilia el estado deseado de las reglas con los cortes ARP activos."""

    def __init__(
        self,
        db: Database,
        *,
        cutter: ArpCutController | None = None,
        control_allowed: bool | Callable[[], bool] = True,
        now_provider: Callable[[], datetime] = datetime.now,
        online_ttl: int = 90,
        scan_enabled: bool | Callable[[], bool] = True,
        protegido: Callable[[dict], Optional[str]] = lambda device: None,
    ):
        self.devices = DeviceRepository(db)
        self.rules = RuleRepository(db)
        self.cutter = cutter or ArpCutController()
        self.control_allowed = control_allowed
        self.now_provider = now_provider
        self.online_ttl = max(1, int(online_ttl))
        # Con el escaneo automatico ACTIVO, last_seen se refresca en cada ciclo y es
        # la senal fiable de presencia. Con el escaneo DESACTIVADO nadie lo refresca,
        # asi que no puede usarse como puerta (ver reconcile y [control-CO3]).
        self.scan_enabled = scan_enabled
        # Motivo por el que un equipo no se corta nunca (el router, esta PC). Se mira
        # aqui, en la ultima puerta: a una regla de grupo, a una antigua o a una cuyo
        # equipo paso a ser el router no las para la comprobacion de la API.
        self.protegido = protegido
        # Una vez detenido con shutdown(), el control no vuelve a cortar en este
        # proceso: un ciclo de escaneo en vuelo que reconcilie tras el cierre no
        # puede re-crear un bloqueo ya restaurado. [CI1]
        self._shutdown = False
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

    def _scan_enabled(self) -> bool:
        return bool(self.scan_enabled() if callable(self.scan_enabled) else self.scan_enabled)

    def _desired(self, now: datetime,
                 devices: list[dict] | None = None,
                 rules: list[dict] | None = None) -> tuple[dict[int, list[int]], list[dict]]:
        # `devices` y `rules` se reciben ya leidos para no consultar dos veces las
        # mismas tablas en cada reconciliacion (corre cada 5 segundos).
        devices = self.devices.all() if devices is None else devices
        rules = self.rules.all(active_only=True) if rules is None else rules
        by_group: dict[str, list[int]] = {}
        for device in devices:
            group = device.get("device_group")
            if group:
                by_group.setdefault(str(group), []).append(int(device["id"]))

        desired: dict[int, list[int]] = {}
        empty_targets: list[dict] = []
        for rule in rules:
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

    def _schedule_summary(self, rules: list[dict], now: datetime) -> list[dict]:
        """Para cada regla de horario activa: si bloquea ahora y su proximo cambio.

        Pensado para que la interfaz anuncie "se desbloquea a las HH:MM" sin tener
        que recalcular los horarios por su cuenta.
        """
        summary: list[dict] = []
        for rule in rules:
            if rule.get("rule_type") != "schedule":
                continue
            change = next_schedule_change(rule, now)
            summary.append({
                "rule_id": int(rule["id"]),
                "device_id": rule.get("device_id"),
                "device_group": rule.get("device_group"),
                "schedule_start": rule.get("schedule_start"),
                "schedule_end": rule.get("schedule_end"),
                "days_of_week": rule.get("days_of_week"),
                "currently_blocking": schedule_is_active(rule, now),
                # Equipos a los que el corte esta aplicado DE VERDAD ahora mismo.
                # "currently_blocking" solo dice que la franja esta activa; esto
                # dice si el bloqueo llego a aplicarse (puede estar en franja pero
                # sin aplicar por falta de privilegios o equipo fuera de linea).
                # reconcile() lo rellena al conocer los cortes efectivos. [contrato-CO1]
                "applied_device_ids": [],
                "next_change_at": change["at"].isoformat() if change else None,
                "next_change_blocks": change["will_block"] if change else None,
            })
        return summary

    def reconcile(self, now: datetime | None = None) -> dict:
        with self._lock:
            if self._shutdown:
                # [CI1] El control esta detenido para siempre en este proceso:
                # shutdown() ya restauro todo. Un ciclo de escaneo que entro en
                # vuelo antes del cierre y llega aqui despues NO vuelve a cortar ni
                # a tocar is_blocked, y no escribe nada en la base.
                return dict(self._last_result)
            current_time = now or self.now_provider()
            filas = self.devices.all()
            active_rules = self.rules.all(active_only=True)
            desired, pending = self._desired(current_time, filas, active_rules)
            schedules = self._schedule_summary(active_rules, current_time)
            devices = {int(row["id"]): row for row in filas}

            if not self._is_allowed():
                restored = self.cutter.stop_all()
                for row in devices.values():
                    if row.get("is_blocked"):
                        self.devices.set_blocked(int(row["id"]), False)
                for device_id in sorted(desired):
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": "El control activo requiere ejecutar la aplicación como administrador.",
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
                    "schedules": schedules,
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
                motivo = self.protegido(device)
                if motivo:
                    pending.append({"device_id": device_id, "rule_ids": desired[device_id], "reason": motivo})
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

                last_seen = parse_iso(device.get("last_seen"))
                age = (
                    (datetime.now(timezone.utc) - last_seen).total_seconds()
                    if last_seen else float("inf")
                )
                # [control-CO3] La puerta de online_ttl solo tiene sentido con el
                # escaneo automatico activo, que refresca last_seen en cada ciclo.
                # Con el escaneo DESACTIVADO nadie lo refresca: usarlo retiraria los
                # bloqueos ~online_ttl despues del ultimo escaneo manual (contra lo
                # que promete el README). En ese caso la presencia la decide la
                # propia resolucion ARP del cortador (start() resuelve la MAC del
                # objetivo; si no esta, devuelve error y la regla queda pendiente),
                # que es tolerante a un fallo suelto porque una sesion ya activa no
                # se vuelve a resolver (ver ArpCutController.start).
                if self._scan_enabled() and age > self.online_ttl:
                    self.devices.set_blocked(device_id, False)
                    pending.append({
                        "device_id": device_id,
                        "rule_ids": desired[device_id],
                        "reason": (
                            "El dispositivo no está en línea; la regla se aplicará "
                            "automáticamente cuando vuelva a conectarse."
                        ),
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

            # [contrato-CO1] Para cada horario, los equipos a los que el corte esta
            # aplicado DE VERDAD ahora (interseccion de sus objetivos con los cortes
            # efectivos). La interfaz lo usa para no decir "Bloqueando" cuando la
            # franja esta activa pero el corte no llego a aplicarse.
            for sch in schedules:
                rule_id = sch["rule_id"]
                sch["applied_device_ids"] = sorted(
                    device_id for device_id in active_device_ids
                    if rule_id in desired.get(device_id, [])
                )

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

            previous_pending = self._last_result.get("pending")
            self._last_result = {
                "status": status,
                "message": message,
                "desired_device_ids": sorted(desired),
                "active_device_ids": sorted(active_device_ids),
                "pending": pending,
                "restored": restored,
                "schedules": schedules,
                # Cambio de horario mas proximo (el que la interfaz destaca).
                "next_change": min(
                    (s for s in schedules if s["next_change_at"]),
                    key=lambda s: s["next_change_at"], default=None,
                ),
            }
            if pending and pending != previous_pending:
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

    def shutdown(self) -> list[dict]:
        """Detiene el control de forma DEFINITIVA en este proceso. [CI1, contrato 8]

        Igual que stop_all() (restaura todos los cortes y limpia is_blocked), pero
        ademas marca el enforcer como detenido: a partir de aqui reconcile() ya no
        vuelve a cortar ni a marcar is_blocked, de modo que un ciclo de escaneo que
        termine despues del cierre no pueda re-crear un bloqueo ya restaurado (el
        fallo que toda la maquinaria de cierre seguro existe para impedir). Es
        idempotente: llamarla mas de una vez restaura de nuevo y no lanza.
        """
        with self._lock:
            self._shutdown = True
        return self.stop_all()
