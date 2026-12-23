"""Lo que encontró la revisión adversarial de la API y el panel (22-dic-2026).

El panel corre en el arnés de Node con el app.js real; la API, con el cliente de
pruebas y el cortador de mentira. Nada toca la red.
"""
from __future__ import annotations

import json
import re
import socket
from datetime import datetime, timedelta, timezone

import pytest

import agent.arp_defense as ad
import agent.interfaces as ifaces
from test_api import _FakeCutter
from test_revision_panel import con_node, equipo, js  # noqa: F401
from test_tools import _FakeSubnet

J = json.dumps
REGLA = {"id": 7, "rule_type": "schedule", "device_id": 1, "device_group": None, "active": True,
         "schedule_start": "21:00", "schedule_end": "06:30", "days_of_week": "0,1,2"}
DOW = 'document.querySelectorAll = (s) => (s === ".dow:checked" ? [0, 1].map((n) => ({ value: String(n) })) : []);'
SELECT = """
  const sel = __el("#rule-target"); let v = "";
  Object.defineProperty(sel, "options", { get: () => [...sel.innerHTML.matchAll(/value="([^"]*)"/g)].map((m) => ({ value: m[1] })) });
  Object.defineProperty(sel, "value", { get: () => v, set: (x) => { v = sel.options.some((o) => o.value === x) ? x : ""; } });
"""
LIMPIO = r"""
  const limpio = (s) => __el(s).innerHTML.replace(/<svg.*?<\/svg>/g, "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
"""
CAMBIO = "Posible ARP spoofing del gateway 192.168.0.1: la MAC cambio de A4:AA:AA:AA:AA:AA a B8:BB:BB:BB:BB:BB."
SIGUE = " El router de siempre sigue contestando, así que otro equipo se hace pasar por él. No entres al banco."
VECINO = " Quien contesta ahora como router es 'Tele' (192.168.0.9), un equipo de tu red. No entres al banco."
DUDA = (" Si acabas de cambiar de router es normal: dilo en Ajustes, en la defensa del router. Si no, no entres al"
        " banco ni escribas contraseñas en esta red hasta aclararlo.")


def alerta(mensaje):
    return {"id": 1, "acknowledged": False, "severity": "critical", "device_id": None,
            "timestamp": "2026-12-22T10:00:00+00:00", "alert_type": "arp_spoof_detected", "message": mensaje}


# -- 1. programar a un equipo no cambia la regla de otro ------------------------------- #
@con_node
def test_programar_otro_equipo_cancela_la_edicion_en_curso(js):  # noqa: F811
    r = js(f"""
      {SELECT} {DOW}
      __equipos({J([equipo(1, display_name="Tele"), equipo(2, display_name="Movil de Ana")])});
      state.rules = [{J(REGLA)}]; state.view = "reglas";
      __respuestas["GET /api/rules"] = {{ body: [{J(REGLA)}] }};
      __respuestas["GET /api/devices"] = {{ body: {J([equipo(1), equipo(2)])} }};
      __respuestas["POST /api/rules"] = {{ body: {{ ...{J(REGLA)}, id: 8, device_id: 2 }} }};
      editRule(7); navigate("dispositivos"); scheduleFor(2);
      __el("#rule-start").value = "22:00"; __el("#rule-end").value = "07:00"; onRuleFormChange();
      __peticiones.length = 0;
      await createRule({{ preventDefault() {{}} }});
      return __peticiones.filter((p) => p.metodo !== "GET").map((p) => [p.metodo, p.ruta, p.cuerpo || p.body]);
    """)
    assert [x[:2] for x in r] == [["POST", "/api/rules"]] and '"device_id":2' in J(r[0][2]).replace(" ", "").replace("\\", "")


# -- 2. la prueba de suplantación se enseña ---------------------------------------------- #
@con_node
@pytest.mark.parametrize("prueba, texto", [(SIGUE, "sigue contestando"), (VECINO, "es 'Tele'")])
def test_con_prueba_de_suplantacion_no_se_dice_que_es_normal(js, prueba, texto):  # noqa: F811
    r = js(f"""
      __equipos([]); state.alerts = [{J(alerta(CAMBIO + prueba))}]; state.view = "alertas"; renderAlertsView();
      const g = groupAlerts(state.alerts)[0];
      return {{ ...describeAlertGroup(g), html: __el("#alert-detail").innerHTML }};
    """)
    assert texto in r["explain"] and "es normal" not in r["explain"]
    assert "data-router-nuevo" not in r["html"] and "data-router-no" in r["html"]


@con_node
@pytest.mark.parametrize("mensaje", [CAMBIO, CAMBIO + DUDA])
def test_sin_prueba_se_ofrece_decir_que_se_cambio_de_router(js, mensaje):  # noqa: F811
    r = js(f"""
      __equipos([]); state.alerts = [{J(alerta(mensaje))}]; state.view = "alertas"; renderAlertsView();
      return {{ ...describeAlertGroup(groupAlerts(state.alerts)[0]), html: __el("#alert-detail").innerHTML }};
    """)
    assert "es normal" in r["explain"] and "data-router-nuevo" in r["html"]


# -- 3. «router nuevo reconocido» solo si se guardó ---------------------------------------- #
@con_node
def test_si_no_se_guardo_el_router_no_se_marca_leida(js):  # noqa: F811
    r = js(f"""
      __equipos([]); state.alerts = [{J(alerta(CAMBIO))}];
      __respuestas["POST /api/defense/baseline"] = {{ status: 409, body: {{ detail: "No se pudo leer" }} }};
      await routerNuevo(groupAlerts(state.alerts)[0].key);
      return {{ avisos: __avisos, leida: state.alerts[0].acknowledged, pet: __peticiones.filter((p) => p.metodo === "POST") }};
    """)
    assert r["leida"] is False and "reconocido" not in J(r["avisos"], ensure_ascii=False)
    assert "192.168.0.1" in J(r["pet"]), "se envía el router de la alerta, no el primero que aparezca"


async def test_la_referencia_se_guarda_para_el_router_que_se_pide(client, app, monkeypatch):
    monkeypatch.setattr(ifaces, "list_active_subnets",
                        lambda include_virtual=False: [_FakeSubnet("10.0.0.1"), _FakeSubnet("192.168.0.1")])
    macs = {"10.0.0.1": "A4:00:00:00:00:01", "192.168.0.1": "A4:00:00:00:00:02"}
    monkeypatch.setattr(ad, "gateway_mac", macs.get)
    r = await client.post("/api/defense/baseline", json={"gateway": "192.168.0.1"})
    assert r.json() == {"gateway": "192.168.0.1", "baseline": "A4:00:00:00:00:02"}
    assert (await client.post("/api/defense/baseline")).json()["gateway"] == "10.0.0.1"
    r = await client.post("/api/defense/baseline", json={"gateway": "8.8.8.8"})
    assert r.status_code == 409 and "ya no está en la red del router 8.8.8.8" in r.json()["detail"]
    macs.clear()
    r = await client.post("/api/defense/baseline", json={"gateway": "192.168.0.1"})
    assert r.status_code == 409 and "no contestó" in r.json()["detail"]
    assert app.state.settings_repo.get(app.state.defense._key("192.168.0.1")) == "A4:00:00:00:00:02"


# -- 4. pausar y reanudar cuentan lo que pasó de verdad ------------------------------------ #
def _pausar(js, regla, enforcement, dev, tras):  # noqa: F811
    return js(f"""
      __equipos({J([dev])}); state.rules = [{J(regla)}];
      __respuestas["PATCH /api/rules/7"] = {{ body: {{ ...{J(regla)}, active: {J(tras)}, enforcement: {J(enforcement)} }} }};
      __respuestas["GET /api/rules"] = {{ body: [] }}; __respuestas["GET /api/devices"] = {{ body: {J([dev])} }};
      await pauseRule(7); return __avisos;
    """)


@con_node
def test_pausar_una_regla_no_promete_internet_si_otra_lo_corta(js):  # noqa: F811
    enf = {"status": "active", "active_device_ids": [1], "pending": [], "schedules": []}
    a = J(_pausar(js, REGLA, enf, equipo(1, display_name="Tele", is_blocked=True), False), ensure_ascii=False)
    assert "tiene internet" not in a and "sigue sin internet por otra regla" in a
    enf["active_device_ids"] = []
    a = J(_pausar(js, REGLA, enf, equipo(1, display_name="Tele"), False), ensure_ascii=False)
    assert "tiene internet" in a
    enf["active_device_ids"] = [2]          # el bloqueo de OTRO equipo no cuenta
    a = J(_pausar(js, REGLA, enf, equipo(1, display_name="Tele"), False), ensure_ascii=False)
    assert "tiene internet" in a


@con_node
def test_reanudar_una_regla_que_no_se_pudo_aplicar_lo_dice(js):  # noqa: F811
    enf = {"status": "unavailable", "active_device_ids": [],
           "pending": [{"device_id": 1, "rule_ids": [7], "reason": "Hace falta ser administrador."}],
           "schedules": [{"rule_id": 7, "currently_blocking": True, "applied_device_ids": []}]}
    a = J(_pausar(js, {**REGLA, "active": False}, enf, equipo(1), True), ensure_ascii=False)
    assert "no se está bloqueando" in a and "administrador" in a and "Horario creado" not in a


# -- 5. si el escaneo se para, la lista se vuelve a pedir ------------------------------------ #
@con_node
@pytest.mark.parametrize("escaner, pide", [
    ({"last_error": "Npcap no responde"}, True), ({"last_scan_at": "2020-01-01T00:00:00+00:00", "interval_seconds": 30}, True),
    ({"last_scan_at": "ahora", "interval_seconds": 30}, False)])
def test_con_el_escaneo_parado_se_repite_la_lista(js, escaner, pide):  # noqa: F811
    r = js(f"""
      __equipos({J([equipo(1)])}); state.deltaSeen = true;
      const s = {J(escaner)}; if (s.last_scan_at === "ahora") s.last_scan_at = new Date().toISOString();
      __respuestas["GET /api/devices"] = {{ body: {J([equipo(1, online=False, presence_unknown="la app no escanea")])} }};
      __respuestas["GET /api/status"] = {{ body: {{ scanner: s, capabilities: {{}}, config: {{ online_ttl: 90, auto_scan: true }}, counts: {{}} }} }};
      __peticiones.length = 0; await loadStatus();
      for (let i = 0; i < 50; i++) await null;
      return {{ pidio: __peticiones.some((p) => p.ruta === "/api/devices"), sinSaber: sinSaber(state.byId.get(1)) }};
    """)
    assert r == {"pidio": pide, "sinSaber": pide}


@con_node
def test_al_recuperarse_el_escaneo_se_pide_la_lista_una_vez_mas(js):  # noqa: F811
    r = js(f"""
      __equipos({J([equipo(1)])}); state.deltaSeen = true;
      __respuestas["GET /api/devices"] = {{ body: {J([equipo(1)])} }};
      const out = [], viejo = "2020-01-01T00:00:00+00:00";
      const paso = async (scanner, auto_scan = true) => {{ __respuestas["GET /api/status"] = {{ body: {{ scanner, capabilities: {{}}, config: {{ auto_scan }}, counts: {{}} }} }};
        __peticiones.length = 0; await loadStatus(); out.push(__peticiones.filter((p) => p.ruta === "/api/devices").length); }};
      await paso({{ last_error: "Npcap no responde" }});
      await paso({{ last_scan_at: new Date().toISOString() }}); await paso({{ last_scan_at: new Date().toISOString() }});
      await paso({{ last_scan_at: viejo }}, false);
      return out;
    """)
    assert r == [1, 1, 0, 0], "y sin busqueda automatica, un escaneo viejo es lo normal"


# -- 6. intervalo mayor que la espera -------------------------------------------------------- #
@pytest.fixture
def ini(tmp_path, monkeypatch):
    import api.config as config
    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nport = 18765\n[scan]\ninterval = 30\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    return ruta


async def test_no_se_acepta_buscar_mas_despacio_de_lo_que_se_espera(client, ini):
    r = await client.put("/api/settings", json={"changes": {"interval": 3600}})
    assert r.status_code == 422 and "3630" in r.json()["detail"] and "interval = 30" in ini.read_text(encoding="utf-8")
    r = await client.put("/api/settings", json={"changes": {"interval": 3600, "online_ttl": 3630}})
    assert r.status_code == 200
    r = await client.put("/api/settings", json={"changes": {"online_ttl": 90}})
    assert r.status_code == 422, "tampoco bajando la espera por separado"


def test_un_config_ini_escrito_a_mano_no_da_por_idos_a_los_encendidos(ini):
    from api.config import Config
    assert (Config.load().scan_interval, Config.load().online_ttl) == (30, 90)
    ini.write_text("[scan]\ninterval = 3600\nonline_ttl = 90\n", encoding="utf-8")
    assert Config.load().online_ttl == 3630


# -- 8. internet en la portada también sin WebSocket ------------------------------------------ #
@con_node
def test_el_estado_de_internet_llega_tambien_con_el_estado_general(js):  # noqa: F811
    r = js(LIMPIO + """
      __equipos([]); state.view = "resumen";
      const mal = { status: "proveedor", title: "El router funciona, pero no hay internet", explanation: "x", action: "y" };
      const st = (internet) => ({ status: 200, body: { internet, scanner: {}, capabilities: {}, config: {}, counts: {} } });
      const dice = () => vistaInternet(state.internet).titulo.includes("no hay internet") && limpio("#kpis").includes("No hay"), out = [];
      __respuestas["GET /api/status"] = st(mal); await loadStatus(); out.push(dice());
      __respuestas["GET /api/status"] = st({ status: null, enabled: false }); await loadStatus(); out.push(dice());
      return out;
    """)
    assert r == [True, False]


# -- 9. «nada pendiente» solo si se cargó ------------------------------------------------------- #
@con_node
def test_sin_cargar_no_se_dice_que_no_hay_nada_pendiente(js):  # noqa: F811
    r = js(LIMPIO + """
      state.view = "resumen"; renderView();
      const antes = limpio("#attention");
      const mal = { status: 500, body: { detail: "database is locked" } };
      for (const x of ["devices", "overview", "alerts"]) __respuestas[`GET /api/${x}`] = mal;
      await Promise.all([loadDevices(), loadAlerts(), loadOverview()]); renderView();
      const fallo = limpio("#attention");
      __respuestas["GET /api/devices"] = { body: [] }; __respuestas["GET /api/alerts"] = { body: [] };
      __respuestas["GET /api/overview"] = { body: { scanner: { last_scan_at: "2026-12-22T10:00:00+00:00" } } };
      await Promise.all([loadDevices(), loadAlerts(), loadOverview()]); renderView();
      return { antes, fallo, bien: limpio("#attention") };
    """)
    assert "Nada que atender" not in r["antes"] + r["fallo"] and "Nada que atender" in r["bien"]
    assert "Leyendo tu red" in r["antes"] and "No se pudo" in r["fallo"]


# -- 10. el router no se bloquea por ningún camino ------------------------------------------------ #
@pytest.fixture
def control(app):
    app.state.rule_enforcer.cutter = _FakeCutter()
    app.state.rule_enforcer.control_allowed = True
    return app


async def test_ni_reanudar_ni_un_grupo_bloquean_al_router(client, control, seed):
    router = seed(control, mac="A4:BB:CC:00:00:01", ip="192.168.0.1").device_id
    tele = seed(control, mac="A4:BB:CC:00:00:02", ip="192.168.0.2").device_id
    control.state.scanner._current_gateways = {"192.168.0.0/24": "A4:BB:CC:00:00:01"}
    rid = control.state.rule_repo.add("block", device_id=router)
    control.state.rule_repo.update(rid, {"active": False})
    r = await client.patch(f"/api/rules/{rid}", json={"active": True})
    assert r.status_code == 400 and "router" in r.json()["detail"]
    assert not control.state.rule_repo.get(rid)["active"]
    assert (await client.patch(f"/api/rules/{rid}", json={"active": False})).status_code == 200, "pausarla, siempre"
    # Una regla antigua ya activa, o un grupo que lo incluya, tampoco.
    with control.state.db.connect() as c:
        c.execute("UPDATE devices SET device_group = 'Casa'")
    control.state.rule_repo.add("block", device_group="Casa")
    informe = control.state.rule_enforcer.reconcile()
    assert informe["active_device_ids"] == [tele]
    assert "router" in next(p["reason"] for p in informe["pending"] if p["device_id"] == router)


# -- 11. puerto ocupado ------------------------------------------------------------------------------ #
async def test_no_se_guarda_un_puerto_que_usa_otro_programa(client, ini, monkeypatch):
    import api.routers.settings as rs
    monkeypatch.setattr(rs, "_solo_local", lambda req: None)
    with socket.socket() as otro:
        otro.bind(("127.0.0.1", 0))
        otro.listen()
        puerto = otro.getsockname()[1]
        r = await client.put("/api/settings", json={"changes": {"port": puerto}})
        assert r.status_code == 422 and str(puerto) in r.json()["detail"]
    r = await client.put("/api/settings", json={"changes": {"port": puerto}})
    assert r.status_code == 200, "libre ya, se acepta"
    with socket.socket() as esta_app:       # el guardado lo ocupa la propia aplicacion
        esta_app.bind(("127.0.0.1", puerto))
        esta_app.listen()
        r = await client.put("/api/settings", json={"changes": {"port": puerto, "backup_keep": 3}})
        assert r.status_code == 200


# -- 12. el 409 nombra solo lo que corta ahora ---------------------------------------------------------- #
async def test_el_aviso_de_desbloqueo_no_culpa_a_un_horario_que_no_corta(client, control, seed):
    from api.routers.devices import _local_tz
    ident = seed(control, mac="A4:BB:CC:00:00:17", ip="192.168.0.17").device_id
    ahora = datetime.now(_local_tz(control.state))
    hora = lambda m: (ahora + timedelta(minutes=m)).strftime("%H:%M")  # noqa: E731
    for a, b in ((-60, 60), (180, 240)):
        await client.post("/api/rules", json={"rule_type": "schedule", "device_id": ident,
                                              "schedule_start": hora(a), "schedule_end": hora(b)})
    r = await client.post(f"/api/devices/{ident}/unblock")
    mensaje = r.json()["detail"]["message"]
    assert r.status_code == 409 and hora(-60) in mensaje and hora(180) not in mensaje


# -- 13. «no se sabe» tampoco es «ninguno» ---------------------------------------------------------------- #
@con_node
def test_en_el_primer_escaneo_no_se_dice_que_no_hay_nadie(js):  # noqa: F811
    d = equipo(1, online=False, presence_unknown="la app aún no ha terminado el primer escaneo", trust="mio")
    r = js(f"""{LIMPIO} {DOW}
      const mirar = (d) => {{ __equipos([d]); state.view = "resumen"; renderOverview();
        __el("#rule-target").value = "dev:1"; __el("#rule-start").value = "22:00"; __el("#rule-end").value = "07:00"; renderRulePreview();
        return {{ kpis: limpio("#kpis").split("En línea")[1].slice(0, 80), ahora: limpio("#online-now"), regla: limpio("#rule-preview") }}; }};
      return [mirar({J(d)}), mirar({J({**d, "presence_unknown": None})})];
    """)
    a, b = r
    assert a["kpis"].split()[:3] == ["—", "sin", "mirar"] and "primer escaneo" in a["ahora"]
    assert "no se sabe si está" in a["regla"] and "sin conexión" not in a["regla"]
    assert b["kpis"].split()[:4] == ["0", "de", "1", "registrados"] and "Ningún equipo en línea" in b["ahora"] and "sin conexión" in b["regla"]
    c = js(f"""{LIMPIO} __equipos({J([d, {**d, "id": 2, "presence_unknown": None}])}); state.view = "resumen"; renderOverview();
      return limpio("#online-now");""")
    assert "Ningún equipo en línea" in c, "de uno sí se sabe: la app está mirando"


# -- 14. el formulario de edición no se atasca --------------------------------------------------------------- #
@con_node
def test_si_la_regla_que_se_edita_ya_no_existe_se_cierra_la_edicion(js):  # noqa: F811
    r = js(f"""
      __equipos({J([equipo(1)])}); state.rules = [{J(REGLA)}]; state.view = "reglas"; {DOW}
      editRule(7);
      __respuestas["GET /api/rules"] = {{ body: [{J(REGLA)}] }}; await loadRules(); const sigue = state.editingRule;
      __respuestas["GET /api/rules"] = {{ body: [] }}; await loadRules();
      return {{ sigue, editando: state.editingRule, fijo: __el("#rule-target").disabled, avisos: __avisos }};
    """)
    assert r["sigue"] == 7 and r["editando"] is None and r["fijo"] is False and "ya no existe" in J(r["avisos"], ensure_ascii=False)


@con_node
def test_se_puede_cambiar_el_horario_de_un_grupo_vacio(js):  # noqa: F811
    r = js(f"""
      {SELECT} {DOW}
      __equipos({J([equipo(1), equipo(2, is_self=True)])}); state.view = "reglas";
      state.rules = [{{ ...{J(REGLA)}, device_id: null, device_group: "Niños" }}, {{ ...{J(REGLA)}, id: 9, device_id: 2 }}];
      const out = [];
      for (const id of [7, 9]) {{ __peticiones.length = 0; editRule(id); const destino = v;
        await createRule({{ preventDefault() {{}} }});
        out.push([destino, __peticiones.filter((p) => p.metodo === "PATCH").length]); state.editingRule = null; }}
      populateRuleTargets(); out.push(sel.innerHTML.includes("Niños"));
      return out;
    """)
    assert r == [["group:Niños", 1], ["dev:2", 1], False]


# -- 15. la prueba de avisos nombra el canal que no puede avisar ------------------------------------------------ #
@con_node
def test_la_prueba_de_avisos_no_calla_un_canal_incompleto(js):  # noqa: F811
    r = js("""
      __respuestas["PUT /api/notifications"] = { body: {} };
      __respuestas["GET /api/notifications"] = { body: { missing: { telegram: "Falta el código del bot" },
        config: { telegram: { enabled: true, chat_id: "1" }, ntfy: { enabled: true, topic: "t" }, email: {} } } };
      __respuestas["POST /api/notifications/test"] = { body: { results: [{ backend: "ntfy", ok: true }] } };
      await testNotif(); return __avisos;
    """)
    a = J(r, ensure_ascii=False)
    assert "Telegram" in a and "falta el código del bot" in a and "1 de 1" not in a


# -- la ventana de «latencia ahora» sigue al ritmo con que se mide ----------------------------------------------- #
@con_node
@pytest.mark.parametrize("cada, vale", [(60, False), (900, True)])
def test_midiendo_cada_cuarto_de_hora_la_latencia_no_desaparece(js, cada, vale):  # noqa: F811
    r = js(f"""{LIMPIO}
      const hace = new Date(Date.now() - 25 * 60e3).toISOString();
      __equipos([{{ ...{J(equipo(1, latency_ms=12, reachable=True))}, metric_at: hace }}]);
      state.view = "resumen"; state.status = {{ config: {{ health_interval: {cada} }} }}; renderOverview();
      return limpio("#kpis");
    """)
    assert ("lo normal en 1 equipo, ahora" in r) is vale
    assert ("sin mediciones recientes" in r) is not vale


async def test_el_estado_dice_cada_cuanto_se_mide(client, app):
    assert (await client.get("/api/status")).json()["config"]["health_interval"] == app.state.config.health_interval
