"""Integracion Huawei: parser JS seguro, MAC exacta y secreto solo en memoria."""
import pytest

from agent.router_integration import (
    RouterIdentityService,
    parse_huawei_user_devices,
    validate_router_url,
)
from db.repositories import DeviceRepository, SettingsRepository


def test_parse_huawei_constructor_payload():
    payload = r"""
    function GetUserDevInfoList() {
      var out = [];
      out.push(new UserDevInfo(
        "InternetGatewayDevice.LANDevice.1.Hosts.Host.1",
        "192.168.100.139", "4e-d1-20-d0-6a-18", "WiFi", "SSID1",
        "Online", "DHCP", "01:20:30", "IPHONE MARINA", "1", "0",
        "Phone", "Telefono Steven", "Smartphone", "3600"
      ));
      return out;
    }"""
    rows = parse_huawei_user_devices(payload)
    assert rows == [{
        "domain": "InternetGatewayDevice.LANDevice.1.Hosts.Host.1",
        "ip": "192.168.100.139",
        "mac": "4E:D1:20:D0:6A:18",
        "port": "WiFi",
        "port_id": "SSID1",
        "status": "Online",
        "ip_type": "DHCP",
        "connected_time": "01:20:30",
        "hostname": "IPHONE MARINA",
        "ipv4_enabled": "1",
        "ipv6_enabled": "0",
        "device_type": "Phone",
        "user_alias": "Telefono Steven",
        "user_device_type": "Smartphone",
        "lease_remaining": "3600",
        "online": True,
    }]


def test_router_url_rejects_domains_and_non_admin_paths():
    assert validate_router_url("http://192.168.100.1/") == "http://192.168.100.1"
    with pytest.raises(ValueError):
        validate_router_url("http://example.com/")
    with pytest.raises(ValueError):
        validate_router_url("http://127.0.0.1/")
    with pytest.raises(ValueError):
        validate_router_url("http://192.168.100.1/reboot")


def test_service_correlates_only_exact_mac_and_does_not_store_password(
        db, monkeypatch):
    DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:01", "192.168.1.10", "pc", None, None, False,
    )
    settings = SettingsRepository(db)
    service = RouterIdentityService(
        db, settings, gateway_provider=lambda: "192.168.1.1",
    )

    def fake_fetch(self):
        return [
            {"mac": "AA:BB:CC:00:00:01", "ip": "192.168.1.99",
             "hostname": "PC-DHCP"},
            {"mac": "AA:BB:CC:00:00:02", "ip": "192.168.1.10",
             "hostname": "MISMA-IP-MAC-DISTINTA"},
        ]

    monkeypatch.setattr(
        "agent.router_integration.HuaweiEG8145V5Client.fetch_once", fake_fetch,
    )
    report = service.sync(
        base_url="http://192.168.1.1", username="admin", password="secreto",
    )
    assert report["matched_by_mac"] == 1
    assert report["ignored_unknown_mac"] == 1
    assert settings.get("router_identity_username") == "admin"
    assert "secreto" not in str(settings.all())
    assert service.status["password_in_memory"] is True
