"""Pruebas del control ARP sin enviar paquetes a la red real."""
from agent.arp_cutter import ArpCutController, ScapyArpBackend
from agent.interfaces import ActiveSubnet


class FakeBackend:
    def __init__(self, fail_send=False, fail_on_call=None):
        self.fail_send = fail_send
        self.fail_on_call = fail_on_call
        self.send_calls = 0
        self.sent = []

    def resolve_mac(self, ip, iface, timeout=2.0):
        return {
            "192.168.1.1": "AA:AA:AA:AA:AA:01",
            "192.168.1.50": "BB:BB:BB:BB:BB:50",
        }.get(ip)

    def interface_mac(self, iface):
        return "CC:CC:CC:CC:CC:10"

    def send_reply(self, **kwargs):
        self.send_calls += 1
        if self.fail_send or self.send_calls == self.fail_on_call:
            raise OSError("envio denegado")
        self.sent.append(kwargs)


def _subnets():
    return [ActiveSubnet(
        iface="Ethernet", local_ip="192.168.1.10", cidr="192.168.1.0/24",
        gateway="192.168.1.1", host_count=254,
    )]


def test_start_and_stop_restores_both_arp_sides():
    backend = FakeBackend()
    ctl = ArpCutController(
        backend=backend, subnet_provider=_subnets,
        interval_seconds=60, restore_repetitions=2,
    )
    result = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert result["status"] == "active"
    assert "BB:BB:BB:BB:BB:50" in ctl.active_targets()
    assert len(backend.sent) == 2  # objetivo + gateway, envio inicial sincrono

    duplicate = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert duplicate["status"] == "already_active"

    stopped = ctl.stop(target_mac="BB:BB:BB:BB:BB:50")
    assert stopped["status"] == "restored"
    assert ctl.active_targets() == {}
    assert len(backend.sent) == 6  # 2 iniciales + 2 lados * 2 restauraciones
    assert backend.sent[-2]["claimed_mac"] == "AA:AA:AA:AA:AA:01"
    assert backend.sent[-1]["claimed_mac"] == "BB:BB:BB:BB:BB:50"


def test_rejects_self_gateway_and_foreign_subnet():
    ctl = ArpCutController(backend=FakeBackend(), subnet_provider=_subnets)
    assert ctl.start("192.168.1.10")["status"] == "error"
    assert ctl.start("192.168.1.1")["status"] == "error"
    assert ctl.start("10.0.0.20")["status"] == "error"
    assert ctl.active_targets() == {}


def test_does_not_report_success_when_first_packet_fails():
    ctl = ArpCutController(backend=FakeBackend(fail_send=True), subnet_provider=_subnets)
    result = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert result["status"] == "error"
    assert "envio denegado" in result["message"]
    assert ctl.active_targets() == {}


def test_partial_first_poison_is_restored_before_reporting_error():
    backend = FakeBackend(fail_on_call=2)
    ctl = ArpCutController(
        backend=backend, subnet_provider=_subnets, restore_repetitions=1,
    )
    result = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert result["status"] == "error"
    assert ctl.active_targets() == {}
    # Primer lado envenenado + restauracion explicita de objetivo y gateway.
    assert len(backend.sent) == 3
    assert backend.sent[-2]["claimed_mac"] == "AA:AA:AA:AA:AA:01"
    assert backend.sent[-1]["claimed_mac"] == "BB:BB:BB:BB:BB:50"


def test_refuses_stale_ip_when_mac_no_longer_matches():
    ctl = ArpCutController(backend=FakeBackend(), subnet_provider=_subnets)
    result = ctl.start("192.168.1.50", "DD:DD:DD:DD:DD:50")
    assert result["status"] == "error"
    assert "ahora pertenece" in result["message"]
    assert ctl.active_targets() == {}


def test_windows_neighbor_parser_accepts_only_exact_unicast_mac():
    output = """
Internet Address                              Physical Address   Type
10.1.1.13                                     36-d8-37-3a-df-13  Reachable
10.1.1.130                                    36-d8-37-d0-1b-20  Reachable
10.1.1.255                                    ff-ff-ff-ff-ff-ff  Permanent
"""
    parse = ScapyArpBackend._parse_windows_neighbor
    assert parse(output, "10.1.1.130") == "36:D8:37:D0:1B:20"
    assert parse(output, "10.1.1.13") == "36:D8:37:3A:DF:13"
    assert parse(output, "10.1.1.255") is None
    assert parse(output, "10.1.1.1") is None


def test_windows_neighbor_parser_rejects_unreachable_and_zero_mac():
    output = """
10.1.1.100                                    Unreachable        Unreachable
10.1.1.114                                    00-00-00-00-00-00  Unreachable
"""
    parse = ScapyArpBackend._parse_windows_neighbor
    assert parse(output, "10.1.1.100") is None
    assert parse(output, "10.1.1.114") is None


# --------------------------------------------------------------------------- #
# H2: un error esperado (la red/interfaz se fue) no se registra como ERROR con
# traza. Uso real del 17-oct-2026: al reasociarse la Wi-Fi salieron 9 ERROR con
# traza completa por negarse -correctamente- a bloquear fuera de la propia LAN.
# --------------------------------------------------------------------------- #
import logging


def test_no_registra_error_cuando_la_red_se_fue(caplog):
    """La interfaz desaparece (subnet_provider vacio): el bloqueo no puede
    iniciarse, pero es lo correcto, no un fallo."""
    ctl = ArpCutController(backend=FakeBackend(), subnet_provider=lambda: [])
    with caplog.at_level(logging.INFO, logger="lanmanager.arp_control"):
        result = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert result["status"] == "error"
    registros = [r for r in caplog.records if r.name == "lanmanager.arp_control"]
    assert registros and all(r.levelno < logging.ERROR for r in registros), (
        "un error esperado no se registra como ERROR")
    assert all(r.exc_info is None for r in registros), "ni con traza"


def test_si_registra_error_cuando_el_fallo_es_real(caplog):
    """Control: con la red presente, un fallo de envio de verdad sigue siendo ERROR."""
    ctl = ArpCutController(backend=FakeBackend(fail_send=True), subnet_provider=_subnets)
    with caplog.at_level(logging.INFO, logger="lanmanager.arp_control"):
        result = ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")
    assert result["status"] == "error"
    assert any(r.levelno >= logging.ERROR for r in caplog.records
               if r.name == "lanmanager.arp_control"), "un fallo real si es ERROR"


def test_red_presente_distingue_la_lan_viva_de_la_ausente():
    presente = ArpCutController(backend=FakeBackend(), subnet_provider=_subnets)
    assert presente._red_presente("192.168.1.50") is True
    ausente = ArpCutController(backend=FakeBackend(), subnet_provider=lambda: [])
    assert ausente._red_presente("192.168.1.50") is False
