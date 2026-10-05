"""Pruebas de la revision integral del frente "control".

Cubren, con dobles (sin red real, sin .exe, sin arp/netsh reales):
  control-CO1  el bloqueo no se derriba al re-resolver una MAC propia/intermitente
  CI1          RuleEnforcer.shutdown() detiene el control para siempre
  control-CO3  sin escaneo automatico la presencia la decide la resolucion ARP
  contrato-CO1 schedules[].applied_device_ids
  contrato-CO7 GET /api/defense (observe=False) no avanza la confirmacion
  control-CO2  'Fijar ARP' usa la referencia, nunca la MAC actual bajo ataque
  CI2          unpin + estado pinned + retirada de la fijacion
  control-CO4  smtp_port invalido -> 422 (y un valor previo malo no tumba GET)
  contrato-CO6 GET /api/notifications devuelve port/user/from/tls sin secretos
  contrato-CO3/EM4  /docs y /redoc desactivados, /openapi.json disponible
  EM2          ningun subprocess de consola de agent/ abre ventana visible
  EM5          el lanzador sondea la IP a la que enlaza Uvicorn, no siempre 127.0.0.1
  EM6          console.log rota; la app congelada no duplica en consola
"""
from __future__ import annotations

import ast
import logging
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

import agent.arp_defense as ad
from agent.arp_cutter import ArpCutController
from agent.arp_defense import ArpDefense
from agent.interfaces import ActiveSubnet
from agent.rule_enforcer import RuleEnforcer
from db.repositories import DeviceRepository, RuleRepository, SettingsRepository

from test_arp_cutter import FakeBackend  # noqa: F401 (referencia de estilo)
from test_rule_enforcer import FakeCutter, _device


# --------------------------------------------------------------------------- #
# Utilidades comunes
# --------------------------------------------------------------------------- #
def _subnets_192():
    return [ActiveSubnet(iface="Ethernet", local_ip="192.168.1.10",
                         cidr="192.168.1.0/24", gateway="192.168.1.1", host_count=254)]


def _subnets_10():
    return [ActiveSubnet(iface="eth", local_ip="10.1.1.150", cidr="10.1.1.0/24",
                         gateway="10.1.1.1", host_count=254)]


class FlipBackend:
    """Backend en memoria cuyo mapa ip->mac se puede cambiar durante la prueba."""

    def __init__(self, resolved: dict, iface_mac="CC:CC:CC:CC:CC:10"):
        self.resolved = dict(resolved)
        self.iface_mac = iface_mac
        self.sent: list[dict] = []

    def resolve_mac(self, ip, iface, timeout=2.0):
        return self.resolved.get(ip)

    def interface_mac(self, iface):
        return self.iface_mac

    def send_reply(self, **kwargs):
        self.sent.append(kwargs)


class VistaPropia:
    """Backend que aprende de lo que ESTA PC anuncia: tras envenenar, la IP del
    objetivo y del gateway pasan a resolverse con la MAC local (lo que deja ver el
    registro real y disparaba control-CO1)."""

    def __init__(self, local, real):
        self.local = local
        self.vista = dict(real)
        self.sent: list[tuple] = []

    def resolve_mac(self, ip, iface, timeout=2.0):
        return self.vista.get(ip)

    def interface_mac(self, iface):
        return self.local

    def send_reply(self, *, iface, destination_ip, destination_mac,
                   claimed_ip, claimed_mac):
        self.sent.append((claimed_ip, claimed_mac))
        self.vista[claimed_ip] = claimed_mac


class _FakeSubnet:
    def __init__(self, gateway):
        self.gateway = gateway


@pytest.fixture(autouse=True)
def _limpiar_pins_arp():
    """Garantiza que ninguna prueba deje una entrada en el registro de fijaciones:
    atexit.remove_all_pins ejecutaria un `arp -d` REAL al cerrar el interprete."""
    ad._PINNED_GATEWAYS.clear()
    yield
    ad._PINNED_GATEWAYS.clear()


# --------------------------------------------------------------------------- #
# control-CO1: el bloqueo no se derriba al re-resolver
# --------------------------------------------------------------------------- #
def test_co1_reconciliaciones_no_hacen_parpadear_el_bloqueo(db):
    """Seis reconciliaciones seguidas de UNA regla de bloqueo, con un backend que
    tras envenenar resuelve el objetivo a la MAC local: el bloqueo se sostiene."""
    LOCAL, GW, T1 = "18:3D:2D:00:00:01", "40:ED:00:00:00:99", "CE:D3:D9:00:00:01"
    devices, rules = DeviceRepository(db), RuleRepository(db)
    d1 = devices.upsert_seen(mac=T1, ip="10.1.1.168", hostname=None, vendor=None,
                             device_type=None, is_random_mac=True).device_id
    backend = VistaPropia(LOCAL, {"10.1.1.1": GW, "10.1.1.168": T1})
    cutter = ArpCutController(backend=backend, subnet_provider=_subnets_10,
                              interval_seconds=3600, restore_spacing_seconds=0,
                              own_macs_provider=lambda: {LOCAL},
                              ownership_confirmations=2)
    enforcer = RuleEnforcer(db, cutter=cutter)
    rules.add("block", device_id=d1)
    try:
        estados = []
        for _ in range(6):
            devices.upsert_seen(mac=T1, ip="10.1.1.168", hostname=None, vendor=None,
                                device_type=None, is_random_mac=True)
            estados.append(enforcer.reconcile()["status"])
        assert all(s == "applied" for s in estados), estados
        assert devices.get(d1)["is_blocked"] == 1
        assert len(cutter.active_targets()) == 1
    finally:
        cutter.stop_all()


def test_co1_sesion_activa_no_se_re_resuelve():
    """Una sesion viva devuelve already_active ANTES de resolver por red: una
    lectura posterior que da la MAC local no la toca."""
    backend = FlipBackend({"192.168.1.1": "AA:AA:AA:AA:AA:01",
                           "192.168.1.50": "BB:BB:BB:BB:BB:50"})
    cutter = ArpCutController(backend=backend, subnet_provider=_subnets_192,
                              interval_seconds=3600,
                              own_macs_provider=lambda: {"CC:CC:CC:CC:CC:10"},
                              ownership_confirmations=2)
    try:
        assert cutter.start("192.168.1.50", "BB:BB:BB:BB:BB:50")["status"] == "active"
        # Como tras envenenar: la IP del objetivo se resuelve a la MAC local.
        backend.resolved["192.168.1.50"] = "CC:CC:CC:CC:CC:10"
        for _ in range(5):
            assert cutter.start("192.168.1.50", "BB:BB:BB:BB:BB:50")["status"] == "already_active"
        assert "BB:BB:BB:BB:BB:50" in cutter.active_targets()
        assert len(cutter.active_targets()) == 1
    finally:
        cutter.stop_all()


def test_co1_mac_propia_no_derriba_en_primer_arranque():
    """Sin sesion previa: si la lectura da una MAC propia (distinta de la esperada)
    NO se cancela el bloqueo; se usa la MAC esperada y el corte arranca."""
    backend = FlipBackend({"192.168.1.1": "AA:AA:AA:AA:AA:01",
                           "192.168.1.50": "CC:CC:CC:CC:CC:10"})  # MAC local
    cutter = ArpCutController(backend=backend, subnet_provider=_subnets_192,
                              interval_seconds=3600,
                              own_macs_provider=lambda: {"CC:CC:CC:CC:CC:10"},
                              ownership_confirmations=2)
    try:
        result = cutter.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
        assert result["status"] == "active"
        assert "BB:BB:BB:BB:BB:50" in cutter.active_targets()
    finally:
        cutter.stop_all()


def test_co1_cambio_de_propietario_ajeno_exige_confirmacion():
    """Una MAC AJENA distinta de la esperada solo cancela el bloqueo tras verse en
    varias lecturas: una sola no basta (resolucion intermitente de Wi-Fi)."""
    backend = FlipBackend({"192.168.1.1": "AA:AA:AA:AA:AA:01",
                           "192.168.1.50": "DD:DD:DD:DD:DD:50"})  # ajena
    cutter = ArpCutController(backend=backend, subnet_provider=_subnets_192,
                              interval_seconds=3600, own_macs_provider=lambda: set(),
                              ownership_confirmations=2)
    first = cutter.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert first["status"] == "error"
    assert "sin confirmar" in first["message"]
    assert cutter.active_targets() == {}
    second = cutter.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert second["status"] == "error"
    assert "ahora pertenece" in second["message"]


# --------------------------------------------------------------------------- #
# CI1: shutdown() detiene el control para siempre en el proceso
# --------------------------------------------------------------------------- #
def test_shutdown_detiene_el_control_y_bloquea_reconcile(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:31", "192.168.1.81")
    rules.add("block", device_id=device_id)
    service = RuleEnforcer(db, cutter=cutter)

    assert service.reconcile()["status"] == "applied"
    assert devices.get(device_id)["is_blocked"] == 1

    service.shutdown()
    assert cutter.active_targets() == {}
    assert devices.get(device_id)["is_blocked"] == 0

    # Un ciclo de escaneo que reconcilia DESPUES del cierre no vuelve a cortar.
    cutter.started.clear()
    service.reconcile()
    assert cutter.started == []
    assert cutter.active_targets() == {}
    assert devices.get(device_id)["is_blocked"] == 0

    # Idempotente: volver a llamarla no lanza.
    service.shutdown()


# --------------------------------------------------------------------------- #
# control-CO3: sin escaneo automatico la presencia la decide el cortador
# --------------------------------------------------------------------------- #
def _envejecer(db, device_id, horas=2):
    stale = (datetime.now(timezone.utc) - timedelta(hours=horas)).isoformat()
    with db.connect() as connection:
        connection.execute("UPDATE devices SET last_seen = ? WHERE id = ?",
                            (stale, device_id))


def test_co3_sin_escaneo_el_bloqueo_no_depende_de_last_seen(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:41", "192.168.1.91")
    rules.add("block", device_id=device_id)
    _envejecer(db, device_id)

    service = RuleEnforcer(db, cutter=cutter, online_ttl=90, scan_enabled=False)
    result = service.reconcile()

    assert result["status"] == "applied"
    assert cutter.started == [("192.168.1.91", "AA:BB:CC:00:00:41")]
    assert devices.get(device_id)["is_blocked"] == 1


def test_co3_con_escaneo_sigue_respetando_online_ttl(db):
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:42", "192.168.1.92")
    rules.add("block", device_id=device_id)
    _envejecer(db, device_id)

    service = RuleEnforcer(db, cutter=cutter, online_ttl=90, scan_enabled=True)
    result = service.reconcile()

    assert result["status"] == "pending"
    assert cutter.started == []


def test_co3_sin_escaneo_equipo_ausente_queda_pendiente(db):
    devices, rules = DeviceRepository(db), RuleRepository(db)
    device_id = _device(devices, "AA:BB:CC:00:00:43", "192.168.1.93")
    rules.add("block", device_id=device_id)

    service = RuleEnforcer(db, cutter=FakeCutter(fail=True), online_ttl=90,
                           scan_enabled=False)
    result = service.reconcile()

    assert result["status"] == "pending"
    assert devices.get(device_id)["is_blocked"] == 0


# --------------------------------------------------------------------------- #
# contrato-CO1: schedules[].applied_device_ids
# --------------------------------------------------------------------------- #
def test_contrato_schedules_expone_applied_device_ids(db):
    devices, rules = DeviceRepository(db), RuleRepository(db)
    device_id = _device(devices, "AA:BB:CC:00:00:51", "192.168.1.101")
    rules.add("schedule", device_id=device_id, schedule_start="00:00",
              schedule_end="00:00")  # franja de 24 h: siempre en franja

    aplicado = RuleEnforcer(db, cutter=FakeCutter()).reconcile()
    sch = aplicado["schedules"][0]
    assert sch["currently_blocking"] is True
    assert sch["applied_device_ids"] == [device_id]

    sin_aplicar = RuleEnforcer(db, cutter=FakeCutter(fail=True)).reconcile()
    sch2 = sin_aplicar["schedules"][0]
    assert sch2["currently_blocking"] is True
    assert sch2["applied_device_ids"] == []


# --------------------------------------------------------------------------- #
# contrato-CO7: la lectura del panel no avanza la confirmacion de la defensa
# --------------------------------------------------------------------------- #
def test_co7_lectura_del_panel_no_avanza_la_confirmacion(db, monkeypatch):
    s = SettingsRepository(db)
    d = ArpDefense(s, local_macs_provider=lambda: set(), confirm_reads=2)
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "AA:BB:CC:DD:EE:FF")
    d.check("192.168.1.1")  # fija la referencia
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "66:66:66:66:66:66")

    p1 = d.check("192.168.1.1", observe=False)
    p2 = d.check("192.168.1.1", observe=False)
    assert p1["spoofed"] is False and p1["observations"] == 0
    assert p2["spoofed"] is False and p2["observations"] == 0

    # Las rondas del escaner (observe=True) siguen partiendo de cero: la primera
    # queda pendiente y la segunda confirma.
    r1 = d.check("192.168.1.1")
    assert r1["spoofed"] is False and r1["observations"] == 1
    assert r1["pending_confirmation"] is True
    assert d.check("192.168.1.1")["spoofed"] is True


def test_co7_la_lectura_del_panel_refleja_una_suplantacion_confirmada(db, monkeypatch):
    s = SettingsRepository(db)
    d = ArpDefense(s, local_macs_provider=lambda: set(), confirm_reads=2)
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "AA:BB:CC:DD:EE:FF")
    d.check("192.168.1.1")
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "66:66:66:66:66:66")
    d.check("192.168.1.1")                                  # escaner 1
    assert d.check("192.168.1.1")["spoofed"] is True        # escaner 2 confirma
    panel = d.check("192.168.1.1", observe=False)
    assert panel["spoofed"] is True
    assert panel["observations"] >= 2


# --------------------------------------------------------------------------- #
# control-CO2 / CI2 / contrato-1: fijar, estado pinned y desfijar
# --------------------------------------------------------------------------- #
def _fake_arp_subprocess(monkeypatch):
    """Sustituye subprocess.run en arp_defense para no tocar la tabla ARP real."""
    calls: list[list] = []

    class _R:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, *a, **k):
        calls.append(list(cmd))
        return _R()

    monkeypatch.setattr(ad.subprocess, "run", fake_run)
    return calls


async def test_co2_pin_usa_la_referencia_no_la_mac_actual(client, app, monkeypatch):
    import agent.interfaces as ifaces
    monkeypatch.setattr(ifaces, "list_active_subnets",
                        lambda include_virtual=False: [_FakeSubnet("192.168.1.1")])
    app.state.settings_repo.set("arp_baseline_192.168.1.1", "40:ED:00:00:00:99")
    # La tabla ARP muestra ahora al 'atacante', distinto de la referencia.
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "DE:AD:BE:EF:00:01")
    calls = _fake_arp_subprocess(monkeypatch)

    r = await client.post("/api/defense/pin")
    assert r.status_code == 200
    # Se fija la MAC de REFERENCIA, nunca la actual (la del atacante).
    assert r.json()["mac"] == "40:ED:00:00:00:99"
    assert ["arp", "-s", "192.168.1.1", "40-ed-00-00-00-99"] in calls
    assert not any(c[:3] == ["arp", "-s", "192.168.1.1"] and c[3] == "de-ad-be-ef-00-01"
                   for c in calls)


async def test_co2_pin_se_niega_si_hay_suplantacion_confirmada(client, app, monkeypatch):
    import agent.interfaces as ifaces
    monkeypatch.setattr(ifaces, "list_active_subnets",
                        lambda include_virtual=False: [_FakeSubnet("192.168.1.1")])
    app.state.settings_repo.set("arp_baseline_192.168.1.1", "40:ED:00:00:00:99")
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "DE:AD:BE:EF:00:01")
    calls = _fake_arp_subprocess(monkeypatch)
    # Que la defensa de la app ya tenga la suplantacion confirmada.
    app.state.defense.confirm_reads = 1
    app.state.defense._local_macs_provider = lambda: set()
    app.state.defense.check("192.168.1.1")  # ronda del escaner que confirma

    r = await client.post("/api/defense/pin")
    assert r.status_code == 409
    assert not any(c and c[0] == "arp" and c[1] == "-s" for c in calls)


async def test_ci2_pin_unpin_y_estado_pinned(client, app, monkeypatch):
    import agent.interfaces as ifaces
    monkeypatch.setattr(ifaces, "list_active_subnets",
                        lambda include_virtual=False: [_FakeSubnet("192.168.1.1")])
    app.state.settings_repo.set("arp_baseline_192.168.1.1", "40:ED:00:00:00:99")
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "40:ED:00:00:00:99")
    app.state.defense._local_macs_provider = lambda: set()
    calls = _fake_arp_subprocess(monkeypatch)

    antes = await client.get("/api/defense")
    assert antes.json()["pinned"] is False
    assert antes.json()["pinned_mac"] is None

    pin = await client.post("/api/defense/pin")
    assert pin.status_code == 200
    assert ["arp", "-s", "192.168.1.1", "40-ed-00-00-00-99"] in calls

    durante = await client.get("/api/defense")
    assert durante.json()["pinned"] is True
    assert durante.json()["pinned_mac"] == "40:ED:00:00:00:99"

    unpin = await client.post("/api/defense/unpin")
    assert unpin.status_code == 200
    body = unpin.json()
    assert body["ok"] is True and body["gateway"] == "192.168.1.1"
    assert ["arp", "-d", "192.168.1.1"] in calls

    despues = await client.get("/api/defense")
    assert despues.json()["pinned"] is False


def test_ci2_remove_all_pins_retira_lo_fijado(monkeypatch):
    calls = _fake_arp_subprocess(monkeypatch)
    ad._PINNED_GATEWAYS.clear()
    ok, _ = ad.pin_gateway("10.0.0.1", "AA:BB:CC:DD:EE:FF")
    assert ok and ad.pinned_mac("10.0.0.1") == "AA:BB:CC:DD:EE:FF"
    retiradas = ad.remove_all_pins()
    assert retiradas == 1
    assert ad.pinned_mac("10.0.0.1") is None
    assert ["arp", "-d", "10.0.0.1"] in calls


# --------------------------------------------------------------------------- #
# control-CO4 / contrato-CO6: validacion y exposicion de notificaciones
# --------------------------------------------------------------------------- #
async def test_co4_smtp_port_no_numerico_da_422(client):
    r = await client.put("/api/notifications", json={"smtp_port": "abc"})
    assert r.status_code == 422
    assert (await client.get("/api/notifications")).status_code == 200


async def test_co4_smtp_port_fuera_de_rango_da_422(client):
    assert (await client.put("/api/notifications", json={"smtp_port": "70000"})).status_code == 422
    assert (await client.put("/api/notifications", json={"smtp_port": "0"})).status_code == 422
    assert (await client.put("/api/notifications", json={"smtp_port": "-1"})).status_code == 422


async def test_co4_valor_invalido_previo_no_tumba_get(client, app):
    # Simula un smtp_port invalido ya persistido (sin pasar por la validacion).
    app.state.settings_repo.set("notif_smtp_port", "abc")
    app.state.settings_repo.set("notif_smtp_enabled", "true")
    app.state.settings_repo.set("notif_smtp_host", "mail.local")
    app.state.settings_repo.set("notif_smtp_to", "yo@local")
    r = await client.get("/api/notifications")
    assert r.status_code == 200  # SmtpNotifier degrada a 587 en vez de lanzar 500


async def test_co6_get_devuelve_puerto_usuario_remitente_tls_sin_secretos(client):
    put = await client.put("/api/notifications", json={
        "smtp_enabled": True, "smtp_host": "mail.local", "smtp_to": "yo@local",
        "smtp_port": "25", "smtp_user": "u", "smtp_from": "from@local",
        "smtp_password": "SECRETO", "smtp_tls": False})
    assert put.status_code == 200
    cfg = (await client.get("/api/notifications")).json()["config"]
    assert cfg["email"]["port"] == "25"
    assert cfg["email"]["user"] == "u"
    assert cfg["email"]["from"] == "from@local"
    assert cfg["email"]["tls"] is False
    assert "SECRETO" not in str(cfg)


# --------------------------------------------------------------------------- #
# contrato-CO3 / EM4: /docs y /redoc desactivados; /openapi.json disponible
# --------------------------------------------------------------------------- #
async def test_em4_docs_desactivados_pero_openapi_disponible(client):
    assert (await client.get("/docs")).status_code == 404
    assert (await client.get("/redoc")).status_code == 404
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    assert "paths" in r.json()


# --------------------------------------------------------------------------- #
# EM2: ningun subprocess de consola de agent/ abre una ventana visible
# --------------------------------------------------------------------------- #
def test_em2_subprocesos_de_consola_ocultan_la_ventana():
    agent_dir = pathlib.Path(__file__).resolve().parents[1] / "agent"
    console = {"arp", "netsh", "ping", "powershell", "powershell.exe", "cmd",
               "cmd.exe", "ipconfig", "route", "wmic", "sc", "net", "schtasks",
               "tasklist", "reg"}
    violaciones = []
    for path in sorted(agent_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr in ("run", "Popen")):
                continue
            if not node.args:
                continue
            arg0 = node.args[0]
            if not (isinstance(arg0, ast.List) and arg0.elts):
                continue
            head = arg0.elts[0]
            cmd = head.value if isinstance(head, ast.Constant) and isinstance(head.value, str) else None
            if cmd is None or cmd.lower() not in console:
                continue
            # Debe ocultar la ventana: creationflags=... o un **kwargs que lo lleve.
            oculta = any(kw.arg == "creationflags" or kw.arg is None for kw in node.keywords)
            if not oculta:
                violaciones.append(f"{path.name}:{node.lineno} ({cmd})")
    assert not violaciones, ("subprocess de consola sin CREATE_NO_WINDOW: "
                             + "; ".join(violaciones))


# --------------------------------------------------------------------------- #
# EM5: el lanzador sondea la IP a la que enlaza Uvicorn
# --------------------------------------------------------------------------- #
class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"configured":true,"auth_required":true}'


def test_em5_wait_until_ready_sondea_la_ip_concreta(monkeypatch):
    import launcher
    pedidos = []
    monkeypatch.setattr(launcher.urllib.request, "urlopen",
                        lambda url, timeout=0: pedidos.append(url) or _Resp())
    cfg = type("Cfg", (), {"host": "192.168.0.15", "port": 8080})()
    assert launcher.wait_until_ready(cfg, timeout=0.1) is True
    assert pedidos == ["http://192.168.0.15:8080/api/auth/status"]


def test_em5_probe_host_normaliza_comodines():
    import launcher
    assert launcher._probe_host(type("C", (), {"host": "0.0.0.0"})()) == "127.0.0.1"
    assert launcher._probe_host(type("C", (), {"host": ""})()) == "127.0.0.1"
    assert launcher._probe_host(type("C", (), {"host": "localhost"})()) == "127.0.0.1"
    assert launcher._probe_host(type("C", (), {"host": "::"})()) == "[::1]"
    assert launcher._probe_host(type("C", (), {"host": "192.168.0.15"})()) == "192.168.0.15"


def test_em5_existing_instance_consulta_la_ip_concreta(monkeypatch):
    import launcher
    pedidos = []
    monkeypatch.setattr(launcher.urllib.request, "urlopen",
                        lambda url, timeout=0: pedidos.append(url) or _Resp())
    cfg = type("Cfg", (), {"host": "192.168.0.15", "port": 8080})()
    assert launcher.existing_instance(cfg) is True
    assert pedidos == ["http://192.168.0.15:8080/api/auth/status"]


# --------------------------------------------------------------------------- #
# EM6: console.log rota; la app congelada no duplica en consola
# --------------------------------------------------------------------------- #
def test_em6_console_log_se_rota_al_superar_el_limite(monkeypatch, tmp_path):
    import apppaths
    import launcher
    monkeypatch.setattr(apppaths, "log_dir", lambda: tmp_path)
    grande = tmp_path / "console.log"
    grande.write_text("x" * 1_100_000, encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    launcher.ensure_std_streams()

    rotado = tmp_path / "console.log.1"
    assert rotado.exists() and rotado.stat().st_size > 1_000_000
    assert (tmp_path / "console.log").stat().st_size < 1000


def test_em6_app_congelada_no_anade_handler_de_consola(monkeypatch, tmp_path):
    import api.logging_setup as ls
    monkeypatch.setattr(ls, "_is_frozen", lambda: True)
    ls.setup_logging(str(tmp_path))
    logging.getLogger("lanmanager.revision").info("linea de prueba EM6")

    root = logging.getLogger("lanmanager")
    # No debe quedar ningun StreamHandler de consola (solo los de archivo).
    assert not any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in root.handlers
    )
    contenido = (tmp_path / "app.log").read_text(encoding="utf-8")
    assert "linea de prueba EM6" in contenido
