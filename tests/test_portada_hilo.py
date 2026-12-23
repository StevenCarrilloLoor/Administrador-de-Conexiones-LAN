"""Portada «El hilo», vista Internet y navegación del teléfono (lienzo aprobado el 22-dic-2026).

Se ejecuta el panel real en Node (arnés de test_revision_panel). El dibujo no se mide aquí:
se comprueba qué estado se cuenta, con qué palabras y qué botón manda.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest

from panel import APP_JS, CSS, GUIONES, INDEX, PANEL
from test_revision_panel import RAIZ, con_node, equipo, js  # noqa: F401

J = json.dumps
BIEN = {"enabled": True, "status": "ok", "title": "Internet funciona", "explanation": "Esta PC llega al router y a internet.",
        "action": "", "measured_at": "2026-12-22T10:00:00+00:00", "medium": "wifi", "signal_pct": 94,
        "router": {"ok": True, "ms": 3}, "internet": {"ok": True, "ms": 21, "loss_pct": 0}, "dns": {"ok": True, "ms": 14},
        "outage": None, "quality": {"level": "buena"}}


# --- Un estado del servidor, una lectura ------------------------------------ #
@con_node
@pytest.mark.parametrize("estado, vivo, tramos", [
    ("ok", "funciona", None), ("proveedor", "corte", None), ("router", "sinrouter", None),
    ("sin_red", None, {"a": "suelto", "b": "nd"}), ("dns", None, {"punto": "cerrado"}), ("portal", None, {"b": "puerta"}),
    ("vpn", None, {"b": "vpn"}), ("sin_distinguir", None, {"a": "nd", "b": "nd"}), ("uno_que_no_existe", None, {"a": "nd", "b": "nd"}),
])
def test_cada_estado_de_internet_tiene_su_dibujo_y_su_voz(js, estado, vivo, tramos):  # noqa: F811
    v = js(f"return vistaInternet({J({**BIEN, 'status': estado, 'title': 'T', 'action': 'Haz esto.'})});")
    assert v["vivo"] == vivo and v["voz"], "lo dibujado tiene que poder oírse"
    assert (v["quieto"] is None) is (tramos is None)
    for k, e in (tramos or {}).items():
        assert v["quieto"][k] == e
    # Con internet bien no hay nada que hacer; con cualquier fallo, sí, y el botón azul es el suyo.
    assert v["azul"] is (estado != "ok") and bool(v["hacer"]) is (estado != "ok")


@con_node
def test_lo_que_no_se_sabe_no_se_cuenta_como_fallo(js):  # noqa: F811
    casos = {"leyendo": "undefined", "sin-leer": "null", "apagada": J({**BIEN, "enabled": False, "status": None}),
             "nosesabe": J({**BIEN, "status": None, "title": "Sin una medición reciente", "slow": None,
                          "explanation": "La última es de hoy a las 14:20, y entonces esta PC no tenía red. Lo de ahora no se sabe."})}
    r = js("return {" + ",".join(f"{J(k)}: vistaInternet({v})" for k, v in casos.items()) + "};")
    for clave, v in r.items():
        assert v["clave"] == clave and v["vivo"] == "nosesabe"
        assert not v["desde"] and "mal" not in v
        assert v["cifra"] in (None, ["No se sabe", ""])
    assert r["apagada"]["encender"] is True and r["apagada"]["cifra"] is None
    assert r["nosesabe"]["frase"].endswith("y entonces esta PC no tenía red. Lo de ahora no se sabe."), "la frase la escribe el servidor"


@con_node
def test_va_lento_cuando_lo_dice_el_servidor(js):  # noqa: F811
    """Lo decide el servidor con sus últimas mediciones: una suelta con pérdida no cambia el estado, y la cifra
    que se enseña es la de esas mediciones (la de la capa), no la de la última."""
    suelta = {**BIEN, "internet": {"ok": True, "ms": 180, "loss_pct": 12}, "quality": {"level": "mala"}, "slow": False}
    lenta = {**BIEN, "slow": True, "title": "Va lento o a ratos", "action": "Mira si alguien está descargando.",
             "explanation": "Responde, pero se pierde el 15 % de lo que se envía. Las videollamadas pueden cortarse.",
             "layers": [{"layer": "internet", "label": "Internet", "ok": True, "state": "aviso",
                         "detail": "Responde en 230 ms, se pierde el 15 %", "short": "230 ms, a ratos"}]}
    tarda = {**lenta, "layers": [{**lenta["layers"][0], "detail": "Responde en 230 ms", "short": "230 ms"}]}
    r = js(f"return [{J(suelta)}, {J({**suelta, 'slow': None})}, {J(lenta)}, {J(tarda)}].map(vistaInternet);")
    assert [v["clave"] for v in r] == ["ok", "ok", "lento", "lento"]
    assert r[2]["titulo"] == lenta["title"] and r[2]["frase"] == lenta["explanation"] and r[2]["hacer"] == lenta["action"]
    assert r[2]["quieto"]["b"] == "onda" and r[2]["quieto"]["calle"]["detalle"] == ["Responde en 230 ms, se pierde el 15 %", "230 ms, a ratos"]
    assert r[2]["cifra"] == ["A ratos", "se pierde el 15 %"] and r[3]["cifra"] == ["A ratos", "responde en 230 ms"]


@con_node
def test_las_capas_se_leen_como_las_escribe_el_servidor(js):  # noqa: F811
    capas = [("pc", "Conectada por cable", "Por cable"), ("router", "No contesta a la prueba, pero deja pasar internet", "Funciona"),
             ("internet", "Responde en 21 ms", "21 ms"), ("dns", "Se encuentran en 14 ms", "14 ms")]
    net = {**BIEN, "router": {"ok": False, "ms": None}, "layers": [
        {"layer": k, "label": k, "ok": True, "state": "ok", "detail": d, "short": c} for k, d, c in capas]}
    r = js(f"return [vistaInternet({J(net)}).pies, vistaInternet({J(BIEN)}).pies];")
    assert r[0] == {k: [d, c] for (_, d, c), k in zip(capas, ("pc", "router", "internet", "paginas"))}
    assert r[1]["internet"] == ["Responde en 21 ms", "21 ms"], "sin capas se dice con los números de siempre"


@con_node
def test_desde_el_movil_no_se_dice_esta_pc(js):  # noqa: F811
    r = js("""
        const dice = (h) => { location.hostname = h; return segunQuienMira("Esta PC llega al router. Mira si esta PC tiene cable."); };
        return [dice("localhost"), dice("192.168.0.9")];
    """)
    assert r == ["Esta PC llega al router. Mira si esta PC tiene cable.", "La PC llega al router. Mira si la PC tiene cable."]


@con_node
def test_solo_hay_un_boton_azul_en_la_portada(js):  # noqa: F811
    por_revisar = equipo(1, trust=None, needs_review=True, unknown_reason=None)
    r = js(f"""
        const azules = (net) => {{ state.internet = net; __equipos([{J(por_revisar)}]); renderOverview();
          return (__el("#attention").innerHTML.match(/btn-primary/g) || []).length + (vistaInternet(net).azul ? 1 : 0); }};
        return [azules({J(BIEN)}), azules({J({**BIEN, "status": "proveedor"})})];
    """)
    assert r == [1, 1]


# --- En casa, resumen del día y actividad ----------------------------------- #
@con_node
def test_en_casa_dice_por_que_no_se_sabe(js):  # noqa: F811
    gente = [{"name": "Ana", "state": "en_casa", "since": "2026-12-22T10:00:00+00:00", "exact": True},
             {"name": "Luis", "state": "fuera", "last_seen": "2026-12-22T09:00:00+00:00"},
             {"name": "<b>Eva</b>", "state": None, "reason": "No se sabe: su móvil es de otra red."}]
    r = js(f"""
        portada.gente = {{ people: {J(gente)} }}; renderGente(); const con = __el("#casa-ahora").innerHTML, pie = __el("#casa-pie").hidden;
        portada.gente = {{ people: [] }}; renderGente(); const sin = __el("#casa-ahora").innerHTML;
        portada.gente = null; renderGente();
        return {{ con, pie, sin, pieSin: __el("#casa-pie").hidden, fallo: __el("#casa-ahora").innerHTML }};
    """)
    assert "En casa desde" in r["con"] and "Fuera desde" in r["con"] and "su móvil es de otra red" in r["con"]
    assert "<b>Eva</b>" not in r["con"].replace("&lt;b&gt;Eva&lt;/b&gt;", "")
    assert r["pie"] is False and r["pieSin"] is True
    assert 'data-hacer="poner-dueno"' in r["sin"] and "No se sabe quién está" in r["fallo"]


@con_node
def test_el_color_de_cada_persona_no_se_repite_mientras_haya(js):  # noqa: F811
    r = js("""return [...coloresDe(["Ana", "Luis", "Eva", "Leo", "Mar"].map((name) => ({ name }))).values()];""")
    assert sorted(r) == ["c1", "c2", "c3", "c4", "c5"]


@con_node
def test_no_se_inventa_cuanto_estuvo_si_la_baja_es_deducida(js):  # noqa: F811
    r = js("""
        const e = (event_type, h, inferred) => ({ device_id: 1, event_type, timestamp: `2026-12-22T${h}:00:00+00:00`, inferred });
        return [conDuracion([e("connected", 12), e("disconnected", 10)])[0].dura, conDuracion([e("connected", 12), e("disconnected", 10, true)])[0].dura,
          conDuracion([e("connected", 12), e("connected", 10)])[0].dura];
    """)
    assert r == [7200, None, None]


@con_node
def test_el_resumen_del_dia_distingue_leyendo_de_fallo(js):  # noqa: F811
    r = js("""
        const ver = (h) => { portada.hoy = h; renderHoy(); return __el("#hoy").innerHTML; };
        return [ver(undefined), ver(null), ver({ label: "hoy", lines: [{ key: "x", level: "raro", text: "a <i>b</i>" }] })];
    """)
    assert "Leyendo el día" in r[0] and "No se pudo leer" in r[1]
    assert "a &lt;i&gt;b&lt;/i&gt;" in r[2] and "#i-unknown" in r[2], "un nivel que no se conoce no se pinta como bien"


# --- Navegación ------------------------------------------------------------- #
@con_node
def test_las_pantallas_que_cuelgan_marcan_a_su_madre(js):  # noqa: F811
    r = js("""
        registrarVista("casa", { sub: () => "x", pintar() {} });
        return { casa: esVista("casa"), inventada: esVista("inventada"), proto: esVista("constructor"), internet: esVista("internet"),
          cuelga: Object.values(CUELGA).every((m) => m === "mas" || VIEWS.includes(m)) };
    """)
    assert r == {"casa": True, "inventada": False, "proto": False, "internet": True, "cuelga": True}


def test_la_barra_del_telefono_lleva_las_cinco_del_encargo():
    barra = INDEX[INDEX.index('class="barra5"'):]
    barra = barra[:barra.index("</nav>")]
    assert re.findall(r'href="#(\w+)"', barra) == ["resumen", "dispositivos", "internet", "alertas", "mas"]
    for vista in ("internet", "mas"):
        assert f'id="view-{vista}"' in INDEX


@con_node
def test_un_mensaje_en_vivo_que_app_js_no_conoce_llega_a_su_vista(js):  # noqa: F811
    """Y una vista que falla al recibirlo no deja sin él a las demás."""
    r = js("""
        const visto = [];
        alLlegar("novedad", () => { throw new Error("una vista rota"); });
        alLlegar("novedad", (d) => visto.push(d.n));
        emitir("novedad", { n: 7 });
        return visto;
    """)
    assert r == [7]


# --- Lo que rompe en silencio ------------------------------------------------ #
def test_las_vistas_no_usan_estilos_ni_eventos_en_linea():
    """La CSP no los admite: el navegador los ignora sin avisar y el dibujo sale descolocado."""
    vistas = [g for g in GUIONES if g.startswith("vistas/")]
    assert len(vistas) >= 7
    for v in vistas:
        texto = (PANEL / v).read_text(encoding="utf-8")
        assert not re.search(r"""<[^>`]*\s(?:style|on[a-z]+)=["']""", texto), v


def test_todas_las_clases_del_dibujo_tienen_estilo():
    """Faltaban seis: el hueco del corte medía 0 y los dos cabos se tocaban, como si la línea estuviera entera."""
    texto = (PANEL / "vistas" / "dibujo.js").read_text(encoding="utf-8")
    usadas = {c for grupo in re.findall(r'class="([^"$]*)', texto) for c in grupo.split() if re.fullmatch(r"[a-z][\w-]*", c)}
    assert len(usadas) > 25
    # Las que solo sirven para que el motor encuentre la pieza.
    sin_estilo = {"renglon", "led", "ant", "ant-i", "ant-d", "rt", "ri", "rd", "fi", "fd", "ct", "hb", "nucleo", "nudo", "n0"}
    faltan = {c for c in usadas - sin_estilo if not re.search(rf"\.{re.escape(c)}(?![\w-])", CSS)}
    assert not faltan


def test_cada_guion_y_hoja_que_carga_el_panel_existe():
    en_disco = {f"vistas/{p.name}" for p in (PANEL / "vistas").iterdir()}
    pedidos = set(re.findall(r'(?:src|href)="(vistas/[^"]+)"', INDEX))
    assert pedidos == en_disco, "un archivo que index.html no carga no se ejecuta nunca"


def test_los_botones_con_accion_tienen_quien_los_atienda():
    pedidas = set(re.findall(r'data-hacer="([\w-]+)"', APP_JS + INDEX))
    puestas = set(re.findall(r'acciones(?:\["([\w-]+)"\]|\.([\w]+)) = ', APP_JS))
    puestas = {a or b for a, b in puestas}
    assert len(pedidas) >= 5 and pedidas <= puestas, pedidas - puestas


@pytest.mark.parametrize("carpeta", ["data", "dist/data"])
def test_la_muestra_no_acepta_la_base_en_uso(carpeta):
    """Encenderla sobre la base de verdad la dejaría escribiendo en ella."""
    r = subprocess.run([sys.executable, str(RAIZ / "tools" / "servir_muestra.py"), "--db", str(RAIZ / carpeta / "lanmanager.db")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "copia" in (r.stderr + r.stdout).lower()
