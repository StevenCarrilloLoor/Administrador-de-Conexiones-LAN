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

from panel import APP_JS, CSS, INDEX  # noqa: F401  (otras pruebas los toman de aqui)

RAIZ = Path(__file__).resolve().parents[1]
PANEL = RAIZ / "dashboard"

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
  history: { replaceState() {} }, navigator: {}, addEventListener() {},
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
// Y despues las vistas, en el orden en que las carga index.html.
const carpeta = require("path").dirname(rutaApp);
for (const m of fs.readFileSync(`${carpeta}/index.html`, "utf8").matchAll(/<script src="(vistas\/[\w-]+\.js)"/g)) {
  vm.runInContext(fs.readFileSync(`${carpeta}/${m[1]}`, "utf8"), ctx, { filename: m[1] });
}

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
    assert f'<span class="nc-gw-name" title="Router {largo}">Router {largo}</span>' in r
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
    assert r[0] == '<span class="nc-gw-name">Router</span><span class="mono nc-gw-ip">10.0.0.1</span>'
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


# --------------------------------------------------------------------------- #
# contrato-CO5 / DA8: el resumen de inventario tiene su propio asunto
# --------------------------------------------------------------------------- #
INVENTARIO = ("Inventario inicial de 10.10.10.0/24: 2 equipo(s). No se avisa uno por uno; "
              "los equipos que aparezcan a partir de ahora si generaran su propia alerta.")


def alerta(id_, **campos) -> dict:
    """Una alerta con la forma de GET /api/alerts."""
    base = {"id": id_, "alert_type": "new_device", "device_id": None, "message": "",
            "severity": "info", "timestamp": f"2026-10-05T18:{id_ % 60:02d}:00+00:00",
            "acknowledged": False, "device_name": None, "is_random_mac": None}
    base.update(campos)
    return base


@con_node
def test_el_inventario_no_cae_en_el_asunto_de_mac_privada(js):
    alertas = [
        alerta(1, message=INVENTARIO),
        alerta(2, device_id=7, is_random_mac=True,
               message="Nueva direccion MAC privada en la red: Telefono (10.10.10.7 / F2:00:00:00:00:07)."),
        alerta(3, device_id=8, is_random_mac=True, message="Nueva direccion MAC privada en la red: otro."),
        alerta(4, device_id=9, is_random_mac=False, severity="warning",
               message="Dispositivo nuevo detectado: Router (10.10.10.1 / 30:DE:4B:D0:2B:03)"),
    ]
    r = js(f"""
        const grupos = groupAlerts({json.dumps(alertas)});
        return grupos.map((g) => {{
          const info = describeAlertGroup(g);
          return {{ key: g.key, n: g.ids.length, title: info.title, lead: info.lead, explain: info.explain }};
        }});
    """)
    por_clave = {g["key"]: g for g in r}
    assert set(por_clave) == {"new_device|inventario|10.10.10.0/24", "new_device|privada", "new_device|fabrica"}
    inventario = por_clave["new_device|inventario|10.10.10.0/24"]
    assert inventario["n"] == 1
    assert inventario["title"] == "Inventario inicial de 10.10.10.0/24"
    assert inventario["lead"] == "2 equipos encontrados al entrar en esta red."
    assert "MAC privada" not in inventario["title"] + inventario["explain"]
    assert "iOS" not in inventario["explain"]
    privadas = por_clave["new_device|privada"]
    assert privadas["n"] == 2 and privadas["title"] == "Equipos nuevos con MAC privada"
    assert privadas["lead"].startswith("2 direcciones privadas")


@con_node
def test_solo_el_inventario_no_titula_mac_privada_y_cuenta_las_privadas(js):
    # El caso peor de la revision: una red sin MAC privadas donde el resumen es el UNICO aviso.
    con_privadas = INVENTARIO.replace("2 equipo(s)", "5 equipo(s), 1 con MAC privada")
    r = js(f"""
        const uno = groupAlerts({json.dumps([alerta(1, message=con_privadas)])});
        const raro = groupAlerts({json.dumps([alerta(2, message="Inventario de la red terminado sin el formato de siempre.")])});
        return [uno, raro].map((gs) => ({{ n: gs.length, key: gs[0].key, ...describeAlertGroup(gs[0]) }}));
    """)
    assert r[0]["n"] == 1 and r[0]["title"] == "Inventario inicial de 10.10.10.0/24"
    assert r[0]["lead"] == "5 equipos encontrados al entrar en esta red, 1 con MAC privada."
    # Texto que no casa con el patron: asunto propio igualmente y el mensaje ENTERO.
    assert r[1]["key"] == "new_device|inventario"
    assert r[1]["title"] == "Inventario inicial de una red nueva"
    assert r[1]["lead"] == "Inventario de la red terminado sin el formato de siempre."


@con_node
def test_privada_se_decide_con_is_random_mac_y_no_con_la_gravedad(js):
    r = js(f"""
        __equipos({json.dumps([equipo(20, is_random_mac=True), equipo(21, is_random_mac=False)])});
        return {{
          // "info" pero con MAC de fabrica: antes caia en "MAC privada" por la gravedad.
          infoDeFabrica: alertGroupKey({json.dumps(alerta(1, device_id=9, is_random_mac=False))}),
          avisoPrivado: alertGroupKey({json.dumps(alerta(2, device_id=9, is_random_mac=True, severity="warning"))}),
          // Servidor sin el campo: se mira el inventario cargado.
          sinCampoPrivado: alertGroupKey({json.dumps(alerta(3, device_id=20))}),
          sinCampoFabrica: alertGroupKey({json.dumps(alerta(4, device_id=21))}),
          // Equipo ya borrado (null): solo queda la gravedad con la que se emitio.
          borradoInfo: alertGroupKey({json.dumps(alerta(5, device_id=99))}),
          borradoAviso: alertGroupKey({json.dumps(alerta(6, device_id=99, severity="warning"))}),
        }};
    """)
    assert r == {
        "infoDeFabrica": "new_device|fabrica", "avisoPrivado": "new_device|privada",
        "sinCampoPrivado": "new_device|privada", "sinCampoFabrica": "new_device|fabrica",
        "borradoInfo": "new_device|privada", "borradoAviso": "new_device|fabrica",
    }


@con_node
def test_el_detalle_del_inventario_muestra_el_texto_completo(js):
    assert len(INVENTARIO) > 80
    r = js(f"""
        state.view = "alertas";
        state.alerts = {json.dumps([alerta(1, message=INVENTARIO)])};
        renderAlertsView();
        return {{ lista: __el("#alert-groups").innerHTML, detalle: __el("#alert-detail").innerHTML }};
    """)
    assert "Inventario inicial de 10.10.10.0/24" in r["lista"]
    assert "Equipos nuevos con MAC privada" not in r["lista"] + r["detalle"]
    # Antes se cortaba en 80 caracteres ("...No se avisa uno por uno; los e").
    assert INVENTARIO in r["detalle"]
    assert "Avisos de este asunto" in r["detalle"]


# --------------------------------------------------------------------------- #
# contrato-CO8 / DA5: criticas, insignia y "Requiere atencion" segun el servidor
# --------------------------------------------------------------------------- #
# n alertas de aviso sin leer, de la mas antigua (id 1) a la mas reciente.
GEN = """
const gen = (n, extra) => Array.from({ length: n }, (_, i) => Object.assign({
  id: i + 1, alert_type: "device_down", device_id: 1, message: "Equipo vigilado caido",
  severity: "warning", acknowledged: false, is_random_mac: false,
  timestamp: new Date(Date.UTC(2026, 9, 5, 0, 0, i)).toISOString(),
}, extra || {}));
"""
# Lo que devuelve el servidor cuando la unica critica sin leer es mas antigua
# que las 500 alertas cargadas (reproduccion de la revision: 621 sin leer).
PORTADA_621 = {
    "alerts_unread": {"total": 621, "critical": 1, "warning": 620, "info": 0},
    "attention": [{"kind": "critical_alert", "device_id": None, "alert_id": 9001,
                   "title": "Posible suplantacion del router",
                   "detail": "Posible ARP spoofing del gateway 192.168.100.1",
                   "at": "2026-07-23T21:50:00+00:00", "severity": "critical"}],
    "self_device_ids": [],
}


def test_el_panel_pide_primero_las_alertas_sin_leer():
    assert "/api/alerts?limit=${ALERT_PAGE}&state=unread" in APP_JS
    # Ya no se calcula nada "critico" recorriendo solo lo cargado para la insignia.
    assert 'state.alerts.some((a) => !a.acknowledged && a.severity === "critical")' not in APP_JS
    assert 'id="alert-trunc"' in INDEX


@con_node
def test_una_critica_fuera_de_lo_cargado_sigue_contando_en_portada_e_insignia(js):
    r = js(GEN + f"""
        __equipos({json.dumps([equipo(1)])});
        state.alerts = gen(500);
        state.status = {{ counts: {{ alerts_unack: 621 }} }};
        state.overview = {json.dumps(PORTADA_621)};
        renderChrome();
        renderOverview();
        const insignia = __el("#nav-badge-alerts");
        return {{
          cuenta: unreadCounts(),
          kpis: __el("#kpis").innerHTML,
          atencion: __el("#attention").innerHTML,
          insignia: [insignia.textContent, insignia.classList.contains("quiet"), insignia.title],
        }};
    """)
    assert r["cuenta"]["total"] == 621 and r["cuenta"]["critical"] == 1
    assert r["cuenta"]["loaded"] == 500 and r["cuenta"]["truncated"] is True
    assert "1 crítica" in r["kpis"] and "Ninguna crítica" not in r["kpis"]
    assert r["insignia"] == ["621", False, "Hay alertas críticas sin leer"]
    # La critica no esta entre las cargadas, pero el servidor la enumera: se ensena.
    assert "Posible suplantacion del router" in r["atencion"]
    assert "Posible ARP spoofing del gateway 192.168.100.1" in r["atencion"]
    assert 'data-go="view:alertas"' in r["atencion"]


@con_node
def test_sin_portada_del_servidor_se_cuenta_lo_cargado_y_no_se_duplica_lo_ya_cargado(js):
    r = js(GEN + f"""
        __equipos({json.dumps([equipo(1)])});
        state.alerts = gen(3).concat(gen(2, {{ severity: "critical", alert_type: "arp_spoof_detected",
          device_id: null, message: "Posible ARP spoofing del gateway 192.168.0.1: de AA:AA:AA:AA:AA:AA a BB:BB:BB:BB:BB:BB" }})
          .map((a) => Object.assign(a, {{ id: a.id + 100 }})));
        state.status = null;
        state.overview = null;
        const sinPortada = unreadCounts();
        // Con portada: las dos criticas YA estan cargadas (ids 101 y 102), asi que
        // "Requiere atencion" las pinta una vez (agrupadas), no otra vez sueltas.
        state.overview = {{ alerts_unread: {{ total: 5, critical: 2, warning: 3, info: 0 }}, self_device_ids: [],
          attention: [101, 102].map((id) => ({{ kind: "critical_alert", alert_id: id, title: "TITULO DEL SERVIDOR", detail: "d", at: null }})) }};
        renderOverview();
        return {{ sinPortada, faltan: missingCriticalAttention().length, atencion: __el("#attention").innerHTML }};
    """)
    assert r["sinPortada"]["total"] == 5 and r["sinPortada"]["critical"] == 2
    assert r["sinPortada"]["warning"] == 3 and r["sinPortada"]["truncated"] is False
    assert r["faltan"] == 0
    assert "TITULO DEL SERVIDOR" not in r["atencion"]
    assert r["atencion"].count("Cambió la dirección (MAC) del router 192.168.0.1") == 1


@con_node
def test_la_bandeja_avisa_cuando_hay_mas_sin_leer_que_las_cargadas(js):
    r = js(GEN + f"""
        __equipos({json.dumps([equipo(1)])});
        state.view = "alertas";
        state.alerts = gen(500);
        state.status = {{ counts: {{ alerts_unack: 621 }} }};
        state.overview = {json.dumps(PORTADA_621)};
        renderView();
        const recortada = {{ oculto: __el("#alert-trunc").hidden, texto: __el("#alert-trunc").textContent,
          sinLeer: __el("#al-n-unread").textContent, criticas: __el("#al-n-critical").textContent,
          sub: __el("#page-sub").textContent }};
        // Caso normal: todo lo sin leer cabe y esta cargado.
        state.alerts = gen(4);
        state.status = {{ counts: {{ alerts_unack: 4 }} }};
        state.overview = {{ alerts_unread: {{ total: 4, critical: 0, warning: 4, info: 0 }}, attention: [] }};
        renderView();
        return {{ recortada, normal: {{ oculto: __el("#alert-trunc").hidden, sinLeer: __el("#al-n-unread").textContent,
          sub: __el("#page-sub").textContent }} }};
    """)
    rec = r["recortada"]
    assert rec["oculto"] is False
    assert "621 alertas sin leer" in rec["texto"] and "se muestran 500" in rec["texto"]
    # Falta por cargar la critica: se dice, no se calla.
    assert "Falta por cargar 1 crítica" in rec["texto"] and "Faltan por cargar" not in rec["texto"]
    assert rec["sinLeer"] == 621 and rec["criticas"] == 1
    assert rec["sub"].startswith("621 sin leer · se muestran 500")
    assert r["normal"] == {"oculto": True, "sinLeer": 4, "sub": "4 sin leer, agrupadas en 1 asunto"}


@con_node
def test_una_critica_ya_cargada_no_desaparece_por_una_portada_vieja_o_caida(js):
    critica = {"id": 50, "acknowledged": False, "severity": "critical", "alert_type": "arp_spoof_detected",
               "device_id": None, "message": "Posible ARP spoofing del gateway 192.168.0.1",
               "timestamp": "2026-10-05T00:10:00.000Z"}
    r = js(GEN + f"""
        __equipos({json.dumps([equipo(1)])});
        state.alerts = gen(3).concat([{json.dumps(critica)}]);
        state.status = null;
        // Portada desfasada: aun no cuenta la critica que la bandeja ya tiene.
        state.overview = {{ alerts_unread: {{ total: 4, critical: 0, warning: 4, info: 0 }}, attention: [], self_device_ids: [] }};
        const vieja = unreadCounts();
        renderChrome();
        renderOverview();
        const kpis = __el("#kpis").innerHTML;
        // Portada caida: lo cargado manda.
        state.overview = null;
        const caida = unreadCounts();
        // El servidor sigue pudiendo contar MAS que lo cargado, y el total es el techo.
        state.status = {{ counts: {{ alerts_unack: 4 }} }};
        state.overview = {{ alerts_unread: {{ total: 4, critical: 3, warning: 1, info: 0 }}, attention: [] }};
        const mas = unreadCounts();
        state.overview = {{ alerts_unread: {{ total: 9, critical: 9, warning: 0, info: 0 }}, attention: [] }};
        const techo = unreadCounts();
        return {{ vieja, kpis, caida, mas, techo }};
    """)
    assert r["vieja"]["critical"] == 1 and r["vieja"]["warning"] == 4 and r["vieja"]["total"] == 4
    assert "Ninguna crítica" not in r["kpis"] and "1 crítica" in r["kpis"]
    assert r["caida"]["critical"] == 1 and r["caida"]["total"] == 4
    assert r["mas"]["critical"] == 3
    assert r["techo"]["critical"] == 4                       # nunca más que el total


@con_node
def test_la_concordancia_del_aviso_de_recorte_y_de_requiere_atencion(js):
    def portada(n):
        return {"alerts_unread": {"total": 621, "critical": n, "warning": 621 - n, "info": 0},
                "attention": [{"kind": "critical_alert", "alert_id": 9000 + i, "title": f"Crítica {i}",
                               "detail": "d", "at": None} for i in range(n)],
                "self_device_ids": []}
    r = js(GEN + f"""
        __equipos({json.dumps([equipo(1)])});
        state.alerts = gen(500);
        state.status = {{ counts: {{ alerts_unack: 621 }} }};
        const portadas = {json.dumps({str(n): portada(n) for n in (2, 6, 7)})};
        const texto = (n) => {{
          state.view = "alertas";
          state.overview = portadas[n];
          renderAlertsView();
          const trunc = __el("#alert-trunc").textContent;
          renderOverview();
          return {{ trunc, atencion: __el("#attention").innerHTML }};
        }};
        return {{ dos: texto(2), seis: texto(6), siete: texto(7) }};
    """)
    assert "Faltan por cargar 2 críticas" in r["dos"]["trunc"]
    # Seis críticas sin cargar: cinco con su texto y una "más" (singular); siete, dos.
    assert "1 alerta crítica más sin leer" in r["seis"]["atencion"]
    assert "1 alertas" not in r["seis"]["atencion"]
    assert "2 alertas críticas más sin leer" in r["siete"]["atencion"]


@con_node
def test_la_carga_de_alertas_pide_sin_leer_y_completa_con_leidas_o_criticas(js):
    r = js(GEN + """
        // 1) Pocas sin leer: el resto de la pagina se completa con leidas.
        __respuestas["GET /api/alerts?limit=500&state=unread"] = { body: gen(3) };
        __respuestas["GET /api/alerts?limit=497&state=read"] = { body: [{ id: 50, acknowledged: true, severity: "info",
          alert_type: "new_device", device_id: 1, message: "leida", timestamp: "2026-10-01T00:00:00.000Z" }] };
        const pocas = await fetchAlerts();
        const rutasPocas = __peticiones.map((p) => p.ruta);
        __peticiones.length = 0;
        // 2) Pagina llena: se piden aparte las criticas sin leer, que pueden ser mas antiguas.
        __respuestas["GET /api/alerts?limit=500&state=unread"] = { body: gen(500) };
        __respuestas["GET /api/alerts?limit=500&state=unread&severity=critical"] = { body: [
          { id: 9001, acknowledged: false, severity: "critical", alert_type: "arp_spoof_detected", device_id: null,
            message: "vieja", timestamp: "2026-07-23T21:50:00.000Z" },
          gen(1)[0],                      // repetida: no debe duplicarse
        ] };
        const llena = await fetchAlerts();
        const rutasLlena = __peticiones.map((p) => p.ruta);
        __peticiones.length = 0;
        // 3) Servidor antiguo sin el filtro por estado: se cae a la peticion de siempre.
        __respuestas["GET /api/alerts?limit=500&state=unread"] = { status: 422, body: { detail: "state invalido" } };
        __respuestas["GET /api/alerts?limit=500"] = { body: gen(2) };
        const antiguo = await fetchAlerts();
        return { pocas: pocas.map((a) => a.id), rutasPocas, llena: [llena.length, llena[llena.length - 1].id, llena[0].id],
                 rutasLlena, antiguo: antiguo.length, rutasAntiguo: __peticiones.map((p) => p.ruta) };
    """)
    assert r["rutasPocas"] == ["/api/alerts?limit=500&state=unread", "/api/alerts?limit=497&state=read"]
    assert r["pocas"] == [3, 2, 1, 50]                     # de la mas reciente a la mas antigua
    assert r["rutasLlena"] == ["/api/alerts?limit=500&state=unread",
                               "/api/alerts?limit=500&state=unread&severity=critical"]
    assert r["llena"] == [501, 9001, 500]                 # 500 + la critica antigua, sin duplicados
    assert r["antiguo"] == 2
    assert r["rutasAntiguo"] == ["/api/alerts?limit=500&state=unread", "/api/alerts?limit=500"]


@con_node
def test_marcar_un_asunto_baja_los_contadores_y_recarga_si_habia_recorte(js):
    r = js(GEN + """
        __equipos([]);
        state.view = "alertas";
        state.alerts = gen(500).concat([{ id: 9001, acknowledged: false, severity: "critical", device_id: null,
          alert_type: "arp_spoof_detected", message: "Posible ARP spoofing del gateway 192.168.100.1",
          timestamp: "2026-07-23T21:50:00.000Z" }]);
        state.status = { counts: { alerts_unack: 621 } };
        state.overview = { alerts_unread: { total: 621, critical: 1, warning: 620, info: 0 },
          attention: [{ kind: "critical_alert", alert_id: 9001, title: "t", detail: "d", at: null }] };
        __respuestas["POST /api/alerts/ack"] = { body: { acknowledged: 1 } };
        await ackGroup("arp|192.168.100.1");
        return { cuenta: unreadCounts(), atencion: state.overview.attention.length,
                 cuerpo: __peticiones[0].cuerpo, rutas: __peticiones.map((p) => `${p.metodo} ${p.ruta}`),
                 insigniaCritica: !__el("#nav-badge-alerts").classList.contains("quiet") };
    """)
    assert r["cuerpo"] == {"alert_ids": [9001]}
    assert r["cuenta"]["total"] == 620 and r["cuenta"]["critical"] == 0
    assert r["atencion"] == 0 and r["insigniaCritica"] is False
    # Estado y portada se confirman con el servidor; con recorte, tambien la bandeja.
    assert "GET /api/status" in r["rutas"] and "GET /api/overview" in r["rutas"]
    assert "GET /api/alerts?limit=500&state=unread" in r["rutas"]


@con_node
def test_si_cambia_el_contador_de_sin_leer_se_ponen_al_dia_bandeja_y_portada(js):
    r = js("""
        const estado = (n) => ({ body: { counts: { alerts_unack: n }, capabilities: {}, config: {} } });
        const rutas = () => __peticiones.map((p) => p.ruta.split("?")[0]);
        const disparar = () => { const t = __temporizadores.filter((x) => x.ms === 800); __temporizadores.length = 0; t.forEach((x) => x.fn()); return t.length; };
        state.status = { counts: { alerts_unack: 3 } };
        // 1) Mismo numero: no se programa nada.
        __respuestas["GET /api/status"] = estado(3);
        await loadStatus();
        const igual = disparar();
        // 2) Cambio (p. ej. alerta de la defensa ARP entre dos escaneos) con datos viejos.
        __respuestas["GET /api/status"] = estado(5);
        __peticiones.length = 0;
        await loadStatus();
        const programados = disparar();
        const trasCambio = rutas();
        // 3) Cambio, pero bandeja y portada se acaban de pedir: no se repiten.
        __respuestas["GET /api/status"] = estado(6);
        await loadAlerts(); await loadOverview();
        __peticiones.length = 0;
        await loadStatus();
        disparar();
        return { igual, programados, trasCambio, recientes: rutas() };
    """)
    assert r["igual"] == 0 and r["programados"] == 1
    assert r["trasCambio"] == ["/api/status", "/api/alerts", "/api/overview"]
    assert r["recientes"] == ["/api/status"]


# --------------------------------------------------------------------------- #
# contrato-CO1: "Bloqueando" solo si el corte esta aplicado de verdad
# --------------------------------------------------------------------------- #
SIN_ADMIN = "El control activo requiere ejecutar la aplicacion como administrador."
HORARIO = {"id": 2, "rule_type": "schedule", "device_id": 1, "device_group": None,
           "schedule_start": "22:00", "schedule_end": "07:00", "days_of_week": "0,1,2,3,4,5,6"}


def aplicacion(*, en_franja=True, aplicados=None, pendientes=(), activos=(), estado="pending",
               regla=2, mensaje="Las reglas quedaron guardadas, pero el bloqueo no pudo aplicarse todavia."):
    """rule_enforcement como lo devuelve el servidor (contrato 3 si `aplicados` no es None)."""
    horario = {"rule_id": regla, "currently_blocking": en_franja,
               "next_change_at": "2099-01-01T07:00:00", "next_change_blocks": not en_franja}
    if aplicados is not None:
        horario["applied_device_ids"] = list(aplicados)
    return {"status": estado, "message": mensaje, "active_device_ids": list(activos),
            "pending": [{"device_id": d, "rule_ids": [regla], "reason": motivo} for d, motivo in pendientes],
            "schedules": [horario]}


@con_node
def test_horario_en_franja_sin_corte_aplicado_no_dice_bloqueando(js):
    # Reproduccion de la revision: en franja, sin administrador, nada bloqueado.
    con_campo = aplicacion(aplicados=[], pendientes=[(1, SIN_ADMIN)], estado="unavailable")
    sin_campo = aplicacion(pendientes=[(1, SIN_ADMIN)], estado="unavailable")
    r = js(f"""
        __equipos({json.dumps([equipo(1, is_blocked=False)])});
        const regla = {json.dumps(HORARIO)};
        state.status = {{ rule_enforcement: {json.dumps(con_campo)} }};
        const nuevo = ruleState(regla);
        const fila = ruleRow(regla);
        // Servidor que aun no envia applied_device_ids: se mira is_blocked del objetivo.
        state.status = {{ rule_enforcement: {json.dumps(sin_campo)} }};
        return {{ nuevo, fila, antiguo: ruleState(regla) }};
    """)
    for estado in (r["nuevo"], r["antiguo"]):
        assert "Bloqueando" not in estado["text"]
        assert estado["text"].startswith("En horario, sin bloquear · termina ")
        assert estado["note"] == SIN_ADMIN
        assert estado["blocking"] is False and estado["stalled"] is True
        assert estado["cls"] == "pend"            # el equipo esta en linea y sigue con internet
    assert '<span class="rule-state pend">En horario, sin bloquear' in r["fila"]
    assert f'<span class="rule-note">{SIN_ADMIN}</span>' in r["fila"]
    assert 'class="rule-ico"' in r["fila"]          # sin el rojo de "bloqueando"
    assert 'data-del-rule="2"' in r["fila"]


@con_node
def test_horario_aplicado_si_dice_bloqueando_y_el_parcial_dice_cuantos(js):
    grupo = dict(HORARIO, device_id=None, device_group="Peques")
    equipos = [equipo(i, device_group="Peques") for i in (1, 2, 3)]
    parcial = aplicacion(aplicados=[1], activos=[1], estado="partial",
                         pendientes=[(2, "No se pudo resolver la MAC del gateway."),
                                     (3, "No se pudo resolver la MAC del gateway.")])
    r = js(f"""
        __equipos({json.dumps(equipos)});
        const regla = {json.dumps(grupo)};
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(aplicados=[1, 2, 3], activos=[1, 2, 3], estado="applied"))} }};
        const todo = ruleState(regla);
        state.status = {{ rule_enforcement: {json.dumps(parcial)} }};
        const parte = ruleState(regla);
        // Fuera de franja no cambia nada: proximo bloqueo.
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(en_franja=False, aplicados=[], estado="inactive"))} }};
        const fuera = ruleState(regla);
        // Sin applied_device_ids pero con el equipo ya marcado como bloqueado.
        __equipos({json.dumps([equipo(1, is_blocked=True)])});
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(activos=[1], estado="applied"))} }};
        const porEstado = ruleState({json.dumps(HORARIO)});
        return {{ todo, parte, fuera, porEstado }};
    """)
    assert r["todo"]["text"].startswith("Bloqueando · se libera ") and r["todo"]["cls"] == "on"
    assert r["todo"]["blocking"] is True
    assert r["parte"]["text"].startswith("Bloqueando 1 de 3 · se libera ")
    assert r["parte"]["note"] == "No se pudo resolver la MAC del gateway."
    assert r["fuera"]["text"].startswith("Próximo bloqueo ") and r["fuera"]["blocking"] is False
    assert r["porEstado"]["text"].startswith("Bloqueando · se libera ")


@con_node
def test_sin_aplicar_con_el_equipo_apagado_no_se_destaca_y_el_bloqueo_fijo_dice_el_motivo(js):
    apagado = "El dispositivo no esta en linea; la regla se aplicara automaticamente cuando vuelva a conectarse."
    bloqueo = {"id": 5, "rule_type": "block", "device_id": 1, "device_group": None}
    r = js(f"""
        __equipos({json.dumps([equipo(1, online=False)])});
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(aplicados=[], pendientes=[(1, apagado)]))} }};
        const horario = ruleState({json.dumps(HORARIO)});
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(regla=5, pendientes=[(1, "No se puede bloquear <b>el router</b>/gateway.")]))} }};
        __equipos({json.dumps([equipo(1, online=True)])});
        return {{ horario, bloqueo: ruleState({json.dumps(bloqueo)}), fila: ruleRow({json.dumps(bloqueo)}) }};
    """)
    assert r["horario"]["cls"] == "idle" and r["horario"]["note"] == apagado
    assert r["bloqueo"]["text"] == "Pendiente de aplicar" and r["bloqueo"]["cls"] == "pend"
    assert r["bloqueo"]["note"] == "No se puede bloquear <b>el router</b>/gateway."
    # El motivo viene del servidor: sale escapado.
    assert "No se puede bloquear &lt;b&gt;el router&lt;/b&gt;/gateway." in r["fila"]
    assert "<b>el router</b>" not in r["fila"]


@con_node
def test_el_calendario_solo_marca_activa_la_franja_que_bloquea(js):
    r = js(f"""
        __equipos({json.dumps([equipo(1)])});
        state.rules = [{json.dumps(HORARIO)}];
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(aplicados=[], pendientes=[(1, SIN_ADMIN)]))} }};
        renderCalendar();
        const sinAplicar = __el("#calendar").innerHTML;
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(aplicados=[1], activos=[1], estado="applied"))} }};
        renderCalendar();
        return {{ sinAplicar, aplicada: __el("#calendar").innerHTML }};
    """)
    assert "wk-band pend" in r["sinAplicar"] and "wk-band active" not in r["sinAplicar"]
    assert f"en horario, sin bloquear: {SIN_ADMIN}" in r["sinAplicar"]
    assert "wk-band active" in r["aplicada"] and "wk-band pend" not in r["aplicada"]
    assert ".wk-band.pend" in CSS and ".rule-state.pend" in CSS


@con_node
def test_el_aviso_al_crear_una_regla_habla_de_esa_regla(js):
    creada = dict(HORARIO, active=True, created_at="2026-10-05T18:00:00+00:00")
    inactiva = aplicacion(en_franja=False, aplicados=[], estado="inactive",
                          mensaje="No hay reglas de bloqueo activas.")
    bloqueo = {"id": 5, "rule_type": "block", "device_id": 1, "device_group": None}
    r = js(f"""
        __equipos({json.dumps([equipo(1)])});
        const creada = {json.dumps(creada)};
        return {{
          fuera: ruleCreatedNotice(creada, {json.dumps(inactiva)}),
          sinAplicar: ruleCreatedNotice(creada, {json.dumps(aplicacion(aplicados=[], pendientes=[(1, SIN_ADMIN)], estado="unavailable"))}),
          aplicada: ruleCreatedNotice(creada, {json.dumps(aplicacion(aplicados=[1], activos=[1], estado="applied"))}),
          bloqueoOk: ruleCreatedNotice({json.dumps(bloqueo)}, {json.dumps(aplicacion(regla=5, activos=[1], estado="applied"))}),
          bloqueoMal: ruleCreatedNotice({json.dumps(bloqueo)}, {json.dumps(aplicacion(regla=5, pendientes=[(1, SIN_ADMIN)]))}),
          sinDatos: ruleCreatedNotice(creada, null),
        }};
    """)
    # El defecto: "No hay reglas de bloqueo activas." justo despues de crear el horario.
    assert r["fuera"]["text"].startswith("Horario creado. Empieza ") and r["fuera"]["kind"] == "good"
    assert "No hay reglas" not in r["fuera"]["text"]
    assert r["sinAplicar"] == {"text": f"Horario creado, pero ahora no se está bloqueando: {SIN_ADMIN}", "kind": "warn"}
    assert r["aplicada"] == {"text": "Horario creado: ya está bloqueando.", "kind": "good"}
    assert r["bloqueoOk"] == {"text": "Internet bloqueado.", "kind": "good"}
    assert r["bloqueoMal"] == {"text": f"La regla quedó guardada, pero no se aplicó: {SIN_ADMIN}", "kind": "warn"}
    assert r["sinDatos"] == {"text": "Horario creado.", "kind": "good"}


# --------------------------------------------------------------------------- #
# contrato-CO2: un bloqueo guardado pero no aplicado se ve, con su motivo
# --------------------------------------------------------------------------- #
ROUTER = "No se puede bloquear el router/gateway."
REGLA_BLOQUEO = {"id": 7, "rule_type": "block", "device_id": 1, "device_group": None, "active": True}
# Un 503 de POST /api/devices/1/block y lo que el servidor responde despues.
TRAS_503 = f"""
    __equipos({json.dumps([equipo(1, display_name="Router")])});
    state.drawerId = 1;
    state.drawerTab = "resumen";
    const informe = {json.dumps(aplicacion(regla=7, pendientes=[(1, ROUTER)]))};
    __respuestas["GET /api/devices"] = {{ body: {json.dumps([equipo(1, display_name="Router")])} }};
    __respuestas["GET /api/rules"] = {{ body: [{json.dumps(REGLA_BLOQUEO)}] }};
    __respuestas["GET /api/status"] = {{ body: {{ counts: {{ alerts_unack: 0 }}, capabilities: {{}}, config: {{}}, rule_enforcement: informe }} }};
"""


@con_node
def test_bloqueo_503_muestra_el_motivo_y_recarga_reglas_y_estado(js):
    r = js(TRAS_503 + """
        // Contrato 4: el servidor ya compone el mensaje con el motivo del equipo.
        __respuestas["POST /api/devices/1/block"] = { status: 503, body: { detail: {
          message: "La regla quedo guardada pero no se aplico: No se puede bloquear el router/gateway.", enforcement: informe } } };
        await toggleBlock(1);
        return { avisos: __avisos, rutas: __peticiones.map((p) => `${p.metodo} ${p.ruta}`), pestana: state.drawerTab,
                 reglas: __el("#dwp-reglas").innerHTML, cabecera: __el("#dw-status").innerHTML, n: state.rules.length };
    """)
    # El motivo no se duplica cuando el mensaje del servidor ya lo trae.
    assert r["avisos"] == [["La regla quedo guardada pero no se aplico: No se puede bloquear el router/gateway.", "bad"]]
    assert r["rutas"][0] == "POST /api/devices/1/block"
    assert set(r["rutas"][1:]) == {"GET /api/devices", "GET /api/rules", "GET /api/status"}
    # El detalle pasa a Reglas y ensena la regla pendiente con su boton de borrar.
    assert r["pestana"] == "reglas" and r["n"] == 1
    assert "Ninguna regla afecta a este equipo" not in r["reglas"]
    assert "Pendiente de aplicar" in r["reglas"] and ROUTER in r["reglas"]
    assert 'data-del-rule="7"' in r["reglas"]
    assert "Bloqueo pendiente" in r["cabecera"] and f'title="{ROUTER}"' in r["cabecera"]


@con_node
def test_bloqueo_503_de_un_servidor_anterior_saca_el_motivo_del_informe(js):
    r = js(TRAS_503 + """
        const viejo = { message: "La regla se guardo, pero no se pudo aplicar el bloqueo.", enforcement: informe };
        __respuestas["POST /api/devices/1/block"] = { status: 503, body: { detail: viejo } };
        await toggleBlock(1);
        const conMotivo = __avisos.pop();
        // Otros errores (p. ej. 400 sin IP) se muestran tal cual y no cambian de pestana.
        state.drawerTab = "resumen";
        __respuestas["POST /api/devices/1/block"] = { status: 400, body: { detail: "El dispositivo no tiene una dirección IP asignada actualmente." } };
        await toggleBlock(1);
        return { conMotivo, otro: __avisos.pop(), pestana: state.drawerTab,
                 sinInforme: blockFailureText({ message: "Fallo.", detail: "Fallo." }, 1),
                 otroEquipo: blockFailureText({ message: "Fallo.", detail: viejo }, 99) };
    """)
    assert r["conMotivo"] == [f"La regla se guardo, pero no se pudo aplicar el bloqueo: {ROUTER}", "bad"]
    assert r["otro"] == ["El dispositivo no tiene una dirección IP asignada actualmente.", "bad"]
    assert r["pestana"] == "resumen"
    assert r["sinInforme"] == "Fallo." and r["otroEquipo"] == "Fallo."


@con_node
def test_marca_de_bloqueo_pendiente_solo_cuando_hay_una_regla_sin_aplicar(js):
    r = js(f"""
        const d = (extra) => Object.assign({json.dumps(equipo(1, device_group="Peques"))}, extra || {{}});
        const horario = {json.dumps(dict(HORARIO, device_id=None, device_group="Peques", active=True))};
        state.rules = [];
        const sinReglas = pendingBlockFor(d());
        state.rules = [{json.dumps(REGLA_BLOQUEO)}];
        const conBloqueo = pendingBlockFor(d());
        const yaBloqueado = pendingBlockFor(d({{ is_blocked: true }}));
        state.rules = [Object.assign({{}}, {json.dumps(REGLA_BLOQUEO)}, {{ active: false }})];
        const inactiva = pendingBlockFor(d());
        // Horario de su grupo: solo cuenta dentro de la franja.
        state.rules = [horario];
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(en_franja=False, aplicados=[]))} }};
        const fueraDeFranja = pendingBlockFor(d());
        state.status = {{ rule_enforcement: {json.dumps(aplicacion(aplicados=[]))} }};
        return {{ sinReglas, conBloqueo, yaBloqueado, inactiva, fueraDeFranja, enFranja: pendingBlockFor(d()) }};
    """)
    assert r == {"sinReglas": False, "conBloqueo": True, "yaBloqueado": False, "inactiva": False,
                 "fueraDeFranja": False, "enFranja": True}


@con_node
def test_la_cabecera_y_la_fila_de_la_regla_coinciden_si_la_lista_va_por_detras(js):
    horario = dict(HORARIO, device_id=None, device_group="Peques", active=True)
    r = js(f"""
        // is_blocked de la lista aun en false, pero el estado ya dice que el corte esta aplicado.
        const d = {json.dumps(equipo(1, device_group="Peques"))};
        __equipos([d]);
        state.rules = [{json.dumps(horario)}];
        const veredicto = (aplicados) => {{
          state.status = {{ rule_enforcement: {{ status: "ok", message: "", active_device_ids: [], pending: [],
            schedules: [Object.assign({{ rule_id: 2, currently_blocking: true, next_change_at: "2099-01-01T07:00:00" }},
                                      aplicados === undefined ? {{}} : {{ applied_device_ids: aplicados }})] }} }};
          return {{ pendiente: pendingBlockFor(state.byId.get(1)), fila: ruleState(state.rules[0]).text }};
        }};
        return {{ aplicado: veredicto([1]), otroEquipo: veredicto([2]), vacio: veredicto([]), sinCampo: veredicto() }};
    """)
    # Aplicado al equipo: la cabecera ya no dice "Bloqueo pendiente" y la fila dice "Bloqueando".
    assert r["aplicado"]["pendiente"] is False and r["aplicado"]["fila"].startswith("Bloqueando")
    # Aplicado a otro equipo, a ninguno, o un servidor que no envía el campo: sigue pendiente.
    assert r["otroEquipo"]["pendiente"] is True
    assert r["vacio"]["pendiente"] is True and r["vacio"]["fila"].startswith("En horario, sin bloquear")
    assert r["sinCampo"]["pendiente"] is True


@con_node
def test_el_lote_dice_el_motivo_de_cada_equipo(js):
    apagado = "El dispositivo no esta en linea; la regla se aplicara automaticamente cuando vuelva a conectarse."
    r = js(f"""
        __equipos({json.dumps([equipo(1, display_name="Router"), equipo(2, display_name="Tablet"),
                               equipo(3, display_name="Consola")])});
        const fallos = [
          {{ device_id: 1, reason: {json.dumps(ROUTER)} }},
          {{ device_id: 2, reason: {json.dumps(apagado)} }},
          {{ device_id: 3, reason: {json.dumps(apagado)} }},
          {{ device_id: 44, reason: null }},
        ];
        const muchos = [1, 2, 3, 4, 5].map((i) => ({{ device_id: i, reason: `motivo ${{i}}` }}));
        return {{ lineas: bulkFailureLines(fallos), vacio: bulkFailureLines([]), muchos: bulkFailureLines(muchos) }};
    """)
    assert r["lineas"] == [f"Router: {ROUTER}", f"Tablet, Consola: {apagado}", "Equipo #44: Sin motivo informado."]
    assert r["vacio"] == []
    # Nunca mas de tres avisos, pero se dice que hay mas motivos.
    assert len(r["muchos"]) == 3 and r["muchos"][2] == "Y otros 3 motivos distintos en el resto de equipos."


@con_node
def test_el_aviso_del_lote_no_repite_que_hay_reglas_sin_aplicar(js):
    servidor = ("1 de 2 dispositivo(s) procesado(s). 1 regla(s) de bloqueo quedaron guardadas sin aplicar: "
                "se aplicarán solas cuando sea posible, o puedes borrarlas en Reglas.")
    r = js(f"""
        __equipos({json.dumps([equipo(1), equipo(2)])});
        const lote = async (mensaje, fallos) => {{
          state.selection = new Set([1, 2]);
          __avisos.length = 0;
          __respuestas["POST /api/devices/bulk"] = {{ body: {{ action: "block", requested: 2, succeeded: [],
            failed: fallos, message: mensaje }} }};
          await runBulk("block");
          return __avisos[0];
        }};
        const fallo = [{{ device_id: 1, reason: "motivo" }}];
        return {{ guardadas: await lote({json.dumps(servidor)}, fallo),
                 otro: await lote("1 de 2 dispositivo(s) procesado(s).", fallo),
                 limpio: await lote("2 dispositivo(s) procesado(s).", []) }};
    """)
    # El mensaje del servidor ya habla de las reglas sin aplicar: no se le añade nada.
    assert r["guardadas"] == [servidor, "warn"]
    # Un fallo cuyo mensaje no lo dice sí lleva el recuento; sin fallos, el mensaje tal cual.
    assert r["otro"] == ["1 de 2 dispositivo(s) procesado(s). · 1 sin aplicar", "warn"]
    assert r["limpio"] == ["2 dispositivo(s) procesado(s).", "good"]


def test_el_fallo_de_un_bloqueo_ya_no_recarga_solo_los_equipos():
    cuerpo = APP_JS[APP_JS.index("async function toggleBlock("):APP_JS.index("function deviceBlockReason(")]
    captura = cuerpo[cuerpo.index("} catch (e) {"):]
    assert "loadRules()" in captura and "loadStatus()" in captura and "loadDevices()" in captura
    assert "Motivo del primer fallo" not in APP_JS


# --------------------------------------------------------------------------- #
# Coherencia entre app.js e index.html (no hay navegador que lo delate)
# --------------------------------------------------------------------------- #
def test_todo_id_que_usa_app_js_existe_en_el_html():
    en_html = set(re.findall(r'\bid="([^"]+)"', INDEX))
    creados_en_js = set(re.findall(r'\bid="([A-Za-z][\w-]*)"', APP_JS))
    usados = set(re.findall(r"""\$\(\s*["'`]#([A-Za-z][\w-]*)["'`]\s*[,)]""", APP_JS))
    usados |= set(re.findall(r"""getElementById\(\s*["']([A-Za-z][\w-]*)["']\s*\)""", APP_JS))
    assert len(usados) > 150, "el patron dejo de reconocer los selectores"
    assert sorted(usados - en_html - creados_en_js) == []


def test_todo_icono_usado_existe_en_el_sprite():
    simbolos = set(re.findall(r'<symbol id="i-([\w-]+)"', INDEX))
    usados = set(re.findall(r'href="#i-([\w-]+)"', INDEX))
    usados |= set(re.findall(r"""\bicon\(\s*["']([\w-]+)["']""", APP_JS))
    usados |= set(re.findall(r"""\bico(?:n)?:\s*["']([\w-]+)["']""", APP_JS))
    assert len(usados) > 40
    assert sorted(usados - simbolos) == []


@con_node
def test_todas_las_vistas_se_pintan_sin_errores_con_datos_de_todas_las_correcciones(js):
    """Humo: enlaza la interfaz y pinta cada vista y el detalle con un estado que
    ejercita lo nuevo (regla en franja sin aplicar, bloqueo pendiente, inventario,
    critica fuera de lo cargado, equipo sin conexion con latencia vieja)."""
    equipos = [
        equipo(1, display_name="EC220-G5 AC1300 MU-MIMO Wi-Fi Router", ip="192.168.0.1", latency_ms=2.0),
        equipo(2, display_name="Tablet", device_group="Peques", is_watched=True),
        equipo(3, display_name="Telefono X", online=False, latency_ms=60.0, reachable=True, is_random_mac=True),
    ]
    alertas = [
        alerta(1, message=INVENTARIO),
        alerta(2, device_id=3, is_random_mac=True, message="Nueva direccion MAC privada en la red: Telefono X."),
        alerta(3, alert_type="device_down", device_id=2, severity="warning", message="Equipo vigilado caido"),
    ]
    reglas = [dict(HORARIO, device_id=None, device_group="Peques", active=True), dict(REGLA_BLOQUEO)]
    estado = {
        "version": "0.0.0", "capabilities": {"can_scan": True, "is_admin": False, "can_control": False},
        "config": {"auth_enabled": True, "exposed_on_lan": False}, "counts": {"alerts_unack": 4},
        "scanner": {"last_scan_at": "2026-10-05T18:00:00+00:00", "interval_seconds": 30},
        "limitations": ["Limite de prueba"],
        "rule_enforcement": aplicacion(aplicados=[], estado="unavailable",
                                       pendientes=[(2, SIN_ADMIN)]),
    }
    estado["rule_enforcement"]["pending"].append({"device_id": 1, "rule_ids": [7], "reason": ROUTER})
    portada = dict(PORTADA_621, alerts_unread={"total": 4, "critical": 1, "warning": 1, "info": 2})
    r = js(f"""
        const errores = [];
        bindUI();
        state.subnets = [{{ cidr: "192.168.0.0/24", gateway: "192.168.0.1", installed: true }}];
        state.rules = {json.dumps(reglas)};
        state.alerts = {json.dumps(alertas)};
        state.status = {json.dumps(estado)};
        state.overview = {json.dumps(portada)};
        __equipos({json.dumps(equipos)});
        renderStatus();
        for (const vista of VIEWS) {{
          try {{ switchView(vista); renderView(); }} catch (e) {{ errores.push(`${{vista}}: ${{e.stack}}`); }}
        }}
        try {{ switchView("dispositivos"); setLayout("cards"); setLayout("table"); setSort("latency"); setSort("latency"); }}
        catch (e) {{ errores.push(`lista: ${{e.stack}}`); }}
        try {{ openDrawer(1); selectDrawerTab("reglas", false); openDrawer(2, "reglas"); }}
        catch (e) {{ errores.push(`detalle: ${{e.stack}}`); }}
        try {{ switchView("reglas"); switchView("alertas"); switchView("resumen"); }}
        catch (e) {{ errores.push(`vuelta: ${{e.stack}}`); }}
        return {{
          errores,
          red: __el("#nc-gw").innerHTML,
          reglas: __el("#rule-list").innerHTML,
          detalleReglas: __el("#dwp-reglas").innerHTML,
          cabecera: __el("#dw-status").innerHTML,
          asuntos: __el("#alert-groups").innerHTML,
          kpis: __el("#kpis").innerHTML,
          atencion: __el("#attention").innerHTML,
          tabla: __el("#device-tbody").innerHTML,
          cuenta: __el("#aj-cuenta").hidden,
        }};
    """)
    assert r["errores"] == []
    assert 'title="Router EC220-G5 AC1300 MU-MIMO Wi-Fi Router"' in r["red"]
    assert "En horario, sin bloquear" in r["reglas"] and SIN_ADMIN in r["reglas"]
    assert "Pendiente de aplicar" in r["reglas"] and ROUTER in r["reglas"]
    assert "Bloqueando" not in r["reglas"]
    # El detalle de la tablet (grupo Peques) ensena el horario de su grupo, sin aplicar.
    assert "En horario, sin bloquear" in r["detalleReglas"] and "Bloqueo pendiente" in r["cabecera"]
    assert "Inventario inicial de 10.10.10.0/24" in r["asuntos"]
    assert "Equipos nuevos con MAC privada" in r["asuntos"]
    assert "1 crítica" in r["kpis"]
    assert "Posible suplantacion del router" in r["atencion"]
    # El telefono sin conexion no ensena su latencia vieja (60 ms) en la tabla.
    assert "60 ms" not in r["tabla"] and "2 ms" in r["tabla"]
    assert r["cuenta"] is False


# --------------------------------------------------------------------------- #
# contrato-CO4: la contrasena se puede cambiar desde Ajustes > Cuenta
# --------------------------------------------------------------------------- #
def test_ajustes_tiene_la_seccion_cuenta_con_su_formulario():
    seccion = re.search(r'<section class="panel" id="aj-cuenta"[^>]*>(.*?)</section>', INDEX, re.S)
    assert seccion, "falta la seccion Cuenta"
    # Nace oculta: solo se ensena con la autenticacion activa.
    assert re.search(r'<section class="panel" id="aj-cuenta"[^>]*\bhidden\b', INDEX)
    assert re.search(r'<a href="#aj-cuenta" id="aj-cuenta-link" hidden>Cuenta</a>', INDEX)
    cuerpo = seccion.group(1)
    assert '<form id="password-form"' in cuerpo
    campos = dict(re.findall(r'<input id="(pw-[\w-]+)" type="password" autocomplete="([\w-]+)"', cuerpo))
    assert campos == {"pw-old": "current-password", "pw-new": "new-password", "pw-new2": "new-password"}
    # Un boton de mostrar por campo, sin manejadores en linea (CSP script-src 'self').
    assert sorted(re.findall(r'class="pw-reveal" data-reveal="([\w-]+)" aria-pressed="false"', cuerpo)) == \
        ["pw-new", "pw-new2", "pw-old"]
    assert not re.search(r"\son\w+=", cuerpo)
    assert "se cierran las sesiones" in cuerpo
    # Y el panel llama de verdad al endpoint: no puede volver a quedar huerfano.
    assert '"/api/auth/password"' in APP_JS
    assert "old_password: actual, new_password: nueva" in APP_JS


@con_node
def test_la_seccion_cuenta_solo_se_ve_con_la_autenticacion_activa(js):
    r = js("""
        const ver = (auth) => {
          state.status = { capabilities: {}, config: { auth_enabled: auth }, counts: {} };
          renderStatus();
          return [__el("#aj-cuenta").hidden, __el("#aj-cuenta-link").hidden, __el("#logout-btn").hidden,
                  comandosGlobales().some((c) => c.texto === "Cambiar la contraseña del panel")];
        };
        return { con: ver(true), sin: ver(false) };
    """)
    assert r == {"con": [False, False, False, True], "sin": [True, True, True, False]}


@con_node
def test_el_formulario_de_contrasena_valida_antes_de_enviar(js):
    r = js("""
        const ev = { preventDefault() {} };
        const probar = async (actual, nueva, repetida) => {
          __el("#pw-old").value = actual; __el("#pw-new").value = nueva; __el("#pw-new2").value = repetida;
          await changePassword(ev);
          return [__el("#pw-status").textContent, __el("#pw-status").className, document.activeElement.id];
        };
        return {
          vacia: await probar("", "nueva-clave-1", "nueva-clave-1"),
          corta: await probar("actual", "corta", "corta"),
          distintas: await probar("actual", "nueva-clave-1", "nueva-clave-2"),
          peticiones: __peticiones.length,
          // Repetir la actual se permite: es la forma de cerrar las demas sesiones.
          misma: passwordFormError("la-misma-clave", "la-misma-clave", "la-misma-clave"),
        };
    """)
    assert r["vacia"] == ["Escribe la contraseña actual.", "status-line bad", "pw-old"]
    assert r["corta"] == ["La contraseña nueva debe tener al menos 8 caracteres.", "status-line bad", "pw-new"]
    assert r["distintas"] == ["Las dos contraseñas nuevas no coinciden.", "status-line bad", "pw-new2"]
    assert r["peticiones"] == 0 and r["misma"] is None


@con_node
def test_cambiar_la_contrasena_envia_el_contrato_y_trata_422_y_429(js):
    r = js("""
        const ev = { preventDefault() {} };
        const rellenar = () => { __el("#pw-old").value = "clave-actual"; __el("#pw-new").value = "clave-nueva-9"; __el("#pw-new2").value = "clave-nueva-9"; };
        const estado = () => [__el("#pw-status").textContent, __el("#pw-status").className];
        // 422: la actual no coincide.
        rellenar();
        __respuestas["POST /api/auth/password"] = { status: 422, body: { detail: "La contraseña actual no coincide." } };
        await changePassword(ev);
        const mal = { estado: estado(), foco: document.activeElement.id, conserva: __el("#pw-new").value };
        // 422: la nueva es debil.
        __respuestas["POST /api/auth/password"] = { status: 422, body: { detail: "Esa contraseña es demasiado comun. Elige otra." } };
        await changePassword(ev);
        const debil = { estado: estado(), foco: document.activeElement.id };
        // 429 con Retry-After.
        __respuestas["POST /api/auth/password"] = { status: 429, headers: { "Retry-After": "60" },
          body: { detail: "Demasiados intentos fallidos. Espera 60 segundos." } };
        await changePassword(ev);
        const frenado = estado();
        // Servidor sin la ruta.
        __respuestas["POST /api/auth/password"] = { status: 404, body: { detail: "Not Found" } };
        await changePassword(ev);
        const sinRuta = estado();
        // Correcto.
        __respuestas["POST /api/auth/password"] = { body: { ok: true, sessions_revoked: true } };
        await changePassword(ev);
        return { mal, debil, frenado, sinRuta, bien: estado(), cuerpo: __peticiones[__peticiones.length - 1],
                 campos: ["#pw-old", "#pw-new", "#pw-new2"].map((s) => __el(s).value),
                 boton: __el("#pw-submit").disabled, avisos: __avisos };
    """)
    assert r["mal"] == {"estado": ["La contraseña actual no coincide.", "status-line bad"],
                        "foco": "pw-old", "conserva": "clave-nueva-9"}
    assert r["debil"] == {"estado": ["Esa contraseña es demasiado comun. Elige otra.", "status-line bad"], "foco": "pw-new"}
    # El aviso del servidor ya dice cuanto esperar: no se repite el "reintenta en".
    assert r["frenado"] == ["Demasiados intentos fallidos. Espera 60 segundos.", "status-line bad"]
    assert r["sinRuta"] == ["Este servidor no permite cambiar la contraseña desde el panel.", "status-line bad"]
    assert r["bien"][1] == "status-line good"
    assert "Las sesiones abiertas en otros navegadores y equipos se han cerrado" in r["bien"][0]
    assert r["cuerpo"] == {"metodo": "POST", "ruta": "/api/auth/password",
                           "cuerpo": {"old_password": "clave-actual", "new_password": "clave-nueva-9"}}
    assert r["campos"] == ["", "", ""] and r["boton"] is False
    assert r["avisos"] == [["Contraseña cambiada", "good"]]


# --------------------------------------------------------------------------- #
# contrato-CO6: guardar notificaciones no reactiva STARTTLS
# --------------------------------------------------------------------------- #
# El formulario recien cargado: la casilla STARTTLS nace marcada en index.html.
FORMULARIO_NUEVO = """
    __el("#n-smtp-tls").checked = true;
    const cargar = async (email) => {
      __respuestas["GET /api/notifications"] = { body: { enabled: true, config: {
        telegram: { enabled: false, chat_id: "" }, ntfy: { enabled: true, server: "https://ntfy.sh", topic: "casa" }, email } } };
      await loadNotif();
    };
    const campos = () => ({ puerto: __el("#n-smtp-port").value, usuario: __el("#n-smtp-user").value,
      remitente: __el("#n-smtp-from").value, tls: __el("#n-smtp-tls").checked });
"""


def test_la_casilla_starttls_sigue_marcada_de_fabrica_y_ya_no_viaja_a_ciegas():
    assert '<input type="checkbox" id="n-smtp-tls" checked />' in INDEX
    cuerpo = APP_JS[APP_JS.index("function notifPayload()"):APP_JS.index("function notifPortOk()")]
    assert "if (notifSaved.tls != null || notifTlsTouched) body.smtp_tls" in cuerpo
    assert cuerpo.count("smtp_tls") == 1


@con_node
def test_notificaciones_rellena_lo_guardado_y_no_reactiva_starttls(js):
    # Reproduccion: SMTP sin STARTTLS en el puerto 25; se recarga y se cambia solo el topico.
    r = js(FORMULARIO_NUEVO + """
        await cargar({ enabled: true, host: "mail.local", to: "yo@local", port: 25, user: "avisos", from: "lan@local", tls: false });
        const relleno = campos();
        __el("#n-ntfy-topic").value = "otro-topico";
        const cuerpo = notifPayload();
        // Con STARTTLS guardado a true, la casilla lo refleja y tambien viaja.
        await cargar({ enabled: true, host: "smtp.gmail.com", to: "yo@gmail.com", port: "587", user: "", from: "", tls: true });
        return { relleno, cuerpo, conTls: [campos().tls, notifPayload().smtp_tls] };
    """)
    assert r["relleno"] == {"puerto": "25", "usuario": "avisos", "remitente": "lan@local", "tls": False}
    assert r["cuerpo"]["smtp_tls"] is False and r["cuerpo"]["smtp_port"] == "25"
    assert r["cuerpo"]["ntfy_topic"] == "otro-topico"
    assert r["cuerpo"]["smtp_user"] == "avisos" and r["cuerpo"]["smtp_from"] == "lan@local"
    # Nunca viajan secretos que no se escribieron.
    assert "smtp_password" not in r["cuerpo"] and "telegram_token" not in r["cuerpo"]
    assert r["conTls"] == [True, True]


@con_node
def test_notificaciones_con_un_servidor_que_no_informa_no_inventa_valores(js):
    r = js(FORMULARIO_NUEVO + """
        __el("#n-smtp-port").value = "2525";            // escrito por el usuario, sin guardar aun
        await cargar({ enabled: true, host: "mail.local", to: "yo@local" });
        const trasCargar = campos();
        const sinTocar = notifPayload();
        // Si el usuario cambia la casilla, entonces si viaja.
        __el("#n-smtp-tls").checked = false;
        notifTlsTouched = true;
        const tocada = notifPayload();
        return { trasCargar, sinTocar: Object.keys(sinTocar).sort(), tocada: tocada.smtp_tls };
    """)
    # No se borra lo escrito ni se cambia la casilla cuando el servidor no dice nada.
    assert r["trasCargar"] == {"puerto": "2525", "usuario": "", "remitente": "", "tls": True}
    assert "smtp_tls" not in r["sinTocar"]
    assert "smtp_user" not in r["sinTocar"] and "smtp_from" not in r["sinTocar"]
    assert "smtp_port" in r["sinTocar"]
    assert r["tocada"] is False


@con_node
def test_vaciar_usuario_o_remitente_guardados_los_borra_y_el_puerto_se_valida(js):
    r = js(FORMULARIO_NUEVO + """
        await cargar({ enabled: true, host: "mail.local", to: "yo@local", port: "25", user: "avisos", from: "lan@local", tls: false });
        __el("#n-smtp-user").value = "";
        __el("#n-smtp-from").value = "  ";
        __el("#n-smtp-port").value = "";
        const vaciado = notifPayload();
        // Puerto invalido: ni se guarda ni se prueba; se avisa.
        __el("#n-smtp-port").value = "veinticinco";
        __peticiones.length = 0;
        await saveNotif({ preventDefault() {} });
        await testNotif();
        return { vaciado, peticiones: __peticiones.length, avisos: __avisos,
                 puertos: ["", "25", "65535", "0", "65536", "2 5", "25a", "-1"].map((p) => smtpPortError(p) === "") };
    """)
    assert r["vaciado"]["smtp_user"] == "" and r["vaciado"]["smtp_from"] == ""
    # Vaciar un puerto que habia guardado pide borrarlo (igual que usuario y remitente).
    assert r["vaciado"]["smtp_port"] == ""
    assert r["peticiones"] == 0
    assert r["avisos"] == [["El puerto SMTP debe ser un número entre 1 y 65535.", "warn"]] * 2
    assert r["puertos"] == [True, True, True, False, False, False, False, False]


@con_node
def test_el_puerto_vacio_solo_se_envia_si_habia_uno_guardado(js):
    r = js(FORMULARIO_NUEVO + """
        // Con un puerto guardado, dejar el campo vacío pide borrarlo.
        await cargar({ enabled: true, host: "mail.local", to: "yo@local", port: "587" });
        __el("#n-smtp-port").value = "  ";
        const conGuardado = notifPayload();
        // Sin nada guardado (el servidor no informa, o lo informa vacío), un puerto vacío no viaja.
        await cargar({ enabled: true, host: "mail.local", to: "yo@local" });
        const sinInformar = notifPayload();
        await cargar({ enabled: true, host: "mail.local", to: "yo@local", port: "" });
        const vacioGuardado = notifPayload();
        return { conGuardado, sinInformar, vacioGuardado };
    """)
    assert r["conGuardado"]["smtp_port"] == ""
    assert "smtp_port" not in r["sinInformar"] and "smtp_port" not in r["vacioGuardado"]


@con_node
def test_enviar_prueba_actualiza_lo_guardado_y_luego_se_puede_vaciar(js):
    r = js(FORMULARIO_NUEVO + """
        await cargar({ enabled: true, host: "mail.local", to: "yo@local", port: "", user: "", from: "", tls: true });
        // El usuario rellena puerto, usuario y remitente y pulsa "Enviar prueba" (el PUT guarda).
        __el("#n-smtp-port").value = "2525";
        __el("#n-smtp-user").value = "avisos";
        __el("#n-smtp-from").value = "lan@local";
        __respuestas["PUT /api/notifications"] = { body: {} };
        __respuestas["GET /api/notifications"] = { body: { config: { telegram: {}, ntfy: {},
          email: { enabled: true, host: "mail.local", to: "yo@local", port: "2525", user: "avisos", from: "lan@local", tls: true } } } };
        __respuestas["POST /api/notifications/test"] = { body: { results: [{ ok: true }] } };
        await testNotif();
        // Después los vacía y guarda: el vacío tiene que viajar para que el servidor los borre.
        __el("#n-smtp-port").value = "";
        __el("#n-smtp-user").value = "";
        __el("#n-smtp-from").value = "";
        return { vaciado: notifPayload(), avisos: __avisos };
    """)
    assert r["vaciado"]["smtp_port"] == "" and r["vaciado"]["smtp_user"] == "" and r["vaciado"]["smtp_from"] == ""
    assert r["avisos"] == [["Prueba enviada: 1 de 1 canales correctos", "good"]]


# --------------------------------------------------------------------------- #
# contrato-CO3: el boton de la API no apunta a una pagina que sale en blanco
# --------------------------------------------------------------------------- #
def test_el_boton_de_la_api_apunta_a_openapi_json():
    enlace = re.search(r'<a class="btn btn-sm" href="([^"]+)"[^>]*>.*?API \(OpenAPI\)</a>', INDEX, re.S)
    assert enlace and enlace.group(1) == "/openapi.json"
    # Ni el HTML ni el JS enlazan ya las paginas que la CSP deja en blanco.
    for fichero in (INDEX, APP_JS):
        assert 'href="/docs"' not in fichero and 'href="/redoc"' not in fichero
        assert '"/docs"' not in fichero and '"/redoc"' not in fichero


async def test_openapi_json_existe_y_es_la_descripcion_de_la_api(client):
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    assert "/api/devices" in r.json()["paths"]


# --------------------------------------------------------------------------- #
# CI2: la fijacion ARP se ve y se puede retirar desde el panel
# --------------------------------------------------------------------------- #
DEFENSA = {"gateway": "192.168.0.1", "baseline": "30:DE:4B:D0:2B:03", "current": "30:DE:4B:D0:2B:03",
           "spoofed": False, "first_run": False}


def test_la_defensa_tiene_fila_de_fijacion_y_boton_para_quitarla():
    seccion = re.search(r'<section class="panel" id="aj-defensa".*?</section>', INDEX, re.S).group(0)
    assert re.search(r'<dt id="def-pin-k" hidden>Entrada ARP</dt><dd id="def-pin-state" hidden>', seccion)
    assert re.search(r'<button type="button" class="btn btn-sm" id="def-unpin" hidden>', seccion)
    assert 'id="def-msg"' in seccion
    assert 'api("/api/defense/unpin", { method: "POST" })' in APP_JS
    assert '$("#def-unpin").addEventListener("click", defenseUnpin)' in APP_JS


@con_node
def test_la_defensa_muestra_si_la_entrada_esta_fijada(js):
    r = js(f"""
        const ver = async (extra) => {{
          __respuestas["GET /api/defense"] = {{ body: Object.assign({json.dumps(DEFENSA)}, extra) }};
          await loadDefense();
          return {{ fila: [__el("#def-pin-k").hidden, __el("#def-pin-state").hidden], texto: __el("#def-pin-state").innerHTML,
                    quitar: __el("#def-unpin").hidden, fijar: __el("#def-pin").hidden }};
        }};
        return {{
          fijada: await ver({{ pinned: true, pinned_mac: "30:DE:4B:D0:2B:03" }}),
          libre: await ver({{ pinned: false, pinned_mac: null }}),
          // Servidor que aun no informa: no se afirma nada y no se ofrece quitar.
          sinDato: await ver({{}}),
          sinGateway: await (async () => {{
            __respuestas["GET /api/defense"] = {{ body: {{ gateway: null, spoofed: false, detail: "No se detecto gateway." }} }};
            await loadDefense();
            return [__el("#def-pin-k").hidden, __el("#def-unpin").hidden, __el("#def-state").textContent];
          }})(),
        }};
    """)
    assert r["fijada"]["fila"] == [False, False]
    assert r["fijada"]["texto"].startswith('Fijada (estática) en <span class="mono">30:DE:4B:D0:2B:03</span>')
    assert r["fijada"]["quitar"] is False and r["fijada"]["fijar"] is True
    assert r["libre"]["texto"] == "Sin fijar (dinámica)"
    assert r["libre"]["quitar"] is True and r["libre"]["fijar"] is False
    assert r["sinDato"]["fila"] == [True, True]
    assert r["sinDato"]["quitar"] is True and r["sinDato"]["fijar"] is False
    assert r["sinGateway"] == [True, True, "No se encontró el router"]


@con_node
def test_quitar_la_fijacion_llama_a_unpin_y_degrada_si_el_servidor_no_lo_tiene(js):
    r = js(f"""
        __respuestas["GET /api/defense"] = {{ body: Object.assign({json.dumps(DEFENSA)}, {{ pinned: false, pinned_mac: null }}) }};
        __respuestas["POST /api/defense/unpin"] = {{ body: {{ ok: true, gateway: "192.168.0.1", message: "Entrada ARP estatica retirada: 192.168.0.1" }} }};
        await defenseUnpin();
        const bien = {{ avisos: __avisos.splice(0), rutas: __peticiones.splice(0).map((p) => `${{p.metodo}} ${{p.ruta}}`),
                       mensaje: __el("#def-msg").hidden, boton: __el("#def-unpin").disabled }};
        delete __respuestas["POST /api/defense/unpin"];          // servidor sin la ruta: 404
        await defenseUnpin();
        return {{ bien, sinRuta: {{ avisos: __avisos.splice(0), mensaje: [__el("#def-msg").hidden, __el("#def-msg").textContent, __el("#def-msg").className] }} }};
    """)
    assert r["bien"]["avisos"] == [["Entrada ARP estatica retirada: 192.168.0.1", "good"]]
    assert r["bien"]["rutas"] == ["POST /api/defense/unpin", "GET /api/defense"]
    assert r["bien"]["mensaje"] is True and r["bien"]["boton"] is False
    texto = "Este servidor todavía no permite quitar la entrada fija desde el panel."
    assert r["sinRuta"]["avisos"] == [[texto, "bad"]]
    assert r["sinRuta"]["mensaje"] == [False, texto, "status-line bad"]


@con_node
def test_fijar_la_entrada_pide_confirmacion_y_muestra_la_negativa_del_servidor(js):
    negativa = ("No se fija la entrada: la MAC actual del gateway no coincide con la de referencia "
                "(posible suplantacion).")
    r = js(f"""
        __respuestas["GET /api/defense"] = {{ body: {json.dumps(DEFENSA)} }};
        // 1) Cancelar el dialogo: no se llama a nada.
        __respuestaDialogo = null;
        await defensePin();
        const cancelado = __peticiones.length;
        __respuestaDialogo = true;
        // 2) 409: el servidor se niega y explica por que.
        __respuestas["POST /api/defense/pin"] = {{ status: 409, body: {{ detail: {json.dumps(negativa)} }} }};
        await defensePin();
        const negada = {{ avisos: __avisos.splice(0), mensaje: [__el("#def-msg").hidden, __el("#def-msg").textContent] }};
        // 3) 500: fallo al ejecutar (p. ej. sin administrador).
        __respuestas["POST /api/defense/pin"] = {{ status: 500, body: {{ detail: "No se pudo fijar la ARP (¿admin?): acceso denegado" }} }};
        await defensePin();
        const fallo = __avisos.splice(0);
        // 4) Correcto: se limpia el mensaje y se vuelve a leer el estado.
        __respuestas["POST /api/defense/pin"] = {{ body: {{ gateway: "192.168.0.1", mac: "30:DE:4B:D0:2B:03", detail: "ARP fijada: 192.168.0.1 -> 30:DE:4B:D0:2B:03" }} }};
        __peticiones.length = 0;
        await defensePin();
        return {{ cancelado, negada, fallo, bien: __avisos.splice(0), mensaje: __el("#def-msg").hidden,
                 rutas: __peticiones.map((p) => `${{p.metodo}} ${{p.ruta}}`), dialogo: __dialogos[0].titulo }};
    """)
    assert r["cancelado"] == 0
    assert r["dialogo"] == "¿Fijar la dirección del router?"
    # El mensaje del servidor tal cual, sin achacarlo a la falta de administrador.
    assert r["negada"]["avisos"] == [[negativa, "bad"]]
    assert r["negada"]["mensaje"] == [False, negativa]
    assert r["fallo"] == [["No se pudo fijar la entrada ARP: No se pudo fijar la ARP (¿admin?): acceso denegado", "bad"]]
    assert r["bien"] == [["Entrada ARP fijada: ARP fijada: 192.168.0.1 -> 30:DE:4B:D0:2B:03", "good"]]
    assert r["mensaje"] is True
    assert r["rutas"] == ["POST /api/defense/pin", "GET /api/defense"]
