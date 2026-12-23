"""Fallos que demostro la verificacion final del frente de vision de red (cuatro
lentes, cada hallazgo con su refutador), ya corregidos. Nada sale a la red:
Npcap, la tabla de Windows, SendARP (la DLL entera) y los sockets son dobles."""
import ctypes
import socket
import struct
import subprocess
import threading
import time
import types

import pytest

import agent.discovery as discovery
import agent.virtual_networks as vn
from test_revision_vision import _servicio_virtual, _sub

# Los originales, antes de que el fixture autouse de conftest los sustituya.
_SENDARP_REAL = discovery._sendarp
_TABLA_REAL = discovery.windows_neighbor_scan_subnet
_NETSH_REAL = discovery._tabla_de_netsh

CASA = _sub("192.168.0.0/24", "192.168.0.83", "192.168.0.1")


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "_tabla_de_netsh", _NETSH_REAL)      # con subprocess de mentira


class _IphlpapiFalsa:
    """Sustituye a ctypes.windll.iphlpapi: {ip: (codigo, mac)}; el resto, 67
    (ERROR_BAD_NET_NAME: nadie contesto, lo medido en esta PC)."""

    def __init__(self, respuestas):
        self.respuestas = respuestas

    def SendARP(self, destino, origen, pbuf, plen):
        ip = socket.inet_ntoa(struct.pack("<I", destino))
        codigo, mac = self.respuestas.get(ip, (67, None))
        if codigo == 0:
            for i, b in enumerate(bytes.fromhex(mac.replace(":", ""))):
                pbuf._obj[i] = b
            plen._obj.value = 6
        return codigo


class _Socket:
    def __init__(self, *a):
        pass

    def settimeout(self, t):
        pass

    def sendto(self, d, destino):
        pass

    def close(self):
        pass


# --------------------------------------------------------------------------- #
# P1 (endurecimiento). Solo "nadie contesto" es "no contesta"
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("codigo,esperado", [(67, None), (31, None)])
def test_los_codigos_de_sin_respuesta_son_no_contesta(monkeypatch, codigo, esperado):
    monkeypatch.setattr(ctypes.windll, "iphlpapi",
                        _IphlpapiFalsa({"192.168.0.7": (codigo, None)}), raising=False)
    assert _SENDARP_REAL("192.168.0.7") is esperado


@pytest.mark.parametrize("codigo", [1231, 87, 50, 1168])
def test_otro_codigo_es_una_pregunta_fallida(monkeypatch, codigo):
    monkeypatch.setattr(ctypes.windll, "iphlpapi",
                        _IphlpapiFalsa({"192.168.0.7": (codigo, None)}), raising=False)
    with pytest.raises(OSError):
        _SENDARP_REAL("192.168.0.7")


def test_una_respuesta_devuelve_su_mac(monkeypatch):
    monkeypatch.setattr(ctypes.windll, "iphlpapi",
                        _IphlpapiFalsa({"192.168.0.1": (0, "94:F3:92:D0:0A:12")}), raising=False)
    assert _SENDARP_REAL("192.168.0.1") == "94:F3:92:D0:0A:12"


def test_un_codigo_de_fallo_no_da_la_cobertura_por_completa(windows, monkeypatch):
    """El escenario del revisor: el router contesta y la TV vigilada devuelve un
    fallo de Windows. Antes salia completa y la TV acababa con baja real."""
    monkeypatch.setattr(ctypes.windll, "iphlpapi", _IphlpapiFalsa({
        "192.168.0.1": (0, "94:F3:92:D0:0A:12"), "192.168.0.80": (1231, None)}), raising=False)
    monkeypatch.setattr(discovery, "_sendarp", _SENDARP_REAL)
    resumen = {}
    discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83",
                                          gateway="192.168.0.1", resumen=resumen)
    assert resumen["fallidas"] == 1 and resumen["completa"] is False
    assert resumen["motivo"] == "fallo"


# --------------------------------------------------------------------------- #
# B. Con Npcap ciego, si la tabla falla, SendARP se intenta igual
# --------------------------------------------------------------------------- #
def test_con_npcap_ciego_y_la_tabla_rota_sendarp_se_intenta_igual(windows, monkeypatch):
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [])

    def tabla(*a, **k):
        raise subprocess.TimeoutExpired(cmd="netsh", timeout=5)
    llamadas = []

    def confirmar(cidr, local_ip, *, resumen=None, **k):
        llamadas.append(cidr)
        resumen.update(total=253, preguntadas=253, sin_preguntar=0, sin_respuesta=0,
                       fallidas=0, completa=True, motivo=None)
        return [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}]
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", tabla)
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", confirmar)
    vistos = discovery.discover(subnets=[CASA], resolve_hostnames=False)
    assert llamadas == ["192.168.0.0/24"], "SendARP es lo unico que queda"
    assert [d.ip for d in vistos] == ["192.168.0.1"]
    assert discovery.cobertura_completa(CASA.cidr) is True


def _tabla_con(monkeypatch, run, *, socket_roto=False):
    monkeypatch.setattr(discovery, "_best_interface_index", lambda ip: 7)
    monkeypatch.setattr(discovery.time, "sleep", lambda s: None)

    def roto(*a):
        raise OSError("sin sockets")
    monkeypatch.setattr(discovery.socket, "socket", roto if socket_roto else _Socket)
    monkeypatch.setattr(discovery.subprocess, "run", run)
    dudosos = []
    return _TABLA_REAL("192.168.0.0/24", "192.168.0.83", gateway="192.168.0.1",
                       dudosos=dudosos), dudosos


def test_netsh_colgado_pasa_a_arp_a(windows, monkeypatch):
    ordenes = []

    def run(args, **kw):
        ordenes.append(args[0])
        if args[0] == "netsh":
            raise subprocess.TimeoutExpired(cmd="netsh", timeout=5)
        return types.SimpleNamespace(returncode=0,
                                     stdout="  192.168.0.3     00-26-73-d0-60-bd     dynamic\n")
    filas, dudosos = _tabla_con(monkeypatch, run)
    assert ordenes == ["netsh", "arp"]
    assert filas == [] and dudosos == [{"ip": "192.168.0.3", "mac": "00:26:73:D0:60:BD"}]


def test_si_tambien_falla_arp_a_la_tabla_sale_vacia_sin_lanzar(windows, monkeypatch):
    def run(args, **kw):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=5)
    assert _tabla_con(monkeypatch, run) == ([], [])


def test_sin_sockets_la_tabla_se_lee_igual(windows, monkeypatch):
    def run(args, **kw):
        return types.SimpleNamespace(returncode=0,
                                     stdout="192.168.0.1   94-f3-92-d0-0a-12   Reachable\n")
    filas, _ = _tabla_con(monkeypatch, run, socket_roto=True)
    assert filas == [{"ip": "192.168.0.1", "mac": "94:F3:92:D0:0A:12"}]


# --------------------------------------------------------------------------- #
# A. Una respuesta que llega justo al cortar no da cobertura completa sin el equipo
# --------------------------------------------------------------------------- #
def test_la_respuesta_que_llega_al_cortar_no_da_una_cobertura_completa_sin_el(windows,
                                                                              monkeypatch):
    liberar, hecho = threading.Event(), threading.Event()

    class EventoEspia:
        """Event real; su set() deja que el trabajador termine en la ventana
        entre el corte y la lectura de las cuentas (un orden de hilos legal: el
        principal puede perder el GIL justo ahi)."""

        def __init__(self):
            self._e = threading.Event()

        def is_set(self):
            return self._e.is_set()

        def set(self):
            self._e.set()
            liberar.set()
            hecho.wait(2)
            time.sleep(0.05)

    def sendarp(ip):
        liberar.wait(5)                          # contesta justo cuando se corta
        threading.Timer(0.01, hecho.set).start()
        return "AA:BB:CC:00:00:06"
    monkeypatch.setattr(discovery, "threading", types.SimpleNamespace(
        Event=EventoEspia, Lock=threading.Lock, Thread=threading.Thread))
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    resumen = {}
    filas = discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83",
                                                  ips=["192.168.0.6"], budget=0.3,
                                                  resumen=resumen)
    completa_sin_el = resumen["completa"] and not filas
    assert not completa_sin_el, "antes: completa=True y el equipo fuera de la lista"
    assert resumen["sin_respuesta"] == 1


# --------------------------------------------------------------------------- #
# C. Si falla arrancar un hilo, los ya arrancados paran; y no es "al cerrar"
# --------------------------------------------------------------------------- #
def test_si_falla_arrancar_un_hilo_los_demas_paran(windows, monkeypatch):
    preguntadas = []

    def sendarp(ip):
        preguntadas.append(ip)
        time.sleep(0.05)
    arrancados = [0]

    class HiloQueFalla(threading.Thread):
        def start(self):
            arrancados[0] += 1
            if arrancados[0] > 1:
                raise RuntimeError("can't start new thread")
            super().start()
    monkeypatch.setattr(discovery, "_sendarp", sendarp)
    monkeypatch.setattr(discovery, "threading", types.SimpleNamespace(
        Event=threading.Event, Lock=threading.Lock, Thread=HiloQueFalla))
    with pytest.raises(RuntimeError):
        discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83", budget=0.2)
    time.sleep(0.5)
    assert len(preguntadas) <= 2, "antes seguia vaciando la cola sin plazo"


@pytest.mark.parametrize("cerrando,motivo", [(False, "fallo"), (True, "parada")])
def test_un_runtimeerror_solo_es_cierre_si_la_app_se_cierra(windows, monkeypatch, cerrando,
                                                             motivo):
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [])

    def sin_hilos(*a, **k):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", sin_hilos)
    if cerrando:
        discovery.interrumpir_barridos()
    try:
        discovery.discover(subnets=[CASA], resolve_hostnames=False)
    finally:
        discovery.reanudar_barridos()
    registro = discovery.ultimos_barridos()[0]
    assert registro["incomplete_reason"] == motivo
    if not cerrando:
        assert registro["incomplete_detail"] == "can't start new thread"


# --------------------------------------------------------------------------- #
# D. "Comprobar ahora" no retrasa el cierre ni escribe tarde
# --------------------------------------------------------------------------- #
def test_los_hilos_de_comprobar_son_daemon():
    hilos = []

    def preguntar(ip):
        hilos.append(threading.current_thread())
    _servicio_virtual(preguntar, redes=1, pares=3).status(check=True)
    assert len(hilos) == 3 and all(h.daemon for h in hilos), "el cierre no los espera"


def test_cerrar_la_app_corta_la_comprobacion():
    soltar = threading.Event()
    svc = _servicio_virtual(lambda ip: soltar.wait(5), redes=1, pares=2)
    threading.Timer(0.2, discovery.interrumpir_barridos).start()
    inicio = time.perf_counter()
    try:
        red = svc.status(check=True)["networks"][0]
    finally:
        discovery.reanudar_barridos()
        soltar.set()
    assert time.perf_counter() - inicio < 1.5, "no espera los 6 s del plazo"
    assert {p["state"] for p in red["peers"]} == {"sin respuesta a tiempo"}


def test_una_respuesta_tardia_no_cambia_lo_ya_devuelto(monkeypatch):
    monkeypatch.setattr(vn, "CHECK_BUDGET", 0.2)
    soltar, contestado = threading.Event(), threading.Event()

    def tarde(ip):
        soltar.wait(5)
        contestado.set()
        return "02:00:00:00:00:0A"
    red = _servicio_virtual(tarde, redes=1, pares=1).status(check=True)["networks"][0]
    soltar.set()
    assert contestado.wait(5)
    time.sleep(0.05)
    assert red["peers"][0]["state"] == "sin respuesta a tiempo" and red["checked_count"] == 1
