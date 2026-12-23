"""Volver a una copia de seguridad y salir de una contraseña olvidada, sin tocar archivos a mano."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from api.auth import AuthService
from db.backup import (BackupService, CopiaNoValida, aplicar_vuelta, copy_database)
from db.database import Database
from db.repositories import DeviceRepository, SettingsRepository

AHORA = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def _equipo(db, n):
    DeviceRepository(db).upsert_seen(f"A4:00:00:00:10:{n:02X}", f"10.0.10.{n}", None, None, None, False)


def _contar(ruta):
    con = sqlite3.connect(str(ruta))
    try:
        return con.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    finally:
        con.close()


@pytest.fixture
def casa(tmp_path):
    """Una base con una copia de ayer (1 equipo) y hoy (3 equipos)."""
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    copias = BackupService(db, keep=7)
    _equipo(db, 1)
    copias.backup_now(AHORA - timedelta(days=1))
    _equipo(db, 2)
    _equipo(db, 3)
    return db, copias, tmp_path


AYER = "lanmanager-2026-12-21.db"


# -- lista --------------------------------------------------------------------- #
def test_la_lista_dice_que_hay_dentro_de_cada_copia(casa):
    db, copias, carpeta = casa
    copias.backup_before_forget(AHORA)
    lista = copias.listar()
    assert [c["kind"] for c in lista] == ["olvido", "diaria"], "la mas reciente primero"
    assert (lista[1]["file"], lista[1]["devices"], lista[0]["devices"]) == (AYER, 1, 3)
    assert lista[1]["size"] > 0 and lista[1]["at"] and lista[1]["usable"] is True


def test_una_copia_rota_se_lista_pero_no_se_puede_usar(casa):
    _, copias, carpeta = casa
    (carpeta / "backups" / "lanmanager-2026-12-20.db").write_bytes(b"esto no es una base" * 200)
    rota = next(c for c in copias.listar() if c["file"] == "lanmanager-2026-12-20.db")
    assert rota["usable"] is False and rota["devices"] is None
    with pytest.raises(CopiaNoValida):
        copias.preparar_vuelta("lanmanager-2026-12-20.db")


def test_no_se_listan_archivos_ajenos_ni_temporales(casa):
    _, copias, carpeta = casa
    for nombre in ("otra-2026-12-20.db", "lanmanager-2026-12-19.db.tmp", "notas.txt"):
        (carpeta / "backups" / nombre).write_bytes(b"x")
    assert [c["file"] for c in copias.listar()] == [AYER]


@pytest.mark.parametrize("nombre", [
    "../lanmanager.db", "..\\lanmanager.db", "../backups/" + AYER, "./" + AYER, AYER.upper(), "lanmanager.db", "notas.txt", "", None])
def test_solo_se_vuelve_a_lo_que_hay_en_la_carpeta_de_copias(casa, nombre):
    _, copias, carpeta = casa
    (carpeta / "backups" / "notas.txt").write_bytes(b"x")
    with pytest.raises(CopiaNoValida, match="ya no existe"):
        copias.preparar_vuelta(nombre)
    assert copias.preparar_vuelta(AYER)["restore"]["file"] == AYER      # la de verdad, si


# -- volver -------------------------------------------------------------------- #
def test_volver_se_aplica_al_arrancar_y_guarda_antes_lo_actual(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    assert _contar(db.path) == 3, "con la app abierta no se toca nada"
    assert copias.status()["restore"]["state"] == "pendiente"
    db.close()

    assert aplicar_vuelta(db.path) is True

    assert _contar(db.path) == 1
    antes = list((carpeta / "backups").glob("lanmanager-antes-de-volver-*.db"))
    assert len(antes) == 1 and _contar(antes[0]) == 3, "se puede deshacer"
    estado = BackupService(Database(db.path), keep=7).status()["restore"]
    assert (estado["state"], estado["file"], estado["previous"]) == ("hecha", AYER, antes[0].name)
    assert aplicar_vuelta(db.path) is False, "una sola vez"


def test_lo_escrito_y_aun_en_el_wal_tambien_se_guarda(casa):
    """La app se cerro de golpe: lo ultimo sigue en el -wal y no puede perderse."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    abierta = sqlite3.connect(db.path)
    abierta.execute("PRAGMA journal_mode = WAL")
    abierta.execute("UPDATE devices SET custom_name = 'En el wal' WHERE id = 3")
    abierta.commit()
    crudo, wal = (carpeta / "lanmanager.db").read_bytes(), (carpeta / "lanmanager.db-wal").read_bytes()
    abierta.close()
    (carpeta / "lanmanager.db").write_bytes(crudo)
    (carpeta / "lanmanager.db-wal").write_bytes(wal)
    assert aplicar_vuelta(db.path) is True
    antes = next((carpeta / "backups").glob("lanmanager-antes-de-volver-*.db"))
    con = sqlite3.connect(str(antes))
    assert con.execute("SELECT custom_name FROM devices WHERE id = 3").fetchone()[0] == "En el wal"
    con.close()
    assert _contar(db.path) == 1 and not (carpeta / "lanmanager.db-wal").exists()


def test_se_puede_cancelar(casa):
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    copias.cancelar_vuelta()
    assert copias.status()["restore"] is None
    db.close()
    assert aplicar_vuelta(db.path) is False and _contar(db.path) == 3


@pytest.mark.parametrize("nombre", ["../lanmanager.db", "lanmanager.db", "no-existe.db", "", "C:/Windows/x.db",
                                    "lanmanager-2026-12-21.db.tmp"])
def test_solo_se_vuelve_a_una_copia_de_la_lista(casa, nombre):
    with pytest.raises(CopiaNoValida):
        casa[1].preparar_vuelta(nombre)


def test_una_copia_de_una_version_mas_nueva_se_rechaza(casa):
    db, copias, carpeta = casa
    con = sqlite3.connect(str(carpeta / "backups" / AYER))
    con.execute(f"PRAGMA user_version = {db.schema_version() + 1}")
    con.close()
    with pytest.raises(CopiaNoValida, match="más nueva"):
        copias.preparar_vuelta(AYER)


def test_una_copia_que_abre_pero_esta_danada_por_dentro_se_rechaza(casa):
    """Se cuentan bien los equipos y aun asi hay una pagina rota: solo lo ve la revision a fondo."""
    _, copias, carpeta = casa
    ruta = carpeta / "backups" / AYER
    con = sqlite3.connect(str(ruta))
    tam = con.execute("PRAGMA page_size").fetchone()[0]
    pagina = con.execute("SELECT rootpage FROM sqlite_master WHERE type = 'index' AND tbl_name = 'alerts'").fetchone()[0]
    con.close()
    datos = bytearray(ruta.read_bytes())
    datos[(pagina - 1) * tam:pagina * tam] = b"\xff" * tam
    ruta.write_bytes(bytes(datos))
    con = sqlite3.connect(str(ruta))
    assert con.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 1
    con.close()
    assert copias.listar()[0]["state"] == "danada", "tampoco sale como buena en la lista"
    with pytest.raises(CopiaNoValida, match="dañada"):
        copias.preparar_vuelta(AYER)


def test_si_la_copia_se_estropea_antes_de_arrancar_no_se_pierde_nada(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    (carpeta / "backups" / AYER).write_bytes(b"rota" * 5000)
    db.close()
    assert aplicar_vuelta(db.path) is False
    assert _contar(db.path) == 3
    estado = copias.status()["restore"]
    assert estado["state"] == "fallo" and estado["error"]
    assert aplicar_vuelta(db.path) is False, "no se reintenta en cada arranque"


def test_con_la_base_en_uso_no_se_cambia(casa):
    """Otra copia de la aplicacion abierta: cambiar el archivo por debajo la romperia."""
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    db.close()
    otra = sqlite3.connect(db.path)
    otra.execute("SELECT COUNT(*) FROM devices").fetchone()
    try:
        assert aplicar_vuelta(db.path) is False
    finally:
        otra.close()
    assert _contar(db.path) == 3 and copias.status()["restore"]["state"] == "fallo"


def test_la_contrasena_de_hoy_se_conserva(casa):
    """Volver a una copia no puede dejarte fuera ni resucitar una contraseña que cambiaste."""
    db, copias, carpeta = casa
    auth = AuthService(SettingsRepository(db))
    auth.setup("duena", "ClaveDeAyer1")
    copias.backup_now(AHORA)
    auth.change_password("ClaveDeAyer1", "ClaveDeHoy22")
    sesion = auth.create_session_token("duena")
    copias.preparar_vuelta("lanmanager-2026-12-22.db")
    db.close()
    assert aplicar_vuelta(db.path) is True
    nueva = AuthService(SettingsRepository(Database(db.path)))
    assert nueva.verify_credentials("duena", "ClaveDeHoy22")
    assert not nueva.verify_credentials("duena", "ClaveDeAyer1")
    assert nueva.verify_session_token(sesion) == "duena"


def test_si_hoy_no_hay_cuenta_no_revive_la_de_la_copia(casa):
    db, copias, _ = casa
    ajustes = SettingsRepository(db)
    AuthService(ajustes).setup("intrusa", "ClaveVieja11")
    copias.backup_now(AHORA)
    AuthService(ajustes).olvidar_cuenta()
    copias.preparar_vuelta("lanmanager-2026-12-22.db")
    db.close()
    assert aplicar_vuelta(db.path) is True
    assert AuthService(SettingsRepository(Database(db.path))).is_configured() is False


def test_las_copias_de_antes_de_volver_rotan(casa):
    db, copias, carpeta = casa
    for i in range(8):
        (carpeta / "backups" / f"lanmanager-antes-de-volver-2026010{i + 1}-120000.db").write_bytes(b"x")
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    quedan = sorted(p.name for p in (carpeta / "backups").glob("lanmanager-antes-de-volver-*.db"))
    assert len(quedan) == 5 and "20260101" not in quedan[0]


def test_sin_nada_pendiente_no_se_toca_la_base(casa):
    db, _, carpeta = casa
    db.close()
    antes = (carpeta / "lanmanager.db").read_bytes()
    assert aplicar_vuelta(db.path) is False
    assert (carpeta / "lanmanager.db").read_bytes() == antes
    assert not (carpeta / "no" / "existe.db").exists() and aplicar_vuelta(str(carpeta / "no" / "existe.db")) is False


# -- por la API ---------------------------------------------------------------- #
async def test_la_api_lista_prepara_y_cancela(client, app):
    st = app.state
    st.backup.backup_now()
    copia = (await client.get("/api/backup/copies")).json()["copies"][0]
    r = await client.post("/api/backup/restore", json={"file": copia["file"]})
    assert r.status_code == 200 and r.json()["restore"]["state"] == "pendiente"
    assert (await client.get("/api/backup")).json()["restore"]["file"] == copia["file"]
    assert (await client.delete("/api/backup/restore")).json()["restore"] is None
    r = await client.post("/api/backup/restore", json={"file": "../otra.db"})
    assert r.status_code == 409 and "copia" in r.json()["detail"]


async def test_desde_el_movil_no_se_puede_volver_a_una_copia(client, app, monkeypatch):
    from fastapi import HTTPException

    from api.routers import settings as ajustes

    def remoto(request):
        raise HTTPException(status_code=403, detail="no")
    monkeypatch.setattr(ajustes, "_require_local_secret_action", remoto)
    app.state.backup.backup_now()
    nombre = (await client.get("/api/backup/copies")).json()["copies"][0]["file"]
    assert (await client.post("/api/backup/restore", json={"file": nombre})).status_code == 403
    assert app.state.backup.status()["restore"] is None


def test_al_crear_la_aplicacion_se_aplica_lo_pendiente(tmp_path):
    from api.app import create_app
    from api.config import Config
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    copias = BackupService(db, keep=7)
    copias.backup_now(AHORA - timedelta(days=1))
    _equipo(db, 1)
    copias.preparar_vuelta(AYER)
    db.close()
    app = create_app(Config(db_path=str(tmp_path / "lanmanager.db"), log_dir=str(tmp_path / "logs"),
                            auto_scan=False))
    assert len(app.state.device_repo.all()) == 0
    assert app.state.backup.status()["restore"]["state"] == "hecha"


# -- contraseña olvidada ------------------------------------------------------- #
def test_olvidar_la_cuenta_cierra_las_sesiones_y_deja_crear_otra(repos):
    auth = AuthService(repos["set"])
    auth.setup("duena", "ClaveOlvidada1")
    sesion = auth.create_session_token("duena")
    auth.olvidar_cuenta()
    assert auth.is_configured() is False and auth.verify_session_token(sesion) is None
    assert not auth.verify_credentials("duena", "ClaveOlvidada1")
    auth.setup("duena", "ClaveNueva222")
    assert auth.verify_credentials("duena", "ClaveNueva222")
    assert auth.verify_session_token(sesion) is None, "la sesion vieja no revive con la cuenta nueva"


def test_la_bandeja_pide_confirmacion_antes_de_quitar_la_contrasena(monkeypatch):
    import launcher
    hechos = []
    auth = type("A", (), {"is_configured": lambda s: True, "olvidar_cuenta": lambda s: hechos.append("olvidada")})()
    for respuesta, esperado in ((launcher.IDCANCEL, []), (launcher.IDOK, ["olvidada", "abierto"])):
        hechos.clear()
        monkeypatch.setattr(launcher, "message_box", lambda *a, **k: respuesta)
        launcher.restablecer_contrasena(auth, lambda: hechos.append("abierto"))
        assert hechos == esperado


def test_sin_cuenta_creada_la_bandeja_solo_abre_el_panel(monkeypatch):
    import launcher
    hechos = []
    auth = type("A", (), {"is_configured": lambda s: False, "olvidar_cuenta": lambda s: hechos.append("olvidada")})()
    monkeypatch.setattr(launcher, "message_box", lambda *a, **k: pytest.fail("no hay nada que confirmar"))
    launcher.restablecer_contrasena(auth, lambda: hechos.append("abierto"))
    assert hechos == ["abierto"]
