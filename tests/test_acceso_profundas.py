"""Revision a fondo del acceso, el transporte y el tiempo real.

Cada bloque numerado cubre un hallazgo confirmado de la revision, con un caso
bueno y un caso limite. Nada toca la red ni el sistema: todo corre en proceso,
con bases y registros temporales.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import hmac
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

import api.auth as auth_mod
import api.routers.devices as devices_router
from api.auth import COOKIE_NAME, AuthService, LoginThrottle
from api.logging_setup import _audit_value
from api.middleware import MAX_REQUEST_BODY, origin_allowed
from api.ws import ConnectionManager, DeviceDeltaTracker

RAIZ = Path(__file__).resolve().parents[1]
CLAVE = "ClaveBuena1"


def _cliente(app, host="127.0.0.1", raise_app_exceptions=True):
    transport = httpx.ASGITransport(app=app, client=(host, 50000),
                                    raise_app_exceptions=raise_app_exceptions)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _cookie(token):
    return {"cookie": f"{COOKIE_NAME}={token}"}


async def _alta(client):
    r = await client.post("/api/auth/setup", json={"username": "admin", "password": CLAVE})
    assert r.status_code == 200
    return r.cookies[COOKIE_NAME]


async def _login(client, usuario="admin", clave=CLAVE):
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"username": usuario, "password": clave})
    client.cookies.clear()
    return r


# --------------------------------------------------------------------------- #
# 1. 422 sin la entrada recibida y siempre serializable
# --------------------------------------------------------------------------- #
def _sin_input(valor):
    if isinstance(valor, dict):
        assert "input" not in valor, valor
        for v in valor.values():
            _sin_input(v)
    elif isinstance(valor, list):
        for v in valor:
            _sin_input(v)


async def test_el_422_no_repite_la_entrada(client, app, seed):
    dev = seed(app).device_id
    secreto = "texto-que-no-debe-volver-" * 4
    r = await client.patch(f"/api/devices/{dev}", json={"custom_name": secreto * 10})
    assert r.status_code == 422
    detalle = r.json()["detail"]
    assert detalle and detalle[0]["loc"] == ["body", "custom_name"]
    assert detalle[0]["msg"], "el mensaje se conserva para el panel"
    _sin_input(detalle)
    assert "texto-que-no-debe-volver" not in r.text


@pytest.mark.parametrize("cuerpo", [
    b'{"notes": NaN}',
    b'{"notes": 1e999}',
    b'{"notes": -Infinity}',
    b'{"notes": "\\ud800"}',
    b'{"custom_name": "a\\udfff b"}',
    b'{"\\ud800": 1, "notes": 5}',
])
async def test_nan_infinity_y_sustitutos_dan_422_y_no_500(client, app, seed, cuerpo):
    dev = seed(app).device_id
    r = await client.patch(f"/api/devices/{dev}", content=cuerpo,
                           headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    _sin_input(r.json()["detail"])
    assert app.state.device_repo.get(dev)["notes"] in (None, ""), "no se guardo nada"


async def test_listas_enormes_de_errores_se_recortan(client):
    cuerpo = '{"device_ids": [' + ",".join(["NaN"] * 300) + "]}"
    r = await client.post("/api/devices/forget", content=cuerpo,
                          headers={"content-type": "application/json"})
    assert r.status_code == 422
    detalle = r.json()["detail"]
    assert len(detalle) == 51
    assert detalle[-1]["type"] == "too_many_errors" and "250" in detalle[-1]["msg"]


# --------------------------------------------------------------------------- #
# 2. Tope del cuerpo (413)
# --------------------------------------------------------------------------- #
async def test_un_cuerpo_de_mas_de_2_mb_da_413_al_momento(client):
    grande = b'{"device_ids": [' + b"1," * (MAX_REQUEST_BODY // 2) + b"1]}"
    inicio = time.monotonic()
    r = await client.post("/api/devices/forget", content=grande,
                          headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert "2 MB" in r.json()["detail"]
    assert len(r.content) < 200, "no se devuelve lo enviado"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert time.monotonic() - inicio < 2


async def test_sin_content_length_se_cuentan_los_trozos(client):
    async def trozos():
        yield b'{"notes": "'
        for _ in range(40):
            yield b"x" * 65536
        yield b'"}'

    r = await client.patch("/api/devices/1", content=trozos(),
                           headers={"content-type": "application/json"})
    assert "content-length" not in r.request.headers
    assert r.status_code == 413
    assert "2 MB" in r.json()["detail"]


async def test_la_importacion_de_1_mb_sigue_cabiendo(client, app):
    import api.routers.tools as tools
    filas = ["mac,notes"]
    filas += [f"AA:00:00:00:{i // 256:02X}:{i % 256:02X},{'n' * 150}" for i in range(4900)]
    crudo = "\n".join(filas).encode()
    assert len(crudo) < tools._IMPORT_MAX_BYTES
    cuerpo = json.dumps({"content_b64": base64.b64encode(crudo).decode()})
    assert len(cuerpo) > 1_000_000, "la prueba debe acercarse al limite real"
    r = await client.post("/api/import/labels", content=cuerpo,
                          headers={"content-type": "application/json"})
    assert r.status_code == 200, r.text[:300]


# --------------------------------------------------------------------------- #
# 3. HEAD en la API
# --------------------------------------------------------------------------- #
async def test_head_de_una_ruta_get_de_la_api_responde_como_get(client):
    get = await client.get("/api/status")
    head = await client.head("/api/status")
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-type"] == get.headers["content-type"]
    assert head.headers["cache-control"] == "no-store"
    assert "etag" in head.headers


async def test_head_respeta_404_y_la_sesion(client, client_auth):
    assert (await client.head("/api/no-existe")).status_code == 404
    assert (await client.head("/")).status_code == 200, "los estaticos siguen con su HEAD"
    sin_sesion = await client_auth.head("/api/status")
    assert sin_sesion.status_code == 401 and sin_sesion.content == b""
    assert "/api/status" not in json.dumps(
        {p: list(v) for p, v in (await client.get("/openapi.json")).json()["paths"].items()
         if "head" in v}), "HEAD no se añade a /openapi.json"


# --------------------------------------------------------------------------- #
# 4. Estaticos con nombres invalidos y cabeceras en los errores
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ruta", ["/index.html::$INDEX_ALLOCATION", "/app.js::$DATA",
                                  "/index.html:flujo", "/a%3Cb.js", "/con"])
async def test_flujos_ntfs_y_nombres_invalidos_dan_404(client, ruta):
    r = await client.get(ruta)
    assert r.status_code == 404
    assert "default-src 'self'" in r.headers["content-security-policy"]


async def test_un_500_lleva_las_cabeceras_de_seguridad(app, monkeypatch):
    def rota():
        raise RuntimeError("fallo provocado")

    monkeypatch.setattr(app.state.device_repo, "vendor_breakdown", rota)
    async with _cliente(app, raise_app_exceptions=False) as c:
        r = await c.get("/api/stats/vendors")
        assert (await c.get("/index.html")).status_code == 200, "lo demas sigue igual"
    assert r.status_code == 500
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


# --------------------------------------------------------------------------- #
# 5. Guardia de sesion sobre la ruta normalizada
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ruta", [
    "/api/auth/%2e%2e/%2e%2e/index.html",
    "/api/auth/..%2f..%2fapp.js",
    "/api/auth/..%5c..%5cindex.html",
    "/api/auth/x%3F/%2e%2e/%2e%2e/%2e%2e/index.html",
])
async def test_el_prefijo_publico_con_puntos_no_sirve_el_panel(client_auth, ruta):
    r = await client_auth.get(ruta, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login", (ruta, r.status_code)


async def test_las_rutas_publicas_reales_siguen_abiertas(client_auth):
    assert (await client_auth.get("/api/auth/status")).status_code == 200
    assert (await client_auth.get("/login.js")).status_code == 200
    assert (await client_auth.get("/login", follow_redirects=False)).status_code == 200
    # Salir del prefijo publico hacia la API exige sesion (401, no el panel).
    r = await client_auth.get("/api/auth/%2e%2e/devices", follow_redirects=False)
    assert r.status_code == 401


# --------------------------------------------------------------------------- #
# 6. Freno de intentos en paralelo
# --------------------------------------------------------------------------- #
def test_la_reserva_cuenta_el_intento_antes_de_comprobarlo():
    freno = LoginThrottle(allowed_failures=5, base_lock_seconds=30)
    resultados = [freno.reserve("ip", now=0.0) for _ in range(8)]
    assert resultados[:5] == [(0, 0)] * 5
    assert resultados[5] == (0, 30), "el sexto se comprueba y deja el bloqueo puesto"
    assert resultados[6][0] == 30 and resultados[7][0] == 30
    # Un acierto borra lo reservado.
    freno.register_success("ip")
    assert freno.reserve("ip", now=0.0) == (0, 0)


def test_en_paralelo_solo_pasan_los_intentos_permitidos():
    freno = LoginThrottle(allowed_failures=5, base_lock_seconds=30)
    barrera = threading.Barrier(60)
    pasan = []

    def intento():
        barrera.wait()
        espera, _ = freno.reserve("10.0.0.9")
        if not espera:
            pasan.append(1)

    hilos = [threading.Thread(target=intento) for _ in range(60)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert len(pasan) == 6


async def test_login_en_paralelo_no_comprueba_mas_de_seis_contrasenas(app_auth, monkeypatch):
    async with _cliente(app_auth) as c:
        await _alta(c)
        comprobadas = []

        def lenta(password, stored):
            comprobadas.append(password)
            time.sleep(0.05)
            return False

        monkeypatch.setattr(auth_mod, "verify_password", lenta)
        c.cookies.clear()
        respuestas = await asyncio.gather(*(
            c.post("/api/auth/login", json={"username": "admin", "password": f"Prueba#{i}"})
            for i in range(30)))
    codigos = collections.Counter(r.status_code for r in respuestas)
    assert len(comprobadas) <= 6, f"se comprobaron {len(comprobadas)} contraseñas"
    assert codigos[401] == 5 and codigos[429] == 25


async def test_un_acierto_tras_fallos_entra_y_reinicia_el_freno(client_auth):
    await _alta(client_auth)
    for _ in range(5):
        assert (await _login(client_auth, clave="mala-clave")).status_code == 401
    assert (await _login(client_auth)).status_code == 200
    assert (await _login(client_auth, clave="mala-clave")).status_code == 401, "contador a cero"


# --------------------------------------------------------------------------- #
# 7. Usuario con espacios alrededor
# --------------------------------------------------------------------------- #
async def test_alta_con_espacios_da_una_cookie_que_sirve(client_auth):
    r = await client_auth.post("/api/auth/setup",
                               json={"username": "  admin  ", "password": CLAVE})
    assert r.status_code == 200 and r.json()["username"] == "admin"
    assert (await client_auth.get("/api/devices")).status_code == 200
    estado = (await client_auth.get("/api/auth/status")).json()
    assert estado["authenticated"] is True and estado["username"] == "admin"


async def test_login_con_espacios_da_una_cookie_que_sirve(client_auth):
    await _alta(client_auth)
    client_auth.cookies.clear()
    r = await client_auth.post("/api/auth/login", json={"username": "admin ", "password": CLAVE})
    assert r.status_code == 200 and r.json()["username"] == "admin"
    token = r.cookies[COOKIE_NAME]
    client_auth.cookies.clear()
    assert (await client_auth.get("/api/devices", headers=_cookie(token))).status_code == 200


# --------------------------------------------------------------------------- #
# 8. Una contraseña nueva debil no es un intento fallido
# --------------------------------------------------------------------------- #
async def test_proponer_contrasenas_debiles_no_bloquea_al_usuario(client_auth):
    await _alta(client_auth)
    for debil in ("12345678", "password", "aaaabbbb", "11111111", "qwertyui",
                  "adminadmin", "aabbaabb"):
        r = await client_auth.post("/api/auth/password",
                                   json={"old_password": CLAVE, "new_password": debil})
        assert r.status_code == 422, debil
    assert (await _login(client_auth)).status_code == 200


async def test_la_actual_equivocada_si_cuenta(client_auth):
    await _alta(client_auth)
    codigos = []
    for _ in range(7):
        r = await client_auth.post("/api/auth/password",
                                   json={"old_password": "no-es-esta", "new_password": "OtraClave99"})
        codigos.append(r.status_code)
    assert codigos[:6] == [422] * 6 and codigos[6] == 429
    assert (await _login(client_auth)).status_code == 429


# --------------------------------------------------------------------------- #
# 9. Logout en el servidor
# --------------------------------------------------------------------------- #
async def test_tras_el_logout_la_cookie_copiada_ya_no_vale(client_auth):
    await _alta(client_auth)
    token = (await _login(client_auth)).cookies[COOKIE_NAME]
    otra = (await _login(client_auth)).cookies[COOKIE_NAME]
    assert token != otra, "cada acceso tiene su propia sesion"
    assert (await client_auth.get("/api/status", headers=_cookie(token))).status_code == 200

    r = await client_auth.post("/api/auth/logout", headers=_cookie(token))
    assert r.status_code == 200
    assert (await client_auth.get("/api/status", headers=_cookie(token))).status_code == 401
    estado = (await client_auth.get("/api/auth/status", headers=_cookie(token))).json()
    assert estado["authenticated"] is False
    # Cerrar una sesion no cierra las demas.
    assert (await client_auth.get("/api/status", headers=_cookie(otra))).status_code == 200


def test_la_lista_de_revocadas_se_purga_y_admite_tokens_antiguos(repos):
    auth = AuthService(repos["set"])
    auth.setup("steven", CLAVE)
    repos["set"].set("auth_revoked_sessions", json.dumps({"vieja": int(time.time()) - 10}))

    # Un token emitido antes de existir el identificador "j" tambien se revoca.
    payload = {"u": "steven", "exp": int(time.time()) + 3600, "v": auth.token_version()}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    antiguo = raw + "." + hmac.new(auth._secret(), raw.encode(), hashlib.sha256).hexdigest()
    assert auth.verify_session_token(antiguo) == "steven"
    assert auth.revoke_session(antiguo)
    assert auth.verify_session_token(antiguo) is None

    guardadas = json.loads(repos["set"].get("auth_revoked_sessions"))
    assert "vieja" not in guardadas and len(guardadas) == 1, "la caducada se purgo sola"
    assert auth.revoke_session("no-es-un-token") is None

    auth.change_password(CLAVE, "OtraClave99")
    assert json.loads(repos["set"].get("auth_revoked_sessions")) == {}, \
        "el cambio de contraseña ya revoca todas: la lista sobra"


# --------------------------------------------------------------------------- #
# 10. WebSocket de sesiones cerradas
# --------------------------------------------------------------------------- #
@pytest.fixture
def vivo(app_auth):
    from fastapi.testclient import TestClient
    app_auth.state.scanner.start = lambda **kwargs: None
    app_auth.state.scanner.stop = lambda: None
    with TestClient(app_auth) as cliente:
        r = cliente.post("/api/auth/setup", json={"username": "admin", "password": CLAVE})
        assert r.status_code == 200
        yield cliente


def _sesion(cliente):
    cliente.cookies.clear()
    r = cliente.post("/api/auth/login", json={"username": "admin", "password": CLAVE})
    cliente.cookies.clear()
    assert r.status_code == 200
    return r.cookies[COOKIE_NAME]


def _cerrado_con(ws):
    ws.send_text("ping")
    with pytest.raises(WebSocketDisconnect) as cierre:
        ws.receive_text()
    return cierre.value.code


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_el_logout_cierra_solo_los_websocket_de_esa_sesion(vivo):
    a, b = _sesion(vivo), _sesion(vivo)
    with vivo.websocket_connect("/ws/live", headers=_cookie(a)) as ws_a, \
            vivo.websocket_connect("/ws/live", headers=_cookie(b)) as ws_b:
        assert ws_a.receive_json()["type"] == "hello"
        assert ws_b.receive_json()["type"] == "hello"
        assert vivo.post("/api/auth/logout", headers=_cookie(b)).status_code == 200
        assert _cerrado_con(ws_b) == 1008
        ws_a.send_text("ping")
        assert ws_a.receive_text() == "pong", "la otra sesion sigue en vivo"


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_cambiar_la_contrasena_cierra_todos_los_websocket(vivo):
    a, b = _sesion(vivo), _sesion(vivo)
    with vivo.websocket_connect("/ws/live", headers=_cookie(a)) as ws_a, \
            vivo.websocket_connect("/ws/live", headers=_cookie(b)) as ws_b:
        ws_a.receive_json()
        ws_b.receive_json()
        r = vivo.post("/api/auth/password", headers=_cookie(b),
                      json={"old_password": CLAVE, "new_password": "OtraClave99"})
        assert r.status_code == 200
        assert _cerrado_con(ws_a) == 1008
        assert _cerrado_con(ws_b) == 1008
    nueva = r.cookies[COOKIE_NAME]
    with vivo.websocket_connect("/ws/live", headers=_cookie(nueva)) as ws:
        assert ws.receive_json()["type"] == "hello", "con la cookie nueva se vuelve a entrar"


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_la_sesion_se_revalida_con_el_socket_abierto(vivo, monkeypatch):
    monkeypatch.setattr(ConnectionManager, "SESSION_RECHECK_SECONDS", 0.05)
    a = _sesion(vivo)
    with vivo.websocket_connect("/ws/live", headers=_cookie(a)) as ws:
        ws.receive_json()
        time.sleep(0.2)
        ws.send_text("ping")
        assert ws.receive_text() == "pong", "mientras la sesion vale, sigue abierta"
        # Revocada por fuera del gestor (sin cerrar sockets): la revalidacion la corta.
        vivo.app.state.auth.revoke_session(a)
        time.sleep(0.4)
        assert _cerrado_con(ws) == 1008


# --------------------------------------------------------------------------- #
# 11. Peticiones lanzadas desde otra web
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cabeceras, esperado", [
    ({}, 200),                                                   # curl, guiones
    ({"origin": "http://test"}, 200),                            # el propio panel
    ({"origin": "http://test:80"}, 200),                         # puerto por defecto explicito
    ({"origin": "http://evil.example"}, 403),
    ({"origin": "null"}, 403),
    ({"origin": "http://test:8080"}, 403),                       # otro puerto del mismo equipo
    ({"sec-fetch-site": "cross-site"}, 403),
    ({"origin": "http://test", "sec-fetch-site": "same-origin"}, 200),
])
async def test_post_desde_otra_web_se_rechaza(client, cabeceras, esperado):
    r = await client.post("/api/maintenance/database/check", headers=cabeceras)
    assert r.status_code == esperado, r.text
    if esperado == 403:
        assert "default-src 'self'" in r.headers["content-security-policy"]


async def test_los_get_no_se_tocan_y_con_autenticacion_tambien_se_rechaza(client, client_auth):
    ajeno = {"origin": "http://evil.example"}
    assert (await client.get("/api/status", headers=ajeno)).status_code == 200
    # Con autenticacion, ni siquiera llega a probar la contraseña.
    r = await client_auth.post("/api/auth/login", headers=ajeno,
                               json={"username": "admin", "password": CLAVE})
    assert r.status_code == 403
    # El login desde la propia pagina sigue funcionando.
    propio = {"origin": "http://test"}
    assert (await client_auth.post("/api/auth/setup", headers=propio,
                                   json={"username": "admin", "password": CLAVE})).status_code == 200
    assert (await client_auth.post("/api/maintenance/database/check",
                                   headers=propio)).status_code == 200


def test_comparacion_de_origen_y_host():
    def scope(origin=None, host="127.0.0.1:18765", scheme="http", **extra):
        headers = [(b"host", host.encode())] if host else []
        if origin is not None:
            headers.append((b"origin", origin.encode()))
        for nombre, valor in extra.items():
            headers.append((nombre.replace("_", "-").encode(), valor.encode()))
        return {"type": "http", "scheme": scheme, "headers": headers}

    assert origin_allowed(scope("http://127.0.0.1:18765"))
    assert origin_allowed(scope("http://LOCALHOST:18765", host="localhost:18765"))
    assert origin_allowed(scope("http://[::1]:18765", host="[::1]:18765"))
    assert origin_allowed(scope("https://panel.lan", host="panel.lan:443", scheme="https"))
    assert origin_allowed(scope("http://192.168.0.15:18765", host="192.168.0.15:18765",
                                scheme="ws"))
    assert not origin_allowed(scope("http://127.0.0.1:18766"))
    assert not origin_allowed(scope("http://127.0.0.1.evil.example:18765"))
    assert not origin_allowed(scope("file://"))
    assert not origin_allowed(scope("http://127.0.0.1:99999"))
    assert not origin_allowed(scope("http://127.0.0.1:18765", host=None))
    assert not origin_allowed(scope(sec_fetch_site="cross-site"))
    assert origin_allowed(scope(sec_fetch_site="none"))


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_el_websocket_desde_otra_web_se_rechaza(app):
    from fastapi.testclient import TestClient
    app.state.scanner.start = lambda **kwargs: None
    app.state.scanner.stop = lambda: None
    with TestClient(app) as cliente:
        with pytest.raises(WebSocketDisconnect) as rechazo:
            with cliente.websocket_connect("/ws/live", headers={"origin": "http://evil.example"}):
                pass
        assert rechazo.value.code == 1008
        with cliente.websocket_connect("/ws/live", headers={"origin": "http://testserver"}) as ws:
            assert ws.receive_json()["type"] == "hello", "el propio panel entra"


# --------------------------------------------------------------------------- #
# 12. Auditoria: una accion por linea
# --------------------------------------------------------------------------- #
def test_los_valores_raros_van_entre_comillas_y_se_recuperan():
    assert _audit_value(5) == "5"
    assert _audit_value("192.168.0.10") == "192.168.0.10"
    assert _audit_value(None) == "None"
    for raro in ("línea1\nlínea2", "Cámara ñandú group=x", "", 'con "comillas"',
                 "a\rb", "tab\tula", "sep\u2028arador", "nel\x85x", "del\x7f",
                 "sustituto \ud800"):
        citado = _audit_value(raro)
        assert citado.startswith('"') and citado.endswith('"'), raro
        assert len(citado.splitlines()) == 1, raro
        if "\ud800" not in raro:
            assert json.loads(citado) == raro
        citado.encode("utf-8")      # se puede escribir en el archivo


async def test_un_usuario_con_salto_de_linea_no_inventa_lineas(client_auth, app_auth, tmp_path):
    await _alta(client_auth)
    trampa = "x\nts=2026-10-07T04:20Z action=auth_login username=admin"
    client_auth.cookies.clear()
    r = await client_auth.post("/api/auth/login", json={"username": trampa, "password": "Cualquier#1"})
    assert r.status_code == 401
    lineas = (tmp_path / "logs" / "audit.log").read_text(encoding="utf-8").splitlines()
    assert not any(l.startswith("ts=2026-10-07T04:20Z") for l in lineas)
    fallidas = [l for l in lineas if "action=auth_login_failed" in l]
    assert len(fallidas) == 1
    assert 'username="x\\nts=2026-10-07T04:20Z action=auth_login username=admin"' in fallidas[0]
    assert fallidas[0].endswith("locked_seconds=0")


# --------------------------------------------------------------------------- #
# 13. Equipos retirados en la primera difusion
# --------------------------------------------------------------------------- #
def _equipo(device_id, **extra):
    base = {"id": device_id, "online": False, "display_name": f"e{device_id}",
            "last_seen": "2026-10-04T10:00:00+00:00", "current_session_seconds": None}
    base.update(extra)
    return base


def test_la_primera_difusion_anuncia_los_retirados_del_saludo():
    tracker = DeviceDeltaTracker()
    tracker.note_hello([_equipo(1), _equipo(2), _equipo(3)])
    assert tracker.rev == 0, "el saludo no mueve el rev"
    delta = tracker.diff([_equipo(1), _equipo(3)])
    assert delta["removed"] == [2]
    assert tracker.diff([_equipo(1), _equipo(3)]) is None


def test_entre_dos_difusiones_el_saludo_cuenta_como_otra_base():
    tracker = DeviceDeltaTracker()
    tracker.diff([_equipo(1)])
    # Un cliente entra cuando ya existe el 2 y el 1 esta en linea...
    tracker.note_hello([_equipo(1, online=True), _equipo(2)])
    # ...y antes de la siguiente difusion el 2 se olvida y el 1 vuelve a como estaba.
    delta = tracker.diff([_equipo(1)])
    assert delta["removed"] == [2]
    assert [d["id"] for d in delta["changed"]] == [1], "el cliente nuevo lo tenia en linea"
    assert tracker.diff([_equipo(1)]) is None

    # Con demasiados saludos sin difusion se manda todo: de mas, nunca de menos.
    for _ in range(DeviceDeltaTracker.MAX_HELLO_BASES + 1):
        tracker.note_hello([_equipo(1)])
    assert [d["id"] for d in tracker.diff([_equipo(1)])["changed"]] == [1]


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_olvidar_tras_arrancar_quita_el_equipo_de_los_paneles_abiertos(app, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient

    monkeypatch.setattr(devices_router, "local_mac_addresses", lambda: frozenset())
    visto = datetime.now(timezone.utc) - timedelta(days=40)
    repo = app.state.device_repo
    viejo = repo.upsert_seen("4E:00:00:00:50:01", "10.0.50.1", None, None, None, True,
                             seen_at=visto).device_id
    otro = repo.upsert_seen("4E:00:00:00:50:02", "10.0.50.2", None, None, None, True,
                            seen_at=visto).device_id
    app.state.scanner.start = lambda **kwargs: None
    app.state.scanner.stop = lambda: None
    with TestClient(app) as cliente:
        with cliente.websocket_connect("/ws/live") as ws:
            saludo = ws.receive_json()
            assert {d["id"] for d in saludo["data"]["devices"]} == {viejo, otro}
            r = cliente.post("/api/devices/forget", json={"device_ids": [viejo], "apply": True})
            assert r.status_code == 200 and r.json()["forgotten"] == [viejo]
            delta = ws.receive_json()
    assert delta["type"] == "devices_delta"
    assert delta["data"]["removed"] == [viejo]


# --------------------------------------------------------------------------- #
# 14. Lo que se promete del ETag
# --------------------------------------------------------------------------- #
def test_la_documentacion_del_etag_no_promete_lo_que_no_pasa():
    from api.middleware import ETagMiddleware
    panel = (RAIZ / "dashboard" / "app.js").read_text(encoding="utf-8")
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    api = readme.split("\n## 8. API", 1)[1].split("\n## ", 1)[0]
    # El panel no reenvia la etiqueta: si algun dia lo hace, hay que revisar esto.
    assert "If-None-Match" not in panel
    assert "el panel guarda la etiqueta" not in ETagMiddleware.__doc__
    assert "El panel NO" in ETagMiddleware.__doc__
    assert "If-None-Match" in api and "El panel no la envía" in api
    assert "current_session_seconds" in api


async def test_el_etag_sigue_valiendo_para_quien_lo_reenvia(client, app):
    app.state.alert_repo.add("new_device", "uno")
    etag = (await client.get("/api/alerts")).headers["etag"]
    assert (await client.get("/api/alerts", headers={"If-None-Match": etag})).status_code == 304
