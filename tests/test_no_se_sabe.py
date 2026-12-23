"""«No lo sé» no es «no»: presencia que la app no pudo mirar, y silencio de un
equipo que siempre contesta."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent.interfaces import ActiveSubnet
from agent.network_insights import DeviceHealthService
from agent.scanner_service import ScannerService
from api.routers.devices import compute_online, network_context, presence_unknown, to_device_out
from db.repositories import DeviceMetricRepository, iso
from test_revision_panel import con_node, js  # noqa: F401

AHORA = datetime.now(timezone.utc)
RED = ActiveSubnet(iface="Ethernet", cidr="192.168.1.0/24", local_ip="192.168.1.9",
                   gateway="192.168.1.1", host_count=254)


def test_un_reloj_atrasado_no_pone_a_todos_en_linea():
    ahora = datetime.now(timezone.utc)      # no AHORA: es de cuando se importo el archivo
    assert compute_online(iso(ahora), 90) is True
    assert compute_online(iso(ahora + timedelta(hours=1)), 90) is False
    assert compute_online(iso(ahora + timedelta(seconds=20)), 90) is True      # desfase normal


@pytest.mark.parametrize("ip, vista, espera", [
    ("192.168.1.5", {"stale": None, "blind": {}}, None),                       # se miro y no esta
    ("192.168.1.5", {"stale": "la app no escanea", "blind": {}}, "la app no escanea"),
    ("192.168.1.5", {"stale": None, "blind": {"192.168.1.0/24": "el router no contesto"}},
     "no se pudo mirar su red: el router no contesto"),
    ("10.9.9.9", {"stale": None, "blind": {}}, "es de otra red y desde aquí no se puede ver"),
    ("10.9.9.9", None, None),                                                  # sin escaner: como siempre
])
def test_por_que_no_se_sabe_si_esta(ip, vista, espera):
    contexto = network_context(ip, [RED])
    assert presence_unknown(False, contexto, vista) == espera
    assert presence_unknown(True, contexto, vista) is None


def test_otra_red_con_el_mismo_rango_tampoco_se_sabe():
    fila = {"id": 1, "mac": "A4:00:00:00:00:01", "ip": "192.168.1.5", "is_random_mac": 0,
            "first_seen": iso(AHORA - timedelta(days=3)), "last_seen": iso(AHORA - timedelta(days=1))}
    salida = lambda gw: to_device_out(  # noqa: E731
        fila, 90, networks=[RED], local_macs=frozenset(), gateway_mac="AA:01",
        current_gateways={"192.168.1.0/24": gw}, vista={"stale": None, "blind": {}})
    assert salida("AA:01")["presence_unknown"] is None
    assert "otra red" in salida("AA:02")["presence_unknown"]


@pytest.mark.parametrize("cambio, minutos, duerme", [
    ({"device_type": "Telefono / tablet"}, 6, True),
    ({"device_type": "Computadora", "is_random_mac": 1}, 6, True),      # una MAC privada es de algo que se lleva encima
    ({"device_type": "Telefono / tablet"}, 16, False),                  # ya pasó el margen: no está
    ({"device_type": "Computadora"}, 6, False),
    ({"device_type": "Computadora", "custom_type": "Reloj"}, 6, True),  # manda lo que dijo el dueño
    ({"device_type": "Telefono / tablet"}, 0, None),                    # en línea
    ({"device_type": "Telefono / tablet", "is_watched": 1}, 6, False),  # de un vigilado se quiere saber ya
])
def test_un_movil_que_se_vio_hace_nada_quiza_duerme(cambio, minutos, duerme):
    fila = {"id": 1, "mac": "A4:00:00:00:00:01", "ip": "192.168.1.5", "is_random_mac": 0, "first_seen": iso(AHORA - timedelta(days=3)),
            "last_seen": iso(datetime.now(timezone.utc) - timedelta(minutes=minutos)), **cambio}
    d = to_device_out(fila, 90, networks=[RED], local_macs=frozenset(), vista={"stale": None, "blind": {}})
    assert d["online"] is (duerme is None) and d["presence_unknown"] is None, "solo cambia lo que se pinta"
    assert (d["maybe_asleep"] or "").startswith("puede estar dormido") is bool(duerme)
    ciego = to_device_out(fila, 90, networks=[RED], local_macs=frozenset(), vista={"stale": "la app no escanea", "blind": {}})
    assert ciego["maybe_asleep"] is None, "si no se miró, no se sabe ni eso"


@con_node
def test_el_panel_dice_quiza_dormido_y_no_sin_conexion(js):  # noqa: F811
    lista, en_casa, normal = js("""const d = { online: false, last_seen: new Date(Date.now() - 6 * 60e3).toISOString(), maybe_asleep: "puede estar dormido" };
        return [statusCell(d), casaConexion(d), statusCell({ ...d, maybe_asleep: null })];""")
    assert "Quizá dormido" in lista and "st unk" in lista and "Sin conexión" not in lista
    assert en_casa.startswith("No contesta ") and en_casa.endswith("puede estar dormido")
    assert "Sin conexión" in normal


async def test_una_ruta_caida_no_convierte_la_red_de_detras_en_una_red_anterior(client, app, seed, monkeypatch):
    """Quien cuelga del otro router sigue en casa: si la ruta no está puesta, no se sabe de él, pero no es de «otra red»."""
    from agent.routed_presence import RoutedSubnet
    from api.routers import devices

    monkeypatch.setattr(devices, "_physical_subnets", lambda max_age=None: [RED])
    monkeypatch.setattr(app.state.scanner, "presence_gaps", lambda: {"stale": None, "blind": {}})
    ruta = RoutedSubnet("10.9.9.0/24", "192.168.1.50")
    did = seed(app, mac="AA:BB:CC:00:00:01", ip="10.9.9.7").device_id
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (iso(AHORA - timedelta(hours=2)), did))
    servicio = app.state.routed_presence
    monkeypatch.setattr(servicio, "specs", [ruta])

    async def ver(puestas):
        monkeypatch.setattr(servicio, "active_specs", lambda: puestas)
        return next(d for d in (await client.get("/api/devices")).json() if d["id"] == did), (await client.get("/api/overview")).json()

    caida, portada = await ver([])
    assert "Red anterior" not in caida["network_label"] and caida["network_kind"] == "routed" and not caida["network_active"]
    assert caida["presence_unknown"] == "no se pudo mirar su red: no está puesta la ruta que pasa por 192.168.1.50"
    assert "10.9.9.0/24" not in [r["cidr"] for r in portada["networks"]], "no se está en esa red"
    bien, portada = await ver([ruta])
    assert bien["network_label"] == caida["network_label"] and bien["network_active"] and bien["presence_unknown"] is None
    assert "10.9.9.0/24" in [r["cidr"] for r in portada["networks"]]


def test_el_escaner_dice_cuando_dejo_de_mirar(db):
    svc = ScannerService(db, interval_seconds=30, online_ttl=90)
    assert svc.presence_gaps() is None                    # sin poner en marcha
    svc._scheduler = SimpleNamespace()
    assert "primer escaneo" in svc.presence_gaps()["stale"]
    svc._last_scan_at = datetime.now(timezone.utc) - timedelta(seconds=140)
    assert svc.presence_gaps()["stale"] is None
    svc._last_scan_at -= timedelta(seconds=20)
    assert "no escanea la red desde las" in svc.presence_gaps()["stale"]


# -- la portada ----------------------------------------------------------------------------
@pytest.fixture
def portada(db, repos, monkeypatch):
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.config import Config
    import api.routers.overview as ov
    app = create_app(Config(db_path=str(db.path), auto_scan=False, auth_required=False))
    monkeypatch.setattr(ov, "current_networks", lambda *a, **k: [RED])
    vista = {"stale": None, "blind": {}}
    monkeypatch.setattr(ov, "presence_gaps", lambda st: vista)
    with TestClient(app) as c:
        yield SimpleNamespace(pedir=lambda: c.get("/api/overview").json(), vista=vista, repos=repos)


def _vigilado(repos, visto, ip="192.168.1.50"):
    i = repos["dev"].upsert_seen(mac="A4:00:00:00:00:50", ip=ip, hostname="camara", vendor=None,
                                 device_type=None, is_random_mac=False, seen_at=visto).device_id
    repos["dev"].set_watched(i, True)
    return i


def test_un_vigilado_que_no_se_puede_ver_no_sale_como_caido(portada):
    _vigilado(portada.repos, AHORA - timedelta(hours=5))
    r = portada.pedir()
    assert r["counts"]["watched_offline"] == 1 and r["not_visible"]["watched"] == 0
    portada.vista["blind"] = {"192.168.1.0/24": "el router no contestó al barrido"}
    r = portada.pedir()
    assert r["counts"]["watched_offline"] == 0 and r["not_visible"] == {"total": 1, "watched": 1}
    assert [x for x in r["attention"] if x["kind"] == "watched_down"] == []


def test_la_caida_se_fecha_en_lo_ultimo_que_se_supo(portada):
    visto = AHORA - timedelta(hours=2)
    i = _vigilado(portada.repos, visto)
    portada.repos["ev"].add(i, "disconnected", ts=AHORA - timedelta(days=4))      # otra vez, no esta
    caido = next(x for x in portada.pedir()["attention"] if x["kind"] == "watched_down")
    assert caido["at"] == iso(visto)


def test_una_baja_deducida_se_marca(portada):
    i = _vigilado(portada.repos, AHORA - timedelta(hours=2))
    portada.repos["ev"].add(i, "disconnected", ts=AHORA - timedelta(hours=2),
                            detail="Inferido: ultima observacion antes de un hueco sin escaneo")
    portada.repos["ev"].add(i, "disconnected", ts=AHORA - timedelta(hours=1))
    assert [e["inferred"] for e in portada.pedir()["recent_activity"]] == [False, True]


# -- salud segun la costumbre ----------------------------------------------------------------
def _muestras(db, device_id, dia, *, ok, mudo):
    """Un dia de mediciones: `ok` respondidas a ping y `mudo` en la red sin responder."""
    base = datetime.now(timezone.utc) - timedelta(days=dia, minutes=30)
    # Dentro del mismo dia UTC para que la cuenta por dias no dependa de la hora.
    base = base.replace(hour=12, minute=0) if dia else base
    with db.connect() as c:
        c.executemany(
            "INSERT INTO device_metrics (device_id, timestamp, reachable, latency_ms, packet_loss_pct,"
            " source) VALUES (?,?,?,?,?,?)",
            [(device_id, iso(base - timedelta(seconds=10 * n)), int(n < ok), 5.0 if n < ok else None,
              None, "icmp" if n < ok else "presence") for n in range(ok + mudo)])


def _equipo(repos, n):
    return repos["dev"].upsert_seen(mac=f"A4:00:00:00:01:{n:02X}", ip=f"192.168.1.{n}", hostname=None,
                                    vendor=None, device_type=None, is_random_mac=False).device_id


def test_el_silencio_de_quien_siempre_contesta_es_un_fallo(db, repos):
    pc, movil, nuevo = (_equipo(repos, n) for n in (10, 11, 12))
    for dia in (2, 3, 4, 5):
        _muestras(db, pc, dia, ok=60, mudo=2)
        _muestras(db, movil, dia, ok=20, mudo=40)
    for equipo in (pc, movil, nuevo):
        _muestras(db, equipo, 0, ok=30, mudo=30)
    resumen = {r["device_id"]: r for r in DeviceHealthService(db).summaries(hours=24)}
    assert (resumen[pc]["failed_pct"], resumen[pc]["silent_present_pct"]) == (50.0, 0.0)
    assert "falló 30 de 60 veces" in resumen[pc]["health_note"]
    for equipo in (movil, nuevo):          # el que duerme, y el que aun no se conoce
        assert (resumen[equipo]["failed_pct"], resumen[equipo]["silent_present_pct"]) == (0.0, 50.0)


def test_un_dia_malo_no_cambia_la_costumbre_y_pocas_muestras_no_la_crean(db, repos):
    pc, poco = _equipo(repos, 20), _equipo(repos, 21)
    for dia in (2, 3, 4):
        _muestras(db, pc, dia, ok=60, mudo=0)
        _muestras(db, poco, dia, ok=10, mudo=0)
    _muestras(db, pc, 5, ok=5, mudo=55)
    assert DeviceHealthService(db).habitual_responders() == {pc}


def test_la_latencia_dice_cuantas_mediciones_hay_detras(db, repos):
    i = _equipo(repos, 30)
    m = DeviceMetricRepository(db)
    m.add(i, reachable=True, latency_ms=5.0, packet_loss_pct=0.0)
    m.add(i, reachable=False, latency_ms=None, packet_loss_pct=None)
    assert m.series(i)["summary"]["latency_samples"] == 1


@pytest.mark.parametrize("desfase_us, cuenta", [(0, 1), (-1, 1), (1, 0)])
def test_la_medida_de_este_mismo_instante_entra_en_el_ultimo_tramo(db, repos, monkeypatch, desfase_us, cuenta):
    # Hasta Python 3.12 el reloj de Windows avanza a saltos de 15 ms: medir y
    # preguntar caen en la misma marca, y esa medida se descartaba.
    import db.repositories as repo
    ahora = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(repo, "utcnow", lambda: ahora)
    i = _equipo(repos, 31)
    m = DeviceMetricRepository(db)
    m.add(i, reachable=True, latency_ms=5.0, packet_loss_pct=0.0, ts=ahora + timedelta(microseconds=desfase_us))
    serie = m.series(i)
    assert serie["summary"]["latency_samples"] == cuenta == serie["points"][-1]["samples"]
