"""mDNS ampliado (M10 del plan): mas servicios y claves TXT, sin mas trafico.

Es la MISMA pregunta multicast de cada ronda, con mas tipos dentro. Sirve para
Apple TV/HomePod/Mac (_companion-link, rpMd), Google/Android TV, Fire TV,
ESPHome, Hue, Shelly, Sonos, Matter y escaneres.
"""
from __future__ import annotations

import agent.identity_service as isv
from agent.identity_service import (IdentityService, MDNS_SERVICE_TYPES, _type_from_services,
                                    build_mdns_query)


def _svc(nombre):
    return [{"name": nombre, "port": 0}]


def test_tipos_por_servicio_nuevos():
    casos = {
        "_androidtvremote2._tcp.local": "TV",
        "_amzn-wplay._tcp.local": "TV",
        "_esphomelib._tcp.local": "ESPHome",
        "_hue._tcp.local": "Hue",
        "_shelly._tcp.local": "Shelly",
        "_sonos._tcp.local": "Sonos",
        "_matter._tcp.local": "Matter",
        "_ipps._tcp.local": "Impresora",
        "_scanner._tcp.local": "Impresora",
        "_companion-link._tcp.local": "Apple",
    }
    for servicio, esperado in casos.items():
        etiqueta, conf = _type_from_services(_svc(servicio), [])
        assert etiqueta and esperado in etiqueta, f"{servicio} -> {etiqueta}"
        assert 60 <= conf <= 92, f"{servicio}: confianza {conf} fuera de rango"


def test_spotify_es_audio_con_confianza_baja():
    etiqueta, conf = _type_from_services(_svc("_spotify-connect._tcp.local"), [])
    assert etiqueta and "Audio" in etiqueta and conf <= 72


def test_googlecast_sigue_mandando_sobre_spotify_en_una_tele():
    etiqueta, _ = _type_from_services(
        _svc("_googlecast._tcp.local") + _svc("_spotify-connect._tcp.local"), [])
    assert "TV" in etiqueta


def test_la_pregunta_incluye_los_tipos_nuevos_y_cabe_en_un_paquete():
    for tipo in ("_companion-link._tcp.local", "_androidtvremote2._tcp.local",
                 "_esphomelib._tcp.local", "_matter._tcp.local"):
        assert tipo in MDNS_SERVICE_TYPES
    paquete = build_mdns_query(MDNS_SERVICE_TYPES)
    assert len(paquete) < 1400, f"la pregunta mDNS mide {len(paquete)} bytes"


def test_claves_txt_nuevas_dan_modelo_y_nombre(db):
    mdns = {"services": [
        {"name": "_companion-link._tcp.local", "port": 49152,
         "properties": {"rpmd": "AppleTV14,1"}},
        {"name": "_esphomelib._tcp.local", "port": 6053,
         "properties": {"friendly_name": "Sensor del patio"}},
    ]}
    device = {"id": 1, "mac": "AA:BB:CC:00:00:01", "ip": "10.0.0.9", "hostname": None,
              "vendor": None, "custom_name": None, "device_type": None}
    perfil = IdentityService(db)._profile(device, mdns, [], [], None, [], {})
    assert perfil["model"] == "AppleTV14,1"
    assert perfil["detected_name"] == "Sensor del patio"


def test_las_claves_que_no_identifican_siguen_fuera():
    # Ids rotativos de Apple y claves publicas no se guardan.
    for clave in ("rphn", "rpha", "pk", "id", "deviceid"):
        assert clave not in isv.DNS_SD_IDENTITY_KEYS
