"""El endpoint de salud separa la respuesta a ping de la presencia en la red.

Antes devolvía solo `availability_pct`, y el panel pintaba como "caído al 40 %"
a una cámara que el escáner veía todo el rato pero que ignoraba el ping.
"""
from __future__ import annotations

from datetime import datetime, timezone

from db.repositories import DeviceMetricRepository, DeviceRepository


async def test_health_endpoint_expone_desglose_por_fuente(client, app):
    db = app.state.metric_repo.db
    device = DeviceRepository(db).upsert_seen(
        "60:66:82:00:00:59", "192.168.0.121", None, None, None, False,
        seen_at=datetime.now(timezone.utc),
    )
    metrics = DeviceMetricRepository(db)
    metrics.add(device.device_id, reachable=True, latency_ms=3.0, packet_loss_pct=0.0, source="icmp")
    metrics.add(device.device_id, reachable=True, latency_ms=5.0, packet_loss_pct=None, source="tcp")
    metrics.add(device.device_id, reachable=False, latency_ms=None, packet_loss_pct=None, source="presence")
    metrics.add(device.device_id, reachable=False, latency_ms=None, packet_loss_pct=None, source="presence")

    r = await client.get("/api/network/health?hours=24")
    assert r.status_code == 200
    body = r.json()
    fila = next(s for s in body["summaries"] if s["device_id"] == device.device_id)
    # Las columnas de siempre conservan su significado: respondió a un sondeo.
    assert fila["samples"] == 4
    assert fila["availability_pct"] == 50.0
    # Y las nuevas dicen el porqué.
    assert fila["icmp_response_pct"] == 25.0
    assert fila["tcp_confirmed_pct"] == 25.0
    assert fila["silent_present_pct"] == 50.0
    assert fila["health_note"]
    assert "criteria" in body["status"]


async def test_health_endpoint_sin_mediciones_devuelve_lista_vacia(client):
    r = await client.get("/api/network/health?hours=1")
    assert r.status_code == 200
    assert r.json()["summaries"] == []
