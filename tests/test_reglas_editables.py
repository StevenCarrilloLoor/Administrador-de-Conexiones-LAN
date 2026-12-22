"""Pausar y editar reglas, no bloquear el router y decir qué regla sigue cortando."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from api.routers.rules import describir_regla
from test_api import _FakeCutter


@pytest.fixture
def con_control(app):
    app.state.rule_enforcer.cutter = _FakeCutter()
    app.state.rule_enforcer.control_allowed = True
    return app


async def _horario(client, **cuerpo):
    base = {"rule_type": "schedule", "schedule_start": "00:00", "schedule_end": "00:00"}
    r = await client.post("/api/rules", json={**base, **cuerpo})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_pausar_una_regla_devuelve_la_conexion_y_reanudarla_la_corta(client, con_control, seed):
    equipo = seed(con_control, mac="A4:BB:CC:00:00:15", ip="192.168.0.15").device_id
    regla = (await client.post("/api/rules", json={"rule_type": "block", "device_id": equipo})).json()["id"]
    bloqueado = lambda: con_control.state.device_repo.get(equipo)["is_blocked"]  # noqa: E731
    assert bloqueado() == 1
    r = await client.patch(f"/api/rules/{regla}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False and bloqueado() == 0
    await client.patch(f"/api/rules/{regla}", json={"active": True})
    assert bloqueado() == 1


async def test_cambiar_las_horas_de_un_horario(client, app, seed):
    regla = await _horario(client, device_group="Niños", schedule_start="22:00", schedule_end="07:00")
    r = await client.patch(f"/api/rules/{regla}", json={"schedule_start": "21:30", "days_of_week": "4,5"})
    assert (r.json()["schedule_start"], r.json()["schedule_end"], r.json()["days_of_week"]) == \
        ("21:30", "07:00", "4,5")
    # Vaciar los días es «todos los días».
    assert (await client.patch(f"/api/rules/{regla}", json={"days_of_week": ""})).json()["days_of_week"] is None


@pytest.mark.parametrize("cambio", [{}, {"schedule_start": "25:00"}, {"schedule_end": None},
                                    {"days_of_week": "9"}, {"active": None}])
async def test_un_cambio_invalido_no_toca_la_regla(client, app, cambio):
    regla = await _horario(client, device_group="g", schedule_start="22:00", schedule_end="07:00")
    antes = app.state.rule_repo.get(regla)
    assert (await client.patch(f"/api/rules/{regla}", json=cambio)).status_code == 422
    assert app.state.rule_repo.get(regla) == antes


async def test_un_bloqueo_no_tiene_horas_y_una_regla_inexistente_es_404(client, app, seed):
    equipo = seed(app, mac="A4:BB:CC:00:00:16", ip="192.168.0.16").device_id
    regla = app.state.rule_repo.add("block", device_id=equipo)
    assert (await client.patch(f"/api/rules/{regla}", json={"schedule_start": "10:00"})).status_code == 422
    assert (await client.patch("/api/rules/9999", json={"active": False})).status_code == 404


async def test_el_router_no_se_deja_bloquear_ni_deja_regla(client, con_control, seed):
    router = seed(con_control, mac="A4:BB:CC:00:00:01", ip="192.168.0.1").device_id
    con_control.state.scanner._current_gateways = {"192.168.0.0/24": "A4:BB:CC:00:00:01"}
    r = await client.post(f"/api/devices/{router}/block")
    assert r.status_code == 400 and "es el router" in r.json()["detail"]
    lote = (await client.post("/api/devices/bulk", json={"action": "block", "device_ids": [router]})).json()
    assert lote["succeeded"] == [] and "router" in lote["failed"][0]["reason"]
    assert con_control.state.rule_repo.all() == []


async def test_desbloquear_dice_que_regla_sigue_cortando(client, con_control, seed):
    equipo = seed(con_control, mac="A4:BB:CC:00:00:17", ip="192.168.0.17").device_id
    con_control.state.device_repo.update_meta(equipo, device_group="Niños")
    await client.post("/api/rules", json={"rule_type": "block", "device_group": "Niños"})
    r = await client.post(f"/api/devices/{equipo}/unblock")
    assert r.status_code == 409
    assert "el bloqueo del grupo «Niños»" in r.json()["detail"]["message"]


def test_la_regla_en_palabras():
    horario = {"rule_type": "schedule", "schedule_start": "22:00", "schedule_end": "07:00",
               "device_group": None, "days_of_week": "0,4"}
    assert describir_regla(horario) == "el horario de 22:00 a 07:00 (lun, vie)"
    assert describir_regla({**horario, "days_of_week": None, "device_group": "TV"}) == \
        "el horario del grupo «TV» de 22:00 a 07:00"


async def test_vigilar_a_quien_ya_faltaba_no_avisa_ni_en_lote(client, app, seed):
    uno = seed(app, mac="A4:BB:CC:00:00:18", ip="192.168.0.18").device_id
    dos = seed(app, mac="A4:BB:CC:00:00:19", ip="192.168.0.19").device_id
    vivo = seed(app, mac="A4:BB:CC:00:00:20", ip="192.168.0.20").device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id != ?",
                  ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(), vivo))
    await client.post(f"/api/devices/{uno}/watch", json={"watched": True})
    await client.post("/api/devices/bulk", json={"action": "watch", "device_ids": [dos, vivo]})
    with app.state.db.connect() as c:
        filas = c.execute("SELECT device_id, alert_id FROM watch_incidents ORDER BY device_id").fetchall()
    assert [tuple(f) for f in filas] == [(uno, None), (dos, None)]
