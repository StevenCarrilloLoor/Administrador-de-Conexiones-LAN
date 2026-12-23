"""La red que está detrás de otro router (agent/routed_presence.py): qué prueba que alguien está, por qué
tarjeta se llega y qué pasa cuando la PC cambia de red. Sin red: la sonda, Windows y el reloj son de mentira.

De dónde sale: en una casa real la tarjeta se guardaba por el número que le da Windows, ese número cambió y la
red de detrás dejó de mirarse sin que ninguna pantalla lo dijera. Y al mirarla a mano se vio lo segundo: ese
router acepta el puerto 443 para cualquier dirección, así que la sonda habría dado por presentes equipos que
no existen.
"""
from __future__ import annotations

import json
import random
import subprocess
from datetime import datetime, timezone

import pytest

from test_revision_panel import con_node, js  # noqa: F401

import agent.routed_presence as modulo
from agent.routed_presence import (
    DECOYS, FALSE_PORT_TTL, PROBE_PORTS, ROUTE_RETRY, RoutedPresenceService, RoutedSubnet, RouteInterface, pick_decoys,
)

DETRAS = RoutedSubnet("10.1.1.0/24", "192.168.0.100")
CABLE = RouteInterface(30, "192.168.0.109", "Ethernet", "Intel I226-V")
WIFI = RouteInterface(6, "192.168.0.110", "Wi-Fi", "Intel AX211")
VPN = RouteInterface(19, "10.8.0.2", "Trabajo", "Fortinet SSL VPN", 32, True)


class Red:
    """Lo que hay de verdad detrás del router, y por qué puertos miente él."""

    def __init__(self, equipos=None, miente=()):
        self.equipos = equipos or {}
        self.miente = set(miente)
        self.preguntadas: list[str] = []

    def lote(self, ips, *, ports=PROBE_PORTS, timeout=0.45):
        ips = list(ips)
        self.preguntadas += ips
        return {ip: {p: 3.0 for p in ports if p in self.miente or p in self.equipos.get(ip, ())} for ip in ips}

    def suelta(self, ip, *, ports=PROBE_PORTS, timeout=0.35):
        self.preguntadas.append(ip)
        abiertos = [p for p in ports if p in self.miente or p in self.equipos.get(ip, ())]
        return {"reachable": bool(abiertos), "port": abiertos[0] if abiertos else None, "source": "tcp-routed"}


class Windows:
    """route.exe con su propia tabla."""

    def __init__(self):
        self.tabla: set[tuple[str, str]] = set()
        self.falla = False

    def __call__(self, orden, **_):
        if orden[1] == "ADD":
            if self.falla:
                return subprocess.CompletedProcess(orden, 1, "", "La operación solicitada requiere elevación.")
            self.tabla.add((orden[2], orden[-1]))
        elif orden[1] == "DELETE":
            self.tabla.discard((orden[2], orden[-1]))
        return subprocess.CompletedProcess(orden, 0, "", "")


@pytest.fixture
def reloj():
    return {"t": 1000.0}


@pytest.fixture
def monta(monkeypatch, reloj):
    servicios = []

    def _monta(red, *, tarjetas=(CABLE, WIFI, VPN), automatica=CABLE, lote=True, windows=None, **mas):
        monkeypatch.setattr(modulo, "_scapy_open_ports_many", red.lote if lote else lambda *a, **k: None)
        monkeypatch.setattr(modulo, "tcp_presence_probe", red.suelta)
        servicio = RoutedPresenceService(
            [DETRAS], runner=windows or Windows(), probe=modulo.tcp_presence_probe, platform="win32",
            interface_resolver=lambda spec: automatica() if callable(automatica) else automatica,
            interfaces_provider=lambda: list(tarjetas() if callable(tarjetas) else tarjetas),
            clock=lambda: reloj["t"], rng=random.Random(7), **mas)
        servicio.start()
        servicios.append(servicio)
        return servicio

    yield _monta
    for servicio in servicios:
        servicio.stop()


def _fila(ip, n=1):
    return {"mac": f"7E:00:00:00:00:{n:02X}", "ip": ip, "last_seen": "2026-08-01T00:00:00+00:00"}


# --------------------------------------------------------------------------- el router que contesta por todos
@pytest.mark.parametrize("lote", [True, False], ids=["npcap", "winsock"])
def test_un_router_que_acepta_por_cualquiera_no_inventa_equipos(monta, lote):
    servicio = monta(Red(miente={443}), lote=lote)
    assert servicio.probe_known([_fila("10.1.1.146"), _fila("10.1.1.150", 2)]) == []
    ruta = servicio.status["routes"][0]
    assert ruta["false_ports"] == [443] and ruta["answers"] is False


@pytest.mark.parametrize("lote", [True, False], ids=["npcap", "winsock"])
def test_y_el_que_contesta_por_su_cuenta_si_sale(monta, lote):
    servicio = monta(Red({"10.1.1.146": {62078, 443}}, miente={443}), lote=lote)
    vistos = servicio.probe_known([_fila("10.1.1.146"), _fila("10.1.1.150", 2)])
    assert [d.ip for d in vistos] == ["10.1.1.146"]
    assert servicio.status["routes"][0]["answers"] is True


@pytest.mark.parametrize("lote", [True, False], ids=["npcap", "winsock"])
def test_con_un_router_honrado_todo_sigue_igual(monta, lote):
    servicio = monta(Red({"10.1.1.146": {443}, "10.1.1.150": {80}}), lote=lote)
    assert len(servicio.probe_known([_fila("10.1.1.146"), _fila("10.1.1.150", 2), _fila("10.1.1.9", 3)])) == 2
    assert servicio.status["routes"][0]["false_ports"] == []


def test_un_solo_senuelo_que_contesta_es_un_equipo_sin_conocer_y_no_una_mentira(monta):
    """Con mala suerte, una dirección «de nadie» es de alguien que aún no se ha visto."""
    red = Red({"10.1.1.146": {443}})
    servicio = monta(red)
    otro = pick_decoys(DETRAS, ["10.1.1.146"], rng=random.Random(7))[0]
    red.equipos[otro] = {443}
    assert [d.ip for d in servicio.probe_known([_fila("10.1.1.146")])] == ["10.1.1.146"]


def test_el_puerto_mentiroso_se_recuerda_aunque_en_una_ronda_no_mienta(monta, reloj):
    red = Red(miente={443})
    servicio = monta(red)
    servicio.probe_known([_fila("10.1.1.146")])
    red.miente, red.equipos = set(), {"10.1.1.146": {443}}
    assert servicio.probe_known([_fila("10.1.1.146")]) == [], "se perdieron las respuestas de los señuelos"
    reloj["t"] += FALSE_PORT_TTL + 1
    assert len(servicio.probe_known([_fila("10.1.1.146")])) == 1, "pasado un rato se le vuelve a creer"


def test_los_senuelos_no_son_de_nadie():
    conocidas = [f"10.1.1.{n}" for n in range(2, 200)]
    for semilla in range(50):
        senuelos = pick_decoys(DETRAS, conocidas, rng=random.Random(semilla))
        assert len(senuelos) == DECOYS == len(set(senuelos))
        assert not set(senuelos) & {*conocidas, "10.1.1.0", "10.1.1.1", "10.1.1.254", "10.1.1.255"}


def test_una_red_diminuta_no_rompe_la_eleccion():
    assert pick_decoys(RoutedSubnet("10.1.1.0/30", "192.168.0.100"), []) == []


def test_la_salud_tampoco_se_cree_el_puerto_mentiroso(monta, db, monkeypatch):
    """El ping de detrás no llega; la confirmación por TCP daba por vivo a quien no estaba, también con un rechazo."""
    import agent.network_insights as salud
    from db.repositories import DeviceMetricRepository, DeviceRepository
    servicio = monta(Red(miente={443}))
    servicio.probe_known([_fila("10.1.1.146")])
    equipo = DeviceRepository(db).upsert_seen("7E:00:00:00:00:01", "10.1.1.146", None, None, None, True,
                                              seen_at=datetime.now(timezone.utc))
    monkeypatch.setattr(salud, "ping_probe", lambda ip: {"reachable": False, "source": "icmp"})
    monkeypatch.setattr(salud, "known_tcp_ports", lambda perfil: [443])
    llamadas = []
    salud.DeviceHealthService(db, fallback_probe=servicio.probe_ip,
                              tcp_probe=lambda *a: llamadas.append(a) or {"reachable": True, "source": "tcp"}).refresh()
    assert not llamadas
    assert DeviceMetricRepository(db).latest_map()[equipo.device_id]["reachable"] is False


# --------------------------------------------------------------------------- la tarjeta por la que se llega
def test_si_la_tarjeta_elegida_ya_no_existe_usa_la_automatica_y_lo_dice(monta):
    windows = Windows()
    servicio = monta(Red(), interface_preference="29", windows=windows)
    estado = servicio.status
    assert estado["interface_missing"] is True and estado["interface_preference"] == "29"
    assert estado["routes"][0]["installed"] is True and estado["routes"][0]["interface_name"] == "Ethernet"
    assert windows.tabla == {("10.1.1.0", "30")}


def test_se_guarda_por_su_nombre_y_sigue_valiendo_cuando_windows_le_cambia_el_numero(monta):
    servicio = monta(Red())
    assert servicio.set_interface_preference("6")["interface_preference"] == "Wi-Fi"
    renombrada = RouteInterface(41, WIFI.local_ip, WIFI.name, WIFI.description)
    otra = monta(Red(), tarjetas=(CABLE, renombrada), interface_preference="Wi-Fi")
    assert otra.status["routes"][0]["interface_index"] == 41 and otra.status["interface_missing"] is False


@pytest.mark.parametrize("nombre", ["Red ; oficina", "Wi#Fi", "100%", "12"])
def test_un_nombre_que_config_ini_no_sabria_leer_se_guarda_por_numero(monta, nombre):
    rara = RouteInterface(44, "192.168.0.111", nombre)
    servicio = monta(Red(), tarjetas=(CABLE, rara))
    assert servicio.set_interface_preference("44")["interface_preference"] == "44"


def test_elegir_una_que_no_esta_se_rechaza_sin_tocar_la_que_hay(monta):
    windows = Windows()
    servicio = monta(Red(), windows=windows)
    with pytest.raises(ValueError, match="no está conectada"):
        servicio.set_interface_preference("Bluetooth")
    assert servicio.status["interface_preference"] == "auto" and windows.tabla == {("10.1.1.0", "30")}


# --------------------------------------------------------------------------- la PC cambia de red
class Subred:
    def __init__(self, local_ip, cidr="192.168.0.0/24"):
        self.local_ip, self.cidr = local_ip, cidr


def test_al_pasar_del_cable_al_wifi_la_ruta_se_muda(monta):
    actual = {"t": CABLE}
    windows = Windows()
    servicio = monta(Red(), automatica=lambda: actual["t"], windows=windows)
    assert servicio.follow_network([Subred(CABLE.local_ip)]) is False, "la primera vez solo toma nota"
    assert servicio.follow_network([Subred(CABLE.local_ip)]) is False
    actual["t"] = WIFI
    assert servicio.follow_network([Subred(WIFI.local_ip)]) is True
    assert windows.tabla == {("10.1.1.0", "6")}


def test_una_ruta_que_no_se_pudo_poner_se_reintenta_sin_insistir(monta, reloj):
    windows = Windows()
    windows.falla = True
    servicio = monta(Red(), windows=windows)
    red = [Subred(CABLE.local_ip)]
    assert servicio.follow_network(red) is True
    windows.falla = False
    assert servicio.follow_network(red) is False, "acaba de intentarlo"
    reloj["t"] += ROUTE_RETRY
    assert servicio.follow_network(red) is True and servicio.status["routes"][0]["installed"] is True
    assert servicio.follow_network(red) is False


def test_quedarse_un_momento_sin_red_no_deshace_nada(monta):
    windows = Windows()
    servicio = monta(Red(), windows=windows)
    servicio.follow_network([Subred(CABLE.local_ip)])
    assert servicio.follow_network([]) is False
    assert servicio.follow_network([Subred(CABLE.local_ip)]) is False and windows.tabla == {("10.1.1.0", "30")}


def test_en_otra_red_no_se_arrastra_lo_que_se_sabia_de_la_anterior(monta):
    """Dos routers distintos pueden tener la misma dirección: lo aprendido de uno no vale para el otro."""
    servicio = monta(Red({"10.1.1.146": {80}}, miente={443}))
    servicio.follow_network([Subred(CABLE.local_ip)])
    servicio.probe_known([_fila("10.1.1.146")])
    ruta = servicio.status["routes"][0]
    assert (ruta["false_ports"], ruta["answers"]) == ([443], True)
    servicio.follow_network([Subred("192.168.0.50")])
    ruta = servicio.status["routes"][0]
    assert (ruta["false_ports"], ruta["answers"]) == ([], False)


# --------------------------------------------------------------------------- lo que dice el escáner
def test_cada_barrido_le_dice_a_la_red_de_detras_por_donde_sale_la_pc(db, monkeypatch):
    import agent.scanner_service as escaner
    from agent.interfaces import ActiveSubnet

    class Enrutada:
        status = {"routes": []}
        seguidas: list = []

        def follow_network(self, subredes):
            self.seguidas.append([s.cidr for s in subredes])

        def probe_known(self, filas):
            return []

    red = ActiveSubnet("cable", "192.168.50.5", "192.168.50.0/24", "192.168.50.1", 254)
    monkeypatch.setattr(escaner, "list_active_subnets", lambda *a, **k: [red])
    monkeypatch.setattr(escaner, "discover", lambda *a, **k: [])
    enrutada = Enrutada()
    escaner.ScannerService(db, routed_presence=enrutada).scan_once()
    assert enrutada.seguidas == [["192.168.50.0/24"]]


@pytest.mark.parametrize("contesta, ciega", [(False, True), (True, False), (None, False)])
def test_sin_nadie_que_conteste_de_verdad_la_red_no_se_da_por_mirada(db, contesta, ciega):
    from agent.scanner_service import ScannerService

    class Enrutada:
        status = {"routes": [{"cidr": "10.1.1.0/24", "gateway": "192.168.0.100", "installed": True,
                              **({} if contesta is None else {"answers": contesta})}]}

    escaner = ScannerService(db, routed_presence=Enrutada())
    _, ciegas, _ = escaner._observability([], {"192.168.0.100"}, True)
    assert ("10.1.1.0/24" in ciegas) is ciega
    if ciega:
        assert "no se ve quién está" in ciegas["10.1.1.0/24"]["reason"]


# --------------------------------------------------------------------------- lo que enseña Ajustes
_TARJETAS = [{"index": 30, "name": "Ethernet", "local_ip": "192.168.0.109", "is_virtual": False, "recommended": True},
             {"index": 6, "name": "Wi-Fi", "local_ip": "192.168.0.110", "is_virtual": False, "recommended": False}]
_RUTA = {"cidr": "10.1.1.0/24", "gateway": "192.168.0.100", "installed": True, "error": None, "interface_index": 30,
         "interface_name": "Ethernet", "interface_ip": "192.168.0.109", "false_ports": [], "answers": True}


def _ajustes(js, preferencia, **ruta):
    cuerpo = {"enabled": True, "interface_preference": preferencia, "interfaces": _TARJETAS, "routes": [{**_RUTA, **ruta}]}
    return js(f"""
      __respuestas["GET /api/network/routed-interface"] = {{ body: {json.dumps(cuerpo)} }};
      await loadRoutedInterface(); await loadRoutedInterface();
      const s = __el("#routed-interface-select"), b = __el("#routed-interface-status");
      return {{ html: s.innerHTML, valor: s.value, texto: b.textContent, clase: b.className }};""")


@pytest.mark.parametrize("preferencia, valor", [("auto", "auto"), ("Wi-Fi", "6"), ("wi-fi", "6"), ("6", "6"),
                                                ("192.168.0.110", "6")])
def test_ajustes_ensena_la_tarjeta_elegida_se_guardara_como_se_guardara(js, preferencia, valor):
    r = _ajustes(js, preferencia)
    assert r["valor"] == valor and "ya no está" not in r["html"] + r["texto"] and "good" in r["clase"]


def test_ajustes_dice_que_la_tarjeta_elegida_ya_no_esta(js):
    """Enseñaba «Automático», así que nadie pulsaba «Aplicar», que era lo que lo arreglaba."""
    r = _ajustes(js, "29 <b>")
    assert r["valor"] == "29 <b>" and r["html"].count("ya no está") == 1 and "<b>" not in r["html"]
    assert "ya no está conectada" in r["texto"] and "elige Automático" in r["texto"] and "good" not in r["clase"]


def test_ajustes_dice_que_el_router_contesta_por_todos(js):
    assert "contesta él mismo por el puerto 443" in _ajustes(js, "auto", false_ports=[443])["texto"]


async def test_por_la_api_se_guarda_el_nombre_y_no_el_numero(client, app, monkeypatch):
    from api.config import Config
    guardado, comprobado = [], []
    monkeypatch.setattr(Config, "check_routed_interface", classmethod(lambda cls, v: comprobado.append(v)))
    monkeypatch.setattr(Config, "save_routed_interface", classmethod(lambda cls, v: guardado.append(v)))
    monkeypatch.setattr(app.state, "routed_presence", RoutedPresenceService(
        [], platform="win32", runner=Windows(), interface_resolver=lambda s: CABLE,
        interfaces_provider=lambda: [CABLE, WIFI]))
    monkeypatch.setattr(app.state.scanner, "scan_once", lambda: {})
    r = await client.put("/api/network/routed-interface", json={"interface": "6"})
    assert r.status_code == 200, r.text
    assert guardado == ["Wi-Fi"] == comprobado, "se comprueba lo que de verdad se va a escribir"
    r = await client.put("/api/network/routed-interface", json={"interface": "99"})
    assert r.status_code == 400 and "no está conectada" in r.json()["detail"] and guardado == ["Wi-Fi"]
