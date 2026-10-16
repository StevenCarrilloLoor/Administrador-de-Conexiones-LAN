"""Correcciones de la verificacion integral: frente del escaner y los datos.

Cada seccion lleva el identificador del hallazgo que cubre, con su caso bueno y
su caso limite. Nada sale a la red: el barrido se sustituye, el cortador ARP es
un doble y los relojes (de pared y monotono) se mueven a mano.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import sqlite3
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

import agent.scanner_service as ss
import api.routers.devices as devices_router
import db.repositories as repositories
from agent.discovery import DiscoveredDevice
from agent.interfaces import ActiveSubnet
from agent.presence_history import analyze_presence
from agent.rule_enforcer import RuleEnforcer
from agent.scanner_service import ScannerService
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
    iso,
)

# Un id que ninguna tabla puede contener: no cabe en un INTEGER de SQLite.
ENORME = 99999999999999999999

QUITO = timezone(timedelta(hours=-5))            # la zona del usuario, sin cambio de hora
# 12:00 en Quito: las pruebas de un dia entero no cruzan la medianoche local.
MARCA = datetime.fromisoformat("2026-10-05T17:00:00+00:00")
HOY = "2026-10-05"


# --------------------------------------------------------------------------- #
# Dobles: reloj y red
# --------------------------------------------------------------------------- #
class _Reloj(datetime):
    """Hora de pared controlable (sustituye a `datetime` en el modulo probado)."""
    actual = MARCA

    @classmethod
    def now(cls, tz=None):
        return cls.actual


class _Tiempo:
    """Reloj de pared y reloj monotono del escaner, movidos a mano."""

    def __init__(self, monkeypatch, inicio: datetime = MARCA):
        _Reloj.actual = inicio
        self.mono = 1000.0
        monkeypatch.setattr(ss, "datetime", _Reloj)
        monkeypatch.setattr(ss, "time", types.SimpleNamespace(monotonic=lambda: self.mono))
        monkeypatch.setattr(repositories, "utcnow", lambda: _Reloj.actual)

    def avanzar(self, segundos: float, pared: float | None = None) -> None:
        """Avanza ambos relojes; `pared` permite que el de pared vaya por libre."""
        self.mono += segundos
        _Reloj.actual = _Reloj.actual + timedelta(
            seconds=segundos if pared is None else pared)

    @property
    def ahora(self) -> datetime:
        return _Reloj.actual


CASA = ActiveSubnet(iface="wifi", local_ip="192.168.100.106", cidr="192.168.100.0/24",
                    gateway="192.168.100.1", host_count=254)


def _equipo(mac, ip, random_mac=False):
    return DiscoveredDevice(mac=mac, ip=ip, iface="wifi", vendor="Cisco Systems, Inc",
                            hostname=None, device_type="Red", is_random_mac=random_mac)


ROUTER = _equipo("28:DE:E5:D0:08:91", "192.168.100.1")
TV = _equipo("38:A5:C9:D0:4A:67", "192.168.100.80")
MOVIL = _equipo("4E:D1:20:00:00:22", "192.168.100.139")
RED_CASA = "192.168.100.0/24@28:DE:E5:D0:08:91"


def _red(monkeypatch, presentes, subnets=(CASA,)):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: list(subnets))
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: list(presentes))


def _servicio(db, **kwargs):
    """Escaner con TTL 90 s e intervalo 30 s (tope del intervalo: 150 s) en Quito."""
    kwargs.setdefault("online_ttl", 90)
    kwargs.setdefault("interval_seconds", 30)
    kwargs.setdefault("local_tz", QUITO)
    return ScannerService(db, **kwargs)


def _ciclos(svc, tiempo, cuantos=1, paso=30):
    for _ in range(cuantos):
        tiempo.avanzar(paso)
        svc.scan_once()


def _eventos(db, mac):
    """Eventos de presencia de un equipo, en orden: (tipo, marca, detalle)."""
    with db.connect() as c:
        return [(row[0], datetime.fromisoformat(row[1]), row[2]) for row in c.execute(
            "SELECT e.event_type, e.timestamp, e.detail FROM connection_events e"
            " JOIN devices d ON d.id = e.device_id WHERE d.mac = ?"
            " AND e.event_type IN ('connected', 'disconnected') ORDER BY e.id", (mac,))]


@pytest.fixture
def api_fija(app, monkeypatch):
    """La API con el reloj clavado en MARCA y la zona de Quito."""
    _Reloj.actual = MARCA
    monkeypatch.setattr(devices_router, "datetime", _Reloj)
    app.state.scanner.local_tz = QUITO
    return app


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
MOTIVO_AUSENTE = "El dispositivo no está en línea"
MOTIVO_ADMIN = "requiere ejecutar la aplicación como administrador"


def _con_control(app, rechazos=None):
    app.state.rule_enforcer.cutter = _Cortador(rechazos)
    app.state.rule_enforcer.control_allowed = True
    # La app de pruebas arranca con el escaneo automatico desactivado; estas
    # pruebas cubren el motivo "no esta en linea", que solo es puerta con el
    # escaneo activo (ver control-CO3). Se fija aqui para probar ese caso.
    app.state.rule_enforcer.scan_enabled = True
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


# --------------------------------------------------------------------------- #
# DA6 (contrato 5): la salud de un equipo sin conexion no se publica como actual
# --------------------------------------------------------------------------- #
def _visto_hace(app, device_id, **hace):
    cuando = datetime.now(timezone.utc) - timedelta(**hace)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (iso(cuando), device_id))
    return cuando


async def test_la_lista_no_publica_la_latencia_vieja_de_un_equipo_sin_conexion(
        client, app, seed):
    """El caso real: 21 equipos de otras redes, sin conexion desde hacia 65-70
    dias, salian con 'reachable: true' y su ultimo ping en la columna."""
    apagado = seed(app, mac="AA:BB:CC:00:06:01", ip="192.168.1.61").device_id
    visto = _visto_hace(app, apagado, days=65)
    medido = visto + timedelta(minutes=2)
    app.state.metric_repo.add(apagado, reachable=True, latency_ms=60.0,
                              packet_loss_pct=50.0, ts=medido)

    for ruta, extraer in (("/api/devices", lambda datos: datos[0]),
                          (f"/api/devices/{apagado}", lambda datos: datos)):
        equipo = extraer((await client.get(ruta)).json())
        assert equipo["online"] is False
        assert equipo["reachable"] is None and equipo["latency_ms"] is None
        assert equipo["packet_loss_pct"] is None
        assert equipo["metric_at"] == iso(medido), "se conserva de cuando es la muestra"
    # La exportacion sale de la misma lista.
    exportado = (await client.get("/api/export/devices.json")).json()[0]
    assert exportado["latency_ms"] is None and exportado["metric_at"] == iso(medido)


async def test_un_equipo_en_linea_conserva_su_ultima_muestra(client, app, seed):
    """Caso bueno, y el limite del contrato: en linea vale aunque sea antigua."""
    vivo = seed(app, mac="AA:BB:CC:00:06:02", ip="192.168.1.62").device_id
    ahora = datetime.now(timezone.utc)
    app.state.metric_repo.add(vivo, reachable=True, latency_ms=1.7, packet_loss_pct=0.0,
                              ts=ahora - timedelta(hours=3))

    equipo = (await client.get("/api/devices")).json()[0]

    assert equipo["online"] is True
    assert (equipo["reachable"], equipo["latency_ms"], equipo["packet_loss_pct"]) == (
        True, 1.7, 0.0)


async def test_recien_desconectado_con_muestra_reciente_aun_la_muestra(client, app, seed):
    """Caso limite: fuera del TTL pero medido hace 5 min (ventana: 3 rondas de
    salud, minimo 10 min) se publica; pasada la ventana, ya no."""
    equipo_id = seed(app, mac="AA:BB:CC:00:06:03", ip="192.168.1.63").device_id
    _visto_hace(app, equipo_id, minutes=5)
    ahora = datetime.now(timezone.utc)
    app.state.metric_repo.add(equipo_id, reachable=False, latency_ms=None,
                              packet_loss_pct=100.0, ts=ahora - timedelta(minutes=5))

    reciente = (await client.get(f"/api/devices/{equipo_id}")).json()
    assert reciente["online"] is False
    assert reciente["reachable"] is False and reciente["packet_loss_pct"] == 100.0

    with app.state.db.connect() as c:
        c.execute("UPDATE device_metrics SET timestamp = ?",
                  (iso(ahora - timedelta(minutes=11)),))
    pasada = (await client.get(f"/api/devices/{equipo_id}")).json()
    assert pasada["reachable"] is None and pasada["packet_loss_pct"] is None
    assert pasada["metric_at"] is not None


def test_la_ventana_de_la_salud_sigue_a_health_interval():
    """Mismo criterio que la latencia de la portada: 3 rondas, minimo 10 min."""
    assert devices_router.metric_window_minutes(60) == 10
    assert devices_router.metric_window_minutes(300) == 15
    assert devices_router.metric_window_minutes(None) == 10
    fila = {"id": 1, "mac": "AA:BB:CC:00:06:04", "ip": "192.168.1.64",
            "last_seen": iso(datetime.now(timezone.utc) - timedelta(hours=2))}
    muestra = {"reachable": True, "latency_ms": 4.0, "packet_loss_pct": 0.0,
               "timestamp": iso(datetime.now(timezone.utc) - timedelta(minutes=12))}
    # Con salud cada 5 min la ventana es de 15: una muestra de hace 12 aun vale.
    lenta = devices_router.to_device_out(fila, 90, metric=muestra, local_macs=frozenset(),
                                         health_interval=300)
    normal = devices_router.to_device_out(fila, 90, metric=muestra, local_macs=frozenset(),
                                          health_interval=60)
    assert lenta["latency_ms"] == 4.0 and normal["latency_ms"] is None
    assert normal["metric_at"] == muestra["timestamp"]


# --------------------------------------------------------------------------- #
# DA4: el arrastre de la lista es un evento de presencia; la exportacion, totales
# --------------------------------------------------------------------------- #
def _antiguo(app, mac, ip, *, dias=80):
    """Equipo conocido desde hace `dias` y visto ahora mismo (en linea)."""
    ahora = datetime.now(timezone.utc)
    dev = app.state.device_repo.upsert_seen(mac, ip, None, None, None, False,
                                            seen_at=ahora - timedelta(days=dias)).device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(ahora - timedelta(seconds=5)), dev))
    return dev, ahora


async def _lista_y_detalle(client, dev):
    lista = {d["id"]: d for d in (await client.get("/api/devices")).json()}[dev]
    return lista, (await client.get(f"/api/devices/{dev}")).json()


async def test_el_alta_con_cambio_de_ip_en_la_misma_marca_no_se_pierde(client, app):
    """El escaner escribe 'connected' y, con la MISMA marca y un id mayor,
    'ip_changed' (ids 3195 y 3196 de la base real). Con la sesion abierta mas de
    8 dias el arrastre era ese cambio de IP y la lista decia 'desde hace 80 dias'."""
    dev, ahora = _antiguo(app, "38:A5:C9:D0:4A:67", "192.168.100.77")
    alta = ahora - timedelta(days=9, hours=1)
    app.state.event_repo.add(dev, "connected", detail="IP 192.168.100.77", ts=alta)
    app.state.event_repo.add(dev, "ip_changed",
                             detail="192.168.100.50 -> 192.168.100.77", ts=alta)

    lista, detalle = await _lista_y_detalle(client, dev)

    assert detalle["connected_since"] == iso(alta) and detalle["session_source"] == "event"
    assert lista["connected_since"] == iso(alta), "antes: first_seen, hace 80 dias"
    assert lista["session_source"] == "event"
    assert abs(lista["current_session_seconds"] - 9 * 86400 - 3600) < 60
    assert lista["connection_count"] == detalle["connection_count"] == 1


async def test_un_cambio_de_ip_a_mitad_de_una_sesion_larga_tampoco(client, app):
    """Caso limite: el ultimo evento antes de la ventana es un cambio de IP
    posterior al alta; y un equipo de control sin cambio de IP sale igual."""
    dev, ahora = _antiguo(app, "38:A5:C9:D0:4A:67", "192.168.100.77")
    control, _ = _antiguo(app, "38:A5:C9:95:5E:68", "192.168.100.78")
    alta = ahora - timedelta(days=12)
    for equipo in (dev, control):
        app.state.event_repo.add(equipo, "connected", ts=alta)
    app.state.event_repo.add(dev, "ip_changed", ts=ahora - timedelta(days=10))
    app.state.event_repo.add(dev, "ip_changed", ts=ahora - timedelta(days=2))   # y otro dentro

    for equipo in (dev, control):
        lista, detalle = await _lista_y_detalle(client, equipo)
        assert lista["connected_since"] == detalle["connected_since"] == iso(alta)
        assert lista["long_connection"] is True


def test_el_arrastre_es_el_ultimo_evento_de_presencia(db):
    """El repositorio, sin la API: un 'ip_changed' nunca es el arrastre, y un
    equipo que solo tiene cambios de IP antes de la ventana no arrastra nada."""
    devices, events = DeviceRepository(db), ConnectionEventRepository(db)
    ahora = datetime.now(timezone.utc)
    uno, dos, tres = (devices.upsert_seen(f"AA:BB:CC:00:04:0{i}", f"192.168.1.{i}", None,
                                          None, None, False).device_id for i in (1, 2, 3))
    baja = events.add(uno, "disconnected", ts=ahora - timedelta(days=20))
    events.add(uno, "ip_changed", ts=ahora - timedelta(days=15))
    dentro = events.add(uno, "connected", ts=ahora - timedelta(days=1))
    events.add(dos, "ip_changed", ts=ahora - timedelta(days=30))
    alta = events.add(tres, "connected", ts=ahora - timedelta(days=9))
    events.add(tres, "connected", ts=ahora - timedelta(days=40))       # mas antigua: no

    ventana = events.map_by_device(window_days=8)

    assert [e["id"] for e in ventana[uno]] == [baja, dentro]
    assert dos not in ventana
    assert [e["id"] for e in ventana[tres]] == [alta]
    assert len(events.map_by_device()[uno]) == 3, "sin ventana sigue saliendo todo"


async def test_la_exportacion_da_los_mismos_totales_que_el_detalle(client, app):
    """Antes: connection_count 0 y last_disconnected vacio en 95 de 98 equipos
    (toda sesion acabada hace mas de 8 dias quedaba fuera de la ventana)."""
    ahora = datetime.now(timezone.utc)
    dev = app.state.device_repo.upsert_seen(
        "AA:BB:CC:00:04:10", "192.168.1.40", None, None, None, False,
        seen_at=ahora - timedelta(days=60)).device_id
    for dias, minutos in ((30, 50), (20, 15), (12, 450)):     # tres sesiones antiguas
        inicio = ahora - timedelta(days=dias)
        app.state.event_repo.add(dev, "connected", ts=inicio)
        app.state.event_repo.add(dev, "disconnected", ts=inicio + timedelta(minutes=minutos))
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(ahora - timedelta(days=12) + timedelta(minutes=450)), dev))

    detalle = (await client.get(f"/api/devices/{dev}")).json()
    en_json = (await client.get("/api/export/devices.json")).json()[0]
    filas = list(csv.DictReader(io.StringIO(
        (await client.get("/api/export/devices.csv")).text)))

    assert detalle["connection_count"] == 3 and detalle["last_session_seconds"] == 450 * 60
    for campo in ("connection_count", "last_disconnected", "last_session_seconds",
                  "connections_24h", "connections_7d", "connected_since"):
        assert en_json[campo] == detalle[campo], campo
    assert filas[0]["connection_count"] == "3"
    assert filas[0]["last_disconnected"] == detalle["last_disconnected"]
    assert filas[0]["last_session_seconds"] == str(450 * 60)


async def test_la_lista_sigue_leyendo_solo_la_ventana(client, app, monkeypatch):
    """Caso limite: el historial completo es solo para la exportacion; el
    refresco del panel no vuelve a materializar todos los eventos."""
    pedidos = []
    original = app.state.event_repo.map_by_device

    def espia(window_days=None):
        pedidos.append(window_days)
        return original(window_days=window_days)

    monkeypatch.setattr(app.state.event_repo, "map_by_device", espia)
    await client.get("/api/devices")
    devices_router.build_device_list(app.state)                       # WebSocket
    await client.get("/api/export/devices.json")
    await client.get("/api/export/devices.csv")
    devices_router.build_device_list(app.state, full_history=True)    # a peticion

    assert pedidos == [devices_router.PRESENCE_WINDOW_DAYS,
                       devices_router.PRESENCE_WINDOW_DAYS, None, None, None]


# --------------------------------------------------------------------------- #
# Contrato 7: lo anterior al registro de tramos es "sin datos", no un blanco
# --------------------------------------------------------------------------- #
def _hace(horas=0, segundos=0):
    return MARCA - timedelta(hours=horas, seconds=segundos)


def _tramo_de_casa(st, desde: datetime, hasta: datetime) -> None:
    """Tramo de escaneo [desde, hasta] en el que se observo la red de casa."""
    run = st.daily_repo.touch_run(None, desde, extend=False, networks=RED_CASA)
    st.daily_repo.touch_run(run, hasta, extend=True, networks=RED_CASA)


def _en_casa(st, equipo, *, conocido_hace_dias=3, en_linea=True) -> int:
    dev = st.device_repo.upsert_seen(equipo.mac, equipo.ip, None, None, None, False,
                                     seen_at=MARCA - timedelta(days=conocido_hace_dias)
                                     ).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, dev)])
    if en_linea:
        with st.db.connect() as c:
            c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                      (iso(MARCA - timedelta(seconds=5)), dev))
    return dev


async def test_el_tiempo_anterior_al_primer_tramo_sale_como_sin_datos(client, api_fija):
    """El caso real: el primer dia tras estrenar el registro, 22 de las 24
    horas de la barra quedaban en blanco, que el panel pinta como ausencia."""
    st = api_fija.state
    dev = _en_casa(st, TV)
    _tramo_de_casa(st, _hace(2), _hace(0, 10))          # el registro empezo hace 2 h
    st.event_repo.add(dev, "connected", ts=_hace(20))   # sesion de antes del registro
    st.event_repo.add(dev, "disconnected", ts=_hace(18))
    st.event_repo.add(dev, "connected", ts=_hace(2))

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()

    assert datos["unobserved"] == [
        {"from": _hace(24).isoformat(), "to": _hace(20).isoformat(), "seconds": 4 * 3600},
        {"from": _hace(18).isoformat(), "to": _hace(2).isoformat(), "seconds": 16 * 3600},
    ]
    # La sesion antigua se sigue pintando; lo observado y el porcentaje no cambian.
    assert [s["seconds"] for s in datos["segments"]] == [2 * 3600, 2 * 3600]
    assert datos["observed_seconds"] == 2 * 3600
    assert datos["online_observed_seconds"] == 2 * 3600 and datos["presence_pct"] == 100.0
    # Ningun tramo "sin datos" pisa una sesion ni empieza antes de conocerse el equipo.
    for hueco in datos["unobserved"]:
        assert hueco["from"] >= datos["known_from"]
        assert all(hueco["to"] <= s["from"] or hueco["from"] >= s["to"]
                   for s in datos["segments"])


async def test_una_sesion_que_cruza_el_inicio_del_registro_no_deja_hueco(client, api_fija):
    """Caso limite: en linea desde antes del registro y sin baja; y el hueco
    previo se une al de un equipo cuya red no se observa en el primer tramo."""
    st = api_fija.state
    dev = _en_casa(st, TV)
    lejano = st.device_repo.upsert_seen("AA:BB:CC:00:07:01", "192.168.0.50", None, None,
                                        None, False,
                                        seen_at=MARCA - timedelta(days=3)).device_id
    _tramo_de_casa(st, _hace(2), _hace(0, 10))
    st.event_repo.add(dev, "connected", ts=_hace(5))

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()
    assert datos["unobserved"] == [
        {"from": _hace(24).isoformat(), "to": _hace(5).isoformat(), "seconds": 19 * 3600}]
    assert datos["observed_seconds"] == 2 * 3600 and datos["presence_pct"] == 100.0

    otra = (await client.get(f"/api/devices/{lejano}/timeline?hours=24")).json()
    assert otra["unobserved"] == [
        {"from": otra["window_start"], "to": otra["window_end"], "seconds": 24 * 3600}]
    assert otra["observed_seconds"] == 0 and otra["presence_pct"] is None


async def test_si_el_registro_no_empieza_dentro_de_la_ventana_nada_cambia(client, api_fija):
    """Casos limite: registro anterior a la ventana, equipo conocido despues
    de empezar el registro, y sin ningun tramo registrado."""
    st = api_fija.state
    dev = _en_casa(st, TV)
    st.event_repo.add(dev, "connected", ts=_hace(1))

    sin_registro = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()
    assert sin_registro["unobserved"] == [] and sin_registro["presence_pct"] is None

    _tramo_de_casa(st, _hace(30), _hace(0, 10))         # empezo antes de la ventana
    antiguo = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()
    assert antiguo["unobserved"] == [] and antiguo["observed_seconds"] == 24 * 3600

    # Equipo visto por primera vez hace 1 h, con el registro ya en marcha: lo
    # anterior a conocerse no es "sin datos", el equipo no existia.
    nuevo = _en_casa(st, MOVIL, conocido_hace_dias=0)
    with st.db.connect() as c:
        c.execute("UPDATE devices SET first_seen = ? WHERE id = ?", (iso(_hace(1)), nuevo))
    st.event_repo.add(nuevo, "connected", ts=_hace(1))
    reciente = (await client.get(f"/api/devices/{nuevo}/timeline?hours=24")).json()
    assert reciente["unobserved"] == [] and reciente["known_from"] == _hace(1).isoformat()


# --------------------------------------------------------------------------- #
# CI1: tras stop(), un ciclo en vuelo no guarda, no reconcilia y no avisa
# --------------------------------------------------------------------------- #
class _Control:
    """Reconciliador simulado que anota lo que se le pide.

    Con `shutdown` es el del contrato 8; sin el, el de antes (solo stop_all).
    """

    def __init__(self, con_shutdown=True):
        self.llamadas = []
        if con_shutdown:
            self.shutdown = self._shutdown

    def reconcile(self):
        self.llamadas.append("reconcile")
        return {"status": "inactive"}

    def stop_all(self):
        self.llamadas.append("stop_all")
        return []

    def _shutdown(self):
        self.llamadas.append("shutdown")
        return []


class _Avisos:
    def __init__(self):
        self.enviadas = []

    def notify(self, title, message):
        self.enviadas.append((title, message))


class _Sondeo:
    """Doble de los servicios de salud e identificacion."""

    def __init__(self):
        self.pedidos = []

    def refresh(self, device_ids=None):
        self.pedidos.append(device_ids)
        return {"ok": True}


def _ciclo_en_vuelo(monkeypatch, svc, presentes):
    """Lanza scan_once en otro hilo y lo deja parado DENTRO del descubrimiento."""
    dentro, soltar, salida = threading.Event(), threading.Event(), {}

    def descubrir(subnets=None, timeout=3.0, **_):
        dentro.set()
        assert soltar.wait(10), "la prueba no solto el ciclo"
        return list(presentes)

    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA])
    monkeypatch.setattr(ss, "discover", descubrir)
    hilo = threading.Thread(target=lambda: salida.update(r=svc.scan_once()), daemon=True)
    hilo.start()
    assert dentro.wait(5), "el ciclo no llego al descubrimiento"
    return hilo, soltar, salida


def _filas_de(db, tabla) -> int:
    with db.connect() as c:
        return int(c.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0])


@pytest.mark.parametrize("con_shutdown", [True, False])
def test_un_ciclo_en_vuelo_se_descarta_entero_tras_el_cierre(db, monkeypatch, con_shutdown):
    """El registro real: 'ScannerService detenido' a las 13:21:49 y 'Escaneo: 3
    en linea' a las 13:21:53, con el ciclo guardado y las reglas reconciliadas
    despues del cierre."""
    control, avisos, identidad = _Control(con_shutdown), _Avisos(), _Sondeo()
    difundidos = []
    svc = ScannerService(db, rule_enforcer=control, notifier=avisos,
                         identity_service=identidad, broadcast=difundidos.append,
                         online_ttl=90, interval_seconds=30)
    conocido = svc.devices.upsert_seen(TV.mac, "192.168.100.81", None, None, None, False,
                                       seen_at=MARCA).device_id
    hilo, soltar, salida = _ciclo_en_vuelo(monkeypatch, svc, [ROUTER, TV, MOVIL])

    svc.stop()                      # no espera al descubrimiento: vuelve enseguida
    parada = ["shutdown"] if con_shutdown else ["stop_all"]
    assert control.llamadas == parada, "contrato 8: shutdown() si existe, si no stop_all()"
    assert hilo.is_alive()
    soltar.set()
    hilo.join(5)

    assert salida["r"] == {"skipped": True, "reason": "servicio detenido"}
    assert control.llamadas == parada, "no se reconcilia despues del cierre"
    fila = svc.devices.get(conocido)
    assert svc.devices.count() == 1, "los dos equipos nuevos no se guardaron"
    assert (fila["ip"], fila["last_seen"]) == ("192.168.100.81", iso(MARCA))
    for tabla in ("connection_events", "alerts", "scan_runs", "device_daily"):
        assert _filas_de(db, tabla) == 0, tabla
    assert avisos.enviadas == [] and difundidos == []
    assert identidad.pedidos == [] and svc._identity_pending == set()
    assert svc.status["last_scan_at"] is None and svc.status["scanning"] is False


def test_el_ciclo_en_vuelo_no_vuelve_a_cortar_lo_que_el_cierre_restauro(db, monkeypatch):
    """Con el reconciliador REAL y una regla activa (la reproduccion del
    hallazgo): al acabar el ciclo, 'cortados' volvia a tener al equipo."""
    devices, rules = DeviceRepository(db), RuleRepository(db)
    dev = devices.upsert_seen(TV.mac, TV.ip, None, None, None, False).device_id
    rules.add("block", device_id=dev)
    cortador = _Cortador()
    control = RuleEnforcer(db, cutter=cortador, control_allowed=True, online_ttl=90)
    svc = ScannerService(db, rule_enforcer=control, online_ttl=90, interval_seconds=30)
    assert svc.enforce_rules()["status"] == "applied"        # caso bueno: en marcha
    assert list(cortador.active) == [TV.mac] and devices.get(dev)["is_blocked"] == 1

    hilo, soltar, salida = _ciclo_en_vuelo(monkeypatch, svc, [ROUTER, TV])
    svc.stop()
    assert cortador.active == {} and devices.get(dev)["is_blocked"] == 0
    soltar.set()
    hilo.join(5)

    assert cortador.active == {}, "antes: ['38:A5:C9:D0:4A:67'] tras stop()"
    assert devices.get(dev)["is_blocked"] == 0
    # El trabajo periodico de reglas (cada 5 s) tampoco, si ya estaba encolado.
    assert svc.enforce_rules() == {} and cortador.active == {}


def test_el_cierre_espera_al_ciclo_que_ya_estaba_guardando(db, monkeypatch):
    """Caso limite: el ciclo paso la guarda y esta escribiendo. Se restaura
    primero, se espera a que termine de guardar y despues ya no hace nada mas."""
    control, avisos, difundidos = _Control(), _Avisos(), []
    svc = ScannerService(db, rule_enforcer=control, notifier=avisos,
                         broadcast=difundidos.append, online_ttl=90, interval_seconds=30)
    svc.devices.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                            seen_at=datetime.now(timezone.utc) - timedelta(days=1))
    original = ScannerService._commit_cycle
    guardando, seguir, salida = threading.Event(), threading.Event(), {}

    def lento(self, *args):
        guardando.set()
        assert seguir.wait(10)
        return original(self, *args)

    monkeypatch.setattr(ScannerService, "_commit_cycle", lento)
    _red(monkeypatch, [ROUTER, TV, MOVIL])      # el movil es nuevo: generaria aviso
    ciclo = threading.Thread(target=lambda: salida.update(r=svc.scan_once()), daemon=True)
    ciclo.start()
    assert guardando.wait(5)
    cierre = threading.Thread(target=svc.stop, daemon=True)
    cierre.start()
    cierre.join(0.4)

    assert cierre.is_alive(), "stop() no vuelve mientras el ciclo esta guardando"
    assert control.llamadas == ["shutdown"], "la restauracion va ANTES de la espera"
    seguir.set()
    cierre.join(5)
    ciclo.join(5)
    assert not cierre.is_alive() and not ciclo.is_alive()
    assert salida["r"]["online_count"] == 3 and svc.devices.count() == 3, "se guardo entero"
    assert _filas_de(db, "alerts") >= 1, "la alerta del ciclo quedo en la base"
    assert control.llamadas == ["shutdown"] and avisos.enviadas == [] and difundidos == []


def test_la_espera_del_cierre_esta_acotada(db, monkeypatch, caplog):
    """Caso limite: si el ciclo se queda colgado guardando, el cierre sigue."""
    monkeypatch.setattr(ss, "STOP_COMMIT_WAIT", 0.2)
    svc = ScannerService(db)
    guardando, seguir = threading.Event(), threading.Event()

    def colgado(self, *args):
        guardando.set()
        seguir.wait(10)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(ScannerService, "_commit_cycle", colgado)
    _red(monkeypatch, [ROUTER])
    ciclo = threading.Thread(target=svc.scan_once, daemon=True)
    ciclo.start()
    assert guardando.wait(5)
    inicio = time.perf_counter()
    with caplog.at_level("WARNING", logger="lanmanager.scanner"):
        svc.stop()
    assert time.perf_counter() - inicio < 2
    assert "seguia guardando" in caplog.text
    seguir.set()
    ciclo.join(5)
    assert svc.status["last_error"] is None, "un fallo durante el cierre no es un error"


def test_tras_el_cierre_ningun_trabajo_toca_la_red_ni_la_base(db, monkeypatch):
    """Los trabajos ya encolados en el planificador pueden arrancar despues
    de stop(): escaneo, reglas, salud, identificacion, defensa, resumen y purga."""
    class Defensa:
        def __init__(self):
            self.lecturas = 0

        def check(self, gateway):
            self.lecturas += 1
            return {"gateway": gateway, "spoofed": True, "baseline": "A", "current": "B"}

    control, avisos, salud, identidad, defensa = (
        _Control(), _Avisos(), _Sondeo(), _Sondeo(), Defensa())
    svc = ScannerService(db, rule_enforcer=control, notifier=avisos, defense=defensa,
                         identity_service=identidad, health_service=salud)
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA])
    # Caso bueno: en marcha, cada trabajo llega a su servicio.
    assert svc.enforce_rules() == {"status": "inactive"}
    assert svc.refresh_health() == {"ok": True} and svc.identify_devices([7]) == {"ok": True}
    assert svc.defense_check()["spoofed"] is True and len(avisos.enviadas) == 1
    assert "days" in svc.rollup_health()
    antes = (list(control.llamadas), list(salud.pedidos), list(identidad.pedidos),
             defensa.lecturas, list(avisos.enviadas), _filas_de(db, "alerts"))

    svc.stop()
    detenido = {"skipped": True, "reason": "servicio detenido"}
    svc._identity_pending.add(9)
    assert svc.scan_once() == detenido
    assert svc.enforce_rules() == {} and svc.refresh_health() == {}
    assert svc.identify_devices([7]) == {} and svc._identify_pending() == {}
    assert svc.defense_check() == {}
    assert svc.rollup_health() == detenido and svc.prune_now() == detenido
    svc._notify("Equipo vigilado caido", "no debe salir")

    assert (control.llamadas[:-1], list(salud.pedidos), list(identidad.pedidos),
            defensa.lecturas, list(avisos.enviadas), _filas_de(db, "alerts")) == antes
    assert control.llamadas[-1] == "shutdown"


def test_una_lectura_de_la_defensa_que_coincide_con_el_cierre_no_alerta(db, monkeypatch):
    """Caso limite: la lectura de la tabla ARP ya estaba en curso al cerrar."""
    avisos = _Avisos()

    class Defensa:
        def check(self, gateway):
            svc.stop()
            return {"gateway": gateway, "spoofed": True, "baseline": "A", "current": "B"}

    svc = ScannerService(db, notifier=avisos, defense=Defensa())
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA])

    svc.defense_check()

    assert _filas_de(db, "alerts") == 0 and avisos.enviadas == []


# --------------------------------------------------------------------------- #
# DA1: tras un hueco sin ciclos, la baja se fecha en la ultima observacion
# --------------------------------------------------------------------------- #
INFERIDO_HUECO = "Inferido: ultima observacion antes de un hueco sin escaneo"
INFERIDO_CIEGA = "Inferido: su red no se pudo observar"


def _sesiones(db, mac, ahora, ttl=90, intervalo=30):
    row = DeviceRepository(db).get_by_mac(mac)
    eventos = ConnectionEventRepository(db).list_for_device(row["id"], limit=2000)
    en_linea = (ahora - datetime.fromisoformat(row["last_seen"])).total_seconds() <= ttl
    return analyze_presence(row, eventos, online=en_linea, now=ahora,
                            connection_accuracy_seconds=intervalo,
                            disconnection_delay_seconds=ttl + intervalo)["sessions"]


def _casa_en_marcha(db, monkeypatch, **kwargs):
    """Router, TV y movil vistos durante 5 ciclos (120 s) desde MARCA."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV, MOVIL])
    svc = _servicio(db, **kwargs)
    svc.scan_once()
    _ciclos(svc, tiempo, 4)
    return svc, tiempo


def test_tras_una_suspension_la_baja_se_fecha_en_la_ultima_observacion(db, monkeypatch):
    """La reproduccion del hallazgo: PC suspendida 8 h con el movil en linea;
    el movil se fue de noche. Antes: sesion de 28920 s (8 h 2 min) para un
    equipo observado 120 s, y de 120 s si en vez de reanudar se reiniciaba."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    ultima = tiempo.ahora                               # MARCA + 120 s
    tiempo.avanzar(8 * 3600)                            # en Windows el monotono sigue contando
    _red(monkeypatch, [ROUTER, TV])

    resumen = svc.scan_once()

    assert [(b["mac"], b.get("inferred")) for b in resumen["disconnected"]] == [
        (MOVIL.mac, True)]
    assert _eventos(db, MOVIL.mac) == [
        ("connected", MARCA, f"IP {MOVIL.ip}"), ("disconnected", ultima, INFERIDO_HUECO)]
    sesion = _sesiones(db, MOVIL.mac, tiempo.ahora)[0]
    assert sesion["duration_seconds"] == 120, "antes: 28920"
    assert sesion["disconnected_at"] == iso(ultima)
    # Los que siguen contestando conservan su sesion abierta, sin eventos nuevos.
    assert [tipo for tipo, _, _ in _eventos(db, TV.mac)] == ["connected"]


def test_una_siesta_corta_se_detecta_con_el_tiempo_despierto(db, monkeypatch):
    """Caso limite: 100 s entre ciclos caben en el tope de 150 s, pero la PC
    durmio 70 de ellos. La baja que se decide ahi tambien va a lo observado."""
    despierto = {"t": 500.0}
    monkeypatch.setattr(ss, "awake_clock", lambda: despierto["t"])
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV, MOVIL])
    svc = _servicio(db)
    svc.scan_once()
    for _ in range(4):
        tiempo.avanzar(30)
        despierto["t"] += 30
        svc.scan_once()
    ultima = tiempo.ahora
    tiempo.avanzar(100)
    despierto["t"] += 30
    _red(monkeypatch, [ROUTER, TV])
    svc.scan_once()

    assert _eventos(db, MOVIL.mac)[-1] == ("disconnected", ultima, INFERIDO_HUECO)


def test_si_el_primer_barrido_tras_el_hueco_sale_ciego_tambien(db, monkeypatch):
    """Wi-Fi aun sin asociar al reanudar: la baja es 'red sin observar', y
    antes se fechaba igualmente al reanudar (sesiones de 8 h para todos)."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    ultima = tiempo.ahora
    tiempo.avanzar(8 * 3600)
    _red(monkeypatch, [], subnets=())

    resumen = svc.scan_once()

    assert {b["mac"] for b in resumen["disconnected"]} == {ROUTER.mac, TV.mac, MOVIL.mac}
    assert all(b["unobserved"] for b in resumen["disconnected"])
    for equipo in (ROUTER, TV, MOVIL):
        assert _eventos(db, equipo.mac)[-1] == ("disconnected", ultima, INFERIDO_CIEGA)
    # La TV vuelve en el barrido siguiente: dos sesiones, ninguna cruza el hueco.
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo)
    sesiones = _sesiones(db, TV.mac, tiempo.ahora)
    assert [(s["connected_at"], s["disconnected_at"]) for s in sesiones] == [
        (iso(tiempo.ahora), None), (iso(MARCA), iso(ultima))]


def test_fallar_solo_el_primer_barrido_al_reanudar_no_estira_la_sesion(db, monkeypatch):
    """Caso limite: el equipo sigue ahi pero aun no ha vuelto al Wi-Fi."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    ultima = tiempo.ahora
    tiempo.avanzar(3600)
    _red(monkeypatch, [ROUTER, MOVIL])                  # la TV no contesta al primero
    svc.scan_once()
    _red(monkeypatch, [ROUTER, TV, MOVIL])
    _ciclos(svc, tiempo)

    assert [(tipo, cuando) for tipo, cuando, _ in _eventos(db, TV.mac)] == [
        ("connected", MARCA), ("disconnected", ultima), ("connected", tiempo.ahora)]
    assert [s["duration_seconds"] for s in _sesiones(db, TV.mac, tiempo.ahora)] == [0, 120]


def test_en_regimen_la_baja_se_sigue_fechando_al_confirmarla(db, monkeypatch):
    """Caso bueno: sin huecos nada cambia. La baja lleva la hora del ciclo que
    la confirma (TTL + un ciclo tras la ultima respuesta) y ningun detalle."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, 4)                             # 120 s sin ver al movil

    assert _eventos(db, MOVIL.mac)[-1] == ("disconnected", tiempo.ahora, None)
    resumen = svc.scan_once()
    assert resumen["disconnected"] == []

    # Caso limite: un ciclo que tarda 100 s (por debajo del tope) no es un hueco.
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, paso=100)
    assert _eventos(db, TV.mac)[-1] == ("disconnected", tiempo.ahora, None)


def test_un_ciclo_saltado_mas_alla_del_tope_si_es_un_hueco(db, monkeypatch):
    """Caso limite: 200 s sin ciclos (el planificador salto varios) superan
    TTL + 2 intervalos; de lo que paso en medio no responde el escaner."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    ultima = tiempo.ahora
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, paso=200)

    assert _eventos(db, MOVIL.mac)[-1] == ("disconnected", ultima, INFERIDO_HUECO)


def test_que_falle_la_presencia_diaria_no_convierte_cada_ciclo_en_un_hueco(db, monkeypatch):
    """Caso limite: los ciclos son regulares pero su contabilidad diaria falla
    (su intervalo ya supera el tope). El hueco se mide entre ciclos GUARDADOS."""
    svc, tiempo = _casa_en_marcha(db, monkeypatch)

    def falla(self, *args):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(ScannerService, "_record_daily", falla)
    _ciclos(svc, tiempo, 6)                             # 180 s sin contabilizar
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, 4)

    assert _eventos(db, MOVIL.mac)[-1] == ("disconnected", tiempo.ahora, None)


def test_la_baja_del_primer_ciclo_tras_arrancar_va_a_la_ultima_observacion(db, monkeypatch):
    """Caso limite: al arrancar el equipo estaba dentro del TTL (sigue en
    linea, sin reconciliar) y el primer barrido, segundos despues, ya no."""
    tiempo = _Tiempo(monkeypatch)
    visto = MARCA - timedelta(seconds=70)
    dev = DeviceRepository(db).upsert_seen(MOVIL.mac, MOVIL.ip, None, None, None, False,
                                           seen_at=visto).device_id
    ConnectionEventRepository(db).add(dev, "connected", ts=MARCA - timedelta(hours=1))
    svc = _servicio(db)
    svc._load_online_baseline(MARCA)                    # lo que hace start()
    assert MOVIL.mac in svc.online_macs()
    tiempo.avanzar(25)                                  # el primer barrido tarda en llegar
    _red(monkeypatch, [ROUTER])
    svc.scan_once()

    assert _eventos(db, MOVIL.mac)[-1] == ("disconnected", visto, INFERIDO_HUECO)


def test_el_aviso_de_un_vigilado_espera_su_gracia_desde_que_se_confirma(db, monkeypatch):
    """La baja se fecha atras, pero el aviso no sale antes de tiempo: la gracia
    cuenta desde el barrido que la confirmo y dice desde cuando no responde."""
    avisos = _Avisos()
    svc, tiempo = _casa_en_marcha(db, monkeypatch, notifier=avisos, down_grace=180,
                                  down_rearm=600)
    svc.devices.set_watched(svc.devices.get_by_mac(MOVIL.mac)["id"], True)
    tiempo.avanzar(3600)
    _red(monkeypatch, [ROUTER, TV])
    svc.scan_once()
    assert svc.status["down_alerts"]["pending"][0]["confirmed_at"] == iso(tiempo.ahora)
    _ciclos(svc, tiempo, 5)
    assert avisos.enviadas == [], "150 s: aun dentro de la gracia"
    _ciclos(svc, tiempo)

    assert len(avisos.enviadas) == 1 and avisos.enviadas[0][0] == "Equipo vigilado caido"
    assert "sin respuesta desde hace 63 min" in avisos.enviadas[0][1]


# --------------------------------------------------------------------------- #
# DA3: la red es su gateway, no solo su rango (bajas, avisos e inventario)
# --------------------------------------------------------------------------- #
# OTRA red fisica con el MISMO rango y la misma IP de gateway que la de casa.
OTRO_ROUTER = _equipo("F4:F2:6D:11:22:33", "192.168.100.1")
VECINO = _equipo("9C:9C:1F:00:00:44", "192.168.100.50")
OTRO_VECINO = _equipo("9C:9C:1F:00:00:45", "192.168.100.51")


def _alertas(db, tipo):
    with db.connect() as c:
        return [dict(row) for row in c.execute(
            "SELECT * FROM alerts WHERE alert_type = ? ORDER BY id", (tipo,))]


def _casa_conocida(db, monkeypatch, **kwargs):
    """Casa inventariada hace semanas, con la TV vigilada, y 5 ciclos en marcha."""
    tiempo = _Tiempo(monkeypatch)
    repo = DeviceRepository(db)
    for equipo in (ROUTER, TV):
        repo.upsert_seen(equipo.mac, equipo.ip, None, None, None, False,
                         seen_at=MARCA - timedelta(days=20))
    repo.set_watched(repo.get_by_mac(TV.mac)["id"], True)
    avisos = _Avisos()
    kwargs.setdefault("down_grace", 180)
    kwargs.setdefault("down_rearm", 600)
    svc = _servicio(db, notifier=avisos, **kwargs)
    _red(monkeypatch, [ROUTER, TV])
    svc.scan_once()
    _ciclos(svc, tiempo, 4)
    assert svc.daily.gateways() == {1: ROUTER.mac, 2: ROUTER.mac}
    return svc, tiempo, avisos


def test_en_otra_red_con_el_mismo_rango_no_se_avisa_de_caidas_falsas(db, monkeypatch):
    """La reproduccion del hallazgo: cambio de Wi-Fi a una red 192.168.100.0/24
    con otro router. Antes: baja real de la TV de casa, alerta device_down, aviso
    'Equipo vigilado caido' y una alerta warning por cada equipo ajeno."""
    svc, tiempo, avisos = _casa_conocida(db, monkeypatch)
    _red(monkeypatch, [OTRO_ROUTER, VECINO])
    resumen = {}
    for _ in range(14):                                  # 7 min: TTL, gracia y de sobra
        tiempo.avanzar(30)
        resumen = svc.scan_once() or resumen

    assert resumen["blind_networks"] == [], "el barrido funciona: contesta 'el gateway'"
    assert _eventos(db, TV.mac)[-1][0::2] == ("disconnected", INFERIDO_CIEGA)
    assert _eventos(db, ROUTER.mac)[-1][0::2] == ("disconnected", INFERIDO_CIEGA)
    assert _alertas(db, "device_down") == []
    assert svc.status["down_alerts"]["pending"] == []
    nuevos = _alertas(db, "new_device")
    assert len(nuevos) == 1, "los equipos ajenos entran como inventario, no uno por uno"
    assert nuevos[0]["severity"] == "info" and nuevos[0]["device_id"] is None
    assert "Inventario inicial de 192.168.100.0/24: 2 equipo(s)" in nuevos[0]["message"]
    assert avisos.enviadas == []

    # De vuelta en casa la TV ya no esta: ahora si es su red, y se avisa.
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 12)
    assert len(_alertas(db, "device_down")) == 0, "sigue de baja: nada nuevo que confirmar"
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, 2)
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 12)
    caidas = _alertas(db, "device_down")
    assert len(caidas) == 1 and [a[0] for a in avisos.enviadas] == ["Equipo vigilado caido"]
    assert _eventos(db, TV.mac)[-1][2] is None, "baja real: observada en su red"
    assert len(_alertas(db, "new_device")) == 1, "volver a casa no es una red nueva"


def test_al_abrir_el_portatil_en_la_otra_red_tampoco(db, monkeypatch):
    """El caso tipico: suspendido durante el traslado. La baja se fecha en lo
    ultimo que se observo en casa y no hay aviso de caida."""
    svc, tiempo, avisos = _casa_conocida(db, monkeypatch)
    en_casa = tiempo.ahora
    tiempo.avanzar(2 * 3600)
    _red(monkeypatch, [OTRO_ROUTER, VECINO])
    svc.scan_once()
    _ciclos(svc, tiempo, 8)

    assert _eventos(db, TV.mac)[-1] == ("disconnected", en_casa, INFERIDO_CIEGA)
    assert _alertas(db, "device_down") == [] and avisos.enviadas == []
    assert len(_alertas(db, "new_device")) == 1


def test_un_aviso_pendiente_espera_mientras_la_pc_esta_en_otra_red(db, monkeypatch):
    """Caso limite: la baja se confirmo en casa y, durante la gracia, la PC se
    va a la otra red. Alli no se sabe si el equipo volvio."""
    svc, tiempo, avisos = _casa_conocida(db, monkeypatch)
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 4)                              # baja real, aviso pendiente
    assert [p["mac"] for p in svc.status["down_alerts"]["pending"]] == [TV.mac]
    _red(monkeypatch, [OTRO_ROUTER, VECINO])
    _ciclos(svc, tiempo, 10)                             # la gracia vence fuera de casa
    assert _alertas(db, "device_down") == [] and avisos.enviadas == []
    assert [p["mac"] for p in svc.status["down_alerts"]["pending"]] == [TV.mac]

    _red(monkeypatch, [ROUTER])                          # en casa otra vez, y sigue fuera
    _ciclos(svc, tiempo)
    assert len(_alertas(db, "device_down")) == 1


def test_sin_identidad_de_red_sigue_valiendo_el_rango(db, monkeypatch):
    """Casos limite: una fila anterior a esta version (sin red anotada) y una
    subred sin gateway identificable se siguen juzgando por su rango."""
    svc, tiempo, avisos = _casa_conocida(db, monkeypatch, down_grace=0, down_rearm=0)
    antigua = DeviceRepository(db).upsert_seen(
        MOVIL.mac, MOVIL.ip, None, None, None, False, seen_at=tiempo.ahora).device_id
    DeviceRepository(db).set_watched(antigua, True)
    svc._online_macs.add(MOVIL.mac)                      # en linea, pero nunca anotada
    ciclo = ss._Cycle(now=tiempo.ahora, summary={},
                      observed=[ipaddress.ip_network(CASA.cidr)],
                      observed_ids=[(ipaddress.ip_network(CASA.cidr), OTRO_ROUTER.mac)],
                      gateways={1: ROUTER.mac})
    assert svc._device_observable(ciclo, {"id": 1, "ip": ROUTER.ip}) is False
    assert svc._device_observable(ciclo, {"id": antigua, "ip": MOVIL.ip}) is True
    assert svc._device_observable(ciclo, {"id": 1, "ip": "10.0.0.9"}) is True
    assert svc._device_observable(ciclo, {"id": 1, "ip": None}) is True
    ciclo.observed_ids = [(ipaddress.ip_network(CASA.cidr), None)]
    assert svc._device_observable(ciclo, {"id": 1, "ip": ROUTER.ip}) is True

    _red(monkeypatch, [OTRO_ROUTER, VECINO])
    _ciclos(svc, tiempo, 5)
    assert _eventos(db, MOVIL.mac)[-1][2] is None, "sin red anotada: baja por rango"
    assert [a["device_id"] for a in _alertas(db, "device_down")] == [antigua]

    # Subred sin gateway: no hay con que distinguirla, asi que tambien el rango.
    sin_gateway = ActiveSubnet(iface="wifi", local_ip="192.168.100.106",
                               cidr="192.168.100.0/24", gateway=None, host_count=254)
    _red(monkeypatch, [VECINO, TV], subnets=(sin_gateway,))
    _ciclos(svc, tiempo, 2)
    _red(monkeypatch, [VECINO], subnets=(sin_gateway,))
    _ciclos(svc, tiempo, 5)
    assert _eventos(db, TV.mac)[-1][2] is None
    assert len(_alertas(db, "device_down")) == 2


def test_dos_redes_con_el_mismo_rango_tienen_cada_una_su_inventario(db, monkeypatch):
    """Caso limite: base nueva, primer barrido en casa y el siguiente ya en la
    otra red. El resumen de casa no se amplia con los equipos ajenos."""
    tiempo = _Tiempo(monkeypatch)
    avisos = _Avisos()
    svc = _servicio(db, notifier=avisos)
    _red(monkeypatch, [ROUTER, TV])
    svc.scan_once()
    _red(monkeypatch, [OTRO_ROUTER, VECINO])
    _ciclos(svc, tiempo)
    _red(monkeypatch, [OTRO_ROUTER, VECINO, OTRO_VECINO])
    _ciclos(svc, tiempo)

    mensajes = [a["message"] for a in _alertas(db, "new_device")]
    assert len(mensajes) == 2 and avisos.enviadas == []
    assert "192.168.100.0/24: 2 equipo(s)" in mensajes[0]
    assert "192.168.100.0/24: 3 equipo(s)" in mensajes[1]


# --------------------------------------------------------------------------- #
# DA7: la ventana de inventario no se corta cuando la propia PC entra en la red
# --------------------------------------------------------------------------- #
NUEVA = ActiveSubnet(iface="wifi", local_ip="10.10.10.103", cidr="10.10.10.0/24",
                     gateway="10.10.10.1", host_count=254)
ROUTER_N = _equipo("AC:15:A2:D0:6F:E2", "10.10.10.1")
PC = _equipo("B8:F7:75:D0:6C:DB", "10.10.10.103")
AP = _equipo("30:DE:4B:D0:2B:03", "10.10.10.114")
IMPRESORA = _equipo("30:DE:4B:53:06:04", "10.10.10.115")
TARDIO = _equipo("30:DE:4B:53:06:05", "10.10.10.116")


def _pc_inventariada(db, monkeypatch):
    """La PC se conoce desde julio con la IP de su red anterior (fila real 39)."""
    tiempo = _Tiempo(monkeypatch)
    DeviceRepository(db).upsert_seen(PC.mac, "192.168.0.104", "MARINA_LEGION", None, None,
                                     False, seen_at=MARCA - timedelta(days=65))
    avisos = _Avisos()
    return _servicio(db, notifier=avisos), tiempo, avisos


def test_la_ventana_de_inventario_aguanta_que_la_pc_entre_en_la_red(db, monkeypatch):
    """La reproduccion del hallazgo: la PC contesta en su propio barrido, su
    fila (antigua) pasa a tener una IP del rango nuevo y, desde el segundo
    barrido, la red dejaba de estar en inventario: alerta y aviso por equipo."""
    svc, tiempo, avisos = _pc_inventariada(db, monkeypatch)
    _red(monkeypatch, [ROUTER_N, PC], subnets=(NUEVA,))
    svc.scan_once()
    _red(monkeypatch, [ROUTER_N, PC, AP], subnets=(NUEVA,))
    _ciclos(svc, tiempo)                                 # el AP contesta al segundo
    _red(monkeypatch, [ROUTER_N, PC, AP, IMPRESORA], subnets=(NUEVA,))
    _ciclos(svc, tiempo)                                 # y la impresora al tercero

    alertas = _alertas(db, "new_device")
    assert len(alertas) == 1, "antes: el resumen y una alerta warning por cada tardio"
    assert alertas[0]["severity"] == "info"
    assert "Inventario inicial de 10.10.10.0/24: 3 equipo(s)" in alertas[0]["message"]
    assert avisos.enviadas == []

    # Pasados los 5 minutos desde el primer barrido, un equipo nuevo ya avisa.
    _ciclos(svc, tiempo, 8)                              # 4 min 30 s: aun dentro
    assert len(_alertas(db, "new_device")) == 1
    _ciclos(svc, tiempo)                                 # 5 min justos
    _red(monkeypatch, [ROUTER_N, PC, AP, IMPRESORA, TARDIO], subnets=(NUEVA,))
    _ciclos(svc, tiempo)
    alertas = _alertas(db, "new_device")
    assert [a["severity"] for a in alertas] == ["info", "warning"]
    assert TARDIO.mac in alertas[1]["message"]
    assert [a[0] for a in avisos.enviadas] == ["Dispositivo nuevo en la red"]


def test_el_inventario_sigue_aunque_el_gateway_conteste_tarde(db, monkeypatch):
    """Caso limite: en el primer barrido aun no contesta el router. Cuando lo
    hace, la red pasa a tener identidad y es el MISMO inventario, no otro."""
    svc, tiempo, avisos = _pc_inventariada(db, monkeypatch)
    _red(monkeypatch, [PC, AP], subnets=(NUEVA,))
    svc.scan_once()
    assert svc._inventory_started["10.10.10.0/24"][1] is None
    _red(monkeypatch, [ROUTER_N, PC, AP, IMPRESORA], subnets=(NUEVA,))
    _ciclos(svc, tiempo)

    alertas = _alertas(db, "new_device")
    assert len(alertas) == 1 and "10.10.10.0/24: 3 equipo(s)" in alertas[0]["message"]
    assert svc._inventory_started["10.10.10.0/24"][1] == ROUTER_N.mac
    assert avisos.enviadas == []


def test_una_red_conocida_no_vuelve_a_inventario_por_tener_otro_proceso(db, monkeypatch):
    """Caso limite: lo recordado es solo memoria. Un proceso nuevo, pasada la
    ventana, juzga por lo guardado: la red ya no es nueva."""
    svc, tiempo, avisos = _pc_inventariada(db, monkeypatch)
    _red(monkeypatch, [ROUTER_N, PC], subnets=(NUEVA,))
    svc.scan_once()
    _ciclos(svc, tiempo, 11)                             # 5 min 30 s
    reinicio = _servicio(db, notifier=avisos)
    _red(monkeypatch, [ROUTER_N, PC, AP], subnets=(NUEVA,))
    tiempo.avanzar(30)
    reinicio.scan_once()

    assert [a["severity"] for a in _alertas(db, "new_device")] == ["info", "warning"]
    assert len(avisos.enviadas) == 1


# --------------------------------------------------------------------------- #
# DA2: un silencio breve no es una ausencia, tampoco en la presencia diaria
# --------------------------------------------------------------------------- #
def _diario(db, mac, dia=HOY):
    """(en linea, observado, conexiones) del dia en device_daily, o None."""
    with db.connect() as c:
        row = c.execute(
            "SELECT dd.online_ms, dd.observed_ms, dd.connections FROM device_daily dd"
            " JOIN devices d ON d.id = dd.device_id WHERE d.mac = ? AND dd.day = ?",
            (mac, dia)).fetchone()
    return tuple(row) if row else None


def _en_marcha(db, monkeypatch, inicio=MARCA):
    """Router y movil en linea: primer ciclo y dos mas (60 s contabilizados)."""
    tiempo = _Tiempo(monkeypatch, inicio)
    _red(monkeypatch, [ROUTER, MOVIL])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    return svc, tiempo


def _silencio(svc, tiempo, monkeypatch, ciclos):
    """El movil deja de contestar `ciclos` barridos y vuelve en el siguiente."""
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, ciclos)
    _red(monkeypatch, [ROUTER, MOVIL])
    _ciclos(svc, tiempo)


async def test_un_movil_que_duerme_el_wifi_cuadra_en_las_tres_vistas(client, api_fija,
                                                                    monkeypatch):
    """La reproduccion del hallazgo: silencios de 2-3 min. Antes, para el mismo
    equipo y las mismas horas: sesiones y barra de 24 h '1 sesion, 100 %', y la
    presencia diaria '93,8 % con 30 min ausente y 20 conexiones'."""
    st = api_fija.state
    svc, tiempo = _en_marcha(st.db, monkeypatch, MARCA - timedelta(minutes=40))
    for ciclos in (4, 5, 6, 4, 5, 6):          # 120, 150 y 180 s sin contestar
        _silencio(svc, tiempo, monkeypatch, ciclos)
        _ciclos(svc, tiempo, 5)
    _ciclos(svc, tiempo, int((MARCA - tiempo.ahora).total_seconds()) // 30)
    assert tiempo.ahora == MARCA
    movil = svc.devices.get_by_mac(MOVIL.mac)["id"]

    detalle = (await client.get(f"/api/devices/{movil}")).json()
    linea = (await client.get(f"/api/devices/{movil}/timeline?hours=24")).json()
    diario = (await client.get(f"/api/devices/{movil}/presence?days=1")).json()["series"][-1]

    assert sum(1 for tipo, _, _ in _eventos(st.db, MOVIL.mac) if tipo == "disconnected") == 6
    assert len(detalle["sessions"]) == 1 and detalle["connections_24h"] == 1
    assert detalle["last_disconnected"] is None
    assert linea["presence_pct"] == 100.0 and len(linea["segments"]) == 1
    assert diario["presence_pct"] == 100.0, "antes: 93,8 %"
    assert diario["absent_seconds"] == 0 and diario["connections"] == 0
    assert diario["online_seconds"] == diario["observed_seconds"] == 2400
    assert linea["online_observed_seconds"] == linea["observed_seconds"] == 2400
    assert svc._held == {}, "nada queda retenido una vez resuelto"


def test_una_ausencia_de_verdad_se_escribe_como_ausencia_con_retraso(db, monkeypatch):
    """Caso bueno: pasada la ventana de fusion, lo retenido era ausencia y el
    resultado es el de siempre; solo llega dos minutos mas tarde."""
    svc, tiempo = _en_marcha(db, monkeypatch)                    # visto hasta t = 60 s
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 4)                                      # t = 180: baja confirmada
    assert _eventos(db, MOVIL.mac)[-1][0] == "disconnected"
    assert _diario(db, MOVIL.mac) == (150000, 150000, 0), "el TTL de gracia cuenta en linea"
    _ciclos(svc, tiempo, 4)                                      # t = 300: aun en la ventana
    assert _diario(db, MOVIL.mac) == (150000, 150000, 0), "retenido, sin escribir"
    assert svc._held[MOVIL.mac]["days"] == {HOY: 150000}

    _ciclos(svc, tiempo)                                         # t = 330: la supera
    assert _diario(db, MOVIL.mac) == (150000, 330000, 0)
    assert svc._held == {}
    _ciclos(svc, tiempo, 2)                                      # y sigue ciclo a ciclo
    assert _diario(db, MOVIL.mac) == (150000, 390000, 0)

    _red(monkeypatch, [ROUTER, MOVIL])
    _ciclos(svc, tiempo)
    assert _diario(db, MOVIL.mac) == (180000, 420000, 1), "esta vuelta si es una conexion"
    assert len(_sesiones(db, MOVIL.mac, tiempo.ahora)) == 2
    assert _diario(db, ROUTER.mac) == (420000, 420000, 0)


@pytest.mark.parametrize("ausente,sesiones,esperado", [
    # Baja a los 120 s de silencio; la vuelta llega `ausente` ciclos despues del
    # ultimo avistamiento. Entre la baja y el alta: 120 s (se funden) o 150 s.
    (8, 1, (300000, 300000, 0)),
    (9, 2, (180000, 330000, 1)),
])
def test_el_limite_es_el_mismo_que_el_de_las_sesiones(db, monkeypatch, ausente, sesiones,
                                                     esperado):
    """Caso limite: justo en la ventana (TTL + un intervalo = 120 s) las dos
    vistas dicen 'siguio conectado'; un ciclo mas alla, las dos dicen que no."""
    svc, tiempo = _en_marcha(db, monkeypatch)
    _silencio(svc, tiempo, monkeypatch, ausente - 1)

    assert len(_sesiones(db, MOVIL.mac, tiempo.ahora)) == sesiones
    assert _diario(db, MOVIL.mac) == esperado
    assert svc._held == {}


def test_lo_retenido_que_se_pierde_al_cerrar_queda_sin_datos(db, monkeypatch):
    """Caso limite: no se inventa nada. Ni ausencia ni presencia para el tramo
    que estaba retenido cuando la aplicacion se cerro."""
    svc, tiempo = _en_marcha(db, monkeypatch)
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 6)                                      # baja + 90 s retenidos
    assert svc._held[MOVIL.mac]["days"] == {HOY: 90000}
    svc.stop()

    tiempo.avanzar(30)
    otro = _servicio(db)                                         # la app vuelve a abrirse
    otro.scan_once()
    _ciclos(otro, tiempo, 2)
    assert otro._held == {}
    # 150 s en linea (con la gracia), y de ausencia solo lo que vio el proceso nuevo.
    assert _diario(db, MOVIL.mac) == (150000, 210000, 0)


def test_lo_retenido_se_escribe_en_el_dia_en_que_ocurrio(db, monkeypatch):
    """Caso limite: el silencio cruza la medianoche local (05:00 UTC en Quito)."""
    medianoche = datetime.fromisoformat("2026-10-05T05:00:00+00:00")
    svc, tiempo = _en_marcha(db, monkeypatch, medianoche - timedelta(seconds=210))
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 5)                    # baja a las 04:59:30; ciclo de las 00:00:00
    assert svc._held[MOVIL.mac]["days"] == {"2026-10-04": 30000, HOY: 30000}
    _red(monkeypatch, [ROUTER, MOVIL])
    _ciclos(svc, tiempo)                       # vuelve a las 00:00:30: silencio breve

    assert _diario(db, MOVIL.mac, "2026-10-04") == (180000, 180000, 0)
    assert _diario(db, MOVIL.mac, HOY) == (60000, 60000, 0)
    assert _diario(db, ROUTER.mac, "2026-10-04") == (180000, 180000, 0)


def test_si_falla_la_contabilidad_del_ciclo_de_la_vuelta_no_se_pierde_ni_se_duplica(
        db, monkeypatch):
    """Caso limite: el paso de presencia se deshace justo cuando el equipo
    vuelve. Lo retenido sigue en memoria y se resuelve con la hora de la vuelta."""
    svc, tiempo = _en_marcha(db, monkeypatch)
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 7)                    # baja a los 180 s; 120 s retenidos
    assert svc._held[MOVIL.mac]["days"] == {HOY: 120000}
    original = DailyPresenceRepository.add_cycle

    def falla(self, rows):
        raise sqlite3.OperationalError("disk I/O error")

    _red(monkeypatch, [ROUTER, MOVIL])
    with monkeypatch.context() as parche:
        parche.setattr(DailyPresenceRepository, "add_cycle", falla)
        _ciclos(svc, tiempo)                   # vuelve a los 120 s de la baja: breve
    assert _diario(db, MOVIL.mac) == (150000, 150000, 0), "el paso entero se deshizo"
    assert svc._held[MOVIL.mac]["returned_at"] == tiempo.ahora
    assert DailyPresenceRepository.add_cycle is original

    _ciclos(svc, tiempo, 2)                    # el siguiente recupera el intervalo
    assert _diario(db, MOVIL.mac) == (360000, 360000, 0)
    assert _diario(db, ROUTER.mac) == (360000, 360000, 0)
    assert svc._held == {}


def test_un_hueco_durante_la_retencion_no_convierte_la_ausencia_en_presencia(db,
                                                                            monkeypatch):
    """Caso limite: PC suspendida con una ausencia retenida. Al reanudar la
    ventana ya paso: lo retenido se observo como ausencia y asi se escribe."""
    svc, tiempo = _en_marcha(db, monkeypatch)
    _red(monkeypatch, [ROUTER])
    _ciclos(svc, tiempo, 5)                    # baja + 60 s retenidos
    tiempo.avanzar(3600)
    _red(monkeypatch, [ROUTER, MOVIL])         # al reanudar el movil esta de vuelta
    svc.scan_once()

    assert _diario(db, MOVIL.mac) == (150000, 210000, 0), "y tras un hueco no hay conexion"
    assert len(_sesiones(db, MOVIL.mac, tiempo.ahora)) == 2
    assert svc._held == {}
