"""Una regla nueva de identidad no puede estropear lo que ya se sabía.

Cada prueba es un caso que un revisor reprodujo contra la primera versión de las reglas: el equipo salía peor
que antes. Datos inventados y sin red.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.dahua_discovery import leer
from agent.device_events import BlockedReturns
from agent.device_type import infer_device_type
from agent.identity_explain import categoria, summary, tipo_llano
from agent.identity_links import find_related
from agent.identity_service import merge_profiles, reclassify_profile
from db.repositories import DeviceRepository
from tests.test_dahua_discovery import MONITOR, _respuesta
from tests.test_identifica_mejor import AHORA, PC, POR_DENTRO, POR_FUERA, _dato, _fila, _guardado, _ronda

CUDY = "Shenzhen Cudy Technology Co., Ltd."


# --- Contestar por NetBIOS no gana a quien sabe más -------------------------- #
@pytest.mark.parametrize("nombre, tipo", [
    ("Tele de la sala", "TV / Streaming"), ("Consola de Luis", "Consola de juegos"), ("Tablet de Ana", "Tablet")])
def test_el_nombre_que_puso_la_persona_manda_sobre_netbios(db, nombre, tipo):
    fila = _fila(vendor="Hui Zhou Gaoshengda Technology Co.,LTD", custom_name=nombre)
    perfil = _ronda(db, fila, nb="EQUIPO1")
    assert perfil["detected_type"] == tipo and "el nombre que le pusiste" in summary(fila, perfil)
    # Y apagado, con un perfil de cuando aún no había nombre puesto.
    assert reclassify_profile(fila, _ronda(db, {**fila, "custom_name": None}, nb="EQUIPO1"))["detected_type"] == tipo


@pytest.mark.parametrize("nb, tipo", [("TELE-SALA", "TV / Streaming"), ("CONSOLA", "Consola de juegos"),
                                      ("TABLET-ANA", "Tablet"), ("TELEFONO-1", "Movil")])
def test_y_el_nombre_que_el_equipo_da_tambien(db, nb, tipo):
    assert _ronda(db, nb=nb)["detected_type"] == tipo


@pytest.mark.parametrize("vendor, nb, titulo", [
    ("Hewlett Packard", "HP3C5282", None), ("Hewlett Packard", "HP3C5282", "HP LaserJet Pro MFP"),
    ("ASUSTek COMPUTER INC.", "RT-AX58U-1234", None), ("Seiko Instruments", "SALA", "EPSON WF-2860 Series")])
def test_una_impresora_o_un_router_no_salen_como_pc(db, vendor, nb, titulo):
    web = {"services": [{"name": "HTTP (huella web)", "port": 80, "protocol": "tcp",
                         "details": {"title": titulo}}]} if titulo else None
    fila = _fila(vendor=vendor)
    perfil = _ronda(db, fila, nb=nb, web=web)
    assert perfil["detected_type"] != PC and reclassify_profile(fila, perfil)["detected_type"] != PC


def test_pero_una_pc_de_esas_marcas_que_se_llama_como_una_pc_lo_es(db):
    assert _ronda(db, _fila(vendor="Hewlett Packard"), nb="DESKTOP-1A2B3C")["detected_type"] == "PC (Windows)"


# --- Un Mac no es una tele ---------------------------------------------------- #
@pytest.mark.parametrize("puertos, mdns", [
    ([445, 5000, 7000], ()), ([22, 7000], ()), ([5900, 7000], ()), ([3283, 7000], ()),
    ([7000], ("_smb._tcp.local",)), ([], ("_airplay._tcp.local", "_rfb._tcp.local"))])
def test_un_mac_que_comparte_algo_es_un_mac(db, puertos, mdns):
    perfil = _ronda(db, _fila(vendor="Apple, Inc."), puertos=puertos, mdns=[{"name": n} for n in mdns])
    assert perfil["detected_type"] == "Apple (Mac)" and categoria("Apple (Mac)") == "Computadora"


def test_y_sin_compartir_nada_sigue_en_la_duda(db):
    assert _ronda(db, _fila(vendor="Apple, Inc."), puertos=[7000])["detected_type"] == "Apple (receptor AirPlay)"
    assert _ronda(db, _fila(vendor="Intel Corporate"), puertos=[445, 7000])["detected_type"] != "Apple (Mac)"


# --- Nombres de fábrica -------------------------------------------------------- #
@pytest.mark.parametrize("campo", ["fn", "name", "friendly_name"])
def test_smart_tv_en_el_anuncio_no_es_nombre_pero_dice_que_es_una_tele(db, campo):
    perfil = _ronda(db, mdns=[{"name": "_http._tcp.local", "properties": {campo: "Smart TV"}}])
    assert (perfil["detected_name"], perfil["detected_type"]) == (None, "TV / Streaming")


@pytest.mark.parametrize("dicho, tipo, llano, clase", [
    ("Galaxy-Book3", "PC (Windows)", "una PC con Windows", "Computadora"),
    ("Galaxy-Tab-S8", "Tablet", None, "Teléfono"), ("Galaxy Tab A9", "Tablet", None, "Teléfono"),
    ("Galaxy-Watch4", "Reloj (Samsung)", "un reloj conectado", "Teléfono"),
    ("Galaxy-S23", "Samsung (movil)", "un móvil", "Teléfono")])
def test_galaxy_no_es_siempre_un_movil(dicho, tipo, llano, clase):
    assert infer_device_type(None, dicho) == tipo and categoria(tipo) == clase
    assert llano is None or tipo_llano(tipo) == llano


def test_lo_que_la_persona_escribio_en_el_router_es_un_nombre(db):
    from agent.identity_service import IdentityService
    fila = _fila(vendor="Zetavision")
    ronda = IdentityService(db)._profile(fila, {"services": [], "names": []}, [], [], None, [], {}, {},
                                         {"user_alias": "TV"}, passive=[])
    assert ronda["detected_name"] == "TV" and ronda["detected_type"] == "TV / Streaming"
    # Una ronda en la que el router no contestó, y una reevaluación sin red.
    for perfil in (merge_profiles(ronda, _ronda(db, fila), device=fila, now=AHORA), reclassify_profile(fila, ronda)):
        assert perfil["detected_name"] == "TV"


@pytest.mark.parametrize("nombre", ["TV", "Smart TV"])
def test_dos_registros_con_el_mismo_nombre_puesto_se_siguen_relacionando(nombre):
    filas = [_fila(id=n, mac=f"0{n}:11:22:33:44:5{n}", ip=f"192.168.{50 + n}.20", custom_name=nombre) for n in (1, 2)]
    grupo, = find_related(filas, {})
    assert (grupo["device_ids"], grupo["confidence"]) == ([1, 2], 75)


# --- Dahua --------------------------------------------------------------------- #
@pytest.mark.parametrize("nombre", ["VTH", "vto", "HCVR", "Virtual", "General", "VTH5221D", "Dahua"])
def test_la_clase_no_es_el_nombre_del_aparato(nombre):
    assert "MachineName" not in leer(_respuesta({**MONITOR, "DeviceType": "VTH5221D", "MachineName": nombre}))


@pytest.mark.parametrize("nombre, vale", [
    ("VTH-1A00BC1DEF2GH3J", False), ("1a00bc1def2gh3j", False),
    ("Cocina2024", True), ("Entrada principal", True), ("Camara 12", True)])
def test_la_serie_no_sale_aunque_no_venga_en_su_campo(nombre, vale):
    info = {k: v for k, v in MONITOR.items() if k != "SerialNo"}
    assert ("MachineName" in leer(_respuesta({**info, "MachineName": nombre}))) is vale


# --- El router visto por fuera -------------------------------------------------- #
def _puerta_nueva(db, bloqueada_la_de_fuera):
    """Dos caras de un router: la que se vio hace días está bloqueada; la otra acaba de aparecer."""
    equipos = DeviceRepository(db)
    fuera = ("80:AF:CA:10:20:10", "192.168.50.30", None)
    dentro = ("80:AF:CA:10:20:12", "192.168.10.1", "Router / Gateway")
    vieja, nueva = (fuera, dentro) if bloqueada_la_de_fuera else (dentro, fuera)
    ahora = datetime.now(timezone.utc)
    ids = [equipos.upsert_seen(mac, ip, None, CUDY, tipo, False, seen_at=cuando).device_id for (mac, ip, tipo), cuando
           in ((vieja, ahora - timedelta(days=20)), (nueva, ahora - timedelta(hours=1)))]
    equipos.set_blocked(ids[0], True)
    return equipos


@pytest.mark.parametrize("bloqueada_la_de_fuera", [True, False])
def test_no_se_aconseja_bloquear_el_propio_router(db, bloqueada_la_de_fuera):
    equipos = _puerta_nueva(db, bloqueada_la_de_fuera)
    assert find_related(equipos.all(), {}), "la unión existe: lo que no vale es el aviso"
    assert BlockedReturns(db).revisar() == []


def test_ni_aunque_otra_senal_los_una_con_mas_fuerza(db):
    _puerta_nueva(db, True)
    juntos = lambda filas, perfiles: [{"device_ids": [f["id"] for f in filas], "confidence": 97}]  # noqa: E731
    assert BlockedReturns(db, related=juntos).revisar() == []


def test_solo_se_nombra_la_red_si_su_direccion_era_la_del_router():
    grupo, = find_related([{**POR_DENTRO, "ip": "192.168.51.7"}, POR_FUERA], {})
    assert "visto por dentro y por fuera" in grupo["reason"] and "192.168.51" not in grupo["reason"]


def test_quien_cambia_de_direccion_y_ya_no_es_la_puerta_deja_de_serlo(db):
    equipos = DeviceRepository(db)
    def visto(ip, tipo):
        fila = equipos.upsert_seen("80:AF:CA:10:20:12", ip, None, "Ruijie", tipo, False)
        return next(d for d in equipos.all() if d["id"] == fila.device_id)["device_type"]
    assert visto("192.168.10.1", "Router / Gateway") == visto("192.168.10.1", None) == "Router / Gateway"
    assert visto("192.168.50.7", None) is None
    assert visto("192.168.50.7", "Red (router)") == visto("192.168.50.8", None) == "Red (router)"
