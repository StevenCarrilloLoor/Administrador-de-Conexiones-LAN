import subprocess
import sys

import pytest

from agent.routed_presence import (
    RouteInterface,
    RoutedPresenceService,
    RoutedSubnet,
    _tcp_flags_prove_host,
    _route_line_matches,
    parse_routed_subnets,
)
import agent.routed_presence as routed_module


def test_parse_routed_subnets_accepts_private_and_deduplicates():
    routes = parse_routed_subnets(
        "10.1.1.0/24@192.168.0.100, 10.1.1.8/24@192.168.0.100"
    )
    assert routes == [RoutedSubnet("10.1.1.0/24", "192.168.0.100")]


@pytest.mark.parametrize("value", [
    "10.1.1.0/24",
    "8.8.8.0/24@192.168.0.1",
    "10.0.0.0/8@192.168.0.1",
    "10.1.1.0/24@8.8.8.8",
])
def test_parse_routed_subnets_rejects_unsafe_values(value):
    with pytest.raises(ValueError):
        parse_routed_subnets(value)


def test_route_line_match_requires_exact_network_mask_and_gateway():
    spec = RoutedSubnet("10.1.1.0/24", "192.168.0.100")
    output = "  10.1.1.0  255.255.255.0  192.168.0.100  192.168.0.109  5\n"
    assert _route_line_matches(output, spec, "192.168.0.109") is True
    assert _route_line_matches(output, spec, "192.168.0.202") is False
    assert _route_line_matches(output.replace("192.168.0.100", "192.168.0.1"), spec) is False


def test_service_creates_and_removes_only_owned_route():
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    service = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner, platform="win32",
        interface_resolver=lambda spec: RouteInterface(
            29, "192.168.0.109", "Ethernet", "Intel I226-V"
        ),
    )
    service.start()
    assert service.status["installed_count"] == 1
    assert service.status["routes"][0]["managed"] is True
    service.stop()

    assert commands[0][:2] == ["route", "PRINT"]
    assert commands[1][:2] == ["route", "ADD"]
    assert commands[1][-2:] == ["IF", "29"]
    assert commands[2][:2] == ["route", "DELETE"]
    assert commands[2][-2:] == ["IF", "29"]


def test_existing_route_is_used_but_not_removed():
    commands = []
    route_line = "10.1.1.0 255.255.255.0 192.168.0.100 192.168.0.109 5"

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=route_line, stderr="")

    service = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner, platform="win32",
        interface_resolver=lambda spec: RouteInterface(
            29, "192.168.0.109", "Ethernet"
        ),
    )
    service.start()
    service.stop()
    assert [item[1] for item in commands] == ["PRINT"]


def test_probe_known_preserves_real_mac_and_ignores_unknown_subnets():
    service = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout="", stderr=""
        ),
        probe=lambda ip: {"reachable": ip == "10.1.1.146"},
        platform="win32",
        interface_resolver=lambda spec: RouteInterface(
            29, "192.168.0.109", "Ethernet"
        ),
    )
    service.start()
    found = service.probe_known([
        {"mac": "7E:1F:B6:D0:30:D1", "ip": "10.1.1.146",
         "vendor": "MAC aleatoria", "hostname": None, "device_type": None,
         "is_random_mac": 1},
        {"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.0.50"},
    ])
    assert [(item.mac, item.ip) for item in found] == [
        ("7E:1F:B6:D0:30:D1", "10.1.1.146")
    ]


def test_manual_interface_overrides_automatic_physical_selection():
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    physical = RouteInterface(29, "192.168.0.109", "Ethernet")
    vpn = RouteInterface(
        19, "192.168.0.202", "Ethernet 3", "Fortinet SSL VPN", 32, True,
    )
    service = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner,
        platform="win32",
        interface_resolver=lambda spec: physical,
        interfaces_provider=lambda: [physical, vpn],
        interface_preference="19",
    )
    service.start()
    assert commands[1][-2:] == ["IF", "19"]
    assert service.status["routes"][0]["interface_name"] == "Ethernet 3"


def test_switch_to_auto_recreates_route_on_recommended_interface():
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    physical = RouteInterface(29, "192.168.0.109", "Ethernet")
    vpn = RouteInterface(19, "192.168.0.202", "Fortinet", "VPN", 32, True)
    service = RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner,
        platform="win32",
        interface_resolver=lambda spec: physical,
        interfaces_provider=lambda: [physical, vpn],
        interface_preference="19",
    )
    service.start()
    service.set_interface_preference("auto")
    additions = [item for item in commands if item[:2] == ["route", "ADD"]]
    deletions = [item for item in commands if item[:2] == ["route", "DELETE"]]
    assert additions[0][-2:] == ["IF", "19"]
    assert deletions[0][-2:] == ["IF", "19"]
    assert additions[1][-2:] == ["IF", "29"]


def test_windows_probe_prefers_raw_npcap_result(monkeypatch):
    expected = {
        "reachable": True,
        "source": "tcp-routed-raw",
        "port": 62078,
    }
    monkeypatch.setattr(routed_module.sys, "platform", "win32")
    monkeypatch.setattr(
        routed_module,
        "_scapy_tcp_presence_probe",
        lambda ip, ports, timeout: expected,
    )
    assert routed_module.tcp_presence_probe("10.1.1.146") is expected


def test_only_syn_ack_proves_host_behind_router():
    assert _tcp_flags_prove_host(0x12) is True
    assert _tcp_flags_prove_host(0x14) is False  # RST+ACK puede fabricarlo el router
    assert _tcp_flags_prove_host(0x04) is False
