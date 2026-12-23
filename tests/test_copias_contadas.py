"""Lo que enseña «Copias de seguridad»: cada copia, por qué una no sirve y cómo va una vuelta."""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import db.backup as bk
from db.backup import BackupService, CopiaNoValida, aplicar_vuelta
from db.database import Database
from db.repositories import DeviceRepository, RuleRepository

AHORA = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
AYER = "lanmanager-2026-12-21.db"


@pytest.fixture
def casa(tmp_path):
    """Una base con una copia de ayer (1 equipo, con nombre) y hoy (3 equipos y una regla)."""
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    copias, equipos = BackupService(db, keep=7), DeviceRepository(db)

    def equipo(n):
        return equipos.upsert_seen(f"A4:00:00:00:10:{n:02X}", f"192.168.1.{n}", None, None, None, False).device_id
    equipos.update_meta(equipo(1), custom_name="Tele de Ana")
    copias.backup_now(AHORA - timedelta(days=1))
    RuleRepository(db).add("block", device_id=equipo(2))
    equipo(3)
    return db, copias, tmp_path / "backups"


# -- cada copia ----------------------------------------------------------------------------- #
def test_una_copia_buena_trae_todos_los_campos(casa):
    db, copias, _ = casa
    c, = copias.listar()
    assert (c["file"], c["kind"], c["devices"], c["named"], c["rules"]) == (AYER, "diaria", 1, 1, 0)
    assert (c["state"], c["usable"], c["newer"], c["problem"]) == ("ok", True, False, None)
    assert c["schema_version"] == db.schema_version() and c["size"] > 0 and c["at"]


def test_lo_que_hay_ahora_se_cuenta_igual_que_en_las_copias(casa):
    db, copias, _ = casa
    copias.backup_now(AHORA)
    hoy = copias.listar()[0]
    assert copias.ahora() == {"devices": 3, "named": 1, "rules": 1}
    assert copias.ahora() == {k: hoy[k] for k in ("devices", "named", "rules")}
    db.close()
    with sqlite3.connect(db.path) as con:
        con.execute("DROP TABLE rules")
    con.close()
    assert copias.ahora() is None, "sin poder contarlo no se dice cero"


def test_una_copia_danada_no_nombra_el_archivo_pero_el_registro_si(casa, caplog):
    _, copias, carpeta = casa
    mala = "lanmanager-2026-12-20.db"
    (carpeta / mala).write_bytes(b"esto no es una base" * 200)
    with caplog.at_level(logging.WARNING, "lanmanager.backup"):
        c = next(c for c in copias.listar() if c["file"] == mala)
        copias.listar()
    assert (c["state"], c["usable"], c["problem"]) == ("danada", False, "Esta copia está dañada y no se puede usar.")
    assert (c["newer"], c["schema_version"], c["devices"]) == (None, None, None), "lo que no se sabe no es «no» ni cero"
    assert c["size"] > 0 and c["at"], "el tamaño y la fecha sí se saben"
    assert sum(mala in r.getMessage() for r in caplog.records) == 1, "una vez, no en cada visita a la pantalla"
    with pytest.raises(CopiaNoValida) as e:
        copias.preparar_vuelta(mala)
    assert str(e.value) == c["problem"]


def test_una_copia_de_una_version_mas_nueva_lo_dice(casa):
    db, copias, carpeta = casa
    con = sqlite3.connect(str(carpeta / AYER))
    con.execute(f"PRAGMA user_version = {db.schema_version() + 1}")
    con.close()
    c, = copias.listar()
    assert (c["state"], c["newer"], c["usable"]) == ("mas_nueva", True, False)
    assert c["schema_version"] == db.schema_version() + 1
    assert c["problem"] == ("Esta copia es de una versión más nueva de la aplicación. "
                            "Actualízala para poder usarla.")


def test_una_copia_abierta_por_otro_programa_no_se_da_por_danada(casa, monkeypatch):
    _, copias, _ = casa

    def ocupada(*a, **k):
        raise PermissionError(13, "en uso")
    monkeypatch.setattr(bk, "_solo_lectura", ocupada)
    c, = copias.listar()
    assert (c["state"], c["usable"], c["newer"]) == ("ocupada", False, None)
    assert "dañada" not in c["problem"] and AYER not in c["problem"]


# -- la de hoy ---------------------------------------------------------------------------------- #
def test_dice_si_ya_hay_una_de_hoy_que_se_sustituira(casa):
    _, copias, _ = casa
    assert copias.status(AHORA)["today"] is None
    assert copias.status(AHORA)["last"]["file"] == AYER
    copias.backup_now(AHORA)
    hoy = copias.status(AHORA)["today"]
    assert hoy["file"] == "lanmanager-2026-12-22.db" and hoy["at"] and hoy["size"] > 0


# -- cómo va una vuelta --------------------------------------------------------------------------- #
CAMPOS = {"state", "file", "kind", "copy_at", "copy_exists", "devices", "named", "rules", "requested_at",
          "applied_at", "previous", "previous_damaged", "undo_file", "account_lost", "error"}


def _con_fecha(ruta, cuando):
    os.utime(ruta, (cuando.timestamp(), cuando.timestamp()))
    return cuando.isoformat()


def test_una_vuelta_pendiente_dice_a_que_copia_y_que_lleva(casa):
    db, copias, carpeta = casa
    fecha = _con_fecha(carpeta / AYER, AHORA - timedelta(days=1))
    v = copias.preparar_vuelta(AYER)["restore"]
    assert set(v) == CAMPOS
    assert (v["state"], v["file"], v["kind"], v["copy_at"]) == ("pendiente", AYER, "diaria", fecha)
    assert (v["devices"], v["named"], v["rules"], v["copy_exists"]) == (1, 1, 0, True)
    assert v["requested_at"] and v["applied_at"] is None and v["undo_file"] is None and v["error"] is None


def test_una_vuelta_hecha_se_puede_deshacer_mientras_exista_lo_de_antes(casa):
    db, copias, carpeta = casa
    fecha = _con_fecha(carpeta / AYER, AHORA - timedelta(days=1))
    copias.preparar_vuelta(AYER)
    db.close()
    assert aplicar_vuelta(db.path) is True
    v = copias.status()["restore"]
    assert set(v) == CAMPOS and (v["state"], v["copy_at"], v["account_lost"]) == ("hecha", fecha, False)
    assert v["applied_at"] and v["undo_file"] == v["previous"] == next(carpeta.glob("*antes-de-volver*.db")).name
    # Lo que se ofrece para deshacer es de verdad una copia a la que se puede volver.
    assert copias.preparar_vuelta(v["undo_file"])["restore"]["devices"] == 3
    copias.cancelar_vuelta()
    bk._escribir_nota(db.path, {**{k: v[k] for k in ("state", "file", "previous", "applied_at")}})
    (carpeta / v["previous"]).unlink()
    v = copias.status()["restore"]
    assert v["undo_file"] is None and v["previous"], "ya no está: no se ofrece un botón que falla"


def test_una_vuelta_que_fallo_porque_otro_programa_tenia_los_datos(casa):
    db, copias, _ = casa
    copias.preparar_vuelta(AYER)
    db.close()
    otra = sqlite3.connect(db.path)
    otra.execute("SELECT COUNT(*) FROM devices").fetchone()
    try:
        assert aplicar_vuelta(db.path) is False
    finally:
        otra.close()
    v = copias.status()["restore"]
    assert (v["state"], v["copy_exists"], v["applied_at"]) == ("fallo", True, None)
    assert v["error"] == ("Otro programa, quizá el antivirus, tenía abierto el archivo de tus datos. "
                          "Espera un minuto e inténtalo de nuevo.")


def test_si_la_copia_elegida_ya_no_esta_se_dice_y_no_se_ofrece_reintentar(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    (carpeta / AYER).unlink()
    db.close()
    assert aplicar_vuelta(db.path) is False
    v = copias.status()["restore"]
    assert v["copy_exists"] is False and v["copy_at"], "de cuándo era se sigue sabiendo"
    assert v["error"] == "Esa copia ya no está en la carpeta de copias. Elige otra."


def test_una_nota_de_una_version_anterior_no_rompe_la_pantalla(casa):
    """La escribió la 2.1.1: sin fecha de la copia. Se saca del archivo, o no se sabe."""
    db, copias, carpeta = casa
    fecha = _con_fecha(carpeta / AYER, AHORA - timedelta(days=1))
    bk._escribir_nota(db.path, {"state": "hecha", "file": AYER, "devices": 1})
    v = copias.status()["restore"]
    assert set(v) == CAMPOS and v["copy_at"] == fecha and v["named"] is None and v["undo_file"] is None
    (carpeta / AYER).unlink()
    assert copias.status()["restore"]["copy_at"] is None


def test_rehacer_la_copia_elegida_dice_cerrar_y_abrir(casa):
    _, copias, _ = casa
    copias.backup_now(AHORA)
    copias.preparar_vuelta("lanmanager-2026-12-22.db")
    with pytest.raises(bk.VueltaPendiente, match="Cierra y abre la aplicación para volver a ella, o cancela "
                                                 "la vuelta y repite la copia"):
        copias.backup_now(AHORA)


async def test_la_api_da_las_copias_y_lo_que_hay_ahora(client, app):
    app.state.backup.backup_now()
    d = (await client.get("/api/backup/copies")).json()
    assert d["now"] == {"devices": 0, "named": 0, "rules": 0}
    assert d["schema_version"] == app.state.db.schema_version() == d["copies"][0]["schema_version"]
    s = (await client.get("/api/backup")).json()
    assert s["today"]["file"] == s["last"]["file"] == d["copies"][0]["file"] and s["restore"] is None


# -- lo que encontró la revisión en contexto limpio ------------------------------------------------ #
def test_una_copia_bloqueada_por_otro_programa_no_se_da_por_danada(casa):
    """Un antivirus bloquea trozos del archivo: SQLite da «disk I/O error», no «no se puede abrir»."""
    msvcrt = pytest.importorskip("msvcrt")
    _, copias, carpeta = casa
    with open(carpeta / AYER, "r+b") as otro:
        msvcrt.locking(otro.fileno(), msvcrt.LK_NBLCK, 1024)
        try:
            c, = copias.listar()
        finally:
            otro.seek(0)
            msvcrt.locking(otro.fileno(), msvcrt.LK_UNLCK, 1024)
    assert (c["state"], c["usable"]) == ("ocupada", False) and "Espera un minuto" in c["problem"]
    assert copias.listar()[0]["state"] == "ok", "al soltarla vuelve a servir"


@pytest.mark.parametrize("codigo", [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT])
def test_una_copia_en_uso_por_otra_conexion_es_ocupada(casa, monkeypatch, codigo):
    _, copias, _ = casa

    def en_uso(*a, **k):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = codigo
        raise exc
    monkeypatch.setattr(bk, "_solo_lectura", en_uso)
    assert copias.listar()[0]["state"] == "ocupada"


def test_un_disco_que_no_devuelve_la_copia_no_es_otro_programa(casa, monkeypatch):
    _, copias, _ = casa

    def no_lee(*a, **k):
        exc = sqlite3.OperationalError("disk I/O error")
        exc.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise exc
    monkeypatch.setattr(bk, "_solo_lectura", no_lee)
    monkeypatch.setattr(bk, "_no_se_puede_leer", lambda ruta: True)
    assert copias.listar()[0]["state"] == "danada"


def _estropear_tabla(ruta, tabla):
    """Daña solo esa tabla: las que se cuentan se siguen leyendo."""
    with sqlite3.connect(ruta) as con:
        pagina, tamano = con.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (tabla,)).fetchone()[0], \
            con.execute("PRAGMA page_size").fetchone()[0]
    con.close()
    with open(ruta, "r+b") as f:
        f.seek((pagina - 1) * tamano)
        f.write(b"\xa5" * tamano)


def test_una_copia_danada_donde_no_se_cuenta_tampoco_sale_como_buena(casa):
    _, copias, carpeta = casa
    _estropear_tabla(carpeta / AYER, "alerts")
    c, = copias.listar()
    assert (c["state"], c["usable"]) == ("danada", False)


def test_cada_copia_se_revisa_entera_una_sola_vez(casa, monkeypatch):
    _, copias, carpeta = casa
    revisadas, de_verdad = [], bk._revisar_copia
    monkeypatch.setattr(bk, "_revisar_copia", lambda ruta, **k: revisadas.append(ruta.name) or de_verdad(ruta, **k))
    assert copias.listar() == copias.listar() and revisadas == [AYER]
    _con_fecha(carpeta / AYER, AHORA)
    copias.listar()
    assert revisadas == [AYER, AYER], "si el archivo cambia, se mira otra vez"


def test_lo_danado_que_se_aparto_no_se_ofrece_para_deshacer(casa):
    db, copias, carpeta = casa
    db.close()
    for cola in ("-wal", "-shm"):
        Path(db.path + cola).unlink(missing_ok=True)
    Path(db.path).write_bytes(b"esto no es una base" * 400)
    assert bk.recuperar_base(db.path, AYER) is None
    nueva = Database(db.path)
    nueva.init()
    v = BackupService(nueva, keep=7).status()["restore"]
    assert (v["state"], v["undo_file"], v["previous_damaged"]) == ("hecha", None, True)
    assert (carpeta / v["previous"]).is_file(), "lo dañado sigue apartado"
    assert (v["devices"], v["named"], v["rules"]) == (1, 1, 0), "también al recuperar se dice qué trae la copia"


def test_una_vuelta_que_fallo_no_ofrece_deshacer_nada(casa):
    db, copias, carpeta = casa
    copias.preparar_vuelta(AYER)
    nota = bk._leer_nota(db.path)
    (carpeta / "lanmanager-antes-de-volver-20261222-120000.db").write_bytes((carpeta / AYER).read_bytes())
    bk._escribir_nota(db.path, {**nota, "state": "fallo", "error": "x",
                                "previous": "lanmanager-antes-de-volver-20261222-120000.db"})
    v = copias.status()["restore"]
    assert (v["state"], v["undo_file"], v["previous_damaged"]) == ("fallo", None, False)


def test_lo_que_se_aparto_danado_sigue_siendolo_aunque_ahora_no_se_pueda_abrir(casa, monkeypatch):
    """Una base rota con su diario al lado ni se abre en solo lectura: parecería «ocupada», que puede estar bien."""
    db, copias, carpeta = casa
    db.close()
    Path(db.path).write_bytes(b"esto no es una base" * 400)
    assert bk.recuperar_base(db.path, AYER) is None
    monkeypatch.setattr(BackupService, "_mirar", lambda *a: {"state": "ocupada"})
    v = copias.status()["restore"]
    assert (v["undo_file"], v["previous_damaged"]) == (None, True)
