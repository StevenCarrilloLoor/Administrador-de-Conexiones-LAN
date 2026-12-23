"""«Por qué lo creemos», dicho como lo diría una persona (agent/identity_explain.py)."""
from __future__ import annotations

import re

import pytest

from agent.identity_explain import fuente_llana, next_step, summary, tipo_llano
from tests.test_identidad_explicacion import _ev, _perfil
from tests.test_panel_identidad import _etiquetas_de_tipo

ANDROID = "Movil (Android)"


def test_la_frase_del_lienzo():
    perfil = _perfil(detected_type=ANDROID, manufacturer="Samsung Electronics Co.,Ltd",
                     evidence=[_ev("type", "DHCP (sistema del equipo)", ANDROID, 88),
                               _ev("manufacturer", "OUI MAC", "Samsung Electronics Co.,Ltd", 52)])
    assert summary({}, perfil) == ("Creemos que es un móvil Android: lo dice al conectarse, "
                                   "y su fabricante es Samsung.")


def test_con_direccion_cambiante_no_se_dice_un_fabricante():
    perfil = _perfil(detected_type=ANDROID, evidence=[_ev("type", "DHCP (sistema del equipo)", ANDROID, 88)])
    fila = {"vendor": "MAC aleatoria / localmente administrada"}
    assert summary(fila, perfil) == "Creemos que es un móvil Android: lo dice al conectarse."


def test_solo_cuenta_como_prueba_lo_que_dice_el_tipo():
    """El nombre que da el equipo no prueba que sea una cámara: no se pone de razón."""
    perfil = _perfil(detected_type="Camara IP", evidence=[
        _ev("name", "DNS inverso", "patio", 95), _ev("type", "Servicios de red", "Camara IP", 86),
        _ev("type", "WS-Discovery/ONVIF", "Camara IP", 90), _ev("model", "SSDP/UPnP", "C200", 80)])
    assert summary({}, perfil) == ("Creemos que es una cámara: se anuncia como cámara, lo indican los "
                                   "servicios que ofrece, y su modelo es C200.")


def test_la_misma_razon_no_se_repite():
    perfil = _perfil(detected_type="TV", evidence=[_ev("type", "mDNS/Bonjour", "TV", 90),
                                                   _ev("type", "SSDP/UPnP", "TV", 88)])
    assert summary({}, perfil) == "Creemos que es una tele: lo anuncia en la red."


@pytest.mark.parametrize("evidencia, frase", [
    ([_ev("manufacturer", "OUI MAC", "Samsung Electronics Co.,Ltd", 52)],
     "Solo se sabe que su fabricante es Samsung."),
    ([_ev("manufacturer", "OUI MAC", "Apple, Inc.", 52), _ev("model", "mDNS/Bonjour", "iPhone15,2", 80)],
     "Solo se sabe que su fabricante es Apple y su modelo, iPhone 14 Pro."),
    ([_ev("model", "SSDP/UPnP", "C200", 80)], "Solo se sabe que su modelo es C200."),
    ([_ev("name", "DNS inverso", "patio", 60)], "No se sabe qué es: solo que se llama «patio».")])
def test_sin_tipo_se_dice_solo_lo_que_se_sabe(evidencia, frase):
    assert summary({}, _perfil(evidence=evidencia)) == frase


def test_un_tipo_flojo_sin_marca_no_inventa_de_donde_sale():
    perfil = _perfil(detected_type="TV", evidence=[_ev("type", "Heuristica OUI", "TV", 50)])
    assert summary({}, perfil) == "Podría ser una tele: no hay nada que lo confirme."


@pytest.mark.parametrize("fila, evidencia, porque", [
    # El tipo sale del nombre con el que se presenta: es una pista floja, pero no es «nada».
    ({"hostname": "android-abc123"}, [], "solo lo dice el nombre que tiene en la red."),
    ({"hostname": "Pixel-7"}, [_ev("manufacturer", "OUI MAC", "Google, Inc.", 52)],
     "lo dice el nombre que tiene en la red, y su fabricante es Google."),
    # El nombre no dice qué es: no se pone de razón.
    ({"hostname": "patio"}, [_ev("manufacturer", "OUI MAC", "Google, Inc.", 52)],
     "solo se sabe que su fabricante es Google."),
    ({}, [_ev("manufacturer", "OUI MAC", "HP Inc.", 52), _ev("model", "SNMP sysDescr", "M404dn", 80)],
     "solo se sabe que su fabricante es HP y su modelo, M404dn."),
    ({}, [_ev("model", "SNMP sysDescr", "M404dn", 80)], "solo se sabe que su modelo es M404dn.")])
def test_una_conjetura_dice_en_que_se_apoya(fila, evidencia, porque):
    perfil = _perfil(detected_type=ANDROID, evidence=[_ev("type", "Heuristica OUI", ANDROID, 50), *evidencia])
    assert summary(fila, perfil) == f"Podría ser un móvil Android: {porque}"


def test_una_conjetura_por_el_nombre_con_el_motor_de_verdad():
    from agent.identity_service import reclassify_profile
    fila = {"mac": "7A:00:00:00:00:01", "hostname": "android-abc123", "vendor": "MAC aleatoria / localmente administrada"}
    perfil = reclassify_profile(fila, {"evidence": []})
    assert summary(fila, perfil) == "Podría ser un móvil Android: solo lo dice el nombre que tiene en la red."


@pytest.mark.parametrize("fila, evidencia, razon", [
    ({"hostname": "DESKTOP-AB12CD"}, [], "lo dice su nombre"),
    ({}, [_ev("model", "SSDP/UPnP", "NVR-104", 80)], "lo dice su modelo"),
    ({}, [_ev("name", "mDNS/Bonjour", "Grabador", 80), _ev("model", "SSDP/UPnP", "NVR-104", 80)],
     "lo dicen su nombre y su modelo, y su modelo es NVR-104")])
def test_no_se_cita_un_modelo_que_no_se_conoce(fila, evidencia, razon):
    perfil = _perfil(detected_type="PC (Windows)", evidence=[_ev("type", "Nombre/modelo", "PC (Windows)", 86), *evidencia])
    assert summary(fila, perfil) == f"Creemos que es una PC con Windows: {razon}."


@pytest.mark.parametrize("tipo, llano", [
    ("Movil (Android)", "un móvil Android"), ("Apple (iPhone/iPad probable)", "un iPhone o un iPad"),
    ("Apple (iPhone/iPad/Mac)", "un iPhone, un iPad o un Mac"),
    ("Samsung (movil/TV)", "un móvil o una tele"), ("Huawei (movil/red)", "un móvil o un equipo de red"),
    ("Router / Gateway", "un router"), ("Red (router/AP TP-Link)", "un router o un punto de acceso TP-Link"),
    ("Consola (PlayStation)", "una consola PlayStation"), ("NAS / Servidor", "un disco de red (NAS)"),
    ("PC / laptop (Acer)", "una PC"), ("Cámara", "una cámara"), ("Samsung", "un equipo de Samsung"),
    ("Algo nunca visto", "«Algo nunca visto»")])
def test_el_tipo_se_dice_en_llano(tipo, llano):
    assert tipo_llano(tipo) == llano


def test_ningun_tipo_del_motor_sale_con_su_etiqueta_tecnica():
    etiquetas = _etiquetas_de_tipo()
    assert len(etiquetas) > 100
    frases = {e: tipo_llano(e) for e in etiquetas}
    # Estos no son tipos: son nombres que la búsqueda de literales también recoge.
    crudos = {e for e, f in frases.items() if f.startswith("«")} - {"EchoStar", "NAS01", "Apple Lockdown / Wi-Fi Sync"}
    assert not crudos
    malas = {e: f for e, f in frases.items()
             if f[0] != "«" and re.search(r"movil|camara|portatil|domestico|\bIoT\b|gateway|/", f)}
    assert not malas


def test_que_hacer_con_una_direccion_cambiante_nombra_al_equipo():
    texto = ("Tiene dirección cambiante: no dice su marca ni qué es. ¿Será de casa? Apaga el Wi‑Fi de los móviles "
             "de uno en uno, espera dos minutos y mira en Dispositivos si {} queda «Sin conexión».")
    assert next_step("mac_privada_sin_senales", "Sin identificar · .57") == texto.format("«Sin identificar · .57»")
    assert next_step("mac_privada_sin_senales") == texto.format("este equipo")
    # Un nombre con llaves no se interpreta.
    assert "«{0} {equipo}»" in next_step("mac_privada_sin_senales", "{0} {equipo}")
    assert next_step(None, "x") is None


def test_sin_conexion_se_dice_igual_en_todas_partes():
    assert next_step("fuera_de_linea").startswith("Está sin conexión:")


def test_las_fuentes_que_cambian_de_palabras():
    assert fuente_llana("OUI MAC") == fuente_llana("Heuristica OUI") == "su fabricante"
    assert fuente_llana("DHCP (sistema del equipo)") == "lo que dice al conectarse"


async def test_la_api_manda_el_paso_con_el_nombre_de_la_lista(client, app, seed):
    dev = seed(app, mac="DA:00:00:00:07:57", ip="192.168.1.57", hostname=None, dtype=None, random_mac=True,
               vendor="MAC aleatoria / localmente administrada").device_id
    d = (await client.get(f"/api/devices/{dev}")).json()
    assert d["unknown_reason"] == "mac_privada_sin_senales"
    assert f"mira en Dispositivos si «{d['display_name']}» queda «Sin conexión»." in d["next_step"]
