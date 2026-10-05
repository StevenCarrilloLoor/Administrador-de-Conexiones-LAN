"""Pool de conexiones SQLite: reutilizar sin cambiar la semantica de cada bloque.

Abrir, configurar y cerrar una conexion por bloque costaba ~2,1 ms en Windows;
reutilizarla, ~0,006 ms. La garantia que NO puede cambiar: cada `with
db.connect()` es su propia transaccion, en exclusiva, con commit al salir y
rollback si falla.
"""
import sqlite3
import threading

import pytest

from db.database import Database


def _contar(db) -> int:
    with db.connect() as c:
        return int(c.execute("SELECT COUNT(*) FROM settings").fetchone()[0])


def test_bloques_consecutivos_reutilizan_la_misma_conexion(db):
    with db.connect() as c1:
        primera = id(c1)
    with db.connect() as c2:
        segunda = id(c2)
    assert primera == segunda
    assert db.idle_connections == 1


def test_bloque_anidado_recibe_otra_conexion_y_otra_transaccion(db):
    """Como antes: un `with` dentro de otro no comparte transaccion."""
    with db.connect() as externa:
        with db.connect() as interna:
            assert interna is not externa
            interna.execute("INSERT INTO settings (key, value) VALUES ('interna', '1')")
        # El interno ya hizo commit al salir: la externa (WAL) lo ve en su
        # siguiente lectura porque no tiene una transaccion de lectura abierta.
        assert externa.execute(
            "SELECT value FROM settings WHERE key = 'interna'").fetchone()[0] == "1"


def test_un_error_hace_rollback_y_la_conexion_sigue_sirviendo(db):
    with pytest.raises(RuntimeError):
        with db.connect() as c:
            c.execute("INSERT INTO settings (key, value) VALUES ('fallida', 'x')")
            raise RuntimeError("fallo a mitad del bloque")
    assert _contar(db) == 0, "lo escrito antes del fallo no puede quedar"
    assert db.idle_connections == 1, "una conexion sana vuelve al pool tras el rollback"
    with db.connect() as c:
        c.execute("INSERT INTO settings (key, value) VALUES ('despues', 'ok')")
    assert _contar(db) == 1


def test_una_conexion_rota_no_vuelve_al_pool(db):
    with pytest.raises(sqlite3.ProgrammingError):
        with db.connect() as c:
            c.close()
            c.execute("SELECT 1")
    assert db.idle_connections == 0
    assert _contar(db) == 0, "la siguiente operacion abre una conexion nueva"


def test_el_pool_esta_acotado_aunque_haya_rafagas(tmp_path):
    db = Database(str(tmp_path / "rafaga.db"), pool_size=2)
    db.init()

    def anidar(nivel):
        if nivel == 0:
            return
        with db.connect() as c:
            c.execute("SELECT 1").fetchone()
            anidar(nivel - 1)

    anidar(6)          # seis conexiones abiertas a la vez
    assert db.idle_connections == 2, "las que sobran se cierran al devolverse"


def test_pool_de_tamano_cero_no_retiene_nada(tmp_path):
    db = Database(str(tmp_path / "sin_pool.db"), pool_size=0)
    db.init()
    assert _contar(db) == 0
    assert db.idle_connections == 0


def test_close_cierra_las_ociosas_y_se_puede_seguir_usando(db):
    _contar(db)
    assert db.idle_connections == 1
    db.close()
    assert db.idle_connections == 0
    assert _contar(db) == 0


def test_varios_hilos_escriben_y_leen_sin_mezclar_transacciones(db):
    """Una conexion del pool sirve a hilos distintos, pero nunca a dos a la vez."""
    errores = []

    def trabajo(indice):
        try:
            for vuelta in range(25):
                with db.connect() as c:
                    c.execute("INSERT INTO settings (key, value) VALUES (?, ?)",
                              (f"h{indice}-{vuelta}", "x"))
                with db.connect() as c:
                    c.execute("SELECT COUNT(*) FROM settings").fetchone()
        except Exception as exc:   # pragma: no cover - solo si falla
            errores.append(exc)

    hilos = [threading.Thread(target=trabajo, args=(i,)) for i in range(8)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()
    assert errores == []
    assert _contar(db) == 8 * 25
    assert db.idle_connections <= Database.DEFAULT_POOL_SIZE


def test_los_pragmas_se_aplican_a_las_conexiones_del_pool(db):
    with db.connect() as c:
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert c.row_factory is sqlite3.Row
