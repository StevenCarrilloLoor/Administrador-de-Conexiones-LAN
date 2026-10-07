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
from api.middleware import MAX_REQUEST_BODY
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
