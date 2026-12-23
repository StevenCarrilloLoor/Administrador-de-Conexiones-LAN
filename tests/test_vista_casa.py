"""En casa, resumen del día, Revisar uno tras otro y marcar varios (lienzo aprobado el 22-dic-2026).

Se ejecuta el panel real en Node (arnés de test_revision_panel): qué se pinta en cada estado, qué
petición sale al pulsar y qué pasa cuando esa petición falla. Las medidas y los colores se miran en
capturas, no aquí.
"""
from __future__ import annotations

import json
import re

import pytest

from panel import CSS, INDEX, PANEL
from test_revision_panel import con_node, equipo, js  # noqa: F401

J = json.dumps
# Horas de hoy en la zona de quien mira: así ninguna prueba depende de la hora ni del huso del PC.
HOY = "const hoy = (h, m = 0, dias = 0) => { const d = new Date(); d.setDate(d.getDate() - dias); d.setHours(h, m, 0, 0); return d.toISOString(); };"
RESUMEN = {"day": "2026-12-22", "label": "hoy", "until": "2026-12-22T19:32:00+00:00", "first_look": None,
           "send": {"enabled": False, "time": "21:00", "next": None},
           "lines": [{"key": "a", "level": "bad", "text": "Alguien se hizo pasar por el router."}, {"key": "b", "level": "warn", "text": "Internet se cortó 2 veces."},
                     {"key": "c", "level": "info", "text": "3 equipos <b>nuevos</b>."}, {"key": "d", "level": "ok", "text": "Sin cortes."}, {"key": "e", "level": "none", "text": "De un rato no se sabe."}]}


def persona(nombre, estado="en_casa", **campos) -> dict:
    movil = {"id": campos.pop("movil", 1), "name": f"Teléfono de {nombre}", "online": estado == "en_casa"}
    return {"name": nombre, "state": estado, "since": None, "exact": True, "last_seen": None, "reason": None, "devices": [], "phones": [movil], **campos}


def casa(gente, **campos) -> dict:
    return {"people": gente, "notify": [], "watching": {"text": None}, "note": "Esperamos 15 minutos.", "candidates": [], **campos}


def movil(id_, **campos) -> dict:
    return equipo(id_, **{"detected_type": "Móvil", "owner": None, "trust": None, "custom_name": None, "needs_review": True,
                          "first_seen": "2026-10-01T18:00:00+00:00", **campos})


def texto(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


# --- En casa: quién está ---------------------------------------------------- #
@con_node
def test_cada_persona_dice_donde_esta_y_desde_cuando(js):  # noqa: F811
    gente = [persona("Ana"), persona("Eva", exact=False), persona("Luis", "fuera"), persona("Leo", "fuera", exact=False),
             persona("<b>Mar</b>", None, reason="Ningún móvil ni reloj está a su nombre.", phones=[])]
    r = js(f"""{HOY}
        const datos = {J(casa(gente))};
        [hoy(18, 42), hoy(17, 5), hoy(7, 55), hoy(22, 48, 1)].forEach((h, i) => {{ datos.people[i].since = h; }});
        portada.gente = datos; casa.ancho = 2000; casaPintarEscena();
        return __el("#casa-escena").innerHTML;
    """)
    t = texto(r)
    assert "Ana En casa desde las 18:42" in t and "Eva En casa, al menos desde las 17:05" in t
    assert "Luis Fuera desde las 07:55" in t
    # Se fue con la app cerrada: no consta cuándo, solo cuándo se le vio, y de otro día se dice el día.
    assert "Leo Fuera. Se le vio a las 22:48 ayer" in t
    assert "Ningún móvil ni reloj está a su nombre." in t
    assert "<b>Mar</b>" not in r and "&lt;b&gt;Mar&lt;/b&gt;" in r
    # El estado no va solo en el color: cada zona lleva su palabra y su dibujo.
    assert "No se sabe" in t and r.count("casa-fg nose") == 1 and r.count("casa-fg fuera") == 2


@con_node
@pytest.mark.parametrize("estados, titulo", [
    ("c", "Ana está en casa"), ("ccf", "Ana y Luis están en casa"), ("cccc", "4 personas en casa"), ("ff", "No hay nadie en casa"),
    ("fn", "Nadie en casa, que se sepa"), ("nn", "No se sabe quién está en casa"),
])
def test_el_titulo_no_dice_nadie_si_hay_alguien_de_quien_no_se_sabe(js, estados, titulo):  # noqa: F811
    que = {"c": "en_casa", "f": "fuera", "n": None}
    gente = [persona(n, que[e]) for n, e in zip(["Ana", "Luis", "Eva", "Leo"], estados)]
    assert js(f"return casaTitulo({J(gente)});") == titulo


@con_node
def test_con_mucha_gente_se_aprieta_y_no_falta_nadie(js):  # noqa: F811
    gente = [persona(f"Persona {i}", ["en_casa", "fuera", None][i % 3]) for i in range(40)]
    r = js(f"""
        portada.gente = {J(casa(gente))};
        const ver = (ancho) => {{ casa.ancho = ancho; casaPintarEscena(); return [__el("#casa-escena").className, __el("#casa-escena").innerHTML]; }};
        return [ver(992), ver(343)];
    """)
    for clase, html in r:
        assert "denso" in clase.split() and html.count("data-sitio=") == 40
    assert "mov" not in r[0][0].split() and "mov" in r[1][0].split()


@con_node
def test_leer_fallar_y_fallar_despues_son_tres_cosas(js):  # noqa: F811
    r = js(f"""
        __equipos([{J(movil(1))}]);
        const ver = () => {{ casaPintarEscena(); return __el("#casa-escena").innerHTML; }}, out = [ver()];
        await cargarGente(); out.push(ver());
        __respuestas["GET /api/people"] = {{ body: {J(casa([persona("Ana")]))} }}; await cargarGente(); out.push(ver());
        delete __respuestas["GET /api/people"]; await cargarGente(); out.push(ver());
        return out;
    """)
    assert "Leyendo quién está en casa" in r[0]
    assert "No se sabe quién está en casa" in r[1] and 'data-hacer="casa-releer"' in r[1]
    assert "Ana está en casa" in r[2] and "No se pudo actualizar" not in r[2]
    # Lo que ya se sabía sigue ahí, con su hora.
    assert "Ana está en casa" in r[3] and re.search(r"No se pudo actualizar\. Esto es de las \d\d:\d\d", r[3])


# --- En casa: poner el primer dueño ------------------------------------------ #
@con_node
def test_sin_duenos_se_pregunta_por_un_movil_de_verdad_y_se_guarda(js):  # noqa: F811
    r = js(f"""
        __equipos([{J(movil(1, display_name="Teléfono <i>.58</i>"))}, {J(movil(2, online=False))}]);
        portada.gente = {J(casa([], candidates=[1, 2]))}; state.view = "casa"; casaPintar();
        const antes = __el("#casa-escena").innerHTML;
        await acciones["casa-guardar"]();
        const vacio = [casa.error, __peticiones.length];
        casa.texto = "  Ana ";
        await acciones["casa-guardar"]();
        const fallo = [casa.error, casa.texto, __el("#casa-escena").innerHTML];
        __respuestas["PATCH /api/devices/1"] = {{ body: {J(movil(1, owner=None))} }};
        await acciones["casa-guardar"]();
        return {{ antes, vacio, fallo, pet: __peticiones.filter((p) => p.metodo === "PATCH"), error: casa.error, texto: casa.texto }};
    """)
    assert "¿De quién es este móvil?" in r["antes"] and "Todavía ningún equipo tiene dueño." in r["antes"]
    assert "<i>.58</i>" not in r["antes"] and "&lt;i&gt;.58" in r["antes"]
    assert "Escribe el nombre" in r["vacio"][0] and r["vacio"][1] == 0, "sin nombre no se pide nada"
    # Falló: se dice y lo escrito no se pierde.
    assert r["fallo"][0].startswith("No se guardó") and r["fallo"][1] == "  Ana " and 'role="alert"' in r["fallo"][2]
    assert r["pet"] == [{"metodo": "PATCH", "ruta": "/api/devices/1", "cuerpo": {"owner": "Ana"}}] * 2
    assert r["error"] == "" and r["texto"] == ""


@con_node
def test_no_lo_se_pasa_al_siguiente_movil_y_vuelve_al_primero(js):  # noqa: F811
    r = js(f"""
        __equipos([{J(movil(1))}, {J(movil(2))}]);
        portada.gente = {J(casa([], candidates=[1, 2]))}; casaPintar(); const va = [casa.turno];
        acciones["casa-otro"](); va.push(casa.turno); acciones["casa-otro"](); va.push(casa.turno);
        portada.gente = {J(casa([], candidates=[1]))}; casaPintar();
        return {{ va, uno: __el("#casa-escena").innerHTML, voz: __el("#voz").textContent }};
    """)
    assert r["va"] == [1, 2, 1] and "casa-otro" not in r["uno"], "con un solo móvil no hay otro al que pasar"
    assert "¿De quién es" in r["voz"]


@con_node
def test_un_movil_de_nombre_largo_tiene_sitio_bajo_el_dibujo(js):  # noqa: F811
    r = js(f"""
        portada.gente = {J(casa([], candidates=[1]))};
        return ["Teléfono · .58", "Cámara de la entrada · .74"].map((n) => {{ __equipos([{{ ...{J(movil(1))}, display_name: n }}]); casaPintarEscena(); return __el("#casa-escena").className; }});
    """)
    assert "nombres-largos" not in r[0] and "nombres-largos" in r[1], "en dos líneas, el estado se salía por abajo"


@con_node
def test_sin_ningun_movil_visto_se_dice_y_no_se_pregunta(js):  # noqa: F811
    r = js(f'__equipos([{J(equipo(1))}]); portada.gente = {J(casa([]))}; casaPintar(); return __el("#casa-escena").innerHTML;')
    assert "Todavía no se ha visto ningún móvil sin dueño." in r and "<form" not in r


# --- En casa: avisos --------------------------------------------------------- #
@con_node
def test_avisar_de_alguien_guarda_la_lista_y_si_falla_vuelve_atras(js):  # noqa: F811
    r = js(f"""
        portada.gente = {J(casa([persona("Ana"), persona("Luis")], notify=["Luis"]))}; casaPintarAvisos();
        const boton = {{ dataset: {{ de: "Ana" }} }}, html = () => __el("#casa-avisos").innerHTML;
        const antes = html();
        __respuestas["PUT /api/preferences"] = {{ body: {{}} }};
        await acciones["casa-avisar"](boton); const bien = [...portada.gente.notify], tras = html();
        __respuestas["PUT /api/preferences"] = {{ status: 503, body: {{ detail: "La base está ocupada." }} }};
        await acciones["casa-avisar"](boton);
        return {{ antes, bien, tras, mal: portada.gente.notify, pet: __peticiones.map((p) => p.cuerpo), avisos: __avisos }};
    """)
    assert r["antes"].count('role="switch"') == 2 and "No avisa" in r["antes"]
    assert r["pet"] == [{"changes": {"notify_people": ["Luis", "Ana"]}}, {"changes": {"notify_people": ["Luis"]}}]
    assert r["bien"] == ["Luis", "Ana"] and r["tras"].count('aria-checked="true"') == 2
    assert sorted(r["mal"]) == ["Ana", "Luis"], "no se guardó: el interruptor vuelve a decir la verdad"
    assert r["avisos"] == [["No se guardó el aviso de Ana: La base está ocupada.", "bad"]]


@con_node
def test_encendido_sin_ningun_canal_se_dice_que_no_llegaria(js):  # noqa: F811
    r = js(f"""
        portada.gente = {J(casa([persona("Ana")], notify=["Ana"]))};
        return [true, false].map((hay) => {{ state.hayAvisos = hay; casaPintarAvisos(); return __el("#casa-avisos").innerHTML; }});
    """)
    assert "Todavía no hay por dónde avisarte" not in r[0] and "Todavía no hay por dónde avisarte" in r[1]


@con_node
def test_a_quien_no_tiene_movil_se_le_elige_uno(js):  # noqa: F811
    r = js(f"""
        __equipos([{J(movil(7, display_name="Móvil .7"))}]);
        portada.gente = {J(casa([persona("Marta", None, phones=[], reason="Ningún móvil.")], candidates=[7]))}; casaPintarAvisos();
        const cerrado = __el("#casa-avisos").innerHTML;
        acciones["casa-elegir"]({{ dataset: {{ de: "Marta" }} }}); const abierto = __el("#casa-avisos").innerHTML;
        __respuestas["PATCH /api/devices/7"] = {{ body: {J(movil(7))} }};
        await acciones["casa-dar"]({{ dataset: {{ id: "7", de: "Marta" }} }});
        return {{ cerrado, abierto, pet: __peticiones[0], elige: casa.elige }};
    """)
    assert "Elegir su móvil" in r["cerrado"] and "role=\"switch\"" not in r["cerrado"]
    assert "¿Cuál es el móvil de Marta?" in r["abierto"] and "Móvil .7" in r["abierto"]
    assert r["pet"] == {"metodo": "PATCH", "ruta": "/api/devices/7", "cuerpo": {"owner": "Marta"}} and r["elige"] is None


# --- Resumen del día --------------------------------------------------------- #
@con_node
def test_en_el_resumen_solo_el_icono_lleva_color(js):  # noqa: F811
    r = js(f"""
        portada.hoy = {J(RESUMEN)}; renderHoy(); casaPintarHoy();
        return [__el("#hoy").innerHTML, __el("#casa-hoy").innerHTML];
    """)
    for html in r:
        assert "<b>nuevos</b>" not in html and "&lt;b&gt;nuevos" in html
        for nivel in ("bad", "warn", "info", "ok", "none"):
            assert re.search(rf'<span class="n-{nivel}"><svg[^>]*><use[^>]*/></svg></span>', html), "el color envuelve al icono y a nada más"
        assert not re.search(r'<li class="[^"]*n-', html)
        # Lo que dice el color, también con palabras.
        assert all(f">{p}: </span>" in html for p in ("Grave", "Aviso", "Para saber", "Bien", "No se sabe"))


@con_node
def test_recibirlo_cada_noche_se_guarda_y_la_portada_dice_la_hora(js):  # noqa: F811
    r = js(f"""
        portada.hoy = {J(RESUMEN)}; renderHoy(); casaPintarHoy(); const apagado = [__el("#hoy-noche").textContent, __el("#casa-hoy").innerHTML];
        const listo = {J({**RESUMEN, "send": {"enabled": True, "time": "21:00", "next": "2026-12-23T02:00:00+00:00"}})};
        __respuestas["PUT /api/preferences"] = {{ body: {{}} }}; __respuestas["GET /api/digest"] = {{ body: listo }};
        await acciones["casa-noche"](); renderHoy(); const encendido = [__el("#hoy-noche").textContent, __el("#casa-hoy").innerHTML];
        __respuestas["PUT /api/preferences"] = {{ status: 500, body: {{ detail: "Roto." }} }};
        await acciones["casa-noche"]();
        return {{ apagado, encendido, sigue: portada.hoy.send.enabled, pet: __peticiones.filter((p) => p.metodo === "PUT").map((p) => p.cuerpo), avisos: __avisos }};
    """)
    assert r["apagado"][0] == "Recibirlo cada noche" and "Llega como un aviso" in r["apagado"][1]
    assert r["encendido"][0] == "Cada noche, a las 21:00" and "El próximo llega" in r["encendido"][1]
    assert r["pet"] == [{"changes": {"daily_digest": True}}, {"changes": {"daily_digest": False}}]
    assert r["sigue"] is True and r["avisos"][-1] == ["No se guardó: Roto.", "bad"]


@con_node
def test_la_hora_del_resumen_se_guarda_y_dice_que_corregir(js):  # noqa: F811
    r = js(f"""
        portada.hoy = {J(RESUMEN)};
        await casaCambiarHora(""); const vacia = [casa.horaError, __peticiones.length];
        __respuestas["PUT /api/preferences"] = {{ status: 422, body: {{ detail: "La hora va de 00:00 a 23:59.", field: "daily_digest_time" }} }};
        await casaCambiarHora("20:15"); const mal = __el("#casa-hoy").innerHTML;
        __respuestas["PUT /api/preferences"] = {{ body: {{}} }}; __respuestas["GET /api/digest"] = {{ body: {J(RESUMEN)} }};
        await casaCambiarHora("20:15");
        return {{ vacia, mal, pet: __peticiones.find((p) => p.metodo === "PUT").cuerpo, error: casa.horaError, voz: __el("#voz").textContent }};
    """)
    assert "Escribe una hora" in r["vacia"][0] and r["vacia"][1] == 0
    assert "La hora va de 00:00 a 23:59." in r["mal"] and 'value="20:15"' in r["mal"], "lo que se puso sigue ahí para corregirlo"
    assert r["pet"] == {"changes": {"daily_digest_time": "20:15"}} and r["error"] == "" and "20:15" in r["voz"]


@con_node
def test_si_falla_el_resumen_se_puede_volver_a_probar(js):  # noqa: F811
    r = js("""await cargarHoy(); renderHoy(); casaPintarHoy(); return [__el("#hoy").innerHTML, __el("#casa-hoy").innerHTML];""")
    for html in r:
        assert "No se pudo leer el resumen" in html and 'data-que="hoy"' in html


# --- Una sola cuenta de «por revisar» ---------------------------------------- #
@con_node
def test_portada_filtro_y_revisar_cuentan_lo_que_dice_el_servidor(js):  # noqa: F811
    lista = [movil(1), movil(2, last_seen="2020-01-01T00:00:00+00:00", online=False), {**movil(3), "needs_review": False}, {**movil(4), "needs_review": False, "trust": "casa"}]
    r = js(f"""
        state.view = "resumen"; __equipos({J(lista)}); state.view = "revisar"; revLlega();
        return {{ filtro: __el("#seg-n-revisar").textContent, portada: asuntosPendientes({{ vigiladosCaidos: [], vigiladosSinVer: [], unread: [] }}).find((a) => a.fichas), cola: rev.cola }};
    """)
    # El 3 está en línea y sin marcar, y el 2 es de hace años: aquí no se discute, manda needs_review.
    assert r["filtro"] == 2 and r["portada"]["title"].startswith("2 equipos") and r["cola"] == [1, 2]
    assert [a["go"] for a in r["portada"]["actions"]] == ["view:revisar", "seg:revisar"]


# --- Revisar uno tras otro ---------------------------------------------------- #
def revisar(*lista) -> str:
    """El principio de cada caso: la vista abierta con esos equipos y un servidor que devuelve la fila cambiada."""
    return HOY + f"""
        __equipos({J(list(lista))}); state.view = "revisar"; revLlega();
        const html = () => __el("#rev").innerHTML, el = (es) => ({{ dataset: {{ es }} }}), responde = (v) => acciones["rev-responder"](el(v));
        const pone = () => {{ for (const d of {J(list(lista))}) {{
          __respuestas[`PATCH /api/devices/${{d.id}}`] = (ruta, o) => {{ const c = JSON.parse(o.body); return {{ body: {{ ...c, needs_review: !c.trust && c.trust !== undefined }} }}; }}; }} }};
        const parches = () => __peticiones.filter((p) => p.metodo === "PATCH").map((p) => [Number(p.ruta.split("/").pop()), p.cuerpo]);
        pone();
    """


@con_node
def test_las_pistas_de_un_equipo_se_dicen_como_son(js):  # noqa: F811
    r = js(revisar(
        movil(1, display_name="Samsung · <b>.63</b>", vendor_short="Samsung", identity_summary="Creemos que es un móvil Android: lo dice al conectarse."),
        movil(2, display_name="Teléfono · .58", is_random_mac=True, vendor_short="MAC aleatoria", identity_summary="Podría ser un móvil: no hay nada que lo confirme."),
        {**equipo(3, display_name="Sin identificar · .57"), "needs_review": True, "is_random_mac": True, "next_step": "¿Será de casa? Apaga el Wi‑Fi."},
    ) + """
        const uno = html(); acciones["rev-saltar"](); const dos = html(); acciones["rev-saltar"](); return [uno, dos, html()];""")
    assert "<h2" in r[0] and ">Móvil Samsung</h2>" in r[0] and "<b>.63</b>" not in r[0] and "&lt;b&gt;.63" in r[0]
    assert "1</b> de 3" in r[0] and "Teléfono · .58" in r[0], "dice cuál viene después"
    # Una conjetura se titula como conjetura; un equipo que no dice nada, «Sin identificar».
    assert ">Podría ser un móvil</h2>" in r[1] and "No hay nada que lo confirme." in r[1]
    assert ">Sin identificar</h2>" in r[2] and "¿Será de casa?" in r[2] and "Es el último" in r[2]
    assert not any("MAC privada" in h or "MAC aleatoria" in h for h in r)


@con_node
def test_responder_guarda_solo_lo_que_cambia_y_pasa_al_siguiente(js):  # noqa: F811
    r = js(revisar({**movil(1), "custom_name": "Tele"}, movil(2)) + """
        const antes = rev.nombre;
        await responde("casa"); const tras = [rev.pos, html()];
        rev.nombre = " Portátil "; rev.dueno = "Ana";
        await responde("mio");
        return { antes, tras, parches: parches(), fin: html(), voz: __el("#voz").textContent };""")
    assert r["antes"] == "Tele", "el nombre que ya tenía sale puesto"
    assert r["parches"] == [[1, {"trust": "casa"}], [2, {"trust": "mio", "custom_name": "Portátil", "owner": "Ana"}]]
    assert r["tras"][0] == 1 and "2</b> de 2" in r["tras"][1] and "marcado de casa: Equipo 1" in texto(r["tras"][1])
    assert "Los 2 equipos, revisados" in r["fin"] and "No queda ninguno por revisar." in r["fin"]


@con_node
def test_si_no_se_guarda_se_queda_en_el_equipo_con_lo_escrito(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + """
        __respuestas["PATCH /api/devices/1"] = { status: 503, body: { detail: "La base está <ocupada>" } };
        rev.nombre = "Tele del salón"; await responde("casa");
        const mal = [rev.pos, rev.nombre, rev.dicho.size, rev.pila.length, html()];
        pone(); await acciones[rev.error.hacer](el(rev.error.es));
        return { mal, bien: [rev.pos, rev.error], parches: parches() };""")
    pos, nombre, dichos, pila, html = r["mal"]
    assert (pos, nombre, dichos, pila) == (0, "Tele del salón", 0, 0)
    assert "No se guardó." in html and "La base está &lt;ocupada&gt;." in html and "Volver a probar" in html
    assert r["bien"] == [1, None] and r["parches"][0] == r["parches"][1] == [1, {"trust": "casa", "custom_name": "Tele del salón"}]


@con_node
def test_saltar_no_guarda_y_deshacer_devuelve_lo_que_habia(js):  # noqa: F811
    r = js(revisar({**movil(1), "owner": "Luis"}, movil(2), movil(3)) + """
        rev.nombre = "Mi móvil"; rev.dueno = ""; await responde("mio");
        acciones["rev-saltar"](); const tras = [rev.pos, parches().length];
        await acciones["rev-deshacer"](); const uno = [rev.pos, parches().length, rev.dicho.size];
        await acciones["rev-deshacer"]();
        return { tras, uno, dos: [rev.pos, rev.dicho.size, rev.pila.length, rev.nombre], ultimo: parches().pop(), revisa: porRevisar(state.byId.get(1)) };""")
    assert r["tras"] == [2, 1] and r["uno"] == [1, 1, 1], "saltar y deshacer un salto no piden nada"
    assert r["ultimo"] == [1, {"trust": "", "custom_name": "", "owner": "Luis"}]
    assert r["dos"] == [0, 0, 0, "Mi móvil"] and r["revisa"] is True


@con_node
def test_si_no_se_puede_deshacer_no_se_finge(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + """
        await responde("casa"); delete __respuestas["PATCH /api/devices/1"];
        await acciones["rev-deshacer"]();
        return { pos: rev.pos, dicho: rev.dicho.get(1), pila: rev.pila.length, html: html() };""")
    assert (r["pos"], r["dicho"], r["pila"]) == (1, "casa", 1) and "No se guardó." in r["html"]


@con_node
def test_volver_al_anterior_ensena_su_respuesta_y_deja_cambiarla(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + """
        await responde("casa"); acciones["rev-atras"](); const mira = [rev.pos, html(), parches().length];
        await responde("visita"); const tras = [rev.pos, rev.dicho.get(1)];
        await acciones["rev-deshacer"]();
        return { mira, tras, vuelve: rev.dicho.get(1), ultimo: parches().pop() };""")
    assert r["mira"][0] == 0 and r["mira"][2] == 1 and re.search(r'data-es="casa" aria-pressed="true"', r["mira"][1])
    assert r["tras"] == [1, "visita"] and r["vuelve"] == "casa" and r["ultimo"] == [1, {"trust": "casa"}]


@con_node
def test_no_lo_conozco_se_guarda_y_dice_que_hacer(js):  # noqa: F811
    r = js(revisar({**movil(1), "is_random_mac": True}, movil(2)) + """
        await responde("desconocido"); const paso = html();
        acciones["rev-seguir"](); const sigue = [rev.pos, html()];
        await responde("desconocido"); acciones["rev-seguir"](); const fin = html();
        acciones["rev-que"]({ dataset: { id: "1" } }); const otra = html(); acciones["rev-seguir"]();
        return { parches: parches(), paso, sigue, fin, otra, vuelve: html() === fin };""")
    assert r["parches"][0] == [1, {"trust": "desconocido"}]
    assert "Cambia la contraseña del Wi‑Fi: es la única forma de que no vuelva." in r["paso"]
    assert "Bloquear internet" in r["paso"] and "volverá a entrar como equipo nuevo" in r["paso"] and "Seguir con el siguiente" in r["paso"]
    assert r["paso"].count("btn-primary") == 1 and 'data-hacer="rev-responder"' not in r["paso"]
    assert r["sigue"][0] == 1 and "¿Lo conoces?" in r["sigue"][1]
    assert "2 equipos que no conoces" in texto(r["fin"]) and "Volver al final de la revisión" in r["otra"] and r["vuelve"] is True


@con_node
def test_el_final_cuenta_lo_que_se_dijo_y_vuelve_a_los_saltados(js):  # noqa: F811
    r = js(revisar(*[movil(i) for i in range(1, 7)]) + """
        for (const v of ["casa", "casa", "mio", "salto", "visita", "salto"]) { if (v === "salto") acciones["rev-saltar"](); else await responde(v); }
        const fin = html(); acciones["rev-saltados"]();
        return { fin, cola: rev.cola, pos: rev.pos, otra: html() };""")
    t = texto(r["fin"])
    assert "4 de 6 equipos revisados" in t and "Los 2 que saltaste siguen en «Por revisar»." in t
    for grupo in ("2 de casa", "1 tuyo", "1 de visita", "2 saltados"):
        assert grupo in t
    assert "no conoces" not in t and r["fin"].count("btn-primary") == 1
    assert (r["cola"], r["pos"]) == ([4, 6], 0) and "1</b> de 2" in r["otra"]


@con_node
def test_se_contesta_con_el_teclado_pero_no_mientras_se_escribe(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2), movil(3)) + """
        state.shortcutsEnabled = true; globalThis.__fui = []; navigate = (v) => __fui.push(v);
        const pulsa = async (key, en) => { document.activeElement = { tagName: en || "BODY", closest: () => null }; let para = false;
          onKeydown({ key, preventDefault() { para = true; }, target: document.activeElement }); await new Promise((ok) => setImmediate(ok)); return para; };
        globalThis.setImmediate = globalThis.setImmediate || ((f) => Promise.resolve().then(() => Promise.resolve()).then(() => Promise.resolve()).then(f));
        await pulsa("2", "INPUT"); const escribe = [rev.pos, parches().length];
        await pulsa("2"); await new Promise((ok) => setImmediate(ok)); const dos = [rev.pos, parches()];
        await pulsa("s"); const salta = rev.pos; await pulsa("z"); const deshace = rev.pos; await pulsa("a"); const atras = rev.pos;
        state.shortcutsEnabled = false; await pulsa("s");
        return { escribe, dos, salta, deshace, atras, apagado: rev.pos, fui: __fui };""")
    assert r["escribe"] == [0, 0], "un 2 dentro de un campo es un 2"
    assert r["dos"] == [1, [[1, {"trust": "casa"}]]] and (r["salta"], r["deshace"], r["atras"], r["apagado"]) == (2, 1, 0, 0)
    assert r["fui"] == [], "aquí los números contestan; no cambian de pantalla"


@con_node
def test_lo_que_cambia_por_otro_lado_no_repite_ni_pierde_equipos(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2), movil(3)) + f"""
        await responde("casa"); const antes = [rev.pos, [...rev.cola]];
        // Desde otro panel marcan el 2 (el que se está mirando), olvidan el 3 y aparece el 9.
        __equipos([{J({**movil(1), "trust": "casa", "needs_review": False})}, {J({**movil(2), "trust": "mio", "needs_review": False})}, {J(movil(9))}]);
        return {{ antes, cola: rev.cola, pos: rev.pos, mira: revActual().id, voz: __el("#voz").textContent }};""")
    assert r["antes"] == [1, [1, 2, 3]] and (r["cola"], r["pos"], r["mira"]) == ([1, 9], 1, 9)
    assert "ya está revisado" in r["voz"], "cambió sin pulsar nada: se dice"


@con_node
def test_cuando_se_le_ve_no_confunde_sin_conexion_con_no_se_sabe(js):  # noqa: F811
    r = js(HOY + """
        const t = (a, b) => ({ from: a, to: b });
        const l = { window_start: hoy(0, 0, 6), window_end: hoy(20), known_from: hoy(20, 14, 5),
          segments: [t(hoy(20, 14, 5), hoy(23, 40, 5)), t(hoy(19, 30, 4), hoy(1, 0, 3)), t(hoy(16, 5, 3), hoy(23, 50, 3)), t(hoy(19), hoy(20))],
          unobserved: [t(hoy(0, 0, 4), hoy(8, 0, 4)), t(hoy(0, 0, 2), hoy(0, 0, 1)), t(hoy(0, 30), hoy(7, 30))] };
        const dias = revDias(l);
        return { dias: dias.map((x) => x.trozos.map((z) => z.que)), suma: dias.map((x) => Math.round(100 * x.trozos.reduce((n, z) => n + z.b - z.a, 0) / x.largo)), cuenta: revVistos(dias).vistos.length + " de " + revVistos(dias).mirados,
          sin: revDias({ ...l, known_from: hoy(17), segments: [], unobserved: [] }).length };""")
    assert r["dias"] == [["nada", "en", "base"], ["sin", "base", "en"], ["en", "base", "en", "base"], ["sin"], ["base"], ["base", "sin", "base", "en"]]
    assert r["suma"] == [100, 100, 100, 100, 100, 83], "cada barra llena su día; la de hoy, hasta ahora"
    # El día con la PC apagada no cuenta ni a favor ni en contra.
    assert r["cuenta"] == "4 de 5" and r["sin"] == 1


@con_node
def test_si_no_se_lee_su_historial_se_puede_responder_igual(js):  # noqa: F811
    r = js(revisar(movil(1), movil(2)) + """
        const leyendo = html(); await revLeerLinea(9); await new Promise((ok) => Promise.resolve().then(ok)); for (let i = 0; i < 9; i += 1) await null;
        revPintar(); return [leyendo, html()];""")
    assert "Leyendo cuándo se conectó" in r[0]
    assert "No se pudo leer cuándo se conectó." in r[1] and 'data-hacer="rev-linea"' in r[1] and r[1].count('data-hacer="rev-responder"') == 4


@con_node
def test_el_parecido_se_ofrece_solo_si_es_seguro(js):  # noqa: F811
    otro = {**movil(5, display_name="Móvil de Ana"), "custom_name": "Móvil de Ana", "owner": "Ana", "needs_review": False, "trust": "casa"}
    r = js(revisar(movil(1), otro) + """
        const con = (confidence) => { state.related = new Map([[1, { device_ids: [1, 5], confidence, reason: "Mismo nombre: se llama igual" }]]); revPintar(); return html(); };
        const seguro = con(95), quiza = con(60); con(95);
        acciones["rev-usar"]({ dataset: { id: "5" } });
        return { seguro, quiza, campos: [rev.nombre, rev.dueno], pet: parches().length };""")
    assert "Parece el mismo equipo que" in r["seguro"] and 'data-hacer="rev-usar"' in r["seguro"]
    assert "Podría ser el mismo que" in r["quiza"] and "rev-usar" not in r["quiza"]
    assert r["campos"] == ["Móvil de Ana", "Ana"] and r["pet"] == 0, "se copia a los campos; guardar, al elegir"


@con_node
def test_revisar_sin_datos_sin_lista_y_sin_nada_pendiente(js):  # noqa: F811
    r = js(f"""
        state.view = "revisar"; const html = () => __el("#rev").innerHTML; revLlega(); const out = [html()];
        await loadDevices(); revLlega(); out.push(html());
        __equipos([{J({**movil(1), "needs_review": False})}]); out.push(html());
        return out;""")
    assert "Leyendo los equipos" in r[0]
    assert "No se pudo leer la lista de equipos" in r[1] and "Volver a probar" in r[1]
    assert "No queda ninguno por revisar" in r[2]


@con_node
def test_con_muchos_equipos_el_avance_se_resume(js):  # noqa: F811
    r = js("return [" + ",".join(f"(() => {{ __equipos({J([movil(i) for i in range(1, n + 1)])}); revEmpezar(revPendientes()); return revHilo(); }})()" for n in (20, 40, 120)) + "];")
    assert r[0].count("<li") == 20 and "puntos" not in r[0]
    assert r[1].count("<li") == 40 and "puntos" in r[1] and "rev-barra solo-movil" in r[1]
    assert "<li" not in r[2] and "rev-barra" in r[2]
    assert all(re.search(r'role="img" aria-label="Equipo 1 de \d+: 0 revisados y 0 saltados"', h) for h in r)


# --- Varios a la vez ---------------------------------------------------------- #
@con_node
def test_marcar_varios_y_deshacer_devuelve_a_cada_uno_lo_suyo(js):  # noqa: F811
    r = js(f"""
        __equipos({J([movil(i) for i in (1, 2, 3, 4)])}); state.selection = new Set([1, 2, 3, 4]);
        __respuestas["POST /api/devices/bulk"] = {{ body: {{ succeeded: [1, 2, 3], failed: [{{ device_id: 4, reason: "Ya no existe." }}], message: "3 equipos.",
          previous: [{{ device_id: 1, trust: null }}, {{ device_id: 2, trust: "visita" }}, {{ device_id: 3, trust: "casa" }}] }} }};
        await runBulk("trust", "casa"); const ofrece = __el("#undo-text").textContent, queda = [...state.selection];
        await ejecutarDeshacer();
        return {{ ofrece, queda, pet: __peticiones.filter((p) => p.ruta === "/api/devices/bulk").map((p) => p.cuerpo) }};
    """)
    assert r["pet"][0] == {"action": "trust", "device_ids": [1, 2, 3, 4], "trust": "casa"}
    # El 3 ya era de casa: no cambió y no se toca. El que falló sigue marcado.
    assert r["pet"][1:] == [{"action": "trust", "device_ids": [1], "trust": ""}, {"action": "trust", "device_ids": [2], "trust": "visita"}]
    assert r["ofrece"] == "2 equipos: de casa" and r["queda"] == [4]


@con_node
def test_poner_dueno_a_varios_pregunta_el_nombre_y_se_puede_cancelar(js):  # noqa: F811
    r = js(f"""
        __equipos({J([movil(1), movil(2)])}); state.selection = new Set([1, 2]);
        __respuestaDialogo = null; await runBulk("owner"); const nada = __peticiones.length;
        __respuestaDialogo = " Ana "; __respuestas["POST /api/devices/bulk"] = {{ body: {{ succeeded: [1, 2], failed: [], previous: [], message: "ok" }} }};
        await runBulk("owner");
        return {{ nada, titulo: __dialogos[0].titulo, lista: __dialogos[0].entrada.lista, pet: __peticiones[0].cuerpo, ofrece: __el("#undo-text").textContent }};
    """)
    assert r["nada"] == 0 and r["titulo"] == "¿De quién son estos 2 equipos?" and r["lista"] == "owner-suggestions"
    assert r["pet"] == {"action": "owner", "device_ids": [1, 2], "owner": "Ana"} and r["ofrece"] == "2 equipos de Ana"


@con_node
def test_la_barra_solo_ofrece_quitar_lo_que_alguno_tiene(js):  # noqa: F811
    r = js(f"""
        __equipos({J([movil(1), {**movil(2), "is_watched": True}, {**movil(3), "is_blocked": True}])});
        return [[1], [1, 2], [1, 3]].map((ids) => {{ state.selection = new Set(ids); updateBulkBar();
          return [__el("#bulk-unwatch").hidden, __el("#bulk-unblock").hidden, __el("#bulk-bar").classList.contains("uno"), __el("#bulk-count").innerHTML]; }});
    """)
    assert r == [[True, True, True, "<b>1</b> seleccionado"], [False, True, False, "<b>2</b> seleccionados"], [True, False, False, "<b>2</b> seleccionados"]]


def test_la_barra_lleva_las_cuatro_respuestas_y_lo_que_ya_habia():
    barra = INDEX[INDEX.index('id="bulk-bar"'):INDEX.index('id="undo-bar"')]
    assert re.findall(r'data-bulk="trust" data-valor="(\w+)"', barra) == ["mio", "casa", "visita", "desconocido"]
    assert set(re.findall(r'data-bulk="(\w+)"', barra)) == {"trust", "owner", "group", "watch", "unwatch", "block", "unblock"}


# --- Lo que se rompe sin que nada falle ---------------------------------------- #
def test_en_el_telefono_la_revision_no_esconde_los_avisos_de_conexion():
    """La cabecera y la barra dejan sitio a las respuestas; que no haya conexión con la app se tiene que seguir viendo."""
    movil_ = CSS[CSS.index(".en-revision .topbar"):]
    regla = movil_[:movil_.index("}")]
    assert "display:none" in regla and "offline-banner" not in regla and "auth-banner" not in regla and ".banner" not in regla


@pytest.mark.parametrize("vista", ["casa", "revisar"])
def test_ningun_color_ni_letra_suelta_en_las_hojas_nuevas(vista):
    hoja = re.sub(r"/\*.*?\*/", "", (PANEL / f"vistas/{vista}.css").read_text(encoding="utf-8"), flags=re.S)
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b(?![^{]*\{)", hoja)) <= {"#fff"}
    assert not re.findall(r"font-size:\d", hoja) and "gradient" not in hoja and "border-left:" not in hoja
