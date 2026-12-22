"""Migracion v7: tipo/dueno/confianza del usuario y anclas por MAC.

Aditiva e idempotente, con copia previa automatica. No toca ningun dato.
"""
from __future__ import annotations

from db.database import BASE_SCHEMA_VERSION, Database
from db.repositories import DeviceRepository


def _cols(db, tabla):
    with db.connect() as c:
        return {row[1] for row in c.execute(f"PRAGMA table_info({tabla})")}


def test_una_base_v6_gana_las_columnas_v7_sin_perder_nada(tmp_path):
    ruta = str(tmp_path / "v6.db")
    vieja = Database(ruta)
    vieja.init()
    dev = DeviceRepository(vieja).upsert_seen("AA:00:00:00:00:77", "10.0.0.77", "pc-ana",
                                              None, None, False).device_id
    # Simula una instalacion v6: sin las columnas nuevas ni la tabla de anclas.
    with vieja.connect() as c:
        for col in ("custom_type", "owner", "trust"):
            c.execute(f"ALTER TABLE devices DROP COLUMN {col}")
        c.execute("DROP TABLE device_anchors")
        c.execute("PRAGMA user_version = 6")

    nueva = Database(ruta)
    nueva.init()
    nueva.init()   # idempotente

    assert BASE_SCHEMA_VERSION == 9 and nueva.schema_version() == 9
    cols = _cols(nueva, "devices")
    assert {"custom_type", "owner", "trust"} <= cols
    fila = DeviceRepository(nueva).get(dev)
    assert fila["hostname"] == "pc-ana" and fila["custom_type"] is None
    assert fila["owner"] is None and fila["trust"] is None
    assert "device_anchors" in _cols_tables(nueva)


def _cols_tables(db):
    with db.connect() as c:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_borrar_un_equipo_borra_sus_anclas(tmp_path):
    db = Database(str(tmp_path / "anchors.db"))
    db.init()
    dev = DeviceRepository(db).upsert_seen("AA:00:00:00:00:88", "10.0.0.88", None,
                                           None, None, False).device_id
    with db.connect() as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("INSERT INTO device_anchors(device_id, kind, value, source, first_seen, "
                  "last_seen, count) VALUES (?,?,?,?,?,?,1)",
                  (dev, "dhcp_hostname", "pc-ana", "DHCP", "2026-10-20", "2026-10-20"))
        assert c.execute("SELECT COUNT(*) FROM device_anchors").fetchone()[0] == 1
        c.execute("DELETE FROM devices WHERE id = ?", (dev,))
        assert c.execute("SELECT COUNT(*) FROM device_anchors").fetchone()[0] == 0


def test_base_nueva_nace_en_v7_con_las_columnas(tmp_path):
    db = Database(str(tmp_path / "nueva.db"))
    db.init()
    assert db.schema_version() == 9
    assert {"custom_type", "owner", "trust"} <= _cols(db, "devices")
    assert "device_anchors" in _cols_tables(db)
