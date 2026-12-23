"""Revisión de puertos cuando algo cambia a mitad: la red, el equipo, el reloj o la propia base.

Regla del dueño: la automática solo mira equipos que registró a mano, y nunca una red
ajena (una cafetería, la universidad). Sin red: las sondas son dobles.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

import agent.port_review as pr
from agent.port_review import (
    ABIERTO, CERRADO, MUDO, CambioDeRed, PortRepository, RespondeATodo, revisar_equipo,
)
from db.repositories import iso
from tests.test_revision_puertos import (  # noqa: F401  (fixtures)
    HOY, Casa, Equipo, camara, hacer, poner_sonda, red, revision, ver,
)


def esperar(c):
    hilo = c.s._hilo
    if hilo:
        hilo.join(20)
    assert not c.s.estado()["running"]


def visto(c, i, puertos, minutos=15):
    """La identificación vuelve a mirar ese equipo dentro de un rato."""
    c.ahora += timedelta(minutes=minutos)
    c.perfiles = {i: {"open_ports": puertos, "last_identified": iso(c.ahora)}}


def llamados(c):
    return {ip for ip, *_ in c.sonda.pedidos}


# -- 3: el repaso no llama a desconocidos ni en redes ajenas ------------------------ #
def test_el_repaso_no_llama_a_nadie_en_una_red_que_nadie_reviso(db, repos):
    c = Casa(db, repos)
    visto(c, c.ids[0], [23, 80])
    c.s.repasar()
    visto(c, c.ids[0], [80])
    assert c.s.repasar() == 0 and c.sonda.pedidos == []


def test_el_repaso_no_llama_a_quien_nadie_registro_ni_reviso(db, repos):
    c = Casa(db, repos)
    c.revisar([c.ids[1]])
    c.sonda.pedidos.clear()
    c.equipos[0]["registered"] = False
    visto(c, c.ids[0], [23, 80])
    c.s.repasar()
    visto(c, c.ids[0], [80])
    assert c.s.repasar() == 0 and c.sonda.pedidos == []
    # Si lo revisa a mano, el repaso sí lo sigue: lo pidió la persona.
    c.revisar([c.ids[0]])
    c.sonda.pedidos.clear()
    visto(c, c.ids[0], [])
    assert c.s.repasar() == 1 and llamados(c) == {"192.168.1.1"}


def test_el_repaso_no_llama_sin_parar_por_lo_que_la_identificacion_no_mira(db, repos):
    """Antes: 144 llamadas al día, para siempre, por un puerto visto una vez."""
    c = Casa(db, repos, Equipo({48123: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    c.s.repo.guardar(i, {48123: ABIERTO}, c.ahora)
    c.sonda.pedidos.clear()
    for _ in range(12):
        visto(c, i, [80], minutos=10)
        c.s.repasar()
    assert c.sonda.pedidos == []


def test_el_repaso_pregunta_una_vez_por_cada_vez_que_se_echa_en_falta(db, repos):
    """Si contestó que sigue abierto, no se repite hasta que la identificación vuelva a no verlo."""
    c = Casa(db, repos)
    i = c.ids[0]
    c.revisar([i])
    c.sonda.pedidos.clear()
    visto(c, i, [])
    assert c.s.repasar() == 1
    c.ahora += timedelta(minutes=10)
    assert c.s.repasar() == 0 and len(c.sonda.pedidos) == 1


def test_con_quien_calla_el_repaso_espera_una_hora(db, repos):
    c = Casa(db, repos)
    i = c.ids[0]
    c.revisar([i])
    c.sonda.estados, c.sonda.resto = {}, MUDO
    c.sonda.pedidos.clear()
    for _ in range(7):
        visto(c, i, [], minutos=10)
        c.s.repasar()
    assert sum(1 for _, p, insistir in c.sonda.pedidos if insistir) == 2


# -- 4 y 5: qué red se revisó a mano -------------------------------------------------- #
def test_un_equipo_que_viaja_no_abre_la_puerta_a_la_red_de_otro(db, repos):
    """El portátil revisado en casa aparece en la universidad: esa red nadie la revisó."""
    c = Casa(db, repos, automatica=lambda: True)
    for e in c.equipos:
        e["network"] = "192.168.1.0/24@CASA"
    c.revisar([c.ids[0]])
    c.sonda.pedidos.clear()
    c.ahora += timedelta(days=8)
    for e in c.equipos:
        e["network"] = "192.168.1.0/24@UNIVERSIDAD"
    assert c.s.cubiertos() == [] and not c.s.semanal() and c.sonda.pedidos == []
    # Y en casa sigue valiendo aunque el que se revisó no esté.
    c.equipos = [{**c.equipos[1], "network": "192.168.1.0/24@CASA"}]
    assert c.s.cubiertos() == [c.ids[1]]


def test_la_automatica_no_convierte_una_red_en_revisada(db, repos):
    c = Casa(db, repos)
    c.equipos[0]["network"] = "192.168.1.0/24@OTRA"
    c.s.iniciar([c.ids[0]], a_mano=False)
    esperar(c)
    assert c.s.cubiertos() == []


def test_si_la_pc_cambia_de_red_se_para_y_no_se_apunta_nada(db, repos):
    """Seguía llamando a las mismas direcciones, que ya son de otra gente."""
    c = Casa(db, repos)
    c.s.EQUIPOS_A_LA_VEZ = 1
    fuera = [None]
    c.s._cambio = lambda e: fuera[0]
    mirar = c.s._revisar

    def revisar(ip, nivel, **k):
        r = mirar(ip, nivel, **k)
        fuera[0] = ("Esta PC cambió de red.", True)
        return r
    c.s._revisar = revisar
    c.s.iniciar()
    esperar(c)
    e = c.s.estado()
    assert llamados(c) == {"192.168.1.1"} and c.s.repo.revisiones() == {} and c.s.repo.registro() == {}
    assert e["interrupted"] == "Esta PC cambió de red." and not e["cancelled"]
    assert [f["reason"] for f in e["failed"]] == ["Esta PC cambió de red."] * 2
    fuera[0], c.s._revisar = None, mirar
    c.revisar()
    assert c.s.estado()["interrupted"] is None and len(c.s.repo.revisiones()) == 2


def test_durante_una_revision_larga_se_mira_cada_poco_en_que_red_esta(db, repos):
    c = Casa(db, repos)
    reloj, fuera, vueltas = [0.0], [None], []
    c.s._reloj = lambda: reloj[0]
    c.s._cambio = lambda e: fuera[0]

    def larga(ip, nivel, *, seguir, **k):
        for n in range(100):
            if not seguir():
                break
            vueltas.append(n)
            reloj[0] += 1.0
            if n == 10:
                fuera[0] = ("Esta PC cambió de red.", True)
        return {"states": {80: ABIERTO}, "banners": {}, "answered": True, "complete": True}
    c.s._revisar = larga
    c.s.iniciar([c.ids[0]], "completa")
    esperar(c)
    assert 10 < len(vueltas) <= 17 and c.s.repo.registro() == {}


def test_si_la_pc_se_suspende_a_mitad_no_sigue_al_despertar(db, repos):
    """Puede despertar en otro sitio, y todo lo que estaba esperando parecería callado."""
    c = Casa(db, repos)
    reloj = [0.0]
    c.s._reloj = lambda: reloj[0]

    def larga(ip, nivel, *, seguir, **k):
        assert seguir()
        reloj[0] += 3600
        assert not seguir()
        return {"states": {80: ABIERTO}, "banners": {}, "answered": True, "complete": True}
    c.s._revisar, c.s.EQUIPOS_A_LA_VEZ = larga, 1
    vistos = []
    c.s._cambio = lambda e: vistos.append(e["ip"])
    c.s.iniciar()
    esperar(c)
    e = c.s.estado()
    assert "suspendi" in e["interrupted"] and c.s.repo.revisiones() == {}
    assert set(vistos) == {"192.168.1.1"} and len(e["failed"]) == 2      # al segundo ni se le llama


def test_si_un_equipo_cambia_de_direccion_los_demas_se_revisan(db, repos):
    c = Casa(db, repos)
    c.s._cambio = lambda e: ("Cambió de dirección a mitad.", False) if e["id"] == c.ids[0] else None
    c.revisar()
    e = c.s.estado()
    assert [f["device_id"] for f in e["failed"]] == [c.ids[0]] and e["interrupted"] is None
    assert list(c.s.repo.revisiones()) == [c.ids[1]] and llamados(c) == {"192.168.1.2"}


def test_comprobar_un_puerto_tampoco_apunta_lo_de_otra_red(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO}))
    c.revisar([c.ids[0]])
    c.sonda.estados = {}
    respuestas = iter([None, ("Esta PC cambió de red.", True)])
    c.s._cambio = lambda e: next(respuestas)
    with pytest.raises(CambioDeRed, match="cambió de red"):
        c.s.comprobar(c.equipos[0], 23)
    assert c.s.repo.registro()[c.ids[0]][23]["state"] == ABIERTO
    c.sonda.pedidos.clear()
    c.s._cambio = lambda e: ("Esta PC cambió de red.", True)
    with pytest.raises(CambioDeRed):
        c.s.comprobar(c.equipos[0], 23)
    assert c.sonda.pedidos == []


# -- 6: lo comprobado durante la revisión manda -------------------------------------- #
def test_ya_lo_cerre_durante_la_completa_no_lo_reabre(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    medido, seguir, mirar = threading.Event(), threading.Event(), c.s._revisar

    def lenta(ip, nivel, **k):
        r = mirar(ip, nivel, **k)           # aquí el 23 aún estaba abierto
        medido.set()
        seguir.wait(10)
        return r
    c.s._revisar = lenta
    c.ahora += timedelta(minutes=5)
    c.s.iniciar([i], "completa")
    assert medido.wait(20)
    c.sonda.estados.pop(23)
    c.ahora += timedelta(minutes=1)
    assert c.s.comprobar(c.equipos[0], 23)["fixed"] is True
    c.ahora += timedelta(minutes=1)
    seguir.set()
    esperar(c)
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO and c.avisos == []


# -- 7: el que se duerme a mitad -------------------------------------------------------- #
class SeDuerme(Equipo):
    """Contesta la primera vez que se le llama y después calla."""

    def __call__(self, ip, puertos, **k):
        r = super().__call__(ip, puertos, **k)
        self.estados, self.resto = {}, MUDO
        return r


@pytest.mark.parametrize("nivel", ["rapida", "completa"])
def test_quien_se_duerme_a_mitad_no_queda_como_todo_cerrado(nivel):
    r = ver(SeDuerme({80: ABIERTO, 554: MUDO}), nivel)
    assert r["answered"] and not r["complete"] and MUDO not in r["states"].values()
    assert r["states"][80] == ABIERTO and r["states"][23] == CERRADO and r["checked"] < 100


def test_quien_tapa_puertos_pero_sigue_ahi_si_esta_completo():
    e = Equipo({21: CERRADO, 22: CERRADO, 53: CERRADO, 445: ABIERTO}, resto=MUDO)
    r = ver(e)
    assert r["complete"] and r["states"][23] == MUDO
    # Se vuelve a llamar primero donde estaba abierto: es lo que mejor dice si sigue ahí.
    assert e.pedidos[-1][1][0] == 445 and len(e.pedidos[-1][1]) == 3


def test_una_revision_a_medias_no_vale_para_decir_que_algo_es_nuevo(db, camara):
    repo = PortRepository(db)
    repo.guardar(camara, {80: ABIERTO}, HOY, nivel="rapida", completa=False)
    assert repo.revisiones()[camara]["answered_at"] is None
    assert revision(repo, camara, {80: ABIERTO, 23: ABIERTO}, 1) == []
    # Con una buena anterior sí se puede comparar, aunque la última quedara a medias.
    repo.guardar(camara, {80: ABIERTO}, HOY + timedelta(days=2), nivel="rapida", completa=False)
    assert revision(repo, camara, {80: ABIERTO, 5555: ABIERTO}, 3) == [5555]


# -- 8: la semanal ------------------------------------------------------------------------ #
def medio_dia(c):
    for _ in range(24):
        c.ahora += timedelta(minutes=30)
        c.s.semanal()
        hilo = c.s._hilo
        if hilo:
            hilo.join(20)


def test_la_semanal_no_insiste_con_quien_acepta_todo(db, repos):
    c = Casa(db, repos, automatica=lambda: True)
    c.revisar([c.ids[1]])
    llamadas, mirar = [], c.s._revisar

    def revisar(ip, nivel, **k):
        llamadas.append(ip)
        if ip.endswith(".1"):
            raise RespondeATodo(ip)
        return mirar(ip, nivel, **k)
    c.s._revisar = revisar
    medio_dia(c)
    assert llamadas == ["192.168.1.1"]
    c.ahora += timedelta(days=7)
    c.s.semanal()
    esperar(c)
    assert sorted(llamadas) == ["192.168.1.1", "192.168.1.1", "192.168.1.2"]


def test_con_quien_no_contesta_la_semanal_prueba_al_dia_siguiente(db, repos):
    c = Casa(db, repos, automatica=lambda: True)
    c.revisar([c.ids[1]])
    c.sonda.estados, c.sonda.resto = {}, MUDO
    c.sonda.pedidos.clear()
    medio_dia(c)
    assert len({id(p) for p in c.sonda.pedidos}) == 2          # una revisión: la pasada y lo grave otra vez
    medio_dia(c)
    c.ahora += timedelta(hours=1)
    c.s.semanal()
    esperar(c)
    assert len(c.sonda.pedidos) == 4


def test_parar_la_semanal_la_deja_para_manana(db, repos):
    """Volvía a empezar a los treinta minutos de decirle que parase."""
    c = Casa(db, repos, automatica=lambda: True)
    c.revisar([c.ids[1]])
    dentro, seguir, veces = threading.Event(), threading.Event(), []

    def lenta(ip, nivel, **k):
        veces.append(ip)
        dentro.set()
        seguir.wait(10)
        return {"states": {80: ABIERTO}, "banners": {}, "answered": True, "complete": True}
    c.s._revisar = lenta
    c.ahora += timedelta(minutes=30)
    assert c.s.semanal() and dentro.wait(10)
    c.s.cancelar()
    seguir.set()
    esperar(c)
    c.ahora += timedelta(hours=23)
    assert not c.s.semanal()
    c.ahora += timedelta(hours=1)
    assert c.s.semanal()
    esperar(c)
    assert veces == ["192.168.1.1"] * 2


def test_parar_a_mitad_no_repite_manana_lo_que_ya_se_reviso(db, repos):
    c = Casa(db, repos, automatica=lambda: True)
    c.revisar()
    c.ahora += timedelta(days=8)
    c.s.EQUIPOS_A_LA_VEZ, mirar = 1, c.s._revisar

    def revisar(ip, nivel, **k):
        if ip.endswith(".2"):
            c.s.cancelar()
        return mirar(ip, nivel, **k)
    c.s._revisar = revisar
    assert c.s.semanal()
    esperar(c)
    assert c.s.repo.proximas() == {c.ids[0]: c.ahora + timedelta(days=7), c.ids[1]: c.ahora + timedelta(days=1)}


def test_cerrar_la_app_a_mitad_no_se_salta_la_semana(db, repos):
    c = Casa(db, repos, automatica=lambda: True)
    c.revisar([c.ids[1]])
    dentro, seguir = threading.Event(), threading.Event()

    def lenta(ip, nivel, **k):
        dentro.set()
        seguir.wait(10)
        return {"states": {80: ABIERTO}, "banners": {}, "answered": True, "complete": True}
    c.s._revisar = lenta
    assert c.s.semanal() and dentro.wait(10)
    c.s.detener(espera=0)
    seguir.set()
    esperar(c)
    assert c.s.repo.proximas().get(c.ids[0]) is None and c.ids[0] not in c.s.repo.revisiones()


def test_un_reloj_que_estuvo_adelantado_no_apaga_la_semanal(db, repos):
    c = Casa(db, repos, automatica=lambda: True)
    c.ahora += timedelta(days=400)
    c.revisar()
    c.ahora -= timedelta(days=400)
    assert c.s.semanal()
    esperar(c)
    assert not c.s.semanal()


# -- 12: un aviso que no sale se reintenta ------------------------------------------------ #
def test_si_el_aviso_falla_se_reintenta_y_la_revision_vale(db, repos):
    c = Casa(db, repos)
    c.revisar([c.ids[0]])
    real, fallos = c.s._avisar, [1, 1]

    def avisar(e, r):
        if fallos:
            fallos.pop()
            raise RuntimeError("database is locked")
        real(e, r)
    c.s._avisar = avisar
    c.sonda.estados[23] = ABIERTO
    c.ahora += timedelta(days=1)
    c.revisar([c.ids[0]])
    assert c.avisos == [] and c.s.estado()["failed"] == [] and c.s.repo.registro()[c.ids[0]][23]["state"] == ABIERTO
    c.s.repasar()
    assert c.avisos == []
    c.s.repasar()
    c.s.repasar()
    assert c.avisos == [(c.ids[0], [23])]


def test_un_aviso_pendiente_de_algo_ya_cerrado_no_sale(db, repos):
    c = Casa(db, repos)
    c.revisar([c.ids[0]])
    real, c.s._avisar = c.s._avisar, lambda e, r: 1 / 0
    c.sonda.estados[23] = ABIERTO
    c.ahora += timedelta(days=1)
    c.revisar([c.ids[0]])
    c.s._avisar = real
    c.sonda.estados.pop(23)
    c.ahora += timedelta(minutes=5)
    c.s.comprobar(c.equipos[0], 23)
    c.s.repasar()
    assert c.avisos == []


def test_lo_abierto_por_un_equipo_ausente_se_avisa_sabiendo_que_equipo_es(db, repos):
    """Sin saber el tipo, el escritorio remoto de un PC salía como si fuera el de una cámara."""
    c = Casa(db, repos)
    c.revisar([c.ids[0]])
    ausente = {**c.equipos.pop(0), "type": "PC con Windows"}
    visto(c, ausente["id"], [80, 445, 5555])
    c.s.repasar()
    assert c.avisos == []
    c.equipos.insert(0, ausente)
    c.s.repasar()
    assert c.avisos == [(ausente["id"], [5555])]


# -- 13: si el hilo no arranca -------------------------------------------------------------- #
def test_si_no_se_puede_empezar_no_queda_en_marcha(db, repos, monkeypatch):
    c = Casa(db, repos)

    class SinHilos(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")
    with monkeypatch.context() as m:
        m.setattr(pr.threading, "Thread", SinHilos)
        with pytest.raises(RuntimeError):
            c.s.iniciar()
    assert not c.s.estado()["running"] and c.s.estado()["finished_at"]
    c.revisar()
    assert len(c.s.repo.revisiones()) == 2


def test_si_la_base_falla_al_empezar_se_dice(db, repos):
    c = Casa(db, repos)
    registro, c.s.repo.registro = c.s.repo.registro, lambda *a: 1 / 0
    c.s.iniciar()
    esperar(c)
    c.s.repo.registro = registro
    assert c.s.estado()["interrupted"] and c.sonda.pedidos == []


# -- 15: el repaso no estorba, el reloj y los saludos viejos ---------------------------------- #
def test_el_repaso_no_impide_revisar_y_cede_el_paso(db, repos):
    c = Casa(db, repos)
    c.revisar()
    c.ahora += timedelta(minutes=15)
    c.perfiles = {i: {"open_ports": [], "last_identified": iso(c.ahora)} for i in c.ids}
    dentro, seguir, pedidos = threading.Event(), threading.Event(), []

    def lenta(ip, puertos, **k):
        pedidos.append(ip)
        dentro.set()
        seguir.wait(10)
        return {p: ABIERTO for p in puertos}
    c.s._probar = lenta
    hilo = threading.Thread(target=c.s.repasar)
    hilo.start()
    assert dentro.wait(10)
    try:
        assert c.s.repasar() == 0            # no se pisan dos repasos
        assert c.s._turno.acquire(blocking=False), "el botón tiene que poder empezar"
    finally:
        seguir.set()
        hilo.join(10)
    assert pedidos == ["192.168.1.1"]        # con una revisión en marcha, no llama al siguiente
    c.s._turno.release()


def test_una_fecha_futura_no_impide_dar_por_cerrado(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.ahora += timedelta(days=30)
    c.revisar([i])
    c.ahora -= timedelta(days=30)
    c.sonda.estados.pop(23)
    assert c.s.comprobar(c.equipos[0], 23)["fixed"] is True
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO
    c.perfiles = {i: {"open_ports": [23, 80], "last_identified": iso(c.ahora + timedelta(days=30))}}
    c.s.repasar()
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO


def test_el_saludo_de_un_programa_que_ya_no_esta_no_se_queda(db, camara):
    repo = PortRepository(db)
    leer = lambda: repo.registro(camara)[camara][8080]["banner"]  # noqa: E731
    revision(repo, camara, {8080: ABIERTO, 80: CERRADO}, banners={8080: "SSH-2.0-viejo"})
    revision(repo, camara, {8080: ABIERTO}, 1)
    assert leer() == "SSH-2.0-viejo"                       # esta vez no se le escuchó
    revision(repo, camara, {8080: ABIERTO}, 2, banners={8080: None})
    assert leer() is None                                  # se le escuchó y no dijo nada
    revision(repo, camara, {8080: ABIERTO}, 3, banners={8080: "SSH-2.0-viejo"})
    revision(repo, camara, {8080: CERRADO, 80: CERRADO}, 4)
    revision(repo, camara, {8080: ABIERTO}, 5)
    assert leer() is None


def test_la_revision_dice_a_quien_escucho_aunque_callara():
    r = revisar_equipo("192.168.1.9", probar=Equipo({80: ABIERTO}), saludo=lambda *a: None)
    assert r["banners"] == {80: None}


# -- con la app montada ------------------------------------------------------------------------ #
CASA_MAC, OTRA_MAC = "CA:5A:00:00:00:01", "0F:1C:1A:00:00:01"


@pytest.fixture
def router(red, monkeypatch):  # noqa: F811
    """{"escaner": MAC que vio el último ciclo, "arp": la que Windows tiene ahora}."""
    from api.routers import ports
    r = {"escaner": CASA_MAC, "arp": CASA_MAC, "anotada": CASA_MAC}
    monkeypatch.setattr(ports, "network_identity",
                        lambda st, *a: ({red: r["anotada"]}, {"192.168.1.0/24": r["escaner"]} if r["escaner"] else {}))
    monkeypatch.setattr(ports, "leer_arp", lambda *a: {"192.168.1.1": r["arp"]} if r["arp"] else {})
    return r


def equipo_de(app, i):
    from api.routers import ports
    return ports.objetivos(app.state, [i])


@pytest.mark.parametrize("escaner,arp,red_", [
    (CASA_MAC, CASA_MAC, f"192.168.1.0/24@{CASA_MAC}"), (CASA_MAC, None, f"192.168.1.0/24@{CASA_MAC}"),
    (None, CASA_MAC, f"192.168.1.0/24@{CASA_MAC}"), (None, None, None)])
async def test_en_que_red_esta_el_equipo(app, red, router, escaner, arp, red_):  # noqa: F811
    router.update(escaner=escaner, arp=arp)
    (e,), _ = equipo_de(app, red)
    assert e["network"] == red_


@pytest.mark.parametrize("escaner,arp", [(CASA_MAC, OTRA_MAC), (OTRA_MAC, CASA_MAC), (OTRA_MAC, OTRA_MAC)])
async def test_recien_llegado_a_otra_red_con_las_mismas_direcciones_no_se_mira_a_nadie(  # noqa: F811
        client, app, red, router, escaner, arp):
    """Basta con que uno de los dos (el último escaneo o Windows) vea otro router."""
    router.update(escaner=escaner, arp=arp)
    si, no = equipo_de(app, red)
    assert si == [] and no[0]["reason"] == "Es de otra red."
    assert (await client.get(f"/api/devices/{red}/ports")).json()["why_not"] == "Es de otra red."


async def test_un_equipo_de_esta_red_con_el_router_en_duda_no_entra_en_la_automatica(app, red, router):  # noqa: F811
    router.update(escaner=CASA_MAC, arp=OTRA_MAC, anotada=None)
    (e,), _ = equipo_de(app, red)
    assert e["network"] is None


@pytest.mark.parametrize("que,motivo,de_la_pc", [
    ("nada", None, None), ("router", "cambió de red", True), ("pc", "cambió de red", True),
    ("sin_red", "cambió de red", True), ("direccion", "Cambió de dirección", False),
    ("ocupada", "Otro equipo usa ahora su dirección.", False), ("borrado", "Ya no está en la lista.", False)])
async def test_que_se_vigila_mientras_dura(app, red, router, seed, monkeypatch, que, motivo, de_la_pc):  # noqa: F811
    from agent.interfaces import ActiveSubnet
    from api.routers import ports
    (e,), _ = equipo_de(app, red)
    subred = dict(iface="Wi-Fi", cidr="192.168.1.0/24", gateway="192.168.1.1", host_count=254, description="Wi-Fi")
    if que == "router":
        router["arp"] = OTRA_MAC
    elif que in ("pc", "sin_red"):
        nuevas = [] if que == "sin_red" else [ActiveSubnet(local_ip="192.168.1.77", **subred)]
        monkeypatch.setattr(ports, "current_networks", lambda *a, **k: nuevas)
    elif que == "ocupada":
        seed(app, mac="A4:00:00:00:00:44", ip="192.168.1.9")
    elif que in ("direccion", "borrado"):
        with app.state.db.connect() as c:
            c.execute("UPDATE devices SET ip = '192.168.1.50' WHERE id = ?" if que == "direccion"
                      else "DELETE FROM devices WHERE id = ?", (red,))
    r = ports.cambio(app.state, e)
    assert r is None if motivo is None else (motivo in r[0] and r[1] is de_la_pc)


async def test_los_apagados_solo_salen_si_se_pregunta_por_ellos(app, red, router, seed):  # noqa: F811
    from api.routers import ports
    i = seed(app, mac="A4:00:00:00:00:55", ip="192.168.1.55").device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id = ?", (i,))
    assert ports.objetivos(app.state)[1] == []
    assert [n["device_id"] for n in ports.objetivos(app.state, [i])[1]] == [i]


def test_una_red_detras_de_otro_router_no_es_la_de_esta_pc():
    from agent.interfaces import ActiveSubnet
    from api.routers import ports
    lejos = ActiveSubnet(iface="routed:192.168.1.254", local_ip="", cidr="10.9.0.0/24", gateway="192.168.1.254",
                         host_count=254, description="Red enrutada")
    assert ports._subred_de("10.9.0.4", [lejos]) is None and ports._subred_de(None, [lejos]) is None


async def test_quedarse_sin_linea_a_mitad_no_es_cambiar_de_red(app, red, router):  # noqa: F811
    """Un equipo que se duerme deja de verse: de eso se ocupa la propia revisión."""
    from api.routers import ports
    (e,), _ = equipo_de(app, red)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id = ?", (red,))
    assert ports.cambio(app.state, e) is None


async def test_la_app_vigila_la_red_de_verdad(client, app, red, router):  # noqa: F811
    """Que el servicio montado use esa vigilancia, y no solo en las pruebas."""
    sonda = Equipo({80: ABIERTO})

    def cambia(ip, puertos, **k):
        router["arp"] = OTRA_MAC
        return sonda(ip, puertos, **k)
    poner_sonda(app, cambia)
    await hacer(client, app, {"device_id": red})
    r = (await client.get(f"/api/devices/{red}/ports")).json()
    assert r["reviewed_at"] is None and "cambió de red" in r["review"]["failed"][0]["reason"]


async def test_el_puerto_suelto_explica_el_cambio_de_red(client, app, red, router):  # noqa: F811
    def cambia(ip, puertos, **k):
        router["arp"] = OTRA_MAC
        return {p: CERRADO for p in puertos}
    app.state.port_review._probar = cambia
    r = await client.post(f"/api/devices/{red}/ports/23/check")
    assert r.status_code == 409 and "cambió de red" in r.json()["detail"]


async def test_la_automatica_no_se_va_con_el_portatil(client, app, red, router):  # noqa: F811
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET owner = 'Ana' WHERE id = ?", (red,))
    poner_sonda(app, Equipo({80: ABIERTO}))
    assert (await client.get("/api/ports")).json()["network_reviewed"] is False
    await hacer(client, app, {"device_id": red})
    r = (await client.get("/api/ports")).json()
    assert r["automatic_covers"] == 1 and r["network_reviewed"] is True
    router.update(escaner=OTRA_MAC, arp=OTRA_MAC, anotada=OTRA_MAC)      # el escaneo ya lo vio en la otra red
    r = (await client.get("/api/ports")).json()
    assert r["automatic_covers"] == 0 and r["network_reviewed"] is False


async def test_no_se_sabe_no_es_apagado(client, app, red, monkeypatch):  # noqa: F811
    """Recién abierta la app aún no ha visto a nadie: no puede decir que esté apagado."""
    monkeypatch.setattr(type(app.state.scanner), "presence_gaps",
                        lambda self: {"stale": "la app aún no ha terminado el primer escaneo", "blind": {}})
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(datetime.now(timezone.utc) - timedelta(hours=9)), red))
    motivo = (await client.get(f"/api/devices/{red}/ports")).json()["why_not"]
    assert "No se sabe si está en línea" in motivo and "primer escaneo" in motivo and "apagado" not in motivo
    r = await client.post("/api/ports/review", json={"device_id": red})
    assert r.status_code == 409 and "primer escaneo" in r.json()["detail"]


def test_una_base_que_ya_estaba_en_la_version_8_recibe_lo_nuevo(tmp_path):
    from db.database import Database
    ruta = str(tmp_path / "ocho.db")
    vieja = Database(ruta)
    vieja.init()
    with vieja.connect() as c:
        for tabla in ("port_networks", "port_schedule", "port_alerts"):
            c.execute(f"DROP TABLE {tabla}")
        c.execute("PRAGMA user_version = 8")
    vieja.close()
    nueva = Database(ruta)
    nueva.init()
    assert nueva.schema_version() == 9 and PortRepository(nueva).proximas() == {}
