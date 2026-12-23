"""«Los routers de tu casa» y la línea de lo que no sale en la lista (dashboard/vistas/redes.js), en el panel real con Node."""
from __future__ import annotations

import json
import re

from agent import topology as tp
from panel import APP_JS, INDEX
from test_revision_panel import con_node, js  # noqa: F401
from test_topologia import AHORA, DE_FUERA, DOS, HACE_MUCHO, OTRA_CARA, PASILLO, PRINCIPAL, PRIVADA, RED, SALA, equipo

J = json.dumps
AMPLIA = equipo(4, "A8:00:00:01:77:20", "192.168.1.52", "Repetidor <b>")


def casa(**kw):
    kw = {"salida": PRIVADA, "papeles": {SALA["mac"]: "own", AMPLIA["mac"]: "extends"}, "filas": [PRINCIPAL, PASILLO, SALA, AMPLIA], **kw}
    return tp.describir(redes=kw.pop("redes", RED), ahora=AHORA, **kw)


def fila(html, quien):
    return re.search(rf'<li class="red-r[^"]*" data-sitio="r:{quien}">(.*?)</li>', html, re.S).group(1)


VER = """location.hostname = "localhost"; const caja = () => __el("#red-routers").innerHTML;
const poner = (d) => {{ __respuestas["GET /api/topology"] = {{ body: d }}; return cargarRouters(); }}; await poner({0});\n"""


@con_node
def test_cada_router_dice_y_dibuja_si_lo_suyo_se_ve(js):  # noqa: F811
    html = js(VER.format(J(casa())) + "return caja();")
    assert casa()["line"] in html and "<b>Repetidor <b>" not in html and "Repetidor &lt;b&gt;" in html
    assert "El principal" in fila(html, 1) and "data-hacer" not in fila(html, 1) and 'class="h-tramo"' in fila(html, 1)
    assert "No se sabe" in fila(html, 2) and 'class="h-tramo nd"' in fila(html, 2)
    assert "no se ve desde aquí" in fila(html, 3) and "clavija" in fila(html, 3), "el que reparte su red cuelga suelto"
    assert 'aria-pressed="true"' in fila(html, 4) and 'class="h-tramo"' in fila(html, 4)
    assert "10.20.30.5" in fila(html, "delante") and "Cómo ver lo que falta" in html
    for quien, tapa in ((1, False), (2, True), (3, True), (4, False), ("delante", True)):
        assert ("Cómo ver lo suyo" in fila(html, quien)) is tapa
    assert [q for q in (1, 2, 3, 4, "delante") if " tapa" in fila(html, quien=q)] == [3, "delante"], "en ámbar, lo que consta que no se ve"
    lejos = js(VER.format(J(casa(filas=[PRINCIPAL, {**PASILLO, "online": False}]))) + "return caja();")
    assert " lejos" in fila(lejos, 2) and " lejos" not in fila(lejos, 1)


@con_node
def test_si_puede_ser_una_red_que_ya_se_mira_no_se_pinta_como_que_no_se_ve(js):  # noqa: F811
    html = js(VER.format(J(casa(redes=DOS, filas=[PRINCIPAL, DE_FUERA], papeles={}))) + "return caja();")
    f = fila(html, "delante")
    assert "Puede que no se vea lo suyo" in f and "Lo suyo no se ve desde aquí" not in f and "puede no salir" in html
    assert 'class="h-tramo nd"' in f and "Conectar esta PC a los dos" not in html
    seguro = fila(js(VER.format(J(casa(filas=[PRINCIPAL], papeles={}))) + "return caja();"), "delante")
    assert "Lo suyo no se ve desde aquí" in seguro


@con_node
def test_de_lo_que_se_mira_por_una_ruta_se_dice_que_un_equipo_nuevo_no_sale(js):  # noqa: F811
    rutas = [{"cidr": "10.9.9.0/24", "gateway": PASILLO["ip"], "routed": True}, {"cidr": "10.20.30.0/24", "gateway": PRINCIPAL["ip"], "routed": True}]
    html = js(VER.format(J(casa(redes=[*RED, *rutas], filas=[PRINCIPAL, PASILLO], papeles={}))) + "return caja();")
    for quien in (2, "delante"):
        f = fila(html, quien)
        assert "Solo los que ya se conocían" in f and "Se mira también" not in f and 'class="h-tramo"' in f and "Cómo ver lo suyo" in f
    assert "Lo que se conecte a cualquiera" not in html and "Solo los que ya se conocían" not in fila(html, 1)


@con_node
def test_decir_que_hace_un_router_lo_apunta_y_quita_la_linea(js):  # noqa: F811
    listo = casa(salida=None, papeles={PASILLO["mac"]: "extends"}, filas=[PRINCIPAL, PASILLO])
    antes, puesto, voz, pedido, linea = js(VER.format(J(casa(salida=None, papeles={}, filas=[PRINCIPAL, PASILLO]))) + f"""
        state.overview = {{ scope_line: "Falta algo" }}; pintarAlcance(); const antes = __el("#dev-alcance").innerHTML;
        __respuestas["PUT /api/topology/role"] = {{ body: {J(listo)} }};
        await acciones["red-papel"]({{ dataset: {{ equipo: "2", papel: "extends" }} }});
        return [antes, caja(), __el("#voz").textContent, __peticiones.at(-1), [__el("#dev-alcance").hidden, __el("#net-alcance").innerHTML]];""")
    assert "Falta algo" in antes and 'data-hacer="red-ver"' in antes
    assert "Lo que se conecte a cualquiera de estos routers sale en la lista." in puesto and voz == "Apuntado."
    assert pedido == {"metodo": "PUT", "ruta": "/api/topology/role", "cuerpo": {"device_id": 2, "role": "extends"}}
    assert linea == [True, ""]


@con_node
def test_apuntar_dice_que_no_cambia_el_router_y_se_puede_quitar(js):  # noqa: F811
    """«Reparte su propia red» a secas parecía un botón que cambiaba el router, y no se veía cómo deshacerlo."""
    html = js(VER.format(J(casa())) + "return caja();")
    sin, con = fila(html, 2), fila(html, 4)
    assert "¿Lo sabes? Apúntalo, no cambia nada en el router:" in sin and "Quitar" not in sin
    assert "Lo apuntaste tú:" in con and re.search(r'data-equipo="4" data-papel="">Quitar</button>', con)
    assert 'aria-labelledby="red-n-4 red-q-4"' in con and 'id="red-n-4"' in con and 'id="red-q-4"' in con
    # El botón no cambia de recado al pulsarlo: el que está puesto se quita, y el foco vuelve a esa fila.
    pedidos, foco = js(VER.format(J(casa())) + f"""
        __respuestas["PUT /api/topology/role"] = {{ body: {J(casa())} }}; const salida = []; let foco = "";
        __el("#red-routers").querySelector = (s) => ({{ focus: () => {{ foco = s; }} }});
        for (const [equipo, papel] of [["4", "extends"], ["4", "own"], ["2", "own"], ["", "nobody"], ["4", ""]]) {{
          foco = ""; await acciones["red-papel"]({{ dataset: {{ equipo, papel }} }}); salida.push(__peticiones.at(-1).cuerpo.role);
        }}
        return [salida, foco];""")
    assert pedidos == [None, "own", "own", "nobody", None]
    assert foco == '[data-hacer="red-papel"][data-equipo="4"]'


@con_node
def test_lo_recien_apuntado_no_salta_de_sitio(js):  # noqa: F811
    """El servidor pone primero lo que falta por saber; al apuntarlo, la fila se iba al final bajo el dedo."""
    antes, luego = casa(papeles={}, salida=None, filas=[PRINCIPAL, PASILLO, SALA]), casa(
        papeles={PASILLO["mac"]: "extends"}, salida=None, filas=[PRINCIPAL, PASILLO, SALA])
    assert [x["device_id"] for x in luego["routers"]] == [1, 3, 2]
    orden = js(VER.format(J(antes)) + f"""
        __respuestas["PUT /api/topology/role"] = {{ body: {J(luego)} }};
        await acciones["red-papel"]({{ dataset: {{ equipo: "2", papel: "extends" }} }}); const recien = caja();
        __respuestas["GET /api/topology"] = {{ body: {J(luego)} }}; segEstado.apartado = "redes";
        await vistas.analisis.refrescar(); const barrido = caja(); await vistas.analisis.refrescar(); const otro = caja();
        await entrarEnRouters(); return [recien, barrido, otro, caja()];""")
    quieto = ["delante", "1", "2", "3"]
    assert [re.findall(r'data-sitio="r:(\w+)"', h) for h in orden] == [quieto, quieto, quieto, ["delante", "1", "3", "2"]]


def test_al_entrar_en_la_pestana_manda_el_orden_del_servidor():
    assert re.search(r'e\.apartado === "redes"\) void entrarEnRouters\(\)', APP_JS)


@con_node
def test_el_foco_vuelve_al_mismo_enlace_y_no_al_de_otro_router(js):  # noqa: F811
    html = js(VER.format(J(casa())) + "return caja();")
    enlaces = re.findall(r'data-hacer="red-como"[^>]*', html)
    assert len(enlaces) == len(set(enlaces)) == 3, "«Cómo ver lo suyo» del 2, del 3 y del de delante"
    assert re.search(r'<h3 id="red-como"[^>]* data-foco="red-como"', html), "sin un data-… el foco se iba a la caja entera"


@con_node
def test_si_no_se_puede_mirar_la_red_del_de_delante_no_se_pregunta_lo_que_no_cambia_nada(js):  # noqa: F811
    d = casa(redes=[RED[0], {**DOS[1], "blind": "nadie contestó"}], filas=[PRINCIPAL, *({**f, "online": False} for f in (OTRA_CARA, DE_FUERA))], papeles={}, nadie=True)
    html = js(VER.format(J(d)) + "return caja();")
    delante = fila(html, "delante")
    assert "Ahora no se puede mirar" in delante and "clavija" in delante and "nadie contestó" in delante
    assert "Ahora no se puede mirar" in fila(html, "6") and "red-como" not in html, "ya está conectada a los dos: no hay consejo que dar"
    assert "red-papel" not in delante, "esta PC está conectada a él: decir que no tiene nada no quita que no se vea"


@con_node
def test_lo_que_conto_hace_meses_no_se_pinta_como_cierto(js):  # noqa: F811
    def pinta(tipo, **kw):
        d = casa(salida={"tipo": tipo, "ip": "10.20.30.5", "at": HACE_MUCHO.isoformat()}, papeles={PASILLO["mac"]: "extends"},
                 filas=[PRINCIPAL, PASILLO], **kw)
        html = js(VER.format(J(d)) + "return caja();")
        return html.split("</p>")[0], fila(html, "delante")
    arriba, delante = pinta("publica")
    assert "Desde el 3 feb no se sabe si hay otro por delante." in arriba and "#i-unknown" in arriba
    assert "No se sabe" in delante and "Ninguno a la vista" not in delante and 'class="h-tramo nd"' in delante
    _, delante = pinta("privada")
    assert "Puede que no se vea lo suyo" in delante and "Lo suyo no se ve desde aquí" not in delante
    arriba, delante = pinta("privada", nadie=True)
    assert "Sin nada más conectado" in delante and "Desde el" not in arriba, "eso lo dijo el dueño"


@con_node
def test_sin_saber_si_hay_otro_por_delante_no_se_dice_que_esta_todo(js):  # noqa: F811
    todo = casa(salida=None, papeles={PASILLO["mac"]: "extends"}, filas=[PRINCIPAL, PASILLO])
    html = js(VER.format(J(todo)) + "return caja();")
    assert "sale en la lista. No se sabe si hay otro por delante." in html and "#i-unknown" in html.split("</p>")[0]
    claro = js(VER.format(J({**todo, "upstream": {**todo["upstream"], "state": "none"}})) + "return caja();")
    assert "No se sabe" not in claro.split("</p>")[0] and "#i-check" in claro.split("</p>")[0]


@con_node
def test_el_de_delante_se_da_por_vacio_sin_equipo_y_se_puede_deshacer(js):  # noqa: F811
    html, pedido = js(VER.format(J(casa(nadie=True))) + """
        await acciones["red-papel"]({ dataset: { equipo: "", papel: "" } }); return [caja(), __peticiones.at(-1).cuerpo];""")
    assert 'aria-pressed="true"' in fila(html, "delante") and pedido == {"device_id": None, "role": None}


@con_node
def test_una_lectura_vieja_no_deshace_lo_que_se_acaba_de_apuntar(js):  # noqa: F811
    viejo, nuevo = casa(papeles={}), casa(papeles={PASILLO["mac"]: "own"})
    html = js(VER.format(J(viejo)) + f"""
        let suelta; const antes = fetch; fetch = (ruta, op) => (!op || !op.method || op.method === "GET") ? new Promise((r) => {{ suelta = r; }}) : antes(ruta, op);
        const lenta = cargarRouters();
        __respuestas["PUT /api/topology/role"] = {{ body: {J(nuevo)} }};
        await acciones["red-papel"]({{ dataset: {{ equipo: "2", papel: "own" }} }});
        suelta({{ ok: true, status: 200, headers: {{ get: () => null }}, json: async () => ({J(viejo)}) }}); await lenta; return caja();""")
    assert "Lo dijiste tú" in fila(html, 2)


@con_node
def test_si_no_se_pudo_leer_o_no_hay_red_se_dice(js):  # noqa: F811
    mal, sin_red = js(VER.format(J(tp.describir(filas=[], redes=[], ahora=AHORA))) + """
        const sinRed = caja(); casaRed.datos = null; __respuestas["GET /api/topology"] = { status: 500, body: { detail: "Falló la base" } };
        await cargarRouters(); return [caja(), sinRed];""")
    assert "No se pudo leer" in mal and "Falló la base" in mal and 'data-hacer="red-leer"' in mal
    assert re.search(r"Último intento: hoy a las \d+:\d\d", mal) and "Volver a leer" in mal
    leyendo = js(VER.format(J(casa())) + """
        casaRed.datos = null; casaRed.fallo = "Falló"; casaRed.intento = new Date().toISOString(); fetch = () => new Promise(() => {});
        void cargarRouters(); return caja();""")
    assert "Leyendo…" in leyendo and 'aria-disabled="true"' in leyendo
    assert "no está conectada a ningún router" in sin_red


@con_node
def test_desde_un_movil_no_dice_esta_pc(js):  # noqa: F811
    html = js(VER.format(J(casa())).replace('"localhost"', '"192.168.1.2"') + "return caja();")
    assert "esta PC" not in html and "la PC" in html


@con_node
def test_la_lista_dice_cuantos_son_de_otras_redes_aunque_no_haya_mas_routers(js):  # noqa: F811
    lista, portada = js("""state.overview = { scope_line: null, elsewhere_line: "40 de los 60 son <de> otras redes" }; pintarAlcance();
        return [[__el("#dev-alcance").hidden, __el("#dev-alcance").innerHTML], __el("#net-alcance").hidden];""")
    assert lista[0] is False and "40 de los 60 son &lt;de&gt; otras redes" in lista[1] and "Ver los routers" not in lista[1]
    assert portada is True, "la portada ya los cuenta red por red"


async def test_el_servidor_cuenta_los_de_otras_redes(client, app, seed, monkeypatch):
    from agent.interfaces import ActiveSubnet
    from agent.routed_presence import RoutedSubnet
    from api.routers import devices

    red = [ActiveSubnet(iface="Ethernet", cidr="192.168.1.0/24", local_ip="192.168.1.9", gateway="192.168.1.1", host_count=254)]
    monkeypatch.setattr(devices, "_physical_subnets", lambda max_age=None: red)
    monkeypatch.setattr(app.state.routed_presence, "specs", [RoutedSubnet("10.9.9.0/24", "192.168.1.50")])
    linea = lambda: client.get("/api/overview")  # noqa: E731
    seed(app, mac="AA:BB:CC:00:00:01", ip="192.168.1.5")
    detras = seed(app, mac="AA:BB:CC:00:00:02", ip="10.9.9.7").device_id
    de_paso = seed(app, mac="AA:BB:CC:00:00:03", ip="172.20.1.4").device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id IN (?, ?)", (detras, de_paso))
    dicho = "1 de los 3 registrados es de otras redes donde estuvo esta PC: desde aquí no se ve si está encendido."
    assert (await linea()).json()["elsewhere_line"] == dicho, "el de la ruta caída es de casa"
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = (SELECT MAX(last_seen) FROM devices) WHERE id = ?", (de_paso,))
    assert (await linea()).json()["elsewhere_line"] is None, "si se le acaba de oír, sí se ve"
    monkeypatch.setattr(devices, "_physical_subnets", lambda max_age=None: [])
    monkeypatch.setattr(app.state.routed_presence, "specs", [])
    assert (await linea()).json()["elsewhere_line"] is None, "sin red no se sabe cuál es la de casa"


def test_la_linea_va_encima_de_la_tabla():
    """Con cien equipos, debajo no la vería nadie."""
    assert INDEX.index('id="dev-alcance"') < INDEX.index('id="device-table-wrap"')
