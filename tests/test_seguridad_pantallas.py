"""La pantalla de Seguridad: los iguales juntos, «ya lo borré, pregunta al router» y a qué hora se
miró cada cosa. Router y adaptadores simulados, sin red.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from agent import wifi_info
from agent.en_palabras import cuando, mayuscula
from agent.port_review import ABIERTO, CERRADO, MUDO, evaluar
from agent.router_service import RouterService
from agent.security_review import agrupar, comprobar_regla
from db.repositories import iso
from tests.test_puertos_dificiles import router  # noqa: F401  (fixture)
from tests.test_revision_puertos import Equipo, hacer as revisar_puertos, poner_sonda, red  # noqa: F401  (fixture)
from tests.test_router_y_seguridad import AHORA, CAM, ROUTER, RouterFalso, fila, hacer, igd, puerto, upnp

REGLA = "abierto:TCP:23:192.168.1.20:23"


def camaras(n):
    return [fila(i, f"A4:00:00:00:00:{i:02X}", f"192.168.1.{19 + i}", custom_type="Cámara IP") for i in range(1, n + 1)]


# -- los iguales, juntos -------------------------------------------------------------------- #
def test_los_iguales_se_juntan_y_cada_uno_conserva_su_clave():
    perfiles = {1: {"open_ports": [23, 80]}, 2: {"open_ports": [23]}, 3: {"open_ports": [23, 3389]}}
    r = hacer(camaras(3), perfiles, paginas={1: "http://192.168.1.20:80/"})
    grande, solo = r["groups"]
    assert (grande["id"], grande["title"], grande["count"]) == ("alta:23", "3 cámaras se pueden manejar desde tu red", 3)
    # Las claves son las de siempre: lo que ya se dio por bueno sigue valiendo.
    assert grande["keys"] == [f"puerto:A4:00:00:00:00:0{i}:23" for i in (1, 2, 3)]
    assert grande["technical"] == "Telnet, puerto 23" and "contraseña queda a la vista" in grande["text"]
    assert grande["steps"][0].endswith("Si no tiene botón, entra en su configuración.")
    a, b, _ = grande["devices"]
    assert (a["name"], a["ip"], a["page_url"]) == ("Equipo 1", "192.168.1.20", "http://192.168.1.20:80/")
    assert b["page_url"] is None and b["buttons"]["check"] == "Ya lo cerré, compruébalo"
    # Uno solo se llama por su nombre, no «1 cámaras».
    assert (solo["title"], solo["count"]) == ("Equipo 3 deja entrar a su escritorio", 1)
    # Las cifras siguen contando equipos, no grupos.
    assert r["counts"]["alta"] == 3 and len(r["findings"]) == 4


def test_a_igual_gravedad_primero_lo_que_afecta_a_mas():
    filas = camaras(3)
    r = hacer(filas, {1: {"open_ports": [3389]}, 2: {"open_ports": [37777, 23]}, 3: {"open_ports": [37777]}})
    assert [g["id"] for g in r["groups"]] == ["alta:23", "media:37777", "media:3389"]


def test_dar_por_bueno_uno_deja_el_grupo_con_los_demas():
    perfiles = {i: {"open_ports": [554]} for i in (1, 2)}
    r = hacer(camaras(2), perfiles, aceptados={"puerto:A4:00:00:00:00:01:554": iso(AHORA)})
    (g,) = r["groups"]
    assert g["count"] == 1 and g["title"] == "Comprueba que el vídeo de Equipo 2 pida contraseña"
    assert g["buttons"]["accept"] == "Ya lo hice" and r["accepted"][0]["accepted_at"] == iso(AHORA)


def test_una_regla_del_router_nunca_se_mezcla_con_lo_que_solo_se_ve_en_casa():
    r = hacer(camaras(3), {i: {"open_ports": [23]} for i in (1, 2, 3)}, igd=igd(puerto(23, "192.168.1.20", 23)))
    regla, casa = r["groups"]
    assert (regla["id"], regla["internet"], regla["mode"], regla["count"]) == (REGLA, True, "router", 1)
    assert regla["rule"] == {"external_port": 23, "internal_port": 23, "internal_ip": "192.168.1.20", "protocol": "TCP",
                             "description": ""}
    assert regla["devices"][0]["device_id"] == 1 and regla["buttons"]["check"] == "Ya lo borré, pregunta al router"
    # Primero lo de internet, aunque lo otro lo tengan más equipos.
    assert (casa["id"], casa["count"], casa["internet"]) == ("alta:23", 2, False)
    assert regla["devices"][0]["type"] == "Cámara IP"


def test_los_desconocidos_que_siguen_entrando_van_juntos():
    filas = [fila(i, f"A4:00:00:00:00:0{i}", f"192.168.1.{i}", trust="desconocido") for i in (1, 2)]
    (g,) = hacer(filas)["groups"]
    assert g["title"] == "2 equipos que marcaste como desconocidos siguen entrando" and len(g["keys"]) == 2
    assert g["action"].startswith("Cambia la contraseña del Wi‑Fi")


def test_agrupar_no_pierde_ni_repite_ningun_hallazgo():
    perfiles = {1: {"open_ports": [23, 554, 3389]}, 2: {"open_ports": [23, 5900]}}
    r = hacer([*camaras(2), fila(9, "A4:00:00:00:00:09", "192.168.1.90", trust=None)], perfiles,
              igd=igd(puerto(3074, "192.168.1.21", 3074, "UDP", "Consola"), ip="100.70.1.1"),
              avisos_wifi=[{"key": "red_gemela", "severity": "media", "title": "t", "text": "x", "bssid": "AA"}])
    claves = [k for g in r["groups"] for k in g["keys"]]
    assert sorted(claves) == sorted(h["key"] for h in r["findings"]) and len(claves) == len(set(claves))
    assert agrupar([]) == []


# -- lo que cuenta el router ------------------------------------------------------------------ #
def test_la_regla_dice_que_borrar_y_quien_la_abrio():
    r = hacer(igd=igd(puerto(8081, "192.168.1.20", 554), puerto(27015, "192.168.1.99", 27015, "UDP", "Juego")))
    alta, media = r["findings"]
    assert alta["title"] == "Desde internet se puede entrar a Equipo 1 por el puerto 8081" and alta["text"] == ""
    assert alta["action"] == ("Si no lo abriste tú, bórralo en el router, en su sección de puertos (NAT o UPnP). Es la "
                              "regla que lleva el puerto 8081 al puerto 554 de 192.168.1.20.")
    assert media["text"] == "Los juegos y las videollamadas abren puertos así. La abrió «Juego»."
    assert media["action"].startswith("Si no reconoces el programa, bórralo en el router")
    assert media["name"] is None and media["ip"] == "192.168.1.99"


def test_upnp_y_direccion_compartida_se_cuentan_con_su_hora():
    leido = {**igd(ip="100.70.1.1"), "read_at": iso(AHORA)}
    por = {h["key"]: h for h in hacer(igd=leido)["findings"]}
    hora = cuando(AHORA, AHORA)
    assert por["upnp"]["text"] == f"El router tiene UPnP encendido. {hora.capitalize()} no había ningún puerto abierto así."
    assert por["ip:cgnat"]["title"] == "Sales a internet con la misma dirección que otros clientes"
    assert "él la llama «IP pública»" in por["ip:cgnat"]["action"]


def servicio(db, falso, reloj):
    return RouterService(db, router_ip=lambda: ROUTER, activo=lambda: True, upnp=upnp(falso), now=lambda: reloj[0])


class Caido(RouterFalso):
    """Contesta hasta que se cae; con `corte`, deja de contestar a mitad de la lista."""
    caido, corte = False, None

    def __call__(self, ip, metodo, url, cuerpo=b"", cabeceras=None, espera=3.0):
        if self.caido:
            raise OSError("no contesta")
        if self.corte is not None and b"NewPortMappingIndex>" in cuerpo and \
                int(cuerpo.split(b"<NewPortMappingIndex>")[1].split(b"<")[0]) >= self.corte:
            raise OSError("se calló a mitad")
        return super().__call__(ip, metodo, url, cuerpo, cabeceras, espera)


def test_si_el_router_no_contesta_no_se_olvida_lo_que_dejaba_entrar(db):
    """Sin esto, pulsar «pregunta al router» con el router ocupado borraría el aviso rojo de la pantalla."""
    falso, reloj = Caido([puerto(23, "192.168.1.20", 23)]), [AHORA]
    s = servicio(db, falso, reloj)
    assert s.leer()["available"] and s.ultima["failed_at"] is None
    falso.caido, reloj[0] = True, AHORA + timedelta(hours=1)
    intento = s.leer()
    assert intento["available"] is False, "lo que se contesta a quien preguntó es lo de ahora"
    assert (s.ultima["available"], s.ultima["read_at"], s.ultima["failed_at"]) == (
        True, iso(AHORA), iso(AHORA + timedelta(hours=1)))
    assert REGLA in {h["key"] for h in hacer(igd=s.ultima)["findings"]}
    falso.caido, falso.puertos = False, []
    s.leer()
    assert s.ultima["mappings"] == [] and s.ultima["failed_at"] is None, "si contesta que no, es que no"


def test_una_lista_a_medias_conserva_lo_que_no_llego_a_contar_con_su_hora(db):
    falso, reloj = Caido([puerto(80, "192.168.1.20", 80), puerto(23, "192.168.1.20", 23)]), [AHORA]
    s = servicio(db, falso, reloj)
    s.leer()
    falso.corte, reloj[0] = 1, AHORA + timedelta(hours=1)
    assert [m["external_port"] for m in s.leer()["mappings"]] == [80]
    h = {x["key"]: x for x in hacer(igd=s.ultima)["findings"]}
    assert h[REGLA]["seen_at"] == iso(AHORA) and h["abierto:TCP:80:192.168.1.20:80"]["seen_at"] == iso(reloj[0])
    assert "puertos_sin_leer" in h and h["puertos_sin_leer"]["buttons"]["accept"] is None


def test_lo_que_contaba_otro_router_no_se_arrastra(db):
    ip, falso = [ROUTER], Caido([puerto(23, "192.168.1.20", 23)])
    s = RouterService(db, router_ip=lambda: ip[0], activo=lambda: True, upnp=upnp(falso), now=lambda: AHORA)
    s.leer()
    ip[0], falso.caido = "10.0.0.1", True
    s.leer()
    assert s.ultima["available"] is False and s.ultima["mappings"] == []


# -- «Ya lo borré, pregunta al router» ----------------------------------------------------------- #
def leido(*puertos, **mas):
    return {**igd(*puertos), "read_at": iso(AHORA), **mas}


def test_ya_no_esta_y_dice_si_en_casa_sigue_abierto():
    telnet = evaluar(23, "Cámara IP", nombre="Cámara patio")
    r = comprobar_regla(REGLA, leido(), quien="Cámara patio", puerto=telnet, abierto=True, mirado=iso(AHORA),
                        page_url="http://192.168.1.20/", now=AHORA)
    assert r == {"port": 23, "port_open": True, "port_checked_at": iso(AHORA), "key": REGLA, "checked_at": iso(AHORA), "fixed": True, "title": "El router ya no tiene esa regla",
                 "text": "En tu red, el puerto 23 de Cámara patio sigue abierto.",
                 "note": "Para cerrarlo del todo, apaga «Telnet» en su página."}
    assert "también está cerrado" in comprobar_regla(REGLA, leido(), quien="x", puerto=telnet, abierto=False)["text"]
    nose = comprobar_regla(REGLA, leido(), quien="x", puerto=telnet, abierto=None)
    assert (nose["fixed"], nose["text"], nose["note"]) == (True, "", ""), "sin saberlo, no se dice"
    web = comprobar_regla("abierto:TCP:80:192.168.1.20:80", leido(), quien="x", puerto=evaluar(80), abierto=True)
    assert web["text"].endswith("sigue abierto, pero ahí no es un riesgo conocido.") and web["note"] == ""


@pytest.mark.parametrize("respuesta,fijo,titulo,frase", [
    (leido(puerto(23, "192.168.1.20", 23)), False, "El router todavía tiene esa regla", "se sigue pudiendo entrar a Patio"),
    (leido(puerto(23, "192.168.1.20", 23, activo="0")), True, "El router tiene esa regla apagada", ""),
    (leido(complete=False), None, "No se sabe si la regla sigue", "a mitad de la lista"),
    ({"available": False, "mappings": [], "read_at": iso(AHORA)}, None, "No se sabe si la regla sigue", "no contestó"),
    ({"available": None, "mappings": [], "read_at": None}, None, "No se sabe si la regla sigue", "ningún router"),
    # Borrar una no quita la otra: decir solo «ya no la tiene» tranquilizaría de más.
    (leido(puerto(2323, "192.168.1.20", 23)), True, "El router ya no tiene esa regla", "otra regla sigue dejando entrar"),
    # Otra regla del mismo puerto de fuera, a otro equipo, no es esta.
    (leido(puerto(23, "192.168.1.77", 23)), True, "El router ya no tiene esa regla", ""),
])
def test_las_demas_respuestas_del_router(respuesta, fijo, titulo, frase):
    r = comprobar_regla(REGLA, respuesta, quien="Patio", puerto=evaluar(23))
    assert (r["fixed"], r["title"]) == (fijo, titulo) and frase in r["text"]
    assert fijo is not None or r["note"], "si no se sabe, se dice qué probar"


@pytest.fixture
def con_router(app, monkeypatch):
    """El router contesta lo que diga `estado`; nada sale a la red."""
    estado = {"leido": leido(puerto(23, "192.168.1.9", 23))}
    st = app.state.router_service

    def leer():
        st._ultima_de, st._ultima = st._clave(), {**estado["leido"], "failed_at": None}
        return estado["leido"]
    monkeypatch.setattr(st, "leer", leer)
    monkeypatch.setattr(wifi_info, "leer", lambda *a, **k: {
        "connection": None, "title": "Esta PC no tiene Wi‑Fi", "analysis": {"warnings": []}})
    return estado


async def test_preguntar_por_una_regla_responde_por_esa_y_trae_la_lista_nueva(client, app, red, con_router):  # noqa: F811
    clave = "abierto:TCP:23:192.168.1.9:23"
    r = (await client.post("/api/security/check")).json()
    assert r["rule_check"] is None and clave in {f["key"] for f in r["findings"]}
    r = (await client.post("/api/security/check", json={"key": clave})).json()["rule_check"]
    assert (r["fixed"], r["key"], r["device_id"]) == (False, clave, red) and "camara-patio" in r["text"]
    con_router["leido"] = leido()
    r = (await client.post("/api/security/check", json={"key": clave})).json()
    assert r["rule_check"]["fixed"] is True and clave not in {f["key"] for f in r["findings"]}
    con_router["leido"] = {"available": False, "mappings": [], "external_ip": None, "read_at": iso(AHORA), "router_ip": ROUTER,
                           "wan_status": None, "uptime_seconds": None, "complete": True}
    r = (await client.post("/api/security/check", json={"key": clave})).json()["rule_check"]
    assert r["fixed"] is None and "no contestó" in r["text"]


@pytest.mark.parametrize("estados,protocolo,frase", [
    ((ABIERTO,), "TCP", "En tu red, el puerto 23 de camara-patio sigue abierto."),
    ((ABIERTO, CERRADO), "TCP", "En tu red, el puerto 23 de camara-patio también está cerrado."),
    ((ABIERTO, MUDO), "TCP", ""),            # tapado no es cerrado ni abierto: no se dice
    ((ABIERTO,), "UDP", "")])                # la app solo mira TCP
async def test_tras_borrarla_sabe_si_el_puerto_sigue_abierto_en_casa(  # noqa: F811
        client, app, red, con_router, estados, protocolo, frase):
    con_router["leido"] = leido()
    for estado in estados:
        poner_sonda(app, Equipo({23: estado, 80: ABIERTO}))
        await revisar_puertos(client, app, {"device_id": red})
    r = (await client.post("/api/security/check", json={"key": f"abierto:{protocolo}:23:192.168.1.9:23"})).json()
    assert (r["rule_check"]["fixed"], r["rule_check"]["text"]) == (True, frase)


@pytest.mark.parametrize("clave", ["puerto:A4:00:00:00:00:01:23", "abierto:TCP:23", "abierto:TCP:x:192.168.1.9:23", "upnp"])
async def test_una_clave_que_no_es_de_una_regla_se_rechaza_sin_preguntar(client, con_router, clave, app, monkeypatch):
    monkeypatch.setattr(app.state.router_service, "leer", lambda: pytest.fail("no hacía falta preguntar"))
    assert (await client.post("/api/security/check", json={"key": clave})).status_code == 422


# -- a qué hora y qué se miró ------------------------------------------------------------------------- #
async def test_seguridad_dice_que_se_miro_y_que_no(client, app, red, con_router, monkeypatch):  # noqa: F811
    r = (await client.get("/api/security")).json()
    filas = {f["key"]: f for f in r["looked"]}
    assert r["router"] is None and filas["router"] == {
        "key": "router", "ok": False, "title": "Router", "text": "Sin preguntar. Solo se le consulta al pulsar «Comprobar».",
        "device_id": None}
    assert filas["wifi"]["ok"] is False and filas["wifi"]["text"] == "Esta PC no tiene Wi‑Fi."
    assert r["ports"]["text"] == "Todavía no se han revisado los puertos del único equipo en línea."

    poner_sonda(app, Equipo(resto=MUDO))
    await revisar_puertos(client, app, {})
    monkeypatch.setattr(wifi_info, "leer", lambda *a, **k: {
        "connection": {"ssid": "Casa"}, "searched_at": None, "analysis": {"warnings": []}})
    r = (await client.post("/api/security/check")).json()
    filas = {f["key"]: f for f in r["looked"]}
    assert filas["router"]["ok"] and filas["router"]["text"].endswith("Solo se le consulta al pulsar «Comprobar».")
    assert r["router"]["read_at"] == iso(AHORA) and r["router"]["admin_url"] == "http://192.168.1.1/"
    assert filas["wifi"] == {"key": "wifi", "ok": True, "title": "Tu Wi‑Fi", "text": "Sin avisos.", "device_id": None}
    assert filas["ports"]["ok"] is True and filas["ports"]["text"].startswith("Hoy a las ") and (
        filas["ports"]["text"].endswith(", en el único equipo en línea."))
    # Revisado, pero no contestó: no se sabe, y se dice de quién.
    assert filas[f"ports:{red}"] == {"key": f"ports:{red}", "ok": False, "title": "Puertos de camara-patio",
                                     "text": "No contestó: no se sabe.", "device_id": red}


async def test_cuantos_estan_identificados_y_de_cuantos_no_se_sabe(client, app, seed, con_router):
    a = seed(app, mac="A4:00:00:00:00:10", ip="192.168.1.10").device_id
    seed(app, mac="A4:00:00:00:00:11", ip="192.168.1.11", hostname=None)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET custom_name = 'Tele' WHERE id = ?", (a,))
    r = (await client.get("/api/security")).json()
    i = r["identified"]
    assert (i["known"], i["total"]) == (1, 2)
    assert i["text"] == "1 de 2 identificados. Del otro no se sabe qué es."


async def test_la_pagina_del_equipo_solo_si_se_llega_a_ella(client, app, red, con_router):  # noqa: F811
    poner_sonda(app, Equipo({23: ABIERTO, 80: ABIERTO, 8080: ABIERTO}))
    await revisar_puertos(client, app, {})
    pagina = lambda r: next(f for f in r["findings"] if f["port"] == 23)["page_url"]  # noqa: E731
    assert pagina((await client.get("/api/security")).json()) == "http://192.168.1.9:80/"
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET ip = '192.168.7.9' WHERE id = ?", (red,))
    assert pagina((await client.get("/api/security")).json()) is None


def test_todos_los_hallazgos_traen_las_mismas_claves():
    r = hacer([CAM, fila(2, "A4:00:00:00:00:02", "192.168.1.21", trust="desconocido"),
               fila(3, "A4:00:00:00:00:03", "192.168.1.22", trust=None)], {1: {"open_ports": [23]}},
              igd=igd(puerto(80, "192.168.1.20", 80), ip="100.70.1.1"),
              avisos_wifi=[{"key": "red_gemela", "severity": "media", "title": "t", "text": "x", "action": "y", "bssid": "A"}])
    assert len({frozenset(h) for h in r["findings"]}) == 1 and len({frozenset(g) for g in r["groups"]}) == 1
    gemela = next(h for h in r["findings"] if h["key"] == "wifi:red_gemela:A")
    assert gemela["action"] == "y" and gemela["buttons"] == {"check": None, "accept": "Es mía"}


# -- lo que encontró la revisión en limpio ---------------------------------------------------------------- #
def test_las_pc_se_llaman_pc_con_el_tipo_que_les_pone_la_app():
    """La app llama «PC / Servidor Windows» a cualquiera con el escritorio remoto abierto: justo las de este aviso."""
    from agent.identity_service import _type_from_services
    tipo = _type_from_services([], [3389])[0]
    filas = [fila(i, f"A4:00:00:00:00:0{i}", f"192.168.1.{i}", custom_type=tipo) for i in (1, 2)]
    (g,) = hacer(filas, {i: {"open_ports": [3389]} for i in (1, 2)})["groups"]
    assert g["title"] == "2 PC dejan entrar a su escritorio" and g["buttons"]["check"].startswith("Ya lo cerré en todas")
    filas[1]["custom_type"] = "NAS / Servidor"
    (g,) = hacer(filas, {i: {"open_ports": [3389]} for i in (1, 2)})["groups"]
    assert g["title"] == "2 equipos dejan entrar a su escritorio"


def test_la_misma_regla_por_tcp_y_udp_no_sale_dos_veces_igual_ni_se_calla_la_otra():
    reglas = [puerto(3074, "192.168.1.20", 3074, p) for p in ("TCP", "UDP")]
    a, b = hacer(igd=igd(*reglas))["findings"]
    assert sorted((a["title"], b["title"])) == [
        f"Desde internet se puede entrar a Equipo 1 por el puerto 3074 ({p})" for p in ("TCP", "UDP")]
    r = comprobar_regla("abierto:TCP:3074:192.168.1.20:3074", leido(reglas[1]), quien="Consola", puerto=evaluar(3074))
    assert r["fixed"] is True and r["text"].endswith("por el puerto 3074 (UDP).")


def test_lo_que_el_router_ya_no_contesta_se_dice_en_pasado_y_con_su_hora(db):
    """La app aconseja apagar UPnP: quien le hace caso no puede quedarse con el aviso rojo en presente para siempre."""
    falso, reloj = Caido([puerto(23, "192.168.1.20", 23)]), [AHORA]
    s = servicio(db, falso, reloj)
    s.leer()
    assert s.olvidar(REGLA) is False, "mientras el router conteste, manda él"
    falso.caido, reloj[0] = True, AHORA + timedelta(hours=1)
    s.leer()
    r = hacer(igd=s.ultima)
    (h,) = r["findings"]
    assert h["title"] == "Desde internet se podía entrar a Equipo 1 por el puerto 23" and h["internet"] is None
    assert cuando(AHORA, AHORA) in h["text"] and mayuscula(cuando(reloj[0], AHORA)) in h["text"]
    assert h["buttons"] == {"check": "Pregunta otra vez al router", "accept": "Lo miré y ya no está"}
    assert r["groups"][0]["failed_at"] == h["failed_at"] == iso(reloj[0]) and h["seen_at"] == iso(AHORA)
    casa = hacer(camaras(2), {2: {"open_ports": [23]}}, igd=s.ultima)["findings"]
    assert next(x for x in casa if x["device_id"] == 2)["internet"] is None, "de los demás tampoco se sabe"
    assert s.olvidar("abierto:TCP:80:192.168.1.20:80") is False
    assert s.olvidar(REGLA) is True and hacer(igd=s.ultima)["findings"] == [], (
        "ni «tiene UPnP encendido», que ya no se sabe")
    falso.caido = False
    s.leer()
    assert REGLA in {h["key"] for h in hacer(igd=s.ultima)["findings"]}, "si vuelve a contarla, vuelve a avisar"


@pytest.mark.parametrize("completa, se_sabe", [(True, False), (False, None)])
def test_que_no_da_a_la_calle_solo_se_dice_con_la_lista_entera(completa, se_sabe):
    (h,) = [x for x in hacer(camaras(1), {1: {"open_ports": [23]}}, igd={**igd(), "complete": completa})["findings"] if x["port"]]
    assert h["internet"] is se_sabe


def test_lo_que_se_quedo_sin_contar_dos_veces_seguidas_conserva_su_hora(db):
    falso, reloj = Caido([puerto(80, "192.168.1.20", 80), puerto(23, "192.168.1.20", 23)]), [AHORA]
    s = servicio(db, falso, reloj)
    s.leer()
    falso.corte = 1
    for horas in (1, 2):
        reloj[0] = AHORA + timedelta(hours=horas)
        s.leer()
    h = {x["key"]: x for x in hacer(igd=s.ultima)["findings"]}
    assert (h[REGLA]["seen_at"], h[REGLA]["failed_at"]) == (iso(AHORA), iso(reloj[0]))
    assert h["abierto:TCP:80:192.168.1.20:80"]["failed_at"] is None and s.olvidar(REGLA) is True


def test_mientras_contesta_el_router_nuevo_no_se_enseña_lo_del_anterior(db):
    ip, falso = [ROUTER], RouterFalso([puerto(23, "192.168.1.20", 23)])
    s = RouterService(db, router_ip=lambda: ip[0], activo=lambda: True, upnp=upnp(falso), now=lambda: AHORA)
    s.leer()
    ip[0], vistas, leer = "10.0.0.1", [], s.upnp.leer
    s.upnp.leer = lambda *a: vistas.append(s.ultima) or leer(*a)
    s.leer()
    assert vistas == [None]


@pytest.mark.parametrize("abierto,frase", [
    (True, "En tu red, el puerto 23 de Patio estaba abierto cuando se miró, {}."),
    (False, "En tu red, el puerto 23 de Patio estaba cerrado cuando se miró, {}.")])
def test_lo_que_se_miro_hace_rato_no_se_dice_en_presente(abierto, frase):
    ayer = AHORA - timedelta(days=1)
    r = comprobar_regla(REGLA, leido(), quien="Patio", puerto=evaluar(23), abierto=abierto, mirado=iso(ayer), now=AHORA)
    assert r["text"] == frase.format(cuando(ayer, AHORA)) and r["port_checked_at"] == iso(ayer)
    casi = comprobar_regla(REGLA, leido(), quien="Patio", puerto=evaluar(23), abierto=abierto,
                           mirado=iso(AHORA - timedelta(minutes=9)), now=AHORA)
    assert "cuando se miró" not in casi["text"]


def test_sin_pagina_conocida_no_se_manda_a_ella():
    solo, con = evaluar(23, nombre="Patio"), evaluar(23, nombre="Patio", page_url="http://192.168.1.20/")
    assert "«Telnet» en su configuración" in solo["action"] and "«Telnet» en su página" in con["action"]
    r = comprobar_regla(REGLA, leido(), quien="Patio", puerto=solo, abierto=True)
    assert r["note"] == "Para cerrarlo del todo, apaga «Telnet» en su configuración."


@pytest.fixture
def con_router_de_verdad(app, monkeypatch):
    """El servicio real con un router simulado que se puede caer: ninguna pieza de por medio se sustituye."""
    falso = Caido([puerto(23, "192.168.1.9", 23)])
    monkeypatch.setattr(app.state.router_service, "upnp", upnp(falso))
    monkeypatch.setattr(app.state.router_service, "_router_ip", lambda: ROUTER)
    monkeypatch.setattr(app.state.router_service, "_clave", lambda: ROUTER)
    monkeypatch.setattr(wifi_info, "leer", lambda *a, **k: {
        "connection": None, "title": "Esta PC no tiene Wi‑Fi", "analysis": {"warnings": []}})
    return falso


async def test_un_router_que_se_cae_entre_dos_preguntas(client, app, red, con_router_de_verdad):  # noqa: F811
    clave = "abierto:TCP:23:192.168.1.9:23"
    poner_sonda(app, Equipo({23: ABIERTO, 80: ABIERTO}))
    await revisar_puertos(client, app, {"device_id": red})
    r = (await client.post("/api/security/check", json={"key": clave})).json()
    assert r["rule_check"]["fixed"] is False
    grupo = next(g for g in (await client.get("/api/ports")).json()["groups"] if clave in g["keys"])
    assert grupo["mode"] == "router" and grupo["rule"]["external_port"] == 23 and grupo["internet"] is True

    con_router_de_verdad.caido = True
    r = (await client.post("/api/security/check", json={"key": clave})).json()
    # A quien pregunta se le contesta lo de ahora, no lo que se recordaba.
    assert r["rule_check"]["fixed"] is None and "no contestó" in r["rule_check"]["text"]
    h = next(f for f in r["findings"] if f["key"] == clave)
    assert "se podía entrar" in h["title"]
    fila_router = next(f for f in r["looked"] if f["key"] == "router")
    assert fila_router["ok"] is False and "Lo que se ve es lo que contó" in fila_router["text"]
    p = next(p for p in (await client.get(f"/api/devices/{red}/ports")).json()["ports"] if p["port"] == 23)
    assert p["internet"] is None and p["rules"][0]["buttons"]["accept"] == "Lo miré y ya no está"
    otro = next(p for p in (await client.get(f"/api/devices/{red}/ports")).json()["ports"] if p["port"] == 80)
    assert otro["internet"] is None, "si el router no contesta, tampoco se sabe de los demás"

    assert (await client.post("/api/security/accept", json={"key": clave})).json() == {"ok": True, "forgotten": True}
    r = (await client.get("/api/security")).json()
    assert clave not in {f["key"] for f in r["findings"] + r["accepted"]}, "se olvida, no se da por buena"
    assert (await client.post("/api/security/accept", json={"key": "upnp"})).json() == {"ok": True, "forgotten": False}
    con_router_de_verdad.caido = False
    r = (await client.post("/api/security/check")).json()
    assert clave in {f["key"] for f in r["findings"]}, "no quedó dada por buena: si vuelve, avisa"


async def test_un_equipo_que_da_a_la_calle_no_se_junta_con_los_que_no(  # noqa: F811
        client, app, red, seed, con_router_de_verdad):
    otra = seed(app, mac="A4:00:00:00:01:01", ip="192.168.1.31", hostname="camara-1").device_id
    poner_sonda(app, Equipo({23: ABIERTO}))
    await revisar_puertos(client, app, {})
    await client.post("/api/security/check")
    calle, casa = [g for g in (await client.get("/api/ports")).json()["groups"] if g["port"] == 23]
    assert [d["device_id"] for d in calle["devices"]] == [red] and calle["buttons"]["check"] == "Ya lo borré, pregunta al router"
    assert [d["device_id"] for d in casa["devices"]] == [otra] and casa["internet"] is False and casa["rule"] is None


async def test_al_revisar_se_sabe_que_da_a_la_calle_y_que_se_dio_por_bueno(client, app, red, con_router_de_verdad):  # noqa: F811
    from api.routers.ports import objetivos
    poner_sonda(app, Equipo({23: ABIERTO, 554: ABIERTO}))
    await revisar_puertos(client, app, {})
    await client.post("/api/security/check")
    mac = app.state.device_repo.get(red)["mac"]
    await client.post("/api/security/accept", json={"key": f"puerto:{mac}:554"})
    (e,) = objetivos(app.state, [red])[0]
    assert e["accepted"] == {554} and e["by_rule"] == {23: "alta"}
