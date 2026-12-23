"""Identificacion avanzada: parsers puros y persistencia sin tocar la LAN."""
import struct
from datetime import datetime, timedelta, timezone

import agent.identity_service as identity
import pytest
from agent.identity_service import IdentityService
from db.repositories import DeviceProfileRepository, DeviceRepository


@pytest.fixture(autouse=True)
def disable_real_wsd(monkeypatch):
    monkeypatch.setattr(identity, "wsd_discover", lambda: {})


def test_parse_ssdp_and_upnp_description():
    headers = identity.parse_ssdp_headers(
        "HTTP/1.1 200 OK\r\nLOCATION: http://192.168.1.5/device.xml\r\n"
        "SERVER: TestOS UPnP/1.0\r\n\r\n"
    )
    assert headers["location"].endswith("device.xml")
    assert headers["server"] == "TestOS UPnP/1.0"

    parsed = identity.parse_upnp_description("""
      <root xmlns="urn:schemas-upnp-org:device-1-0"><device>
        <friendlyName>Camara Patio</friendlyName><manufacturer>Hikvision</manufacturer>
        <modelName>DS-2CD2043</modelName><deviceType>urn:camera</deviceType>
      </device></root>
    """)
    assert parsed["friendly_name"] == "Camara Patio"
    assert parsed["manufacturer"] == "Hikvision"
    assert parsed["model"] == "DS-2CD2043"


def test_mdns_query_and_record_parser():
    query = identity.build_mdns_query(["_http._tcp.local"])
    assert struct.unpack("!H", query[4:6])[0] == 1
    name = identity._encode_dns_name("camera.local")
    response = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0)
    response += name + struct.pack("!HHIH", 1, 1, 120, 4)
    response += bytes([192, 168, 1, 50])
    assert identity.parse_dns_records(response) == [{
        "name": "camera.local", "type": 1, "class": 1,
        "ttl": 120, "value": "192.168.1.50",
    }]


def test_dns_sd_txt_keeps_only_identity_properties():
    parsed = identity.parse_dns_sd_txt([
        "fn=TV Sala", "md=Chromecast Ultra", "manufacturer=Google",
        "deviceid=AA:BB:CC:DD:EE:FF", "pk=secret", "fn=duplicado",
    ])
    assert parsed == {
        "fn": "TV Sala",
        "md": "Chromecast Ultra",
        "manufacturer": "Google",
    }


def test_parse_wsd_onvif_scopes():
    payload = """<?xml version="1.0"?>
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
      xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
      xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing">
      <s:Body><d:ProbeMatches><d:ProbeMatch>
        <a:EndpointReference><a:Address>urn:uuid:camera-1</a:Address></a:EndpointReference>
        <d:Types>dn:NetworkVideoTransmitter tds:Device</d:Types>
        <d:Scopes>onvif://www.onvif.org/name/Camara%20Patio
          onvif://www.onvif.org/hardware/DS-2CD2043
          onvif://www.onvif.org/location/Entrada</d:Scopes>
        <d:XAddrs>http://192.168.1.50/onvif/device_service</d:XAddrs>
      </d:ProbeMatch></d:ProbeMatches></s:Body>
    </s:Envelope>"""
    items = identity.parse_wsd_response(payload)
    assert items[0]["name"] == "Camara Patio"
    assert items[0]["hardware"] == "DS-2CD2043"
    assert items[0]["location"] == "Entrada"
    assert items[0]["xaddrs"] == ["http://192.168.1.50/onvif/device_service"]


def test_parse_snmp_system_response():
    request_id = 12345
    bindings = b"".join([
        identity._ber_tlv(
            0x30,
            identity._ber_oid("1.3.6.1.2.1.1.1.0") +
            identity._ber_tlv(0x04, b"Hikvision Network Camera"),
        ),
        identity._ber_tlv(
            0x30,
            identity._ber_oid("1.3.6.1.2.1.1.5.0") +
            identity._ber_tlv(0x04, b"CAM-PATIO"),
        ),
    ])
    response = identity._ber_tlv(
        0x30,
        identity._ber_integer(1) + identity._ber_tlv(0x04, b"public") +
        identity._ber_tlv(
            0xA2,
            identity._ber_integer(request_id) + identity._ber_integer(0) +
            identity._ber_integer(0) + identity._ber_tlv(0x30, bindings),
        ),
    )
    assert identity.parse_snmp_response(response, request_id) == {
        "description": "Hikvision Network Camera",
        "name": "CAM-PATIO",
    }


def test_identification_combines_announcements_services_and_vendor(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:50", "192.168.1.50", None,
        "Hikvision Digital Technology", "Camara IP", False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {
        "192.168.1.50": {
            "names": ["Camara-Patio"],
            "services": [{"name": "_http._tcp.local", "port": 80, "protocol": "tcp"}],
        }
    })
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {
        "192.168.1.50": [{
            "friendly_name": "Camara Patio", "manufacturer": "Hikvision",
            "model": "DS-2CD2043", "device_type": "urn:camera",
        }]
    })
    monkeypatch.setattr(IdentityService, "_probe_one",
                        staticmethod(lambda ip: (None, [80, 554])))
    report = IdentityService(db).refresh()
    assert report["status"] == "ok" and report["identified"] == 1
    profile = DeviceProfileRepository(db).get(result.device_id)
    assert profile["detected_name"] == "Camara Patio"
    assert profile["detected_type"] == "Camara IP"
    assert profile["model"] == "DS-2CD2043"
    # Antes, la del dato mas seguro (el modelo, 95 o mas); ahora, la de que es el equipo.
    assert profile["confidence"] == 92
    assert {80, 554}.issubset(set(profile["open_ports"]))
    assert any(item["source"] == "SSDP/UPnP" for item in profile["evidence"])


def test_service_inference_is_honest_for_unknown_device(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:51", "192.168.1.51", None, None, None, False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [5000])))
    IdentityService(db).refresh()
    profile = DeviceProfileRepository(db).get(result.device_id)
    assert profile["detected_name"] is None
    assert profile["detected_type"] is None
    assert profile["confidence"] == 0


def test_open_apple_lockdown_port_is_probable_not_exact_model():
    label, confidence = identity._type_from_services([], [62078])
    assert label == "Apple (iPhone/iPad probable)"
    assert 60 < confidence < 90


def test_apple_mobdev_bonjour_is_stronger_than_port_alone():
    label, confidence = identity._type_from_services(
        [{"name": "_apple-mobdev2._tcp.local"}],
        [],
    )
    assert label == "Apple (iPhone/iPad)"
    assert confidence >= 90


def test_vendor_hint_does_not_claim_an_exact_apple_device(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "D4:A3:3D:00:00:52", "192.168.1.52", None,
        "Apple, Inc.", "Apple (iPhone/Mac/iPad)", False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [])))
    IdentityService(db).refresh()
    profile = DeviceProfileRepository(db).get(result.device_id)
    assert profile["detected_name"] is None
    assert profile["model"] is None
    assert profile["detected_type"] == "Apple (iPhone/Mac/iPad)"
    # 50 es lo que vale el tipo por el prefijo; el 52 de antes era el del fabricante.
    assert profile["confidence"] == 50
    assert profile["confidence"] < 60


def test_random_mac_label_is_not_identity_evidence(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "42:23:BB:D0:1C:C0", "192.168.1.53", None,
        "MAC aleatoria / localmente administrada", None, False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [])))
    IdentityService(db).refresh()
    profile = DeviceProfileRepository(db).get(result.device_id)
    assert profile["manufacturer"] is None
    assert profile["detected_name"] is None
    assert profile["confidence"] == 0
    assert profile["evidence"] == []


def test_refresh_ignores_offline_previous_holder_of_same_ip(db, monkeypatch):
    repo = DeviceRepository(db)
    old = repo.upsert_seen(
        "AA:BB:CC:00:00:61", "192.168.1.61", None, None, None, False,
        seen_at=datetime.now(timezone.utc) - timedelta(minutes=10),
    )
    current = repo.upsert_seen(
        "AA:BB:CC:00:00:62", "192.168.1.61", None, None, None, False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {
        "192.168.1.61": {"names": ["Equipo-Actual"], "services": []},
    })
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one",
                        staticmethod(lambda ip: (None, [], {})))

    report = IdentityService(db, online_ttl=90).refresh()
    profiles = DeviceProfileRepository(db)
    assert report["scanned"] == 1
    assert profiles.get(old.device_id) is None
    assert profiles.get(current.device_id)["detected_name"] == "Equipo-Actual"


def test_transient_empty_probe_preserves_strong_previous_identity(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:63", "192.168.1.63", None, None, None, False,
    )
    profiles = DeviceProfileRepository(db)
    previous_at = datetime.now(timezone.utc) - timedelta(hours=1)
    profiles.upsert(
        result.device_id, detected_name="Camara Patio", model="DS-2CD2043",
        detected_type="Camara IP", confidence=96,
        evidence=[
            {"kind": "name", "source": "SSDP/UPnP", "value": "Camara Patio",
             "confidence": 95},
            {"kind": "model", "source": "SSDP/UPnP", "value": "DS-2CD2043",
             "confidence": 96},
            {"kind": "type", "source": "SSDP/UPnP", "value": "Camara IP",
             "confidence": 92},
        ],
        identified_at=previous_at,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one",
                        staticmethod(lambda ip: (None, [], {})))

    IdentityService(db).refresh()
    profile = profiles.get(result.device_id)
    assert profile["detected_name"] == "Camara Patio"
    assert profile["model"] == "DS-2CD2043"
    assert profile["detected_type"] == "Camara IP"
    # La del tipo guardado, que sigue vivo; antes, la del modelo (96).
    assert profile["confidence"] == 92
    assert all(item.get("observed_at") for item in profile["evidence"])


def test_router_alias_and_http_fingerprint_enrich_exact_device(db, monkeypatch):
    result = DeviceRepository(db).upsert_seen(
        "AA:BB:CC:00:00:70", "192.168.1.70", "dns-debil",
        None, None, False,
    )
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (
        None, [80], {}, {
            "observations": [
                {"kind": "manufacturer", "value": "TP-Link",
                 "source": "HTTP 80", "confidence": 88},
            ],
            "services": [{"name": "HTTP (huella web)", "port": 80,
                          "protocol": "tcp",
                          "details": {"server": "TP-LINK HTTPD/1.0"}}],
        },
    )))
    service = IdentityService(
        db,
        router_clients_provider=lambda: {
            "AA:BB:CC:00:00:70": {
                "hostname": "AP-SALA", "user_alias": "Repetidor Sala",
                "device_type": "Access Point", "port": "Ethernet", "port_id": "LAN1",
            },
            "AA:BB:CC:00:00:71": {
                "hostname": "CONTAMINACION", "ip": "192.168.1.70",
            },
        },
    )
    service.refresh()
    profile = DeviceProfileRepository(db).get(result.device_id)
    assert profile["detected_name"] == "Repetidor Sala"
    assert profile["manufacturer"] == "TP-Link"
    assert any(
        item["source"] == "Alias del router (MAC exacta)"
        for item in profile["evidence"]
    )
    assert any(
        item.get("details", {}).get("server") == "TP-LINK HTTPD/1.0"
        for item in profile["services"]
    )
