"""Panel: lo que la auditoria de uso del 22-dic-2026 encontro y no pide rediseño.

Se ejecuta el app.js real en Node con el arnes de test_revision_panel.
"""
from __future__ import annotations

import json
import re

from test_revision_panel import con_node, equipo, js  # noqa: F401

J = json.dumps
AVISO = {"id": 1, "acknowledged": False, "severity": "critical", "device_id": None,
         "created_at": "2026-12-22T10:00:00+00:00"}
SPOOF = {**AVISO, "alert_type": "arp_spoof_detected",
         "message": "Posible ARP spoofing del gateway 192.168.0.1: de A4:AA:AA:AA:AA:AA a B8:BB:BB:BB:BB:BB"}


def _atencion(js, equipos, **estado):  # noqa: F811
    asignar = "".join(f"state.{k} = {J(v)};" for k, v in estado.items())
    return js(f"__equipos({J(equipos)}); {asignar} renderOverview();"
              'return __el("#attention").innerHTML;')


# --- «no se sabe» no es «no está» ------------------------------------------ #
@con_node
def test_un_equipo_que_no_se_puede_ver_no_sale_como_sin_conexion(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1, online=False),
                      equipo(2, online=False, presence_unknown="esta PC está en otra red")])});
        return state.devices.map(statusCell);
    """)
    assert "Sin conexión" in r[0] and "No se sabe" not in r[0]
    assert "No se sabe" in r[1] and "esta PC está en otra red" in r[1]


@con_node
def test_un_vigilado_que_no_se_puede_ver_no_cuenta_como_caido(js):  # noqa: F811
    r = _atencion(js, [equipo(1, online=False, is_watched=True, trust="mio", unknown_reason=None,
                              presence_unknown="la aplicación no está escaneando")])
    assert "No se puede comprobar 1 equipo vigilado" in r
    assert "la aplicación no está escaneando" in r
    assert "sin conexión" not in r


# --- portada --------------------------------------------------------------- #
@con_node
def test_la_portada_avisa_de_un_desconocido_conectado(js):  # noqa: F811
    r = _atencion(js, [equipo(1, trust="desconocido", unknown_reason=None),
                       equipo(2, trust="mio", unknown_reason=None)])
    assert "Equipo 1 está conectado y lo marcaste como «No lo conozco»" in r
    assert "Equipo 2" not in r
    assert "Nada que atender" not in r


@con_node
def test_un_desconocido_ausente_o_bloqueado_no_alarma(js):  # noqa: F811
    r = _atencion(js, [equipo(1, trust="desconocido", online=False, unknown_reason=None),
                       equipo(2, trust="desconocido", is_blocked=True, unknown_reason=None)])
    assert "No lo conozco" not in r


@con_node
def test_sin_ningun_escaneo_no_se_dice_que_todo_va_bien(js):  # noqa: F811
    sin = _atencion(js, [], overview={"scanner": {"last_scan_at": None}})
    con = _atencion(js, [], overview={"scanner": {"last_scan_at": "2026-12-22T10:00:00+00:00"}})
    assert "Todavía no hay datos" in sin and "Nada que atender" not in sin
    assert "Nada que atender" in con


@con_node
def test_la_portada_y_la_pestana_cuentan_igual_los_sin_identificar(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1, unknown_reason="no se deja ver", trust="mio"),
                      equipo(2, unknown_reason="no se deja ver", trust="mio"),
                      equipo(3, unknown_reason=None, trust="mio")])});
        renderOverview();
        return {{ n: segmentCounts().unknown, html: __el("#attention").innerHTML }};
    """)
    assert r["n"] == 2
    assert re.search(r"\b2 equipos sin identificar", r["html"])


@con_node
def test_un_corte_de_internet_sale_el_primero(js):  # noqa: F811
    """El lienzo aprobado lo pone en el bloque de arriba, en grande y con qué hacer, y no lo repite en la lista."""
    net = {"status": "proveedor", "title": "Falla tu proveedor de internet",
           "explanation": "El router contesta.", "action": "Llama a tu proveedor.",
           "measured_at": "2026-12-22T10:05:00+00:00", "outage": {"started_at": "2026-12-22T10:00:00+00:00"}}
    r = js(f"""__equipos({J([equipo(1, trust="desconocido", unknown_reason=None)])}); state.internet = {J(net)};
        renderOverview(); return {{ arriba: vistaInternet(state.internet), lista: __el("#attention").innerHTML }};""")
    assert r["arriba"]["titulo"] == "Falla tu proveedor de internet" and r["arriba"]["hacer"] == "Llama a tu proveedor."
    assert r["arriba"]["desde"].startswith("Desde ") and r["arriba"]["vivo"] == "corte"
    assert "Falla tu proveedor" not in r["lista"] and "No lo conozco" in r["lista"]


@con_node
def test_con_internet_bien_o_sin_medir_no_se_dice_nada(js):  # noqa: F811
    for net in ({"status": "ok", "title": "Internet funciona"},
                {"status": None, "title": "Aún no se ha medido la conexión"}):
        assert net["title"] not in _atencion(js, [], internet=net)


# --- actividad y ausencias -------------------------------------------------- #
@con_node
def test_una_baja_deducida_no_se_cuenta_como_vista(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])});
        const e = (inferred) => ({{ event_type: "disconnected", device_id: 1, name: "TV", inferred,
          timestamp: "2026-12-22T10:00:00+00:00" }});
        state.overview = {{ activity: [e(true), e(false)] }};
        renderActivity();
        return __el("#activity").innerHTML;
    """)
    assert r.count("ya no estaba") == 1 and r.count("se desconectó") == 1
    assert r.count("con la aplicación cerrada") == 1


AUSENCIA = {"from": "2026-12-22T06:22:00+00:00", "to": "2026-12-22T09:22:00+00:00",
            "seconds": 10800, "ongoing": False, "clipped": False}
SESION = {"active": False, "connected_at": "2026-12-21T00:00:00+00:00",
          "disconnected_at": "2026-12-22T06:22:00+00:00", "duration_seconds": 100}


@con_node
def test_la_ficha_dice_cuanto_duro_cada_caida(js):  # noqa: F811
    r = js(f"""
        const s = {J(SESION)}, a = {J(AUSENCIA)};
        return [[0], [3600], [10800]].map(([u]) => ausenciaHtml(s, [{{ ...a, unknown_seconds: u }}]))
          .concat(ausenciaHtml(s, []), ausenciaHtml({{ ...s, active: true }}, [{{ ...a, unknown_seconds: 0 }}]));
    """)
    assert "Sin conexión 3 h" in r[0] and "sin comprobar" not in r[0]
    assert "Sin conexión 3 h" in r[1] and "1 h sin comprobar" in r[1]
    assert "No se sabe" in r[2] and "Sin conexión" not in r[2]
    assert r[3] == "" and r[4] == "", "sin dato del servidor no se afirma nada"


@con_node
def test_un_hueco_mas_viejo_que_lo_consultado_no_se_calla(js):  # noqa: F811
    r = js(f"""
        const s = {J({**SESION, "disconnected_at": "2026-10-18T17:00:00+00:00"})};
        const a = {{ ...{J(AUSENCIA)}, from: "2026-11-22T17:00:00+00:00", seconds: 2592000, clipped: true }};
        return [ausenciaHtml(s, [{{ ...a, unknown_seconds: 2592000 }}], s), ausenciaHtml(s, [{{ ...a, unknown_seconds: 0 }}], s),
          ausenciaHtml(s, [{{ ...a, unknown_seconds: 0 }}], null)];
    """)
    assert "No se sabe" in r[0] and "18 oct" in r[0]
    assert "Sin conexión al menos 30 d" in r[1]
    assert r[2] == "", "solo la ultima sesion anterior a la ventana"


@con_node
def test_la_mediana_actual_no_usa_mediciones_viejas(js):  # noqa: F811
    r = js(f"""
        const hace = (min) => new Date(Date.now() - min * 60e3).toISOString();
        const caso = (min) => {{
          __equipos([{{ ...{J(equipo(1, latency_ms=41.0))}, metric_at: hace(min) }}]);
          renderOverview(); return __el("#kpis").innerHTML;
        }};
        return [caso(2), caso(90 * 24 * 60)];
    """)
    assert "41" in r[0], "el caso no prueba nada si no sale con una reciente"
    assert "41" not in r[1]
    assert "sin mediciones recientes" in r[1] and "contesta" not in r[1], "no medir no es no contestar"


# --- recorrer la lista -------------------------------------------------------- #
@con_node
def test_siguiente_no_vuelve_atras_al_marcar_en_por_revisar(js):  # noqa: F811
    """Saltar el 2, marcar el 3 y pulsar «siguiente» tiene que llevar al 4."""
    r = js(f"""
        __equipos({J([equipo(i, unknown_reason=None, needs_review=True) for i in range(1, 6)])});
        // Al marcar, la fila que devuelve el servidor trae la marca y que ya no está por revisar.
        const marca = (id) => aplicarFila(id, {{ trust: "mio", needs_review: false }});
        fetchDrawerDetail = async () => {{}};
        state.segment = "revisar";
        const orden = visibleDevices().map((d) => d.id);
        openDrawer(orden[2]);
        marca(orden[2]);
        stepDrawer(1);
        const adelante = state.drawerId;
        marca(adelante);
        stepDrawer(-1);
        return {{ orden, adelante, atras: state.drawerId, quedan: visibleDevices().length }};
    """)
    assert r["quedan"] == 3, "el caso no prueba nada si el equipo marcado sigue en la lista"
    assert r["adelante"] == r["orden"][3]
    assert r["atras"] == r["orden"][1]


@con_node
def test_al_acabar_la_lista_lo_dice(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1, unknown_reason=None, needs_review=True)])});
        fetchDrawerDetail = async () => {{}};
        state.segment = "revisar";
        const antes = visibleDevices().length;
        openDrawer(1); aplicarFila(1, {{ trust: "mio", needs_review: false }}); stepDrawer(1);
        return {{ antes, avisos: __avisos, id: state.drawerId }};
    """)
    assert r["antes"] == 1, "el caso no prueba nada si la lista ya estaba vacía"
    assert r["avisos"] == [["No queda ningún equipo en esta lista", "good"]] and r["id"] == 1


@con_node
def test_en_el_movil_la_ficha_abierta_deja_fuera_a_la_pagina_de_debajo(js):  # noqa: F811
    """La ficha ocupa toda la pantalla: el tabulador y el lector no deben entrar en lo que no se ve."""
    r = js(f"""
        __equipos({J([equipo(1)])});
        fetchDrawerDetail = async () => {{}};
        const fuera = () => [".skip-link", ".sidebar", ".main-col", ".barra5"].map((s) => __el(s).inert);
        const vez = (estrecha) => {{ globalThis.matchMedia = (q) => ({{ matches: estrecha && q === "(max-width:860px)" }}); openDrawer(1); const abierta = fuera(); closeDrawer(); return [abierta, fuera()]; }};
        return {{ movil: vez(true), ancha: vez(false) }};
    """)
    assert r["movil"] == [[True] * 4, [False] * 4], "al cerrar, la página vuelve"
    assert r["ancha"] == [[False] * 4] * 2, "al lado de la lista se usan las dos a la vez"


# --- alertas ------------------------------------------------------------------ #
@con_node
def test_la_alerta_de_suplantacion_se_entiende_y_ofrece_las_dos_salidas(js):  # noqa: F811
    r = js(f"""
        __equipos([]);
        state.view = "alertas"; state.alerts = [{J(SPOOF)}];
        state.overview = {{ self_device_ids: [], alerts_unread: {{ total: 1, critical: 1, warning: 0, info: 0 }} }};
        const g = groupAlerts(state.alerts)[0];
        state.alertKey = g.key;
        renderAlertsView();
        const html = __el("#alert-detail").innerHTML;
        __respuestas["POST /api/defense/baseline"] = {{ body: {{}} }};
        __respuestas["POST /api/alerts/ack"] = {{ body: {{ acknowledged: 1 }} }};
        await routerNuevo(g.key);
        const rutas = __peticiones.map((p) => `${{p.metodo}} ${{p.ruta}}`);
        __peticiones.length = 0; __respuestaDialogo = false;
        await routerNuevo(g.key);
        return {{ info: describeAlertGroup(g), html, rutas, cancelado: __peticiones.length }};
    """)
    assert r["info"]["title"] == "Algo podría estar haciéndose pasar por tu router"
    assert "contraseñas" in r["info"]["explain"]
    assert "Cambié de router" in r["html"] and "No lo cambié" in r["html"]
    assert "POST /api/defense/baseline" in r["rutas"]
    assert r["cancelado"] == 0, "cancelar no reconoce al router nuevo"


@con_node
def test_ninguna_alerta_del_servidor_ensena_su_codigo_interno(js):  # noqa: F811
    from api.routers.overview import ALERT_TITLES
    r = js(f"""
        __equipos({J([equipo(1)])});
        return {J(sorted(ALERT_TITLES))}.map((t) => [t, describeAlertGroup(groupAlerts([
          {{ ...{J(AVISO)}, alert_type: t, device_id: 1, message: "Texto del aviso" }}])[0]).title]);
    """)
    assert len(r) >= 6
    for tipo, titulo in r:
        assert tipo not in titulo and "_" not in titulo, (tipo, titulo)


@con_node
def test_la_alerta_de_caida_dice_si_ya_volvio(js):  # noqa: F811
    r = js(f"""
        const caso = (online) => {{
          __equipos([{{ ...{J(equipo(1, is_watched=True))}, online, connected_since: "2026-12-22T09:22:00+00:00" }}]);
          return describeAlertGroup(groupAlerts([{{ ...{J(AVISO)}, alert_type: "device_down", device_id: 1,
            message: "Sin respuesta desde hace 5 min" }}])[0]);
        }};
        return [caso(true), caso(false)];
    """)
    assert r[0]["title"].endswith("se desconectó y ya volvió") and "En línea desde" in r[0]["lead"]
    assert r[1]["title"].endswith("se desconectó")
    assert all("Sin respuesta desde hace 5 min" in x["lead"] for x in r)


# --- reglas --------------------------------------------------------------------- #
REGLA = {"id": 7, "rule_type": "schedule", "device_id": 1, "device_group": None, "active": True,
         "schedule_start": "21:00", "schedule_end": "06:30", "days_of_week": "0,1,2"}


@con_node
def test_el_horario_dice_que_la_pc_debe_seguir_encendida(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1, is_random_mac=True), equipo(2)])});
        document.querySelectorAll = (s) => (s === ".dow:checked" ? [0, 1].map((n) => ({{ value: String(n) }})) : []);
        __el("#rule-start").value = "22:00"; __el("#rule-end").value = "07:00";
        return [1, 2].map((id) => {{ __el("#rule-target").value = `dev:${{id}}`; renderRulePreview();
          return __el("#rule-preview").innerHTML; }});
    """)
    assert all("mientras esta PC esté encendida" in x and "datos del móvil" in x for x in r)
    assert "cambiar de dirección" in r[0] and "cambiar de dirección" not in r[1]


@con_node
def test_una_regla_en_pausa_no_dice_que_bloquea(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])});
        return [true, false].map((active) => {{ const x = {{ ...{J(REGLA)}, active }};
          return {{ estado: ruleState(x), fila: ruleRow(x) }}; }});
    """)
    assert "Pausar" in r[0]["fila"] and "Editar" in r[0]["fila"]
    assert "Reanudar" in r[1]["fila"]
    assert r[1]["estado"]["blocking"] is False and "En pausa" in r[1]["estado"]["text"]


@con_node
def test_pausar_y_editar_mandan_solo_lo_que_cambia(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])});
        state.rules = [{J(REGLA)}];
        __respuestas["PATCH /api/rules/7"] = {{ body: {J(REGLA)} }};
        __respuestas["GET /api/rules"] = {{ body: [{J(REGLA)}] }};
        await pauseRule(7);
        const pausa = __peticiones.find((p) => p.metodo === "PATCH").cuerpo;
        __peticiones.length = 0;
        editRule(7);
        const abierto = {{ destino: __el("#rule-target").value, desde: __el("#rule-start").value,
          boton: __el("#rule-submit").textContent, fijo: __el("#rule-target").disabled }};
        document.querySelectorAll = (s) => (s === ".dow:checked" ? [0, 4].map((n) => ({{ value: String(n) }})) : []);
        __el("#rule-end").value = "08:00";
        await createRule({{ preventDefault() {{}} }});
        return {{ pausa, abierto, envios: __peticiones.filter((p) => p.metodo !== "GET"),
          despues: __el("#rule-submit").textContent, editando: state.editingRule }};
    """)
    assert r["pausa"] == {"active": False}
    assert r["abierto"] == {"destino": "dev:1", "desde": "21:00", "boton": "Guardar cambios", "fijo": True}
    assert r["envios"] == [{"metodo": "PATCH", "ruta": "/api/rules/7", "cuerpo": {
        "schedule_start": "21:00", "schedule_end": "08:00", "days_of_week": "0,4"}}]
    assert r["editando"] is None and r["despues"] == "Crear regla"


# --- avisos y paleta --------------------------------------------------------------- #
@con_node
def test_un_canal_incompleto_no_sale_activo(js):  # noqa: F811
    r = js("""
        __respuestas["GET /api/notifications"] = { body: { missing: { telegram: "Falta el código del bot" },
          config: { telegram: { enabled: true, chat_id: "987" }, ntfy: {}, email: {} } } };
        await loadNotif();
        return { hay: state.hayAvisos, texto: __el("#ch-st-tg").textContent };
    """)
    assert r["texto"] == "No puede avisar: falta el código del bot"
    assert r["hay"] is False, "vigilar un equipo no avisaria a nadie"


@con_node
def test_la_prueba_de_avisos_dice_por_que_fallo(js):  # noqa: F811
    r = js("""
        __respuestas["PUT /api/notifications"] = { body: {} };
        __respuestas["GET /api/notifications"] = { body: { config: { telegram: {}, ntfy: {}, email: {} } } };
        __respuestas["POST /api/notifications/test"] = { body: { results: [
          { backend: "telegram", ok: false, reason: "el token no es correcto" }, { backend: "ntfy", ok: true }] } };
        await testNotif();
        return __avisos;
    """)
    assert r[-1] == ["Telegram: el token no es correcto (el otro canal sí llegó)", "bad"]


@con_node
def test_la_paleta_encuentra_los_ajustes_por_lo_que_uno_escribiria(js):  # noqa: F811
    r = js("""
        __equipos([]);
        return Object.fromEntries(["notificaciones", "telegram", "limites", "respaldo", "mbps", "zzz"]
          .map((q) => [q, construirPaleta(q).filter((x) => x.texto).map((x) => x.texto)]));
    """)
    assert "Ajustes: avisos en el móvil" in r["notificaciones"]
    assert "Ajustes: avisos en el móvil" in r["telegram"]
    assert "Ajustes: qué no puede hacer la aplicación" in r["limites"], "sin tilde tambien"
    assert any("Copias" in x for x in r["respaldo"]) and any("velocidad" in x for x in r["mbps"])
    assert r["zzz"] == []


def test_las_secciones_de_la_paleta_existen():
    from test_revision_panel import APP_JS, INDEX
    ids = set(re.findall(r'goToSetting\("([a-z-]+)"\)', APP_JS))
    assert len(ids) >= 6
    assert not [i for i in ids if f'id="{i}"' not in INDEX]
