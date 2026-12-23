"""Lo que el barrido no puede enseñar, dicho: equipos tapados y redes repetidas.

* Varias direcciones que contestan con la misma MAC salen como un solo equipo (la lista va
  por MAC). Pasa detrás de algunos repetidores, y también con un equipo que tiene varias
  direcciones propias: se avisa con «puede» y solo si se repite un rato.
* Con el cable en un router y el Wi‑Fi en otro se miran las dos redes, salvo que usen las
  mismas direcciones: entonces una se quedaba fuera sin decirlo.

Nada sale a la red: el barrido, las tablas de Windows y SendARP son dobles.
"""
from __future__ import annotations

import ctypes
import ipaddress
import socket
import struct
import sys
import types

import pytest

import agent.arp_cutter as arp_cutter
import agent.discovery as discovery
import agent.interfaces as interfaces
import agent.scanner_service as ss
from agent.interfaces import ActiveSubnet, list_active_subnets
from test_barrido_sin_huecos import (EL_ROUTER, OTRO_ROUTER_MAC, PC, PC_MAC, RED, ROUTER,
                                     ROUTER_MAC, _item, _mac, red)  # noqa: F401
from test_presencia_diaria import _servicio, _Tiempo

REPETIDOR = "00:11:22:33:77:20"
# El original, antes de que el fixture autouse de conftest lo sustituya.
_SENDARP_REAL = discovery._sendarp


def _de_uno(*finales: int, mac: str = REPETIDOR) -> list[dict]:
    return [{"ip": f"192.168.50.{n}", "mac": mac} for n in finales]


def _barrer(conocidos=(), subred=RED):
    vistos = discovery.discover(subnets=[subred], resolve_hostnames=False, conocidos=list(conocidos))
    return {d.mac: d.ip for d in vistos}, discovery.ultimos_barridos()[0]


@pytest.fixture
def reloj(monkeypatch):
    ahora = [1000.0]
    monkeypatch.setattr(discovery, "_ahora", lambda: ahora[0])
    return ahora


async def _avisos(client) -> dict[str, str]:
    redes = (await client.get("/api/network/visibility")).json()["networks"]
    return {a["kind"]: a["text"] for r in redes for a in r["notices"]}


# --------------------------------------------------------------------------- #
# Varias direcciones con la misma MAC
# --------------------------------------------------------------------------- #
async def test_si_se_repite_un_rato_se_avisa_con_puede(red, reloj, client):  # noqa: F811
    red.npcap = [EL_ROUTER, *_de_uno(20, 31, 44)]
    for vuelta in range(4):
        _, registro = _barrer()
        avisos = await _avisos(client)
        assert ("varias_ip" in avisos) is (vuelta * 50 >= 120), f"vuelta {vuelta}"
        reloj[0] += 50
    assert registro["multi_ip"] == [{"mac": REPETIDOR, "repeated": True,
                                     "ips": ["192.168.50.20", "192.168.50.31", "192.168.50.44"]}]
    texto = avisos["varias_ip"]
    assert texto.startswith("192.168.50.20, 192.168.50.31 y 192.168.50.44 contestan como si "
                            "fueran un solo equipo")
    assert "Puede ser un repetidor" in texto and "un solo equipo con varias direcciones" in texto
    assert REPETIDOR not in texto, "la dirección física no le dice nada a quien lo lee"


async def test_muchas_direcciones_no_llenan_la_pantalla(red, reloj, client):  # noqa: F811
    red.npcap = [EL_ROUTER, *_de_uno(*range(20, 30))]
    for _ in range(4):
        _barrer()
        reloj[0] += 60
    texto = (await _avisos(client))["varias_ip"]
    assert texto.startswith("192.168.50.20, 192.168.50.21, 192.168.50.22, 192.168.50.23 y 6 más contestan")


async def test_un_equipo_que_cambio_de_direccion_no_avisa(red, reloj, client):  # noqa: F811
    """Windows recuerda la dirección vieja un rato: dos barridos con las dos, y ya."""
    red.npcap = [EL_ROUTER, *_de_uno(20)]
    red.tabla = [EL_ROUTER, *_de_uno(31)]
    for _ in range(2):
        _barrer()
        reloj[0] += 30
    red.tabla = [EL_ROUTER]
    for _ in range(6):
        _barrer()
        assert "varias_ip" not in await _avisos(client)
        reloj[0] += 30


def test_varios_barridos_seguidos_a_mano_no_bastan(red, reloj):  # noqa: F811
    """Pulsar «Escanear» seis veces seguidas no es que se repita: hace falta que dure."""
    red.npcap = [EL_ROUTER, *_de_uno(20, 31)]
    for _ in range(6):
        _, registro = _barrer()
        reloj[0] += 5
    assert registro["multi_ip"][0]["repeated"] is False


@pytest.mark.parametrize("veces, cada", [(5, 601), (2, 200)])
def test_una_vez_cada_mucho_no_es_que_se_repita(red, reloj, veces, cada):  # noqa: F811
    red.npcap = [EL_ROUTER, *_de_uno(20, 31)]
    for _ in range(veces):
        _, registro = _barrer()
        reloj[0] += cada
    assert registro["multi_ip"][0]["repeated"] is False


@pytest.mark.parametrize("npcap", [
    [EL_ROUTER, {"ip": "192.168.50.254", "mac": ROUTER_MAC}],
    [EL_ROUTER, {"ip": PC, "mac": PC_MAC}, {"ip": "192.168.50.31", "mac": PC_MAC}],
    [EL_ROUTER, _item(20), _item(21)],
], ids=["el router con dos direcciones", "esta PC y su eco", "dos equipos normales"])
def test_ni_el_router_ni_esta_pc_ni_los_demas_cuentan(red, reloj, npcap):  # noqa: F811
    red.npcap = npcap
    assert _barrer()[1]["multi_ip"] == []


def test_las_direcciones_de_un_bloqueo_activo_no_cuentan(red, reloj, monkeypatch):  # noqa: F811
    class Bloqueo:
        def active_targets(self):
            return {_mac(31): {"target_ip": "192.168.50.31"}}

        def claimed_local_macs(self):
            return set()
    monkeypatch.setattr(arp_cutter, "_LIVE_CONTROLLERS", [Bloqueo()])
    red.npcap = [EL_ROUTER, *_de_uno(20, 31)]
    assert _barrer()[1]["multi_ip"] == []
    red.npcap = [EL_ROUTER, *_de_uno(20, 31, 44)]
    assert _barrer()[1]["multi_ip"][0]["ips"] == ["192.168.50.20", "192.168.50.44"]


# --------------------------------------------------------------------------- #
# La dirección con la que sale en la lista no va cambiando
# --------------------------------------------------------------------------- #
def _conocido(final: int, mac: str = REPETIDOR) -> list[dict]:
    return [{"ip": f"192.168.50.{final}", "mac": mac, "gateway_mac": ROUTER_MAC}]


@pytest.mark.parametrize("orden", [(20, 31, 44), (44, 31, 20), (31, 44, 20)])
def test_sale_con_la_que_ya_tenia_venga_en_el_orden_que_venga(red, reloj, orden):  # noqa: F811
    red.npcap = [EL_ROUTER, *_de_uno(*orden)]
    assert _barrer(_conocido(31))[0][REPETIDOR] == "192.168.50.31"


@pytest.mark.parametrize("orden", [(100, 31, 44), (44, 100, 31)])
def test_si_es_nuevo_o_la_suya_ya_no_contesta_sale_la_mas_baja(red, reloj, orden):  # noqa: F811
    red.npcap = [EL_ROUTER, *_de_uno(*orden)]
    assert _barrer()[0][REPETIDOR] == "192.168.50.31"
    assert _barrer(_conocido(77))[0][REPETIDOR] == "192.168.50.31"


def test_quien_cambio_de_direccion_sale_enseguida_con_la_nueva(red, reloj):  # noqa: F811
    """La vieja solo está en la tabla de Windows; la nueva contestó ahora. Quedarse con la
    vieja dejaría sin efecto un rato el bloqueo de ese equipo."""
    red.npcap = [EL_ROUTER, *_de_uno(31)]
    red.tabla = [EL_ROUTER, *_de_uno(20)]
    assert _barrer(_conocido(20))[0][REPETIDOR] == "192.168.50.31"


def test_aunque_npcap_pierda_la_suya_no_salta_a_otra(red, reloj):  # noqa: F811
    """Windows confirma la de siempre y Npcap solo oyó otra: cada salto apuntaba un cambio de dirección falso."""
    red.tabla = [EL_ROUTER, *_de_uno(20, 31, 44)]
    red.vivos.update({f"192.168.50.{n}": REPETIDOR for n in (20, 31, 44)})
    for oidas in ((20, 31, 44), (31, 44), (44,), (20, 31)):
        red.npcap = [EL_ROUTER, *_de_uno(*oidas)]
        assert _barrer(_conocido(20))[0][REPETIDOR] == "192.168.50.20", oidas
    assert red.preguntadas == ["192.168.50.20"] * 2, "solo se pregunta cuando Npcap no la oyó"


def test_con_npcap_sordo_quien_cambio_de_direccion_sale_con_la_nueva(red, reloj):  # noqa: F811
    red.npcap = []
    red.tabla = [EL_ROUTER, *_de_uno(20)]
    red.vivos["192.168.50.31"] = REPETIDOR
    assert _barrer(_conocido(20))[0][REPETIDOR] == "192.168.50.31"


def test_el_router_sale_siempre_en_su_direccion(red, reloj):  # noqa: F811
    """Con otra, la red parecería «sin router» y se quedaría sin observar."""
    red.npcap = [{"ip": "192.168.50.254", "mac": ROUTER_MAC}, EL_ROUTER]
    vistos = discovery.discover(subnets=[RED], resolve_hostnames=False,
                                conocidos=_conocido(254, ROUTER_MAC))
    assert [(d.ip, d.is_gateway) for d in vistos] == [(ROUTER, True)]


def test_un_repetidor_no_parece_una_direccion_repetida(db, monkeypatch, red, reloj):  # noqa: F811
    """El portátil (.20) entra y sale del repetidor, y su dirección contesta con una MAC y con
    otra: «dos equipos usan la misma dirección» sería falso."""
    tiempo = _Tiempo(monkeypatch)
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [RED])
    svc = _servicio(db)
    por_el_repetidor = [EL_ROUTER, *_de_uno(20, 31)]
    directo = [EL_ROUTER, _item(20)]
    red.npcap = por_el_repetidor
    svc.scan_once()
    for _ in range(3):
        for oido in (directo, por_el_repetidor):
            red.npcap = oido
            tiempo.avanzar(30)
            assert "error" not in svc.scan_once()
    with db.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE alert_type = 'ip_conflict'").fetchone()[0] == 0


# --------------------------------------------------------------------------- #
# Cable y Wi‑Fi en dos redes con las mismas direcciones
# --------------------------------------------------------------------------- #
def _rutas(monkeypatch, *adaptadores, mascara: int = 0xFFFFFF00) -> list[ActiveSubnet]:
    """(nombre, IP, router o None, métrica), todos con la misma máscara (/24)."""
    def n(ip):
        return int(ipaddress.IPv4Address(ip))
    rutas = []
    for nombre, ip, router, metrica in adaptadores:
        if router:
            rutas.append((0, 0, router, nombre, ip, metrica))
        rutas.append((n(ip) & mascara, mascara, "0.0.0.0", nombre, ip, metrica))
    conf = types.SimpleNamespace(route=types.SimpleNamespace(routes=rutas))
    monkeypatch.setitem(sys.modules, "scapy.all", types.SimpleNamespace(conf=conf))
    monkeypatch.setattr(interfaces, "ip_to_description", lambda: {
        ip: "Intel(R) Wi-Fi 6 AX201" if nombre == "wifi" else "Realtek Gaming GbE Family Controller"
        for nombre, ip, _, _ in adaptadores})
    return list_active_subnets()


CABLE = ("cable", PC, ROUTER, 25)


def test_el_adaptador_que_se_queda_fuera_queda_anotado(monkeypatch):
    subredes = _rutas(monkeypatch, ("wifi", "192.168.50.77", "192.168.50.254", 50), CABLE)
    assert [(s.iface, s.gateway) for s in subredes] == [("cable", ROUTER)]
    assert [(s.iface, s.local_ip, s.gateway) for s in subredes[0].same_range] == [
        ("wifi", "192.168.50.77", "192.168.50.254")]


def test_con_direcciones_distintas_se_miran_las_dos(monkeypatch):
    subredes = _rutas(monkeypatch, CABLE, ("wifi", "192.168.60.77", "192.168.60.1", 50))
    assert [s.cidr for s in subredes] == ["192.168.50.0/24", "192.168.60.0/24"]
    assert all(s.same_range == () for s in subredes)


def test_un_adaptador_sin_salida_no_cuenta(monkeypatch):
    """Una ruta que Windows conserva de un Wi‑Fi apagado no trae router."""
    subredes = _rutas(monkeypatch, CABLE, ("wifi", "192.168.50.77", None, 50))
    assert [s.same_range for s in subredes] == [()]


class _Adaptadores:
    """`tablas` = lo que Windows recuerda por cada adaptador; `por_wifi` = quién contesta al
    preguntar por el Wi‑Fi (una excepción: no se pudo preguntar)."""

    def __init__(self):
        self.tablas = {PC: {ROUTER: ROUTER_MAC}, "192.168.50.77": {ROUTER: OTRO_ROUTER_MAC}}
        self.por_wifi: object = {ROUTER: OTRO_ROUTER_MAC}
        self.preguntas: list[tuple] = []


@pytest.fixture
def dos(monkeypatch, red):  # noqa: F811
    a = _Adaptadores()
    de_siempre = discovery._sendarp

    def sendarp(ip, origen=None):
        if origen is None:
            return de_siempre(ip)
        a.preguntas.append((ip, origen))
        if isinstance(a.por_wifi, BaseException):
            raise a.por_wifi
        return a.por_wifi.get(ip)
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    monkeypatch.setattr(discovery, "_tablas_por_adaptador", lambda: a.tablas)
    return a


def _con_wifi(router: str = ROUTER) -> ActiveSubnet:
    wifi = ActiveSubnet(iface="wifi", local_ip="192.168.50.77", cidr=RED.cidr, gateway=router,
                        host_count=254, description="Intel(R) Wi-Fi 6 AX201")
    return ActiveSubnet(iface="cable", local_ip=PC, cidr=RED.cidr, gateway=ROUTER, host_count=254,
                        description="Realtek Gaming GbE Family Controller", same_range=(wifi,))


async def test_dos_routers_con_la_misma_direccion_se_avisa(dos, client):
    _, registro = _barrer(subred=_con_wifi())
    assert registro["other_network"] == {"iface": "wifi", "local_ip": "192.168.50.77", "gateway": ROUTER,
                                         "description": "Intel(R) Wi-Fi 6 AX201"}
    texto = (await _avisos(client))["otra_red_igual"]
    assert texto == ("Esta PC parece estar conectada a dos redes distintas que usan las mismas direcciones "
                     "(192.168.50.0/24): una por cable y otra por Wi‑Fi. Solo se mira la del cable, así que "
                     "los equipos de la otra no salen en la lista. Si en uno de los dos routers cambias las "
                     "direcciones que reparte, saldrán los de las dos.")


def test_dos_routers_con_direcciones_distintas_se_avisa(dos):
    """El del cable (.1) no contesta por el Wi‑Fi, y el del Wi‑Fi (.254) no está en el cable."""
    dos.tablas["192.168.50.77"] = {"192.168.50.254": OTRO_ROUTER_MAC}
    dos.por_wifi = {"192.168.50.254": OTRO_ROUTER_MAC}
    assert _barrer(subred=_con_wifi("192.168.50.254"))[1]["other_network"]["gateway"] == "192.168.50.254"


def _misma_red(dos, red, caso) -> ActiveSubnet:  # noqa: F811
    segundo = "192.168.50.254"
    wifi = dos.tablas["192.168.50.77"]
    if caso == "el mismo router":
        wifi[ROUTER] = ROUTER_MAC
        return _con_wifi()
    # Una casa con dos routers en la misma red: .1 y .254.
    del wifi[ROUTER]
    wifi[segundo] = OTRO_ROUTER_MAC
    dos.por_wifi = {segundo: OTRO_ROUTER_MAC, ROUTER: ROUTER_MAC}
    if caso == "el barrido vio al otro router":
        red.npcap = [EL_ROUTER, {"ip": segundo, "mac": OTRO_ROUTER_MAC}]
    elif caso == "el Wi-Fi recuerda al del cable":
        wifi[ROUTER] = ROUTER_MAC
    return _con_wifi(segundo)


@pytest.mark.parametrize("caso, preguntas", [
    ("el mismo router", 0), ("el barrido vio al otro router", 0),
    ("el Wi-Fi recuerda al del cable", 0), ("solo se sabe preguntando", 2)])
def test_dos_routers_en_la_misma_red_no_avisan(dos, red, caso, preguntas):  # noqa: F811
    """Que los routers tengan direcciones distintas no prueba que haya dos redes."""
    assert _barrer(subred=_misma_red(dos, red, caso))[1]["other_network"] is None
    assert len(dos.preguntas) == preguntas


@pytest.mark.parametrize("que", ["sin tabla del Wi-Fi", "sin su router en la tabla", "no contesta",
                                 "no se pudo preguntar", "contesta otro", "es una MAC de esta PC",
                                 "la tabla no se pudo leer"])
def test_si_no_se_sabe_no_se_dice(dos, monkeypatch, que):
    if que == "sin tabla del Wi-Fi":
        del dos.tablas["192.168.50.77"]
    elif que == "sin su router en la tabla":
        dos.tablas["192.168.50.77"] = {"192.168.50.9": _mac(9)}
    elif que == "no contesta":                    # un Wi‑Fi apagado del que Windows guarda la tabla
        dos.por_wifi = {}
    elif que == "no se pudo preguntar":
        dos.por_wifi = OSError(1231, "sin ruta")
    elif que == "contesta otro":
        dos.por_wifi = {ROUTER: _mac(99)}
    elif que == "es una MAC de esta PC":
        dos.tablas["192.168.50.77"] = {ROUTER: PC_MAC}
        dos.por_wifi = {ROUTER: PC_MAC}
    else:
        def rota():
            raise OSError("arp no responde")
        monkeypatch.setattr(discovery, "_tablas_por_adaptador", rota)
    _, registro = _barrer(subred=_con_wifi())
    assert registro["other_network"] is None
    assert registro["complete"] is True, "no saber esto no estropea el barrido"


def test_al_cerrar_la_aplicacion_no_se_pregunta_por_el_otro_adaptador(dos):
    discovery.interrumpir_barridos()
    try:
        assert _barrer(subred=_con_wifi())[1]["other_network"] is None and dos.preguntas == []
    finally:
        discovery.reanudar_barridos()


@pytest.mark.parametrize("origen, esperado", [(None, "0.0.0.0"), ("192.168.50.77", "192.168.50.77")])
def test_a_windows_se_le_dice_por_que_adaptador_preguntar(monkeypatch, origen, esperado):
    pedidos = []

    class Iphlpapi:
        def SendARP(self, destino, desde, mac, largo):
            pedidos.append([socket.inet_ntoa(struct.pack("<I", n)) for n in (destino, desde)])
            return 67                                                # nadie contesta
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(iphlpapi=Iphlpapi()), raising=False)
    assert _SENDARP_REAL(ROUTER, origen) is None
    assert pedidos == [[ROUTER, esperado]]


def test_con_un_solo_adaptador_no_se_mira_nada_mas(dos, monkeypatch):
    monkeypatch.setattr(discovery, "_tablas_por_adaptador", lambda: pytest.fail("no hace falta"))
    assert _barrer()[1]["other_network"] is None and dos.preguntas == []


def test_dos_adaptadores_del_mismo_tipo_se_nombran_por_su_nombre():
    from api.routers.network import _aviso_otra_red_igual
    b = {"cidr": RED.cidr, "iface": "a", "description": "Realtek GbE", "other_network": {
        "iface": "b", "description": "ASIX USB Ethernet", "local_ip": "x", "gateway": "y"}}
    texto = _aviso_otra_red_igual(b)
    assert "una por «Realtek GbE» y otra por «ASIX USB Ethernet». Solo se mira la primera" in texto


# --------------------------------------------------------------------------- #
# Lo que casi nadie sabe: con dos conexiones ya se ven las dos redes
# --------------------------------------------------------------------------- #
async def test_se_explica_como_ver_la_red_de_otro_router(client):
    async def consejo():
        return (await client.get("/api/network/visibility")).json()["hint"]
    assert await consejo() is None, "sin ningún barrido no hay nada que explicar"
    discovery._anotar_barrido(RED, [EL_ROUTER], 1, 1, 0, False)
    assert await consejo() == (
        "¿Hay otro router en casa con su propia red? Conecta esta PC a los dos a la vez, a uno por cable "
        "y al otro por Wi‑Fi. Si cada uno reparte direcciones distintas, aquí salen los equipos de los dos.")
    otra = ActiveSubnet(iface="cable", local_ip="192.168.60.10", cidr="192.168.60.0/24",
                        gateway="192.168.60.1", host_count=254)
    discovery._anotar_barrido(otra, [], 0, 0, 0, False)
    assert await consejo() == ("Esta PC está conectada a 2 redes con direcciones distintas "
                               "(192.168.50.0/24 y 192.168.60.0/24) y se miran todas.")


async def test_el_consejo_no_contradice_a_los_avisos(client):
    """Cable y Wi‑Fi en la misma red enorme son dos trozos de UNA red, y no se mira entera."""
    async def consejo():
        return (await client.get("/api/network/visibility")).json()["hint"]

    def trozo(n, entera="10.40.0.0/16", **mas):
        return ActiveSubnet(iface=f"eth{n}", local_ip=f"10.40.{n}.9", cidr=f"10.40.{n}.0/24", gateway=f"10.40.{n}.1",
                            host_count=254, full_cidr=entera, **mas)
    discovery._anotar_barrido(trozo(7), [], 0, 0, 0, False)
    discovery._anotar_barrido(trozo(9), [], 0, 0, 0, False)
    assert (await consejo()).startswith("¿Hay otro router en casa"), "una sola red, no dos"
    discovery._anotar_barrido(trozo(200, "10.50.0.0/16"), [], 0, 0, 0, False)
    assert await consejo() == ("Esta PC está conectada a 2 redes con direcciones distintas "
                               "(10.40.0.0/16 y 10.50.0.0/16).")
    # Ya está conectada a los dos: decirle que lo haga sobra, y el aviso ya cuenta qué pasa.
    otra = {"iface": "wifi", "local_ip": "10.40.7.8", "gateway": "10.40.7.1", "description": "Wi-Fi"}
    discovery._anotar_barrido(trozo(7), [], 0, 0, 0, False, otra_red=otra)
    assert await consejo() is None
