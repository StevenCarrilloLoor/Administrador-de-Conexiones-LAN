"""La página de entrada de un router con LuCI (Cudy, OpenWrt) y el anuncio de la malla de Cudy.

Sin red: las páginas y los paquetes son inventados. Que los Cudy de una casa enseñen «HW:» no está comprobado; lo
que se comprueba aquí es que, si lo enseñan, se lee, y que preguntar nunca es más que una lectura.
"""
from __future__ import annotations

import json
import struct
from datetime import datetime, timedelta, timezone

import pytest

import agent.http_fingerprint as web
import agent.identity_service as identity
from agent.http_fingerprint import MAX_BODY, MAX_LUCI, RUTA_LUCI, router_luci
from agent.identity_service import MDNS_SERVICE_TYPES, IdentityService, merge_profiles

IP = "192.168.50.30"
CUDY = "Shenzhen Cudy Technology Co., Ltd."
REDIRIGE = b'<html><head><meta http-equiv="refresh" content="0; URL=/cgi-bin/luci/" /></head></html>'
ENTRADA_CUDY = (b'<html><head><title>WR1300</title><link href="/luci-static/bootstrap/cascade.css"></head><body><form>'
                b'<input name="luci_password"></form><footer><span>HW: WR1300 1.0</span></footer></body></html>')
GESTIONADO = (b'<html><head><title>Cudy</title><script src="/luci-static/bootstrap/js/sysauth.js"></script></head>'
              b'<body><p>This device is managed by the controller.</p></body></html>')
OPENWRT = (b'<html><head><title>OpenWrt - LuCI</title><link href="/luci-static/bootstrap/cascade.css"></head><body>'
           b'<form method="post"><input name="luci_username"><input name="luci_password"></form></body></html>')


@pytest.fixture
def aparato(monkeypatch):
    """Un aparato de mentira en el sitio de http.client: {ruta: (estado, cuerpo, cabeceras)} y lo que se le pidió."""
    paginas, pedidas = {}, []

    class Respuesta:
        def __init__(self, estado, cuerpo, cabeceras):
            self.status, self._cuerpo, self._cabeceras = estado, cuerpo, cabeceras

        def getheaders(self):
            return list(self._cabeceras.items())

        def read1(self, n):
            trozo, self._cuerpo = self._cuerpo[:n], self._cuerpo[n:]
            return trozo

    class Conexion:
        sock = None

        def __init__(self, ip, port, timeout=None, **_):
            self.destino = (ip, port)

        def request(self, metodo, ruta, body=None, headers=None):
            pedidas.append((metodo, *self.destino, ruta, body))
            self.ruta = ruta

        def getresponse(self):
            estado, cuerpo, *resto = paginas.get(self.ruta, (404, b""))
            return Respuesta(estado, cuerpo, resto[0] if resto else {})

        def close(self):
            pass
    monkeypatch.setattr(web.http.client, "HTTPConnection", Conexion)
    monkeypatch.setattr(web.http.client, "HTTPSConnection", Conexion)
    return paginas, pedidas


def _dichas(observaciones):
    return {o["kind"]: (o["value"], o["confidence"]) for o in observaciones}


ROUTER = ("Router / Access Point", 90)


@pytest.mark.parametrize("pagina, es_cudy, esperado", [
    ((200, ENTRADA_CUDY), True, {"model": ("WR1300 1.0", 95), "manufacturer": ("Cudy", 92), "type": ROUTER}),
    ((403, ENTRADA_CUDY), True, {"model": ("WR1300 1.0", 95), "manufacturer": ("Cudy", 92), "type": ROUTER}),
    # No hace falta el campo de la clave: el que gobierna otro Cudy la quita.
    ((200, b"<span> HW:  WR3000S </span>"), True,
     {"model": ("WR3000S", 95), "manufacturer": ("Cudy", 92), "type": ROUTER}),
    ((200, GESTIONADO), True, {"manufacturer": ("Cudy", 92), "type": ROUTER}),
    # Sin «HW:», el título solo si tiene forma de modelo.
    ((200, ENTRADA_CUDY.replace(b"HW:", b"")), True,
     {"model": ("WR1300", 88), "manufacturer": ("Cudy", 92), "type": ROUTER}),
    # Un OpenWrt corriente es un router y nada más: ni marca ni modelo.
    ((200, OPENWRT), False, {"type": ROUTER}),
    ((200, ENTRADA_CUDY), False, {"type": ROUTER}),
    ((200, b"<span>HW: WR3000S</span><title>WR3000</title>"), False, {}),
    # Cortada a mitad, con etiquetas dentro, vacía o de otra cosa.
    ((200, b"luci-static <span>HW: WR13"), True, {"manufacturer": ("Cudy", 92), "type": ROUTER}),
    ((200, b"<span>HW: <b>WR1300</b></span>"), True, {}),
    ((200, b""), True, {}), ((200, b"<title>WR1300</title>"), True, {}),
    ((404, ENTRADA_CUDY), True, {}), ((302, ENTRADA_CUDY), True, {}), ((500, ENTRADA_CUDY), True, {}),
], ids=str)
def test_que_dice_la_pagina_de_entrada(aparato, pagina, es_cudy, esperado):
    paginas, pedidas = aparato
    paginas[RUTA_LUCI] = pagina
    dichas = router_luci(IP, 80, es_cudy)
    assert _dichas(dichas) == esperado
    assert {o["source"] for o in dichas} <= {"HTTP 80"}
    assert pedidas == [("GET", IP, 80, "/cgi-bin/luci/", None)], "una lectura, y nunca con datos"


def test_solo_dentro_de_casa_y_un_fallo_no_rompe_nada(aparato, monkeypatch):
    _, pedidas = aparato
    assert router_luci("8.8.8.8", 80, True) == [] and router_luci("127.0.0.1", 80, True) == [] and pedidas == []

    def roto(*a, **k):
        raise OSError("sin ruta")
    monkeypatch.setattr(web, "_probe_http", roto)
    assert router_luci(IP, 80, True) == []


def test_se_lee_hasta_64_kb_porque_el_modelo_va_al_final(aparato):
    paginas, _ = aparato
    paginas[RUTA_LUCI] = (200, b" " * (MAX_BODY + 5000) + ENTRADA_CUDY)
    assert _dichas(router_luci(IP, 80, True))["model"] == ("WR1300 1.0", 95)
    paginas[RUTA_LUCI] = (200, b" " * MAX_LUCI + ENTRADA_CUDY)
    assert router_luci(IP, 80, True) == [] and MAX_LUCI == 64 * 1024


@pytest.mark.parametrize("portada, puertos, avisa", [
    ((200, REDIRIGE), [80], 80), ((200, REDIRIGE), [443], 443),
    ((302, b"", {"Location": "/cgi-bin/luci/"}), [80], 80),
    # A dónde manda el aparato no importa: solo si nombra LuCI, y se pide la ruta de siempre.
    ((302, b"", {"Location": "http://otro.example/cgi-bin/luci/"}), [80], None),
    ((200, b"<title>Otra cosa</title>"), [80], None),
])
def test_la_portada_dice_si_vale_la_pena_preguntar(aparato, portada, puertos, avisa):
    paginas, pedidas = aparato
    paginas["/"] = portada
    assert web.fingerprint_web_services(IP, puertos).get("luci_port") == avisa
    assert {p[3] for p in pedidas} == {"/"}


# --------------------------------------------------------------------------- #
# Dentro de la ronda: a quién se le pregunta, y una sola vez
# --------------------------------------------------------------------------- #
def _ronda(db, monkeypatch, aparato, *, vendor, puertos, mdns=None):
    from db.repositories import DeviceProfileRepository, DeviceRepository
    fila = DeviceRepository(db).upsert_seen("80:AF:CA:10:20:30", IP, None, vendor, None, False,
                                            seen_at=datetime.now(timezone.utc))
    for descubrir in ("ssdp_discover", "wsd_discover"):
        monkeypatch.setattr(identity, descubrir, lambda: {})
    monkeypatch.setattr(identity, "mdns_discover", lambda: {IP: mdns} if mdns else {})
    monkeypatch.setattr(identity, "netbios_name", lambda ip: None)
    monkeypatch.setattr(identity, "probe_open_ports", lambda ip: list(puertos))
    monkeypatch.setattr(identity, "snmp_system_info", lambda ip: {})
    monkeypatch.setattr(identity, "router_luci", router_luci)       # el de verdad, contra el aparato de mentira
    assert IdentityService(db).refresh()["status"] == "ok"
    extra = [p for p in aparato[1] if p[3] != "/"]
    return extra, DeviceProfileRepository(db).get(fila.device_id)


@pytest.mark.parametrize("vendor, portada, puertos, extra", [
    (CUDY, REDIRIGE, [80, 443], 1), (CUDY, b"<title>x</title>", [80, 443], 1), (None, REDIRIGE, [80, 443], 1),
    ("TP-Link Systems Inc", REDIRIGE, [80], 1),
    ("TP-Link Systems Inc", b"<title>x</title>", [80, 443], 0), (None, b"", [80], 0),
    (CUDY, REDIRIGE, [53], 0),
])
def test_una_peticion_de_mas_como_mucho_y_solo_a_quien_toca(db, monkeypatch, aparato, vendor, portada, puertos, extra):
    aparato[0].update({"/": (200, portada), RUTA_LUCI: (200, ENTRADA_CUDY)})
    pedidas, _ = _ronda(db, monkeypatch, aparato, vendor=vendor, puertos=puertos)
    assert len(pedidas) == extra
    assert all(p == ("GET", IP, puertos[0], "/cgi-bin/luci/", None) for p in pedidas)


def test_un_cudy_que_ensena_su_modelo_sale_con_el(db, monkeypatch, aparato):
    from agent.identity_explain import summary
    aparato[0].update({"/": (200, REDIRIGE), RUTA_LUCI: (403, ENTRADA_CUDY)})
    _, perfil = _ronda(db, monkeypatch, aparato, vendor=CUDY, puertos=[80])
    assert (perfil["detected_type"], perfil["model"], perfil["manufacturer"]) == (*ROUTER[:1], "WR1300 1.0", "Cudy")
    assert summary({"vendor": CUDY}, perfil).startswith("Creemos que es un router")
    assert "luci" not in json.dumps(perfil).lower(), "de la página no se guarda nada más"


# --------------------------------------------------------------------------- #
# La malla de Cudy y las preguntas al revés, por mDNS
# --------------------------------------------------------------------------- #
def _nombre(texto):
    return b"".join(bytes([len(p)]) + p.encode() for p in texto.split(".") if p) + b"\x00"


def _paquete(*registros):
    """Una respuesta mDNS con [(nombre, tipo, datos)]."""
    cuerpo = b"".join(_nombre(n) + struct.pack("!HHIH", t, 1, 120, len(d)) + d for n, t, d in registros)
    return struct.pack("!HHHHHH", 0, 0x8400, 0, len(registros), 0, 0) + cuerpo


def _txt(*cadenas):
    return b"".join(bytes([len(c)]) + c.encode() for c in cadenas)


SERVICIO, INSTANCIA, EQUIPO = "_cmagent._tcp.local", "nodo-uno._cmagent._tcp.local", "nodo-uno.local"
DIRECCION = "02:00:5E:10:20:30"


def _anuncio(*txt, ip=IP):
    return _paquete((SERVICIO, 12, _nombre(INSTANCIA)),
                    (INSTANCIA, 33, struct.pack("!HHH", 0, 0, 1883) + _nombre(EQUIPO)),
                    (INSTANCIA, 16, _txt(*txt)), (EQUIPO, 1, bytes(map(int, ip.split(".")))))


def _descubierto(monkeypatch, paquete, origen=IP):
    monkeypatch.setattr(identity, "_multicast_exchange", lambda *a, **k: [(paquete, (origen, 5353))])
    return identity.mdns_discover()


def _malla(perfil):
    return next((e for e in perfil["evidence"] if e["kind"] == "system"), None)


def _perfil(db, mdns, vendor=CUDY):
    fila = {"id": 1, "mac": "80:AF:CA:10:20:30", "ip": IP, "hostname": None, "vendor": vendor, "device_type": None,
            "custom_name": None}
    return fila, IdentityService(db)._profile(fila, mdns, [], [], None, [], {}, {}, {})


def test_se_pregunta_por_la_malla_en_la_misma_pregunta_de_siempre():
    assert SERVICIO in MDNS_SERVICE_TYPES
    assert len(identity.build_mdns_query(MDNS_SERVICE_TYPES)) < 1400, "sigue cabiendo en un paquete"


@pytest.mark.parametrize("txt, dicho", [
    ((f"rpBA={DIRECCION};version=2.3.4",), "parece el que dirige su malla (versión 2.3.4)"),
    ((f"rpBA={DIRECCION}", "version=2.3.4"), "parece el que dirige su malla (versión 2.3.4)"),
    ((f"rpBA={DIRECCION}",), "parece el que dirige su malla"),
    ((f"version={DIRECCION}",), "parece el que dirige su malla"),
])
def test_el_cudy_que_anuncia_la_malla_se_dice_sin_su_direccion(db, monkeypatch, txt, dicho):
    from agent.identity_explain import fuente_llana
    mdns = _descubierto(monkeypatch, _anuncio(*txt))[IP]
    _, perfil = _perfil(db, mdns)
    dato = _malla(perfil)
    assert dato["value"] == dicho and "cmagent" not in fuente_llana(dato["source"])
    assert all(set(s) <= {"name", "port", "protocol", "properties"} for s in mdns["services"])
    for escrito in (DIRECCION, DIRECCION.replace(":", ""), "rpba"):
        assert escrito.lower() not in json.dumps([mdns, perfil]).lower()


def test_solo_si_lo_anuncia_el_propio_cudy(db, monkeypatch):
    # Otro lo repite por él: no se le apunta a ninguno de los dos.
    mapa = _descubierto(monkeypatch, _anuncio("version=2.3.4"), origen="192.168.50.99")
    assert "cmagent" not in json.dumps([v["services"] for v in mapa.values()])
    # Y si no es un Cudy, no se dice nada de ninguna malla.
    mdns = _descubierto(monkeypatch, _anuncio("version=2.3.4"))[IP]
    assert _malla(_perfil(db, mdns, vendor="TP-Link Systems Inc")[1]) is None
    assert _malla(_perfil(db, mdns, vendor=None)[1]) is None
    assert _malla(_perfil(db, {"services": [], "names": []})[1]) is None, "callar no lo hace un repetidor"


def test_dos_que_la_dirigen_se_ensenan_los_dos(db, monkeypatch):
    for ip in (IP, "192.168.50.31"):
        mdns = _descubierto(monkeypatch, _anuncio("version=2.3.4", ip=ip), origen=ip)[ip]
        assert _malla(_perfil(db, mdns)[1])


def test_el_que_deja_de_dirigirla_no_lo_sigue_diciendo_para_siempre(db, monkeypatch):
    ahora = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)
    fila, perfil = _perfil(db, _descubierto(monkeypatch, _anuncio("version=2.3.4"))[IP])
    for item in perfil["evidence"]:
        item["observed_at"] = ahora.isoformat()
    callado = {"services": [{"name": "_http._tcp.local", "instance": "x"}], "names": []}
    perfil = merge_profiles(perfil, _perfil(db, callado)[1], device=fila, now=ahora + timedelta(minutes=15))
    assert _malla(perfil), "una ronda callado no cambia nada"
    for hora in range(1, 60 * 24, 12):
        perfil = merge_profiles(perfil, _perfil(db, callado)[1], device=fila, now=ahora + timedelta(hours=hora))
    assert not [s for s in perfil["services"] if "cmagent" in s["name"]]
    assert _malla(perfil) is None


@pytest.mark.parametrize("pregunta", ["30.50.168.192.in-addr.arpa", "30.50.168.192.IN-ADDR.ARPA",
                                      "1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.8.e.f.ip6.arpa"])
def test_una_respuesta_de_direccion_no_es_un_servicio(monkeypatch, pregunta):
    """Salía en la ficha como un servicio llamado «7.2.0.192.in-addr.arpa»."""
    mapa = _descubierto(monkeypatch, _paquete((pregunta, 12, _nombre("equipo-ajeno.local"))))
    assert not mapa.get(IP, {}).get("services") and not mapa.get(IP, {}).get("names")
    normal = _descubierto(monkeypatch, _paquete(("_http._tcp.local", 12, _nombre("sala._http._tcp.local"))))
    assert [s["name"] for s in normal[IP]["services"]] == ["_http._tcp.local"]
