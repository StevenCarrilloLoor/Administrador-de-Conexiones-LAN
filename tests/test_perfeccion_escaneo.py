"""Perfeccionamiento del bloque de escaneo y presencia.

Cada seccion corresponde a una mejora con su caso bueno y su caso limite. Todo
se prueba con la red simulada: ninguna prueba emite paquetes ni toca la tabla de
rutas del sistema.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import agent.scanner_service as ss
from agent.discovery import DiscoveredDevice
from agent.interfaces import ActiveSubnet
from agent.presence_history import analyze_presence
from agent.scanner_service import ScannerService
from db.database import Database
from db.repositories import DeviceRepository


def _ts(text: str) -> datetime:
    return datetime.fromisoformat(text)


# --------------------------------------------------------------------------- #
# Sesiones: una sesion no puede extenderse sobre un periodo sin observaciones
# --------------------------------------------------------------------------- #
# Eventos REALES del dispositivo 59 ("Sala de estar", un televisor) en la base
# del usuario. Entre el 26/7 23:15 y el 1/8 02:42 la aplicacion estuvo cerrada:
# no hubo ningun escaneo, y los ``connected`` del 1/8 son arranques de la app.
_TV_EVENTOS = [
    (2590, "connected", "2026-07-26T22:09:42.482796+00:00"),
    (2595, "disconnected", "2026-07-26T22:11:12.643873+00:00"),
    (2601, "connected", "2026-07-26T22:13:12.702484+00:00"),
    (2620, "disconnected", "2026-07-26T22:21:12.618873+00:00"),
    (2625, "connected", "2026-07-26T22:21:42.564242+00:00"),
    (2637, "disconnected", "2026-07-26T22:25:42.568844+00:00"),
    (2644, "connected", "2026-07-26T22:28:42.564318+00:00"),
    (2682, "disconnected", "2026-07-26T22:41:12.556300+00:00"),
    (2689, "connected", "2026-07-26T22:42:42.580843+00:00"),
    (2713, "disconnected", "2026-07-26T22:50:12.664781+00:00"),
    (2716, "connected", "2026-07-26T22:50:42.556378+00:00"),
    (2720, "disconnected", "2026-07-26T22:52:12.614149+00:00"),
    (2724, "connected", "2026-07-26T22:53:12.626865+00:00"),
    (2729, "disconnected", "2026-07-26T22:54:42.652004+00:00"),
    (2740, "connected", "2026-07-26T22:59:12.556128+00:00"),
    (2764, "disconnected", "2026-07-26T23:09:08.672658+00:00"),
    (2773, "connected", "2026-07-26T23:11:12.589240+00:00"),
    (2776, "disconnected", "2026-07-26T23:12:42.664484+00:00"),
    (2778, "connected", "2026-07-26T23:13:12.688295+00:00"),
    (2784, "disconnected", "2026-07-26T23:15:12.455947+00:00"),
    (2787, "connected", "2026-07-26T23:15:42.614652+00:00"),
    (2937, "connected", "2026-08-01T02:42:10.460675+00:00"),
    (2938, "ip_changed", "2026-08-01T02:42:10.460675+00:00"),
    (2949, "connected", "2026-08-01T02:46:04.897386+00:00"),
    (2976, "connected", "2026-08-01T03:12:25.815973+00:00"),
    (2995, "connected", "2026-08-01T03:24:06.401789+00:00"),
    (3008, "connected", "2026-08-01T21:38:18.372712+00:00"),
]
_TV = {
    "first_seen": "2026-07-26T22:09:42.482796+00:00",
    "last_seen": "2026-08-01T22:09:48.207453+00:00",
}
_TV_AHORA = _ts("2026-08-01T22:30:41+00:00")
# Inicio y fin de cada tramo de muestras de salud reales del mismo equipo.
_TV_MUESTRAS = [
    "2026-07-26T22:10:36+00:00", "2026-07-26T22:24:36+00:00",
    "2026-07-26T22:29:36+00:00", "2026-07-26T23:39:36+00:00",
    "2026-08-01T02:46:57+00:00", "2026-08-01T03:07:57+00:00",
    "2026-08-01T03:13:17+00:00", "2026-08-01T03:16:17+00:00",
    "2026-08-01T03:24:57+00:00", "2026-08-01T03:39:28+00:00",
    "2026-08-01T21:39:03+00:00", "2026-08-01T22:11:03+00:00",
]


def _tv_eventos():
    return [
        {"id": ident, "device_id": 59, "event_type": tipo, "detail": None, "timestamp": ts}
        for ident, tipo, ts in _TV_EVENTOS
    ]


def _tv(**kwargs):
    return analyze_presence(
        _TV, _tv_eventos(), online=False, now=_TV_AHORA,
        connection_accuracy_seconds=30, disconnection_delay_seconds=120, **kwargs,
    )


def test_el_televisor_no_aparece_seis_dias_conectado():
    """Antes: last_session_seconds = 514 715 (casi 6 dias con la app cerrada)."""
    resultado = _tv()

    # La ultima sesion empieza en el ultimo arranque y termina en last_seen.
    assert resultado["last_session_seconds"] == 1889
    assert max(s["duration_seconds"] for s in resultado["sessions"]) < 2 * 3600
    # Ninguna sesion cruza el periodo en que la aplicacion estuvo cerrada.
    hueco_desde, hueco_hasta = _ts("2026-07-27T00:00:00+00:00"), _ts("2026-08-01T00:00:00+00:00")
    for sesion in resultado["sessions"]:
        inicio = _ts(sesion["connected_at"])
        fin = _ts(sesion["disconnected_at"])
        assert not (inicio < hueco_desde and fin > hueco_hasta), sesion


def test_las_muestras_de_salud_fijan_el_fin_real_de_la_sesion():
    """Sin muestras, la sesion se cierra en el ultimo evento; con ellas, en la ultima muestra."""
    sin_muestras = _tv()
    con_muestras = _tv(observations=_TV_MUESTRAS)

    def fin_de(resultado, instante):
        """Fin de la sesion que contiene ``instante`` (las fusiones mueven el inicio)."""
        momento = _ts(instante)
        return next(s["disconnected_at"] for s in resultado["sessions"]
                    if _ts(s["connected_at"]) <= momento <= _ts(s["disconnected_at"]))

    assert fin_de(sin_muestras, "2026-07-26T23:15:42.614652+00:00") == (
        "2026-07-26T23:15:42.614652+00:00"
    )
    assert fin_de(con_muestras, "2026-07-26T23:15:42.614652+00:00") == "2026-07-26T23:39:36+00:00"
    # Tras el arranque de las 02:46 la sesion se observo hasta las 03:07:57.
    assert fin_de(con_muestras, "2026-08-01T02:46:04.897386+00:00") == "2026-08-01T03:07:57+00:00"
    # Una muestra posterior al siguiente alta no puede alargar la sesion previa.
    assert all(_ts(s["disconnected_at"]) <= _TV_AHORA for s in con_muestras["sessions"])


def test_un_duplicado_dentro_de_una_sesion_observada_sigue_colapsando():
    """Caso limite: reinicio rapido con el equipo observado hasta justo antes."""
    inicio = _ts("2026-07-23T08:00:00+00:00")
    reinicio = inicio + timedelta(hours=3)
    eventos = [
        {"id": 1, "event_type": "connected", "timestamp": inicio.isoformat()},
        {"id": 2, "event_type": "connected", "timestamp": reinicio.isoformat()},
    ]
    muestras = [inicio + timedelta(minutes=m) for m in range(0, 180, 1)]
    ahora = reinicio + timedelta(hours=1)
    resultado = analyze_presence(
        {"first_seen": inicio.isoformat(), "last_seen": ahora.isoformat()},
        eventos, online=True, now=ahora, disconnection_delay_seconds=120,
        observations=muestras,
    )
    assert resultado["connection_count"] == 1
    assert resultado["connected_since"] == inicio.isoformat()
    assert resultado["current_session_seconds"] == 4 * 3600
    assert resultado["sessions"][0]["inferred"] is True


def test_un_duplicado_tras_un_hueco_sin_observar_abre_otra_sesion():
    inicio = _ts("2026-07-23T08:00:00+00:00")
    reinicio = inicio + timedelta(hours=3)
    ahora = reinicio + timedelta(minutes=10)
    resultado = analyze_presence(
        {"first_seen": inicio.isoformat(), "last_seen": ahora.isoformat()},
        [
            {"id": 1, "event_type": "connected", "timestamp": inicio.isoformat()},
            {"id": 2, "event_type": "ip_changed", "timestamp": (inicio + timedelta(minutes=20)).isoformat()},
            {"id": 3, "event_type": "connected", "timestamp": reinicio.isoformat()},
        ],
        online=True, now=ahora, disconnection_delay_seconds=120,
    )
    assert resultado["connection_count"] == 2
    assert resultado["connected_since"] == reinicio.isoformat()
    # El cambio de IP tambien es una observacion: la sesion previa llega hasta el.
    assert resultado["last_disconnected"] == (inicio + timedelta(minutes=20)).isoformat()
    assert resultado["last_session_seconds"] == 20 * 60


def test_observaciones_ingenuas_o_invalidas_no_rompen_el_calculo():
    inicio = datetime(2026, 7, 23, 8, 0)          # sin zona horaria: se asume UTC
    resultado = analyze_presence(
        {"first_seen": "2026-07-23T08:00:00+00:00"},
        [{"id": 1, "event_type": "connected", "timestamp": "2026-07-23T08:00:00+00:00"},
         {"id": 2, "event_type": "connected", "timestamp": "2026-07-23T09:00:00+00:00"}],
        online=False, now=datetime(2026, 7, 23, 10, 0, tzinfo=timezone.utc),
        observations=[inicio + timedelta(minutes=30), "no-es-fecha", None],
    )
    sesiones = sorted(resultado["sessions"], key=lambda s: s["connected_at"])
    assert sesiones[0]["disconnected_at"] == "2026-07-23T08:30:00+00:00"


# --------------------------------------------------------------------------- #
# Ciclo de escaneo: una sola transaccion y fallos aislados por equipo
# --------------------------------------------------------------------------- #
def _equipo(mac, ip, random_mac=False):
    return DiscoveredDevice(mac=mac, ip=ip, iface="eth0", vendor="Cisco Systems, Inc",
                            hostname=None, device_type="Red", is_random_mac=random_mac)


def _red(monkeypatch, devices, subnets=()):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: list(subnets))
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: list(devices))


class _Notificador:
    def __init__(self):
        self.enviadas = []

    def notify(self, title, message):
        self.enviadas.append((title, message))


def test_un_ciclo_estable_usa_una_sola_transaccion(db, monkeypatch):
    """Antes: una conexion y un commit por equipo (97 para 96 equipos, ~1 s)."""
    equipos = [_equipo(f"AA:BB:CC:00:01:{i:02X}", f"192.168.1.{i + 10}") for i in range(40)]
    _red(monkeypatch, equipos)
    svc = ScannerService(db)
    svc.scan_once()

    aperturas = {"n": 0}
    original = Database.connect

    def contar(self):
        aperturas["n"] += 1
        return original(self)

    monkeypatch.setattr(Database, "connect", contar)
    resumen = svc.scan_once()

    assert resumen["online_count"] == 40
    assert aperturas["n"] <= 2, "lectura del inventario + un unico lote de escritura"


def test_un_equipo_que_falla_no_tumba_el_ciclo(db, monkeypatch):
    bueno = _equipo("AA:BB:CC:00:02:01", "192.168.1.20")
    malo = _equipo("AA:BB:CC:00:02:02", "192.168.1.21")
    _red(monkeypatch, [malo, bueno])
    original = DeviceRepository.upsert_seen

    def upsert(self, mac, *args, **kwargs):
        if mac == malo.mac:
            raise ValueError("dato corrupto")
        return original(self, mac, *args, **kwargs)

    monkeypatch.setattr(DeviceRepository, "upsert_seen", upsert)
    svc = ScannerService(db)
    resumen = svc.scan_once()

    assert "error" not in resumen
    assert resumen["failed"] == 1
    assert [item["mac"] for item in resumen["new"]] == [bueno.mac]
    assert svc.devices.get_by_mac(bueno.mac) is not None
    assert svc.devices.get_by_mac(malo.mac) is None
    assert svc.online_macs() == {bueno.mac}


def test_si_la_transaccion_falla_no_se_avisa_ni_avanza_el_estado(db, monkeypatch):
    """Caso limite: un aviso de algo que luego se deshizo seria una mentira."""
    notificador = _Notificador()
    svc = ScannerService(db, notifier=notificador)
    _red(monkeypatch, [_equipo("AA:BB:CC:00:03:01", "192.168.1.30")])
    original = ScannerService._batch

    @contextmanager
    def lote_que_falla_al_confirmar(self):
        with original(self) as lote:
            yield lote
            raise RuntimeError("database is locked")

    monkeypatch.setattr(ScannerService, "_batch", lote_que_falla_al_confirmar)
    resumen = svc.scan_once()

    assert "error" in resumen
    assert notificador.enviadas == []
    assert svc.online_macs() == set()
    assert svc.devices.count() == 0, "el alta se deshizo junto con el resto del lote"


# --------------------------------------------------------------------------- #
# Arranque: reconciliar sesiones abiertas en vez de emitir altas duplicadas
# --------------------------------------------------------------------------- #
def _presencia(svc, mac):
    dev = svc.devices.get_by_mac(mac)
    eventos = sorted(svc.events.list_for_device(dev["id"]),
                     key=lambda e: (e["timestamp"], e["id"]))
    return [e for e in eventos if e["event_type"] in ("connected", "disconnected")]


def _envejecer(db, mac, segundos):
    """Simula que la aplicacion estuvo cerrada: todo lo del equipo es mas antiguo."""
    hace = timedelta(seconds=segundos)
    with db.connect() as c:
        dev_id, last_seen = c.execute(
            "SELECT id, last_seen FROM devices WHERE mac = ?", (mac,)).fetchone()
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                  ((_ts(last_seen) - hace).isoformat(), dev_id))
        for ident, ts in c.execute(
                "SELECT id, timestamp FROM connection_events WHERE device_id = ?",
                (dev_id,)).fetchall():
            c.execute("UPDATE connection_events SET timestamp = ? WHERE id = ?",
                      ((_ts(ts) - hace).isoformat(), ident))


def test_reiniciar_la_app_no_deja_dos_altas_seguidas(db, monkeypatch):
    """Reproduce el dispositivo 59: alta, app cerrada 4 min, alta otra vez."""
    tv = _equipo("AA:BB:CC:00:59:01", "192.168.0.121")
    _red(monkeypatch, [tv])
    ScannerService(db).scan_once()
    _envejecer(db, tv.mac, 240)
    ultima_vista = _ts(DeviceRepository(db).get_by_mac(tv.mac)["last_seen"])

    reinicio = ScannerService(db)          # proceso nuevo: sin estado en memoria
    resumen = reinicio.scan_once()

    tipos = [e["event_type"] for e in _presencia(reinicio, tv.mac)]
    assert tipos == ["connected", "disconnected", "connected"]
    baja = _presencia(reinicio, tv.mac)[1]
    assert _ts(baja["timestamp"]) == ultima_vista
    assert baja["detail"].startswith("Inferido al arrancar")
    assert [item["mac"] for item in resumen["reconnected"]] == [tv.mac]
    assert reinicio.status["startup_reconciliation"]["closed_open_sessions"] == 1


def test_reinicio_dentro_del_ttl_no_registra_nada(db, monkeypatch):
    """Caso limite: el equipo se vio hace menos del TTL; la sesion continua."""
    tv = _equipo("AA:BB:CC:00:59:02", "192.168.0.122")
    _red(monkeypatch, [tv])
    ScannerService(db).scan_once()
    _envejecer(db, tv.mac, 30)

    reinicio = ScannerService(db, online_ttl=90)
    resumen = reinicio.scan_once()

    assert [e["event_type"] for e in _presencia(reinicio, tv.mac)] == ["connected"]
    assert resumen["reconnected"] == [] and resumen["new"] == []


def _sembrar_duplicado(db, svc, mac, *, muestra_tras_inicio, hueco_hasta_reinicio):
    """Historial heredado: dos altas seguidas con una muestra de salud en medio."""
    from db.repositories import DeviceMetricRepository
    inicio = datetime.now(timezone.utc) - timedelta(days=2)
    muestra = inicio + muestra_tras_inicio
    reinicio = muestra + hueco_hasta_reinicio
    dev_id = svc.devices.upsert_seen(mac, "192.168.0.50", None, None, None, False,
                                     seen_at=reinicio).device_id
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.50", ts=inicio)
    DeviceMetricRepository(db).add(dev_id, reachable=False, latency_ms=None,
                                   packet_loss_pct=100.0, ts=muestra)
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.50", ts=reinicio)
    svc.events.add(dev_id, "disconnected", ts=reinicio + timedelta(minutes=5))
    return muestra


def test_las_altas_duplicadas_heredadas_se_cierran_en_la_ultima_observacion(db, monkeypatch):
    _red(monkeypatch, [])
    svc = ScannerService(db, online_ttl=90, interval_seconds=30)
    # La muestra es ICMP NO alcanzable: igual prueba que ARP lo veia (TTL).
    muestra = _sembrar_duplicado(db, svc, "AA:BB:CC:00:59:03",
                                 muestra_tras_inicio=timedelta(minutes=20),
                                 hueco_hasta_reinicio=timedelta(hours=3))
    svc.scan_once()

    tipos = [(e["event_type"], e["timestamp"]) for e in _presencia(svc, "AA:BB:CC:00:59:03")]
    assert [t for t, _ in tipos] == ["connected", "disconnected", "connected", "disconnected"]
    assert _ts(tipos[1][1]) == muestra
    assert svc.status["startup_reconciliation"]["repaired_gaps"] == 1

    otro_arranque = ScannerService(db, online_ttl=90, interval_seconds=30)
    otro_arranque.scan_once()
    assert otro_arranque.status["startup_reconciliation"]["repaired_gaps"] == 0, "idempotente"


def test_un_duplicado_heredado_sin_hueco_real_no_se_toca(db, monkeypatch):
    """Caso limite: la ultima observacion queda dentro de TTL + intervalo."""
    _red(monkeypatch, [])
    svc = ScannerService(db, online_ttl=90, interval_seconds=30)
    _sembrar_duplicado(db, svc, "AA:BB:CC:00:59:04",
                       muestra_tras_inicio=timedelta(hours=2),
                       hueco_hasta_reinicio=timedelta(seconds=100))
    svc.scan_once()

    tipos = [e["event_type"] for e in _presencia(svc, "AA:BB:CC:00:59:04")]
    assert tipos == ["connected", "connected", "disconnected"]


def test_si_la_reconciliacion_falla_el_escaneo_sigue(db, monkeypatch):
    def revienta(self, rows, now):
        raise RuntimeError("historial ilegible")

    monkeypatch.setattr(ScannerService, "_reconcile_sessions", revienta)
    _red(monkeypatch, [_equipo("AA:BB:CC:00:59:05", "192.168.0.60")])
    resumen = ScannerService(db).scan_once()
    assert "error" not in resumen and len(resumen["new"]) == 1


# --------------------------------------------------------------------------- #
# Inventario inicial: una alerta resumen por red, no una por equipo
# --------------------------------------------------------------------------- #
_LAN = ActiveSubnet(iface="eth0", local_ip="192.168.50.2", cidr="192.168.50.0/24",
                    gateway="192.168.50.1", host_count=254)


def _alertas(svc, tipo="new_device"):
    return [a for a in svc.alerts.list_recent(limit=500) if a["alert_type"] == tipo]


def test_el_primer_escaneo_de_una_red_genera_una_sola_alerta_resumen(db, monkeypatch):
    notificador = _Notificador()
    equipos = [_equipo(f"AA:BB:CC:00:50:{i:02X}", f"192.168.50.{i}", random_mac=i > 3)
               for i in range(1, 6)]
    _red(monkeypatch, equipos, subnets=[_LAN])
    svc = ScannerService(db, notifier=notificador)

    resumen = svc.scan_once()

    alertas = _alertas(svc)
    assert len(alertas) == 1, "antes: 5 alertas y 3 notificaciones push"
    assert alertas[0]["severity"] == "info" and alertas[0]["device_id"] is None
    assert "Inventario inicial de 192.168.50.0/24: 5 equipos, 2 con dirección cambiante" in (
        alertas[0]["message"])
    assert notificador.enviadas == []
    assert all(item["baseline"] for item in resumen["new"])
    # Los eventos de presencia de cada equipo se siguen registrando.
    assert all(_presencia(svc, d.mac)[0]["event_type"] == "connected" for d in equipos)


def test_un_barrido_inicial_incompleto_amplia_la_misma_alerta(db, monkeypatch):
    primeros = [_equipo("AA:BB:CC:00:51:01", "192.168.50.11")]
    _red(monkeypatch, primeros, subnets=[_LAN])
    svc = ScannerService(db)
    svc.scan_once()
    tardios = primeros + [_equipo("AA:BB:CC:00:51:02", "192.168.50.12"),
                          _equipo("AA:BB:CC:00:51:03", "192.168.50.13")]
    _red(monkeypatch, tardios, subnets=[_LAN])
    svc.scan_once()

    alertas = _alertas(svc)
    assert len(alertas) == 1
    assert "192.168.50.0/24: 3 equipos" in alertas[0]["message"]


def test_pasada_la_ventana_de_inventario_cada_equipo_nuevo_avisa(db, monkeypatch):
    notificador = _Notificador()
    _red(monkeypatch, [_equipo("AA:BB:CC:00:52:01", "192.168.50.21")], subnets=[_LAN])
    svc = ScannerService(db, notifier=notificador)
    svc.scan_once()
    with db.connect() as c:
        c.execute("UPDATE devices SET first_seen = ?",
                  ((datetime.now(timezone.utc) - ss.INVENTORY_WINDOW - timedelta(seconds=1))
                   .isoformat(),))
    intruso = _equipo("AA:BB:CC:00:52:02", "192.168.50.22")
    _red(monkeypatch, [_equipo("AA:BB:CC:00:52:01", "192.168.50.21"), intruso], subnets=[_LAN])

    resumen = svc.scan_once()

    individuales = [a for a in _alertas(svc) if a["device_id"] is not None]
    assert [a["severity"] for a in individuales] == ["warning"]
    assert intruso.mac in individuales[0]["message"]
    assert len(notificador.enviadas) == 1
    assert "baseline" not in resumen["new"][0]


def test_una_red_ya_conocida_no_entra_en_inventario(db, monkeypatch):
    """Caso limite: la PC vuelve a una red con equipos vistos hace tiempo."""
    svc = ScannerService(db)
    antiguo = datetime.now(timezone.utc) - timedelta(days=3)
    svc.devices.upsert_seen("AA:BB:CC:00:53:01", "192.168.50.31", None, None, None, False,
                            seen_at=antiguo)
    _red(monkeypatch, [_equipo("AA:BB:CC:00:53:02", "192.168.50.32")], subnets=[_LAN])

    svc.scan_once()

    alertas = _alertas(svc)
    assert len(alertas) == 1 and alertas[0]["severity"] == "warning"
    assert "Inventario" not in alertas[0]["message"]


# --------------------------------------------------------------------------- #
# Equipos vigilados que parpadean: periodo de gracia y rearme
# --------------------------------------------------------------------------- #
class _Reloj(datetime):
    """Reloj controlable para recorrer minutos de escaneo sin dormir."""
    actual = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.actual

    @classmethod
    def avanzar(cls, segundos):
        cls.actual = cls.actual + timedelta(seconds=segundos)


_MOVIL = _equipo("4E:D1:20:00:00:22", "192.168.100.139", random_mac=True)


def _vigilado(db, monkeypatch, **kwargs):
    """Escaner con reloj falso y un movil vigilado ya en linea."""
    _Reloj.actual = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ss, "datetime", _Reloj)
    notificador = _Notificador()
    svc = ScannerService(db, notifier=notificador, online_ttl=90, interval_seconds=30,
                         **kwargs)
    _red(monkeypatch, [_MOVIL])
    svc.scan_once()
    dev = svc.devices.get_by_mac(_MOVIL.mac)
    svc.devices.set_watched(dev["id"], True)
    notificador.enviadas.clear()
    return svc, notificador


def _ciclos(svc, monkeypatch, presentes, segundos, paso=30):
    _red(monkeypatch, presentes)
    for _ in range(int(segundos // paso)):
        _Reloj.avanzar(paso)
        svc.scan_once()


def _caidas(svc):
    return _alertas(svc, "device_down")


def test_un_movil_que_parpadea_no_genera_alerta(db, monkeypatch):
    """El caso real: el iPhone vigilado genero 75 de las 89 alertas device_down."""
    svc, notificador = _vigilado(db, monkeypatch, down_grace=180, down_rearm=600)
    _ciclos(svc, monkeypatch, [], 150)            # baja confirmada a los 120 s
    assert svc.status["down_alerts"]["pending"][0]["mac"] == _MOVIL.mac
    _ciclos(svc, monkeypatch, [_MOVIL], 30)       # vuelve antes de la gracia

    assert _caidas(svc) == [] and notificador.enviadas == []
    assert svc.status["down_alerts"]["suppressed_flaps"] == 1
    assert svc.status["down_alerts"]["pending"] == []
    # La baja y la vuelta siguen en el historial: son hechos observados.
    tipos = [e["event_type"] for e in _presencia(svc, _MOVIL.mac)]
    assert tipos == ["connected", "disconnected", "connected"]


def test_una_caida_real_avisa_al_terminar_la_gracia(db, monkeypatch):
    svc, notificador = _vigilado(db, monkeypatch, down_grace=180, down_rearm=600)
    _ciclos(svc, monkeypatch, [], 270)            # 120 s hasta confirmar + 150 s
    assert _caidas(svc) == [], "aun dentro de la gracia"
    _ciclos(svc, monkeypatch, [], 30)             # 300 s sin verlo: 180 s de gracia

    caidas = _caidas(svc)
    assert len(caidas) == 1
    assert "sin respuesta desde hace 5 min" in caidas[0]["message"]
    assert notificador.enviadas == [("Equipo vigilado caido", caidas[0]["message"])]
    _ciclos(svc, monkeypatch, [], 600)
    assert len(_caidas(svc)) == 1, "una caida = un aviso"


def test_tras_un_aviso_un_parpadeo_no_repite_la_alerta(db, monkeypatch):
    svc, _ = _vigilado(db, monkeypatch, down_grace=180, down_rearm=600)
    _ciclos(svc, monkeypatch, [], 300)            # caida real: 1 aviso
    _ciclos(svc, monkeypatch, [_MOVIL], 120)      # vuelve 2 min
    _ciclos(svc, monkeypatch, [], 600)            # cae otra vez, mucho tiempo
    assert len(_caidas(svc)) == 1, "mismo episodio inestable"

    _ciclos(svc, monkeypatch, [_MOVIL], 900)      # estable 15 min: se rearma
    _ciclos(svc, monkeypatch, [], 300)
    assert len(_caidas(svc)) == 2, "una caida nueva tras estabilizarse si avisa"


def test_dejar_de_vigilar_durante_la_gracia_cancela_el_aviso(db, monkeypatch):
    svc, notificador = _vigilado(db, monkeypatch, down_grace=180)
    _ciclos(svc, monkeypatch, [], 150)
    svc.devices.set_watched(svc.devices.get_by_mac(_MOVIL.mac)["id"], False)
    _ciclos(svc, monkeypatch, [], 300)
    assert _caidas(svc) == [] and notificador.enviadas == []


def test_sin_gracia_se_avisa_en_el_mismo_ciclo(db, monkeypatch):
    """Caso limite: down_grace=0 conserva el comportamiento anterior."""
    svc, notificador = _vigilado(db, monkeypatch, down_grace=0)
    _ciclos(svc, monkeypatch, [], 120)
    caidas = _caidas(svc)
    assert len(caidas) == 1
    assert caidas[0]["message"].endswith("se desconecto de la red.")
    assert len(notificador.enviadas) == 1


def test_un_reloj_que_retrocede_no_deja_equipos_en_linea(db, monkeypatch):
    """Ajuste manual o pila de la BIOS: la hora de pared salta una hora atras."""
    import types

    notificador = _Notificador()
    _Reloj.actual = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    monotono = {"t": 5000.0}
    monkeypatch.setattr(ss, "datetime", _Reloj)
    monkeypatch.setattr(ss, "time", types.SimpleNamespace(monotonic=lambda: monotono["t"]))
    svc = ScannerService(db, notifier=notificador, online_ttl=90)
    _red(monkeypatch, [_MOVIL])
    svc.scan_once()
    svc.devices.set_watched(svc.devices.get_by_mac(_MOVIL.mac)["id"], True)

    _Reloj.avanzar(-3600)
    _red(monkeypatch, [])
    for _ in range(4):
        _Reloj.avanzar(30)
        monotono["t"] += 30
        svc.scan_once()

    # Con el reloj hacia atras la marca de la baja es anterior a la del alta: se
    # mira el orden de insercion.
    ultimo = max(svc.events.list_for_device(svc.devices.get_by_mac(_MOVIL.mac)["id"]),
                 key=lambda e: e["id"])
    assert ultimo["event_type"] == "disconnected"
    assert len(_caidas(svc)) == 1, "antes: en linea (sin aviso) durante toda la hora"


def test_config_de_la_histeresis(tmp_path, monkeypatch):
    import api.config as config_module
    from api.config import Config

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "no-existe.ini")
    for clave in ("LANMGR_DOWN_GRACE", "LANMGR_DOWN_REARM"):
        monkeypatch.delenv(clave, raising=False)
    cfg = Config.load()
    assert (cfg.down_grace, cfg.down_rearm) == (180, 600)

    monkeypatch.setenv("LANMGR_DOWN_GRACE", "-5")
    monkeypatch.setenv("LANMGR_DOWN_REARM", "999999")
    cfg = Config.load()
    assert (cfg.down_grace, cfg.down_rearm) == (0, 86400), "fuera de rango se acota"


# --------------------------------------------------------------------------- #
# Observacion ciega: no ver a nadie no prueba que todos se fueran
# --------------------------------------------------------------------------- #
_CASA = ActiveSubnet(iface="wifi", local_ip="192.168.100.106", cidr="192.168.100.0/24",
                     gateway="192.168.100.1", host_count=254)
_ROUTER = _equipo("28:DE:E5:D0:08:91", "192.168.100.1")
_TV_CASA = _equipo("38:A5:C9:D0:4A:67", "192.168.100.80")


def _vigilado_en_casa(db, monkeypatch, **kwargs):
    """Movil vigilado y router en una LAN real (con su subred y su gateway)."""
    _Reloj.actual = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ss, "datetime", _Reloj)
    notificador = _Notificador()
    svc = ScannerService(db, notifier=notificador, online_ttl=90, interval_seconds=30,
                         **kwargs)
    _red(monkeypatch, [_ROUTER, _TV_CASA, _MOVIL], subnets=[_CASA])
    svc.scan_once()
    svc.devices.set_watched(svc.devices.get_by_mac(_MOVIL.mac)["id"], True)
    notificador.enviadas.clear()
    return svc, notificador


def _ciclos_en(svc, monkeypatch, presentes, segundos, subnets=(_CASA,)):
    _red(monkeypatch, presentes, subnets=subnets)
    for _ in range(int(segundos // 30)):
        _Reloj.avanzar(30)
        svc.scan_once()


def test_un_barrido_ciego_no_genera_caidas(db, monkeypatch):
    """Npcap deja de entregar respuestas: nadie contesta, ni siquiera el router."""
    svc, notificador = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    _ciclos_en(svc, monkeypatch, [], 300)

    assert _caidas(svc) == [] and notificador.enviadas == []
    ciegas = svc.status["blind_networks"]
    assert ciegas == [{"cidr": "192.168.100.0/24",
                       "reason": "ningún equipo contestó al último escaneo"}]
    baja = _presencia(svc, _MOVIL.mac)[-1]
    assert baja["event_type"] == "disconnected", "la sesion no queda abierta"
    assert baja["detail"] == "Inferido: su red no se pudo observar"


def test_un_barrido_parcial_sin_el_gateway_tampoco(db, monkeypatch):
    svc, notificador = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    _ciclos_en(svc, monkeypatch, [_TV_CASA], 300)        # solo contesta la TV

    assert _caidas(svc) == []
    assert "el router (192.168.100.1)" in svc.status["blind_networks"][0]["reason"]


def test_con_la_red_observada_la_caida_real_si_avisa(db, monkeypatch):
    """Caso bueno: el router contesta, el movil no -> el movil se fue de verdad."""
    svc, notificador = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    _ciclos_en(svc, monkeypatch, [_ROUTER, _TV_CASA], 150)

    assert len(_caidas(svc)) == 1 and len(notificador.enviadas) == 1
    assert svc.status["blind_networks"] == []


def test_un_fallo_en_los_avisos_no_impide_guardar_la_presencia(db, monkeypatch):
    """Caso limite: un paso accesorio que falla se deshace solo y se reintenta."""
    svc, notificador = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    original = ScannerService._process_down_alerts
    estado = {"fallar": True}

    def a_veces(self, *args):
        if estado["fallar"]:
            raise RuntimeError("fallo inesperado")
        return original(self, *args)

    monkeypatch.setattr(ScannerService, "_process_down_alerts", a_veces)
    _ciclos_en(svc, monkeypatch, [_ROUTER, _TV_CASA], 120)

    assert _presencia(svc, _MOVIL.mac)[-1]["event_type"] == "disconnected"
    assert _caidas(svc) == []
    estado["fallar"] = False
    _ciclos_en(svc, monkeypatch, [_ROUTER, _TV_CASA], 30)
    assert len(_caidas(svc)) == 1, "el aviso pendiente no se perdio"


def test_un_router_que_nunca_contesta_no_silencia_la_red_para_siempre(db, monkeypatch):
    """Caso limite: si el gateway no contesta nunca, el canario deja de exigirse."""
    svc, _ = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    _ciclos_en(svc, monkeypatch, [_TV_CASA, _MOVIL], 30 * (ss.CANARY_MISS_LIMIT + 1))
    _ciclos_en(svc, monkeypatch, [_TV_CASA], 150)

    assert len(_caidas(svc)) == 1


def test_si_la_pc_se_va_de_la_red_no_avisa_de_los_que_deja_atras(db, monkeypatch):
    """La PC se desconecta (o se mueve a otra red): la red de casa ya no existe."""
    svc, notificador = _vigilado_en_casa(db, monkeypatch, down_grace=0)
    _ciclos_en(svc, monkeypatch, [], 300, subnets=())

    assert _caidas(svc) == [] and notificador.enviadas == []
    assert svc.status["blind_networks"][0]["reason"] == "esta PC ya no está en esa red"


def test_la_gracia_espera_si_la_red_queda_ciega(db, monkeypatch):
    svc, _ = _vigilado_en_casa(db, monkeypatch, down_grace=180)
    _ciclos_en(svc, monkeypatch, [_ROUTER], 150)          # baja confirmada, red vista
    _ciclos_en(svc, monkeypatch, [], 300)                  # la red queda ciega
    assert _caidas(svc) == [], "no se sabe si volvio: se espera"
    _ciclos_en(svc, monkeypatch, [_ROUTER], 30)            # se vuelve a ver y sigue fuera
    assert len(_caidas(svc)) == 1


def test_un_fallo_de_la_sonda_enrutada_no_pierde_lo_local(db, monkeypatch):
    class Enrutada:
        status = {"routes": [{"cidr": "10.1.1.0/24", "gateway": "192.168.100.1",
                              "installed": True}]}

        def probe_known(self, rows):
            raise OSError("Npcap no disponible")

        def start(self):
            pass

        def stop(self):
            pass

    svc = ScannerService(db, routed_presence=Enrutada())
    _red(monkeypatch, [_ROUTER, _TV_CASA], subnets=[_CASA])
    resumen = svc.scan_once()

    assert "error" not in resumen
    assert len(resumen["new"]) == 2
    assert {"cidr": "10.1.1.0/24", "reason": "falló la consulta a la red que está detrás del otro router"} in (
        resumen["blind_networks"])


# --------------------------------------------------------------------------- #
# Notificaciones: agrupadas por ciclo y fuera del hilo de escaneo
# --------------------------------------------------------------------------- #
def test_varias_altas_en_un_ciclo_son_una_sola_notificacion(db, monkeypatch):
    notificador = _Notificador()
    _red(monkeypatch, [_equipo(f"AC:84:C6:00:00:{i:02X}", f"192.168.7.{i}") for i in range(3)])
    ScannerService(db, notifier=notificador).scan_once()

    assert len(notificador.enviadas) == 1
    titulo, mensaje = notificador.enviadas[0]
    assert titulo == "3 dispositivos nuevos en la red"
    assert len(mensaje.splitlines()) == 3


def test_un_canal_de_avisos_colgado_no_bloquea_el_escaneo(db, monkeypatch):
    """Sin Internet, Telegram/ntfy tardan 10 s en fallar por cada aviso."""
    import threading
    import time

    soltar = threading.Event()
    recibido = threading.Event()

    class Colgado:
        def notify(self, title, message):
            soltar.wait(10)
            recibido.set()

    _red(monkeypatch, [_equipo("AC:84:C6:00:01:01", "192.168.7.50")])
    svc = ScannerService(db, notifier=Colgado())
    svc.start(scan_enabled=False)
    try:
        inicio = time.perf_counter()
        resumen = svc.scan_once()
        assert time.perf_counter() - inicio < 2, "el ciclo no espera al canal de avisos"
        assert len(resumen["new"]) == 1
        soltar.set()
        assert recibido.wait(5), "el aviso sale igualmente por su hilo"
    finally:
        soltar.set()
        svc.stop()
    assert svc._notify_queue is None


def test_una_cola_de_avisos_llena_descarta_sin_romper(db, caplog):
    """Caso limite: con el canal caido mucho tiempo la cola no crece sin techo."""
    import queue

    svc = ScannerService(db, notifier=_Notificador())
    svc._notify_queue = queue.Queue(maxsize=1)
    svc._notify_queue.put_nowait(("previo", "previo"))
    with caplog.at_level("WARNING", logger="lanmanager.scanner"):
        svc._notify("Equipo vigilado caido", "x")
    assert "Cola de notificaciones llena" in caplog.text
    assert svc._notify_queue.qsize() == 1


# --------------------------------------------------------------------------- #
# Ciclo de vida: identificacion acumulada y cierre sin falsos errores
# --------------------------------------------------------------------------- #
class _Planificador:
    """Captura add_job sin ejecutar nada (como APScheduler con el trabajo pendiente)."""

    def __init__(self):
        self.trabajos = {}

    def add_job(self, func, trigger, **kwargs):
        self.trabajos[kwargs["id"]] = func

    def shutdown(self, wait=False):
        pass


def test_la_identificacion_tras_el_escaneo_no_pierde_equipos(db, monkeypatch):
    """Antes, el segundo ciclo reemplazaba la lista del trabajo aun pendiente."""
    class Identidad:
        def __init__(self):
            self.pedidos = []

        def refresh(self, device_ids=None):
            self.pedidos.append(device_ids)
            return {}

    identidad = Identidad()
    svc = ScannerService(db, identity_service=identidad)
    svc._scheduler = _Planificador()
    _red(monkeypatch, [_equipo("AC:84:C6:00:02:01", "192.168.7.61")])
    svc.scan_once()
    _red(monkeypatch, [_equipo("AC:84:C6:00:02:01", "192.168.7.61"),
                       _equipo("AC:84:C6:00:02:02", "192.168.7.62")])
    svc.scan_once()

    svc._scheduler.trabajos["identity_after_scan"]()     # corre una sola vez
    assert identidad.pedidos == [[1, 2]]
    svc._scheduler.trabajos["identity_after_scan"]()
    assert identidad.pedidos == [[1, 2]], "lo consumido no se repite"


def test_un_ciclo_que_coincide_con_el_cierre_no_es_un_error(db, monkeypatch):
    svc = ScannerService(db)

    def cierre(*args, **kwargs):
        svc.stop()
        raise RuntimeError("cannot schedule new futures after interpreter shutdown")

    monkeypatch.setattr(ss, "list_active_subnets", lambda: [])
    monkeypatch.setattr(ss, "discover", cierre)
    resultado = svc.scan_once()

    assert resultado == {"skipped": True, "reason": "servicio detenido"}
    assert svc.status["last_error"] is None
    assert svc.scan_once()["reason"] == "servicio detenido"


# --------------------------------------------------------------------------- #
# DNS inverso con memoria entre ciclos
# --------------------------------------------------------------------------- #
def _dns(monkeypatch, respuestas, retardo=None, consultas=None):
    """Sustituye gethostbyaddr: nunca sale a la red."""
    import agent.discovery as discovery
    import time

    def falso(ip):
        if consultas is not None:
            consultas.append(ip)
        if retardo and ip in retardo:
            retardo[ip].wait(5)
        nombre = respuestas.get(ip)
        if nombre is None:
            raise OSError("sin PTR")
        return (nombre, [], [ip])

    monkeypatch.setattr(discovery.socket, "gethostbyaddr", falso)
    return discovery._HostnameCache()


def _dispositivo(ip, mac):
    return DiscoveredDevice(mac=mac, ip=ip, iface="eth0")


def test_un_nombre_que_llega_tarde_se_aprovecha_en_el_ciclo_siguiente(monkeypatch):
    """Antes: un PTR mas lento que el plazo no se obtenia NUNCA."""
    import threading

    soltar = threading.Event()
    consultas = []
    cache = _dns(monkeypatch, {"192.168.1.9": "tarde.lan", "192.168.1.5": "rapido.lan"},
                 retardo={"192.168.1.9": soltar}, consultas=consultas)
    lento, rapido = _dispositivo("192.168.1.9", "AA:00:00:00:00:09"), _dispositivo(
        "192.168.1.5", "AA:00:00:00:00:05")

    assert cache.resolve([lento, rapido], deadline=0.3) == 1
    assert (lento.hostname, rapido.hostname) == (None, "rapido.lan")
    # Segundo ciclo con la consulta aun en vuelo: no se pregunta otra vez.
    assert cache.resolve([_dispositivo("192.168.1.9", "AA:00:00:00:00:09")], 0.05) == 1
    soltar.set()

    siguiente = _dispositivo("192.168.1.9", "AA:00:00:00:00:09")
    assert cache.resolve([siguiente], deadline=1.0) == 0
    assert siguiente.hostname == "tarde.lan"
    assert consultas.count("192.168.1.9") == 1


def test_la_cache_distingue_la_mac_y_recuerda_los_negativos(monkeypatch):
    consultas = []
    cache = _dns(monkeypatch, {"192.168.1.20": "tv.lan"}, consultas=consultas)
    cache.resolve([_dispositivo("192.168.1.20", "AA:00:00:00:00:20"),
                   _dispositivo("192.168.1.21", "AA:00:00:00:00:21")], deadline=1.0)
    cache.resolve([_dispositivo("192.168.1.20", "AA:00:00:00:00:20"),
                   _dispositivo("192.168.1.21", "AA:00:00:00:00:21")], deadline=1.0)
    assert sorted(consultas) == ["192.168.1.20", "192.168.1.21"], "sin PTR tambien se recuerda"

    # La IP pasa a otro equipo (otra MAC): se vuelve a preguntar.
    otro = _dispositivo("192.168.1.20", "AA:00:00:00:00:99")
    cache.resolve([otro], deadline=1.0)
    assert consultas.count("192.168.1.20") == 2


def test_la_cache_caduca_y_esta_acotada(monkeypatch):
    """Caso limite: entradas caducadas se vuelven a consultar y el tamano tiene techo."""
    import agent.discovery as discovery

    consultas = []
    cache = _dns(monkeypatch, {f"10.0.0.{i}": f"h{i}" for i in range(1, 30)},
                 consultas=consultas)
    cache.MAX_ENTRIES = 10
    reloj = {"t": 1000.0}
    monkeypatch.setattr(discovery.time, "monotonic", lambda: reloj["t"])
    equipos = [_dispositivo(f"10.0.0.{i}", f"AA:00:00:00:01:{i:02X}") for i in range(1, 30)]
    cache.resolve(equipos, deadline=2.0)
    assert len(cache._entries) <= 10

    uno = [_dispositivo("10.0.0.1", "AA:00:00:00:01:01")]
    cache.clear()
    cache.resolve(uno, deadline=2.0)
    reloj["t"] += cache.POSITIVE_TTL - 1
    antes = len(consultas)
    cache.resolve(uno, deadline=2.0)
    assert len(consultas) == antes, "vigente: no se pregunta"
    reloj["t"] += 2
    cache.resolve(uno, deadline=2.0)
    assert len(consultas) == antes + 1, "caducada: se pregunta de nuevo"


# --------------------------------------------------------------------------- #
# Interfaces: tablas de Scapy al dia y solo segmentos conectados directamente
# --------------------------------------------------------------------------- #
def _ip(texto):
    import ipaddress
    return int(ipaddress.IPv4Address(texto))


class _ScapyFalso:
    """conf de Scapy simulado: tabla de rutas y recargas contadas, sin tocar el SO."""

    def __init__(self, rutas, fallar=False):
        test = self

        class Route:
            routes = list(rutas)
            resyncs = 0

            def resync(self):
                if fallar:
                    raise OSError("GetIpForwardTable2 fallo")
                Route.resyncs += 1
                Route.routes = list(test.siguiente)

        class Ifaces:
            reloads = 0

            def reload(self):
                Ifaces.reloads += 1

        self.route = Route()
        self.ifaces = Ifaces()
        self.siguiente = list(rutas)


def _scapy(monkeypatch, conf, descripciones):
    import sys
    import types
    import agent.interfaces as intf

    monkeypatch.setitem(sys.modules, "scapy.all", types.SimpleNamespace(conf=conf))
    monkeypatch.setattr(intf, "ip_to_description", lambda: dict(descripciones))
    return intf


_RUTAS_CASA = [
    (0, 0, "192.168.100.1", "wifi", "192.168.100.106", 25),
    (_ip("192.168.100.0"), _ip("255.255.255.0"), "0.0.0.0", "wifi", "192.168.100.106", 25),
]
_RUTAS_OFICINA = [
    (0, 0, "192.168.0.1", "wifi", "192.168.0.123", 25),
    (_ip("192.168.0.0"), _ip("255.255.255.0"), "0.0.0.0", "wifi", "192.168.0.123", 25),
    # Ruta temporal de una red enrutada: tiene siguiente salto, no es un segmento local.
    (_ip("10.1.1.0"), _ip("255.255.255.0"), "192.168.0.100", "wifi", "192.168.0.123", 30),
]


def test_al_cambiar_de_red_se_recargan_las_tablas_de_scapy(monkeypatch):
    """Antes: Scapy leia las rutas al importarse y la red nueva no se escaneaba nunca."""
    import agent.interfaces as intf

    monkeypatch.setattr(intf, "_last_signature", None)
    conf = _ScapyFalso(_RUTAS_CASA)
    _scapy(monkeypatch, conf, {"192.168.100.106": "Intel Wi-Fi 6"})
    assert [s.cidr for s in intf.list_active_subnets()] == ["192.168.100.0/24"]
    intf.list_active_subnets()
    assert (conf.route.resyncs, conf.ifaces.reloads) == (0, 0), "sin cambios no se recarga"

    conf.siguiente = _RUTAS_OFICINA                 # la PC se une a otra red
    _scapy(monkeypatch, conf, {"192.168.0.123": "Intel Wi-Fi 6"})
    subredes = intf.list_active_subnets()

    assert (conf.route.resyncs, conf.ifaces.reloads) == (1, 1)
    assert [s.cidr for s in subredes] == ["192.168.0.0/24"]
    assert subredes[0].gateway == "192.168.0.1"


def test_una_ruta_con_siguiente_salto_no_es_una_subred_local(monkeypatch):
    """Caso limite: la ruta temporal de la red enrutada no se barre por ARP."""
    import agent.interfaces as intf

    monkeypatch.setattr(intf, "_last_signature", None)
    _scapy(monkeypatch, _ScapyFalso(_RUTAS_OFICINA), {"192.168.0.123": "Intel Wi-Fi 6"})
    assert [s.cidr for s in intf.list_active_subnets()] == ["192.168.0.0/24"]


def test_si_falla_la_recarga_se_sigue_con_la_tabla_anterior(monkeypatch, caplog):
    import agent.interfaces as intf

    monkeypatch.setattr(intf, "_last_signature", None)
    conf = _ScapyFalso(_RUTAS_CASA, fallar=True)
    _scapy(monkeypatch, conf, {"192.168.100.106": "Intel Wi-Fi 6"})
    intf.list_active_subnets()
    _scapy(monkeypatch, conf, {"192.168.100.107": "Intel Wi-Fi 6"})
    with caplog.at_level("WARNING", logger="lanmanager.interfaces"):
        subredes = intf.list_active_subnets()
    assert [s.cidr for s in subredes] == ["192.168.100.0/24"]
    assert "No se pudo recargar resync" in caplog.text


# --------------------------------------------------------------------------- #
# Redes enrutadas: rutas que no sobreviven y presencia bien atribuida
# --------------------------------------------------------------------------- #
from agent.routed_presence import (  # noqa: E402
    RouteInterface,
    RoutedPresenceService,
    RoutedSubnet,
    remove_all_routes,
)
import agent.routed_presence as routed_module  # noqa: E402

_ETH = RouteInterface(29, "192.168.0.109", "Ethernet")
_VPN = RouteInterface(19, "192.168.0.202", "Fortinet", "VPN", 32, True)


class _RutaFalsa:
    """route.exe simulado: mantiene su propia tabla y nunca toca el sistema."""

    def __init__(self, borrar_falla=0, retardo=0.0):
        import threading
        self.tabla: set[tuple[str, str]] = set()      # (red, interfaz)
        self.comandos: list[list[str]] = []
        self.borrar_falla = borrar_falla
        self.retardo = retardo
        self._cerrojo = threading.Lock()

    def __call__(self, command, **kwargs):
        import subprocess
        import time
        time.sleep(self.retardo)
        with self._cerrojo:
            self.comandos.append(list(command))
            verbo = command[1].upper()
            if verbo == "ADD":
                self.tabla.add((command[2], command[-1]))
                return subprocess.CompletedProcess(command, 0, "", "")
            if verbo == "DELETE":
                if self.borrar_falla:
                    self.borrar_falla -= 1
                    return subprocess.CompletedProcess(command, 1, "", "Error de acceso")
                self.tabla.discard((command[2], command[-1]))
                return subprocess.CompletedProcess(command, 0, "", "")
            ips = {"29": "192.168.0.109", "19": "192.168.0.202"}
            salida = "\n".join(
                f"  {red}  255.255.255.0  192.168.0.100  {ips[interfaz]}  5"
                for red, interfaz in sorted(self.tabla)
            )
            return subprocess.CompletedProcess(command, 0, salida, "")


def _servicio_enrutado(runner, **kwargs):
    return RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner, platform="win32",
        interface_resolver=lambda spec: _ETH,
        interfaces_provider=lambda: [_ETH, _VPN],
        **kwargs,
    )


def test_cambios_de_interfaz_simultaneos_no_dejan_rutas_huerfanas(monkeypatch):
    """Doble clic en el selector: dos cambios a la vez desde la API."""
    import threading

    ruta = _RutaFalsa(retardo=0.01)
    servicio = _servicio_enrutado(ruta)
    servicio.start()
    hilos = [threading.Thread(target=servicio.set_interface_preference, args=(valor,))
             for valor in ("19", "auto", "19", "auto")]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()
    servicio.stop()

    assert ruta.tabla == set(), "toda ruta instalada por la app se retira"
    assert servicio.active_route_count() == 0


def test_una_ruta_que_no_se_pudo_borrar_se_reintenta_al_salir(monkeypatch):
    """Antes se olvidaba aunque siguiera puesta y la retirada de emergencia no la veia."""
    ruta = _RutaFalsa(borrar_falla=1)
    servicio = _servicio_enrutado(ruta)
    servicio.start()
    servicio.stop()
    assert ruta.tabla == {("10.1.1.0", "29")}
    assert servicio.active_route_count() == 1, "sigue puesta: sigue siendo nuestra"

    assert remove_all_routes() >= 1
    assert ruta.tabla == set()
    assert servicio.active_route_count() == 0


def test_un_borrado_fallido_de_una_ruta_que_ya_no_existe_se_olvida(monkeypatch):
    """Caso limite: alguien la quito a mano; no hay nada que reintentar."""
    ruta = _RutaFalsa(borrar_falla=1)
    servicio = _servicio_enrutado(ruta)
    servicio.start()
    ruta.tabla.clear()
    servicio.stop()
    assert servicio.active_route_count() == 0


def test_una_ip_compartida_solo_refresca_la_fila_mas_reciente():
    # Solo contestan los que existen: un doble que dice si a todo es un router que
    # acepta por cualquiera, y desde el control de senuelos eso no cuenta.
    servicio = _servicio_enrutado(_RutaFalsa(), probe=lambda ip: {"reachable": ip in ("10.1.1.146", "10.1.1.150")})
    servicio.start()
    try:
        vistos = servicio.probe_known([
            {"mac": "7E:00:00:00:00:01", "ip": "10.1.1.146",
             "last_seen": "2026-07-30T10:00:00+00:00"},
            {"mac": "7E:00:00:00:00:02", "ip": "10.1.1.146",
             "last_seen": "2026-07-31T10:00:00+00:00"},
            {"mac": "7E:00:00:00:00:03", "ip": "10.1.1.150", "last_seen": None},
        ])
    finally:
        servicio.stop()
    assert sorted(d.mac for d in vistos) == ["7E:00:00:00:00:02", "7E:00:00:00:00:03"]


def test_la_enumeracion_de_adaptadores_se_recuerda_y_caduca():
    """Antes: 2,3-2,9 s de PowerShell en CADA GET /api/network/routed-interface."""
    reloj = {"t": 100.0}
    llamadas = {"adaptadores": 0, "recomendada": 0}

    def adaptadores():
        llamadas["adaptadores"] += 1
        return [_ETH, _VPN]

    def recomendada(spec):
        llamadas["recomendada"] += 1
        return _ETH

    servicio = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")], runner=_RutaFalsa(),
        platform="win32", interface_resolver=recomendada,
        interfaces_provider=adaptadores, interfaces_ttl=30, clock=lambda: reloj["t"],
    )
    primera = servicio.interface_options()
    for _ in range(5):
        assert servicio.interface_options() == primera
    assert llamadas == {"adaptadores": 1, "recomendada": 1}
    assert [o["recommended"] for o in primera] == [True, False]

    reloj["t"] += 31                                    # caduca
    servicio.interface_options()
    assert llamadas == {"adaptadores": 2, "recomendada": 2}


def test_cambiar_la_interfaz_valida_contra_una_enumeracion_fresca():
    """Caso limite: el adaptador elegido se activo despues de la ultima lectura."""
    reloj = {"t": 100.0}
    activos = [[_ETH]]
    llamadas = {"n": 0}

    def adaptadores():
        llamadas["n"] += 1
        return list(activos[0])

    ruta = _RutaFalsa()
    servicio = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")], runner=ruta, platform="win32",
        interface_resolver=lambda spec: _ETH, interfaces_provider=adaptadores,
        interfaces_ttl=30, clock=lambda: reloj["t"],
    )
    servicio.interface_options()                       # cache: solo Ethernet
    activos[0] = [_ETH, _VPN]                          # el usuario activa la VPN
    estado = servicio.set_interface_preference("19")
    try:
        assert estado["interface_preference"] == "Fortinet", "el numero lo reparte Windows y cambia"
        assert ruta.tabla == {("10.1.1.0", "19")}
        assert llamadas["n"] == 2, "una lectura fresca, reutilizada por start()"
    finally:
        servicio.stop()


def test_un_rechazo_tcp_no_prueba_presencia_por_winsock(monkeypatch):
    """El router puede fabricar el RST; el camino Npcap ya lo descartaba."""
    class SocketFalso:
        codigo = 10061                                  # WSAECONNREFUSED

        def __init__(self, *args):
            pass

        def settimeout(self, value):
            pass

        def connect_ex(self, address):
            return SocketFalso.codigo

        def close(self):
            pass

    monkeypatch.setattr(routed_module.sys, "platform", "linux")
    monkeypatch.setattr(routed_module.socket, "socket", SocketFalso)
    assert routed_module.tcp_presence_probe("10.1.1.146")["reachable"] is False
    SocketFalso.codigo = 0
    resultado = routed_module.tcp_presence_probe("10.1.1.146")
    assert resultado["reachable"] is True and resultado["result"] == "open"


# --------------------------------------------------------------------------- #
# API: la forma JSON solo crece
# --------------------------------------------------------------------------- #
async def test_la_api_expone_el_estado_nuevo_sin_romper_el_anterior(client, app):
    escaner = app.state.scanner
    assert escaner.down_grace == app.state.config.down_grace
    assert escaner.down_rearm == app.state.config.down_rearm

    estado = (await client.get("/api/status")).json()["scanner"]
    for clave in ("interval_seconds", "last_scan_at", "online_count", "last_error",
                  "scanning"):
        assert clave in estado, "los campos de siempre siguen ahi"
    assert set(estado["down_alerts"]) >= {"grace_seconds", "rearm_seconds",
                                          "suppressed_flaps", "pending"}
    assert estado["blind_networks"] == []
    assert "startup_reconciliation" in estado

    escaner.scan_once = lambda: {
        "online_count": 1, "new": [], "reconnected": [], "disconnected": [],
        "ip_changed": [], "scanned_subnets": [], "timestamp": "2026-01-01T00:00:00+00:00",
        "failed": 1, "blind_networks": [{"cidr": "192.168.0.0/24", "reason": "x"}],
    }
    escaneo = (await client.post("/api/network/scan")).json()
    assert escaneo["failed"] == 1
    assert escaneo["blind_networks"][0]["cidr"] == "192.168.0.0/24"


# --------------------------------------------------------------------------- #
# Reconciliacion prudente: no inventar bajas donde no hay datos para saberlo
# --------------------------------------------------------------------------- #
def test_duplicado_sin_ninguna_muestra_en_la_ventana_no_se_repara(db, monkeypatch):
    """La retencion borro las muestras: sin evidencia, el historial no se toca.

    Antes se insertaba una baja en el mismo instante del alta (sesion de 0 s)."""
    _red(monkeypatch, [])
    svc = ScannerService(db, online_ttl=90, interval_seconds=30)
    inicio = datetime.now(timezone.utc) - timedelta(days=20)
    dev_id = svc.devices.upsert_seen("AA:BB:CC:00:59:06", "192.168.0.51", None, None, None,
                                     False, seen_at=inicio + timedelta(hours=8)).device_id
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.51", ts=inicio)
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.51", ts=inicio + timedelta(hours=8))
    svc.events.add(dev_id, "disconnected", ts=inicio + timedelta(hours=8, minutes=5))
    svc.scan_once()

    tipos = [e["event_type"] for e in _presencia(svc, "AA:BB:CC:00:59:06")]
    assert tipos == ["connected", "connected", "disconnected"]
    rec = svc.status["startup_reconciliation"]
    assert rec["repaired_gaps"] == 0 and rec["skipped_unobserved"] == 1


def test_con_salud_cada_cinco_minutos_un_equipo_presente_no_se_parte(db, monkeypatch):
    """Caso limite: health_interval=300 deja muestras a 5 min, mas que TTL + intervalo."""
    from db.repositories import DeviceMetricRepository
    _red(monkeypatch, [])
    svc = ScannerService(db, online_ttl=90, interval_seconds=30, health_interval=300)
    inicio = datetime.now(timezone.utc) - timedelta(days=1)
    dev_id = svc.devices.upsert_seen("AA:BB:CC:00:59:07", "192.168.0.52", None, None, None,
                                     False, seen_at=inicio + timedelta(minutes=20)).device_id
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.52", ts=inicio)
    metricas = DeviceMetricRepository(db)
    for minuto in (5, 10, 15):
        metricas.add(dev_id, reachable=True, latency_ms=2.0, packet_loss_pct=0.0,
                     ts=inicio + timedelta(minutes=minuto))
    # El reinicio llega 250 s despues de la ultima muestra: dentro de la cadencia real.
    reinicio = inicio + timedelta(minutes=15, seconds=250)
    svc.events.add(dev_id, "connected", detail="IP 192.168.0.52", ts=reinicio)
    svc.events.add(dev_id, "disconnected", ts=reinicio + timedelta(minutes=1))
    svc.scan_once()

    tipos = [e["event_type"] for e in _presencia(svc, "AA:BB:CC:00:59:07")]
    assert tipos == ["connected", "connected", "disconnected"], "sin baja inventada en medio"
    assert svc.status["startup_reconciliation"]["repaired_gaps"] == 0


# --------------------------------------------------------------------------- #
# Sin escaneo automatico, la app no sondea la red por su cuenta
# --------------------------------------------------------------------------- #
class _Servicio:
    def refresh(self, ids=None):
        return {"status": "ok"}


def test_sin_escaneo_automatico_no_se_programan_sondeos_periodicos(db, monkeypatch):
    _red(monkeypatch, [])
    svc = ScannerService(db, health_service=_Servicio(), identity_service=_Servicio())
    svc.start(scan_enabled=False)
    try:
        ids = {job.id for job in svc._scheduler.get_jobs()}
    finally:
        svc.stop()
    assert "periodic_scan" not in ids
    assert "device_health" not in ids and "device_identity" not in ids
    assert "retention_prune" in ids, "la retencion no emite trafico y debe seguir"


def test_con_escaneo_automatico_si_se_programan(db, monkeypatch):
    _red(monkeypatch, [])
    svc = ScannerService(db, health_service=_Servicio(), identity_service=_Servicio())
    svc.start(scan_enabled=True)
    try:
        ids = {job.id for job in svc._scheduler.get_jobs()}
    finally:
        svc.stop()
    assert {"periodic_scan", "device_health", "device_identity"} <= ids
