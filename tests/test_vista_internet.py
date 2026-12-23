"""La vista Internet: cortes y línea de tiempo, velocidad, Wi‑Fi, consumo e informe (lienzo del 22-dic-2026).

El panel corre en Node con sus guiones de verdad (arnés de test_revision_panel) y con el reloj parado.
Los cortes los escribe el servidor real con la casa simulada de test_internet_monitor: ninguna prueba toca la red.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import pytest

from agent.wifi_info import senal_en_palabras
from panel import INDEX, PANEL
from test_conectividad_app import app, client  # noqa: F401
from test_internet_monitor import casa  # noqa: F401
from test_portada_hilo import BIEN
from test_revision_panel import con_node, js  # noqa: F401

J = json.dumps
VISTA = (PANEL / "vistas" / "internet.js").read_text(encoding="utf-8")
USOS = {"videollamadas": True, "juegos": False, "video": None}
VACIO = {"generated_at": "2026-12-22T15:00:00+00:00", "hours": 24, "summary": {"observed_seconds": 0, "availability_pct": None, "outages": 0},
         "segments": [], "period_outages": [], "outages": [], "outages_total": 0, "criteria": {}}
LAS_TRES = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
INFORME = "INFORME DE LA CONEXIÓN\nGenerado el 22/12/2026 15:00\n\nRESUMEN\n- Cortes: 2\n\nCORTES\n- 21/12/2026 <b>21:03</b>, 14 min.\n"


@pytest.fixture(autouse=True)
def _hora_de_la_prueba(monkeypatch):
    """Las horas que se leen son las del navegador: aquí, siempre las mismas."""
    monkeypatch.setenv("TZ", "UTC")


def prueba(baja, *, hace=1, sube=38, plan=300):
    pct = round(100 * baja / plan) if plan and baja is not None else None
    return {"timestamp": f"2026-12-22T{15 - hace:02d}:00:00+00:00", "download_mbps": baja, "upload_mbps": sube, "latency_ms": 21.0,
            "bufferbloat": None, "plan": {"download_pct": pct, "text": f"Llegan {baja} de los {plan} Mbps contratados ({pct} %)."} if pct else None}


def velocidad(*bajas, plan=300, **mas):
    return {"tests": [prueba(b, hace=i + 1, plan=plan) for i, b in enumerate(bajas)], "running": False, "phase": None,
            "typical_download_mbps": None, "plan": {"down_mbps": plan, "up_mbps": None}, **mas}


def fase(*pasos):
    nombres = {"latencia": ("Respuesta", "ms"), "bajada": ("Bajada", "Mbps"), "subida": ("Subida", "Mbps")}
    return {"phase": "x", "steps": [{"key": k, "name": nombres[k][0], "unit": nombres[k][1], "state": e, "value": v} for k, e, v in pasos]}


def consumo(horas, **mas):
    puntos = [{"t": f"2026-12-22T{i:02d}:00:00+00:00", "down_bytes": h, "up_bytes": None if h is None else h // 10} for i, h in enumerate(horas)]
    return {"enabled": True, "available": True, "now": {"down_mbps": 18.4, "up_mbps": 1.2, "at": LAS_TRES.isoformat()}, "bucket_seconds": 3600,
            "down_bytes": sum(h or 0 for h in horas), "up_bytes": 1, "points": puntos, **mas}


SITIOS = {"places": [{"place": "Sala <b>grande</b>", "signal_pct": 88, "quality": "excelente", "timestamp": "2026-12-19T10:00:00+00:00"},
                     {"place": "Patio", "signal_pct": None, "quality": None, "timestamp": "2026-12-19T11:00:00+00:00"}]}


def escena(informe, *, vel=None, gasto=None, sitios=None, net=None, ahora=None):
    """JavaScript con el reloj parado, las respuestas del servidor puestas y la vista abierta."""
    cuando = int((ahora or LAS_TRES).timestamp() * 1000)
    dia, semana = informe if isinstance(informe, tuple) else (informe, informe)
    return f"""
      {{ const Real = Date; Date = class extends Real {{ constructor(...a) {{ if (a.length) super(...a); else super({cuando}); }} static now() {{ return {cuando}; }} }}; }}
      const pon = (ruta, body, status) => {{ __respuestas["GET " + ruta] = {{ status: status || 200, body }}; }};
      const malo = (ruta) => pon(ruta, {{ detail: "La base de datos no contestó." }}, 500);
      pon(INET_RUTAS["cortes-24"], {J(dia)}); pon(INET_RUTAS["cortes-168"], {J(semana)});
      pon("/api/internet/speedtests", {J(vel or velocidad())}); pon("/api/wifi/spots", {J(sitios or {"places": []})});
      pon("/api/router/traffic", {J(gasto or {"enabled": False})}); pon("/api/preferences", {{ plan_down_mbps: null, plan_up_mbps: null, speedtest_auto: "off" }});
      let hoja = {{ status: 200, texto: {J(INFORME)} }};
      const deAntes = fetch;
      fetch = async (ruta, o) => {{
        if (!ruta.startsWith("/api/internet/report.txt")) return deAntes(ruta, o);
        __peticiones.push({{ metodo: "GET", ruta, cuerpo: null }});
        return {{ ok: hoja.status < 300, status: hoja.status, headers: {{ get: () => null }}, text: async () => hoja.texto }};
      }};
      const crudo = (s) => __el(s).innerHTML;
      const leer = (s) => crudo(s).replace(/<svg.*?<\\/svg>/g, " ").replace(/<[^>]+>/g, " ").replace(/&nbsp;|\\u00a0/g, " ").replace(/\\s+/g, " ").trim();
      const boton = (datos) => ({{ dataset: datos, getAttribute: () => null, setAttribute() {{}}, removeAttribute() {{}} }});
      const pedido = () => __peticiones.splice(0).map((p) => [p.metodo, p.ruta, p.cuerpo]);
      const abrir = async () => {{ state.view = "internet"; state.internet = {J(net or {**BIEN, "quality": {"level": "buena", "uses": USOS}})}; vistas.internet.pintar(); await vistas.internet.entrar(); vistas.internet.pintar(); }};
    """


_DIA: list = []      # medirlo tarda; lo que devuelve es siempre lo mismo


def dia_movido(casa):  # noqa: F811
    """Ocho horas: 2 h bien, 14 min de corte, 1 h bien, 3 h con la PC apagada y el resto bien. Cortes, del servidor."""
    if _DIA:
        casa.t = _DIA[1]
        return tuple(json.loads(_DIA[0]))
    casa.pasar(-8 * 3600)
    casa.medir(240)
    casa.cae_el_proveedor()
    casa.medir(28)
    casa.vuelve()
    casa.medir(120)
    casa.pasar(3 * 3600)
    casa.medir(212)
    actual = casa.m.current()
    _DIA[:] = [J([{**casa.m.report(hours=h), "current": actual} for h in (24, 168)]), casa.t]
    return tuple(json.loads(_DIA[0]))


# --- La línea de tiempo ------------------------------------------------------ #
def _tramos(d: str) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in re.findall(r"M([\d.]+) [\d.]+H([\d.]+)", d)]


@con_node
def test_lo_que_no_se_midio_nunca_se_dibuja_como_bien(js, casa):  # noqa: F811
    informe = dia_movido(casa)
    r = js(escena(informe, ahora=casa.t) + 'await abrir(); return crudo("#inet-cortes-c").split(`class="tiempo"`)[1];')     # sin la leyenda
    recta = _tramos(re.search(r'class="inl-ok" d="([^"]*)"', r)[1])
    puntos = [float(x) for x in re.findall(r"M([\d.]+) ", re.search(r'class="inl-nd" d="([^"]*)"', r)[1])]
    ancho = float(re.search(r'viewBox="0 0 (\d+) ', r)[1])
    # 24 h de línea: 8 h de vida, y de ellas 3 sin medir. Lo entero mide lo medido y ni un píxel más.
    segs = informe[0]["segments"]
    bien = sum(s["seconds"] for s in segs if s["state"] == "ok") / 86400 * ancho
    assert {s["state"] for s in segs} == {"ok", "corte", "sin_datos"}
    assert sum(b - a for a, b in recta) == pytest.approx(bien, abs=1)
    assert len(puntos) > 50 and not [p for p in puntos if any(a < p < b for a, b in recta)], "un punto cayó sobre un tramo entero"
    assert r.count('class="inl-cabo"') == 1, "un corte, una marca"


@con_node
def test_la_linea_se_puede_leer_en_una_tabla(js, casa):  # noqa: F811
    informe = dia_movido(casa)
    r = js(escena(informe, ahora=casa.t) + """
      await abrir();
      const antes = crudo("#inet-cortes-c").includes("<table");
      acciones["inet-tramos"]();
      return { antes, filas: [...crudo("#inet-cortes-c").matchAll(/<tr><td>(.*?)<\\/td><td>(.*?)<\\/td><td class="n-(\\w*)">(.*?)<\\/td><td>(.*?)<\\/td>/g)].map((m) => m.slice(1)), abre: crudo("#inet-cortes-c") };
    """)
    assert r["antes"] is False and 'aria-expanded="true"' in r["abre"] and 'id="inet-tabla" tabindex="0"' in r["abre"]
    assert [(f[3], f[2]) for f in r["filas"]] == [
        ("Con internet", ""), ("No se midió", "none"), ("Con internet", ""), ("Corte", "bad"), ("Con internet", ""), ("No se midió", "none")]
    assert r["filas"][0][1] == "ahora" and r["filas"][3][4].startswith("14 min")
    assert r["filas"][-1][0].startswith("ayer, "), "lo de ayer lleva su día: 15:00 sola se leería como de hoy"


@con_node
def test_los_cortes_se_cuentan_con_su_periodo_y_se_agrupan_por_dia(js, casa):  # noqa: F811
    informe = dia_movido(casa)
    informe[0]["outages"][0]["text"] = informe[0]["period_outages"][0]["text"] = "De 1 a 2 <b>x</b>."
    viejo = {**informe[0]["outages"][0], "started_at": "2026-12-14T10:00:00+00:00", "ended_at": "2026-12-14T10:05:00+00:00", "text": "Uno viejo."}
    informe[0]["outages"].append(viejo)
    informe[0]["outages_total"] = 2
    r = js(escena(informe, ahora=casa.t) + """
      await abrir();
      const hoy = leer("#inet-cortes-c"), html = crudo("#inet-cortes-c");
      acciones["inet-todos"]();
      return { hoy, html, todos: leer("#inet-cortes-c") };
    """)
    assert re.search(r"1 corte, 14 min desde ayer a las \d\d:\d\d\. Funcionó el 9\d(,\d)? % de las 4 h \d+ min que se pudieron medir", r["hoy"])
    assert "De 1 a 2 &lt;b&gt;x&lt;/b&gt;." in r["html"] and "<b>x</b>" not in r["html"]
    assert "Ver el otro" in r["hoy"] and "2 cortes en 30 días" in r["hoy"] and "Uno viejo" not in r["hoy"]
    assert "14 dic Uno viejo." in r["todos"] and "Ver solo las últimas 24 horas" in r["todos"]
    assert "Se cuenta un corte cuando fallan 2 mediciones seguidas. Con la PC apagada o suspendida no se mide." in r["hoy"]


@con_node
def test_un_corte_en_marcha_no_da_un_porcentaje_ni_un_final(js, casa):  # noqa: F811
    casa.medir(60)
    casa.cae_el_proveedor()
    casa.medir(20)
    r = js(escena({**casa.m.report(hours=24), "current": casa.m.current()}, ahora=casa.t) + 'await abrir(); return leer("#inet-cortes-c");')
    assert "y el último sigue. Se midieron" in r and "Funcionó" not in r
    assert "Ahora Desde las 15:30, y sigue." in r and "15:30, sigue" in r


@con_node
def test_a_ratos_y_los_cortes_muy_juntos_se_ven_y_se_cuentan(js, casa):  # noqa: F811
    casa.pasar(-10 * 3600)
    casa.medir(120)
    for _ in range(2):
        casa.cae_el_proveedor()
        casa.medir(4)
        casa.vuelve()
        casa.medir(6)
    casa.medir(480)
    casa.perdida = 25.0
    casa.medir(60)
    casa.perdida = 0.0
    casa.medir(120)
    informe = {**casa.m.report(hours=24), "current": casa.m.current()}
    assert len(informe["period_outages"]) == 2
    r = js(escena(informe, ahora=casa.t) + """
      await abrir();
      return { linea: crudo("#inet-cortes-c").split(`class="tiempo"`)[1].split(`class="horas"`)[0], dice: leer("#inet-cortes-c") };
    """)
    assert r["linea"].count('class="inl-cabo"') == 1 and re.search(r"2 cortes desde las \d\d:\d\d", r["linea"]), "si no caben dos marcas, el rótulo dice cuántos son"
    assert re.search(r'class="inl-onda" d="M[^"]+q', r["linea"]) and re.search(r">A ratos, \d\d:\d\d<", r["linea"])
    assert r["dice"].startswith("2 cortes, "), "la cuenta no sale de las marcas"


@con_node
def test_los_7_dias_piden_lo_suyo_y_dicen_que_dia_no_se_midio(js, casa):  # noqa: F811
    informe = dia_movido(casa)
    r = js(escena(informe, ahora=casa.t) + """
      await abrir(); pedido();
      acciones["inet-periodo"](boton({ horas: "168" }));
      const leyendo = leer("#inet-cortes-c");
      for (let i = 0; i < 50; i += 1) await null;                // lo que tarda en llegar la respuesta
      return { leyendo, pide: pedido(), dias: [...crudo("#inet-cortes-c").matchAll(/<li><b>(.*?)<\\/b>.*?<span class="n-([\\w-]+)">(.*?)<\\/span><\\/li>/g)].map((m) => m.slice(1)), frase: leer("#inet-cortes-c") };
    """)
    assert "Leyendo los cortes" in r["leyendo"]
    assert r["pide"] == [["GET", "/api/internet?hours=168&days=30&buckets=12", None]]
    assert [d[0] for d in r["dias"]] == ["Lun 14", "Mar 15", "Mié 16", "Jue 17", "Vie 18", "Sáb 19", "Hoy"]
    assert r["dias"][0][1:] == ["none", "No se midió"] and r["dias"][-1][1:] == ["bad", "14 min de corte"]
    assert "en 7 días" in r["frase"]


@con_node
def test_de_un_dia_sin_horas_se_dice_por_que_su_linea_va_a_puntos(js, casa):  # noqa: F811
    informe = dia_movido(casa)
    informe[1]["week"]["days"][0].update(text="10 min de corte", level="bad", note="De ese día ya solo se guarda el <resumen>, sin las horas.")
    r = js(escena(informe, ahora=casa.t) + """
      await abrir(); acciones["inet-periodo"](boton({ horas: "168" }));
      for (let i = 0; i < 50; i += 1) await null;
      return crudo("#inet-cortes-c");
    """)
    assert "10 min de corte</span><small>De ese día ya solo se guarda el &lt;resumen&gt;, sin las horas.</small></li>" in r
    assert r.count("<small>") == 1, "solo el día que lo necesita"


# --- Un fallo no borra lo que ya se sabía ------------------------------------ #
@con_node
def test_cada_trozo_que_falla_lo_dice_en_su_sitio_y_los_demas_siguen(js, casa):  # noqa: F811
    r = js(escena(dia_movido(casa), vel=velocidad(212), ahora=casa.t) + """
      malo(INET_RUTAS["cortes-24"]); malo("/api/router/traffic"); hoja = { status: 500, texto: "" };
      await abrir();
      const mal = ["#inet-cortes-c", "#inet-gasto", "#inet-informe"].map(leer), vel = leer("#inet-vel"), html = crudo("#inet-cortes-c");
      hoja = { status: 200, texto: "UNO\\nDOS\\n\\nTRES\\n" }; pedido();
      await acciones["inet-releer"](boton({ trozo: "informe" }));
      return { mal, vel, html, pide: pedido(), informe: leer("#inet-informe") };
    """)
    assert r["mal"][0] == "No se pudieron leer los cortes La base de datos no contestó. Volver a probar"
    assert r["mal"][1].startswith("No se pudo leer el consumo de la casa") and r["mal"][2].startswith("No se pudo leer el informe")
    assert 'data-hacer="inet-releer" data-trozo="cortes-24"' in r["html"]
    assert r["vel"].startswith("212 Mbps de bajada")
    assert [p[1] for p in r["pide"]] == ["/api/internet/report.txt?days=30"], "volver a probar pide solo lo que falló"
    assert "UNO" in r["informe"]


@con_node
def test_si_falla_al_actualizar_se_queda_lo_anterior_con_su_hora(js, casa):  # noqa: F811
    r = js(escena(dia_movido(casa), vel=velocidad(212, 198), gasto=consumo([10**9] * 24), sitios=SITIOS, ahora=casa.t) + """
      await abrir();
      ["/api/internet/speedtests", "/api/router/traffic", "/api/wifi/spots", INET_RUTAS["cortes-24"]].forEach(malo); hoja = { status: 500, texto: "" };
      await vistas.internet.entrar();
      return ["#inet-vel", "#inet-gasto", "#inet-wifi", "#inet-cortes-c", "#inet-informe"].map(leer);
    """)
    for texto, queda in zip(r, ("212 Mbps de bajada", "Bajado en 24 h 24 GB", "88 %, excelente", "1 corte, 14 min", "Generado el 22/12/2026")):
        assert "No se pudo actualizar:" in texto and "Esto se leyó hoy a las " in texto and queda in texto, texto


@con_node
def test_una_respuesta_vieja_no_pisa_a_la_nueva(js, casa):  # noqa: F811
    r = js(escena(dia_movido(casa), ahora=casa.t) + f"""
      await abrir();
      const espera = [];
      fetch = () => new Promise((f) => espera.push((body) => f({{ ok: true, status: 200, headers: {{ get: () => null }}, json: async () => body }})));
      const a = inetLeer("vel"), b = inetLeer("vel");
      espera[1]({J(velocidad(300))}); await b;
      espera[0]({J(velocidad(111))}); await a;
      return leer("#inet-vel");
    """)
    assert r.startswith("300 Mbps de bajada")


# --- ¿Para qué da ahora? y qué hacer ----------------------------------------- #
@con_node
def test_para_que_da_distingue_si_no_y_no_se_sabe(js, casa):  # noqa: F811
    lento = {**BIEN, "slow": True, "title": "Va lento o a ratos", "action": "Mira si alguien <i>descarga</i>.", "quality": {"level": "mala", "uses": USOS}}
    corte = {**BIEN, "status": "proveedor", "title": "Sin internet", "action": "Llama.", "outage": {"started_at": "2026-12-22T14:51:00+00:00", "ended_at": None}}
    r = js(escena(VACIO) + f"""
      const ver = (net) => {{ state.internet = net; inetVista.pintar(net); return [leer("#inet-pie"), crudo("#inet-pie")]; }};
      return [{J({**BIEN, "quality": {"level": "buena", "uses": USOS}})}, {J({**BIEN, "quality": None})}, {J(lento)}, {J(corte)}, null].map(ver);
    """)
    pie = [x[0] for x in r]
    assert pie[0] == "¿Para qué da ahora? Videollamadas Sí Juegos No Vídeo No se sabe"
    assert pie[1] == pie[4] == "¿Para qué da ahora? Videollamadas No se sabe Juegos No se sabe Vídeo No se sabe"
    assert "Qué hacer Mira si alguien &lt;i&gt;descarga&lt;/i&gt;." in pie[2] and "Juegos No" in pie[2], "va lento: qué hacer y para qué da"
    assert "Qué hacer Llama." in pie[3] and "¿Para qué da" not in pie[3]
    # La respuesta va con icono y palabra, no solo con color.
    assert re.search(r'n-ok"><svg[^>]*><use href="#i-check"', r[0][1]) and re.search(r'n-bad"><svg[^>]*><use href="#i-x"', r[0][1])


@con_node
def test_un_solo_boton_azul(js, casa):  # noqa: F811
    """El azul es «¿Qué falla?» y solo cuando algo falla; lo demás de la vista va sin él."""
    r = js(escena(dia_movido(casa), vel=velocidad(), ahora=casa.t) + """
      await abrir();
      return ["#inet-pie", "#inet-cortes-c", "#inet-vel", "#inet-wifi", "#inet-gasto", "#inet-informe"].map(crudo).join("");
    """)
    assert "data-hacer" in r and "btn-primary" not in r


# --- Velocidad ---------------------------------------------------------------- #
@con_node
def test_medir_la_velocidad_pide_una_vez_y_cuenta_por_donde_va(js, casa):  # noqa: F811
    va = fase(("latencia", "hecho", 21.0), ("bajada", "va", 187.35), ("subida", "falta", None))
    r = js(escena(VACIO) + f"""
      await abrir(); pedido();
      let acaba; const dicho = []; decir = (t) => dicho.push(t);
      __respuestas["POST /api/internet/speedtest"] = {{ body: {J(prueba(212))} }};
      const f0 = fetch; fetch = async (ruta, o) => {{ if (ruta === "/api/internet/speedtest") await new Promise((f) => {{ acaba = f; }}); return f0(ruta, o); }};
      const fin = acciones["inet-medir-vel"]();
      const empieza = leer("#inet-vel"), html = crudo("#inet-vel");
      void acciones["inet-medir-vel"]();                         // un segundo toque no lanza otra
      emitir("speedtest", {J(va)});
      const media = leer("#inet-vel");
      pon("/api/internet/speedtests", {J(velocidad(212))});
      acaba(); await fin;
      return {{ empieza, html, media, final: leer("#inet-vel"), pide: pedido().filter((p) => p[1].includes("speedtest")), dicho }};
    """)
    assert "Respuesta midiendo Bajada después Subida después Midiendo… Puedes seguir usando la app." in r["empieza"]
    assert 'aria-disabled="true"' in r["html"]
    assert r["media"].startswith("187 Mbps de bajada hasta ahora Respuesta 21 ms Bajada midiendo Subida después")
    assert r["final"].startswith("212 Mbps de bajada 38 Mbps de subida") and "71 % de lo contratado" in r["final"]
    assert [p[:2] for p in r["pide"]] == [["POST", "/api/internet/speedtest"], ["GET", "/api/internet/speedtests?limit=30"]]
    assert r["dicho"] == ["Midiendo la velocidad.", "212 Mbps de bajada y 38 de subida."], "lo que cambia solo, se dice"


@con_node
def test_si_la_prueba_falla_se_dice_por_que_y_queda_la_ultima_buena(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(212)) + """
      await abrir();
      __respuestas["POST /api/internet/speedtest"] = { status: 502, body: { detail: "El servidor <b>no</b> contestó." } };
      await acciones["inet-medir-vel"]();
      const mia = leer("#inet-vel"), html = crudo("#inet-vel");
      emitir("speedtest", { phase: "empezando", steps: null });     // la automática empieza: se borra el fallo
      const otra = leer("#inet-vel");
      emitir("speedtest", { phase: "error", error: "Se cortó internet a media prueba." });
      return { mia, html, otra, ajena: leer("#inet-vel") };
    """)
    assert r["mia"] == ("La prueba no se pudo hacer El servidor &lt;b&gt;no&lt;/b&gt; contestó. "
                        "La última que salió bien es de hoy a las 14:00: 212 Mbps de bajada. Medir la velocidad")
    assert 'data-hacer="inet-medir-vel"' in r["html"] and "aria-disabled" not in r["html"]
    assert "no se pudo" not in r["otra"] and "Midiendo…" in r["otra"]
    assert "Se cortó internet a media prueba." in r["ajena"]


@con_node
def test_si_ya_hay_una_prueba_en_marcha_se_sigue_esa(js, casa):  # noqa: F811
    corriendo = {**velocidad(212), "running": True, "phase": fase(("latencia", "hecho", 21.0), ("bajada", "va", 90.0), ("subida", "falta", None))}
    r = js(escena(VACIO, vel=velocidad(212)) + f"""
      await abrir();
      __respuestas["POST /api/internet/speedtest"] = {{ status: 409, body: {{ detail: "Ya hay una prueba en marcha." }} }};
      pon("/api/internet/speedtests", {J(corriendo)});
      await acciones["inet-medir-vel"]();
      const sigue = leer("#inet-vel");
      pon("/api/internet/speedtests", {J(velocidad(240))});
      emitir("speedtest", {{ phase: "fin" }});
      for (let i = 0; i < 50; i += 1) await null;
      return [sigue, leer("#inet-vel")];
    """)
    assert r[0].startswith("90 Mbps de bajada hasta ahora") and "no se pudo" not in r[0]
    assert r[1].startswith("240 Mbps de bajada")


@con_node
def test_sin_pruebas_o_sin_plan_no_se_inventa_nada(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(plan=None)) + f"""
      await abrir(); const nada = leer("#inet-vel");
      pon("/api/internet/speedtests", {J(velocidad(212, plan=None))}); await inetLeer("vel"); const sin = crudo("#inet-vel"), oculto = __el("#inet-contratado").hidden;
      pon("/api/internet/speedtests", {J(velocidad(None, 212))}); await inetLeer("vel");
      return {{ nada, sin, oculto, hueco: leer("#inet-vel") }};
    """)
    assert r["nada"].startswith("Todavía no se ha medido") and "0 Mbps" not in r["nada"]
    assert 'data-inet-plan="down_mbps"' in r["sin"] and "¿Cuánto tienes contratado?" in r["sin"] and "contratados" not in r["sin"]
    assert r["oculto"] is True
    assert r["hueco"].startswith("— Mbps de bajada"), "una prueba sin bajada no es una de 0"


@con_node
def test_las_pruebas_hechas_en_otra_casa_se_cuentan_pero_no_se_pintan(js, casa):  # noqa: F811
    fuera = {"elsewhere": 2, "elsewhere_text": "Hay 2 pruebas hechas en otras redes: no se comparan con las de esta."}
    r = js(escena(VACIO, vel=velocidad(**fuera)) + f"""
      await abrir(); const nada = leer("#inet-vel");
      pon("/api/internet/speedtests", {J(velocidad(212, **fuera))}); await inetLeer("vel"); return {{ nada, con: leer("#inet-vel") }};
    """)
    assert r["nada"].startswith("En esta red todavía no se ha medido") and fuera["elsewhere_text"] in r["nada"]
    assert fuera["elsewhere_text"] in r["con"] and r["con"].startswith("212 Mbps")


@con_node
def test_lo_contratado_se_comprueba_antes_de_guardarlo(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(212, plan=None)) + """
      await abrir(); pedido();
      const nota = __el("#n"), caja = __el("#v"), form = { querySelectorAll: () => [], querySelector: (s) => (s === "#inet-plan-v" ? caja : s === ".nota-s" ? nota : null) };
      const con = async (v) => { caja.value = v; await inetGuardarPlan(form); return [nota.textContent, caja.getAttribute("aria-invalid"), pedido()]; };
      const letras = await con("trescientos"), vacio = await con("  ");
      __respuestas["PUT /api/preferences"] = { status: 422, body: { detail: "Demasiado para una casa." } };
      const no = await con("999999");
      __respuestas["PUT /api/preferences"] = { body: {} };
      return { letras, vacio, no, si: await con(" 300,5 Mbps"), avisos: __avisos };
    """)
    assert r["letras"] == ["Escribe solo el número, por ejemplo 300.", "true", []]
    assert r["vacio"] == ["Escribe cuántos Mbps pagas, por ejemplo 300.", "true", []]
    assert r["no"][:2] == ["Demasiado para una casa.", "true"]
    assert r["si"][:2] == ["Guardado.", None]
    assert r["si"][2][0] == ["PUT", "/api/preferences", {"changes": {"plan_down_mbps": 300.5}}]
    assert "/api/internet/speedtests?limit=30" in [p[1] for p in r["si"][2]], "la comparación la hace el servidor: se vuelve a leer"
    assert r["avisos"] == [["Guardado lo que tienes contratado", "good"]]


@con_node
def test_lo_que_se_esta_escribiendo_no_se_pisa_y_al_guardar_ya_se_compara(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(212, plan=None)) + f"""
      await abrir();
      const caja = __el("#v"); caja.dataset.campo = "plan"; caja.value = "50"; document.activeElement = caja;
      pon("/api/internet/speedtests", {J(velocidad(212, plan=500))});
      await inetLeer("vel"); const mientras = leer("#inet-vel");
      __respuestas["PUT /api/preferences"] = {{ body: {{}} }}; caja.value = "500";
      await inetGuardarPlan({{ querySelectorAll: () => [], querySelector: (s) => (s === "#inet-plan-v" ? caja : null) }});
      return [mientras, leer("#inet-vel")];
    """)
    assert "¿Cuánto tienes contratado?" in r[0], "a media cifra no se repinta: se perdería lo escrito"
    assert "42 % de lo contratado" in r[1] and "¿Cuánto tienes" not in r[1]


@con_node
def test_el_historial_se_oye_y_la_raya_de_lo_contratado_esta_a_su_altura(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(212, 150, 300, typical_download_mbps=212, plan=400)) + 'await abrir(); return crudo("#inet-vel");')
    assert "Bajada en las últimas 3 pruebas, en Mbps: hoy a las 12:00, 300; hoy a las 13:00, 150; hoy a las 14:00, 212. Contratados: 400." in r
    alturas = [float(x) for x in re.findall(r'class="col"><i data-v="([\d.]+)"', r)]
    assert alturas == [75.0, 37.5, 53.0] and re.search(r'class="tope"><i data-v="100\.0"', r)
    assert "Lo habitual aquí: 212 Mbps." in r


@con_node
def test_ajustes_guarda_cada_cuanto_se_mide_sola(js, casa):  # noqa: F811
    r = js(escena(VACIO, vel=velocidad(212)) + """
      await inetLeer("prefs", "vel"); pedido();
      const antes = crudo("#aj-vel-c"), ultima = leer("#speed-result");
      __respuestas["PUT /api/preferences"] = { body: {} };
      await acciones["inet-sola"](boton({ cada: "daily" }));
      const bien = [crudo("#aj-vel-c"), pedido()];
      __respuestas["PUT /api/preferences"] = { status: 500, body: { detail: "Disco lleno." } };
      await acciones["inet-sola"](boton({ cada: "6h" }));
      return { antes, ultima, bien, mal: crudo("#aj-vel-c"), avisos: __avisos };
    """)
    assert 'data-cada="off" aria-pressed="true"' in r["antes"] and r["ultima"].startswith("Respuesta 21 ms Bajada 212 Mbps Subida 38 Mbps Medido hoy a las 14:00.")
    assert r["bien"][1] == [["PUT", "/api/preferences", {"changes": {"speedtest_auto": "daily"}}]]
    assert 'data-cada="daily" aria-pressed="true"' in r["bien"][0]
    assert r["mal"] == r["bien"][0] and r["avisos"] == [["No se pudo guardar: Disco lleno.", "bad"]], "si no se guardó, no se marca"


# --- Wi‑Fi -------------------------------------------------------------------- #
@con_node
def test_la_senal_se_llama_igual_que_en_el_servidor(js, casa):  # noqa: F811
    r = js("return [null, ...Array.from({ length: 101 }, (_, i) => i)].map(inetSenal);")
    assert r == [senal_en_palabras(p) for p in [None, *range(101)]] and len(set(r)) == 5


@con_node
def test_el_wifi_de_la_casa(js, casa):  # noqa: F811
    r = js(escena(VACIO, sitios=SITIOS) + f"""
      await abrir(); const con = leer("#inet-wifi"), html = crudo("#inet-wifi"), enlace = __el("#inet-wifi-ir").hidden;
      const wifi = vistas.wifi; delete vistas.wifi; inetPintarWifi(); const sinPantalla = __el("#inet-wifi-ir").hidden; vistas.wifi = wifi;
      state.internet = {J({**BIEN, "medium": "cable", "signal_pct": None})}; inetPintarWifi(); const cable = leer("#inet-wifi");
      state.internet = {J({**BIEN, "signal_pct": None})}; pon("/api/wifi/spots", {{ places: [] }}); await inetLeer("sitios");
      return {{ con, html, enlace, sinPantalla, cable, nada: leer("#inet-wifi") }};
    """)
    assert r["con"].startswith("Señal excelente en esta PC: 94 %.") and "Medidos el 19 de diciembre." in r["con"]
    assert "<b>grande</b>" not in r["html"] and "Sala &lt;b&gt;grande&lt;/b&gt;" in r["html"]
    assert "Patio No se sabe" in r["con"] and "0 %" not in r["con"].replace("100 %", ""), "no medido no es 0"
    assert 'class="plan nd"' in r["html"]
    assert (r["enlace"], r["sinPantalla"]) == (False, True), "sin la pantalla de Wi‑Fi no se ofrece un enlace que no lleva a nada"
    assert r["cable"].startswith("Por cable Esta PC no usa el Wi‑Fi")
    assert r["nada"].startswith("No se sabe la señal") and "Todavía no se ha medido ningún sitio" in r["nada"]


# --- Consumo de la casa ------------------------------------------------------- #
@con_node
def test_las_horas_que_no_se_saben_no_son_horas_de_cero(js, casa):  # noqa: F811
    horas = [10**9, 0, None, None, 3 * 10**9] + [10**8] * 19
    r = js(escena(VACIO, gasto=consumo(horas)) + 'await abrir(); return crudo("#inet-gasto");')
    assert r.count('class="gb"') == 22 and r.count("url(#inet-tr)") == 1, "dos horas seguidas sin saberse son un solo hueco"
    assert "De 02:00 a 04:00 no se sabe." in r and "Lo más alto, 3 GB de bajada entre las 04:00 y las 05:00." in r
    assert "suma toda la casa: no dice qué equipo gasta más" in r


@con_node
def test_empezar_y_dejar_de_contar_el_consumo(js, casa):  # noqa: F811
    nada = {"now": None, "down_bytes": None, "up_bytes": None, "points": []}
    r = js(escena(VACIO) + f"""
      await abrir(); pedido(); const apagado = leer("#inet-gasto");
      __respuestas["PUT /api/preferences"] = {{ body: {{}} }};
      pon("/api/router/traffic", {J({"enabled": True, "available": None, **nada})});
      await acciones["inet-contar"](boton({{ si: "1" }})); const pide = pedido(), empieza = leer("#inet-gasto");
      pon("/api/router/traffic", {J({"enabled": True, "available": False, **nada})}); await inetLeer("gasto"); const no = leer("#inet-gasto");
      await acciones["inet-contar"](boton({{ si: "" }})); const deja = pedido().find((p) => p[0] === "PUT");
      __respuestas["PUT /api/preferences"] = {{ status: 500, body: {{ detail: "Disco lleno." }} }};
      await acciones["inet-contar"](boton({{ si: "1" }}));
      return {{ apagado, pide, empieza, no, deja, avisos: __avisos }};
    """)
    assert r["apagado"].startswith("Está apagado") and r["apagado"].endswith("Empezar a contar")
    assert r["pide"] == [["PUT", "/api/preferences", {"changes": {"router_traffic": True}}], ["GET", "/api/router/traffic?hours=24&buckets=24", None]]
    assert r["empieza"].startswith("Empezando a contar") and r["no"].startswith("Tu router no da este dato")
    assert r["deja"][2] == {"changes": {"router_traffic": False}}
    assert r["avisos"] == [["No se pudo empezar a contar: Disco lleno.", "bad"]]


@con_node
def test_el_consumo_de_ahora_sin_dato_o_en_un_corte(js, casa):  # noqa: F811
    corte = {**BIEN, "status": "proveedor", "outage": {"started_at": "2026-12-22T14:51:00+00:00", "ended_at": None}}
    r = js(escena(VACIO, gasto=consumo([10**9] * 24, now=None)) + f"""
      await abrir(); const sin = leer("#inet-gasto");
      state.internet = {J(corte)}; inetPintarGasto(); return [sin, leer("#inet-gasto")];
    """)
    assert r[0].startswith("Ahora No se sabe el router no contestó Bajado en 24 h 24 GB")
    assert r[1].startswith("Ahora Sin internet desde las 14:51")


# --- El informe para el proveedor --------------------------------------------- #
@con_node
def test_el_informe_se_lee_se_copia_y_se_descarga(js, casa):  # noqa: F811
    r = js(escena(VACIO) + """
      await abrir(); const corto = leer("#inet-informe"), html = crudo("#inet-informe");
      acciones["inet-hoja"](); const entero = crudo("#inet-informe"), dice = __el("#inet-leer").textContent;
      let copiado = null; navigator.clipboard = { writeText: async (t) => { copiado = t; } };
      await acciones["inet-copiar"]();
      navigator.clipboard = undefined; document.execCommand = () => false;
      await acciones["inet-copiar"]();
      return { corto, html, entero, dice, copiado, avisos: __avisos };
    """)
    assert "- Cortes: 2" in r["corto"] and "21/12/2026" not in r["corto"]
    assert "21/12/2026 &lt;b&gt;21:03&lt;/b&gt;" in r["entero"] and 'tabindex="0"' in r["entero"] and r["dice"] == "Ver menos"
    assert 'href="/api/internet/report.txt?days=30" download="informe-de-internet-2026-12-22.txt"' in r["html"]
    assert r["copiado"] == INFORME, "se copia entero aunque se esté viendo el resumen"
    assert [a[1] for a in r["avisos"]] == ["good", "warn"] and "Descargar" in r["avisos"][1][0]


# --- Con el servidor de verdad ------------------------------------------------ #
@con_node
async def test_recien_instalada_cada_panel_dice_que_no_hay_datos(js, client):  # noqa: F811
    async def de(ruta):
        r = await client.get(ruta)
        assert r.status_code == 200, ruta
        return r.json()
    dia, semana = await de("/api/internet?hours=24&days=30&buckets=12"), await de("/api/internet?hours=168&days=30&buckets=12")
    vel, sitios = await de("/api/internet/speedtests?limit=30"), await de("/api/wifi/spots")
    gasto, prefs = await de("/api/router/traffic?hours=24&buckets=24"), await de("/api/preferences")
    r = js(escena((dia, semana), vel=vel, sitios=sitios, gasto=gasto, net=dia["current"]) + f"""
      pon("/api/preferences", {J(prefs)});
      await abrir(); await inetLeer("prefs"); const dia = leer("#inet-cortes-c"), linea = crudo("#inet-cortes-c");
      inet.horas = 168; await inetLeer("cortes-168");
      return {{ dia, linea, semana: leer("#inet-cortes-c"), vel: leer("#inet-vel"), wifi: leer("#inet-wifi"), gasto: leer("#inet-gasto"), pie: leer("#inet-pie"), ajuste: crudo("#aj-vel-c") }};
    """)
    assert r["dia"].startswith("Todavía no hay mediciones de estas 24 horas.")
    assert re.search(r'class="inl-ok" d=""', r["linea"]), "sin mediciones no hay ni un tramo entero"
    assert r["semana"].count("No se midió") == 7 and r["semana"].startswith("Todavía no hay mediciones de estos 7 días.")
    assert r["vel"].startswith("Todavía no se ha medido") and r["gasto"].startswith("Está apagado")
    assert "Todavía no se ha medido ningún sitio" in r["wifi"]
    assert r["pie"].count("No se sabe") == 3
    assert 'data-cada="off" aria-pressed="true"' in r["ajuste"]


def test_todo_lo_que_la_vista_busca_esta_en_la_pagina():
    """Un id que no existe no falla: el trozo se queda en blanco."""
    pintado = set(re.findall(r'id="([\w-]+)"', VISTA))
    buscados = {i for i in re.findall(r'\$\$?\([`"\']#([\w-]+)', VISTA)}
    en_pagina = set(re.findall(r'id="([\w-]+)"', INDEX))
    assert len(buscados) >= 12 and not buscados - en_pagina - pintado
    assert INDEX.count('id="view-internet"') == 1 and "speed-btn" not in INDEX
