"""Frente DATOS de la auditoria profunda: inventario, importacion y exportacion,
copias, olvidar equipos y alertas.

Cada bloque reproduce un hallazgo confirmado por un verificador con un caso
bueno y un caso limite.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import api.routers.devices as devices_router
from db.repositories import iso
# El arnes de node del panel (sus pruebas se saltan si no hay node).
from test_revision_panel import con_node, js  # noqa: F401

AHORA = datetime.now(timezone.utc)


def _con_eventos(app, mac, ip, pares, paso_min, sesion_min):
    """Equipo con `pares` sesiones connected/disconnected cada `paso_min` minutos."""
    inicio = AHORA - timedelta(minutes=pares * paso_min + 30)
    dev = app.state.device_repo.upsert_seen(mac, ip, None, None, None, False,
                                            seen_at=inicio).device_id
    filas = []
    for i in range(pares):
        t = inicio + timedelta(minutes=i * paso_min)
        filas.append((dev, "connected", f"IP {ip}", iso(t)))
        filas.append((dev, "disconnected", None, iso(t + timedelta(minutes=sesion_min))))
    with app.state.db.connect() as c:
        c.executemany("INSERT INTO connection_events (device_id, event_type, detail, timestamp)"
                      " VALUES (?, ?, ?, ?)", filas)
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(AHORA - timedelta(minutes=20)), dev))
    return dev


# --------------------------------------------------------------------------- #
# El detalle cuenta todo el historial retenido, como la exportacion, y la
# linea de tiempo corta por fecha y no por numero de filas
# --------------------------------------------------------------------------- #
async def test_el_detalle_patch_y_watch_cuentan_todo_el_historial(client, app):
    dev = _con_eventos(app, "AA:00:00:00:60:01", "10.0.60.1", 1101, 22, 11)   # 2202 eventos
    detalle = (await client.get(f"/api/devices/{dev}")).json()
    exportado = next(e for e in (await client.get("/api/export/devices.json")).json()
                     if e["id"] == dev)
    assert detalle["connection_count"] == exportado["connection_count"] == 1101, \
        "con los 2000 ultimos eventos el detalle daba 1000"
    assert (await client.patch(f"/api/devices/{dev}",
                               json={"notes": "x"})).json()["connection_count"] == 1101
    assert (await client.post(f"/api/devices/{dev}/watch",
                              json={"watched": False})).json()["connection_count"] == 1101
    # Lo que se pinta sigue acotado: 200 eventos y 100 sesiones, las mas recientes.
    assert len(detalle["history"]) == 200 and len(detalle["sessions"]) == 100
    assert detalle["history"][0]["timestamp"] > detalle["history"][-1]["timestamp"]


async def test_un_equipo_sin_eventos_sigue_teniendo_detalle(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:60:02", "10.0.60.2",
                                            None, None, None, False).device_id
    detalle = (await client.get(f"/api/devices/{dev}")).json()
    assert detalle["history"] == [] and detalle["connection_count"] == 1   # sesion en curso
    assert app.state.event_repo.list_for_device(dev, limit=None) == []


async def test_la_linea_de_tiempo_no_pierde_sesiones_con_mas_de_5000_eventos(client, app):
    dev = _con_eventos(app, "AA:00:00:00:60:03", "10.0.60.3", 2601, 16, 8)    # 5202 eventos
    r = (await client.get(f"/api/devices/{dev}/timeline?hours=720")).json()
    assert len(r["segments"]) == 2601, "con el tope de 5000 filas salian 2500"
    assert r["segments"][0]["from"] == r["known_from"], "las primeras horas no son 'sin datos'"
    assert r["online_seconds"] == 2601 * 8 * 60


async def test_la_linea_de_tiempo_ve_la_sesion_abierta_antes_de_la_ventana(client, app):
    """Caso limite: los eventos que deciden el principio de la ventana son
    ANTERIORES a ella. Una sesion abierta hace dos dias, y un microcorte justo
    en el borde (baja 60 s antes, alta 30 s despues: menos que el retraso de
    desconexion, asi que el historial completo lo une en una sola sesion)."""
    cfg = app.state.config
    retraso = cfg.online_ttl + cfg.scan_interval
    inicio = AHORA - timedelta(hours=24)
    repo = app.state.device_repo
    abierta = repo.upsert_seen("AA:00:00:00:60:04", "10.0.60.4", None, None, None, False,
                               seen_at=AHORA - timedelta(days=2)).device_id
    app.state.event_repo.add(abierta, "connected", ts=AHORA - timedelta(days=2))
    repo.upsert_seen("AA:00:00:00:60:04", "10.0.60.4", None, None, None, False)

    borde = repo.upsert_seen("AA:00:00:00:60:05", "10.0.60.5", None, None, None, False,
                             seen_at=AHORA - timedelta(days=2)).device_id
    app.state.event_repo.add(borde, "connected", ts=AHORA - timedelta(days=2))
    app.state.event_repo.add(borde, "disconnected", ts=inicio - timedelta(seconds=60))
    app.state.event_repo.add(borde, "connected", ts=inicio + timedelta(seconds=30))
    repo.upsert_seen("AA:00:00:00:60:05", "10.0.60.5", None, None, None, False)
    assert 90 <= retraso, "el caso necesita un hueco menor que el retraso"

    for dev in (abierta, borde):
        r = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()
        assert len(r["segments"]) == 1, dev
        assert r["segments"][0]["from"] == r["window_start"], dev
        assert r["segments"][0]["active"] is True


# --------------------------------------------------------------------------- #
# PATCH y /watch: si el equipo se olvida en mitad de la peticion, 404 (no 500)
# --------------------------------------------------------------------------- #
def _olvidar_al_escribir(app, monkeypatch, metodo):
    """El olvido se cuela entre la comprobacion de la ruta y su escritura."""
    repo = app.state.device_repo
    original = getattr(repo, metodo)

    def escribir_tras_olvidar(device_id, *args, **kwargs):
        repo.delete_many([device_id])
        return original(device_id, *args, **kwargs)
    monkeypatch.setattr(repo, metodo, escribir_tras_olvidar)


@pytest.mark.parametrize("metodo, ruta, cuerpo", [
    ("update_meta", "", {"custom_name": "Tele"}),
    ("set_watched", "/watch", {"watched": True}),
])
async def test_editar_un_equipo_que_se_olvida_a_la_vez_da_404(client, app, monkeypatch,
                                                             metodo, ruta, cuerpo):
    auditado = []
    monkeypatch.setattr(devices_router, "audit", lambda accion, **campos: auditado.append(accion))
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:61:01", "10.0.61.1",
                                            None, None, None, False).device_id
    _olvidar_al_escribir(app, monkeypatch, metodo)
    peticion = client.post if ruta else client.patch
    r = await peticion(f"/api/devices/{dev}{ruta}", json=cuerpo)
    assert r.status_code == 404 and r.json()["detail"] == "Dispositivo no encontrado"
    assert auditado == [], "no se anota un cambio que no quedo en ningun sitio"


@pytest.mark.parametrize("ruta, cuerpo", [("", {"notes": "Salon"}), ("/watch", {"watched": True})])
async def test_editar_un_equipo_que_sigue_ahi_responde_como_siempre(client, app, monkeypatch,
                                                                   ruta, cuerpo):
    auditado = []
    monkeypatch.setattr(devices_router, "audit", lambda accion, **campos: auditado.append(accion))
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:61:02", "10.0.61.2",
                                            None, None, None, False).device_id
    peticion = client.post if ruta else client.patch
    r = await peticion(f"/api/devices/{dev}{ruta}", json=cuerpo)
    assert r.status_code == 200 and r.json()["id"] == dev
    assert auditado == ["device_watch" if ruta else "device_update"]


# --------------------------------------------------------------------------- #
# PATCH y la accion en lote 'group' normalizan como la importacion
# --------------------------------------------------------------------------- #
async def test_un_nombre_o_grupo_de_solo_espacios_es_quitarlo(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:62:01", "10.0.62.1", "router-casa",
                                            None, None, False).device_id
    await client.patch(f"/api/devices/{dev}", json={"custom_name": "Tele", "device_group": "Salon"})
    r = (await client.patch(f"/api/devices/{dev}",
                            json={"custom_name": "   ", "device_group": " \t "})).json()
    assert r["custom_name"] is None and r["device_group"] is None
    assert r["display_name"] == "router-casa", "antes quedaba un nombre visible en blanco"
    lista = {d["id"]: d for d in (await client.get("/api/devices")).json()}
    assert lista[dev]["display_name"] == "router-casa"


async def test_patch_recorta_y_normaliza_los_saltos_de_las_notas(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:62:02", "10.0.62.2",
                                            None, None, None, False).device_id
    r = (await client.patch(f"/api/devices/{dev}", json={
        "custom_name": "  Sala con espacios  ", "device_group": " grupo ",
        "notes": "  linea1\r\nlinea2\rlinea3\r\n"})).json()
    assert (r["custom_name"], r["device_group"]) == ("Sala con espacios", "grupo")
    assert r["notes"] == "linea1\nlinea2\nlinea3"
    # Un nombre con espacios DENTRO se respeta tal cual.
    r = (await client.patch(f"/api/devices/{dev}", json={"custom_name": "Tele  del  salón"})).json()
    assert r["custom_name"] == "Tele  del  salón"


async def test_la_accion_en_lote_group_recorta_y_quita(client, app):
    repo = app.state.device_repo
    a = repo.upsert_seen("AA:00:00:00:62:03", "10.0.62.3", None, None, None, False).device_id
    b = repo.upsert_seen("AA:00:00:00:62:04", "10.0.62.4", None, None, None, False).device_id
    r = await client.post("/api/devices/bulk", json={"action": "group", "device_ids": [a, b],
                                                     "device_group": "  Niños  "})
    assert r.status_code == 200 and sorted(r.json()["succeeded"]) == sorted([a, b])
    assert repo.get(a)["device_group"] == repo.get(b)["device_group"] == "Niños"
    await client.post("/api/devices/bulk", json={"action": "group", "device_ids": [a],
                                                 "device_group": "   "})
    assert repo.get(a)["device_group"] is None and repo.get(b)["device_group"] == "Niños"


# --------------------------------------------------------------------------- #
# POST /api/alerts/ack: un campo desconocido no significa "todas"
# --------------------------------------------------------------------------- #
async def _sin_leer(client) -> int:
    return len((await client.get("/api/alerts?state=unread")).json())


@pytest.mark.parametrize("cuerpo", [
    {"ids": [1]},                                  # nombre natural pero equivocado
    {"alert_ids": [1], "todas": False},            # un campo bueno y otro de mas
    {"tipo": "new_device"},
])
async def test_un_campo_desconocido_da_422_y_no_marca_nada(client, app, cuerpo):
    for i in range(3):
        app.state.alert_repo.add("new_device", f"Equipo nuevo {i}")
    r = await client.post("/api/alerts/ack", json=cuerpo)
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "extra_forbidden"
    assert await _sin_leer(client) == 3, "antes marcaba como leidas TODAS"


async def test_los_cuerpos_validos_siguen_funcionando(client, app):
    ids = [app.state.alert_repo.add("new_device", f"Equipo nuevo {i}") for i in range(3)]
    r = await client.post("/api/alerts/ack", json={"alert_ids": ids[:1]})
    assert r.status_code == 200 and r.json()["acknowledged"] == 1
    # Caso limite: el cuerpo vacio sigue siendo "todas las pendientes".
    assert (await client.post("/api/alerts/ack", json={})).json()["acknowledged"] == 2
    assert await _sin_leer(client) == 0


def test_el_panel_solo_envia_campos_que_el_servidor_conoce():
    import re
    from pathlib import Path

    from api.routers.alerts import AckManyIn
    js = (Path(__file__).resolve().parents[1] / "dashboard" / "app.js").read_text(encoding="utf-8")
    cuerpos = re.findall(r'api\("/api/alerts/ack",\s*\{[^}]*?JSON\.stringify\((\{[^}]*\})\)', js)
    assert len(cuerpos) == 2, cuerpos
    campos = {campo for cuerpo in cuerpos for campo in re.findall(r"(\w+)\s*:", cuerpo)}
    assert campos and campos <= set(AckManyIn.model_fields), campos


# --------------------------------------------------------------------------- #
# Exportacion ?excel=1: puertos e IP que Excel no convierte en numeros
# --------------------------------------------------------------------------- #
def _filas_csv(respuesta, sep):
    import csv
    import io
    return {f["mac"]: f for f in csv.DictReader(io.StringIO(respuesta.content.decode("utf-8-sig")),
                                               delimiter=sep)}


async def test_la_variante_excel_no_deja_que_excel_lea_puertos_o_ips_como_numeros(client, app):
    repo = app.state.device_repo
    dos = repo.upsert_seen("AA:00:00:00:63:01", "192.168.100.157", None, None, None, False).device_id
    app.state.profile_repo.upsert(dos, open_ports=[22, 80])
    uno = repo.upsert_seen("AA:00:00:00:63:02", "10.0.63.2", None, None, None, False).device_id
    app.state.profile_repo.upsert(uno, open_ports=[554])

    excel = await client.get("/api/export/devices.csv?excel=1")
    assert '"=""192.168.100.157"""' in excel.content.decode("utf-8-sig"), "formula de texto"
    filas = _filas_csv(excel, ";")
    assert filas["AA:00:00:00:63:01"]["open_ports"] == "22 / 80", "Excel leia 22,80 como 22,8"
    assert filas["AA:00:00:00:63:01"]["ip"] == '="192.168.100.157"'
    assert filas["AA:00:00:00:63:02"]["open_ports"] == "554"

    # La variante estandar no cambia.
    estandar = _filas_csv(await client.get("/api/export/devices.csv"), ",")
    assert estandar["AA:00:00:00:63:01"]["open_ports"] == "22,80"
    assert estandar["AA:00:00:00:63:01"]["ip"] == "192.168.100.157"


async def test_una_ip_vacia_o_que_no_es_ipv4_no_se_convierte_en_formula(client, app):
    repo = app.state.device_repo
    repo.upsert_seen("AA:00:00:00:63:03", None, None, None, None, False)
    repo.upsert_seen("AA:00:00:00:63:04", "fe80::1", None, None, None, False)
    repo.upsert_seen("AA:00:00:00:63:05", "=1+1", None, None, None, False)
    filas = _filas_csv(await client.get("/api/export/devices.csv?excel=1"), ";")
    assert filas["AA:00:00:00:63:03"]["ip"] == "", "sin IP no sale =\"\""
    assert filas["AA:00:00:00:63:04"]["ip"] == "fe80::1"
    assert filas["AA:00:00:00:63:05"]["ip"] == "'=1+1", "lo raro sigue protegido"
    assert filas["AA:00:00:00:63:03"]["open_ports"] == ""


async def test_la_presencia_para_excel_tambien_lleva_la_ip_como_texto(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:63:06", "192.168.100.158",
                                            None, None, None, False).device_id
    hoy = datetime.now().date().isoformat()
    with app.state.db.connect() as c:
        c.execute("INSERT INTO device_daily (day, device_id, online_ms, observed_ms)"
                  " VALUES (?, ?, 1000, 2000)", (hoy, dev))
    excel = _filas_csv(await client.get("/api/export/presence.csv?days=7&excel=1"), ";")
    assert excel["AA:00:00:00:63:06"]["ip"] == '="192.168.100.158"'
    estandar = _filas_csv(await client.get("/api/export/presence.csv?days=7"), ",")
    assert estandar["AA:00:00:00:63:06"]["ip"] == "192.168.100.158"


# --------------------------------------------------------------------------- #
# Importacion: exportar y reimportar sin tocar nada no propone cambios
# --------------------------------------------------------------------------- #
def _b64(datos: bytes) -> str:
    import base64
    return base64.b64encode(datos).decode("ascii")


async def _importar_bytes(client, datos: bytes, **extra):
    return await client.post("/api/import/labels", json={"content_b64": _b64(datos), **extra})


@pytest.mark.parametrize("url", ["/api/export/devices.csv", "/api/export/devices.csv?excel=1"])
async def test_exportar_y_reimportar_sin_tocar_nada_no_cambia_nada(client, app, url):
    repo = app.state.device_repo
    valores = {
        "AA:00:00:00:64:01": {"custom_name": "'=x"},             # apostrofo + formula
        "AA:00:00:00:64:02": {"custom_name": "'-"},
        "AA:00:00:00:64:03": {"custom_name": "'hola"},           # apostrofo suelto
        "AA:00:00:00:64:04": {"custom_name": "=SUMA(A1)"},
        "AA:00:00:00:64:05": {"custom_name": "  Sala con espacios  ", "device_group": " grupo ",
                              "notes": "linea1\r\nlinea2"},
    }
    for i, (mac, meta) in enumerate(valores.items()):
        dev = repo.upsert_seen(mac, f"10.0.64.{i + 1}", None, None, None, False).device_id
        assert (await client.patch(f"/api/devices/{dev}", json=meta)).status_code == 200
    # Un valor viejo, guardado antes de que PATCH recortara, que empieza por tabulador.
    viejo = repo.upsert_seen("AA:00:00:00:64:06", "10.0.64.6", None, None, None, False).device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET custom_name = ? WHERE id = ?", ("\tempieza con tab", viejo))

    r = (await _importar_bytes(client, (await client.get(url)).content)).json()
    assert r["changes"] == [] and r["excel_altered"] == [] and r["errors"] == []
    assert r["unchanged"] == r["rows"] == 6


@pytest.mark.parametrize("en_archivo, queda", [
    ("'=Raro", "=Raro"),            # la proteccion de la exportacion
    ("''=x", "'=x"),                # solo se quita UN apostrofo
    ("'hola", "'hola"),             # un apostrofo escrito a mano se respeta
    ("'", "'"),
])
async def test_la_importacion_quita_solo_el_apostrofo_de_la_proteccion(client, app,
                                                                      en_archivo, queda):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:64:07", "10.0.64.7",
                                            None, None, None, False).device_id
    texto = f"mac;custom_name\nAA:00:00:00:64:07;{en_archivo}\n"
    r = (await _importar_bytes(client, texto.encode("utf-8"), apply=True)).json()
    assert r["updated"] == 1 and app.state.device_repo.get(dev)["custom_name"] == queda


# --------------------------------------------------------------------------- #
# Importacion: lo que Excel cambia por '?' al guardar en ANSI no se aplica
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("guardado", ["Ñandú ? ?? ??", "Ñandú ? ?? ?"])
async def test_los_caracteres_que_excel_cambia_por_interrogacion_no_se_importan(
        client, app, guardado):
    repo = app.state.device_repo
    raro = repo.upsert_seen("AA:00:00:00:65:01", "10.0.65.1", None, None, None, False).device_id
    cafe = repo.upsert_seen("AA:00:00:00:65:02", "10.0.65.2", None, None, None, False).device_id
    repo.update_meta(raro, custom_name="Ñandú ☕ 日本 😀")
    repo.update_meta(cafe, custom_name="Café — sala €")         # cabe entero en cp1252
    texto = (f"mac;custom_name\nAA:00:00:00:65:01;{guardado}\n"
             "AA:00:00:00:65:02;Café — sala €\n")
    r = (await _importar_bytes(client, texto.encode("cp1252"), apply=True)).json()
    assert r["encoding"] == "windows-1252"
    assert r["changes"] == [] and r["updated"] == 0
    assert r["excel_altered"] == [{"row": 2, "device_id": raro, "field": "custom_name",
                                   "before": "Ñandú ☕ 日本 😀", "after": guardado}]
    assert repo.get(raro)["custom_name"] == "Ñandú ☕ 日本 😀"


@pytest.mark.parametrize("antes, despues, codificacion", [
    ("Ñandú ☕", "Ñandú ?", "utf-8"),             # en UTF-8 el '?' lo escribio el usuario
    ("Café", "Caf?", "cp1252"),                   # la é cabe en cp1252: no es Excel
    ("Tele ☕", "Tele ? nueva", "cp1252"),         # ademas cambio el texto
])
async def test_un_interrogante_que_no_es_cosa_de_excel_si_se_importa(client, app, antes,
                                                                      despues, codificacion):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:65:03", "10.0.65.3",
                                            None, None, None, False).device_id
    app.state.device_repo.update_meta(dev, custom_name=antes)
    texto = f"mac;custom_name\nAA:00:00:00:65:03;{despues}\n"
    r = (await _importar_bytes(client, texto.encode(codificacion), apply=True)).json()
    assert r["excel_altered"] == [] and r["updated"] == 1
    assert app.state.device_repo.get(dev)["custom_name"] == despues


# --------------------------------------------------------------------------- #
# Importacion: lectura del archivo
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("delante", ["\r\n", ";\r\n", "   \r\n", ",,,\r\n\r\n"])
async def test_las_filas_en_blanco_antes_de_la_cabecera_se_saltan(client, app, delante):
    app.state.device_repo.upsert_seen("AA:00:00:00:66:01", "10.0.66.1", None, None, None, False)
    texto = "\ufeff" + delante + "mac;nombre\r\nAA:00:00:00:66:01;TV prueba\r\nAA:00:00:00:66:99;X\r\n"
    r = await _importar_bytes(client, texto.encode("utf-8"))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["delimiter"] == ";" and j["rows"] == 2
    cabecera = delante.count("\r\n") + 1
    assert j["changes"][0]["row"] == cabecera + 1, "las filas son las del archivo"
    assert j["not_found"] == [{"row": cabecera + 2, "key": "AA:00:00:00:66:99"}]


async def test_un_archivo_solo_con_filas_en_blanco_sigue_siendo_vacio(client, app):
    r = await _importar_bytes(client, b";;\r\n   \r\n\r\n")
    assert r.status_code == 422 and r.json()["detail"] == "El archivo está vacío."


@pytest.mark.parametrize("cabecera, nombres", [
    ("mac,custom_name,nombre", ("«custom_name» (columna 2)", "«nombre» (columna 3)")),
    ("mac,nombre,custom_name", ("«nombre» (columna 2)", "«custom_name» (columna 3)")),
    ("mac,custom_name,MAC", ("«mac» (columna 1)", "«MAC» (columna 3)")),
    ("id,Notas,notes,mac", ("«Notas» (columna 2)", "«notes» (columna 3)")),
])
async def test_dos_columnas_para_el_mismo_campo_dan_422_nombrandolas(client, app,
                                                                     cabecera, nombres):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:66:02", "10.0.66.2",
                                            None, None, None, False).device_id
    app.state.device_repo.update_meta(dev, custom_name="Mi router no tocar")
    texto = f"{cabecera}\nAA:00:00:00:66:02,Mi router no tocar,NUEVO NOMBRE\n"
    r = await _importar_bytes(client, texto.encode("utf-8"), apply=True)
    assert r.status_code == 422
    assert all(n in r.json()["detail"] for n in nombres), r.json()["detail"]
    assert app.state.device_repo.get(dev)["custom_name"] == "Mi router no tocar"


async def test_columnas_que_no_se_importan_no_cuentan_como_repetidas(client, app):
    app.state.device_repo.upsert_seen("AA:00:00:00:66:03", "10.0.66.3", None, None, None, False)
    texto = "mac,custom_name,display_name,detected_name\nAA:00:00:00:66:03,Tele,Otro,Otro\n"
    r = await _importar_bytes(client, texto.encode("utf-8"))
    assert r.status_code == 200 and r.json()["columns"] == ["custom_name"]


async def test_una_comilla_sin_cerrar_al_final_no_se_come_las_filas_siguientes(client, app):
    repo = app.state.device_repo
    a = repo.upsert_seen("AA:00:00:00:66:04", "10.0.66.4", None, None, None, False).device_id
    repo.upsert_seen("AA:00:00:00:66:05", "10.0.66.5", None, None, None, False)
    texto = 'mac,nombre\nAA:00:00:00:66:04,"abc\nAA:00:00:00:66:05,x\n'
    r = await _importar_bytes(client, texto.encode("utf-8"), apply=True)
    assert r.status_code == 422 and "comilla sin cerrar" in r.json()["detail"]
    assert repo.get(a)["custom_name"] is None, "antes proponia 'abc\\nAA:...,x' como nombre"


async def test_las_comillas_bien_puestas_y_las_de_dentro_de_un_texto_valen(client, app):
    repo = app.state.device_repo
    a = repo.upsert_seen("AA:00:00:00:66:06", "10.0.66.6", None, None, None, False).device_id
    b = repo.upsert_seen("AA:00:00:00:66:07", "10.0.66.7", None, None, None, False).device_id
    texto = ('mac,nombre,notas\nAA:00:00:00:66:06,Tele "grande",\"linea1\nlinea2\"\n'
             'AA:00:00:00:66:07,"Con ""comillas""",\n')
    r = await _importar_bytes(client, texto.encode("utf-8"), apply=True)
    assert r.status_code == 200, r.text
    assert repo.get(a)["custom_name"] == 'Tele "grande"' and repo.get(a)["notes"] == "linea1\nlinea2"
    assert repo.get(b)["custom_name"] == 'Con "comillas"'
    assert [c["row"] for c in r.json()["changes"]] == [2, 3], "filas como las numera Excel"


async def test_el_mensaje_de_la_vista_previa_sale_de_los_recuentos(client, app):
    repo = app.state.device_repo
    dev = repo.upsert_seen("AA:00:00:00:67:01", "10.0.67.1", None, None, None, False).device_id
    repo.update_meta(dev, custom_name="Tele")

    async def mensaje(texto):
        r = await _importar_bytes(client, texto.encode("utf-8"))
        assert r.status_code == 200, r.text
        return r.json()["message"]

    desconocidas = "".join(f"AA:00:00:00:99:{i:02X},X\n" for i in range(50))
    assert await mensaje("mac,nombre\n" + desconocidas) == (
        "Ninguna fila coincide con un equipo del inventario: no hay cambios. "
        "Aparte: 50 fila(s) sin equipo en el inventario.")
    assert await mensaje("mac,nombre\n") == (
        "El archivo no tiene filas de datos: no hay nada que importar.")
    largo = "n" * 121
    assert (await mensaje(f"mac,nombre\nAA:00:00:00:67:01,{largo}\nAA:00:00:00:67:01,{largo}\n")
            ).startswith("Ninguna fila se pudo usar: no hay cambios.")
    assert await mensaje("mac,nombre\nAA:00:00:00:67:01,Tele\nAA:00:00:00:99:01,X\n") == (
        "No hay cambios: 1 fila(s) coinciden con el inventario. "
        "Aparte: 1 fila(s) sin equipo en el inventario.")
    assert await mensaje("mac,nombre\nAA:00:00:00:67:01,Tele\n") == (
        "El archivo coincide con el inventario: no hay cambios.")
    assert await mensaje("mac,nombre\nAA:00:00:00:67:01,Radio\n") == "1 equipo(s) cambiarían."


def _archivo_de(tamano: int) -> bytes:
    """CSV de exactamente `tamano` bytes con 5000 filas como mucho."""
    datos = b"mac,notes\n"
    fila = b"AA:00:00:00:68:99," + b"n" * 181 + b"\n"            # 200 bytes
    datos += fila * ((tamano - len(datos) - 200) // len(fila))
    return datos + b"AA:00:00:00:68:98," + b"n" * (tamano - len(datos) - 19) + b"\n"


async def test_todo_lo_que_pasa_de_1_mb_recibe_el_mismo_413(client, app):
    import api.routers.tools as tools
    limite = tools._IMPORT_MAX_BYTES
    for exceso in (1, 3, 6, 400_000):
        datos = _archivo_de(limite + exceso)
        assert len(datos) == limite + exceso
        r = await _importar_bytes(client, datos)
        assert r.status_code == 413, (exceso, r.text[:200])
        assert r.json() == {"detail": "El archivo supera 1 MB."}, "antes, 422 con el archivo copiado"


async def test_un_archivo_de_justo_1_mb_se_lee(client, app):
    import api.routers.tools as tools
    datos = _archivo_de(tools._IMPORT_MAX_BYTES)
    assert len(datos) == tools._IMPORT_MAX_BYTES
    r = await _importar_bytes(client, datos)
    assert r.status_code == 200, r.text[:300]
    filas = datos.count(b"\n") - 1
    assert 4900 < filas <= 5000
    assert r.json()["rows"] == len(r.json()["not_found"]) == filas


# --------------------------------------------------------------------------- #
# Olvidar equipos: una copia propia por borrado, que el siguiente no pisa
# --------------------------------------------------------------------------- #
def _viejo(app, mac, ip):
    """Equipo visto hace 40 dias con algo de historial: se puede olvidar."""
    visto = AHORA - timedelta(days=40)
    dev = app.state.device_repo.upsert_seen(mac, ip, None, None, None, True,
                                            seen_at=visto).device_id
    app.state.event_repo.add(dev, "connected", ts=visto)
    app.state.event_repo.add(dev, "disconnected", ts=visto + timedelta(minutes=5))
    return dev


def _tiene(copia, device_id) -> bool:
    import sqlite3
    con = sqlite3.connect(str(copia))
    try:
        return con.execute("SELECT COUNT(*) FROM devices WHERE id = ?",
                           (device_id,)).fetchone()[0] == 1
    finally:
        con.close()


@pytest.fixture
def sin_macs_propias(monkeypatch):
    monkeypatch.setattr(devices_router, "local_mac_addresses", lambda: frozenset())


async def test_olvidar_otro_equipo_el_mismo_dia_no_pisa_la_copia_anterior(
        client, app, sin_macs_propias):
    import re
    from pathlib import Path
    a = _viejo(app, "4E:00:00:00:70:01", "10.0.70.1")
    b = _viejo(app, "4E:00:00:00:70:02", "10.0.70.2")
    carpeta = Path(app.state.backup.directory)

    ra = (await client.post("/api/devices/forget", json={"device_ids": [a], "apply": True})).json()
    rb = (await client.post("/api/devices/forget", json={"device_ids": [b], "apply": True})).json()
    assert ra["forgotten"] == [a] and rb["forgotten"] == [b]
    patron = re.compile(r"^api-olvido-\d{8}-\d{6}(-\d+)?\.db$")
    assert patron.match(ra["backup"]) and patron.match(rb["backup"]), (ra["backup"], rb["backup"])
    assert ra["backup"] != rb["backup"], "dos borrados en el mismo segundo: '-2'"
    assert _tiene(carpeta / ra["backup"], a), "antes la segunda copia sustituia a la primera"
    assert _tiene(carpeta / rb["backup"], b) and not _tiene(carpeta / rb["backup"], a)
    assert ra["message"] == "1 equipo(s) olvidado(s)."
    assert app.state.backup.daily_copies() == [], "la copia diaria no se toca"


def _base_con_un_equipo(tmp_path):
    from db.database import Database
    from db.repositories import DeviceRepository
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    DeviceRepository(db).upsert_seen("AA:00:00:00:71:01", "10.0.71.1", None, None, None, False)
    return db


def test_las_copias_de_olvidar_rotan_entre_ellas_y_no_tocan_las_demas(tmp_path):
    from db.backup import FORGET_KEEP, BackupService
    svc = BackupService(_base_con_un_equipo(tmp_path), keep=7)
    carpeta = tmp_path / "backups"
    carpeta.mkdir()
    ajenas = ["lanmanager-2026-10-06.db", "lanmanager-v5-previa-20260101-101010.db",
              "otra-olvido-20200101-000000.db", "lanmanager-olvido-notas.txt"]
    for nombre in ajenas:
        (carpeta / nombre).write_bytes(b"no tocar")
    viejas = [f"lanmanager-olvido-202601{d:02d}-120000.db" for d in range(1, 7)]
    for nombre in viejas:
        (carpeta / nombre).write_bytes(b"vieja")

    nueva = svc.backup_before_forget(datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc))
    assert nueva.name.startswith("lanmanager-olvido-20261007-")
    quedan = [p.name for p in svc.forget_copies()]
    assert len(quedan) == FORGET_KEEP == 5
    assert quedan == viejas[-4:] + [nueva.name], "se van las mas antiguas"
    assert all((carpeta / nombre).read_bytes() == b"no tocar" for nombre in ajenas)


def test_dos_copias_de_olvidar_en_el_mismo_segundo_no_se_pisan(tmp_path):
    from db.backup import BackupService
    svc = BackupService(_base_con_un_equipo(tmp_path), keep=7)
    momento = datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc)
    primera = svc.backup_before_forget(momento)
    segunda = svc.backup_before_forget(momento)
    tercera = svc.backup_before_forget(momento)
    assert segunda.name == primera.name.replace(".db", "-2.db")
    assert tercera.name == primera.name.replace(".db", "-3.db")
    assert [p.name for p in svc.forget_copies()] == [primera.name, segunda.name, tercera.name]
    assert svc.daily_copies() == []


async def test_con_las_copias_desactivadas_el_mensaje_lo_dice(client, app, sin_macs_propias):
    from db.backup import BackupDisabled
    app.state.backup.keep = 0
    dev = _viejo(app, "4E:00:00:00:70:03", "10.0.70.3")
    r = (await client.post("/api/devices/forget", json={"device_ids": [dev], "apply": True})).json()
    assert r["forgotten"] == [dev] and r["backup"] is None
    assert r["message"] == ("1 equipo(s) olvidado(s). Las copias de seguridad están "
                            "desactivadas (backup_keep = 0): no se hizo copia previa y no se "
                            "puede recuperar.")
    with pytest.raises(BackupDisabled):
        app.state.backup.backup_before_forget()
    # Sin nada que olvidar no hay aviso que dar.
    r = (await client.post("/api/devices/forget", json={"device_ids": [999999], "apply": True})).json()
    assert r["message"] == "No se olvidó ningún equipo."


_OLVIDABLE = {"id": 7, "name": "Móvil viejo", "mac": "4E:00:00:00:70:07", "forgettable": True,
              "reason": None, "footprint": {"events": 2, "presence_days": 1, "metrics": 0,
                                            "alerts": 0}}


@con_node
@pytest.mark.parametrize("copias, esperado", [
    ({"body": {"enabled": True, "keep": 7}}, "Antes se guarda una copia de seguridad de la base."),
    ({"body": {"enabled": False, "keep": 0}}, "Las copias de seguridad están desactivadas"),
    ({"status": 500, "body": {"detail": "x"}}, "No se pudo comprobar si las copias"),
])
def test_el_panel_solo_promete_la_copia_si_las_copias_estan_activas(js, copias, esperado):
    import json
    r = js(f"""
        __respuestas["POST /api/devices/forget"] = {{ body: {{ devices: [{json.dumps(_OLVIDABLE)}],
                                                               forgettable: 1 }} }};
        __respuestas["GET /api/backup"] = {json.dumps(copias)};
        __respuestaDialogo = false;              // se cancela: no se borra nada
        await forgetDevice(7);
        staleIds = [7, 8];
        await staleOlvidar(__el("#stale-forget"));
        return {{ textos: __dialogos.map((d) => d.texto),
                 rutas: __peticiones.map((p) => `${{p.metodo}} ${{p.ruta}}`) }};
    """)
    assert len(r["textos"]) == 2
    for texto in r["textos"]:
        assert esperado in texto, texto
        if "desactivadas" in esperado or "comprobar" in esperado:
            assert "Antes se guarda" not in texto
    assert r["rutas"] == ["POST /api/devices/forget", "GET /api/backup", "GET /api/backup"], \
        "se pregunta por las copias antes de abrir cada dialogo, y al cancelar no se borra"


# --------------------------------------------------------------------------- #
# Exportacion de presencia en streaming: equipo a equipo y JSON compacto
# --------------------------------------------------------------------------- #
def _con_presencia(app, n=3, dias=5):
    from agent.presence_daily import last_days, local_day
    hoy = local_day(datetime.now(timezone.utc), app.state.scanner.local_tz)
    ids = []
    for i in range(n):
        dev = app.state.device_repo.upsert_seen(
            f"AA:00:00:00:72:{i:02X}", f"192.168.100.{150 + i}", None, None, None, False,
            seen_at=AHORA - timedelta(days=dias)).device_id
        app.state.daily_repo.add_cycle([(d, 3_600_000, 7_200_000, 0, 1, dev)
                                        for d in last_days(hoy, dias)])
        ids.append(dev)
    return ids


class _Peticion:
    def __init__(self, app):
        self.app = app


def test_la_presencia_se_lee_equipo_a_equipo_al_ir_enviando(app, monkeypatch):
    from api.routers import tools
    ids = _con_presencia(app)
    leidos = []
    original = app.state.daily_repo.for_device
    monkeypatch.setattr(app.state.daily_repo, "for_device",
                        lambda device_id, days: leidos.append(device_id) or original(device_id, days))
    cabecera, equipos = tools._presence_export(_Peticion(app), 7)
    assert leidos == [] and set(cabecera) == {"days", "today", "tracking_since", "generated_at"}
    primero = next(equipos)
    assert leidos == [primero["device_id"]], "solo se ha leido el equipo que se envia"
    assert sorted([primero["device_id"]] + [e["device_id"] for e in equipos]) == sorted(ids)


async def test_el_json_de_presencia_es_compacto_y_con_la_forma_de_siempre(client, app):
    ids = _con_presencia(app)
    r = await client.get("/api/export/presence.json?days=7")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert 'filename="presencia_7d.json"' in r.headers["content-disposition"]
    assert "\n" not in r.text and ", " not in r.text.split('"devices"')[0], "sin sangria"
    datos = r.json()
    assert list(datos) == ["days", "today", "tracking_since", "generated_at", "devices"]
    assert sorted(e["device_id"] for e in datos["devices"]) == sorted(ids)
    assert all(len(e["series"]) >= 5 and e["summary"] for e in datos["devices"])
    # El orden de los equipos es el de siempre (el del inventario).
    orden = [int(row["id"]) for row in app.state.device_repo.all()]
    assert [e["device_id"] for e in datos["devices"]] == [i for i in orden if i in ids]


@pytest.mark.parametrize("excel", [False, True])
async def test_el_csv_en_streaming_es_identico_al_de_una_pieza(client, app, excel):
    from api.routers import tools
    _con_presencia(app)
    r = await client.get(f"/api/export/presence.csv?days=7{'&excel=1' if excel else ''}")
    _, equipos = tools._presence_export(_Peticion(app), 7)
    filas = [{**{k: e[k] for k in ("device_id", "name", "mac", "ip", "basis")}, **dia}
             for e in equipos for dia in e["series"]]
    esperado = tools._csv(filas, tools._PRESENCE_FIELDS, excel=excel)
    assert r.content.decode("utf-8") == esperado
    assert r.content.startswith(b"\xef\xbb\xbf") is excel


async def test_sin_equipos_la_presencia_sale_vacia_pero_valida(client, app):
    from api.routers.tools import _PRESENCE_FIELDS
    datos = (await client.get("/api/export/presence.json?days=7")).json()
    assert datos["devices"] == [] and datos["days"] == 7
    solo_cabecera = await client.get("/api/export/presence.csv?days=7&excel=1")
    assert solo_cabecera.content.decode("utf-8-sig").splitlines() == [";".join(_PRESENCE_FIELDS)]


def test_los_trozos_juntan_lo_pequeno_y_no_pierden_nada():
    from api.routers import tools
    piezas = ["a" * 1000] * 600 + ["fin"]
    trozos = list(tools._en_trozos(piezas))
    assert "".join(trozos) == "".join(piezas)
    assert all(len(t) >= tools._TROZO for t in trozos[:-1]) and len(trozos) == 3
    assert list(tools._en_trozos([])) == []
