"""Panel: cómo enseña y deja corregir la identidad de cada equipo (lienzo aprobado
el 2026-10-20, docs/ENCARGO_DISENO_identificacion.md).

Mismo arnés que tests/test_revision_panel.py: el app.js REAL dentro de un DOM de
mentira; ninguna prueba toca la red. Comprueban la lógica y el texto, no el
dibujo (eso se mira en el navegador).
"""
from __future__ import annotations

import json
import re

import pytest

from test_revision_panel import APP_JS, CSS, INDEX, con_node, equipo, js  # noqa: F401


def _ev(kind, value, source, source_llana, grupo, confidence):
    return {"kind": kind, "value": value, "source": source, "source_llana": source_llana,
            "grupo": grupo, "confidence": confidence, "observed_at": None}


def _identidad(js, dev, status=None):
    return js(f"""
        __equipos({json.dumps([dev])});
        state.status = {json.dumps(status)};
        state.drawerId = {dev["id"]};
        renderDrawerIdentidad();
        return __el("#dwp-identidad").innerHTML;
    """)


# --------------------------------------------------------------------------- #
# Pestaña Identidad: lo vio / lo supone / no se sabe / lo eligió el dueño
# --------------------------------------------------------------------------- #
@con_node
def test_identidad_conjetura_dice_que_solo_lo_supone_y_que_hacer(js):
    dev = equipo(3, display_name="Huawei · .3", name_source="deducido",
                 identity_summary="Podría ser «Huawei (movil/red)» por el prefijo de su MAC (su fabricante).",
                 unknown_reason="no_responde",
                 next_step="Responde en la red pero no dice qué es. Ponle un nombre tú.",
                 services=[{"port": 80, "protocol": "tcp", "name": "HTTP"}],
                 identity_evidence=[
                     _ev("manufacturer", "Huawei", "OUI MAC", "el prefijo de su MAC (su fabricante)", "deduce", 52),
                     _ev("type", "Huawei (movil/red)", "Heuristica OUI", "el prefijo de su MAC (su fabricante)", "deduce", 50)])
    html = _identidad(js, dev)
    assert "Conjetura: solo lo supone" in html
    assert "Por qué no está claro y qué hacer" in html
    assert "Responde en la red pero no dice qué es" in html
    # Lo primero que conviene hacer va como botón principal.
    assert re.search(r'btn btn-sm btn-primary" data-act="edit"', html), html
    assert "Lo deduce" in html and "supuesto por su fabricante" in html
    assert "Ofrece servicios en la red (puerto 80), pero no dice qué equipo es." in html
    # Sin identificar, la llamada a ponerle nombre ya está arriba: no se repite abajo.
    assert "Lo escribiste tú" not in html
    assert "Corregir identidad" not in html


@con_node
def test_identidad_sin_nada_explica_por_que_y_como_averiguarlo(js):
    dev = equipo(42, display_name="Sin identificar · .42", is_random_mac=True, name_source="deducido",
                 identity_summary=None, unknown_reason="mac_privada_sin_senales",
                 next_step="Este equipo oculta su fabricante a propósito (MAC privada) y no anuncia nada.",
                 identity_evidence=[])
    sin_escucha = _identidad(js, dev, {"config": {"passive_dhcp": False, "passive_dhcp_running": False}})
    assert "No sabemos qué es" in sin_escucha
    assert "Cómo averiguarlo" in sin_escucha
    assert "192.168.0.42" in sin_escucha                       # su IP real, para buscarla en el router
    # La escucha se enciende con un botón: ya no se manda a editar config.ini.
    assert 'data-hacer="id-escuchar" data-va="1"' in sin_escucha and "config.ini" not in sin_escucha
    assert "No lo dice: tiene dirección cambiante" in sin_escucha
    assert "Solo contesta cuando se pregunta quién está en la red" in sin_escucha
    con_escucha = _identidad(js, dev, {"config": {"passive_dhcp": True, "passive_dhcp_running": True}})
    # Con la escucha ya en marcha no se propone activarla.
    assert "Empezar a escuchar" not in con_escucha and "Dejar de escuchar" in con_escucha
    # Encendida pero sin poder oír (sin permisos o sin Npcap): se dice, no se ofrece encenderla otra vez.
    sorda = _identidad(js, dev, {"config": {"passive_dhcp": True, "passive_dhcp_running": False}})
    assert "ahora no se puede" in sorda and 'data-hacer="id-escuchar"' not in sorda
    assert "Cómo averiguarlo" in con_escucha


@con_node
def test_identidad_segura_dice_de_donde_sale_cada_dato(js):
    dev = equipo(1, display_name="cmcc.wifi", name_source="dns", hostname="cmcc.wifi",
                 identity_summary="Creemos que es «Router / Gateway» por su página web y el DNS de la red.",
                 unknown_reason=None, detected_model="V175",
                 identity_evidence=[
                     _ev("model", "V175", "HTTP 80", "su página web", "vio", 90),
                     _ev("type", "Router / Gateway", "Puerta de enlace de la red",
                         "ser la puerta de enlace de la red", "vio", 80),
                     _ev("name", "cmcc.wifi", "DNS inverso", "el DNS de la red", "vio", 60)])
    html = _identidad(js, dev)
    assert "Identificado: lo vio en la red" in html
    assert "de su página web" in html                    # «de» + fuente llana
    assert "del DNS de la red" in html                   # «de el» → «del»
    assert "por ser la puerta de enlace de la red" in html
    # Identificado sin dato del dueño: se le dice que puede corregirlo.
    assert "Lo escribiste tú" in html and "tu dato manda sobre lo detectado" in html
    assert "Corregir identidad" in html and "Identificar de nuevo" in html
    assert "HTTP 80" not in html                          # la fuente técnica no se enseña


@con_node
def test_identidad_con_tipo_del_dueno_manda_sobre_lo_detectado(js):
    dev = equipo(9, display_name="Cámara · .9", custom_type="Cámara", custom_name=None,
                 identity_summary="Podría ser «Huawei (movil/red)» por el prefijo de su MAC (su fabricante).",
                 unknown_reason=None, identity_evidence=[])
    html = _identidad(js, dev)
    assert "Identificado por ti" in html
    assert "Lo marcaste como «Cámara»" in html
    assert "Lo que detectó la app: Podría ser" in html
    assert "Conjetura" not in html


@con_node
def test_identificado_pero_sin_conexion_no_ofrece_identificar(js):
    # Revisor (MEDIDO): la comprobación de «fuera de línea» estaba dentro de la rama
    # que solo se pinta SIN motivo, así que nunca era cierta.
    dev = equipo(5, online=False, display_name="Tele salón", custom_name="Tele salón",
                 identity_summary="Creemos que es «TV» por lo que anuncia en la red (UPnP).",
                 unknown_reason=None, identity_evidence=[])
    html = _identidad(js, dev)
    assert "Corregir identidad" in html
    assert 'data-act="identify"' not in html


@con_node
def test_identidad_fuera_de_linea_no_ofrece_identificar_y_escapa_el_texto(js):
    dev = equipo(7, online=False, identity_summary=None, unknown_reason="fuera_de_linea",
                 next_step="Está fuera de línea <b>ya</b>.", identity_evidence=[])
    html = _identidad(js, dev)
    assert 'data-act="identify"' not in html
    assert "btn-primary" not in html          # fuera de línea no hay nada urgente
    assert "Ponerle nombre y tipo" in html
    assert "Está fuera de línea &lt;b&gt;ya&lt;/b&gt;." in html


# --------------------------------------------------------------------------- #
# «Parece el mismo equipo» y adoptar su etiqueta
# --------------------------------------------------------------------------- #
def _gemelos(conf):
    return [
        equipo(1, display_name="IPHONE MARINA", custom_name="IPHONE MARINA", device_group="YO",
               owner="Steven", trust="mio", online=False, is_random_mac=True),
        equipo(2, display_name="Teléfono · .35", is_random_mac=True),
    ], {"device_ids": [1, 2], "confidence": conf, "reason": "Mismo nombre anunciado: 'iPhone'"}


@con_node
def test_coincidencia_alta_ofrece_copiar_la_etiqueta_del_registro_con_nombre(js):
    lista, grupo = _gemelos(92)
    html = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        return relatedBox(state.byId.get(2));
    """)
    assert "Parece el mismo equipo que" in html
    assert 'data-adopt="2" data-adopt-from="1"' in html
    assert "Usar su nombre y grupo" in html
    assert "Por qué: <b>mismo nombre anunciado</b>" in html
    assert "Coincidencia: <b>alta</b>" in html
    assert "las notas que tenga IPHONE MARINA, que no cambia" in html
    assert "Sustituye" not in html           # el registro nuevo no tenía nombre propio


@con_node
def test_coincidencia_media_solo_ensena_y_no_ofrece_copiar(js):
    lista, grupo = _gemelos(70)
    html = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        return relatedBox(state.byId.get(2));
    """)
    assert "Podría ser el mismo que" in html
    assert "data-adopt=" not in html
    assert "Coincidencia: <b>media</b>" in html


@con_node
def test_adoptar_copia_la_etiqueta_y_deshacer_la_devuelve_tal_cual(js):
    lista, grupo = _gemelos(92)
    fila = dict(lista[1], custom_name="IPHONE MARINA", display_name="IPHONE MARINA",
                device_group="YO", owner="Steven", trust="mio")
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["POST /api/devices/2/adopt"] = {{ body: {json.dumps(fila)} }};
        __respuestas["PATCH /api/devices/2"] = (ruta, op) => ({{ body: Object.assign({json.dumps(lista[1])}, JSON.parse(op.body)) }});
        await adoptarEtiqueta(2, 1);
        const hecho = relatedBox(state.byId.get(2));
        const nombre = state.byId.get(2).custom_name;
        await deshacerAdopcion(2);
        return {{ hecho, nombre, peticiones: __peticiones.filter((p) => p.ruta.includes("/api/devices/2")),
                  despues: state.byId.get(2).custom_name || null, adopt: state.adopt }};
    """)
    assert "Etiqueta copiada" in r["hecho"]
    assert "Ahora se llama <b>IPHONE MARINA</b>, está en el grupo <b>YO</b> y es <b>de Steven</b>." in r["hecho"]
    assert 'data-adopt-undo="2"' in r["hecho"]
    assert r["nombre"] == "IPHONE MARINA"
    adopt = [p for p in r["peticiones"] if p["metodo"] == "POST"]
    assert adopt and adopt[0]["ruta"] == "/api/devices/2/adopt?from_id=1"
    patch = [p for p in r["peticiones"] if p["metodo"] == "PATCH"]
    # Deshacer devuelve a como estaban SOLO los campos que la adopción cambió (el
    # verificador midió que mandar los seis borraba lo que el dueño tocó después).
    assert patch and patch[0]["cuerpo"] == {"custom_name": "", "device_group": "", "owner": "", "trust": ""}
    assert r["despues"] is None and r["adopt"] is None


def _sin_nombre(anunciado, **mas):
    """Dos registros del mismo teléfono y ninguno con nombre puesto: solo el 1 dijo el suyo."""
    lista, grupo = _gemelos(97)
    lista[0].update(custom_name=None, detected_name=anunciado, display_name=anunciado, device_group=None, owner=None,
                    trust=None)
    lista[1].update(mas)
    return f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["PATCH /api/devices/2"] = (ruta, op) => ({{ body: Object.assign({{}}, state.byId.get(2), JSON.parse(op.body)) }});
    """


@con_node
def test_si_nadie_le_puso_nombre_se_ofrece_el_que_dijo_el_otro_registro(js):
    r = js(_sin_nombre("iPhone de <Ana>") + """
        const boton = { dataset: { hacer: "rel-nombre", de: "2" } };
        const antes = relatedBox(state.byId.get(2));
        const elQueLoDijo = relatedBox(state.byId.get(1));
        await acciones["rel-nombre"](boton);
        const hecho = relatedBox(state.byId.get(2));
        await acciones["rel-nombre"](boton);              // ya tiene nombre: no se repite
        await deshacerAdopcion(2);
        return { antes, elQueLoDijo, hecho, patches: __peticiones.filter((p) => p.metodo === "PATCH").map((p) => p.cuerpo),
                 ruta: __peticiones.filter((p) => p.metodo === "PATCH")[0].ruta, final: relatedBox(state.byId.get(2)) };
    """)
    assert "Parece el mismo equipo que" in r["antes"]
    assert "dijo llamarse <b>iPhone de &lt;Ana&gt;</b>" in r["antes"] and "Ponerle ese nombre" in r["antes"]
    assert 'data-hacer="rel-nombre" data-de="2"' in r["antes"] and "data-adopt" not in r["antes"]
    assert "btn-primary" not in r["antes"]
    assert "Ponerle ese nombre" not in r["elQueLoDijo"], "ese ya enseña su nombre"
    assert "Nombre puesto" in r["hecho"] and 'data-adopt-undo="2"' in r["hecho"]
    assert r["ruta"] == "/api/devices/2"
    assert r["patches"] == [{"custom_name": "iPhone de <Ana>"}, {"custom_name": ""}]
    assert "Ponerle ese nombre" in r["final"]


@con_node
@pytest.mark.parametrize("anunciado, mas", [
    (None, {}), ("  ", {}), ("iPhone de Ana", {"custom_name": "El de Ana"}), ("iPhone de Ana", {"detected_name": "Ana"}),
])
def test_no_se_ofrece_nombre_si_no_hay_ninguno_o_ya_tiene_uno(js, anunciado, mas):
    html = js(_sin_nombre(anunciado, **mas) + "return relatedBox(state.byId.get(2));")
    assert "Parece el mismo equipo que" in html and "data-hacer" not in html


@con_node
def test_no_pisa_el_nombre_que_se_le_puso_en_otra_pestana(js):
    r = js(_sin_nombre("iPhone de Ana") + """
        __respuestas["GET /api/devices/2"] = { body: Object.assign({}, state.byId.get(2), { custom_name: "El de Ana" }) };
        await acciones["rel-nombre"]({ dataset: { de: "2" } });
        return { patches: __peticiones.filter((p) => p.metodo === "PATCH").length, caja: relatedBox(state.byId.get(2)) };
    """)
    assert r["patches"] == 0 and "Ya tenía nombre" in r["caja"]


@con_node
def test_si_no_se_pudo_guardar_el_nombre_se_dice_y_se_puede_repetir(js):
    html = js(_sin_nombre("iPhone de Ana") + """
        __respuestas["PATCH /api/devices/2"] = { status: 503, body: { detail: "Ocupado" } };
        await acciones["rel-nombre"]({ dataset: { de: "2" } });
        return relatedBox(state.byId.get(2));
    """)
    assert "No se guardó el nombre" in html and "Ponerle ese nombre" in html


def _adoptado(origen_extra, tras_js):
    """Adopta del 1 al 2 (respuesta del servidor = lo que el origen tiene) y luego
    corre `tras_js`; devuelve los PATCH enviados y el estado final."""
    lista, grupo = _gemelos(92)
    origen = dict(lista[0], **origen_extra)
    destino = lista[1]
    fila = dict(destino, **{k: v for k, v in origen.items()
                           if k in ("custom_name", "device_group", "owner", "trust", "custom_type", "notes") and v})
    return f"""
        __equipos({json.dumps([origen, destino])});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["POST /api/devices/2/adopt"] = {{ body: {json.dumps(fila)} }};
        __respuestas["PATCH /api/devices/2"] = (ruta, op) => ({{ body: Object.assign({{}}, state.byId.get(2), JSON.parse(op.body)) }});
        await adoptarEtiqueta(2, 1);
        {tras_js}
        return {{ patches: __peticiones.filter((p) => p.metodo === "PATCH").map((p) => p.cuerpo),
                  d: state.byId.get(2), adopt: state.adopt, caja: relatedBox(state.byId.get(2)),
                  barra: !__el("#undo-bar").hidden }};
    """


@con_node
def test_deshacer_la_adopcion_no_borra_lo_que_el_dueno_cambio_despues(js):
    # R1/R2 del verificador (MEDIDO): tras adoptar solo el nombre, el dueño marca
    # «Es mío» y pone dueño; deshacer mandaba los seis campos vacíos y lo borraba.
    r = js(_adoptado({"device_group": None, "owner": None, "trust": None}, """
        aplicarFila(2, { trust: "mio", owner: "Ana" });
        await deshacerAdopcion(2);
    """))
    assert r["patches"][-1] == {"custom_name": ""}
    assert r["d"]["trust"] == "mio" and r["d"]["owner"] == "Ana"


@con_node
def test_deshacer_respeta_un_campo_adoptado_que_el_dueno_volvio_a_cambiar(js):
    # La adopción puso trust «mio» y nombre; después el dueño marcó «Es una visita».
    # Deshacer devuelve el nombre, pero la confianza que eligió después se queda.
    r = js(_adoptado({"device_group": None, "owner": None}, """
        aplicarFila(2, { trust: "visita" });
        await deshacerAdopcion(2);
    """))
    assert r["patches"][-1] == {"custom_name": ""}
    assert r["d"]["trust"] == "visita"


@con_node
def test_la_reversion_de_una_adopcion_solo_actua_una_vez(js):
    r = js(_adoptado({}, """
        const revertir = state.adopt.revertir;
        // La caja y la barra a la vez, antes de que vuelva la primera respuesta.
        await Promise.all([revertir(), revertir()]);
    """))
    assert len(r["patches"]) == 1


@con_node
def test_si_deshacer_falla_se_puede_reintentar_desde_la_barra(js):
    # F1 (MEDIDO): deshacer desde la barra con el detalle en otro equipo y el
    # servidor ocupado dejaba la adopción sin ningún «Deshacer» a la vista.
    r = js(_adoptado({}, """
        const ad = state.adopt;
        __respuestas["PATCH /api/devices/2"] = { status: 503, body: { detail: "Servidor ocupado" } };
        const accion = deshacer;
        cerrarDeshacer();
        state.adopt = null;                 // el detalle pasó a otro equipo
        try { await accion(); } catch (_) {}
        globalThis.__ofrecida = deshacer === ad.revertir;
    """).replace("barra: !__el(\"#undo-bar\").hidden", "barra: globalThis.__ofrecida"))
    assert r["barra"] is True


@con_node
def test_si_ya_no_queda_nada_que_deshacer_lo_dice(js):
    # F2 (MEDIDO): el dueño cambió después todo lo adoptado; deshacer no mandaba
    # nada pero avisaba «Etiqueta devuelta a como estaba».
    r = js(_adoptado({"device_group": None, "owner": None, "trust": None}, """
        aplicarFila(2, { custom_name: "Otro nombre" });
        await deshacerAdopcion(2);
        globalThis.__avisos2 = __avisos.map((a) => a[0]);
    """).replace("barra: !__el(\"#undo-bar\").hidden", "barra: globalThis.__avisos2"))
    assert r["patches"] == []
    assert any("No había nada que deshacer" in a for a in r["barra"])
    assert not any("devuelta" in a for a in r["barra"])
    # Lo mismo desde la barra: no «Acción deshecha» si no se deshizo nada.
    r2 = js(_adoptado({"device_group": None, "owner": None, "trust": None}, """
        aplicarFila(2, { custom_name: "Otro nombre" });
        await ejecutarDeshacer();
        globalThis.__avisos2 = __avisos.map((a) => a[0]);
    """).replace("barra: !__el(\"#undo-bar\").hidden", "barra: globalThis.__avisos2"))
    assert r2["barra"][0].startswith("No había nada que deshacer"), r2["barra"]


@con_node
def test_adoptar_parte_del_estado_del_servidor_y_no_de_la_cache(js):
    # F3 (MEDIDO): otra pestaña ya le había puesto la misma etiqueta; el panel, con
    # la caché vieja, decía «copiada» y su «Deshacer» borraba esa etiqueta previa.
    lista, grupo = _gemelos(92)
    en_servidor = dict(lista[1], custom_name="IPHONE MARINA", device_group="YO", owner="Steven", trust="mio")
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["GET /api/devices/2"] = {{ body: {json.dumps(en_servidor)} }};
        __respuestas["POST /api/devices/2/adopt"] = {{ body: {json.dumps(en_servidor)} }};
        await adoptarEtiqueta(2, 1);
        return {{ status: state.adopt.status, deshacer: deshacer !== null }};
    """)
    assert r == {"status": "nada", "deshacer": False}


@con_node
def test_dos_deshacer_a_la_vez_esperan_la_misma_respuesta(js):
    # F4 (MEDIDO): con un PATCH en vuelo, el segundo clic respondía al instante y
    # la barra decía «Acción deshecha» antes de saber si el servidor lo hizo.
    r = js(_adoptado({}, """
        const revertir = state.adopt.revertir;
        const [a, b] = await Promise.all([revertir(), revertir()]);
        globalThis.__iguales = a === b && !!a;
    """).replace("barra: !__el(\"#undo-bar\").hidden", "barra: globalThis.__iguales"))
    assert r["barra"] is True and len(r["patches"]) == 1


@con_node
def test_deshacer_desde_la_barra_no_deja_otro_deshacer_vivo_en_la_caja(js):
    # R3 (MEDIDO): deshacer con la barra dejaba la caja diciendo «Etiqueta copiada»
    # con su propio «Deshacer», que volvía a mandar el PATCH.
    r = js(_adoptado({}, """
        const accion = deshacer;
        cerrarDeshacer();
        await accion();
        const despues = relatedBox(state.byId.get(2));
        await deshacerAdopcion(2);          // el botón ya no existe: no debe hacer nada
        globalThis.__cajaTras = despues;
    """).replace("caja: relatedBox(state.byId.get(2))", "caja: globalThis.__cajaTras"))
    assert len(r["patches"]) == 1
    assert r["adopt"] is None and "Etiqueta copiada" not in r["caja"]


@con_node
def test_deshacer_en_la_caja_cierra_la_barra_solo_si_es_la_suya(js):
    r = js(_adoptado({}, """
        await deshacerAdopcion(2);
    """))
    assert r["barra"] is False and len(r["patches"]) == 1
    r2 = js(_adoptado({}, """
        ofrecerDeshacer("Otra cosa", async () => {});   // la barra ya ofrece otra acción
        await deshacerAdopcion(2);
    """))
    assert r2["barra"] is True


@con_node
def test_adoptar_sin_nada_que_copiar_lo_dice_y_no_ofrece_deshacer(js):
    # R4 (MEDIDO): el servidor responde 200 sin cambios y el panel decía «copiada».
    lista, grupo = _gemelos(92)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["POST /api/devices/2/adopt"] = {{ body: {json.dumps(lista[1])} }};
        await adoptarEtiqueta(2, 1);
        // (en el DOM de mentira la barra nace sin «hidden»: se mira si hay acción registrada)
        return {{ caja: relatedBox(state.byId.get(2)), barra: deshacer !== null }};
    """)
    assert "No había nada que copiar" in r["caja"]
    assert "data-adopt-undo" not in r["caja"] and r["barra"] is False


@con_node
def test_solo_se_ofrece_copiar_de_un_registro_con_nombre_y_avisa_de_lo_que_sustituye(js):
    # Revisor (MEDIDO): se ofrecía «Usar su nombre y grupo» desde un registro que
    # solo tenía confianza, y no se avisaba de que se sustituye el nombre actual.
    lista, grupo = _gemelos(92)
    sin_nombre = dict(lista[0], custom_name=None, display_name="Teléfono · .43", device_group=None, owner=None)
    con_nombre_propio = dict(lista[1], custom_name="Móvil de Ana", display_name="Móvil de Ana")
    r = js(f"""
        const g = {json.dumps(grupo)};
        __equipos({json.dumps([sin_nombre, lista[1]])});
        state.related = new Map([[1, g], [2, g]]);
        const origenSinNombre = relatedBox(state.byId.get(2));
        __equipos({json.dumps([lista[0], con_nombre_propio])});
        state.related = new Map([[1, g], [2, g]]);
        const sustituye = relatedBox(state.byId.get(2));
        return {{ origenSinNombre, sustituye }};
    """)
    assert "data-adopt=" not in r["origenSinNombre"]
    assert 'data-adopt="2" data-adopt-from="1"' in r["sustituye"]
    assert "Sustituye su nombre actual, «Móvil de Ana»" in r["sustituye"]
    assert "el tipo" in r["sustituye"]          # el texto nombra todo lo que se copia


@con_node
def test_un_fallo_pasajero_al_adoptar_deja_reintentar_y_un_409_no(js):
    lista, grupo = _gemelos(92)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["POST /api/devices/2/adopt"] = {{ status: 503, body: {{ detail: "Ocupado" }} }};
        await adoptarEtiqueta(2, 1);
        const pasajero = relatedBox(state.byId.get(2));
        __respuestas["POST /api/devices/2/adopt"] = {{ status: 409, body: {{ detail: "No se parecen" }} }};
        await adoptarEtiqueta(2, 1);
        return {{ pasajero, rechazo: relatedBox(state.byId.get(2)) }};
    """)
    assert "No se copió la etiqueta" in r["pasajero"] and 'data-adopt="2"' in r["pasajero"]
    assert "No se parecen" in r["rechazo"] and "data-adopt=" not in r["rechazo"]


@con_node
def test_adoptar_rechazado_ensena_el_motivo_del_servidor(js):
    lista, grupo = _gemelos(92)
    html = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        __respuestas["POST /api/devices/2/adopt"] = {{ status: 409,
          body: {{ detail: "Estos equipos no se parecen lo suficiente (confianza 66, se necesita 85)." }} }};
        await adoptarEtiqueta(2, 1);
        return relatedBox(state.byId.get(2));
    """)
    assert 'role="alert"' in html and "No se copió la etiqueta" in html
    assert "confianza 66, se necesita 85" in html
    assert "ponle el nombre tú desde «Editar»" in html


# --------------------------------------------------------------------------- #
# Editor: tipo, dueño, confianza, nombre repetido y sugerencias
# --------------------------------------------------------------------------- #
_RADIOS = """
        // El DOM de mentira no tiene las opciones de confianza: se ponen aquí las
        // cinco del editor (la vacía es «Sin revisar todavía»), como en index.html.
        const radios = ["mio", "casa", "visita", "desconocido", ""].map((v) => ({ value: v, checked: false }));
        const qsa = document.querySelectorAll;
        document.querySelectorAll = (s) => (s.includes("edit-trust") ? radios : qsa(s));
"""


@con_node
def test_guardar_envia_la_confianza_marcada_en_el_editor(js):
    # Revisor: en el navegador SIEMPRE hay una opción marcada (también «Sin revisar»),
    # así que lo que importa es que se mande la marcada, y la vacía quita la confianza.
    r = js(f"""
        {_RADIOS}
        __equipos({json.dumps([equipo(4, trust="casa")])});
        __respuestas["PATCH /api/devices/4"] = (ruta, op) => ({{ body: Object.assign({json.dumps(equipo(4))}, JSON.parse(op.body)) }});
        __respuestas["GET /api/devices"] = {{ body: [{json.dumps(equipo(4, trust="casa"))}] }};
        openEdit(4);
        const marcadaAlAbrir = radios.filter((x) => x.checked).map((x) => x.value);
        await saveEdit();
        openEdit(4);
        radios.forEach((x) => {{ x.checked = x.value === ""; }});
        await saveEdit();
        return {{ marcadaAlAbrir, cuerpos: __peticiones.filter((p) => p.metodo === "PATCH").map((p) => p.cuerpo.trust) }};
    """)
    assert r["marcadaAlAbrir"] == ["casa"]
    assert r["cuerpos"] == ["casa", ""]


@con_node
def test_guardar_envia_tipo_y_dueno_y_no_borra_la_confianza_sin_opcion(js):
    r = js(f"""
        __equipos({json.dumps([equipo(4, trust="casa", owner=None)])});
        __respuestas["PATCH /api/devices/4"] = (ruta, op) => ({{ body: Object.assign({json.dumps(equipo(4, trust="casa"))}, JSON.parse(op.body)) }});
        __respuestas["GET /api/devices"] = {{ body: [] }};
        openEdit(4);
        __el("#edit-type").value = "Cámara";
        __el("#edit-owner").value = "  Ana ";
        await saveEdit();
        return __peticiones.find((p) => p.metodo === "PATCH").cuerpo;
    """)
    assert r["custom_type"] == "Cámara" and r["owner"] == "Ana"
    # Sin ninguna opción de confianza marcada no se manda «trust»: nada se borra solo.
    assert "trust" not in r


@con_node
def test_aviso_de_nombre_repetido_con_el_numero_real(js):
    lista = [equipo(1), equipo(2, display_name="Telefono X", custom_name="Telefono X"),
             equipo(3, display_name="Telefono X", custom_name="Telefono X")]
    r = js(f"""
        __equipos({json.dumps(lista)});
        openEdit(1);
        __el("#edit-name").value = "telefono x ";
        avisoNombre();
        const repetido = {{ oculto: __el("#edit-name-warn").hidden, html: __el("#edit-name-warn").innerHTML }};
        __el("#edit-name").value = "Móvil de Ana";
        avisoNombre();
        return {{ repetido, unico: __el("#edit-name-warn").hidden }};
    """)
    assert r["repetido"]["oculto"] is False
    assert "2 equipos ya se llaman «telefono x»" in r["repetido"]["html"]
    assert r["unico"] is True


@con_node
def test_el_nombre_del_registro_gemelo_no_cuenta_como_repetido(js):
    # Revisor (MEDIDO): elegir la sugerencia «parece el mismo equipo» avisaba de
    # que «otro equipo ya se llama así», cuando es el mismo equipo a propósito.
    lista, grupo = _gemelos(92)
    lista.append(equipo(3, display_name="IPHONE MARINA", custom_name="IPHONE MARINA"))
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        openEdit(2);
        __el("#edit-name").value = "IPHONE MARINA";
        avisoNombre();
        return {{ oculto: __el("#edit-name-warn").hidden, html: __el("#edit-name-warn").innerHTML }};
    """)
    # Solo cuenta el 3 (otro equipo de verdad); el 1 es su gemelo.
    assert r["oculto"] is False and "Otro equipo ya se llama" in r["html"]


@con_node
def test_sugerencias_de_nombre_sin_repetir_y_sin_inventar(js):
    lista, grupo = _gemelos(90)
    lista[1].update(detected_name="ana-phone", hostname="ANA-PHONE", detected_model=None)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        return sugerenciasNombre(state.byId.get(2));
    """)
    assert [s["valor"] for s in r] == ["IPHONE MARINA", "ana-phone"]
    assert r[0]["motivo"] == "parece el mismo equipo"


@con_node
def test_si_nadie_lo_nombro_se_sugiere_el_que_dijo_su_otro_registro(js):
    lista, grupo = _gemelos(90)
    lista[0].update(custom_name=None, detected_name="Tele del salón")
    lista[1].update(detected_name=None, hostname=None, detected_model=None)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const con = (confianza) => {{
          const g = Object.assign({json.dumps(grupo)}, {{ confidence: confianza }});
          state.related = new Map([[1, g], [2, g]]);
          return sugerenciasNombre(state.byId.get(2)).map((s) => [s.valor, s.motivo]);
        }};
        return [con(90), con(60), serviceLabel({{ name: "_cmagent._tcp.local", port: 8443 }}), serviceLabel({{ name: "SMB", port: 445 }})];
    """)
    assert r == [[["Tele del salón", "lo dijo su otro registro"]], [], "Malla Wi‑Fi de Cudy · 8443", "SMB · 445"]


# --------------------------------------------------------------------------- #
# Lista: «Por revisar», marca de origen del nombre y «MAC privada» explicada
# --------------------------------------------------------------------------- #
@con_node
def test_por_revisar_es_lo_que_dice_el_servidor(js):
    # Qué cuenta (de esta semana, sin marcar, nunca esta PC) lo decide el servidor en needs_review y lo prueba
    # test_por_revisar.py. Aquí se comprueba que el panel no lo vuelve a calcular con la fecha ni la marca.
    r = js(f"""
        const hace = (dias) => new Date(Date.now() - dias * 86400e3).toISOString();
        __equipos([
          Object.assign({json.dumps(equipo(1, online=True, needs_review=True))}, {{ last_seen: hace(40) }}),
          {json.dumps(equipo(2, online=True, trust="mio", needs_review=False))},
          Object.assign({json.dumps(equipo(3, online=True, needs_review=False))}, {{ last_seen: hace(0) }}),
          {json.dumps(equipo(4, online=False, needs_review=True))},
          {json.dumps(equipo(5, online=True))},
        ]);
        return state.devices.filter(porRevisar).map((d) => d.id);
    """)
    assert r == [1, 4]


@con_node
def test_marca_de_origen_del_nombre(js):
    r = js(f"""
        __equipos([
          {json.dumps(equipo(1, name_source="tuyo", custom_name="PC de Ana"))},
          {json.dumps(equipo(2, name_source="deducido", detected_type="Apple (iPhone/iPad probable)"))},
          {json.dumps(equipo(3, name_source="deducido"))},
        ]);
        return [1, 2, 3].map((id) => nameSourceMark(state.byId.get(id)));
    """)
    assert "Nombre que le pusiste tú" in r[0] and "sr-only" in r[0]
    assert 'class="tag sup"' in r[1] and "deducido" in r[1]
    assert r[2] == ""          # «Sin identificar» no lleva marca: no hay nada que suponer


@con_node
def test_no_anuncia_nada_solo_cuando_el_servidor_lo_dice(js):
    # Revisor (MEDIDO): una MAC privada que SÍ ofrece servicios salía en la lista
    # como «no anuncia nada» mientras su pestaña decía «Ofrece servicios…».
    r = js(f"""
        __equipos([
          {json.dumps(equipo(1, is_random_mac=True, vendor_short="MAC aleatoria", unknown_reason="no_responde",
                             services=[{"name": "_companion-link._tcp.local.", "port": 0}]))},
          {json.dumps(equipo(2, is_random_mac=True, vendor_short="MAC aleatoria", unknown_reason="mac_privada_sin_senales"))},
        ]);
        return [subLine(state.byId.get(1)), subLine(state.byId.get(2))];
    """)
    assert "no anuncia nada" not in r[0] and "sin identificar" in r[0]
    assert r[1] == "Dirección cambiante · no anuncia nada"


@con_node
def test_mac_privada_se_explica_y_esta_pc_no(js):
    r = js(f"""
        __equipos([
          {json.dumps(equipo(1, is_random_mac=True, vendor_short="MAC aleatoria"))},
          {json.dumps(equipo(2, is_random_mac=True, vendor_short="MAC aleatoria", is_self=True))},
        ]);
        return [subLineHtml(state.byId.get(1)), subLineHtml(state.byId.get(2))];
    """)
    assert 'class="tip-btn"' in r[0] and "oculta su fabricante a propósito" in r[0]
    assert "tip-btn" not in r[1] and r[1].startswith("Esta PC")


@con_node
def test_alerta_de_equipo_nuevo_pregunta_si_lo_conoces(js):
    lista, grupo = _gemelos(92)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const g = {json.dumps(grupo)};
        state.related = new Map([[1, g], [2, g]]);
        const a = {{ timestamp: "2026-10-17T22:26:00+00:00" }};
        const sinMarcar = filaEquipoNuevo(a, state.byId.get(2));
        state.byId.get(2).trust = "casa";
        state.trustAqui.add(2);
        const marcado = filaEquipoNuevo(a, state.byId.get(2));
        return {{ sinMarcar, marcado }};
    """)
    assert 'data-trust="mio" data-trust-id="2"' in r["sinMarcar"]
    assert 'data-trust="desconocido" data-trust-id="2" data-trust-open' in r["sinMarcar"]
    assert "parece el mismo que" in r["sinMarcar"] and "IPHONE MARINA" in r["sinMarcar"]
    assert "Marcado: es de casa" in r["marcado"] and "Deshacer" in r["marcado"]
    assert "is-ok" in r["marcado"]


@con_node
def test_la_fila_de_equipo_nuevo_dice_si_su_aviso_esta_sin_leer(js):
    # Revisor: regresión; antes cada fila llevaba «Nueva» si su aviso estaba sin leer.
    lista, _ = _gemelos(92)
    r = js(f"""
        __equipos({json.dumps(lista)});
        const a = {{ timestamp: "2026-10-17T22:26:00+00:00", acknowledged: false, device_id: 2 }};
        return [filaEquipoNuevo(a, state.byId.get(2), true), filaEquipoNuevo(a, state.byId.get(2), false)];
    """)
    assert '<span class="tag accent">Nueva</span>' in r[0]
    assert "Nueva" not in r[1]


@con_node
def test_detalle_de_alerta_cuenta_equipos_y_sabe_cual_tiene_avisos_sin_leer(js):
    # R6 (MEDIDO): con 85 avisos de 2 equipos salían 2 filas y «y 5 más». Y el
    # cálculo de «Nueva» mira todos los avisos del equipo, no solo el último.
    lista, _ = _gemelos(92)
    avisos = [{"id": i, "alert_type": "new_device", "device_id": 1 + (i % 2), "severity": "info",
               "message": "x", "timestamp": f"2026-10-17T{10 + i // 60:02d}:{i % 60:02d}:00+00:00",
               "acknowledged": not (i == 0)} for i in range(85)]
    r = js(f"""
        __equipos({json.dumps(lista)});
        state.alerts = {json.dumps(avisos)};
        const g = groupAlerts(state.alerts)[0];
        renderAlertDetail(g);
        return __el("#alert-detail").innerHTML;
    """)
    assert r.count('class="al-dev') == 2
    assert " más" not in r
    # El aviso sin leer (id 0, el más antiguo) es del equipo 1: solo su fila lleva «Nueva».
    filas = r.split('<li class="al-dev')[1:]
    nuevas = [f for f in filas if 'class="tag accent">Nueva' in f]
    assert len(nuevas) == 1 and 'data-dev="1"' in nuevas[0]


@con_node
def test_detalle_de_alerta_deduplica_aunque_el_inventario_no_haya_llegado(js):
    # F5 (MEDIDO): con state.byId vacío, 100 avisos de 2 equipos daban 80 filas y
    # «y 20 equipos más».
    avisos = [{"id": i, "alert_type": "new_device", "device_id": 1 + (i % 2), "severity": "info",
               "message": "x", "timestamp": f"2026-10-17T{10 + i // 60:02d}:{i % 60:02d}:00+00:00",
               "acknowledged": True} for i in range(100)]
    r = js(f"""
        state.alerts = {json.dumps(avisos)};
        renderAlertDetail(groupAlerts(state.alerts)[0]);
        return __el("#alert-detail").innerHTML;
    """)
    assert r.count("<li>") == 2 and " más" not in r


# --------------------------------------------------------------------------- #
# Contrato: el título que arma el servidor y el icono del panel dicen lo mismo
# --------------------------------------------------------------------------- #
_CATEGORIA_DE_KIND = {"camera": "Cámara", "console": "Consola", "printer": "Impresora", "network": "Router",
                      "tv": "TV", "speaker": "Altavoz", "mobile": "Teléfono", "computer": "Computadora",
                      "storage": "NAS", "iot": "Dispositivo IoT", "unknown": None}


def _etiquetas_de_tipo() -> list[str]:
    """Todas las etiquetas de tipo que puede producir el motor (los literales de
    agent/*.py con forma de tipo), más las vistas en la base real y las del editor."""
    from pathlib import Path
    raiz = Path(__file__).resolve().parents[1]
    patron = re.compile(r'"((?:Camara|Cámara|Grabador|Videoportero|PC |Red \(|Router|TV|Apple|Impresora|Consola|NAS|'
                        r'Altavoz|Smart TV|Movil|Móvil|IoT|SBC|Seguridad|Hisense|Amazon|Google|Samsung|Xiaomi|Huawei|'
                        r'Game|Echo|Chromecast|Roku|Sonos)[^"\n]{0,50})"')
    etiquetas = set()
    for archivo in (raiz / "agent").glob("*.py"):
        etiquetas.update(patron.findall(archivo.read_text(encoding="utf-8")))
    etiquetas.update({
        "Huawei (movil/red)", "IoT / Echo / Fire", "TV / Streaming (Google Cast)", "PC / laptop (NIC)",
        "Videoportero (exterior)", "Red (router/AP TP-Link)", "Game console", "TP-Link AP", "AirTunes speaker",
        "Teléfono / tablet", "Computadora", "TV / multimedia", "Router / red", "Altavoz / audio inteligente",
        "NAS / almacenamiento", "IoT / hogar",
    })
    return sorted(e for e in etiquetas if not e.startswith("Esta PC "))


@con_node
def test_categoria_del_servidor_y_classify_del_panel_coinciden(js):
    # Revisor (MEDIDO): «Game console» no tenía categoría en el servidor pero el
    # panel la pintaba como consola; «AirTunes speaker» era Altavoz en uno y TV en
    # el otro. Un título «Sin identificar · .x» con icono de consola confunde.
    from agent.identity_explain import categoria
    etiquetas = _etiquetas_de_tipo()
    assert len(etiquetas) > 80, len(etiquetas)          # la prueba recorre de verdad
    kinds = js(f"return {json.dumps(etiquetas)}.map((t) => classify({{ detected_type: t }}));")
    distintas = [(t, categoria(t), _CATEGORIA_DE_KIND[k]) for t, k in zip(etiquetas, kinds)
                 if categoria(t) != _CATEGORIA_DE_KIND[k]]
    assert not distintas, distintas


# --------------------------------------------------------------------------- #
# Estáticas: lo que no debe perderse del marcado y del estilo
# --------------------------------------------------------------------------- #
def test_marcado_del_lienzo_esta_en_el_panel():
    for fragmento in ('data-seg="revisar"', 'id="seg-n-revisar"', 'id="owner-filter"', 'id="dw-trust"',
                      'id="edit-type"', 'id="edit-owner"', 'id="edit-trust-set"', 'name="edit-trust"',
                      'id="edit-name-warn"', 'id="edit-suggest"', 'id="tip"', 'id="name-legend"',
                      'symbol id="i-spin"'):
        assert fragmento in INDEX, fragmento


def test_estilos_distinguen_por_forma_y_no_solo_por_color():
    assert re.search(r"\.tag\.sup\{[^}]*dashed", CSS)               # deducido: borde discontinuo
    assert re.search(r"\.dev-ico\.unk\{[^}]*var\(--off\)", CSS)     # desconocido: aro, sin relleno
    assert re.search(r"\.id-sum\.conj\{[^}]*dashed", CSS)           # conjetura: discontinuo
    assert ".trust-opt:has(input:checked)" in CSS
    assert re.search(r"@media \(max-width:860px\)\{\s*\.trust-btn,[^}]*min-height:44px", CSS)
    assert "is-zero" in CSS and 'classList.toggle("is-zero"' in APP_JS


@con_node
@pytest.mark.parametrize("aviso", [None, "Guardado, pero ahora mismo no se puede escuchar: abre la aplicación como administrador."])
def test_empezar_a_escuchar_se_hace_con_un_boton_y_dice_si_no_se_pudo(js, aviso):
    r = js(f"""
        const sale = [], dichos = [];
        api = async (u, o) => {{ sale.push([u, o && o.body]); return {{ passive_dhcp: true, warning: {json.dumps(aviso)} }}; }};
        toast = (t, tono) => dichos.push([t, tono]);
        loadStatus = async () => {{ sale.push(["estado"]); }}; renderDrawerIdentidad = () => {{ sale.push(["pinta"]); }};
        await acciones["id-escuchar"]({{ dataset: {{ va: "1" }} }});
        return {{ sale, dichos }};
    """)
    assert r["sale"] == [["/api/preferences", '{"changes":{"passive_dhcp":true}}'], ["estado"], ["pinta"]]
    assert r["dichos"][0] == [aviso, "bad"] if aviso else r["dichos"][0][1] == "good"


@con_node
def test_en_el_telefono_un_titulo_deducido_no_repite_la_marca_debajo(js):
    """El título «Marca · Tipo · .20» ya lo dice: repetirlo debajo solo alargaba la lista. Con dueño, sí se enseña."""
    filas = [equipo(20, display_name="Tuya · IoT · .20", name_source="deducido"), equipo(21, display_name="Sin identificar · .21"),
             equipo(22, display_name="Tuya · IoT · .22", name_source="deducido", owner="Ana"),
             equipo(23, display_name="Tele del salón", name_source="tuyo")]
    r = js(f"""
        let html = ""; paint = (el, h) => {{ if (h.includes("<tr ")) html = h; }};
        const filas = prepareDevices({json.dumps(filas)});
        renderTable(filas, filas);
        return html.split("<tr ").slice(1).map((f) => f.includes('cell-sub repite"'));
    """)
    assert r == [True, True, False, False]


@con_node
def test_el_router_no_se_nombra_dos_veces(js):
    r = js("""
        const con = (n) => { state.devices = [{ id: 1, ip: "10.0.0.1", online: true, display_name: n }]; return netCardGatewayHtml("10.0.0.1", null); };
        return [con("Router · .1"), con("ROUTER del pasillo"), con("Huawei · .1"), con("Routerboard")].map((h) => h.match(/>([^<]*)</)[1]);
    """)
    assert r == ["Router", "ROUTER del pasillo", "Router Huawei", "Router Routerboard"]
