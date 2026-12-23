"""Ajustes › General, copias de seguridad, «Cerrar y abrir ahora» y Ajustes en el móvil.

Se ejecuta el panel real en Node (arnés de test_revision_panel). Los ajustes salen del mismo
`describir()` que contesta la API: si cambia su forma, estas pruebas se enteran.
"""
from __future__ import annotations

import json
import re

import pytest
from panel import INDEX, PANEL
from test_revision_panel import con_node, js  # noqa: F401

from api import config
from api import settings_spec as spec
from api.config import Config

J = json.dumps
FUENTE = (PANEL / "vistas" / "ajustes.js").read_text(encoding="utf-8")

# Fechas sobre el mismo reloj que las lee, y atajos para mirar lo pintado.
COMUN = r"""
const at = (dias, h, m) => { const d = new Date(); d.setDate(d.getDate() - dias); d.setHours(h, m, 0, 0); return d.toISOString(); };
const fila = (k) => $(`#aju-f-${k}`).innerHTML;
const boton = (dataset) => ({ dataset, getAttribute: () => null });
const pedidas = (metodo) => __peticiones.filter((p) => p.metodo === metodo).map((p) => [p.ruta, p.cuerpo]);
const texto = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
const general = () => ["#aj-general", "#aju-ph", "#aju-m-pc", "#aju-m-net", "#aju-m-movil", "#aju-g-acceso", ...aju.ajustes ? aju.ajustes.settings.map((a) => `#aju-f-${a.key}`) : []].map((s) => $(s).innerHTML).join("\n");
const copias = () => $("#aj-copias").innerHTML;
const azules = (html) => (html.match(/btn-primary/g) || []).length;
state.view = "ajustes"; panelAbierto = false;
state.status = { run_id: "aaaa", can_restart: true, from_this_pc: true, config: { auth_enabled: true } };
const copia = (dias, h, m, kind, mas) => ({ file: `lan-${dias}-${h}.db`, kind, size: 6501171, at: at(dias, h, m), devices: 133, named: 41, rules: 5, state: "ok", usable: true, problem: null, ...mas });
const LISTA = [copia(0, 9, 14, "diaria", { devices: 135 }), copia(1, 8, 52, "diaria"), copia(3, 17, 40, "olvido", { devices: 144 }),
  copia(4, 8, 47, "diaria", { state: "danada", usable: false, devices: null, named: null, rules: null, problem: "Esta copia está dañada y no se puede usar." })];
const respaldo = (mas) => ({ enabled: true, keep: 7, directory: "C:\\Programa\\backups", count: 4, last: { file: "a", at: at(0, 9, 14), size: 1 }, today: { file: "a", at: at(0, 9, 14), size: 1 }, last_error: null, restore: null, ...mas });
const vuelta = (estado, mas) => ({ state: estado, file: LISTA[1].file, kind: "diaria", copy_at: LISTA[1].at, copy_exists: true, devices: 133, named: 41, rules: 5, applied_at: null, previous: null, undo_file: null, previous_damaged: false, account_lost: null, error: null, ...mas });
const ponCopias = (b, l) => { __respuestas["GET /api/backup"] = { body: b || respaldo() }; __respuestas["GET /api/backup/copies"] = { body: l || { copies: LISTA, now: { devices: 136, named: 41, rules: 5 } } }; };
ponCopias();
__respuestas["GET /api/preferences"] = { body: { internet_monitor: true } };
__respuestas["GET /api/startup"] = { body: { supported: true, enabled: false, stale: false, detail: "" } };
__respuestas["GET /api/access"] = { body: { state: "abierto", url: "http://192.168.1.10:18765", other_urls: [], asks_password: true, pending: false } };
"""


@pytest.fixture
def ajustes(tmp_path, monkeypatch):
    """GET /api/settings con «Cada cuánto se buscan equipos» guardado en 60 y todavía en 30."""
    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nhost = 0.0.0.0\nport = 18765\n[auth]\nrequired = true\n[scan]\ninterval = 60\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    for clave in ("LANMGR_PORT", "LANMGR_HOST", "LANMGR_INTERVAL", "LANMGR_SCAN_INTERVAL"):
        monkeypatch.delenv(clave, raising=False)
    en_marcha = Config.load()
    en_marcha.scan_interval = 30

    def hacer(local=True, **cambios):
        d = {**spec.describir(en_marcha), "from_this_pc": local, "local_url": None,
             "local_only_reason": "Por seguridad, esto solo se cambia desde la PC donde está instalada la aplicación."}
        for a in d["settings"]:
            a.update(cambios.get(a["key"], {}))
        return d
    return hacer


@pytest.fixture
def panel(js, ajustes):  # noqa: F811
    """Ejecuta un caso con los ajustes ya servidos por la API de mentira."""
    def correr(cuerpo, datos=None, leer=True):
        antes = COMUN + f'\n__respuestas["GET /api/settings"] = {{ body: {J(datos or ajustes())} }};\n'
        return js(antes + ("await ajuCargar(); await loadBackup();\n" if leer else "") + cuerpo)
    return correr


# --- General --------------------------------------------------------------- #
@con_node
def test_cada_ajuste_dice_que_hace_su_limite_y_cuando_se_aplica(panel, ajustes):
    filas = panel("return Object.fromEntries(aju.ajustes.settings.map((a) => [a.key, texto(fila(a.key))]));")
    por = {a["key"]: a for a in ajustes()["settings"]}
    assert set(filas) == set(por) and len(filas) == 13, "ningún ajuste del servidor se queda sin pintar"
    for clave, a in por.items():
        assert a["label"] in filas[clave] and a["help"].split(".")[0] in filas[clave]
        assert not a["limits"] or a["limits"] in filas[clave], f"«{clave}» no enseña su límite"
        assert ("Se aplica al cerrar y abrir." in filas[clave]) is a["pending"]
    assert por["interval"]["pending"], "la muestra tiene que llevar un cambio esperando"
    assert "Hasta entonces sigue en 30 segundos." in filas["interval"]


@con_node
def test_lo_pendiente_se_cuenta_arriba_con_un_solo_boton_azul(panel):
    r = panel('return { cab: texto($("#aju-ph").innerHTML), azules: azules(general()), hacer: /data-hacer="aju-cerrar"/.test($("#aju-ph").innerHTML) };')
    assert "1 cambio guardado espera" in r["cab"] and "Los cambios se guardan solos." in r["cab"]
    assert r["azules"] == 1 and r["hacer"]


@con_node
def test_sin_cambios_pendientes_no_se_ofrece_cerrar(panel, ajustes):
    r = panel('return [$("#aju-ph").innerHTML, azules(general())];', ajustes(interval={"value": 30, "pending": False}))
    assert "aju-cerrar" not in r[0] and "espera" not in r[0] and r[1] == 0


@con_node
def test_sin_poder_reabrirse_dice_como_se_hace_a_mano(panel):
    r = panel('state.status.can_restart = false; ajuPintarCabecera(); return $("#aju-ph").innerHTML;')
    assert "aju-cerrar" not in r and "«Salir»" in r and "ábrela otra vez" in r


@con_node
def test_dejar_la_casilla_guarda_solo_ese_ajuste(panel, ajustes):
    nuevo = ajustes(down_grace={"value": 240, "pending": True, "running": 180})
    r = panel(f"""
        __respuestas["PUT /api/settings"] = {{ body: {J(nuevo)} }};
        await ajuConfirmar("down_grace", "180");                    // lo mismo que había: no se manda nada
        const antes = pedidas("PUT").length;
        await ajuConfirmar("down_grace", " 240 ");
        return {{ antes, put: pedidas("PUT"), voz: $("#voz").textContent, fila: texto(fila("down_grace")), borrador: Object.keys(aju.borrador) }};
    """)
    assert r["antes"] == 0 and r["put"] == [["/api/settings", {"changes": {"down_grace": 240}}]]
    assert "Guardado. Se aplica al cerrar y abrir" in r["voz"]
    assert "Hasta entonces sigue en 180 segundos." in r["fila"] and r["borrador"] == []


@con_node
def test_los_cambios_van_de_uno_en_uno_y_si_tardan_se_dice(panel, ajustes):
    """Dos a la vez leerían y escribirían config.ini cruzados: el segundo espera al primero."""
    r = panel(f"""
        let dentro = 0, juntos = 0, soltar; const espera = new Promise((s) => {{ soltar = s; }}), v = [];
        const real = fetch; globalThis.fetch = async (ruta, o) => {{
          if (!o || o.method !== "PUT") return real(ruta, o);
          juntos = Math.max(juntos, ++dentro); await espera; dentro--; return real(ruta, o);
        }};
        __respuestas["PUT /api/settings"] = {{ body: {J(ajustes())} }};
        __respuestas["PUT /api/preferences"] = {{ body: {{ internet_monitor: false }} }};
        const a = ajuConfirmar("down_grace", "240"), b = ajuAlMomento("net", false, {{ checked: false }});
        for (let i = 0; i < 6; i++) await null;
        const li = $("#aju-f-down_grace");
        __temporizadores.find((t) => t.ms === 500).fn();
        v.push(li.className.includes("guardando"), li.getAttribute("aria-busy"));
        soltar(); await a; await b;
        return [...v, li.className.includes("guardando"), li.getAttribute("aria-busy"), juntos, pedidas("PUT").map((p) => p[0])];
    """)
    assert r == [True, "true", False, None, 1, ["/api/settings", "/api/preferences"]]


@con_node
def test_el_punto_de_los_miles_vale_y_lo_demas_no(panel):
    r = panel('return ["86.400", "3600", " 60 ", "8.64", "1,5", "un minuto", "", "-5", "12345678901"].map(ajuNumero);')
    assert r == [86400, 3600, 60, None, None, None, None, None, None]


@con_node
def test_un_valor_malo_se_marca_en_su_campo_sin_perder_lo_escrito(panel):
    r = panel("""
        const antes = fila("retention_days");
        __respuestas["PUT /api/settings"] = { status: 422, body: { detail: "Tiene que estar entre 0 y 3600.", field: "down_grace" } };
        await ajuConfirmar("down_grace", "9999");
        return { mala: fila("down_grace"), clase: $("#aju-f-down_grace").className, otra: antes === fila("retention_days"), voz: $("#voz").textContent };
    """)
    m = r["mala"]
    assert 'value="9999"' in m and 'aria-invalid="true"' in m and "aju-e-down_grace" in m
    assert "No se ha guardado." in m and "Tiene que estar entre 0 y 3600." in m and "Sigue en 180 segundos." in m
    assert "mal" in r["clase"].split() and r["otra"] and "No se ha guardado" in r["voz"]


@con_node
def test_lo_que_falla_no_impide_guardar_otra_cosa_y_sigue_escrito(panel, ajustes):
    """Dos valores pueden valer solo juntos: lo rechazado viaja con el siguiente. Si aun así falla, el nuevo va solo."""
    nuevo = ajustes(retention_days={"value": 60, "pending": True, "running": 30})
    r = panel(f"""
        __respuestas["PUT /api/settings"] = (ruta, o) => ("down_grace" in JSON.parse(o.body).changes)
          ? {{ status: 422, body: {{ detail: "Fuera de sitio.", field: "down_grace" }} }} : {{ body: {J(nuevo)} }};
        await ajuConfirmar("down_grace", "9999");
        await ajuConfirmar("retention_days", "60");
        return {{ put: pedidas("PUT").map((p) => p[1].changes), mala: fila("down_grace"), buena: fila("retention_days"), quedan: Object.keys(aju.borrador) }};
    """)
    assert r["put"] == [{"down_grace": 9999}, {"down_grace": 9999, "retention_days": 60}, {"retention_days": 60}]
    assert 'value="9999"' in r["mala"] and "Fuera de sitio." in r["mala"]
    assert "aria-invalid" not in r["buena"] and 'value="60"' in r["buena"] and r["quedan"] == ["down_grace"]


@con_node
def test_el_error_de_un_campo_que_no_se_ha_tocado_sale_junto_a_lo_escrito(panel):
    r = panel("""
        __respuestas["PUT /api/settings"] = { status: 422, body: { detail: "No cuadra con el otro.", field: "online_ttl" } };
        await ajuConfirmar("interval", "3000");
        return [fila("interval"), fila("online_ttl")];
    """)
    assert "No cuadra con el otro." in r[0] and "No cuadra" not in r[1]


@con_node
def test_letras_donde_va_un_numero_no_llegan_al_servidor(panel):
    r = panel("""
        await ajuConfirmar("interval", "un minuto");
        return { put: pedidas("PUT").length, fila: fila("interval") };
    """)
    assert r["put"] == 0 and "Escribe un número entero" in r["fila"] and 'value="un minuto"' in r["fila"]


@con_node
def test_salir_con_algo_sin_guardar_avisa_y_deja_volver(panel):
    r = panel("""
        __respuestas["PUT /api/settings"] = { status: 422, body: { detail: "No vale.", field: "down_grace" } };
        await vistas.ajustes.salir();
        const limpio = __dialogos.length;
        await ajuConfirmar("down_grace", "9999");
        await vistas.ajustes.salir();                                // «Volver a corregirlo»
        const sigue = Object.keys(aju.borrador), vuelve = __temporizadores.some((t) => t.ms === 60);
        __respuestaDialogo = false;
        await vistas.ajustes.salir();                                // «Cancelar»
        return { limpio, dialogo: __dialogos[0], sigue, vuelve, despues: Object.keys(aju.borrador), veces: __dialogos.length };
    """)
    assert r["limpio"] == 0, "sin nada pendiente no se pregunta"
    d = r["dialogo"]
    assert "sin guardar" in d["titulo"] and "escribiste 9999" in d["texto"] and "Sigue en 180 segundos." in d["texto"]
    assert r["sigue"] == ["down_grace"] and r["vuelve"] and r["despues"] == [] and r["veces"] == 2


@con_node
def test_lo_bloqueado_se_ve_y_dice_por_que(panel, ajustes):
    d = ajustes(port={"locked": True, "locked_reason": "Lo fija un ajuste de Windows.", "locked_detail": "LANMGR_PORT"},
                auth_required={"locked": True, "locked_reason": "Con «Toda la red» no se puede quitar."})
    r = panel('return [fila("port"), fila("auth_required")];', d)
    assert "18765" in r[0] and "Lo fija un ajuste de Windows." in r[0] and "aju-editar" not in r[0]
    assert "LANMGR_PORT" in r[0].split("<details")[1], "el nombre interno, en la letra pequeña"
    assert " disabled" in r[1] and "no se puede quitar" in r[1]


@con_node
def test_vigilar_internet_y_arrancar_con_windows_se_aplican_al_momento(panel):
    r = panel("""
        __respuestas["PUT /api/preferences"] = { body: { internet_monitor: false } };
        __respuestas["PUT /api/startup"] = { body: { supported: true, enabled: true, stale: false } };
        const casilla = { checked: false };
        await ajuAlMomento("net", false, casilla); await ajuAlMomento("pc", true, { checked: true });
        const bien = [texto($("#aju-m-net").innerHTML), texto($("#aju-m-pc").innerHTML)];
        __respuestas["PUT /api/preferences"] = { status: 500, body: { detail: "No se pudo escribir." } };
        casilla.checked = true;
        await ajuAlMomento("net", true, casilla);
        return { bien, put: pedidas("PUT"), mal: texto($("#aju-m-net").innerHTML), casilla: casilla.checked };
    """)
    assert r["put"][:2] == [["/api/preferences", {"changes": {"internet_monitor": False}}], ["/api/startup", {"enabled": True}]]
    assert "no quedará apuntado" in r["bien"][0] and "Se abre sola" in r["bien"][1]
    assert "No se pudo cambiar. No se pudo escribir." in r["mal"] and r["casilla"] is False, "el interruptor no miente"


@con_node
@pytest.mark.parametrize("acceso, dice, no_dice", [
    ({"state": "abierto", "url": "http://192.168.1.10:18765", "other_urls": ["http://192.168.1.11:18765"], "asks_password": True, "pending": False},
     ["http://192.168.1.10:18765", "Te pedirá la contraseña", "prueba con http://192.168.1.11:18765"], []),
    ({"state": "abierto", "url": "http://192.168.1.10:18765", "other_urls": [], "asks_password": True, "pending": True,
      "pending_text": "Al cerrar y abrir, la dirección cambiará.", "next_url": "http://192.168.1.10:18800"}, ["cambiará", "http://192.168.1.10:18800"], []),
    ({"state": "falta_abrir", "url": None, "next_url": "http://192.168.1.10:18765", "pending": True}, ["en cuanto cierres y abras", "La dirección será"], ["Escríbela"]),
    ({"state": "solo_esta_pc", "url": None, "reason": "Ahora solo se abre en esta PC.", "fix": "Elige «Toda la red»."}, ["Elige «Toda la red»."], ["http"]),
    ({"state": "sin_direccion", "url": None, "reason": "Esta PC no está en ninguna red.", "fix": None}, ["Volver a mirar"], ["http"]),
])
def test_ver_desde_el_movil_dice_la_direccion_o_lo_que_falta(panel, acceso, dice, no_dice):
    r = panel(f'aju.acceso = {J(acceso)}; ajuPintarMomento(); return texto($("#aju-m-movil").innerHTML);')
    assert all(x in r for x in dice) and not any(x in r for x in no_dice)


# --- Lo que no se pudo leer ------------------------------------------------- #
@con_node
def test_sin_leer_se_dice_y_se_puede_volver_a_probar(panel):
    r = panel("""
        for (const k of ["settings", "preferences", "startup", "access", "backup", "backup/copies"]) __respuestas[`GET /api/${k}`] = { status: 500, body: { detail: "config.ini está <b>roto</b>." } };
        await ajuCargar(); await loadBackup();
        return { general: general(), copias: copias() };
    """, leer=False)
    assert "No se pudieron leer los ajustes" in r["general"] and "config.ini está &lt;b&gt;roto" in r["general"]
    assert r["general"].count("No se sabe") == 3, "arranque, internet y móvil: no saber no es «no»"
    assert "role=\"switch\"" not in r["general"], "sin saber cómo está, no se ofrece un interruptor"
    for que in ("ajustes", "prefs", "arranque", "acceso"):
        assert f'data-que="{que}"' in r["general"]
    assert "No se pudo leer el estado de las copias" in r["copias"] and 'data-que="copias"' in r["copias"]
    assert "Todavía no hay" not in r["copias"], "no poder leerlas no es que no haya"


@con_node
def test_un_fallo_posterior_no_borra_lo_que_ya_se_sabia(panel):
    r = panel("""
        for (const k of ["settings", "preferences", "backup", "backup/copies"]) __respuestas[`GET /api/${k}`] = { status: 500, body: { detail: "x" } };
        await ajuCargar(); await loadBackup();
        return { filas: fila("interval"), net: $("#aju-m-net").innerHTML, copias: copias() };
    """)
    assert 'value="60"' in r["filas"] and "Mira la conexión" in r["net"]
    assert "No se pudo volver a mirar" in r["copias"] and r["copias"].count('data-hacer="aju-volver"') == 3


# --- Desde otro aparato ------------------------------------------------------ #
@con_node
def test_desde_el_movil_lo_de_la_pc_se_ve_y_se_explica(panel, ajustes):
    r = panel("""
        state.status.from_this_pc = false; state.status.can_restart = false;
        ajuPintar();
        return { general: $("#aj-general").innerHTML, solo: texto($("#aju-g-acceso").innerHTML), cab: $("#aju-ph").innerHTML,
                 net: $("#aju-m-net").innerHTML, puerto: fila("port"), vig: fila("interval"), copias: copias() };
    """, ajustes(local=False))
    for trozo in ("Abrir con Windows No", "Quién puede abrir el panel Toda la red", "Pedir contraseña Sí", "Puerto del panel 18765"):
        assert trozo in r["solo"]
    assert "solo se cambia desde la PC" in r["solo"] and not r["puerto"], "el control de la PC ni se pinta"
    assert 'role="switch"' in r["net"] and 'id="aju-i-interval"' in r["vig"], "lo demás sí se cambia desde el móvil"
    assert "aju-cerrar" not in r["cab"] and "Cierra y abre la aplicación en la PC." in r["cab"]
    assert "aju-volver" not in r["copias"] and "Para volver a una copia, ve a la PC" in r["copias"]
    assert 'data-hacer="aju-copia"' in r["copias"], "hacer una copia sí se puede"


@con_node
def test_en_la_pc_pero_por_su_ip_se_enlaza_la_direccion_buena(panel, ajustes):
    d = {**ajustes(local=False), "local_url": "http://localhost:18765"}
    r = panel('return [$("#aju-g-acceso").innerHTML, copias()];', d)
    assert all('href="http://localhost:18765"' in html for html in r)
    assert "ve a la PC" not in r[1], "ya se está en ella"


# --- Copias de seguridad ------------------------------------------------------ #
@con_node
def test_la_lista_de_copias_dice_de_cuando_son_y_que_llevan(panel):
    r = panel("return { html: copias(), texto: texto(copias()) };")
    t = r["texto"]
    assert "La última copia es de hoy a las 09:14" in t and "Sustituye a la de hoy, 09:14" in t
    assert "Hoy, 09:14 Diaria 135 41 5" in t and "Ayer, 08:52 Diaria 133" in t and "Antes de olvidar equipos 144" in t
    assert r["html"].count('data-hacer="aju-volver"') == 3, "la dañada no se ofrece"
    danada = r["html"].split("Esta copia está dañada y no se puede usar.")[1].split("</tr>")[0]
    assert "aju-volver" not in danada and "No se sabe" not in danada


@con_node
def test_las_copias_que_no_se_pueden_usar_dicen_por_que(panel):
    r = panel("""
        const rara = (state, problem) => copia(2, 9, 5, "actualizacion", { state, problem, usable: false, devices: null });
        ponCopias(null, { copies: [rara("mas_nueva", null), rara("ocupada", null), copia(1, 8, 0, "diaria", { named: null })], now: {} });
        await loadBackup();
        return copias().split("<tr").slice(2).map(texto);
    """)
    assert "versión más nueva de la aplicación. Actualízala" in r[0] and "Volver" not in r[0].split("usarla.")[1]
    assert "Otro programa la tiene abierta" in r[1] and "Volver a mirar" in r[1]
    assert "No se sabe" in r[2] and "Volver a esta" in r[2], "una cuenta que falta no es un cero"


@con_node
def test_hacer_una_copia_avisa_mientras_y_no_se_repite(panel):
    r = panel("""
        let en = "";
        __respuestas["POST /api/backup"] = () => { en = copias(); return { body: respaldo({ today: { file: "n", at: at(0, 10, 30), size: 1 }, last: { file: "n", at: at(0, 10, 30), size: 1 } }) }; };
        await Promise.all([acciones["aju-copia"](boton({})), acciones["aju-copia"](boton({}))]);
        return { en, posts: pedidas("POST"), fin: texto(copias()), avisos: __avisos };
    """)
    assert "Haciendo la copia…" in r["en"] and 'aria-disabled="true"' in r["en"]
    assert r["posts"] == [["/api/backup", None]], "dos toques, una copia"
    assert "de hoy a las 10:30" in r["fin"] and r["avisos"][0][1] == "good"


@con_node
def test_si_la_copia_falla_se_dice_y_la_lista_sigue(panel):
    r = panel("""
        __respuestas["POST /api/backup"] = { status: 500, body: { detail: "[Errno 28] <i>sin sitio</i>" } };
        await acciones["aju-copia"](boton({}));
        return copias();
    """)
    visible, tecnico = r.split("No se pudo hacer la copia.")[1].split("<details", 1)
    assert "Mira si queda sitio en el disco" in visible and "Errno" not in visible
    assert "[Errno 28] &lt;i&gt;sin sitio" in tecnico and r.count('data-hacer="aju-volver"') == 3


@con_node
def test_volver_a_una_copia_se_prepara_se_compara_y_se_cancela(panel):
    r = panel("""
        __respuestas["POST /api/backup/restore"] = { body: respaldo({ restore: vuelta("pendiente") }) };
        __respuestas["DELETE /api/backup/restore"] = { body: respaldo() };
        await acciones["aju-volver"](boton({ copia: LISTA[1].file }));
        const lista = copias(), cab = texto($("#aju-ph").innerHTML);
        await acciones["aju-cancelar"](boton({}));
        return { post: pedidas("POST"), lista, t: texto(lista), cab, borra: pedidas("DELETE"), fin: texto(copias()) };
    """)
    assert r["post"] == [["/api/backup/restore", {"file": "lan-1-8.db"}]]
    assert "Vas a volver a la copia de ayer, 08:52" in r["t"] and "La contraseña no cambia." in r["t"]
    assert "Equipos 136 133" in r["t"] and "Historial hasta ahora hasta ayer" in r["t"]
    assert re.search(r'class="dif">133', r["lista"]) and not re.search(r'class="dif">41', r["lista"]), "solo resalta lo que cambia"
    assert "Al cerrar y abrir" in r["t"] and 'data-hacer="aju-cerrar"' in r["lista"] and r["lista"].count("btn-primary") == 1
    assert "se volverá a la copia de ayer, 08:52" in r["cab"], "General también cuenta que hay una vuelta esperando"
    assert r["borra"] == [["/api/backup/restore", None]] and "La última copia es" in r["fin"]


@con_node
def test_si_no_se_puede_volver_a_esa_copia_nada_cambia(panel):
    r = panel("""
        __respuestas["POST /api/backup/restore"] = { status: 409, body: { detail: "Esa copia ya no está." } };
        await acciones["aju-volver"](boton({ copia: "x.db" }));
        return { avisos: __avisos, t: texto(copias()), ocupado: aju.ocupado };
    """)
    assert r["avisos"] == [["No se puede volver a esa copia: Esa copia ya no está.", "bad"]]
    assert "La última copia es" in r["t"] and r["ocupado"] == ""


@con_node
def test_sin_copias_y_con_ellas_apagadas_no_es_lo_mismo(panel):
    r = panel("""
        const nada = { copies: [], now: {} };
        ponCopias(respaldo({ last: null, today: null }), nada); await loadBackup(); const ninguna = copias();
        ponCopias(respaldo({ last: null, today: null, enabled: false, keep: 0 }), nada); await loadBackup(); const apagadas = copias();
        ponCopias(respaldo({ today: null, enabled: false, keep: 0 })); await loadBackup();
        return { ninguna, apagadas, quedan: copias() };
    """)
    assert "Todavía no hay ninguna copia" in r["ninguna"] and 'data-hacer="aju-copia"' in r["ninguna"]
    assert "Las copias están apagadas" in r["apagadas"] and "aju-copia\"" not in r["apagadas"]
    assert 'data-go="settings:aju-f-backup_keep"' in r["apagadas"] and 'data-go="settings:aju-f-backup_keep"' in r["quedan"]
    assert "Las que ya había siguen aquí" in r["quedan"] and "aju-volver" in r["quedan"]
    assert all("backup_keep = 0" not in h for h in r.values()), "nombres del mundo real, no de config.ini"


@con_node
def test_lo_que_paso_al_volver_se_cuenta_y_se_puede_deshacer(panel):
    r = panel("""
        const con = async (v) => { ponCopias(respaldo({ restore: v })); await loadBackup(); return texto(copias()); };
        const hecha = await con(vuelta("hecha", { applied_at: at(0, 19, 41), previous: "p.db", undo_file: "p.db" }));
        const deshacer = /data-hacer="aju-deshacer"/.test(copias());
        const danada = await con(vuelta("hecha", { applied_at: at(0, 19, 41), previous: "p.db", previous_damaged: true, account_lost: true }));
        const danadaHtml = copias();
        const fallo = await con(vuelta("fallo", { error: "Otro programa tenía abierto el archivo de esta PC." }));
        const falloHtml = copias();
        const perdida = await con(vuelta("fallo", { error: "x", copy_exists: false }));
        return { hecha, deshacer, danada, danadaHtml, fallo, falloHtml, perdida, perdidaHtml: copias() };
    """)
    assert "Has vuelto a la copia de ayer, 08:52" in r["hecha"] and "Se hizo hoy a las 19:41." in r["hecha"]
    assert "La contraseña es la misma de antes." in r["hecha"] and r["deshacer"]
    # La base que había estaba dañada: no se ofrece para deshacer, y lo de la cuenta se dice.
    assert "aju-deshacer" not in r["danadaHtml"] and "no sirve para deshacer" in r["danada"]
    assert "La cuenta que tenías no se pudo recuperar." in r["danada"] and "misma de antes" not in r["danada"]
    assert "No se pudo volver a la copia de ayer" in r["fallo"] and "no cambió nada" in r["fallo"] and 'data-hacer="aju-reintentar"' in r["falloHtml"]
    assert "aju-reintentar" not in r["perdidaHtml"] and "elige otra de la lista" in r["perdida"]


@con_node
def test_intentarlo_de_nuevo_elige_la_copia_y_despues_cierra(panel):
    r = panel("""
        ponCopias(respaldo({ restore: vuelta("fallo", { error: "x" }) })); await loadBackup();
        __respuestas["POST /api/backup/restore"] = { body: respaldo({ restore: vuelta("pendiente") }) };
        __respuestas["POST /api/restart"] = { body: { run_id: "aaaa", url: "http://localhost/", same_address: true, wait_seconds: 180 } };
        await acciones["aju-reintentar"](boton({}));
        return { post: pedidas("POST").map((p) => p[0]), preguntas: __dialogos.length, fase: aju.cierre.fase };
    """)
    assert r == {"post": ["/api/backup/restore", "/api/restart"], "preguntas": 1, "fase": "cierra"}


# --- Cerrar y abrir ahora ------------------------------------------------------ #
CERRAR = """
    let recargas = 0; location.reload = () => { recargas++; };
    let ahora = 1e12; Date.now = () => ahora;
    __respuestas["POST /api/restart"] = { body: { run_id: "aaaa", url: "http://localhost:18765/", same_address: true, wait_seconds: 180 } };
    const cierre = () => texto($("#aju-cierre").innerHTML), paso = () => texto(($("#aju-pasos").innerHTML.match(/<li class="en".*?<\\/li>/) || [""])[0]);
    const contesta = (run) => { __respuestas["GET /api/status"] = run === null ? () => { throw new Error("cerrada"); } : { body: { run_id: run } }; };
"""


@con_node
def test_cerrar_y_abrir_se_confirma_diciendo_que_pasa_y_cuanto(panel):
    r = panel(CERRAR + """
        __respuestaDialogo = false;
        await acciones["aju-cerrar"](boton({}));
        return { d: __dialogos[0], post: pedidas("POST").length, cierre: aju.cierre };
    """)
    assert "tres minutos" in r["d"]["texto"] and "no se vigila nada" in r["d"]["texto"] and "se vuelve a cargar sola" in r["d"]["texto"]
    assert r["post"] == 0 and r["cierre"] is None, "cancelar no cierra nada"


@con_node
def test_espera_a_que_conteste_otra_ejecucion_y_entonces_recarga(panel):
    r = panel(CERRAR + """
        await acciones["aju-cerrar"](boton({}));
        const v = [paso()];
        contesta("aaaa"); ahora += 1500; await ajuSondear(); v.push(paso(), recargas);          // aún contesta la de antes
        contesta(null); ahora += 1500; await ajuSondear(); v.push(paso(), recargas);            // cerrada
        contesta("bbbb"); ahora += 9000; await ajuSondear(); v.push(paso());
        __temporizadores[__temporizadores.length - 1].fn(); v.push(recargas);
        return v;
    """)
    assert [r[0], r[1], r[2]] == ["Se cierra la de ahora , en marcha"] * 2 + [0], "que conteste algo no basta: es la de siempre"
    assert r[3:5] == ["Se abre la nueva , en marcha", 0] and r[5].startswith("Se vuelve a cargar esta página") and r[6] == 1


@con_node
def test_si_la_nueva_pide_entrar_tambien_ha_vuelto(panel):
    r = panel(CERRAR + """
        await acciones["aju-cerrar"](boton({}));
        __respuestas["GET /api/status"] = { status: 401, body: { detail: "Sesión caducada" } };
        await ajuSondear(); return aju.cierre.fase;
    """)
    assert r == "carga"


@con_node
def test_si_no_vuelve_en_un_tiempo_prudente_dice_que_hacer(panel):
    r = panel(CERRAR + """
        await acciones["aju-cerrar"](boton({}));
        contesta(null); ahora += 181000; await ajuSondear(); const tarda = cierre(), sigue = __temporizadores[__temporizadores.length - 1].ms;
        contesta("bbbb"); await acciones["aju-probar-ya"](boton({})); const vuelve = aju.cierre.fase;
        aju.cierre = null; ahora = 2e12; await acciones["aju-cerrar"](boton({}));
        contesta("aaaa"); ahora += 181000; await ajuSondear();
        return { tarda, sigue, vuelve, nunca: cierre() };
    """)
    assert "no ha vuelto a abrirse" in r["tarda"] and "Ábrela tú" in r["tarda"] and "3 minutos" in r["tarda"]
    assert r["sigue"] == 5000 and r["vuelve"] == "carga", "sigue mirando: si la abren a mano, se recarga"
    assert "no se ha cerrado" in r["nunca"] and "«Salir»" in r["nunca"]


@con_node
def test_si_cambia_la_direccion_ofrece_la_nueva_y_vigila_que_esta_se_cierre(panel):
    r = panel(CERRAR + """
        __respuestas["POST /api/restart"] = { body: { run_id: "aaaa", url: "http://localhost:18800/", same_address: false, opens_tab: true, wait_seconds: 180 } };
        const antes = __temporizadores.length;
        await acciones["aju-cerrar"](boton({}));
        return { html: $("#aju-cierre").innerHTML, nuevos: __temporizadores.slice(antes).map((t) => t.ms) };
    """)
    assert "se abre en otra pestaña" in r["html"] and 'href="http://localhost:18800/"' in r["html"]
    # Solo se mira si la de siempre no llegó a cerrarse: antes no se miraba nada y Ajustes se quedaba tapado sin salida.
    assert r["nuevos"] == [5000]


@con_node
def test_un_409_dice_que_corregir_y_lleva_a_su_campo(panel):
    r = panel(CERRAR + """
        __respuestas["POST /api/restart"] = { status: 409, body: { detail: "El puerto 18800 lo tiene otro programa.", field: "port" } };
        await acciones["aju-cerrar"](boton({}));
        const c = cierre();
        await acciones["aju-dejar-cierre"](boton({}));
        await vistas.ajustes.salir();
        return { c, fila: fila("port"), cierre: aju.cierre, oculto: $("#aju-cierre").hidden, dialogos: __dialogos.length };
    """)
    assert "El puerto 18800 lo tiene otro programa." in r["c"] and "sigue abierta" in r["c"] and "Corregirlo" in r["c"]
    assert "El puerto 18800 lo tiene otro programa." in r["fila"] and "No se ha guardado" not in r["fila"], "guardado sí estaba"
    assert r["cierre"] is None and r["oculto"] is True and r["dialogos"] == 1, "y al salir no se avisa de algo sin guardar"


@con_node
def test_si_no_se_pudo_abrir_la_nueva_dice_como_hacerlo_a_mano(panel):
    r = panel(CERRAR + """
        __respuestas["POST /api/restart"] = { status: 500, body: { detail: "No se pudo abrir la aplicación otra vez.", technical: "WinError <5>" } };
        await acciones["aju-cerrar"](boton({}));
        return $("#aju-cierre").innerHTML;
    """)
    assert "No se pudo abrir la aplicación otra vez." in r and "«Salir»" in r and "WinError &lt;5&gt;" in r.split("<details")[1]


@con_node
def test_si_se_corta_al_pedirlo_se_mira_si_llego_a_cerrarse(panel):
    """Sin respuesta no se sabe: ni «no se pudo» ni «ya está»."""
    r = panel(CERRAR + """
        __respuestas["POST /api/restart"] = () => { throw new Error("cortado"); };
        await acciones["aju-cerrar"](boton({})); const fase = aju.cierre.fase;
        contesta("bbbb"); await ajuSondear();
        return [fase, aju.cierre.fase];
    """)
    assert r == ["cierra", "carga"]


# --- Seguridad, apartados y convivencia --------------------------------------- #
@con_node
def test_todo_lo_que_viene_del_servidor_sale_escapado(panel, ajustes):
    x = '<b onclick="x">Ana</b>'
    malo = ajustes(port={"label": x, "help": x, "limits": x, "locked": True, "locked_reason": x, "locked_detail": x},
                   interval={"label": x, "help": x, "unit": x, "limits": x})
    r = panel(f"""
        const x = {J(x)};
        aju.acceso = {{ state: "abierto", url: x, other_urls: [x], pending: true, pending_text: x, next_url: x }};
        aju.arranque = {{ supported: false, detail: x }}; aju.prefs = null; ajuPintarMomento();
        const v = [general()];
        aju.acceso = {{ state: "solo_esta_pc", reason: x, fix: x, technical: x }}; ajuPintarMomento(); v.push(general());
        for (const vu of [null, vuelta("pendiente", {{ copy_at: x }}), vuelta("hecha", {{ copy_at: x, applied_at: x }}), vuelta("fallo", {{ copy_at: x, error: x }})]) {{
          ponCopias(respaldo({{ directory: x, last_error: x, restore: vu }}), {{ copies: [copia(1, 1, 1, x, {{ file: x }}), copia(1, 1, 1, "diaria", {{ file: x, usable: false, problem: x }})], now: {{}} }});
          await loadBackup(); v.push(copias());
        }}
        state.status.from_this_pc = false; aju.ajustes.from_this_pc = false; aju.ajustes.local_url = x; aju.ajustes.local_only_reason = x; ajuPintar(); v.push(general(), copias());
        v.push(ajuHtmlOtros([["aj-general", "General"], [x, x]], "aj-general"));
        return v;
    """, malo)
    assert len(r) == 9
    for html in r:
        assert "<b onclick" not in html and "&lt;b onclick" in html


@con_node
def test_un_solo_boton_azul_en_cada_estado_de_las_copias(panel):
    r = panel("""
        const out = {};
        for (const [k, v] of Object.entries({ lista: null, pendiente: vuelta("pendiente"), hecha: vuelta("hecha", { undo_file: "p" }), fallo: vuelta("fallo") })) {
          ponCopias(respaldo({ restore: v })); await loadBackup(); out[k] = azules(copias());
        }
        return out;
    """)
    assert r == {"lista": 1, "pendiente": 1, "hecha": 0, "fallo": 1}


@con_node
def test_cuarenta_copias_salen_todas(panel):
    r = panel("""
        ponCopias(null, { copies: Array.from({ length: 40 }, (_, i) => copia(i, 9, i, "diaria", { devices: 12345 })), now: {} });
        await loadBackup(); return copias();
    """)
    assert r.count('data-hacer="aju-volver"') == 40 and "12.345" in r


@con_node
def test_en_el_telefono_los_demas_apartados_van_en_una_fila(js):  # noqa: F811
    r = js("""
        const ap = [["aj-general", "General"], ["aj-red", "Red y rutas"], ["aj-avisos", "Notificaciones"], ["aj-cuenta", "Cuenta"], ["aj-copias", "Copias de seguridad"], ["aj-datos", "Datos"]];
        return [ajuHtmlOtros(ap, "aj-general"), ajuHtmlOtros(ap, "aj-copias"), ajuHtmlOtros(ap.slice(0, 1), "aj-general")];
    """)
    assert "Notificaciones, Cuenta, Copias de seguridad y 2 más" in r[0] and "settings:aj-general" not in r[0]
    assert "General, Notificaciones, Cuenta y 2 más" in r[1] and r[0].count("data-go=") == 5 and r[2] == ""


def test_cada_apartado_de_ajustes_esta_en_el_indice():
    """Se ve un apartado cada vez: uno sin enlace no se podría abrir nunca."""
    vista = INDEX.split('id="view-ajustes"')[1].split('id="view-')[0]
    cuerpo = vista.split('class="settings-body"')[1]
    paneles = re.findall(r'<section[^>]*\bid="(aj-[\w-]+)"', cuerpo)
    enlaces = re.findall(r'<a href="#(aj-[\w-]+)"', vista.split('id="settings-nav"')[1].split("</nav>")[0])
    assert paneles[0] == "aj-general" and "aj-copias" in paneles and len(paneles) >= 12
    assert sorted(paneles) == sorted(enlaces) and len(set(enlaces)) == len(enlaces)


def test_los_nombres_de_esta_vista_llevan_su_prefijo():
    """Todas las vistas comparten ámbito: dos iguales y el panel no arranca."""
    nombres = re.findall(r"^(?:async )?(?:function|const|let) (\w+)", FUENTE, re.MULTILINE)
    assert len(nombres) > 60 and [n for n in nombres if not re.match(r"aju|AJU", n)] == ["loadBackup"]
