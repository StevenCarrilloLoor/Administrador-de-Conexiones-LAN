"""Correcciones de la verificacion integral: frente del escaner y los datos.

Cada seccion lleva el identificador del hallazgo que cubre, con su caso bueno y
su caso limite. Nada sale a la red: el barrido se sustituye, el cortador ARP es
un doble y los relojes (de pared y monotono) se mueven a mano.
"""
from __future__ import annotations

import pytest

from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DailyPresenceRepository,
    DeviceMetricRepository,
    DeviceProfileRepository,
    DeviceRepository,
    RuleRepository,
    SQLITE_INT_MAX,
    SQLITE_INT_MIN,
)

# Un id que ninguna tabla puede contener: no cabe en un INTEGER de SQLite.
ENORME = 99999999999999999999


# --------------------------------------------------------------------------- #
# control-CO5: un id fuera del rango de SQLite es 404 o 422, nunca 500
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("metodo,ruta", [
    ("GET", "/api/devices/{id}"),
    ("GET", "/api/devices/{id}/metrics"),
    ("GET", "/api/devices/{id}/presence"),
    ("GET", "/api/devices/{id}/timeline"),
    ("PATCH", "/api/devices/{id}"),
    ("POST", "/api/devices/{id}/watch"),
    ("POST", "/api/devices/{id}/block"),
    ("POST", "/api/devices/{id}/unblock"),
    ("POST", "/api/devices/{id}/wake"),
    ("DELETE", "/api/rules/{id}"),
    ("POST", "/api/alerts/{id}/ack"),
])
@pytest.mark.parametrize("valor", [ENORME, -ENORME, SQLITE_INT_MAX])
async def test_un_id_enorme_en_la_ruta_es_un_404(client, metodo, ruta, valor):
    """Antes: OverflowError al pasar el entero a SQLite y un 500 sin cuerpo util.

    El caso limite es el mayor entero que SI cabe: tampoco existe, y se
    consulta de verdad (404 por no encontrarlo, no por la guarda).
    """
    cuerpo = {} if metodo in ("PATCH", "POST") else None
    respuesta = await client.request(metodo, ruta.format(id=valor), json=cuerpo)
    assert respuesta.status_code == 404, respuesta.text


@pytest.mark.parametrize("metodo,ruta,cuerpo", [
    ("POST", "/api/devices/bulk", {"action": "watch", "device_ids": [ENORME]}),
    ("POST", "/api/devices/bulk", {"action": "block", "device_ids": [1, -ENORME]}),
    ("POST", "/api/rules", {"rule_type": "block", "device_id": ENORME}),
    ("POST", "/api/alerts/ack", {"alert_ids": [ENORME]}),
    ("POST", "/api/alerts/ack", {"device_id": ENORME}),
    ("GET", f"/api/alerts?device_id={ENORME}", None),
])
async def test_un_id_enorme_en_el_cuerpo_o_la_consulta_es_un_422(client, app, metodo,
                                                               ruta, cuerpo):
    respuesta = await client.request(metodo, ruta, json=cuerpo)
    assert respuesta.status_code == 422, respuesta.text
    assert app.state.rule_repo.all() == [], "no se guardo ninguna regla"


async def test_el_mayor_id_valido_sigue_aceptandose_en_los_cuerpos(client, app, seed):
    """Caso limite: 2**63 - 1 cabe en SQLite; se trata como un id que no existe."""
    real = seed(app).device_id
    lote = await client.post("/api/devices/bulk", json={
        "action": "watch", "device_ids": [real, SQLITE_INT_MAX]})
    assert lote.status_code == 200
    assert lote.json()["succeeded"] == [real]
    assert lote.json()["failed"][0]["device_id"] == SQLITE_INT_MAX
    regla = await client.post("/api/rules", json={"rule_type": "block",
                                                 "device_id": SQLITE_INT_MAX})
    assert regla.status_code == 404
    assert (await client.get(f"/api/alerts?device_id={SQLITE_INT_MAX}")).json() == []
    assert (await client.post("/api/alerts/ack",
                              json={"alert_ids": [SQLITE_INT_MAX]})).json() == {
        "acknowledged": 0}


def test_los_repositorios_no_pasan_a_sqlite_un_id_que_no_cabe(db):
    """La guarda vive en los repositorios: protege tambien a las rutas ajenas."""
    fuera = [SQLITE_INT_MAX + 1, SQLITE_INT_MIN - 1, ENORME]
    devices, rules, alerts = DeviceRepository(db), RuleRepository(db), AlertRepository(db)
    real = devices.upsert_seen("AA:BB:CC:00:00:01", "192.168.1.5", None, None, None,
                               False).device_id
    alerta = alerts.add("new_device", "uno", device_id=real)
    for valor in fuera:
        assert devices.get(valor) is None
        assert devices.get_many([real, valor]) == {real: devices.get(real)}
        assert DeviceProfileRepository(db).get(valor) is None
        assert DeviceProfileRepository(db).map_for([valor]) == {}
        assert DeviceMetricRepository(db).latest_map(valor) == {}
        assert ConnectionEventRepository(db).list_for_device(valor) == []
        assert ConnectionEventRepository(db).last_of_type([valor], "connected") == {}
        assert DailyPresenceRepository(db).for_device(valor, ["2026-08-01"]) == {}
        assert DailyPresenceRepository(db).gateway_of(valor) is None
        assert rules.get(valor) is None and rules.delete(valor) is False
        assert rules.find_active("block", device_id=valor) is None
        assert rules.delete_for_device("block", valor) == 0
        assert alerts.query(device_id=valor) == []
        assert alerts.acknowledge(valor) is False
        assert alerts.acknowledge_many(device_id=valor) == 0
        assert alerts.acknowledge_many(alert_ids=[valor]) == 0
    # Caso bueno: un id normal sigue funcionando igual.
    assert alerts.acknowledge_many(alert_ids=[alerta, ENORME]) == 1


# --------------------------------------------------------------------------- #
# control-CO6: HH:MM exacto y grupo de regla acotado y no en blanco
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("campo,valor", [
    ("schedule_start", "22:00\n"),       # el `$` de re.match casaba antes del salto
    ("schedule_end", "07:00\n"),
    ("schedule_start", " 22:00"),
    ("schedule_end", "07:00 "),
    ("schedule_start", "22:00\r\n"),
])
async def test_un_horario_con_salto_de_linea_o_espacios_se_rechaza(client, app, seed,
                                                                  campo, valor):
    dev = seed(app).device_id
    cuerpo = {"rule_type": "schedule", "device_id": dev,
              "schedule_start": "22:00", "schedule_end": "07:00", campo: valor}

    respuesta = await client.post("/api/rules", json=cuerpo)

    assert respuesta.status_code == 422
    assert campo in respuesta.json()["detail"]
    assert app.state.rule_repo.all() == []


@pytest.mark.parametrize("grupo", ["   ", "\t", "\n", "x" * 61, "x" * 5000])
@pytest.mark.parametrize("tipo", ["block", "schedule"])
async def test_un_grupo_en_blanco_o_demasiado_largo_no_crea_la_regla(client, app,
                                                                    grupo, tipo):
    """Antes se guardaba una regla que no casa con ningun equipo y quedaba
    pendiente para siempre en el estado del control."""
    cuerpo = {"rule_type": tipo, "device_group": grupo,
              "schedule_start": "22:00", "schedule_end": "07:00"}

    respuesta = await client.post("/api/rules", json=cuerpo)

    assert respuesta.status_code == 422
    assert app.state.rule_repo.all() == []


async def test_los_horarios_y_grupos_validos_se_siguen_aceptando(client, app, seed):
    """Caso bueno y limites: 00:00, 23:59 y un grupo de 60 caracteres justos."""
    dev = seed(app).device_id
    for inicio, fin in (("00:00", "23:59"), ("22:00", "07:00")):
        creada = await client.post("/api/rules", json={
            "rule_type": "schedule", "device_id": dev,
            "schedule_start": inicio, "schedule_end": fin, "days_of_week": "0,6"})
        assert creada.status_code == 201, creada.text
        assert (creada.json()["schedule_start"], creada.json()["schedule_end"]) == (inicio, fin)
    grupo = "g" * 60
    por_grupo = await client.post("/api/rules", json={"rule_type": "block",
                                                     "device_group": grupo})
    assert por_grupo.status_code == 201 and por_grupo.json()["device_group"] == grupo
    # Un grupo con espacios por dentro o alrededor es un nombre valido: no se toca.
    con_espacios = await client.post("/api/rules", json={"rule_type": "block",
                                                        "device_group": " Sala de estar "})
    assert con_espacios.status_code == 201
    assert con_espacios.json()["device_group"] == " Sala de estar "
    # device_group "" junto a device_id significa "sin grupo", como hasta ahora.
    sin_grupo = await client.post("/api/rules", json={"rule_type": "block", "device_id": dev,
                                                     "device_group": ""})
    assert sin_grupo.status_code == 201
