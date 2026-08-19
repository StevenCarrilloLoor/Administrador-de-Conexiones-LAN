"""Pruebas de reconciliacion de reglas con un controlador de red simulado."""
from datetime import datetime, timedelta, timezone

from agent.rule_enforcer import RuleEnforcer, schedule_is_active
from db.repositories import DeviceRepository, RuleRepository


class FakeCutter:
    def __init__(self, fail=False):
        self.fail = fail
        self.active = {}
        self.started = []
        self.stopped = []

    def start(self, ip, mac):
        self.started.append((ip, mac))
        if self.fail:
            return {"status": "error", "message": "fallo simulado"}
        status = "already_active" if mac in self.active and self.active[mac]["target_ip"] == ip else "active"
        self.active[mac] = {"target_ip": ip, "target_mac": mac}
        return {"status": status, "message": "ok"}

    def stop(self, *, target_mac=None, target_ip=None):
        self.stopped.append(target_mac or target_ip)
        if target_mac:
            self.active.pop(target_mac, None)
        else:
            for mac, session in list(self.active.items()):
                if session["target_ip"] == target_ip:
                    self.active.pop(mac)
        return {"status": "restored", "message": "ok"}

    def stop_all(self):
        results = [self.stop(target_mac=mac) for mac in list(self.active)]
        return results

    def active_targets(self):
        return dict(self.active)


def _device(repo, mac, ip, group=None):
    result = repo.upsert_seen(
        mac=mac, ip=ip, hostname=None, vendor=None, device_type=None,
        is_random_mac=False,
    )
    if group:
        repo.update_meta(result.device_id, device_group=group)
    return result.device_id


def test_permanent_block_applies_and_delete_restores(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:01", "192.168.1.50")
    rule_id = rules.add("block", device_id=device_id)
    service = RuleEnforcer(db, cutter=cutter)

    result = service.reconcile()
    assert result["status"] == "applied"
    assert result["active_device_ids"] == [device_id]
    assert devices.get(device_id)["is_blocked"] == 1

    rules.delete(rule_id)
    result = service.reconcile()
    assert result["status"] == "inactive"
    assert cutter.active_targets() == {}
    assert devices.get(device_id)["is_blocked"] == 0


def test_group_block_applies_to_every_member(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    first = _device(devices, "AA:BB:CC:00:00:01", "192.168.1.50", "familia")
    second = _device(devices, "AA:BB:CC:00:00:02", "192.168.1.51", "familia")
    _device(devices, "AA:BB:CC:00:00:03", "192.168.1.52", "iot")
    rules.add("block", device_group="familia")

    result = RuleEnforcer(db, cutter=cutter).reconcile()
    assert result["active_device_ids"] == [first, second]
    assert len(cutter.active_targets()) == 2


def test_schedule_honors_day_and_time(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:01", "192.168.1.50")
    rules.add(
        "schedule", device_id=device_id, schedule_start="22:00", schedule_end="07:00",
        days_of_week="0",
    )
    service = RuleEnforcer(db, cutter=cutter)

    assert service.reconcile(datetime(2026, 7, 20, 23, 0))["status"] == "applied"  # lunes
    assert service.reconcile(datetime(2026, 7, 21, 12, 0))["status"] == "inactive"  # martes
    assert cutter.active_targets() == {}


def test_failed_or_unprivileged_control_is_reported_pending(db):
    devices, rules = DeviceRepository(db), RuleRepository(db)
    device_id = _device(devices, "AA:BB:CC:00:00:01", "192.168.1.50")
    rules.add("block", device_id=device_id)

    failed = RuleEnforcer(db, cutter=FakeCutter(fail=True)).reconcile()
    assert failed["status"] == "pending"
    assert failed["pending"][0]["reason"] == "fallo simulado"
    assert devices.get(device_id)["is_blocked"] == 0

    unavailable = RuleEnforcer(db, cutter=FakeCutter(), control_allowed=False).reconcile()
    assert unavailable["status"] == "unavailable"
    assert "administrador" in unavailable["pending"][0]["reason"]


def test_offline_target_stays_pending_without_repeated_network_attempts(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:09", "192.168.1.59")
    rules.add("block", device_id=device_id)
    stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    with db.connect() as connection:
        connection.execute(
            "UPDATE devices SET last_seen = ? WHERE id = ?", (stale, device_id),
        )

    service = RuleEnforcer(db, cutter=cutter, online_ttl=90)
    first = service.reconcile()
    second = service.reconcile()

    assert first["status"] == "pending"
    assert "no esta en linea" in first["pending"][0]["reason"]
    assert second["status"] == "pending"
    assert cutter.started == []

    devices.upsert_seen(
        mac="AA:BB:CC:00:00:09", ip="192.168.1.59", hostname=None,
        vendor=None, device_type=None, is_random_mac=False,
    )
    applied = service.reconcile()
    assert applied["status"] == "applied"
    assert cutter.started == [("192.168.1.59", "AA:BB:CC:00:00:09")]


def test_schedule_boundaries():
    rule = {"schedule_start": "08:00", "schedule_end": "09:00", "days_of_week": "2"}
    assert schedule_is_active(rule, datetime(2026, 7, 22, 8, 0)) is True
    assert schedule_is_active(rule, datetime(2026, 7, 22, 9, 0)) is False
    assert schedule_is_active(rule, datetime(2026, 7, 23, 8, 30)) is False
