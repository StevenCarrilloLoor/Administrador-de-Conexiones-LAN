"""Fallos que demostro la segunda revision independiente del descubrimiento
ampliado y de las redes virtuales, ya corregidos. Nada sale a la red."""
import threading
import time
import types

import pytest

import agent.discovery as discovery
import agent.virtual_networks as vn
from test_revision_vision import _servicio_virtual, _sub

CASA = _sub("192.168.0.0/24", "192.168.0.83", "192.168.0.1")
OFICINA = _sub("10.20.0.0/22", "10.20.0.5", "10.20.3.254")


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")


def _barrido_terminado(*redes):
    gen = discovery._nuevo_barrido()
    for sub, ips in redes:
        discovery._anotar_barrido(sub, [{"ip": ip} for ip in ips], len(ips), len(ips), 0,
                                  False, gen=gen)
    discovery._terminar_barrido(gen)


# --------------------------------------------------------------------------- #
# 1. Mientras se barre, el diagnostico sigue ensenando el barrido anterior
# --------------------------------------------------------------------------- #
def test_mientras_se_barre_se_sigue_viendo_el_barrido_anterior():
    _barrido_terminado((CASA, ["192.168.0.1", "192.168.0.6"]))
    discovery._nuevo_barrido()                       # empieza otro y aun no anota nada
    assert [b["cidr"] for b in discovery.ultimos_barridos()] == ["192.168.0.0/24"]


def test_la_red_que_acaba_antes_no_borra_el_barrido_anterior_de_las_demas():
    """Con dos redes, la que terminaba primero sustituia su registro y, hasta que
    acababa la otra, el diagnostico no ensenaba ninguna de las dos."""
    _barrido_terminado((CASA, ["192.168.0.1", "192.168.0.6"]), (OFICINA, ["10.20.3.254"]))
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(CASA, [{"ip": "192.168.0.1"}], 1, 1, 0, False, gen=gen)
    vistas = {b["cidr"]: b["total"] for b in discovery.ultimos_barridos()}
    assert vistas == {"192.168.0.0/24": 2, "10.20.0.0/22": 1}, "el anterior, entero"
    discovery._terminar_barrido(gen)
    vistas = {b["cidr"]: b["total"] for b in discovery.ultimos_barridos()}
    assert vistas == {"192.168.0.0/24": 1}, "al terminar, solo lo de este barrido"


def test_un_barrido_viejo_que_acaba_tarde_no_pisa_al_nuevo():
    viejo = discovery._nuevo_barrido()
    discovery._anotar_barrido(OFICINA, [{"ip": "10.20.3.254"}], 1, 1, 0, False, gen=viejo)
    _barrido_terminado((CASA, ["192.168.0.1"]))
    discovery._terminar_barrido(viejo)
    assert [b["cidr"] for b in discovery.ultimos_barridos()] == ["192.168.0.0/24"]
    assert discovery._EN_CURSO == {}, "no se queda nada colgando"


def test_la_cobertura_que_lee_el_escaner_es_la_del_barrido_terminado():
    _barrido_terminado((CASA, ["192.168.0.1"]))
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(CASA, [{"ip": "192.168.0.1"}], 0, 0, 1, True, completa=False,
                              sin_preguntar=200, gen=gen)
    assert discovery.cobertura_completa(CASA.cidr) is True, "aun no ha terminado"
    discovery._terminar_barrido(gen)
    assert discovery.cobertura_completa(CASA.cidr) is False


async def test_el_diagnostico_no_sale_vacio_mientras_se_barre(client):
    _barrido_terminado((CASA, ["192.168.0.1", "192.168.0.6"]))
    discovery._nuevo_barrido()
    redes = (await client.get("/api/network/visibility")).json()["networks"]
    assert [r["cidr"] for r in redes] == ["192.168.0.0/24"]
    assert "gen" not in redes[0], "el numero interno no sale en la API"


def test_discover_publica_lo_que_vio_al_terminar(windows, monkeypatch):
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [
        {"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}])
    discovery.discover(subnets=[CASA], resolve_hostnames=False)
    assert [b["cidr"] for b in discovery.ultimos_barridos()] == ["192.168.0.0/24"]


# --------------------------------------------------------------------------- #
# 2. Si la tabla o SendARP fallan con Npcap ciego, la cobertura no es completa
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("falla", ["sendarp", "las dos"])
def test_con_npcap_ciego_un_fallo_deja_la_cobertura_incompleta(windows, monkeypatch, falla):
    """Si SendARP falla, la cobertura no es completa. (Antes habia un caso "solo
    la tabla": desde la verificacion final, con la tabla rota SendARP se intenta
    igual y, si pregunta a todas, la cobertura SI es completa; lo prueba
    test_revision_vision_4.)"""
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [])

    def roto(*a, **k):
        raise OSError("iphlpapi no responde")
    if falla == "las dos":
        monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", roto)
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", roto)
    discovery.discover(subnets=[CASA], resolve_hostnames=False)
    assert discovery.cobertura_completa(CASA.cidr) is False, "no se dan bajas a ciegas"


def test_control_con_npcap_funcionando_la_cobertura_es_completa(windows, monkeypatch):
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [
        {"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}])
    discovery.discover(subnets=[CASA], resolve_hostnames=False)
    assert discovery.cobertura_completa(CASA.cidr) is True


async def test_si_no_se_pudo_completar_el_aviso_no_dice_que_se_completo(client):
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(_sub("10.0.0.0/24", "10.0.0.5", "10.0.0.1"),
                              [{"ip": f"10.0.0.{i}"} for i in range(2, 22)], 20, 20, 0, True,
                              completa=False, gen=gen)
    discovery._terminar_barrido(gen)
    red = (await client.get("/api/network/visibility")).json()["networks"][0]
    texto = next(a["text"] for a in red["notices"] if a["kind"] == "npcap_sin_router")
    assert texto.endswith("no se pudo completar preguntando uno a uno con Windows.")


# --------------------------------------------------------------------------- #
# 3. Con la senal de parada ya puesta, SendARP no empieza
# --------------------------------------------------------------------------- #
def test_con_la_parada_puesta_no_se_pregunta_a_nadie(windows, monkeypatch):
    preguntas = []
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: preguntas.append(ip))
    discovery.interrumpir_barridos()
    resumen = {}
    try:
        filas = discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83",
                                                      gateway="192.168.0.1", resumen=resumen)
    finally:
        discovery.reanudar_barridos()
    assert filas == [] and preguntas == []
    assert resumen["completa"] is False


# --------------------------------------------------------------------------- #
# 4. Quien espera una lectura que falla recibe el error, no "no hay redes"
# --------------------------------------------------------------------------- #
class _CandadoQueAnota:
    """El candado del servicio, anotando que hilos lo tomaron: quien lo toma
    mientras el lider sigue leyendo ya ha decidido unirse."""

    def __init__(self, real):
        self.real, self.hilos = real, []

    def __enter__(self):
        self.real.acquire()
        self.hilos.append(threading.current_thread().name)
        return self

    def __exit__(self, *exc):
        self.real.release()


def test_quien_se_une_a_una_lectura_que_falla_recibe_el_error(monkeypatch):
    dentro = threading.Event()
    soltar = threading.Event()
    svc = _servicio_virtual(lambda ip: None, redes=1)
    candado = svc._lock = _CandadoQueAnota(svc._lock)
    lecturas = []

    def construir(*, check):
        lecturas.append(threading.current_thread().name)
        dentro.set()
        soltar.wait(5)
        raise OSError("netsh no responde")
    monkeypatch.setattr(svc, "_build", construir)
    resultados = []
    lider = threading.Thread(target=lambda: resultados.append(svc.status(check=True)),
                             name="lider")
    lider.start()
    assert dentro.wait(5)
    unido = threading.Thread(target=lambda: resultados.append(svc.status(check=True)),
                             name="unido")
    unido.start()
    limite = time.monotonic() + 5
    while "unido" not in candado.hilos and time.monotonic() < limite:
        time.sleep(0.01)
    assert "unido" in candado.hilos, "el segundo hilo llego mientras el lider leia"
    soltar.set()
    lider.join(5)
    unido.join(5)
    assert lecturas == ["lider"], "una sola lectura: el segundo se unio a ella"
    assert len(resultados) == 2
    for r in resultados:
        assert r["networks"] == [] and "netsh no responde" in r["error"]


def test_una_lectura_que_falla_sola_tambien_lo_dice(monkeypatch):
    svc = _servicio_virtual(lambda ip: None, redes=1)

    def construir(*, check):
        raise OSError("netsh no responde")
    monkeypatch.setattr(svc, "_build", construir)
    r = svc.status()
    assert r["error"].startswith("No se pudo leer el estado de las redes virtuales")


def test_si_la_espera_se_agota_lo_dice(monkeypatch):
    monkeypatch.setattr(vn, "JOIN_TIMEOUT", 0.2)
    soltar = threading.Event()
    svc = _servicio_virtual(lambda ip: soltar.wait(5), redes=1)
    lider = threading.Thread(target=svc.status, kwargs={"check": True})
    lider.start()
    time.sleep(0.1)
    r = svc.status(check=True)
    soltar.set()
    lider.join(10)
    assert r["networks"] == [] and "tardó demasiado" in r["error"]


# --------------------------------------------------------------------------- #
# 5. La comprobacion cuenta solo a quien de verdad se pregunto
# --------------------------------------------------------------------------- #
def test_los_que_no_dio_tiempo_a_preguntar_no_cuentan(monkeypatch):
    # El plazo vence cuando los 32 ya estan preguntando, no a los 0,3 s: con el PC cargado no llegaban a arrancar todos.
    preguntando, soltar, anotado = [], threading.Event(), []
    reloj = lambda: 0.0 if len(preguntando) < 32 else vn.CHECK_BUDGET + 1  # noqa: E731
    monkeypatch.setattr(vn, "time", types.SimpleNamespace(**{**vars(time), "monotonic": reloj}))

    def nadie_contesta(ip):
        preguntando.append(ip)
        soltar.wait(30)
    svc = _servicio_virtual(nadie_contesta, redes=1, pares=40, on_check=anotado.append)
    try:
        red = svc.status(check=True)["networks"][0]
    finally:
        soltar.set()
    estados = [p["state"] for p in red["peers"]]
    assert red["checked_count"] == 32, "el grupo tiene 32 hilos: a los otros 8 no se les llego"
    assert estados.count("sin respuesta a tiempo") == 32
    assert estados.count("sin comprobar: no dio tiempo") == 8
    assert anotado == [32]


def test_varias_comprobaciones_a_la_vez_se_anotan_una_vez(monkeypatch):
    anotado = []
    svc = _servicio_virtual(lambda ip: time.sleep(0.3), redes=1, pares=3,
                            on_check=anotado.append)
    hilos = [threading.Thread(target=svc.status, kwargs={"check": True}) for _ in range(3)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(5)
    assert anotado == [3], "solo la que pregunta de verdad"


def test_comprobar_sin_equipos_tambien_se_anota():
    anotado = []
    svc = _servicio_virtual(lambda ip: None, redes=1, pares=0, on_check=anotado.append)
    svc.status(check=True)
    assert anotado == [0]


def test_un_fallo_al_anotar_no_rompe_la_comprobacion():
    def roto(n):
        raise OSError("disco lleno")
    svc = _servicio_virtual(lambda ip: "02:00:00:00:00:0A", redes=1, pares=1, on_check=roto)
    par = svc.status(check=True)["networks"][0]["peers"][0]
    assert par["state"] == "en línea"
