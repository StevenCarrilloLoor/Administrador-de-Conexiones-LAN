"""Regresiones detectadas al unir los cuatro frentes de la revision integral."""
from __future__ import annotations

import pytest

from db.database import Database
from db.repositories import DeviceMetricRepository, storable_id

ID_ENORME = 99999999999999999999  # no cabe en un INTEGER de SQLite (> 2**63-1)


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "u.db"))
    d.init()
    return d


def test_recent_con_un_id_enorme_devuelve_vacio_sin_consultar(db):
    """Residuo de control-CO5: GET /api/network/health?device_id=<enorme> daba 500."""
    assert not storable_id(ID_ENORME)
    repo = DeviceMetricRepository(db)
    assert repo.recent(hours=24, device_id=ID_ENORME) == []
    # El mayor id valido sigue consultando con normalidad (sin filas, sin error).
    assert repo.recent(hours=24, device_id=2**63 - 1) == []


async def test_health_endpoint_no_revienta_con_un_id_enorme(client):
    r = await client.get(f"/api/network/health?device_id={ID_ENORME}")
    assert r.status_code != 500


def test_guardar_la_interfaz_con_seccion_scan_con_espacios_no_la_duplica(tmp_path, monkeypatch):
    """Una cabecera '[ scan ]' como ultima seccion hacia que save_routed_interface
    añadiera un segundo [scan] y el siguiente arranque abortara por seccion repetida."""
    import api.config as config

    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nport = 9000\n\n[ scan ]\ninterval = 120\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)

    config.Config.save_routed_interface("29")

    texto = ruta.read_text(encoding="utf-8")
    assert texto.lower().count("[scan]") + texto.lower().count("[ scan ]") == 1
    assert "routed_interface = 29" in texto
    # Y el archivo resultante se vuelve a cargar sin error (no hay seccion repetida).
    cfg = config.Config.load()
    assert cfg.port == 9000 and cfg.scan_interval == 120
    assert cfg.routed_interface == "29"
