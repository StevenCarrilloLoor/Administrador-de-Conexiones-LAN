"""Panel web: correcciones de la revision integral (frente "panel").

El panel no tiene compilacion ni pruebas de JavaScript propias, asi que aqui hay
dos clases de comprobacion:

* ESTATICAS (siempre corren): leen dashboard/index.html, app.js y styles.css y
  fijan lo que no debe volver a perderse (un formulario, una ruta, un campo).
* CON NODE (se saltan si no hay `node`): cargan el app.js REAL, sin tocarlo,
  dentro de un contexto con un DOM de mentira minimo y ejecutan sus funciones
  con respuestas del servidor como las que fija cada contrato. No sustituyen a
  mirar el panel en un navegador: comprueban la logica, no el dibujo.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
PANEL = RAIZ / "dashboard"
APP_JS = (PANEL / "app.js").read_text(encoding="utf-8")
INDEX = (PANEL / "index.html").read_text(encoding="utf-8")
CSS = (PANEL / "styles.css").read_text(encoding="utf-8")

NODE = shutil.which("node")
con_node = pytest.mark.skipif(NODE is None, reason="node no esta instalado en esta maquina")

# Arnes: ejecuta app.js entero en un contexto aislado. Los elementos del DOM son
# objetos que recuerdan lo que se les escribe (innerHTML, textContent, hidden,
# clases, atributos), que es justo lo que despues se comprueba. `fetch`, los
# avisos y los dialogos son dobles: ninguna prueba toca la red.
ARNES = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const [, , rutaApp, rutaCaso] = process.argv;

const elementos = new Map();
function crear(sel) {
  const attrs = {};
  const clases = new Set();
  const el = {
    id: sel && sel[0] === "#" && !sel.includes(" ") ? sel.slice(1) : "",
    dataset: {}, hidden: false, innerHTML: "", textContent: "", value: "", checked: false,
    disabled: false, title: "", type: "", href: "", options: [], children: [], style: {},
    attrs,
    classList: {
      add: (...c) => c.forEach((x) => clases.add(x)),
      remove: (...c) => c.forEach((x) => clases.delete(x)),
      toggle: (c, on) => {
        const v = on === undefined ? !clases.has(c) : !!on;
        if (v) clases.add(c); else clases.delete(c);
        return v;
      },
      contains: (c) => clases.has(c),
    },
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    removeAttribute: (k) => { delete attrs[k]; },
    addEventListener() {}, focus() { doc.activeElement = el; }, select() {}, remove() {},
    reset() {}, append() {}, appendChild() {}, scrollIntoView() {}, closest: () => null,
    querySelector: (s) => el$(sel + " " + s),
    querySelectorAll: () => [],
  };
  Object.defineProperty(el, "className", {
    enumerable: true,
    get: () => [...clases].join(" "),
    set: (v) => { clases.clear(); String(v).split(/\s+/).filter(Boolean).forEach((x) => clases.add(x)); },
  });
  return el;
}
function el$(sel) {
  if (!elementos.has(sel)) elementos.set(sel, crear(sel));
  return elementos.get(sel);
}
const doc = {
  querySelector: el$, querySelectorAll: () => [], getElementById: (id) => el$("#" + id),
  addEventListener() {}, createElement: () => crear(""), contains: () => true,
  activeElement: null, title: "", documentElement: crear("html"), body: crear("body"),
};

const temporizadores = [];
const peticiones = [];
const respuestas = {};
const ctx = {
  console, document: doc,
  location: { hash: "", href: "", pathname: "/", search: "", protocol: "http:", host: "localhost" },
  localStorage: { getItem: () => null, setItem() {} },
  history: { replaceState() {} }, navigator: {},
  setTimeout: (fn, ms) => { temporizadores.push({ fn, ms }); return temporizadores.length; },
  clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  URLSearchParams,
  // "METODO /ruta" -> {status, body, headers} o funcion(ruta, opciones). Sin doble: 404.
  fetch: async (ruta, opts) => {
    const metodo = (opts && opts.method) || "GET";
    peticiones.push({ metodo, ruta, cuerpo: opts && opts.body ? JSON.parse(opts.body) : null });
    let r = respuestas[`${metodo} ${ruta}`];
    if (r === undefined) r = respuestas[`${metodo} ${ruta.split("?")[0]}`];
    if (typeof r === "function") r = r(ruta, opts);
    if (r === undefined) r = { status: 404, body: { detail: "Not Found" } };
    const status = r.status || 200;
    return {
      ok: status >= 200 && status < 300, status, statusText: r.statusText || "",
      headers: { get: (k) => ((r.headers || {})[k] === undefined ? null : (r.headers || {})[k]) },
      json: async () => r.body,
    };
  },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(rutaApp, "utf8"), ctx, { filename: "app.js" });

// Dobles de lo que habla con el usuario: se anota en vez de pintarse.
const avisos = [];
const dialogos = [];
ctx.toast = (msg, kind) => { avisos.push([String(msg), kind || ""]); };
ctx.dialogo = async (opciones) => { dialogos.push(opciones); return ctx.__respuestaDialogo; };
ctx.__respuestaDialogo = true;
ctx.__el = el$;
ctx.__avisos = avisos;
ctx.__dialogos = dialogos;
ctx.__peticiones = peticiones;
ctx.__respuestas = respuestas;
ctx.__temporizadores = temporizadores;
// Las listas del servidor llegan por JSON: se clonan dentro del contexto.
ctx.__equipos = (lista) => vm.runInContext(`setDevices(${JSON.stringify(lista)})`, ctx);

const caso = fs.readFileSync(rutaCaso, "utf8");
vm.runInContext(`(async () => {\n${caso}\n})()`, ctx, { filename: "caso.js" })
  .then((valor) => { process.stdout.write(JSON.stringify(valor === undefined ? null : valor)); process.exit(0); })
  .catch((err) => { process.stderr.write(String((err && err.stack) || err)); process.exit(1); });
"""


@pytest.fixture
def js(tmp_path):
    """Ejecuta un trozo de JavaScript contra el app.js real y devuelve su `return`."""
    def ejecutar(cuerpo: str):
        arnes = tmp_path / "arnes.js"
        caso = tmp_path / "caso.js"
        arnes.write_text(ARNES, encoding="utf-8")
        caso.write_text(cuerpo, encoding="utf-8")
        proceso = subprocess.run(
            [NODE, str(arnes), str(PANEL / "app.js"), str(caso)],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        assert proceso.returncode == 0, proceso.stderr or proceso.stdout
        return json.loads(proceso.stdout)
    return ejecutar


def equipo(id_, **campos) -> dict:
    """Un equipo con la forma de GET /api/devices (solo lo que mira el panel)."""
    base = {
        "id": id_, "ip": f"192.168.0.{id_}", "mac": f"AA:BB:CC:00:00:{id_:02X}",
        "display_name": f"Equipo {id_}", "online": True, "is_blocked": False,
        "is_watched": False, "is_new_device": False, "is_random_mac": False,
        "device_group": None, "services": [], "last_seen": "2026-10-05T18:00:00+00:00",
        "network_label": "Casa", "network_key": "casa", "network_cidr": "192.168.0.0/24",
        "network_active": True, "latency_ms": None, "reachable": None,
    }
    base.update(campos)
    return base


def _regla_css(selector: str) -> str:
    """Cuerpo de la primera regla CSS con ese selector exacto."""
    encontrada = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS, re.M)
    assert encontrada, f"no existe la regla CSS {selector}"
    return encontrada.group(1)


# --------------------------------------------------------------------------- #
# Tarjeta "Red actual": el nombre del gateway no parte la tarjeta
# --------------------------------------------------------------------------- #
def test_css_del_gateway_recorta_el_nombre_y_no_la_ip():
    nombre = _regla_css(".nc-gw-name")
    assert "text-overflow:ellipsis" in nombre
    assert "white-space:nowrap" in nombre
    assert "overflow:hidden" in nombre
    assert "min-width:0" in nombre
    # La IP no encoge: si no cabe junto al nombre, baja entera.
    assert "flex:none" in _regla_css(".nc-gw .mono")
    assert "flex-wrap:wrap" in _regla_css(".nc-gw")


@con_node
def test_gateway_con_nombre_largo_va_en_una_linea_con_title(js):
    largo = "EC220-G5 AC1300 MU-MIMO Wi-Fi Router"
    r = js(f"""
        __equipos({json.dumps([equipo(1, ip="192.168.0.1", display_name=largo + " · .1")])});
        state.subnets = [{{ cidr: "192.168.0.0/24", gateway: "192.168.0.1", installed: true }}];
        renderNetCard();
        return __el("#nc-gw").innerHTML;
    """)
    # El nombre completo en el title y en un solo elemento recortable; la IP aparte.
    assert f'<span class="nc-gw-name" title="Gateway {largo}">Gateway {largo}</span>' in r
    assert '<span class="mono nc-gw-ip">192.168.0.1</span>' in r
    assert " · .1" not in r


@con_node
def test_gateway_sin_equipo_conocido_muestra_solo_la_ip(js):
    r = js("""
        __equipos([]);
        state.subnets = [{ cidr: "10.0.0.0/24", gateway: "10.0.0.1", installed: true }];
        renderNetCard();
        const conGateway = __el("#nc-gw").innerHTML;
        // Sin gateway queda la descripcion del adaptador, tambien en una linea.
        state.subnets = [{ cidr: "10.0.0.0/24", gateway: null, installed: true,
                           description: 'Intel(R) Wi-Fi 6 <AX201> 160MHz' }];
        renderNetCard();
        return [conGateway, __el("#nc-gw").innerHTML];
    """)
    assert r[0] == '<span class="nc-gw-name">Gateway</span><span class="mono nc-gw-ip">10.0.0.1</span>'
    # Lo que viene del servidor sale escapado, tambien dentro del title.
    assert "&lt;AX201&gt;" in r[1] and "<AX201>" not in r[1]
    assert r[1].startswith('<span class="nc-gw-name" title="Intel(R) Wi-Fi 6 &lt;AX201&gt; 160MHz">')


# --------------------------------------------------------------------------- #
# DA6: un equipo sin conexion no tiene latencia "actual"
# --------------------------------------------------------------------------- #
@con_node
def test_latencia_no_se_muestra_para_un_equipo_sin_conexion(js):
    r = js("""
        return {
          vivo: latencyText({ online: true, latency_ms: 12.4, reachable: true }),
          // Lo que publicaba la lista: ultima medicion de un equipo apagado hace semanas.
          apagado: latencyText({ online: false, latency_ms: 60, reachable: true }),
          // Contrato 5: el servidor ya manda null para ese mismo equipo.
          apagadoNuevo: latencyText({ online: false, latency_ms: null, reachable: null }),
          sinPing: latencyText({ online: true, latency_ms: null, reachable: false }),
          sinMedir: latencyText({ online: true, latency_ms: null, reachable: null }),
        };
    """)
    assert r["vivo"] == {"text": "12 ms", "dim": False}
    assert r["apagado"] == {"text": "—", "dim": True}
    assert r["apagadoNuevo"] == {"text": "—", "dim": True}
    assert r["sinPing"] == {"text": "no responde a ping", "dim": True}
    assert r["sinMedir"] == {"text": "—", "dim": True}


@con_node
def test_orden_por_latencia_deja_al_final_a_los_que_no_tienen_medicion_actual(js):
    equipos = [
        equipo(1, online=True, latency_ms=40.0),
        equipo(2, online=False, latency_ms=2.0),      # apagado con una medicion vieja y baja
        equipo(3, online=True, latency_ms=5.0),
        equipo(4, online=True, latency_ms=None),      # en linea, sin medir todavia
        equipo(5, online=False, latency_ms=None),
    ]
    r = js(f"""
        const lista = {json.dumps(equipos)};
        const ids = (dir) => sortDevices([...lista], "latency", dir).map((d) => d.id);
        return {{ asc: ids("asc"), desc: ids("desc") }};
    """)
    # Los que responden, ordenados; los demas detras en AMBOS sentidos (por IP).
    assert r["asc"] == [3, 1, 2, 4, 5]
    assert r["desc"] == [1, 3, 2, 4, 5]


@con_node
def test_las_demas_columnas_siguen_ordenando_igual(js):
    equipos = [equipo(1, display_name="Zeta"), equipo(2, display_name="alfa"),
               equipo(3, display_name="Beta")]
    r = js(f"""
        const lista = {json.dumps(equipos)};
        return {{
          asc: sortDevices([...lista], "name", "asc").map((d) => d.id),
          desc: sortDevices([...lista], "name", "desc").map((d) => d.id),
          // Columna desconocida: cae en "ultima vez visto", como antes.
          rara: sortDevices([...lista], "no-existe", "asc").length,
        }};
    """)
    assert r == {"asc": [2, 3, 1], "desc": [1, 3, 2], "rara": 3}
