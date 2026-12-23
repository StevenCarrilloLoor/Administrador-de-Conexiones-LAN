"""Las rutas de la casa sobre la app real: base temporal y router simulado."""
from __future__ import annotations

import pytest

from test_router_y_seguridad import ROUTER, RouterFalso, puerto, upnp


@pytest.fixture
def con_router(app):
    falso = RouterFalso([puerto(8081, "192.168.1.10", 80, nombre="cam")])
    app.state.router_service.upnp = upnp(falso)
    app.state.router_service._router_ip = lambda: ROUTER
    app.state.router_service._clave = lambda: ROUTER      # si no, seria el router que tenga de verdad la PC que prueba
    return falso


async def test_seguridad_no_pregunta_al_router_hasta_que_se_pide(app, client, seed, con_router):
    seed(app)
    r = (await client.get("/api/security")).json()
    assert r["checked"]["router"] is None and r["router"] is None and con_router.pedidos == []
    r = (await client.post("/api/security/check")).json()
    assert r["checked"]["router"] is True and r["router"]["mappings"][0]["external_port"] == 8081
    abierto = next(h for h in r["findings"] if h["key"].startswith("abierto:"))
    assert abierto["severity"] == "alta" and abierto["device_id"]


async def test_dar_por_bueno_y_deshacer(app, client, seed, con_router):
    seed(app)
    clave = (await client.post("/api/security/check")).json()["findings"][0]["key"]
    assert (await client.post("/api/security/accept", json={"key": clave})).status_code == 200
    r = (await client.get("/api/security")).json()
    assert clave not in {h["key"] for h in r["findings"]} and r["accepted"][0]["accepted_at"]
    assert (await client.post("/api/security/reopen", json={"key": clave})).status_code == 200
    assert clave in {h["key"] for h in (await client.get("/api/security")).json()["findings"]}
    assert (await client.post("/api/security/reopen", json={"key": clave})).status_code == 404


async def test_personas_resumen_y_consumo(app, client, seed, con_router):
    seed(app)
    i = (await client.get("/api/devices")).json()[0]["id"]
    await client.patch(f"/api/devices/{i}", json={"owner": "Ana", "custom_type": "Movil"})
    r = (await client.get("/api/people")).json()
    assert [(p["name"], p["state"], p["devices"]) for p in r["people"]] == [("Ana", "en_casa", [i])]
    assert r["people"][0]["exact"] is False and r["notify"] == []
    d = (await client.get("/api/digest")).json()
    assert d["label"] in ("hoy", "ayer") and any(x["key"] == "internet" for x in d["lines"])
    c = (await client.get("/api/router/traffic?hours=1&buckets=12")).json()
    assert c["enabled"] is False and c["now"] is None and len(c["points"]) == 12


async def test_cambios_y_diagnostico_de_un_equipo(app, client, seed, monkeypatch, con_router):
    import api.routers.home as home
    seed(app)
    i = (await client.get("/api/devices")).json()[0]["id"]
    with app.state.db.connect() as c:
        c.execute("INSERT INTO device_changes (device_id, timestamp, kind, before, after)"
                  " VALUES (?, '2026-12-22T10:00:00+00:00', 'model', 'A', 'B')", (i,))
    cambios = (await client.get(f"/api/devices/{i}/changes")).json()["changes"]
    assert [(x["kind"], x["before"], x["after"]) for x in cambios] == [("model", "A", "B")]
    visto = {}
    monkeypatch.setattr(home, "diagnosticar", lambda ip, router, **k: visto.update(ip=ip, router=router, **k) or {
        "verdict": "ok", "title": "t", "text": "x", "action": "", "steps": []})
    r = (await client.post(f"/api/devices/{i}/diagnose")).json()
    assert r["verdict"] == "ok" and r["device_id"] == i
    assert visto["ip"] == "192.168.1.10" and visto["router"] == ROUTER and visto["en_linea"] is True
    for ruta, metodo in ((f"/api/devices/{i + 999}/changes", "GET"), (f"/api/devices/{i + 999}/diagnose", "POST")):
        assert (await client.request(metodo, ruta)).status_code == 404
