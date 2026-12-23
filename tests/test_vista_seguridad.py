"""Análisis › Seguridad y Puertos: qué se pinta en cada estado, qué se pide al pulsar y qué pasa si falla.

Los hallazgos los arma el servidor de verdad (agent.security_review.revisar), con router y equipos de mentira:
así, si cambia una frase o un botón suyo, estas pruebas lo ven.
"""
from __future__ import annotations

import json
import re

import pytest

from db.repositories import iso
from tests.panel import INDEX
from tests.test_revision_panel import con_node, equipo, js  # noqa: F401  (fixture)
from tests.test_router_y_seguridad import AHORA, fila, hacer, igd, puerto

QUIETA = {"running": False, "level": "rapida", "total": 0, "done": 0, "devices": [], "current": [], "failed": [],
          "skipped": 0, "cancelled": False, "automatic": False, "interrupted": None, "interrupted_detail": None,
          "started_at": None, "finished_at": None}
ROUTER_BIEN = {"available": True, "router_ip": "192.168.1.1", "read_at": iso(AHORA), "failed_at": None,
               "admin_url": "http://192.168.1.1/", "complete": True, "mappings": [], "text": "El router no anuncia puertos."}
RESUMEN = {"text": "Puertos revisados en los 3 equipos en línea.", "short": "", "reviewed": 3, "online": 3,
           "reviewed_at": iso(AHORA), "since": iso(AHORA), "unknown": []}


def camaras(n, **k):
    return [fila(i, f"A4:00:00:00:00:{i:02X}", f"192.168.1.{19 + i}", custom_type="Cámara IP", **k) for i in range(1, n + 1)]


def seguridad(filas=(), abiertos=None, *, router=ROUTER_BIEN, puertos=None, **k):
    """GET /api/security: lo que arma el servidor, con lo que le añade la API."""
    r = hacer(list(filas), {i: {"open_ports": p} for i, p in (abiertos or {}).items()}, **k)
    looked = [{"key": "devices", "ok": True, "title": "Equipos", "text": "3 de 3 identificados.", "device_id": None},
              {"key": "ports", "ok": True, "title": "Puertos", "text": "En los 3.", "device_id": None},
              {"key": "router", "ok": bool(router), "title": "Router", "text": "Hoy a las 19:20.", "device_id": None}]
    return {**r, "ports": puertos or RESUMEN, "looked": looked, "router": router,
            "identified": {"known": 3, "total": 3, "text": "3 de 3 identificados."},
            "wifi": {"looked": True, "searched_at": iso(AHORA), "warnings": 0, "text": "Sin avisos."}}


def de_puertos(**k):
    """GET /api/ports."""
    return {"review": QUIETA, "automatic": False, "automatic_covers": 3, "network_reviewed": True, "automatic_note": None,
            "known_devices": 3, "summary": RESUMEN, "groups": [], "not_reviewable": [], "known_ports": 78,
            "router": {"asked": True, "available": True, "complete": True, "read_at": iso(AHORA), "failed_at": None,
                       "admin_url": "http://192.168.1.1/", "text": "El router no anuncia nada (hoy)."},
            "counts": {}, "never_reviewed": [], "devices": [], **k}


def aparato(i, **k):
    """Una fila de «Los puertos de cada equipo»."""
    return {"device_id": i, "name": f"Equipo {i}", "type": None, "ip": f"192.168.1.{i}", "page_url": None, "online": True,
            "can_review": True, "why_not": None, "why_not_action": None, "why_not_code": None, "reviewed_at": iso(AHORA),
            "answered": True, "complete": True, "checked": 78, "worst": None, "ports": [], "closed": [], "review": QUIETA, **k}


def pintar(js, red=None, puertos=None, *, modo="", antes="", despues=""):
    """Abre Análisis con esas respuestas, hace `despues` y devuelve lo que se ve y lo que se pidió."""
    return js(f"""
        __equipos({json.dumps([equipo(i) for i in (1, 2, 3)])});
        __respuestas["GET /api/security"] = {{ body: {json.dumps(red or seguridad())} }};
        __respuestas["GET /api/ports"] = {{ body: {json.dumps(puertos or de_puertos())} }};
        {antes}
        state.view = "analisis"; segPoner("{modo}");
        await segCargar();
        {despues}
        const cajas = ["#seg-marcha", "#seg-cerrar", "#seg-equipos", "#seg-auto", "#seg-saltados"];
        return {{ arreglar: __el("#seg-arreglar").innerHTML, puertos: cajas.map((c) => __el(c).innerHTML).join("\\n"),
                 peticiones: __peticiones, avisos: __avisos, voz: __el("#voz").textContent }};
    """)


def pulsa(accion, **datos):
    return f"await acciones[{json.dumps(accion)}]({{ dataset: {json.dumps(datos)}, closest: () => null }});"


def escrituras(r):
    return [(p["metodo"], p["ruta"], p["cuerpo"]) for p in r["peticiones"] if p["metodo"] != "GET"]


def azules(html):
    return re.findall(r'class="btn[^"]*btn-primary[^"]*"[^>]*>(?:<svg.*?</svg>)?([^<]*)', html)


# -- qué arreglar --------------------------------------------------------------------------------- #
@con_node
def test_lo_mas_grave_va_primero_con_sus_pasos_y_un_solo_boton_azul(js):  # noqa: F811
    f = camaras(1, custom_name="Cámara <b>patio</b>")
    r = pintar(js, seguridad(f, {1: [23, 554]}, paginas={1: "http://192.168.1.20:80/"}))
    h = r["arreglar"]
    assert "Cámara &lt;b&gt;patio&lt;/b&gt; se puede manejar desde tu red" in h and "<b>patio" not in h
    assert h.index("Riesgo alto") < h.index("Riesgo bajo") and "Telnet, puerto 23" in h
    assert "Abre su página (botón" in h and 'href="http://192.168.1.20:80/"' in h
    assert azules(h) == ["Abrir su página"]
    assert re.search(r'<a class="btn btn-primary" href="http://192.168.1.20:80/"[^>]*rel="noopener noreferrer">Abrir su página</a>', h)
    assert escrituras(r) == [], "abrir la pantalla no pregunta nada a nadie"


@con_node
def test_el_23_sin_pagina_no_promete_un_boton_que_no_hay(js):  # noqa: F811
    h = pintar(js, seguridad(camaras(1), {1: [23]}))["arreglar"]
    assert "Abrir su página" not in h and "(botón" not in h and "Ya lo cerré, compruébalo" in h and "Qué hacer:" in h


@con_node
@pytest.mark.parametrize("numero, comprobar, aceptar", [
    (23, True, None), (5900, True, None), (3389, True, "Está bien así"), (37777, False, "Ya lo hice"), (554, False, "Ya lo hice")])
def test_cada_puerto_lleva_los_botones_que_le_sirven(js, numero, comprobar, aceptar):  # noqa: F811
    for modo in ("", "puertos"):
        s = seguridad(camaras(1), {1: [numero]})
        h = pintar(js, s, de_puertos(groups=s["groups"]), modo=modo)["puertos" if modo else "arreglar"]
        assert ("Ya lo cerré, compruébalo" in h) is comprobar and f'<b class="mono">{numero}</b>' in h
        assert ('data-hacer="seg-aceptar"' in h) is bool(aceptar) and (not aceptar or f">{aceptar}</button>" in h)


@con_node
def test_los_iguales_van_juntos_con_la_solucion_una_vez(js):  # noqa: F811
    s = seguridad(camaras(20), {i: [23] for i in range(1, 21)})
    h = pintar(js, s)["arreglar"]
    assert "20 cámaras se pueden manejar desde tu red" in h and h.count("su contraseña queda a la vista") == 1
    assert h.count('data-hacer="seg-comprobar"') == 12 and h.count('data-hacer="seg-comprobar-todos"') == 1
    assert "Ver los otros 8" in h
    h = pintar(js, s, despues=pulsa("seg-mas", lista="alta:23"))["arreglar"]
    assert h.count('data-hacer="seg-comprobar"') == 20 and "Ver los otros" not in h


@con_node
def test_la_que_da_a_la_calle_se_distingue_y_se_arregla_en_el_router(js):  # noqa: F811
    s = seguridad(camaras(1), {1: [23]}, igd={**igd(puerto(8023, "192.168.1.20", 23)), "read_at": iso(AHORA)})
    h = pintar(js, s)["arreglar"]
    assert "Se llega desde internet" in h and 'class="globo"' in h and '<b class="mono">8023</b>' in h
    assert "Abrir la página del router" in h and "Ya lo borré, pregunta al router" in h and "Abrir su página" not in h
    assert "Se le preguntó al router" in h


@con_node
def test_una_regla_que_el_router_no_volvio_a_contar_no_se_da_por_abierta(js):  # noqa: F811
    antes = {**igd(puerto(8023, "192.168.1.20", 23)), "read_at": iso(AHORA), "failed_at": iso(AHORA)}
    r = pintar(js, seguridad(camaras(1), {1: [23]}, igd=antes),
               antes='__respuestas["POST /api/security/accept"] = { body: { ok: true, forgotten: true } };',
               despues=pulsa("seg-aceptar", clave="abierto:TCP:8023:192.168.1.20:23"))
    h = r["arreglar"]
    assert "Desde internet se podía entrar" in h and "Se llega desde internet" not in h and 'class="globo"' not in h
    assert 'data-estado="nose"' in h, "la puerta no se dibuja abierta si no se sabe"
    assert "Pregunta otra vez al router" in h and "Lo miré y ya no está" in h
    assert "Se le preguntó al router" not in h, "la frase ya trae sus dos horas"
    assert escrituras(r) == [("POST", "/api/security/accept", {"key": "abierto:TCP:8023:192.168.1.20:23"})]
    assert "Quitado de la lista" in r["avisos"][0][0] and "recuperar" not in r["avisos"][0][0], "lo olvidado no se puede recuperar"


# -- nada que arreglar, y lo que no se sabe ------------------------------------------------------- #
@con_node
def test_nada_que_arreglar_no_se_dice_de_lo_que_no_se_miro(js):  # noqa: F811
    bien = pintar(js)["arreglar"]
    assert "<h2>Nada que arreglar</h2>" in bien and "Hacia internet, sin entradas" in bien and azules(bien) == []
    sin_router = pintar(js, seguridad(router=None))["arreglar"]
    assert "Nada que arreglar en lo que se pudo mirar" in sin_router and azules(sin_router) == ["Comprobar"]
    assert "Falta preguntar al router" in sin_router and "Sin preguntar" in sin_router
    nunca = pintar(js, seguridad(puertos={**RESUMEN, "reviewed": 0, "reviewed_at": None, "since": None}))["arreglar"]
    assert "Todavía no se sabe si hay algo que arreglar" in nunca and "Nada que arreglar" not in nunca
    assert azules(nunca) == ["Revisar puertos"]
    callado = pintar(js, seguridad(router={**ROUTER_BIEN, "available": False, "text": "El router no contestó."}))["arreglar"]
    assert "<h3>El router no contestó</h3>" in callado and "sin entradas" not in callado


@con_node
def test_lo_dado_por_bueno_se_ve_con_su_fecha_y_se_recupera(js):  # noqa: F811
    s = seguridad(camaras(2), {1: [554], 2: [3389]}, aceptados={
        "puerto:A4:00:00:00:00:01:554": iso(AHORA), "puerto:A4:00:00:00:00:02:3389": iso(AHORA)})
    r = pintar(js, s, antes='__respuestas["POST /api/security/reopen"] = { body: { ok: true } };',
               despues=pulsa("seg-recuperar", clave="puerto:A4:00:00:00:00:01:554"))
    assert "Riesgo bajo. Ya lo hiciste" in r["arreglar"] and "Riesgo medio. Dado por bueno" in r["arreglar"]
    assert "2 con riesgo, dados por buenos" in r["arreglar"]
    assert escrituras(r) == [("POST", "/api/security/reopen", {"key": "puerto:A4:00:00:00:00:01:554"})]
    assert r["avisos"] == [["Vuelve a contar como riesgo", "good"]]


# -- cuando la petición falla --------------------------------------------------------------------- #
@con_node
def test_si_no_se_puede_leer_se_dice_y_se_puede_volver_a_probar(js):  # noqa: F811
    cae = """for (const r of ["GET /api/security", "GET /api/ports"]) __respuestas[r] = { status: 503, body: { detail: "La base está <ocupada>." } };"""
    for modo, caja in (("", "arreglar"), ("puertos", "puertos")):
        h = pintar(js, modo=modo, antes=cae)[caja]
        assert "No se pudo leer" in h and "La base está &lt;ocupada&gt;." in h and 'data-hacer="seg-otra-vez"' in h
        assert "Nada que" not in h


@con_node
def test_un_fallo_despues_no_borra_lo_que_ya_se_sabia(js):  # noqa: F811
    s = seguridad(camaras(1), {1: [23]})
    cae = '__respuestas["GET /api/security"] = { status: 500, body: { detail: "Se cortó." } }; await segCargar();'
    h = pintar(js, s, despues=cae)["arreglar"]
    assert "No se pudo actualizar: Se cortó." in h and "se puede manejar desde tu red" in h
    # Y al volver a leer bien, el aviso se va.
    vuelve = f'{cae} __respuestas["GET /api/security"] = {{ body: {json.dumps(s)} }}; await segCargar();'
    assert "No se pudo actualizar" not in pintar(js, s, despues=vuelve)["arreglar"]


@con_node
def test_una_respuesta_que_llega_tarde_no_pisa_a_la_nueva(js):  # noqa: F811
    r = js("""
        state.view = "analisis";
        const sueltas = [];
        api = () => { const n = sueltas.length; return new Promise((si) => sueltas.push(() => si({ n }))); };
        segPintarTodo = () => {};
        const vieja = segCargar(), nueva = segCargar();     // cada una pide dos cosas: 0 y 1, 2 y 3
        sueltas[2](); sueltas[3](); await nueva;
        sueltas[0](); sueltas[1](); await vieja;
        return [segEstado.red.n, segEstado.puertos.n];
    """)
    assert r == [2, 3]


# -- comprobar, aceptar y revisar ------------------------------------------------------------------ #
CLAVE = "puerto:A4:00:00:00:00:01:23"


@con_node
@pytest.mark.parametrize("fixed, titulo, puerta", [
    (True, "Cerrado", "sg-cerrada"), (False, "Sigue abierto", "sg-alta"), (None, "No se sabe", "sg-nose")])
def test_lo_que_contesta_al_comprobar_se_queda_en_su_sitio(js, fixed, titulo, puerta):  # noqa: F811
    s = seguridad(camaras(1), {1: [23]})
    despues = seguridad(camaras(1)) if fixed else s
    contesta = {"port": 23, "fixed": fixed, "title": titulo, "text": "Lo que se vio.", "note": "Qué queda por hacer.",
                "checked_at": iso(AHORA), "state": "", "answered": True, "page_url": None}
    r = pintar(js, s, despues=f"""
        __respuestas["POST /api/devices/1/ports/23/check"] = {{ body: {json.dumps(contesta)} }};
        __respuestas["GET /api/security"] = {{ body: {json.dumps(despues)} }};
        {pulsa("seg-comprobar", clave=CLAVE)}""")
    assert escrituras(r) == [("POST", "/api/devices/1/ports/23/check", None)]
    h = r["arreglar"]
    assert f"<b>{titulo}</b>" in h and "Lo que se vio." in h and "Qué queda por hacer." in h and "Comprobado" in h
    assert puerta in h, "la puerta dice lo mismo que las palabras"
    assert ("Ya lo cerré" in h or "Probar otra vez" in h) is (not fixed)
    assert r["voz"].startswith(titulo)


@con_node
@pytest.mark.parametrize("fixed, titulo", [
    (True, "El router ya no tiene esa regla"), (False, "El router todavía tiene esa regla"), (None, "No se sabe si la regla sigue")])
def test_preguntar_al_router_dice_si_la_regla_sigue(js, fixed, titulo):  # noqa: F811
    clave = "abierto:TCP:23:192.168.1.20:23"
    s = seguridad(camaras(1), igd=igd(puerto(23, "192.168.1.20", 23)))
    nuevo = {**(seguridad(camaras(1)) if fixed else s), "rule_check": {
        "key": clave, "checked_at": iso(AHORA), "fixed": fixed, "title": titulo, "text": "t", "note": "", "device_id": 1, "page_url": None}}
    r = pintar(js, s, despues=f"""
        __respuestas["POST /api/security/check"] = {{ body: {json.dumps(nuevo)} }};
        __respuestas["GET /api/security"] = {{ body: {json.dumps(nuevo)} }};
        {pulsa("seg-comprobar", clave=clave)}""")
    assert escrituras(r) == [("POST", "/api/security/check", {"key": clave})]
    assert titulo in r["arreglar"] and ("Abrir la página del router" in r["arreglar"]) is (not fixed)


@con_node
def test_si_comprobar_falla_se_avisa_y_no_se_inventa_respuesta(js):  # noqa: F811
    r = pintar(js, seguridad(camaras(1), {1: [23]}), despues=f"""
        __respuestas["POST /api/devices/1/ports/23/check"] = {{ status: 409, body: {{ detail: "Está apagado." }} }};
        {pulsa("seg-comprobar", clave=CLAVE)}""")
    assert r["avisos"] == [["Está apagado.", "bad"]] and "Comprobado" not in r["arreglar"]
    assert "Ya lo cerré, compruébalo" in r["arreglar"] and "Comprobando" not in r["arreglar"]


@con_node
def test_dar_por_bueno_a_todas_guarda_una_a_una(js):  # noqa: F811
    s = seguridad(camaras(3), {i: [37777] for i in (1, 2, 3)})
    r = pintar(js, s, antes='__respuestas["POST /api/security/accept"] = { body: { ok: true } };',
               despues=pulsa("seg-aceptar-todos", grupo="media:37777"))
    assert escrituras(r) == [("POST", "/api/security/accept", {"key": f"puerto:A4:00:00:00:00:0{i}:37777"}) for i in (1, 2, 3)]
    assert r["avisos"] == [["Apuntado en 3 equipos. Se puede recuperar en Análisis, Seguridad", "good"]]
    r = pintar(js, s, antes="""let n = 0; __respuestas["POST /api/security/accept"] = () =>
        (++n === 2 ? { status: 503, body: { detail: "Ocupada." } } : { body: { ok: true } });""",
               despues=pulsa("seg-aceptar-todos", grupo="media:37777"))
    assert len(escrituras(r)) == 2 and r["avisos"] == [["Guardado en 1 de 3: Ocupada.", "bad"]]


@con_node
def test_comprobar_todas_cuenta_lo_que_salio(js):  # noqa: F811
    s = seguridad(camaras(3), {i: [23] for i in (1, 2, 3)})
    pares = {1: True, 2: False, 3: None}
    doble = "".join(f'__respuestas["POST /api/devices/{i}/ports/23/check"] = {{ body: {{ fixed: {json.dumps(v)}, title: "x" }} }};'
                    for i, v in pares.items())
    r = pintar(js, s, antes=doble, despues=pulsa("seg-comprobar-todos", grupo="alta:23"))
    assert len(escrituras(r)) == 3 and r["avisos"] == [["1 ya cerrado, 1 sigue abierto, de 1 no se sabe", "warn"]]
    for palabra in ("Cerrado", "Sigue abierto", "No se sabe"):
        assert f"{palabra}</span>" in r["arreglar"]


# -- los puertos de toda la red -------------------------------------------------------------------- #
def en_marcha(**k):
    quien = [("hecho", 78, "alta"), ("mirando", 39, None), ("espera", 0, None)]
    return {**QUIETA, "running": True, "total": 3, "done": 1, "devices": [
        {"device_id": i, "name": f"Equipo {i}", "type": None, "status": s, "checked": c, "total": 78, "answered": True, "worst": w}
        for i, (s, c, w) in enumerate(quien, 1)], **k}


@con_node
def test_la_revision_se_ve_equipo_a_equipo_y_avanza_sin_preguntar(js):  # noqa: F811
    r = pintar(js, puertos=de_puertos(review=en_marcha()), modo="puertos")
    h = r["puertos"]
    assert "</span> de 3 equipos" in h and "39 de 78" in h and "En espera" in h and "Riesgo alto" in h and 'data-v="50"' in h
    assert 'data-hacer="seg-parar"' in h and "1 a la vez y 1 en espera" in h
    n = len(r["peticiones"])
    sigue = en_marcha()
    sigue["devices"][1]["checked"] = 70
    r = pintar(js, puertos=de_puertos(review=en_marcha()), modo="puertos",
               despues=f'emitir("port_review", {json.dumps(sigue)});')
    assert "70 de 78" in r["puertos"] and len(r["peticiones"]) == n


@con_node
def test_al_acabar_la_revision_se_dice_el_resultado(js):  # noqa: F811
    fin = {**en_marcha(), "running": False, "done": 3}
    fin["devices"] = [{**d, "status": "hecho"} for d in fin["devices"]]
    r = pintar(js, puertos=de_puertos(review=en_marcha()), modo="puertos", despues=f'emitir("port_review", {json.dumps(fin)});')
    assert r["avisos"] == [["Puertos revisados en 3 equipos: 1 con algún riesgo", "warn"]]
    parada = {**fin, "cancelled": True}
    r = pintar(js, puertos=de_puertos(review=en_marcha()), modo="puertos", despues=f'emitir("port_review", {json.dumps(parada)});')
    assert r["avisos"] == [["Revisión parada. Lo ya revisado se queda", ""]]


@con_node
def test_revisar_y_parar_piden_lo_justo(js):  # noqa: F811
    r = pintar(js, modo="puertos", antes=f'__respuestas["POST /api/ports/review"] = {{ status: 202, body: {json.dumps(en_marcha())} }};',
               despues=pulsa("seg-revisar", equipo="") + pulsa("seg-revisar", equipo="2"))
    assert escrituras(r) == [("POST", "/api/ports/review", {"device_id": None, "level": "rapida"}),
                             ("POST", "/api/ports/review", {"device_id": 2, "level": "rapida"})]
    r = pintar(js, modo="puertos", puertos=de_puertos(review=en_marcha()), despues=pulsa("seg-parar"))
    assert escrituras(r) == [("DELETE", "/api/ports/review", None)]
    assert r["avisos"] == [["No se pudo parar: Not Found", "bad"]], "un fallo se dice"


@con_node
def test_sin_revisar_no_es_nada_abierto_ni_no_contesto(js):  # noqa: F811
    p = de_puertos(devices=[
        aparato(1), aparato(2, reviewed_at=None, answered=None, checked=0), aparato(3, answered=False, checked=0),
        aparato(4, online=False, can_review=False, reviewed_at=None, why_not="Está apagado o fuera de casa.", why_not_code="sin_conexion"),
        aparato(5, complete=False, checked=40)])
    filas = pintar(js, puertos=p, modo="puertos")["puertos"].split("<li><span class=\"sg-eq\">")[1:]
    assert ["Nada abierto" in f for f in filas] == [True, False, False, False, False]
    assert "Puertos sin revisar" in filas[1] and 'data-hacer="seg-revisar" data-equipo="2"' in filas[1]
    assert "No contestó a nada" in filas[2] and "sg-nose" in filas[2]
    assert "Sin conexión" in filas[3] and "seg-revisar" not in filas[3]
    assert "No se sabe todo" in filas[4]


@con_node
def test_si_la_revision_se_paro_o_fallo_se_dice_por_que(js):  # noqa: F811
    v = {**QUIETA, "interrupted": "Se apagó la PC.", "failed": [
        {"device_id": 1, "name": "Tele <i>", "reason": "La revisión se cortó a la mitad.", "at": None, "detail": "OSError <10065>"}]}
    h = pintar(js, puertos=de_puertos(review=v), modo="puertos")["puertos"]
    assert "La última revisión se paró antes de acabar" in h and "Se apagó la PC." in h
    assert "No se pudieron revisar los puertos de Tele &lt;i&gt;" in h and "OSError &lt;10065&gt;" in h and "<i>" not in h.split("Tele")[1][:20]


@con_node
def test_la_automatica_dice_que_falta_y_guarda_solo_esa_preferencia(js):  # noqa: F811
    h = pintar(js, puertos=de_puertos(known_devices=0, network_reviewed=False), modo="puertos")["puertos"]
    assert "Ahora no cubriría ninguno" in h and "Dar nombre a los tuyos" in h and "Revisar los puertos a mano una vez" in h
    r = pintar(js, modo="puertos", antes='__respuestas["PUT /api/preferences"] = { body: {} };', despues=pulsa("seg-auto"))
    assert escrituras(r) == [("PUT", "/api/preferences", {"changes": {"port_review_auto": True}})]
    assert "Encendida" in r["puertos"] and "Te falta" not in r["puertos"]
    r = pintar(js, modo="puertos", despues=pulsa("seg-auto"))       # sin doble: la petición falla
    assert "Apagada" in r["puertos"] and r["avisos"] == [["No se pudo guardar: Not Found", "bad"]]


# -- pestañas y dirección --------------------------------------------------------------------------- #
@con_node
@pytest.mark.parametrize("hash_, apartado, vuelve", [
    ("#analisis", "seguridad", ""), ("#analisis?ver=puertos", "seguridad", "?ver=puertos"), ("#analisis?ver=salud", "salud", "?ver=salud"),
    ("#analisis?ver=loquesea", "seguridad", "")])
def test_la_direccion_recuerda_el_apartado(js, hash_, apartado, vuelve):  # noqa: F811
    r = js(f"""
        location.hash = {json.dumps(hash_)};
        let puesta = ""; history.replaceState = (a, b, url) => {{ puesta = url; }};
        switchView("analisis");
        return {{ puesta, abierta: SEG_APARTADOS.filter((k) => !__el(`#segp-${{k}}`).hidden),
                 elegida: SEG_APARTADOS.filter((k) => __el(`#segt-${{k}}`).attrs["aria-selected"] === "true"),
                 foco: SEG_APARTADOS.filter((k) => __el(`#segt-${{k}}`).attrs.tabindex !== "-1"),
                 modo: [__el("#seg-arreglar").hidden, __el("#seg-puertos").hidden],
                 azul: __el("#identify-all-btn").hidden }};
    """)
    assert r["abierta"] == r["elegida"] == r["foco"] == [apartado]
    assert r["puesta"].endswith(f"#analisis{vuelve}")
    assert r["modo"] == [vuelve == "?ver=puertos", vuelve != "?ver=puertos"]
    assert r["azul"] is True, "«Identificar todos» solo en Identificación: si no, habría dos azules"


@con_node
def test_los_enlaces_de_antes_siguen_llegando_a_su_panel(js):  # noqa: F811
    r = js("""
        const adonde = (ir) => { location.hash = ""; state.view = "resumen"; handleGo(ir); return location.hash; };
        const ya = (ir) => { state.view = "analisis"; handleGo(ir); return segDonde(); };
        return [adonde("analisis:salud"), adonde("que-vio"), adonde("view:analisis"), ya("que-vio"), ya("analisis:puertos")];
    """)
    assert [x.lstrip("#") for x in r] == ["analisis?ver=salud", "analisis?ver=barrido", "analisis", "barrido", "puertos"]


def test_cada_pestana_tiene_su_panel_y_no_se_perdio_ninguno_de_los_de_antes():
    trozo = INDEX[INDEX.index('id="view-analisis"'):INDEX.index('id="view-ajustes"')]
    pestanas = re.findall(r'role="tab" id="segt-(\w+)" aria-controls="segp-(\w+)" aria-selected="(\w+)"', trozo)
    assert [p[0] for p in pestanas] == ["seguridad", "identificacion", "redes", "barrido", "salud", "presencia"]
    assert all(a == b for a, b, _ in pestanas) and [p[2] for p in pestanas].count("true") == 1
    for k, *_ in pestanas:
        assert re.search(rf'role="tabpanel" id="segp-{k}" aria-labelledby="segt-{k}"', trozo)
    for i in ("ins-identified", "ins-high", "ins-unknown", "ins-latency", "ins-latency-note", "type-bars", "vendor-bars", "vn-panel",
              "que-vio", "qv-body", "health-ranking", "bandwidth-ranking", "router-details", "router-refresh-btn", "presence-panel"):
        assert trozo.count(f'id="{i}"') == 1, i


# -- la ficha ---------------------------------------------------------------------------------------- #
def de_ficha(js, p, extra=""):
    return js(f"""
        __equipos({json.dumps([equipo(1), equipo(2)])});
        __respuestas["GET /api/devices/1/ports"] = {{ body: {json.dumps(p)} }};
        state.drawerId = 1;
        await cargarPuertos(1);
        {extra}
        return {{ html: __el("#dw-puertos").innerHTML, avisos: __avisos, peticiones: __peticiones, voz: __el("#voz").textContent }};
    """)


def de_puerto(n, gravedad=None, **k):
    return {"port": n, "service": f"Servicio {n}", "severity": gravedad, "title": f"Título {n}", "technical": f"Técnico, puerto {n}",
            "text": "Por qué importa.", "action": "Haz esto.", "steps": [], "mode": "cerrar" if gravedad else None,
            "buttons": {"check": "Ya lo cerré, compruébalo", "accept": None} if gravedad else {"check": None, "accept": None},
            "internet": False, "banner": None, "accepted": False, "accepted_at": None, "security_key": f"puerto:x:{n}", "rules": [],
            "open_url": None, **k}


REGLA = {"key": "abierto:TCP:23:192.168.1.1:23", "title": "Desde internet se puede entrar a Equipo 1 por el puerto 23", "text": "",
         "action": "Bórralo en el router.", "buttons": {"check": "Ya lo borré, pregunta al router", "accept": "Está bien así"},
         "accepted": False, "severity": "alta"}


@con_node
def test_en_la_ficha_lo_de_la_calle_va_arriba_y_se_pregunta_al_router(js):  # noqa: F811
    p = aparato(1, page_url="http://192.168.1.1/", router=ROUTER_BIEN, ports=[de_puerto(23, "alta", internet=True, rules=[REGLA])])
    r = de_ficha(js, p, f"""
        __respuestas["POST /api/security/check"] = {{ body: {{ rule_check: {{ key: {json.dumps(REGLA["key"])}, fixed: false,
            title: "El router todavía tiene esa regla", text: "Sigue.", note: "", checked_at: null }} }} }};
        {pulsa("seg-regla", clave=REGLA["key"])}""")
    h = r["html"]
    assert h.index("Desde internet se puede entrar") < h.index("Título 23") and 'class="sg-calle"' in h
    assert "El router todavía tiene esa regla" in h and r["voz"].startswith("El router todavía tiene esa regla")
    assert ("POST", "/api/security/check", {"key": REGLA["key"]}) in escrituras(r)


@con_node
def test_en_la_ficha_lo_que_no_se_pudo_confirmar_no_va_en_rojo(js):  # noqa: F811
    vieja = {**REGLA, "title": "Desde internet se podía entrar a Equipo 1 por el puerto 23", "failed_at": iso(AHORA),
             "text": "Lo contó el router ayer a las 21:00.", "buttons": {"check": "Pregunta otra vez al router", "accept": "Lo miré y ya no está"}}
    p = aparato(1, router={**ROUTER_BIEN, "failed_at": iso(AHORA), "text": "El router no contestó."}, ports=[de_puerto(23, "alta", rules=[vieja])])
    h = de_ficha(js, p)["html"]
    assert 'class="sg-quiza"' in h and 'class="sg-calle"' not in h and "Pregunta otra vez al router" in h
    assert "El router no contestó." not in h, "la regla ya dice que no contestó"
    ambas = aparato(1, router=ROUTER_BIEN, ports=[de_puerto(23, "alta", internet=True, rules=[vieja, {**REGLA, "key": "abierto:TCP:24:192.168.1.1:23"}])])
    assert 'class="sg-calle"' in de_ficha(js, ambas)["html"], "con una confirmada, sí"


@con_node
def test_en_la_ficha_la_respuesta_queda_en_su_puerto_y_se_olvida_al_cambiar(js):  # noqa: F811
    p = aparato(1, page_url="http://192.168.1.1/", ports=[de_puerto(23, "alta")])
    comprobar = f"""
        __respuestas["POST /api/devices/1/ports/23/check"] = {{ body: {{ fixed: true, title: "Cerrado", text: "Ya no contesta.", note: "" }} }};
        __respuestas["GET /api/devices/1/ports"] = {{ body: {json.dumps({**p, "ports": []})} }};
        await comprobarPuerto(1, 23);"""
    h = de_ficha(js, p, comprobar)["html"]
    assert "<b>Cerrado</b>" in h and "Ya no contesta." in h and "Título 23" not in h and "sg-cerrada" in h
    h = de_ficha(js, p, comprobar + """
        __respuestas["GET /api/devices/2/ports"] = { body: { ...state.drawerPorts, device_id: 2 } };
        state.drawerId = 2; state.drawerPorts = null; renderDrawerPorts(); await cargarPuertos(2);""")["html"]
    assert "Ya no contesta." not in h


@con_node
@pytest.mark.parametrize("fixed, puerta", [(True, "sg-cerrada"), (False, "sg-alta"), (None, "sg-nose")])
def test_en_la_ficha_la_puerta_dice_lo_que_se_contesto(js, fixed, puerta):  # noqa: F811
    p = aparato(1, page_url="http://192.168.1.1/", ports=[de_puerto(23, "alta")])
    contesta = {"fixed": fixed, "title": "Lo que <i>salió</i>", "text": "", "note": ""}
    h = de_ficha(js, p, f"""
        __respuestas["POST /api/devices/1/ports/23/check"] = {{ body: {json.dumps(contesta)} }};
        await comprobarPuerto(1, 23);""")["html"]
    assert [c for c in ("sg-cerrada", "sg-alta", "sg-nose") if c in h] == [puerta]
    assert "Lo que &lt;i&gt;salió&lt;/i&gt;" in h


@con_node
def test_en_la_ficha_solo_hay_un_boton_azul_y_es_lo_primero(js):  # noqa: F811
    pagina = {"page_url": "http://192.168.1.1/"}
    casos = [(aparato(1, reviewed_at=None, answered=None, checked=0), ["Revisar puertos"]), (aparato(1), []),
             (aparato(1, answered=False, checked=0), ["Revisar puertos otra vez"]),
             (aparato(1, **pagina, ports=[de_puerto(23, "alta"), de_puerto(5900, "alta")]), ["Abrir su página"]),
             (aparato(1, can_review=False, why_not="Es de otra red.", why_not_code="otra_red"), [])]
    for p, espera in casos:
        h = de_ficha(js, p)["html"]
        assert re.findall(r'class="btn[^"]*btn-primary[^>]*>(?:<svg.*?</svg>)?([^<]*)<', h) == espera
        assert "undefined" not in h and "null" not in h


@con_node
def test_una_direccion_que_no_es_web_no_se_vuelve_enlace(js):  # noqa: F811
    h = de_ficha(js, aparato(1, page_url="javascript:alert(1)", ports=[de_puerto(23, "alta", open_url="javascript:alert(2)")]))["html"]
    assert "javascript:" not in h and "Abrir su página" not in h


@con_node
def test_la_puerta_tiene_un_dibujo_para_cada_estado(js):  # noqa: F811
    r = js("""
        const estados = ["alta", "media", "baja", "libre", "entornada", "cerrada", "nose", "vacia"];
        return { mal: estados.filter((e) => segPuerta(e, 40, 23).includes("undefined")),
                 distintos: new Set(["libre", "entornada", "cerrada", "nose", "vacia"].map((e) => segPuerta(e, 40).split("viewBox")[1])).size,
                 calle: segPuerta("alta", 40, 23, { calle: true }).includes("globo") };
    """)
    assert r == {"mal": [], "distintos": 5, "calle": True}
