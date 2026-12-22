"""Tests del servicio de escaneo (reconciliacion), con la red mockeada."""
from datetime import datetime, timedelta, timezone

import agent.scanner_service as ss
from agent.discovery import DiscoveredDevice
from agent.scanner_service import ScannerService


def _dev(mac, ip, vendor="Cisco Systems, Inc", dtype="Red (Cisco)"):
    return DiscoveredDevice(mac=mac, ip=ip, iface="eth0", vendor=vendor,
                            hostname=None, device_type=dtype)


def _patch_scan(monkeypatch, devices):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [])
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: devices)


def test_new_device_creates_event_and_alert(db, monkeypatch):
    svc = ScannerService(db)
    _patch_scan(monkeypatch, [_dev("AA:BB:CC:00:00:01", "192.168.0.5")])
    summary = svc.scan_once()
    assert summary["online_count"] == 1
    assert len(summary["new"]) == 1
    assert svc.alerts.unack_count() == 1  # alerta new_device
    dev_id = summary["new"][0]["id"]
    evs = svc.events.list_for_device(dev_id)
    assert any(e["event_type"] == "connected" for e in evs)


def _pasa_un_segundo(db):
    """Con plazo 0, dos escaneos en el mismo tic del reloj (15 ms hasta Python 3.12) no dan a nadie por ido."""
    from db.repositories import iso
    with db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ?", (iso(datetime.now(timezone.utc) - timedelta(seconds=1)),))


def test_reconnect_and_disconnect(db, monkeypatch):
    svc = ScannerService(db, online_ttl=0)
    d = _dev("AA:BB:CC:00:00:01", "192.168.0.5")
    _patch_scan(monkeypatch, [d])
    svc.scan_once()                      # alta
    s2 = svc.scan_once()                 # sigue online -> sin reconnect
    assert s2["reconnected"] == [] and s2["new"] == []
    _patch_scan(monkeypatch, [])         # desaparece
    _pasa_un_segundo(db)
    s3 = svc.scan_once()
    assert len(s3["disconnected"]) == 1
    _patch_scan(monkeypatch, [d])        # vuelve
    s4 = svc.scan_once()
    assert len(s4["reconnected"]) == 1 and s4["new"] == []


def test_ip_change_event(db, monkeypatch):
    svc = ScannerService(db)
    _patch_scan(monkeypatch, [_dev("AA:BB:CC:00:00:01", "192.168.0.5")])
    svc.scan_once()
    _patch_scan(monkeypatch, [_dev("AA:BB:CC:00:00:01", "192.168.0.9")])
    s = svc.scan_once()
    assert len(s["ip_changed"]) == 1
    assert s["ip_changed"][0]["from"] == "192.168.0.5"
    assert s["ip_changed"][0]["to"] == "192.168.0.9"


def test_scan_error_is_caught(db, monkeypatch):
    svc = ScannerService(db)
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [])

    def boom(*a, **k):
        raise RuntimeError("fallo de red")
    monkeypatch.setattr(ss, "discover", boom)
    out = svc.scan_once()
    assert "error" in out  # no propaga la excepcion


def test_routed_presence_refreshes_known_remote_device(db, monkeypatch):
    class Routed:
        status = {"routes": [{"cidr": "10.1.1.0/24", "installed": True}]}

        def probe_known(self, rows):
            assert any(row["mac"] == "7E:1F:B6:D0:30:D1" for row in rows)
            return [_dev("7E:1F:B6:D0:30:D1", "10.1.1.146",
                         vendor="MAC aleatoria", dtype=None)]

        def start(self):
            pass

        def stop(self):
            pass

    svc = ScannerService(db, routed_presence=Routed(), online_ttl=0)
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    svc.devices.upsert_seen(
        "7E:1F:B6:D0:30:D1", "10.1.1.146", None, "MAC aleatoria", None,
        True, seen_at=old,
    )
    _patch_scan(monkeypatch, [])
    summary = svc.scan_once()
    row = svc.devices.get_by_mac("7E:1F:B6:D0:30:D1")

    assert summary["online_count"] == 1
    assert summary["reconnected"][0]["mac"] == "7E:1F:B6:D0:30:D1"
    assert row["last_seen"] != old.isoformat()


def test_prune_now(db, monkeypatch):
    svc = ScannerService(db, retention_days=30)
    _patch_scan(monkeypatch, [_dev("AA:BB:CC:00:00:01", "192.168.0.5")])
    svc.scan_once()
    # inyecta un evento viejo
    dev = svc.devices.get_by_mac("AA:BB:CC:00:00:01")
    old = datetime.now(timezone.utc) - timedelta(days=60)
    svc.events.add(dev["id"], "disconnected", ts=old)
    res = svc.prune_now()
    assert res.get("events_pruned", 0) >= 1


# --- Fase 3: notificaciones y defensa cableadas al escaner --------------------
class _RecordingNotifier:
    def __init__(self):
        self.sent = []

    def notify(self, title, message):
        self.sent.append((title, message))


def test_new_device_triggers_notification(db, monkeypatch):
    notif = _RecordingNotifier()
    svc = ScannerService(db, notifier=notif)
    _patch_scan(monkeypatch, [_dev("AA:BB:CC:00:00:01", "192.168.0.5")])
    svc.scan_once()
    assert len(notif.sent) == 1
    assert "nuevo" in notif.sent[0][0].lower()


def test_watched_device_down_alerts_and_notifies(db, monkeypatch):
    notif = _RecordingNotifier()
    svc = ScannerService(db, notifier=notif, online_ttl=0)
    d = _dev("AA:BB:CC:00:00:01", "192.168.0.5")
    _patch_scan(monkeypatch, [d])
    svc.scan_once()                         # alta (dispara aviso de nuevo)
    dev = svc.devices.get_by_mac("AA:BB:CC:00:00:01")
    svc.devices.set_watched(dev["id"], True)  # marcar como vigilado
    notif.sent.clear()
    _patch_scan(monkeypatch, [])            # se cae
    _pasa_un_segundo(db)
    svc.scan_once()
    # alerta device_down + notificacion
    alerts = svc.alerts.list_recent()
    assert any(a["alert_type"] == "device_down" for a in alerts)
    assert any("caido" in t.lower() or "vigilado" in m.lower() for t, m in notif.sent)


def test_unwatched_device_down_does_not_alert(db, monkeypatch):
    notif = _RecordingNotifier()
    svc = ScannerService(db, notifier=notif, online_ttl=0)
    d = _dev("AA:BB:CC:00:00:01", "192.168.0.5")
    _patch_scan(monkeypatch, [d])
    svc.scan_once()
    notif.sent.clear()
    _patch_scan(monkeypatch, [])
    _pasa_un_segundo(db)
    assert len(svc.scan_once()["disconnected"]) == 1      # se fue de verdad: si no, esto no probaba nada
    alerts = svc.alerts.list_recent()
    assert not any(a["alert_type"] == "device_down" for a in alerts)


def test_defense_check_detects_spoof(db, monkeypatch):
    import agent.arp_defense as ad
    from agent.arp_defense import ArpDefense
    from db.repositories import SettingsRepository

    notif = _RecordingNotifier()
    defense = ArpDefense(SettingsRepository(db))
    svc = ScannerService(db, notifier=notif, defense=defense)
    # gateway detectado
    fake_subnet = type("S", (), {"gateway": "192.168.1.1"})()
    monkeypatch.setattr(ss, "list_active_subnets", lambda include_virtual=False: [fake_subnet])
    # primer chequeo fija la referencia
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "AA:BB:CC:DD:EE:FF")
    svc.defense_check()
    # ahora la MAC cambia -> spoofing
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "66:66:66:66:66:66")
    res = svc.defense_check()
    assert res["spoofed"] is True
    assert any(a["alert_type"] == "arp_spoof_detected" for a in svc.alerts.list_recent())
    assert len(notif.sent) >= 1
    alerts_before = len([
        item for item in svc.alerts.list_recent()
        if item["alert_type"] == "arp_spoof_detected"
    ])
    svc.defense_check()
    alerts_after = len([
        item for item in svc.alerts.list_recent()
        if item["alert_type"] == "arp_spoof_detected"
    ])
    assert alerts_after == alerts_before


def test_defense_check_noop_without_module(db, monkeypatch):
    svc = ScannerService(db)  # sin defensa
    assert svc.defense_check() == {}


def test_defense_check_covers_every_physical_gateway(db, monkeypatch):
    class Defense:
        def __init__(self):
            self.checked = []

        def check(self, gateway):
            self.checked.append(gateway)
            return {
                "gateway": gateway, "baseline": "AA:BB:CC:DD:EE:FF",
                "current": "AA:BB:CC:DD:EE:FF", "spoofed": False,
            }

    defense = Defense()
    svc = ScannerService(db, defense=defense)
    subnets = [
        type("S", (), {"gateway": "10.1.1.1"})(),
        type("S", (), {"gateway": "192.168.0.1"})(),
    ]
    monkeypatch.setattr(ss, "list_active_subnets", lambda include_virtual=False: subnets)

    result = svc.defense_check()

    assert defense.checked == ["10.1.1.1", "192.168.0.1"]
    assert [item["gateway"] for item in result["gateways"]] == [
        "10.1.1.1", "192.168.0.1",
    ]


def test_scan_reconciles_control_rules(db, monkeypatch):
    class Enforcer:
        def __init__(self):
            self.reconciled = 0
            self.stopped = 0

        def reconcile(self):
            self.reconciled += 1
            return {"status": "inactive"}

        def stop_all(self):
            self.stopped += 1
            return []

    enforcer = Enforcer()
    svc = ScannerService(db, rule_enforcer=enforcer)
    _patch_scan(monkeypatch, [])
    svc.scan_once()
    assert enforcer.reconciled == 1
    svc.stop()
    assert enforcer.stopped == 1


def test_rule_scheduler_runs_when_automatic_scan_is_disabled(db):
    class Enforcer:
        def reconcile(self):
            return {"status": "inactive"}

        def stop_all(self):
            return []

    svc = ScannerService(db, rule_enforcer=Enforcer())
    svc.start(scan_enabled=False)
    try:
        job_ids = {job.id for job in svc._scheduler.get_jobs()}
        assert "rule_enforcement" in job_ids
        assert "periodic_scan" not in job_ids
    finally:
        svc.stop()


def test_single_missed_scan_keeps_session_until_ttl(db, monkeypatch):
    svc = ScannerService(db, online_ttl=90)
    d = _dev("AA:BB:CC:00:00:10", "192.168.0.10")
    _patch_scan(monkeypatch, [d])
    svc.scan_once()
    _patch_scan(monkeypatch, [])
    missed = svc.scan_once()
    assert missed["disconnected"] == []
    assert missed["online_count"] == 1


def test_stale_device_is_disconnected_after_ttl(db, monkeypatch):
    svc = ScannerService(db, online_ttl=90)
    d = _dev("AA:BB:CC:00:00:11", "192.168.0.11")
    _patch_scan(monkeypatch, [d])
    svc.scan_once()
    stale = datetime.now(timezone.utc) - timedelta(minutes=5)
    with db.connect() as connection:
        connection.execute(
            "UPDATE devices SET last_seen = ? WHERE mac = ?",
            (stale.isoformat(), d.mac),
        )
    _patch_scan(monkeypatch, [])
    gone = svc.scan_once()
    assert len(gone["disconnected"]) == 1
    assert gone["online_count"] == 0
