"""Preguntar a un Dahua qué es, sin red: la pregunta es siempre la misma y la respuesta se lee con desconfianza.

Los aparatos son inventados. Lo de verdad (que uno de casa conteste) no se puede probar aquí.
"""
from __future__ import annotations

import json
import random
import struct
from datetime import datetime, timezone

import pytest

import agent.identity_service as identity
from agent.dahua_discovery import FUENTE, PUERTO, SONDA, leer, observaciones
from agent.evidence_memory import da_senales
# La de verdad: conftest.py pone un doble en el módulo para que ninguna prueba salga a la red.
from agent.identity_service import IdentityService, dahua_info

MONITOR = {"DeviceClass": "VTH", "DeviceType": "VTH5221D", "Version": "4.300.0000000.1", "Vendor": "General",
           "SerialNo": "1A00BC1DEF2GH3J", "MachineName": "Monitor de la entrada", "HttpPort": 80,
           "IPv4Address": {"IPAddress": "192.168.50.40", "DefaultGateway": "192.168.50.1"}}


def _paquete(cuerpo: bytes, *, magia=b"DHIP", cabecera=32, largo=None) -> bytes:
    largo = len(cuerpo) if largo is None else largo
    return struct.pack("<I4sIIIIII", cabecera, magia, 0, 0, largo, 0, largo, 0) + cuerpo


def _respuesta(info=None, *, metodo="client.notifyDevInfo", **mas) -> bytes:
    mensaje = {"mac": "02:00:5e:00:00:01", "method": metodo,
               "params": {"deviceInfo": MONITOR if info is None else info}}
    return _paquete(json.dumps({**mensaje, **mas}).encode() + b"\n\x00")


def test_la_pregunta_es_siempre_la_misma_y_solo_pregunta():
    """Por ese puerto también se cambia la configuración: si esto cambia un byte, que alguien lo mire."""
    ceros = bytes(4)
    assert SONDA == (bytes([32, 0, 0, 0]) + b"DHIP" + ceros * 2 + (bytes([58, 0, 0, 0]) + ceros) * 2
                     + b'{"method":"DHDiscover.search","params":{"mac":"","uni":1}}')
    assert len(SONDA) == 90 and PUERTO == 37810
    assert json.loads(SONDA[32:]) == {"method": "DHDiscover.search", "params": {"mac": "", "uni": 1}}


def test_lee_lo_que_dice_y_calla_lo_personal():
    leido = leer(_respuesta())
    assert leido == {"DeviceClass": "VTH", "DeviceType": "VTH5221D", "Version": "4.300.0000000.1", "Vendor": "General",
                     "MachineName": "Monitor de la entrada"}
    todo = json.dumps([leido, observaciones(leido)]).lower()
    assert "1a00bc1def2gh3j" not in todo and "02:00:5e" not in todo


@pytest.mark.parametrize("nombre", ["1A00BC1DEF2GH3J", "1a00bc1def2gh3j", "VTH-1A00BC1DEF2GH3J", "1A00BC1D"])
def test_el_numero_de_serie_puesto_de_nombre_tampoco_sale(nombre):
    assert "MachineName" not in leer(_respuesta({**MONITOR, "MachineName": nombre}))


def test_un_json_con_una_comilla_sin_cerrar_tambien_se_lee():
    """Pasa en la muestra pública del protocolo."""
    roto = _respuesta()[32:].replace(b'"4.300.0000000.1"', b'"4.300.0000000.1')
    with pytest.raises(ValueError):
        json.loads(roto.strip(b"\n\x00"))
    leido = leer(_paquete(roto))
    assert leido["DeviceType"] == "VTH5221D" and leido["DeviceClass"] == "VTH"
    assert not {"SerialNo", "mac"} & set(leido)
    assert leer(_paquete(roto.replace(b"client.notifyDevInfo", b"client.otraCosa"))) == {}


BUENA = _respuesta()


@pytest.mark.parametrize("datos", [
    b"", BUENA[:31], BUENA[:32], BUENA[:90], SONDA,
    _paquete(BUENA[32:], magia=b"PIHD"), _paquete(BUENA[32:], cabecera=33), _paquete(BUENA[32:], cabecera=0),
    _paquete(BUENA[32:], largo=len(BUENA)), _paquete(BUENA[32:], largo=0x7FFFFFFF), _paquete(BUENA[32:], largo=0),
    _paquete(b"[" * 6000), _paquete(b"[]"), _paquete(b"null"), _paquete(b'"client.notifyDevInfo"'),
    _paquete(b"\xff" * 40),
    _respuesta(metodo="DHDiscover.setConfig"), _respuesta(metodo=None), _respuesta(params=[]), _respuesta(params=None),
    _respuesta(params={"deviceInfo": [1]}), _respuesta(params={}), _respuesta({}),
    _respuesta({"DeviceType": 7, "DeviceClass": ["VTH"], "Version": None, "Vendor": {}, "MachineName": True}),
    _respuesta({**MONITOR, "relleno": "x" * 8200}),
], ids=str)
def test_ante_cualquier_cosa_rara_no_dice_nada(datos):
    assert leer(datos) == {} and observaciones(leer(datos)) == []


def test_ningun_paquete_estropeado_la_hace_fallar():
    azar = random.Random(20261223)
    leidos = 0
    for _ in range(3000):
        datos = bytearray(BUENA)
        for _ in range(azar.randint(1, 6)):
            datos[azar.randrange(len(datos))] = azar.randrange(256)
        leido = leer(bytes(datos[:azar.choice((len(datos), azar.randrange(len(datos) + 1)))]))
        assert set(leido) <= {"DeviceType", "DeviceClass", "Vendor", "Version", "MachineName"}
        assert all(isinstance(v, str) and 0 < len(v) <= 80 and v.isprintable() for v in leido.values())
        leidos += bool(leido)
    assert leidos > 100, "la prueba tiene que llegar a leer algo"


def test_los_textos_se_recortan_y_van_en_una_linea():
    leido = leer(_respuesta({**MONITOR, "Version": "a" * 500, "MachineName": "Patio\n\x07 trasero  "}))
    assert len(leido["Version"]) == 80 and leido["MachineName"] == "Patio trasero"


def _dichas(**info):
    return {o["kind"]: (o["value"], o["confidence"]) for o in observaciones(leer(_respuesta(info)))}


def test_que_se_concluye_de_una_respuesta():
    assert _dichas(**MONITOR) == {
        "manufacturer": ("Dahua Technology", 92), "model": ("VTH5221D", 95),
        "type": ("Videoportero (monitor interior)", 92), "name": ("Monitor de la entrada", 84),
        "system": ("versión 4.300.0000000.1", 72)}
    assert all(o["source"] == FUENTE for o in observaciones(leer(BUENA)))


@pytest.mark.parametrize("clase, tipo", [
    ("VTH", "Videoportero (monitor interior)"), ("VTO", "Videoportero (exterior)"), ("NVR", "Grabador NVR"),
    ("XVR", "Grabador DVR/XVR"), ("HCVR", "Grabador DVR/XVR"), ("SD", "Camara IP PTZ"), ("ipc", "Camara IP"),
    ("ASG", None),
])
def test_la_clase_dice_que_es(clase, tipo):
    assert _dichas(DeviceClass=clase).get("type", (None,))[0] == tipo


def test_no_se_inventa_ni_modelo_ni_marca():
    assert "model" not in _dichas(DeviceClass="VTH", DeviceType="VTH"), "repetir la clase no es un modelo"
    assert "manufacturer" not in _dichas(DeviceType="IP8M-2496", Vendor="Amcrest"), "lo vende otra marca"
    assert _dichas(DeviceType="IPC-X1", Vendor="Dahua")["manufacturer"] == ("Dahua Technology", 92)


# --------------------------------------------------------------------------- #
# La pregunta dentro de la ronda
# --------------------------------------------------------------------------- #
def test_se_pregunta_una_vez_al_propio_equipo_y_solo_dentro_de_casa(monkeypatch):
    preguntas = []

    def intercambio(ip, puerto, carga, plazo, vale):
        preguntas.append((ip, puerto, carga))
        assert plazo <= 1 and vale(BUENA) and not vale(SONDA) and not vale(b"basura")
        return BUENA
    monkeypatch.setattr(identity, "_udp_exchange", intercambio)
    assert {o["kind"] for o in dahua_info("192.168.50.40")} == {"manufacturer", "model", "type", "name", "system"}
    assert preguntas == [("192.168.50.40", 37810, SONDA)]
    assert dahua_info("8.8.8.8") == [] and dahua_info("no es una ip") == []
    assert len(preguntas) == 1
    monkeypatch.setattr(identity, "_udp_exchange", lambda *a: None)
    assert dahua_info("192.168.50.40") == []


def _ronda(db, monkeypatch, *, vendor, puertos, respuesta=BUENA, sondeo=None):
    from db.repositories import DeviceProfileRepository, DeviceRepository
    fila = DeviceRepository(db).upsert_seen("3C:EF:8C:00:00:40", "192.168.50.40", None, vendor, None, False,
                                            seen_at=datetime.now(timezone.utc))
    preguntados = []
    for descubrir in ("mdns_discover", "ssdp_discover", "wsd_discover"):
        monkeypatch.setattr(identity, descubrir, lambda: {})
    sondeo = sondeo or (lambda ip: (None, list(puertos), {}, {}))
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(sondeo))
    monkeypatch.setattr(identity, "dahua_info",
                        lambda ip: preguntados.append(ip) or observaciones(leer(respuesta)))
    assert IdentityService(db).refresh()["status"] == "ok"
    return preguntados, DeviceProfileRepository(db).get(fila.device_id)


@pytest.mark.parametrize("vendor, puertos, se_pregunta", [
    ("Zhejiang Dahua Technology Co., Ltd.", [], True), (None, [80, 37777], True),
    ("Zhejiang Dahua Technology Co., Ltd.", [37777], True),
    (None, [80, 554], False), ("Hangzhou Hikvision Digital Technology Co.,Ltd.", [80, 554], False),
])
def test_solo_se_pregunta_a_los_que_son_dahua(db, monkeypatch, vendor, puertos, se_pregunta):
    preguntados, _ = _ronda(db, monkeypatch, vendor=vendor, puertos=puertos)
    assert preguntados == (["192.168.50.40"] if se_pregunta else [])


def test_un_monitor_que_salia_como_camara_ip_sale_como_lo_que_es(db, monkeypatch):
    from agent.identity_explain import summary
    _, perfil = _ronda(db, monkeypatch, vendor="Zhejiang Dahua Technology Co., Ltd.", puertos=[80, 554])
    assert (perfil["detected_type"], perfil["model"]) == ("Videoportero (monitor interior)", "VTH5221D")
    assert perfil["detected_name"] == "Monitor de la entrada"
    assert {"kind": "system", "source": FUENTE, "value": "versión 4.300.0000000.1", "confidence": 72}.items() <= next(
        e for e in perfil["evidence"] if e["kind"] == "system").items()
    assert summary({"vendor": None}, perfil) == (
        "Creemos que es un videoportero: lo dice su modelo, y su fabricante es Dahua.")
    assert "1a00bc1def2gh3j" not in json.dumps(perfil).lower()


def test_si_no_contesta_queda_lo_de_siempre(db, monkeypatch):
    _, perfil = _ronda(db, monkeypatch, vendor="Zhejiang Dahua Technology Co., Ltd.", puertos=[80, 554], respuesta=b"")
    assert perfil["detected_type"] == "Camara IP" and perfil["model"] is None


def test_vale_con_un_sondeo_que_devuelve_solo_dos_valores(db, monkeypatch):
    _, perfil = _ronda(db, monkeypatch, vendor=None, puertos=[], sondeo=lambda ip: (None, [37777]))
    assert perfil["model"] == "VTH5221D"


def test_contestar_cuenta_como_estar_despierto_y_tiene_su_frase():
    from agent.identity_explain import fuente_llana, summary
    evidencia = observaciones(leer(_respuesta({"DeviceClass": "VTH"})))
    assert da_senales({"evidence": evidencia})
    assert FUENTE not in fuente_llana(FUENTE)
    frase = summary({"vendor": None}, {"detected_type": evidencia[1]["value"], "evidence": evidencia})
    assert "lo dice el propio aparato cuando se le pregunta" in frase and "descubrimiento" not in frase
