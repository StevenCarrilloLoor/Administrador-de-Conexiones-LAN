"""Un router que comparte un disco USB no es una PC con Windows, y su modelo ya dice qué es.

Un router que reparte nombres (53), enseña su
página (80 y 443) y comparte archivos (139 y 445) salía como «PC / Servidor Windows», y otro que
anuncia su modelo se quedaba con la confianza de haberlo supuesto por la marca.
"""
from __future__ import annotations

import pytest

from agent.identity_service import _type_from_services, reclassify_profile, type_from_model
from api.routers.devices import display_name

CUDY = "Shenzhen Cudy Technology Co., Ltd."
RED = "Red (router/AP Cudy)"
PC = "PC / Servidor Windows"


@pytest.mark.parametrize("fabricante, puertos, tipo", [
    (CUDY, {53, 80, 139, 445}, RED),
    (CUDY, {53, 443, 445}, RED),
    ("TP-Link Systems Inc", {53, 80, 139, 445}, "Red (router/AP TP-Link)"),
    # Una PC con un adaptador USB de la marca: comparte archivos, pero no hace de router.
    (CUDY, {139, 445}, PC),
    (CUDY, {80, 139, 445}, PC),
    (CUDY, {53, 139, 445}, PC),
    (CUDY, {53, 80, 139, 445, 3389}, PC),
    ("Intel Corporate", {53, 80, 139, 445}, PC),
    (None, {53, 80, 139, 445}, PC),
])
def test_quien_comparte_archivos_y_hace_de_router_es_un_router(fabricante, puertos, tipo):
    assert _type_from_services([], sorted(puertos), fabricante)[0] == tipo


@pytest.mark.parametrize("modelo, es", [
    ("M1300", True), ("M3000 2.0", True), ("WR3000S", True), ("RE1800", True), ("TR3000", True), ("AP1300", True),
    ("LT500", True), ("wr1300", True), ("WU1300S", False), ("WE3000", False), ("GS108", False), ("M1300XYZ", False)])
def test_el_modelo_de_un_cudy_dice_que_es_de_red(modelo, es):
    assert type_from_model(modelo, CUDY) == ((RED, 90) if es else (None, 0))


@pytest.mark.parametrize("contexto", ["", "Samsung Electronics", "Hikvision", "cudyx"])
def test_el_mismo_codigo_en_otra_marca_no_dice_nada(contexto):
    assert type_from_model("M1300", contexto) == (None, 0)


def _perfil(modelo=None, puertos=(80, 443), **mas):
    pruebas = [{"kind": "manufacturer", "value": CUDY, "source": "OUI MAC", "confidence": 52}]
    if modelo:
        pruebas.append({"kind": "model", "value": modelo, "source": "DNS-SD TXT (_http._tcp.local)", "confidence": 91})
    return {"manufacturer": CUDY, "model": modelo, "evidence": pruebas, "open_ports": list(puertos), "services": [],
            "last_identified": "2026-12-23T14:00:00+00:00", **mas}


def _equipo(tipo=RED):
    return {"id": 1, "mac": "80:AF:CA:00:00:01", "ip": "192.168.50.2", "vendor": CUDY, "device_type": tipo}


def test_lo_que_ya_estaba_guardado_se_corrige_sin_volver_a_preguntar():
    viejo = _perfil(puertos=(53, 80, 139, 443, 445), detected_type=PC)
    viejo["evidence"].append({"kind": "type", "value": PC, "source": "Servicios de red", "confidence": 78})
    nuevo = reclassify_profile(_equipo(), viejo)
    assert (nuevo["detected_type"], nuevo["confidence"]) == (RED, 82)


def test_con_su_modelo_la_confianza_es_alta():
    assert reclassify_profile(_equipo(), _perfil("M1300"))["confidence"] == 90
    assert reclassify_profile(_equipo(), _perfil())["confidence"] == 50, "solo por la marca sigue siendo una suposición"


@pytest.mark.parametrize("modelo, puertos, confianza", [("M1300", (80,), 91), (None, (53, 80, 445), 83), (None, (80,), 80)])
def test_la_puerta_de_enlace_sigue_llamandose_asi(modelo, puertos, confianza):
    nuevo = reclassify_profile(_equipo("Router / Gateway"), _perfil(modelo, puertos))
    assert (nuevo["detected_type"], nuevo["confidence"]) == ("Router / Gateway", confianza)


@pytest.mark.parametrize("host, titulo", [
    ("cmcc.wifi", "Cudy · Router · .2"), ("CMCC.WIFI.", "Cudy · Router · .2"), ("localhost", "Cudy · Router · .2"),
    ("tv", "tv"), ("despacho.lan", "despacho.lan")])
def test_el_nombre_que_se_ponen_muchos_routers_no_es_el_titulo(host, titulo):
    """«cmcc.wifi» no dice cuál de los tres es; la marca y el final de la dirección, sí."""
    assert display_name({**_equipo(), "hostname": host}, {"detected_type": RED}) == titulo


@pytest.mark.parametrize("vendor, tipo, titulo", [
    (CUDY, RED, "Cudy · Router · .2"), ("eero inc.", "Red (mesh Eero)", "eero · Router · .2"),
    # Hacen también conmutadores y cámaras: no se dice router de lo que no se sabe.
    ("Cisco Systems, Inc", "Red (Cisco)", "Cisco · Equipo de red · .2")])
def test_el_titulo_dice_que_aparato_es_y_no_solo_red(vendor, tipo, titulo):
    assert display_name({**_equipo(tipo), "vendor": vendor}) == titulo
