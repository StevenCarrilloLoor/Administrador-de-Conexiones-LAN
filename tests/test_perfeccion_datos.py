"""Inventario: la propia PC, nombres con modelo y equipos relacionados.

Los casos son REALES. La PC del usuario aparecia como dos equipos ajenos (cable
18:3D:2D:D0:4B:BC y Wi-Fi B8:F7:75:D0:6C:DB). Las camaras Dahua anuncian por
ONVIF como nombre "Dahua" a secas, o el modelo con el numero de serie pegado,
mientras publican el modelo exacto en otro campo.
"""
import csv
import io
import sys
import types

import pytest

import api.routers.devices as devices_mod
from api.routers.devices import display_name, model_name, normalize_mac, visible_name

DAHUA = "Zhejiang Dahua Technology Co., Ltd."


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
    # Las columnas nuevas van AL FINAL: primero las de la sexta entrega y detras
    # las de la identidad (v7), sin mover ninguna anterior.
    v7 = ["custom_type", "owner", "trust", "effective_type", "name_source",
          "identity_summary", "unknown_reason"]
    assert cabecera[-len(v7):] == v7, "columnas v7 AL FINAL"
    assert cabecera[-len(v7) - 3:-len(v7)] == ["display_name", "is_self", "notes"]
    assert fila[-len(v7) - 3:-len(v7)] == ["pc", "True", ""]


# --------------------------------------------------------------------------- #
# Nombre visible con modelo
# --------------------------------------------------------------------------- #
def _fila(**extra):
    base = {"id": 50, "mac": "E4:24:6C:D0:31:08", "ip": "10.1.1.172", "hostname": None,
            "vendor": DAHUA, "device_type": "Camara IP", "custom_name": None}
    base.update(extra)
    return base


def _perfil(nombre, modelo, confianza=96, fabricante="Zhejiang Dahua Technology Co., Ltd"):
    return {"detected_name": nombre, "manufacturer": fabricante, "model": modelo,
            "detected_type": "Camara IP / ONVIF",
            "evidence": [{"kind": "name", "confidence": confianza, "value": nombre}]}


def test_nombre_que_es_solo_la_marca_usa_el_modelo():
    """Dispositivo 50 de la red real: 'Dahua' + DHI-NVR2108HS-I2."""
    assert visible_name(_fila(hostname="NVR.lan"), _perfil("Dahua", "DHI-NVR2108HS-I2")) == \
        "Dahua NVR2108HS-I2"


@pytest.mark.parametrize("nombre,modelo,esperado", [
    # Modelo con numero de serie pegado (camaras 49 y 54).
    ("DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J", "DH-SD22A204TN-GNI-W", "Dahua SD22A204TN-GNI-W"),
    # Marca en mayusculas.
    ("DAHUA", "DH-IPC-HDW1239T1-LED-S5", "Dahua IPC-HDW1239T1-LED-S5"),
    # El nombre es el propio modelo (nodo mesh Cudy 74).
    ("M1300", "M1300", "Cudy M1300"),
    # MAC en hexadecimal + modelo (nodo mesh Cudy 48).
    ("80afcad00384@m1300", "M1300", "Cudy M1300"),
])
def test_nombres_poco_informativos_se_sustituyen(nombre, modelo, esperado):
    fabricante = "Shenzhen Cudy Technology Co., Ltd" if "1300" in modelo else DAHUA
    fila = _fila(vendor=fabricante)
    assert visible_name(fila, _perfil(nombre, modelo, fabricante=fabricante)) == esperado


@pytest.mark.parametrize("nombre", [
    "Sala de estar",                    # nombre puesto por el usuario en el equipo
    "EC220-G5 AC1300 MU-MIMO Wi-Fi Router",
    "M1300 Salon",                      # modelo + palabra: no es un numero de serie
    "Camara Patio",
])
def test_nombres_informativos_se_respetan(nombre):
    assert visible_name(_fila(), _perfil(nombre, "M1300")) == nombre


def test_sin_modelo_el_nombre_de_marca_se_queda_como_estaba():
    assert visible_name(_fila(), _perfil("Dahua", None)) == "Dahua"


def test_el_nombre_manual_manda_siempre():
    fila = _fila(custom_name="NVR del garaje", hostname="NVR.lan")
    assert visible_name(fila, _perfil("Dahua", "DHI-NVR2108HS-I2")) == "NVR del garaje"


def test_con_evidencia_debil_gana_el_dns_como_antes():
    fila = _fila(hostname="NVR.lan")
    assert visible_name(fila, _perfil("Dahua", "DHI-NVR2108HS-I2", confianza=40)) == "NVR.lan"


def test_marca_ya_incluida_en_el_modelo_no_se_repite():
    assert model_name({"vendor": "TP-LINK TECHNOLOGIES CO.,LTD"},
                      {"model": "TP-Link EC220-G5"}) == "TP-Link EC220-G5"
    assert model_name({"vendor": None}, {"model": "X100"}) == "X100"
    assert model_name({"vendor": DAHUA}, {"model": None}) is None


def test_mac_aleatoria_no_se_trata_como_marca():
    fila = {"vendor": "MAC aleatoria / localmente administrada"}
    assert model_name(fila, {"model": "Pixel 8"}) == "Pixel 8"


def test_titulo_deducido_con_modelo_conserva_el_octeto():
    """Sin nombre detectado ni DNS: el modelo sustituye a 'marca · tipo' pero el
    octeto sigue distinguiendo varias camaras iguales."""
    perfil = {"model": "DH-IPC-HFW1239S1-LED-S5", "manufacturer": DAHUA}
    assert display_name(_fila(ip="10.1.1.57"), perfil) == "Dahua IPC-HFW1239S1-LED-S5 · .57"
    # Y sin perfil, marca y tipo, con su tilde (el tipo se guarda sin ella).
    assert display_name(_fila(ip="10.1.1.57")) == "Dahua · Cámara IP · .57"


async def test_la_api_publica_el_nombre_con_modelo(client, app, seed):
    res = seed(app, mac="E4:24:6C:D0:31:08", ip="10.1.1.172", hostname="NVR.lan",
               vendor=DAHUA, dtype="Camara IP")
    app.state.profile_repo.upsert(
        res.device_id, detected_name="Dahua", manufacturer="Zhejiang Dahua Technology Co., Ltd",
        model="DHI-NVR2108HS-I2", detected_type="Camara IP / ONVIF", confidence=96,
        evidence=[{"kind": "name", "confidence": 96, "value": "Dahua"}],
    )
    equipo = (await client.get("/api/devices")).json()[0]
    assert equipo["display_name"] == "Dahua NVR2108HS-I2"
    assert equipo["detected_name"] == "Dahua", "el dato detectado original no se toca"
    assert equipo["detected_model"] == "DHI-NVR2108HS-I2"
    detalle = (await client.get(f"/api/devices/{res.device_id}")).json()
    assert detalle["display_name"] == "Dahua NVR2108HS-I2"


# --------------------------------------------------------------------------- #
# Equipos relacionados
# --------------------------------------------------------------------------- #
async def test_relacionados_sin_el_modulo_de_deteccion(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "agent.identity_links", None)   # import -> ImportError
    r = await client.get("/api/devices/related")
    assert r.status_code == 200
    assert r.json()["available"] is False
    assert r.json()["groups"] == [] and r.json()["clusters"] == []


async def test_relacionados_con_el_modulo_de_deteccion(client, app, seed, monkeypatch):
    a = seed(app, mac="F2:1B:9C:AA:BB:01", ip="10.1.1.20", random_mac=True).device_id
    b = seed(app, mac="F2:1B:9C:AA:BB:02", ip="10.1.1.21", random_mac=True).device_id
    c = seed(app, mac="AC:84:C6:11:22:33", ip="10.1.1.30", hostname="tv").device_id
    recibido = {}

    def find_related(devices, profiles):
        recibido["devices"] = devices
        recibido["profiles"] = profiles
        return [
            {"key": "baja", "reason": "mismo fabricante", "confidence": 40,
             "device_ids": [a, c]},
            {"key": "alta", "reason": "mismo nombre DHCP", "confidence": 90,
             "device_ids": [a, b, 99999]},            # 99999 no existe: se descarta
            {"key": "solo", "reason": "x", "confidence": 99, "device_ids": [c]},
            {"key": "rota", "reason": "x", "confidence": 99, "device_ids": "no-es-lista"},
        ]

    falso = types.ModuleType("agent.identity_links")
    falso.find_related = find_related
    monkeypatch.setitem(sys.modules, "agent.identity_links", falso)

    cuerpo = (await client.get("/api/devices/related")).json()

    assert cuerpo["available"] is True
    assert [g["key"] for g in cuerpo["groups"]] == ["alta", "baja"], \
        "de mayor a menor confianza; grupos de un equipo o mal formados fuera"
    assert cuerpo["clusters"] == cuerpo["groups"], "alias para el panel nuevo"
    assert cuerpo["groups"][0]["device_ids"] == [a, b]
    assert {d["id"] for d in cuerpo["groups"][0]["devices"]} == {a, b}
    assert all(d["is_random_mac"] for d in cuerpo["groups"][0]["devices"])
    assert {int(d["id"]) for d in recibido["devices"]} == {a, b, c}
    assert isinstance(recibido["profiles"], dict)


async def test_relacionados_si_la_deteccion_falla(client, monkeypatch):
    falso = types.ModuleType("agent.identity_links")

    def find_related(devices, profiles):
        raise ValueError("dato inesperado")

    falso.find_related = find_related
    monkeypatch.setitem(sys.modules, "agent.identity_links", falso)
    cuerpo = (await client.get("/api/devices/related")).json()
    assert cuerpo["available"] is True and cuerpo["groups"] == []
    assert cuerpo["detail"]


async def test_relacionados_sin_la_funcion_esperada(client, monkeypatch):
    """Si el modulo existe pero aun no expone find_related, no se rompe."""
    monkeypatch.setitem(sys.modules, "agent.identity_links",
                        types.ModuleType("agent.identity_links"))
    assert (await client.get("/api/devices/related")).json()["available"] is False


async def test_la_ruta_related_no_choca_con_el_detalle(client):
    """/related se declara antes que /{device_id}: no puede dar 422 ni 404."""
    assert (await client.get("/api/devices/related")).status_code == 200
    assert (await client.get("/api/devices/999999")).status_code == 404
