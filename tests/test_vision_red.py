"""Ampliar la vision de la LAN fisica sin salir a la red en las pruebas.

Contexto medido el 2026-10-15/16 en la red del usuario (192.168.0.0/24):
* por cable, Npcap, la tabla de Windows y SendARP veian ~51 equipos;
* en un arranque con Npcap ciego (directo=0) el panel mostro "2 en linea": las
  dos impresoras que estaban en la cache de Windows como Stale.
"""
import logging
import time
import types

import pytest

import agent.discovery as discovery
from agent.discovery import (_npcap_ciego, windows_neighbor_scan_subnet as _neighbor_real,
                             windows_sendarp_scan_subnet)
from agent.interfaces import ActiveSubnet

SUB = ActiveSubnet(iface="eth0", local_ip="192.168.0.83", cidr="192.168.0.0/24",
                   gateway="192.168.0.1", host_count=254)


_NETSH_REAL = discovery._tabla_de_netsh       # antes de que conftest lo sustituya


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "_tabla_de_netsh", _NETSH_REAL)      # con subprocess de mentira


# --------------------------------------------------------------------------- #
# Cuando hace falta el plan B
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("directos, ciego", [
    ([], True),                                                        # nadie contesto
    ([{"ip": "192.168.0.6", "mac": "58:38:79:D0:0B:29"}], True),        # sin el router
    ([{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}], False),       # el router contesto
])
def test_npcap_ciego_es_no_oir_ni_al_router(directos, ciego):
    assert _npcap_ciego(SUB, directos) is ciego


def test_sin_router_en_la_subred_basta_con_que_alguien_conteste():
    sin_gw = ActiveSubnet(iface="eth1", local_ip="10.0.0.2", cidr="10.0.0.0/30",
                          gateway=None, host_count=2)
    assert _npcap_ciego(sin_gw, [{"ip": "10.0.0.1", "mac": "AA:00:00:00:00:01"}]) is False
    fuera = ActiveSubnet(iface="eth2", local_ip="10.1.0.2", cidr="10.1.0.0/24",
                         gateway="10.9.9.9", host_count=254)
    assert _npcap_ciego(fuera, [{"ip": "10.1.0.5", "mac": "AA:00:00:00:00:05"}]) is False


# --------------------------------------------------------------------------- #
# Barrido por SendARP
# --------------------------------------------------------------------------- #
def test_sendarp_pregunta_primero_al_router_y_descarta_lo_propio(windows, monkeypatch):
    preguntadas = []
    respuestas = {"192.168.0.1": "94:F3:92:D0:0A:12", "192.168.0.6": "58:38:79:D0:0B:29",
                  "192.168.0.81": "B8:F7:75:D0:6C:DB",      # el Wi-Fi de esta PC, desconectado
                  "192.168.0.9": "00:00:00:00:00:00"}

    def falso(ip):
        preguntadas.append(ip)
        return respuestas.get(ip)
    monkeypatch.setattr(discovery, "_sendarp", falso)
    filas = windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83", gateway="192.168.0.1",
                                        own_macs={"B8:F7:75:D0:6C:DB", "18:3D:2D:D0:4B:BC"},
                                        workers=1)
    assert preguntadas[0] == "192.168.0.1", "el router primero"
    assert "192.168.0.83" not in preguntadas, "no se pregunta por la IP de esta PC"
    assert {"192.168.0.0", "192.168.0.255"}.isdisjoint(preguntadas)
    assert len(preguntadas) == 253
    assert sorted(f["ip"] for f in filas) == ["192.168.0.1", "192.168.0.6"]


def test_sendarp_respeta_el_plazo_y_no_da_por_ausente_lo_no_preguntado(windows, monkeypatch, caplog):
    def lento(ip):
        if ip == "192.168.0.1":
            return "94:F3:92:D0:0A:12"
        time.sleep(0.2)
        return None
    monkeypatch.setattr(discovery, "_sendarp", lento)
    inicio = time.perf_counter()
    with caplog.at_level(logging.INFO, logger="lanmanager.discovery"):
        filas = windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83",
                                            gateway="192.168.0.1", budget=0.5, workers=4)
    assert time.perf_counter() - inicio < 2.0, "el plazo corta la espera"
    assert filas == [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}]
    assert "sin preguntar" in caplog.text and "no se dan bajas" in caplog.text


def test_sendarp_con_subredes_grandes_avisa_del_tope(windows, monkeypatch, caplog):
    preguntadas = []
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: preguntadas.append(ip))
    with caplog.at_level(logging.INFO, logger="lanmanager.discovery"):
        windows_sendarp_scan_subnet("10.20.0.0/22", "10.20.0.5", gateway="10.20.3.254",
                                    max_hosts=100, workers=8)
    assert len(preguntadas) == 100 and preguntadas[0] == "10.20.3.254"
    assert "se preguntan las 100 primeras de 1021" in caplog.text


def test_sendarp_fuera_de_windows_no_hace_nada(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "linux")
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: pytest.fail("no debe preguntar"))
    assert windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83") == []


def test_un_fallo_de_sendarp_en_una_ip_no_tumba_el_barrido(windows, monkeypatch):
    def a_veces(ip):
        if ip.endswith(".7"):
            raise OSError("iphlpapi")
        return "AA:00:00:00:00:01" if ip == "192.168.0.1" else None
    monkeypatch.setattr(discovery, "_sendarp", a_veces)
    filas = windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83", gateway="192.168.0.1",
                                        workers=8)
    assert filas == [{"ip": "192.168.0.1", "mac": "AA:00:00:00:00:01"}]


# --------------------------------------------------------------------------- #
# discover(): el plan B solo cuando hace falta
# --------------------------------------------------------------------------- #
def _discover(monkeypatch, directos, sendarp, tabla=()):
    llamadas = []
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: list(directos))
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", lambda *a, **k: list(tabla))

    def falso_sendarp(cidr, local_ip, **kw):
        llamadas.append((cidr, kw.get("gateway")))
        return list(sendarp)
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", falso_sendarp)
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    devices = discovery.discover(subnets=[SUB], resolve_hostnames=False)
    return devices, llamadas


def test_con_npcap_ciego_se_ve_la_red_por_sendarp(monkeypatch, caplog):
    vivos = [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"},
             {"ip": "192.168.0.84", "mac": "20:4E:F6:D0:0A:14"}]
    with caplog.at_level(logging.INFO, logger="lanmanager.discovery"):
        devices, llamadas = _discover(monkeypatch, [], vivos)
    assert llamadas == [("192.168.0.0/24", "192.168.0.1")]
    assert sorted(d.ip for d in devices) == ["192.168.0.1", "192.168.0.84"]
    assert next(d for d in devices if d.ip == "192.168.0.1").is_gateway
    assert "directo=0, Windows=0, dudosos=0, SendARP=2, total=2" in caplog.text


def test_si_npcap_oye_al_router_no_se_gasta_el_plan_b(monkeypatch):
    """Con la tabla de Windows confirmando al router. (Antes valía una tabla vacía: desde
    dic-2026 una tabla que no confirma a nadie obliga a preguntar a toda la red; lo prueba
    test_barrido_sin_huecos.py.)"""
    router = [{"ip": "192.168.0.1", "mac": "00:11:22:33:44:01"}]
    devices, llamadas = _discover(monkeypatch, router,
                                  [{"ip": "192.168.0.99", "mac": "AA:00:00:00:00:99"}], router)
    assert llamadas == []
    assert [d.ip for d in devices] == ["192.168.0.1"]


def test_cerrar_la_app_en_mitad_del_barrido_no_deja_un_aviso_falso(monkeypatch, caplog):
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [])
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())

    def cerrado(*a, **k):
        raise RuntimeError("cannot schedule new futures after interpreter shutdown")
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", cerrado)
    with caplog.at_level(logging.DEBUG, logger="lanmanager.discovery"):
        assert discovery.discover(subnets=[SUB], resolve_hostnames=False) == []
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# --------------------------------------------------------------------------- #
# La tabla de vecinos se lee del adaptador por el que enruta Windows
# --------------------------------------------------------------------------- #
def test_se_lee_la_tabla_del_adaptador_por_el_que_salen_los_paquetes(windows, monkeypatch):
    class Socket:
        def __init__(self, *a):
            pass

        def settimeout(self, t):
            pass

        def sendto(self, data, destino):
            pass

        def close(self):
            pass
    ordenes = []

    def run(args, **kw):
        ordenes.append(args)
        return types.SimpleNamespace(returncode=0, stdout=(
            "Internet Address   Physical Address   Type\n"
            "192.168.0.1        94-f3-92-d0-0a-12  Reachable\n"
            "192.168.0.3        00-26-73-d0-60-bd  Stale\n"))
    monkeypatch.setattr(discovery.socket, "socket", Socket)
    monkeypatch.setattr(discovery.subprocess, "run", run)
    monkeypatch.setattr(discovery.time, "sleep", lambda s: None)
    monkeypatch.setattr(discovery, "_best_interface_index",
                        lambda ip: 28 if ip == "192.168.0.1" else None)
    monkeypatch.setattr(discovery, "_windows_interface_index", lambda iface: 5)   # el de Npcap
    filas = _neighbor_real("192.168.0.0/24", "192.168.0.83", iface="wifi", gateway="192.168.0.1")
    assert ordenes[0][-1] == "interface=28", "la del cable, por donde salieron los paquetes"
    assert filas == [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}], "la Stale no cuenta"
