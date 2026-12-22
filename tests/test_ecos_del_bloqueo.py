"""H1: el barrido leía como respuestas los paquetes del propio bloqueo.

Uso real del 17-oct-2026 (Wi-Fi 192.168.12.0/24, regla 23 «Telefonos» sin horario):
mientras la app bloqueaba, esta PC enviaba paquetes con la IP del router y con la de
cada móvil, firmados con su propia MAC. El barrido directo (Npcap) los aceptaba como
respuestas, así que en un ciclo la PC aparecía en la IP del router y en otro la IP del
router (o la del móvil) desaparecía del barrido. Medido ese día: el bloqueo de los
cuatro móviles se quitó y se volvió a poner unas 165 veces en 6,2 h, la red quedó 98
veces «sin observar» y la PC llegó a anotarse como gateway de la red.

Estas pruebas fijan las tres defensas:
* el barrido descarta toda respuesta firmada con una MAC de esta PC salvo la de su
  propia IP (y con ello Npcap que solo «oyó» ecos propios cuenta como ciego);
* el escáner no acepta a esta PC como el router que contesta (canario e identidad);
* una red anotada con la MAC de esta PC (lo que dejó el fallo en la base) se lee
  como «red sin anotar», no como otra red física.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

import agent.discovery as discovery
import agent.scanner_service as ss
from agent.discovery import DiscoveredDevice, discover
from agent.interfaces import ActiveSubnet
from test_presencia_diaria import CASA, MARCA, ROUTER, TV, _conocido, _red, _servicio, _Tiempo

PROPIA = "B8:F7:75:D0:6C:DB"      # la tarjeta Wi-Fi de la PC del dueño
HUAWEI = "1C:E6:39:D0:01:4E"      # el router real de esa red
MOVIL = "AA:3A:BE:D0:21:80"       # un móvil del grupo bloqueado (MAC privada)
WIFI = ActiveSubnet(iface=r"\Device\NPF_{WIFI}", local_ip="192.168.12.45",
                    cidr="192.168.12.0/24", gateway="192.168.12.1", host_count=254,
                    description="Wi-Fi")


@pytest.fixture
def red(monkeypatch):
    """La red de Windows simulada: lo que oye Npcap, la tabla de vecinos y SendARP."""
    estado = {"directo": [], "vecinos": [], "sendarp": [], "llamadas_sendarp": [],
              "propias": {PROPIA}, "reclamadas": set()}
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda *a, **k: list(estado["directo"]))
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet",
                        lambda *a, **k: list(estado["vecinos"]))

    def sendarp(cidr, local_ip, **kwargs):
        estado["llamadas_sendarp"].append(kwargs)
        return list(estado["sendarp"])

    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", sendarp)
    monkeypatch.setattr(discovery, "_local_macs", lambda: set(estado["propias"]))
    monkeypatch.setattr(discovery, "_macs_reclamadas", lambda: set(estado["reclamadas"]),
                        raising=False)
    return estado


def _barrer():
    return {d.mac: d for d in discover(subnets=[WIFI], resolve_hostnames=False, timeout=0.01)}


# --------------------------------------------------------------------------- #
# 1) El barrido descarta los ecos propios
# --------------------------------------------------------------------------- #
def test_el_eco_propio_en_la_ip_del_router_no_tapa_al_router(red):
    """El caso del 17-oct: la PC (su IP real primero) y su eco en la IP del router."""
    red["directo"] = [{"ip": "192.168.12.45", "mac": PROPIA},
                      {"ip": "192.168.12.1", "mac": PROPIA}]
    red["vecinos"] = [{"ip": "192.168.12.1", "mac": HUAWEI},
                      {"ip": "192.168.12.31", "mac": MOVIL}]
    vistos = _barrer()
    assert vistos[PROPIA].ip == "192.168.12.45" and vistos[PROPIA].is_self
    assert not vistos[PROPIA].is_gateway
    assert HUAWEI in vistos, "el router real tiene que seguir en el barrido"
    assert vistos[HUAWEI].ip == "192.168.12.1" and vistos[HUAWEI].is_gateway
    assert vistos[MOVIL].ip == "192.168.12.31"


def test_con_el_eco_primero_la_pc_sigue_en_su_ip(red):
    """El otro orden del mismo ciclo: antes la PC se anotaba en la IP del router."""
    red["directo"] = [{"ip": "192.168.12.1", "mac": PROPIA},
                      {"ip": "192.168.12.45", "mac": PROPIA}]
    red["vecinos"] = [{"ip": "192.168.12.1", "mac": HUAWEI}]
    vistos = _barrer()
    assert vistos[PROPIA].ip == "192.168.12.45"
    assert not vistos[PROPIA].is_gateway
    assert vistos[HUAWEI].ip == "192.168.12.1"


def test_el_eco_en_la_ip_del_movil_bloqueado_no_lo_esconde(red):
    """Sin esto el móvil bloqueado dejaba de verse, pasaba su TTL y se le quitaba el
    bloqueo: el ciclo de poner y quitar de cada 2-3 minutos."""
    red["directo"] = [{"ip": "192.168.12.45", "mac": PROPIA},
                      {"ip": "192.168.12.1", "mac": HUAWEI},
                      {"ip": "192.168.12.31", "mac": PROPIA}]
    red["vecinos"] = [{"ip": "192.168.12.31", "mac": MOVIL}]
    vistos = _barrer()
    assert vistos[MOVIL].ip == "192.168.12.31"
    assert vistos[PROPIA].ip == "192.168.12.45"


def test_npcap_que_solo_oyo_ecos_propios_cuenta_como_ciego(red):
    """Un eco propio en la IP del router no prueba que Npcap oyera al router: hay que
    preguntar a toda la subred con SendARP, como cuando Npcap no oye a nadie."""
    red["directo"] = [{"ip": "192.168.12.45", "mac": PROPIA},
                      {"ip": "192.168.12.1", "mac": PROPIA}]
    red["sendarp"] = [{"ip": "192.168.12.1", "mac": HUAWEI}]
    vistos = _barrer()
    assert red["llamadas_sendarp"], "con Npcap ciego se pregunta IP a IP"
    assert red["llamadas_sendarp"][0].get("gateway") == "192.168.12.1", (
        "el barrido completo empieza por el router")
    assert vistos[HUAWEI].is_gateway


def test_una_mac_del_bloqueo_que_ya_no_lista_el_adaptador_tambien_es_propia(red):
    """Si la lista de adaptadores falla, las MAC que usa el bloqueo siguen siendo propias."""
    red["propias"] = set()
    red["reclamadas"] = {PROPIA}
    red["directo"] = [{"ip": "192.168.12.1", "mac": PROPIA},
                      {"ip": "192.168.12.31", "mac": PROPIA}]
    red["vecinos"] = [{"ip": "192.168.12.1", "mac": HUAWEI},
                      {"ip": "192.168.12.31", "mac": MOVIL}]
    vistos = _barrer()
    assert vistos[HUAWEI].ip == "192.168.12.1"
    assert vistos[MOVIL].ip == "192.168.12.31"
    assert PROPIA not in vistos or vistos[PROPIA].ip == "192.168.12.45"


def test_la_pc_en_su_propia_ip_se_sigue_viendo(red):
    """Control: el filtro no puede borrar a la propia PC de su red."""
    red["directo"] = [{"ip": "192.168.12.1", "mac": HUAWEI},
                      {"ip": "192.168.12.45", "mac": PROPIA}]
    vistos = _barrer()
    assert vistos[PROPIA].ip == "192.168.12.45" and vistos[PROPIA].is_self
    assert [d.ip for d in vistos.values()] == ["192.168.12.1", "192.168.12.45"]


def test_la_tabla_de_vecinos_tampoco_cuela_una_mac_propia(red):
    """Defensa uniforme: ninguna fuente puede poner a esta PC en otra IP."""
    red["directo"] = [{"ip": "192.168.12.1", "mac": HUAWEI}]
    red["vecinos"] = [{"ip": "192.168.12.31", "mac": PROPIA}]
    vistos = _barrer()
    assert PROPIA not in vistos


def test_macs_propias_une_adaptadores_y_bloqueos(monkeypatch):
    monkeypatch.setattr(discovery, "_local_macs", lambda: {"02:00:00:00:00:01"})
    monkeypatch.setattr(discovery, "_macs_reclamadas", lambda: {"b8:f7:75:d0:6c:db"},
                        raising=False)
    assert discovery.macs_propias() == {"02:00:00:00:00:01", PROPIA}


# --------------------------------------------------------------------------- #
# 2) El escáner no acepta a esta PC como el router
# --------------------------------------------------------------------------- #
PROPIA_CASA = "B8:F7:75:00:00:01"


def _yo(ip):
    return DiscoveredDevice(mac=PROPIA_CASA, ip=ip, iface="wifi", is_self=True)


def test_la_pc_nunca_es_la_mac_del_gateway_de_la_red():
    assert ss.ScannerService._gateway_macs([CASA], [_yo("192.168.100.1")]) == {}
    # Control: el router real sí lo es.
    assert ss.ScannerService._gateway_macs([CASA], [_yo("192.168.100.106"), ROUTER]) == {
        "192.168.100.0/24": ROUTER.mac}


def test_la_pc_en_la_ip_del_router_no_cuenta_como_canario(db, monkeypatch):
    """Si algo vuelve a colar a esta PC en la IP del router, la red no se da por
    observada: el router de verdad no ha contestado."""
    _Tiempo(monkeypatch)
    monkeypatch.setattr(ss, "macs_propias", lambda: {PROPIA_CASA}, raising=False)
    _red(monkeypatch, [_yo("192.168.100.1"), TV])
    svc = _servicio(db)
    svc.scan_once()
    assert "192.168.100.0/24" in svc._blind
    assert "el router" in svc._blind["192.168.100.0/24"]["reason"]


def test_la_pc_en_su_ip_si_cuenta_como_equipo_que_contesto(db, monkeypatch):
    """Control: la propia PC en su IP de la red es una respuesta válida."""
    _Tiempo(monkeypatch)
    monkeypatch.setattr(ss, "macs_propias", lambda: {PROPIA_CASA}, raising=False)
    _red(monkeypatch, [_yo("192.168.100.106"), ROUTER])
    svc = _servicio(db)
    svc.scan_once()
    assert "192.168.100.0/24" not in svc._blind


# --------------------------------------------------------------------------- #
# 3) Lo que dejó el fallo en la base: redes anotadas con la MAC de esta PC
# --------------------------------------------------------------------------- #
def _alertas_de_equipo_nuevo(db):
    with db.connect() as c:
        return [row["message"] for row in c.execute(
            "SELECT message FROM alerts WHERE alert_type = 'new_device' ORDER BY id")]


def test_una_red_anotada_con_la_mac_de_la_pc_no_parece_otra_red(db, monkeypatch):
    """El 17-oct la app anotó la MAC de esta PC como gateway de los equipos de casa.
    Leída tal cual, esos equipos parecían de OTRA red física: la de casa quedaba sin
    conocidos, entraba en «inventario inicial» y un equipo nuevo de verdad no avisaba."""
    _Tiempo(monkeypatch)
    monkeypatch.setattr(ss, "macs_propias", lambda: {PROPIA_CASA}, raising=False)
    hace_dias = MARCA - timedelta(days=2)
    _conocido(db, ROUTER.mac, ROUTER.ip, hace_dias, gateway=PROPIA_CASA)
    _conocido(db, TV.mac, TV.ip, hace_dias, gateway=PROPIA_CASA)
    nuevo = DiscoveredDevice(mac="3C:22:FB:00:00:77", ip="192.168.100.77", iface="wifi")
    _red(monkeypatch, [ROUTER, TV, nuevo])
    svc = _servicio(db)
    svc.scan_once()
    mensajes = _alertas_de_equipo_nuevo(db)
    assert not any(m.startswith("Inventario inicial") for m in mensajes), mensajes
    assert len(mensajes) == 1, "el equipo nuevo avisa por su cuenta"
    # Y quedan anotados con el router real en cuanto se les ve.
    ids = {mac: svc.devices.get_by_mac(mac)["id"] for mac in (ROUTER.mac, TV.mac)}
    assert {svc.daily.gateways()[i] for i in ids.values()} == {ROUTER.mac}


def test_la_red_anotada_con_la_pc_no_se_usa_como_identidad(db, monkeypatch):
    """La anotación contaminada se ignora al leer: equivale a «sin anotar»."""
    monkeypatch.setattr(ss, "macs_propias", lambda: {PROPIA_CASA}, raising=False)
    sucio = _conocido(db, TV.mac, TV.ip, MARCA, gateway=PROPIA_CASA)
    limpio = _conocido(db, "38:A5:C9:00:00:01", "192.168.100.81", MARCA, gateway=ROUTER.mac)
    svc = _servicio(db)
    assert svc._known_gateways() == {limpio: ROUTER.mac}
    assert sucio not in svc._known_gateways()
