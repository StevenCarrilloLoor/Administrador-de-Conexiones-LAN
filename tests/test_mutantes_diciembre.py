"""Pruebas que nacieron de romper el codigo a proposito (mutacion, 22-dic-2026).

Cada una mata un mutante que las demas dejaban vivo: si falla, la condicion que
nombra ha dejado de cumplirse.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import agent.internet_monitor as im
import agent.router_upnp as ru
from agent.device_events import BlockedReturns
from test_casa_y_resumen import MAL, BIEN, Casa
from test_internet_monitor import casa  # noqa: F401
from test_router_y_seguridad import AHORA, ROUTER, RouterFalso, fila, hacer, servicio
from test_vigilados_por_estado import CAM, red  # noqa: F401
from agent.device_diagnosis import diagnosticar


# -- internet ------------------------------------------------------------------- #
def test_un_hueco_entre_dos_mediciones_no_cuenta_como_medido(casa):  # noqa: F811
    """10 min sin medir entre dos buenas: no se sabe que paso en medio."""
    casa.medir(2)
    casa.pasar(600)
    casa.medir(2)
    casa.t -= timedelta(seconds=30)
    casa.mono -= 30
    assert casa.m.report(hours=1)["summary"]["observed_seconds"] == pytest.approx(60, abs=1)


def test_sin_internet_el_dns_mudo_no_sale_como_otro_fallo(casa):  # noqa: F811
    casa.cae_el_proveedor()
    assert casa.m.medir().dns_ok is None, "es consecuencia, no una segunda averia"


def test_un_parpadeo_se_cuenta_como_parpadeo(casa):  # noqa: F811
    lecturas = [(False, None), (True, 18.0)]
    casa.perdida = None
    casa.m.sondas.internet = lambda: lecturas.pop(0) if len(lecturas) > 1 else lecturas[0]
    r = casa.m.diagnosticar()
    assert r["status"] == im.OK and r["blip"] is True and "parpadeo" in r["explanation"]
    limpio = casa.m.diagnosticar()
    assert limpio["blip"] is False and "parpadeo" not in limpio["explanation"]


@pytest.mark.parametrize("estado, cuerpo, espera", [
    (200, b"Microsoft Connect Test", False), (200, b"<html>Bienvenido al hotel</html>", True),
    (302, b"", True), (404, b"no", False)])
def test_la_pagina_de_entrada_se_reconoce_por_su_texto(monkeypatch, estado, cuerpo, espera):
    import http.client

    class Conexion:
        def __init__(self, *a, **k): pass
        def request(self, *a, **k): pass
        def close(self): pass
        def getresponse(self):
            return type("R", (), {"status": estado, "read": lambda s, n: cuerpo})()
    monkeypatch.setattr(http.client, "HTTPConnection", Conexion)
    assert im.sondear_portal() is espera


# -- router ----------------------------------------------------------------------- #
def test_una_direccion_publica_nunca_es_el_router(monkeypatch):
    monkeypatch.setattr(ru.http.client, "HTTPConnection", lambda *a, **k: pytest.fail("no debia conectar"))
    with pytest.raises(ValueError):
        ru._pedir("8.8.8.8", "GET", "http://8.8.8.8/x")


def test_otro_aparato_no_se_cuela_como_router(monkeypatch):
    import agent.identity_service as ids

    def anuncio(ip):
        return (f"HTTP/1.1 200 OK\r\nLOCATION: http://{ip}:1900/d.xml\r\n\r\n".encode(), (ip, 1900))
    monkeypatch.setattr(ids, "_multicast_exchange",
                        lambda *a, **k: [anuncio("192.168.1.77"), anuncio(ROUTER), anuncio(ROUTER)])
    assert ru.descubrir(ROUTER) == [f"http://{ROUTER}:1900/d.xml"]


def test_lo_consumido_en_un_hueco_suma_pero_no_se_pinta_en_un_punto(db):
    falso = RouterFalso(bytes_=(0, 0))
    s, reloj = servicio(db, falso)
    s.muestrear()
    reloj[0] += timedelta(hours=5)
    falso.bytes = (9_000_000, 9_000)
    s.muestrear()
    c = s.consumo()
    assert c["down_bytes"] == 9_000_000
    assert c["now"] is None and all(p["down_bytes"] is None for p in c["points"]), \
        "no se sabe a que hora se gasto"


# -- seguridad y bloqueados -------------------------------------------------------- #
def test_lo_que_no_se_ve_hace_meses_no_se_pide_revisar():
    viejo = fila(1, "A4:00:00:00:00:01", "192.168.1.20", dias=60, trust=None, custom_name=None)
    assert hacer([viejo])["findings"] == []


def test_un_parecido_flojo_no_acusa_a_nadie(db):
    from db.repositories import DeviceRepository
    dev, ahora = DeviceRepository(db), datetime.now(timezone.utc)
    ids = [dev.upsert_seen(mac=f"A6:BB:CC:00:00:0{i}", ip=f"192.168.1.4{i}", hostname=None, vendor=None,
                           device_type="Movil", is_random_mac=True, seen_at=ahora).device_id for i in (1, 2)]
    dev.set_blocked(ids[0], True)

    def revisar(confianza):
        return BlockedReturns(db, related=lambda f, p: [{"device_ids": ids, "confidence": confianza}]).revisar()
    assert revisar(BlockedReturns.CONFIANZA - 1) == []
    assert len(revisar(BlockedReturns.CONFIANZA)) == 1


# -- vigilados, personas y diagnostico ----------------------------------------------- #
def test_cinco_bajas_todavia_no_es_inestable(red):  # noqa: F811
    for _ in range(5):
        red.presentes.discard(CAM)
        red.pasar(3.5)
        red.presentes.add(CAM)
        red.pasar(2)
    assert red.alertas("device_unstable") == []


def test_quitarle_el_movil_a_alguien_no_anuncia_que_llego(repos):
    c = Casa(repos)
    assert c.svc.tick()[0]["state"] == "en_casa"
    c.movil["effective_type"] = "Computadora"
    assert c.svc.tick()[0]["state"] is None
    assert c.avisos == []


def test_si_esta_en_linea_se_mide_aunque_haya_una_duda():
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=True, desconocido="la app no escanea",
                     ping=lambda ip, **k: BIEN if ip == "192.168.1.1" else MAL, tcp=lambda *a: {})
    assert r["verdict"] == "equipo"
