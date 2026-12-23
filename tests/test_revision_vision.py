"""Fallos que demostro la revision independiente del descubrimiento ampliado y
de las redes virtuales, ya corregidos. Nada sale a la red."""
import json
import logging
import subprocess
import threading
import time
import types

import pytest

import agent.discovery as discovery
import agent.scanner_service as ss
from agent.discovery import windows_neighbor_scan_subnet as _neighbor_real
from agent.virtual_networks import VirtualNetworks, parse_tailscale
from test_presencia_diaria import CASA, MOVIL, ROUTER, TV, _ciclos, _servicio, _Tiempo


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "win32")


# --------------------------------------------------------------------------- #
# 1. Un barrido a medias no da de baja a quien no se pregunto
# --------------------------------------------------------------------------- #
def _escaner_con_cobertura(db, monkeypatch, *, completa_despues: bool):
    tiempo = _Tiempo(monkeypatch)
    fase = {"lista": [ROUTER, TV, MOVIL], "completa": True}

    def descubrir(subnets=None, timeout=3.0, **_):
        gen = discovery._nuevo_barrido()
        entradas = [{"ip": d.ip, "mac": d.mac} for d in fase["lista"]]
        discovery._anotar_barrido(CASA, entradas, 0, 0, len(entradas), True,
                                  completa=fase["completa"], sin_preguntar=0 if fase["completa"] else 200,
                                  gen=gen)
        discovery._terminar_barrido(gen)
        return list(fase["lista"])
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA])
    monkeypatch.setattr(ss, "discover", descubrir)
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    fase.update(lista=[ROUTER, TV], completa=completa_despues)      # al movil no se le pregunto
    resumenes = []
    for _ in range(8):                                              # 240 s, mucho mas que el TTL
        tiempo.avanzar(30)
        resumenes.append(svc.scan_once())
    bajas = [d for r in resumenes for d in r.get("disconnected", []) if d["mac"] == MOVIL.mac]
    ciegas = [b for r in resumenes for b in r.get("blind_networks", [])]
    return bajas, ciegas


def test_con_el_barrido_a_medias_no_hay_baja_real(db, monkeypatch):
    """Una red barrida a medias es "ciega" (contrato de siempre del escaner): la
    sesion del que no se pregunto se cierra como inferida, sin aviso de caida ni
    ausencia contada. Antes era una baja real, con su aviso de vigilado caido."""
    bajas, ciegas = _escaner_con_cobertura(db, monkeypatch, completa_despues=False)
    assert bajas and all(d.get("unobserved") for d in bajas), "solo cierre inferido"
    assert any("no dio tiempo a preguntar" in b["reason"] for b in ciegas)


def test_control_con_el_barrido_completo_si_hay_baja_real(db, monkeypatch):
    bajas, _ = _escaner_con_cobertura(db, monkeypatch, completa_despues=True)
    assert bajas and not any(d.get("unobserved") for d in bajas)


def test_los_equipos_conocidos_se_preguntan_justo_despues_del_router(windows, monkeypatch):
    orden = []
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: orden.append(ip))
    discovery.windows_sendarp_scan_subnet(
        "10.20.0.0/22", "10.20.0.5", gateway="10.20.3.254", workers=1, max_hosts=3,
        prioridad=["10.20.2.200", "192.168.9.9", "10.20.1.7", "10.20.2.200"])
    assert orden == ["10.20.3.254", "10.20.2.200", "10.20.1.7"],         "router, conocidos de esa red (sin repetir ni ajenos) y despues el resto"


def test_el_escaner_pasa_las_ip_conocidas_al_barrido(db, monkeypatch):
    from db.repositories import DeviceRepository
    DeviceRepository(db).upsert_seen("AA:00:00:00:00:31", "192.168.100.31", None, None, None, False)
    recibido = {}

    def descubrir(subnets=None, timeout=3.0, **kw):
        recibido.update(kw)
        return []
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [CASA])
    monkeypatch.setattr(ss, "discover", descubrir)
    _servicio(db).scan_once()
    assert recibido.get("prioridad") == ["192.168.100.31"]


def test_el_resumen_de_sendarp_dice_cuantas_quedaron_sin_preguntar(windows, monkeypatch):
    def lento(ip):
        time.sleep(0.2)
        return "00:11:22:33:44:01" if ip == "192.168.0.1" else None
    monkeypatch.setattr(discovery, "_sendarp", lento)
    resumen = {}
    filas = discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83",
                                                  gateway="192.168.0.1", budget=0.5,
                                                  workers=4, resumen=resumen)
    assert filas == [{"ip": "192.168.0.1", "mac": "00:11:22:33:44:01"}]
    assert resumen["completa"] is False and resumen["total"] == 253
    assert resumen["sin_preguntar"] > 200
    assert resumen["preguntadas"] + resumen["sin_preguntar"] == 253


def test_una_cobertura_completa_lo_dice(windows, monkeypatch):
    monkeypatch.setattr(discovery, "_sendarp", lambda ip: None)
    resumen = {}
    discovery.windows_sendarp_scan_subnet("192.168.0.0/30", "192.168.0.1", resumen=resumen,
                                          workers=2)
    assert resumen == {"total": 1, "preguntadas": 1, "sin_preguntar": 0, "sin_respuesta": 0,
                       "fallidas": 0, "completa": True, "motivo": None}


# --------------------------------------------------------------------------- #
# 9. Cerrar la aplicacion corta el barrido y no espera a sus hilos
# --------------------------------------------------------------------------- #
def test_interrumpir_corta_el_barrido_y_los_hilos_son_daemon(windows, monkeypatch):
    hilos_vistos = []

    def lento(ip):
        hilos_vistos.append(threading.current_thread())
        time.sleep(1.0)
        return None
    monkeypatch.setattr(discovery, "_sendarp", lento)
    threading.Timer(0.3, discovery.interrumpir_barridos).start()
    inicio = time.perf_counter()
    resumen = {}
    try:
        discovery.windows_sendarp_scan_subnet("192.168.0.0/24", "192.168.0.83", budget=30,
                                              workers=8, resumen=resumen)
    finally:
        discovery.reanudar_barridos()
    assert time.perf_counter() - inicio < 1.0, "no espera al plazo de 30 s"
    assert resumen["completa"] is False
    assert hilos_vistos and all(h.daemon for h in hilos_vistos), "el cierre no los espera"


def test_parar_el_escaner_interrumpe_los_barridos(db):
    svc = ss.ScannerService(db)
    svc.start(scan_enabled=False)
    assert not discovery._PARAR.is_set()
    svc.stop()
    try:
        assert discovery._PARAR.is_set()
    finally:
        discovery.reanudar_barridos()


# --------------------------------------------------------------------------- #
# Sospechas: dudosos de la tabla y respaldo con arp -a
# --------------------------------------------------------------------------- #
def test_con_npcap_funcionando_se_confirman_solo_los_dudosos(monkeypatch):
    """La tabla confirma al router. (Antes no confirmaba a nadie: desde dic-2026 eso obliga a
    preguntar a toda la red; lo prueba test_barrido_sin_huecos.py.)"""
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet", lambda cidr, iface=None, timeout=3.0: [
        {"ip": "192.168.0.1", "mac": "00:11:22:33:44:01"},
        {"ip": "192.168.0.6", "mac": "58:38:79:D0:0B:29"}])

    def tabla(cidr, local_ip, *, dudosos=None, **kw):
        dudosos.extend([{"ip": "192.168.0.6", "mac": "58:38:79:D0:0B:29"},     # ya lo oyo Npcap
                        {"ip": "192.168.0.22", "mac": "AC:3D:CB:36:A1:9B"},    # presente
                        {"ip": "192.168.0.3", "mac": "00:26:73:D0:60:BD"}])    # ausente
        return [{"ip": "192.168.0.1", "mac": "00:11:22:33:44:01"}]
    preguntas = []

    def confirmar(cidr, local_ip, **kw):
        preguntas.append(kw)
        return [{"ip": "192.168.0.22", "mac": "AC:3D:CB:36:A1:9B"}]
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", tabla)
    monkeypatch.setattr(discovery, "windows_sendarp_scan_subnet", confirmar)
    sub = discovery.ActiveSubnet(iface="eth0", local_ip="192.168.0.83", cidr="192.168.0.0/24",
                                 gateway="192.168.0.1", host_count=254)
    ips = sorted(d.ip for d in discovery.discover(subnets=[sub], resolve_hostnames=False))
    assert ips == ["192.168.0.1", "192.168.0.22", "192.168.0.6"], "el ausente no cuenta"
    assert len(preguntas) == 1 and preguntas[0]["ips"] == ["192.168.0.22", "192.168.0.3"]
    assert preguntas[0]["budget"] == discovery.SENDARP_DOUBTFUL_BUDGET


def test_el_respaldo_con_arp_a_no_confirma_nada(windows, monkeypatch):
    class Socket:
        def __init__(self, *a):
            pass

        def settimeout(self, t):
            pass

        def sendto(self, d, destino):
            pass

        def close(self):
            pass
    monkeypatch.setattr(discovery.socket, "socket", Socket)
    monkeypatch.setattr(discovery.time, "sleep", lambda s: None)
    monkeypatch.setattr(discovery, "_best_interface_index", lambda ip: None)
    monkeypatch.setattr(discovery, "_windows_interface_index", lambda iface: None)
    monkeypatch.setattr(discovery.subprocess, "run", lambda args, **kw: types.SimpleNamespace(
        returncode=0, stdout="  192.168.0.3     00-26-73-d0-60-bd     dynamic\n"))
    dudosos = []
    assert _neighbor_real("192.168.0.0/24", "192.168.0.83", dudosos=dudosos) == []
    assert dudosos == [{"ip": "192.168.0.3", "mac": "00:26:73:D0:60:BD"}]


# --------------------------------------------------------------------------- #
# 7 y 8. El diagnostico: solo las redes del ultimo barrido y textos exactos
# --------------------------------------------------------------------------- #
def _sub(cidr, ip, gw):
    return discovery.ActiveSubnet(iface="x", local_ip=ip, cidr=cidr, gateway=gw, host_count=254)


async def test_la_visibilidad_solo_ensena_las_redes_del_ultimo_barrido(client):
    vieja = _sub("192.168.100.0/24", "192.168.100.106", "192.168.100.1")
    actual = _sub("192.168.0.0/24", "192.168.0.83", "192.168.0.1")
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(vieja, [{"ip": "192.168.100.1"}], 1, 1, 0, False, gen=gen)
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(actual, [{"ip": "192.168.0.1"}, {"ip": "192.168.0.6"}], 2, 2, 0,
                              False, gen=gen)
    discovery._terminar_barrido(gen)
    redes = (await client.get("/api/network/visibility")).json()["networks"]
    assert [r["cidr"] for r in redes] == ["192.168.0.0/24"]


async def test_npcap_que_oye_a_otros_pero_no_al_router_no_se_llama_ciego(client):
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(_sub("10.0.0.0/24", "10.0.0.5", "10.0.0.1"),
                              [{"ip": f"10.0.0.{i}"} for i in range(1, 22)], 20, 20, 1, True,
                              gen=gen)
    discovery._terminar_barrido(gen)
    red = (await client.get("/api/network/visibility")).json()["networks"][0]
    assert [a["kind"] for a in red["notices"]] == ["npcap_sin_router"]
    assert red["notices"][0]["text"].startswith("Npcap oyó 20 equipos pero no al router")


async def test_un_barrido_a_medias_lo_dice_y_no_concluye_aislamiento(client):
    gen = discovery._nuevo_barrido()
    discovery._anotar_barrido(_sub("10.20.0.0/22", "10.20.0.5", "10.20.3.254"),
                              [{"ip": "10.20.3.254"}], 0, 0, 1, True, completa=False,
                              sin_preguntar=640, sin_respuesta=128, gen=gen)
    discovery._terminar_barrido(gen)
    red = (await client.get("/api/network/visibility")).json()["networks"][0]
    tipos = [a["kind"] for a in red["notices"]]
    assert "solo_router" not in tipos, "con medio barrido no se sabe si hay mas"
    assert "incompleto" in tipos
    texto = next(a["text"] for a in red["notices"] if a["kind"] == "incompleto")
    assert "640 sin preguntar y 128 sin respuesta" in texto


# --------------------------------------------------------------------------- #
# 2, 3, 4, 5, 6 y 10. Redes virtuales
# --------------------------------------------------------------------------- #
def _servicio_virtual(sendarp, *, redes=3, pares=2, on_check=None):
    subredes = [types.SimpleNamespace(description=d, cidr=c, local_ip=ip, gateway=None, iface="x")
                for d, c, ip in [("ZeroTier Virtual Port", "10.144.0.0/16", "10.144.147.210"),
                                 ("Famatech Radmin VPN Ethernet Adapter", "26.0.0.0/8", "26.227.22.43"),
                                 ("LogMeIn Hamachi Virtual Ethernet Adapter", "25.0.0.0/8", "25.33.159.168")][:redes]]
    tablas = {"10.144.147.210": "10.144.1.{}", "26.227.22.43": "26.1.2.{}",
              "25.33.159.168": "25.1.2.{}"}
    indices = {s.local_ip: i for i, s in enumerate(subredes, start=1)}

    def netsh(indice):
        ip = next(k for k, v in indices.items() if v == indice)
        return "".join(f"{tablas[ip].format(n + 10)}  02-00-00-00-00-{n + 10:02x}  Reachable\n"
                       for n in range(pares))
    return VirtualNetworks(subnets_provider=lambda: subredes, ifindex_provider=lambda: indices,
                           neighbors_runner=netsh, tailscale_runner=lambda: None, sendarp=sendarp,
                           on_check=on_check)


def test_comprobar_tiene_un_plazo_total_para_todas_las_redes(monkeypatch):
    import agent.virtual_networks as vn
    monkeypatch.setattr(vn, "CHECK_BUDGET", 0.4)

    def lento(ip):
        time.sleep(1.0)
    svc = _servicio_virtual(lento)
    inicio = time.perf_counter()
    redes = svc.status(check=True)["networks"]
    assert time.perf_counter() - inicio < 0.9, "antes eran 0,4 s por red, una tras otra"
    assert all(r["checked"] for r in redes) and len(redes) == 3


def test_mientras_se_comprueba_una_lectura_normal_no_espera(monkeypatch):
    import agent.virtual_networks as vn
    monkeypatch.setattr(vn, "CACHE_SECONDS", 0.0)
    liberar = threading.Event()

    def bloqueado(ip):
        liberar.wait(5)
    svc = _servicio_virtual(bloqueado, redes=1)
    previa = svc.status()                                  # rellena la cache
    hilo = threading.Thread(target=svc.status, kwargs={"check": True})
    hilo.start()
    time.sleep(0.2)
    inicio = time.perf_counter()
    leida = svc.status()
    assert time.perf_counter() - inicio < 0.2, "sale de la cache, no espera a la comprobacion"
    assert leida is previa
    liberar.set()
    hilo.join(5)


def test_dos_comprobaciones_a_la_vez_se_unen(monkeypatch):
    preguntas = []
    lock = threading.Lock()

    def contar(ip):
        with lock:
            preguntas.append(ip)
        time.sleep(0.3)
        return None
    svc = _servicio_virtual(contar, redes=1, pares=3)
    hilos = [threading.Thread(target=svc.status, kwargs={"check": True}) for _ in range(3)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(5)
    assert len(preguntas) == 3, "una sola comprobacion para las tres peticiones"


def test_un_fallo_al_preguntar_no_es_no_contesta(monkeypatch):
    def roto(ip):
        raise OSError("iphlpapi")
    svc = _servicio_virtual(roto, redes=1, pares=1)
    par = svc.status(check=True)["networks"][0]["peers"][0]
    assert par["online"] is None and par["state"] == "no se pudo comprobar"


def test_tailscale_inactivo_no_es_por_rele_y_la_fecha_cero_no_es_una_fecha():
    datos = parse_tailscale(json.dumps({"BackendState": "Running", "Peer": {
        "a": {"HostName": "consola", "TailscaleIPs": ["100.1.1.1"], "Online": True,
              "Active": False, "CurAddr": "", "Relay": "mia"},
        "b": {"HostName": "viejo", "TailscaleIPs": ["100.1.1.2"], "Online": False,
              "LastSeen": "0001-01-01T00:00:00Z"}}}))
    consola, viejo = datos["peers"]
    assert consola["state"] == "en línea, sin tráfico ahora"
    assert consola["direct"] is None and consola["relay"] is None
    assert viejo["last_seen"] is None


def test_tailscale_instalado_que_no_contesta_se_ve(monkeypatch):
    def colgado():
        raise subprocess.TimeoutExpired("tailscale", 4)
    svc = VirtualNetworks(subnets_provider=lambda: [], ifindex_provider=lambda: {},
                          neighbors_runner=lambda i: "", tailscale_runner=colgado)
    red = svc.status()["networks"][0]
    assert red["name"] == "Tailscale" and red["connected"] is None
    assert red["state"] == "No se pudo leer el estado de Tailscale"


def test_la_auditoria_cuenta_solo_los_comprobados():
    anotado = []
    svc = _servicio_virtual(lambda ip: None, redes=1, pares=70, on_check=anotado.append)
    svc.status(check=True)
    assert anotado == [64], "como mucho 64 por red"


async def test_la_aplicacion_anota_la_comprobacion_en_la_auditoria(client, app, monkeypatch):
    import api.app as modulo_app
    auditado = []
    monkeypatch.setattr(modulo_app, "audit", lambda accion, **c: auditado.append((accion, c)))
    app.state.virtual_networks._anotar_comprobacion(5)
    assert auditado == [("virtual_networks_check", {"peers": 5})]
