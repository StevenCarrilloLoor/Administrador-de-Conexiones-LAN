"""Volver a una copia cuando las cosas van mal: base dañada, disco lleno, corte de luz.

Es justo cuando hace falta. Aquí no se abre la base real: todo son bases de prueba.
"""
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

import db.backup as bk
import launcher
from api.auth import AuthService
from db.backup import BackupService, CopiaNoValida, VueltaPendiente, aplicar_vuelta, ultima_copia_buena
from db.database import Database
from db.repositories import SettingsRepository
from tests.test_volver_a_una_copia import AHORA, AYER, _contar, _equipo, casa  # noqa: F401

HOY = "lanmanager-2026-12-22.db"


def romper_pagina(ruta: Path) -> None:
    """Una página de índice estropeada: la app abre, pero la base ya no es de fiar."""
    con = sqlite3.connect(str(ruta))
    tam = con.execute("PRAGMA page_size").fetchone()[0]
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    pagina = con.execute("SELECT rootpage FROM sqlite_master WHERE type = 'index' AND tbl_name = 'alerts'").fetchone()[0]
    con.close()
    datos = bytearray(ruta.read_bytes())
    datos[(pagina - 1) * tam:pagina * tam] = b"\xff" * tam
    ruta.write_bytes(bytes(datos))


def ilegible(carpeta: Path) -> bytes:
    basura = b"basura" * 9000
    for resto in ("-wal", "-shm"):
        (carpeta / f"lanmanager.db{resto}").unlink(missing_ok=True)
    (carpeta / "lanmanager.db").write_bytes(basura)
    return basura


def apartadas(carpeta: Path) -> list[Path]:
    return sorted((carpeta / "backups").glob("lanmanager-antes-de-volver-*.db"))


# -- la base de hoy está dañada ------------------------------------------------- #
def test_con_la_base_danada_se_vuelve_igual_y_lo_danado_se_guarda(casa):
    """Antes decía «está en uso» y no cambiaba nada: fallaba justo cuando hacía falta."""
    db, copias, carpeta = casa
    AuthService(SettingsRepository(db)).setup("duena", "ClaveDeHoy22")
    copias.preparar_vuelta(AYER)
    db.close()
    romper_pagina(carpeta / "lanmanager.db")
    antes = (carpeta / "lanmanager.db").read_bytes()
    assert aplicar_vuelta(db.path) is True
    assert _contar(db.path) == 1 and Database(db.path).integrity_ok()
    assert apartadas(carpeta)[0].read_bytes() == antes, "lo dañado se guarda tal cual, por si se puede rescatar"
    assert copias.status()["restore"]["state"] == "hecha"
    # La cuenta aún se podía leer: sigue valiendo la de hoy.
    assert AuthService(SettingsRepository(Database(db.path))).verify_credentials("duena", "ClaveDeHoy22")


def test_con_la_base_ilegible_se_vuelve_y_la_cuenta_se_crea_otra_vez(casa):
    """Sin poder leer la cuenta de hoy no se resucita la de la copia: podría ser una que ya cambiaste."""
    db, copias, carpeta = casa
    AuthService(SettingsRepository(db)).setup("duena", "ClaveDeAyer1")
    copias.backup_now(AHORA)
    copias.preparar_vuelta(HOY)
    db.close()
    basura = ilegible(carpeta)
    assert aplicar_vuelta(db.path) is True
    nueva = Database(db.path)
    nueva.init()
    assert _contar(db.path) == 3 and nueva.integrity_ok()
    assert AuthService(SettingsRepository(nueva)).is_configured() is False
    assert apartadas(carpeta)[0].read_bytes() == basura


def test_un_wal_de_la_base_danada_no_se_aplica_sobre_la_nueva(casa):
    """El -wal viejo junto a la base nueva mezclaría las dos."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    ilegible(carpeta)
    (carpeta / "lanmanager.db-wal").write_bytes(b"restos del diario anterior")
    assert aplicar_vuelta(db.path) is True
    assert not (carpeta / "lanmanager.db-wal").exists() and _contar(db.path) == 1
    guardado = apartadas(carpeta)[0]
    assert guardado.with_name(guardado.name + "-wal").read_bytes() == b"restos del diario anterior"


def test_una_base_cortada_por_la_mitad_cuenta_como_danada(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    ruta = carpeta / "lanmanager.db"
    datos = ruta.read_bytes()
    ruta.write_bytes(datos[:len(datos) // 2 + 100])
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_con_el_wal_de_hoy_sin_volcar_lo_danado_se_guarda_sin_tocarlo(casa):
    """Tras un corte de luz queda un -wal: hay que guardarlo, no mezclarlo con lo roto."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    ruta, wal = carpeta / "lanmanager.db", carpeta / "lanmanager.db-wal"
    db.close()
    romper_pagina(ruta)
    otra = sqlite3.connect(str(ruta))
    otra.execute("UPDATE devices SET notes = 'x'")
    otra.commit()
    guardado, diario = ruta.read_bytes(), wal.read_bytes()
    otra.close()
    ruta.write_bytes(guardado)
    wal.write_bytes(diario)
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    antes = apartadas(carpeta)[0]
    assert antes.read_bytes() == guardado and antes.with_name(antes.name + "-wal").read_bytes() == diario
    assert not wal.exists()


def test_si_otro_programa_tiene_la_base_danada_no_se_cambia_nada(casa, monkeypatch):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    basura = ilegible(carpeta)
    (carpeta / "lanmanager.db-wal").write_bytes(b"diario")
    with open(carpeta / "lanmanager.db", "rb"):
        assert aplicar_vuelta(db.path) is False
    assert (carpeta / "lanmanager.db").read_bytes() == basura
    assert (carpeta / "lanmanager.db-wal").read_bytes() == b"diario" and not apartadas(carpeta)
    assert "en uso" in copias.status()["restore"]["error"]


def test_sin_base_tambien_se_vuelve(casa):
    """Alguien borró la base dañada a mano: la vuelta pedida sigue valiendo."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    for resto in ("", "-wal", "-shm"):
        (carpeta / f"lanmanager.db{resto}").unlink(missing_ok=True)
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_al_rotar_lo_apartado_se_lleva_tambien_su_wal(casa):
    db, copias, carpeta = casa
    for i in range(6):
        vieja = carpeta / "backups" / f"lanmanager-antes-de-volver-2026010{i + 1}-120000.db"
        vieja.write_bytes(b"x")
        vieja.with_name(vieja.name + "-wal").write_bytes(b"x")
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    assert not list((carpeta / "backups").glob("*20260101*")) and list((carpeta / "backups").glob("*20260106*.db-wal"))


# -- la copia elegida no se pierde ------------------------------------------------ #
def test_la_rotacion_no_borra_la_copia_elegida(tmp_path):
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    copias = BackupService(db, keep=7)
    for i in range(7):
        _equipo(db, i + 1)
        copias.backup_now(AHORA - timedelta(days=6 - i))
    vieja = copias.daily_copies()[0].name
    copias.preparar_vuelta(vieja)
    copias.run_if_due(AHORA + timedelta(days=1))
    copias.run_if_due(AHORA + timedelta(days=2))
    assert (copias.directory / vieja).exists() and len(copias.daily_copies()) == 8
    db.close()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    # Cumplida la vuelta, vuelve a rotar como las demás.
    copias.run_if_due(AHORA + timedelta(days=3))
    assert not (copias.directory / vieja).exists() and len(copias.daily_copies()) == 7


def test_olvidar_equipos_no_borra_la_copia_elegida(casa):
    _, copias, _ = casa
    elegida = copias.backup_before_forget(AHORA - timedelta(hours=9))
    copias.preparar_vuelta(elegida.name)
    for h in range(8, 0, -1):
        copias.backup_before_forget(AHORA - timedelta(hours=h))
    assert elegida.exists() and len(copias.forget_copies()) == bk.FORGET_KEEP + 1


def test_hacer_copia_ahora_no_pisa_la_de_hoy_si_es_la_elegida(casa):
    """Volvería a lo de ahora mismo, no a lo que se eligió."""
    db, copias, carpeta = casa
    copias.backup_now(AHORA)
    copias.preparar_vuelta(HOY)
    _equipo(db, 4)
    with pytest.raises(VueltaPendiente, match="cancela"):
        copias.backup_now(AHORA)
    assert _contar(carpeta / "backups" / HOY) == 3
    copias.cancelar_vuelta()
    copias.backup_now(AHORA)
    assert _contar(carpeta / "backups" / HOY) == 4


async def test_por_la_api_se_explica_en_vez_de_fallar(client, app):
    app.state.backup.backup_now()
    nombre = (await client.get("/api/backup/copies")).json()["copies"][0]["file"]
    await client.post("/api/backup/restore", json={"file": nombre})
    r = await client.post("/api/backup")
    assert r.status_code == 409 and "cancela" in r.json()["detail"]


def test_si_la_elegida_desaparece_no_se_rehace_con_lo_de_hoy(casa):
    """Con el mismo nombre volvería a lo de ahora y diría que ha vuelto."""
    _, copias, carpeta = casa
    copias.backup_now(AHORA)
    copias.preparar_vuelta(HOY)
    (carpeta / "backups" / HOY).unlink()
    assert copias.run_if_due(AHORA) is None and not (carpeta / "backups" / HOY).exists()


def test_se_puede_volver_a_una_copia_hecha_despues_de_otra_vuelta(casa):
    """Esa copia ya trae apuntada la vuelta anterior."""
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    copias.backup_now(AHORA)
    _equipo(db, 8)
    copias.preparar_vuelta(HOY)
    db.close()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_dos_vueltas_en_el_mismo_segundo_no_se_pisan(casa):
    db, _, _ = casa
    primera = bk._nombre_antes(db.path)
    primera.write_bytes(b"x")
    assert bk._nombre_antes(db.path) != primera


def test_borrada_no_es_lo_mismo_que_danada(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    (carpeta / "backups" / AYER).unlink()
    db.close()
    assert aplicar_vuelta(db.path) is False
    error = copias.status()["restore"]["error"]
    assert "ya no está" in error and "dañada" not in error


# -- la nota no se puede escribir, el disco está lleno, se va la luz --------------- #
def test_si_la_nota_no_se_puede_escribir_la_app_abre_y_no_se_repite_la_vuelta(casa, monkeypatch):
    """Repetirla al día siguiente se llevaría lo hecho en medio."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    real = bk._escribir_nota

    def no_se_puede(*a):
        raise PermissionError(13, "la tiene abierta el antivirus")
    monkeypatch.setattr(bk, "_escribir_nota", no_se_puede)
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    _equipo(db, 7)
    db.close()
    assert aplicar_vuelta(db.path) is False and _contar(db.path) == 2, "ni siquiera con la nota aún sin escribir"
    monkeypatch.setattr(bk, "_escribir_nota", real)
    assert aplicar_vuelta(db.path) is False and _contar(db.path) == 2
    nota = copias.status()["restore"]
    assert nota["state"] == "hecha" and nota["previous"] == apartadas(carpeta)[0].name and nota["applied_at"]
    # Una petición nueva a la misma copia sí se cumple.
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_un_corte_de_luz_antes_del_cambio_no_deja_la_base_a_medias(casa, monkeypatch):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()

    class Corte(BaseException):
        pass

    def corte(origen, destino):
        if Path(destino).name == "lanmanager.db":
            raise Corte()
        return real(origen, destino)
    real = bk.os.replace
    monkeypatch.setattr(bk.os, "replace", corte)
    with pytest.raises(Corte):
        aplicar_vuelta(db.path)
    assert _contar(db.path) == 3
    monkeypatch.setattr(bk.os, "replace", real)
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_con_el_disco_lleno_la_app_abre_con_lo_de_hoy_y_dice_la_verdad(casa, monkeypatch):
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    db.close()

    def lleno(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(bk, "copy_database", lleno)
    assert aplicar_vuelta(db.path) is False and _contar(db.path) == 3
    error = copias.status()["restore"]["error"]
    assert "espacio" in error and "en uso" not in error


def test_ocupada_se_dice_ocupada(casa):
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    db.close()
    otra = sqlite3.connect(db.path)
    otra.execute("BEGIN IMMEDIATE")
    try:
        assert aplicar_vuelta(db.path) is False
    finally:
        otra.close()
    assert "en uso" in copias.status()["restore"]["error"]


# -- el lanzador, si la base no se puede abrir --------------------------------------- #
def test_la_ultima_copia_buena_se_salta_las_rotas(casa):
    db, copias, carpeta = casa
    copias.backup_now(AHORA)
    (carpeta / "backups" / HOY).write_bytes(b"rota" * 5000)
    assert ultima_copia_buena(db.path)["file"] == AYER
    (carpeta / "backups" / AYER).unlink()
    assert ultima_copia_buena(db.path) is None


def test_lo_que_se_dejo_atras_se_ofrece_lo_ultimo(casa):
    """Una copia de «antes de volver» es más reciente, pero alguien decidió salir de ella."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    assert ultima_copia_buena(db.path)["file"] == AYER
    (carpeta / "backups" / AYER).unlink()
    assert ultima_copia_buena(db.path)["file"] == apartadas(carpeta)[0].name


def test_si_al_abrir_falla_la_base_no_se_queda_abierta(casa, monkeypatch):
    """Con el archivo abierto no se podría apartar para poner la copia."""
    db, _, carpeta = casa
    db.close()
    otra = Database(db.path)

    def rota(conn):
        raise sqlite3.DatabaseError("database disk image is malformed")
    monkeypatch.setattr(otra, "_ensure_journal", rota)
    with pytest.raises(sqlite3.DatabaseError):
        otra.init()
    assert otra.idle_connections == 0
    (carpeta / "lanmanager.db").rename(carpeta / "movida.db")


@pytest.fixture
def lanzador(casa, monkeypatch):
    """launcher.main() con la base ilegible y sin ventanas, navegador ni bandeja."""
    from api.config import Config
    db, copias, carpeta = casa
    db.close()
    basura = ilegible(carpeta)
    avisos, abierta = [], []
    respuesta = [launcher.IDYES]

    def cuadro(texto, title="", style=0):
        avisos.append(texto)
        return respuesta[0]

    def servidor(cfg, **k):
        Database(cfg.db_path).init()
        abierta.append(_contar(cfg.db_path))
        return object(), object()
    monkeypatch.setenv("LANMGR_DB_PATH", db.path)
    monkeypatch.setenv("LANMGR_LOG_DIR", str(carpeta / "logs"))
    monkeypatch.setattr(launcher, "message_box", cuadro)
    monkeypatch.setattr(launcher, "start_server", servidor)
    for nombre in ("ensure_std_streams", "setup_launcher_logging", "emergency_restore", "ensure_npcap"):
        monkeypatch.setattr(launcher, nombre, lambda *a, **k: None)
    monkeypatch.setattr(launcher, "existing_instance", lambda cfg: False)
    monkeypatch.setattr(launcher, "loopback_port_in_use", lambda cfg: False)
    monkeypatch.setattr(launcher, "install_console_close_handler", lambda f: None)
    monkeypatch.setattr(launcher, "wait_until_ready", lambda cfg, **k: True)
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(launcher, "run_tray", lambda *a: None)
    monkeypatch.setattr(launcher.sys, "argv", ["AdministradorLAN.exe"])
    assert Config.load().db_path == db.path
    return avisos, abierta, respuesta, carpeta, basura


def test_con_la_base_ilegible_se_ofrece_la_ultima_copia_buena(lanzador):
    """Antes: «Error inesperado al iniciar: file is not a database», y las copias a mano."""
    avisos, abierta, _, carpeta, basura = lanzador
    assert launcher.main() == 0
    assert len(avisos) == 1 and "con 1 equipo." in avisos[0] and "dañad" in avisos[0]
    assert abierta == [1] and apartadas(carpeta)[0].read_bytes() == basura


def test_si_dice_que_no_no_se_toca_nada(lanzador):
    avisos, abierta, respuesta, carpeta, basura = lanzador
    respuesta[0] = launcher.IDNO
    assert launcher.main() == 1 and abierta == []
    assert (carpeta / "lanmanager.db").read_bytes() == basura and not apartadas(carpeta)


def test_sin_ninguna_copia_se_puede_empezar_de_cero_sin_perder_lo_danado(lanzador):
    avisos, abierta, _, carpeta, basura = lanzador
    for p in (carpeta / "backups").glob("*.db"):
        p.unlink()
    assert launcher.main() == 0 and abierta == [0]
    assert "ninguna copia" in avisos[0] and apartadas(carpeta)[0].read_bytes() == basura


def test_otro_error_de_la_base_no_se_confunde_con_danada(lanzador, monkeypatch):
    avisos, abierta, _, carpeta, basura = lanzador

    def ocupada(cfg, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(launcher, "start_server", ocupada)
    assert launcher.main() == 1 and len(avisos) == 1 and "copia" not in avisos[0]
    assert (carpeta / "lanmanager.db").read_bytes() == basura


def test_una_base_vacia_o_de_una_version_nueva_no_es_una_base_danada():
    with pytest.raises(sqlite3.DatabaseError) as e:
        sqlite3.connect(":memory:").execute("SELECT * FROM no_existe")
    assert not bk.esta_danada(e.value) and not bk.esta_danada(OSError("x")) and issubclass(CopiaNoValida, ValueError)
