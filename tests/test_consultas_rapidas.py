"""Consultas calientes reescritas: mismo resultado que la version ingenua.

Cada reescritura por rendimiento se compara con un calculo de fuerza bruta en
Python sobre datos con empates de marca de tiempo, que es donde una consulta
"optimizada" suele equivocarse.
"""
import random
from datetime import datetime, timedelta, timezone

import pytest

from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DeviceMetricRepository,
    DeviceProfileRepository,
    DeviceRepository,
    RuleRepository,
    iso,
)


def _equipos(db, cuantos):
    devices = DeviceRepository(db)
    return [devices.upsert_seen(mac=f"AA:BB:CC:00:01:{i:02X}", ip=f"192.168.1.{i + 2}",
                                hostname=None, vendor=None, device_type=None,
                                is_random_mac=False).device_id
            for i in range(cuantos)]


def test_ventana_de_eventos_igual_a_la_fuerza_bruta_con_empates(db):
    ids = _equipos(db, 6)
    events = ConnectionEventRepository(db)
    ahora = datetime.now(timezone.utc)
    rnd = random.Random(3)
    for device_id in ids[:-1]:            # el ultimo equipo no tiene eventos
        for _ in range(30):
            # Marcas redondeadas a la hora: muchos empates exactos.
            cuando = (ahora - timedelta(hours=rnd.randint(0, 24 * 20))).replace(
                minute=0, second=0, microsecond=0)
            events.add(device_id, rnd.choice(["connected", "disconnected", "ip_changed"]),
                       ts=cuando)

    obtenido = events.map_by_device(window_days=8)

    corte = iso(ahora - timedelta(days=8))
    todos = events.map_by_device()
    esperado = {}
    for device_id, lista in todos.items():
        dentro = [e for e in lista if e["timestamp"] >= corte]
        # El arrastre es el ultimo evento DE PRESENCIA anterior a la ventana: un
        # 'ip_changed' no dice si la sesion estaba abierta (ver test_revision_datos).
        fuera = [e for e in lista if e["timestamp"] < corte
                 and e["event_type"] in ("connected", "disconnected")]
        if fuera:
            ultimo = max(fuera, key=lambda e: (e["timestamp"], e["id"]))
            dentro = [ultimo] + dentro
        if dentro:
            esperado[device_id] = sorted(dentro, key=lambda e: (e["timestamp"], e["id"]))
    assert obtenido == esperado
    assert ids[-1] not in obtenido


def test_ventana_sin_historial_previo(db):
    """Equipo con todos sus eventos dentro de la ventana: sin evento de arrastre."""
    (device_id,) = _equipos(db, 1)
    events = ConnectionEventRepository(db)
    events.add(device_id, "connected")
    assert [e["event_type"] for e in events.map_by_device(window_days=8)[device_id]] == [
        "connected"]


def test_resumen_de_salud_igual_a_la_fuerza_bruta(db):
    ids = _equipos(db, 4)
    metrics = DeviceMetricRepository(db)
    ahora = datetime.now(timezone.utc)
    rnd = random.Random(11)
    muestras = []
    for device_id in ids[:3]:             # el cuarto no tiene mediciones
        # 30 h: parte queda fuera de 24 h, y ninguna justo en el limite.
        for minuto in range(10, 60 * 30, 20):
            ok = rnd.random() > 0.2
            lat = round(rnd.uniform(1, 50), 2) if ok else None
            loss = 0.0 if ok else 100.0
            cuando = ahora - timedelta(minutes=minuto)
            metrics.add(device_id, reachable=ok, latency_ms=lat, packet_loss_pct=loss, ts=cuando)
            muestras.append((device_id, cuando, ok, lat, loss))

    obtenido = {fila["device_id"]: fila for fila in metrics.summaries(hours=24)}

    corte = datetime.now(timezone.utc) - timedelta(hours=24)
    assert set(obtenido) == set(ids[:3])
    for device_id in ids[:3]:
        propias = [m for m in muestras if m[0] == device_id and m[1] >= corte]
        lat_ok = [m[3] for m in propias if m[2] and m[3] is not None]
        fila = obtenido[device_id]
        assert fila["samples"] == len(propias)
        # ROUND de SQLite y round() de Python pueden discrepar en el ultimo
        # decimal de un empate: se compara con esa tolerancia.
        assert fila["avg_latency_ms"] == pytest.approx(sum(lat_ok) / len(lat_ok), abs=0.006)
        assert fila["max_latency_ms"] == pytest.approx(max(lat_ok), abs=0.006)
        assert fila["availability_pct"] == pytest.approx(
            100.0 * sum(1 for m in propias if m[2]) / len(propias), abs=0.06)


def test_resumen_de_salud_vacio(db):
    _equipos(db, 2)
    assert DeviceMetricRepository(db).summaries(hours=24) == []


def test_eventos_del_mismo_instante_salen_en_orden_estable(db):
    (device_id,) = _equipos(db, 1)
    events = ConnectionEventRepository(db)
    cuando = datetime.now(timezone.utc)
    primero = events.add(device_id, "connected", ts=cuando)
    segundo = events.add(device_id, "ip_changed", ts=cuando)
    assert [e["id"] for e in events.list_for_device(device_id)] == [segundo, primero]
    assert [e["id"] for e in events.recent(limit=2)] == [segundo, primero]


def test_ultimo_evento_de_un_tipo_por_equipo(db):
    uno, dos, tres = _equipos(db, 3)
    events = ConnectionEventRepository(db)
    ahora = datetime.now(timezone.utc)
    events.add(uno, "disconnected", ts=ahora - timedelta(hours=5))
    events.add(uno, "connected", ts=ahora - timedelta(hours=4))
    events.add(uno, "disconnected", ts=ahora - timedelta(hours=3))
    events.add(dos, "connected", ts=ahora)
    resultado = events.last_of_type([uno, dos, tres, 9999], "disconnected")
    assert resultado == {uno: iso(ahora - timedelta(hours=3))}
    assert events.last_of_type([], "disconnected") == {}


def test_filtros_de_alertas_y_conteo_por_severidad(db):
    (device_id,) = _equipos(db, 1)
    alerts = AlertRepository(db)
    ahora = datetime.now(timezone.utc)
    a = alerts.add("new_device", "a", device_id=device_id, severity="info", ts=ahora)
    b = alerts.add("device_down", "b", device_id=device_id, severity="warning", ts=ahora)
    c = alerts.add("arp_spoof_detected", "c", severity="critical",
                   ts=ahora - timedelta(minutes=1))
    alerts.acknowledge(c)

    assert [x["id"] for x in alerts.query()] == [b, a, c], "mismo instante: id descendente"
    assert [x["id"] for x in alerts.query(acknowledged=False)] == [b, a]
    assert [x["id"] for x in alerts.query(acknowledged=True)] == [c]
    assert [x["id"] for x in alerts.query(severities=["critical", "warning"])] == [b, c]
    assert [x["id"] for x in alerts.query(alert_types=["new_device"])] == [a]
    assert [x["id"] for x in alerts.query(device_id=device_id, limit=1)] == [b]
    assert len(alerts.query(limit=None)) == 3
    assert alerts.unack_by_severity() == {"info": 1, "warning": 1, "critical": 0}
    # list_recent conserva su contrato
    assert [x["id"] for x in alerts.list_recent(include_ack=False)] == [b, a]


def test_conteo_por_severidad_sin_alertas_tiene_todas_las_claves(db):
    assert AlertRepository(db).unack_by_severity() == {"info": 0, "warning": 0, "critical": 0}


def test_lecturas_acotadas_por_id(db):
    uno, dos = _equipos(db, 2)
    DeviceProfileRepository(db).upsert(uno, detected_name="Uno", confidence=80)
    DeviceProfileRepository(db).upsert(dos, detected_name="Dos", confidence=80)
    assert set(DeviceRepository(db).get_many([uno, 12345])) == {uno}
    assert DeviceRepository(db).get_many([]) == {}
    perfiles = DeviceProfileRepository(db).map_for([dos])
    assert list(perfiles) == [dos] and perfiles[dos]["detected_name"] == "Dos"
    assert DeviceProfileRepository(db).map_for([]) == {}


def test_conteo_de_reglas(db):
    (device_id,) = _equipos(db, 1)
    rules = RuleRepository(db)
    assert rules.count() == 0
    rules.add("block", device_id=device_id)
    rules.add("schedule", device_id=device_id, schedule_start="22:00", schedule_end="07:00")
    assert rules.count() == 2 == len(rules.all())
