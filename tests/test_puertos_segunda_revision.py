"""Revisión de puertos: lo que encontraron dos revisores en contexto limpio (22-dic-2026).

Todo trata de no afirmar lo que no se sabe: ni «está cerrado» de un equipo que dormía,
ni «sigue abierto» de lo que se acaba de cerrar, ni lo de un equipo dicho de otro.
Sin red: las sondas, los adaptadores y la salida de `arp -a` son dobles.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import agent.arp_defense as ad
from agent.port_review import ABIERTO, CERRADO, MUDO, CambioDeRed, abiertos, revisar_equipo
from api.routers.devices import current_networks as REDES_DE_VERDAD
from db.repositories import iso
from tests.test_puertos_dificiles import CASA_MAC, OTRA_MAC, router  # noqa: F401  (fixture)
from tests.test_puertos_panel import PARADA, TELNET, WEB, abrir, ficha, revisada
from tests.test_revision_panel import con_node, equipo, js  # noqa: F401  (fixture)
from tests.test_revision_puertos import Casa, Equipo, hacer, poner_sonda, red  # noqa: F401  (fixture)


class Dormilon(Equipo):
    """No contesta a las primeras `duerme` preguntas; después sí."""

    def __init__(self, estados, duerme):
        super().__init__(estados)
        self.duerme = duerme

    def __call__(self, ip, puertos, **k):
        salida = super().__call__(ip, puertos, **k)
        return {p: MUDO for p in salida} if len(self.pedidos) <= self.duerme else salida


# -- un equipo que despierta a mitad ------------------------------------------------------- #
def test_lo_que_callo_mientras_dormia_se_pregunta_otra_vez():
    """Salía «ninguno de los 78 puertos está abierto» con el escritorio remoto abierto."""
    r = revisar_equipo("192.168.1.9", probar=Dormilon({80: ABIERTO, 3389: ABIERTO, 5900: ABIERTO}, 1),
                       saludo=lambda *a: None)
    assert [p for p, e in r["states"].items() if e == ABIERTO] == [80, 3389, 5900] and r["complete"]


def test_tambien_si_despierta_en_la_revision_completa():
    sonda = Dormilon({3389: ABIERTO, 700: ABIERTO, 40000: ABIERTO}, 2)
    r = revisar_equipo("192.168.1.9", "completa", probar=sonda, saludo=lambda *a: None)
    assert sorted(p for p, e in r["states"].items() if e == ABIERTO) == [700, 3389, 40000]


def test_a_quien_contesta_o_calla_siempre_no_se_le_pregunta_de_mas():
    despierto, mudo = Equipo({80: ABIERTO}), Equipo({}, resto=MUDO)
    revisar_equipo("192.168.1.9", probar=despierto, saludo=lambda *a: None)
    revisar_equipo("192.168.1.9", probar=mudo, saludo=lambda *a: None)
    assert (len(despierto.pedidos), len(mudo.pedidos)) == (1, 2)


def test_despertar_a_mitad_no_da_alertas_en_la_revision_siguiente(db, repos):
    c = Casa(db, repos, Dormilon({5900: ABIERTO, 3389: ABIERTO}, 1))
    i = c.ids[0]
    c.revisar([i])
    c.ahora += timedelta(days=1)
    c.revisar([i])
    assert c.avisos == [] and c.s.repo.registro(i)[i][5900]["state"] == ABIERTO


# -- lo que vio la identificación y se cerró después ------------------------------------------ #
def _con_telnet_visto(db, repos):
    """La identificación vio Telnet; el dueño lo cerró; el repaso aún no ha pasado."""
    c = Casa(db, repos, Equipo({80: ABIERTO}))
    i = c.ids[0]
    c.perfiles = {i: {"open_ports": [23, 80], "last_identified": iso(c.ahora)}}
    c.ahora += timedelta(minutes=3)
    return c, i


@pytest.mark.parametrize("como", ["comprobar", "revisar"])
def test_lo_que_se_acaba_de_ver_cerrado_no_sigue_en_rojo_ni_avisa_luego(db, repos, como):
    """El aviso decía «ya está cerrado», la ficha seguía en «Riesgo alto» y el repaso avisaba de que «se abrió»."""
    c, i = _con_telnet_visto(db, repos)
    if como == "comprobar":
        assert c.s.comprobar(c.equipos[0], 23)["fixed"] is True
    else:
        c.revisar([i])
    fila = c.s.repo.registro(i)[i]
    assert fila[23]["state"] == CERRADO and fila[23]["closed_at"] and 23 not in abiertos(c.perfiles[i], fila)
    c.ahora += timedelta(minutes=10)
    c.s.repasar()
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO and c.avisos == []


def test_un_puerto_raro_que_vio_la_identificacion_entra_en_la_revision_rapida(db, repos):
    c = Casa(db, repos, Equipo({80: ABIERTO}))
    i = c.ids[0]
    c.perfiles = {i: {"open_ports": [48123], "last_identified": iso(c.ahora)}}
    c.ahora += timedelta(minutes=3)
    c.revisar([i])
    assert c.s.repo.registro(i)[i][48123]["state"] == CERRADO


def test_si_de_verdad_se_abrio_despues_de_la_revision_avisa_una_vez(db, repos):
    c = Casa(db, repos, Equipo({80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    c.ahora += timedelta(hours=1)
    c.perfiles = {i: {"open_ports": [23, 80], "last_identified": iso(c.ahora)}}
    c.sonda.estados[23] = ABIERTO
    c.ahora += timedelta(minutes=5)
    assert c.s.comprobar(c.equipos[0], 23)["fixed"] is False
    c.s.repasar()
    assert c.avisos == [(i, [23])]


# -- «ya lo cerré» y el repaso ------------------------------------------------------------------ #
def test_comprobar_mientras_el_equipo_arranca_no_da_por_cerrado(db, repos):
    """Muchas cámaras se reinician al cambiar un ajuste: callaba al 23, contestaba al 80, y «ya está cerrado»."""
    c = Casa(db, repos, Dormilon({23: ABIERTO, 80: ABIERTO}, 1))
    assert c.s.comprobar(c.equipos[0], 23) == {"port": 23, "state": ABIERTO, "answered": True, "fixed": False}


def test_un_puerto_tapado_con_el_equipo_despierto_si_esta_arreglado(db, repos):
    c = Casa(db, repos, Equipo({23: MUDO, 80: ABIERTO}))
    assert c.s.comprobar(c.equipos[0], 23) == {"port": 23, "state": MUDO, "answered": True, "fixed": True}


def test_si_la_pc_se_suspende_con_la_pregunta_en_el_aire_no_se_concluye_nada(db, repos):
    reloj = [0.0]
    c = Casa(db, repos, Equipo({23: MUDO, 80: ABIERTO}), reloj=lambda: reloj[0])
    sonda = c.s._probar

    def dormida(ip, puertos, **k):
        reloj[0] += 3600
        return sonda(ip, puertos, **k)
    c.s._probar = dormida
    with pytest.raises(CambioDeRed, match="suspendió"):
        c.s.comprobar(c.equipos[0], 23)
    assert c.s.repo.registro() == {}


def test_el_repaso_no_reabre_lo_que_se_comprobo_mientras_preguntaba(db, repos):
    """Guardaba con la hora de acabar: su «abierto» viejo ganaba al «cerrado» recién comprobado."""
    c = Casa(db, repos, Equipo({21: ABIERTO, 23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    c.ahora += timedelta(hours=1)
    c.perfiles = {i: {"open_ports": [80], "last_identified": iso(c.ahora)}}
    c.ahora += timedelta(minutes=1)
    sonda, veces = c.s._probar, []

    def preguntar(ip, puertos, **k):
        visto = sonda(ip, puertos, **k)
        if not veces:                     # el dueño lo cierra y lo comprueba con el repaso a medias
            veces.append(1)
            c.sonda.estados.pop(23)
            c.ahora += timedelta(seconds=1)
            assert c.s.comprobar(c.equipos[0], 23)["fixed"] is True
            c.ahora += timedelta(seconds=2)
        return visto
    c.s._probar = preguntar
    c.s.repasar()
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO and c.avisos == []


def _cerrado_que_la_identificacion_ya_no_ve(c, i):
    c.sonda.estados.pop(23)
    c.perfiles = {i: {"open_ports": [80], "last_identified": iso(c.ahora)}}
    c.ahora += timedelta(minutes=5)


def test_un_reloj_que_estuvo_adelantado_no_ciega_al_repaso(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.ahora += timedelta(days=30)
    c.revisar([i])
    c.ahora -= timedelta(days=30)
    c.s._callados[i] = c.ahora + timedelta(days=30)
    _cerrado_que_la_identificacion_ya_no_ve(c, i)
    assert c.s.repasar() == 1 and c.s.repo.registro(i)[i][23]["state"] == CERRADO


def test_a_quien_acaba_de_callar_no_se_le_insiste_antes_de_una_hora(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    c.ahora += timedelta(minutes=1)
    _cerrado_que_la_identificacion_ya_no_ve(c, i)
    c.sonda.resto = c.sonda.estados[80] = MUDO
    assert [c.s.repasar(), c.s.repasar()] == [1, 0]
    c.ahora += timedelta(minutes=61)
    assert c.s.repasar() == 1


def test_a_quien_solo_miro_la_automatica_se_le_deja_en_paz_al_quitarlo(db, repos):
    """Le ponías nombre a una visita, lo borrabas, y la app seguía llamándola cada quince minutos."""
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}), automatica=lambda: True)
    a_mano, visita = c.ids
    c.revisar([a_mano])
    assert c.s.semanal() and (c.s._hilo is None or c.s._hilo.join(20) is None)
    assert set(c.s.repo.revisiones()) == {a_mano, visita} and c.s.repo.a_mano() == {a_mano}
    c.equipos = [{**e, "registered": False} for e in c.equipos]
    c.ahora += timedelta(minutes=1)
    c.sonda.estados.pop(23)
    c.perfiles = {i: {"open_ports": [80], "last_identified": iso(c.ahora)} for i in c.ids}
    c.ahora += timedelta(minutes=1)
    c.sonda.pedidos.clear()
    c.s.repasar()
    assert {ip for ip, *_ in c.sonda.pedidos} == {"192.168.1.1"}, "al que se revisó a mano sí se le sigue mirando"


def test_parar_se_nota_al_momento(db, repos):
    vistos = []

    def revisar(ip, nivel, *, seguir, **k):
        vistos.append(c.s.cancelar()["cancelled"])
        return {"states": {}, "banners": {}, "answered": False, "complete": False}
    c = Casa(db, repos, revisar=revisar)
    c.revisar([c.ids[0]])
    assert vistos == [True] and c.s.estado()["cancelled"]


def test_parar_sin_nada_en_marcha_no_deja_nada_por_parado(db, repos):
    c = Casa(db, repos)
    c.revisar([c.ids[0]])
    assert c.s.cancelar()["cancelled"] is False


def test_lo_que_vio_la_identificacion_con_el_reloj_adelantado_no_cuenta(db, repos):
    """Un «abierto» con fecha de dentro de un mes no lo podría cerrar ninguna revisión."""
    c = Casa(db, repos, Equipo({80: ABIERTO}))
    i = c.ids[0]
    c.perfiles = {i: {"open_ports": [23], "last_identified": iso(c.ahora + timedelta(days=30))}}
    c.s.repasar()
    assert c.s.repo.registro() == {}


def test_entre_dos_comprobaciones_a_la_vez_manda_la_que_empezo_despues(db, repos):
    """La primera se quedó esperando y guardaba la última: «sigue abierto» de antes de cerrarlo."""
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO}))
    i = c.ids[0]
    c.revisar([i])
    c.ahora += timedelta(minutes=5)
    sonda, veces = c.s._probar, []

    def preguntar(ip, puertos, **k):
        visto = sonda(ip, puertos, **k)
        if not veces:
            veces.append(1)
            c.sonda.estados.pop(23)
            c.ahora += timedelta(seconds=1)
            assert c.s.comprobar(c.equipos[0], 23)["state"] == CERRADO
            c.ahora += timedelta(seconds=2)
        return visto
    c.s._probar = preguntar
    c.s.comprobar(c.equipos[0], 23)
    assert c.s.repo.registro(i)[i][23]["state"] == CERRADO


# -- en qué red está la PC ------------------------------------------------------------------------ #
DOS = ("\nInterfaz: 192.168.1.2 --- 0x5\n  Dirección de Internet          Dirección física      Tipo\n"
       f"  192.168.1.1           {CASA_MAC.replace(':', '-').lower()}     dinámico\n"
       "  192.168.1.9           a4-00-00-00-00-09     dinámico\n"
       "\nInterface: 192.168.1.140 --- 0x1a\n  Internet Address      Physical Address      Type\n"
       f"  192.168.1.1           {OTRA_MAC.replace(':', '-').lower()}     dynamic\n")


@pytest.fixture
def dos_adaptadores(monkeypatch):
    class R:
        stdout = DOS
    monkeypatch.setattr(ad.subprocess, "run", lambda *a, **k: R())


def test_cada_adaptador_tiene_su_tabla(dos_adaptadores):
    tablas = ad.read_arp_tables()
    assert tablas["192.168.1.2"]["192.168.1.1"] == CASA_MAC and tablas["192.168.1.140"] == {"192.168.1.1": OTRA_MAC}
    assert ad.read_arp_table()["192.168.1.9"] == "A4:00:00:00:00:09"


@pytest.mark.parametrize("sale_por,mac", [("192.168.1.2", CASA_MAC), ("192.168.1.140", OTRA_MAC), (None, OTRA_MAC)])
def test_el_router_es_el_del_adaptador_por_el_que_se_sale(dos_adaptadores, monkeypatch, sale_por, mac):
    """Cable y VPN con el mismo 192.168.1.1: leer el otro parecía una suplantación del router."""
    monkeypatch.setattr(ad, "_local_ip_towards", lambda ip: sale_por)
    assert ad.gateway_mac("192.168.1.1") == mac
    assert ad.gateway_mac("192.168.1.9") == "A4:00:00:00:00:09" and ad.gateway_mac("192.168.1.77") is None


def test_preguntar_por_donde_se_sale_no_necesita_red():
    assert ad._local_ip_towards("127.0.0.1") == "127.0.0.1" and ad._local_ip_towards("no es una ip") is None


@pytest.fixture
def arp_de_verdad(monkeypatch):
    """`leer_arp` tal cual, sobre lo que diga el doble de `arp -a` (conftest lo vacía para los demás)."""
    import importlib.util

    from api.routers import ports
    spec = importlib.util.spec_from_file_location("api.routers.ports_limpio", ports.__file__)
    limpio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(limpio)
    monkeypatch.setattr(ports, "leer_arp", limpio.leer_arp)
    return limpio


async def test_con_dos_redes_iguales_a_la_vez_los_de_casa_se_pueden_revisar(  # noqa: F811
        client, app, red, dos_adaptadores, arp_de_verdad, monkeypatch):
    """«No se puede revisar: es de otra red», con el equipo delante y en línea."""
    from api.routers import ports
    monkeypatch.setattr(ports, "network_identity",
                        lambda st, *a: ({red: CASA_MAC}, {"192.168.1.0/24": CASA_MAC}))
    (e,), no = ports.objetivos(app.state, [red])
    assert no == [] and e["network"] == f"192.168.1.0/24@{CASA_MAC}"
    assert arp_de_verdad.leer_arp("192.168.1.140") == {"192.168.1.1": OTRA_MAC}
    assert "192.168.1.9" in arp_de_verdad.leer_arp("10.0.0.1"), "sin saber cuál es, todas"


def _redes_de_windows(monkeypatch, app, redes):
    """`current_networks` de verdad: solo se dobla lo que dice Windows."""
    from api.routers import devices, ports
    monkeypatch.setattr(devices, "current_networks", REDES_DE_VERDAD)
    monkeypatch.setattr(ports, "current_networks", REDES_DE_VERDAD)
    monkeypatch.setattr(devices, "list_active_subnets", lambda: list(redes))
    devices._networks_cache.clear()


def _subred(**k):
    from agent.interfaces import ActiveSubnet
    return ActiveSubnet(**{**dict(iface="Wi-Fi", local_ip="192.168.1.2", cidr="192.168.1.0/24", gateway="192.168.1.1",
                                  host_count=254, description="Wi-Fi"), **k})


@pytest.mark.parametrize("despues", [[], [dict(gateway="192.168.1.254")], [dict(local_ip="192.168.1.33")]])
async def test_un_cambio_de_red_se_nota_al_momento_y_no_a_los_quince_segundos(  # noqa: F811
        app, red, router, monkeypatch, despues):
    """Con la lista de hace 15 s se guardaba lo de otra red, o «no contestó» de media casa."""
    from api.routers import ports
    redes = [_subred()]
    _redes_de_windows(monkeypatch, app, redes)
    (e,), _ = ports.objetivos(app.state, [red])
    assert ports.cambio(app.state, e) is None
    redes[:] = [_subred(**k) for k in despues]
    router["arp"] = None if despues else CASA_MAC           # Windows aún no conoce al router nuevo
    assert ports.cambio(app.state, e) == ("Esta PC cambió de red.", True)


async def test_si_se_cae_el_wifi_a_mitad_no_se_apunta_que_no_contestaron(  # noqa: F811
        client, app, red, router, monkeypatch):
    redes = [_subred()]
    _redes_de_windows(monkeypatch, app, redes)
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {"device_id": red})
    buena = app.state.port_review.repo.revisiones()[red]

    def sin_red(ip, puertos, **k):
        redes.clear()
        return {p: MUDO for p in puertos}
    poner_sonda(app, sin_red)
    await hacer(client, app, {"device_id": red})
    estado = app.state.port_review.estado()
    assert estado["interrupted"] == "Esta PC cambió de red." and app.state.port_review.repo.revisiones()[red] == buena


# -- una dirección, dos equipos ---------------------------------------------------------------------- #
@pytest.fixture
def disputada(app, red, router, seed, monkeypatch):  # noqa: F811
    """La cámara y otro equipo contestaron por la misma IP en el mismo barrido."""
    otro = seed(app, mac="A4:00:00:00:00:44", ip="192.168.1.9", hostname="visita").device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = (SELECT MAX(last_seen) FROM devices)")

    def windows_dice(mac):
        from api.routers import ports
        tabla = {"192.168.1.1": CASA_MAC, **({"192.168.1.9": mac} if mac else {})}
        monkeypatch.setattr(ports, "leer_arp", lambda *a: tabla)
    return red, otro, windows_dice


@pytest.mark.parametrize("mac,gana", [("A4:00:00:00:00:09", 0), ("a4-00-00-00-00-44", 1), (None, None)])
async def test_en_un_empate_la_direccion_es_de_quien_diga_windows(app, disputada, mac, gana):
    """Decidía el orden en que salían de la base: los puertos de la visita se apuntaban a la cámara."""
    from api.routers import ports
    camara, otro, windows_dice = disputada
    windows_dice(mac)
    si, no = ports.objetivos(app.state, [camara, otro])
    assert [e["id"] for e in si] == ([] if gana is None else [(camara, otro)[gana]])
    assert all("dirección" in n["reason"] for n in no) and len(no) == 2 - len(si)
    if si:
        assert ports.cambio(app.state, si[0]) is None
        windows_dice(None)
        assert ports.cambio(app.state, si[0]) == ("Otro equipo usa ahora su dirección.", False)


# -- lo que se enseña ----------------------------------------------------------------------------------- #
@pytest.fixture
def igd(app, monkeypatch):
    """Lo que contó el router: el puerto 8022 de fuera lleva al 22 de la cámara."""
    from agent.router_service import RouterService
    lectura = {"available": True, "complete": True, "external_ip": "203.0.113.5", "router_ip": "192.168.1.1",
               "wan_status": "Connected", "uptime_seconds": 1, "read_at": "2026-12-22T12:00:00+00:00",
               "mappings": [{"enabled": True, "protocol": "TCP", "internal_ip": "192.168.1.9", "internal_port": 22,
                             "external_port": 8022, "description": ""}]}
    monkeypatch.setattr(RouterService, "ultima", property(lambda self: lectura))
    return lectura


async def _con_puertos(client, app, i, *puertos):
    # Los raros solo entran en la revisión rápida si ya se les vio.
    _perfil(app, i, puertos, datetime.now(timezone.utc) - timedelta(minutes=5))
    poner_sonda(app, Equipo({p: ABIERTO for p in puertos}))
    await hacer(client, app, {"device_id": i})


async def _puerto(client, i, puerto):
    return {p["port"]: p for p in (await client.get(f"/api/devices/{i}/ports")).json()["ports"]}[puerto]


async def test_puertos_y_seguridad_dicen_lo_mismo_de_lo_que_se_abre_a_internet(client, app, red, router, igd):  # noqa: F811
    await _con_puertos(client, app, red, 22, 48123)
    regla = "abierto:TCP:8022:192.168.1.9:22"
    p = await _puerto(client, red, 22)
    seg = (await client.get("/api/security")).json()["findings"]
    de_ese = [h for h in seg if h["device_id"] == red and "22" in h["key"].split(":")]
    assert (p["internet"], p["severity"], p["security_key"]) == (True, "alta", regla)
    assert [(h["key"], h["severity"]) for h in de_ese] == [(regla, "alta")], "una vez, no dos"
    assert (await _puerto(client, red, 48123))["internet"] is False
    # Dar por bueno el puerto en casa no da por bueno que se entre desde fuera.
    mac = (await client.get(f"/api/devices/{red}")).json()["mac"]
    await client.post("/api/security/accept", json={"key": f"puerto:{mac}:22"})
    assert (await _puerto(client, red, 22))["accepted"] is False
    await client.post("/api/security/accept", json={"key": regla})
    assert (await _puerto(client, red, 22))["accepted"] is True
    assert (await client.get("/api/ports")).json()["counts"]["alta"] == 0


async def test_un_puerto_de_fuera_delicado_es_grave_aunque_por_dentro_no_lo_parezca(client, app, red, router, igd):  # noqa: F811
    igd["mappings"][0].update(internal_port=48123, external_port=8080)
    await _con_puertos(client, app, red, 48123)
    p = await _puerto(client, red, 48123)
    grave = [h for h in (await client.get("/api/security")).json()["findings"] if h["key"] == p["security_key"]]
    assert p["severity"] == "alta" and grave[0]["severity"] == "alta"


async def test_con_dos_reglas_manda_la_que_queda_por_aceptar(client, app, red, router, igd):  # noqa: F811
    igd["mappings"] = [{**igd["mappings"][0], "internal_port": 48123, "external_port": e} for e in (50001, 8080)]
    await _con_puertos(client, app, red, 48123)
    assert (await _puerto(client, red, 48123))["severity"] == "alta"
    await client.post("/api/security/accept", json={"key": "abierto:TCP:8080:192.168.1.9:48123"})
    p = await _puerto(client, red, 48123)
    assert (p["severity"], p["accepted"]) == ("media", False)


async def test_si_el_router_no_acabo_de_contestar_no_se_dice_que_no(client, app, red, router, igd):  # noqa: F811
    igd["complete"] = False
    await _con_puertos(client, app, red, 80, 22)
    assert (await _puerto(client, red, 80))["internet"] is None and (await _puerto(client, red, 22))["internet"] is True


async def test_lo_de_una_direccion_que_ya_es_de_otro_no_se_dice_de_este(client, app, red, router, igd, seed):  # noqa: F811
    """«Se llega desde internet» y «Abrir su página» de un equipo ausente apuntaban a quien usa ahora su IP."""
    igd["mappings"][0].update(internal_port=80)
    await _con_puertos(client, app, red, 80)
    p = await _puerto(client, red, 80)
    assert p["internet"] is True and p["open_url"] == "http://192.168.1.9:80/"
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-12-20T00:00:00+00:00' WHERE id = ?", (red,))
    p = await _puerto(client, red, 80)
    assert p["internet"] is True, "apagado, pero la dirección sigue siendo suya"
    seed(app, mac="A4:00:00:00:00:44", ip="192.168.1.9")
    p = await _puerto(client, red, 80)
    assert p["internet"] is None and p["open_url"] is None and p["severity"] is None


async def _hallazgos(client, puerto):
    return {h["key"]: h["device_id"] for h in (await client.get("/api/security")).json()["findings"]
            if str(puerto) in h["key"].split(":")}


async def test_la_regla_del_router_no_tapa_el_riesgo_de_quien_ya_no_usa_esa_direccion(  # noqa: F811
        client, app, red, router, igd, seed):
    igd["mappings"][0].update(internal_port=23)
    await _con_puertos(client, app, red, 23)
    regla, mac = "abierto:TCP:8022:192.168.1.9:23", (await client.get(f"/api/devices/{red}")).json()["mac"]
    assert await _hallazgos(client, 23) == {regla: red}
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = datetime('now', '-1 hour') WHERE id = ?", (red,))
    otro = seed(app, mac="A4:00:00:00:00:44", ip="192.168.1.9").device_id
    assert await _hallazgos(client, 23) == {regla: otro, f"puerto:{mac}:23": red}


async def test_si_dos_se_disputan_la_direccion_seguridad_no_acusa_a_ninguno(client, app, disputada, igd):
    camara, _, windows_dice = disputada
    windows_dice(None)
    assert await _hallazgos(client, 22) == {"abierto:TCP:8022:192.168.1.9:22": None}
    windows_dice("A4:00:00:00:00:09")
    assert await _hallazgos(client, 22) == {"abierto:TCP:8022:192.168.1.9:22": camara}


async def test_un_equipo_de_otra_red_no_ofrece_abrir_su_pagina(client, app, red, router):  # noqa: F811
    await _con_puertos(client, app, red, 80)
    router.update(arp=OTRA_MAC)
    assert (await _puerto(client, red, 80))["open_url"] is None


async def test_un_puerto_que_se_volvio_a_abrir_no_sale_tambien_en_cerrados(client, app, red, router):  # noqa: F811
    await _con_puertos(client, app, red, 23, 80)
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {"device_id": red})
    ficha_ = f"/api/devices/{red}/ports"
    assert [c["port"] for c in (await client.get(ficha_)).json()["closed"]] == [23]
    despues = datetime.now(timezone.utc) + timedelta(seconds=30)
    _perfil(app, red, [23, 80], despues)
    d = (await client.get(ficha_)).json()
    assert 23 in [p["port"] for p in d["ports"]] and d["closed"] == []


def _perfil(app, i, puertos, cuando):
    with app.state.db.connect() as c:
        c.execute("INSERT OR REPLACE INTO device_profiles (device_id, open_ports_json, last_identified)"
                  " VALUES (?, ?, ?)", (i, json.dumps(list(puertos)), iso(cuando)))


@pytest.mark.parametrize("ruta", ["/api/ports", "/api/devices/{}/ports"])
async def test_si_la_revision_acaba_entre_medias_se_vuelve_a_preguntar(client, app, red, router, monkeypatch, ruta):  # noqa: F811
    """Se leían los puertos viejos y después «ya terminó»: la ficha se quedaba con lo de antes."""
    from api.routers import ports
    servicio, fichas = app.state.port_review, ports._fichas

    def termina_justo_ahora(*a, **k):
        salida = fichas(*a, **k)
        servicio._cambiar(running=False)
        return salida
    monkeypatch.setattr(ports, "_fichas", termina_justo_ahora)
    servicio._cambiar(running=True)
    assert (await client.get(ruta.format(red))).json()["review"]["running"] is True


# -- el panel ---------------------------------------------------------------------------------------------- #
EN_MARCHA = {**PARADA, "running": True, "total": 1, "started_at": "2026-12-22T17:00:00+00:00",
             "current": [{"device_id": 7, "checked": 40, "total": 78}]}
FIN = {**EN_MARCHA, "running": False, "done": 1, "current": []}


def acabar(js, final, antes=None):  # noqa: F811
    return abrir(js, antes or ficha(review=EN_MARCHA), f"""
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(final)} }};
        await cargarPuertos(7);
    """)["avisos"]


@con_node
def test_nada_abierto_dice_cuanto_se_miro(js):  # noqa: F811
    assert acabar(js, revisada(review=FIN)) == [["Equipo 7: ninguno de los 78 puertos que se miraron está abierto", "good"]]


@con_node
def test_si_la_revision_no_llego_a_terminar_no_se_cuenta_lo_de_antes(js):  # noqa: F811
    """Decía «2 puertos abiertos» con el resultado de la semana pasada."""
    vieja = {"reviewed_at": "2026-12-15T09:00:00+00:00", "ports": [TELNET, WEB]}
    antes = revisada(review=EN_MARCHA, **vieja)
    assert acabar(js, revisada(review=FIN, **vieja), antes) == [["Equipo 7: la revisión no llegó a terminar", "warn"]]
    assert acabar(js, revisada(review={**FIN, "cancelled": True}, **vieja), antes) == [["Revisión parada", ""]]
    assert acabar(js, ficha(review=FIN)) == [["Equipo 7: la revisión no llegó a terminar", "warn"]]
    # Parada, pero este equipo ya se había acabado de mirar: su resultado vale.
    assert "ninguno de los 78" in acabar(js, revisada(review={**FIN, "cancelled": True}))[0][0]


@con_node
def test_mientras_se_para_se_dice(js):  # noqa: F811
    h = abrir(js, ficha(review={**EN_MARCHA, "cancelled": True}))["html"]
    assert "Parando" in h and "ports-stop" not in h


@con_node
@pytest.mark.parametrize("cambio,recarga", [({"online": True}, True), ({"ip": "192.168.0.70"}, True),
                                            ({"presence_unknown": "el router no contestó"}, True),
                                            ({"network_active": False}, True), ({"latency_ms": 9}, False)])
def test_si_el_equipo_abierto_se_enciende_la_seccion_se_entera(js, cambio, recarga):  # noqa: F811
    """El botón seguía apagado con «está apagado o fuera de casa» hasta cerrar y volver a abrir la ficha."""
    antes = [equipo(7, online=False), equipo(8)]
    r = abrir(js, ficha(can_review=False, why_not="está apagado"), f"""
        __peticiones.length = 0;
        setDevices({json.dumps(antes)});
        const igual = __peticiones.length;
        setDevices({json.dumps([equipo(7, online=False, **{k: v for k, v in cambio.items() if k != "online"})
                                if "online" not in cambio else equipo(7), equipo(8)])});
        __avisos.push(igual, __peticiones.filter((p) => p.ruta === "/api/devices/7/ports").length);
    """, equipos=antes)
    assert r["avisos"] == [0, int(recarga)]


@con_node
def test_identificar_actualiza_tambien_los_puertos(js):  # noqa: F811
    r = abrir(js, revisada(), """
        __peticiones.length = 0;
        __respuestas["POST /api/network/identify?device_id=7"] = { body: { message: "Hecho" } };
        __respuestas["GET /api/devices"] = { body: state.devices };
        await identifyDevice(7);
    """)
    assert "/api/devices/7/ports" in [p["ruta"] for p in r["peticiones"]]


@con_node
def test_si_no_se_puede_revisar_se_dice_de_quien(js):  # noqa: F811
    r = abrir(js, revisada(), """
        __respuestas["POST /api/ports/review"] = { status: 409, body: { detail: "No se puede revisar: es de otra red." } };
        await revisarPuertos(7, "rapida");
    """)
    assert r["avisos"] == [["Equipo 7: No se puede revisar: es de otra red.", "bad"]]


@con_node
def test_un_equipo_que_ya_no_existe_no_conserva_sus_puertos(js):  # noqa: F811
    """Decía «se intenta otra vez» y no lo intentaba."""
    r = abrir(js, revisada(ports=[TELNET]), """
        __temporizadores.length = 0;
        __respuestas["GET /api/devices/7/ports"] = { status: 404, body: { detail: "Dispositivo no encontrado" } };
        await cargarPuertos(7);
    """)
    assert "Dispositivo no encontrado" in r["html"] and "Se intenta otra vez" not in r["html"]
    assert 'data-port-check="23"' not in r["html"] and r["esperas"] == []
