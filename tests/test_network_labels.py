"""Clasificación visible de dispositivos por interfaz física."""

from agent.interfaces import ActiveSubnet
from api.routers.devices import network_context


def test_network_context_distinguishes_wifi_ethernet_and_old_networks():
    subnets = [
        ActiveSubnet(
            r"\Device\NPF_{WIFI}", "10.1.1.114", "10.1.1.0/24",
            "10.1.1.1", 254, "Intel(R) Wi-Fi 7 BE200",
        ),
        ActiveSubnet(
            r"\Device\NPF_{ETH}", "192.168.0.144", "192.168.0.0/24",
            "192.168.0.1", 254, "Intel(R) Ethernet Controller",
        ),
        ActiveSubnet(
            "routed:192.168.0.100", "", "10.2.2.0/24",
            "192.168.0.100", 254, "Red enrutada",
        ),
    ]

    wifi = network_context("10.1.1.130", subnets)
    cable = network_context("192.168.0.107", subnets)
    old = network_context("192.168.100.84", subnets)
    routed = network_context("10.2.2.42", subnets)

    assert wifi == {
        "network_key": "10.1.1.0/24",
        "network_kind": "wifi",
        "network_label": "Wi-Fi · 10.1.1.x",
        "network_cidr": "10.1.1.0/24",
        "network_active": True,
    }
    assert cable["network_kind"] == "ethernet"
    assert cable["network_label"] == "Cable · 192.168.0.x"
    assert cable["network_active"] is True
    assert old["network_kind"] == "historical"
    assert old["network_label"] == "Red anterior · 192.168.100.x"
    assert old["network_active"] is False
    assert routed["network_kind"] == "routed"
    assert routed["network_label"] == "Enrutada · 10.2.2.x"
    assert routed["network_active"] is True
