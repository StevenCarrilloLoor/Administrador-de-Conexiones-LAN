"""Salud de equipos y deteccion del router, totalmente simuladas."""
from datetime import datetime, timezone

import agent.network_insights as insights
from agent.interfaces import ActiveSubnet
from agent.network_insights import DeviceHealthService, RouterMonitor, parse_huawei_login_page
from db.repositories import DeviceMetricRepository, DeviceRepository


def test_parse_huawei_public_login_metadata():
    info = parse_huawei_login_page("""
      var APPVersion = '1.1.1.1'; var CfgMode ='NETLIFE2'.toUpperCase();
      var ProductName = 'EG8145V5';
    """)
    assert info == {
        "model": "EG8145V5", "firmware_ui": "1.1.1.1",
        "provider_profile": "NETLIFE2", "manufacturer": "Huawei",
    }


def test_ping_probe_uses_ttl_and_is_language_independent(monkeypatch):
    completed = type("Done", (), {
        "stdout": "Respuesta: tiempo<1ms TTL=64\nReply: time=3ms TTL=64",
        "stderr": "", "returncode": 0,
    })()
    monkeypatch.setattr(insights.subprocess, "run", lambda *a, **k: completed)
    result = insights.ping_probe("192.168.1.2", count=2)
    assert result["reachable"] is True
    assert result["latency_ms"] == 2.0
    assert result["packet_loss_pct"] == 0.0


def test_health_service_persists_samples(db, monkeypatch):
    device = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:02", "192.168.1.2", "pc", None, "PC", False,
        seen_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(insights, "ping_probe", lambda ip: {
        "reachable": True, "latency_ms": 2.5, "packet_loss_pct": 0.0, "source": "icmp",
    })
    result = DeviceHealthService(db).refresh()
    assert result["measured"] == 1
    latest = DeviceMetricRepository(db).latest_map()[device.device_id]
    assert latest["reachable"] is True and latest["latency_ms"] == 2.5


def test_health_service_uses_routed_tcp_fallback(db, monkeypatch):
    device = DeviceRepository(db).upsert_seen(
        "7E:1F:B6:D0:30:D1", "10.1.1.146", None, None, None, True,
        seen_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(insights, "ping_probe", lambda ip: {
        "reachable": False, "latency_ms": None,
        "packet_loss_pct": 100.0, "source": "icmp",
    })
    service = DeviceHealthService(db, fallback_probe=lambda ip: {
        "reachable": True, "latency_ms": 4.2,
        "packet_loss_pct": 0.0, "source": "tcp-routed",
    })
    result = service.refresh()
    latest = DeviceMetricRepository(db).latest_map()[device.device_id]

    assert result["results"][0]["source"] == "tcp-routed"
    assert latest["reachable"] is True and latest["latency_ms"] == 4.2


def test_router_monitor_detects_model_but_does_not_invent_bandwidth(monkeypatch):
    subnet = ActiveSubnet("Ethernet", "192.168.1.10", "192.168.1.0/24",
                          "192.168.1.1", 254, "Ethernet LAN")
    monkeypatch.setattr(insights, "list_active_subnets", lambda: [subnet])

    class Response:
        def read(self, size): return b"var ProductName='EG8145V5'; var CfgMode='NETLIFE2';"

    class Connection:
        def __init__(self, *args, **kwargs): pass
        def request(self, *args, **kwargs): pass
        def getresponse(self): return Response()
        def close(self): pass

    monkeypatch.setattr(insights.http.client, "HTTPConnection", Connection)
    result = RouterMonitor().status(force=True)
    assert result["model"] == "EG8145V5"
    assert result["per_device_bandwidth"] is False
    assert result["top_consumers"] == []
    assert "No se muestran cifras inventadas" in result["reason"]
