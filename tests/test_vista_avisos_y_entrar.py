"""«Avisos en el móvil», «Para empezar» (con el primer día) y la página de entrar.

El panel se ejecuta de verdad en Node (arnés de test_revision_panel). El dibujo no se mide aquí: se comprueba
qué se cuenta en cada estado, qué petición sale al pulsar y que ninguna clave viaje si no se escribió.
"""
from __future__ import annotations

import json
import re
import subprocess

import pytest

from panel import INDEX, PANEL
from test_revision_panel import NODE, con_node, equipo, js  # noqa: F401

J = json.dumps
NADA = {"telegram": {"enabled": False, "chat_id": ""}, "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": ""},
        "email": {"enabled": False, "host": "", "port": "", "user": "", "from": "", "to": "", "tls": True}}
CANAL = "casa-7kq4-m2xw-93td"


def notif(falta=None, **vias):
    return {"enabled": True, "missing": falta or {}, "config": {k: {**v, **vias.get(k, {})} for k, v in NADA.items()}}


def abre(guardado, *, resultado=None, estado=200) -> str:
    """El panel en «Avisos en el móvil» con eso guardado. PUT devuelve lo guardado más lo que se le manda, sin claves."""
    return f"""
        __equipos([]); state.view = "avisos"; location.hostname = "localhost"; scrollTo = () => {{}};
        crypto = {{ getRandomValues: (a) => a.map((_, i) => i) }};
        let guardado = {J(guardado)};
        __respuestas["GET /api/notifications"] = () => ({{ body: guardado }});
        __respuestas["PUT /api/notifications"] = (_r, o) => {{
          const c = JSON.parse(o.body), g = guardado.config = JSON.parse(JSON.stringify(guardado.config));
          const pone = (via, campo, clave) => {{ if (clave in c) g[via][campo] = c[clave]; }};
          pone("ntfy", "enabled", "ntfy_enabled"); pone("ntfy", "server", "ntfy_server"); pone("ntfy", "topic", "ntfy_topic");
          pone("telegram", "enabled", "telegram_enabled"); pone("telegram", "chat_id", "telegram_chat_id");
          pone("email", "enabled", "smtp_enabled"); pone("email", "host", "smtp_host"); pone("email", "to", "smtp_to");
          return {{ body: guardado }};
        }};
        __respuestas["POST /api/notifications/test"] = {{ status: {estado}, body: {J(resultado or {})} }};
        await loadNotif();
        const boton = (hacer, mas) => acciones[hacer]({{ dataset: mas || {{}} }});
        const ve = () => [__el("#avi-pasos").innerHTML, __el("#avi-cuerpo").innerHTML, __el("#avi-pie").innerHTML];
        const salen = () => __peticiones.filter((p) => p.metodo !== "GET").map((p) => [p.metodo, p.ruta, p.cuerpo]);
    """


def prueba(via="ntfy", ok=True, detalle="HTTP 200", motivo=None, demas=()):
    r = {"backend": via, "ok": ok, "detail": detalle, "attempts": 1, **({"reason": motivo} if motivo else {})}
    return {"results": [r, *demas], "tried_at": "2026-12-22T19:34:00", "sent_at": None}


azules = lambda html: html.count("btn-primary")  # noqa: E731


# --- El código QR lo lee un lector que no comparte nada con quien lo dibuja -- #
CORRECCION_M = {1: (10, [16]), 2: (16, [28]), 3: (26, [44]), 4: (18, [32, 32]), 5: (24, [43, 43]), 6: (16, [27] * 4), 7: (18, [31] * 4),
                8: (22, [38, 38, 39, 39]), 9: (22, [36, 36, 36, 37, 37]), 10: (26, [43] * 4 + [44])}
CRUCES = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
MASCARAS = [lambda f, c: (f + c) % 2 == 0, lambda f, c: f % 2 == 0, lambda f, c: c % 3 == 0, lambda f, c: (f + c) % 3 == 0,
            lambda f, c: (f // 2 + c // 3) % 2 == 0, lambda f, c: (f * c) % 2 + (f * c) % 3 == 0,
            lambda f, c: ((f * c) % 2 + (f * c) % 3) % 2 == 0, lambda f, c: ((f + c) % 2 + (f * c) % 3) % 2 == 0]


def leer_qr(m) -> str:
    n = len(m)
    v = (n - 17) // 4
    assert n == 17 + 4 * v and all(len(f) == n for f in m)
    # Formato: nivel y máscara, con su BCH; las dos copias dicen lo mismo.
    uno = [m[8][c] for c in (0, 1, 2, 3, 4, 5, 7, 8)] + [m[f][8] for f in (7, 5, 4, 3, 2, 1, 0)]
    dos = [m[n - 1 - i][8] for i in range(7)] + [m[8][n - 8 + i] for i in range(8)]
    assert uno == dos and m[n - 8][8] == 1
    formato = int("".join(map(str, uno)), 2) ^ 0b101010000010010
    resto = formato
    for i in range(14, 9, -1):
        if resto >> i & 1:
            resto ^= 0b10100110111 << (i - 10)
    assert resto == 0 and formato >> 13 == 0, "corrección M"
    mascara = MASCARAS[formato >> 10 & 7]
    fijo = [[f == 6 or c == 6 or (f < 9 and c < 9) or (f < 9 and c >= n - 8) or (f >= n - 8 and c < 9) for c in range(n)] for f in range(n)]
    for a in CRUCES[v]:
        for b in CRUCES[v]:
            if (a, b) not in ((6, 6), (6, n - 7), (n - 7, 6)):
                for f in range(a - 2, a + 3):
                    for c in range(b - 2, b + 3):
                        fijo[f][c] = True
    if v >= 7:
        for i in range(6):
            for k in range(n - 11, n - 8):
                fijo[i][k] = fijo[k][i] = True
    bits, sube = [], True
    for der in [c for c in range(n - 1, 6, -2)] + [5, 3, 1]:
        for f in (range(n - 1, -1, -1) if sube else range(n)):
            bits += [m[f][c] ^ mascara(f, c) for c in (der, der - 1) if not fijo[f][c]]
        sube = not sube
    ec, datos = CORRECCION_M[v]
    total = sum(datos) + ec * len(datos)
    codigos = [int("".join(map(str, bits[i * 8:i * 8 + 8])), 2) for i in range(total)]
    bloques, pos = [[] for _ in datos], 0
    for largo in (datos, [d + ec for d in datos]):
        while any(len(b) < x for b, x in zip(bloques, largo)):
            for b, x in zip(bloques, largo):
                if len(b) < x and len(b) == min(len(q) for q, y in zip(bloques, largo) if len(q) < y):
                    b.append(codigos[pos])
                    pos += 1
    assert pos == total
    potencia = [1]
    for _ in range(254):
        x = potencia[-1] << 1
        potencia.append(x ^ 0x11D if x > 255 else x)
    log = {x: i for i, x in enumerate(potencia)}
    for b in bloques:                                   # síndromes de Reed-Solomon: todos cero o está mal corregido
        for i in range(ec):
            s = 0
            for x in b:
                s = (potencia[(log[s] + i) % 255] if s else 0) ^ x
            assert s == 0
    todo = "".join(f"{x:08b}" for b, d in zip(bloques, datos) for x in b[:d])
    assert todo[:4] == "0100"
    ancho = 8 if v < 10 else 16
    largo = int(todo[4:4 + ancho], 2)
    return bytes(int(todo[4 + ancho + 8 * i:12 + ancho + 8 * i], 2) for i in range(largo)).decode("ascii")


@con_node
def test_el_codigo_qr_se_puede_leer_y_lleva_el_canal(js):  # noqa: F811
    textos = [f"ntfy://ntfy.sh/{CANAL}"] + ["ntfy://servidor.ejemplo.com:8080/" + "ab3-" * k + "?secure=false" for k in (0, 2, 6, 10, 16, 22, 28, 34, 40)]
    r = js(f"return {J(textos)}.map(aviQr);")
    assert [leer_qr(m) for m in r] == textos
    assert len({len(m) for m in r}) >= 7, "se prueban varios tamaños"


@con_node
def test_lo_que_no_cabe_en_un_codigo_se_dice_a_mano(js):  # noqa: F811
    r = js("""return [aviQr("ntfy://x/" + "a".repeat(300)), aviQr("ntfy://x/ñ"), aviEnlace("https://ntfy.sh/", "c"), aviEnlace("http://192.168.1.5:80", "c"),
        aviEnlace("https://casa.ejemplo.com/ntfy", "c"), aviEnlace("https://ntfy.sh", "")];""")
    assert r == [None, None, "ntfy://ntfy.sh/c", "ntfy://192.168.1.5:80/c?secure=false", "", ""]


# --- 1 y 2: por dónde, y conectar -------------------------------------------- #
@con_node
def test_elegir_ntfy_guarda_un_canal_dificil_de_adivinar_sin_encenderlo(js):  # noqa: F811
    r = js(abre(notif()) + """
        const antes = ve(); await boton("avi-usar", { via: "ntfy" });
        return { antes, ahora: ve(), salen: salen(), canal: aviCanal() };
    """)
    assert "Usar ntfy" in r["antes"][1] and "Usar Telegram" in r["antes"][1] and "Usar correo" in r["antes"][1]
    assert re.fullmatch(r"casa-[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}", r["canal"])
    assert r["salen"] == [["PUT", "/api/notifications", {"ntfy_server": "https://ntfy.sh", "ntfy_topic": r["canal"]}]], "todavía no avisa a nadie"
    assert r["canal"] in r["ahora"][1] and 'role="img" aria-label="Código para conectar' in r["ahora"][1]
    assert "Enviar la prueba" in r["ahora"][2] and [azules("".join(x)) for x in (r["antes"], r["ahora"])] == [1, 1]


@con_node
def test_el_canal_que_ya_habia_no_se_cambia_al_volver_a_entrar(js):  # noqa: F811
    r = js(abre(notif(ntfy={"topic": CANAL})) + 'await boton("avi-usar", { via: "ntfy" }); return { salen: salen(), canal: aviCanal() };')
    assert r == {"salen": [], "canal": CANAL}, "los móviles ya conectados dejarían de recibir"


@con_node
def test_un_nombre_de_canal_con_html_sale_escapado(js):  # noqa: F811
    malo = 'casa"><b>x</b>'
    r = js(abre(notif(ntfy={"topic": malo, "enabled": True}, email={"to": "<b>ana</b>@ejemplo.com", "host": "h", "enabled": True})) + """
        const todo = []; for (const via of ["ntfy", "email"]) for (const paso of [1, 2, 3]) for (const fase of paso === 3 ? ["lista", "pregunta", "no", "si"] : [""]) {
          aviMover({ via, paso, fase, prueba: { at: "2026-12-22T19:34:00", motivo: "" } }); todo.push(ve().join("")); }
        return todo.join("");
    """)
    assert "<b>x</b>" not in r and "<b>ana</b>" not in r
    assert "&lt;b&gt;x&lt;/b&gt;" in r and "&lt;b&gt;ana&lt;/b&gt;" in r


@con_node
@pytest.mark.parametrize("campos, dice", [
    ({}, "Falta el código del bot"), ({"avi-token": "hola"}, "no parece el código del bot"),
    ({"avi-token": "123456:" + "a" * 30}, "Falta el número de tu chat"), ({"avi-token": "123456:" + "a" * 30, "avi-chat": "Ana"}, "solo cifras"),
])
def test_telegram_dice_que_falta_y_no_manda_nada(js, campos, dice):  # noqa: F811
    r = js(abre(notif()) + f"""
        await boton("avi-usar", {{ via: "telegram" }});
        Object.entries({J(campos)}).forEach(([k, v]) => {{ __el("#" + k).value = v; }});
        await boton("avi-probar"); return {{ salen: salen(), dice: __el("#avi-fallo").textContent, oculto: __el("#avi-fallo").hidden, paso: avi.paso }};
    """)
    assert r["salen"] == [] and dice in r["dice"] and r["oculto"] is False and r["paso"] == 2


@con_node
def test_la_clave_escrita_viaja_una_vez_y_despues_solo_se_dice_que_esta(js):  # noqa: F811
    clave = "123456:" + "a" * 30
    r = js(abre(notif(), resultado=prueba("telegram")) + f"""
        await boton("avi-usar", {{ via: "telegram" }});
        const antes = ve()[1];
        __el("#avi-token").value = {J(clave)}; __el("#avi-chat").value = "-100123";
        await boton("avi-probar"); const una = salen();
        await boton("avi-ir", {{ paso: "2" }}); const luego = ve()[1];
        __el("#avi-token").value = ""; await boton("avi-probar");
        return {{ antes, luego, una, dos: salen().slice(una.length), borrador: JSON.stringify([avi, state.notif]) }};
    """)
    assert "Ya está puesto" not in r["antes"] and "Si ya se guardó" not in r["antes"], "de esta vía no había nada"
    assert r["una"] == [["PUT", "/api/notifications", {"telegram_enabled": True, "telegram_chat_id": "-100123", "telegram_token": clave}],
                        ["POST", "/api/notifications/test", None]]
    assert "Ya está puesto. No se enseña." in r["luego"] and 'id="avi-token-caja" hidden' in r["luego"]
    assert clave not in r["luego"] and clave not in r["borrador"]
    assert r["dos"][0][2] == {"telegram_enabled": True, "telegram_chat_id": "-100123"}, "la guardada no se manda de vuelta"


@con_node
@pytest.mark.parametrize("hay, sale", [(True, "Ya está puesto. No se enseña."), (False, 'id="avi-pass-caja"><label')])
def test_si_el_servidor_dice_si_hay_contrasena_no_se_adivina(js, hay, sale):  # noqa: F811
    guardado = {**notif(email={"host": "smtp.ejemplo.com", "to": "ana@ejemplo.com"}), "saved": {"telegram": False, "email": hay}}
    html = js(abre(guardado, resultado=prueba("email")) + 'await boton("avi-usar", { via: "email" }); return ve()[1];')
    assert sale in html and "Si ya se guardó antes" not in html
    assert ("Ya está puesto" in html) is hay


@con_node
def test_si_no_se_sabe_si_hay_contrasena_se_dice_y_no_se_exige(js):  # noqa: F811
    guardado = notif(email={"host": "smtp.ejemplo.com", "to": "ana@ejemplo.com", "port": "465", "tls": False, "user": "ana"})
    r = js(abre(guardado, resultado=prueba("email")) + """
        await boton("avi-usar", { via: "email" }); const html = ve()[1];
        const pon = { host: "smtp.ejemplo.com", to: "ana@ejemplo.com", port: "465", user: "", from: "", pass: "" };
        Object.entries(pon).forEach(([k, v]) => { __el("#avi-" + k).value = v; }); __el("#avi-tls").checked = false;
        await boton("avi-probar"); return { html, sale: salen()[0][2] };
    """)
    assert "Si ya se guardó antes" in r["html"] and "Ya está puesto" not in r["html"]
    assert 'value="465"' in r["html"] and 'id="avi-tls" /' in r["html"], "lo guardado sale puesto"
    # Lo que se vació se borra; la contraseña, que no se escribió, ni se nombra.
    assert r["sale"] == {"smtp_enabled": True, "smtp_host": "smtp.ejemplo.com", "smtp_to": "ana@ejemplo.com", "smtp_user": "", "smtp_port": "465", "smtp_tls": False}


@con_node
def test_cada_campo_que_se_lee_esta_pintado_en_su_formulario(js):  # noqa: F811
    leidos = set(re.findall(r'aviLee\("([\w-]+)"\)', (PANEL / "vistas" / "avisos.js").read_text(encoding="utf-8")))
    assert {"avi-canal", "avi-token", "avi-host"} <= leidos and len(leidos) == 10
    html = js(abre(notif(ntfy={"topic": CANAL})) + """
        const todo = []; for (const via of ["ntfy", "telegram", "email"]) { aviMover({ via, paso: 2, fase: "" }); todo.push(ve()[1]); } return todo.join("");
    """)
    assert leidos <= set(re.findall(r'<input[^>]*\bid="([\w-]+)"', html))


@con_node
def test_poner_otro_nombre_de_canal_lo_guarda_o_dice_que_le_sobra(js):  # noqa: F811
    r = js(abre(notif(ntfy={"topic": CANAL})) + """
        await boton("avi-usar", { via: "ntfy" }); const pon = (canal, servidor) => { __el("#avi-canal").value = canal; __el("#avi-servidor").value = servidor; };
        const dice = () => __el("#avi-fallo").textContent, d = [];
        pon("mi casa", ""); await aviGuardarCanal(); d.push(dice()); pon("mi-casa", "ntfy.sh"); await aviGuardarCanal(); d.push(dice());
        const nada = salen().length; pon("mi-casa", "https://ntfy.ejemplo.com/"); await aviGuardarCanal(); return { d, nada, sale: salen(), canal: aviCanal() };
    """)
    assert "solo letras, números y guiones" in r["d"][0] and "empieza por https://" in r["d"][1] and r["nada"] == 0
    assert r["sale"] == [["PUT", "/api/notifications", {"ntfy_topic": "mi-casa", "ntfy_server": "https://ntfy.ejemplo.com"}]] and r["canal"] == "mi-casa"


# --- 3: la prueba ------------------------------------------------------------ #
@con_node
def test_enviar_enciende_la_via_prueba_y_pregunta_si_llego(js):  # noqa: F811
    r = js(abre(notif(ntfy={"topic": CANAL}), resultado=prueba()) + """
        await boton("avi-usar", { via: "ntfy" });
        const va = boton("avi-probar"); await 0; await 0; await 0; await 0; await 0; await 0; await 0; await 0; await 0; await 0;
        const durante = [avi.fase, ve()[1], ve()[2]]; await va;
        const pregunta = ve(), voz = __el("#voz").textContent; boton("avi-no-llego"); const no = ve();
        await boton("avi-probar"); boton("avi-llego"); return { durante, pregunta, voz, no, si: ve(), salen: salen() };
    """)
    encender = ["PUT", "/api/notifications", {"ntfy_enabled": True, "ntfy_server": "https://ntfy.sh", "ntfy_topic": CANAL}]
    assert r["salen"] == [encender, ["POST", "/api/notifications/test", None], ["POST", "/api/notifications/test", None]]
    assert r["durante"][0] == "enviando" and "Enviando la prueba" in r["durante"][1]
    assert azules(r["durante"][1] + r["durante"][2]) == 0, "mientras va no se puede enviar otra"
    assert "¿Te llegó?" in r["pregunta"][1] and "Desde aquí no se ve" in r["pregunta"][1] and "¿Te llegó?" in r["voz"]
    assert "No llegó al móvil" in r["no"][1] and "Se pierde aquí" in r["no"][1] and CANAL in r["no"][1] and "Qué mirar en el móvil" in r["no"][1]
    assert "Tu móvil ya recibe los avisos" in r["si"][1] and "Terminar" in r["si"][1]
    assert [azules("".join(r[k])) for k in ("pregunta", "no", "si")] == [1, 1, 1]


@con_node
@pytest.mark.parametrize("via, resultado, estado, fase, dice", [
    ("ntfy", prueba(ok=False, detalle="ConnectionError", motivo="No se pudo conectar con el servicio."), 200, "nosale", "La prueba no salió de esta PC"),
    ("telegram", prueba("telegram", False, "HTTP 401", "El token del bot no es válido.", [{"backend": "ntfy", "ok": True, "detail": "HTTP 200"}]), 200, "rechazada", "Telegram no aceptó la prueba"),
    ("email", prueba("email", False, "535 Authentication failed", "El servidor no aceptó la contraseña."), 200, "rechazada", "El correo no aceptó la prueba"),
    ("ntfy", {"detail": "Error interno."}, 500, "nosale", "Error interno."),
])
def test_cada_fallo_dice_donde_se_quedo_la_prueba(js, via, resultado, estado, fase, dice):  # noqa: F811
    guardado = notif(ntfy={"enabled": True, "topic": CANAL}, telegram={"enabled": True, "chat_id": "9"}, email={"enabled": True, "host": "h", "to": "ana@ejemplo.com"})
    r = js(abre(guardado, resultado=resultado, estado=estado) + f"""
        aviMover({{ via: {J(via)}, paso: 3, fase: "lista" }}); await boton("avi-probar"); return {{ fase: avi.fase, html: ve()[1], pie: ve()[2] }};
    """)
    assert r["fase"] == fase and dice in r["html"] and azules(r["html"] + r["pie"]) == 1
    assert ("También salió por ntfy: la recibió." in r["html"]) is (via == "telegram")
    assert ("Revisar los datos" in r["html"]) is (fase == "rechazada")
    assert "Te llegó" not in r["html"], "sin haber salido no se pregunta"


@con_node
def test_el_aviso_se_mueve_al_salir_y_al_llegar_no_al_abrir(js):  # noqa: F811
    r = js("const va = []; aviMovimiento = (antes) => { va.push([antes, avi.fase]); };" + abre(notif(ntfy={"enabled": True, "topic": CANAL}), resultado=prueba()) + """
        const alAbrir = va.length; await boton("avi-probar"); boton("avi-llego"); return [alAbrir, va];
    """)
    assert r == [0, [["", "enviando"], ["enviando", "pregunta"], ["pregunta", "si"]]]


@con_node
def test_sin_respuesta_de_la_app_no_se_dice_que_fallo(js):  # noqa: F811
    r = js(abre(notif(ntfy={"enabled": True, "topic": CANAL})) + """
        const suya = fetch; fetch = async (ruta, o) => { if (o && o.method === "POST") throw new TypeError("Failed to fetch"); return suya(ruta, o); };
        await boton("avi-probar"); return [avi.fase, ve()[1]];
    """)
    assert r[0] == "sinrespuesta" and "No se sabe si salió la prueba" in r[1] and "Failed to fetch" not in r[1]


@con_node
def test_si_no_se_puede_leer_se_ofrece_volver_a_probar_y_no_se_ofrece_nada_mas(js):  # noqa: F811
    r = js("""
        __equipos([]); state.view = "avisos"; __respuestas["GET /api/notifications"] = { status: 500, body: { detail: "Error interno." } };
        aviPintar(); const leyendo = __el("#avi-cuerpo").innerHTML; await loadNotif(); const mal = __el("#avi-cuerpo").innerHTML;
        __respuestas["GET /api/notifications"] = { body: %s }; await acciones["avi-leer"]({}); return { leyendo, mal, bien: __el("#avi-cuerpo").innerHTML };
    """ % J(notif()))
    assert "Leyendo cómo están tus avisos" in r["leyendo"]
    assert "No se pudo leer" in r["mal"] and 'data-hacer="avi-leer"' in r["mal"] and "Usar ntfy" not in r["mal"]
    assert "Usar ntfy" in r["bien"]


@con_node
def test_un_fallo_posterior_no_borra_el_paso_en_el_que_se_va(js):  # noqa: F811
    r = js(abre(notif(ntfy={"topic": CANAL})) + """
        await boton("avi-usar", { via: "ntfy" }); const antes = ve();
        __respuestas["GET /api/notifications"] = { status: 500, body: { detail: "x" } }; await loadNotif(); return [antes, ve()];
    """)
    assert r[0] == r[1]


@con_node
def test_si_no_se_guarda_no_se_prueba(js):  # noqa: F811
    r = js(abre(notif(ntfy={"topic": CANAL})) + """
        await boton("avi-usar", { via: "ntfy" }); __respuestas["PUT /api/notifications"] = { status: 503, body: { detail: "La base está ocupada." } };
        await boton("avi-probar"); return { salen: salen().map((x) => x[0]), dice: __el("#avi-fallo").textContent, paso: avi.paso };
    """)
    assert r == {"salen": ["PUT"], "dice": "No se pudo guardar. La base está ocupada.", "paso": 2}


async def test_el_servidor_entiende_lo_que_manda_el_asistente_y_no_devuelve_la_clave(client):
    r = await client.put("/api/notifications", json={"ntfy_server": "https://ntfy.sh", "ntfy_topic": CANAL})
    assert r.status_code == 200 and r.json()["config"]["ntfy"] == {"enabled": False, "server": "https://ntfy.sh", "topic": CANAL}
    clave = "123456:" + "a" * 30
    r = await client.put("/api/notifications", json={"telegram_enabled": True, "telegram_chat_id": "-100123", "telegram_token": clave})
    assert r.status_code == 200 and r.json()["config"]["telegram"]["enabled"] is True and clave not in r.text
    r = await client.put("/api/notifications", json={"telegram_enabled": True, "telegram_chat_id": "-100123"})
    assert not r.json().get("missing", {}).get("telegram"), "sin mandarla de vuelta, sigue puesta"


# --- «Para empezar» ----------------------------------------------------------- #
def casa(n=3, total=5, vigilados=0, avisos=False, **mas):
    ds = [equipo(1, is_self=True, trust="mio", needs_review=False, display_name="PC sala")]
    ds += [equipo(k + 2, needs_review=k >= n, trust="casa" if k < n else None, is_watched=k < vigilados) for k in range(total)]
    return {"equipos": ds, "notif": notif(ntfy={"enabled": avisos, "topic": CANAL if avisos else ""}), **mas}


def portada(c, extra="") -> str:
    return f"""
        const guarda = {{}}; localStorage = {{ getItem: (k) => (k in guarda ? guarda[k] : null), setItem: (k, v) => {{ guarda[k] = v; }}, removeItem: (k) => {{ delete guarda[k]; }} }};
        state.view = "resumen"; location.hostname = "localhost"; state.alerts = {J(c.get("alertas", []))};
        __respuestas["GET /api/notifications"] = {{ body: {J(c["notif"])} }};
        state.internet = {J({"enabled": True, "status": c.get("internet", "ok"), "title": "Internet", "measured_at": "2026-12-22T10:00:00+00:00", "router": {}, "internet": {}, "dns": {}})};
        const caja = __el("#empezar"), vista = __el("#view-resumen"), pinta = () => renderOverview();
        const lee = () => ({{ oculta: caja.hidden, html: caja.innerHTML, solo: vista.classList.contains("emp-solo"), urge: vista.classList.contains("emp-urge"), guarda: {{ ...guarda }} }});
        const pasos = () => [...caja.innerHTML.matchAll(/<li class="(hecho|actual|falta)" data-paso/g)].map((x) => x[1]);
        {extra}
        __equipos({J(c["equipos"])}); await loadNotif(); pinta();
    """


@con_node
@pytest.mark.parametrize("c, pasos, dice, boton", [
    (casa(0), ["actual", "falta", "falta"], ["0</span> de 5", "Faltan 5 por decir si son tuyos", "además de esta PC"], "Empezar a revisar"),
    (casa(3), ["actual", "falta", "falta"], ["3</span> de 5", "Faltan 2 por decir si son tuyos"], "Seguir revisando"),
    (casa(4), ["actual", "falta", "falta"], ["4</span> de 5", "Falta 1 por decir si es tuyo"], "Seguir revisando"),
    (casa(5), ["hecho", "actual", "falta"], ["Ya revisaste los 5 equipos"], "Elegir equipos"),
    (casa(5, vigilados=4), ["hecho", "hecho", "actual"], ["Vigilas 4 equipos."], "Poner avisos"),
    (casa(2, avisos=True), ["actual", "falta", "hecho"], ["Salen por ntfy."], "Seguir revisando"),
])
def test_cada_paso_se_tacha_con_lo_que_hay(js, c, pasos, dice, boton):  # noqa: F811
    r = js(portada(c) + "return { ...lee(), pasos: pasos() };")
    assert r["oculta"] is False and r["pasos"] == pasos and r["solo"] is True
    for d in dice:
        assert d in r["html"], d
    assert re.findall(r'btn-primary" [^>]*>([^<]+)', r["html"]) == [boton], "un solo botón azul, el del paso que toca"
    assert r["guarda"] == {}, "lo hecho no se apunta: se mira"


@con_node
def test_sin_saberlo_no_se_saca_ni_se_da_por_pendiente(js):  # noqa: F811
    c = casa(3)
    r = js(portada(c, "pinta(); globalThis.antes = lee();") + "const con = lee(); return { antes, con };")
    assert r["antes"]["oculta"] is True, "sin leer equipos y avisos, no hay pasos que enseñar"
    r = js(portada(c, '__respuestas["GET /api/notifications"] = { status: 500, body: { detail: "x" } };').replace(
        J(c["notif"]), "null") + "return { ...lee(), pasos: pasos() };")
    assert "No se pudo leer si ya los tienes puestos." in r["html"] and r["pasos"][2] == "falta"


@con_node
def test_un_fallo_al_releer_no_borra_lo_que_ya_se_veia(js):  # noqa: F811
    r = js(portada(casa(3)) + 'const a = lee(); state.carga = "fallo"; pinta(); return [a, lee()];')
    assert r[0] == r[1] and r[0]["oculta"] is False


@con_node
def test_terminarlo_lo_ensena_tachado_una_vez_y_no_vuelve_por_un_equipo_nuevo(js):  # noqa: F811
    lleno, nuevo = casa(5, vigilados=1, avisos=True), casa(5, 6, vigilados=1, avisos=True)
    r = js(portada(casa(4, vigilados=1, avisos=True)) + f"""
        const antes = pasos(); __equipos({J(lleno["equipos"])}); pinta(); const fin = {{ ...lee(), pasos: pasos() }}, voz = __el("#voz").textContent;
        acciones["emp-quitar"](); const fuera = lee(); __equipos({J(nuevo["equipos"])}); pinta(); return {{ antes, fin, voz, fuera, luego: lee() }};
    """)
    assert r["antes"] == ["actual", "hecho", "hecho"] and r["fin"]["pasos"] == ["hecho"] * 3
    assert "Los tres pasos están hechos" in r["fin"]["html"] and "Cerrar" in r["fin"]["html"] and azules(r["fin"]["html"]) == 0
    assert "están hechos" in r["voz"] and r["fin"]["guarda"] == {"acl-empezar": "hecho"}
    assert r["fuera"]["oculta"] is True and r["luego"]["oculta"] is True and r["luego"]["solo"] is False


@con_node
def test_con_todo_hecho_de_antes_no_sale(js):  # noqa: F811
    r = js(portada(casa(5, vigilados=1, avisos=True)) + "return lee();")
    assert r["oculta"] is True and r["solo"] is False


@con_node
def test_se_puede_quitar_y_volver_a_poner(js):  # noqa: F811
    r = js(portada(casa(3)) + """
        acciones["emp-quitar"](); const fuera = lee(); pinta(); const sigue = lee(); acciones["emp-volver"](); const vuelta = lee();
        acciones["emp-quitar"](); emp.deshacer = false; pinta(); return { fuera, sigue, vuelta, luego: lee(), vuelve: empPendiente() };
    """)
    assert "se quitó de aquí" in r["fuera"]["html"] and 'data-hacer="emp-volver"' in r["fuera"]["html"] and r["fuera"]["solo"] is False
    assert r["sigue"] == r["fuera"] and r["fuera"]["guarda"] == {"acl-empezar": "quitado"}
    assert "Di cuáles son tuyos" in r["vuelta"]["html"] and r["vuelta"]["guarda"] == {}
    assert r["luego"]["oculta"] is True and r["vuelve"] is False


@con_node
def test_lo_que_urge_va_antes_y_se_queda_con_el_boton_azul(js):  # noqa: F811
    c = casa(3)
    c["equipos"][2]["trust"] = "desconocido"
    r = js(portada(c) + "return lee();")
    assert r["urge"] is True and r["solo"] is False and azules(r["html"]) == 0
    r = js(portada(casa(3, internet="router")) + "return lee();")
    assert r["solo"] is True and azules(r["html"]) == 0, "con internet cortado, el botón azul es el de internet"


@con_node
def test_las_cuentas_son_como_mucho_catorce_y_en_proporcion(js):  # noqa: F811
    cuentas = lambda h: (h.count('<span class="ya'), len(re.findall(r'<span class="(?:ya)?(?: q)?"><svg', h)))  # noqa: E731
    for n, total, van in ((0, 41, 0), (1, 41, 1), (9, 41, 3), (40, 41, 13), (41, 41, 14), (3, 5, 3)):
        r = js(portada(casa(n, total)) + "return caja.innerHTML;")
        assert cuentas(r) == (van, min(total, 14)), (n, total)
        assert f'aria-label="{n} de {total} equipos revisados"' in r


@con_node
def test_la_prueba_que_no_llego_no_se_da_por_hecha(js):  # noqa: F811
    r = js(portada(casa(5, vigilados=1, avisos=True), 'avi.fase = "no";') + 'const no = [pasos(), caja.innerHTML, empPendiente()]; avi.fase = ""; pinta(); return [no, pasos()];')
    assert r[0][0][2] == "actual" and "La última prueba no llegó al móvil." in r[0][1] and r[0][2] is True
    assert r[1] == ["hecho"] * 3


@con_node
def test_el_primer_dia_dice_desde_cuando_se_mira(js):  # noqa: F811
    r = js(portada(casa(3), 'portada.hoy = { label: "hoy", lines: [], first_look: "2026-12-22T19:20:00" };') + """
        const uno = [__el("#emp-hoy").textContent, __el("#emp-hoy").hidden, __el("#activity").hidden, __el("#emp-act").hidden, __el("#emp-act").innerHTML];
        state.overview = { self_device_ids: [1], activity: [{ event_type: "connected", device_id: 2, name: "Ana", timestamp: "2026-12-22T19:30:00" }] }; pinta();
        const dos = [__el("#activity").hidden, __el("#emp-act").hidden]; portada.hoy = { label: "hoy", lines: [], first_look: null }; pinta();
        return { uno, dos, tres: [__el("#emp-hoy").hidden, __el("#activity").hidden, __el("#emp-act").hidden] };
    """)
    assert r["uno"][0] == "Hoy se empezó a mirar a las 19:20; el primer día entero será mañana." and r["uno"][1:4] == [False, True, False]
    assert "La app empezó a mirar la red" in r["uno"][4] and "19:20" in r["uno"][4]
    assert r["dos"] == [False, True], "con actividad de verdad, la de verdad"
    assert r["tres"] == [True, False, True]


# --- Entrar -------------------------------------------------------------------- #
LOGIN_JS, LOGIN = (PANEL / "login.js").read_text(encoding="utf-8"), (PANEL / "login.html").read_text(encoding="utf-8")
ENTRADA = r"""
const nodos = {};
const nodo = (id) => nodos[id] || (nodos[id] = { id, hidden: INICIO.includes(id), textContent: "", value: "", className: "", disabled: false, type: "", attrs: {}, oye: {},
  setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }, removeAttribute(k) { delete this.attrs[k]; },
  addEventListener(t, f) { this.oye[t] = f; }, focus() { document.activeElement = id; }, select() {} });
INICIO.forEach(nodo);
const raiz = nodo("html"), localStorage = { getItem: (k) => { if (TEMA === "roto") throw new Error("sin almacenamiento"); return k === "acl-theme" ? TEMA : null; } };
const document = { getElementById: nodo, activeElement: null, documentElement: raiz }, location = { protocol: "http:", port: "8787", href: "", reload() { this.recargo = true; } }, peticiones = [];
const fetch = async (ruta, o) => { peticiones.push([ruta, o ? JSON.parse(o.body) : null]); const r = RESPUESTAS[ruta]; if (!r) throw new TypeError("Failed to fetch");
  return { ok: r[0] < 300, status: r[0], json: async () => r[1], headers: { get: (k) => (r[2] || {})[k] || null } }; };
"""


@pytest.fixture
def entra(tmp_path):
    def ejecutar(respuestas, caso="", local=True, tema=None):
        ocultos = re.findall(r'id="([\w-]+)"[^>]*\shidden>', LOGIN)
        assert "olvido" in ocultos and "falta" in ocultos
        guion = tmp_path / "entrada.cjs"
        guion.write_text(f"(async () => {{ const INICIO = {J(ocultos)}, RESPUESTAS = {J(respuestas)}, TEMA = {J(tema)};\n{ENTRADA}\n{LOGIN_JS}\n"
                         "const espera = () => new Promise((r) => setImmediate(r)); await espera(); await espera(); await espera();\n"
                         "const pulsa = async () => { await $('form').oye.submit({ preventDefault() {} }); };\n"
                         f"{caso}\nconst t = (id) => nodo(id).textContent;\n"
                         "process.stdout.write(JSON.stringify({ msg: t('msg'), sub: t('mode-sub'), boton: t('submit'), url: t('falta-url'), nota: t('note'), href: location.href, foco: document.activeElement, peticiones, tema: raiz.attrs['data-theme'] || null,\n"
                         "  ocultos: Object.values(nodos).filter((n) => n.hidden).map((n) => n.id).sort(), mal: Object.values(nodos).filter((n) => n.attrs['aria-invalid']).map((n) => n.id), quieto: nodo('submit').disabled, abierto: nodo('olvide').attrs['aria-expanded'] }));\n"
                         "})().catch((e) => { console.error(e); process.exit(1); });", encoding="utf-8")
        p = subprocess.run([NODE, str(guion)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)
    return ejecutar


def hay(configurada=True, local=True, dentro=False):
    return {"/api/auth/status": [200, {"configured": configurada, "authenticated": dentro, "local_client": local}]}


ESCRIBE = '$("username").value = " ana "; $("password").value = "clave-inventada"; $("submit").textContent = "Entrar"; await pulsa();'


@con_node
def test_entrar_manda_el_usuario_y_va_al_panel(entra):
    r = entra({**hay(), "/api/auth/login": [200, {}]}, ESCRIBE)
    assert r["peticiones"][1] == ["/api/auth/login", {"username": "ana", "password": "clave-inventada"}] and r["href"] == "/"
    assert entra(hay(dentro=True))["href"] == "/", "con la sesión abierta no se pide nada"


@con_node
def test_el_fallo_no_dice_si_fue_el_usuario_o_la_contrasena(entra):
    dichos = set()
    for detalle in ("Usuario o contraseña incorrectos.", "No existe ese usuario", {"message": "Contraseña incorrecta"}):
        r = entra({**hay(), "/api/auth/login": [401, {"detail": detalle}]}, ESCRIBE)
        dichos.add(r["msg"])
        assert r["mal"] == [] and r["quieto"] is False and r["boton"] == "Entrar" and r["href"] == ""
    assert dichos == {"El usuario o la contraseña no son correctos."}


@con_node
def test_cuando_hay_que_esperar_se_dice_hasta_que_hora(entra):
    r = entra({**hay(), "/api/auth/login": [429, {"detail": "x"}, {"Retry-After": "120"}]}, "Date.now = () => new Date(2026, 11, 22, 19, 30, 1).getTime();" + ESCRIBE)
    assert r["msg"] == "Demasiados intentos fallidos. Podrás volver a probar a las 19:33.", "nunca antes de tiempo"
    assert "unos minutos" in entra({**hay(), "/api/auth/login": [429, {}]}, ESCRIBE)["msg"]


@con_node
def test_sin_respuesta_se_dice_que_mirar_y_se_puede_repetir(entra):
    r = entra(hay(), ESCRIBE)
    assert "no contesta" in r["msg"] and "Failed" not in r["msg"] and r["quieto"] is False
    r = entra({})
    assert "form" not in r["ocultos"] and "falta" in r["ocultos"], "si no se sabe, el formulario de siempre y no «crea una cuenta»"
    assert "confirm-wrap" in entra({"/api/auth/status": [500, {"detail": "x"}]})["ocultos"]


@con_node
def test_vacio_no_sale_ninguna_peticion_y_el_foco_va_al_que_falta(entra):
    r = entra(hay(), "await pulsa();")
    assert r["msg"] == "Escribe el usuario y la contraseña." and r["foco"] == "username" and r["mal"] == ["username"] and len(r["peticiones"]) == 1


@con_node
def test_crear_la_cuenta_pide_repetirla_y_no_ofrece_olvidarla(entra):
    dos = '$("username").value = "ana"; $("password").value = "clave-inventada"; $("confirm").value = "%s"; await pulsa();'
    r = entra({**hay(False), "/api/auth/setup": [200, {}]}, dos % "otra-distinta")
    assert r["msg"] == "Las contraseñas no coinciden." and r["foco"] == "confirm" and len(r["peticiones"]) == 1
    assert "olvide" in r["ocultos"] and "confirm-wrap" not in r["ocultos"] and r["boton"] == "Crear cuenta" and "bcrypt" not in r["nota"]
    r = entra({**hay(False), "/api/auth/setup": [200, {}]}, dos % "clave-inventada")
    assert r["peticiones"][1][0] == "/api/auth/setup" and r["href"] == "/"


@con_node
def test_sin_cuenta_y_desde_otro_equipo_se_explica_donde_crearla(entra):
    r = entra(hay(False, local=False))
    assert "form" in r["ocultos"] and "falta" not in r["ocultos"] and "hint" in r["ocultos"] and r["url"] == "http://localhost:8787/"
    assert entra(hay(False, local=False), '$("otra-vez").oye.click(); $("msg").textContent = String(location.recargo);')["msg"] == "true"


@con_node
def test_la_contrasena_olvidada_se_abre_se_cierra_y_se_cierra_con_esc(entra):
    abre_ = '$("olvide").oye.click();'
    assert "olvido" in entra(hay())["ocultos"]
    r = entra(hay(), abre_)
    assert "olvido" not in r["ocultos"] and r["abierto"] == "true"
    assert "olvido" in entra(hay(), abre_ + abre_)["ocultos"]
    r = entra(hay(), abre_ + '$("olvido").oye.keydown({ key: "Escape" });')
    assert "olvido" in r["ocultos"] and r["abierto"] == "false" and r["foco"] == "olvide"
    r = entra(hay(), abre_ + '$("olvide").oye.keydown({ key: "Escape" });')
    assert "olvido" in r["ocultos"] and r["abierto"] == "false", "también con el foco aún en el enlace"


@con_node
def test_la_entrada_sale_con_el_tema_elegido_en_el_panel(entra):
    assert [entra(hay(), tema=t)["tema"] for t in ("dark", "light", "auto", None, "roto", "otro")] == ["dark", "light"] + [None] * 4
    # Y la hoja lo obedece en los dos sentidos: elegir oscuro con Windows en claro, y al revés.
    assert '@media (prefers-color-scheme: light){:root:not([data-theme="dark"]){' in LOGIN
    claros = re.findall(r'color-scheme:light;\s*(--bg:.*?)\}', LOGIN, re.S)
    assert len(claros) == 2 and claros[0] == claros[1], "los dos claros son el mismo"


def test_la_pagina_de_entrar_no_pide_nada_que_el_servidor_no_entregue_sin_sesion():
    # Antes de entrar solo se sirven /login y /login.js: una hoja o un icono de fuera saldrían rotos.
    assert re.findall(r'(?:src|href)="(?!data:)([^"]+)"', LOGIN) == ["login.js"]
    assert not re.search(r"<[^>]+\s(?:style|on\w+)=", LOGIN) and "innerHTML" not in LOGIN_JS
    assert not re.search(r"gradient|999px", LOGIN)
    # Los colores son los del panel, en los dos temas.
    from panel import CSS
    for nombre, valor in re.findall(r"(--(?:bg|surface|text|muted|accent|crit|hilo|hilo-bg|hilo-obj|field-line)):([^;}]+)", LOGIN):
        assert f"{nombre}:{valor}" in CSS, (nombre, valor)


def test_lo_que_dice_la_entrada_esta_en_el_menu_del_icono():
    lanzador = (PANEL.parent / "launcher.py").read_text(encoding="utf-8")
    for texto in ("Abrir el panel", "Olvidé la contraseña…", "Salir"):
        assert f'"{texto}"' in lanzador and texto in LOGIN, texto


def test_los_huecos_de_estas_pantallas_existen_en_el_html():
    for i in ("empezar", "emp-hoy", "emp-act", "avi-pasos", "avi-cuerpo", "avi-fallo", "avi-pie", "avi-luego"):
        assert INDEX.count(f'id="{i}"') == 1, i
    assert re.search(r'id="avi-fallo"[^>]*role="alert"[^>]*hidden', INDEX)
