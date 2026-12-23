"""Copias de seguridad de la base: diaria con rotacion, manual y antes de migrar."""
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from db.backup import (BackupDisabled, BackupService, backup_dir_for,
                       copy_database)
from db.database import Database
from db.repositories import DeviceRepository

# Mediodia UTC: la fecha local es la misma en cualquier zona entre -11 y +11.
MEDIODIA = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


def _base(tmp_path, nombre="lanmanager.db", equipos=3):
    db = Database(str(tmp_path / nombre))
    db.init()
    repo = DeviceRepository(db)
    for i in range(equipos):
        repo.upsert_seen(f"AA:00:00:00:10:{i:02X}", f"10.0.10.{i + 1}", None, None, None, False)
    return db


def _equipos_en(ruta: Path) -> int:
    con = sqlite3.connect(str(ruta))
    try:
        return con.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    finally:
        con.close()


def test_la_copia_diaria_es_un_archivo_suelto_integro_y_con_los_datos(tmp_path):
    db = _base(tmp_path)
    svc = BackupService(db, keep=7)
    estado = svc.run_if_due(MEDIODIA)
    copia = tmp_path / "backups" / "lanmanager-2026-10-06.db"
    assert copia.exists() and _equipos_en(copia) == 3
    assert estado["count"] == 1 and estado["last"]["file"] == copia.name
    assert estado["last"]["size"] == copia.stat().st_size and estado["last_error"] is None
    con = sqlite3.connect(str(copia))
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete", \
            "un solo archivo: se puede mover o restaurar sin el -wal"
        assert con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert con.execute("PRAGMA user_version").fetchone()[0] == db.schema_version()
    finally:
        con.close()
    assert not list((tmp_path / "backups").glob("*.tmp")), "no quedan temporales"
    assert not list((tmp_path / "backups").glob("*-wal"))


def test_solo_una_copia_automatica_por_dia_y_la_manual_la_rehace(tmp_path):
    db = _base(tmp_path)
    svc = BackupService(db, keep=7)
    assert svc.run_if_due(MEDIODIA) is not None
    assert svc.run_if_due(MEDIODIA + timedelta(hours=3)) is None, "la de hoy ya existe"
    DeviceRepository(db).upsert_seen("AA:00:00:00:10:FF", "10.0.10.99", None, None, None, False)
    svc.backup_now(MEDIODIA + timedelta(hours=4))
    assert _equipos_en(tmp_path / "backups" / "lanmanager-2026-10-06.db") == 4
    assert svc.status()["count"] == 1
    assert svc.run_if_due(MEDIODIA + timedelta(days=1)) is not None, "al dia siguiente toca otra"
    assert svc.status()["count"] == 2


def test_la_rotacion_conserva_las_mas_recientes_y_no_toca_otros_archivos(tmp_path):
    db = _base(tmp_path)
    carpeta = tmp_path / "backups"
    carpeta.mkdir()
    for dia in range(1, 6):                                    # 1..5 de octubre
        (carpeta / f"lanmanager-2026-10-0{dia}.db").write_bytes(b"viejo")
    ajenos = ["mi-copia.db", "lanmanager-v5-previa-20261001-101010.db",
              "lanmanager-2026-10-01.db.bak", "notas.txt"]
    for nombre in ajenos:
        (carpeta / nombre).write_bytes(b"del usuario")

    BackupService(db, keep=3).run_if_due(MEDIODIA)              # 6 de octubre
    diarias = sorted(p.name for p in carpeta.glob("lanmanager-2026-10-0?.db"))
    assert diarias == ["lanmanager-2026-10-04.db", "lanmanager-2026-10-05.db",
                       "lanmanager-2026-10-06.db"]
    for nombre in ajenos:
        assert (carpeta / nombre).read_bytes() == b"del usuario", nombre


def test_una_copia_fallida_no_pisa_la_buena_y_deja_el_error_a_la_vista(tmp_path, monkeypatch):
    db = _base(tmp_path)
    svc = BackupService(db, keep=7)
    svc.run_if_due(MEDIODIA)
    copia = tmp_path / "backups" / "lanmanager-2026-10-06.db"
    buena = copia.read_bytes()

    import db.backup as modulo

    def falla(source, dest):
        raise OSError("disco lleno")
    monkeypatch.setattr(modulo, "copy_database", falla)
    with pytest.raises(OSError):
        svc.backup_now(MEDIODIA)
    assert copia.read_bytes() == buena
    assert svc.status()["last_error"] == "OSError: disco lleno"


def test_copiar_desde_una_conexion_rota_no_deja_temporales_ni_destino(tmp_path):
    origen = sqlite3.connect(str(tmp_path / "x.db"))
    origen.close()
    destino = tmp_path / "backups" / "copia.db"
    with pytest.raises(sqlite3.Error):
        copy_database(origen, destino)
    assert not destino.exists() and not list(destino.parent.glob("*.tmp"))


def test_con_keep_cero_no_hay_copias(tmp_path):
    db = _base(tmp_path)
    svc = BackupService(db, keep=0)
    assert not svc.enabled and svc.run_if_due(MEDIODIA) is None
    with pytest.raises(BackupDisabled):
        svc.backup_now(MEDIODIA)
    assert not (tmp_path / "backups").exists()


# --------------------------------------------------------------------------- #
# Antes de migrar el esquema
# --------------------------------------------------------------------------- #
def test_antes_de_migrar_se_guarda_la_base_tal_cual_estaba(tmp_path):
    ruta = tmp_path / "lanmanager.db"
    vieja = _base(tmp_path, "lanmanager.db", equipos=2)
    with vieja.connect() as c:                 # una instalacion de la version anterior
        c.execute("ALTER TABLE devices DROP COLUMN notes")
        c.execute("PRAGMA user_version = 5")
    vieja.close()

    nueva = Database(str(ruta))
    nueva.init()
    copias = list(backup_dir_for(ruta).glob("lanmanager-v5-previa-*.db"))
    assert len(copias) == 1
    con = sqlite3.connect(str(copias[0]))
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 5
        columnas = {fila[1] for fila in con.execute("PRAGMA table_info(devices)")}
        assert "notes" not in columnas, "es la base de ANTES de migrar"
        assert con.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 2
    finally:
        con.close()
    nueva.init()                               # ya migrada: no hay otra copia
    assert len(list(backup_dir_for(ruta).glob("*-previa-*"))) == 1


def test_una_base_nueva_o_al_dia_no_genera_copias_de_migracion(tmp_path):
    db = Database(str(tmp_path / "nueva.db"))
    db.init()
    db.init()
    assert not (tmp_path / "backups").exists()


def test_si_no_se_puede_copiar_antes_de_migrar_la_app_abre_igual(tmp_path, monkeypatch):
    ruta = tmp_path / "v5.db"
    vieja = _base(tmp_path, "v5.db", equipos=1)
    with vieja.connect() as c:
        c.execute("ALTER TABLE devices DROP COLUMN notes")
        c.execute("PRAGMA user_version = 5")
    vieja.close()
    import db.backup as modulo

    def falla(source, dest):
        raise OSError("sin permiso")
    monkeypatch.setattr(modulo, "copy_database", falla)
    nueva = Database(str(ruta))
    nueva.init()
    assert nueva.schema_version() == 9


# --------------------------------------------------------------------------- #
# Configuracion, planificador, API y panel
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("valor, esperado", [(None, 7), ("14", 14), ("0", 0), ("-3", 0), ("9999", 365)])
def test_backup_keep_en_config(tmp_path, monkeypatch, valor, esperado):
    import api.config as config_module
    from api.config import Config
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "no-existe.ini")
    monkeypatch.delenv("LANMGR_BACKUP_KEEP", raising=False)
    if valor is not None:
        monkeypatch.setenv("LANMGR_BACKUP_KEEP", valor)
    assert Config.load().backup_keep == esperado


def test_backup_keep_desde_config_ini(tmp_path, monkeypatch):
    import api.config as config_module
    from api.config import Config
    ini = tmp_path / "config.ini"
    ini.write_text("[server]\nbackup_keep = 30\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_FILE", ini)
    monkeypatch.delenv("LANMGR_BACKUP_KEEP", raising=False)
    assert Config.load().backup_keep == 30


def test_el_planificador_programa_la_copia_aunque_no_se_escanee(tmp_path):
    from agent.scanner_service import ScannerService
    db = _base(tmp_path)
    for keep, esperado in ((7, True), (0, False)):
        svc = ScannerService(db, backup_service=BackupService(db, keep=keep))
        svc.start(scan_enabled=False)
        try:
            ids = {job.id for job in svc._scheduler.get_jobs()}
            assert ("daily_backup" in ids) is esperado, keep
        finally:
            svc.stop()


def test_un_fallo_de_la_copia_no_rompe_el_planificador(tmp_path):
    from agent.scanner_service import ScannerService

    class Rota:
        enabled = True

        def run_if_due(self):
            raise RuntimeError("explota")

    svc = ScannerService(_base(tmp_path), backup_service=Rota())
    assert svc.backup_if_due() is None
    assert ScannerService(_base(tmp_path, "otra.db")).backup_if_due() is None


async def test_la_api_informa_y_hace_la_copia(client, app, monkeypatch):
    import api.routers.tools as tools
    auditado = []
    monkeypatch.setattr(tools, "audit", lambda accion, **campos: auditado.append((accion, campos)))
    r = (await client.get("/api/backup")).json()
    assert r["enabled"] is True and r["keep"] == 7 and r["count"] == 0 and r["last"] is None
    assert r["directory"] == str(Path(app.state.db.path).resolve().parent / "backups")
    hecho = await client.post("/api/backup")
    assert hecho.status_code == 200
    estado = hecho.json()
    assert estado["count"] == 1 and estado["last"]["size"] > 0
    assert Path(estado["directory"], estado["last"]["file"]).exists()
    assert auditado == [("backup_now", {"file": estado["last"]["file"]})]


async def test_la_api_dice_si_las_copias_estan_desactivadas(tmp_path, monkeypatch):
    import httpx
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "false")
    monkeypatch.setenv("LANMGR_AUTH_REQUIRED", "false")
    monkeypatch.setenv("LANMGR_DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("LANMGR_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("LANMGR_BACKUP_KEEP", "0")
    from api.app import create_app
    from api.config import Config
    app = create_app(Config.load())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        assert (await c.get("/api/backup")).json()["enabled"] is False
        r = await c.post("/api/backup")
        assert r.status_code == 409 and "están apagadas" in r.json()["detail"] and "backup_keep" not in r.json()["detail"]


def test_el_panel_muestra_las_copias_al_abrir_ajustes():
    raiz = Path(__file__).resolve().parents[1] / "dashboard"
    html = (raiz / "index.html").read_text(encoding="utf-8")
    from panel import APP_JS as js
    assert 'id="aj-copias"' in html and 'data-hacer="aju-copia"' in js
    assert "void loadRoutedInterface(); void loadBackup();" in js
    assert 'api("/api/backup", { method: "POST" })' in js


@pytest.mark.skipif(__import__("os").name != "nt", reason="limite de rutas de Windows")
def test_una_ruta_demasiado_larga_se_explica_en_vez_de_unable_to_open(tmp_path):
    db = _base(tmp_path)
    profunda = tmp_path.joinpath(*["carpeta-con-nombre-largo"] * 12) / "copia.db"
    with db.connect() as conn, pytest.raises(OSError, match="demasiado larga para Windows"):
        copy_database(conn, profunda)
    assert not profunda.parent.exists(), "no se crean carpetas para nada"
