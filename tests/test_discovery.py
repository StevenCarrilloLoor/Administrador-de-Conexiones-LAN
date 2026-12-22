"""Descubrimiento ARP directo y respaldo de la tabla de Windows."""
from agent.discovery import _parse_windows_arp, _parse_windows_neighbors, discover
from agent.interfaces import ActiveSubnet


def test_parse_windows_arp_keeps_only_unicast_hosts_in_subnet():
    output = """
Interface: 192.168.100.106 --- 0x5
  192.168.100.1         28-de-e5-d0-08-91     dynamic
  192.168.100.139       4e-d1-20-d0-6a-18     dynamic
  192.168.100.255       ff-ff-ff-ff-ff-ff     static
  224.0.0.251           01-00-5e-00-00-fb     static
  10.0.0.1              00-11-22-33-44-55     dynamic
"""
    assert _parse_windows_arp(output, "192.168.100.0/24") == [
        {"ip": "192.168.100.1", "mac": "28:DE:E5:D0:08:91"},
        {"ip": "192.168.100.139", "mac": "4E:D1:20:D0:6A:18"},
    ]


def test_parse_windows_neighbors_solo_acepta_los_confirmados_ahora():
    """Solo Reachable. Antes tambien Stale, Delay y Probe: una MAC de cache sin
    confirmar contaba como "en linea" (el 2026-10-15 el panel mostro como
    conectadas solo las dos impresoras a las que la PC habia impreso, con Npcap
    ciego); el plan B real es SendARP (ver test_vision_red.py)."""
    output = """
Interface 29: Ethernet

Internet Address                              Physical Address   Type
--------------------------------------------  -----------------  -----------
192.168.100.1                                 28-de-e5-d0-08-91  Reachable
192.168.100.80                                38-a5-c9-d0-4a-67  Stale
192.168.100.81                                4c-a9-19-d0-4c-d6  Delay
192.168.100.82                                4c-a9-19-d0-5e-b9  Probe
192.168.100.83                                4c-a9-19-d0-4d-4d  Unreachable
192.168.100.84                                Unreachable        Unreachable
192.168.100.255                               ff-ff-ff-ff-ff-ff  Permanent
224.0.0.251                                   01-00-5e-00-00-fb  Permanent
10.0.0.1                                      00-11-22-33-44-55  Reachable
"""
    assert _parse_windows_neighbors(output, "192.168.100.0/24") == [
        {"ip": "192.168.100.1", "mac": "28:DE:E5:D0:08:91"},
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
            {"ip": "192.168.100.106", "mac": "B8:F7:75:D0:6C:DB"}
        ],
    )
    monkeypatch.setattr("agent.discovery.sys.platform", "win32")
    monkeypatch.setattr(
        "agent.discovery.windows_neighbor_scan_subnet",
        lambda *args, **kwargs: [
            {"ip": "192.168.100.1", "mac": "28:DE:E5:D0:08:91"},
            {"ip": "192.168.100.139", "mac": "4E:D1:20:D0:6A:18"},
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


def test_discover_always_merges_windows_neighbors_even_when_direct_looks_healthy(
    monkeypatch,
):
    subnet = ActiveSubnet(
        iface=r"\Device\NPF_{ETHERNET}",
        local_ip="192.168.0.144",
        cidr="192.168.0.0/24",
        gateway="192.168.0.1",
        host_count=254,
        description="Ethernet",
    )
    monkeypatch.setattr(
        "agent.discovery.arp_scan_subnet",
        lambda *args, **kwargs: [
            {"ip": "192.168.0.1", "mac": "80:AF:CA:D0:03:5E"},
            {"ip": "192.168.0.100", "mac": "80:AF:CA:01:21:60"},
        ],
    )
    monkeypatch.setattr("agent.discovery.sys.platform", "win32")
    calls = []

    def neighbors(cidr, local_ip, **kwargs):
        calls.append((cidr, local_ip, kwargs.get("iface")))
        return [{"ip": "192.168.0.126", "mac": "04:2E:C1:D0:45:E2"}]

    monkeypatch.setattr("agent.discovery.windows_neighbor_scan_subnet", neighbors)
    monkeypatch.setattr("agent.discovery._local_macs", lambda: set())

    devices = discover(subnets=[subnet], resolve_hostnames=False, timeout=0.01)

    assert calls == [
        ("192.168.0.0/24", "192.168.0.144", r"\Device\NPF_{ETHERNET}")
    ]
    assert [device.ip for device in devices] == [
        "192.168.0.1", "192.168.0.100", "192.168.0.126",
    ]
