"""Perfeccionamiento del bloque de control (defensa ARP, notificaciones, horarios).

Todo con mocks: no se envian paquetes, no se lee la red real ni se mandan avisos.
"""
from __future__ import annotations

import sys

import agent.arp_defense as ad
import agent.speedtest as speedtest
from agent.arp_cutter import ArpCutController, all_claimed_local_macs
from agent.arp_defense import ArpDefense
from agent.interfaces import ActiveSubnet
from db.repositories import SettingsRepository

from test_arp_cutter import FakeBackend


# --------------------------------------------------------------------------- #
# Falso positivo real: la MAC "atacante" es una interfaz de esta misma PC.
# --------------------------------------------------------------------------- #
# Datos tomados del incidente reportado: el gateway 192.168.0.1 pasaba de la MAC
# del router real a 18:3D:2D:D0:4B:BC, que es el adaptador Ethernet de ESTA PC.
ROUTER_REAL = "40:ED:00:D0:29:99"
ETH_LOCAL = "18:3D:2D:D0:4B:BC"
WIFI_LOCAL = "B8:F7:75:D0:6C:DB"


def test_mac_local_no_se_marca_como_suplantacion(db, monkeypatch):
    """Reproduce el incidente: baseline = router real, y luego el gateway aparece
    con la MAC de una interfaz local (Ethernet en otra red). NO es un ataque."""
    s = SettingsRepository(db)
    s.set("arp_baseline_192.168.0.1", ROUTER_REAL)
    # Se comparan TODAS las MAC locales, no solo la del adaptador activo.
    defensa = ArpDefense(s, local_macs_provider=lambda: {ETH_LOCAL, WIFI_LOCAL})

    monkeypatch.setattr(ad, "gateway_mac", lambda ip: ETH_LOCAL)
    res = defensa.check("192.168.0.1")

    assert res["spoofed"] is False, "la MAC propia no puede ser una suplantacion"
    assert res["current_is_local"] is True
    assert res["self_inflicted"] is True
    assert res["baseline"] == ROUTER_REAL      # la referencia no se pisa
    assert res["current"] == ETH_LOCAL
    assert "este equipo" in res["detail"]


def test_segundo_gateway_del_incidente_tambien_es_falso_positivo(db, monkeypatch):
    """El otro gateway del incidente (192.168.100.1 -> 18:3D...) es el mismo caso."""
    s = SettingsRepository(db)
    s.set("arp_baseline_192.168.100.1", "28:DE:E5:D0:08:91")
    defensa = ArpDefense(s, local_macs_provider=lambda: {ETH_LOCAL})
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: ETH_LOCAL)
    assert defensa.check("192.168.100.1")["spoofed"] is False


def test_el_bloqueo_propio_activo_no_dispara_la_defensa(db, monkeypatch):
    """Si hay un bloqueo ARP activo, esta PC se anuncia como gateway con su propia
    MAC. La defensa debe reconocerla via `all_claimed_local_macs` y no alertar."""
    backend = FakeBackend()
    subred = lambda: [ActiveSubnet(
        iface="Ethernet", local_ip="192.168.1.10", cidr="192.168.1.0/24",
        gateway="192.168.1.1", host_count=254,
    )]
    ctl = ArpCutController(backend=backend, subnet_provider=subred, interval_seconds=60)
    try:
        assert ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")["status"] == "active"
        # El backend falso anuncia la MAC local CC:CC:CC:CC:CC:10.
        assert "CC:CC:CC:CC:CC:10" in all_claimed_local_macs()

        s = SettingsRepository(db)
        s.set("arp_baseline_192.168.1.1", "AA:AA:AA:AA:AA:01")
        # Proveedor real: une interfaces + sesiones de bloqueo propias.
        defensa = ArpDefense(s, local_macs_provider=ad.local_interface_macs)
        monkeypatch.setattr(ad, "gateway_mac", lambda ip: "CC:CC:CC:CC:CC:10")
        res = defensa.check("192.168.1.1")
        assert res["spoofed"] is False
        assert res["self_inflicted"] is True
    finally:
        ctl.stop_all()


def test_la_oscilacion_real_local_no_repite_alertas(db, monkeypatch):
    """La causa de las 8 alertas cada 2 min: la lectura oscilaba entre la MAC real
    y la MAC local. Mientras la "nueva" sea local, nunca hay suplantacion, asi que
    el detector no entra y sale del estado de alerta."""
    s = SettingsRepository(db)
    s.set("arp_baseline_192.168.0.1", ROUTER_REAL)
    defensa = ArpDefense(s, local_macs_provider=lambda: {ETH_LOCAL})

    lecturas = [ROUTER_REAL, ETH_LOCAL, ROUTER_REAL, ETH_LOCAL, ETH_LOCAL, ROUTER_REAL]
    for mac in lecturas:
        monkeypatch.setattr(ad, "gateway_mac", lambda ip, m=mac: m)
        assert defensa.check("192.168.0.1")["spoofed"] is False


def test_primer_arranque_no_fija_una_mac_local_como_referencia(db, monkeypatch):
    """Si el primer arranque ocurre con un bloqueo activo, no debe grabarse la MAC
    propia como "router de verdad": lo contrario convertiria al router real en un
    falso ataque permanente."""
    s = SettingsRepository(db)
    defensa = ArpDefense(s, local_macs_provider=lambda: {ETH_LOCAL})
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: ETH_LOCAL)
    res = defensa.check("192.168.0.1")
    assert res["first_run"] is True
    assert res["spoofed"] is False
    assert s.get("arp_baseline_192.168.0.1") is None   # no se fijo nada
    # Cuando aparece el router real, SI se fija como referencia.
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: ROUTER_REAL)
    res2 = defensa.check("192.168.0.1")
    assert res2["first_run"] is True
    assert s.get("arp_baseline_192.168.0.1") == ROUTER_REAL


def test_ataque_ajeno_sostenido_se_sigue_detectando(db, monkeypatch):
    """La salvaguarda no puede tapar un ataque de verdad: una MAC AJENA sostenida
    se confirma y se declara suplantacion."""
    s = SettingsRepository(db)
    s.set("arp_baseline_192.168.0.1", ROUTER_REAL)
    defensa = ArpDefense(s, local_macs_provider=lambda: {ETH_LOCAL, WIFI_LOCAL},
                         confirm_reads=2)
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: "DE:AD:BE:EF:00:01")
    assert defensa.check("192.168.0.1")["spoofed"] is False    # 1a lectura: pendiente
    confirmado = defensa.check("192.168.0.1")                  # 2a lectura: confirmado
    assert confirmado["spoofed"] is True
    assert confirmado["current_is_local"] is False


# --------------------------------------------------------------------------- #
# Test de velocidad: la descarga a goteo no puede durar mas que el plazo.
# --------------------------------------------------------------------------- #
class _FakeDownload:
    """Respuesta de descarga en streaming que entrega trozos indefinidamente."""

    def __init__(self, chunk=b"0" * 65536, veces=1000):
        self._chunk = chunk
        self._veces = veces

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, size):
        for _ in range(self._veces):
            yield self._chunk


def _fake_requests(capturado, download):
    class FakeRequests:
        @staticmethod
        def get(url, timeout=None, stream=False):
            capturado.setdefault("get_timeouts", []).append(timeout)
            if stream:
                return download
            return object()

        @staticmethod
        def post(url, data=None, timeout=None):
            capturado["post_timeout"] = timeout
            return object()

    return FakeRequests


def _reloj_que_avanza(monkeypatch, paso=1.0):
    estado = {"t": 0.0}

    def monotonic():
        estado["t"] += paso
        return estado["t"]

    monkeypatch.setattr(speedtest.time, "monotonic", monotonic)
    return estado


def test_speedtest_trunca_la_descarga_que_excede_el_plazo(monkeypatch):
    capturado: dict = {}
    monkeypatch.setitem(sys.modules, "requests",
                        _fake_requests(capturado, _FakeDownload(veces=10_000)))
    _reloj_que_avanza(monkeypatch, paso=1.0)

    res = speedtest.run_speedtest(upload_bytes=1000, timeout=30, max_seconds=3)

    assert res["ok"] is True
    assert res["truncated"] is True, "una descarga a goteo debe cortarse en el plazo"
    assert res["downloaded_bytes"] > 0
    # El timeout por socket nunca supera el presupuesto total (min(timeout, max_seconds)).
    assert max(t for t in capturado["get_timeouts"] if t is not None) <= 3


def test_speedtest_descarga_normal_no_se_marca_truncada(monkeypatch):
    capturado: dict = {}
    monkeypatch.setitem(sys.modules, "requests",
                        _fake_requests(capturado, _FakeDownload(veces=2)))
    _reloj_que_avanza(monkeypatch, paso=0.01)

    res = speedtest.run_speedtest(upload_bytes=1000, timeout=30, max_seconds=30)

    assert res["ok"] is True
    assert res["truncated"] is False
    assert res["downloaded_bytes"] == 2 * 65536
