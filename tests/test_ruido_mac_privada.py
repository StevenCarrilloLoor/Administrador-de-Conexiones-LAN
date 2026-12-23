"""Las MAC privadas rotadas no deben ahogar las alertas de verdad.

Los moviles modernos cambian su direccion MAC periodicamente por privacidad. Cada
rotacion aparece como un equipo desconocido: si cada una genera una alerta de
severidad "warning" y ademas dispara una notificacion al telefono del usuario, las
alertas importantes (un equipo vigilado que se cae, un intento de suplantacion del
router) quedan sepultadas y la funcion deja de servir.
"""
import agent.scanner_service as ss
from agent.discovery import DiscoveredDevice
from agent.scanner_service import ScannerService


class NotificadorEspia:
    def __init__(self):
        self.enviadas = []

    def notify(self, title, message):
        self.enviadas.append((title, message))
        return []


def _dev(mac, ip, random_mac=False):
    return DiscoveredDevice(
        mac=mac, ip=ip, iface="eth0", vendor=None, hostname=None,
        device_type=None, is_random_mac=random_mac,
    )


def _patch_scan(monkeypatch, devices):
    monkeypatch.setattr(ss, "list_active_subnets", lambda: [])
    monkeypatch.setattr(ss, "discover", lambda subnets=None, timeout=3.0, **_: devices)


def test_una_mac_privada_no_dispara_notificacion(db, monkeypatch):
    espia = NotificadorEspia()
    svc = ScannerService(db, notifier=espia)
    _patch_scan(monkeypatch, [_dev("F2:1B:9C:AA:BB:CC", "192.168.0.47", random_mac=True)])

    resumen = svc.scan_once()

    assert len(resumen["new"]) == 1
    assert resumen["new"][0]["random_mac"] is True
    assert espia.enviadas == [], "una MAC rotada no justifica una notificacion push"

    alerta = svc.alerts.list_recent(limit=1)[0]
    assert alerta["severity"] == "info", "no debe competir con las alertas reales"
    assert "dirección cambiante" in alerta["message"]


def test_un_equipo_normal_si_avisa(db, monkeypatch):
    espia = NotificadorEspia()
    svc = ScannerService(db, notifier=espia)
    _patch_scan(monkeypatch, [_dev("AC:84:C6:11:22:33", "192.168.0.30")])

    resumen = svc.scan_once()

    assert resumen["new"][0]["random_mac"] is False
    assert len(espia.enviadas) == 1
    assert "nuevo" in espia.enviadas[0][0].lower()

    alerta = svc.alerts.list_recent(limit=1)[0]
    assert alerta["severity"] == "warning"


def test_ambos_casos_quedan_registrados_en_el_inventario(db, monkeypatch):
    """Reducir el ruido no puede significar ocultar informacion real."""
    svc = ScannerService(db)
    _patch_scan(monkeypatch, [
        _dev("F2:1B:9C:AA:BB:CC", "192.168.0.47", random_mac=True),
        _dev("AC:84:C6:11:22:33", "192.168.0.30"),
    ])

    svc.scan_once()

    assert svc.devices.count() == 2
    privada = svc.devices.get_by_mac("F2:1B:9C:AA:BB:CC")
    assert privada["is_random_mac"] == 1
    assert svc.alerts.unack_count() == 2   # ambas quedan visibles en el panel
