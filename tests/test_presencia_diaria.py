"""Presencia diaria: la barra de 30/90 dias de cada equipo.

Cada seccion cubre una pieza con su caso bueno y su caso limite. Nada sale a la
red: el barrido se sustituye, y tanto el reloj (de pared y monotono) como la
zona horaria se inyectan, asi que ninguna prueba depende de la hora ni de la
zona de la maquina que la ejecuta.
"""
from __future__ import annotations

import ipaddress
import sqlite3
import types
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

import agent.scanner_service as ss
import api.routers.devices as devices_router
import db.repositories as repositories
from agent import presence_daily as pd
from agent.discovery import DiscoveredDevice
from agent.interfaces import ActiveSubnet
from agent.routed_presence import RoutedSubnet
from agent.scanner_service import ScannerService
from db.database import BASE_SCHEMA_VERSION, Database
from db.repositories import (
    ConnectionEventRepository,
    DailyPresenceRepository,
    DeviceMetricRepository,
    DeviceRepository,
    iso,
)

QUITO = timezone(timedelta(hours=-5))            # la zona del usuario, sin cambio de hora
MADRID = timezone(timedelta(hours=2))            # verano en la peninsula
# Marca REAL del ultimo evento de la base del usuario: las 17:30 del 1 de agosto
# en Quito y ya las 00:30 del 2 de agosto en Madrid.
MARCA = datetime.fromisoformat("2026-08-01T22:30:41.355448+00:00")
HOY, AYER = "2026-08-01", "2026-07-31"


def _utc(texto: str) -> datetime:
    return datetime.fromisoformat(texto).replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Dobles: reloj, red y lecturas
# --------------------------------------------------------------------------- #
class _Reloj(datetime):
    """Hora de pared controlable (sustituye a `datetime` en el modulo probado)."""
    actual = MARCA

    @classmethod
    def now(cls, tz=None):
        return cls.actual


class _Tiempo:
    """Reloj de pared y reloj monotono del escaner, movidos a mano."""

    def __init__(self, monkeypatch, inicio: datetime = MARCA):
        _Reloj.actual = inicio
        self.mono = 1000.0
        monkeypatch.setattr(ss, "datetime", _Reloj)
        monkeypatch.setattr(ss, "time", types.SimpleNamespace(monotonic=lambda: self.mono))
        # Las purgas de los repositorios calculan su corte con este reloj.
        monkeypatch.setattr(repositories, "utcnow", lambda: _Reloj.actual)

    def avanzar(self, segundos: float, pared: float | None = None) -> None:
        """Avanza ambos relojes; `pared` permite que el de pared vaya por libre."""
        self.mono += segundos
        _Reloj.actual = _Reloj.actual + timedelta(
            seconds=segundos if pared is None else pared)

    @property
    def ahora(self) -> datetime:
        return _Reloj.actual


CASA = ActiveSubnet(iface="wifi", local_ip="192.168.100.106", cidr="192.168.100.0/24",
                    gateway="192.168.100.1", host_count=254)


def _equipo(mac, ip):
    return DiscoveredDevice(mac=mac, ip=ip, iface="eth0", vendor="Cisco Systems, Inc",
                            hostname=None, device_type="Red")


ROUTER = _equipo("28:DE:E5:D0:08:91", "192.168.100.1")
TV = _equipo("38:A5:C9:D0:4A:67", "192.168.100.80")
MOVIL = _equipo("4E:D1:20:00:00:22", "192.168.100.139")
# La red de casa tal como la guarda scan_runs: rango @ MAC del gateway.
RED_CASA = "192.168.100.0/24@28:DE:E5:D0:08:91"
# OTRA red fisica con el MISMO rango (el de fabrica de los routers Huawei).
OTRO_ROUTER = _equipo("F4:F2:6D:11:22:33", "192.168.100.1")
VECINO = _equipo("9C:9C:1F:00:00:44", "192.168.100.50")


def _red(monkeypatch, presentes, subnets=(CASA,)):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: list(subnets))
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: list(presentes))


def _servicio(db, **kwargs):
    """Escaner con TTL 90 s e intervalo 30 s (tope del intervalo: 150 s) en Quito."""
    kwargs.setdefault("online_ttl", 90)
    kwargs.setdefault("interval_seconds", 30)
    kwargs.setdefault("local_tz", QUITO)
    return ScannerService(db, **kwargs)


def _conocido(db, mac, ip, visto: datetime, gateway=ROUTER.mac) -> int:
    """Equipo ya inventariado y visto por ultima vez en `visto`, en la red de casa.

    `gateway=None` es una fila anterior a esta version: aun sin red anotada.
    """
    dev = DeviceRepository(db).upsert_seen(mac, ip, None, None, None, False,
                                           seen_at=visto).device_id
    if gateway:
        DailyPresenceRepository(db).set_gateways([(gateway, dev)])
    return dev


def _tramo(repo, run_id, momento: datetime, *, extend: bool, redes=RED_CASA):
    """Tramo de escaneo en el que se observo la red de casa."""
    return repo.touch_run(run_id, momento, extend=extend, networks=redes)


def _redes(db):
    with db.connect() as c:
        return [tuple(row) for row in c.execute(
            "SELECT started_at, last_cycle_at, networks FROM scan_runs ORDER BY id").fetchall()]


def _fila(db, mac, dia=HOY):
    with db.connect() as c:
        row = c.execute(
            "SELECT dd.* FROM device_daily dd JOIN devices d ON d.id = dd.device_id"
            " WHERE d.mac = ? AND dd.day = ?", (mac, dia),
        ).fetchone()
    return dict(row) if row else None


def _tiempos(db, mac, dia=HOY):
    fila = _fila(db, mac, dia)
    return (fila["online_ms"], fila["observed_ms"]) if fila else None


def _filas(db) -> int:
    with db.connect() as c:
        return int(c.execute("SELECT COUNT(*) FROM device_daily").fetchone()[0])


def _tramos(db):
    with db.connect() as c:
        return [tuple(row) for row in c.execute(
            "SELECT started_at, last_cycle_at FROM scan_runs ORDER BY id").fetchall()]


def _ciclos(svc, tiempo, cuantos=1, paso=30):
    for _ in range(cuantos):
        tiempo.avanzar(paso)
        svc.scan_once()


# --------------------------------------------------------------------------- #
# 1) Esquema v5: base nueva y migracion desde la v4
# --------------------------------------------------------------------------- #
def _columnas(db, tabla):
    with db.connect() as c:
        return {row["name"]: row for row in c.execute(f"PRAGMA table_info({tabla})").fetchall()}


def test_una_base_nueva_nace_en_v5_con_las_tablas_diarias(db):
    # v5 trajo estas tablas; versiones posteriores las conservan.
    assert BASE_SCHEMA_VERSION >= 5 and db.schema_version() == BASE_SCHEMA_VERSION
    columnas = _columnas(db, "device_daily")
    assert list(columnas) == [
        "day", "device_id", "online_ms", "observed_ms", "blocked_ms", "connections",
        "estimated", "samples", "icmp_ok", "tcp_ok", "silent",
        "latency_p50_ms", "latency_p95_ms", "latency_max_ms",
    ]
    # Sin NOT NULL DEFAULT 0, `col + excluded.col` da NULL si la otra parte
    # (ciclo o salud) creo la fila antes.
    for nombre in ("online_ms", "observed_ms", "blocked_ms", "connections", "estimated",
                   "samples", "icmp_ok", "tcp_ok", "silent"):
        assert columnas[nombre]["notnull"] == 1 and columnas[nombre]["dflt_value"] == "0", nombre
    # Clave (dia, equipo): las filas de hoy quedan contiguas.
    assert [(c["name"], c["pk"]) for c in columnas.values() if c["pk"]] == [
        ("day", 1), ("device_id", 2)]
    with db.connect() as c:
        ddl = c.execute("SELECT sql FROM sqlite_master WHERE name = 'device_daily'").fetchone()[0]
    assert "WITHOUT ROWID" in ddl.upper()
    tramos = _columnas(db, "scan_runs")
    assert list(tramos) == ["id", "started_at", "last_cycle_at", "networks"]
    assert tramos["networks"]["notnull"] == 1 and tramos["networks"]["dflt_value"] == "''"
    redes = _columnas(db, "device_networks")
    assert list(redes) == ["device_id", "gateway_mac"] and redes["device_id"]["pk"] == 1


def test_una_base_v4_existente_se_migra_sin_perder_datos(tmp_path):
    ruta = str(tmp_path / "v4.db")
    antigua = Database(ruta)
    antigua.init()
    dev = _conocido(antigua, TV.mac, TV.ip, MARCA)
    ConnectionEventRepository(antigua).add(dev, "connected", ts=MARCA)
    # Una instalacion de la version anterior: sin las tablas nuevas y en v4.
    with antigua.connect() as c:
        c.execute("DROP TABLE device_daily")
        c.execute("DROP TABLE scan_runs")
        c.execute("DROP TABLE device_networks")
        c.execute("PRAGMA user_version = 4")
    assert antigua.schema_version() == 4

    migrada = Database(ruta)
    migrada.init()                      # arranque de la version nueva
    migrada.init()                      # y otro mas: idempotente

    assert migrada.schema_version() == BASE_SCHEMA_VERSION
    assert "online_ms" in _columnas(migrada, "device_daily")
    assert "networks" in _columnas(migrada, "scan_runs")
    assert "gateway_mac" in _columnas(migrada, "device_networks")
    assert DeviceRepository(migrada).count() == 1
    assert len(ConnectionEventRepository(migrada).list_for_device(dev)) == 1
    # Y la tabla nueva ya admite la suma de un ciclo sobre ese equipo.
    DailyPresenceRepository(migrada).add_cycle([(HOY, 30000, 30000, 0, 0, dev)])
    assert _tiempos(migrada, TV.mac) == (30000, 30000)


# --------------------------------------------------------------------------- #
# 2) Dia local: depende de donde esta la PC, no de UTC
# --------------------------------------------------------------------------- #
def test_la_misma_marca_cae_en_dias_distintos_segun_la_zona():
    assert pd.local_day(MARCA, QUITO) == "2026-08-01"
    assert pd.local_day(MARCA, MADRID) == "2026-08-02"
    assert pd.local_day(MARCA, timezone.utc) == "2026-08-01"
    # El dia local de Quito va de las 05:00 UTC a las 05:00 UTC del siguiente.
    assert pd.day_bounds("2026-08-01", QUITO) == (
        _utc("2026-08-01T05:00:00"), _utc("2026-08-02T05:00:00"))
    assert pd.last_days("2026-08-01", 3) == ["2026-07-30", "2026-07-31", "2026-08-01"]


def test_un_tramo_que_cruza_la_medianoche_local_se_reparte_entre_dos_dias():
    """Caso limite: de 23:00 a 01:00 de Quito es una hora de cada dia."""
    inicio, fin = _utc("2026-07-31T04:00:00"), _utc("2026-07-31T06:00:00")
    assert list(pd.split_by_day(inicio, fin, QUITO)) == [
        ("2026-07-30", 3_600_000), ("2026-07-31", 3_600_000)]
    # En UTC ese mismo tramo cabe entero en el 31.
    assert list(pd.split_by_day(inicio, fin, timezone.utc)) == [("2026-07-31", 7_200_000)]


class _ConCambioDeHora(tzinfo):
    """UTC+1 hasta las 02:00 del 29/3/2026 y UTC+2 despues (sin depender de tzdata)."""
    _SALTO_UTC = datetime(2026, 3, 29, 1, 0)

    def utcoffset(self, dt):
        verano = dt.replace(tzinfo=None) >= datetime(2026, 3, 29, 3, 0)
        return timedelta(hours=2 if verano else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def fromutc(self, dt):
        verano = dt.replace(tzinfo=None) >= self._SALTO_UTC
        return (dt + timedelta(hours=2 if verano else 1)).replace(tzinfo=self)


def test_un_dia_con_cambio_de_hora_dura_23_horas():
    """Caso limite: el dia local no siempre tiene 86 400 s."""
    zona = _ConCambioDeHora()
    inicio, fin = pd.day_bounds("2026-03-29", zona)
    assert (inicio, fin) == (_utc("2026-03-28T23:00:00"), _utc("2026-03-29T22:00:00"))
    informe = pd.presence_report(
        {"id": 1, "first_seen": "2026-03-01T00:00:00+00:00"},
        {"2026-03-29": {"online_ms": 41_400_000, "observed_ms": 82_800_000}},
        days=3, now=_utc("2026-03-30T12:00:00"), tz=zona,
    )
    dia = informe["series"][1]
    assert (dia["day"], dia["day_seconds"]) == ("2026-03-29", 82800)
    assert (dia["online_pct_of_day"], dia["absent_pct_of_day"],
            dia["nodata_pct_of_day"]) == (50.0, 50.0, 0.0)
    assert informe["series"][0]["day_seconds"] == 86400


def test_el_ciclo_se_apunta_al_dia_local_de_la_zona_inyectada(db, tmp_path, monkeypatch):
    """La marca real 22:30:41 UTC es 1 de agosto en Quito y 2 de agosto en Madrid."""
    otra = Database(str(tmp_path / "madrid.db"))
    otra.init()
    for base, zona, dia in ((db, QUITO, "2026-08-01"), (otra, MADRID, "2026-08-02")):
        tiempo = _Tiempo(monkeypatch, MARCA - timedelta(seconds=30))
        _red(monkeypatch, [ROUTER, TV])
        svc = _servicio(base, local_tz=zona)
        svc.scan_once()
        _ciclos(svc, tiempo)
        assert tiempo.ahora == MARCA
        assert _tiempos(base, TV.mac, dia) == (30000, 30000), zona
        assert _filas(base) == 2, "solo el dia local, ningun otro"


# --------------------------------------------------------------------------- #
# 3) Suma por ciclo
# --------------------------------------------------------------------------- #
def test_un_equipo_en_linea_suma_el_intervalo_como_en_linea_y_observado(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)

    svc.scan_once()
    assert _filas(db) == 0, "primer ciclo tras arrancar: no hay intervalo que medir"
    _ciclos(svc, tiempo, 2)

    fila = _fila(db, TV.mac)
    assert (fila["online_ms"], fila["observed_ms"], fila["blocked_ms"]) == (60000, 60000, 0)
    assert fila["estimated"] == 0 and fila["connections"] == 0
    assert _tiempos(db, ROUTER.mac) == (60000, 60000)


def test_un_equipo_bloqueado_acumula_tambien_tiempo_bloqueado(db, monkeypatch):
    """Caso limite: el bloqueo solo cuenta mientras el equipo esta en linea."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)
    svc.devices.set_blocked(svc.devices.get_by_mac(TV.mac)["id"], True)
    _ciclos(svc, tiempo, 2)

    assert _fila(db, TV.mac)["blocked_ms"] == 60000
    assert _fila(db, TV.mac)["online_ms"] == 90000
    assert _fila(db, ROUTER.mac)["blocked_ms"] == 0


def test_un_ausente_en_una_red_observada_cuenta_como_observado(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _conocido(db, MOVIL.mac, MOVIL.ip, MARCA - timedelta(hours=2))
    _red(monkeypatch, [ROUTER, TV])            # el router contesta: la red se ve
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)

    assert _tiempos(db, MOVIL.mac) == (0, 60000), "ausente demostrable: observado sin en linea"


def test_en_una_red_que_no_se_pudo_observar_no_se_cuenta_nada(db, monkeypatch):
    """Nadie contesta (ni el router): no ver al movil no prueba que no este."""
    tiempo = _Tiempo(monkeypatch)
    _conocido(db, MOVIL.mac, MOVIL.ip, MARCA - timedelta(hours=2))
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)
    antes_movil, antes_tv = _tiempos(db, MOVIL.mac), _tiempos(db, TV.mac)
    assert antes_movil == (0, 30000)

    _red(monkeypatch, [])                       # barrido ciego
    _ciclos(svc, tiempo, 3)                     # 90 s: la TV sigue dentro del TTL
    assert _tiempos(db, MOVIL.mac) == antes_movil
    assert _tiempos(db, TV.mac) == (antes_tv[0] + 90000, antes_tv[1] + 90000)
    en_el_ttl = _tiempos(db, TV.mac)
    _ciclos(svc, tiempo, 4)                     # ya fuera del TTL y la red sigue ciega
    assert _tiempos(db, TV.mac) == en_el_ttl, "ni en linea ni ausente: sin datos"
    assert _tiempos(db, MOVIL.mac) == antes_movil


def test_un_barrido_parcial_sin_el_gateway_tampoco_prueba_ausencias(db, monkeypatch):
    """Caso limite: contesta la TV pero no el router (el canario de la red)."""
    tiempo = _Tiempo(monkeypatch)
    _conocido(db, MOVIL.mac, MOVIL.ip, MARCA - timedelta(hours=2))
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _red(monkeypatch, [TV])
    _ciclos(svc, tiempo, 2)

    assert _tiempos(db, MOVIL.mac) is None
    assert _tiempos(db, TV.mac) == (60000, 60000), "lo que SI se ve cuenta siempre"


class _Enrutada:
    """Presencia enrutada simulada: la ruta esta puesta y su siguiente salto es el router."""

    def __init__(self):
        self.vistos = []
        self.status = {"routes": [{"cidr": "10.1.1.0/24", "gateway": "192.168.100.1",
                                   "installed": True}]}

    def probe_known(self, rows):
        return list(self.vistos)

    def start(self):
        pass

    def stop(self):
        pass


REMOTO = _equipo("7E:1F:B6:D0:30:D1", "10.1.1.146")


def test_en_una_red_enrutada_solo_cuentan_los_avistamientos(db, monkeypatch):
    """Que un equipo no conteste por TCP detras de otro router no prueba que no este."""
    tiempo = _Tiempo(monkeypatch)
    _conocido(db, REMOTO.mac, REMOTO.ip, MARCA - timedelta(hours=2))
    enrutada = _Enrutada()
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db, routed_presence=enrutada)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    assert svc.status["blind_networks"] == [], "la red enrutada SI figura como observada"
    assert _tiempos(db, REMOTO.mac) is None, "sin respuesta: sin datos, no ausencia"

    enrutada.vistos = [REMOTO]                 # ahora contesta a la sonda
    _ciclos(svc, tiempo)
    assert _tiempos(db, REMOTO.mac) == (30000, 30000)


def test_una_ip_nula_o_de_una_red_que_no_se_mira_no_cuenta_como_ausente(db, monkeypatch):
    """Los 42 equipos de la otra red del usuario no estan "ausentes": no se miran."""
    tiempo = _Tiempo(monkeypatch)
    hace = MARCA - timedelta(days=2)
    _conocido(db, "AA:BB:CC:00:00:01", None, hace)                 # IP nula
    _conocido(db, "AA:BB:CC:00:00:02", "192.168.0.50", hace)       # otra red, no listada
    _conocido(db, "AA:BB:CC:00:00:03", "no-es-una-ip", hace)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 3)

    for mac in ("AA:BB:CC:00:00:01", "AA:BB:CC:00:00:02", "AA:BB:CC:00:00:03"):
        assert _tiempos(db, mac) is None, mac
    assert _filas(db) == 2

    # Por eso hay un predicado estricto aparte: el de las bajas dice "si" cuando
    # no sabe, que es lo prudente para no retener una baja pero no para esto.
    local = ipaddress.ip_network("192.168.100.0/24")
    ciclo = ss._Cycle(now=MARCA, summary={}, observed=[local], observed_local=[local],
                      observed_ids=[(local, ROUTER.mac)])
    for ip in (None, "192.168.0.50", "no-es-una-ip"):
        assert svc._observable(ciclo, ip) is True
        assert svc._absence_provable(ciclo, ip, ROUTER.mac) is False
    assert svc._absence_provable(ciclo, "192.168.100.139", ROUTER.mac) is True
    # Y ademas tiene que ser la misma red fisica: el rango solo no basta.
    assert svc._absence_provable(ciclo, "192.168.100.139", OTRO_ROUTER.mac) is False
    assert svc._absence_provable(ciclo, "192.168.100.139", None) is False


# --------------------------------------------------------------------------- #
# 4) Intervalos que no se pueden contar: tope y saltos de reloj
# --------------------------------------------------------------------------- #
def test_un_intervalo_mayor_que_el_tope_se_descarta_entero(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)                         # tope = 90 + 2 * 30 = 150 s
    svc.scan_once()
    _ciclos(svc, tiempo, paso=150)
    assert _tiempos(db, TV.mac) == (150000, 150000), "justo en el tope: cuenta"

    _ciclos(svc, tiempo, paso=151)
    assert _tiempos(db, TV.mac) == (150000, 150000), "no se recorta a 150 s: es sin datos"
    _ciclos(svc, tiempo)
    assert _tiempos(db, TV.mac) == (180000, 180000), "el siguiente ciclo vuelve a contar"


def test_un_salto_del_reloj_descarta_el_intervalo_y_deja_aviso(db, monkeypatch, caplog):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)
    assert _tiempos(db, TV.mac) == (30000, 30000)

    with caplog.at_level("WARNING", logger="lanmanager.scanner"):
        tiempo.avanzar(30, pared=3630)          # la hora de pared salta una hora adelante
        svc.scan_once()
    assert "el reloj salto" in caplog.text
    assert _tiempos(db, TV.mac) == (30000, 30000)

    caplog.clear()
    with caplog.at_level("WARNING", logger="lanmanager.scanner"):
        tiempo.avanzar(30, pared=-1800)         # y ahora media hora hacia atras
        svc.scan_once()
    assert "el reloj salto" in caplog.text
    assert _tiempos(db, TV.mac) == (30000, 30000)


def test_una_deriva_pequena_del_reloj_no_descarta_nada(db, monkeypatch, caplog):
    """Caso limite: 4 s de diferencia (ajuste NTP) caben en la tolerancia de 5 s."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    with caplog.at_level("WARNING", logger="lanmanager.scanner"):
        tiempo.avanzar(30, pared=34)
        svc.scan_once()
    assert "el reloj salto" not in caplog.text
    assert _tiempos(db, TV.mac) == (30000, 30000), "se cuenta el intervalo monotono"


# --------------------------------------------------------------------------- #
# 5) Nada se cuenta si el ciclo no se confirma, y nada se cuenta dos veces
# --------------------------------------------------------------------------- #
def test_un_lote_que_se_deshace_no_cuenta_ni_avanza_la_marca(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)
    tramos = _tramos(db)
    original = ScannerService._batch

    @contextmanager
    def lote_que_falla_al_confirmar(self):
        with original(self) as lote:
            yield lote
            raise RuntimeError("database is locked")

    with monkeypatch.context() as parche:
        parche.setattr(ScannerService, "_batch", lote_que_falla_al_confirmar)
        tiempo.avanzar(30)
        assert "error" in svc.scan_once()
    assert _tiempos(db, TV.mac) == (30000, 30000), "lo del lote deshecho no se cuenta"
    assert _tramos(db) == tramos

    _ciclos(svc, tiempo)
    # La marca no avanzo: el ciclo siguiente mide desde el ultimo CONFIRMADO (60 s).
    assert _tiempos(db, TV.mac) == (90000, 90000)
    assert len(_tramos(db)) == 1 and _tramos(db)[0][1] == iso(tiempo.ahora)


def test_un_fallo_al_contabilizar_no_tumba_el_ciclo_ni_cuenta_dos_veces(db, monkeypatch):
    """Caso limite: falla solo el paso de presencia; el resto del ciclo se guarda."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)
    tramos = _tramos(db)

    def falla(self, rows):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as parche:
        parche.setattr(DailyPresenceRepository, "add_cycle", falla)
        _red(monkeypatch, [ROUTER, TV, MOVIL])
        tiempo.avanzar(30)
        resumen = svc.scan_once()
    assert "error" not in resumen and resumen["online_count"] == 3
    assert svc.devices.get_by_mac(MOVIL.mac) is not None, "el alta del ciclo se guardo"
    assert _tiempos(db, TV.mac) == (30000, 30000)
    assert _tramos(db) == tramos, "el tramo se deshizo junto con el resto del paso"

    _ciclos(svc, tiempo)
    assert _tiempos(db, TV.mac) == (90000, 90000), "se recupera una vez, nunca dos"
    assert len(_tramos(db)) == 1


# --------------------------------------------------------------------------- #
# 6) Conexiones: altas y reconexiones observadas, no arranques de la app
# --------------------------------------------------------------------------- #
def test_las_conexiones_cuentan_reconexiones_y_altas_observadas(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()                             # altas del arranque: no cuentan
    _ciclos(svc, tiempo)
    assert _fila(db, TV.mac)["connections"] == 0

    _red(monkeypatch, [ROUTER])
    # 270 s sin verla: baja confirmada a los 120 s y 150 s mas de ausencia, ya
    # fuera de la ventana en que las sesiones funden un silencio breve (TTL +
    # un intervalo). Con menos, la vuelta no es una conexion nueva: ver
    # tests/test_revision_datos.py (DA2).
    _ciclos(svc, tiempo, 9)
    _red(monkeypatch, [ROUTER, TV, MOVIL])      # vuelve, y aparece un equipo nuevo
    _ciclos(svc, tiempo)

    assert _fila(db, TV.mac)["connections"] == 1
    movil = _fila(db, MOVIL.mac)
    assert movil["connections"] == 1 and movil["online_ms"] == 30000
    assert _fila(db, ROUTER.mac)["connections"] == 0


def test_las_conexiones_no_cuentan_arranques_ni_la_vuelta_tras_un_hueco(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo)

    # La app se cierra una hora y arranca otro proceso: todos "reconectan".
    tiempo.avanzar(3600)
    reinicio = _servicio(db)
    resumen = reinicio.scan_once()
    assert {item["mac"] for item in resumen["reconnected"]} == {ROUTER.mac, TV.mac}
    assert _fila(db, TV.mac)["connections"] == 0, "un arranque no es una conexion"

    # Mismo proceso, pero el intervalo se descarto (PC suspendida 10 minutos).
    _red(monkeypatch, [ROUTER])
    _ciclos(reinicio, tiempo, 4)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(reinicio, tiempo, paso=600)
    assert _fila(db, TV.mac)["connections"] == 0, "tras un hueco no se sabe cuando volvio"


# --------------------------------------------------------------------------- #
# 7) La salud y el ciclo comparten fila sin pisarse
# --------------------------------------------------------------------------- #
def test_una_fila_creada_antes_por_la_salud_se_suma_sin_dar_null(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    tv = svc.devices.get_by_mac(TV.mac)["id"]
    svc.daily.upsert_health([(HOY, 12, 10, 1, 1, 3.5, 9.0, 12.0, tv)])
    assert _tiempos(db, TV.mac) == (0, 0)

    _ciclos(svc, tiempo)

    fila = _fila(db, TV.mac)
    assert (fila["online_ms"], fila["observed_ms"], fila["blocked_ms"],
            fila["connections"]) == (30000, 30000, 0, 0)
    assert (fila["samples"], fila["icmp_ok"], fila["latency_p95_ms"]) == (12, 10, 9.0)


def test_el_resumen_de_salud_no_toca_la_presencia_ya_sumada(db, monkeypatch):
    """Caso limite: el orden contrario (primero el ciclo, luego la salud)."""
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    tv = svc.devices.get_by_mac(TV.mac)["id"]

    svc.daily.upsert_health([(HOY, 5, 5, 0, 0, 2.0, 2.0, 2.0, tv)])

    fila = _fila(db, TV.mac)
    assert (fila["online_ms"], fila["observed_ms"], fila["samples"]) == (60000, 60000, 5)
    # Un equipo que ya no existe se salta sin tumbar el resto del lote.
    svc.daily.add_cycle([(HOY, 1, 1, 0, 0, 999999), (HOY, 30000, 30000, 0, 0, tv)])
    assert _tiempos(db, TV.mac) == (90000, 90000) and _filas(db) == 2


# --------------------------------------------------------------------------- #
# 8) Salud diaria: resumen idempotente por dia local
# --------------------------------------------------------------------------- #
def _muestras(db, device_id, inicio: datetime, cuantas: int, *, source="icmp",
              reachable=True, latencias=None, paso=60):
    with db.connect() as c:
        c.executemany(
            "INSERT INTO device_metrics"
            " (device_id, timestamp, reachable, latency_ms, packet_loss_pct, source)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(device_id, iso(inicio + timedelta(seconds=paso * n)), 1 if reachable else 0,
              (latencias[n] if latencias else None), None, source)
             for n in range(cuantas)],
        )


def _salud(db, mac, dia):
    fila = _fila(db, mac, dia)
    return fila and (fila["samples"], fila["icmp_ok"], fila["tcp_ok"], fila["silent"],
                     fila["latency_p50_ms"], fila["latency_p95_ms"], fila["latency_max_ms"])


def _dia_de_muestras(db, dev, base: datetime):
    """20 muestras de un dia con todas las fuentes."""
    _muestras(db, dev, base, 10, latencias=[float(n) for n in range(1, 11)])
    _muestras(db, dev, base + timedelta(hours=1), 3, source="tcp", latencias=[20.0] * 3)
    _muestras(db, dev, base + timedelta(hours=2), 2, source="tcp-routed")
    _muestras(db, dev, base + timedelta(hours=3), 4, source="presence", reachable=False)
    _muestras(db, dev, base + timedelta(hours=4), 1, reachable=False)       # ping perdido


def test_la_salud_diaria_resume_por_fuente_y_es_idempotente(db, monkeypatch):
    _Tiempo(monkeypatch, _utc("2026-08-02T15:00:00"))       # 10:00 del 2 de agosto en Quito
    svc = _servicio(db)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    _dia_de_muestras(db, dev, _utc("2026-08-01T14:00:00"))  # 09:00 del 1 de agosto

    primera = svc.rollup_health()

    # 13 latencias (1..10 y tres de 20): mediana 7, p95 20, maximo 20.
    esperado = (20, 10, 5, 4, 7.0, 20.0, 20.0)
    assert "error" not in primera
    assert _salud(db, TV.mac, "2026-08-01") == esperado
    assert _fila(db, TV.mac, "2026-08-02") is None, "un dia sin muestras no crea fila"

    svc.rollup_health()
    _servicio(db).rollup_health()                           # y otro proceso
    assert _salud(db, TV.mac, "2026-08-01") == esperado
    assert _filas(db) == 1
    assert svc.status["presence_daily"]["last_health_rollup"] == "2026-08-02T15:00:00+00:00"


def test_la_salud_asigna_cada_muestra_a_su_dia_local(db, tmp_path, monkeypatch):
    """La muestra de las 22:30:41 UTC es del 1 de agosto en Quito y del 2 en Madrid."""
    otra = Database(str(tmp_path / "madrid.db"))
    otra.init()
    for base, zona, dia, otro_dia in ((db, QUITO, "2026-08-01", "2026-08-02"),
                                      (otra, MADRID, "2026-08-02", "2026-08-01")):
        _Tiempo(monkeypatch, _utc("2026-08-02T10:00:00"))
        dev = _conocido(base, TV.mac, TV.ip, MARCA)
        _muestras(base, dev, MARCA, 1, latencias=[4.2])
        _servicio(base, local_tz=zona).rollup_health()
        assert _salud(base, TV.mac, dia) == (1, 1, 0, 0, 4.2, 4.2, 4.2), zona
        assert _fila(base, TV.mac, otro_dia) is None, zona


def test_una_purga_parcial_no_pisa_un_dia_completo(db, monkeypatch):
    """La purga rodante va dejando cada dia a medias: el resumen completo manda."""
    _Tiempo(monkeypatch, _utc("2026-08-02T15:00:00"))
    svc = _servicio(db)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    base = _utc("2026-08-01T14:00:00")
    _dia_de_muestras(db, dev, base)
    svc.rollup_health()
    completo = _salud(db, TV.mac, "2026-08-01")

    with db.connect() as c:                                 # se purga la primera mitad
        c.execute("DELETE FROM device_metrics WHERE timestamp < ?",
                  (iso(base + timedelta(hours=2)),))
    svc.rollup_health()
    assert _salud(db, TV.mac, "2026-08-01") == completo, "7 muestras no pisan a 20"

    # Caso contrario: llegan mas muestras del mismo dia y el resumen si avanza.
    _muestras(db, dev, base + timedelta(hours=5), 20, latencias=[1.0] * 20)
    svc.rollup_health()
    assert _salud(db, TV.mac, "2026-08-01")[0] == 27


def test_al_arrancar_se_recupera_lo_pendiente_y_luego_solo_hoy_y_ayer(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch, _utc("2026-08-05T15:00:00"))
    svc = _servicio(db)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    for dia in (1, 2, 3):
        _muestras(db, dev, _utc(f"2026-08-0{dia}T14:00:00"), dia, latencias=[1.0] * dia)

    svc.rollup_health()                         # primera pasada: desde la metrica mas antigua
    assert [_salud(db, TV.mac, f"2026-08-0{dia}")[0] for dia in (1, 2, 3)] == [1, 2, 3]

    # En regimen solo se repasan hoy y ayer: una muestra tardia del dia 1 no se lee.
    _muestras(db, dev, _utc("2026-08-01T16:00:00"), 5, latencias=[1.0] * 5)
    _muestras(db, dev, _utc("2026-08-04T16:00:00"), 2, latencias=[1.0] * 2)
    svc.rollup_health()
    assert _salud(db, TV.mac, "2026-08-01")[0] == 1
    assert _salud(db, TV.mac, "2026-08-04")[0] == 2

    # Otro arranque, dos dias despues: retoma desde el ultimo dia ya resumido.
    tiempo.avanzar(2 * 86400)
    _muestras(db, dev, _utc("2026-08-04T18:00:00"), 3, latencias=[1.0] * 3)
    _muestras(db, dev, _utc("2026-08-05T18:00:00"), 4, latencias=[1.0] * 4)
    _servicio(db).rollup_health()
    assert _salud(db, TV.mac, "2026-08-04")[0] == 5
    assert _salud(db, TV.mac, "2026-08-05")[0] == 4
    assert _salud(db, TV.mac, "2026-08-01")[0] == 1, "no retrocede mas alla de lo resumido"


class _Salud:
    """Servicio de salud minimo: solo lo que usan la purga y el planificador."""

    def __init__(self, db):
        self.metrics = DeviceMetricRepository(db)

    def refresh(self, ids=None):
        return {"status": "ok"}


def test_la_purga_resume_la_salud_antes_de_borrar_las_muestras(db, monkeypatch):
    _Tiempo(monkeypatch, _utc("2026-08-10T15:00:00"))
    svc = _servicio(db, health_service=_Salud(db), metrics_retention_days=7)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    _muestras(db, dev, _utc("2026-08-02T14:00:00"), 7, latencias=[3.0] * 7)   # caducadas
    _muestras(db, dev, _utc("2026-08-09T14:00:00"), 5, latencias=[3.0] * 5)

    resultado = svc.prune_now()

    assert resultado["metrics_pruned"] == 7
    assert _salud(db, TV.mac, "2026-08-02")[0] == 7, "se resumio antes de borrarlas"
    assert _salud(db, TV.mac, "2026-08-09")[0] == 5
    svc.prune_now()                              # ya sin esas muestras: el resumen sigue ahi
    assert _salud(db, TV.mac, "2026-08-02")[0] == 7


def test_si_el_resumen_de_salud_falla_la_purga_sigue(db, monkeypatch):
    """Caso limite: la base no puede crecer sin techo porque falle un resumen."""
    _Tiempo(monkeypatch, _utc("2026-08-10T15:00:00"))
    svc = _servicio(db, health_service=_Salud(db), metrics_retention_days=7)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    _muestras(db, dev, _utc("2026-08-02T14:00:00"), 7, latencias=[3.0] * 7)

    def revienta(rows):
        raise RuntimeError("muestra ilegible")

    monkeypatch.setattr(ss, "aggregate_health", revienta)
    assert "error" in svc.rollup_health()
    resultado = svc.prune_now()

    assert "error" not in resultado and resultado["metrics_pruned"] == 7
    assert svc.status["presence_daily"]["last_health_rollup"] is None


class _Planificador:
    """Planificador que solo anota los trabajos: ningun hilo llega a ejecutarlos."""

    def __init__(self, **kwargs):
        self.trabajos = {}

    def add_job(self, func, trigger, **kwargs):
        self.trabajos[kwargs["id"]] = (func, trigger, kwargs)

    def start(self):
        pass

    def shutdown(self, wait=False):
        pass


def test_el_resumen_de_salud_se_programa_solo_con_el_escaneo_automatico(db, monkeypatch):
    _red(monkeypatch, [])
    monkeypatch.setattr(ss, "BackgroundScheduler", _Planificador)
    for activo in (True, False):
        svc = ScannerService(db, health_service=_Salud(db))
        svc.start(scan_enabled=activo)
        trabajos = svc._scheduler.trabajos
        svc.stop()
        assert ("daily_health_rollup" in trabajos) is activo
        assert ("device_health" in trabajos) is activo, "mismo criterio que la salud"
        assert "retention_prune" in trabajos, "la purga (que tambien resume) corre siempre"
        if activo:
            func, trigger, opciones = trabajos["daily_health_rollup"]
            assert func == svc.rollup_health
            assert (trigger, opciones["minutes"]) == ("interval", 15)
    # Sin servicio de salud no hay muestras que resumir.
    sin_salud = ScannerService(db)
    sin_salud.start(scan_enabled=True)
    assert "daily_health_rollup" not in sin_salud._scheduler.trabajos
    sin_salud.stop()


# --------------------------------------------------------------------------- #
# 9) Reconstruccion unica del historial previo
# --------------------------------------------------------------------------- #
def _historial_previo(db) -> int:
    """TV con tres sesiones anteriores al estreno (horas de Quito = UTC - 5)."""
    dev = _conocido(db, TV.mac, TV.ip, MARCA - timedelta(seconds=10))
    eventos = ConnectionEventRepository(db)
    eventos.add(dev, "connected", ts=_utc("2026-07-29T15:00:00"))      # 29/7 10:00
    eventos.add(dev, "disconnected", ts=_utc("2026-07-29T17:00:00"))   # 29/7 12:00
    eventos.add(dev, "connected", ts=_utc("2026-07-31T04:00:00"))      # 30/7 23:00
    eventos.add(dev, "disconnected", ts=_utc("2026-07-31T06:00:00"))   # 31/7 01:00
    eventos.add(dev, "connected", ts=_utc("2026-08-01T13:00:00"))      # hoy 08:00, sigue
    return dev


def _estimadas(db):
    with db.connect() as c:
        return [tuple(row) for row in c.execute(
            "SELECT day, online_ms, observed_ms, estimated FROM device_daily"
            " ORDER BY day, device_id").fetchall()]


def test_el_historial_previo_se_reconstruye_una_sola_vez(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _historial_previo(db)
    _conocido(db, MOVIL.mac, MOVIL.ip, MARCA - timedelta(days=3))     # sin sesiones
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)

    svc.scan_once()                              # primer arranque con v5

    esperado = [("2026-07-29", 7_200_000, 0, 1),
                ("2026-07-30", 3_600_000, 0, 1),     # la sesion cruza la medianoche local
                ("2026-07-31", 3_600_000, 0, 1)]
    assert _estimadas(db) == esperado, "solo dias anteriores al estreno; sin sesiones no hay fila"
    assert svc.status["presence_daily"]["tracking_since"] == HOY
    assert svc.status["presence_daily"]["backfilled_days"] == 3

    # Los ciclos suman al dia de estreno y nunca tocan lo reconstruido.
    _ciclos(svc, tiempo, 2)
    assert _estimadas(db)[:3] == esperado
    assert _fila(db, TV.mac)["estimated"] == 0 and _tiempos(db, TV.mac) == (60000, 60000)

    # Otro arranque, con mas historial antiguo: no se repite.
    eventos = ConnectionEventRepository(db)
    tv = svc.devices.get_by_mac(TV.mac)["id"]
    eventos.add(tv, "connected", ts=_utc("2026-07-27T15:00:00"))
    eventos.add(tv, "disconnected", ts=_utc("2026-07-27T16:00:00"))
    otro = _servicio(db)
    otro.scan_once()
    assert _estimadas(db)[:3] == esperado and _fila(db, TV.mac, "2026-07-27") is None
    assert otro.status["presence_daily"] == {
        "tracking_since": HOY, "backfilled_days": 3, "last_health_rollup": None}


def test_la_reconstruccion_no_inventa_presencia(db, monkeypatch):
    """Caso limite: en linea pero sin ninguna alta registrada -> no hay sesion real."""
    _Tiempo(monkeypatch)
    dev = _conocido(db, TV.mac, TV.ip, MARCA - timedelta(seconds=10))
    with db.connect() as c:
        c.execute("UPDATE devices SET first_seen = ? WHERE id = ?",
                  (iso(MARCA - timedelta(days=20)), dev))
    ConnectionEventRepository(db).add(dev, "ip_changed", ts=_utc("2026-07-20T15:00:00"))
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)

    svc.scan_once()

    assert _estimadas(db) == [], "antes: 20 dias 'en linea' desde first_seen"
    assert svc.status["presence_daily"] == {
        "tracking_since": HOY, "backfilled_days": 0, "last_health_rollup": None}


def test_un_fallo_en_la_reconstruccion_no_impide_escanear_y_se_reintenta(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _historial_previo(db)
    _red(monkeypatch, [ROUTER, TV])

    def revienta(self, rows, now):
        raise RuntimeError("historial ilegible")

    with monkeypatch.context() as parche:
        parche.setattr(ScannerService, "_backfill_daily", revienta)
        svc = _servicio(db)
        assert "error" not in svc.scan_once()
        _ciclos(svc, tiempo)
    assert _tiempos(db, TV.mac) == (30000, 30000), "el escaneo y la suma siguen"
    assert svc.status["presence_daily"]["tracking_since"] is None

    # Al dia siguiente arranca bien: reconstruye sin pisar lo que ya se midio.
    tiempo.avanzar(86400)
    otro = _servicio(db)
    otro.scan_once()
    assert otro.status["presence_daily"]["tracking_since"] == "2026-08-02"
    medido = _fila(db, TV.mac, HOY)
    assert (medido["online_ms"], medido["observed_ms"], medido["estimated"]) == (30000, 30000, 0)
    assert _fila(db, TV.mac, "2026-07-29")["estimated"] == 1


# --------------------------------------------------------------------------- #
# 10) Retencion propia
# --------------------------------------------------------------------------- #
def test_la_presencia_diaria_y_los_tramos_tienen_su_propia_retencion(db, monkeypatch):
    _Tiempo(monkeypatch)
    svc = _servicio(db, daily_retention_days=400, retention_days=30)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    limite = pd.shift_day(HOY, -400)
    svc.daily.add_cycle([(dia, 1000, 1000, 0, 0, dev)
                         for dia in (pd.shift_day(limite, -1), limite, HOY)])
    with db.connect() as c:
        for dias in (31, 29):
            marca = iso(MARCA - timedelta(days=dias))
            c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)",
                      (marca, marca))

    resultado = svc.prune_now()

    assert resultado["daily_pruned"] == 1 and resultado["runs_pruned"] == 1
    assert _fila(db, TV.mac, limite) is not None, "el dia 400 se conserva"
    assert _fila(db, TV.mac, pd.shift_day(limite, -1)) is None
    assert _tramos(db) == [(iso(MARCA - timedelta(days=29)),) * 2]
    # Los 30 dias de los eventos no arrastran a la presencia diaria.
    assert _fila(db, TV.mac, HOY) is not None


def test_config_de_la_retencion_diaria(tmp_path, monkeypatch):
    import api.config as config_module
    from api.config import Config

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "no-existe.ini")
    monkeypatch.delenv("LANMGR_DAILY_RETENTION_DAYS", raising=False)
    assert Config.load().daily_retention_days == 400

    monkeypatch.setenv("LANMGR_DAILY_RETENTION_DAYS", "5")
    assert Config.load().daily_retention_days == 30, "fuera de rango se acota"
    monkeypatch.setenv("LANMGR_DAILY_RETENTION_DAYS", "99999")
    assert Config.load().daily_retention_days == 3650

    ini = tmp_path / "config.ini"
    ini.write_text("[scan]\ndaily_retention_days = 90\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_FILE", ini)
    monkeypatch.delenv("LANMGR_DAILY_RETENTION_DAYS")
    assert Config.load().daily_retention_days == 90


def test_la_app_entrega_la_retencion_diaria_al_escaner(app, monkeypatch):
    assert app.state.scanner.daily_retention_days == app.state.config.daily_retention_days
    assert app.state.scanner.local_tz is None, "en produccion, la zona de la PC"


# --------------------------------------------------------------------------- #
# 11) Tramos de escaneo
# --------------------------------------------------------------------------- #
def test_los_tramos_de_escaneo_se_alargan_y_se_parten_en_los_huecos(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    t0 = tiempo.ahora
    svc.scan_once()
    assert _tramos(db) == [(iso(t0), iso(t0))], "arranque: tramo nuevo de duracion cero"

    _ciclos(svc, tiempo, 3)
    assert _tramos(db) == [(iso(t0), iso(t0 + timedelta(seconds=90)))]

    tiempo.avanzar(1000)                         # hueco: la PC estuvo suspendida
    svc.scan_once()
    t1 = tiempo.ahora
    assert _tramos(db) == [(iso(t0), iso(t0 + timedelta(seconds=90))), (iso(t1), iso(t1))]

    tiempo.avanzar(30)                           # otro proceso: tramo propio
    _servicio(db).scan_once()
    assert len(_tramos(db)) == 3
    assert svc.daily.state()["runs_since"] == iso(t0), "el primer tramo fija el inicio"


def test_tramos_observados_huecos_y_cola_en_curso():
    """Funciones puras de la linea de tiempo."""
    base = _utc("2026-08-01T00:00:00")

    def h(horas, segundos=0):
        return base + timedelta(hours=horas, seconds=segundos)

    runs = [(iso(h(2)), iso(h(4))), (iso(h(4, 60)), iso(h(6))),      # reinicio de 60 s
            (iso(h(10)), iso(h(11, 3590)))]                           # en curso
    cubierto = pd.observed_spans(runs, h(0), h(12), live_seconds=150)
    assert cubierto == [(h(2), h(4)), (h(4, 60), h(6)), (h(10), h(12))], (
        "el tramo en curso llega hasta ahora; los huecos entre tramos se respetan")
    assert pd.gaps_between(cubierto, h(0), h(12)) == [
        (h(0), h(2)), (h(4), h(4, 60)), (h(6), h(10))]
    assert pd.overlap_seconds([(h(5), h(11))], cubierto) == 2 * 3600
    # Recortado a la ventana pedida.
    assert pd.observed_spans(runs, h(3), h(5), live_seconds=150) == [
        (h(3), h(4)), (h(4, 60), h(5))]

    # Caso limite: el ultimo ciclo es viejo -> la cola SI es un hueco.
    viejo = pd.observed_spans([(iso(h(2)), iso(h(4)))], h(0), h(12), live_seconds=150)
    assert pd.gaps_between(viejo, h(0), h(12)) == [(h(0), h(2)), (h(4), h(12))]
    assert pd.gaps_between([], h(0), h(12)) == [(h(0), h(12))]
    # Tramos solapados (el reloj retrocedio) no cuentan dos veces.
    solapados = pd.observed_spans([(iso(h(1)), iso(h(5))), (iso(h(2)), iso(h(3)))],
                                  h(0), h(12), live_seconds=150)
    assert solapados == [(h(1), h(5))]


# --------------------------------------------------------------------------- #
# 12) API: forma exacta de las respuestas
# --------------------------------------------------------------------------- #
CLAVES_DIA = {
    "day", "is_today", "state", "day_seconds", "online_seconds", "absent_seconds",
    "observed_seconds", "blocked_seconds", "online_pct_of_day", "absent_pct_of_day",
    "nodata_pct_of_day", "presence_pct", "connections", "samples", "icmp_response_pct",
    "tcp_confirmed_pct", "silent_present_pct", "latency_p50_ms", "latency_p95_ms",
    "latency_max_ms",
}
CLAVES_RESUMEN = {
    "window_days", "window_seconds", "known_seconds", "observed_seconds", "online_seconds",
    "absent_seconds", "blocked_seconds", "estimated_online_seconds", "nodata_seconds",
    "presence_pct", "days_with_data", "days_present", "last_present_day",
}
ESTADOS = {"datos", "sin_datos", "estimado", "antes_de_conocerse"}


@pytest.fixture
def api_fija(app, monkeypatch):
    """La API con el reloj clavado en la marca real y la zona de Quito."""
    _Reloj.actual = MARCA
    monkeypatch.setattr(devices_router, "datetime", _Reloj)
    app.state.scanner.local_tz = QUITO
    return app


def _sembrar_semana(app) -> int:
    """Equipo visto por primera vez el 27/7 con un dia de cada clase."""
    dev = app.state.device_repo.upsert_seen(
        TV.mac, TV.ip, None, None, None, False,
        seen_at=_utc("2026-07-27T15:00:00")).device_id
    diario = app.state.daily_repo
    diario.backfill([("2026-07-28", 7_200_000, dev)], since_day="2026-07-29", days=1)
    diario.add_cycle([
        ("2026-07-29", 43_200_000, 86_400_000, 3_600_000, 3, dev),   # dia completo
        ("2026-07-30", 300_000, 300_000, 0, 0, dev),                 # 5 min observados
        (HOY, 30_000, 60_000, 0, 1, dev),                            # hoy: algo observado
    ])
    diario.upsert_health([("2026-07-29", 100, 90, 5, 5, 2.5, 8.0, 30.0, dev)])
    return dev


async def test_la_presencia_de_un_equipo_tiene_la_forma_del_contrato(client, api_fija):
    dev = _sembrar_semana(api_fija)

    r = await client.get(f"/api/devices/{dev}/presence?days=7")

    assert r.status_code == 200
    datos = r.json()
    assert set(datos) == {"device_id", "days", "today", "tracking_since", "first_seen_day",
                          "basis", "series", "summaries"}
    assert (datos["device_id"], datos["days"], datos["today"]) == (dev, 7, HOY)
    assert datos["tracking_since"] == "2026-07-29"
    assert datos["first_seen_day"] == "2026-07-27" and datos["basis"] == "arp"

    serie = datos["series"]
    assert [d["day"] for d in serie] == [
        "2026-07-26", "2026-07-27", "2026-07-28", "2026-07-29", "2026-07-30",
        "2026-07-31", "2026-08-01"], "siempre N dias, del mas antiguo a hoy"
    assert [d["is_today"] for d in serie] == [False] * 6 + [True]
    assert [d["state"] for d in serie] == [
        "antes_de_conocerse", "sin_datos", "estimado", "datos", "sin_datos",
        "sin_datos", "datos"]
    for dia in serie:
        assert set(dia) == CLAVES_DIA
        partes = (dia["online_pct_of_day"], dia["absent_pct_of_day"], dia["nodata_pct_of_day"])
        assert all(0 <= parte <= 100 for parte in partes), dia
        assert sum(partes) == pytest.approx(100, abs=1e-9), dia
        assert dia["absent_seconds"] >= 0
    por_dia = {d["day"]: d for d in serie}

    completo = por_dia["2026-07-29"]
    assert completo == {
        "day": "2026-07-29", "is_today": False, "state": "datos", "day_seconds": 86400,
        "online_seconds": 43200, "absent_seconds": 43200, "observed_seconds": 86400,
        "blocked_seconds": 3600, "online_pct_of_day": 50.0, "absent_pct_of_day": 50.0,
        "nodata_pct_of_day": 0.0, "presence_pct": 50.0, "connections": 3, "samples": 100,
        "icmp_response_pct": 90.0, "tcp_confirmed_pct": 5.0, "silent_present_pct": 5.0,
        "latency_p50_ms": 2.5, "latency_p95_ms": 8.0, "latency_max_ms": 30.0,
    }
    estimado = por_dia["2026-07-28"]
    assert (estimado["online_seconds"], estimado["absent_seconds"],
            estimado["observed_seconds"]) == (7200, 0, 0)
    assert (estimado["online_pct_of_day"], estimado["absent_pct_of_day"],
            estimado["nodata_pct_of_day"]) == (8.3, 0.0, 91.7), "lo no visto es sin datos"
    assert estimado["presence_pct"] is None
    antes = por_dia["2026-07-26"]
    assert (antes["online_seconds"], antes["observed_seconds"],
            antes["nodata_pct_of_day"]) == (0, 0, 100.0)
    poco = por_dia["2026-07-30"]
    assert poco["state"] == "sin_datos" and poco["presence_pct"] is None
    assert (poco["online_seconds"], poco["observed_seconds"]) == (300, 300)
    assert por_dia["2026-07-31"]["samples"] == 0
    assert por_dia["2026-07-31"]["icmp_response_pct"] is None
    hoy = por_dia[HOY]
    assert hoy["day_seconds"] == 17 * 3600 + 30 * 60 + 41, "de hoy, solo lo transcurrido"
    assert (hoy["online_seconds"], hoy["absent_seconds"], hoy["connections"]) == (30, 30, 1)
    assert hoy["presence_pct"] is None, "menos de 10 minutos observados"

    assert set(datos["summaries"]) == {"7"}
    resumen = datos["summaries"]["7"]
    assert set(resumen) == CLAVES_RESUMEN
    ventana = 6 * 86400 + hoy["day_seconds"]
    # Los dias anteriores a la primera deteccion no cuentan como "sin datos".
    antes_de_conocerse = sum(d["day_seconds"] for d in datos["series"]
                             if d["state"] == "antes_de_conocerse")
    assert antes_de_conocerse > 0, "la semana sembrada incluye dias previos al equipo"
    # ...ni las 10 h del 27/7 anteriores a su primera deteccion (10:00 en Quito).
    conocido = ventana - antes_de_conocerse - 10 * 3600
    assert resumen == {
        "window_days": 7, "window_seconds": ventana, "known_seconds": conocido,
        "observed_seconds": 86760, "online_seconds": 43530, "absent_seconds": 43230,
        "blocked_seconds": 3600, "estimated_online_seconds": 7200,
        "nodata_seconds": conocido - 86760 - 7200, "presence_pct": 50.2,
        "days_with_data": 2, "days_present": 4, "last_present_day": HOY,
    }


async def test_la_serie_tiene_siempre_n_dias_y_los_resumenes_que_caben(client, api_fija):
    dev = _sembrar_semana(api_fija)
    for pedido, dias, claves in ((None, 30, {"30"}), (1, 1, {"1"}), (45, 45, {"30", "45"}),
                                 (90, 90, {"30", "90"}), (120, 120, {"30", "90", "120"}),
                                 (366, 366, {"30", "90", "366"})):
        ruta = f"/api/devices/{dev}/presence" + (f"?days={pedido}" if pedido else "")
        datos = (await client.get(ruta)).json()
        assert datos["days"] == dias and len(datos["series"]) == dias
        assert datos["series"][-1]["day"] == HOY and datos["series"][-1]["is_today"]
        assert [d["day"] for d in datos["series"]] == sorted(d["day"] for d in datos["series"])
        assert {d["state"] for d in datos["series"]} <= ESTADOS
        assert set(datos["summaries"]) == claves
        for clave, resumen in datos["summaries"].items():
            assert resumen["window_days"] == int(clave)
    # Una ventana corta solo ve lo suyo: el dia completo (29/7) queda fuera de 2 dias.
    corto = (await client.get(f"/api/devices/{dev}/presence?days=2")).json()["summaries"]["2"]
    assert corto["observed_seconds"] == 60 and corto["presence_pct"] is None
    assert corto["days_with_data"] == 1 and corto["estimated_online_seconds"] == 0


async def test_presencia_limites_de_la_peticion(client, api_fija):
    dev = _sembrar_semana(api_fija)
    assert (await client.get("/api/devices/999999/presence")).status_code == 404
    assert (await client.get(f"/api/devices/{dev}/presence?days=0")).status_code == 422
    assert (await client.get(f"/api/devices/{dev}/presence?days=367")).status_code == 422
    # Un equipo sin ninguna fila: N dias igualmente, todos sin datos.
    otro = api_fija.state.device_repo.upsert_seen(
        MOVIL.mac, MOVIL.ip, None, None, None, False, seen_at=MARCA).device_id
    api_fija.state.settings_repo.set("presence_daily_since", "")
    datos = (await client.get(f"/api/devices/{otro}/presence?days=5")).json()
    assert [d["state"] for d in datos["series"]] == ["antes_de_conocerse"] * 4 + ["sin_datos"]
    assert datos["tracking_since"] is None
    assert datos["summaries"]["5"]["last_present_day"] is None
    assert datos["summaries"]["5"]["presence_pct"] is None


async def test_un_equipo_de_una_red_enrutada_se_mide_por_tcp(client, api_fija):
    api_fija.state.routed_presence = types.SimpleNamespace(
        specs=[RoutedSubnet("10.1.1.0/24", "192.168.0.100")])
    remoto = api_fija.state.device_repo.upsert_seen(
        REMOTO.mac, REMOTO.ip, None, None, None, False, seen_at=MARCA).device_id
    local = api_fija.state.device_repo.upsert_seen(
        TV.mac, TV.ip, None, None, None, False, seen_at=MARCA).device_id
    sin_ip = api_fija.state.device_repo.upsert_seen(
        MOVIL.mac, None, None, None, None, False, seen_at=MARCA).device_id

    async def base(device_id):
        return (await client.get(f"/api/devices/{device_id}/presence?days=1")).json()["basis"]

    assert await base(remoto) == "tcp"
    assert await base(local) == "arp"
    assert await base(sin_ip) == "arp"


async def test_el_ranking_de_presencia_no_choca_con_la_ruta_del_detalle(client, api_fija):
    """`/presence` es literal: declarada tras `/{device_id}` responderia 422."""
    rutas = [ruta.path for ruta in devices_router.router.routes]
    assert rutas.index("/api/devices/presence") < rutas.index("/api/devices/{device_id}")

    for ruta in ("/api/devices/presence", "/api/devices/presence?days=90"):
        r = await client.get(ruta)
        assert r.status_code == 200, r.text
    assert r.json() == {"days": 90, "today": HOY, "devices": []}
    assert (await client.get("/api/devices/presence?days=0")).status_code == 422
    assert (await client.get("/api/devices/presence?days=367")).status_code == 422


async def test_el_ranking_resume_cada_equipo_con_filas_en_la_ventana(client, api_fija):
    dev = _sembrar_semana(api_fija)
    repo = api_fija.state.device_repo
    poco = repo.upsert_seen(MOVIL.mac, MOVIL.ip, None, None, None, False, seen_at=MARCA).device_id
    repo.upsert_seen(ROUTER.mac, ROUTER.ip, None, None, None, False, seen_at=MARCA)  # sin filas
    api_fija.state.daily_repo.add_cycle([
        (HOY, 3_600_000, 7_200_000, 0, 2, poco),
        (pd.shift_day(HOY, -30), 86_400_000, 86_400_000, 0, 0, poco),   # fuera de 30 dias
    ])

    datos = (await client.get("/api/devices/presence?days=30")).json()

    assert (datos["days"], datos["today"]) == (30, HOY)
    assert datos["devices"] == [
        {"device_id": dev, "observed_seconds": 86760, "online_seconds": 43530,
         "absent_seconds": 43230, "blocked_seconds": 3600, "days_present": 4,
         "last_present_day": HOY, "presence_pct": 50.2},
        {"device_id": poco, "observed_seconds": 7200, "online_seconds": 3600,
         "absent_seconds": 3600, "blocked_seconds": 0, "days_present": 1,
         "last_present_day": HOY, "presence_pct": None},     # menos de un dia observado
    ]
    # Con 31 dias entra la fila antigua y ya hay un dia entero observado.
    amplio = (await client.get("/api/devices/presence?days=31")).json()["devices"]
    assert amplio[1]["observed_seconds"] == 93600 and amplio[1]["presence_pct"] == 96.2


CLAVES_LINEA = {"device_id", "hours", "window_start", "window_end", "known_from",
                "segments", "online_seconds", "uptime_pct"}


async def test_la_linea_de_tiempo_sin_tramos_de_escaneo_no_afirma_nada(client, api_fija):
    dev = api_fija.state.device_repo.upsert_seen(
        TV.mac, TV.ip, None, None, None, False, seen_at=MARCA - timedelta(days=3)).device_id

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()

    assert set(datos) == CLAVES_LINEA | {"unobserved", "observed_seconds",
                                         "online_observed_seconds", "presence_pct"}
    assert datos["unobserved"] == [] and datos["observed_seconds"] == 0
    assert datos["online_observed_seconds"] is None and datos["presence_pct"] is None


async def test_la_linea_de_tiempo_marca_las_horas_con_la_app_cerrada(client, api_fija):
    """Antes esas horas se pintaban como ausencia; ahora son "sin datos"."""
    st = api_fija.state
    dev = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                     seen_at=MARCA - timedelta(days=3)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, dev)])
    with st.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(MARCA - timedelta(seconds=5)), dev))

    def hace(horas, segundos=0):
        return MARCA - timedelta(hours=horas, seconds=segundos)

    # La app escaneo de -20 h a -12 h, estuvo cerrada 6 h y lleva abierta desde -6 h.
    primero = _tramo(st.daily_repo, None, hace(20), extend=False)
    _tramo(st.daily_repo, primero, hace(12), extend=True)
    segundo = _tramo(st.daily_repo, None, hace(6), extend=False)
    _tramo(st.daily_repo, segundo, hace(0, 10), extend=True)
    st.event_repo.add(dev, "connected", ts=hace(19))
    st.event_repo.add(dev, "disconnected", ts=hace(15))
    st.event_repo.add(dev, "connected", ts=hace(5))

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()

    assert CLAVES_LINEA <= set(datos), "los campos de siempre siguen ahi"
    assert datos["online_seconds"] == 9 * 3600 and len(datos["segments"]) == 2
    # De -24 h a -20 h aun no habia registro de tramos: tampoco se sabe nada, y
    # sale como "sin datos" en vez de quedar en blanco (que se leia como ausencia).
    assert datos["unobserved"] == [
        {"from": hace(24).isoformat(), "to": hace(20).isoformat(), "seconds": 4 * 3600},
        {"from": hace(12).isoformat(), "to": hace(6).isoformat(), "seconds": 6 * 3600}]
    assert datos["observed_seconds"] == 14 * 3600, "lo anterior al registro no cuenta"
    assert datos["online_observed_seconds"] == 9 * 3600
    assert datos["presence_pct"] == 64.3           # 9 h en linea de 14 h observadas
    assert all(tramo["from"] >= datos["known_from"] for tramo in datos["unobserved"])

    # Caso limite: el ultimo ciclo es de hace 10 min (escaneo parado) -> cola sin datos.
    _tramo(st.daily_repo, segundo, hace(0, 600), extend=True)
    cola = (await client.get(f"/api/devices/{dev}/timeline?hours=4")).json()
    assert cola["unobserved"] == [
        {"from": hace(0, 600).isoformat(), "to": MARCA.isoformat(), "seconds": 600}]
    assert cola["observed_seconds"] == 4 * 3600 - 600


async def test_una_sesion_que_cruza_un_hueco_no_cuenta_las_horas_sin_datos(client, api_fija):
    """La PC se suspende con el equipo en linea y al volver lo ve otra vez: no
    hay baja, la sesion sigue abierta, pero de esas horas no se sabe nada."""
    st = api_fija.state
    dev = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                     seen_at=MARCA - timedelta(days=3)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, dev)])
    with st.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  (iso(MARCA - timedelta(seconds=5)), dev))

    def hace(horas, segundos=0):
        return MARCA - timedelta(hours=horas, seconds=segundos)

    # Escaneo de -10 h a -8 h, seis horas suspendida, y de -2 h hasta ahora.
    primero = _tramo(st.daily_repo, None, hace(10), extend=False)
    _tramo(st.daily_repo, primero, hace(8), extend=True)
    segundo = _tramo(st.daily_repo, None, hace(2), extend=False)
    _tramo(st.daily_repo, segundo, hace(0, 10), extend=True)
    st.event_repo.add(dev, "connected", ts=hace(9))      # nunca hubo baja

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=24")).json()

    assert datos["online_seconds"] == 9 * 3600, "la sesion entera, como siempre"
    # El primer tramo va antes: el registro empezo hace 10 h, dentro de la ventana.
    assert datos["unobserved"] == [
        {"from": hace(24).isoformat(), "to": hace(10).isoformat(), "seconds": 14 * 3600},
        {"from": hace(8).isoformat(), "to": hace(2).isoformat(), "seconds": 6 * 3600}]
    assert datos["observed_seconds"] == 4 * 3600
    # 1 h antes del hueco + 2 h despues: las 6 h suspendidas no son presencia.
    assert datos["online_observed_seconds"] == 3 * 3600
    assert datos["presence_pct"] == 75.0


async def test_un_reinicio_corto_tambien_es_un_hueco_sin_datos(client, api_fija):
    """Caso limite: 45 s entre dos tramos no se contabilizaron, asi que no se observaron."""
    st = api_fija.state
    dev = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                     seen_at=MARCA - timedelta(days=3)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, dev)])
    antes = _tramo(st.daily_repo, None, MARCA - timedelta(hours=2), extend=False)
    _tramo(st.daily_repo, antes, MARCA - timedelta(hours=1), extend=True)
    despues = _tramo(st.daily_repo, None, MARCA - timedelta(seconds=3555), extend=False)
    _tramo(st.daily_repo, despues, MARCA - timedelta(seconds=5), extend=True)

    datos = (await client.get(f"/api/devices/{dev}/timeline?hours=2")).json()

    assert datos["unobserved"] == [{
        "from": (MARCA - timedelta(hours=1)).isoformat(),
        "to": (MARCA - timedelta(seconds=3555)).isoformat(), "seconds": 45}]
    assert datos["observed_seconds"] == 7200 - 45
    assert datos["presence_pct"] == 0.0, "observado de sobra y ni un segundo en linea"


async def test_la_linea_de_tiempo_con_poco_o_nada_observado(client, api_fija):
    st = api_fija.state
    nuevo = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                       seen_at=MARCA - timedelta(minutes=5)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, nuevo)])
    viejo = st.device_repo.upsert_seen(MOVIL.mac, MOVIL.ip, None, None, None, False,
                                       seen_at=MARCA - timedelta(days=20)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, viejo)])
    # Hubo registro hace diez dias, pero nada en las ultimas 24 h.
    tramo = _tramo(st.daily_repo, None, MARCA - timedelta(days=10), extend=False)
    _tramo(st.daily_repo, tramo, MARCA - timedelta(days=9), extend=True)

    sin_nada = (await client.get(f"/api/devices/{viejo}/timeline?hours=24")).json()
    assert sin_nada["unobserved"] == [{
        "from": sin_nada["window_start"], "to": sin_nada["window_end"],
        "seconds": 24 * 3600}], "toda la ventana con la app sin escanear"
    assert sin_nada["observed_seconds"] == 0 and sin_nada["presence_pct"] is None

    # Un equipo conocido hace 5 minutos: lo observado no llega a 10 min -> sin porcentaje.
    en_curso = _tramo(st.daily_repo, None, MARCA - timedelta(hours=1), extend=False)
    _tramo(st.daily_repo, en_curso, MARCA - timedelta(seconds=20), extend=True)
    reciente = (await client.get(f"/api/devices/{nuevo}/timeline?hours=24")).json()
    assert reciente["unobserved"] == [] and reciente["observed_seconds"] == 300
    assert reciente["presence_pct"] is None


async def test_el_estado_publica_la_presencia_diaria(client, app, monkeypatch):
    estado = (await client.get("/api/status")).json()["scanner"]
    assert estado["presence_daily"] == {
        "tracking_since": None, "backfilled_days": 0, "last_health_rollup": None}
    for clave in ("interval_seconds", "last_scan_at", "online_count", "down_alerts"):
        assert clave in estado, "los campos de siempre siguen ahi"

    escaner = app.state.scanner
    escaner.local_tz = QUITO
    escaner._load_online_baseline(MARCA)          # arranque: estrena el registro
    escaner.rollup_health()
    estado = (await client.get("/api/status")).json()["scanner"]["presence_daily"]
    assert estado["tracking_since"] == HOY and estado["backfilled_days"] == 0
    assert datetime.fromisoformat(estado["last_health_rollup"]).tzinfo is not None


# --------------------------------------------------------------------------- #
# 14) Revision adversarial: identidad de red, conexiones, suspension y salud
# --------------------------------------------------------------------------- #
def test_la_identidad_de_red_distingue_dos_redes_con_el_mismo_rango():
    casa = ipaddress.ip_network("192.168.100.0/24")
    spec = pd.network_spec([(casa, "28:de:e5:d0:08:91"),
                            (ipaddress.ip_network("10.0.0.0/24"), None)])
    assert spec == "10.0.0.0/24,192.168.100.0/24@28:DE:E5:D0:08:91", "estable y ordenado"
    redes = pd.parse_networks(spec)

    assert pd.absence_provable(redes, TV.ip, ROUTER.mac) is True
    assert pd.absence_provable(redes, TV.ip, ROUTER.mac.lower()) is True
    assert pd.absence_provable(redes, TV.ip, OTRO_ROUTER.mac) is False, "otra red fisica"
    assert pd.absence_provable(redes, TV.ip, None) is False, "aun sin red anotada"
    # Una red sin gateway identificable se queda con el criterio del rango.
    assert pd.absence_provable(redes, "10.0.0.7", None) is True
    for ip in (None, "", "no-es-una-ip", "172.16.0.1"):
        assert pd.absence_provable(redes, ip, ROUTER.mac) is False
    # Caso limite: texto vacio o corrupto no rompe ni afirma nada.
    assert pd.parse_networks("") == () and pd.parse_networks("basura,,@x") == ()
    assert pd.network_spec([]) == ""


def test_la_cobertura_de_un_equipo_solo_cuenta_su_red_y_sus_avistamientos():
    base = _utc("2026-08-01T00:00:00")

    def h(horas, segundos=0):
        return base + timedelta(hours=horas, seconds=segundos)

    oficina = "10.10.10.0/24@00:11:22:33:44:55"
    runs = [(iso(h(0)), iso(h(2)), RED_CASA),          # en casa
            (iso(h(2)), iso(h(6)), oficina),           # la PC se va a la oficina
            (iso(h(8)), iso(h(9)), "")]                # barrido ciego

    def cobertura(sesiones, ip, gateway, tramos=runs):
        return pd.device_coverage(tramos, sesiones, h(0), h(10), ip=ip, gateway_mac=gateway,
                                  live_seconds=150)

    # Equipo de casa visto hasta el TTL tras irse la PC: lo demas es "sin datos".
    assert cobertura([(h(0), h(2, 120))], TV.ip, ROUTER.mac) == [(h(0), h(2, 120))]
    # Equipo de casa que se fue a la hora: la hora siguiente SI es ausencia sabida.
    assert cobertura([(h(0), h(1))], TV.ip, ROUTER.mac) == [(h(0), h(2))]
    # Equipo enrutado: solo sus avistamientos, y solo mientras la app escaneaba.
    assert cobertura([(h(1), h(3)), (h(6, 1800), h(8, 1800))], "10.1.1.150", None) == [
        (h(1), h(3)), (h(8), h(8, 1800))]
    # Equipo de otra red, o de casa pero sin red anotada: nunca se pudo saber.
    assert cobertura([], "192.168.0.50", None) == []
    assert cobertura([], TV.ip, None) == []
    assert cobertura([], TV.ip, OTRO_ROUTER.mac) == []
    # Caso limite: la cola en curso solo alarga el ultimo tramo de TODOS.
    vivo = [(iso(h(0)), iso(h(9, 3500)), RED_CASA)]
    assert cobertura([], TV.ip, ROUTER.mac, vivo) == [(h(0), h(10))]
    relevo = [(iso(h(0)), iso(h(9, 3400)), RED_CASA), (iso(h(9, 3400)), iso(h(9, 3500)), oficina)]
    assert cobertura([], TV.ip, ROUTER.mac, relevo) == [(h(0), h(9, 3400))]


def test_el_tramo_de_escaneo_se_parte_cuando_cambian_las_redes_observadas(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    t0 = tiempo.ahora
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    _red(monkeypatch, [])                       # barrido ciego: no se observa ninguna red
    _ciclos(svc, tiempo, 2)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo)

    def t(segundos):
        return iso(t0 + timedelta(seconds=segundos))

    # Cada tramo nuevo empieza en el ciclo confirmado anterior: sin hueco entre
    # tramos, porque ese intervalo SI se contabilizo (con las redes del ciclo).
    assert _redes(db) == [(t(0), t(60), RED_CASA), (t(60), t(120), ""),
                          (t(120), t(150), RED_CASA)]
    # Caso limite: tras un hueco no hay intervalo contado, el tramo nace en el ciclo.
    tiempo.avanzar(1000)
    svc.scan_once()
    assert _redes(db)[-1] == (iso(tiempo.ahora), iso(tiempo.ahora), RED_CASA)


def test_otra_red_fisica_con_el_mismo_rango_no_prueba_ausencias(db, monkeypatch):
    """La PC se conecta a otra red 192.168.100.0/24 con otro router: los equipos
    de casa no estan "ausentes", simplemente no se les esta mirando."""
    tiempo = _Tiempo(monkeypatch)
    antiguo = _conocido(db, "AA:BB:CC:00:00:09", "192.168.100.77",
                        MARCA - timedelta(hours=2), gateway=None)
    _red(monkeypatch, [ROUTER, TV, MOVIL])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)
    de_casa = (ROUTER.mac, TV.mac, MOVIL.mac)
    ids = {mac: svc.devices.get_by_mac(mac)["id"] for mac in de_casa}
    assert svc.daily.gateways() == {ids[mac]: ROUTER.mac for mac in de_casa}, (
        "cada equipo visto queda anotado en su red fisica")
    en_casa = {mac: _tiempos(db, mac) for mac in de_casa}
    assert set(en_casa.values()) == {(60000, 60000)}

    _red(monkeypatch, [OTRO_ROUTER, VECINO])    # mismo rango, otro router
    _ciclos(svc, tiempo, 3)                     # 90 s: siguen dentro del TTL
    _ciclos(svc, tiempo, 10)                    # y 5 min mas, ya dados de baja
    for mac in de_casa:
        assert _tiempos(db, mac) == (150000, 150000), "ni un segundo de ausencia inventada"
    assert _tiempos(db, VECINO.mac) == (390000, 390000)
    assert {redes for _, _, redes in _redes(db)} == {
        RED_CASA, "192.168.100.0/24@F4:F2:6D:11:22:33"}

    _red(monkeypatch, [ROUTER, TV])             # de vuelta en casa, sin el movil
    _ciclos(svc, tiempo, 6)
    assert _tiempos(db, MOVIL.mac) == (150000, 330000), "aqui si: su red, y no esta"
    # El de la otra red agota su TTL (90 s) y despues queda sin datos, no ausente.
    assert _tiempos(db, VECINO.mac) == (480000, 480000)
    # Caso limite: una fila anterior a esta version, sin red anotada, no figura
    # ausente hasta que se la vea una vez.
    assert _tiempos(db, "AA:BB:CC:00:00:09") is None and antiguo not in svc.daily.gateways()


def test_la_vuelta_de_una_red_ciega_no_cuenta_como_conexion_del_equipo(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)
    svc.scan_once()
    _ciclos(svc, tiempo, 2)

    _red(monkeypatch, [])                       # la red deja de verse mas que el TTL
    _ciclos(svc, tiempo, 5)
    _red(monkeypatch, [ROUTER, TV])
    tiempo.avanzar(30)
    resumen = svc.scan_once()
    assert {item["mac"] for item in resumen["reconnected"]} == {ROUTER.mac, TV.mac}
    assert _fila(db, TV.mac)["connections"] == 0, "quien dejo de mirar fue la PC"
    assert _fila(db, ROUTER.mac)["connections"] == 0

    # Caso limite: despues, una reconexion DEL EQUIPO vuelve a contar.
    _red(monkeypatch, [ROUTER])
    # La TV se va con su red bien observada, y mas tiempo del que las sesiones
    # funden como silencio breve (baja a los 120 s + ventana de 120 s).
    _ciclos(svc, tiempo, 9)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo)
    assert _fila(db, TV.mac)["connections"] == 1


def test_fallar_el_primer_barrido_tras_reanudar_no_inventa_una_conexion(db, monkeypatch):
    tiempo = _Tiempo(monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)                         # tope del intervalo: 150 s
    svc.scan_once()
    _ciclos(svc, tiempo, 2)

    tiempo.avanzar(3600)                        # la PC estuvo suspendida una hora
    _red(monkeypatch, [ROUTER])                 # al reanudar, la TV aun no contesta
    svc.scan_once()
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo)
    assert _fila(db, TV.mac)["connections"] == 0, "no se fue: aun no habia vuelto al Wi-Fi"

    # Caso limite: si tarda mas que el tope en reaparecer, ya es una conexion suya.
    tiempo.avanzar(3600)
    _red(monkeypatch, [ROUTER])
    svc.scan_once()
    _ciclos(svc, tiempo, 6)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo)
    assert _fila(db, TV.mac)["connections"] == 1


def test_una_suspension_que_cabe_en_el_tope_se_detecta_con_el_tiempo_despierto(
        db, monkeypatch, caplog):
    """En Windows el reloj monotono sigue contando con la PC dormida: sin el
    tiempo despierto, una siesta de 70 s se sumaria como observada."""
    tiempo = _Tiempo(monkeypatch)
    despierto = {"t": 500.0}
    monkeypatch.setattr(ss, "awake_clock", lambda: despierto["t"])
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(db)                         # tope del intervalo: 150 s
    svc.scan_once()
    tiempo.avanzar(30)
    despierto["t"] += 30
    svc.scan_once()
    assert _tiempos(db, TV.mac) == (30000, 30000)

    with caplog.at_level("INFO", logger="lanmanager.scanner"):
        tiempo.avanzar(100)                     # 100 s entre ciclos: cabe en el tope...
        despierto["t"] += 30                    # ...pero la PC durmio 70 de ellos
        svc.scan_once()
    assert "suspendida" in caplog.text
    assert _tiempos(db, TV.mac) == (30000, 30000), "de lo que paso dormida no se sabe nada"
    assert len(_tramos(db)) == 2, "y el tramo de escaneo se parte ahi"

    # Caso limite: 4 s de diferencia entran en la tolerancia de 5 s.
    tiempo.avanzar(30)
    despierto["t"] += 26
    svc.scan_once()
    assert _tiempos(db, TV.mac) == (60000, 60000)


def test_tras_varios_dias_sin_resumir_se_relee_el_dia_del_ultimo_resumen(db, monkeypatch):
    """La PC se suspende el viernes con la app abierta y vuelve el lunes: las
    muestras que entraron entre el ultimo resumen y la suspension no se pierden."""
    tiempo = _Tiempo(monkeypatch, _utc("2026-08-07T22:00:00"))      # viernes, 17:00 en Quito
    svc = _servicio(db)
    dev = _conocido(db, TV.mac, TV.ip, MARCA)
    _muestras(db, dev, _utc("2026-08-07T21:00:00"), 6, latencias=[2.0] * 6)
    svc.rollup_health()
    assert _salud(db, TV.mac, "2026-08-07")[0] == 6

    _muestras(db, dev, _utc("2026-08-07T22:05:00"), 4, latencias=[2.0, 2.0, 2.0, 250.0])
    tiempo.avanzar(3 * 86400)                                       # lunes, mismo proceso
    _muestras(db, dev, _utc("2026-08-10T21:30:00"), 2, latencias=[2.0] * 2)
    svc.rollup_health()

    viernes = _salud(db, TV.mac, "2026-08-07")
    assert viernes[0] == 10 and viernes[6] == 250.0, "con su pico de latencia incluido"
    assert _salud(db, TV.mac, "2026-08-10")[0] == 2
    # Caso limite: en regimen sigue repasando solo hoy y ayer (no relee el viernes).
    _muestras(db, dev, _utc("2026-08-07T22:30:00"), 3, latencias=[2.0] * 3)
    svc.rollup_health()
    assert _salud(db, TV.mac, "2026-08-07")[0] == 10


async def test_lo_conocido_del_primer_dia_empieza_en_la_primera_deteccion(client, api_fija):
    st = api_fija.state
    dev = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                     seen_at=MARCA - timedelta(hours=2)).device_id
    st.daily_repo.add_cycle([(HOY, 7_200_000, 7_200_000, 0, 1, dev)])

    datos = (await client.get(f"/api/devices/{dev}/presence?days=30")).json()
    resumen = datos["summaries"]["30"]

    # Visto las 2 h que se le conoce: nada de "sin datos 15 h de 17 h".
    assert resumen["known_seconds"] == 7200 and resumen["nodata_seconds"] == 0
    assert resumen["presence_pct"] == 100.0
    assert resumen["window_seconds"] > 29 * 86400, "la ventana sigue siendo la pedida"
    # Caso limite: el dia en si no cambia; de sus horas anteriores no hay datos.
    hoy = datos["series"][-1]
    assert hoy["state"] == "datos" and hoy["nodata_pct_of_day"] > 80


async def test_la_barra_de_24_h_y_la_diaria_no_se_contradicen_al_cambiar_de_red(
        client, api_fija, monkeypatch):
    """La PC pasa 1 h en casa y 2 h en la oficina con la app abierta. Antes la
    barra de 24 h daba 33 % a la TV de casa y 0 % a los equipos de otras redes,
    mientras la vista diaria decia 100 % y "sin datos"."""
    st = api_fija.state
    tiempo = _Tiempo(monkeypatch, MARCA - timedelta(hours=3))
    lejano = _conocido(st.db, "AA:BB:CC:00:00:07", "192.168.0.50",
                       MARCA - timedelta(days=2), gateway=None)
    _red(monkeypatch, [ROUTER, TV])
    svc = _servicio(st.db)
    svc.scan_once()
    _ciclos(svc, tiempo, 120)                   # 1 h en casa
    oficina = ActiveSubnet(iface="wifi", local_ip="10.10.10.103", cidr="10.10.10.0/24",
                           gateway="10.10.10.1", host_count=254)
    _red(monkeypatch, [_equipo("00:11:22:33:44:55", "10.10.10.1")], subnets=(oficina,))
    _ciclos(svc, tiempo, 240)                   # 2 h en la oficina
    assert tiempo.ahora == MARCA
    tv = svc.devices.get_by_mac(TV.mac)["id"]

    linea = (await client.get(f"/api/devices/{tv}/timeline?hours=24")).json()
    diario = (await client.get(f"/api/devices/{tv}/presence?days=1")).json()["series"][-1]

    assert (diario["online_seconds"], diario["absent_seconds"]) == (3690, 0)
    assert linea["presence_pct"] == 100.0 == diario["presence_pct"]
    assert abs(linea["observed_seconds"] - diario["observed_seconds"]) <= 60
    assert len(linea["unobserved"]) == 1, "las 2 h de oficina son sin datos, no ausencia"
    hueco = linea["unobserved"][0]
    assert hueco["to"] == linea["window_end"] and 7000 <= hueco["seconds"] <= 7200

    # Caso limite: un equipo de una red que la PC no mira en toda la ventana.
    otra = (await client.get(f"/api/devices/{lejano}/timeline?hours=24")).json()
    assert otra["observed_seconds"] == 0 and otra["online_observed_seconds"] == 0
    assert otra["presence_pct"] is None, "antes: 0,0 % con 3 h 'observadas'"
    # Toda la ventana en un solo tramo: las 21 h anteriores al registro de
    # tramos tampoco se observaron (antes quedaban en blanco).
    assert [u["seconds"] for u in otra["unobserved"]] == [24 * 3600]
    su_dia = (await client.get(f"/api/devices/{lejano}/presence?days=1")).json()["series"][-1]
    assert su_dia["state"] == "sin_datos" and su_dia["presence_pct"] is None

