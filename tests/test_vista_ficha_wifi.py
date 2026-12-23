"""«¿Qué le pasa?» y «Qué cambió» en la ficha de un equipo, y la vista Wi‑Fi de casa (lienzo del 22-dic-2026).

Se ejecuta el panel real en Node (arnés de test_revision_panel): qué se pinta en cada estado, con qué
palabras, y qué petición sale al pulsar. El dibujo se mira con tools/ver_panel.py, no aquí.
"""
from __future__ import annotations

import json
import re

import pytest

from agent.wifi_info import senal_en_palabras
from panel import APP_JS, INDEX, PANEL
from test_revision_panel import con_node, equipo, js  # noqa: F401

J = json.dumps
FICHA_JS = (PANEL / "vistas" / "ficha.js").read_text(encoding="utf-8")
WIFI_JS = (PANEL / "vistas" / "wifi.js").read_text(encoding="utf-8")


# =========================================================================== #
# ¿Qué le pasa?
# =========================================================================== #
def paso(clave, estado, detalle, nombre=None):
    return {"key": clave, "name": nombre or ("De esta PC al router" if clave == "router" else "De esta PC a PC sala"), "state": estado, "detail": detalle}


def capa(cual, estado, corto, nombre=None):
    return {"layer": cual, "label": nombre or {"pc": "Esta PC", "router": "Router", "equipo": "PC sala"}[cual], "state": estado, "short": corto}


def prueba(veredicto, titulo, hacer, pasos, capas, enlaces, **mas):
    return {"device_id": 1, "measured_at": "2026-11-16T17:00:00+00:00", "verdict": veredicto, "title": titulo, "text": "Una frase.", "action": hacer,
            "steps": pasos, "layers": capas, "links": enlaces, **mas}


BIEN = prueba("ok", "PC sala se conecta bien", "Si va lento, mira internet.", [paso("router", "ok", "3 ms, sin pérdidas"), paso("equipo", "ok", "4 ms, sin pérdidas")],
              [capa("pc", "ok", "Por Wi‑Fi"), capa("router", "ok", "3 ms"), capa("equipo", "ok", "4 ms")], ["ok", "ok"])
SIN_ROUTER = prueba("pc", "Esta PC no llega al router ahora mismo", "Mira si esta PC sigue conectada al Wi‑Fi.", [paso("router", "mal", "no contesta"), paso("equipo", "nd", "no contesta")],
                    [capa("pc", "neutro", "Por Wi‑Fi"), capa("router", "mal", "No contesta"), capa("equipo", "nd", "No se sabe")], ["roto", "nd"])
AUSENTE = prueba("ausente", "PC sala no está en la red", "Enciéndelo.", [paso("router", "ok", "3 ms, sin pérdidas"), paso("equipo", "no", "no contesta")],
                 [capa("pc", "ok", "Por Wi‑Fi"), capa("router", "ok", "3 ms"), capa("equipo", "ausente", "No está")], ["ok", "suelto"])
DOS = J([equipo(1, display_name="PC sala"), equipo(2, display_name="Tele")])
ABRE = f"""
    location.hostname = "localhost"; __equipos({DOS});
    const caja = () => __el("#dw-que-pasa").innerHTML, llega = (m) => suena("device_diagnose", m);
    // Una respuesta que se suelta cuando la prueba quiera: así se ve lo que hay a medias.
    let suelta; const espera = (id) => {{ const p = new Promise((r) => {{ suelta = r; }}); const antes = fetch;
      fetch = (ruta, op) => ruta === `/api/devices/${{id}}/diagnose` ? (__peticiones.push({{ metodo: op.method, ruta }}), p.then((c) => ({{ ok: c.status === 200, status: c.status, statusText: "", headers: {{ get: () => null }}, json: async () => c.body }}))) : antes(ruta, op); }};
    const respira = async () => {{ for (let i = 0; i < 20; i += 1) await null; }};
"""


def suena() -> str:
    """El nombre real de la función que reparte lo que llega por el WebSocket."""
    return re.search(r"function (\w+)\(tipo, datos\) \{\s*\n\s*\(oyentes\[tipo\]", APP_JS).group(1)


@pytest.fixture
def ficha(js):  # noqa: F811
    return lambda cuerpo: js(f"const suena = {suena()};\n{ABRE}\n{cuerpo}")


@con_node
def test_antes_de_medir_se_ofrece_un_solo_boton_azul_y_nada_se_mide_solo(ficha):
    r = ficha("openDrawer(1); await respira(); return [caja(), __peticiones.map((p) => p.metodo + ' ' + p.ruta)];")
    assert r[0].count("btn-primary") == 1 and 'data-hacer="fic-probar"' in r[0] and "¿Va lento o se desconecta?" in r[0]
    assert not [p for p in r[1] if "diagnose" in p], "abrir la ficha no manda nada a la red"


@con_node
def test_cada_paso_sale_segun_llega_y_acaba_con_su_frase(ficha):
    a_medias = {**BIEN, "title": "Midiendo PC sala…", "layer": "router", "steps": [paso("router", "ok", "3 ms, sin pérdidas"), paso("equipo", "va", "midiendo")],
                "layers": [*BIEN["layers"][:2], capa("equipo", "nd", "Midiendo…")], "links": ["ok", "mide"]}
    r = ficha(f"""
        espera(1); openDrawer(1); const fin = acciones["fic-probar"](); const out = [caja()];
        llega({J(a_medias)}); out.push(caja(), __el("#voz").textContent);
        void acciones["fic-probar"]();                         // pulsar otra vez a mitad no mide dos veces
        suelta({{ status: 200, body: {J(BIEN)} }}); await fin; out.push(caja(), __el("#voz").textContent);
        return [out, __peticiones.filter((p) => p.ruta.endsWith("diagnose"))];
    """)
    (empieza, medio, voz_medio, final, voz_final), pedidas = r
    assert "Midiendo PC sala…" in empieza and "sin pérdidas" not in empieza and 'aria-busy="true"' in empieza
    assert "3 ms, sin pérdidas" in medio and 'data-tramo="mide"' in medio and "4 ms" not in medio
    assert voz_medio == "De esta PC al router: 3 ms, sin pérdidas."
    assert "PC sala se conecta bien" in final and "Si va lento, mira internet." in final and "Medido 16 nov" in final and "Volver a probar" in final
    assert voz_final.startswith("PC sala se conecta bien.")
    assert pedidas == [{"metodo": "POST", "ruta": "/api/devices/1/diagnose"}]


@con_node
@pytest.mark.parametrize("respuesta, tramos, hacer", [(BIEN, ["ok", "ok"], False), (SIN_ROUTER, ["roto", "nd"], True), (AUSENTE, ["ok", "suelto"], True)])
def test_cada_veredicto_tiene_su_dibujo_y_dice_que_hacer(ficha, respuesta, tramos, hacer):
    html = ficha(f"""__respuestas["POST /api/devices/1/diagnose"] = {{ body: {J(respuesta)} }}; openDrawer(1); await acciones["fic-probar"](); return caja();""")
    assert re.findall(r'data-tramo="(\w+)"', html) == tramos
    assert respuesta["title"] in html and respuesta["action"] in html and ("<h5>Qué hacer</h5>" in html) is hacer


@con_node
def test_si_la_pc_no_llega_al_router_del_equipo_no_se_dice_nada_malo(ficha):
    html = ficha(f"""__respuestas["POST /api/devices/1/diagnose"] = {{ body: {J(SIN_ROUTER)} }}; openDrawer(1); await acciones["fic-probar"](); return caja();""")
    router, suyo = re.findall(r"<li>(.*?)</li>", html, re.S)
    assert '<span class="sr-only">Mal</span>' in router
    assert '<span class="sr-only">No se sabe</span>' in suyo and "n-bad" not in suyo
    assert "Corte" in html and "Tele" not in html


@con_node
def test_lo_que_se_midio_de_un_equipo_no_se_pinta_en_la_ficha_de_otro(ficha):
    r = ficha(f"""
        espera(1); openDrawer(1); const fin = acciones["fic-probar"](); const out = [];
        openDrawer(2); out.push(caja());
        llega({J({**BIEN, "layer": "router"})}); out.push(caja());
        suelta({{ status: 200, body: {J(BIEN)} }}); await fin; out.push(caja());
        const voz = __el("#voz").textContent; openDrawer(1); out.push(caja());
        return [out, voz];
    """)
    (al_abrir, con_aviso, con_final, al_volver), voz = r
    for html in (al_abrir, con_aviso, con_final):
        assert "PC sala" not in html and "¿Va lento o se desconecta?" in html
    assert "se conecta bien" not in voz, "tampoco se anuncia de viva voz"
    assert "PC sala se conecta bien" in al_volver, "la prueba no se pierde: está en su ficha"


@con_node
def test_cerrar_la_ficha_a_mitad_no_deja_nada_y_un_aviso_tardio_no_pisa_la_respuesta(ficha):
    r = ficha(f"""
        espera(1); openDrawer(1); const fin = acciones["fic-probar"](); closeDrawer(); const antes = caja();
        llega({J({**SIN_ROUTER, "layer": "router"})}); const cerrada = caja();
        suelta({{ status: 200, body: {J(BIEN)} }}); await fin; openDrawer(1); const buena = caja();
        llega({J({**SIN_ROUTER, "layer": "router"})}); return [antes === cerrada, buena === caja(), buena];
    """)
    assert r[0] is True and r[1] is True and "se conecta bien" in r[2]


@con_node
def test_si_la_prueba_falla_se_dice_y_no_se_borra_la_anterior(ficha):
    r = ficha(f"""
        const ruta = "POST /api/devices/1/diagnose"; openDrawer(1);
        __respuestas[ruta] = {{ status: 503, body: {{ detail: "El servidor está ocupado" }} }}; await acciones["fic-probar"](); const sin = caja();
        __respuestas[ruta] = {{ body: {J(BIEN)} }}; await acciones["fic-probar"]();
        __respuestas[ruta] = {{ status: 503, body: {{ detail: "El servidor está ocupado" }} }}; await acciones["fic-probar"]();
        return [sin, caja()];
    """)
    assert "No se pudo medir" in r[0] and "El servidor está ocupado. No se sabe cómo va." in r[0] and "Volver a probar" in r[0]
    assert "PC sala se conecta bien" in r[1] and "No se pudo repetir la prueba: El servidor está ocupado." in r[1]


@con_node
def test_sin_direccion_o_siendo_esta_pc_no_hay_nada_que_pulsar(ficha):
    r = ficha(f"""__equipos({J([equipo(1, ip=None, online=False), equipo(2, is_self=True)])});
        openDrawer(1); const sinIp = caja(); openDrawer(2); return [sinIp, caja()];""")
    assert "no se sabe qué dirección tiene" in r[0] and "fic-probar" not in r[0]
    assert "Desde esta PC se miden los demás" in r[1] and 'href="#internet"' in r[1] and "fic-probar" not in r[1]


@con_node
def test_desde_el_movil_la_ficha_dice_la_pc(ficha):
    html = ficha(f"""location.hostname = "192.168.1.9"; __respuestas["POST /api/devices/1/diagnose"] = {{ body: {J(SIN_ROUTER)} }}; openDrawer(1); await acciones["fic-probar"](); return caja();""")
    assert "La PC no llega al router" in html and not re.search(r"[Ee]sta PC", html)


@con_node
def test_un_nombre_con_etiquetas_sale_escapado_en_la_ficha(ficha):
    malo = "<b>Tele</b>"
    dato = json.loads(J(BIEN).replace("PC sala", malo))
    cambio = {"id": 1, "timestamp": "2026-11-16T17:00:00+00:00", "kind": "model", "before": malo, "after": malo, "title": malo, "technical": malo, "before_text": malo, "open_now": None}
    r = ficha(f"""__equipos({J([equipo(1, display_name=malo)])});
        __respuestas["GET /api/devices/1/changes"] = {{ body: {{ first_seen: null, changes: {J([cambio, {**cambio, "id": 2}])} }} }};
        openDrawer(1); const out = [caja()]; espera(1); const fin = acciones["fic-probar"](); out.push(caja());
        suelta({{ status: 200, body: {J(dato)} }}); await fin; out.push(caja()); await respira(); out.push(__el("#dw-cambios").innerHTML); return out;""")
    assert all(malo not in h for h in r) and all("&lt;b&gt;Tele" in h for h in r[1:])


# =========================================================================== #
# Qué cambió
# =========================================================================== #
def cambio(id_, clase, titulo, **mas):
    return {"id": id_, "timestamp": f"2026-11-{10 + id_:02d}T17:00:00+00:00", "kind": clase, "before": None, "after": None, "port": None, "title": titulo,
            "technical": None, "severity": None, "accepted": False, "open_now": None, "before_text": None, **mas}


ABIERTO = cambio(9, "port_open", "PC sala se puede manejar desde tu red", after="23", port=23, technical="Telnet, puerto 23", severity="alta", open_now=True)
MODELO = cambio(5, "model", "Cambió de modelo", before="AX-1", after="AX-2")
CERRADO = cambio(3, "port_closed", "Cerró el puerto 5900", before="5900", port=5900, technical="Pantalla compartida (VNC)", open_now=False)


def leer_cambios(ficha, cambios, guarda=0):
    """guarda: días de historial que conserva la aplicación (0 = todo)."""
    return ficha(f"""state.status = {{ config: {{ retention_days: {guarda} }} }}; __respuestas["GET /api/devices/1/changes"] = {{ body: {J({"device_id": 1, "first_seen": "2026-11-04T17:00:00+00:00", "changes": cambios})} }};
        openDrawer(1, "actividad"); await respira(); return __el("#dw-cambios").innerHTML;""")


@con_node
def test_el_ultimo_cambio_se_dibuja_y_los_demas_van_en_la_linea(ficha):
    html = leer_cambios(ficha, [ABIERTO, MODELO, CERRADO])
    banda, linea = html.split('<ol class="fic-linea">')
    assert "se puede manejar desde tu red" in banda and "Telnet, puerto 23" in banda and "Riesgo alto" in banda and 'data-hacer="fic-cerrar"' in banda
    assert 'aria-label="Antes: cerrado. Ahora: abierto."' in banda
    assert linea.index("Cambió de modelo") < linea.index("Cerró el puerto 5900") < linea.index("Se vio por primera vez") and "4 nov" in linea
    assert "<dd>AX-1</dd>" in linea and "<dd>AX-2</dd>" in linea


@con_node
@pytest.mark.parametrize("ahora, frase", [(False, "Ahora está cerrado."), (None, "No se sabe si sigue así")])
def test_un_puerto_que_se_abrio_no_se_da_por_abierto_ahora(ficha, ahora, frase):
    """Cerrado después, o sin volver a mirarse: son dos cosas, y ninguna es «sigue abierto»."""
    html = leer_cambios(ficha, [{**ABIERTO, "severity": None, "open_now": ahora}])
    assert frase in html and "Ahora: abierto" not in html and "Riesgo" not in html


@con_node
def test_lo_dado_por_bueno_no_se_presenta_como_riesgo(ficha):
    html = leer_cambios(ficha, [{**ABIERTO, "accepted": True}])
    assert "Dado por bueno" in html and "Riesgo" not in html and "fic-r-" not in html


@con_node
def test_sin_cambios_no_es_lo_mismo_que_historial_borrado(ficha):
    nada, borrado = leer_cambios(ficha, []), leer_cambios(ficha, [], guarda=1)
    assert "No ha cambiado nada" in nada and "el 4 nov" in nada and "se borraron" not in nada
    assert "Sin cambios en el último día" in borrado and "Los de antes ya se borraron" in borrado and "No ha cambiado nada" not in borrado
    assert "hace más de 1 día ya se borraron" in leer_cambios(ficha, [ABIERTO, MODELO], guarda=1)


@con_node
def test_con_muchos_cambios_se_ven_ocho_y_el_resto_a_un_toque(ficha):
    lista = J([cambio(k % 18, "model", f"Cambio {k}") for k in range(40)])
    r = ficha(f"""__respuestas["GET /api/devices/1/changes"] = {{ body: {{ first_seen: null, changes: {lista} }} }};
        openDrawer(1, "actividad"); await respira(); const antes = __el("#dw-cambios").innerHTML; acciones["fic-ver-todos"](); return [antes, __el("#dw-cambios").innerHTML];""")
    assert r[0].count('class="fic-l-cab"') == 9 and "Ver 31 cambios anteriores" in r[0]     # ocho y «Se vio por primera vez»
    assert r[1].count('class="fic-l-cab"') == 40 and "fic-ver-todos" not in r[1]


@con_node
def test_si_no_se_leen_los_cambios_se_puede_repetir_y_lo_sabido_se_queda(ficha):
    r = ficha(f"""
        const ruta = "GET /api/devices/1/changes", c = () => __el("#dw-cambios").innerHTML, roto = {{ status: 500, body: {{ detail: "No contesta" }} }};
        __respuestas[ruta] = roto; openDrawer(1, "actividad"); await respira(); const out = [c()];
        __respuestas[ruta] = {{ body: {{ first_seen: null, changes: [{J(MODELO)}] }} }}; await acciones["fic-releer-cambios"](); out.push(c());
        __respuestas[ruta] = roto; await acciones["fic-releer-cambios"](); out.push(c()); return out;
    """)
    assert "No se pudo leer qué cambió" in r[0] and 'data-hacer="fic-releer-cambios"' in r[0] and "No ha cambiado nada" not in r[0]
    assert "Cambió de modelo" in r[1] and r[2] == r[1]


# --- El resto de la ficha ---------------------------------------------------- #
@con_node
def test_si_falla_el_detalle_la_ficha_no_queda_a_medias(ficha):
    r = ficha("""__respuestas["GET /api/devices/1"] = { status: 500, body: { detail: "Se cortó" } };
        openDrawer(1); await respira(); const mal = [__el("#dwp-resumen").innerHTML, __el("#dwp-actividad").innerHTML, caja()];
        acciones["fic-releer"](); return [mal, __peticiones.filter((p) => p.ruta === "/api/devices/1").length];""")
    (resumen, actividad, que_pasa), veces = r
    assert "No se pudo leer su presencia" in resumen and "Se cortó" in resumen and "192.168.0.1" in resumen, "lo que ya se sabía del equipo sigue"
    assert "No se pudieron leer sus sesiones" in actividad or "No se pudo leer sus sesiones" in actividad
    assert 'data-hacer="fic-probar"' in que_pasa and veces == 2


@con_node
def test_las_frases_de_presencia_dicen_de_que_tiempo_hablan(js):  # noqa: F811
    r = js("""
        const base = { window_start: "2026-11-16T10:00:00Z", window_end: "2026-11-17T10:00:00Z", known_from: null, segments: [], unobserved: [] };
        const dice = (d) => timelineBar({ ...base, ...d }).match(/<p class="dw-note">(.*?)<\\/p>/)[1];
        return [dice({ presence_pct: 17.5, observed_seconds: 61800, online_observed_seconds: 10800 }),
          dice({ presence_pct: 100, observed_seconds: 61800, online_observed_seconds: 61800 }),
          dice({ presence_pct: null, observed_seconds: 0, online_observed_seconds: 0 }),
          ficDesde(new Date().toISOString()), ficDesde("2026-11-16T17:00:00Z"), ficDesde(null)];
    """)
    assert r[0] == "En línea el 17,5 % del tiempo que se miró: 3 h de 17 h 10 min."
    assert r[1] == "En línea todo el tiempo que se miró: 17 h 10 min."
    assert r[2].startswith("No se sabe")
    assert re.fullmatch(r"desde las \d{1,2}:\d\d", r[3]) and r[4] == "desde el 16 nov" and r[5] == ""


# =========================================================================== #
# Wi‑Fi de casa
# =========================================================================== #
CON = {"ssid": "Casa", "bssid": "02:00:00:00:00:01", "signal_pct": 94, "channel": 116, "rx_mbps": 573.5, "tx_mbps": 516.1, "standard": "Wi‑Fi 6", "secured": True}
ANALISIS = {"current_channel": {"channel": 116, "band": "5", "width_mhz": 20, "networks": 2, "names": ["FIBRA-1", None]},
            "channels": [{"channel": 36, "networks": 1, "names": ["Vecina"]}, {"channel": 149, "networks": 0, "names": []}],
            "recommendation": {"channel": 149, "from_channel": 116, "text": "Tu Wi‑Fi usa el canal 116. En el canal 149 hay 0."}, "warnings": []}
WIFI = {"available": True, "reason": None, "connection": CON, "searched_at": "2026-11-16T17:00:00+00:00", "searching": False, "analysis": ANALISIS}
GEMELA = {"key": "red_gemela", "severity": "alta", "title": "Hay otra red llamada «Casa» y sin contraseña", "text": "Puede ser una trampa.", "action": "No entres.",
          "seen_at": "2026-11-16T17:00:00+00:00", "security_key": "wifi:red_gemela:02:00:00:00:00:99", "accepted": False}


def sitio(id_, nombre, pct, **mas):
    return {"id": id_, "timestamp": "2026-11-16T17:00:00+00:00", "place": nombre, "ssid": "Casa", "signal_pct": pct, "router_ms": 3.2, "loss_pct": 0, **mas}


SITIOS = [sitio(1, "Sala", 88), sitio(2, "Cocina", 61), sitio(3, "Dormitorio", 34)]


@pytest.fixture
def wifi(js):  # noqa: F811
    """El caso, con la vista abierta y leída. `t` es /api/wifi; `lista`, los sitios (y su historial)."""
    def correr(cuerpo, t=WIFI, lista=SITIOS, historia=None, abrir=True):
        senal = {"available": bool(t.get("connection")), "reason": t.get("reason"), "connection": t.get("connection")}
        return js(f"""
            location.hostname = "localhost"; __equipos([]);
            __el('#wifi-vivo [data-i="barra"]').style.setProperty = function (k, v) {{ this[k] = v; }};
            const R = __respuestas, sale = (s) => __el(s).innerHTML, vivo = (n) => __el(`#wifi-vivo [data-i="${{n}}"]`).textContent, pone = (m) => __peticiones.filter((p) => p.metodo === m);
            R["GET /api/wifi"] = {{ body: {J(t)} }}; R["GET /api/wifi/signal"] = {{ body: {J(senal)} }};
            R["GET /api/wifi/spots"] = {{ body: {J({"places": lista, "history": lista if historia is None else historia})} }};
            const abre = () => {{ state.view = "wifi"; return vistas.wifi.entrar(); }};
            {"await abre();" if abrir else ""}
            {cuerpo}
        """)
    return correr


@con_node
def test_las_palabras_de_la_senal_son_las_del_servidor(js):  # noqa: F811
    """Los cortes están en los dos lados: si se separan, el dibujo y los avisos se contradicen."""
    r = js("return [Array.from({ length: 101 }, (_, p) => wifiCalidad(p)[0]), wifiCalidad(null)];")
    assert r[0] == [senal_en_palabras(p) for p in range(101)]
    assert r[1][0] == "no se sabe" and r[1][1] == "none", "sin lectura no es señal mala"


@con_node
def test_la_vista_dice_la_senal_de_ahora_y_ensena_los_sitios(wifi):
    r = wifi("""return { t: vivo("titulo"), d: vivo("donde"), p: vivo("pct"), v: __el('#wifi-vivo [data-i="barra"]').style["--v"], mapa: sale("#wifi-mapa"), lista: sale("#wifi-sitios"),
        con: sale("#wifi-conexion"), no: __el("#wifi-no").hidden, forma: __el("#wifi-medir").hidden, pide: __peticiones.map((p) => p.ruta) };""")
    assert (r["t"], r["d"], r["p"], r["v"]) == ("Señal excelente", "donde está esta PC ahora", "94 %", "94%")
    for nombre, texto in (("Sala", "88 %, excelente"), ("Cocina", "61 %, buena"), ("Dormitorio", "34 %, mala")):
        assert nombre in r["mapa"] and texto in r["mapa"] and texto in r["lista"]
    assert "Medido el 16 nov" in r["mapa"], "ninguna cifra sin su fecha"
    assert "116, en 5 GHz" in r["con"] and "574 Mbps" in r["con"] and "No es la velocidad de internet" in r["con"]
    assert r["no"] is True and r["forma"] is False
    assert "/api/wifi?scan=true" not in r["pide"], "si ya se sabe la hora de la búsqueda no se busca otra vez"


@con_node
@pytest.mark.parametrize("motivo, rotulo, boton", [
    ("sin_permiso", "Esta PC, sin permiso", True), ("sin_adaptador", "Sin tarjeta Wi‑Fi", False), ("desconectado", "Esta PC, sin Wi‑Fi", True),
    ("apagado", "Esta PC, sin Wi‑Fi", True), ("sin_servicio", "Esta PC, sin lectura", True), ("no_windows", "Esta PC, sin lectura", False), ("uno_nuevo", "Esta PC, sin lectura", True)])
def test_cada_motivo_para_no_medir_tiene_su_dibujo(wifi, motivo, rotulo, boton):
    t = {**WIFI, "available": False, "reason": motivo, "connection": None, "title": "Título del servidor", "explanation": "El porqué.", "action": "El remedio."}
    r = wifi("""return { no: sale("#wifi-no"), oculto: ["#wifi-senal", "#wifi-mas", "#wifi-no"].map((s) => __el(s).hidden), lista: sale("#wifi-sitios") };""", t=t)
    assert rotulo in r["no"] and all(x in r["no"] for x in ("Título del servidor", "El porqué.", "El remedio."))
    assert ('data-hacer="wifi-mirar"' in r["no"]) is boton, "sin tarjeta no se arregla volviendo a mirar"
    assert r["oculto"] == [True, True, False] and "%" not in r["no"]
    assert "Dormitorio" in r["lista"], "lo medido otro día sigue valiendo"


@con_node
def test_si_no_contesta_la_primera_lectura_se_dice_y_se_repite(wifi):
    r = wifi("""R["GET /api/wifi"] = { status: 500, body: { detail: "Falló Windows" } }; await abre(); const mal = sale("#wifi-no");
        R["GET /api/wifi"] = { body: %s }; await acciones["wifi-mirar"](); return [mal, vivo("titulo"), __el("#wifi-no").hidden];""" % J(WIFI), abrir=False)
    assert "No se pudo leer el Wi‑Fi" in r[0] and "Falló Windows." in r[0] and "wifi-mirar" in r[0]
    assert r[1:] == ["Señal excelente", True]


@con_node
def test_la_senal_se_lee_solo_con_la_vista_abierta_y_un_fallo_no_borra_lo_sabido(wifi):
    r = wifi("""
        const lee = () => __peticiones.filter((p) => p.ruta === "/api/wifi/signal").length;
        R["GET /api/wifi/signal"] = { body: { available: true, connection: { ...%s, signal_pct: 52 } } }; await wifiSenal(); const uno = [vivo("titulo"), vivo("pct"), lee()];
        R["GET /api/wifi/signal"] = { status: 500, body: {} }; await wifiSenal(); const dos = [vivo("titulo"), vivo("pct"), vivo("pista"), __el("#wifi-no").hidden];
        state.view = "resumen"; vistas.wifi.salir(); const antes = lee(); await wifiSenal(); __temporizadores.forEach((t) => { if (t.ms === WIFI_TIC) t.fn(); });
        return [uno, dos, lee() - antes];""" % J(CON))
    assert r[0] == ["Señal justa", "52 %", 1]
    assert r[1][:2] == ["Señal justa", "52 %"] and r[1][2].startswith("Sin lectura desde las ") and r[1][3] is True
    assert r[2] == 0


# --- Medir un sitio ---------------------------------------------------------- #
@con_node
def test_medir_un_sitio_tiene_principio_y_fin(wifi):
    r = wifi("""
        let suelta; const p = new Promise((k) => { suelta = k; }), antes = fetch;
        fetch = (ruta, op) => (op && op.method === "POST" ? (__peticiones.push({ metodo: "POST", ruta, cuerpo: JSON.parse(op.body) }), p.then(() => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => (%s) }))) : antes(ruta, op));
        __el("#wifi-sitio").value = "  Cuarto   de Luis "; const fin = wifiMedir(); void wifiMedir();
        for (let i = 0; i < 20; i += 1) await null;
        const medio = [sale("#wifi-vivo"), __el("#wifi-medir").hidden, sale("#wifi-sitios"), vivo("pct"), document.activeElement === __el("#wifi-midiendo-t"), wifiEst.midiendo.lecturas.length];
        suelta(); await fin;
        return [medio, pone("POST"), sale("#wifi-fin"), __el("#wifi-medir").hidden, __el("#wifi-sitio").value, sale("#wifi-sitios"), document.activeElement === __el("#wifi-mide"), __el("#voz").textContent];
    """ % J(sitio(9, "Cuarto de Luis", 52, router_ms=9)))
    (html, oculta, lista, pct, foco, lecturas), pedidas, fin, vuelve, campo, sitios, al_boton, voz = r
    assert "Midiendo Cuarto de Luis…" in html and oculta is True and "Todavía sin medir" in lista and foco is True
    assert lecturas == 1 and pct == "94 %", "mientras se mide se ve la lectura, no se inventa"
    assert pedidas == [{"metodo": "POST", "ruta": "/api/wifi/spots", "cuerpo": {"place": "Cuarto de Luis"}}], "un toque doble no mide dos veces"
    assert "Cuarto de Luis: 52 %, justa. Tarda 9 ms en responder." in fin and fin.count("n-ok") == 1
    assert vuelve is False and campo == "" and al_boton is True and voz.startswith("Cuarto de Luis: 52 %")


@con_node
def test_sin_nombre_no_se_mide_y_se_dice_que_falta(wifi):
    r = wifi("""__el("#wifi-sitio").value = "   "; await wifiMedir(); return [pone("POST").length, sale("#wifi-fin"), __el("#wifi-sitio").attrs["aria-invalid"], document.activeElement === __el("#wifi-sitio")];""")
    assert r[0] == 0 and "Escribe el nombre del sitio" in r[1] and r[2] == "true" and r[3] is True


@con_node
def test_si_la_medida_falla_el_nombre_escrito_y_los_sitios_se_quedan(wifi):
    r = wifi("""R["POST /api/wifi/spots"] = { status: 409, body: { detail: "Esta PC ya no está en el Wi‑Fi" } }; __el("#wifi-sitio").value = "Terraza"; const n = pone("GET").filter((p) => p.ruta === "/api/wifi").length;
        await wifiMedir(); return [sale("#wifi-fin"), __el("#wifi-sitio").value, sale("#wifi-sitios"), pone("GET").filter((p) => p.ruta === "/api/wifi").length - n];""")
    assert "No se pudo medir Terraza. Esta PC ya no está en el Wi‑Fi." in r[0] and "n-bad" in r[0]
    assert r[1] == "Terraza" and "Dormitorio" in r[2] and "Midiendo" not in r[2]
    assert r[3] == 1, "se vuelve a mirar por qué se quedó sin Wi‑Fi"


@con_node
def test_desde_el_movil_se_avisa_de_que_se_mide_la_pc(wifi):
    r = wifi("""const uno = __el("#wifi-cual").hidden; location.hostname = "192.168.1.9"; wifiPintar(); return [uno, __el("#wifi-cual").hidden, vivo("donde"), wifiMidiendoHtml("Sala")];""")
    assert r[:3] == [True, False, "donde está la PC ahora"] and "Se mide la PC, no este móvil" in r[3]


# --- Los sitios -------------------------------------------------------------- #
@con_node
def test_borrar_un_sitio_pide_confirmacion_y_borra_todas_sus_medidas(wifi):
    historia = [*SITIOS, sitio(7, "sala", 70), sitio(8, "Sala", 40, ssid="Otra")]
    r = wifi("""
        const pulsa = () => acciones["wifi-borrar"]({ dataset: { sitioId: "1" } }), dichas = () => pone("DELETE").map((p) => p.ruta);
        __respuestaDialogo = false; await pulsa(); const no = dichas();
        R["DELETE /api/wifi/spots/1"] = { status: 204 }; R["DELETE /api/wifi/spots/7"] = { status: 404, body: { detail: "No está" } };
        __respuestaDialogo = true; await pulsa(); return [no, dichas(), __dialogos[1], __avisos];
    """, historia=historia)
    assert r[0] == [], "cancelar no borra"
    assert sorted(r[1]) == ["/api/wifi/spots/1", "/api/wifi/spots/7"], "la medida vieja del mismo sitio reaparecería; la de otra red no se toca"
    assert "«Sala»" in r[2]["titulo"] and "sus 2 medidas" in r[2]["texto"] and r[2]["peligro"] is True
    assert r[3] == [["Se borró «Sala».", "good"]]


@con_node
def test_si_no_se_puede_borrar_se_dice_y_el_sitio_sigue(wifi):
    r = wifi("""R["DELETE /api/wifi/spots/2"] = { status: 500, body: { detail: "Base ocupada" } }; await acciones["wifi-borrar"]({ dataset: { sitioId: "2" } }); return [__avisos, sale("#wifi-sitios")];""")
    assert r[0] == [["No se pudo borrar «Cocina» del todo. Base ocupada.", "bad"]] and "Cocina" in r[1]


@con_node
def test_sin_sitios_y_sin_poder_leerlos_son_dos_cosas(wifi):
    vacio = wifi('return [sale("#wifi-sitios"), sale("#wifi-mapa")];', lista=[])
    assert "Todavía no has medido ningún sitio" in vacio[0] and "Cada sitio que midas aparecerá aquí" in vacio[1]
    mal = wifi("""R["GET /api/wifi/spots"] = { status: 500, body: { detail: "Base ocupada" } }; await abre(); const uno = sale("#wifi-sitios");
        R["GET /api/wifi/spots"] = { body: { places: %s, history: [] } }; await acciones["wifi-releer-sitios"](); const dos = sale("#wifi-sitios");
        R["GET /api/wifi/spots"] = { status: 500, body: { detail: "Base ocupada" } }; await acciones["wifi-releer-sitios"](); return [uno, dos, sale("#wifi-sitios")];""" % J(SITIOS), abrir=False)
    assert "No se pudieron leer los sitios medidos" in mal[0] and "Todavía no has medido" not in mal[0] and "wifi-releer-sitios" in mal[0]
    assert "Dormitorio" in mal[1] and "No se pudieron leer" not in mal[1]
    assert "Dormitorio" in mal[2] and "Los de abajo son los de la última lectura." in mal[2]


@con_node
def test_lo_que_no_se_midio_se_dice_y_no_es_un_cero(wifi):
    r = wifi('return [sale("#wifi-sitios"), sale("#wifi-mapa")];', lista=[sitio(1, "Sala", None, router_ms=None, loss_pct=None), sitio(2, "Patio", 0, loss_pct=38, router_ms=0.4)])
    sala, patio = re.findall(r'<li data-sitio="f.*?</li>', r[0], re.S)
    assert "No se sabe</b>" in sala and "No se sabe cuánto tarda" in sala and " 0 %" not in sala and "Pierde" not in sala
    assert "0 %, mala" in patio and "Tarda 1 ms" in patio and "Pierde 38 de cada 100" in patio
    assert "Sala" not in r[1] and "Patio" in r[1], "sin señal no hay distancia que dibujar"


@con_node
def test_el_mismo_sitio_en_dos_redes_se_distingue(wifi):
    html = wifi('return sale("#wifi-sitios");', lista=[sitio(1, "Sala", 88), sitio(2, "sala", 70, ssid="Casa-5G"), sitio(3, "Patio", 50)])
    assert "Sala, en «Casa»" in html and "sala, en «Casa-5G»" in html and "Patio, en" not in html


@con_node
def test_en_el_dibujo_nada_se_pisa_y_ningun_sitio_se_calla(js):  # noqa: F811
    """500 casas inventadas con un generador fijo: las tarjetas no se tapan, y quien suena mejor queda más cerca."""
    r = js("""
        let s = 7; const azar = () => { s = (s * 1103515245 + 12345) % 2147483648; return s / 2147483648; };
        const malos = [], pisa = (a, b) => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1]; let sueltos = 0;
        for (let k = 0; k < 500; k += 1) {
          const n = k % 9 === 8 ? 40 : k % 9, w = 692 + Math.floor(azar() * 700);
          const sitios = Array.from({ length: n }, (_, i) => ({ p: Math.floor(azar() * 101), nombre: "Sitio ".repeat(1 + Math.floor(azar() * 4)) + i, lineas: 2 }));
          const { puestos, yo } = wifiColocar(sitios, Math.floor(azar() * 101), w), cajas = puestos.filter((x) => !x.solo).map((x) => x.caja);
          if (puestos.length !== n) malos.push(["falta", k]);
          if (!yo) malos.push(["sin PC", k]);
          sueltos += puestos.filter((x) => x.solo).length;
          cajas.forEach((c, i) => { if (c[0] < 0 || c[1] < 0 || c[2] > w || c[3] > WIFI_M.suelo) malos.push(["fuera", k]); cajas.slice(i + 1).forEach((d) => { if (pisa(c, d)) malos.push(["pisa", k]); }); });
          const lejos = (x) => Math.hypot(x.x - WIFI_M.cx, x.y - WIFI_M.cy);
          puestos.forEach((a) => puestos.forEach((b) => { if (a.p > b.p + 1 && lejos(a) > lejos(b) + 2) malos.push(["lejos", k, a.p, b.p]); }));
        }
        return [malos.slice(0, 5), sueltos > 0];
    """)
    assert r[0] == [] and r[1] is True, "con 40 sitios tiene que haber puntos sin rótulo: si no, la prueba no aprieta"


@con_node
def test_con_cuarenta_sitios_estan_todos_en_la_lista(wifi):
    html = wifi('return [sale("#wifi-sitios"), __el("#wifi-sitios").className];', lista=[sitio(k, f"Sitio {k}", 100 - k) for k in range(1, 41)])
    assert html[0].count("<li ") == 40 and "40 medidos" in html[0] and "pocos" not in html[1], "la lista no se esconde si no caben en el dibujo"


# --- El canal y los avisos --------------------------------------------------- #
@con_node
def test_el_canal_se_explica_con_las_redes_de_cada_uno(wifi):
    html = wifi('return sale("#wifi-canal");')
    assert "El canal 149 está más libre que el tuyo" in html and "El más libre" in html and "Redes buscadas" in html
    filas = {re.search(r"<b>(\d+)</b>", f).group(1): f for f in re.findall(r"<li class=.*?</li>", html, re.S)}
    assert list(filas) == ["36", "116", "149"]
    assert "Tu Wi‑Fi y 2 redes vecinas" in filas["116"] and "FIBRA-1 y 1 que no dice su nombre" in filas["116"] and filas["116"].count("<svg") == 3
    assert "Libre" in filas["149"] and "<svg" not in filas["149"]


@con_node
@pytest.mark.parametrize("cambios, frase", [
    ({"recommendation": None}, "Tu canal, el 116, está bien"),
    ({"current_channel": None, "channels": [], "recommendation": None}, "No se sabe si te conviene otro canal"),
    ({"current_channel": {**ANALISIS["current_channel"], "band": "6"}, "channels": [], "recommendation": None}, "no compara unos canales con otros")])
def test_sin_recomendacion_se_dice_por_que(wifi, cambios, frase):
    assert frase in wifi('return sale("#wifi-canal");', t={**WIFI, "analysis": {**ANALISIS, **cambios}})


@con_node
def test_buscar_redes_otra_vez_ensena_que_esta_en_marcha_y_se_queda_con_lo_nuevo(wifi):
    r = wifi("""
        let pasa; setTimeout = (fn, ms) => { if (ms === WIFI_BUSCA) pasa = fn; else __temporizadores.push({ fn, ms }); return 0; };
        const fin = acciones["wifi-buscar"](); void acciones["wifi-buscar"](); for (let i = 0; i < 20; i += 1) await null;
        const medio = sale("#wifi-canal"); R["GET /api/wifi"] = { body: %s }; pasa(); await fin;
        return [medio, sale("#wifi-canal"), __peticiones.filter((p) => p.ruta.startsWith("/api/wifi?") || p.ruta === "/api/wifi").map((p) => p.ruta), __el("#voz").textContent];
    """ % J({**WIFI, "analysis": {**ANALISIS, "recommendation": None}}))
    assert "Buscando redes…" in r[0] and 'aria-busy="true"' in r[0] and "El canal 149" in r[0], "mientras busca se ve la lista de antes"
    assert "Tu canal, el 116, está bien" in r[1] and "Buscando" not in r[1] and r[3] == "Redes buscadas."
    assert r[2] == ["/api/wifi", "/api/wifi?scan=true", "/api/wifi"]


@con_node
def test_si_no_se_pueden_buscar_las_redes_queda_la_lista_de_antes(wifi):
    r = wifi("""R["GET /api/wifi?scan=true"] = { status: 500, body: { detail: "Windows no quiso" } }; await acciones["wifi-buscar"](); return [__avisos, sale("#wifi-canal"), sale("#wifi-canal").includes("Buscando")];""")
    assert r[0] == [["No se pudieron buscar las redes. Windows no quiso.", "bad"]] and "El canal 149" in r[1] and r[2] is False


@con_node
def test_la_red_gemela_se_explica_y_decir_que_es_mia_se_puede_deshacer(wifi):
    r = wifi("""
        const antes = sale("#wifi-aviso"), clave = %s; R["POST /api/security/accept"] = { body: {} }; R["POST /api/security/reopen"] = { body: {} };
        const el = { dataset: { clave }, setAttribute() {}, removeAttribute() {} }; await acciones["wifi-es-mia"](el);
        const callado = [sale("#wifi-aviso"), __el("#wifi-aviso").hidden, __el("#undo-text").textContent]; await deshacer();
        return [antes, callado, sale("#wifi-aviso"), pone("POST").map((p) => [p.ruta, p.cuerpo])];
    """ % J(GEMELA["security_key"]), t={**WIFI, "analysis": {**ANALISIS, "warnings": [GEMELA]}})
    assert "«Casa», la tuya" in r[0] and "«Casa», sin contraseña" in r[0] and "Riesgo alto" in r[0] and "No entres." in r[0]
    assert r[1][:2] == ["", True] and "como tuya" in r[1][2]
    assert "Es mía" in r[2], "al deshacer, el aviso vuelve"
    cuerpo = {"key": GEMELA["security_key"]}
    assert r[3] == [["/api/security/accept", cuerpo], ["/api/security/reopen", cuerpo]]


@con_node
def test_un_nombre_con_etiquetas_sale_escapado_en_el_wifi(wifi):
    malo = "<b>Red</b>"
    a = json.loads(J({**ANALISIS, "warnings": [{**GEMELA, "title": malo, "text": malo, "action": malo}]}).replace("FIBRA-1", malo).replace("Vecina", malo))
    r = wifi("""const out = ["#wifi-mapa", "#wifi-sitios", "#wifi-canal", "#wifi-conexion", "#wifi-aviso", "#wifi-nombres"].map(sale); out.push(wifiMidiendoHtml(%s)); wifiEst.fin = { bien: true, texto: %s }; wifiPintarForma(); out.push(sale("#wifi-fin")); return out;""" % (J(malo), J(malo)),
             t={**WIFI, "connection": {**CON, "ssid": malo, "standard": malo}, "analysis": a}, lista=[sitio(1, malo, 88), sitio(2, malo, 50, ssid="Otra")])
    assert all(malo not in h for h in r) and all("&lt;b&gt;Red" in h for h in r)
    no = wifi('return sale("#wifi-no");', t={"available": False, "reason": "apagado", "connection": None, "title": malo, "explanation": malo, "action": malo})
    assert malo not in no and "&lt;b&gt;Red" in no


# =========================================================================== #
# Lo que está escrito en los archivos
# =========================================================================== #
def test_la_vista_wifi_tiene_un_solo_boton_azul():
    seccion = re.search(r'<section class="view" id="view-wifi".*?\n {8}</section>', INDEX, re.S)
    assert seccion, "no se encuentra #view-wifi en index.html"
    assert seccion.group(0).count("btn-primary") == 1 and "btn-primary" not in WIFI_JS
    for id_ in re.findall(r'\$\("#(wifi-[\w-]+)"\)', WIFI_JS):
        assert f'id="{id_}"' in INDEX or f'id="{id_}"' in WIFI_JS, f"wifi.js busca #{id_} y nadie lo pone"


def test_lo_que_se_pinta_no_lleva_estilos_ni_ordenes_dentro_del_html():
    for texto in (FICHA_JS, WIFI_JS):
        assert not re.search(r"<[^>`]*\s(?:style|on\w+)=", texto)
        assert "http://" not in texto and "https://" not in texto
