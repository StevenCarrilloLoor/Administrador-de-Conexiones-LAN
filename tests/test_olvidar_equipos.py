"""Olvidar equipos que ya no se ven y estado de la base de datos."""
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import api.routers.devices as devices_router
from test_presencia_diaria import (MARCA, MOVIL, ROUTER, TV, _ciclos, _conocido, _red,
                                   _servicio, _Tiempo)

AHORA = datetime.now(timezone.utc)


def _viejo(app, mac, ip, *, dias=40, random_mac=True, **meta):
    """Equipo visto por ultima vez hace `dias` dias, con algo de historial."""
    repo = app.state.device_repo
    visto = AHORA - timedelta(days=dias)
    dev = repo.upsert_seen(mac, ip, None, None, None, random_mac, seen_at=visto).device_id
    app.state.event_repo.add(dev, "connected", detail="IP " + ip)
    app.state.event_repo.add(dev, "disconnected", detail="IP " + ip)
    app.state.metric_repo.add(dev, reachable=True, latency_ms=4.0, packet_loss_pct=0.0, ts=visto)
    with app.state.db.connect() as c:
        c.execute("INSERT INTO device_daily (day, device_id, online_ms, observed_ms) "
                  "VALUES ('2026-08-01', ?, 1000, 2000)", (dev,))
    if meta:
        repo.update_meta(dev, **{k: v for k, v in meta.items() if k in ("custom_name", "device_group", "notes")})
    return dev


def _filas(app, tabla, device_id):
    with app.state.db.connect() as c:
        return c.execute(f"SELECT COUNT(*) FROM {tabla} WHERE device_id = ?",
                         (device_id,)).fetchone()[0]


@pytest.fixture(autouse=True)
def _sin_macs_propias(monkeypatch):
    monkeypatch.setattr(devices_router, "local_mac_addresses", lambda: frozenset())


# --------------------------------------------------------------------------- #
# Candidatos
# --------------------------------------------------------------------------- #
async def test_los_candidatos_por_defecto_son_privados_viejos_y_sin_etiquetar(client, app):
    a = _viejo(app, "4E:00:00:00:40:01", "10.0.40.1")
    _viejo(app, "4E:00:00:00:40:02", "10.0.40.2", dias=5)                    # reciente
    _viejo(app, "AA:00:00:00:40:03", "10.0.40.3", random_mac=False)          # MAC fija
    _viejo(app, "4E:00:00:00:40:04", "10.0.40.4", notes="Móvil de la abuela")  # etiquetado
    r = (await client.get("/api/devices/stale?days=30")).json()
    assert [d["id"] for d in r["devices"]] == [a]
    d = r["devices"][0]
    assert d["forgettable"] is True and d["reason"] is None
    assert d["footprint"] == {"events": 2, "presence_days": 1, "metrics": 1, "alerts": 0}
    assert r["totals"]["events"] == 2 and r["forgettable"] == 1

    todos = (await client.get("/api/devices/stale?days=30&random_only=false&unlabeled=false")).json()
    assert len(todos["devices"]) == 3, "el reciente nunca sale"
    assert (await client.get("/api/devices/stale?days=0")).status_code == 422


async def test_lo_que_no_se_puede_olvidar_dice_por_que(client, app, monkeypatch):
    propia = _viejo(app, "4E:00:00:00:41:01", "10.0.41.1")
    monkeypatch.setattr(devices_router, "local_mac_addresses",
                        lambda: frozenset({"4E:00:00:00:41:01"}))
    en_linea = app.state.device_repo.upsert_seen("4E:00:00:00:41:02", "10.0.41.2",
                                                 None, None, None, True).device_id
    vigilado = _viejo(app, "4E:00:00:00:41:03", "10.0.41.3")
    app.state.device_repo.set_watched(vigilado, True)
    con_regla = _viejo(app, "4E:00:00:00:41:04", "10.0.41.4")
    app.state.rule_repo.add("schedule", device_id=con_regla, schedule_start="22:00",
                            schedule_end="06:00", active=False)
    de_grupo = _viejo(app, "4E:00:00:00:41:05", "10.0.41.5", device_group="Niños")
    app.state.rule_repo.add("schedule", device_group="niños", schedule_start="22:00",
                            schedule_end="06:00")
    libre = _viejo(app, "4E:00:00:00:41:06", "10.0.41.6")
    ids = [propia, en_linea, vigilado, con_regla, de_grupo, libre]
    r = (await client.post("/api/devices/forget", json={"device_ids": ids})).json()
    motivos = {d["id"]: d["reason"] for d in r["devices"]}
    assert motivos[propia] == "Es esta PC."
    assert motivos[en_linea].startswith("Está conectado ahora")
    assert motivos[vigilado] == "Está vigilado: quita la vigilancia primero."
    assert motivos[con_regla].startswith("Tiene reglas"), "aunque la regla este inactiva"
    assert motivos[de_grupo].startswith("Tiene reglas"), "la regla de su grupo (sin distinguir mayusculas)"
    assert motivos[libre] is None
    assert r["applied"] is False and r["forgettable"] == 1
    assert app.state.device_repo.get(libre) is not None, "la vista previa no borra"


# --------------------------------------------------------------------------- #
# Olvidar de verdad
# --------------------------------------------------------------------------- #
async def test_olvidar_borra_el_historial_conserva_las_alertas_y_copia_antes(client, app, monkeypatch):
    import api.routers.devices as d
    auditado = []
    monkeypatch.setattr(d, "audit", lambda accion, **campos: auditado.append((accion, campos)))
    dev = _viejo(app, "4E:00:00:00:42:01", "10.0.42.1")
    otro = _viejo(app, "4E:00:00:00:42:02", "10.0.42.2")
    alerta = app.state.alert_repo.add("new_device", "Equipo nuevo", device_id=dev)

    r = (await client.post("/api/devices/forget", json={"device_ids": [dev, 999999], "apply": True})).json()
    assert r["forgotten"] == [dev] and r["missing"] == [999999]
    assert r["message"] == "1 equipo(s) olvidado(s)."
    assert app.state.device_repo.get(dev) is None
    for tabla in ("connection_events", "device_daily", "device_metrics"):
        assert _filas(app, tabla, dev) == 0, tabla
    with app.state.db.connect() as c:
        fila = c.execute("SELECT device_id FROM alerts WHERE id = ?", (alerta,)).fetchone()
    assert fila is not None and fila[0] is None, "la alerta queda, sin equipo"
    assert _filas(app, "connection_events", otro) == 2, "los demas no se tocan"

    # La copia previa se hizo ANTES de borrar: el equipo sigue en ella.
    copia = Path(app.state.backup.directory, r["backup"])
    con = sqlite3.connect(str(copia))
    try:
        assert con.execute("SELECT COUNT(*) FROM devices WHERE id = ?", (dev,)).fetchone()[0] == 1
    finally:
        con.close()
    assert auditado == [("devices_forget", {"count": 1, "ids": str(dev), "backup": r["backup"]})]


async def test_si_no_se_puede_copiar_no_se_borra_nada(client, app, monkeypatch):
    dev = _viejo(app, "4E:00:00:00:43:01", "10.0.43.1")

    def falla(now=None):
        raise OSError("disco lleno")
    # La copia previa a olvidar es la propia del borrado, no la diaria.
    monkeypatch.setattr(app.state.backup, "backup_before_forget", falla)
    r = await client.post("/api/devices/forget", json={"device_ids": [dev], "apply": True})
    assert r.status_code == 500 and "no se ha borrado nada" in r.json()["detail"]
    assert app.state.device_repo.get(dev) is not None


async def test_con_las_copias_desactivadas_se_olvida_sin_copia(client, app):
    app.state.backup.keep = 0
    dev = _viejo(app, "4E:00:00:00:43:02", "10.0.43.2")
    r = (await client.post("/api/devices/forget", json={"device_ids": [dev], "apply": True})).json()
    assert r["forgotten"] == [dev] and r["backup"] is None


async def test_si_vuelve_a_conectarse_mientras_se_confirma_no_se_olvida(client, app):
    dev = _viejo(app, "4E:00:00:00:43:03", "10.0.43.3")
    previa = (await client.post("/api/devices/forget", json={"device_ids": [dev]})).json()
    assert previa["forgettable"] == 1
    app.state.device_repo.upsert_seen("4E:00:00:00:43:03", "10.0.43.3", None, None, None, True)
    r = (await client.post("/api/devices/forget", json={"device_ids": [dev], "apply": True})).json()
    assert r["forgotten"] == []
    assert app.state.device_repo.get(dev) is not None


async def test_los_paneles_abiertos_se_enteran_de_que_ya_no_esta(client, app, monkeypatch):
    dev = _viejo(app, "4E:00:00:00:43:04", "10.0.43.4")
    app.state.device_delta.diff(devices_router.build_device_list(app.state))   # foto previa
    enviados = []
    monkeypatch.setattr(type(app.state.ws), "client_count", property(lambda self: 1))
    monkeypatch.setattr(app.state.ws, "broadcast_threadsafe", enviados.append)
    await client.post("/api/devices/forget", json={"device_ids": [dev], "apply": True})
    assert enviados and enviados[-1]["type"] == "devices_delta"
    assert dev in enviados[-1]["data"]["removed"]


async def test_stale_no_lo_captura_la_ruta_de_un_equipo(client, app):
    # /api/devices/{id} esta despues; si no, "stale" daria 422 de id invalido.
    assert (await client.get("/api/devices/stale")).status_code == 200


# --------------------------------------------------------------------------- #
# Carrera con un ciclo de escaneo y memoria del escaner
# --------------------------------------------------------------------------- #
def test_olvidar_durante_un_barrido_no_hace_fallar_el_ciclo(db, monkeypatch):
    """El ciclo lee los equipos ANTES de descubrir y guarda despues (con la
    ausencia diaria de todos). Si se olvida uno entre medias, sin el filtro del
    guardado el ciclo entero fallaba por la clave foranea."""
    tiempo = _Tiempo(monkeypatch)
    movil = _conocido(db, MOVIL.mac, MOVIL.ip, MARCA - timedelta(hours=2))
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 1)

    def descubrir_y_olvidar(subnets=None, timeout=3.0, **_):
        assert [row["id"] for row in svc.forget_devices([movil])] == [movil]
        return [ROUTER, TV]

    import agent.scanner_service as ss
    monkeypatch.setattr(ss, "discover", descubrir_y_olvidar)
    tiempo.avanzar(30)
    resumen = svc.scan_once()
    assert not resumen.get("error") and svc._last_error is None, resumen
    assert svc.devices.get(movil) is None
    assert {row["mac"] for row in svc.devices.all()} == {ROUTER.mac, TV.mac}


def test_olvidar_justo_cuando_tocaba_confirmar_su_baja(db, monkeypatch):
    """El caso limite: el panel ya lo da por desconectado (mas de 90 s sin
    verlo) y el escaner aun no ha escrito su baja. Se olvida durante el
    barrido que la habria confirmado: ni falla el ciclo ni queda una baja
    huerfana, y el resto de equipos sigue igual."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV, MOVIL])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    movil = next(r["id"] for r in svc.devices.all() if r["mac"] == MOVIL.mac)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, 3)                       # 90 s sin verlo
    with db.connect() as c:
        tipos = [r[0] for r in c.execute(
            "SELECT event_type FROM connection_events WHERE device_id = ?", (movil,))]
    assert tipos == ["connected"], "la baja todavia no esta escrita"

    def descubrir_y_olvidar(subnets=None, timeout=3.0, **_):
        assert [row["id"] for row in svc.forget_devices([movil])] == [movil]
        return [ROUTER, TV]

    import agent.scanner_service as ss
    monkeypatch.setattr(ss, "discover", descubrir_y_olvidar)
    tiempo.avanzar(30)
    resumen = svc.scan_once()
    assert svc._last_error is None and resumen.get("disconnected") == []
    with db.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM connection_events WHERE device_id = ?",
                         (movil,)).fetchone()[0] == 0
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert {row["mac"] for row in svc.devices.all()} == {ROUTER.mac, TV.mac}


def test_olvidar_borra_lo_que_el_escaner_recordaba_del_equipo(db):
    from agent.scanner_service import ScannerService
    from db.repositories import DeviceRepository
    visto = datetime.now(timezone.utc) - timedelta(days=3)
    dev = DeviceRepository(db).upsert_seen("4E:00:00:00:44:01", "10.0.44.1", None, None,
                                           None, True, seen_at=visto).device_id
    svc = ScannerService(db, online_ttl=90)
    mac = "4E:00:00:00:44:01"
    svc._held[mac] = {"closed_at": visto, "days": {}}
    svc._pending_down[mac] = {"id": dev}
    svc._down_alerted[mac] = None
    svc._unattributed[mac] = None
    svc._seen_monotonic[mac] = 1.0
    svc._online_macs.add(mac)
    svc._identity_pending.add(dev)
    assert [row["id"] for row in svc.forget_devices([dev])] == [dev]
    for memoria in (svc._held, svc._pending_down, svc._down_alerted, svc._unattributed,
                    svc._seen_monotonic, svc._online_macs):
        assert mac not in memoria
    assert dev not in svc._identity_pending


def test_el_escaner_no_olvida_un_equipo_conectado(db):
    from agent.scanner_service import ScannerService
    from db.repositories import DeviceRepository
    dev = DeviceRepository(db).upsert_seen("4E:00:00:00:44:02", "10.0.44.2", None, None,
                                           None, True).device_id
    assert ScannerService(db, online_ttl=90).forget_devices([dev]) == []
    assert DeviceRepository(db).get(dev) is not None


# --------------------------------------------------------------------------- #
# Estado de la base
# --------------------------------------------------------------------------- #
async def test_estado_de_la_base(client, app):
    _viejo(app, "4E:00:00:00:45:01", "10.0.45.1")
    r = (await client.get("/api/maintenance/database")).json()
    assert r["schema_version"] == 9 and r["size"] > 0
    assert r["tables"]["devices"] == 1 and r["tables"]["connection_events"] == 2
    assert "sqlite_sequence" not in r["tables"]
    assert r["path"] == app.state.db.path and r["backup"]["keep"] == 7
    ok = (await client.post("/api/maintenance/database/check")).json()
    assert ok["ok"] is True and ok["messages"] == [] and ok["seconds"] >= 0


async def test_una_base_con_problemas_los_muestra(client, app, monkeypatch):
    monkeypatch.setattr(app.state.db, "integrity_report",
                        lambda limit=20: ["*** in database main ***", "Page 7: btreeInitPage() returns error code 11"])
    r = (await client.post("/api/maintenance/database/check")).json()
    assert r["ok"] is False and len(r["messages"]) == 2


def test_el_panel_ofrece_olvidar_y_el_estado_de_la_base():
    raiz = Path(__file__).resolve().parents[1] / "dashboard"
    html = (raiz / "index.html").read_text(encoding="utf-8")
    js = (raiz / "app.js").read_text(encoding="utf-8")
    assert 'data-dw="forget"' in html and 'symbol id="i-trash"' in html
    assert 'id="stale-btn"' in html and 'id="db-check-btn"' in html
    assert 'else if (a === "forget") void forgetDevice(d.id);' in js
    assert "void loadBackup(); void loadDb(); }" in js
    assert "peligro: true" in js
