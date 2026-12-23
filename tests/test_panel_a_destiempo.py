"""Lo que pasa a destiempo: pulsar dos veces, cambiar algo mientras se guarda y respuestas que llegan tarde o a medias.

Sale de la revisión de código del 22-dic-2026: cada caso reproduce un fallo que se vio y que no debe volver.
"""
import json

import pytest

from test_revision_panel import con_node, equipo, js  # noqa: F401
from test_vista_ajustes import CERRAR, ajustes, panel  # noqa: F401
from test_vista_casa import HOY, J, casa, movil, persona, revisar
from test_vista_seguridad import aparato, camaras, de_ficha, de_puerto, de_puertos, pintar, pulsa, seguridad

# Un servidor que ya atendió la petición, pero cuya respuesta no llega hasta que se suelta.
LENTA = """
    const cola = [], deVerdad = fetch;
    let retener = () => false;
    fetch = async (ruta, o) => {
      const r = await deVerdad(ruta, o);
      if (retener((o && o.method) || "GET", ruta)) await new Promise((ok) => cola.push(ok));
      return r;
    };
    const respira = async () => { for (let i = 0; i < 60; i++) await null; };
    const suelta = async () => { const f = cola.shift(); if (f) f(); await respira(); };
"""
# Un clic de verdad: pasa por el manejador de toda la página. `detail` es el número de clics seguidos en ese sitio.
CLIC = """
    let ahora = 1e12; Date.now = () => ahora;
    const clic = async (dataset, detail, ms = 1000) => {
      ahora += ms;
      const boton = { dataset, getAttribute: () => null };
      onGlobalClick({ detail, preventDefault() {}, stopPropagation() {}, target: { closest: (s) => (s === "[data-hacer]" ? boton : null) } });
      for (let i = 0; i < 60; i++) await null;
    };
"""


# --- Una pulsación, un equipo ------------------------------------------------- #
@con_node
def test_el_doble_clic_no_contesta_tambien_al_siguiente(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2), movil(3), movil(4)) + CLIC + """
        const casa_ = { hacer: "rev-responder", es: "casa" }, van = [];
        await clic(casa_, 1); await clic(casa_, 2, 120); van.push(parches().map((p) => p[0]));
        await clic(casa_, 1); van.push(parches().map((p) => p[0]));             // uno nuevo, un segundo después, sí vale
        await clic(casa_, 0, 30); await clic(casa_, 0, 300); await clic(casa_, 0, 300);   // Intro mantenido: ni al pasar el rato
        van.push(parches().map((p) => p[0])); return van;""")
    assert r == [[1], [1, 2], [1, 2]]


@con_node
def test_una_tecla_mantenida_contesta_una_sola_vez(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2), movil(3)) + """
        state.shortcutsEnabled = true;
        const tecla = async (repeat) => { onKeydown({ key: "1", repeat, preventDefault() {}, target: {} }); for (let i = 0; i < 60; i++) await null; };
        await tecla(false); await tecla(true); await tecla(true); const antes = parches().map((p) => p[0]);
        await tecla(false); return [antes, parches().map((p) => p[0])];""")
    assert r == [[1], [1, 2]]


@con_node
def test_el_segundo_clic_no_cae_en_el_boton_que_ocupo_su_sitio(js):  # noqa: F811
    """En una lista que se acorta, el botón de debajo sube justo donde se está pulsando."""
    r = js(CLIC + """
        const van = []; acciones["prueba"] = (el) => { van.push(el.dataset.clave); };
        await clic({ hacer: "prueba", clave: "a" }, 1); await clic({ hacer: "prueba", clave: "b" }, 2, 100); await clic({ hacer: "prueba", clave: "b" }, 3, 100);
        await clic({ hacer: "prueba", clave: "c" }, 1, 100);                    // otro sitio, aunque sea enseguida
        await clic({ hacer: "prueba", clave: "c" }, 2, 100);                    // el mismo botón dos veces: es lo que se quiso
        return van;""")
    assert r == ["a", "c", "c"]


@con_node
def test_los_botones_que_pasan_al_siguiente_solo_valen_una_vez(js):  # noqa: F811
    """El botón sigue siendo el mismo, pero lo que tiene delante ya no: el segundo clic contestaría por otro."""
    r = js(CLIC + """
        const van = {};
        for (const x of unaVez) { van[x] = [typeof acciones[x], 0]; acciones[x] = () => { van[x][1] += 1; }; await clic({ hacer: x }, 1); await clic({ hacer: x }, 2, 100); }
        return van;""")
    assert r == {x: ["function", 1] for x in ("casa-guardar", "casa-dar", "rev-responder", "rev-saltar", "rev-deshacer", "rev-seguir")}


# --- Revisar -------------------------------------------------------------------- #
@con_node
def test_el_error_de_un_equipo_no_se_queda_en_el_siguiente(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + """
        __respuestas["PATCH /api/devices/1"] = () => { throw new TypeError("Failed to fetch"); };     // se guardó y la respuesta se perdió
        rev.nombre = "El de Ana"; await responde("mio");
        const suyo = [revActual().id, html().includes("No se guardó"), rev.nombre];
        applyDevicesDelta({ changed: [{ ...state.byId.get(1), trust: "mio", needs_review: false }], removed: [] }); revLlega();
        return { suyo, despues: [revActual().id, html().includes("No se guardó"), html().includes("Volver a probar")] };""")
    assert r["suyo"] == [1, True, "El de Ana"], "mientras es el suyo, el error y lo escrito siguen"
    assert r["despues"] == [2, False, False], "«Volver a probar» marcaría a otro"


@con_node
def test_las_horas_con_la_pc_apagada_no_salen_en_linea(js):  # noqa: F811
    r = js("""
        const m = revMedianoche(1).getTime(), iso = (h) => new Date(m + h * 3600e3).toISOString();
        const l = { window_start: iso(0), known_from: iso(0), window_end: iso(30),
          segments: [{ from: iso(8), to: iso(26) }], unobserved: [{ from: iso(12), to: iso(20) }] };
        return revDias(l).map((d) => d.trozos.map((t) => [t.que, (t.a - m) / 3600e3, (t.b - m) / 3600e3]));""")
    assert r == [[["base", 0, 8], ["en", 8, 12], ["sin", 12, 20], ["en", 20, 24]], [["en", 24, 26], ["base", 26, 30]]]


@con_node
def test_lo_escrito_espera_en_su_equipo_al_ir_y_volver(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2), movil(3)) + """
        await responde("casa"); rev.nombre = "Tele del salón"; rev.dueno = "Luis";
        acciones["rev-atras"](); const uno = [revActual().id, rev.nombre];
        acciones["rev-saltar"](); const vuelve = [revActual().id, rev.nombre, rev.dueno];
        acciones["rev-saltar"](); acciones["rev-atras"](); const saltado = [revActual().id, rev.nombre];
        await responde("mio"); acciones["rev-atras"](); const guardado = [revActual().id, rev.nombre, rev.borrador.size];
        return { uno, vuelve, saltado, guardado, parche: parches().pop() };""")
    assert r["uno"] == [1, ""] and r["vuelve"] == [2, "Tele del salón", "Luis"] and r["saltado"] == [2, "Tele del salón"]
    assert r["parche"] == [2, {"trust": "mio", "custom_name": "Tele del salón", "owner": "Luis"}]
    assert r["guardado"] == [2, "Tele del salón", 0], "ya guardado, no queda borrador que lo pise"


@con_node
def test_revisar_los_saltados_espera_a_que_acabe_deshacer(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + LENTA + """
        acciones["rev-saltar"](); await responde("casa"); retener = (m) => m === "PATCH";
        const d = acciones["rev-deshacer"](); await respira(); acciones["rev-saltados"]();
        await suelta(); await d; return { cola: rev.cola, delante: revActual().id, guardando: rev.guardando };""")
    assert r == {"cola": [1, 2], "delante": 2, "guardando": ""}


# --- Ajustes: cambiar mientras se guarda ----------------------------------------- #
SERVIDOR = """
    let guardados = 0;
    __respuestas["PUT /api/settings"] = (ruta, o) => {
      const c = JSON.parse(o.body).changes, a = JSON.parse(JSON.stringify(aju.ajustes)); guardados += 1;
      a.settings.forEach((s) => { if (s.key in c) s.value = c[s.key]; });
      return { body: a };
    };
    retener = (m) => m === "PUT";
    const cambios = () => pedidas("PUT").map((p) => p[1].changes);
"""


@con_node
def test_un_numero_cambiado_mientras_se_guarda_el_anterior_tambien_se_guarda(panel):  # noqa: F811
    r = panel(LENTA + SERVIDOR + """
        void ajuConfirmar("down_grace", "61", true); await respira();
        void ajuConfirmar("down_grace", "95", true); await respira();
        await suelta(); const enMedio = [ajuFila("down_grace").value, aju.borrador.down_grace && aju.borrador.down_grace.texto];
        await suelta(); return { cambios: cambios(), enMedio, valor: ajuFila("down_grace").value, borrador: Object.keys(aju.borrador) };""")
    assert r["cambios"] == [{"down_grace": 61}, {"down_grace": 95}] and r["enMedio"] == [61, "95"]
    assert r["valor"] == 95 and r["borrador"] == []


@con_node
def test_volver_atras_mientras_se_guarda_se_manda(panel):  # noqa: F811
    """Se compara con lo que va de camino, no con lo que había: si no, tras reiniciar el móvil no entraría."""
    r = panel(LENTA + SERVIDOR + """
        const op = ajuFila("host"), era = op.value, otro = op.choices.map((x) => x.value).find((v) => v !== era);
        void ajuElegir("host", otro); await respira(); void ajuElegir("host", era); await respira();
        await suelta(); await suelta(); await suelta();
        return { cambios: cambios(), valor: ajuFila("host").value, era, otro };""")
    assert r["cambios"] == [{"host": r["otro"]}, {"host": r["era"]}] and r["valor"] == r["era"]


@con_node
def test_volver_al_numero_de_antes_mientras_se_guarda_tambien_se_manda(panel):  # noqa: F811
    r = panel(LENTA + SERVIDOR + """
        const era = ajuFila("down_grace").value;
        void ajuConfirmar("down_grace", "61", true); await respira(); void ajuConfirmar("down_grace", String(era), true); await respira();
        await suelta(); await suelta(); return { cambios: cambios(), valor: ajuFila("down_grace").value, era };""")
    assert r["era"] != 61
    assert r["cambios"] == [{"down_grace": 61}, {"down_grace": r["era"]}]
    assert r["valor"] == r["era"]


@con_node
def test_repetir_lo_que_ya_se_esta_guardando_no_lo_manda_dos_veces(panel):  # noqa: F811
    r = panel(LENTA + SERVIDOR + """
        void ajuConfirmar("down_grace", "61", true); await respira(); void ajuConfirmar("down_grace", "61", true); await respira();
        await suelta(); await suelta(); return { cambios: cambios(), borrador: Object.keys(aju.borrador) };""")
    assert r == {"cambios": [{"down_grace": 61}], "borrador": []}


@con_node
def test_el_error_de_lo_anterior_no_se_carga_a_lo_nuevo(panel):  # noqa: F811
    r = panel(LENTA + SERVIDOR + """
        const bien = __respuestas["PUT /api/settings"];
        __respuestas["PUT /api/settings"] = { status: 422, body: { detail: "Tiene que ser menor.", field: "down_grace" } };
        void ajuConfirmar("down_grace", "99999", true); await respira(); void ajuConfirmar("down_grace", "95", true); await respira();
        __respuestas["PUT /api/settings"] = bien;
        await suelta(); const limpio = !(aju.borrador.down_grace || {}).error; await suelta();
        return { limpio, valor: ajuFila("down_grace").value, borrador: Object.keys(aju.borrador) };""")
    assert r == {"limpio": True, "valor": 95, "borrador": []}


@con_node
def test_una_lectura_de_antes_de_guardar_no_pisa_lo_guardado(panel):  # noqa: F811
    r = panel(LENTA + SERVIDOR + """
        const viejo = JSON.parse(JSON.stringify(aju.ajustes)); __respuestas["GET /api/settings"] = { body: viejo };
        retener = (m, ruta) => m === "GET" && ruta === "/api/settings";
        const lee = AJU_LEER.ajustes(); await respira();
        await ajuConfirmar("down_grace", "61", true);
        await suelta(); await lee; return ajuFila("down_grace").value;""")
    assert r == 61


# --- Ajustes: cerrar y abrir ------------------------------------------------------ #
OTRA = """
    __respuestas["POST /api/restart"] = { body: { run_id: "aaaa", url: "http://192.168.1.10:9999/", same_address: false, wait_seconds: 180 } };
    const relojes = () => __temporizadores.filter((t) => String(t.fn).includes("ajuSondear")).length;
"""


@con_node
def test_con_otra_direccion_tambien_se_ve_si_no_llego_a_cerrarse(panel):  # noqa: F811
    r = panel(CERRAR + OTRA + """
        contesta("aaaa"); await acciones["aju-cerrar"](boton({}));
        ahora += 5000; await ajuSondear(); const espera = aju.cierre.fase, sigue = relojes();
        ahora += 181000; await ajuSondear();
        return { espera, sigue, final: aju.cierre.fase, texto: cierre() };""")
    assert r["espera"] == "otra" and r["sigue"] >= 2, "se sigue preguntando a la de siempre"
    assert r["final"] == "sigue" and "no se ha cerrado" in r["texto"] and "Volver a Ajustes" in r["texto"]


@con_node
def test_con_otra_direccion_y_cerrada_se_queda_el_enlace_y_se_deja_de_preguntar(panel):  # noqa: F811
    r = panel(CERRAR + OTRA + """
        contesta(null); await acciones["aju-cerrar"](boton({}));
        ahora += 181000; const antes = relojes(); await ajuSondear();
        return { fase: aju.cierre.fase, nuevos: relojes() - antes, html: $("#aju-cierre").innerHTML };""")
    assert r["fase"] == "otra" and r["nuevos"] == 0 and 'href="http://192.168.1.10:9999/"' in r["html"]


@con_node
def test_ya_la_abri_no_suma_relojes(panel):  # noqa: F811
    r = panel(CERRAR + """
        let puestos = 0, quitados = 0; const real = setTimeout;
        setTimeout = (fn, ms) => { if (ms === 5000) puestos += 1; real(fn, ms); return puestos; };
        clearTimeout = (id) => { if (id) quitados += 1; };
        contesta(null); aju.cierre = { fase: "tarda", desde: ahora - 999999, run: "aaaa", limite: 180000, url: "x" };
        for (let i = 0; i < 3; i++) await acciones["aju-probar-ya"](boton({}));
        return { puestos, vivos: puestos - quitados };""")
    assert r["puestos"] == 3 and r["vivos"] <= 1


@con_node
def test_al_salir_de_ajustes_se_vuelve_a_ver_que_no_hay_conexion(panel):  # noqa: F811
    r = panel(CERRAR + """
        const clase = () => document.body.classList.contains("aju-cerrando");
        state.view = "ajustes"; contesta(null); await acciones["aju-cerrar"](boton({})); const dentro = clase();
        state.view = "resumen"; vistas.ajustes.salir(); const fuera = clase();
        ahora += 1500; await ajuSondear(); const sigueFuera = clase();
        state.view = "ajustes"; vistas.ajustes.entrar(); return [dentro, fuera, sigueFuera, clase()];""")
    assert r == [True, False, False, True]


# --- Seguridad ---------------------------------------------------------------------- #
def _reabierta(js, visto):  # noqa: F811
    abierta = seguridad(camaras(1), {1: [23]})
    clave = abierta["groups"][0]["keys"][0]
    despues = json.loads(json.dumps(abierta))
    for g in despues["groups"]:
        g["seen_at"] = visto
        for d in g["devices"]:
            d["seen_at"] = visto
    r = pintar(js, abierta, antes=f"""
        const nada = {J(seguridad(camaras(1), {1: []}))}, despues = {J(despues)};
        __respuestas["POST /api/devices/1/ports/23/check"] = () => {{ __respuestas["GET /api/security"] = {{ body: nada }};
          return {{ body: {{ fixed: true, title: "El puerto 23 ya está cerrado", text: "", note: "", checked_at: "2026-12-22T20:00:00+00:00" }} }}; }};
        """, despues=pulsa("seg-comprobar", clave=clave) + """
        __avisos.push(["cerrado", __el("#seg-arreglar").innerHTML]);
        __respuestas["GET /api/security"] = { body: despues }; await segCargar();""")
    return [a[1] for a in r["avisos"] if a[0] == "cerrado"][0], r["arreglar"]


@con_node
def test_un_puerto_que_se_vuelve_a_abrir_deja_de_decir_cerrado(js):  # noqa: F811
    cerrado, luego = _reabierta(js, "2026-12-22T21:00:00+00:00")
    assert "ya está cerrado" in cerrado
    assert "ya está cerrado" not in luego and "compruébalo" in luego, "vuelve con sus botones"


@con_node
def test_una_lista_de_antes_de_comprobar_no_borra_la_respuesta(js):  # noqa: F811
    _, luego = _reabierta(js, "2026-12-22T19:00:00+00:00")
    assert "ya está cerrado" in luego


@con_node
def test_en_la_ficha_tambien_manda_lo_mas_nuevo(js):  # noqa: F811
    r = de_ficha(js, de_puertos(ports=[{**de_puerto(23, "alta"), "last_open": "2026-12-22T21:00:00+00:00"}]), """
        const con = (cuando) => segEstado.ficha.set(23, { fixed: true, title: "Cerrado", checked_at: cuando });
        con("2026-12-22T20:00:00+00:00"); await cargarPuertos(state.drawerId); const vieja = segEstado.ficha.has(23);
        con("2026-12-22T22:00:00+00:00"); await cargarPuertos(state.drawerId);
        __avisos.push(["ficha", JSON.stringify([vieja, segEstado.ficha.has(23)])]);""")
    assert '[false,true]' in json.dumps(r).replace("\\", "").replace(" ", "")


@con_node
def test_revisar_los_puertos_de_un_equipo_olvida_solo_lo_que_se_le_contesto_a_el(js):  # noqa: F811
    r = js("""
        __respuestas["POST /api/ports/review"] = { body: { running: true } };
        const pon = (clave, id) => segEstado.respuestas.set(clave, { equipo: { device_id: id }, r: { fixed: true } });
        pon("a", 5); pon("b", 6); await revisarPuertos(5); return [...segEstado.respuestas.keys()];""")
    assert r == ["b"]


# --- Lo que es de otra red ------------------------------------------------------------ #
def _lejos(n, cuales):
    r = seguridad(camaras(n), {i: [554] for i in range(1, n + 1)}, otra_red=set(cuales))
    assert sum(d["other_network"] for g in r["groups"] for d in g["devices"]) == len(cuales)
    return r


@con_node
@pytest.mark.parametrize("n, cuales, dice", [
    (1, [1], "Es de otra red: conecta esta PC a esa red"), (3, [1, 2, 3], "Están en otra red: conecta esta PC a esa red"),
    (3, [2], "1 de los 3 está en otra red"), (3, [], None)])
def test_si_esta_en_otra_red_se_dice_antes_de_los_pasos(js, n, cuales, dice):  # noqa: F811
    html = pintar(js, _lejos(n, cuales))["arreglar"]
    if dice is None:
        assert "otra red" not in html
        return
    assert dice in html and html.index(dice) < html.index("Qué hacer:")
    assert html.count("En otra red") == (len(cuales) if len(cuales) < n else 0), "en cada uno, solo si no son todos"


@con_node
def test_en_puertos_sin_conexion_solo_de_quien_se_sabe(js):  # noqa: F811
    lejos = {"online": False, "can_review": False, "why_not": "Es de otra red.", "why_not_code": "otra_red"}
    fuera = {"online": False, "can_review": False, "why_not": "Está sin conexión: puede estar apagado, dormido o fuera de casa.",
             "why_not_code": "sin_conexion"}
    r = pintar(js, puertos=de_puertos(devices=[aparato(1, reviewed_at=None, **lejos), aparato(2, **lejos), aparato(3, **fuera)]),
               modo="puertos")["puertos"]
    assert r.count("Es de otra red.") == 2 and r.count("Ahora sin conexión") == 1


@con_node
def test_si_sigue_abierto_no_se_repiten_los_pasos_ya_probados(js):  # noqa: F811
    red = seguridad(camaras(1), {1: [23]})
    r = pintar(js, red, antes="""
        __respuestas["POST /api/devices/1/ports/23/check"] = { body: { fixed: false, title: "Sigue abierto", text: "El puerto 23 sigue abierto.",
          note: "Si no aparece, actualiza su programa interno.", checked_at: "2026-12-22T20:00:00+00:00" } };
        """, despues=pulsa("seg-comprobar", clave=red["groups"][0]["keys"][0]))["arreglar"]
    assert r.count("Qué hacer:") == 1 and "<b>Qué hacer:</b> Si no aparece, actualiza" in r and "<ol" not in r


# --- Deshacer un lote ------------------------------------------------------------------- #
def _lote(js, falla):  # noqa: F811
    """Tres equipos pasan a ser de Marta y se deshace; `falla` decide qué contesta el servidor a cada parte."""
    lista = [equipo(1, owner="Ana"), equipo(2, owner="Luis"), equipo(3)]
    return js(f"""
        state.view = "dispositivos"; __equipos({J(lista)}); state.selection = new Set([1, 2, 3]); dialogo = async () => "Marta";
        const servidor = new Map([[1, "Ana"], [2, "Luis"], [3, ""]]); let n = 0, roto = true;
        for (const x of ["rules", "alerts"]) __respuestas[`GET /api/${{x}}`] = {{ body: [] }};
        __respuestas["GET /api/devices"] = () => ({{ body: {J(lista)}.map((d) => ({{ ...d, owner: servidor.get(d.id) || null }})) }});
        __respuestas["POST /api/devices/bulk"] = (ruta, o) => {{
          const c = JSON.parse(o.body); n += 1;
          const mal = n > 1 && roto ? ({falla})(c) : null;
          if (mal && mal.status) return mal;
          const no = mal || [], si = c.device_ids.filter((id) => !no.includes(id));
          const previous = si.map((id) => ({{ device_id: id, owner: servidor.get(id) || null }}));
          si.forEach((id) => servidor.set(id, c.owner));
          return {{ body: {{ succeeded: si, failed: no.map((id) => ({{ device_id: id, reason: "La base está ocupada." }})), previous, message: "Hecho" }} }};
        }};
        await runBulk("owner"); const a = __avisos.length;
        await ejecutarDeshacer();
        const mal = {{ avisos: __avisos.slice(a), ofrece: deshacer ? __el("#undo-text").textContent : null, panel: state.devices.map((d) => d.owner || "") }};
        roto = false; await ejecutarDeshacer();
        return {{ mal, final: [...servidor.values()], ultimo: __avisos[__avisos.length - 1], queda: !!deshacer }};
    """)


@con_node
def test_deshacer_a_medias_dice_en_cuantos_y_ofrece_el_resto(js):  # noqa: F811
    r = _lote(js, '(c) => (c.owner === "Luis" ? { status: 500, body: { detail: "La base está ocupada." } } : null)')
    assert r["mal"]["avisos"] == [["Deshecho en 2 de 3 equipos: La base está ocupada.", "bad"]]
    assert r["mal"]["ofrece"] == "1 equipo sin deshacer" and r["mal"]["panel"] == ["Ana", "Marta", ""], "lo que se ve es lo que hay"
    assert r["final"] == ["Ana", "Luis", ""] and r["ultimo"] == ["Acción deshecha", "good"] and not r["queda"]


@con_node
def test_un_200_con_todos_en_failed_no_es_deshecho(js):  # noqa: F811
    r = _lote(js, "(c) => c.device_ids")
    assert r["mal"]["avisos"] == [["No se pudo deshacer: La base está ocupada.", "bad"]] and r["mal"]["ofrece"] == "3 equipos sin deshacer"
    assert r["final"] == ["Ana", "Luis", ""]


# --- En casa, Internet y portada ---------------------------------------------------------- #
@con_node
def test_dos_avisos_seguidos_y_falla_el_primero(js):  # noqa: F811
    r = js(HOY + LENTA + f"""
        portada.gente = {J(casa([persona("Ana"), persona("Luis")]))}; state.view = "casa";
        let guardado = [], n = 0;
        __respuestas["PUT /api/preferences"] = (ruta, o) => {{ n += 1; if (n === 1) return {{ status: 500, body: {{ detail: "Ocupada." }} }};
          guardado = JSON.parse(o.body).changes.notify_people; return {{ body: {{}} }}; }};
        retener = (m) => m === "PUT"; const pulsa = (de) => acciones["casa-avisar"]({{ dataset: {{ de }} }});
        const a = pulsa("Ana"), b = pulsa("Luis"); await respira();
        await suelta(); await suelta(); await a; await b;
        return {{ guardado, panel: portada.gente.notify, avisos: __avisos }};""")
    assert r["guardado"] == r["panel"] == ["Luis"], "lo que se ve es lo que quedó guardado"
    assert r["avisos"] == [["No se guardó el aviso de Ana: Ocupada.", "bad"]]


@con_node
def test_quien_esta_en_casa_se_queda_con_la_respuesta_mas_nueva(js):  # noqa: F811
    r = js(LENTA + f"""
        let n = 0; __respuestas["GET /api/people"] = () => {{ n += 1; return {{ body: {{ ...{J(casa([]))}, notify: [String(n)] }} }}; }};
        __respuestas["GET /api/digest"] = () => {{ n += 1; return {{ body: {{ label: "hoy", lines: [], n }} }}; }};
        retener = () => true; state.view = "ajustes";
        const van = []; for (const [f, ve] of [[cargarGente, () => portada.gente.notify], [cargarHoy, () => portada.hoy.n]]) {{
          n = 0; const uno = f(); await respira(); const dos = f(); await respira();
          cola.reverse(); await suelta(); await suelta(); await uno; await dos; van.push(ve());
        }}
        return van;""")
    assert r == [["2"], 2]


@con_node
def test_si_la_prueba_es_de_otro_y_no_se_ve_no_se_queda_midiendo(js):  # noqa: F811
    r = js("""
        state.view = "internet"; __respuestas["POST /api/internet/speedtest"] = { status: 409, body: { detail: "Ya hay una prueba" } };
        await inetMedirVel(); const midiendo = !!inet.fase, html = __el("#inet-vel").innerHTML; await inetMedirVel();
        return { midiendo, html, posts: __peticiones.filter((p) => p.metodo === "POST").length };""")
    assert r["midiendo"] is False and "Hay otra prueba en marcha" in r["html"] and r["posts"] == 2, "y se puede volver a probar"


@con_node
@pytest.mark.parametrize("pct, nota", [(9, "solo se miró el 9 % del tiempo"), (0, "sin mirar la red"), (97, None), (None, None)])
def test_cero_nuevos_dice_cuanto_se_miro(js, pct, nota):  # noqa: F811
    r = js(f"""state.overview = {{ looked_24h_pct: {J(pct)} }}; __equipos({J([equipo(1)])}); renderCifras([], []);
        return __el("#kpis").innerHTML.split("Nuevos en 24 h")[1].split("</button>")[0];""")
    assert (nota in r) if nota else "<small>" not in r


@con_node
def test_el_resumen_que_no_se_pudo_leer_dice_por_que_y_deja_repetir(js):  # noqa: F811
    r = js("""portada.hoy = null; renderHoy(); return __el("#hoy").innerHTML;""")
    assert "No se pudo leer el resumen" in r
    assert "La aplicación no contestó." in r
    assert "Volver a probar" in r


@con_node
def test_quien_no_se_ha_revisado_esta_por_revisar(js):  # noqa: F811
    """La misma palabra que en la ficha y en «Revisar»: «Sin revisar» es de los puertos."""
    r = js(f"""return [{J(equipo(1))}, {{ ...{J(equipo(2))}, is_random_mac: true }}, {{ ...{J(equipo(3))}, owner: "Ana" }}]
        .map((d) => deQuien({{ ...d, connected_since: null, trust: null }}));""")
    assert r == ["Por revisar", "Dirección cambiante", "Ana"]


@con_node
def test_el_router_que_no_contesta_se_dibuja_apagado_en_la_ficha(js):  # noqa: F811
    r = js(f"""
        const capa = (layer, state) => ({{ layer, state, label: layer, short: "" }});
        const con = (tramo, estado) => ficHilo([capa("pc", "neutro"), capa("router", estado), capa("equipo", "nd")], [tramo, "nd"], {J(equipo(1))});
        return [con("roto", "mal"), con("ok", "ok")].map((h) => (h.match(/fic-apagado/g) || []).length);""")
    assert r == [1, 0]


@con_node
def test_un_fallo_sin_explicar_se_dice_en_espanol(js):  # noqa: F811
    r = js("""
        const con = async (json) => { fetch = async () => ({ ok: false, status: 500, statusText: "Internal Server Error", headers: { get: () => null }, json });
          try { await api("/api/x"); } catch (e) { return [e.message, e.status]; } };
        return [await con(async () => { throw new SyntaxError("no es JSON"); }), await con(async () => ({ detail: "La base está ocupada." }))];""")
    assert r == [["La aplicación tuvo un fallo al hacerlo. Vuelve a probar.", 500], ["La base está ocupada.", 500]]


@con_node
def test_sin_router_internet_no_sale_en_rojo(js):  # noqa: F811
    r = js("""
        const con = (status) => { state.internet = { enabled: true, status, title: "x", explanation: "", action: "", layers: [] }; const c = cifraInternet(); return c && [c[0], c[2]]; };
        return [con("router"), con("sin_red"), con("proveedor")];""")
    assert r == [["No se sabe", "nose"], ["No se sabe", "nose"], ["No hay", "mal"]]
