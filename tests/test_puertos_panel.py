"""El botón «Revisar puertos» de la ficha: lo pide la persona, equipo a equipo."""
from __future__ import annotations

import json

from tests.test_revision_panel import con_node, equipo, js  # noqa: F401  (fixture)

PARADA = {"running": False, "total": 0, "done": 0, "current": [], "failed": [], "cancelled": False}
TELNET = {"port": 23, "service": "Telnet: control remoto sin cifrar", "severity": "alta", "normal": False,
          "action": "Desactívalo en la configuración.", "internet": None, "banner": "<b>BusyBox</b>", "accepted": False,
          "open_url": None}
WEB = {"port": 80, "service": "Página web", "severity": None, "normal": False, "action": "", "internet": False,
       "banner": None, "accepted": False, "open_url": "http://192.168.0.7:80/"}


def ficha(**k):
    return {"device_id": 7, "can_review": True, "why_not": None, "reviewed_at": None, "level": None, "answered": None,
            "complete": None, "checked": 0, "worst": None, "ports": [], "closed": [], "review": PARADA, **k}


def revisada(**k):
    return ficha(**{"reviewed_at": "2026-12-22T17:00:00+00:00", "level": "rapida", "answered": True, "complete": True,
                    "checked": 78, **k})


def abrir(js, respuesta, extra="", equipos=None):
    return js(f"""
        __equipos({json.dumps(equipos or [equipo(7), equipo(8)])});
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(respuesta)} }};
        state.drawerId = 7;
        await cargarPuertos(7);
        {extra}
        return {{ html: __el("#dw-puertos").innerHTML, avisos: __avisos, peticiones: __peticiones,
                 esperas: __temporizadores.map((t) => t.ms) }};
    """)


@con_node
def test_sin_revisar_ofrece_el_boton_y_no_pide_nada_solo(js):
    r = abrir(js, ficha())
    assert 'data-act="ports-review" >' in r["html"].replace("  ", " ") or 'data-act="ports-review">' in r["html"]
    assert "Revisar puertos" in r["html"] and "Todavía no se han revisado sus puertos" in r["html"]
    assert all(p["metodo"] == "GET" for p in r["peticiones"]) and r["esperas"] == []


@con_node
def test_abrir_la_ficha_carga_los_puertos_de_ese_equipo(js):
    r = js(f"""
        __equipos({json.dumps([equipo(7)])});
        openDrawer(7);
        return __peticiones.map((p) => p.metodo + " " + p.ruta);
    """)
    assert "GET /api/devices/7/ports" in r and not [p for p in r if p.startswith("POST")]


@con_node
def test_lo_abierto_dice_el_riesgo_que_hacer_y_como_comprobarlo(js):
    h = abrir(js, revisada(ports=[TELNET, {**WEB, "internet": True, "severity": "alta"}]))["html"]
    assert "Riesgo alto" in h and "Desactívalo en la configuración." in h and 'data-port-check="23"' in h
    assert "&lt;b&gt;BusyBox" in h and "<b>BusyBox" not in h        # lo que dice el aparato no es HTML
    assert 'href="http://192.168.0.7:80/"' in h and "Se llega desde internet" in h
    assert "Revisar puertos otra vez" in h


@con_node
def test_lo_que_no_es_un_riesgo_no_se_pinta_como_tal(js):
    h = abrir(js, revisada(ports=[WEB, {**TELNET, "accepted": True}]))["html"]
    assert "Riesgo" not in h and "Lo diste por bueno" in h and 'data-port-check="80"' not in h


@con_node
def test_nada_abierto_y_no_contesto_no_son_lo_mismo(js):
    assert "Ninguno de los 78 puertos" in abrir(js, revisada())["html"]
    h = abrir(js, revisada(answered=False))["html"]
    assert "no contestó" in h and "Ninguno de los" not in h


@con_node
def test_si_no_se_puede_el_boton_se_apaga_y_dice_por_que(js):
    h = abrir(js, ficha(can_review=False, why_not="está apagado o fuera de casa"))["html"]
    assert 'data-act="ports-review" disabled' in h and "está apagado o fuera de casa" in h
    assert "ports-full" not in h


@con_node
def test_pulsar_revisa_solo_ese_equipo_y_sigue_el_avance(js):
    marcha = {**PARADA, "running": True, "total": 1, "current": [{"device_id": 7, "checked": 40, "total": 78}]}
    r = abrir(js, ficha(review=marcha), """
        __peticiones.length = 0; __temporizadores.length = 0;
        __respuestas["POST /api/ports/review"] = { status: 202, body: {} };
        await revisarPuertos(7, "rapida");
    """)
    assert r["peticiones"][0] == {"metodo": "POST", "ruta": "/api/ports/review",
                                  "cuerpo": {"device_id": 7, "level": "rapida"}}
    assert "40 de 78" in r["html"] and 'data-act="ports-stop"' in r["html"]
    # Mientras dura solo se puede parar: el botón de revisar no está, así que no se empieza dos veces.
    assert 'data-act="ports-review"' not in r["html"] and r["esperas"] == [1500]


@con_node
def test_al_acabar_se_cuenta_el_resultado_y_deja_de_preguntar(js):
    marcha = {**PARADA, "running": True, "total": 1, "current": [{"device_id": 7, "checked": 40, "total": 78}]}
    fin = {**PARADA, "total": 1, "done": 1}
    r = abrir(js, ficha(review=marcha), f"""
        __temporizadores.length = 0;
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(revisada(ports=[TELNET, WEB], review=fin))} }};
        await cargarPuertos(7);
    """)
    assert r["avisos"] == [["Equipo 7: 2 puertos abiertos, 1 con riesgo", "warn"]] and r["esperas"] == []


@con_node
def test_un_fallo_se_dice_en_la_ficha(js):
    fin = {**PARADA, "failed": [{"device_id": 8, "name": "y", "reason": "otra cosa"},
                                {"device_id": 7, "name": "x", "reason": "acepta conexiones en cualquier puerto"}]}
    h = abrir(js, ficha(review=fin))["html"]
    assert "acepta conexiones en cualquier puerto" in h and "otra cosa" not in h


@con_node
def test_la_revision_de_otro_equipo_no_se_atribuye_a_este(js):
    marcha = {**PARADA, "running": True, "total": 12, "done": 3, "current": [{"device_id": 8, "checked": 5, "total": 78}]}
    h = abrir(js, ficha(review=marcha))["html"]
    assert "3 de 12 equipos" in h and "de 78" not in h and "ports-stop" not in h


@con_node
def test_comprobar_distingue_cerrado_abierto_y_no_se_sabe(js):
    for arreglado, texto, tono in ((True, "ya está cerrado", "good"), (False, "sigue abierto", "warn"),
                                   (None, "no se sabe", "warn")):
        r = abrir(js, revisada(ports=[TELNET]), f"""
            __respuestas["POST /api/devices/7/ports/23/check"] = {{ body: {json.dumps({"fixed": arreglado})} }};
            await comprobarPuerto(7, 23);
        """)
        assert texto in r["avisos"][0][0] and r["avisos"][0][1] == tono
        assert "Comprobando" not in r["html"]


@con_node
def test_el_resultado_de_otra_ficha_dice_de_que_equipo_es(js):
    """Se pulsa «Ya lo cerré» en uno, se abre otro, y el aviso hablaba «del puerto 23» sin más."""
    r = js(f"""
        __equipos({json.dumps([equipo(7), equipo(8)])});
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(revisada(ports=[TELNET]))} }};
        __respuestas["POST /api/devices/7/ports/23/check"] = {{ body: {{ fixed: true }} }};
        state.drawerId = 7;
        await cargarPuertos(7);
        const p = comprobarPuerto(7, 23);
        const en_el_7 = __el("#dw-puertos").innerHTML;
        state.drawerId = 8;
        state.drawerPorts = {{ ...{json.dumps(revisada(ports=[TELNET], device_id=8))}, id: 8 }};
        renderDrawerPorts();
        const en_el_8 = __el("#dw-puertos").innerHTML;
        __peticiones.length = 0;
        await p;
        return {{ en_el_7, en_el_8, avisos: __avisos, despues: __peticiones.map((x) => x.ruta), abierta: state.drawerPorts.id }};
    """)
    assert "Comprobando" in r["en_el_7"] and "Comprobando" not in r["en_el_8"]
    assert r["avisos"] == [["Equipo 7: el puerto 23 ya está cerrado", "good"]]
    assert r["despues"] == [] and r["abierta"] == 8


@con_node
def test_dos_comprobaciones_a_la_vez_no_se_pisan(js):
    r = js(f"""
        __equipos({json.dumps([equipo(7)])});
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(revisada(ports=[TELNET, {**TELNET, "port": 5555}]))} }};
        __respuestas["POST /api/devices/7/ports/23/check"] = {{ body: {{ fixed: false }} }};
        __respuestas["POST /api/devices/7/ports/5555/check"] = {{ body: {{ fixed: false }} }};
        state.drawerId = 7;
        await cargarPuertos(7);
        const a = comprobarPuerto(7, 23), b = comprobarPuerto(7, 5555);
        const dos = __el("#dw-puertos").innerHTML.split("Comprobando").length - 1;
        state.portChecking.add("8:23");          // el de otra ficha sigue en marcha
        await Promise.all([a, b]);
        if (!state.portChecking.has("8:23")) throw new Error("se olvidó del otro");
        return {{ dos, quedan: __el("#dw-puertos").innerHTML.includes("Comprobando") }};
    """)
    assert r == {"dos": 2, "quedan": False}


@con_node
def test_un_fallo_suelto_no_corta_el_seguimiento_ni_borra_lo_que_se_veia(js):
    marcha = {**PARADA, "running": True, "total": 1, "current": [{"device_id": 7, "checked": 40, "total": 78}]}
    r = abrir(js, revisada(ports=[TELNET], review=marcha), """
        __temporizadores.length = 0;
        const buena = __respuestas["GET /api/devices/7/ports"];
        __respuestas["GET /api/devices/7/ports"] = { status: 500, body: { detail: "base ocupada" } };
        await cargarPuertos(7);
        const conFallo = __el("#dw-puertos").innerHTML, esperas = __temporizadores.map((t) => t.ms);
        __respuestas["GET /api/devices/7/ports"] = buena;
        await cargarPuertos(7);
        __avisos.push(conFallo, esperas, __el("#dw-puertos").innerHTML);
    """)
    con_fallo, esperas, despues = r["avisos"]
    assert "40 de 78" in con_fallo and 'data-port-check="23"' in con_fallo and esperas == [4000]
    assert "No se pudo actualizar" in con_fallo and "No se pudo actualizar" not in despues


@con_node
def test_si_la_primera_carga_falla_se_dice_y_se_reintenta_salvo_que_no_exista(js):
    for estado, espera in ((500, [4000]), (404, [])):
        r = js(f"""
            __equipos({json.dumps([equipo(7)])});
            __respuestas["GET /api/devices/7/ports"] = {{ status: {estado}, body: {{ detail: "no va" }} }};
            state.drawerId = 7;
            await cargarPuertos(7);
            return {{ html: __el("#dw-puertos").innerHTML, esperas: __temporizadores.map((t) => t.ms) }};
        """)
        assert "no va" in r["html"] and r["esperas"] == espera


@con_node
def test_si_dejo_de_contestar_a_mitad_no_se_dice_que_no_hay_nada(js):
    h = abrir(js, revisada(level="completa", checked=71, complete=False))["html"]
    assert "Dejó de contestar a la mitad" in h and "Ninguno de los" not in h and "71" in h
    h = abrir(js, revisada(level="completa", checked=71, complete=False, ports=[TELNET]))["html"]
    assert "Dejó de contestar a la mitad" in h and "Puede haber más puertos abiertos" in h
    marcha = {**PARADA, "running": True, "total": 1, "current": [{"device_id": 7, "checked": 40, "total": 78}]}
    r = abrir(js, ficha(review=marcha), f"""
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(revisada(complete=False, review=PARADA))} }};
        await cargarPuertos(7);
    """)
    assert r["avisos"] == [["Equipo 7: dejó de contestar a la mitad, así que no se sabe todo lo que tiene abierto", "warn"]]


@con_node
def test_si_se_abre_otro_equipo_la_respuesta_vieja_no_pinta(js):
    r = js(f"""
        __equipos({json.dumps([equipo(7), equipo(8)])});
        __respuestas["GET /api/devices/7/ports"] = {{ body: {json.dumps(revisada(ports=[TELNET]))} }};
        state.drawerId = 7;
        const p = cargarPuertos(7);
        state.drawerId = 8;
        state.drawerPorts = {{ id: 8, error: "lo del 8" }};
        await p;
        return state.drawerPorts;
    """)
    assert r == {"id": 8, "error": "lo del 8"}


def test_la_explicacion_va_en_su_linea_y_el_numero_no_se_come_el_ancho():
    """Salia pegada al titulo («cifrarQuien esté…»), tambien en «Cómo lo sabemos». El número va encima de su puerta."""
    from tests.test_revision_panel import APP_JS, _regla_css
    assert "display:block" in _regla_css(".evidence .ev-v .sub")
    assert "grid-template-columns:76px minmax(0,1fr)" in _regla_css(".sg-pisos>li")
    assert '<ul class="sg-pisos">' in APP_JS
