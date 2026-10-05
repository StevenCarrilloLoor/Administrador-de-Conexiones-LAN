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


# --------------------------------------------------------------------------- #
# contrato-CO2 (servidor): el motivo de CADA equipo llega al aviso del bloqueo
# --------------------------------------------------------------------------- #
class _Cortador:
    """Cortador ARP simulado: rechaza las IP indicadas, cada una con su motivo."""

    def __init__(self, rechazos=None):
        self.rechazos = dict(rechazos or {})
        self.active = {}

    def start(self, ip, mac):
        if ip in self.rechazos:
            return {"status": "error", "message": self.rechazos[ip]}
        status = "already_active" if mac in self.active else "active"
        self.active[mac] = {"target_ip": ip, "target_mac": mac}
        return {"status": status, "message": "ok"}

    def stop(self, *, target_mac=None, target_ip=None):
        self.active.pop(target_mac, None)
        return {"status": "restored", "message": "ok"}

    def stop_all(self):
        return [self.stop(target_mac=mac) for mac in list(self.active)]

    def active_targets(self):
        return dict(self.active)


MOTIVO_ROUTER = "No se puede bloquear el router/gateway."
MOTIVO_AUSENTE = "El dispositivo no esta en linea"
MOTIVO_ADMIN = "requiere ejecutar la aplicacion como administrador"


def _con_control(app, rechazos=None):
    app.state.rule_enforcer.cutter = _Cortador(rechazos)
    app.state.rule_enforcer.control_allowed = True
    return app.state.rule_enforcer.cutter


def _fuera_de_linea(app, device_id):
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id = ?",
                  (device_id,))


async def test_el_bloqueo_que_no_se_aplica_dice_el_motivo_del_equipo(client, app, seed):
    """Antes: 'La regla se guardo, pero no se pudo aplicar el bloqueo.' y el
    motivo ('No se puede bloquear el router/gateway.') se quedaba sin verse."""
    router = seed(app, mac="AA:BB:CC:00:00:FE", ip="192.168.1.1").device_id
    _con_control(app, {"192.168.1.1": MOTIVO_ROUTER})

    respuesta = await client.post(f"/api/devices/{router}/block")

    assert respuesta.status_code == 503
    detalle = respuesta.json()["detail"]
    assert MOTIVO_ROUTER in detalle["message"]
    assert "guardada" in detalle["message"], "sigue diciendo que la regla quedo guardada"
    assert detalle["enforcement"]["pending"][0]["reason"] == MOTIVO_ROUTER
    assert app.state.rule_repo.find_active("block", device_id=router)
    # Un segundo clic repite el aviso con el mismo motivo y no duplica la regla.
    de_nuevo = await client.post(f"/api/devices/{router}/block")
    assert de_nuevo.status_code == 503 and MOTIVO_ROUTER in de_nuevo.json()["detail"]["message"]
    assert len(app.state.rule_repo.all()) == 1


async def test_cada_causa_de_no_aplicar_llega_con_su_texto(client, app, seed):
    """Casos limite: equipo sin conexion y aplicacion sin privilegios."""
    ausente = seed(app, mac="AA:BB:CC:00:00:10", ip="192.168.1.30").device_id
    presente = seed(app, mac="AA:BB:CC:00:00:11", ip="192.168.1.31").device_id
    _fuera_de_linea(app, ausente)
    _con_control(app)

    sin_conexion = await client.post(f"/api/devices/{ausente}/block")
    assert sin_conexion.status_code == 503
    assert MOTIVO_AUSENTE in sin_conexion.json()["detail"]["message"]

    app.state.rule_enforcer.control_allowed = False
    sin_admin = await client.post(f"/api/devices/{presente}/block")
    assert sin_admin.status_code == 503
    assert MOTIVO_ADMIN in sin_admin.json()["detail"]["message"]

    # Caso bueno: con privilegios y el equipo en linea, 200 como siempre.
    app.state.rule_enforcer.control_allowed = True
    aplicado = await client.post(f"/api/devices/{presente}/block")
    assert aplicado.status_code == 200 and aplicado.json()["status"] == "active"


async def test_el_lote_da_el_motivo_de_cada_equipo_y_cuenta_las_reglas_guardadas(
        client, app, seed):
    """Antes el motivo de todos era el mensaje general ('Algunas reglas se
    aplicaron y otras quedaron pendientes.') y no se decia que quedaban reglas."""
    router = seed(app, mac="AA:BB:CC:00:00:FE", ip="192.168.1.1").device_id
    tv = seed(app, mac="AA:BB:CC:00:00:10", ip="192.168.1.30").device_id
    movil = seed(app, mac="AA:BB:CC:00:00:11", ip="192.168.1.31").device_id
    sin_ip = seed(app, mac="AA:BB:CC:00:00:12", ip=None).device_id
    _fuera_de_linea(app, movil)
    _con_control(app, {"192.168.1.1": MOTIVO_ROUTER})

    cuerpo = (await client.post("/api/devices/bulk", json={
        "action": "block", "device_ids": [router, tv, movil, sin_ip, 999999]})).json()

    assert cuerpo["succeeded"] == [tv]
    motivos = {item["device_id"]: item["reason"] for item in cuerpo["failed"]}
    assert motivos[router] == MOTIVO_ROUTER
    assert motivos[movil].startswith(MOTIVO_AUSENTE)
    assert "IP" in motivos[sin_ip] and "no existe" in motivos[999999]
    assert cuerpo["enforcement"]["message"] not in motivos.values()
    # Dos reglas guardadas sin aplicar (router y movil); sin IP y el inexistente
    # no llegaron a tener regla.
    assert "1 de 5 dispositivo(s) procesado(s)." in cuerpo["message"]
    assert "2 regla(s) de bloqueo quedaron guardadas" in cuerpo["message"]
    assert {r["device_id"] for r in app.state.rule_repo.all()} == {router, tv, movil}


async def test_el_lote_sin_privilegios_avisa_de_las_reglas_que_quedan(client, app, seed):
    """Caso limite: no se aplica ninguna y antes solo se leia '0 de 2 procesado(s)'."""
    a = seed(app, mac="AA:BB:CC:00:00:10", ip="192.168.1.30").device_id
    b = seed(app, mac="AA:BB:CC:00:00:11", ip="192.168.1.31").device_id
    _con_control(app)
    app.state.rule_enforcer.control_allowed = False

    cuerpo = (await client.post("/api/devices/bulk",
                                json={"action": "block", "device_ids": [a, b]})).json()

    assert cuerpo["succeeded"] == []
    assert all(MOTIVO_ADMIN in item["reason"] for item in cuerpo["failed"])
    assert cuerpo["message"].startswith("0 de 2 dispositivo(s) procesado(s).")
    assert "2 regla(s) de bloqueo quedaron guardadas" in cuerpo["message"]


async def test_el_lote_que_se_aplica_entero_no_habla_de_reglas_pendientes(client, app, seed):
    a = seed(app, mac="AA:BB:CC:00:00:10", ip="192.168.1.30").device_id
    b = seed(app, mac="AA:BB:CC:00:00:11", ip="192.168.1.31").device_id
    _con_control(app)

    bloqueo = (await client.post("/api/devices/bulk",
                                 json={"action": "block", "device_ids": [a, b]})).json()
    assert bloqueo["message"] == "2 dispositivo(s) procesado(s)." and bloqueo["failed"] == []
    # Las demas acciones conservan su mensaje de siempre.
    vigilar = (await client.post("/api/devices/bulk",
                                 json={"action": "watch", "device_ids": [a, 999999]})).json()
    assert vigilar["message"] == "1 de 2 dispositivo(s) procesado(s)."
