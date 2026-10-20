"""Escucha pasiva de DHCP (frente P). Paquetes construidos con scapy en la propia
prueba y reconstruidos desde bytes, como los entrega la captura. Sin red."""
from __future__ import annotations

from datetime import datetime, timezone

from scapy.layers.dhcp import BOOTP, DHCP
from scapy.layers.inet import IP, UDP
from scapy.layers.l2 import Ether

from agent.passive_listener import (PassiveListener, anclas_de, nombre_generico, parse_dhcp,
                                    sistema_por_vendor_class)

PROPIA = "B8:F7:75:D0:6C:DB"


def _dhcp(mac, opciones, op=1, src=None):
    chaddr = bytes.fromhex(mac.replace(":", "")) + b"\x00" * 10
    pkt = (Ether(src=src or mac, dst="ff:ff:ff:ff:ff:ff") / IP(src="0.0.0.0", dst="255.255.255.255")
           / UDP(sport=68, dport=67) / BOOTP(op=op, chaddr=chaddr) / DHCP(options=opciones + ["end"]))
    return Ether(bytes(pkt))      # como llega de la captura


def test_windows_da_su_nombre_y_vendor_class():
    pkt = _dhcp("3C:22:FB:00:00:01", [("message-type", "discover"), ("hostname", b"DESKTOP-ANA"),
                                      ("vendor_class_id", b"MSFT 5.0"),
                                      ("param_req_list", [1, 3, 6, 15, 31, 33, 43, 44, 46, 47, 119,
                                                          121, 249, 252])])
    d = parse_dhcp(pkt)
    assert d["mac"] == "3C:22:FB:00:00:01" and d["message"] == "discover"
    assert d["hostname"] == "DESKTOP-ANA" and d["vendor_class"] == "MSFT 5.0"
    assert d["param_req_list"].startswith("1,3,6,15")
    assert ("dhcp_hostname", "DESKTOP-ANA") in anclas_de(d)


def test_android_sin_nombre_pero_con_version():
    pkt = _dhcp("DA:11:22:33:44:55", [("message-type", "request"),
                                      ("vendor_class_id", b"android-dhcp-15"),
                                      ("requested_addr", "192.168.12.31")])
    d = parse_dhcp(pkt)
    assert d["hostname"] is None and d["requested_ip"] == "192.168.12.31"
    assert sistema_por_vendor_class(d["vendor_class"]) == ("Android 15", "Movil (Android)", 72)


def test_xbox_y_otros_sistemas():
    assert sistema_por_vendor_class("MSFT 5.0 XBOX")[1] == "Consola (Xbox)"
    assert sistema_por_vendor_class("MSFT 5.0") == ("Windows", None, 0)
    assert sistema_por_vendor_class("udhcp 1.36.1")[0].startswith("Linux")
    assert sistema_por_vendor_class(None) == (None, None, 0)


def test_respuesta_del_servidor_no_es_un_cliente():
    pkt = _dhcp("3C:22:FB:00:00:02", [("message-type", "offer")], op=2)
    assert parse_dhcp(pkt) is None


def test_paquete_que_no_es_dhcp_se_ignora():
    assert parse_dhcp(Ether() / IP() / UDP(sport=5353, dport=5353)) is None


def test_nombres_genericos():
    assert nombre_generico("iPhone") and nombre_generico("android-3f2a")
    assert not nombre_generico("Telefono de Ana") and not nombre_generico("DESKTOP-ANA")


def _oyente(propias=(PROPIA,), guardado=None):
    reloj = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    return PassiveListener(ifaces_provider=lambda: ["wifi"],
                           own_macs_provider=lambda: set(propias),
                           store=(guardado.append if guardado is not None else None),
                           clock=lambda: reloj)


def test_handle_guarda_anclas_y_cuenta_repeticiones():
    oyente = _oyente()
    pkt = _dhcp("3C:22:FB:00:00:03", [("message-type", "discover"), ("hostname", b"PC-SALON")])
    oyente.handle(pkt)
    oyente.handle(pkt)
    anclas = oyente.anchors_by_mac()["3C:22:FB:00:00:03"]
    nombre = next(a for a in anclas if a["kind"] == "dhcp_hostname")
    assert nombre["value"] == "PC-SALON" and nombre["count"] == 2


def test_leccion_h1_lo_que_sale_de_esta_pc_se_descarta():
    oyente = _oyente()
    oyente.handle(_dhcp(PROPIA, [("message-type", "request"), ("hostname", b"MARINA-LEGION")]))
    # Un paquete con chaddr ajeno pero ORIGEN Ethernet propio (reenviado por esta PC).
    oyente.handle(_dhcp("3C:22:FB:00:00:04", [("message-type", "request"), ("hostname", b"X")],
                        src=PROPIA))
    assert oyente.anchors_by_mac() == {}
    assert oyente.status["descartados"] == 2


def test_un_paquete_malformado_no_rompe_el_oyente():
    oyente = _oyente()
    oyente.handle(b"\x00\x01basura")
    oyente.handle(None)
    assert oyente.anchors_by_mac() == {}


def test_flush_vuelca_por_lotes_solo_lo_nuevo():
    guardado = []
    oyente = _oyente(guardado=guardado)
    oyente.handle(_dhcp("3C:22:FB:00:00:05", [("message-type", "discover"), ("hostname", b"TV-SALA")]))
    oyente.flush()
    oyente.flush()                       # nada pendiente: no vuelve a escribir
    assert len(guardado) == 1 and "3C:22:FB:00:00:05" in guardado[0]


def test_start_y_stop_con_capturador_falso():
    arrancados, parados = [], []

    class Falso:
        def __init__(self, filtro, prn, iface):
            self.filtro, self.prn, self.iface = filtro, prn, iface
        def start(self):
            arrancados.append(self.iface)
        def stop(self):
            parados.append(self.iface)

    oyente = PassiveListener(ifaces_provider=lambda: ["wifi", "eth"],
                             own_macs_provider=lambda: set(), sniffer_factory=Falso)
    assert oyente.start() is True and oyente.status["running"]
    assert arrancados == ["wifi", "eth"]
    oyente.stop()
    assert parados == ["wifi", "eth"] and not oyente.status["running"]


def test_sin_interfaces_no_arranca_y_lo_dice():
    oyente = PassiveListener(ifaces_provider=lambda: [], own_macs_provider=lambda: set(),
                             sniffer_factory=lambda f, p, i: None)
    assert oyente.start() is False and "ninguna" in oyente.status["detail"]


def test_un_bootp_de_respuesta_no_cuenta_aunque_diga_request():
    """El campo op manda: op=2 es del servidor, diga lo que diga la opcion 53."""
    pkt = _dhcp("3C:22:FB:00:00:06", [("message-type", "request"), ("hostname", b"FALSO")], op=2)
    assert parse_dhcp(pkt) is None
