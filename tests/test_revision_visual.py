"""Lo que la revision visual del 22-dic-2026 encontro en el panel y se arregla sin rediseño.

El app.js real se ejecuta en Node con el arnes de test_revision_panel; los
estilos se comprueban en styles.css. Cada prueba lleva el numero del hallazgo.
"""
from __future__ import annotations

import json
import re

import pytest

from test_revision_panel import APP_JS, CSS, INDEX, con_node, equipo, js  # noqa: F401

J = json.dumps
SIN_ADMIN = {"can_control": False, "can_scan": True, "is_admin": False}
CON_ADMIN = {"can_control": True, "can_scan": True, "is_admin": True}
REGLA = {"id": 7, "rule_type": "schedule", "device_id": 1, "device_group": None, "active": True,
         "schedule_start": "22:00", "schedule_end": "07:00", "days_of_week": "0,1,2,3,4"}


def _estado(capacidades=CON_ADMIN, regla=7, **extra) -> dict:
    horario = {"rule_id": regla, "currently_blocking": False, "next_change_blocks": True,
               "next_change_at": "2030-01-07T22:00:00-05:00", "applied_device_ids": []}
    return {"capabilities": capacidades, "config": {}, "scanner": {},
            "rule_enforcement": {"status": "inactive", "active_device_ids": [], "pending": [],
                                 "schedules": [horario]}, **extra}


# --- H1: la portada dice si hay internet, falla o no se sabe ----------------- #
@con_node
@pytest.mark.parametrize("internet, dice, nota, clase", [
    ({"status": "ok", "title": "Internet funciona", "measured_at": "2026-12-22T10:00:00+00:00",
      "internet": {"ok": True, "ms": 21.0}}, "Funciona", "", "bien"),
    ({"status": "proveedor", "title": "Falla tu proveedor de internet",
      "outage": {"started_at": "2026-12-22T10:00:00+00:00"}}, "No hay", "desde ", "mal"),
    ({"status": None, "title": "Aún no se ha medido la conexión"}, "No se sabe", "", "nose"),
    (None, "No se sabe", "", "nose"),
])
def test_h1_la_primera_cifra_es_internet(js, internet, dice, nota, clase):  # noqa: F811
    html = js(f'__equipos({J([equipo(1)])}); state.internet = {J(internet)}; renderOverview();'
              'return __el("#kpis").innerHTML;')
    primera = html.split("</button>")[0]
    assert "Internet" in primera
    valor = re.search(r'class="cifra-v ([^"]*)"[^>]*>([^<]*)<', primera)
    assert (valor.group(1), valor.group(2)) == (clase, dice)
    assert nota in primera and ("<small>" in primera) is bool(nota)


@con_node
def test_h1_con_la_vigilancia_apagada_se_ve_la_latencia_de_siempre(js):  # noqa: F811
    html = js(f'__equipos({J([equipo(1)])}); state.internet = {{enabled: false, status: null, title: "Vigilancia apagada"}};'
              'renderOverview(); return __el("#kpis").innerHTML;')
    assert "Tarda en responder" in html and "Internet" not in html and "No se sabe" not in html


@con_node
def test_h1_la_cifra_se_repinta_cuando_internet_vuelve_o_cambia_su_medida(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])}); state.view = "resumen";
        const llega = (status, ms) => {{ ponerInternet({{ status, title: "x", measured_at: "2026-12-22T10:00:00+00:00",
          router: {{ ok: true, ms }}, internet: {{ ms }} }}); return __el("#kpis").innerHTML; }};
        return [llega("proveedor", 20), llega("ok", 20), llega("ok", 80)];
    """)
    assert "No hay" in r[0] and "20 ms" in r[0]
    assert "Funciona" in r[1] and "No hay" not in r[1]
    assert "80 ms" in r[2] and "20 ms" not in r[2]


# --- H2: sin administrador no se promete un corte ---------------------------- #
@con_node
def test_h2_sin_administrador_el_horario_no_promete_cortar(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])});
        const regla = {J(REGLA)};
        state.status = {J(_estado(SIN_ADMIN))};
        const sin = [ruleCreatedNotice(regla, state.status.rule_enforcement), ruleState(regla), ruleRow(regla)];
        state.status = {J(_estado(CON_ADMIN))};
        return {{ sin, con: [ruleCreatedNotice(regla, state.status.rule_enforcement), ruleState(regla)] }};
    """)
    aviso, estado, fila = r["sin"]
    assert aviso["kind"] == "warn" and "administrador" in aviso["text"] and "Empieza" not in aviso["text"]
    assert estado["cls"] == "pend" and "no cortará" in estado["text"] and "administrador" in estado["note"]
    assert "Próximo bloqueo" not in fila
    assert r["con"][0]["kind"] == "good" and "Empieza" in r["con"][0]["text"]
    assert r["con"][1]["text"].startswith("Próximo bloqueo")


@con_node
def test_h2_el_dialogo_de_bloquear_lo_dice_antes_de_confirmar(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1), equipo(2)])}); __respuestaDialogo = false;
        state.status = {J(_estado(SIN_ADMIN))};
        await toggleBlock(1);
        state.status = {J(_estado(CON_ADMIN))};
        await toggleBlock(1);
        return __dialogos.map((d) => d.texto);
    """)
    assert "no cortará nada" in r[0] and "Ejecutar como administrador" in r[0]
    assert "se quedará sin acceso a internet" in r[1] and "administrador" not in r[1]


# --- H5: el historial borrado no es «0 en total» ----------------------------- #
@con_node
def test_h5_lo_anterior_a_la_retencion_no_se_cuenta_como_total(js):  # noqa: F811
    def ver(primera):
        return js(f"""
            __equipos({J([equipo(1, online=False)])});
            state.status = {{ config: {{ retention_days: 30 }} }};
            state.drawerId = 1; state.drawerDetail = {{ detail: {{ first_seen: {primera}, sessions: [],
              connection_count: 0, connections_24h: 0, connections_7d: 0 }} }};
            renderDrawerActividad();
            return __el("#dwp-actividad").innerHTML;
        """)
    viejo, nuevo = (ver(f"new Date(Date.now() - {dias} * 864e5).toISOString()") for dias in (40, 1))
    assert "0 en los últimos 30 días" in viejo and "en total" not in viejo
    assert "No hay conexiones anotadas" in viejo and "lo anterior ya se borró" in viejo and "No se conectó" not in viejo
    assert "Aún no hay sesiones" not in viejo
    assert "No consta en los últimos 30 días" in viejo
    assert "0 en total" in nuevo and "Aún no hay sesiones" in nuevo


async def test_h5_el_servidor_dice_cuantos_dias_guarda(client, app):
    config = (await client.get("/api/status")).json()["config"]
    assert config["retention_days"] == app.state.config.retention_days


# --- H7: dos reglas iguales y pausar una de las dos -------------------------- #
@pytest.mark.parametrize("dias", ["0,1,2,3,4", "4,3,2,1,0"])
async def test_h7_un_horario_identico_no_se_guarda_dos_veces(client, app, seed, dias):
    base = {k: v for k, v in REGLA.items() if k not in ("id", "active", "device_group")}
    base["device_id"] = seed(app).device_id
    primera = await client.post("/api/rules", json=base)
    assert primera.status_code == 201, primera.text
    otra = await client.post("/api/rules", json={**base, "days_of_week": dias})
    assert otra.status_code == 409 and "mismo horario" in otra.json()["detail"]
    distinta = await client.post("/api/rules", json={**base, "schedule_end": "08:00"})
    assert distinta.status_code == 201
    igualada = await client.patch(f"/api/rules/{distinta.json()['id']}", json={"schedule_end": "07:00"})
    assert igualada.status_code == 409
    misma = await client.patch(f"/api/rules/{primera.json()['id']}", json={"schedule_end": "07:00"})
    assert misma.status_code == 200                # guardarla sin cambios no choca consigo misma
    await client.patch(f"/api/rules/{primera.json()['id']}", json={"active": False})
    pausada = await client.post("/api/rules", json=base)
    assert pausada.status_code == 409 and "en pausa" in pausada.json()["detail"]


@con_node
def test_h7_al_pausar_se_avisa_del_otro_horario(js):  # noqa: F811
    otra = {**REGLA, "id": 8, "schedule_start": "21:00"}
    r = js(f"""
        __equipos({J([equipo(1), equipo(2)])});
        const regla = {J(REGLA)};
        const con = (rs) => {{ state.rules = rs; return rulePausedNotice(regla, {{ active_device_ids: [] }}); }};
        return [con([regla, {J(otra)}]), con([regla]), con([regla, {J({**otra, "active": False})}]),
                con([regla, {J({**otra, "device_id": 2})}])];
    """)
    assert r[0]["kind"] == "warn" and "21:00–07:00" in r[0]["text"] and "tiene internet" not in r[0]["text"]
    assert all(x["kind"] == "good" and "tiene internet" in x["text"] for x in r[1:])


@con_node
def test_h7_tras_guardar_se_vacia_el_equipo(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])}); state.status = {J(_estado())};
        __el("#rule-target").value = "dev:1"; __el("#rule-start").value = "22:00"; __el("#rule-end").value = "07:00";
        draftRule = () => ({{ target: __el("#rule-target").value, mode: "schedule", start: "22:00", end: "07:00", days: [0] }});
        const fallo = {{ status: 409, body: {{ detail: "Ya tiene ese mismo horario." }} }};
        __respuestas["POST /api/rules"] = fallo;
        await createRule({{ preventDefault() {{}} }});
        const trasFallo = __el("#rule-target").value;
        __respuestas["POST /api/rules"] = {{ status: 201, body: {J(REGLA)} }};
        await createRule({{ preventDefault() {{}} }});
        return {{ trasFallo, trasGuardar: __el("#rule-target").value, avisos: __avisos }};
    """)
    assert r["trasFallo"] == "dev:1" and r["trasGuardar"] == ""
    assert r["avisos"][0] == ["Ya tiene ese mismo horario.", "warn"]


# --- H8: «Desde» igual a «Hasta» es el día entero y se dice ------------------ #
@con_node
def test_h8_la_misma_hora_se_explica_y_se_confirma(js):  # noqa: F811
    r = js(f"""
        __equipos({J([equipo(1)])}); state.status = {J(_estado())};
        const borrador = {{ target: "dev:1", mode: "schedule", start: "07:00", end: "07:00", days: [0, 1, 2, 3, 4] }};
        draftRule = () => borrador;
        renderRulePreview();
        const vista = __el("#rule-preview").innerHTML;
        __respuestaDialogo = false;
        await createRule({{ preventDefault() {{}} }});
        const sinConfirmar = __peticiones.length;
        __respuestaDialogo = true; __respuestas["POST /api/rules"] = {{ status: 201, body: {J(REGLA)} }};
        await createRule({{ preventDefault() {{}} }});
        return {{ vista, sinConfirmar, dialogo: __dialogos[0], enviado: __peticiones.some((p) => p.metodo === "POST"),
                  fila: ruleRow({J({**REGLA, "schedule_start": "07:00", "schedule_end": "07:00"})}) }};
    """)
    assert "todo el día" in r["vista"] and "de 07:00 a 07:00" not in r["vista"]
    assert r["sinConfirmar"] == 0 and "24 horas" in r["dialogo"]["texto"]
    assert r["enviado"] is True
    assert "todo el día" in r["fila"] and "07:00–07:00" not in r["fila"]


def test_h8_el_servidor_tambien_dice_todo_el_dia():
    from api.routers.rules import describir_regla
    texto = describir_regla({**REGLA, "schedule_start": "00:00", "schedule_end": "00:00"})
    assert "todo el día" in texto and "00:00" not in texto
    assert "de 22:00 a 07:00" in describir_regla(REGLA)


# --- H10: esta PC no es un intruso ------------------------------------------- #
@con_node
def test_h10_la_falsa_alarma_de_esta_pc_no_sale_como_critica(js):  # noqa: F811
    yo = equipo(1, mac="B8:BB:BB:BB:BB:BB", trust="mio", unknown_reason=None, is_self=True, is_local=True)
    alerta = {"alert_type": "arp_spoof_detected", "acknowledged": False, "severity": "critical",
              "device_id": None, "timestamp": "2026-07-22T10:00:00+00:00"}
    propia = {**alerta, "id": 1, "message": "Cambio de MAC del gateway 192.168.0.1: de A4:AA:AA:AA:AA:AA a B8:BB:BB:BB:BB:BB"}
    ajena = {**alerta, "id": 2, "message": "Cambio de MAC del gateway 192.168.0.1: de A4:AA:AA:AA:AA:AA a C8:CC:CC:CC:CC:CC"}
    r = js(f"""
        __equipos({J([yo])});
        const ver = (alertas, criticas) => {{
          state.alerts = alertas; state.overview = {{ alerts_unread: {{ total: alertas.length, critical: criticas }} }};
          renderOverview();
          return {{ html: __el("#attention").innerHTML, kpis: __el("#kpis").innerHTML, n: unreadCounts(),
                    grupos: groupAlerts(alertas).map((g) => [g.severity, describeAlertGroup(g).title]) }};
        }};
        return {{ yo: isSelf(state.devices[0]), propia: ver([{J(propia)}], 1), las_dos: ver([{J(propia)}, {J(ajena)}], 2) }};
    """)
    assert r["yo"] is True
    assert "Crítica" not in r["propia"]["html"] and "crítica" not in r["propia"]["kpis"].replace("ninguna crítica", "")
    assert r["propia"]["n"]["critical"] == 0 and r["propia"]["n"]["total"] == 1
    assert r["propia"]["grupos"][0][0] == "info"
    # La de verdad sigue siendo crítica aunque sea del mismo router.
    assert r["las_dos"]["n"]["critical"] == 1
    assert sorted(g[0] for g in r["las_dos"]["grupos"]) == ["critical", "info"]


# --- H13: sin referencia no hay «Referencia fijada» en verde ----------------- #
@con_node
def test_h13_sin_referencia_no_se_da_por_protegido(js):  # noqa: F811
    r = js("""
        const ver = async (baseline) => {
          __respuestas["GET /api/defense"] = { body: { gateway: "192.168.0.1", baseline, current: baseline, first_run: true } };
          await loadDefense();
          return [__el("#def-state").textContent, __el("#def-state").className];
        };
        return [await ver(null), await ver("A4:AA:AA:AA:AA:AA")];
    """)
    assert r[0][0].startswith("Sin referencia todavía") and r[0][1] == ""
    assert r[1] == ["Referencia fijada", "good"]


# --- H14: el aviso de administrador dice qué hacer ---------------------------- #
@con_node
def test_h14_el_aviso_de_administrador_dice_que_hacer_sin_jerga(js):  # noqa: F811
    html = js(f'state.status = {J(_estado(SIN_ADMIN, version="1"))}; renderStatus(); return __el("#cap-banner").innerHTML;')
    assert "Ejecutar como administrador" in html and "ARP" not in html


# --- H17: buscar con las palabras de casa -------------------------------------- #
@con_node
@pytest.mark.parametrize("busca", ["quitar internet", "castigar", "cortar internet"])
def test_h17_la_paleta_entiende_quitar_internet(js, busca):  # noqa: F811
    claves = js("return comandosGlobales().map((c) => `${c.texto} ${c.claves || ''}`.toLowerCase());")
    assert any(all(p in c for p in busca.split()) for c in claves)


# --- H18: el foco no se pierde al repintar ------------------------------------- #
@con_node
def test_h18_el_foco_vuelve_al_mismo_boton_tras_repintar(js):  # noqa: F811
    r = js("""
        const caja = __el("#rule-list");
        const boton = { attributes: [{ name: "class", value: "btn" }, { name: "data-pause-rule", value: "3" }] };
        const devuelto = [];
        caja.contains = (x) => x === boton;
        caja.querySelector = (s) => (s === '[data-pause-rule="3"]' ? { focus: () => devuelto.push(s) } : null);
        caja.focus = () => devuelto.push("caja");
        document.activeElement = boton;
        paint(caja, "<b>uno</b>");
        boton.attributes = [{ name: "data-ack", value: "x" }];
        paint(caja, "<b>dos</b>");                // el botón ya no existe: a la lista, no a otro botón
        document.activeElement = null;
        paint(caja, "<b>tres</b>");               // con el foco en otra parte no se roba
        return { devuelto, tab: caja.getAttribute("tabindex") };
    """)
    assert r["devuelto"] == ['[data-pause-rule="3"]', "caja"] and r["tab"] == "-1"


# --- H20: lo escrito y sin guardar no se pierde --------------------------------- #
@con_node
def test_h20_volver_a_ajustes_no_borra_lo_escrito(js):  # noqa: F811
    r = js("""
        __respuestas["GET /api/notifications"] = { body: { config: { ntfy: { enabled: true, topic: "guardado" } }, missing: {} } };
        __respuestas["PUT /api/notifications"] = { body: { ok: true } };
        await loadNotif();
        const guardado = __el("#n-ntfy-topic").value;
        __el("#n-ntfy-topic").value = "a-medias"; notifTocado();
        await loadNotif();
        const volver = __el("#n-ntfy-topic").value;
        await saveNotif({ preventDefault() {} });
        await loadNotif();
        return { guardado, volver, trasGuardar: __el("#n-ntfy-topic").value };
    """)
    assert r == {"guardado": "guardado", "volver": "a-medias", "trasGuardar": "guardado"}
    assert re.search(r'\$\("#notif-form"\)\.addEventListener\("input", notifTocado\)', APP_JS)


# --- Estilos: H4, H6, H9, H11, H12, H15, H16, H19, H21 -------------------------- #
def _bloque(consulta: str) -> str:
    """Todo el CSS dentro de esa @media (puede haber varias)."""
    trozos = []
    for m in re.finditer(re.escape(consulta) + r"\s*\{", CSS):
        i, hondo = m.end(), 1
        while hondo:
            hondo += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        trozos.append(CSS[m.end():i - 1])
    assert trozos, consulta
    return "\n".join(trozos)


def test_h4_ceden_las_demas_columnas_y_conexion_nunca():
    """Segun el hueco de la tabla y no el de la ventana: con el detalle abierto es menor."""
    ancha, media, justa = (_bloque(f"@container tabla (max-width:{n}px)") for n in (1179, 870, 725))
    assert ".c-mac" in ancha and ".c-net" in ancha
    assert ".c-group" in media and ".c-num" in media
    assert ".c-ip{display:none}" in justa and ".m-ip{display:inline}" in justa
    assert ".c-time" not in ancha + media + justa and ".has-drawer .dtable .c-time" not in CSS
    assert re.search(r'<div class="table-scroll tabla-equipos"[^>]*>\s*<table[^>]*id="device-table"', INDEX)


def test_h6_en_el_movil_los_botones_de_la_regla_van_debajo():
    movil = _bloque("@media (max-width:600px)")
    assert re.search(r"\.rule\{[^}]*grid-template-columns:36px minmax\(0,1fr\)", movil)
    assert re.search(r"\.rule \.btn-row\{[^}]*grid-column:2", movil)


def test_h9_los_botones_del_dialogo_no_se_salen_de_la_vista():
    regla = re.search(r"\n\.modal-actions\{([^}]*)\}", CSS).group(1)
    assert "position:sticky" in regla and "bottom:" in regla and "background:var(--surface)" in regla


def test_h11_el_foco_de_las_cifras_va_por_dentro():
    assert re.search(r"button\.kpi:focus-visible\{[^}]*outline-offset:-\d", CSS)


def test_h12_el_texto_de_ejemplo_tiene_color_propio():
    assert re.search(r"::placeholder\{[^}]*color:var\(--muted-2\)[^}]*opacity:1", CSS)


def _luz(hexa: str) -> float:
    canales = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canales)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_h15_el_borde_de_los_campos_se_ve_en_los_dos_temas():
    def valores(nombre):
        return re.findall(rf"--{nombre}:(#[0-9a-f]{{6}})", CSS)
    bordes, fondos = valores("field-line"), valores("surface")
    assert len(bordes) == len(fondos) == 3          # oscuro, claro del sistema y claro elegido
    for borde, fondo in zip(bordes, fondos):
        claro, oscuro = sorted((_luz(borde), _luz(fondo)), reverse=True)
        assert (claro + 0.05) / (oscuro + 0.05) >= 3, (borde, fondo)
    assert re.search(r"\.field input[^{]*\{[^}]*border:1px solid var\(--field-line\)", CSS, re.S)


def test_h16_no_hay_letras_fuera_de_la_escala():
    escala = {int(x) for x in re.findall(r"--fs-\w+:(\d+)px", CSS)}
    sueltas = {int(x) for x in re.findall(r"font-size:(\d+)px", CSS)}
    assert sueltas <= escala, sorted(sueltas - escala)


def test_h19_el_nombre_cabe_en_dos_lineas_en_el_movil():
    movil = _bloque("@media (max-width:860px)")
    assert re.search(r"\.cell-name b\{[^}]*-webkit-line-clamp:2", movil)


def test_h21_en_vivo_se_lee_tambien_en_el_movil():
    assert not re.search(r"\.conn-label\{display:none\}", CSS)


def test_los_botones_de_la_defensa_no_van_pegados_a_los_datos():
    seccion = re.search(r'id="aj-defensa".*?</section>', INDEX, re.S).group(0)
    assert re.search(r"\.kv\s*\+\s*\.btn-row\{[^}]*margin-top:", CSS) and "btn-row" in seccion
