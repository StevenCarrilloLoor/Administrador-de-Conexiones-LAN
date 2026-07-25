"""Acciones sobre varios dispositivos y series temporales del detalle.

Estas rutas nacieron para que administrar 20 equipos no sean 20 clics ni 20
reconciliaciones completas de las reglas. Un fallo parcial NUNCA puede
presentarse como exito: la interfaz necesita saber cual quedo fuera y por que.
"""
import pytest


async def _sembrar(client, app, seed, cuantos=3):
    ids = []
    for indice in range(cuantos):
        resultado = seed(app, mac=f"AA:BB:CC:00:0{indice}:11",
                        ip=f"192.168.1.{20 + indice}", hostname=f"equipo{indice}")
        ids.append(resultado.device_id)
    return ids


# --------------------------------------------------------------------------- #
# Acciones en lote
# --------------------------------------------------------------------------- #
async def test_vigilar_varios_de_una_vez(client, app, seed):
    ids = await _sembrar(client, app, seed)
    r = await client.post("/api/devices/bulk",
                          json={"action": "watch", "device_ids": ids})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["requested"] == len(ids)
    assert sorted(cuerpo["succeeded"]) == sorted(ids)
    assert cuerpo["failed"] == []

    listado = (await client.get("/api/devices")).json()
    assert all(d["is_watched"] for d in listado if d["id"] in ids)

    quitar = await client.post("/api/devices/bulk",
                               json={"action": "unwatch", "device_ids": ids})
    assert quitar.status_code == 200
    listado = (await client.get("/api/devices")).json()
    assert not any(d["is_watched"] for d in listado if d["id"] in ids)


async def test_agrupar_varios_y_luego_quitar_el_grupo(client, app, seed):
    ids = await _sembrar(client, app, seed)
    r = await client.post("/api/devices/bulk",
                          json={"action": "group", "device_ids": ids,
                                "device_group": "sala"})
    assert r.status_code == 200
    listado = (await client.get("/api/devices")).json()
    assert all(d["device_group"] == "sala" for d in listado if d["id"] in ids)

    await client.post("/api/devices/bulk",
                      json={"action": "group", "device_ids": ids, "device_group": ""})
    listado = (await client.get("/api/devices")).json()
    assert all(d["device_group"] is None for d in listado if d["id"] in ids)


async def test_los_ids_repetidos_se_cuentan_una_sola_vez(client, app, seed):
    ids = await _sembrar(client, app, seed, cuantos=2)
    r = await client.post("/api/devices/bulk",
                          json={"action": "watch", "device_ids": ids + ids})
    assert r.json()["requested"] == 2


async def test_un_id_inexistente_no_tumba_al_resto(client, app, seed):
    """El fallo parcial debe reportarse, no silenciarse ni abortar todo."""
    ids = await _sembrar(client, app, seed, cuantos=2)
    r = await client.post("/api/devices/bulk",
                          json={"action": "watch", "device_ids": ids + [999999]})
    cuerpo = r.json()
    assert sorted(cuerpo["succeeded"]) == sorted(ids)
    assert len(cuerpo["failed"]) == 1
    assert cuerpo["failed"][0]["device_id"] == 999999
    assert "no existe" in cuerpo["failed"][0]["reason"].lower()


async def test_bloquear_sin_privilegios_no_se_reporta_como_exito(client, app, seed):
    """La regla se guarda, pero si el bloqueo no se aplica no se puede decir que si.

    En el entorno de pruebas no hay control ARP disponible, que es exactamente el
    caso de un usuario que abrio la aplicacion sin ser administrador.
    """
    ids = await _sembrar(client, app, seed, cuantos=2)
    r = await client.post("/api/devices/bulk",
                          json={"action": "block", "device_ids": ids})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["succeeded"] == []
    assert len(cuerpo["failed"]) == len(ids)
    assert cuerpo["enforcement"] is not None
    listado = (await client.get("/api/devices")).json()
    assert not any(d["is_blocked"] for d in listado if d["id"] in ids)


async def test_bloquear_sin_ip_se_rechaza_con_motivo(client, app, seed):
    resultado = seed(app, mac="AA:BB:CC:00:09:11", ip=None, hostname="sin-ip")
    r = await client.post("/api/devices/bulk",
                          json={"action": "block", "device_ids": [resultado.device_id]})
    fallos = r.json()["failed"]
    assert len(fallos) == 1
    assert "IP" in fallos[0]["reason"]


@pytest.mark.parametrize("cuerpo,esperado", [
    ({"action": "inventada", "device_ids": [1]}, 422),
    ({"action": "group", "device_ids": [1]}, 422),          # falta device_group
    ({"action": "watch", "device_ids": []}, 422),           # seleccion vacia
])
async def test_entradas_invalidas(client, cuerpo, esperado):
    assert (await client.post("/api/devices/bulk", json=cuerpo)).status_code == esperado


# --------------------------------------------------------------------------- #
# Series temporales del detalle
# --------------------------------------------------------------------------- #
async def test_serie_de_latencia_marca_los_huecos_como_nulos(client, app, seed):
    """Un tramo sin mediciones no es latencia 0: dibujarlo como cero mentiria."""
    from datetime import datetime, timedelta, timezone

    device_id = seed(app, mac="AA:BB:CC:00:11:22", ip="192.168.1.40").device_id
    ahora = datetime.now(timezone.utc)
    for minutos in (2, 4, 6):
        app.state.metric_repo.add(device_id, reachable=True, latency_ms=5.0 + minutos,
                                  packet_loss_pct=0.0, ts=ahora - timedelta(minutes=minutos))

    r = await client.get(f"/api/devices/{device_id}/metrics?hours=24&buckets=48")
    assert r.status_code == 200
    datos = r.json()
    assert len(datos["points"]) == 48
    con_datos = [p for p in datos["points"] if p["latency_ms"] is not None]
    vacios = [p for p in datos["points"] if p["latency_ms"] is None]
    assert con_datos, "las mediciones recientes deben aparecer"
    assert vacios, "las horas sin medir deben viajar como null, no como 0"
    assert all(p["samples"] == 0 for p in vacios)
    assert datos["summary"]["samples"] == 3
    assert datos["summary"]["availability_pct"] == 100.0


async def test_serie_de_un_dispositivo_sin_mediciones(client, app, seed):
    device_id = seed(app, mac="AA:BB:CC:00:11:33", ip="192.168.1.41").device_id
    datos = (await client.get(f"/api/devices/{device_id}/metrics")).json()
    assert datos["summary"]["samples"] == 0
    assert datos["summary"]["avg_latency_ms"] is None
    assert all(p["latency_ms"] is None for p in datos["points"])


async def test_serie_de_dispositivo_inexistente(client):
    assert (await client.get("/api/devices/999999/metrics")).status_code == 404


async def test_linea_de_tiempo_recorta_a_la_ventana(client, app, seed):
    """Una sesion abierta hace un mes no puede dibujarse como 30 dias de barra."""
    from datetime import datetime, timedelta, timezone

    device_id = seed(app, mac="AA:BB:CC:00:11:44", ip="192.168.1.42").device_id
    ahora = datetime.now(timezone.utc)
    app.state.event_repo.add(device_id, "connected", ts=ahora - timedelta(days=30))

    datos = (await client.get(f"/api/devices/{device_id}/timeline?hours=24")).json()
    assert datos["hours"] == 24
    assert datos["segments"], "la sesion abierta debe aparecer"
    for tramo in datos["segments"]:
        assert tramo["seconds"] <= 24 * 3600 + 5
        assert tramo["from"] >= datos["window_start"]
    assert 0 <= datos["uptime_pct"] <= 100


async def test_linea_de_tiempo_distingue_sin_datos_de_ausente(client, app, seed):
    """Un equipo detectado hace 2 h no estuvo 'ausente' las 22 anteriores: no se sabe."""
    from datetime import datetime, timedelta, timezone

    device_id = seed(app, mac="AA:BB:CC:00:11:55", ip="192.168.1.43").device_id
    ahora = datetime.now(timezone.utc)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET first_seen = ? WHERE id = ?",
                  ((ahora - timedelta(hours=2)).isoformat(), device_id))

    datos = (await client.get(f"/api/devices/{device_id}/timeline?hours=24")).json()
    conocido = datos["known_from"]
    assert conocido > datos["window_start"], "debe marcarse el tramo del que no hay datos"


async def test_linea_de_tiempo_de_dispositivo_inexistente(client):
    assert (await client.get("/api/devices/999999/timeline")).status_code == 404
