"""Redes con más direcciones de las que da tiempo a mirar.

* SendARP preguntaba siempre en el mismo orden: cuando no le daba tiempo a todas, el tramo
  final se quedaba sin preguntar un barrido tras otro. Ahora el siguiente empieza por él.
* Una red de más de 4.096 direcciones se recorta a las 254 que rodean a esta PC, y no se
  decía en ningún sitio.

Que un barrido a medias no dé bajas no cambia. Nada sale a la red.
"""
from __future__ import annotations

import threading

import pytest

import agent.discovery as discovery
from agent.discovery import windows_sendarp_scan_subnet
from agent.interfaces import ActiveSubnet
from test_barrido_sin_huecos import _mac
from test_equipos_tapados import _avisos, _rutas

GRANDE, PC, ROUTER = "10.20.0.0/22", "10.20.0.5", "10.20.0.1"
LEJANO = "10.20.3.200"


@pytest.fixture
def preguntadas(monkeypatch):
    lista: list[str] = []
    monkeypatch.setattr(discovery.sys, "platform", "win32")

    def sendarp(ip, origen=None):
        lista.append(ip)
        return _mac(200) if ip == LEJANO else None
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    return lista


def _barrer(**k):
    resumen: dict = {}
    k = {"workers": 1, "max_hosts": 400, "gateway": ROUTER, **k}
    filas = windows_sendarp_scan_subnet(GRANDE, PC, resumen=resumen, **k)
    return [f["ip"] for f in filas], resumen


# --------------------------------------------------------------------------- #
# El siguiente barrido empieza por donde se quedó el anterior
# --------------------------------------------------------------------------- #
def test_en_pocos_barridos_se_pregunta_a_todas(preguntadas):
    """Antes: las 621 del final no se preguntaban nunca."""
    vueltas = []
    for _ in range(3):
        preguntadas.clear()
        vistos, resumen = _barrer(prioridad=["10.20.2.9"])
        assert preguntadas[:2] == [ROUTER, "10.20.2.9"], "el router y los conocidos, siempre primero"
        assert resumen["completa"] is False, "cada barrido por su cuenta sigue siendo a medias"
        vueltas.append((set(preguntadas), vistos))
    assert len(set().union(*(v[0] for v in vueltas))) == 1021
    assert [v[1] for v in vueltas] == [[], [], [LEJANO]]


def test_al_llegar_al_final_se_da_la_vuelta(preguntadas):
    for _ in range(3):
        preguntadas.clear()
        _barrer()
    # 1.020 sin el router, a 399 por barrido: el tercero acaba el rango y vuelve a empezar.
    assert preguntadas[1] == "10.20.3.33" and preguntadas[-1] == "10.20.0.179"
    assert "10.20.3.254" in preguntadas and "10.20.0.2" in preguntadas


def test_si_se_acaba_el_tiempo_las_que_quedaron_en_el_aire_se_repiten(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    soltar, cerrojo, lista = threading.Event(), threading.Lock(), []

    def sendarp(ip, origen=None):
        with cerrojo:
            lista.append(ip)
            se_atasca = len(lista) > 50
        if se_atasca:
            soltar.wait(10)
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    try:
        _, resumen = _barrer(workers=4, budget=0.5)
        assert resumen["motivo"] == "plazo" and resumen["sin_respuesta"] == 4
    finally:
        soltar.set()
    lista.clear()
    monkeypatch.setattr(discovery, "_sendarp", lambda ip, origen=None: lista.append(ip))
    _barrer()
    # Contestaron 50: el router y de la .2 a la .51 (sin la .5, que es esta PC).
    assert lista[:2] == [ROUTER, "10.20.0.52"]


@pytest.mark.parametrize("cuantas", [1, 2, 3])
def test_si_no_llego_a_las_desconocidas_no_pierde_el_sitio(preguntadas, cuantas):
    _barrer()
    sitio = dict(discovery._SIGUIENTE)
    assert sitio
    _barrer(max_hosts=cuantas, prioridad=["10.20.2.9", "10.20.2.10"])
    assert discovery._SIGUIENTE == sitio


def test_una_red_que_se_mira_entera_sigue_en_su_orden(preguntadas):
    for _ in range(2):
        preguntadas.clear()
        _, resumen = _barrer(max_hosts=1024)
        assert resumen["completa"] is True and preguntadas[:3] == [ROUTER, "10.20.0.2", "10.20.0.3"]


def test_tras_un_barrido_entero_se_empieza_de_nuevo_por_el_principio(preguntadas):
    _barrer()
    _barrer(max_hosts=1024)
    preguntadas.clear()
    _barrer()
    assert preguntadas[1] == "10.20.0.2"


def test_confirmar_a_unos_pocos_no_mueve_el_sitio(preguntadas):
    _barrer()
    sitio = dict(discovery._SIGUIENTE)
    preguntadas.clear()
    _barrer(ips=["10.20.3.9", "10.20.0.9", "10.20.1.9"], max_hosts=2, gateway=None)
    assert preguntadas == ["10.20.3.9", "10.20.0.9"], "en el orden en que se piden"
    assert discovery._SIGUIENTE == sitio
    assert _barrer(ips=["10.20.3.9"])[1]["completa"] is True
    assert discovery._SIGUIENTE == sitio, "tampoco si contestan todos esos"


def test_cada_red_lleva_su_sitio(preguntadas):
    _barrer()
    preguntadas.clear()
    windows_sendarp_scan_subnet("10.30.0.0/22", "10.30.0.5", workers=1, max_hosts=3)
    assert preguntadas == ["10.30.0.1", "10.30.0.2", "10.30.0.3"]


# --------------------------------------------------------------------------- #
# Una red recortada lo dice
# --------------------------------------------------------------------------- #
def _enorme(monkeypatch, mascara: int, **k) -> ActiveSubnet:
    subred, = _rutas(monkeypatch, ("cable", "10.40.7.9", "10.40.0.1", 25), mascara=mascara, **k)
    return subred


def test_una_red_enorme_recuerda_su_tamano_real(monkeypatch):
    subred = _enorme(monkeypatch, 0xFFFF0000)
    assert (subred.cidr, subred.full_cidr, subred.gateway) == ("10.40.7.0/24", "10.40.0.0/16", "10.40.0.1")


@pytest.mark.parametrize("mascara, cidr", [(0xFFFFF000, "10.40.0.0/20"), (0xFFFFFF00, "10.40.7.0/24")])
def test_las_que_se_miran_enteras_no_estan_recortadas(monkeypatch, mascara, cidr):
    subred = _enorme(monkeypatch, mascara)
    assert (subred.cidr, subred.full_cidr) == (cidr, None)


@pytest.mark.parametrize("router, coletilla", [
    ("10.40.0.1", " El router (10.40.0.1) tampoco está en esa parte, así que no se sabe si contesta."),
    ("10.40.7.1", "")])
async def test_el_aviso_dice_que_parte_se_mira(client, router, coletilla):
    recortada = ActiveSubnet(iface="cable", local_ip="10.40.7.9", cidr="10.40.7.0/24", gateway=router,
                             host_count=254, full_cidr="10.40.0.0/16")
    discovery._anotar_barrido(recortada, [{"ip": "10.40.7.20"}, {"ip": router}][:1 if coletilla else 2],
                              1, 1, 0, False)
    assert (await _avisos(client))["recortada"] == (
        "Esta red tiene 65.534 direcciones y solo se miran 254, las que rodean a esta PC (de 10.40.7.1 a "
        "10.40.7.254). Los equipos con otra dirección no salen en la lista." + coletilla)


async def test_si_ahi_no_contesta_nadie_no_se_culpa_al_router(client):
    """«No contestó nadie, ni el router» sería falso: al router no se le preguntó."""
    recortada = ActiveSubnet(iface="cable", local_ip="10.40.7.9", cidr="10.40.7.0/24",
                             gateway="10.40.0.1", host_count=254, full_cidr="10.40.0.0/16")
    discovery._anotar_barrido(recortada, [], 0, 0, 0, True)
    avisos = await _avisos(client)
    assert set(avisos) == {"recortada"}
    assert avisos["recortada"].endswith("así que no se sabe si contesta. En esa parte no contestó nadie.")


@pytest.mark.parametrize("router, contesto", [("10.40.0.1", None), ("10.40.7.1", False)])
async def test_del_router_al_que_no_se_pregunto_no_se_dice_que_callo(client, router, contesto):
    recortada = ActiveSubnet(iface="cable", local_ip="10.40.7.9", cidr="10.40.7.0/24", gateway=router,
                             host_count=254, full_cidr="10.40.0.0/16")
    discovery._anotar_barrido(recortada, [{"ip": "10.40.7.20"}], 1, 1, 0, False)
    red, = (await client.get("/api/network/visibility")).json()["networks"]
    assert red["gateway_seen"] is contesto


@pytest.mark.parametrize("entera, avisos", [("10.40.0.0/16", {"recortada"}), (None, {"solo_router"})])
async def test_si_no_se_miro_entera_no_se_dice_que_aisla_a_sus_clientes(client, entera, avisos):
    """Los demás equipos pueden estar en la parte que no se mira."""
    red = ActiveSubnet(iface="cable", local_ip="10.40.7.9", cidr="10.40.7.0/24", gateway="10.40.7.1",
                       host_count=254, full_cidr=entera)
    discovery._anotar_barrido(red, [{"ip": "10.40.7.1"}], 1, 1, 0, False)
    assert set(await _avisos(client)) == avisos


async def test_una_red_entera_no_lleva_ese_aviso(client):
    entera = ActiveSubnet(iface="cable", local_ip="10.40.7.9", cidr="10.40.7.0/24",
                          gateway="10.40.7.1", host_count=254)
    discovery._anotar_barrido(entera, [], 0, 0, 0, True)
    assert set(await _avisos(client)) == {"nadie"}
