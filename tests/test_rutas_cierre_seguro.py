"""Las rutas IPv4 temporales no pueden sobrevivir al proceso.

`RoutedPresenceService` instala rutas REALES en la tabla del sistema operativo
para alcanzar una LAN detras de otro router. Si el proceso termina sin pasar por
el apagado ordenado (cierre forzado, error fatal, cierre de la consola), esas
rutas quedarian puestas: el equipo seguiria enviando trafico hacia un gateway que
ya nadie atiende, sin ninguna pista de donde salio esa configuracion.

Es el mismo riesgo que los bloqueos ARP, y se resuelve igual: registro global de
servicios vivos + retirada enganchada a `atexit` y a los cierres abruptos.
"""
import launcher
import main as main_module
import agent.routed_presence as routed_module
from agent.routed_presence import (
    RouteInterface,
    RoutedPresenceService,
    RoutedSubnet,
    remove_all_routes,
)


class RunnerFalso:
    """Sustituye a subprocess.run: registra los comandos sin tocar el sistema."""

    def __init__(self, salida: str = "", codigo: int = 0):
        self.comandos: list[list[str]] = []
        self.salida = salida
        self.codigo = codigo

    def __call__(self, command, **kwargs):
        self.comandos.append(list(command))

        class Resultado:
            returncode = self.codigo
            stdout = self.salida
            stderr = ""
        return Resultado()

    def comandos_de(self, verbo: str) -> list[list[str]]:
        return [c for c in self.comandos if len(c) > 1 and c[1].upper() == verbo.upper()]


def _servicio(runner, **kwargs):
    return RoutedPresenceService(
        [RoutedSubnet("10.1.1.0/24", "192.168.0.100")],
        runner=runner,
        probe=lambda ip, **k: True,
        interface_resolver=lambda spec: RouteInterface(
            index=29, local_ip="192.168.0.109", name="Ethernet",
            description="Realtek Gaming 2.5GbE", prefix_length=24,
        ),
        interfaces_provider=lambda: [],
        platform="win32",
        **kwargs,
    )


def test_el_servicio_queda_registrado_para_el_apagado():
    runner = RunnerFalso()
    servicio = _servicio(runner)
    assert servicio in set(routed_module._LIVE_SERVICES)


def test_sin_rutas_instaladas_no_se_ejecuta_ningun_borrado():
    """La retirada de emergencia es idempotente: no puede tocar rutas ajenas."""
    runner = RunnerFalso()
    _servicio(runner)
    assert remove_all_routes() == 0
    assert runner.comandos_de("DELETE") == []


def test_la_retirada_de_emergencia_borra_la_ruta_instalada():
    runner = RunnerFalso()
    servicio = _servicio(runner)
    servicio.start()
    assert servicio.active_route_count() == 1, "la ruta deberia constar como propia"

    limpiados = remove_all_routes()

    assert limpiados == 1
    borrados = runner.comandos_de("DELETE")
    assert len(borrados) == 1
    comando = borrados[0]
    # Se borra EXACTAMENTE la red instalada, por su gateway y su interfaz.
    assert "10.1.1.0" in comando and "255.255.255.0" in comando
    assert "192.168.0.100" in comando
    assert "IF" in comando and "29" in comando
    assert servicio.active_route_count() == 0


def test_no_se_borra_una_ruta_que_la_aplicacion_no_instalo():
    """Si la ruta ya existia (la puso el usuario), no es nuestra y no se toca."""
    runner = RunnerFalso(salida="  10.1.1.0  255.255.255.0  192.168.0.100  192.168.0.109  5\n")
    servicio = _servicio(runner)
    servicio.start()
    assert servicio.active_route_count() == 0, "una ruta preexistente no es propia"

    remove_all_routes()

    assert runner.comandos_de("DELETE") == [], "no se puede borrar configuracion ajena"


def test_llamar_dos_veces_a_la_retirada_es_seguro():
    runner = RunnerFalso()
    servicio = _servicio(runner)
    servicio.start()
    assert remove_all_routes() == 1
    assert remove_all_routes() == 0
    assert len(runner.comandos_de("DELETE")) == 1


def test_un_fallo_al_borrar_no_propaga_la_excepcion():
    """Corre durante el apagado del interprete: lanzar dejaria el resto sin limpiar."""
    class RunnerQueRevienta(RunnerFalso):
        def __call__(self, command, **kwargs):
            if len(command) > 1 and command[1].upper() == "DELETE":
                raise OSError("acceso denegado")
            return super().__call__(command, **kwargs)

    servicio = _servicio(RunnerQueRevienta())
    servicio.start()
    remove_all_routes()          # no debe lanzar
    assert servicio.active_route_count() == 0


def test_el_launcher_retira_rutas_en_su_ultima_linea_de_defensa():
    """`emergency_restore()` corre en un `finally`: debe cubrir AMBOS efectos."""
    runner = RunnerFalso()
    servicio = _servicio(runner)
    servicio.start()

    launcher.emergency_restore()

    assert runner.comandos_de("DELETE"), "el launcher debe retirar las rutas temporales"
    assert servicio.active_route_count() == 0


def test_el_launcher_no_lanza_aunque_no_haya_nada_que_deshacer():
    launcher.emergency_restore()


def test_main_instala_el_manejador_sin_romper_fuera_de_windows():
    """El manejador de consola es especifico de Windows; fuera debe ser inocuo."""
    main_module._install_console_close_handler()
