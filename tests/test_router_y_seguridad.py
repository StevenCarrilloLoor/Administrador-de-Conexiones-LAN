"""Lo que el router cuenta por UPnP y la revision de seguridad. Router simulado."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent import router_upnp as ru
from agent.router_service import RouterService
from agent.security_review import AceptadosRepository, comprobar_regla, revisar

AHORA = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
ROUTER = "192.168.1.1"
DESC = f"http://{ROUTER}:49152/desc.xml"
WANIP = "urn:schemas-upnp-org:service:WANIPConnection:1"
COMUN = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1"
XML = f"""<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceList><device>
<serviceList><service><serviceType>{COMUN}</serviceType><controlURL>/c/comun</controlURL></service></serviceList>
<deviceList><device><serviceList><service><serviceType>{WANIP}</serviceType><controlURL>/c/ip</controlURL>
</service></serviceList></device></deviceList></device></deviceList></device></root>""".encode()


def puerto(ext, ip, interno, proto="TCP", nombre="", activo="1"):
    return {"NewExternalPort": ext, "NewProtocol": proto, "NewInternalClient": ip, "NewInternalPort": interno,
            "NewPortMappingDescription": nombre, "NewEnabled": activo, "NewLeaseDuration": 0, "NewRemoteHost": ""}


class RouterFalso:
    def __init__(self, puertos=(), ip="8.8.4.4", bytes_=(1000, 100)):
        self.puertos, self.ip, self.bytes, self.pedidos = list(puertos), ip, bytes_, []

    def __call__(self, ip, metodo, url, cuerpo=b"", cabeceras=None, espera=3.0):
        self.pedidos.append((metodo, url))
        if metodo == "GET":
            return 200, XML
        accion = cabeceras["SOAPAction"].strip('"').split("#")[1]
        datos = {"GetExternalIPAddress": lambda: {"NewExternalIPAddress": self.ip},
                 "GetStatusInfo": lambda: {"NewConnectionStatus": "Connected", "NewUptime": 3600},
                 "GetTotalBytesReceived": lambda: {"NewTotalBytesReceived": self.bytes[0]},
                 "GetTotalBytesSent": lambda: {"NewTotalBytesSent": self.bytes[1]},
                 "GetGenericPortMappingEntry": lambda: self._puerto(cuerpo)}[accion]()
        if datos is None:
            # Lo que contesta un router de verdad al acabarse la lista (UPnP 713).
            return 500, (b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
                         b"<detail><UPnPError><errorCode>713</errorCode></UPnPError></detail>"
                         b"</s:Fault></s:Body></s:Envelope>")
        campos = "".join(f"<{k}>{v}</{k}>" for k, v in datos.items())
        return 200, (f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><u:{accion}Response '
                     f'xmlns:u="{WANIP}">{campos}</u:{accion}Response></s:Body></s:Envelope>').encode()

    def _puerto(self, cuerpo):
        i = int(cuerpo.split(b"<NewPortMappingIndex>")[1].split(b"<")[0])
        return self.puertos[i] if i < len(self.puertos) else None


def upnp(falso, urls=(DESC,)):
    return ru.RouterUpnp(pedir=falso, buscar=lambda ip: list(urls))


def test_lee_puertos_ip_y_tiempo_del_router():
    r = upnp(RouterFalso([puerto(3389, "192.168.1.20", 3389, nombre="PC"),
                          puerto(27015, "192.168.1.30", 27015, "UDP", activo="0")])).leer(ROUTER)
    assert r["available"] and r["complete"] and r["external_ip"] == "8.8.4.4" and r["uptime_seconds"] == 3600
    assert [(m["external_port"], m["protocol"], m["internal_ip"], m["enabled"]) for m in r["mappings"]] == [
        (3389, "TCP", "192.168.1.20", True), (27015, "UDP", "192.168.1.30", False)]


def test_router_sin_upnp_no_es_un_router_sin_puertos():
    r = upnp(RouterFalso(), urls=()).leer(ROUTER)
    assert r["available"] is False and r["mappings"] == []


def test_un_router_que_nunca_acaba_la_lista_se_corta_y_se_dice():
    class Infinito(RouterFalso):
        def _puerto(self, cuerpo):
            return puerto(1, "192.168.1.9", 1)
    r = upnp(Infinito()).leer(ROUTER)
    assert len(r["mappings"]) == ru.MAX_PUERTOS and r["complete"] is False


def test_nunca_se_pide_nada_que_no_sea_leer():
    falso = RouterFalso()
    u = upnp(falso)
    with pytest.raises(ValueError):
        u._preguntar(ROUTER, ru.Servicio(WANIP, DESC), "AddPortMapping")
    assert falso.pedidos == []
    assert all(a.startswith("Get") for a in ru.ACCIONES)


@pytest.mark.parametrize("url", ["http://203.0.113.5/x", "https://192.168.1.1/x", "http://192.168.1.77/x",
                                 "http://router.local/x"])
def test_la_peticion_no_sale_a_otra_direccion(url, monkeypatch):
    monkeypatch.setattr(ru.http.client, "HTTPConnection", lambda *a, **k: pytest.fail("no debia conectar"))
    with pytest.raises(ValueError):
        ru._pedir(ROUTER, "GET", url)


def test_un_control_url_que_apunta_fuera_no_se_usa(monkeypatch):
    malo = XML.replace(b"/c/ip", b"http://203.0.113.5/robar")
    monkeypatch.setattr(ru.http.client, "HTTPConnection", lambda *a, **k: pytest.fail("no debia conectar"))

    def pedir(ip, metodo, url, *a, **k):
        return (200, malo) if metodo == "GET" else ru._pedir(ip, metodo, url, *a, **k)
    r = ru.RouterUpnp(pedir=pedir, buscar=lambda ip: [DESC]).leer(ROUTER)
    assert r["external_ip"] is None and r["mappings"] == []


@pytest.mark.parametrize("antes,ahora,seg,espera", [
    (100, 500, 60, 400), (2 ** 32 - 100, 50, 60, 150), (5000, 10, 60, None),
    (2 ** 33, 10, 60, None), (3 * 2 ** 30, 2 ** 31, 1, None)])
def test_avance_del_contador(antes, ahora, seg, espera):
    assert ru.avance(antes, ahora, seg) == espera


@pytest.mark.parametrize("ip,tipo", [("8.8.8.8", "publica"), ("100.64.3.2", "cgnat"), ("192.168.0.2", "privada"),
                                     ("0.0.0.0", None), ("", None), (None, None), ("172.16.0.9", "privada"),
                                     ("172.32.0.9", "publica"), ("203.0.113.9", "publica"), ("169.254.3.4", None)])
def test_tipo_de_ip(ip, tipo):
    assert ru.tipo_de_ip(ip) == tipo


# -- consumo total ------------------------------------------------------------ #
def servicio(db, falso, activo=True, ip=ROUTER):
    reloj = [AHORA]
    s = RouterService(db, router_ip=lambda: ip, activo=lambda: activo, upnp=upnp(falso), now=lambda: reloj[0])
    return s, reloj


def test_consumo_total_y_velocidad_de_ahora(db):
    falso = RouterFalso(bytes_=(0, 0))
    s, reloj = servicio(db, falso)
    for i in range(1, 4):
        s.muestrear()
        reloj[0] += timedelta(seconds=60)
        falso.bytes = (i * 7_500_000, i * 750_000)      # 1 Mb/s de bajada
    s.muestrear()
    c = s.consumo(hours=1, buckets=12)
    assert c["down_bytes"] == 22_500_000 and c["up_bytes"] == 2_250_000
    assert c["now"]["down_mbps"] == 1.0 and c["now"]["up_mbps"] == 0.1
    assert sum(p["down_bytes"] or 0 for p in c["points"]) == 22_500_000
    assert c["points"][0]["down_bytes"] is None          # sin datos no es cero


def test_reinicio_del_router_no_inventa_consumo(db):
    falso = RouterFalso(bytes_=(9_000_000, 9_000))
    s, reloj = servicio(db, falso)
    s.muestrear()
    reloj[0] += timedelta(seconds=60)
    falso.bytes = (100, 100)
    s.muestrear()
    c = s.consumo()
    # Ningun tramo se pudo restar: no se sabe cuanto fue, y eso no es cero.
    assert c["down_bytes"] is None and c["now"] is None and all(p["down_bytes"] is None for p in c["points"])


@pytest.mark.parametrize("pedidos, salen", [(12, 12), (336, 336), (10**7, 336)])
def test_el_numero_de_tramos_tiene_tope(db, pedidos, salen):
    s, _ = servicio(db, RouterFalso())
    r = s.consumo(hours=24, buckets=pedidos)
    assert len(r["points"]) == salen and r["bucket_seconds"] == 24 * 3600 / salen


def test_apagado_no_pregunta_nada(db):
    falso = RouterFalso()
    s, _ = servicio(db, falso, activo=False)
    assert s.muestrear() is None and falso.pedidos == []
    c = s.consumo()
    assert c["enabled"] is False and c["down_bytes"] is None


def test_la_lectura_de_otro_router_no_vale(db):
    ip = [ROUTER]
    s = RouterService(db, router_ip=lambda: ip[0], activo=lambda: True, upnp=upnp(RouterFalso()), now=lambda: AHORA)
    s.leer()
    assert s.ultima["available"]
    ip[0] = "10.0.0.1"
    assert s.ultima is None


# -- revision ------------------------------------------------------------------ #
def fila(i, mac, ip, dias=0, **kw):
    return {"id": i, "mac": mac, "ip": ip, "last_seen": (AHORA - timedelta(days=dias)).isoformat(), "trust": "mio",
            "custom_name": f"Equipo {i}", **kw}


CAM = fila(1, "A4:00:00:00:00:01", "192.168.1.20")


def hacer(filas=(CAM,), perfiles=None, **kw):
    kw.setdefault("por_ip", {f["ip"]: f for f in filas})
    return revisar(list(filas), perfiles or {}, now=AHORA, nombre=lambda f: f["custom_name"] or f["mac"], **kw)


def igd(*puertos, ip="8.8.8.8"):
    return upnp(RouterFalso(puertos, ip=ip)).leer(ROUTER)


def test_telnet_es_grave_y_dice_que_hacer():
    r = hacer(perfiles={1: {"open_ports": [23, 80], "last_identified": "x"}})
    assert [(h["severity"], h["device_id"]) for h in r["findings"]] == [("alta", 1)]
    assert "Telnet" in r["findings"][0]["technical"] and r["findings"][0]["action"]
    assert r["counts"]["alta"] == 1 and r["checked"] == {"devices": 1, "router": None, "wifi": False}


def test_un_equipo_que_ya_no_aparece_no_cuenta():
    assert hacer([fila(1, "A4:00:00:00:00:01", "192.168.1.20", dias=40)], {1: {"open_ports": [23]}})["findings"] == []


def test_puerto_sensible_abierto_a_internet_es_grave_y_nombra_al_equipo():
    r = hacer(igd=igd(puerto(8081, "192.168.1.20", 554, nombre="cam"), puerto(27015, "192.168.1.99", 27015, "UDP")))
    assert [h["severity"] for h in r["findings"]] == ["alta", "media"]
    assert "Equipo 1" in r["findings"][0]["title"] and r["findings"][0]["device_id"] == 1
    assert "192.168.1.99" in r["findings"][1]["title"] and r["findings"][1]["device_id"] is None


def test_un_puerto_desactivado_no_expone_nada():
    r = hacer(igd=igd(puerto(3389, "192.168.1.20", 3389, activo="0")))
    assert [h["key"] for h in r["findings"]] == ["upnp"]


@pytest.mark.parametrize("ip,clave", [("100.70.1.1", "ip:cgnat"), ("192.168.100.2", "ip:privada")])
def test_cgnat_y_doble_router(ip, clave):
    assert clave in {h["key"] for h in hacer(igd=igd(ip=ip))["findings"]}


# Otro router por delante, la red del proveedor, una dirección propia y no saberlo: (gravedad de un puerto sensible, ¿se llega?).
@pytest.mark.parametrize("ip, gravedad, llega, dice, no_dice", [
    ("8.8.8.8", "alta", True, "Desde internet se puede entrar a Equipo 1", "por delante"),
    (None, "alta", True, "Desde internet se puede entrar a Equipo 1", "por delante"),
    ("192.168.100.2", "media", None, "El router deja pasar a Equipo 1", "Desde internet se puede"),
    ("100.70.1.1", "media", None, "El router deja pasar a Equipo 1", "otro router por delante")])
def test_con_otro_router_por_delante_no_se_afirma_que_se_entra_desde_internet(ip, gravedad, llega, dice, no_dice):
    """Decía en rojo «desde internet se puede entrar» y, al lado, que hay otro router delante: solo se llega si ese también
    lo deja pasar, y eso desde aquí no se ve."""
    leido = igd(puerto(8081, "192.168.1.20", 554), ip=ip or "")
    r = next(h for h in hacer(igd=leido)["findings"] if h["key"].startswith("internet:") or h["rule"])
    assert (r["severity"], r["internet"]) == (gravedad, llega)
    assert dice in r["title"] and no_dice not in r["title"] + r["text"]
    if llega is None:
        assert "desde internet" in r["text"]
    sigue = comprobar_regla(r["key"], leido, quien="Equipo 1", now=AHORA)
    assert sigue["fixed"] is False and sigue["text"].startswith("Desde internet" if llega else "El router sigue dejando pasar")
    vieja = hacer(igd={**leido, "failed_at": AHORA.isoformat()})["findings"][0]
    assert vieja["title"].startswith("Desde internet se podía" if llega else "El router dejaba pasar")


def test_un_puerto_de_juego_con_otro_router_por_delante_sigue_diciendo_para_que_es():
    r = hacer(igd=igd(puerto(27015, "192.168.1.20", 27015), ip="192.168.100.2"))["findings"][0]
    assert r["severity"] == "baja" and "Los juegos" in r["text"] and "Si no reconoces" in r["action"]


def test_un_telnet_abierto_en_casa_no_baja_de_gravedad_por_tener_otro_router_delante():
    """La regla baja un escalón; si sustituyera al hallazgo del puerto, se llevaría con ella lo grave de verdad."""
    perfiles = {1: {"open_ports": [23], "last_identified": "x"}}
    hallazgos = hacer(perfiles=perfiles, igd=igd(puerto(23, "192.168.1.20", 23), ip="192.168.100.2"))["findings"]
    assert [(h["severity"], h["internet"]) for h in hallazgos if h["device_id"] == 1] == [("alta", None), ("media", None)]
    solo = hacer(perfiles=perfiles, igd=igd(puerto(23, "192.168.1.20", 23)))["findings"]
    assert [(h["severity"], h["internet"]) for h in solo] == [("alta", True)], "sin otro delante, una sola vez"


def test_dar_por_bueno_uno_no_acepta_los_demas(db):
    perfiles = {1: {"open_ports": [23]}, 2: {"open_ports": [23]}}
    filas = [CAM, fila(2, "A4:00:00:00:00:02", "192.168.1.21")]
    repo = AceptadosRepository(db)
    repo.aceptar(hacer(filas, perfiles)["findings"][0]["key"], AHORA)
    r = hacer(filas, perfiles, aceptados=repo.todos())
    assert len(r["findings"]) == 1 and len(r["accepted"]) == 1 and r["counts"]["alta"] == 1
    assert repo.quitar(r["accepted"][0]["key"]) and not repo.quitar("nada")


def test_equipos_sin_revisar_y_desconocido_que_sigue_entrando():
    r = hacer([fila(1, "A4:00:00:00:00:01", "192.168.1.20", trust=None, custom_name=None),
               fila(2, "A4:00:00:00:00:02", "192.168.1.21", trust="desconocido")])
    assert {h["key"] for h in r["findings"]} == {"sin_revisar", "desconocido:A4:00:00:00:00:02"}


def test_dar_por_buenos_a_los_que_faltan_no_tapa_al_que_llega_despues():
    """Se aceptó con los que había; un intruso que entra luego es justo lo que ese aviso busca."""
    hace = lambda h: (AHORA - timedelta(hours=h)).isoformat()  # noqa: E731
    viejo = fila(1, "A4:00:00:00:00:01", "192.168.1.20", trust=None, custom_name=None, first_seen=hace(50))
    nuevo = fila(2, "A4:00:00:00:00:02", "192.168.1.21", trust=None, custom_name=None, first_seen=hace(1))
    r = hacer([viejo], aceptados={"sin_revisar": hace(5)})
    assert r["findings"] == [] and [h["key"] for h in r["accepted"]] == ["sin_revisar"]
    r = hacer([viejo, nuevo], aceptados={"sin_revisar": hace(5)})
    assert [h["key"] for h in r["findings"]] == ["sin_revisar"] and r["accepted"] == []
    # Vuelto a aceptar con los dos delante, se calla otra vez. Una fecha que falta no lo despierta.
    assert hacer([viejo, nuevo], aceptados={"sin_revisar": hace(0)})["findings"] == []
    assert hacer([{**viejo, "first_seen": None}], aceptados={"sin_revisar": hace(5)})["findings"] == []


def test_los_puertos_de_la_revision_se_sondean_de_verdad():
    """Una comprobacion de un puerto que nadie prueba siempre saldria limpia."""
    from agent.identity_service import COMMON_PORTS
    from agent.security_review import PUERTOS
    assert set(PUERTOS) <= set(COMMON_PORTS)
