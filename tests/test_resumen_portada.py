"""GET /api/overview: la portada "Resumen" en un solo viaje."""
from datetime import datetime, timedelta, timezone

import pytest

import api.routers.devices as devices_mod
from agent.interfaces import ActiveSubnet

PC_CABLE = "18:3D:2D:D0:4B:BC"


@pytest.fixture
def entorno(monkeypatch):
    monkeypatch.setattr(devices_mod, "_read_local_macs", lambda: frozenset({PC_CABLE}))
    monkeypatch.setattr(devices_mod, "list_active_subnets", lambda: [
        ActiveSubnet(r"\Device\NPF_{WIFI}", "10.1.1.114", "10.1.1.0/24", "10.1.1.1", 254,
                     "Intel(R) Wi-Fi 7 BE200"),
    ])


def _viejo(app, device_id, dias):
    """Mueve first/last_seen al pasado (el seed siempre usa 'ahora')."""
    antes = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat()
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET first_seen = ?, last_seen = ? WHERE id = ?",
                  (antes, antes, device_id))


async def test_resumen_completo(client, app, seed, entorno):
    repo = app.state.device_repo
    pc = seed(app, mac=PC_CABLE, ip="10.1.1.114", hostname="MARINA_LEGION").device_id
    nuevo = seed(app, mac="D4:AB:CD:D0:79:48", ip="10.1.1.142", hostname=None,
                 vendor="Hui Zhou Gaoshengda Technology Co.,LTD", dtype=None).device_id
    privada = seed(app, mac="F2:1B:9C:AA:BB:CC", ip="10.1.1.150", hostname=None,
                   vendor="MAC aleatoria / localmente administrada", dtype=None,
                   random_mac=True).device_id
    vigilado = seed(app, mac="7E:1F:B6:D0:30:D1", ip="10.1.1.139",
                    hostname="IPHONE MARINA").device_id
    _viejo(app, vigilado, 3)
    repo.set_watched(vigilado, True)
    app.state.event_repo.add(vigilado, "disconnected",
                             ts=datetime.now(timezone.utc) - timedelta(days=2))
    app.state.event_repo.add(pc, "connected", detail="IP 10.1.1.114")
    critica = app.state.alert_repo.add(
        "arp_spoof_detected",
        f"Posible ARP spoofing del gateway 10.1.1.1: la MAC cambio de "
        f"40:ED:00:D0:29:99 a {PC_CABLE}.", severity="critical")
    app.state.alert_repo.add("new_device", "nuevo", device_id=nuevo, severity="warning")

    r = await client.get("/api/overview")
    assert r.status_code == 200
    cuerpo = r.json()

    assert cuerpo["counts"] == {"total": 4, "online": 3, "new_24h": 3, "watched": 1,
                                "watched_offline": 1, "blocked": 0, "unidentified": 2,
                                "random_mac": 1}
    assert cuerpo["self_device_ids"] == [pc]
    assert cuerpo["network"]["label"] == "Wi-Fi · 10.1.1.x"
    assert cuerpo["network"]["gateway"] == "10.1.1.1"
    assert cuerpo["network"]["kind"] == "wifi"
    assert cuerpo["alerts_unread"] == {"total": 2, "critical": 1, "warning": 1, "info": 0}
    assert cuerpo["scanner"]["auto_scan"] is False
    assert cuerpo["scanner"]["interval_seconds"] == app.state.config.scan_interval

    tipos = [item["kind"] for item in cuerpo["attention"]]
    assert tipos == ["critical_alert", "watched_down", "new_unidentified", "new_private_macs"]
    alerta = cuerpo["attention"][0]
    assert alerta["alert_id"] == critica and alerta["device_id"] is None
    assert "ESTA PC" in alerta["detail"], "la MAC 'sospechosa' es la de la propia PC"
    caido = cuerpo["attention"][1]
    assert caido["device_id"] == vigilado and "IPHONE MARINA" in caido["title"]
    assert caido["at"] < datetime.now(timezone.utc).isoformat()
    assert cuerpo["attention"][2]["device_id"] == nuevo
    resumen_privadas = cuerpo["attention"][3]
    assert resumen_privadas["device_id"] is None and resumen_privadas["title"].startswith("1 ")
    assert privada not in [item["device_id"] for item in cuerpo["attention"]]

    actividad = cuerpo["recent_activity"]
    assert actividad[0]["device_id"] == pc
    assert actividad[0]["device_name"] == "MARINA_LEGION"
    assert actividad[0]["is_self"] is True
    assert {"id", "event_type", "detail", "at", "online"} <= set(actividad[0])


async def test_alias_de_actividad_para_el_panel_nuevo(client, app, seed, entorno):
    did = seed(app, mac="AA:BB:CC:00:00:01", ip="10.1.1.5", hostname="tele").device_id
    app.state.event_repo.add(did, "connected", detail="IP 10.1.1.5")
    cuerpo = (await client.get("/api/overview")).json()
    assert cuerpo["activity"] == cuerpo["recent_activity"]
    item = cuerpo["activity"][0]
    assert item["timestamp"] == item["at"]
    assert item["display_name"] == item["name"] == item["device_name"] == "tele"
    assert item["ip"] == "10.1.1.5"


async def test_latencia_mediana_de_mediciones_recientes(client, app, seed, entorno):
    ahora = datetime.now(timezone.utc)
    metricas = app.state.metric_repo
    ids = [seed(app, mac=f"AA:BB:CC:00:01:{i:02X}", ip=f"10.1.1.{i + 2}").device_id
           for i in range(4)]
    metricas.add(ids[0], reachable=True, latency_ms=10.0, packet_loss_pct=0, ts=ahora)
    metricas.add(ids[1], reachable=True, latency_ms=30.0, packet_loss_pct=0, ts=ahora)
    # Vieja (fuera de la ventana) e inalcanzable: no cuentan.
    metricas.add(ids[2], reachable=True, latency_ms=900.0, packet_loss_pct=0,
                 ts=ahora - timedelta(hours=1))
    metricas.add(ids[3], reachable=False, latency_ms=None, packet_loss_pct=100, ts=ahora)
    latencia = (await client.get("/api/overview")).json()["latency"]
    assert latencia == {"median_ms": 20.0, "samples": 2, "window_minutes": 10}


async def test_resumen_de_una_red_vacia(client, monkeypatch):
    monkeypatch.setattr(devices_mod, "_read_local_macs", lambda: frozenset())
    monkeypatch.setattr(devices_mod, "list_active_subnets", lambda: [])
    cuerpo = (await client.get("/api/overview")).json()
    assert cuerpo["counts"] == {k: 0 for k in cuerpo["counts"]}
    assert cuerpo["network"] is None and cuerpo["networks"] == []
    assert cuerpo["attention"] == [] and cuerpo["recent_activity"] == []
    assert cuerpo["activity"] == []
    assert cuerpo["latency"]["median_ms"] is None and cuerpo["latency"]["samples"] == 0
    assert cuerpo["self_device_ids"] == []
    assert cuerpo["alerts_unread"]["total"] == 0


async def test_limites_de_la_portada(client, app, seed, entorno):
    did = seed(app, mac="AA:BB:CC:00:00:01", ip="10.1.1.5").device_id
    for _ in range(30):
        app.state.event_repo.add(did, "connected")
    cuerpo = (await client.get("/api/overview?activity_limit=5")).json()
    assert len(cuerpo["recent_activity"]) == 5
    assert (await client.get("/api/overview?activity_limit=0")).status_code == 422
    assert (await client.get("/api/overview?attention_limit=500")).status_code == 422


async def test_la_red_enrutada_aparece_en_la_lista_de_redes(client, app, entorno):
    import ipaddress
    from types import SimpleNamespace

    spec = SimpleNamespace(gateway="192.168.0.100",
                           network=ipaddress.ip_network("10.2.2.0/24"))
    app.state.routed_presence.active_specs = lambda: [spec]
    cuerpo = (await client.get("/api/overview")).json()
    tipos = {red["kind"] for red in cuerpo["networks"]}
    assert tipos == {"wifi", "routed"}
    assert cuerpo["network"]["kind"] == "wifi", "la principal es la fisica con gateway"
