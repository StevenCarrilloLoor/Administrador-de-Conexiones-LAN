"""Transporte: GZip solo hacia la LAN, ETag/304 en la API y difusion por
WebSocket de los equipos que cambiaron."""
import asyncio
import json

import httpx
import pytest

from api.ws import ConnectionManager, DeviceDeltaTracker


async def _cliente(app, host):
    transport = httpx.ASGITransport(app=app, client=(host, 50000))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


# --------------------------------------------------------------------------- #
# GZip
# --------------------------------------------------------------------------- #
async def test_gzip_para_un_cliente_de_la_lan(app, seed):
    for indice in range(30):
        seed(app, mac=f"AA:BB:CC:00:10:{indice:02X}", ip=f"192.168.1.{indice + 10}")
    async with await _cliente(app, "192.168.1.50") as c:
        r = await c.get("/api/devices", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert len(r.json()) == 30, "httpx descomprime: el contenido es el mismo"
    assert int(r.headers["content-length"]) < len(r.content) / 3


async def test_sin_gzip_para_la_propia_pc(app, seed):
    for indice in range(30):
        seed(app, mac=f"AA:BB:CC:00:10:{indice:02X}", ip=f"192.168.1.{indice + 10}")
    for host in ("127.0.0.1", "::1"):
        async with await _cliente(app, host) as c:
            r = await c.get("/api/devices", headers={"Accept-Encoding": "gzip"})
        assert "content-encoding" not in r.headers, host


async def test_respuestas_pequenas_no_se_comprimen(app):
    async with await _cliente(app, "192.168.1.50") as c:
        r = await c.get("/api/alerts", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in r.headers


# --------------------------------------------------------------------------- #
# ETag
# --------------------------------------------------------------------------- #
async def test_etag_y_304_si_nada_cambio(client, app):
    app.state.alert_repo.add("new_device", "uno")
    r1 = await client.get("/api/alerts")
    etag = r1.headers["etag"]
    assert etag.startswith('W/"')
    r2 = await client.get("/api/alerts", headers={"If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""
    # Las cabeceras de seguridad y no-store acompañan tambien al 304.
    assert r2.headers["cache-control"] == "no-store"
    assert r2.headers["x-content-type-options"] == "nosniff"
    assert r2.headers["etag"] == etag

    app.state.alert_repo.add("new_device", "dos")
    r3 = await client.get("/api/alerts", headers={"If-None-Match": etag})
    assert r3.status_code == 200 and len(r3.json()) == 2
    assert r3.headers["etag"] != etag


async def test_etag_acepta_listas_y_comodin(client):
    etag = (await client.get("/api/alerts")).headers["etag"]
    lista = f'W/"otra", {etag}'
    assert (await client.get("/api/alerts", headers={"If-None-Match": lista})).status_code == 304
    assert (await client.get("/api/alerts", headers={"If-None-Match": "*"})).status_code == 304
    fuerte = etag[2:]          # sin W/: comparacion debil, tambien vale
    assert (await client.get("/api/alerts", headers={"If-None-Match": fuerte})).status_code == 304


async def test_sin_etag_fuera_de_la_api_ni_en_errores_ni_descargas(client):
    assert "etag" not in (await client.get("/api/devices/999999")).headers
    assert "etag" not in (await client.get("/api/export/events.json")).headers
    raiz = await client.get("/")
    assert raiz.status_code == 200 and 'W/"' not in raiz.headers.get("etag", "")


async def test_el_panel_se_revalida_siempre_y_no_corre_un_app_js_viejo(client):
    # Sin Cache-Control el navegador aplicaba cache heuristica: tras actualizar
    # la app ejecuto un app.js viejo (258 KB, 0 bytes transferidos) junto al
    # index.html nuevo, y faltaban funciones. «no-cache» obliga a preguntar con
    # el ETag/Last-Modified de StaticFiles (un 304 barato si no cambio).
    for ruta in ("/", "/app.js", "/styles.css", "/index.html"):
        r = await client.get(ruta)
        assert r.status_code == 200, ruta
        assert r.headers.get("cache-control") == "no-cache", ruta
    # La API sigue sin guardarse en disco.
    assert (await client.get("/api/alerts")).headers["cache-control"] == "no-store"


async def test_el_html_pide_cada_recurso_con_la_huella_de_su_contenido(client, app):
    # Una copia vieja YA guardada sin Cache-Control se reutiliza hasta que
    # caduca: solo una URL distinta la evita. La huella sale del contenido, asi
    # que cambia sola en cuanto cambia el archivo (nada que subir a mano).
    import hashlib
    import os
    import re as _re
    from panel import GUIONES, HOJAS
    carpeta = app.state.config.dashboard_dir
    assert len(GUIONES) > 5 and "vistas/hilo.css" in HOJAS

    def huella(nombre):
        with open(os.path.join(carpeta, nombre), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]

    for ruta, recursos in (("/", (*GUIONES, *HOJAS)), ("/index.html", (*GUIONES, *HOJAS)),
                           ("/login", ("login.js",))):
        r = await client.get(ruta)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), ruta
        for nombre in recursos:
            assert f'"{nombre}?v={huella(nombre)}"' in r.text, (ruta, nombre)
        assert not _re.search(r'(src|href)="[\w/-]+\.(js|css)"', r.text), ruta
    # El recurso con huella se sirve igual que sin ella.
    r = await client.get(f"/app.js?v={huella('app.js')}")
    assert r.status_code == 200 and "function renderDrawerIdentidad" in r.text


async def test_la_portada_no_responde_304_a_un_html_viejo_sin_huella(client):
    # El navegador guarda el index.html de la version anterior (sin huellas) con
    # su ETag/fecha del archivo y pregunta «¿cambio?». Contestar 304 comparando
    # con el archivo del disco le dejaba seguir con el HTML viejo y su app.js.
    import os
    from starlette.staticfiles import StaticFiles as _Base
    carpeta = client._transport.app.state.config.dashboard_dir
    # El ETag que StaticFiles daba al index.html del disco (lo que guardo el navegador).
    etag_disco = _Base(directory=carpeta).file_response(
        os.path.join(carpeta, "index.html"), os.stat(os.path.join(carpeta, "index.html")),
        {"type": "http", "method": "GET", "headers": []}).headers["etag"]
    for viejo in ({"If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}, {"If-None-Match": etag_disco}):
        for ruta in ("/", "/index.html"):
            r = await client.get(ruta, headers=viejo)
            assert r.status_code == 200, (ruta, viejo)
            assert '"app.js?v=' in r.text, (ruta, viejo)
    # Los demas archivos siguen revalidandose con 304 si no cambiaron.
    r1 = await client.get("/styles.css")
    r2 = await client.get("/styles.css", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304


async def test_la_gzip_y_el_etag_conviven(app):
    app.state.alert_repo.add("new_device", "x" * 3000)
    async with await _cliente(app, "192.168.1.50") as c:
        r1 = await c.get("/api/alerts", headers={"Accept-Encoding": "gzip"})
        assert r1.headers.get("content-encoding") == "gzip"
        r2 = await c.get("/api/alerts", headers={"Accept-Encoding": "gzip",
                                                 "If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304


# --------------------------------------------------------------------------- #
# Diferencias por WebSocket
# --------------------------------------------------------------------------- #
def _equipo(device_id, **extra):
    base = {"id": device_id, "online": True, "display_name": f"e{device_id}",
            "last_seen": "2026-10-04T10:00:00+00:00", "current_session_seconds": 10}
    base.update(extra)
    return base


def test_delta_solo_lleva_lo_que_cambio():
    tracker = DeviceDeltaTracker()
    primera = tracker.diff([_equipo(1), _equipo(2)])
    assert primera["rev"] == 1 and len(primera["changed"]) == 2, "sin base: todo"

    # Solo cambian los campos volatiles: nada que difundir.
    assert tracker.diff([_equipo(1, last_seen="2026-10-04T10:00:30+00:00",
                                 current_session_seconds=40), _equipo(2)]) is None

    cambio = tracker.diff([_equipo(1, online=False), _equipo(2)])
    assert cambio["rev"] == 2
    assert [d["id"] for d in cambio["changed"]] == [1]
    assert cambio["changed"][0]["last_seen"], "el equipo viaja ENTERO"

    baja = tracker.diff([_equipo(1, online=False)])
    assert baja["removed"] == [2] and baja["changed"] == []
    assert tracker.diff([_equipo(1, online=False)]) is None


class _WsFalso:
    def __init__(self, falla=False):
        self.recibidos = []
        self.falla = falla
        self.cerrado = None

    async def accept(self):
        pass

    async def send_text(self, texto):
        if self.falla:
            raise RuntimeError("socket roto")
        self.recibidos.append(texto)

    async def close(self, code=1000):
        self.cerrado = code


async def test_difusion_serializa_una_vez_y_expulsa_al_cliente_roto():
    manager = ConnectionManager()
    sano, roto = _WsFalso(), _WsFalso(falla=True)
    await manager.connect(sano)
    await manager.connect(roto)
    await manager._broadcast({"type": "scan", "data": {"texto": "ñ"}})
    assert json.loads(sano.recibidos[0]) == {"type": "scan", "data": {"texto": "ñ"}}
    assert manager.client_count == 1
    assert roto.cerrado == 1011, "se cierra para que el panel reconecte"


async def test_un_cliente_atascado_no_frena_a_los_demas(monkeypatch):
    manager = ConnectionManager()
    monkeypatch.setattr(ConnectionManager, "SEND_TIMEOUT_SECONDS", 0.05)

    class _Lento(_WsFalso):
        async def send_text(self, texto):
            await asyncio.sleep(10)

    lento, sano = _Lento(), _WsFalso()
    await manager.connect(lento)
    await manager.connect(sano)
    await asyncio.wait_for(manager._broadcast({"type": "x"}), timeout=2)
    assert len(sano.recibidos) == 1
    assert manager.client_count == 1


class _GestorFalso:
    def __init__(self, clientes):
        self.client_count = clientes
        self.enviados = []

    def broadcast_threadsafe(self, mensaje):
        self.enviados.append(mensaje)


def test_tras_un_escaneo_se_difunden_los_cambios(app, seed):
    seed(app, mac="AA:BB:CC:00:00:01", ip="192.168.1.10")
    gestor = _GestorFalso(clientes=1)
    app.state.ws = gestor

    app.state.scanner.broadcast({"type": "scan", "data": {}})
    tipos = [m["type"] for m in gestor.enviados]
    assert tipos == ["scan", "devices_delta"]
    delta = gestor.enviados[1]["data"]
    assert delta["rev"] == 1 and len(delta["changed"]) == 1

    gestor.enviados.clear()
    app.state.scanner.broadcast({"type": "scan", "data": {}})
    assert [m["type"] for m in gestor.enviados] == ["scan"], "sin cambios no hay delta"

    app.state.device_repo.update_meta(delta["changed"][0]["id"], custom_name="Renombrado")
    gestor.enviados.clear()
    app.state.scanner.broadcast({"type": "scan", "data": {}})
    cambio = gestor.enviados[1]["data"]
    assert cambio["changed"][0]["display_name"] == "Renombrado"


def test_sin_clientes_no_se_monta_la_lista(app, seed, monkeypatch):
    import api.routers.devices as devices_mod

    def prohibido(*args, **kwargs):
        raise AssertionError("no deberia construirse la lista sin nadie escuchando")

    monkeypatch.setattr(devices_mod, "build_device_list", prohibido)
    gestor = _GestorFalso(clientes=0)
    app.state.ws = gestor
    app.state.scanner.broadcast({"type": "scan", "data": {}})
    assert [m["type"] for m in gestor.enviados] == ["scan"]


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient`")
def test_el_saludo_del_websocket_trae_la_lista_completa(app, seed):
    from fastapi.testclient import TestClient

    seed(app, mac="AA:BB:CC:00:00:01", ip="192.168.1.10", hostname="pc")
    # Sin planificador: el arranque real programaria pings y sondeos de red.
    app.state.scanner.start = lambda **kwargs: None
    app.state.scanner.stop = lambda: None
    with TestClient(app) as cliente:
        with cliente.websocket_connect("/ws/live") as ws:
            saludo = ws.receive_json()
            ws.send_text("ping")
            assert ws.receive_text() == "pong"
    assert saludo["type"] == "hello"
    assert saludo["data"]["devices"][0]["display_name"] == "pc"
    assert "is_self" in saludo["data"]["devices"][0]
    assert saludo["data"]["rev"] == 0
