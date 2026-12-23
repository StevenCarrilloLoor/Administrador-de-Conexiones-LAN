"""El barrido no se deja equipos conocidos sin decirlo.

Con Npcap oyendo al router, la red se daba por mirada entera aunque Npcap hubiera
oído a cinco equipos de veinticinco y la tabla de Windows no dijera nada: los otros
veinte recibían una baja que nadie había comprobado. Aquí se fija que:

* a los equipos vistos hace poco en ESA red que no contesten se les pregunta uno a uno;
* si la tabla de Windows falla o no confirma a nadie, se pregunta a toda la red;
* si esa confirmación no termina, el barrido queda a medias y no hay bajas;
* en una red grande, el que no dio tiempo a preguntar va primero la vez siguiente.

Nada sale a la red: Npcap, la tabla de Windows y SendARP son dobles.
"""
from __future__ import annotations

import time
from datetime import timedelta

import pytest

import agent.discovery as discovery
import agent.identity_service as identity
import agent.scanner_service as ss
from agent.interfaces import ActiveSubnet
from db.repositories import DailyPresenceRepository, DeviceRepository
from test_presencia_diaria import _servicio, _Tiempo

CIDR = "192.168.50.0/24"
PC, PC_MAC = "192.168.50.10", "00:11:22:33:44:10"
ROUTER, ROUTER_MAC = "192.168.50.1", "00:11:22:33:44:01"
OTRO_ROUTER_MAC = "00:11:22:33:55:01"
RED = ActiveSubnet(iface="wifi", local_ip=PC, cidr=CIDR, gateway=ROUTER, host_count=254,
                   description="Wi-Fi")


def _mac(n: int) -> str:
    return f"00:11:22:33:66:{n:02X}"


def _item(n: int) -> dict:
    return {"ip": f"192.168.50.{n}", "mac": _mac(n)}


EL_ROUTER = {"ip": ROUTER, "mac": ROUTER_MAC}


class _Red:
    """Lo que oye cada método. `vivos` = {ip: MAC} que contestan a SendARP."""

    def __init__(self):
        self.npcap: list[dict] = [EL_ROUTER]
        self.tabla: object = [EL_ROUTER]          # filas confirmadas, o la excepción que lanza
        self.dudosos: list[dict] = []
        self.vivos: dict[str, str] = {ROUTER: ROUTER_MAC}
        self.preguntadas: list[str] = []
        self.tarda = 0.0
        self.sendarp_roto = False


@pytest.fixture
def red(monkeypatch):
    r = _Red()

    def tabla(cidr, local_ip, *, dudosos=None, **k):
        if isinstance(r.tabla, BaseException):
            raise r.tabla
        if dudosos is not None:
            dudosos.extend(r.dudosos)
        return list(r.tabla)

    def sendarp(ip, origen=None):
        r.preguntadas.append(ip)
        if r.sendarp_roto:
            raise OSError("iphlpapi no responde")
        if r.tarda and ip not in r.vivos:
            time.sleep(r.tarda)
        return r.vivos.get(ip)
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda *a, **k: list(r.npcap))
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", tabla)
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    monkeypatch.setattr(discovery, "_local_macs", lambda: {PC_MAC})
    monkeypatch.setattr(discovery, "_macs_reclamadas", lambda: set())
    monkeypatch.setattr(discovery, "resolve_hostname", lambda ip: None)
    return r


def _conocidos(*numeros, gateway=ROUTER_MAC) -> list[dict]:
    return [{**_item(n), "gateway_mac": gateway} for n in numeros]


def _barrer(conocidos=()):
    vistos = discovery.discover(subnets=[RED], resolve_hostnames=False, conocidos=list(conocidos))
    return {d.ip for d in vistos}, discovery.ultimos_barridos()[0]


# --------------------------------------------------------------------------- #
# A los conocidos que faltan se les pregunta
# --------------------------------------------------------------------------- #
def test_a_los_conocidos_que_nadie_oyo_se_les_pregunta(red):
    """Npcap oye al router y a cinco; los otros veinte conocidos estaban en casa."""
    red.npcap = [EL_ROUTER, *(_item(n) for n in range(20, 25))]
    red.vivos.update({_item(n)["ip"]: _mac(n) for n in range(20, 45)})
    vistos, registro = _barrer(_conocidos(*range(20, 45)))
    assert len(vistos) == 26, "el router y los veinticinco"
    assert sorted(red.preguntadas) == sorted(_item(n)["ip"] for n in range(25, 45)), (
        "solo a los que faltaban, no a toda la red")
    assert registro["complete"] is True and registro["npcap_blind"] is False
    assert registro["sendarp"] == 20


def test_dudosos_y_conocidos_se_preguntan_juntos_y_una_vez(red):
    red.dudosos = [_item(30), _item(31)]
    _barrer(_conocidos(31, 32))
    assert sorted(red.preguntadas) == ["192.168.50.30", "192.168.50.31", "192.168.50.32"]


def test_a_quien_ya_confirma_windows_no_se_le_pregunta_otra_vez(red):
    red.tabla = [EL_ROUTER, _item(30)]
    vistos, _ = _barrer(_conocidos(30))
    assert vistos == {ROUTER, "192.168.50.30"} and red.preguntadas == []


def test_el_que_no_contesta_no_aparece_y_el_barrido_vale(red):
    """Control: apagado de verdad. Se le preguntó y no contestó, así que cuenta como ausente."""
    vistos, registro = _barrer(_conocidos(30))
    assert vistos == {ROUTER} and red.preguntadas == ["192.168.50.30"]
    assert registro["complete"] is True


def test_sin_nadie_que_falte_no_se_pregunta_nada(red):
    red.npcap = [EL_ROUTER, _item(20)]
    _, registro = _barrer(_conocidos(20))
    assert red.preguntadas == [] and registro["complete"] is True


@pytest.mark.parametrize("anotado, se_pregunta", [
    (ROUTER_MAC, True), (ROUTER_MAC.lower(), True), (None, True), (OTRO_ROUTER_MAC, False)])
def test_solo_se_pregunta_a_los_de_esta_red_fisica(red, anotado, se_pregunta):
    """El mismo rango en otra casa: esos equipos no están aquí. Sin red anotada, se pregunta."""
    _barrer(_conocidos(30, gateway=anotado))
    assert bool(red.preguntadas) is se_pregunta


def test_no_se_pregunta_a_esta_pc_ni_a_otras_redes(red):
    _barrer([{"ip": PC, "gateway_mac": None}, {"ip": "192.168.51.30", "gateway_mac": None},
             {"ip": "no es una ip"}, {"ip": None}])
    assert red.preguntadas == []


def test_un_barrido_sin_conocidos_sigue_funcionando(red):
    """La orden de consola llama a discover() sin ellos."""
    assert {d.ip for d in discovery.discover(subnets=[RED], resolve_hostnames=False)} == {ROUTER}


# --------------------------------------------------------------------------- #
# Una tabla de Windows que no dice nada no confirma nada
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("tabla", [[], OSError("netsh colgado"),
                                   [{"ip": "192.168.50.77", "mac": PC_MAC}]],
                         ids=["vacia", "rota", "solo un eco propio"])
def test_sin_la_tabla_de_windows_se_pregunta_a_toda_la_red(red, tabla):
    """Antes: con la tabla rota, «vistos 1, barrido completo» habiendo seis equipos."""
    red.tabla = tabla
    red.vivos.update({_item(n)["ip"]: _mac(n) for n in range(60, 65)})
    vistos, registro = _barrer()
    assert vistos == {ROUTER, *(_item(n)["ip"] for n in range(60, 65))}
    assert len(red.preguntadas) == 253 and registro["complete"] is True
    assert registro["npcap_blind"] is False, "Npcap sí oyó al router: el aviso no puede decir que no"


@pytest.mark.parametrize("oidos", [[], [_item(20)]], ids=["a nadie", "a uno, no al router"])
def test_con_npcap_sordo_se_pregunta_a_toda_la_red_aunque_la_tabla_valga(red, oidos):
    """Que Windows confirme al router no dice nada de los equipos con los que no habla."""
    red.npcap = oidos
    red.vivos.update({_item(n)["ip"]: _mac(n) for n in range(60, 65)})
    vistos, registro = _barrer()
    assert {_item(n)["ip"] for n in range(60, 65)} <= vistos and len(red.preguntadas) == 253
    assert registro["npcap_blind"] is True


async def test_el_aviso_no_culpa_a_npcap_si_lo_que_fallo_fue_la_tabla(red, client):
    red.tabla = OSError("netsh colgado")
    red.sendarp_roto = True
    _barrer()
    avisos = (await client.get("/api/network/visibility")).json()["networks"][0]["notices"]
    assert [a["kind"] for a in avisos] == ["incompleto"]


@pytest.mark.parametrize("tabla", [[], OSError("netsh colgado")])
def test_si_ademas_falla_sendarp_el_barrido_queda_a_medias(red, tabla):
    red.tabla = tabla
    red.sendarp_roto = True
    _, registro = _barrer()
    assert registro["complete"] is False and registro["incomplete_reason"] == "fallo"


# --------------------------------------------------------------------------- #
# Una confirmación que no termina no prueba que nadie se haya ido
# --------------------------------------------------------------------------- #
def test_si_la_confirmacion_no_termina_el_barrido_queda_a_medias(red, monkeypatch):
    monkeypatch.setattr(discovery, "SENDARP_DOUBTFUL_BUDGET", 0.15)
    red.tarda = 0.6
    _, registro = _barrer(_conocidos(30, 31))
    assert registro["complete"] is False and registro["incomplete_reason"] == "plazo"
    assert registro["unanswered"] == 2


def test_si_una_pregunta_de_la_confirmacion_falla_tampoco(red):
    red.sendarp_roto = True
    _, registro = _barrer(_conocidos(30))
    assert registro["complete"] is False and registro["failed"] == 1


@pytest.mark.parametrize("cerrando, motivo", [(False, "fallo"), (True, "parada")])
@pytest.mark.parametrize("donde", ["tabla", "confirmacion"])
def test_una_interrupcion_a_mitad_deja_el_barrido_a_medias(red, monkeypatch, donde, cerrando, motivo):
    corte = RuntimeError("can't start new thread")
    if donde == "tabla":
        red.tabla = corte
    else:
        def sin_hilos(*a, **k):
            raise corte
        monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", sin_hilos)
    if cerrando:
        discovery.interrumpir_barridos()
    try:
        _, registro = _barrer(_conocidos(30))
    finally:
        discovery.reanudar_barridos()
    assert registro["complete"] is False and registro["incomplete_reason"] == motivo


@pytest.mark.parametrize("cuantos, plazo", [(1, 6.0), (128, 6.0), (129, 12.0), (400, 15.0)])
def test_el_plazo_da_para_las_tandas_que_hacen_falta(cuantos, plazo):
    """Una IP que no contesta ocupa su hilo unos 3 s: con el plazo de una sola tanda, a más de
    128 ausentes no se terminaba nunca de preguntar y esa red no volvía a tener bajas."""
    assert discovery._plazo_de_confirmacion(cuantos) == plazo


def test_el_barrido_usa_ese_plazo(red, monkeypatch):
    plazos = []
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet",
                        lambda *a, budget=None, resumen=None, **k: plazos.append(budget) or [])
    _barrer(_conocidos(*range(20, 220)))
    assert plazos == [12.0]


# --------------------------------------------------------------------------- #
# Con un bloqueo activo
# --------------------------------------------------------------------------- #
def test_el_bloqueado_que_solo_se_oyo_como_eco_propio_se_pregunta(red):
    """Mientras esta PC bloquea a un móvil, Npcap oye en su IP un paquete de la propia PC. Ese
    eco no es el móvil: hay que preguntarle, y aceptar solo su MAC."""
    red.npcap = [EL_ROUTER, {"ip": "192.168.50.30", "mac": PC_MAC},
                 {"ip": "192.168.50.31", "mac": PC_MAC}]
    red.vivos.update({"192.168.50.30": _mac(30), "192.168.50.31": PC_MAC})
    vistos = {d.ip: d.mac for d in discovery.discover(
        subnets=[RED], resolve_hostnames=False, conocidos=_conocidos(30, 31))}
    assert vistos == {ROUTER: ROUTER_MAC, "192.168.50.30": _mac(30)}


# --------------------------------------------------------------------------- #
# En el escáner: a quién se considera conocido y qué pasa con las bajas
# --------------------------------------------------------------------------- #
def _guardar(db, n: int, visto, gateway=ROUTER_MAC) -> int:
    fila = DeviceRepository(db).upsert_seen(_mac(n), _item(n)["ip"], None, None, None, False,
                                            seen_at=visto).device_id
    if gateway:
        DailyPresenceRepository(db).set_gateways([(gateway, fila)])
    return fila


def test_el_escaner_pregunta_por_los_vistos_en_siete_dias_con_su_red(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _guardar(db, 30, tiempo.ahora - timedelta(days=6, hours=23))
    _guardar(db, 31, tiempo.ahora - timedelta(days=7, hours=1))
    _guardar(db, 32, tiempo.ahora - timedelta(hours=1), gateway=None)
    recibido = {}

    def descubrir(subnets=None, timeout=3.0, **kw):
        recibido.update(kw)
        return []
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [RED])
    monkeypatch.setattr(ss, "discover", descubrir)
    _servicio(db).scan_once()
    assert sorted((c["ip"], c["gateway_mac"]) for c in recibido["conocidos"]) == [
        ("192.168.50.30", ROUTER_MAC), ("192.168.50.32", None)]
    assert len(recibido["prioridad"]) == 3, "el orden del barrido entero sigue contando con todos"


def test_a_quien_se_anuncia_sin_estar_en_la_lista_se_le_pregunta(db, monkeypatch, red):
    """El .30 contesta por SSDP y Npcap no lo oye; el .31 solo sale en el anuncio de otro."""
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [RED])
    monkeypatch.setattr(identity, "mdns_discover", lambda: {ROUTER: {}, "192.168.50.31": {}, "10.9.9.9": {}})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {"192.168.50.30": []})
    monkeypatch.setattr(identity, "wsd_discover", lambda: {PC: []})
    monkeypatch.setattr(identity.IdentityService, "_probe_one", staticmethod(lambda ip: (None, [])))
    red.vivos["192.168.50.30"] = _mac(30)
    quien_es = identity.IdentityService(db)
    svc = _servicio(db, identity_service=quien_es)
    svc.scan_once()
    assert red.preguntadas == [], "todavía nadie se ha anunciado"
    quien_es.refresh()
    assert {d["ip"] for d in DeviceRepository(db).all()} == {ROUTER}, "un anuncio no crea ningún equipo"
    assert ROUTER not in quien_es._sin_ver, "a quien ya está en línea no hace falta"
    svc.scan_once()
    assert red.preguntadas == ["192.168.50.30", "192.168.50.31"], "ni a esta PC ni a otras redes"
    assert {d["ip"]: d["mac"] for d in DeviceRepository(db).all()} == {ROUTER: ROUTER_MAC, "192.168.50.30": _mac(30)}
    svc.scan_once()
    assert red.preguntadas.count("192.168.50.31") == 1, "al que no contestó no se le insiste en cada barrido"


def test_un_anuncio_con_muchas_direcciones_no_llena_el_barrido(db):
    quien_es = identity.IdentityService(db)
    quien_es._sin_ver = {f"192.168.50.{n}" for n in range(1, 250)}
    assert len(quien_es.oidos_sin_ver()) == identity.MAX_SIN_VER and quien_es.oidos_sin_ver() == []


def _bajas(db, monkeypatch, red, al_faltar) -> list[dict]:
    """Un equipo conocido deja de oírse por Npcap durante dos minutos y medio: ¿qué bajas salen?"""
    tiempo = _Tiempo(monkeypatch)
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [RED])
    red.npcap = [EL_ROUTER, _item(30)]
    svc = _servicio(db)
    assert svc.scan_once()["online_count"] == 2
    red.npcap = [EL_ROUTER]
    al_faltar()
    bajas = []
    for _ in range(5):                    # 150 s: de sobra más que el TTL de 90
        tiempo.avanzar(30)
        bajas += svc.scan_once()["disconnected"]
    return bajas


def test_un_conocido_que_npcap_deja_de_oir_no_recibe_la_baja(db, monkeypatch, red):
    def sigue_en_casa():
        red.vivos["192.168.50.30"] = _mac(30)
    assert _bajas(db, monkeypatch, red, sigue_en_casa) == []


def test_control_si_de_verdad_se_fue_hay_una_baja_real(db, monkeypatch, red):
    bajas = _bajas(db, monkeypatch, red, lambda: None)
    assert [b["mac"] for b in bajas] == [_mac(30)] and not bajas[0].get("unobserved")


@pytest.mark.parametrize("rota", ["tabla y sendarp", "solo sendarp"])
def test_si_windows_no_contesta_no_hay_ninguna_baja_real(db, monkeypatch, red, rota):
    """Sin poder preguntar no se sabe si se fue: la sesión se cierra como inferida, sin aviso."""
    def romper():
        red.sendarp_roto = True
        if rota.startswith("tabla"):
            red.tabla = OSError("netsh colgado")
    assert all(b.get("unobserved") for b in _bajas(db, monkeypatch, red, romper))
