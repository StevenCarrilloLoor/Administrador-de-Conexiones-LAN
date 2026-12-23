"""Perfeccionamiento de la identificacion: robustez de red, eficiencia y potencia.

Ninguna prueba emite paquetes: sockets, HTTP y multicast se sustituyen por
dobles. Los casos se inspiran en la captura real (NVR y camaras Dahua, malla
Cudy M1300, TV Konka, PC con dos tarjetas), sin MAC completas reales.
"""
from __future__ import annotations

import socket
import threading
import time
from datetime import datetime, timezone

import pytest

import agent.http_fingerprint as web
import agent.identity_service as identity
from agent.identity_service import IdentityService
from db.repositories import DeviceProfileRepository, DeviceRepository


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    """Cualquier intento de abrir un socket real hace fallar la prueba."""
    def prohibido(*args, **kwargs):
        raise AssertionError("la prueba intento abrir un socket real")

    monkeypatch.setattr(identity, "_udp_socket", prohibido)
    monkeypatch.setattr(identity, "_unicast_socket", prohibido)
    monkeypatch.setattr(identity, "_multicast_interfaces", lambda: ())
    identity.clear_upnp_cache()
    yield
    identity.clear_upnp_cache()


# --------------------------------------------------------------------------- #
# HTTP acotado
# --------------------------------------------------------------------------- #
class _Respuesta:
    def __init__(self, body: bytes, status: int = 200, goteo: float = 0.0):
        self._body = body
        self.status = status
        self._goteo = goteo

    def getheaders(self):
        return [("Server", "Webs"), ("Set-Cookie", "secreto=1"),
                ("Content-Type", "text/html")]

    def read1(self, size):
        if self._goteo:
            time.sleep(self._goteo)
            size = 1
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk


def test_probe_http_no_envia_range_que_rompia_a_dahua(monkeypatch):
    enviados = {}

    class Conexion:
        def __init__(self, ip, port, timeout=None, **kwargs):
            self.sock = None

        def request(self, method, path, headers=None):
            enviados.update(headers or {})

        def getresponse(self):
            return _Respuesta(b"<title>WEB SERVICE</title>")

        def close(self):
            pass

    monkeypatch.setattr(web.http.client, "HTTPConnection", Conexion)
    result = web._probe_http("192.168.0.102", 80, 0.5)
    # Las camaras/NVR Dahua contestaban 416 a "Range: bytes=0-32767".
    assert "Range" not in enviados
    assert result["metadata"]["status"] == 200
    assert result["metadata"]["title"] == "WEB SERVICE"


def test_read_bounded_respeta_limite_y_plazo():
    assert web.read_bounded(_Respuesta(b"x" * 100), 10, time.monotonic() + 5) == b"x" * 11
    lento = _Respuesta(b"y" * 1000, goteo=0.02)
    inicio = time.monotonic()
    parcial = web.read_bounded(lento, 1000, time.monotonic() + 0.1)
    assert time.monotonic() - inicio < 0.5
    assert 0 < len(parcial) < 1000


def test_hard_deadline_corta_un_socket_bloqueado():
    cortado = threading.Event()

    class Sock:
        def shutdown(self, how):
            assert how == socket.SHUT_RDWR
            cortado.set()

    class Conexion:
        sock = Sock()

    with web.HardDeadline(Conexion(), 0.05) as guard:
        assert cortado.wait(2.0)
    assert guard.fired is True
    with web.HardDeadline(Conexion(), 5.0) as rapido:
        pass
    assert rapido.fired is False


def test_huella_web_tolera_un_fallo_inesperado_en_un_puerto(monkeypatch):
    def probe(ip, port, timeout):
        if port == 80:
            raise RuntimeError("firmware imprevisto")
        return {"metadata": {"status": 200, "server": "Microsoft-IIS/10.0",
                             "title": "IIS Windows Server"}, "body": b"", "tls": {}}

    monkeypatch.setattr(web, "_probe_http", probe)
    result = web.fingerprint_web_services("192.168.0.100", [80, 443])
    assert [item["port"] for item in result["services"]] == [443]


def test_probe_one_conserva_netbios_y_puertos_si_falla_la_huella_web(monkeypatch):
    monkeypatch.setattr(identity, "netbios_name", lambda ip: "RECEPCIONPC")
    monkeypatch.setattr(identity, "probe_open_ports", lambda ip: [80, 443])
    monkeypatch.setattr(identity, "snmp_system_info", lambda ip: {})

    def roto(ip, ports):
        raise RuntimeError("fallo imprevisto")

    monkeypatch.setattr(identity, "fingerprint_web_services", roto)
    assert IdentityService._probe_one("192.168.0.100") == (
        "RECEPCIONPC", [80, 443], {}, {},
    )


# --------------------------------------------------------------------------- #
# Descripcion UPnP: sin DNS, con plazo total y con cache
# --------------------------------------------------------------------------- #
def test_descripcion_upnp_rechaza_nombres_de_host_sin_resolver_dns(monkeypatch):
    def dns(*args, **kwargs):
        raise AssertionError("no debe resolverse ningun nombre por DNS")

    monkeypatch.setattr(identity.socket, "getaddrinfo", dns)
    assert identity._fetch_local_description(
        "http://camara.example.com/desc.xml", "192.168.0.102") == {}
    # IP literal distinta de la que respondio: tampoco.
    assert identity._fetch_local_description(
        "http://192.168.0.1/desc.xml", "192.168.0.102") == {}
    # Puerto imposible en la URL: se descarta sin excepcion.
    assert identity._fetch_local_description(
        "http://192.168.0.102:99999/desc.xml", "192.168.0.102") == {}


def test_descripcion_upnp_valida_con_ip_literal(monkeypatch):
    xml = (b'<root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
           b"<friendlyName>M1300</friendlyName><manufacturer>Cudy</manufacturer>"
           b"<modelName>M1300</modelName></device></root>")
    cabeceras = {}

    class Conexion:
        def __init__(self, ip, port, timeout=None, **kwargs):
            self.sock = None
            cabeceras["destino"] = (ip, port)

        def request(self, method, path, headers=None):
            cabeceras.update(headers or {})

        def getresponse(self):
            return _Respuesta(xml)

        def close(self):
            pass

    monkeypatch.setattr(identity.http.client, "HTTPConnection", Conexion)
    result = identity._fetch_local_description(
        "http://10.1.1.1:5000/rootDesc.xml", "10.1.1.1")
    assert result == {"friendly_name": "M1300", "manufacturer": "Cudy", "model": "M1300"}
    assert cabeceras["destino"] == ("10.1.1.1", 5000)
    assert cabeceras["Host"] == "10.1.1.1:5000"


def _respuesta_ssdp(ip: str, uuid: str) -> tuple[bytes, tuple]:
    payload = (
        "HTTP/1.1 200 OK\r\n"
        f"LOCATION: http://{ip}:49152/desc.xml\r\n"
        f"USN: uuid:{uuid}::upnp:rootdevice\r\n"
        "ST: upnp:rootdevice\r\nSERVER: Linux UPnP/1.0\r\n\r\n"
    ).encode()
    return payload, (ip, 1900)


def test_ssdp_describe_todos_los_equipos_en_paralelo_y_cachea(monkeypatch):
    respuestas = [_respuesta_ssdp(f"192.168.0.{10 + i}", f"dev-{i}") for i in range(10)]
    # Un mismo equipo responde varias veces (una por tipo de servicio).
    respuestas.append(_respuesta_ssdp("192.168.0.10", "dev-0"))
    monkeypatch.setattr(identity, "_multicast_exchange",
                        lambda payloads, group, timeout, ttl=None: list(respuestas))
    descargas = []
    # El paralelismo se comprueba por CONCURRENCIA observada, no por reloj: antes
    # se medía `transcurrido < 0.4`, que bajo la suite entera (contención de CPU)
    # daba falsos fallos (0,57 s con las descargas casi en serie) aunque el pool
    # sí paralelizara. Ahora se cuenta cuántas descargas están en vuelo a la vez:
    # si de verdad van en paralelo, el máximo pasa de 1. Es determinista (no
    # depende del reloj real) y comprueba la misma propiedad con más fuerza.
    candado = threading.Lock()
    estado = {"en_vuelo": 0, "max": 0}

    def describir(location, ip, *args, **kwargs):
        with candado:
            descargas.append(ip)
            estado["en_vuelo"] += 1
            estado["max"] = max(estado["max"], estado["en_vuelo"])
        time.sleep(0.05)
        with candado:
            estado["en_vuelo"] -= 1
        return {"manufacturer": "Dahua", "model": "DH-IPC-HFW1239S1-LED-S5"}

    monkeypatch.setattr(identity, "_fetch_local_description", describir)
    result = identity.ssdp_discover()
    assert len(result) == 10
    assert all(items[0]["model"] == "DH-IPC-HFW1239S1-LED-S5" for items in result.values())
    assert sorted(descargas) == sorted(f"192.168.0.{10 + i}" for i in range(10))
    assert estado["max"] >= 2, "las descripciones deben solaparse (pool), no ir en serie"
    # Segunda ronda: la descripcion es estatica y sale de la cache.
    descargas.clear()
    identity.ssdp_discover()
    assert descargas == []


def test_cache_upnp_no_mezcla_equipos_que_heredan_la_ip(monkeypatch):
    llamadas = []

    def describir(location, ip, *args, **kwargs):
        llamadas.append(ip)
        return {"model": f"modelo-{len(llamadas)}"}

    monkeypatch.setattr(identity, "_fetch_local_description", describir)
    primero = identity._describe_cached("192.168.0.20", "http://192.168.0.20/d.xml",
                                        "uuid:a::upnp:rootdevice")
    otro = identity._describe_cached("192.168.0.20", "http://192.168.0.20/d.xml",
                                     "uuid:b::upnp:rootdevice")
    repetido = identity._describe_cached("192.168.0.20", "http://192.168.0.20/d.xml",
                                         "uuid:a::urn:schemas-upnp-org:device:Basic:1")
    assert primero != otro
    assert repetido == primero
    assert len(llamadas) == 2


# --------------------------------------------------------------------------- #
# Multicast por cada interfaz
# --------------------------------------------------------------------------- #
class _SocketFalso:
    creados: list["_SocketFalso"] = []

    def __init__(self, respuestas=None):
        self.opciones = {}
        self.enviados = []
        self.local = None
        self.cerrado = False
        self.respuestas = list(respuestas or [])
        _SocketFalso.creados.append(self)

    def bind(self, address):
        self.local = address

    def setsockopt(self, level, option, value):
        self.opciones[option] = value

    def sendto(self, payload, group):
        self.enviados.append((payload, group))

    def recvfrom(self, size):
        if not self.respuestas:
            raise ConnectionResetError("ICMP previo")
        return self.respuestas.pop(0)

    def close(self):
        self.cerrado = True


def test_multicast_sale_por_cada_interfaz_y_une_respuestas(monkeypatch):
    _SocketFalso.creados = []
    por_interfaz = {
        "192.168.0.104": [(b"camara", ("192.168.0.102", 3702))],
        "10.1.1.150": [(b"nvr", ("10.1.1.172", 3702))],
    }
    pendientes = list(por_interfaz)

    def fabrica():
        return _SocketFalso(por_interfaz[pendientes.pop(0)])

    monkeypatch.setattr(identity, "_multicast_interfaces",
                        lambda: ("192.168.0.104", "10.1.1.150"))
    monkeypatch.setattr(identity, "_udp_socket", fabrica)
    monkeypatch.setattr(identity, "_wait_readable",
                        lambda socks, timeout: [s for s in socks if s.respuestas])

    respuestas = identity._multicast_exchange([b"probe"], identity.WSD_GROUP, 0.2, ttl=2)
    assert sorted(payload for payload, _ in respuestas) == [b"camara", b"nvr"]
    creados = _SocketFalso.creados
    assert [s.local for s in creados] == [("192.168.0.104", 0), ("10.1.1.150", 0)]
    assert [s.opciones[socket.IP_MULTICAST_IF] for s in creados] == [
        socket.inet_aton("192.168.0.104"), socket.inet_aton("10.1.1.150"),
    ]
    assert all(s.opciones[socket.IP_MULTICAST_TTL] == 2 for s in creados)
    assert all(s.enviados == [(b"probe", identity.WSD_GROUP)] for s in creados)
    assert all(s.cerrado for s in creados)


def test_multicast_sin_interfaces_conocidas_usa_un_socket_por_defecto(monkeypatch):
    _SocketFalso.creados = []
    monkeypatch.setattr(identity, "_udp_socket", lambda: _SocketFalso())
    monkeypatch.setattr(identity, "_wait_readable", lambda socks, timeout: [])
    assert identity._multicast_exchange([b"q"], identity.MDNS_GROUP, 0.05) == []
    assert len(_SocketFalso.creados) == 1
    assert _SocketFalso.creados[0].local is None
    assert _SocketFalso.creados[0].cerrado


def test_multicast_interfaz_rota_no_impide_las_demas(monkeypatch):
    _SocketFalso.creados = []

    class Roto(_SocketFalso):
        def bind(self, address):
            raise OSError("adaptador desconectado")

    fabricas = [Roto, lambda: _SocketFalso([(b"ok", ("192.168.0.1", 1900))])]
    monkeypatch.setattr(identity, "_multicast_interfaces",
                        lambda: ("169.254.1.1", "192.168.0.104"))
    monkeypatch.setattr(identity, "_udp_socket", lambda: fabricas.pop(0)())
    monkeypatch.setattr(identity, "_wait_readable",
                        lambda socks, timeout: [s for s in socks if s.respuestas])
    respuestas = identity._multicast_exchange([b"q"], identity.SSDP_GROUP, 0.1)
    assert respuestas == [(b"ok", ("192.168.0.1", 1900))]
    assert all(s.cerrado for s in _SocketFalso.creados)


def test_mdns_descarta_solo_el_anuncio_malformado(monkeypatch):
    nombre = identity._encode_dns_name("m1300.local")
    import struct
    valido = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0)
    valido += nombre + struct.pack("!HHIH", 1, 1, 120, 4) + bytes([10, 1, 1, 121])
    monkeypatch.setattr(identity, "_multicast_exchange", lambda *a, **k: [
        (b"basura", ("10.1.1.50", 5353)),
        (valido, ("10.1.1.121", 5353)),
    ])
    original = identity._process_mdns_packet

    def proceso(payload, *args):
        if payload == b"basura":
            raise ValueError("paquete roto")
        return original(payload, *args)

    monkeypatch.setattr(identity, "_process_mdns_packet", proceso)
    result = identity.mdns_discover()
    assert result["10.1.1.121"]["names"] == ["m1300"]


# --------------------------------------------------------------------------- #
# Router: parseo lineal y cache de fallos corta
# --------------------------------------------------------------------------- #
def test_parseo_de_clientes_del_router_es_lineal_ante_basura():
    from agent.router_integration import parse_huawei_user_devices
    fila = ('new USERDevice("InternetGatewayDevice.LANDevice.1.Hosts.Host.1",'
            '"192.168.100.139","aa-bb-cc-00-00-01","WiFi","SSID1","Online","DHCP",'
            '"01:20:30","EQUIPO-1","1","0","Phone","Alias","Smartphone","3600");')
    basura = (" new XUser((" + "x" * 50) * 15000  # ~0,9 MB sin cerrar
    inicio = time.monotonic()
    filas = parse_huawei_user_devices(basura + " " * 20000 + fila)
    # Antes: ~178 s de CPU para este tamano. Ahora debe ser inmediato y la fila
    # valida situada despues de la basura se sigue leyendo.
    assert time.monotonic() - inicio < 3.0
    assert [item["hostname"] for item in filas] == ["EQUIPO-1"]


def test_router_monitor_recuerda_poco_un_fallo(monkeypatch):
    import agent.network_insights as insights
    llamadas = []

    def inspeccion(self):
        llamadas.append(1)
        return {"status": "unavailable", "reason": "sin gateway"}

    monkeypatch.setattr(insights.RouterMonitor, "_inspect", inspeccion)
    monitor = insights.RouterMonitor()
    monitor.status()
    monitor.status()
    assert len(llamadas) == 1  # dentro del plazo corto, cacheado
    monitor._cached_at -= insights.RouterMonitor.FAILURE_TTL + 1
    monitor.status()
    assert len(llamadas) == 2  # un fallo no se arrastra 5 minutos
    monitor._cached = {"status": "detected"}
    monitor._cached_at = time.monotonic() - insights.RouterMonitor.FAILURE_TTL - 1
    assert monitor.status()["status"] == "detected"
    assert len(llamadas) == 2  # un exito se conserva su TTL largo


# --------------------------------------------------------------------------- #
# Escritura por lotes
# --------------------------------------------------------------------------- #
def test_store_profiles_equivale_al_upsert_del_repositorio(db):
    repo = DeviceRepository(db)
    a = repo.upsert_seen("AA:BB:CC:00:01:01", "192.168.0.1", None, None, None, False)
    b = repo.upsert_seen("AA:BB:CC:00:01:02", "192.168.0.2", None, None, None, False)
    when = datetime(2026, 8, 1, 22, 23, tzinfo=timezone.utc)
    perfil = {
        "detected_name": "Cámara Patio", "manufacturer": "Dahua",
        "model": "DH-IPC-HFW1239S1-LED-S5", "detected_type": "Camara IP",
        "confidence": 140, "evidence": [{"kind": "model", "value": "x"}],
        "services": [{"name": "HTTP", "port": 80}], "open_ports": [80, 554],
    }
    profiles = DeviceProfileRepository(db)
    profiles.upsert(a.device_id, **perfil, identified_at=when)
    assert identity.store_profiles(db, [(b.device_id, perfil)], when) == 1
    esperado, obtenido = profiles.get(a.device_id), profiles.get(b.device_id)
    esperado.pop("device_id"), obtenido.pop("device_id")
    assert obtenido == esperado
    assert obtenido["confidence"] == 100
    assert identity.store_profiles(db, [], when) == 0


# --------------------------------------------------------------------------- #
# Fabricantes: marca y tipo por palabra, no por subcadena
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("razon_social, marca", [
    # Fabricantes presentes en la captura real.
    ("Zhejiang Dahua Technology Co., Ltd.", "Dahua"),
    ("Hangzhou Hikvision Digital Technology Co.,Ltd.", "Hikvision"),
    ("Shenzhen Cudy Technology Co., Ltd.", "Cudy"),
    ("Tuya Smart Inc.", "Tuya"),
    ("HUAWEI TECHNOLOGIES CO.,LTD", "Huawei"),
    ("TP-Link Corporation Limited", "TP-Link"),
    ("ASUSTek COMPUTER INC.", "ASUS"),
    ("KONKA", "Konka"),
    ("Sur-Gard Security", "Sur-Gard"),
    ("Hui Zhou Gaoshengda Technology Co.,LTD", "Gaoshengda"),
    ("Apple, Inc.", "Apple"),
    ("Lumi United Technology Co., Ltd", "Lumi (Aqara)"),
    # Falsos positivos de la busqueda por subcadena (registro IEEE real).
    ("Vivotek, Inc.", "Vivotek"),
    ("Phicomm (Shanghai) Co., Ltd.", "Phicomm"),
    ("LenovoEMC Products USA, LLC", "Lenovo"),
])
def test_short_vendor_cubre_los_fabricantes_reales(razon_social, marca):
    from agent.oui import short_vendor
    assert short_vendor(razon_social) == marca


@pytest.mark.parametrize("razon_social, prohibida", [
    ("Beijing Wanwei Intelligent Technology Co., Ltd.", "Intel"),
    ("Pegasus Technologies Inc.", "ASUS"),
    ("Aztech Electronics Pte Ltd", "ZTE"),
    ("Advanced Illumination", "Lumi (Aqara)"),
    ("Digitron da Amazonia S/A", "Amazon"),
    ("Apacer Technology Inc.", "Acer"),
])
def test_short_vendor_no_confunde_palabras_que_contienen_una_marca(razon_social, prohibida):
    from agent.oui import short_vendor
    assert short_vendor(razon_social) != prohibida


def test_contains_word_limites():
    from agent.oui import contains_word
    assert contains_word("tp-link technologies", "tp-link")
    assert contains_word("apple, inc.", "apple")
    assert not contains_word("intelligent systems", "intel")
    assert contains_word("intelligent intel corp", "intel")  # segunda aparicion
    assert not contains_word("", "intel")


@pytest.mark.parametrize("fabricante, tipo", [
    ("Shenzhen Cudy Technology Co., Ltd.", "Red (router/AP Cudy)"),
    ("Sur-Gard Security", "Seguridad (comunicador de alarma)"),
    ("Konka Group Co., Ltd.", "TV / movil (Konka)"),
    ("Sony Interactive Entertainment Inc.", "Consola (PlayStation)"),
    ("Hui Zhou Gaoshengda Technology Co.,LTD", "Equipo con modulo Wi-Fi (Gaoshengda)"),
    ("Shenzhen iComm Semiconductor CO.,LTD", "IoT / TV box (chip Wi-Fi iComm)"),
    ("Zhejiang Dahua Technology Co., Ltd.", "Camara IP"),
    ("Tuya Smart Inc.", "IoT (smart home)"),
    # Antes: "Camara / Timbre" por la subcadena "ring" y "PC / laptop" por "intel".
    ("Banner Engineering", None),
    ("Armstrong Monitoring Corp", None),
    ("Arounds Intelligent Equipment Co., Ltd.", None),
])
def test_infer_device_type_por_fabricante(fabricante, tipo):
    from agent.device_type import infer_device_type
    assert infer_device_type(fabricante, None) == tipo


def test_infer_device_type_por_hostname_corto():
    from agent.device_type import infer_device_type
    # El NVR Dahua de la captura se anunciaba por DNS como "NVR.lan".
    assert infer_device_type("Zhejiang Dahua Technology Co., Ltd.", "NVR.lan") == "Grabador NVR"
    assert infer_device_type(None, "SamsungTV") == "TV / Streaming"
    assert infer_device_type(None, "tv-sala") == "TV / Streaming"
    # "tv" o "nvr" metidos dentro de una palabra no son pistas.
    assert infer_device_type(None, "atvx1") is None
    assert infer_device_type(None, "envrx") is None


# --------------------------------------------------------------------------- #
# Clasificacion: nombre util, familia del modelo y fusion coherente
# --------------------------------------------------------------------------- #
_ONVIF = ["dn:NetworkVideoTransmitter", "tds:Device"]


def _fila(**kwargs):
    base = {"id": 1, "mac": "E4:24:6C:00:00:50", "ip": "10.1.1.172", "hostname": None,
            "vendor": "Zhejiang Dahua Technology Co., Ltd.", "device_type": "Camara IP",
            "custom_name": None}
    base.update(kwargs)
    return base


def test_el_modelo_del_nvr_afina_el_tipo_y_la_marca_no_es_nombre(db):
    """Caso real del dispositivo 50: WS-Discovery decia nombre "Dahua"."""
    service = IdentityService(db)
    perfil = service._profile(
        _fila(hostname="NVR.lan"), {}, [],
        [{"name": "Dahua", "hardware": "DHI-NVR2108HS-I2", "types": _ONVIF}],
        None, [80, 554], {},
    )
    assert perfil["detected_type"] == "Grabador NVR"
    assert perfil["detected_name"] is None  # ni la marca ni "NVR" identifican
    assert perfil["model"] == "DHI-NVR2108HS-I2"
    tipo = next(item for item in perfil["evidence"] if item["kind"] == "type")
    assert tipo["source"] == "Familia del modelo" and tipo["confidence"] == 97


def test_camara_comun_conserva_onvif_y_un_nombre_real_se_mantiene(db):
    perfil = IdentityService(db)._profile(
        _fila(ip="192.168.0.110"), {}, [],
        [{"name": "Camara Patio", "hardware": "DH-IPC-HFW1239S1-LED-S5", "types": _ONVIF}],
        None, [80, 554], {},
    )
    assert perfil["detected_type"] == "Camara IP / ONVIF"
    assert perfil["detected_name"] == "Camara Patio"


@pytest.mark.parametrize("modelo, contexto, esperado", [
    ("DHI-NVR2108HS-I2", "", "Grabador NVR"),
    ("XVR5108HS-I3", "", "Grabador DVR/XVR"),
    ("DHI-VTO2111D-P-S3", "", "Videoportero (exterior)"),
    ("DHI-VTH5221D", "", "Videoportero (monitor interior)"),
    ("DH-SD22A204TN-GNI-W", "", "Camara IP PTZ"),
    ("DS-7608NI-K2", "Hikvision", "Grabador NVR"),
    ("DS-7208HQHI-K1", "", "Grabador DVR/XVR"),
    ("DS-2DE4225IW-DE", "", "Camara IP PTZ"),
    ("DS-KV6113-WPE1", "", "Videoportero (exterior)"),
    ("DS-KH6320-WTE1", "", "Videoportero (monitor interior)"),
    # Una camara normal no se "afina": ya lo dice ONVIF.
    ("DH-IPC-HFW1239S1-LED-S5", "Dahua", None),
    ("DS-2CD2043G0-I", "", None),
    # Sin contexto de videovigilancia, "SD"/"VTO" no significan nada.
    ("XR-SD500", "Netgear", None),
    ("EC220-G5", "TP-Link", None),
    (None, "Dahua", None),
])
def test_familia_del_modelo(modelo, contexto, esperado):
    assert identity.type_from_model(modelo, contexto)[0] == esperado


@pytest.mark.parametrize("nombre, fabricante, modelo, util", [
    ("Dahua", "Zhejiang Dahua Technology Co., Ltd", "DHI-NVR2108HS-I2", False),
    ("TP-LINK", None, None, False),
    ("M1300", "Cudy", "M1300", False),
    ("DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J", "Dahua", "DH-SD22A204TN-GNI-W", False),
    ("80afcad00384@m1300", "Cudy", "M1300", False),
    ("1A00BC1DEF2GH3J", None, None, False),
    ("NVR", "Dahua", None, False),
    ("host.docker.internal", None, None, False),
    ("Sala de estar", "KONKA", "TEKNO U4K Google TV", True),
    ("MARINA_LEGION", None, None, True),
    ("RECEPCIONPC", None, None, True),
    ("EC220-G5 AC1300 MU-MIMO Wi-Fi Router", "TP-Link", "EC220-G5", True),
    ("Huawei P30 de Ana", "Huawei", None, True),
])
def test_nombre_informativo(nombre, fabricante, modelo, util):
    assert identity.informative_name(nombre, manufacturers=(fabricante,), model=modelo) is util


def test_el_dominio_local_no_forma_parte_del_nombre(db):
    perfil = IdentityService(db)._profile(
        _fila(hostname="MARINA_LEGION.lan", vendor=None, device_type=None),
        {}, [], [], None, [139, 445], {},
    )
    assert perfil["detected_name"] == "MARINA_LEGION"
    assert perfil["detected_type"] == "PC / Servidor Windows"


@pytest.mark.parametrize("texto, esperado", [
    ("Panasonic Viera", None),           # antes: "NAS / Servidor"
    ("MyNAS", "NAS / Servidor"),
    ("DiskStation DS920+", "NAS / Servidor"),
    ("EchoStar receiver", None),         # antes: "IoT / Amazon Echo"
    ("Amazon Echo Dot", "IoT / Amazon Echo"),
    ("Telefono X", "Movil"),
    ("TELEVISOR DESCONOCIDO", "TV / Streaming"),
    ("Grandstream IP Phone", "Telefono IP (VoIP)"),
    ("Dahua NVR", "Grabador NVR"),
])
def test_pistas_de_texto_por_palabra(texto, esperado):
    assert identity._type_from_text(texto)[0] == esperado


def test_servicios_smb_solo_no_es_windows_y_9100_es_probable():
    assert identity._type_from_services([], [445])[0] == "Computadora / Servidor"
    assert identity._type_from_services([], [139, 445])[0] == "PC / Servidor Windows"
    assert identity._type_from_services([], [3389])[0] == "PC / Servidor Windows"
    label, score = identity._type_from_services([], [9100])
    assert label == "Impresora (probable)" and score < 70
    assert identity._type_from_services([], [631])[0] == "Impresora"


def test_nombre_generico_del_usuario_rellena_sin_pisar_evidencia_concreta(db):
    service = IdentityService(db)
    solo_nombre = service._profile(
        _fila(vendor="MAC aleatoria / localmente administrada", device_type=None,
              custom_name="Telefono X"), {}, [], [], None, [], {},
    )
    assert solo_nombre["detected_type"] == "Movil"
    con_puerto_apple = service._profile(
        _fila(vendor="MAC aleatoria / localmente administrada", device_type=None,
              custom_name="Telefono X"), {}, [], [], None, [62078], {},
    )
    assert con_puerto_apple["detected_type"] == "Apple (iPhone/iPad probable)"
    consola = service._profile(
        _fila(vendor="Sony Interactive Entertainment Inc.", device_type="Sony (consola/TV)",
              custom_name="Consola?"), {}, [], [], None, [], {},
    )
    assert consola["detected_type"] == "Consola (PlayStation)"
    concreto = service._profile(
        _fila(vendor=None, device_type=None, custom_name="IPHONE MARINA"),
        {}, [], [], None, [], {},
    )
    assert concreto["detected_type"] == "Apple (iPhone)"
    assert next(e for e in concreto["evidence"] if e["kind"] == "type")["confidence"] == 94


def test_fabricante_visto_en_la_web_da_tipo_a_una_mac_privada(db):
    perfil = IdentityService(db)._profile(
        _fila(vendor="MAC aleatoria / localmente administrada", device_type=None),
        {}, [], [], None, [80], {},
        {"observations": [{"kind": "manufacturer", "value": "TP-Link",
                           "source": "HTTP 80", "confidence": 88}]},
    )
    assert perfil["detected_type"] == "Red (router/AP TP-Link)"
    tipo = next(e for e in perfil["evidence"] if e["kind"] == "type")
    assert tipo["source"] == "Fabricante (HTTP 80)" and tipo["confidence"] == 60


def test_fusion_descarta_nombre_marca_previo_y_afina_tipo_con_el_modelo():
    previo = {
        "detected_name": "Dahua", "manufacturer": "Zhejiang Dahua Technology Co., Ltd",
        "model": "DHI-NVR2108HS-I2", "detected_type": "Camara IP / ONVIF",
        "evidence": [
            {"kind": "name", "source": "WS-Discovery/ONVIF", "value": "Dahua",
             "confidence": 92, "observed_at": "2026-08-01T22:23:11+00:00"},
            {"kind": "model", "source": "WS-Discovery/ONVIF", "value": "DHI-NVR2108HS-I2",
             "confidence": 93, "observed_at": "2026-08-01T22:23:11+00:00"},
            {"kind": "type", "source": "WS-Discovery/ONVIF", "value": "Camara IP / ONVIF",
             "confidence": 96, "observed_at": "2026-08-01T22:23:11+00:00"},
            # Un sitio de verdad: «country China», lo que decía antes esta prueba, es de fábrica y ya no se guarda.
            {"kind": "location", "source": "WS-Discovery/ONVIF", "value": "floor 2",
             "confidence": 72},
        ],
        "services": [{"name": "Video RTSP", "port": 554, "protocol": "tcp"}],
    }
    # Ronda en la que ONVIF no respondio: solo puertos y la conexion del router.
    nuevo = {
        "detected_name": None, "manufacturer": None, "model": None,
        "detected_type": "Camara IP", "confidence": 86,
        "evidence": [
            {"kind": "type", "source": "Servicios de red", "value": "Camara IP",
             "confidence": 86},
            {"kind": "connection", "source": "Tabla de clientes del router",
             "value": "WiFi SSID1", "confidence": 78},
        ],
        "services": [], "open_ports": [80, 554],
    }
    fusion = identity.merge_profiles(previo, nuevo)
    assert fusion["detected_name"] is None
    assert fusion["model"] == "DHI-NVR2108HS-I2"
    assert fusion["detected_type"] == "Grabador NVR"
    tipos = [e for e in fusion["evidence"] if e["kind"] == "type"]
    assert tipos == [{"kind": "type", "source": "Familia del modelo",
                      "value": "Grabador NVR", "confidence": 97,
                      "observed_at": "2026-08-01T22:23:11+00:00"}]
    # Antes la ubicacion de ONVIF se perdia en cuanto llegaba otra evidencia
    # secundaria (la conexion); ahora conviven.
    assert {e["kind"] for e in fusion["evidence"]} >= {"location", "connection"}


def test_reclasificacion_sin_red_de_un_perfil_guardado():
    guardado = {
        "detected_name": "DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J", "manufacturer": "Dahua",
        "model": "DH-SD22A204TN-GNI-W", "detected_type": "Camara IP / ONVIF",
        "confidence": 96, "last_identified": "2026-08-01T21:56:19+00:00",
        "evidence": [
            {"kind": "name", "source": "SSDP/UPnP",
             "value": "DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J", "confidence": 95},
            {"kind": "manufacturer", "source": "SSDP/UPnP", "value": "Dahua",
             "confidence": 92},
            {"kind": "model", "source": "SSDP/UPnP", "value": "DH-SD22A204TN-GNI-W",
             "confidence": 96},
            {"kind": "type", "source": "WS-Discovery/ONVIF", "value": "Camara IP / ONVIF",
             "confidence": 96},
        ],
        "services": [{"name": "Video RTSP", "port": 554, "protocol": "tcp"}],
        "open_ports": [],
    }
    nuevo = identity.reclassify_profile(_fila(ip="192.168.0.102"), guardado)
    assert nuevo["detected_name"] is None
    assert nuevo["detected_type"] == "Camara IP PTZ"
    assert nuevo["confidence"] == 97
    # Sin evidencia nueva no se inventa nada mas: fabricante y modelo intactos.
    assert (nuevo["manufacturer"], nuevo["model"]) == ("Dahua", "DH-SD22A204TN-GNI-W")
    # Idempotente.
    assert identity.reclassify_profile(_fila(ip="192.168.0.102"), {
        **nuevo, "last_identified": guardado["last_identified"],
    })["detected_type"] == "Camara IP PTZ"


def test_refresh_completo_reclasifica_equipos_fuera_de_linea(db, monkeypatch):
    from datetime import timedelta
    repo = DeviceRepository(db)
    hace_dias = datetime.now(timezone.utc) - timedelta(days=3)
    viejo = repo.upsert_seen("E4:24:6C:00:00:50", "10.1.1.172", "NVR.lan",
                             "Zhejiang Dahua Technology Co., Ltd.", "Camara IP", False,
                             seen_at=hace_dias)
    profiles = DeviceProfileRepository(db)
    profiles.upsert(
        viejo.device_id, detected_name="Dahua", model="DHI-NVR2108HS-I2",
        detected_type="Camara IP / ONVIF", confidence=96,
        evidence=[
            {"kind": "name", "source": "WS-Discovery/ONVIF", "value": "Dahua", "confidence": 92},
            {"kind": "model", "source": "WS-Discovery/ONVIF", "value": "DHI-NVR2108HS-I2",
             "confidence": 93},
            {"kind": "type", "source": "WS-Discovery/ONVIF", "value": "Camara IP / ONVIF",
             "confidence": 96},
        ],
        identified_at=hace_dias,
    )
    antes = profiles.get(viejo.device_id)["last_identified"]
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(identity, "wsd_discover", lambda: {})
    report = IdentityService(db).refresh()
    assert report["scanned"] == 0 and report["reclassified"] == 1
    perfil = profiles.get(viejo.device_id)
    assert perfil["detected_type"] == "Grabador NVR"
    assert perfil["detected_name"] is None
    assert perfil["last_identified"] == antes  # reclasificar no es re-identificar
    # Una segunda ronda no reescribe nada: ya esta al dia.
    assert IdentityService(db).refresh()["reclassified"] == 0
    # Una ronda parcial (device_ids) nunca reclasifica a otros.
    assert IdentityService(db).refresh([999])["reclassified"] == 0


# --------------------------------------------------------------------------- #
# Fallos aislados y respuestas ajenas
# --------------------------------------------------------------------------- #
def test_un_protocolo_de_descubrimiento_roto_no_anula_la_identificacion(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:59", "192.168.0.121", None, None, None, False,
    )

    def roto():
        raise RuntimeError("socket multicast imposible")

    monkeypatch.setattr(identity, "mdns_discover", roto)
    monkeypatch.setattr(identity, "wsd_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {
        "192.168.0.121": [{"friendly_name": "Sala de estar", "manufacturer": "KONKA",
                           "model": "TEKNO U4K Google TV"}],
    })
    monkeypatch.setattr(IdentityService, "_probe_one",
                        staticmethod(lambda ip: (None, [8008, 8009], {}, {})))
    report = IdentityService(db).refresh()
    assert report["status"] == "ok"
    perfil = DeviceProfileRepository(db).get(result.device_id)
    assert perfil["detected_name"] == "Sala de estar"
    assert perfil["detected_type"] == "TV / Streaming"


class _UnicastFalso:
    def __init__(self, respuestas):
        self.respuestas = respuestas
        self.enviado = None
        self.cerrado = False

    def settimeout(self, value):
        pass

    def sendto(self, payload, address):
        self.enviado = (payload, address)

    def recvfrom(self, size):
        if not self.respuestas:
            raise TimeoutError()
        return self.respuestas.pop(0)(self.enviado[0])

    def close(self):
        self.cerrado = True


def _respuesta_netbios(txid: int, nombre: bytes) -> bytes:
    import struct
    rdata = bytes([1]) + nombre.ljust(15) + b"\x00" + b"\x04\x00"
    return (struct.pack("!HHHHHH", txid, 0x8400, 0, 1, 0, 0)
            + identity._netbios_encoded_name()
            + struct.pack("!HHIH", 0x21, 1, 0, len(rdata)) + rdata)


def test_netbios_ignora_respuestas_ajenas_y_espera_la_buena(monkeypatch):
    import struct

    def txid(enviado):
        return struct.unpack("!H", enviado[:2])[0]

    sock = _UnicastFalso([
        # Otra IP contesta primero: antes se abandonaba aqui.
        lambda enviado: (_respuesta_netbios(txid(enviado), b"INTRUSO"), ("192.168.0.66", 137)),
        # La IP buena, pero con otra transaccion.
        lambda enviado: (_respuesta_netbios(txid(enviado) ^ 1, b"VIEJO"), ("192.168.0.100", 137)),
        lambda enviado: (_respuesta_netbios(txid(enviado), b"RECEPCIONPC"), ("192.168.0.100", 137)),
    ])
    monkeypatch.setattr(identity, "_unicast_socket", lambda: sock)
    assert identity.netbios_name("192.168.0.100") == "RECEPCIONPC"
    assert sock.enviado[1] == ("192.168.0.100", 137) and sock.cerrado


def test_snmp_ignora_respuestas_ajenas(monkeypatch):
    def respuesta(request_id: int) -> bytes:
        binding = identity._ber_tlv(
            0x30, identity._ber_oid("1.3.6.1.2.1.1.5.0") + identity._ber_tlv(0x04, b"NVR"),
        )
        return identity._ber_tlv(
            0x30,
            identity._ber_integer(1) + identity._ber_tlv(0x04, b"public") +
            identity._ber_tlv(0xA2, identity._ber_integer(request_id) +
                              identity._ber_integer(0) + identity._ber_integer(0) +
                              identity._ber_tlv(0x30, binding)),
        )

    monkeypatch.setattr(identity, "_request_id", lambda bits: 4242)
    sock = _UnicastFalso([
        lambda enviado: (respuesta(1), ("10.1.1.172", 161)),       # otra peticion
        lambda enviado: (respuesta(4242), ("10.1.1.172", 161)),
    ])
    monkeypatch.setattr(identity, "_unicast_socket", lambda: sock)
    assert identity.snmp_system_info("10.1.1.172") == {"name": "NVR"}
    sock_vacio = _UnicastFalso([])
    monkeypatch.setattr(identity, "_unicast_socket", lambda: sock_vacio)
    assert identity.snmp_system_info("10.1.1.172", timeout=0.05) == {}
    assert sock_vacio.cerrado


def test_olvidar_el_router_durante_una_sincronizacion_no_se_deshace(db, monkeypatch):
    from agent.router_integration import RouterIdentityService, RouterIntegrationError
    from db.repositories import SettingsRepository
    service = RouterIdentityService(db, SettingsRepository(db),
                                    gateway_provider=lambda: "192.168.1.1")

    def fetch(self):
        service.forget()  # el usuario pulsa "olvidar" mientras se lee el router
        return [{"mac": "AA:BB:CC:00:00:01", "ip": "192.168.1.10", "hostname": "PC"}]

    monkeypatch.setattr("agent.router_integration.HuaweiEG8145V5Client.fetch_once", fetch)
    with pytest.raises(RouterIntegrationError):
        service.sync(base_url="http://192.168.1.1", username="admin", password="x")
    assert service.clients_by_mac() == {}
    assert service.status["configured"] is False
    assert service.status["password_in_memory"] is False
