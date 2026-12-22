"""Vigilados por estado, IP repetidas, bloqueados que vuelven y cambio de router.

Todo con el escaner real sobre una base temporal, barridos simulados y el reloj
en la mano: ni red ni esperas.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import agent.scanner_service as ss
from agent.arp_defense import ArpDefense
from agent.device_events import BlockedReturns, IpConflicts, cambios_de_perfil
from agent.discovery import DiscoveredDevice
from agent.interfaces import ActiveSubnet
from agent.scanner_service import ScannerService
from agent.watch_guard import viaja
from db.repositories import SettingsRepository

ROUTER, CAM, TV, PC2 = ("A4:AA:AA:00:00:01", "A4:BB:CC:00:00:10", "A4:BB:CC:00:00:20", "A4:BB:CC:00:00:30")
IPS = {ROUTER: "192.168.1.1", CAM: "192.168.1.10", TV: "192.168.1.20", PC2: "192.168.1.30"}
INICIO = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)


class Reloj(datetime):
    ahora = INICIO

    @classmethod
    def now(cls, tz=None):
        return cls.ahora.astimezone(tz) if tz else cls.ahora.replace(tzinfo=None)


class Red:
    """El escaner real mirando una red cuyos equipos aparecen y desaparecen."""

    def __init__(self, db, monkeypatch, **kw):
        self.mono, self.presentes, self.ips = 1000.0, {ROUTER, CAM, TV}, dict(IPS)
        self.router = ROUTER
        Reloj.ahora = INICIO
        monkeypatch.setattr(ss, "datetime", Reloj)
        monkeypatch.setattr(ss.time, "monotonic", lambda: self.mono)
        monkeypatch.setattr(ss, "macs_propias", lambda: set())
        monkeypatch.setattr(ss, "list_active_subnets", lambda: [ActiveSubnet(
            iface="eth", cidr="192.168.1.0/24", local_ip="192.168.1.99", gateway="192.168.1.1", host_count=254)])
        monkeypatch.setattr(ss, "discover", lambda **k: [
            DiscoveredDevice(ip=self.ips[m], mac=m, iface="eth") for m in sorted(self.presentes)])
        self.db, self.avisos = db, []
        self.kw = {"down_grace": 180, "down_rearm": 600, **kw}
        self.arrancar()

    def arrancar(self):
        class Avisador:
            notify = staticmethod(lambda t, m: self.avisos.append(t))
        self.svc = ScannerService(self.db, interval_seconds=30, online_ttl=90, notifier=Avisador(),
                                  local_tz=timezone.utc, **self.kw)

    def pasar(self, minutos, paso=30):
        for _ in range(int(minutos * 60 // paso)):
            self.dormir(paso / 60)
            assert "error" not in self.svc.scan_once()

    def dormir(self, minutos):
        self.mono += minutos * 60
        Reloj.ahora += timedelta(minutes=minutos)

    def vigilar(self, mac, tipo="Camara IP"):
        fila = self.svc.devices.get_by_mac(mac)
        self.svc.devices.set_watched(fila["id"], True)
        self.svc.devices.update_meta(fila["id"], custom_name="Cámara", custom_type=tipo)

    def alertas(self, tipo="device_down"):
        return [a for a in self.svc.alerts.query(limit=None) if a["alert_type"] == tipo]


@pytest.fixture
def red(db, monkeypatch):
    r = Red(db, monkeypatch)
    r.pasar(2)
    r.vigilar(CAM)
    r.pasar(1)
    r.avisos.clear()
    return r


def test_el_que_murio_con_la_app_cerrada_tambien_avisa(red):
    red.presentes.discard(CAM)
    red.dormir(600)                     # diez horas con la app cerrada
    red.arrancar()
    red.pasar(9)
    assert red.alertas() == []          # aun puede ser que tarde en contestar
    red.pasar(3)
    alertas = red.alertas()
    assert len(alertas) == 1 and "Se vio por última vez ayer a las 20:03" in alertas[0]["message"]
    assert red.avisos.count("Equipo vigilado caido") == 1
    red.pasar(60)
    red.arrancar()                      # ni con el tiempo ni al reiniciar se repite
    red.pasar(30)
    assert len(red.alertas()) == 1


def test_al_volver_la_misma_alerta_dice_cuanto_estuvo_fuera(red):
    red.presentes.discard(CAM)
    red.pasar(20)
    assert red.avisos == ["Equipo vigilado caido"]
    red.presentes.add(CAM)
    red.pasar(1)
    mensaje = red.alertas()[0]["message"]
    assert "sin respuesta desde hace" in mensaje and "Volvió hoy a las 20:" in mensaje and "tras 20 min" in mensaje
    assert red.avisos == ["Equipo vigilado caido", "Equipo vigilado de vuelta"]


def test_una_segunda_caida_larga_no_se_calla(red):
    red.presentes.discard(CAM)
    red.pasar(10)
    red.presentes.add(CAM)
    red.pasar(2)                        # vuelve dos minutos y muere del todo
    red.presentes.discard(CAM)
    red.pasar(8)
    assert len(red.alertas()) == 1      # dentro del descanso: es el mismo episodio
    red.pasar(15)
    assert len(red.alertas()) == 2


def test_un_movil_que_sale_de_casa_no_es_una_averia(red):
    red.vigilar(TV, tipo="Movil")
    red.presentes.discard(TV)
    red.dormir(600)
    red.arrancar()
    red.pasar(30)
    assert red.alertas() == []


def test_en_otra_red_con_el_mismo_rango_no_se_afirma_nada(red):
    red.dormir(60)
    red.presentes = {"B8:BB:BB:00:00:01"}
    red.ips["B8:BB:BB:00:00:01"] = "192.168.1.1"
    red.arrancar()
    red.pasar(60)
    assert red.alertas() == []


def test_dormir_la_pc_no_cuenta_como_ausencia_comprobada(red):
    red.arrancar()
    red.presentes.discard(CAM)
    red.dormir(5)
    red.pasar(1)                        # falta, pero solo se ha mirado un minuto
    red.dormir(480)
    red.pasar(1)
    assert red.alertas() == []


def test_el_que_va_y_viene_se_dice_una_vez(red):
    for _ in range(7):
        red.presentes.discard(CAM)
        red.pasar(3.5)
        red.presentes.add(CAM)
        red.pasar(2)
    inestables = red.alertas("device_unstable")
    assert len(inestables) == 1 and "va y viene" in inestables[0]["message"]
    red.pasar(7 * 60)
    assert "Estable de nuevo" in red.alertas("device_unstable")[0]["message"]


def test_dejar_de_vigilar_cierra_la_incidencia_sin_avisar(red):
    red.presentes.discard(CAM)
    red.pasar(10)
    red.svc.devices.set_watched(red.svc.devices.get_by_mac(CAM)["id"], False)
    red.avisos.clear()
    red.presentes.add(CAM)
    red.pasar(5)
    assert red.avisos == [] and "Volvió" not in red.alertas()[0]["message"]


@pytest.mark.parametrize("tipo, privada, sale", [
    ("Movil (Android)", 0, True), ("Laptop / Portátil", 0, True), ("Tablet", 0, True), (None, 1, True),
    ("Telefono IP (VoIP)", 0, False), ("Camara IP", 1, False), ("Impresora", 0, False), (None, 0, False)])
def test_lo_que_viaja_con_su_dueno(tipo, privada, sale):
    assert viaja(tipo, privada) is sale


# -- dos equipos con la misma IP ---------------------------------------------------------
def test_dos_equipos_que_se_turnan_una_ip(red):
    red.ips[PC2] = IPS[TV]
    for quien in (PC2, TV, PC2, TV):
        red.presentes = {ROUTER, CAM, quien}
        red.pasar(0.5)
    conflictos = red.alertas("ip_conflict")
    assert len(conflictos) == 1
    assert "192.168.1.20" in conflictos[0]["message"] and PC2 in conflictos[0]["message"]


def test_que_el_router_reparta_una_ip_libre_no_es_un_conflicto():
    c = IpConflicts()
    assert [c.anotar({m: "10.0.0.5"}, t) for t, m in enumerate("AABBBBB")] == [[]] * 7


def test_un_repetidor_que_contesta_por_varios_no_es_un_conflicto():
    c = IpConflicts()
    salida = []
    for t in range(6):
        # Un {mac: ip} por ciclo: el repetidor R contesta cada vez por otra IP.
        salida += c.anotar({"R": f"10.0.0.{5 + t % 2}", "A": f"10.0.0.{6 - t % 2}"}, t)
    assert salida == []


def test_ni_esta_pc_ni_la_ip_del_router_cuentan():
    c = IpConflicts()
    for t, m in enumerate("ABAB"):
        assert c.anotar({m: "10.0.0.1"}, t, ignorar_ips=["10.0.0.1"]) == []
        assert IpConflicts().anotar({m: "10.0.0.7"}, t, ignorar_macs="AB") == []


# -- un bloqueado que vuelve con otra direccion --------------------------------------------
def test_un_bloqueado_que_vuelve_avisa_una_vez(db):
    from db.repositories import DeviceRepository
    dev = DeviceRepository(db)
    ahora = datetime.now(timezone.utc)
    viejo = dev.upsert_seen(mac="AA:BB:CC:11:11:11", ip="192.168.1.40", hostname="iphone-de-ana", vendor=None,
                            device_type="Movil", is_random_mac=True, seen_at=ahora - timedelta(days=9)).device_id
    nuevo = dev.upsert_seen(mac="AA:BB:CC:22:22:22", ip="192.168.1.41", hostname="iphone-de-ana", vendor=None,
                            device_type="Movil", is_random_mac=True, seen_at=ahora).device_id
    grupo = [{"device_ids": [viejo, nuevo], "confidence": 90}]
    avisos = []
    revision = BlockedReturns(db, notify=lambda t, m: avisos.append(m), related=lambda f, p: grupo)
    assert revision.revisar() == []                    # aun nadie esta bloqueado
    dev.set_blocked(viejo, True)
    assert revision.revisar() == [{"device_id": nuevo, "blocked_id": viejo}]
    assert revision.revisar() == [] and len(avisos) == 1 and "iphone-de-ana" in avisos[0]
    grupo[0]["confidence"] = 60
    assert BlockedReturns(db, related=lambda f, p: grupo).revisar() == []


# -- cambios de identidad ------------------------------------------------------------------
def test_aprender_algo_no_es_un_cambio_y_un_puerto_nuevo_si():
    antes = {"manufacturer": None, "model": "X1", "detected_type": "TV", "open_ports": [80]}
    ahora = {"manufacturer": "Sony", "model": "X1", "detected_type": "Camara IP", "open_ports": [23, 80]}
    assert cambios_de_perfil(antes, ahora) == [("type", "TV", "Camara IP"), ("port_open", None, "23")]
    assert cambios_de_perfil(None, ahora) == []
    assert cambios_de_perfil({"open_ports": []}, {"open_ports": [80]}) == []


def test_un_puerto_que_parpadea_se_anota_una_vez(db, repos):
    from agent.device_events import DeviceChangeRepository, guardar_cambios
    i = repos["dev"].upsert_seen(mac=CAM, ip="1.1.1.1", hostname=None, vendor=None, device_type=None,
                                 is_random_mac=False, seen_at=INICIO).device_id
    with db.connect() as c:
        assert guardar_cambios(c, i, [("port_open", None, "23")], INICIO) == 1
        assert guardar_cambios(c, i, [("port_open", None, "23")], INICIO) == 0
        assert guardar_cambios(c, 999, [("type", "a", "b")], INICIO) == 0
    assert len(DeviceChangeRepository(db).for_device(i)) == 1


# -- router: otra red frente a suplantacion ---------------------------------------------------
@pytest.fixture
def casa(db, monkeypatch):
    import agent.arp_defense as ad
    tabla = {"mac": ROUTER}
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: tabla["mac"])
    defensa = ArpDefense(SettingsRepository(db), local_macs_provider=set, confirm_reads=2)
    r = Red(db, monkeypatch, defense=defensa)
    r.presentes = {ROUTER, CAM, TV, PC2}
    r.tabla = tabla
    r.pasar(2)
    r.svc.defense_check()
    r.svc.defense_check()
    r.avisos.clear()
    return r


def _comprobar(red, veces=3):
    for _ in range(veces):
        red.pasar(2)
        r = red.svc.defense_check()
    return r


OTRO = "B8:BB:BB:00:00:01"


def test_irse_a_otra_red_no_es_un_ataque_y_volver_tampoco(casa):
    casa.tabla["mac"] = OTRO
    casa.ips[OTRO] = "192.168.1.1"
    casa.presentes = {OTRO, "B8:BB:BB:00:00:02"}
    casa.ips["B8:BB:BB:00:00:02"] = "192.168.1.10"
    r = _comprobar(casa)
    assert casa.alertas("arp_spoof_detected") == [] and r["spoofed"] is False
    assert len(casa.alertas("network_changed")) == 1        # queda dicho, sin alarma
    casa.tabla["mac"] = ROUTER
    casa.presentes = {ROUTER, CAM, TV, PC2}
    assert _comprobar(casa)["spoofed"] is False
    assert casa.alertas("arp_spoof_detected") == [] and casa.avisos.count("ALERTA de seguridad") == 0


def test_un_equipo_de_la_red_haciendose_pasar_por_el_router_se_nombra(casa):
    casa.tabla["mac"] = PC2
    casa.svc.devices.update_meta(casa.svc.devices.get_by_mac(PC2)["id"], custom_name="PC de la sala")
    assert _comprobar(casa)["spoofed"] is True
    alertas = casa.alertas("arp_spoof_detected")
    assert len(alertas) == 1 and "'PC de la sala' (192.168.1.30)" in alertas[0]["message"]


def test_si_el_router_de_siempre_sigue_ahi_es_suplantacion(casa):
    casa.tabla["mac"] = OTRO
    _comprobar(casa)
    assert "El router de siempre sigue contestando" in casa.alertas("arp_spoof_detected")[0]["message"]


def test_mismos_equipos_con_otro_router_avisa_y_pregunta(casa):
    casa.tabla["mac"] = OTRO
    casa.ips[OTRO] = "192.168.1.1"
    casa.presentes = {OTRO, CAM, TV, PC2}
    _comprobar(casa)
    assert "Si acabas de cambiar de router" in casa.alertas("arp_spoof_detected")[0]["message"]


def test_sin_vecinos_aprendidos_se_avisa_igual(db, monkeypatch):
    """Falta de evidencia no es evidencia de que no pase nada."""
    import agent.arp_defense as ad
    tabla = {"mac": ROUTER}
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: tabla["mac"])
    r = Red(db, monkeypatch, defense=ArpDefense(SettingsRepository(db), local_macs_provider=set))
    r.svc.defense_check()
    tabla["mac"] = OTRO
    r.presentes, r.ips[OTRO] = {OTRO}, "192.168.1.1"
    _comprobar(r)
    assert len(r.alertas("arp_spoof_detected")) == 1


@pytest.mark.parametrize("wifi, alarma", [("Cafeteria", 0), ("Casa", 1), (None, 1)])
def test_el_nombre_del_wifi_decide_cuando_no_hay_mas_evidencia(db, monkeypatch, wifi, alarma):
    """El punto de acceso de un movil: solo el router y esta PC. Otro nombre de red
    es otra red; el mismo nombre con otro router puede ser una red gemela."""
    import agent.arp_defense as ad
    tabla, nombre = {"mac": ROUTER}, {"ssid": "Casa"}
    monkeypatch.setattr(ad, "gateway_mac", lambda ip: tabla["mac"])
    r = Red(db, monkeypatch, defense=ArpDefense(SettingsRepository(db), local_macs_provider=set),
            wifi_name=lambda: nombre["ssid"])
    r.presentes = {ROUTER}
    _comprobar(r)
    tabla["mac"], nombre["ssid"] = OTRO, wifi
    r.presentes, r.ips[OTRO] = {OTRO}, "192.168.1.1"
    _comprobar(r)
    assert len(r.alertas("arp_spoof_detected")) == alarma


def test_el_mismo_wifi_con_otro_router_y_otros_equipos_no_se_da_por_bueno(casa):
    casa.svc.wifi_name = lambda: "Casa"
    casa.svc.defense_check()
    casa.tabla["mac"] = OTRO
    casa.ips.update({OTRO: "192.168.1.1", "B8:BB:BB:00:00:02": "192.168.1.50"})
    casa.presentes = {OTRO, "B8:BB:BB:00:00:02"}
    _comprobar(casa)
    assert len(casa.alertas("arp_spoof_detected")) == 1
