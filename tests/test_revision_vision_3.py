"""Fallos que demostro la tercera revision independiente de la vision de red, ya
corregidos, y los de su misma familia. Nada sale a la red."""
import types

import pytest

import agent.discovery as discovery
import agent.scanner_service as ss
from agent.virtual_networks import VirtualNetworks
from test_presencia_diaria import CASA as CASA_ESCANER
from test_presencia_diaria import ROUTER, TV, _servicio, _Tiempo
from test_revision_vision import _sub

CASA = _sub("192.168.0.0/24", "192.168.0.83", "192.168.0.1")


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")


def _avisos_de(red):
    return {a["kind"]: a["text"] for a in red["notices"]}


def _anotar(sub, entradas, direct, sendarp, ciego, **kw):
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(sub, entradas, direct, direct, sendarp, ciego, gen=gen, **kw)
    discovery._terminar_barrido(gen)


# --------------------------------------------------------------------------- #
# H1. "Se completo" solo si se pregunto a todas
# --------------------------------------------------------------------------- #
async def test_si_sendarp_encontro_a_alguien_pero_no_completo_no_dice_que_se_completo(client):
    _anotar(_sub("10.0.0.0/24", "10.0.0.5", "10.0.0.1"),
            [{"ip": f"10.0.0.{i}"} for i in range(1, 23)], 20, 1, True,
            completa=False, sin_preguntar=200, motivo="plazo")
    avisos = _avisos_de((await client.get("/api/network/visibility")).json()["networks"][0])
    assert "se completó" not in avisos["npcap_sin_router"]
    assert avisos["npcap_sin_router"].endswith("no se pudo completar preguntando uno a uno con "
                                               "Windows.")
    assert "200 sin preguntar" in avisos["incompleto"]


async def test_control_si_se_completo_lo_dice(client):
    _anotar(_sub("10.0.0.0/24", "10.0.0.5", "10.0.0.1"),
            [{"ip": f"10.0.0.{i}"} for i in range(1, 23)], 20, 2, True)
    avisos = _avisos_de((await client.get("/api/network/visibility")).json()["networks"][0])
    assert avisos["npcap_sin_router"].endswith("la lista se completó preguntando uno a uno con "
                                               "Windows.")
    assert "incompleto" not in avisos


# --------------------------------------------------------------------------- #
# H2. Un fallo no se explica como "no dio tiempo", ni con cifras 0/0
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("directos", [[], [{"ip": "192.168.0.6", "mac": "AA:BB:CC:00:00:06"}]])
async def test_un_fallo_de_windows_se_explica_como_fallo(client, windows, monkeypatch, directos):
    """Con la tabla y SendARP rotos. (Antes bastaba la tabla: desde la
    verificacion final, con la tabla rota SendARP se intenta igual.)"""
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet",
                        lambda cidr, iface=None, timeout=3.0: list(directos))

    def tabla_rota(*a, **k):
        raise OSError("netsh colgado")

    def roto(*a, **k):
        raise OSError("iphlpapi no responde")
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", tabla_rota)
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", roto)
    discovery.discover(subnets=[CASA], resolve_hostnames=False)
    red = (await client.get("/api/network/visibility")).json()["networks"][0]
    texto = _avisos_de(red)["incompleto"]
    assert red["complete"] is False and red["incomplete_reason"] == "fallo"
    assert "No dio tiempo" not in texto and "0 sin preguntar" not in texto
    assert texto.startswith("Falló la consulta a Windows (iphlpapi no responde)")


def _discover_ciego_con(monkeypatch, sendarp):
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [])
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", sendarp)
    discovery.discover(subnets=[CASA], resolve_hostnames=False)
    return discovery.ultimos_barridos()[0]


def test_si_sendarp_no_informa_de_su_cobertura_no_se_da_por_completa(windows, monkeypatch):
    registro = _discover_ciego_con(monkeypatch, lambda *a, **k: [])
    assert registro["complete"] is False and registro["incomplete_reason"] == "fallo"


def test_el_cierre_a_mitad_de_barrido_se_explica_como_cierre(windows, monkeypatch):
    def cerrando(*a, **k):
        raise RuntimeError("cannot schedule new futures after interpreter shutdown")
    registro = _discover_ciego_con(monkeypatch, cerrando)
    assert registro["complete"] is False and registro["incomplete_reason"] == "parada"
    assert discovery.motivo_incompleto(CASA.cidr) == "el barrido se cortó al cerrar la aplicación"


def test_una_pregunta_de_sendarp_que_falla_no_cuenta_como_no_contesta(windows, monkeypatch):
    def a_veces(ip):
        if ip == "192.168.0.7":
            raise OSError("iphlpapi")
        return "94:F3:92:D0:0A:12" if ip == "192.168.0.1" else None
    monkeypatch.setattr(discovery, "_sendarp", a_veces)
    resumen = {}
    filas = discovery.windows_sendarp_scan_subnet("192.168.0.0/28", "192.168.0.83",
                                                  gateway="192.168.0.1", workers=2,
                                                  resumen=resumen)
    assert filas == [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}]
    assert resumen["fallidas"] == 1 and resumen["completa"] is False
    assert resumen["motivo"] == "fallo", "no se da de baja a quien no se pudo preguntar"


async def test_preguntas_fallidas_lo_dicen_con_su_cifra(client):
    _anotar(CASA, [{"ip": "192.168.0.1"}], 0, 1, True, completa=False, fallidas=3,
            motivo="fallo")
    texto = _avisos_de((await client.get("/api/network/visibility")).json()["networks"][0])[
        "incompleto"]
    assert texto == ("Falló la consulta a Windows (3 preguntas fallaron): en este barrido no "
                     "se dan bajas en esta red.")


def test_la_red_demasiado_grande_lo_dice(windows, monkeypatch):
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: None)
    resumen = {}
    discovery.windows_sendarp_scan_subnet("10.20.0.0/28", "10.20.0.5", max_hosts=4,
                                          workers=2, resumen=resumen)
    assert resumen["motivo"] == "limite" and resumen["sin_preguntar"] == 9


def test_sin_tiempo_el_motivo_es_el_plazo(windows, monkeypatch):
    import time
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: time.sleep(0.3))
    resumen = {}
    discovery.windows_sendarp_scan_subnet("10.20.0.0/28", "10.20.0.5", budget=0.1, workers=2,
                                          resumen=resumen)
    assert resumen["motivo"] == "plazo"


def test_con_la_parada_puesta_el_motivo_es_la_parada(windows):
    discovery.interrumpir_barridos()
    resumen = {}
    try:
        discovery.windows_sendarp_scan_subnet("10.20.0.0/28", "10.20.0.5", resumen=resumen)
    finally:
        discovery.reanudar_barridos()
    assert resumen["motivo"] == "parada"


@pytest.mark.parametrize("motivo,esperado", [
    ("plazo", "No dio tiempo a preguntar a todas las direcciones del barrido (5 sin preguntar y "
              "2 sin respuesta a tiempo): en este barrido no se dan bajas en esta red."),
    # Ya no son «las 1024 primeras»: cada barrido sigue por donde se quedo el anterior.
    ("limite", "La red es demasiado grande: en cada barrido se pregunta solo a 1024 direcciones (5 "
               "sin preguntar y 2 sin respuesta a tiempo): en este barrido no se dan bajas en "
               "esta red."),
    ("parada", "El barrido se cortó al cerrar la aplicación: en este barrido no se dan bajas en "
               "esta red."),
])
async def test_cada_motivo_tiene_su_texto(client, motivo, esperado):
    _anotar(CASA, [{"ip": "192.168.0.1"}], 0, 1, True, completa=False, sin_preguntar=5,
            sin_respuesta=2, motivo=motivo)
    texto = _avisos_de((await client.get("/api/network/visibility")).json()["networks"][0])[
        "incompleto"]
    assert texto == esperado


def test_un_barrido_completo_no_trae_motivo():
    _anotar(CASA, [{"ip": "192.168.0.1"}], 1, 0, False, motivo="fallo", detalle="x")
    registro = discovery.ultimos_barridos()[0]
    assert registro["incomplete_reason"] is None and registro["incomplete_detail"] is None
    assert discovery.motivo_incompleto(CASA.cidr) is None


# --------------------------------------------------------------------------- #
# El escaner usa el mismo motivo para la red "ciega"
# --------------------------------------------------------------------------- #
def test_el_escaner_explica_la_red_ciega_con_el_motivo_real(db, monkeypatch):
    _Tiempo(monkeypatch)

    def descubrir(subnets=None, timeout=3.0, **_):
        gen = discovery._nuevo_barrido()
        entradas = [{"ip": d.ip, "mac": d.mac} for d in (ROUTER, TV)]
        discovery._anotar_barrido(CASA_ESCANER, entradas, 0, 0, 2, True, completa=False,
                                  motivo="fallo", detalle="iphlpapi no responde", gen=gen)
        discovery._terminar_barrido(gen)
        return [ROUTER, TV]
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA_ESCANER])
    monkeypatch.setattr(ss, "discover", descubrir)
    svc = _servicio(db)
    resumen = svc.scan_once()
    motivos = [b["reason"] for b in resumen.get("blind_networks", [])]
    assert motivos == ["falló la consulta a Windows (iphlpapi no responde)"]


# --------------------------------------------------------------------------- #
# Un barrido que falla no deja nada colgando
# --------------------------------------------------------------------------- #
class _Corte(BaseException):
    """Como un cierre a mitad de barrido: no la atrapa el `except Exception`."""


def test_un_barrido_que_falla_se_descarta(windows, monkeypatch):
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())

    def roto(cidr, iface=None, timeout=3.0):
        raise _Corte
    monkeypatch.setattr(discovery, "arp_scan_subnet", roto)
    with pytest.raises(_Corte):
        discovery.discover(subnets=[CASA], resolve_hostnames=False)
    assert discovery._EN_CURSO == {}


# --------------------------------------------------------------------------- #
# H3. Si no se pueden enumerar los adaptadores, se dice
# --------------------------------------------------------------------------- #
def test_si_falla_enumerar_los_adaptadores_lo_dice():
    def roto():
        raise OSError("WMI no responde")
    svc = VirtualNetworks(subnets_provider=roto, ifindex_provider=lambda: {},
                          neighbors_runner=lambda i: "", tailscale_runner=lambda: None,
                          sendarp=lambda ip: None)
    r = svc.status(force=True)
    assert r["networks"] == []
    assert r["error"] == "No se pudieron leer los adaptadores de red de esta PC: WMI no responde"


# --------------------------------------------------------------------------- #
# H4. Una pregunta que falla no cuenta como comprobada
# --------------------------------------------------------------------------- #
def test_una_pregunta_que_falla_no_cuenta_como_comprobada():
    subredes = [types.SimpleNamespace(description="ZeroTier Virtual Port", cidr="10.144.0.0/16",
                                      local_ip="10.144.147.210", gateway=None, iface="x")]
    tabla = "".join(f"  10.144.0.{n}  02-00-00-00-00-{n:02x}  Reachable\n" for n in range(10, 13))

    def preguntar(ip):
        if ip == "10.144.0.10":
            return "02:00:00:00:00:0A"
        raise OSError("SendARP no disponible")
    anotado = []
    svc = VirtualNetworks(subnets_provider=lambda: subredes,
                          ifindex_provider=lambda: {"10.144.147.210": 7},
                          neighbors_runner=lambda i: tabla, tailscale_runner=lambda: None,
                          sendarp=preguntar, on_check=anotado.append)
    red = svc.status(check=True)["networks"][0]
    estados = sorted(p["state"] for p in red["peers"])
    assert estados == ["en línea", "no se pudo comprobar", "no se pudo comprobar"]
    assert red["checked_count"] == 1 and anotado == [1]
