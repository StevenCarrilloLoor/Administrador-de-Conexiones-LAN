"""Tests de la API (in-proceso, sin abrir puertos). Cubren los arreglos aplicados."""


class _FakeCutter:
    def __init__(self):
        self.active = {}

    def start(self, ip, mac):
        status = "already_active" if mac in self.active else "active"
        self.active[mac] = {"target_ip": ip, "target_mac": mac}
        return {"status": status, "message": "ok"}

    def stop(self, *, target_mac=None, target_ip=None):
        if target_mac:
            self.active.pop(target_mac, None)
        return {"status": "restored", "message": "ok"}

    def stop_all(self):
        self.active.clear()
        return []

    def active_targets(self):
        return dict(self.active)


async def test_status(client):
    r = await client.get("/api/status")
    assert r.status_code == 200
    body = r.json()
    assert body["phase"] == 3
    assert body["oui_prefixes"] > 30000
    assert body["config"]["auth_enabled"] is False
    assert "capabilities" in body


async def test_no_cors_header(client):
    # B1: sin middleware CORS, no debe aparecer el header cross-origin
    r = await client.get("/api/status", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}


async def test_devices_empty_then_seeded(client, app, seed):
    assert (await client.get("/api/devices")).json() == []
    seed(app, mac="AA:BB:CC:00:00:01", ip="192.168.0.5", vendor="Cisco Systems, Inc")
    r = await client.get("/api/devices")
    data = r.json()
    assert len(data) == 1
    assert data[0]["mac"] == "AA:BB:CC:00:00:01"
    assert data[0]["display_name"]  # derivado no vacio


async def test_device_output_includes_identity_and_health(client, app, seed):
    res = seed(app, mac="AA:BB:CC:00:00:21", ip="192.168.0.21", hostname=None)
    app.state.profile_repo.upsert(
        res.device_id, detected_name="Camara Patio",
        detected_type="Camara IP", confidence=90,
        evidence=[{"kind": "name", "source": "SSDP", "value": "Camara Patio",
                   "confidence": 90}],
        services=[{"name": "RTSP", "port": 554}], open_ports=[554],
    )
    app.state.metric_repo.add(
        res.device_id, reachable=True, latency_ms=1.7, packet_loss_pct=0,
    )
    body = (await client.get("/api/devices")).json()[0]
    assert body["detected_name"] == "Camara Patio"
    assert body["detected_type"] == "Camara IP"
    assert body["identity_confidence"] == 90
    assert body["identity_confidence_by_field"] == {"name": 90}
    assert body["latency_ms"] == 1.7
    assert body["open_ports"] == [554]


async def test_device_detail_and_history(client, app, seed):
    res = seed(app, mac="AA:BB:CC:00:00:02", ip="192.168.0.6")
    app.state.event_repo.add(res.device_id, "connected", detail="IP 192.168.0.6")
    r = await client.get(f"/api/devices/{res.device_id}")
    assert r.status_code == 200
    body = r.json()
    assert len(body["history"]) == 1
    assert len(body["sessions"]) == 1
    assert body["connected_since"] is not None
    assert body["connection_count"] == 1
    assert body["recently_connected"] is True


async def test_device_404(client):
    assert (await client.get("/api/devices/99999")).status_code == 404


async def test_patch_updates_and_length_validation(client, app, seed):
    res = seed(app, mac="AA:BB:CC:00:00:03", ip="192.168.0.7")
    ok = await client.patch(f"/api/devices/{res.device_id}",
                            json={"custom_name": "Notebook", "device_group": "familia"})
    assert ok.status_code == 200 and ok.json()["custom_name"] == "Notebook"
    # M7: nombre demasiado largo -> 422
    bad = await client.patch(f"/api/devices/{res.device_id}",
                             json={"custom_name": "x" * 200})
    assert bad.status_code == 422


async def test_rules_validation(client, app, seed):
    # falta device_id y device_group -> 422
    assert (await client.post("/api/rules", json={"rule_type": "block"})).status_code == 422
    # device_id inexistente -> 404 (B5, antes 500)
    r = await client.post("/api/rules", json={"rule_type": "block", "device_id": 99999})
    assert r.status_code == 404
    # El limite no se finge: se rechaza de forma explicita hasta implementarlo.
    res = seed(app, mac="AA:BB:CC:00:00:04", ip="192.168.0.8")
    r = await client.post("/api/rules",
                          json={"rule_type": "bandwidth_limit", "device_id": res.device_id})
    assert r.status_code == 501
    # schedule con formato malo -> 422
    r = await client.post("/api/rules", json={"rule_type": "schedule",
                          "device_id": res.device_id, "schedule_start": "25:99",
                          "schedule_end": "07:00"})
    assert r.status_code == 422
    # schedule valido -> 201
    r = await client.post("/api/rules", json={"rule_type": "schedule",
                          "device_id": res.device_id, "schedule_start": "22:00",
                          "schedule_end": "07:00"})
    assert r.status_code == 201 and r.json()["rule_type"] == "schedule"


async def test_rule_delete_404(client):
    assert (await client.delete("/api/rules/99999")).status_code == 404


async def test_alerts_limit_validation(client):
    # M6: limite fuera de rango -> 422
    assert (await client.get("/api/alerts?limit=0")).status_code == 422
    assert (await client.get("/api/alerts?limit=-1")).status_code == 422
    assert (await client.get("/api/alerts?limit=10")).status_code == 200


async def test_scan_is_post_not_get(client, app):
    # B2: GET ya no dispara escaneo (404/405 por el montaje estatico catch-all);
    # lo importante es que NO sea 200. POST funciona (mock del escaneo).
    assert (await client.get("/api/network/scan")).status_code in (404, 405)
    app.state.scanner.scan_once = lambda: {
        "online_count": 2, "new": [], "reconnected": [], "disconnected": [],
        "ip_changed": [], "scanned_subnets": [], "timestamp": "2026-01-01T00:00:00+00:00",
    }
    r = await client.post("/api/network/scan")
    assert r.status_code == 200 and r.json()["online_count"] == 2


async def test_identity_health_and_router_endpoints(client, app):
    app.state.identity_service.refresh = lambda ids=None: {
        "status": "ok", "scanned": 1, "identified": 1, "message": "ok",
    }
    app.state.health_service.refresh = lambda ids=None: {
        "status": "ok", "measured": 1, "results": [],
    }
    app.state.router_monitor.status = lambda force=False: {
        "status": "detected", "router_ip": "192.168.1.1", "model": "EG8145V5",
        "per_device_bandwidth": False, "top_consumers": [],
    }
    assert (await client.post("/api/network/identify")).json()["identified"] == 1
    assert (await client.post("/api/network/health/refresh")).json()["measured"] == 1
    router = await client.get("/api/network/router?refresh=true")
    assert router.status_code == 200 and router.json()["model"] == "EG8145V5"


async def test_router_integration_public_status_and_secret_not_exposed(
        client, app, monkeypatch):
    monkeypatch.setattr(
        app.state.router_identity, "gateway_provider", lambda: "192.168.1.1",
    )
    configured = await client.put("/api/network/router/integration", json={
        "base_url": "http://192.168.1.1",
        "username": "admin",
        "password": "NO-DEBE-APARECER",
    })
    assert configured.status_code == 200
    status = (await client.get("/api/network/router/integration")).json()
    assert status["password_in_memory"] is True
    assert "NO-DEBE-APARECER" not in str(status)
    assert "NO-DEBE-APARECER" not in str(app.state.settings_repo.all())
    forgotten = await client.delete("/api/network/router/integration")
    assert forgotten.status_code == 200
    assert forgotten.json()["configured"] is False


async def test_active_block_and_unblock_endpoints(client, app, seed):
    app.state.rule_enforcer.cutter = _FakeCutter()
    app.state.rule_enforcer.control_allowed = True
    res = seed(app, mac="AA:BB:CC:00:00:05", ip="192.168.0.9")
    blocked = await client.post(f"/api/devices/{res.device_id}/block")
    assert blocked.status_code == 200
    assert app.state.device_repo.get(res.device_id)["is_blocked"] == 1
    assert app.state.rule_repo.find_active("block", device_id=res.device_id)

    unblocked = await client.post(f"/api/devices/{res.device_id}/unblock")
    assert unblocked.status_code == 200
    assert app.state.device_repo.get(res.device_id)["is_blocked"] == 0
    assert app.state.rule_repo.find_active("block", device_id=res.device_id) is None

    # El limite de ancho de banda sigue rechazandose honestamente.
    assert (await client.post(f"/api/devices/{res.device_id}/limit",
                              json={"kbps": 100})).status_code == 501


async def test_block_rule_from_dashboard_applies_and_delete_restores(client, app, seed):
    app.state.rule_enforcer.cutter = _FakeCutter()
    app.state.rule_enforcer.control_allowed = True
    res = seed(app, mac="AA:BB:CC:00:00:15", ip="192.168.0.15")

    created = await client.post("/api/rules", json={"rule_type": "block", "device_id": res.device_id})
    assert created.status_code == 201
    body = created.json()
    assert body["enforcement"]["status"] == "applied"
    assert app.state.device_repo.get(res.device_id)["is_blocked"] == 1

    deleted = await client.delete(f"/api/rules/{body['id']}")
    assert deleted.status_code == 204
    assert app.state.device_repo.get(res.device_id)["is_blocked"] == 0


async def test_stats_vendors(client, app, seed):
    seed(app, mac="AA:BB:CC:00:00:06", ip="192.168.0.11", vendor="Cisco Systems, Inc")
    r = await client.get("/api/stats/vendors")
    assert r.status_code == 200 and isinstance(r.json(), list)


async def test_static_dashboard_served(client):
    assert (await client.get("/")).status_code == 200
    assert (await client.get("/styles.css")).status_code == 200
    assert (await client.get("/app.js")).status_code == 200
    # B6: Chart.js vendorizado se sirve localmente
    assert (await client.get("/vendor/chart.umd.min.js")).status_code == 200
