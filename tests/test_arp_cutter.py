"""Pruebas del control ARP sin enviar paquetes a la red real."""
from agent.arp_cutter import ArpCutController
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
