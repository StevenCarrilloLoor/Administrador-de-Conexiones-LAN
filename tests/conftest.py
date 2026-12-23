"""Fixtures compartidas de la suite de tests.

Ninguna prueba requiere Npcap ni una LAN real: el escaneo se mockea. Asi la suite
corre igual en Windows, Linux y en CI.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _sin_reloj_despierto(monkeypatch):
    """Las pruebas mueven el reloj monotono a mano; el "tiempo despierto" real de
    Windows no avanza con el y cada intervalo simulado pareceria una suspension.
    Las pruebas que cubren la suspension inyectan su propio reloj."""
    import agent.scanner_service as scanner_service
    monkeypatch.setattr(scanner_service, "awake_clock", lambda: None)


@pytest.fixture(autouse=True)
def _sin_red_de_windows(monkeypatch):
    """Nada de la suite sale a la red real. El descubrimiento auxiliar de Windows
    envia datagramas a toda la subred y SendARP pregunta IP a IP: una prueba que
    no los simulara (p. ej. un barrido falso sin el router, que activa el plan B)
    lanzaba ARP reales desde la maquina. Las pruebas de esos caminos ponen su
    propio doble encima de este."""
    import agent.discovery as discovery
    monkeypatch.setattr(discovery, "windows_neighbor_scan_subnet", lambda *a, **k: [])
    monkeypatch.setattr(discovery, "_sendarp", lambda ip, origen=None: None)
    # La tabla de vecinos de esta PC cambia de un minuto a otro y en GitHub es otra.
    monkeypatch.setattr(discovery, "_tabla_nativa", lambda indice: None)
    monkeypatch.setattr(discovery, "_tabla_de_netsh", lambda indice: None)
    monkeypatch.setattr(discovery, "_tablas_por_adaptador", lambda: {})
    # Lo que vio cada barrido vive en el modulo: una prueba no puede dejarle a
    # otra una red "barrida a medias" (el escaner no daria bajas en ella).
    monkeypatch.setattr(discovery, "_ULTIMOS", {})
    monkeypatch.setattr(discovery, "_EN_CURSO", {})
    monkeypatch.setattr(discovery, "_VARIAS_IP", discovery._VariasIp())
    monkeypatch.setattr(discovery, "_SIGUIENTE", {})
    discovery.reanudar_barridos()


@pytest.fixture(autouse=True)
def _sin_llamar_a_puertos(monkeypatch):
    """La revision de puertos se conecta de verdad a los equipos: en la suite, nadie contesta."""
    import agent.port_review as pr
    monkeypatch.setattr(pr, "probar_puertos", lambda ip, puertos, **k: {int(p): pr.MUDO for p in puertos})
    monkeypatch.setattr(pr, "leer_saludo", lambda *a, **k: None)
    from api.routers import ports
    monkeypatch.setattr(ports, "leer_arp", lambda *a: {})      # la tabla de esta PC cambia de un dia a otro


@pytest.fixture(autouse=True)
def _sin_preguntar_segun_la_marca(monkeypatch):
    """La identificacion pregunta algo mas a los equipos Dahua y a los routers con LuCI: una ronda de prueba con
    uno de ellos mandaria un paquete de verdad. Quien prueba la respuesta pone su propio doble."""
    import agent.identity_service as identity
    monkeypatch.setattr(identity, "dahua_info", lambda ip: [])
    monkeypatch.setattr(identity, "router_luci", lambda ip, port, es_cudy: [])


@pytest.fixture(autouse=True)
def _sin_sondas_de_internet(monkeypatch):
    """La vigilancia de internet y el Wi-Fi leen y sondean de verdad: en la suite,
    una app montada entera ve una PC sin red. Quien los prueba pasa sus sondas."""
    import agent.internet_monitor as im
    import agent.wifi_info as wifi
    reales = im.Sondas

    def sin_red(**sondas):
        if "entorno" in sondas:
            return reales(**sondas)
        return reales(entorno=lambda: {"gateway": None, "cidr": None, "medium": None,
                                       "iface": None, "dns": []},
                      router=lambda ip: (False, None), internet=lambda: (False, None),
                      perdida=lambda: None, dns=lambda s: (None, None), portal=lambda: None)
    monkeypatch.setattr(im, "Sondas", sin_red)
    monkeypatch.setattr(wifi, "_Wlan", _WlanAusente)


class _WlanAusente:
    def __enter__(self):
        from agent.wifi_info import WifiError
        raise WifiError("no_windows")

    def __exit__(self, *_):
        return False


@pytest.fixture
def db(tmp_path):
    from db.database import Database
    d = Database(str(tmp_path / "test.db"))
    d.init()
    return d


@pytest.fixture
def repos(db):
    from db.repositories import (
        AlertRepository, ConnectionEventRepository, DeviceRepository,
        RuleRepository, SettingsRepository,
    )
    return {
        "dev": DeviceRepository(db),
        "ev": ConnectionEventRepository(db),
        "al": AlertRepository(db),
        "rule": RuleRepository(db),
        "set": SettingsRepository(db),
    }


@pytest.fixture
def app(tmp_path, monkeypatch):
    """App FastAPI con BD y logs temporales, sin auto-escaneo ni auth (para los tests)."""
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "false")
    monkeypatch.setenv("LANMGR_AUTH_REQUIRED", "false")
    monkeypatch.setenv("LANMGR_DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("LANMGR_LOG_DIR", str(tmp_path / "logs"))
    from api.app import create_app
    from api.config import Config
    return create_app(Config.load())


@pytest.fixture
def app_auth(tmp_path, monkeypatch):
    """App con autenticacion REQUERIDA (para los tests de login)."""
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "false")
    monkeypatch.setenv("LANMGR_AUTH_REQUIRED", "true")
    monkeypatch.setenv("LANMGR_DB_PATH", str(tmp_path / "api_auth.db"))
    monkeypatch.setenv("LANMGR_LOG_DIR", str(tmp_path / "logs"))
    from api.app import create_app
    from api.config import Config
    return create_app(Config.load())


@pytest.fixture
async def client_auth(app_auth):
    import httpx
    transport = httpx.ASGITransport(app=app_auth)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def client(app):
    """Cliente HTTP en proceso (httpx ASGITransport), sin abrir puertos."""
    import httpx
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def seed():
    """Devuelve una funcion para sembrar dispositivos via el repositorio de la app."""
    def _seed(app, mac="AA:BB:CC:00:11:22", ip="192.168.1.10", hostname="host",
              vendor="Cisco Systems, Inc", dtype="Red (Cisco)", random_mac=False):
        return app.state.device_repo.upsert_seen(
            mac=mac, ip=ip, hostname=hostname, vendor=vendor,
            device_type=dtype, is_random_mac=random_mac,
        )
    return _seed
