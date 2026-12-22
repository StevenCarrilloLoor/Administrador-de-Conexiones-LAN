"""Cierre de la aplicacion sin dejar dispositivos sin internet.

El bloqueo activo funciona envenenando la tabla ARP: mientras la aplicacion vive,
el equipo bloqueado cree que esta PC es el router. Si el proceso termina sin
restaurar esas entradas, el dispositivo se queda SIN CONEXION aunque la
aplicacion ya no exista. Estas pruebas cubren las vias de salida.
"""
import threading

import agent.arp_cutter as arp_cutter
import launcher
from agent.arp_cutter import ArpCutController, restore_all_sessions
from agent.interfaces import ActiveSubnet

from test_arp_cutter import FakeBackend


def _subnets():
    return [ActiveSubnet(
        iface="Ethernet", local_ip="192.168.1.10", cidr="192.168.1.0/24",
        gateway="192.168.1.1", host_count=254,
    )]


def test_restauracion_global_devuelve_la_red_a_los_bloqueados():
    backend = FakeBackend()
    ctl = ArpCutController(
        backend=backend, subnet_provider=_subnets,
        interval_seconds=60, restore_repetitions=1,
    )
    assert ctl.start("192.168.1.50", "BB:BB:BB:BB:BB:50")["status"] == "active"
    assert len(ctl.active_targets()) == 1
    enviados_antes = len(backend.sent)

    restaurados = restore_all_sessions()

    assert restaurados == 1
    assert ctl.active_targets() == {}
    # Se restauran AMBOS lados: el objetivo vuelve a apuntar al gateway real y el
    # gateway vuelve a apuntar al objetivo real.
    nuevos = backend.sent[enviados_antes:]
    assert len(nuevos) == 2
    assert nuevos[0]["claimed_mac"] == "AA:AA:AA:AA:AA:01"   # gateway real
    assert nuevos[1]["claimed_mac"] == "BB:BB:BB:BB:BB:50"   # objetivo real


def test_restauracion_global_es_idempotente_y_no_lanza():
    # Sin sesiones activas no hay nada que hacer, y volver a llamarla es seguro:
    # el launcher la invoca al salir y ademas queda registrada en atexit.
    assert restore_all_sessions() >= 0
    assert restore_all_sessions() == 0


def test_el_controlador_queda_registrado_para_el_apagado():
    ctl = ArpCutController(backend=FakeBackend(), subnet_provider=_subnets)
    assert ctl in set(arp_cutter._LIVE_CONTROLLERS)


class _FakeServer:
    """Servidor Uvicorn simulado: termina su hilo al ver should_exit."""

    def __init__(self, cuelga=False):
        self.should_exit = False
        self.cuelga = cuelga
        self.apagado_completo = False

    def run(self):
        while not self.should_exit:
            threading.Event().wait(0.01)
        if not self.cuelga:
            self.apagado_completo = True


def test_shutdown_server_espera_a_que_termine_el_apagado():
    """Sin esta espera el proceso moria antes de restaurar la red."""
    server = _FakeServer()
    hilo = threading.Thread(target=server.run, daemon=True)
    hilo.start()

    assert launcher.shutdown_server(server, hilo, timeout=5.0) is True
    assert server.should_exit is True
    assert hilo.is_alive() is False
    assert server.apagado_completo is True


def test_shutdown_server_informa_cuando_el_servidor_no_responde():
    """Si Uvicorn se atasca, el launcher debe saberlo para forzar la restauracion."""
    server = _FakeServer()
    hilo = threading.Thread(target=lambda: threading.Event().wait(30), daemon=True)
    hilo.start()

    assert launcher.shutdown_server(server, hilo, timeout=0.2) is False
    assert server.should_exit is True


def test_shutdown_server_tolera_la_ausencia_de_hilo():
    server = _FakeServer()
    assert launcher.shutdown_server(server, None) is True
    assert server.should_exit is True


def test_emergency_restore_no_lanza_nunca():
    # Es la ultima linea de defensa dentro de un `finally`: si lanzara, ocultaria
    # el error original y ademas dejaria la red rota.
    launcher.emergency_restore()
