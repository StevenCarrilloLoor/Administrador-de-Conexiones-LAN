"""Descubrimiento ARP directo y respaldo de la tabla de Windows."""
from agent.discovery import _parse_windows_arp, discover
from agent.interfaces import ActiveSubnet


def test_parse_windows_arp_keeps_only_unicast_hosts_in_subnet():
    output = """
Interface: 192.168.100.106 --- 0x5
  192.168.100.1         28-de-e5-d3-35-35     dynamic
  192.168.100.139       4e-53-d3-0e-21-b7     dynamic
  192.168.100.255       ff-ff-ff-ff-ff-ff     static
  224.0.0.251           01-00-5e-00-00-fb     static
  10.0.0.1              00-11-22-33-44-55     dynamic
"""
    assert _parse_windows_arp(output, "192.168.100.0/24") == [
        {"ip": "192.168.100.1", "mac": "28:DE:E5:D3:35:35"},
        {"ip": "192.168.100.139", "mac": "4E:53:D3:0E:21:B7"},
    ]


def test_discover_uses_windows_neighbors_when_direct_arp_misses_gateway(
    monkeypatch,
):
    subnet = ActiveSubnet(
        iface=r"\Device\NPF_{TEST}",
        local_ip="192.168.100.106",
        cidr="192.168.100.0/24",
        gateway="192.168.100.1",
        host_count=254,
        description="Wi-Fi",
    )
    monkeypatch.setattr(
        "agent.discovery.arp_scan_subnet",
        lambda *args, **kwargs: [
            {"ip": "192.168.100.106", "mac": "B8:F7:75:E7:9A:89"}
        ],
    )
    monkeypatch.setattr("agent.discovery.sys.platform", "win32")
    monkeypatch.setattr(
        "agent.discovery.windows_neighbor_scan_subnet",
        lambda *args, **kwargs: [
            {"ip": "192.168.100.1", "mac": "28:DE:E5:D3:35:35"},
            {"ip": "192.168.100.139", "mac": "4E:53:D3:0E:21:B7"},
        ],
    )
    monkeypatch.setattr("agent.discovery._local_macs", lambda: set())

    devices = discover(
        subnets=[subnet], resolve_hostnames=False, timeout=0.01,
    )

    assert [device.ip for device in devices] == [
        "192.168.100.1",
        "192.168.100.106",
        "192.168.100.139",
    ]
    assert devices[0].is_gateway is True

