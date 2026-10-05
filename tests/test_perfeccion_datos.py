"""Inventario: la propia PC.

Caso REAL: la PC del usuario aparecia como dos equipos ajenos (cable
18:3D:2D:D0:4B:BC y Wi-Fi B8:F7:75:D0:6C:DB).
"""
import csv
import io

import pytest

import api.routers.devices as devices_mod
from api.routers.devices import normalize_mac


# --------------------------------------------------------------------------- #
# La propia PC
# --------------------------------------------------------------------------- #
@pytest.fixture
def macs_locales(monkeypatch):
    """Simula los adaptadores de la PC real: cable y Wi-Fi."""
    macs = frozenset({"18:3D:2D:D0:4B:BC", "B8:F7:75:D0:6C:DB"})
    monkeypatch.setattr(devices_mod, "_read_local_macs", lambda: macs)
    return macs


async def test_la_pc_se_reconoce_por_cualquiera_de_sus_adaptadores(client, app, seed,
                                                                    macs_locales):
    cable = seed(app, mac="18:3D:2D:D0:4B:BC", ip="192.168.0.144",
                 hostname="MARINA_LEGION.lan").device_id
    wifi = seed(app, mac="B8:F7:75:D0:6C:DB", ip="10.1.1.114",
                hostname="MARINA_LEGION").device_id
    ajeno = seed(app, mac="AA:BB:CC:00:00:99", ip="10.1.1.50").device_id

    por_id = {d["id"]: d for d in (await client.get("/api/devices")).json()}
    assert por_id[cable]["is_self"] is True
    assert por_id[wifi]["is_self"] is True
    assert por_id[ajeno]["is_self"] is False
    assert (await client.get(f"/api/devices/{wifi}")).json()["is_self"] is True


async def test_sin_adaptadores_conocidos_nadie_es_la_pc(client, app, seed, monkeypatch):
    monkeypatch.setattr(devices_mod, "_read_local_macs", lambda: frozenset())
    seed(app, mac="18:3D:2D:D0:4B:BC", ip="192.168.0.144")
    assert (await client.get("/api/devices")).json()[0]["is_self"] is False


def test_si_leer_los_adaptadores_falla_no_rompe_el_inventario(monkeypatch):
    def rota():
        raise OSError("sin acceso")
    monkeypatch.setattr(devices_mod, "_read_local_macs", rota)
    assert devices_mod.local_mac_addresses() == frozenset()


def test_las_mac_locales_se_leen_una_vez_por_ttl(monkeypatch):
    llamadas = []

    def lectura():
        llamadas.append(1)
        return frozenset({"18:3D:2D:D0:4B:BC"})

    monkeypatch.setattr(devices_mod, "_read_local_macs", lectura)
    for _ in range(5):
        assert "18:3D:2D:D0:4B:BC" in devices_mod.local_mac_addresses()
    assert len(llamadas) == 1


@pytest.mark.parametrize("entrada,salida", [
    ("b8-f7-75-d0-6c-db", "B8:F7:75:D0:6C:DB"),
    (" 18:3d:2d:d0:4b:bc ", "18:3D:2D:D0:4B:BC"),
    ("00:00:00:00:00:00", None),
    ("", None),
    (None, None),
    ("no-es-una-mac", None),
])
def test_normalizacion_de_mac(entrada, salida):
    assert normalize_mac(entrada) == salida


async def test_la_exportacion_marca_la_pc(client, app, seed, macs_locales):
    seed(app, mac="18:3D:2D:D0:4B:BC", ip="192.168.0.144", hostname="pc")
    assert (await client.get("/api/export/devices.json")).json()[0]["is_self"] is True
    texto = (await client.get("/api/export/devices.csv")).text
    cabecera, fila = list(csv.reader(io.StringIO(texto)))[:2]
    assert cabecera[-2:] == ["display_name", "is_self"], "columnas nuevas AL FINAL"
    assert fila[-2:] == ["pc", "True"]
