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
        # Flujo real: entrega la pagina una vez y despues fin de datos.
        body = b"var ProductName='EG8145V5'; var CfgMode='NETLIFE2';"

        def read(self, size):
            chunk, self.body = self.body[:size], self.body[size:]
            return chunk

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
    assert "solo dice cuánto usa cada equipo entrando con su clave" in result["reason"]


# --------------------------------------------------------------------------- #
# Presencia frente a respuesta ICMP (camaras Dahua y TV de la captura real)
# --------------------------------------------------------------------------- #
_SIN_PING = {"reachable": False, "latency_ms": None,
             "packet_loss_pct": 100.0, "source": "icmp"}


def _camara_muda(db, ip="192.168.0.110", puertos=(80, 554)):
    from db.repositories import DeviceProfileRepository
    device = DeviceRepository(db).upsert_seen(
        "F4:B1:C2:00:00:10", ip, None, "Zhejiang Dahua Technology Co., Ltd.",
        "Camara IP", False, seen_at=datetime.now(timezone.utc),
    )
    DeviceProfileRepository(db).upsert(
        device.device_id, model="DH-IPC-HFW1239S1-LED-S5",
        detected_type="Camara IP / ONVIF", open_ports=list(puertos),
        services=[{"name": "Video RTSP", "port": 554, "protocol": "tcp"}],
    )
    return device


def test_camera_without_ping_is_confirmed_by_known_tcp_port(db, monkeypatch):
    device = _camara_muda(db)
    monkeypatch.setattr(insights, "ping_probe", lambda ip: dict(_SIN_PING))
    llamadas = []

    def tcp(ip, ports):
        llamadas.append((ip, list(ports)))
        return {"reachable": True, "latency_ms": 3.1, "packet_loss_pct": None,
                "source": "tcp", "port": ports[0]}

    result = DeviceHealthService(db, tcp_probe=tcp).refresh()
    latest = DeviceMetricRepository(db).latest_map()[device.device_id]
    # Solo se prueban puertos que el perfil ya tenia abiertos, web antes que RTSP.
    assert llamadas == [("192.168.0.110", [80, 554])]
    assert result["results"][0]["source"] == "tcp"
    assert latest["reachable"] is True and latest["latency_ms"] == 3.1
    # La perdida de ICMP no se apunta a un equipo confirmado por TCP.
    assert latest["packet_loss_pct"] is None


def test_present_silent_device_is_not_counted_as_loss_or_down(db, monkeypatch):
    device = DeviceRepository(db).upsert_seen(
        "92:0B:9E:00:00:11", "192.168.100.97", None,
        "MAC aleatoria / localmente administrada", None, True,
        seen_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(insights, "ping_probe", lambda ip: dict(_SIN_PING))
    tcp_llamado = []
    service = DeviceHealthService(
        db, tcp_probe=lambda ip, ports: tcp_llamado.append(ip) or {"reachable": False},
    )
    service.refresh()
    latest = DeviceMetricRepository(db).latest_map()[device.device_id]
    assert tcp_llamado == []  # sin puertos conocidos no se inventa un sondeo
    assert latest["source"] == "presence"
    assert latest["reachable"] is False
    assert latest["packet_loss_pct"] is None


def test_stale_presence_keeps_icmp_failure(db, monkeypatch):
    from datetime import timedelta
    device = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:12", "192.168.1.12", None, None, None, False,
        seen_at=datetime.now(timezone.utc) - timedelta(seconds=50),
    )
    monkeypatch.setattr(insights, "ping_probe", lambda ip: dict(_SIN_PING))
    DeviceHealthService(db, presence_window=20).refresh()
    latest = DeviceMetricRepository(db).latest_map()[device.device_id]
    assert latest["source"] == "icmp" and latest["packet_loss_pct"] == 100.0


def test_one_failing_probe_does_not_abort_the_whole_measurement(db, monkeypatch):
    good = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:21", "192.168.1.21", None, None, None, False,
        seen_at=datetime.now(timezone.utc),
    )
    DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:22", "192.168.1.22", None, None, None, False,
        seen_at=datetime.now(timezone.utc),
    )

    def ping(ip):
        if ip.endswith(".22"):
            raise RuntimeError("ping roto")
        return {"reachable": True, "latency_ms": 1.0, "packet_loss_pct": 0.0,
                "source": "icmp"}

    def fallback(ip):
        raise OSError("ruta caida")

    monkeypatch.setattr(insights, "ping_probe", ping)
    result = DeviceHealthService(db, fallback_probe=fallback).refresh()
    assert result["status"] == "ok" and result["measured"] == 2
    assert DeviceMetricRepository(db).latest_map()[good.device_id]["reachable"] is True


def test_known_tcp_ports_prefers_latest_probe_and_never_invents():
    assert insights.known_tcp_ports(None) == []
    assert insights.known_tcp_ports({"open_ports": [], "services": []}) == []
    perfil = {
        "open_ports": [8443, 8009, "x"],
        "services": [
            {"name": "HTTP", "port": 80, "protocol": "tcp"},
            {"name": "ONVIF / WS-Discovery", "port": 3702, "protocol": "udp"},
            {"name": "Google Cast", "port": 8008, "protocol": "tcp"},
        ],
    }
    # TV Konka de la captura: 8008/8009/8443. Primero lo visto en el ultimo
    # sondeo; UDP nunca sirve para confirmar por TCP.
    assert insights.known_tcp_ports(perfil) == [8443, 8009, 80, 8008]


def test_tcp_confirm_handshake_refused_and_timeout(monkeypatch):
    class Conexion:
        def __enter__(self): return self
        def __exit__(self, *exc): return False

    intentos = []

    def conectar(address, timeout):
        port = address[1]
        intentos.append(port)
        if port == 80:
            raise TimeoutError("filtrado")
        if port == 554:
            return Conexion()
        raise ConnectionRefusedError()

    monkeypatch.setattr(insights.socket, "create_connection", conectar)
    ok = insights.tcp_confirm("192.168.0.110", [80, 554])
    assert ok["reachable"] is True and ok["port"] == 554 and ok["latency_ms"] > 0
    # Un RST prueba que el equipo vive, pero no se inventa una latencia.
    rst = insights.tcp_confirm("192.168.0.110", [9100])
    assert rst["reachable"] is True and rst["latency_ms"] is None
    # Como maximo dos puertos: el tercero nunca se toca.
    intentos.clear()
    assert insights.tcp_confirm("192.168.0.110", [80, 80, 554])["reachable"] is False
    assert intentos == [80, 80]


def test_health_summary_separates_ping_from_presence_and_explains(db):
    device = DeviceRepository(db).upsert_seen(
        "60:66:82:00:00:59", "192.168.0.121", None, None, None, False,
        seen_at=datetime.now(timezone.utc),
    )
    metrics = DeviceMetricRepository(db)
    for _ in range(2):
        metrics.add(device.device_id, reachable=True, latency_ms=4.0,
                    packet_loss_pct=0.0, source="icmp")
    metrics.add(device.device_id, reachable=True, latency_ms=6.0,
                packet_loss_pct=None, source="tcp")
    metrics.add(device.device_id, reachable=False, latency_ms=None,
                packet_loss_pct=None, source="presence")
    service = DeviceHealthService(db)
    summary = service.summaries(hours=24)[0]
    # Las columnas existentes conservan su significado (respondio a un sondeo).
    assert summary["availability_pct"] == 75.0
    assert summary["avg_loss_pct"] == 0.0
    assert summary["icmp_response_pct"] == 50.0
    assert summary["tcp_confirmed_pct"] == 25.0
    assert summary["silent_present_pct"] == 25.0
    assert summary["samples_by_source"]["presence"] == {"reachable": 0, "unreachable": 1}
    assert "TCP" in summary["health_note"]
    assert set(service.status["criteria"]["sources"]) == {
        "icmp", "tcp-routed", "tcp", "presence",
    }
