"""Modelos de Apple por su identificador, NAS frente a PC y fabricantes recientes."""
from __future__ import annotations

import pytest

from agent import apple_models
from agent.device_events import cambios_de_perfil
from agent.identity_explain import categoria
from agent.identity_service import type_from_model
from agent.oui import OUILookup, is_locally_administered
from test_revision_panel import con_node, js  # noqa: F401


@pytest.mark.parametrize("modelo,tipo,cat", [
    ("iPhone15,2", "Apple (iPhone)", "Teléfono"),
    ("iPad13,4", "Apple (iPad)", "Teléfono"), ("AppleTV14,1", "TV / Streaming (Apple TV)", "TV"),
    ("AudioAccessory5,1", "Altavoz / Audio (HomePod)", "Altavoz"), ("Watch6,2", "Reloj (Apple Watch)", "Teléfono"),
    ("Mac14,2", "Apple (Mac)", "Computadora"), ("MacBookPro18,3", "Apple (Mac)", "Computadora"),
    ("iMac21,1", "Apple (Mac)", "Computadora")])
def test_el_identificador_dice_que_aparato_es(modelo, tipo, cat):
    assert type_from_model(modelo)[0] == tipo and categoria(tipo) == cat


@pytest.mark.parametrize("modelo", ["OLED55C9PUA", "iPhone", "MacroTech 5,1", "Mac14", "", None, "XiPhone15,2"])
def test_lo_que_no_es_un_identificador_de_apple_no_se_toca(modelo):
    assert apple_models.familia(modelo) is None and apple_models.nombrar(modelo) == modelo


def test_un_modelo_sin_tabla_conserva_su_identificador():
    assert apple_models.nombrar("iPhone15,2") == "iPhone 14 Pro (iPhone15,2)"
    assert apple_models.nombrar("iPhone99,9") == "iPhone99,9" and apple_models.familia("iPhone99,9")


def test_el_titulo_usa_el_nombre_comercial_y_la_base_guarda_lo_que_dijo():
    from api.routers.devices import to_device_out
    fila = {"id": 1, "mac": "A4:00:00:00:00:01", "ip": "192.168.1.9", "vendor": "Apple, Inc.", "last_seen": None}
    d = to_device_out(fila, 90, {"model": "AudioAccessory5,1", "manufacturer": "Apple"})
    assert "HomePod mini" in d["display_name"] and "AudioAccessory" not in d["display_name"]
    assert d["detected_model"] == "HomePod mini (AudioAccessory5,1)"


def test_describir_mejor_no_es_un_cambio():
    antes = {"model": "AudioAccessory5,1", "detected_type": "Camara IP", "manufacturer": "Dahua"}
    assert cambios_de_perfil(antes, {"model": "AudioAccessory5,1", "detected_type": "Camara IP PTZ",
                                     "manufacturer": "Dahua Technology"}) == []
    assert cambios_de_perfil(antes, {**antes, "manufacturer": "Hikvision"}) == [("manufacturer", "Dahua", "Hikvision")]


def test_un_nas_es_un_nas_y_un_pc_con_carpetas_sigue_siendo_pc():
    assert categoria("NAS / Servidor") == "NAS"
    assert categoria("PC / Servidor Windows") == categoria("Computadora / Servidor") == "Computadora"


@con_node
@pytest.mark.parametrize("equipo,kind", [
    ({"detected_type": "Apple (Mac)", "services": [{"name": "_airplay._tcp"}]}, "computer"),
    ({"detected_type": "Altavoz / Audio (HomePod)", "services": [{"name": "_airplay._tcp"}]}, "speaker"),
    ({"detected_type": "Apple / AirPlay", "detected_model": "OLED55", "services": [{"name": "_airplay._tcp"}]}, "tv"),
    ({"detected_type": "NAS / Servidor", "services": [{"name": "SMB"}]}, "storage"),
    ({"detected_type": "PC / Servidor Windows", "services": [{"name": "SMB"}]}, "computer"),
    ({"detected_type": "Computadora / Servidor", "detected_name": "DiskStation Synology"}, "storage"),
    ({"device_type": "Red (Dahua)", "vendor": "Dahua", "services": [{"name": "ONVIF"}]}, "camera"),
    ({"services": [{"name": "SMB"}]}, "storage")])
def test_icono_del_panel(js, equipo, kind):  # noqa: F811
    import json
    assert js(f"return classify({json.dumps(equipo)});") == kind


def test_fabricantes_de_24_bits_que_el_csv_no_trae():
    o = OUILookup().load()
    o._table.pop("0441A5", None)          # como si la lista se hubiera quedado vieja
    assert o.lookup("04:41:A5:11:22:33") == "Apple, Inc."
    assert len(o._mal) > 34000 and not any(is_locally_administered(k) for k in o._mal)
    # Una MAC aleatoria no gana fabricante por parecerse a un registro antiguo.
    assert "aleatoria" in o.lookup("0A:2A:33:11:22:33")
