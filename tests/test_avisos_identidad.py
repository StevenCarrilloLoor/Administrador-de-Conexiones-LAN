"""Avisos de equipo nuevo con un nombre entendible (frente S del plan).

Base real (02): avisos como "Dispositivo nuevo detectado: Hui Zhou Gaoshengda
Technology Co.,LTD (...)" o con "MAC aleatoria / localmente administrada" como
nombre. El aviso debe decir algo que el dueno reconozca: la marca y el tipo.
"""
from __future__ import annotations

import agent.scanner_service as ss
from agent.discovery import DiscoveredDevice
from agent.scanner_service import ScannerService


def _escanear(db, monkeypatch, equipo):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [])
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: [equipo])
    svc = ScannerService(db)
    enviados = []
    monkeypatch.setattr(svc, "_send_notifications", lambda items: enviados.extend(items),
                        raising=False)
    svc.scan_once()
    with db.connect() as c:
        mensajes = [r["message"] for r in c.execute(
            "SELECT message FROM alerts WHERE alert_type='new_device'")]
    return mensajes, svc


def test_razon_social_larga_se_resume_en_marca_y_tipo(db, monkeypatch):
    equipo = DiscoveredDevice(mac="AC:5A:F0:00:00:01", ip="192.168.12.22", iface="wifi",
                              vendor="Hui Zhou Gaoshengda Technology Co.,LTD",
                              device_type="Equipo con modulo Wi-Fi (Gaoshengda)")
    mensajes, _ = _escanear(db, monkeypatch, equipo)
    assert len(mensajes) == 1
    assert "Gaoshengda" in mensajes[0]
    assert "Hui Zhou" not in mensajes[0] and "Co.,LTD" not in mensajes[0]


def test_mac_privada_no_usa_el_texto_tecnico_como_nombre(db, monkeypatch):
    equipo = DiscoveredDevice(mac="DA:A1:19:00:00:02", ip="192.168.12.30", iface="wifi",
                              vendor="MAC aleatoria / localmente administrada",
                              is_random_mac=True)
    mensajes, _ = _escanear(db, monkeypatch, equipo)
    assert len(mensajes) == 1
    assert "localmente administrada" not in mensajes[0]
    assert "dirección cambiante" in mensajes[0]


def test_con_nombre_de_red_se_usa_el_nombre(db, monkeypatch):
    equipo = DiscoveredDevice(mac="00:11:32:00:00:03", ip="192.168.12.40", iface="wifi",
                              hostname="NAS-casa", vendor="Synology Incorporated",
                              device_type="NAS / Servidor")
    mensajes, _ = _escanear(db, monkeypatch, equipo)
    assert "NAS-casa" in mensajes[0]


def test_sin_nada_dice_sin_identificar_y_no_la_mac_sola(db, monkeypatch):
    equipo = DiscoveredDevice(mac="00:AA:BB:00:00:04", ip="192.168.12.50", iface="wifi")
    mensajes, _ = _escanear(db, monkeypatch, equipo)
    assert "sin identificar" in mensajes[0].lower()
