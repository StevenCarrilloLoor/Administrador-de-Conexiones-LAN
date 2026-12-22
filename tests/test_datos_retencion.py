"""Esquema versionado, consultas acotadas y retencion de la base de datos."""
from datetime import datetime, timedelta, timezone

import pytest

from db.database import BASE_SCHEMA_VERSION, Database
from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DeviceMetricRepository,
    DeviceRepository,
    iso,
)


def _indices(db) -> set[str]:
    with db.connect() as c:
        return {row[0] for row in c.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
        ).fetchall()}


# --------------------------------------------------------------------------- #
# Esquema y migraciones
# --------------------------------------------------------------------------- #
def test_base_nueva_queda_en_la_ultima_version(db):
    assert db.schema_version() == BASE_SCHEMA_VERSION
    # Los indices de la ultima version deben existir tambien en una base nueva:
    # si solo estuvieran en la migracion, una instalacion limpia se quedaria sin ellos.
    assert {"idx_events_device_time", "idx_metrics_time", "idx_alerts_ack_time"} <= _indices(db)


def test_una_base_antigua_se_migra_sin_perder_datos(tmp_path):
    ruta = str(tmp_path / "antigua.db")
    db = Database(ruta)
    db.init()
    devices = DeviceRepository(db)
    devices.upsert_seen(mac="AA:BB:CC:00:00:01", ip="192.168.1.5", hostname="pc",
                        vendor="Intel", device_type=None, is_random_mac=False)

    # Simular una instalacion de la version anterior: sin los indices nuevos y
    # con la version del esquema marcada en 3.
    with db.connect() as c:
        for indice in ("idx_events_device_time", "idx_metrics_time", "idx_alerts_ack_time"):
            c.execute(f"DROP INDEX IF EXISTS {indice}")
        c.execute("PRAGMA user_version = 3")
    assert db.schema_version() == 3

    Database(ruta).init()      # arranque de la version nueva

    migrada = Database(ruta)
    assert migrada.schema_version() == BASE_SCHEMA_VERSION
    assert {"idx_events_device_time", "idx_metrics_time", "idx_alerts_ack_time"} <= _indices(migrada)
    assert DeviceRepository(migrada).count() == 1, "la migracion no puede perder datos"


def test_reiniciar_es_idempotente(db):
    for _ in range(3):
        db.init()
    assert db.schema_version() == BASE_SCHEMA_VERSION


def test_comprobacion_de_integridad(db):
    assert db.integrity_ok() is True


def test_maybe_vacuum_no_compacta_sin_espacio_que_recuperar(db):
    # VACUUM bloquea el archivo entero: no debe ejecutarse por costumbre.
    assert db.maybe_vacuum(min_free_pages=512) is False


# --------------------------------------------------------------------------- #
# Ultima metrica por dispositivo
# --------------------------------------------------------------------------- #
def test_latest_map_devuelve_la_medicion_mas_reciente(db):
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    uno = devices.upsert_seen(mac="AA:BB:CC:00:00:01", ip="192.168.1.5", hostname=None,
                              vendor=None, device_type=None, is_random_mac=False).device_id
    dos = devices.upsert_seen(mac="AA:BB:CC:00:00:02", ip="192.168.1.6", hostname=None,
                              vendor=None, device_type=None, is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)

    metrics.add(uno, reachable=False, latency_ms=None, packet_loss_pct=100.0,
                ts=ahora - timedelta(minutes=10))
    metrics.add(uno, reachable=True, latency_ms=3.5, packet_loss_pct=0.0, ts=ahora)
    metrics.add(dos, reachable=True, latency_ms=9.1, packet_loss_pct=0.0,
                ts=ahora - timedelta(minutes=5))

    ultimo = metrics.latest_map()
    assert ultimo[uno]["latency_ms"] == 3.5
    assert ultimo[uno]["reachable"] is True
    assert ultimo[dos]["latency_ms"] == 9.1

    solo_uno = metrics.latest_map(uno)
    assert set(solo_uno) == {uno}


def test_latest_map_ignora_dispositivos_sin_mediciones(db):
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    devices.upsert_seen(mac="AA:BB:CC:00:00:09", ip="192.168.1.9", hostname=None,
                        vendor=None, device_type=None, is_random_mac=False)
    assert metrics.latest_map() == {}


# --------------------------------------------------------------------------- #
# Historial acotado con evento de arrastre
# --------------------------------------------------------------------------- #
def test_la_ventana_conserva_el_inicio_de_una_sesion_antigua(db):
    """Un equipo encendido desde hace un mes debe seguir mostrando su hora real
    de conexion aunque el historial se consulte con una ventana corta."""
    devices, events = DeviceRepository(db), ConnectionEventRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:01", ip="192.168.1.5", hostname=None,
                                    vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)
    inicio_antiguo = ahora - timedelta(days=30)
    events.add(device_id, "connected", detail="IP 192.168.1.5", ts=inicio_antiguo)

    acotado = events.map_by_device(window_days=8)

    assert device_id in acotado, "sin el evento de arrastre se perderia la sesion abierta"
    assert len(acotado[device_id]) == 1
    assert acotado[device_id][0]["timestamp"] == iso(inicio_antiguo)


def test_la_ventana_descarta_el_historial_viejo_pero_deja_uno_por_equipo(db):
    devices, events = DeviceRepository(db), ConnectionEventRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:01", ip="192.168.1.5", hostname=None,
                                    vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)
    for dias in (40, 30, 20, 10):                      # fuera de la ventana
        events.add(device_id, "connected", ts=ahora - timedelta(days=dias))
        events.add(device_id, "disconnected", ts=ahora - timedelta(days=dias, hours=-1))
    events.add(device_id, "connected", ts=ahora - timedelta(days=2))   # dentro

    completo = events.map_by_device()
    acotado = events.map_by_device(window_days=8)

    assert len(completo[device_id]) == 9
    # 1 dentro de la ventana + 1 de arrastre.
    assert len(acotado[device_id]) == 2
    assert acotado[device_id][-1]["timestamp"] == iso(ahora - timedelta(days=2))
    # Y sigue en orden cronologico.
    marcas = [item["timestamp"] for item in acotado[device_id]]
    assert marcas == sorted(marcas)


def test_la_ventana_mantiene_separados_los_dispositivos(db):
    devices, events = DeviceRepository(db), ConnectionEventRepository(db)
    ahora = datetime.now(timezone.utc)
    ids = []
    for indice in range(3):
        did = devices.upsert_seen(mac=f"AA:BB:CC:00:00:0{indice}", ip=f"192.168.1.{indice}",
                                  hostname=None, vendor=None, device_type=None,
                                  is_random_mac=False).device_id
        ids.append(did)
        events.add(did, "connected", ts=ahora - timedelta(days=25))
    acotado = events.map_by_device(window_days=8)
    assert set(acotado) == set(ids)
    assert all(len(v) == 1 for v in acotado.values())


# --------------------------------------------------------------------------- #
# Retencion de alertas
# --------------------------------------------------------------------------- #
def test_las_alertas_sin_leer_tienen_techo(db):
    alerts = AlertRepository(db)
    ahora = datetime.now(timezone.utc)
    for indice in range(250):
        alerts.add("new_device", f"aviso {indice}", severity="info",
                   ts=ahora - timedelta(minutes=250 - indice))
    assert alerts.unack_count() == 250

    borradas = alerts.prune_excess(keep=100)

    assert borradas == 150
    assert alerts.unack_count() == 100
    # Se conservan las mas recientes, que son las utiles.
    recientes = alerts.list_recent(limit=1)
    assert recientes[0]["message"] == "aviso 249"


def test_prune_excess_respeta_un_minimo_razonable(db):
    alerts = AlertRepository(db)
    for indice in range(20):
        alerts.add("new_device", f"aviso {indice}")
    assert alerts.prune_excess(keep=1) == 0     # el minimo interno es 100
    assert alerts.unack_count() == 20


def test_las_alertas_vistas_y_viejas_se_purgan(db):
    alerts = AlertRepository(db)
    ahora = datetime.now(timezone.utc)
    vieja_vista = alerts.add("new_device", "vieja", ts=ahora - timedelta(days=60))
    alerts.add("new_device", "vieja sin leer", ts=ahora - timedelta(days=60))
    alerts.acknowledge(vieja_vista)

    assert alerts.prune_older_than(30) == 1
    assert alerts.unack_count() == 1, "una alerta sin leer no se borra por antigua"


# --------------------------------------------------------------------------- #
# Configuracion
# --------------------------------------------------------------------------- #
def test_configuracion_invalida_da_un_error_claro(monkeypatch):
    from api.config import Config
    monkeypatch.setenv("LANMGR_PORT", "no-es-un-numero")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "server.port" in str(exc.value)


def test_configuracion_fuera_de_rango_se_acota(monkeypatch):
    from api.config import Config
    monkeypatch.setenv("LANMGR_INTERVAL", "0")        # saturaria la red
    monkeypatch.setenv("LANMGR_ONLINE_TTL", "999999")
    cfg = Config.load()
    assert cfg.scan_interval == 5
    assert cfg.online_ttl == 86400


def test_configuracion_por_defecto_es_local_y_autenticada(monkeypatch):
    from api.config import Config
    for clave in ("LANMGR_HOST", "LANMGR_AUTH_REQUIRED", "LANMGR_PORT"):
        monkeypatch.delenv(clave, raising=False)
    cfg = Config.load()
    assert cfg.host == "127.0.0.1"
    assert cfg.auth_required is True
    assert cfg.exposed_on_lan is False
