"""Panel: redes virtuales de esta PC y lo que vio el último barrido.

Ejecutan el app.js REAL con el arnés de node de test_revision_panel (se saltan
si no hay node), con respuestas como las de GET /api/network/virtual y
/visibility. Las de la PC del usuario son las capturadas el 2026-10-16; las de
"con equipos" son las de tests/test_redes_virtuales.py. Comprueban la lógica y
el texto, no el dibujo (eso se mira en el navegador).
"""
from __future__ import annotations

import json

from test_revision_panel import APP_JS, CSS, INDEX, con_node, js  # noqa: F401

NOTA_VACIA = ("Esta PC no ha hablado todavía con ningún otro equipo de esta red. Cuando "
              "juguéis o compartáis algo, aparecerá aquí.")


def _l2(kind, name, ip, cidr, peers=(), **extra):
    red = {"kind": kind, "name": name, "adapter": name, "local_ip": ip, "cidr": cidr,
           "source": "vecinos", "state": "Conectada", "peers": list(peers), "checked": False,
           "note": NOTA_VACIA if not peers else ("Equipos con los que esta PC habló hace poco. "
                                                 "«Comprobar ahora» les pregunta uno a uno si "
                                                 "siguen conectados.")}
    red.update(extra)
    return red


# La lectura real del 2026-10-16 en la PC del usuario.
REAL = {"networks": [
    {"kind": "tailscale", "name": "Tailscale", "local_ip": None, "cidr": "100.64.0.0/10",
     "source": "tailscale", "state": "Tailscale no está conectado ahora mismo", "backend": "NoState",
     "connected": False,
     "peers": [], "checked": False,
     "note": "Mientras Tailscale no esté conectado en esta PC no se puede saber quién está en línea."},
    _l2("zerotier", "ZeroTier", "10.144.147.210", "10.144.0.0/16"),
    _l2("radmin", "Radmin VPN", "26.227.22.43", "26.0.0.0/8"),
    _l2("hamachi", "Hamachi", "25.33.159.168", "25.0.0.0/8"),
], "generated_at": "2026-10-16T16:00:00+00:00", "checked": False}

TAILSCALE = {"kind": "tailscale", "name": "Tailscale", "local_ip": "100.111.247.38",
             "cidr": "100.64.0.0/10", "source": "tailscale", "state": "Conectada", "connected": True,
             "checked": False, "peers": [
                 {"name": "knee-socks", "ip": "100.104.178.38", "os": "windows", "online": True,
                  "active": True, "state": "en línea", "last_seen": None, "direct": True, "relay": None},
                 {"name": "servidor", "ip": "100.110.144.9", "os": "linux", "online": True,
                  "active": True, "state": "en línea", "last_seen": None, "direct": False, "relay": "mia"},
                 {"name": "movil-viejo", "ip": "100.117.64.14", "os": "android", "online": False,
                  "active": False, "state": "desconectado", "last_seen": "2026-10-01T20:00:00Z",
                  "direct": None, "relay": None}]}
RADMIN = _l2("radmin", "Radmin VPN", "26.227.22.43", "26.0.0.0/8", peers=[
    {"ip": "26.10.20.30", "mac": "02:50:C3:11:22:33", "online": True, "state": "activo ahora"},
    {"ip": "26.40.50.60", "mac": "02:50:C3:44:55:66", "online": None, "state": "visto antes"}])
EJEMPLO = {"networks": [TAILSCALE, RADMIN, _l2("hamachi", "Hamachi", "25.33.159.168", "25.0.0.0/8")],
           "generated_at": "2026-10-16T16:00:00+00:00", "checked": False}


def _pintar(js, respuesta, *, status=200):
    return js(f"""
        state.view = "analisis";
        __respuestas["GET /api/network/virtual"] = {{ status: {status}, body: {json.dumps(respuesta)} }};
        await loadVirtual();
        return {{ html: __el("#vn-body").innerHTML, boton: __el("#vn-check-btn").hidden,
                 meta: __el("#vn-meta").textContent }};
    """)


# --------------------------------------------------------------------------- #
# Estáticas: el marcado y los estilos que el panel necesita
# --------------------------------------------------------------------------- #
def test_la_vista_analisis_tiene_los_dos_paneles_y_la_tarjeta_su_aviso():
    for ident in ('id="vn-panel"', 'id="vn-body"', 'id="vn-check-btn"', 'id="vn-refresh-btn"',
                  'id="vn-live"', 'id="que-vio"', 'id="qv-body"', 'id="nc-notice"'):
        assert ident in INDEX, ident
    # El aviso de la tarjeta nace oculto: si todo va bien, no se ve nada.
    assert '<p class="nc-notice" id="nc-notice" hidden></p>' in INDEX
    assert INDEX.index('id="vn-panel"') < INDEX.index('id="hl-title"'), "va antes de Salud"


def test_no_se_sabe_tiene_su_propia_forma_distinta_de_fuera_de_linea():
    assert ".st.unk i{" in CSS and ".st.off i{" in CSS
    assert "linear-gradient" in CSS.split(".st.unk i{")[1].split("}")[0], "medio lleno"


# --------------------------------------------------------------------------- #
# Datos reales de la PC del usuario
# --------------------------------------------------------------------------- #
@con_node
def test_con_los_datos_reales_dice_por_que_no_se_sabe_quien_esta(js):
    r = _pintar(js, REAL)
    html = r["html"]
    assert "No conectada" in html
    assert "Tailscale no está conectado ahora mismo." in html
    assert "no se puede saber quién está en línea" in html
    assert "En estas tres redes, esta PC no ha hablado todavía con ningún otro equipo" in html
    assert html.count("Sin equipos todavía") == 3
    assert "En línea ahora" not in html, "sin datos no hay resumen"
    assert r["boton"] is True, "sin equipos a los que preguntar no se ofrece «Comprobar ahora»"
    assert r["meta"].startswith("Leído ")


# --------------------------------------------------------------------------- #
# Con equipos (ejemplo de las pruebas del servidor)
# --------------------------------------------------------------------------- #
@con_node
def test_quien_esta_en_linea_va_primero_y_por_su_nombre(js):
    html = _pintar(js, EJEMPLO)["html"]
    assert html.index("En línea ahora:") < html.index('id="vn-h-0"')
    assert ('<b>knee-socks</b> y <b>servidor</b> <span class="where">en Tailscale</span>, '
            '<b class="mono">26.10.20.30</b> <span class="where">en Radmin VPN</span>') in html
    assert "<b>2 en línea</b> de 3" in html and "<b>1 activo ahora</b> de 2" in html


@con_node
def test_si_no_se_sabe_nada_no_hay_resumen_y_si_hay_dudosos_lo_dice(js):
    assert "Nadie" not in _pintar(js, REAL)["html"], "sin datos no se afirma nada"
    solo_dudosos = {"networks": [REAL["networks"][0], RADMIN | {"peers": [RADMIN["peers"][1]]}]}
    html = _pintar(js, solo_dudosos)["html"]
    assert "Nadie confirmado en línea ahora" in html and '<span class="st unk"><i></i></span>' in html


@con_node
def test_muchos_desconectados_de_tailscale_se_pliegan(js):
    peers = [dict(TAILSCALE["peers"][2], name=f"viejo-{i}", ip=f"100.64.0.{i}") for i in range(12)]
    peers.insert(0, TAILSCALE["peers"][0])
    html = _pintar(js, {"networks": [dict(TAILSCALE, peers=peers)]})["html"]
    assert '<details class="vn-more" data-vn-open="tailscale-fuera">' in html
    assert "12 desconectados" in html and "Ver los 12" in html
    assert html.index("knee-socks") < html.index("<details"), "los que están en línea, fuera del pliegue"


@con_node
def test_cada_equipo_de_tailscale_dice_como_y_cuando(js):
    html = _pintar(js, EJEMPLO)["html"]
    assert "100.104.178.38 · Windows" in html and ">Directa<" in html
    assert "Por relé «mia»" in html
    assert "100.117.64.14 · Android" in html and "1 oct · hace" in html
    assert '<span class="st off"><i></i>Desconectado</span>' in html


@con_node
def test_no_se_sabe_se_pinta_distinto_de_no(js):
    html = _pintar(js, EJEMPLO)["html"]
    assert '<span class="st unk"><i></i>Visto antes</span>' in html
    assert "Sin confirmar ahora: puede estar o no" in html
    assert '<span class="st on"><i></i>Activo ahora</span>' in html


@con_node
def test_con_equipos_a_los_que_preguntar_se_ofrece_comprobar(js):
    assert _pintar(js, EJEMPLO)["boton"] is False


@con_node
def test_un_nombre_con_html_se_escapa(js):
    datos = json.loads(json.dumps(EJEMPLO))
    datos["networks"][0]["peers"][0]["name"] = '<img src=x onerror=alert(1)>'
    html = _pintar(js, datos)["html"]
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


# --------------------------------------------------------------------------- #
# «Comprobar ahora»
# --------------------------------------------------------------------------- #
@con_node
def test_mientras_comprueba_el_boton_gira_sin_perder_su_texto(js):
    r = js(f"""
        state.view = "analisis";
        state.virtual = {json.dumps(EJEMPLO)};
        let durante = null;
        __respuestas["GET /api/network/virtual"] = (ruta) => {{
          durante = {{ ruta, ocupado: __el("#vn-check-btn").classList.contains("is-busy"),
                      aria: __el("#vn-check-btn").getAttribute("aria-busy"),
                      vivo: __el("#vn-live").textContent }};
          return {{ body: {json.dumps(dict(EJEMPLO, checked=True))} }};
        }};
        await loadVirtual("check");
        return {{ durante, despues: __el("#vn-check-btn").classList.contains("is-busy"),
                 aria: __el("#vn-check-btn").getAttribute("aria-busy"),
                 vivo: __el("#vn-live").textContent }};
    """)
    assert r["durante"]["ruta"] == "/api/network/virtual?check=true"
    assert r["durante"]["ocupado"] is True and r["durante"]["aria"] == "true"
    assert r["durante"]["vivo"] == "Preguntando a 2 equipos, hasta 6 s…"
    assert r["despues"] is False and r["aria"] is None
    # Visto en el navegador: el lector de pantalla se quedaba en "Preguntando...".
    assert r["vivo"].startswith("Comprobado "), r["vivo"]


@con_node
def test_si_la_comprobacion_falla_el_lector_oye_el_motivo(js):
    r = js(f"""
        state.view = "analisis";
        state.virtual = {json.dumps(EJEMPLO)};
        __respuestas["GET /api/network/virtual"] = {{ status: 500, body: {{ detail: "netsh no responde" }} }};
        await loadVirtual("check");
        return {{ vivo: __el("#vn-live").textContent, ocupado: __el("#vn-check-btn").classList.contains("is-busy") }};
    """)
    assert r["vivo"] == "netsh no responde" and r["ocupado"] is False


@con_node
def test_tras_comprobar_cada_resultado_dice_lo_que_significa(js):
    radmin = json.loads(json.dumps(RADMIN))
    radmin.update(checked=True, checked_count=2)
    radmin["peers"][0].update(online=True, state="en línea")
    radmin["peers"][1].update(online=False, state="no contesta")
    hamachi = _l2("hamachi", "Hamachi", "25.33.159.168", "25.0.0.0/8", peers=[
        {"ip": "25.1.2.10", "mac": "02:00:00:00:00:0A", "online": None, "state": "no se pudo comprobar"}],
        checked=True, checked_count=0)
    zerotier = _l2("zerotier", "ZeroTier", "10.144.147.210", "10.144.0.0/16", checked=True, checked_count=32,
                   peers=[{"ip": f"10.144.1.{10 + i}", "mac": f"02:00:00:00:00:{10 + i:02X}", "online": None,
                           "state": "sin respuesta a tiempo" if i < 32 else "sin comprobar: no dio tiempo"}
                          for i in range(40)])
    r = _pintar(js, {"networks": [TAILSCALE, radmin, zerotier, hamachi], "checked": True,
                     "generated_at": "2026-10-16T16:00:00+00:00"})
    html = r["html"]
    assert "<b>1 en línea</b> de 2 · comprobados 2" in html
    assert "Se le preguntó y nadie contestó: no está conectado ahora" in html
    assert "Nadie confirmado · comprobados 32 de 40" in html
    assert "32 sin respuesta a tiempo · 8 sin comprobar: no dio tiempo" in html, "los muchos se pliegan"
    assert "Ver los 40" in html
    assert 'aria-label="Aviso"' in html and "No significa que esté desconectado" in html
    assert "se preguntó a 34 de 43 equipos" in r["meta"]


@con_node
def test_un_grupo_abierto_sigue_abierto_al_repintar(js):
    zerotier = _l2("zerotier", "ZeroTier", "10.144.147.210", "10.144.0.0/16",
                   peers=[{"ip": f"10.144.1.{i}", "mac": "02:00:00:00:00:01", "online": None,
                           "state": "visto antes"} for i in range(10, 20)])
    r = js(f"""
        state.view = "analisis";
        state.vnOpen.add("zerotier-10.144.0.0/16");
        __respuestas["GET /api/network/virtual"] = {{ body: {json.dumps({"networks": [zerotier]})} }};
        await loadVirtual();
        return __el("#vn-body").innerHTML;
    """)
    assert 'data-vn-open="zerotier-10.144.0.0/16" open' in r


# --------------------------------------------------------------------------- #
# Errores y vacíos
# --------------------------------------------------------------------------- #
@con_node
def test_si_la_lectura_falla_dice_el_motivo_y_no_que_no_hay_redes(js):
    html = _pintar(js, {"networks": [], "checked": False,
                        "error": "No se pudo leer el estado de las redes virtuales: netsh no responde"})["html"]
    # Sin role="alert": se volvería a anunciar con cada repintado (lo anuncia #vn-live).
    assert "netsh no responde" in html and 'class="vn-error"' in html and 'role="alert"' not in html
    assert "no tiene redes virtuales" not in html


@con_node
def test_si_falla_el_servidor_tambien_lo_dice(js):
    html = _pintar(js, {"detail": "Error interno"}, status=500)["html"]
    assert 'class="vn-error"' in html and "Error interno" in html


@con_node
def test_si_fallan_los_adaptadores_se_ve_lo_que_si_se_leyo(js):
    datos = {"networks": [REAL["networks"][0]], "checked": False,
             "error": "No se pudieron leer los adaptadores de red de esta PC: WMI no responde"}
    html = _pintar(js, datos)["html"]
    assert "WMI no responde" in html and "Lo de abajo es lo que sí se pudo leer." in html
    assert "No conectada" in html


@con_node
def test_sin_redes_virtuales_lo_explica(js):
    html = _pintar(js, {"networks": [], "checked": False})["html"]
    assert "Esta PC no tiene redes virtuales" in html


@con_node
def test_tailscale_que_no_contesta_no_se_sabe_y_no_es_desconectado(js):
    red = {"kind": "tailscale", "name": "Tailscale", "local_ip": None, "cidr": "100.64.0.0/10",
           "state": "No se pudo leer el estado de Tailscale", "connected": None, "peers": [],
           "note": "Tailscale está instalado pero no contestó a tiempo; vuelve a intentarlo en un momento."}
    html = _pintar(js, {"networks": [red]})["html"]
    assert "Sin respuesta" in html and '<span class="st unk"><i></i>No se sabe quién está en línea</span>' in html
    assert "<b>No se pudo leer el estado de Tailscale.</b>" in html


# --------------------------------------------------------------------------- #
# Aviso de la tarjeta "Red actual" y "Qué vio el último barrido"
# --------------------------------------------------------------------------- #
def _barrido(cidr, gw, **campos):
    base = {"cidr": cidr, "description": "", "local_ip": None, "gateway": gw, "direct": 64,
            "windows": 63, "doubtful": 0, "sendarp": 0, "total": 64, "gateway_seen": True,
            "others": 62, "npcap_blind": False, "complete": True, "not_asked": 0, "unanswered": 0,
            "failed": 0, "incomplete_reason": None, "incomplete_detail": None,
            "at": "2026-10-16T16:00:00+00:00", "notices": []}
    base.update(campos)
    return base


def _tarjeta(js, redes, cidr="192.168.0.0/24"):
    return js(f"""
        state.subnets = [{{ cidr: "{cidr}", gateway: "192.168.0.1", installed: true }}];
        __respuestas["GET /api/network/visibility"] = {{ body: {json.dumps({"networks": redes})} }};
        await loadVisibility();
        const el = __el("#nc-notice");
        return {{ hidden: el.hidden, html: el.innerHTML, clase: el.className }};
    """)


@con_node
def test_si_todo_va_bien_la_tarjeta_no_avisa(js):
    r = _tarjeta(js, [_barrido("192.168.0.0/24", "192.168.0.1")])
    assert r["hidden"] is True and r["html"] == ""


@con_node
def test_la_tarjeta_avisa_de_lo_mas_grave_y_cuenta_el_resto(js):
    avisos = [{"kind": "npcap_ciego", "text": "Npcap no recibió respuestas..."},
              {"kind": "incompleto", "text": "No dio tiempo a preguntar..."}]
    r = _tarjeta(js, [_barrido("192.168.0.0/24", "192.168.0.1", complete=False, notices=avisos)])
    assert r["hidden"] is False and "warn" in r["clase"]
    assert "Barrido a medias: no se dan bajas." in r["html"]
    assert 'data-go="que-vio"' in r["html"] and "y 1 aviso más" in r["html"]


@con_node
def test_los_equipos_que_no_se_pueden_ver_se_dicen_en_corto_en_la_tarjeta(js):
    """El texto entero de estos avisos ocupa cinco líneas: en la tarjeta sale una frase y «Ver por qué»."""
    for kind, tono, frase in (("otra_red_igual", "warn", "y esa no se mira."), ("recortada", "info", "una parte de esta red."),
                              ("varias_ip", "info", "tapados por un repetidor.")):
        r = _tarjeta(js, [_barrido("192.168.0.0/24", "192.168.0.1", notices=[
            {"kind": "npcap_ciego", "text": "x"}, {"kind": kind, "text": "TEXTO LARGO"}])])
        assert frase in r["html"] and "TEXTO LARGO" not in r["html"] and tono in r["clase"].split(), kind


@con_node
def test_de_un_router_al_que_no_se_le_pregunta_no_se_dice_que_no_contesto(js):
    r = js(f"""
        const fila = (mas) => qvRedHtml({{ ...{json.dumps(_barrido("10.0.5.0/24", "10.0.0.1", gateway_seen=False))}, ...mas }});
        return [fila({{ gateway_seen: null }}), fila({{}}), fila({{ gateway_seen: true }})];
    """)
    assert "no se sabe si contesta" in r[0] and "no contestó" not in r[0] and "no contestó" in r[1] and "</span> contestó" in r[2]


@con_node
def test_el_consejo_de_conectar_la_pc_a_dos_routers_sale_una_sola_vez(js):
    r = js(f"""
        state.view = "analisis";
        const una = {json.dumps(_barrido("192.168.0.0/24", "192.168.0.1"))}, dos = {{ ...una, cidr: "10.0.0.0/24" }};
        const vez = async (redes, hint, scope_line) => {{
          state.overview = {{ scope_line }}; __respuestas["GET /api/network/visibility"] = {{ body: {{ networks: redes, hint }} }};
          await loadVisibility(); return __el("#qv-body").innerHTML; }};
        return [await vez([una], "Consejo <b>", null), await vez([una], "Consejo <b>", "Hay otros 2 routers"),
                await vez([una, dos], "Se miran las dos", "Hay otros 2 routers"), await vez([una], null, null)];
    """)
    assert "Consejo &lt;b&gt;" in r[0], "sin más routers sabidos, se dice aquí"
    assert "qv-hint" not in r[1], "«Redes y routers» ya lo cuenta"
    assert "Se miran las dos" in r[2] and "qv-hint" not in r[3]


@con_node
def test_la_tarjeta_mira_la_red_de_esta_pc(js):
    otra = _barrido("10.0.0.0/24", "10.0.0.1", total=0, gateway_seen=False,
                    notices=[{"kind": "nadie", "text": "No contestó nadie..."}])
    r = _tarjeta(js, [otra, _barrido("192.168.0.0/24", "192.168.0.1")])
    assert r["hidden"] is True, "el aviso de otra red no sale en la tarjeta de esta"


@con_node
def test_que_vio_el_ultimo_barrido_cuenta_cada_metodo(js):
    r = js(f"""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = {{ body: {json.dumps({"networks": [
            _barrido("192.168.0.0/24", "192.168.0.1", description="Intel(R) Ethernet Connection")]})} }};
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert "Ethernet · 192.168.0.0/24" in r
    assert 'Router <span class="mono">192.168.0.1</span> contestó' in r
    assert "<dt>Captura directa (Npcap)</dt><dd>64</dd>" in r
    assert "<dt>Tabla de Windows, confirmados ahora</dt><dd>63</dd>" in r
    assert "Sin avisos: Npcap oyó al router y se preguntó a todas las direcciones." in r


@con_node
def test_que_vio_ensena_los_avisos_con_el_texto_del_servidor(js):
    texto = ("No contestó nadie, ni el router: el adaptador puede estar desconectado o la red "
             "no responde.")
    r = js(f"""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = {{ body: {json.dumps({"networks": [
            _barrido("172.16.0.0/24", "172.16.0.1", direct=0, windows=0, total=0, gateway_seen=False,
                     notices=[{"kind": "nadie", "text": texto}])]})} }};
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert texto in r and '<li class="crit">' in r
    assert "no contestó" in r and "Sin avisos" not in r


@con_node
def test_sin_avisos_no_presume_lo_que_no_paso(js):
    """Npcap no oyó al router pero no hay aviso (p. ej. otra versión del
    servidor): "Sin avisos." a secas, sin decir que Npcap oyó al router."""
    r = js(f"""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = {{ body: {json.dumps({"networks": [
            _barrido("192.168.0.0/24", "192.168.0.1", npcap_blind=True)]})} }};
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert "<span>Sin avisos.</span>" in r and "Npcap oyó al router" not in r


@con_node
def test_sin_barridos_todavia_lo_dice(js):
    r = js("""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = { body: { networks: [] } };
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert "Aún no hay ningún barrido terminado" in r


def test_el_aviso_lleva_a_la_explicacion_larga():
    assert 'kind === "que-vio"' in APP_JS and '$("#que-vio")' in APP_JS


# --------------------------------------------------------------------------- #
# Lo que encontró el revisor de la implementación (todo corregido)
# --------------------------------------------------------------------------- #
def _zerotier(n, cidr="10.144.0.0/16", ip="10.144.147.210", **extra):
    return _l2("zerotier", "ZeroTier", ip, cidr, peers=[
        {"ip": f"{cidr.split('.')[0]}.{cidr.split('.')[1]}.1.{i}", "mac": "02:00:00:00:00:01",
         "online": None, "state": "visto antes"} for i in range(n)], **extra)


@con_node
def test_abrir_un_grupo_no_fuerza_el_siguiente_repintado(js):
    """Repintar destruía el resumen con el foco del teclado."""
    r = js(f"""
        state.view = "analisis";
        state.virtual = {json.dumps({"networks": [_zerotier(20)]})};
        renderVirtual();
        vnRecordarAbierto("zerotier-10.144.0.0/16", true);
        return paint($("#vn-body"), vnBodyHtml(state.virtual, state.vnError));
    """)
    assert r is False


@con_node
def test_el_error_de_que_vio_no_manda_a_un_boton_que_no_lo_arregla(js):
    r = js("""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = { status: 500, body: { detail: "Error interno" } };
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert "Error interno" in r and "Se volverá a intentar tras el próximo escaneo." in r
    assert "Volver a leer" not in r


@con_node
def test_si_que_vio_falla_despues_se_dice_y_queda_lo_ultimo(js):
    r = js(f"""
        state.view = "analisis";
        __respuestas["GET /api/network/visibility"] = {{ body: {json.dumps({"networks": [
            _barrido("192.168.0.0/24", "192.168.0.1")]})} }};
        await loadVisibility();
        __respuestas["GET /api/network/visibility"] = {{ status: 500, body: {{ detail: "Error interno" }} }};
        await loadVisibility();
        return __el("#qv-body").innerHTML;
    """)
    assert "Error interno" in r and "Lo de abajo es lo último que se pudo leer." in r
    assert "<dt>Captura directa (Npcap)</dt><dd>64</dd>" in r


@con_node
def test_tras_cambiar_de_red_la_tarjeta_no_avisa_de_la_anterior(js):
    hotel = _barrido("10.10.0.0/24", "10.10.0.1", others=0,
                     notices=[{"kind": "solo_router", "text": "Solo contesta el router..."}])
    r = _tarjeta(js, [hotel], cidr="192.168.0.0/24")
    assert r["hidden"] is True


@con_node
def test_mientras_se_comprueba_no_se_lanza_otra_lectura(js):
    r = js(f"""
        state.view = "analisis";
        state.virtual = {json.dumps(EJEMPLO)};
        let durante = null;
        __respuestas["GET /api/network/virtual"] = (ruta) => {{
          loadVirtual("refresh");            // el usuario pulsa «Volver a leer»
          durante = {{ html: __el("#vn-body").innerHTML, leer: __el("#vn-refresh-btn").disabled }};
          return {{ body: {json.dumps(dict(EJEMPLO, checked=True))} }};
        }};
        await loadVirtual("check");
        return {{ rutas: __peticiones.map((p) => p.ruta), durante, leer: __el("#vn-refresh-btn").disabled }};
    """)
    assert r["rutas"] == ["/api/network/virtual?check=true"], "una sola petición"
    assert r["durante"]["leer"] is True and r["leer"] is False
    assert "Comprobando…" in r["durante"]["html"] and "Preguntando…" in r["durante"]["html"]


@con_node
def test_una_respuesta_vieja_no_pisa_a_la_nueva(js):
    r = js(f"""
        state.view = "analisis";
        state.virtual = {json.dumps(EJEMPLO)};
        state.vnTurno = 5; state.vnAplicado = 7;   // ya se aplicó una lectura posterior
        __respuestas["GET /api/network/virtual"] = {{ body: {json.dumps(REAL)} }};
        await loadVirtual();
        return state.virtual.networks.length;
    """)
    assert r == 3, "sigue la lectura nueva (EJEMPLO), no la vieja (REAL, 4 redes)"


@con_node
def test_cada_estado_de_tailscale_tiene_su_consejo(js):
    def pintar(backend, state_text):
        red = dict(REAL["networks"][0], backend=backend, state=state_text)
        return _pintar(js, {"networks": [red]})["html"]
    espera = pintar("NeedsMachineAuth", "Esta PC espera la aprobación del administrador de la red")
    assert ">En espera<" in espera and "Pide al administrador" in espera and "Conéctalo" not in espera
    sesion = pintar("NeedsLogin", "Sin iniciar sesión en Tailscale")
    assert ">Sin sesión<" in sesion and "Inicia sesión" in sesion
    conectando = pintar("Starting", "Conectando…")
    assert '<span class="tag">Conectando…</span>' in conectando and "Espera unos segundos" in conectando
    raro = pintar("Weird", "desconocido")
    assert ">Sin datos<" in raro and "Desconocido." in raro, "en mayúscula y con su punto"


@con_node
def test_con_mas_de_64_equipos_las_cuentas_cuadran(js):
    zt = _zerotier(100, checked=True, checked_count=64)
    r = _pintar(js, {"networks": [zt], "checked": True, "generated_at": "2026-10-16T16:00:00+00:00"})
    assert "se preguntó a 64 de 100 equipos" in r["meta"]
    assert "comprobados 64 de 100" in r["html"]


@con_node
def test_dos_redes_zerotier_no_se_mezclan(js):
    a = _zerotier(1, cidr="10.144.0.0/16")
    b = _zerotier(1, cidr="10.147.0.0/16", ip="10.147.20.5")
    for red in (a, b):
        red["peers"][0].update(online=True, state="activo ahora")
    html = _pintar(js, {"networks": [a, b]})["html"]
    assert 'id="vn-h-0"' in html and 'id="vn-h-1"' in html
    assert "en ZeroTier (10.144.0.0/16)" in html and "en ZeroTier (10.147.0.0/16)" in html


@con_node
def test_sin_redes_se_puede_volver_a_leer_desde_el_vacio(js):
    assert "data-vn-refresh" in _pintar(js, {"networks": []})["html"]


def test_el_servidor_manda_el_estado_crudo_de_tailscale():
    from agent.virtual_networks import VirtualNetworks
    svc = VirtualNetworks(subnets_provider=lambda: [], ifindex_provider=lambda: {},
                          neighbors_runner=lambda i: "",
                          tailscale_runner=lambda: json.dumps({"BackendState": "NeedsLogin"}))
    red = svc.status(force=True)["networks"][0]
    assert red["backend"] == "NeedsLogin" and red["connected"] is False
