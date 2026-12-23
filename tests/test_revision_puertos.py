"""Revision de puertos: que se dice, que no se dice y a quien no se mira.

Sin red: las sondas son dobles. Las dos que abren sockets lo hacen contra 127.0.0.1.
"""
from __future__ import annotations

import re
import socket
import threading
from datetime import datetime, timedelta, timezone

import pytest

import agent.port_review as pr
from agent.port_review import (
    ABIERTO, CERRADO, CONOCIDOS, GRAVES, MUDO, RIESGOS, PortRepository, PortReviewService, RespondeATodo,
    RevisionEnMarcha, abiertos, evaluar, ip_de_casa, leer_saludo, probar_puertos, revisar_equipo,
)
from db.repositories import iso

HOY = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Que significa cada puerto
# --------------------------------------------------------------------------- #
def test_cada_riesgo_dice_que_es_y_como_se_arregla():
    for puerto, (gravedad, que, hacer, _) in RIESGOS.items():
        assert gravedad in ("alta", "media", "baja") and que and len(hacer) > 25, puerto
    assert 23 in GRAVES and 445 not in GRAVES
    assert len(CONOCIDOS) == len(set(CONOCIDOS)) > 70


def test_lo_que_mira_la_identificacion_lo_mira_tambien_la_revision():
    """Si no, un puerto visto por una y no por la otra pareceria recien abierto."""
    from agent.identity_service import COMMON_PORTS
    assert set(COMMON_PORTS) <= set(CONOCIDOS)


def test_lo_normal_en_un_equipo_no_es_un_riesgo_y_en_otro_si():
    assert evaluar(445, "PC con Windows")["severity"] is None and evaluar(445, "PC con Windows")["normal"]
    assert evaluar(445, "Cámara IP")["severity"] == "baja"
    assert evaluar(23, "PC con Windows")["severity"] == "alta"


def test_un_puerto_desconocido_se_dice_que_no_se_conoce():
    r = evaluar(48123)
    assert r["severity"] is None and r["service"] is None and "No sabemos" in r["action"]
    assert evaluar(443)["service"] and evaluar(443)["action"] == ""


# --------------------------------------------------------------------------- #
# Las sondas
# --------------------------------------------------------------------------- #
def test_abierto_y_cerrado_de_verdad_en_esta_maquina():
    servidor = socket.create_server(("127.0.0.1", 0))
    libre = socket.socket()
    libre.bind(("127.0.0.1", 0))
    a, c = servidor.getsockname()[1], libre.getsockname()[1]
    libre.close()
    try:
        assert probar_puertos("127.0.0.1", [a, c], espera=3.0, insistir=True) == {a: ABIERTO, c: CERRADO}
        assert probar_puertos("127.0.0.1", [a, c], espera=3.0) == {a: ABIERTO, c: CERRADO}
    finally:
        servidor.close()


def test_el_saludo_se_lee_sin_enviar_nada_y_sin_caracteres_raros():
    servidor, recibido = socket.create_server(("127.0.0.1", 0)), []

    def atender():
        c, _ = servidor.accept()
        c.sendall(b"SSH-2.0-dropbear_2019.78\x00\x1b[31m\r\n")
        c.settimeout(3)
        recibido.append(c.recv(100))
        c.close()
    hilo = threading.Thread(target=atender)
    hilo.start()
    texto = leer_saludo("127.0.0.1", servidor.getsockname()[1], espera=3.0)
    hilo.join(5)
    servidor.close()
    assert texto.startswith("SSH-2.0-dropbear_2019.78") and texto.isprintable()
    assert recibido == [b""]


class _SocketMudo:
    abiertos = 0

    def __init__(self, *a):
        type(self).abiertos += 1

    def setblocking(self, _): pass
    def fileno(self): return -1
    def connect_ex(self, _): return 10035 if pr.sys.platform == "win32" else 115
    def close(self): type(self).abiertos -= 1


def test_quien_no_contesta_es_mudo_y_no_quedan_conexiones_colgadas(monkeypatch):
    monkeypatch.setattr(pr.socket, "socket", _SocketMudo)
    monkeypatch.setattr(pr.select, "select", lambda *a: ([], [], []))
    monkeypatch.setattr(pr, "_sin_reintentos", lambda s: None)
    assert probar_puertos("192.168.1.9", range(1, 40), espera=0.01) == {p: MUDO for p in range(1, 40)}
    vueltas = iter([True, True])
    assert probar_puertos("192.168.1.9", range(1, 40), espera=30, seguir=lambda: next(vueltas, False)) == {}
    assert _SocketMudo.abiertos == 0


def test_un_error_de_red_no_es_un_puerto_abierto(monkeypatch):
    """«No hay ruta» tambien despierta a select: leerlo como abierto inventaria puertos."""
    class SinRuta(_SocketMudo):
        def getsockopt(self, *a): return 10065
    monkeypatch.setattr(pr.socket, "socket", SinRuta)
    monkeypatch.setattr(pr, "_sin_reintentos", lambda s: None)
    monkeypatch.setattr(pr.select, "select", lambda r, w, x, t: ([], w, x))
    assert probar_puertos("192.168.1.9", [23], espera=1) == {23: MUDO}


# --------------------------------------------------------------------------- #
# Un equipo
# --------------------------------------------------------------------------- #
class Equipo:
    """Doble de las sondas: {puerto: estado}; el resto, `resto`."""

    def __init__(self, estados=None, resto=CERRADO, pierde=()):
        self.estados, self.resto, self.pierde, self.pedidos = estados or {}, resto, set(pierde), []

    def __call__(self, ip, puertos, **k):
        puertos = list(puertos)
        self.pedidos.append((ip, puertos, k.get("insistir", False)))
        salida = {p: self.estados.get(p, self.resto) for p in puertos}
        for p in list(self.pierde & salida.keys()):
            salida[p] = MUDO                    # se perdio el paquete la primera vez
            self.pierde.discard(p)
        return salida


def ver(equipo, nivel="rapida", **k):
    return revisar_equipo("192.168.1.9", nivel, probar=equipo, saludo=lambda ip, p: f"hola {p}", **k)


def test_un_paquete_perdido_no_esconde_un_telnet_abierto():
    e = Equipo({23: ABIERTO}, pierde={23})
    r = ver(e)
    assert r["states"][23] == ABIERTO and r["banners"] == {23: "hola 23"} and r["complete"]
    assert e.pedidos[1] == ("192.168.1.9", [23], True)


def test_un_equipo_callado_se_vuelve_a_llamar_a_lo_grave_y_no_se_da_por_visto():
    e = Equipo(resto=MUDO)
    r = ver(e, extra=[48123])
    assert not r["answered"] and set(e.pedidos[1][1]) == {*GRAVES, 48123}


def test_la_revision_completa_mira_todos_los_puertos_una_vez():
    e = Equipo({50001: ABIERTO})
    r = ver(e, "completa")
    assert r["states"][50001] == ABIERTO and r["checked"] == 65535 and r["complete"]
    assert sum(len(p) for _, p, _ in e.pedidos) == 65535


def test_la_completa_se_rinde_con_quien_calla_a_proposito_y_lo_dice():
    r = ver(Equipo(resto=MUDO), "completa")
    assert r["silent"] and not r["complete"] and r["checked"] < 2000


def test_quien_acepta_cualquier_puerto_no_da_una_lista_falsa():
    with pytest.raises(RespondeATodo):
        ver(Equipo(resto=ABIERTO))


# --------------------------------------------------------------------------- #
# La memoria
# --------------------------------------------------------------------------- #
def alta(repos, mac, ip):
    return repos["dev"].upsert_seen(mac, ip, None, None, None, False).device_id


@pytest.fixture
def camara(repos):
    return alta(repos, "A4:00:00:00:00:01", "192.168.1.9")


def cambios(db, device_id):
    from agent.device_events import DeviceChangeRepository
    return [(c["kind"], c["before"], c["after"]) for c in DeviceChangeRepository(db).for_device(device_id)][::-1]


def revision(repo, i, estados, dia=0, **k):
    return repo.guardar(i, estados, HOY + timedelta(days=dia), nivel="rapida", completa=True, **k)


def test_la_primera_revision_no_anuncia_nada_y_la_segunda_solo_lo_nuevo(db, camara):
    repo = PortRepository(db)
    assert revision(repo, camara, {80: ABIERTO, 23: CERRADO}) == []
    assert revision(repo, camara, {80: ABIERTO, 23: ABIERTO}, 1) == [23]
    assert revision(repo, camara, {80: ABIERTO, 23: ABIERTO}, 2) == []
    assert cambios(db, camara) == [("port_open", None, "23")]
    fila = repo.registro(camara)[camara][23]
    assert fila["first_seen"] == iso(HOY + timedelta(days=1)) and fila["last_open"] == iso(HOY + timedelta(days=2))


def test_un_puerto_que_la_revision_anterior_no_miro_no_es_nuevo(db, camara):
    """La rapida no mira el 50001: que la completa lo encuentre no dice cuando se abrio."""
    repo = PortRepository(db)
    revision(repo, camara, {80: ABIERTO})
    assert repo.guardar(camara, {50001: ABIERTO}, HOY + timedelta(days=1), nivel="completa", completa=True) == []


def test_un_equipo_apagado_no_cierra_puertos(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {23: ABIERTO, 80: ABIERTO})
    revision(repo, camara, {23: MUDO, 80: MUDO}, 1)
    assert {p: f["state"] for p, f in repo.registro(camara)[camara].items()} == {23: ABIERTO, 80: ABIERTO}
    assert repo.revisiones()[camara]["answered"] == 0


def test_tapado_por_el_cortafuegos_cuenta_como_cerrado_si_el_equipo_contesta(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {23: ABIERTO, 80: ABIERTO})
    revision(repo, camara, {23: MUDO, 80: ABIERTO}, 1)
    fila = repo.registro(camara)[camara][23]
    assert fila["state"] == MUDO and fila["closed_at"] == iso(HOY + timedelta(days=1))
    assert cambios(db, camara) == [("port_closed", "23", None)]
    # Y si se vuelve a abrir, se vuelve a decir.
    assert revision(repo, camara, {23: ABIERTO, 80: ABIERTO}, 2) == [23]
    fila = repo.registro(camara)[camara][23]
    assert fila["closed_at"] is None and fila["first_seen"] == iso(HOY + timedelta(days=2))
    assert cambios(db, camara)[-1] == ("port_open", None, "23")


def test_la_fecha_de_cierre_es_la_del_cierre_y_no_la_de_la_ultima_mirada(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {23: ABIERTO, 80: ABIERTO})
    for dia in (1, 5):
        revision(repo, camara, {23: CERRADO, 80: ABIERTO}, dia)
    fila = repo.registro(camara)[camara][23]
    assert fila["closed_at"] == iso(HOY + timedelta(days=1)) and fila["last_checked"] == iso(HOY + timedelta(days=5))


def test_apagado_la_ultima_vez_no_esconde_un_puerto_nuevo(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {80: ABIERTO, 23: CERRADO})
    revision(repo, camara, {80: MUDO, 23: MUDO}, 1)
    assert revision(repo, camara, {80: ABIERTO, 23: ABIERTO}, 2) == [23]


def test_si_nunca_contesto_no_se_sabe_si_es_nuevo(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {23: MUDO})
    assert revision(repo, camara, {23: ABIERTO}, 1) == []


def test_la_actividad_no_repite_lo_que_ya_anoto_la_identificacion(db, camara):
    from agent.device_events import guardar_cambios
    repo = PortRepository(db)
    revision(repo, camara, {80: ABIERTO, 23: CERRADO})
    with db.connect() as c:
        guardar_cambios(c, camara, [("port_open", None, "23")], HOY + timedelta(hours=1))
    assert revision(repo, camara, {80: ABIERTO, 23: ABIERTO}, 1) == [23]
    assert cambios(db, camara) == [("port_open", None, "23")]


def test_lo_que_vio_la_identificacion_antes_no_reabre_lo_cerrado_despues(db, camara):
    repo = PortRepository(db)
    revision(repo, camara, {23: ABIERTO, 80: ABIERTO})
    revision(repo, camara, {23: CERRADO, 80: ABIERTO}, 1)
    assert repo.guardar(camara, {23: ABIERTO}, HOY + timedelta(hours=20)) == []
    assert repo.registro(camara)[camara][23]["state"] == CERRADO
    perfil = {"open_ports": [23, 80], "last_identified": iso(HOY + timedelta(hours=20))}
    assert list(abiertos(perfil, repo.registro(camara)[camara])) == [80]
    perfil["last_identified"] = iso(HOY + timedelta(days=2))
    assert list(abiertos(perfil, repo.registro(camara)[camara])) == [23, 80]


def test_sin_revision_se_usa_lo_que_vio_la_identificacion():
    assert abiertos({"open_ports": [80], "last_identified": "x"}, None) == {80: "x"} and abiertos(None, None) == {}


def test_un_equipo_borrado_a_mitad_no_deja_nada(db):
    repo = PortRepository(db)
    assert revision(repo, 999, {23: ABIERTO}) == [] and repo.registro() == {} and repo.revisiones() == {}


# --------------------------------------------------------------------------- #
# El servicio
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ip,vale", [("192.168.1.9", True), ("10.0.0.4", True), ("8.8.8.8", False), ("127.0.0.1", False),
                                     ("169.254.3.3", False), ("0.0.0.0", False), ("224.0.0.1", False), ("fe80::1", False),
                                     (None, False), ("router", False)])
def test_solo_se_miran_direcciones_de_casa(ip, vale):
    assert ip_de_casa(ip) is vale


class Casa:
    def __init__(self, db, repos, equipo=None, **k):
        self.ids = [alta(repos, f"A4:00:00:00:00:0{n}", f"192.168.1.{n}") for n in (1, 2)]
        self.equipos = [{"id": i, "name": f"Equipo {n}", "ip": f"192.168.1.{n}", "type": None, "network": "casa", "registered": True}
                        for n, i in enumerate(self.ids, 1)]
        self.ahora, self.avisos, self.mensajes, self.perfiles = HOY, [], [], {}
        self.sonda = equipo or Equipo({80: ABIERTO})
        k.setdefault("revisar", lambda ip, nivel, **kw: revisar_equipo(ip, nivel, probar=self.sonda,
                                                                       saludo=lambda *a: None, **kw))
        self.s = PortReviewService(
            db, objetivos=lambda ids: ([e for e in self.equipos if ids is None or e["id"] in ids], []),
            perfiles=lambda: self.perfiles, avisar=lambda e, r: self.avisos.append((e["id"], [x["port"] for x in r])),
            difundir=self.mensajes.append, probar=self.sonda, now=lambda: self.ahora, **k)

    def revisar(self, *a):
        self.s.iniciar(*a)
        hilo = self.s._hilo
        if hilo:
            hilo.join(20)
        assert not self.s.estado()["running"]


def test_revisa_la_red_y_solo_avisa_de_lo_que_se_abre_despues(db, repos):
    c = Casa(db, repos)
    c.revisar()
    e = c.s.estado()
    assert (e["total"], e["done"], e["cancelled"], e["failed"]) == (2, 2, False, []) and c.avisos == []
    assert c.mensajes[-1]["type"] == "port_review" and c.mensajes[-1]["data"]["running"] is False
    c.sonda.estados.update({23: ABIERTO, 22: ABIERTO})
    c.ahora += timedelta(days=1)
    c.revisar([c.ids[0]])
    assert c.avisos == [(c.ids[0], [23])]            # el 22 es de gravedad baja: se ve, no se avisa


def test_dos_revisiones_a_la_vez_no_y_despues_si(db, repos):
    seguir, dentro = threading.Event(), threading.Event()

    def lenta(ip, nivel, **k):
        dentro.set()
        seguir.wait(10)
        return {"states": {80: ABIERTO}, "banners": {}, "answered": True, "complete": True}
    c = Casa(db, repos, revisar=lenta)
    c.s.iniciar()
    hilo = c.s._hilo
    assert dentro.wait(10)
    with pytest.raises(RevisionEnMarcha):
        c.s.iniciar()
    c.s.cancelar()
    seguir.set()
    hilo.join(10)
    assert c.s.estado()["cancelled"] and c.s.repo.revisiones() == {}     # a medias no prueba nada
    c.revisar()
    assert not c.s.estado()["cancelled"] and len(c.s.repo.revisiones()) == 2


def test_cancelar_sin_nada_en_marcha_no_estropea_la_siguiente(db, repos):
    c = Casa(db, repos)
    c.s.cancelar()
    c.revisar()
    assert len(c.s.repo.revisiones()) == 2


def test_un_equipo_que_falla_no_para_a_los_demas_y_se_dice_por_que(db, repos):
    def revisar(ip, nivel, **k):
        if ip.endswith(".1"):
            raise RespondeATodo(ip)
        return revisar_equipo(ip, nivel, probar=Equipo({80: ABIERTO}), saludo=lambda *a: None, **k)
    c = Casa(db, repos, revisar=revisar)
    c.revisar()
    (fallo,) = c.s.estado()["failed"]
    assert fallo["device_id"] == c.ids[0] and "cualquier puerto" in fallo["reason"]
    assert list(c.s.repo.revisiones()) == [c.ids[1]]


def test_la_completa_es_de_un_equipo_y_sin_equipos_no_se_queda_ocupada(db, repos):
    c = Casa(db, repos)
    for ids, nivel in ((None, "completa"), (c.ids, "completa"), (None, "otra")):
        with pytest.raises(ValueError):
            c.s.iniciar(ids, nivel)
    c.equipos = [{**c.equipos[0], "ip": "8.8.8.8"}]
    assert c.s.iniciar()["total"] == 0 and c.sonda.pedidos == []
    assert c.s.iniciar()["running"] is False


def test_comprobar_distingue_arreglado_de_apagado(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO}))
    equipo = c.equipos[0]
    c.revisar()
    assert c.s.comprobar(equipo, 23)["fixed"] is False
    c.ahora += timedelta(hours=1)
    c.sonda.estados, c.sonda.resto = {}, MUDO                      # apagado
    assert c.s.comprobar(equipo, 23) == {"port": 23, "state": MUDO, "answered": False, "fixed": None}
    assert c.s.repo.registro()[equipo["id"]][23]["state"] == ABIERTO
    c.sonda.estados = {445: CERRADO}                               # tapado: contesta por otro lado
    assert c.s.comprobar(equipo, 23)["fixed"] is True
    assert c.s.repo.registro()[equipo["id"]][23]["state"] == MUDO


def test_el_repaso_confirma_solo_lo_que_la_identificacion_dejo_de_ver(db, repos):
    c = Casa(db, repos)
    i = c.ids[0]
    c.revisar([c.ids[1]])                                          # en esta red ya se hizo una a mano
    c.sonda.pedidos.clear()
    c.perfiles = {i: {"open_ports": [23, 80], "last_identified": iso(HOY)}}
    assert c.s.repasar() == 0 and c.sonda.pedidos == []            # recien visto: no hay nada que preguntar
    c.ahora += timedelta(minutes=15)
    c.perfiles = {i: {"open_ports": [80], "last_identified": iso(c.ahora)}}
    assert c.s.repasar() == 1 and c.sonda.pedidos == [("192.168.1.1", [23], True)]
    assert {p: f["state"] for p, f in c.s.repo.registro()[i].items()} == {23: CERRADO, 80: ABIERTO}


def test_el_repaso_avisa_de_un_puerto_que_se_abre_entre_revisiones(db, repos):
    c = Casa(db, repos)
    c.revisar()
    c.ahora += timedelta(minutes=15)
    c.perfiles = {c.ids[0]: {"open_ports": [80, 5555], "last_identified": iso(c.ahora)}}
    c.s.repasar()
    assert c.avisos == [(c.ids[0], [5555])]


def test_la_semanal_nace_apagada_y_nunca_mira_una_red_que_nadie_reviso(db, repos):
    encendida = [False]
    c = Casa(db, repos, automatica=lambda: encendida[0])
    assert not c.s.semanal()
    encendida[0] = True
    assert not c.s.semanal() and c.sonda.pedidos == []             # encendida, pero nunca se hizo a mano
    c.revisar([c.ids[0]])
    c.sonda.pedidos.clear()
    assert c.s.semanal()                                           # el otro equipo de esa casa
    c.s._hilo and c.s._hilo.join(20)
    assert {ip for ip, *_ in c.sonda.pedidos} == {"192.168.1.2"}
    c.ahora += timedelta(days=8)
    c.sonda.pedidos.clear()
    c.equipos[0]["registered"] = False                             # nadie lo registro: solo a mano
    assert c.s.cubiertos() == [c.ids[1]] and c.s.semanal()
    c.s._hilo and c.s._hilo.join(20)
    assert {ip for ip, *_ in c.sonda.pedidos} == {"192.168.1.2"}
    c.ahora += timedelta(days=8)
    encendida[0] = False
    assert c.s.cubiertos() and not c.s.semanal()                   # apagada, aunque toque
    encendida[0] = True
    for e in c.equipos:
        e["network"] = None                                        # no se sabe que router contesta
    assert not c.s.semanal()


# --------------------------------------------------------------------------- #
# La API
# --------------------------------------------------------------------------- #
@pytest.fixture
def red(app, seed, monkeypatch):
    """Una camara encendida en la red de esta PC, y el router que contesta en ella."""
    from agent.interfaces import ActiveSubnet
    from api.routers import devices, home, ports
    subred = [ActiveSubnet(iface="Wi-Fi", local_ip="192.168.1.2", cidr="192.168.1.0/24", gateway="192.168.1.1",
                           host_count=254, description="Wi-Fi")]
    monkeypatch.setattr(devices, "current_networks", lambda *a, **k: subred)
    monkeypatch.setattr(ports, "current_networks", lambda *a, **k: subred)
    monkeypatch.setattr(home, "current_networks", lambda *a, **k: subred)
    propias = frozenset({"A4:00:00:00:00:02"})
    monkeypatch.setattr(devices, "local_mac_addresses", lambda: propias)
    monkeypatch.setattr(ports, "local_mac_addresses", lambda: propias)
    return seed(app, mac="A4:00:00:00:00:09", ip="192.168.1.9", hostname="camara-patio").device_id


def poner_sonda(app, sonda):
    app.state.port_review._probar = sonda
    app.state.port_review._revisar = lambda ip, nivel, **k: revisar_equipo(
        ip, nivel, probar=sonda, saludo=lambda *a: "BusyBox telnetd", **k)


async def hacer(client, app, cuerpo):
    r = await client.post("/api/ports/review", json=cuerpo)
    hilo = app.state.port_review._hilo
    if hilo:
        hilo.join(20)
    return r


async def test_de_la_revision_a_la_reparacion(client, app, red):
    sonda = Equipo({23: ABIERTO, 80: ABIERTO})
    poner_sonda(app, sonda)
    antes = (await client.get("/api/ports")).json()
    assert antes["never_reviewed"] == 1 and antes["devices"][0]["reviewed_at"] is None
    assert (await hacer(client, app, {"device_id": red})).status_code == 202
    todo = (await client.get("/api/ports")).json()
    assert todo["counts"] == {"alta": 1, "media": 0, "baja": 0} and todo["never_reviewed"] == 0
    f = todo["devices"][0]
    assert f["worst"] == "alta" and f["can_review"] and f["answered"] and [p["port"] for p in f["ports"]] == [23, 80]
    assert f["ports"][0]["banner"] == "BusyBox telnetd" and f["ports"][0]["action"]
    assert f["ports"][0]["internet"] is None                       # al router no se le ha preguntado
    assert f["ports"][1]["open_url"] == "http://192.168.1.9:80/" and f["ports"][0]["open_url"] is None
    seguridad = (await client.get("/api/security")).json()
    hallazgo = next(h for h in seguridad["findings"] if h.get("port") == 23)
    assert hallazgo["key"] == f["ports"][0]["security_key"] and seguridad["ports_reviewed"] == 1
    # Lo cierra a mano y lo comprueba.
    sonda.estados = {80: ABIERTO}
    r = (await client.post(f"/api/devices/{red}/ports/23/check")).json()
    assert r["fixed"] is True and r["state"] == CERRADO
    f = (await client.get(f"/api/devices/{red}/ports")).json()
    assert [p["port"] for p in f["ports"]] == [80] and f["closed"][0]["port"] == 23 and f["worst"] is None
    assert not [h for h in (await client.get("/api/security")).json()["findings"] if h.get("port")]


async def test_un_equipo_que_no_aparece_hace_meses_no_cuenta_aqui_ni_en_seguridad(client, app, red):
    """Las dos pantallas hablan de lo mismo: no pueden dar cifras distintas."""
    poner_sonda(app, Equipo({23: ABIERTO}))
    await hacer(client, app, {})
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(datetime.now(timezone.utc) - timedelta(days=40)), red))
    r = (await client.get("/api/ports")).json()
    assert r["counts"]["alta"] == 0 and r["devices"] == []
    assert not [h for h in (await client.get("/api/security")).json()["findings"] if h.get("port")]
    # En su ficha se sigue viendo lo ultimo que se supo.
    assert (await client.get(f"/api/devices/{red}/ports")).json()["ports"][0]["port"] == 23


async def test_dado_por_bueno_no_cuenta_pero_se_sigue_viendo(client, app, red):
    poner_sonda(app, Equipo({23: ABIERTO}))
    await hacer(client, app, {})
    clave = (await client.get("/api/ports")).json()["devices"][0]["ports"][0]["security_key"]
    await client.post("/api/security/accept", json={"key": clave})
    r = (await client.get("/api/ports")).json()
    assert r["counts"]["alta"] == 0 and r["devices"][0]["worst"] is None and r["devices"][0]["ports"][0]["accepted"]


async def test_abierto_a_internet_sube_la_gravedad(client, app, red, monkeypatch):
    poner_sonda(app, Equipo({80: ABIERTO, 9100: ABIERTO, 8009: ABIERTO, 53: ABIERTO}))
    await hacer(client, app, {})
    base = {"available": True, "complete": True, "router_ip": "192.168.1.1", "external_ip": None, "wan_status": None,
            "uptime_seconds": None, "read_at": None}
    regla = {"protocol": "TCP", "external_port": 1, "internal_ip": "192.168.1.9", "description": "", "enabled": True}
    leido = {**base, "mappings": [
        {**regla, "internal_port": 80}, {**regla, "internal_port": 8009},
        {**regla, "internal_port": 9100, "enabled": False}, {**regla, "internal_port": 53, "protocol": "UDP"}]}
    monkeypatch.setattr(type(app.state.router_service), "ultima", property(lambda self: leido))
    puertos = {p["port"]: p for p in (await client.get("/api/ports")).json()["devices"][0]["ports"]}
    assert (puertos[80]["internet"], puertos[80]["severity"]) == (True, "alta")
    assert (puertos[8009]["internet"], puertos[8009]["severity"]) == (True, "media")
    assert (puertos[9100]["internet"], puertos[9100]["severity"]) == (False, None)     # regla apagada
    assert puertos[53]["internet"] is False                                            # la regla es UDP y esto TCP


async def test_puertos_y_seguridad_dicen_lo_mismo_con_otro_router_por_delante(client, app, red, monkeypatch):
    poner_sonda(app, Equipo({80: ABIERTO, 23: ABIERTO}))
    await hacer(client, app, {})
    regla = {"protocol": "TCP", "external_port": 1, "internal_ip": "192.168.1.9", "description": "", "enabled": True}
    leido = {"available": True, "complete": True, "router_ip": "192.168.1.1", "external_ip": "10.0.0.5", "wan_status": None,
             "uptime_seconds": None, "read_at": iso(datetime.now(timezone.utc)),
             "mappings": [{**regla, "internal_port": 80}, {**regla, "external_port": 2, "internal_port": 23}]}
    monkeypatch.setattr(type(app.state.router_service), "ultima", property(lambda self: leido))
    puertos = {p["port"]: p for p in (await client.get("/api/ports")).json()["devices"][0]["ports"]}
    assert (puertos[80]["internet"], puertos[80]["severity"]) == (None, "media")
    assert (puertos[23]["internet"], puertos[23]["severity"]) == (None, "alta") and puertos[23]["rules"]
    alli = {h["key"]: h for h in (await client.get("/api/security")).json()["findings"]}
    for p in puertos.values():
        h = alli[p["security_key"]]
        assert (h["severity"], h["internet"], h["title"]) == (p["severity"], None, p["title"])


@pytest.mark.parametrize("caso,motivo", [("pc", "Es esta PC"), ("fuera", "Es de otra red."), ("apagado", "apagado"),
                                         ("sin_ip", "No tiene una dirección"), ("ip_ajena", "Otro equipo usa ahora")])
async def test_a_quien_no_se_mira_y_por_que(client, app, red, seed, caso, motivo):
    datos = {"pc": ("A4:00:00:00:00:02", "192.168.1.2"), "fuera": ("A4:00:00:00:00:03", "192.168.7.3"),
             "apagado": ("A4:00:00:00:00:04", "192.168.1.4"), "sin_ip": ("A4:00:00:00:00:05", None),
             "ip_ajena": ("A4:00:00:00:00:06", "192.168.1.9")}[caso]
    i = seed(app, mac=datos[0], ip=datos[1]).device_id
    with app.state.db.connect() as c:
        if caso == "apagado":
            c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id = ?", (i,))
        if caso == "ip_ajena":
            c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                      (iso(datetime.now(timezone.utc) - timedelta(seconds=20)), i))
    sonda = Equipo({23: ABIERTO})
    poner_sonda(app, sonda)
    r = await hacer(client, app, {"device_id": i})
    assert r.status_code == 409 and motivo in r.json()["detail"]
    r = await client.post(f"/api/devices/{i}/ports/23/check")
    assert r.status_code == 409 and motivo in r.json()["detail"] and sonda.pedidos == []
    assert motivo in (await client.get(f"/api/devices/{i}/ports")).json()["why_not"]


@pytest.mark.parametrize("campo,valor", [("custom_name", "Patio"), ("owner", "Ana"), ("trust", "mio"), ("is_watched", 1)])
async def test_la_automatica_solo_cubre_lo_registrado_a_mano(client, app, red, campo, valor, monkeypatch):
    from api.routers import ports
    monkeypatch.setattr(ports, "network_identity", lambda st, *a: ({}, {"192.168.1.0/24": "A4:00:00:00:00:FE"}))
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {})
    assert (await client.get("/api/ports")).json()["automatic_covers"] == 0
    with app.state.db.connect() as c:
        c.execute(f"UPDATE devices SET {campo} = ? WHERE id = ?", (valor, red))
    r = (await client.get("/api/ports")).json()
    assert r["automatic_covers"] == 1 and r["automatic"] is False


async def test_peticiones_que_no_valen(client, app, red):
    poner_sonda(app, Equipo())
    assert (await client.post("/api/ports/review", json={"device_id": 999})).status_code == 404
    assert (await client.post("/api/ports/review", json={"level": "completa"})).status_code == 400
    assert (await client.post("/api/ports/review", json={"level": "otra"})).status_code == 422
    assert (await client.get("/api/devices/999/ports")).status_code == 404
    assert (await client.post("/api/devices/999/ports/23/check")).status_code == 404
    assert (await client.post(f"/api/devices/{red}/ports/0/check")).status_code == 422
    assert (await client.delete("/api/ports/review")).json()["running"] is False


async def test_el_aviso_dice_que_hacer_y_no_se_repite(client, app, red, monkeypatch):
    enviados = []
    monkeypatch.setattr(app.state.scanner, "queue_notification", lambda t, m: enviados.append((t, m)))
    sonda = Equipo({80: ABIERTO})
    poner_sonda(app, sonda)
    await hacer(client, app, {})
    sonda.estados[23] = ABIERTO
    await hacer(client, app, {})
    (alerta,) = app.state.alert_repo.query(alert_types=["risky_port"])
    assert alerta["severity"] == "warning" and alerta["device_id"] == red
    assert "camara-patio" in alerta["message"] and "puerto 23" in alerta["message"] and "apágalo" in alerta["message"]
    assert enviados == [("Puerto peligroso abierto", alerta["message"])]
    for estado in (CERRADO, ABIERTO):                              # se cierra y se abre el mismo dia
        sonda.estados[23] = estado
        await hacer(client, app, {})
    app.state.alert_repo.acknowledge(alerta["id"])
    for estado in (CERRADO, ABIERTO):
        sonda.estados[23] = estado
        await hacer(client, app, {})
    assert len(app.state.alert_repo.query(alert_types=["risky_port"])) == 1


async def test_lo_dado_por_bueno_no_avisa(client, app, red):
    sonda = Equipo({80: ABIERTO})
    poner_sonda(app, sonda)
    await hacer(client, app, {})
    await client.post("/api/security/accept", json={"key": "puerto:A4:00:00:00:00:09:23"})
    sonda.estados[23] = ABIERTO
    await hacer(client, app, {})
    assert app.state.alert_repo.query(alert_types=["risky_port"]) == []


def test_el_panel_sabe_titular_el_aviso():
    from api.routers.overview import ALERT_TITLES
    from tests.test_revision_panel import APP_JS
    assert "risky_port" in ALERT_TITLES and re.search(r"^  risky_port: \{ ico:", APP_JS, re.M)
