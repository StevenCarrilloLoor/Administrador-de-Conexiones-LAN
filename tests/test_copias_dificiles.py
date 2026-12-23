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


pytestmark = pytest.mark.usefixtures("con_y_sin_setconfig")


@pytest.fixture(params=[
    pytest.param(True, id="", marks=pytest.mark.skipif(not bk._CON_SETCONFIG, reason="Python 3.11")),
    pytest.param(False, id="como_en_python_3.11"),
])
def con_y_sin_setconfig(request, monkeypatch):
    """Los dos caminos de `_guardar_la_de_hoy`: el de 3.11 solo se rompia en el CI."""
    monkeypatch.setattr(bk, "_CON_SETCONFIG", request.param)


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
    assert "Otro programa" in copias.status()["restore"]["error"]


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
    assert "espacio" in error and "Otro programa" not in error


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
    assert "Otro programa" in copias.status()["restore"]["error"]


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


# -- lo que encontró la revisión en contexto limpio ---------------------------------- #
def _no_deja_poner(monkeypatch, veces, tambien_la_danada=False):
    """Otro programa tiene abierta la base recién puesta: `os.replace` falla `veces` veces."""
    real, fallos = bk.os.replace, []

    def reemplazar(origen, destino):
        es_la_nueva = Path(origen).name.endswith(".volver")
        if Path(destino).name == "lanmanager.db" and (es_la_nueva or tambien_la_danada) and len(fallos) < veces:
            fallos.append(destino)
            raise PermissionError(13, "lo tiene abierto el antivirus")
        return real(origen, destino)
    monkeypatch.setattr(bk, "_ESPERA", 0)
    monkeypatch.setattr(bk.os, "replace", reemplazar)
    return fallos


def test_si_no_se_puede_poner_la_copia_la_danada_vuelve_a_su_sitio(casa, monkeypatch):
    """Antes se quedaba SIN base: el arranque siguiente creaba una vacía y todo parecía perdido."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    basura = ilegible(carpeta)
    (carpeta / "lanmanager.db-wal").write_bytes(b"diario")
    fallos = _no_deja_poner(monkeypatch, 10**6)
    assert aplicar_vuelta(db.path) is False and len(fallos) == bk._INTENTOS
    assert (carpeta / "lanmanager.db").read_bytes() == basura
    assert (carpeta / "lanmanager.db-wal").read_bytes() == b"diario" and not apartadas(carpeta)
    assert copias.status()["restore"]["state"] == "fallo" and not (carpeta / "lanmanager.db.volver").exists()


def test_preparar_la_copia_no_deja_un_diario_suelto(casa, monkeypatch):
    """Tras un corte, el intento siguiente se lo aplicaría a otra copia."""
    db, copias, carpeta = casa
    AuthService(SettingsRepository(db)).setup("duena", "ClaveDeAyer1")
    copias.backup_now(AHORA)
    copias.preparar_vuelta(HOY)
    db.close()
    real, vistos = bk.json.dumps, []

    def dumps(*a, **k):          # se llama con el cambio de cuenta ya empezado
        vistos.append(sorted(p.name for p in carpeta.glob("lanmanager.db.volver*")))
        return real(*a, **k)
    monkeypatch.setattr(bk.json, "dumps", dumps)
    assert aplicar_vuelta(db.path) is True and vistos[0] == ["lanmanager.db.volver"]


def test_un_antivirus_que_suelta_el_archivo_enseguida_no_estropea_la_vuelta(casa, monkeypatch):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    ilegible(carpeta)
    fallos = _no_deja_poner(monkeypatch, 3)
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1 and len(fallos) == 3


def test_si_no_se_puede_ni_poner_ni_devolver_no_se_abre_una_vacia_y_despues_se_termina(casa, monkeypatch):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    basura = ilegible(carpeta)
    with monkeypatch.context() as m:
        _no_deja_poner(m, 10**6, tambien_la_danada=True)
        with pytest.raises(bk.VueltaAMedias, match="terminará sola"):
            aplicar_vuelta(db.path)
        with pytest.raises(bk.VueltaAMedias):
            aplicar_vuelta(db.path)
    assert not (carpeta / "lanmanager.db").exists() and apartadas(carpeta)[0].read_bytes() == basura
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    nota = copias.status()["restore"]
    assert nota["state"] == "hecha" and nota["file"] == AYER and nota["previous"] == apartadas(carpeta)[0].name


class Corte(BaseException):
    """Se va la luz: no hay except ni finally que valga."""


@pytest.mark.parametrize("desde_el_lanzador", [False, True])
def test_un_corte_con_la_danada_ya_apartada_se_termina_al_volver_a_abrir(casa, monkeypatch, desde_el_lanzador):
    """El arranque siguiente no veía ninguna base y creaba una vacía."""
    db, copias, carpeta = casa
    if not desde_el_lanzador:
        copias.preparar_vuelta(AYER)
    db.close()
    ilegible(carpeta)
    real = bk.os.replace

    def corte(origen, destino):
        if Path(destino).name == "lanmanager.db":
            raise Corte()
        return real(origen, destino)
    with monkeypatch.context() as m:
        m.setattr(bk.os, "replace", corte)
        with pytest.raises(Corte):
            bk.recuperar_base(db.path, AYER) if desde_el_lanzador else aplicar_vuelta(db.path)
    assert not (carpeta / "lanmanager.db").exists()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    nota = copias.status()["restore"]
    assert (nota["state"], nota["file"], nota["previous"]) == ("hecha", AYER, apartadas(carpeta)[0].name)
    assert aplicar_vuelta(db.path) is False, "y no se repite"


def test_un_resto_de_otro_intento_no_se_toma_por_una_vuelta_cortada(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    resto = carpeta / "lanmanager.db.volver"
    resto.write_bytes((carpeta / "lanmanager.db").read_bytes())
    assert aplicar_vuelta(db.path) is False and not resto.exists()
    # Uno a medio escribir tampoco vale, aunque no haya base.
    resto.write_bytes(b"a medias" * 600)
    (carpeta / "lanmanager.db").unlink()
    assert aplicar_vuelta(db.path) is False and not (carpeta / "lanmanager.db").exists()


def test_con_el_diario_abierto_por_otro_no_se_mezclan_las_dos_bases(casa):
    """SQLite decía que sí, dejaba el -wal, y al abrir se lo aplicaba a la copia: una mezcla corrupta."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    ruta, wal = carpeta / "lanmanager.db", carpeta / "lanmanager.db-wal"
    otra = sqlite3.connect(str(ruta))
    otra.execute("UPDATE devices SET custom_name = 'De hoy'")
    otra.commit()
    guardado, diario = ruta.read_bytes(), wal.read_bytes()
    otra.close()
    ruta.write_bytes(guardado)
    wal.write_bytes(diario)
    with open(wal, "rb"):
        assert aplicar_vuelta(db.path) is False
    assert "Otro programa" in copias.status()["restore"]["error"]
    con = sqlite3.connect(db.path)
    assert con.execute("SELECT COUNT(*) FROM devices WHERE custom_name = 'De hoy'").fetchone()[0] == 3
    assert con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    con.close()
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


# -- una base de 0 bytes --------------------------------------------------------------- #
def vaciar(carpeta: Path, diario: bytes = b"") -> None:
    ilegible(carpeta)
    (carpeta / "lanmanager.db").write_bytes(b"")
    if diario:
        (carpeta / "lanmanager.db-wal").write_bytes(diario)


def test_una_base_de_cero_bytes_es_una_base_danada_y_no_una_nueva(casa):
    """Tras un corte de luz el archivo puede quedar en 0 bytes: abría vacía, sin decir nada."""
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    vaciar(carpeta, b"diario de hoy")
    with pytest.raises(bk.BaseVacia) as e:
        Database(db.path).init()
    assert bk.base_rota(e.value, db.path) and (carpeta / "lanmanager.db-wal").read_bytes() == b"diario de hoy"
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1
    antes = apartadas(carpeta)[0]
    assert antes.with_name(antes.name + "-wal").read_bytes() == b"diario de hoy"
    assert copias.status()["restore"]["account_lost"] is True, "su cuenta no se pudo leer, y se dice"


def test_un_archivo_vacio_recien_creado_se_estrena_como_siempre(tmp_path):
    ruta = tmp_path / "lanmanager.db"
    ruta.write_bytes(b"")
    db = Database(str(ruta))
    db.init()
    assert db.integrity_ok()
    db.close()
    ruta.write_bytes(b"")
    (tmp_path / "lanmanager.db-wal").write_bytes(b"diario")
    assert bk.se_quedo_vacia(ruta), "con su diario al lado ya no es una recién creada"


def test_una_base_sin_tablas_no_impide_volver(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    db.close()
    ilegible(carpeta)
    (carpeta / "lanmanager.db").unlink()
    con = sqlite3.connect(db.path)
    con.execute("CREATE TABLE otra (x)")
    con.commit()
    con.close()
    assert aplicar_vuelta(db.path) is True and _contar(db.path) == 1


def test_el_lanzador_ofrece_la_copia_tambien_con_la_base_en_cero_bytes(lanzador):
    avisos, abierta, _, carpeta, _ = lanzador
    vaciar(carpeta)
    assert launcher.main() == 0 and abierta == [1] and "con 1 equipo." in avisos[0]


# -- sectores malos ---------------------------------------------------------------------- #
def _de_lectura():
    e = sqlite3.OperationalError("disk I/O error")
    e.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ
    return e


@pytest.mark.parametrize("winerror, roto", [(23, True), (1117, True), (33, False)])
def test_un_sector_malo_no_es_un_archivo_ocupado(casa, monkeypatch, winerror, roto):
    """Windows da los dos como «permiso denegado»: con el disco roto se decía «está en uso»."""
    db, _, _ = casa

    def leer(f):
        raise OSError(None, "de Windows", None, winerror)
    monkeypatch.setattr(bk, "_leer_trozo", leer)
    assert bk.base_rota(_de_lectura(), db.path) is roto


def test_un_trozo_bloqueado_de_verdad_por_otro_no_es_un_disco_roto(casa):
    import msvcrt
    db, _, carpeta = casa
    db.close()
    ruta = carpeta / "lanmanager.db"
    assert bk._no_se_puede_leer(ruta) is False
    with open(ruta, "r+b") as f:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 4096)
        assert bk._no_se_puede_leer(ruta) is False
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 4096)


def test_con_sectores_malos_el_lanzador_tambien_ofrece_la_copia(lanzador, monkeypatch):
    avisos, abierta, _, carpeta, _ = lanzador
    servidor, veces = launcher.start_server, []

    def primero_falla(cfg, **k):
        veces.append(1)
        if len(veces) == 1:
            raise _de_lectura()
        return servidor(cfg, **k)
    monkeypatch.setattr(launcher, "start_server", primero_falla)
    monkeypatch.setattr(bk, "_no_se_puede_leer", lambda ruta: True)
    assert launcher.main() == 0 and abierta == [1] and "dañad" in avisos[0]


# -- la copia está ocupada, no rota ---------------------------------------------------------- #
def en_exclusiva(ruta: Path):
    """Como un programa de copias: nadie más puede abrirla."""
    import _winapi
    mano = _winapi.CreateFile(str(ruta), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    return lambda: _winapi.CloseHandle(mano)


def test_con_la_unica_copia_ocupada_no_se_ofrece_empezar_de_cero(lanzador, monkeypatch):
    """Decía «no hay ninguna copia que sirva» y proponía una base vacía."""
    avisos, abierta, _, carpeta, basura = lanzador
    monkeypatch.setattr(bk, "_ESPERA", 0)
    soltar = en_exclusiva(carpeta / "backups" / AYER)
    try:
        assert launcher.main() == 1
    finally:
        soltar()
    assert abierta == [] and (carpeta / "lanmanager.db").read_bytes() == basura and not apartadas(carpeta)
    assert len(avisos) == 1 and "la tiene abierta otro programa" in avisos[0] and "vacía" not in avisos[0]
    assert launcher.main() == 0 and abierta == [1], "en cuanto la suelta, se ofrece"


def test_si_la_mas_reciente_esta_ocupada_se_dice_y_se_ofrece_la_anterior(lanzador, monkeypatch):
    avisos, abierta, respuesta, carpeta, _ = lanzador
    monkeypatch.setattr(bk, "_ESPERA", 0)
    respuesta[0] = launcher.IDNO
    hoy = carpeta / "backups" / HOY
    hoy.write_bytes((carpeta / "backups" / AYER).read_bytes())
    soltar = en_exclusiva(hoy)
    try:
        assert launcher.main() == 1
    finally:
        soltar()
    assert "Hay otra más reciente" in avisos[0] and "responde No" in avisos[0] and abierta == []


def test_una_copia_que_se_suelta_enseguida_se_usa(casa, monkeypatch):
    db, copias, _ = casa
    copias.backup_now(AHORA)
    real, veces = bk._revisar_copia, []

    def revisar(ruta, **k):
        if ruta.name == HOY and len(veces) < 3:
            veces.append(1)
            raise bk.CopiaOcupada("ocupada")
        return real(ruta, **k)
    monkeypatch.setattr(bk, "_ESPERA", 0)
    monkeypatch.setattr(bk, "_revisar_copia", revisar)
    buena = ultima_copia_buena(db.path)
    assert (buena["file"], buena["devices"], buena["busy"]) == (HOY, 3, None)


def test_elegir_la_de_hoy_mientras_se_rehace_no_cambia_lo_elegido(casa, monkeypatch):
    """Se elegía con 3 equipos y, al terminar la copia en marcha, tenía otra cosa."""
    import threading
    db, copias, carpeta = casa
    copias.backup_now(AHORA)
    _equipo(db, 4)
    dentro, sigue, real = threading.Event(), threading.Event(), bk.copy_database

    def lenta(*a):
        dentro.set()
        assert sigue.wait(20)
        return real(*a)
    monkeypatch.setattr(bk, "copy_database", lenta)
    copiando = threading.Thread(target=copias.backup_now, args=(AHORA,))
    elegida = []
    eligiendo = threading.Thread(target=lambda: elegida.append(copias.preparar_vuelta(HOY)["restore"]["devices"]))
    copiando.start()
    assert dentro.wait(20)
    eligiendo.start()
    eligiendo.join(0.3)
    sigue.set()
    copiando.join(20)
    eligiendo.join(20)
    assert elegida == [4] and _contar(carpeta / "backups" / HOY) == 4, "lo que se dijo es lo que hay"


# -- la aplicación entera ----------------------------------------------------------------------- #
def test_con_los_ajustes_danados_la_app_suelta_la_base_y_se_puede_recuperar(casa, monkeypatch):
    """La base abría, fallaba después, y la recuperación decía siempre «está en uso»."""
    from api.app import create_app
    from api.config import Config
    db, _, carpeta = casa
    db.close()
    ruta = carpeta / "lanmanager.db"
    con = sqlite3.connect(str(ruta))
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    tam = con.execute("PRAGMA page_size").fetchone()[0]
    paginas = [f[0] for f in con.execute("SELECT rootpage FROM sqlite_master WHERE tbl_name = 'settings'")]
    con.close()
    datos = bytearray(ruta.read_bytes())
    for p in paginas:
        datos[(p - 1) * tam:p * tam] = b"\xff" * tam
    ruta.write_bytes(bytes(datos))
    cfg = Config(db_path=str(ruta), log_dir=str(carpeta / "logs"))
    with pytest.raises(sqlite3.DatabaseError) as e:
        create_app(cfg)
    assert bk.base_rota(e.value, ruta)
    assert bk.recuperar_base(ruta, AYER) is None and _contar(ruta) == 1


def test_el_lanzador_explica_una_vuelta_a_medias(lanzador, monkeypatch):
    avisos, _, _, _, _ = lanzador

    def a_medias(cfg, **k):
        raise bk.VueltaAMedias("La copia está lista, pero no se pudo poner.")
    monkeypatch.setattr(launcher, "start_server", a_medias)
    assert launcher.main() == 1 and avisos == ["La copia está lista, pero no se pudo poner."]


def test_una_copia_ocupada_se_sabe_al_momento(casa, monkeypatch):
    """SQLite tarda segundo y medio en rendirse y con diez intentos el aviso tardaba 18 s: no se llega a preguntarle."""
    preguntas = []
    monkeypatch.setattr(bk, "_solo_lectura", lambda *a, **k: preguntas.append(a))
    db, copias, carpeta = casa
    copias.backup_now(AHORA)
    soltar = en_exclusiva(carpeta / "backups" / HOY)
    try:
        preguntas.clear()
        with pytest.raises(bk.CopiaOcupada):
            bk._revisar_copia(carpeta / "backups" / HOY, version_maxima=99)
        assert not preguntas
    finally:
        soltar()
