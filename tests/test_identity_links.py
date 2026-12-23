"""find_related: "probablemente el mismo equipo", solo con evidencia.

Casos sacados de la captura real (nombres, modelos, redes y fechas), con MAC
inventadas: MARINA_LEGION con dos tarjetas, IPHONE MARINA con tres MAC
privadas, el rotulo "Telefono X" puesto a muchos moviles, camaras Dahua
identicas y la interfaz WAN/LAN del router Cudy.
"""
from __future__ import annotations

import copy

from agent.identity_links import MIN_LINK_CONFIDENCE, find_related

_INICIO = "2026-07-26T22:30:00+00:00"
_FIN = "2026-08-01T22:30:00+00:00"


def _dev(device_id, mac, ip, *, hostname=None, vendor=None, custom=None,
         first=_INICIO, last=_FIN, device_type=None):
    return {"id": device_id, "mac": mac, "ip": ip, "hostname": hostname,
            "vendor": vendor, "device_type": device_type, "custom_name": custom,
            "first_seen": first, "last_seen": last}


def _perfil(device_id, *, name=None, name_source="NetBIOS", model=None,
            manufacturer=None, manufacturer_source="SSDP/UPnP", type_=None,
            type_source="Servicios de red", type_conf=78, ports=(), services=()):
    evidence = []
    if name:
        evidence.append({"kind": "name", "source": name_source, "value": name, "confidence": 88})
    if manufacturer:
        evidence.append({"kind": "manufacturer", "source": manufacturer_source,
                         "value": manufacturer, "confidence": 92})
    if model:
        evidence.append({"kind": "model", "source": "SSDP/UPnP", "value": model, "confidence": 96})
    if type_:
        evidence.append({"kind": "type", "source": type_source, "value": type_,
                         "confidence": type_conf})
    return {"device_id": device_id, "detected_name": name, "manufacturer": manufacturer,
            "model": model, "detected_type": type_, "confidence": 0, "evidence": evidence,
            "services": [*services, *({"name": f"TCP {p}", "port": p, "protocol": "tcp"}
                                      for p in ports)],
            "open_ports": list(ports), "last_identified": _FIN}


def _grupo(clusters, *ids):
    return next((c for c in clusters if c["device_ids"] == sorted(ids)), None)


def test_portatil_con_dos_tarjetas_en_dos_redes():
    devices = [
        _dev(20, "18:3D:2D:00:00:01", "10.1.1.150", hostname="MARINA_LEGION.lan"),
        _dev(39, "B8:F7:75:00:00:02", "192.168.0.104", hostname="MARINA_LEGION"),
    ]
    profiles = {
        20: _perfil(20, type_="PC / Servidor Windows", ports=(139, 445)),
        39: _perfil(39, type_="PC / Servidor Windows", ports=(139, 445)),
    }
    clusters = find_related(devices, profiles)
    grupo = _grupo(clusters, 20, 39)
    assert grupo is not None
    assert grupo["confidence"] >= 85
    assert grupo["key"] == "nombre:marina-legion@20"
    assert "MARINA_LEGION" in grupo["reason"] and "139, 445" in grupo["reason"]
    # Dos fabricantes de tarjeta distintos (OUI) no son un veto.
    assert len(clusters) == 1


def test_iphone_con_tres_mac_privadas_en_tres_redes():
    devices = [
        _dev(22, "4E:D1:20:00:00:01", "192.168.100.139", custom="IPHONE MARINA",
             first="2026-07-22T22:30:00+00:00", last="2026-07-25T18:27:00+00:00"),
        _dev(67, "AA:F6:72:00:00:02", "192.168.0.112", custom="IPHONE MARINA"),
        _dev(71, "7E:1F:B6:00:00:03", "10.1.1.146", custom="IPHONE MARINA"),
    ]
    profiles = {
        67: _perfil(67, ports=(62078,)),
        71: _perfil(71, ports=(62078,)),
    }
    grupo = _grupo(find_related(devices, profiles), 22, 67, 71)
    assert grupo is not None
    assert grupo["key"] == "usuario:iphone-marina@22"
    assert MIN_LINK_CONFIDENCE <= grupo["confidence"] < 85  # solo el rotulo del usuario
    assert len(grupo["links"]) == 2
    assert any("62078" in item for link in grupo["links"] for item in link["evidence"])


def test_rotulo_generico_que_llevan_a_la_vez_varios_moviles_no_agrupa():
    devices = [
        _dev(25, "C6:88:AA:00:00:01", "192.168.100.157", custom="Telefono X",
             first="2026-07-22T22:30:00+00:00", last="2026-07-25T18:27:00+00:00"),
        _dev(27, "42:23:BB:00:00:02", "192.168.100.150", custom="Telefono X",
             first="2026-07-22T22:30:00+00:00", last="2026-07-25T07:51:00+00:00"),
        # En otra red: sin el veto del rotulo acabaria unido a los de arriba.
        _dev(61, "A2:C6:5C:00:00:03", "192.168.0.109", custom="Telefono X"),
    ]
    assert find_related(devices, {}) == []


def test_mac_privada_que_rota_en_la_misma_red_si_se_vincula():
    devices = [
        _dev(1, "4E:00:00:00:00:01", "192.168.0.50", custom="Tablet Sala",
             first="2026-07-26T10:00:00+00:00", last="2026-07-28T10:00:00+00:00"),
        # La nueva MAC aparece al minuto de desaparecer la vieja: no coexisten.
        _dev(2, "5A:00:00:00:00:02", "192.168.0.61", custom="Tablet Sala",
             first="2026-07-28T10:01:00+00:00", last="2026-08-01T10:00:00+00:00"),
    ]
    grupo = _grupo(find_related(devices, {}), 1, 2)
    assert grupo is not None and grupo["confidence"] == 75


def test_camaras_identicas_en_la_misma_red_no_son_el_mismo_equipo():
    modelo = "DH-IPC-HFW1239S1-LED-S5"
    devices = [
        _dev(56, "F4:B1:C2:00:00:10", "192.168.0.110", vendor="Zhejiang Dahua Technology Co., Ltd."),
        _dev(58, "F4:B1:C2:00:00:17", "192.168.0.112", vendor="Zhejiang Dahua Technology Co., Ltd."),
    ]
    profiles = {
        56: _perfil(56, name="Dahua", name_source="WS-Discovery/ONVIF", model=modelo,
                    type_="Camara IP / ONVIF", type_source="WS-Discovery/ONVIF", type_conf=96,
                    ports=(80, 554)),
        58: _perfil(58, name="Dahua", name_source="WS-Discovery/ONVIF", model=modelo,
                    type_="Camara IP / ONVIF", type_source="WS-Discovery/ONVIF", type_conf=96,
                    ports=(80, 554)),
    }
    # Misma marca como "nombre", mismo modelo y MAC cercanas: nada de eso
    # demuestra que sean el mismo equipo.
    assert find_related(devices, profiles) == []


def test_numeros_de_serie_distintos_vetan_aunque_coincida_el_resto():
    modelo = "DH-SD22A204TN-GNI-W"
    devices = [
        _dev(49, "14:A7:8B:00:00:01", "192.168.0.102", custom="PTZ Patio"),
        _dev(54, "14:A7:8B:00:00:99", "10.1.1.107", custom="PTZ Patio"),
    ]
    profiles = {
        49: _perfil(49, name=f"{modelo}-1A00BC1DEF2GH3J", name_source="SSDP/UPnP", model=modelo),
        54: _perfil(54, name=f"{modelo}-4A05A31PAJ6ECC2", name_source="SSDP/UPnP", model=modelo),
    }
    assert find_related(devices, profiles) == []


def test_mismo_numero_de_serie_en_dos_mac_es_el_vinculo_mas_fuerte():
    devices = [
        _dev(1, "14:A7:8B:00:00:01", "192.168.0.102"),
        _dev(2, "14:A7:8B:10:00:01", "10.1.1.40"),
    ]
    servicio = {"name": "_http._tcp.local", "instance": "1A00BC1DEF2GH3J",
                "port": 80, "protocol": "tcp"}
    profiles = {1: _perfil(1, services=[servicio]), 2: _perfil(2, services=[servicio])}
    grupo = _grupo(find_related(devices, profiles), 1, 2)
    assert grupo is not None and grupo["confidence"] >= 97
    assert grupo["key"] == "serie:1a00bc1def2gh3j@1"


def test_router_con_wan_y_lan_por_mac_contigua():
    devices = [
        _dev(74, "80:AF:CA:00:01:5C", "10.1.1.1", vendor="Shenzhen Cudy Technology Co., Ltd.",
             device_type="Router / Gateway"),
        _dev(47, "80:AF:CA:00:01:5E", "192.168.0.100", vendor="Shenzhen Cudy Technology Co., Ltd."),
        # Otro nodo de la malla, misma red que el router principal y MAC lejana.
        _dev(48, "80:AF:CA:00:01:84", "10.1.1.121", vendor="Shenzhen Cudy Technology Co., Ltd."),
    ]
    profiles = {
        74: _perfil(74, model="M1300", manufacturer="Cudy", type_="Router / Gateway",
                    type_source="SSDP/UPnP", type_conf=92),
        47: _perfil(47, name="RECEPCIONPC", type_="PC / Servidor Windows", ports=(139, 445)),
        48: _perfil(48, model="M1300", manufacturer="Cudy"),
    }
    clusters = find_related(devices, profiles)
    grupo = _grupo(clusters, 47, 74)
    assert grupo is not None
    assert grupo["links"][0]["kind"] == "mac-contigua"
    # Valia justo el minimo (60). Que una de las dos fuera la puerta de enlace de su
    # red es el patron de un router visto por sus dos lados y ahora sube a 80, menos
    # los 8 de tipos distintos: la otra fila sigue saliendo como una PC.
    assert grupo["confidence"] == 72
    assert len(clusters) == 1  # el nodo 48 no se cuela


def test_mac_contigua_en_la_misma_red_o_privada_no_vincula():
    devices = [
        _dev(1, "80:AF:CA:00:01:5C", "10.1.1.1", device_type="Router / Gateway"),
        _dev(2, "80:AF:CA:00:01:5D", "10.1.1.2", device_type="Router / Gateway"),
        _dev(3, "82:AF:CA:00:01:5E", "192.168.0.3", device_type="Router / Gateway"),
    ]
    assert find_related(devices, {}) == []


def test_vetos_por_modelo_y_por_fabricante_anunciado():
    devices = [
        _dev(1, "00:11:22:00:00:01", "192.168.0.10", hostname="SALA.lan"),
        _dev(2, "00:11:33:00:00:02", "10.1.1.10", hostname="SALA.lan"),
        _dev(3, "00:11:44:00:00:03", "10.1.1.11", hostname="COCINA.lan"),
        _dev(4, "00:11:55:00:00:04", "192.168.0.11", hostname="COCINA.lan"),
    ]
    profiles = {
        1: _perfil(1, model="EC220-G5"), 2: _perfil(2, model="M1300"),
        3: _perfil(3, manufacturer="TP-Link"), 4: _perfil(4, manufacturer="Cudy"),
    }
    assert find_related(devices, profiles) == []


def test_la_union_transitiva_respeta_los_vetos():
    devices = [
        _dev(1, "00:11:22:00:00:01", "192.168.0.10", hostname="NODO.lan"),
        _dev(2, "00:11:33:00:00:02", "10.1.1.10", hostname="NODO.lan", custom="Caja TV"),
        _dev(3, "00:11:44:00:00:03", "192.168.100.10", custom="Caja TV"),
    ]
    profiles = {1: _perfil(1, model="X1"), 3: _perfil(3, model="Z9")}
    clusters = find_related(devices, profiles)
    # 1-2 (nombre DNS, mas fuerte) se une; 2-3 tambien es valido por si solo,
    # pero meter a 3 juntaria modelos distintos (1 y 3): no se hace.
    assert [c["device_ids"] for c in clusters] == [[1, 2]]


def test_nombre_netbios_unico_en_la_misma_red_a_la_vez_es_equipo_con_dos_tarjetas():
    devices = [
        _dev(1, "00:11:22:00:00:01", "192.168.0.20"),
        _dev(2, "00:99:88:00:00:02", "192.168.0.21"),
    ]
    profiles = {1: _perfil(1, name="OFICINA-PC"), 2: _perfil(2, name="OFICINA-PC")}
    grupo = _grupo(find_related(devices, profiles), 1, 2)
    assert grupo is not None
    assert any("dos interfaces" in item for item in grupo["links"][0]["evidence"])


def test_contrato_y_pureza():
    devices = [
        _dev(20, "18:3D:2D:00:00:01", "10.1.1.150", hostname="MARINA_LEGION.lan"),
        _dev(39, "B8:F7:75:00:00:02", "192.168.0.104", hostname="MARINA_LEGION"),
    ]
    profiles = [_perfil(20), _perfil(39)]  # tambien acepta lista con device_id
    originales = (copy.deepcopy(devices), copy.deepcopy(profiles))
    clusters = find_related(devices, profiles)
    assert (devices, profiles) == originales  # no modifica la entrada
    assert len(clusters) == 1
    grupo = clusters[0]
    assert set(grupo) == {"key", "reason", "confidence", "device_ids", "links"}
    assert isinstance(grupo["confidence"], int) and 0 <= grupo["confidence"] <= 100
    assert grupo["device_ids"] == [20, 39]
    assert ":" not in grupo["key"].split(":", 1)[1].replace("@", "")  # sin MAC
    link = grupo["links"][0]
    assert set(link) == {"device_ids", "kind", "reason", "confidence", "evidence"}
    assert find_related([], {}) == []
    assert find_related(devices, None)[0]["device_ids"] == [20, 39]
    assert find_related(devices, {}, min_confidence=99) == []
