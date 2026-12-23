"""Launcher de AdministradorLAN.exe.

Flujo al iniciar (el .exe pide elevacion via manifiesto requireAdministrator):
  1. Verificar si Npcap esta instalado.
  2. Si falta: descargar el instalador OFICIAL de npcap.com y lanzarlo; esperar a
     que el usuario complete los 2-3 clics estandar y continuar automaticamente.
  3. Arrancar el servidor FastAPI (API + WebSocket + dashboard) en un hilo.
  4. Abrir el navegador en http://localhost:18765 cuando el servidor este listo.
  5. Mostrar un icono en la bandeja del sistema con 'Abrir el panel', 'Olvidé la contraseña…' y 'Salir'.

«Cerrar y abrir ahora» lanza AdministradorLAN.exe --relevo=<turno>: espera a que la que
habia termine de cerrarse y sigue desde el paso 1. Solo abre otra pestaña si la direccion
cambia, con --abrir-panel (agent/relaunch.py).

Modo de prueba no interactivo:  AdministradorLAN.exe --selftest
  (o python launcher.py --selftest): arranca el servidor, comprueba /api/auth/status y
  sale con codigo 0/1, sin dialogos, sin navegador y sin bandeja.
"""
from __future__ import annotations

import logging
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# Asegurar la raiz del proyecto en sys.path (modo codigo fuente)
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import apppaths  # noqa: E402

log = logging.getLogger("lanmanager.launcher")


# --------------------------------------------------------------------------- #
# Utilidades de UI (MessageBox nativo, sin dependencias)
# --------------------------------------------------------------------------- #
MB_OK = 0x0
MB_OKCANCEL = 0x1
MB_YESNO = 0x4
MB_ICONERROR = 0x10
MB_ICONQUESTION = 0x20
MB_ICONWARNING = 0x30
MB_ICONINFO = 0x40
IDOK = 1
IDCANCEL = 2
IDYES = 6
IDNO = 7


def message_box(text: str, title: str = "Administrador de Conexiones LAN",
                style: int = MB_OK) -> int:
    try:
        import ctypes
        return int(ctypes.windll.user32.MessageBoxW(0, text, title, style))
    except Exception:
        _safe_print(f"[{title}] {text}")
        return IDOK


def _safe_print(msg: str) -> None:
    try:
        if sys.stdout is not None:
            print(msg, flush=True)
    except Exception:
        pass


def ensure_std_streams() -> None:
    """En el .exe windowed, sys.stdout/stderr son None. Varias librerias (uvicorn al
    configurar su logging con dictConfig, que hace sys.stdout.isatty()) fallan con
    'Unable to configure formatter default'. Apuntamos los streams a un archivo real
    para evitar el crash y conservar la salida. [fix exe windowed]"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        console_path = apppaths.log_dir() / "console.log"
        # [EM6] console.log se abre en modo append y no rota: en el .exe crecia sin
        # techo (duplica app.log/audit.log y recoge Uvicorn y tracebacks). Rotar a
        # console.log.1 al superar ~1 MB le pone un limite sencillo sin perder lo
        # ultimo. app.log/audit.log ya estan acotados por RotatingFileHandler.
        try:
            if console_path.exists() and console_path.stat().st_size > 1_000_000:
                backup = console_path.with_name("console.log.1")
                if backup.exists():
                    backup.unlink()
                console_path.rename(backup)
        except Exception:
            pass
        stream = open(console_path, "a", encoding="utf-8", buffering=1)
    except Exception:
        try:
            import os
            stream = open(os.devnull, "w")
        except Exception:
            stream = None
    if stream is not None:
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream


def setup_launcher_logging() -> None:
    # Handler propio en el logger "lanmanager.launcher" (NO en el root "lanmanager"),
    # para que setup_logging() de la app no lo borre y launcher.log conserve la traza
    # del launcher aunque el servidor arranque despues. [B3]
    try:
        logdir = apppaths.log_dir()
        h = logging.FileHandler(logdir / "launcher.log", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        launcher_logger = logging.getLogger("lanmanager.launcher")
        launcher_logger.setLevel(logging.INFO)
        launcher_logger.addHandler(h)
        logging.getLogger("lanmanager").setLevel(logging.INFO)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Npcap
# --------------------------------------------------------------------------- #
def ensure_npcap() -> bool:
    """Garantiza Npcap; si falta, guia la instalacion oficial. Devuelve True si quedo listo."""
    from agent.platform_checks import npcap_installed
    if npcap_installed():
        log.info("Npcap ya esta instalado.")
        return True

    r = message_box(
        "Para ver los equipos de tu red hace falta Npcap, un programa gratuito que "
        "también usa Wireshark.\n\n"
        "Se descargará el instalador oficial de npcap.com y se abrirá. Pulsa "
        "«I Agree», «Install» y «Finish», con la casilla «Install Npcap in WinPcap "
        "API-compatible Mode» marcada.\n\n"
        "Esta aplicación seguirá sola cuando termines.\n\n"
        "¿Descargar e instalar Npcap ahora?",
        style=MB_OKCANCEL | MB_ICONQUESTION,
    )
    if r != IDOK:
        message_box(
            "Se abrirá sin Npcap: verás el panel, pero no podrá buscar equipos en la red "
            "hasta que lo instales. Puedes hacerlo después desde https://npcap.com.",
            style=MB_ICONWARNING,
        )
        return False

    import tempfile
    from agent import npcap_bootstrap as nb
    try:
        log.info("Descargando instalador de Npcap...")
        installer = nb.download_installer(tempfile.gettempdir())
        log.info("Instalador descargado: %s", installer)
    except Exception as exc:
        log.exception("Fallo la descarga de Npcap")
        message_box(
            "No se pudo descargar Npcap.\n\n"
            "Instálalo desde https://npcap.com/#download y vuelve a abrir esta aplicación.\n\n"
            f"Detalle: {exc}",
            style=MB_ICONERROR,
        )
        return False

    # Verificar la firma Authenticode antes de ejecutar un binario con privilegios. [M3]
    ok_sig, detail = nb.verify_installer_signature(installer)
    log.info("Firma del instalador de Npcap: %s", detail)
    if not ok_sig:
        message_box(
            "No se pudo verificar la firma digital del instalador de Npcap "
            f"({detail}).\n\nPor seguridad no se va a abrir. "
            "Descárgalo e instálalo desde https://npcap.com/#download.",
            style=MB_ICONERROR,
        )
        return False

    message_box(
        "Se va a abrir el instalador de Npcap. Pulsa «I Agree», «Install» y «Finish», "
        "con la casilla «Install Npcap in WinPcap API-compatible Mode» marcada.\n\n"
        "Cuando termines, esta aplicación seguirá sola.",
        style=MB_ICONINFO,
    )
    ok = nb.launch_installer_and_wait(installer)
    if ok:
        log.info("Npcap instalado correctamente.")
        message_box("Npcap ya está instalado. El panel puede buscar equipos en la red.",
                    style=MB_ICONINFO)
    else:
        log.warning("Npcap no quedo instalado tras la espera.")
        message_box(
            "Npcap no quedó instalado, así que no se podrán buscar equipos en la red. "
            "Para intentarlo otra vez, cierra esta aplicación y vuelve a abrirla.",
            style=MB_ICONWARNING,
        )
    return ok


# --------------------------------------------------------------------------- #
# Servidor
# --------------------------------------------------------------------------- #
def start_server(cfg, *, watch_internet: bool = True):
    import uvicorn
    from api.app import create_app

    app = create_app(cfg)
    app.state.watch_internet = watch_internet
    server = uvicorn.Server(uvicorn.Config(
        app, host=cfg.host, port=cfg.port, log_level="info",
        # El ejecutable es windowed: el access logger de Uvicorn intenta escribir
        # en un pseudo-stdout de Windows que puede invalidarse al cerrar la consola.
        # app.log/audit.log conservan los eventos utiles sin esa salida fragil.
        access_log=False,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def _probe_host(cfg) -> str:
    """Direccion a la que sondear el servidor que Uvicorn enlaza en cfg.host. [EM5]

    Uvicorn enlaza cfg.host; sondear siempre 127.0.0.1 daba por 'caido' un
    servidor que escuchaba en una IP concreta de la LAN (p. ej. host=192.168.0.15),
    lo apagaba tras 40 s y mostraba 'El servidor no respondio a tiempo'. Las
    direcciones comodin (0.0.0.0, ::, vacio, localhost) si son accesibles por el
    loopback; una IP concreta hay que sondearla tal cual.
    """
    from api.config import url_host

    host = (getattr(cfg, "host", "") or "").strip()
    if host in ("", "0.0.0.0", "localhost"):
        return "127.0.0.1"
    if host == "::":
        return "[::1]"
    # Va dentro de una URL: una IPv6 concreta (::1) necesita corchetes.
    return url_host(host)


def wait_until_ready(cfg, timeout: float = 40.0) -> bool:
    """Espera el endpoint publico; /api/status requiere sesion en Fase 3."""
    url = f"http://{_probe_host(cfg)}:{cfg.port}/api/auth/status"  # NOSONAR(S5332) es esta misma PC
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def existing_instance(cfg) -> bool:
    """Distingue una instancia de AdministradorLAN de cualquier otro servicio."""
    url = f"http://{_probe_host(cfg)}:{cfg.port}/api/auth/status"  # NOSONAR(S5332) es esta misma PC
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            if resp.status != 200:
                return False
            import json
            payload = json.loads(resp.read().decode("utf-8"))
            return "configured" in payload and "auth_required" in payload
    except Exception:
        return False


def free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def loopback_port_in_use(cfg) -> bool:
    """Comprueba conflictos antes de lanzar Uvicorn y evita una bandeja sin servidor.

    Sondea la misma direccion a la que Uvicorn enlazara (cfg.host), no siempre el
    loopback: asi detecta una instancia ya abierta en una IP concreta de la LAN. [EM5]
    """
    host = _probe_host(cfg).strip("[]")
    try:
        with socket.create_connection((host, int(cfg.port)), timeout=0.5):
            return True
    except OSError:
        return False


def dashboard_url(cfg) -> str:
    from api.config import url_host

    # 0.0.0.0 / :: no son direccionables por el navegador: usar localhost para abrir. [M11]
    host = cfg.host
    if host in ("0.0.0.0", "::", ""):
        host = "localhost"
    # Con host = ::1 salia "http://::1:puerto/", que el navegador rechaza.
    return f"http://{url_host(host)}:{cfg.port}/"  # NOSONAR(S5332) es esta misma PC


# --------------------------------------------------------------------------- #
# Bandeja del sistema
# --------------------------------------------------------------------------- #
def make_tray_image():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (14, 20, 32, 255))
    d = ImageDraw.Draw(img)
    d.ellipse((8, 8, 56, 56), outline=(61, 139, 255, 255), width=3)
    d.ellipse((22, 22, 42, 42), outline=(61, 139, 255, 180), width=2)
    d.ellipse((28, 28, 36, 36), fill=(55, 214, 122, 255))
    d.line((32, 32, 52, 14), fill=(61, 139, 255, 255), width=2)
    return img


def shutdown_server(server, thread, timeout: float = 12.0) -> bool:
    """Detiene Uvicorn y ESPERA a que termine su apagado.

    Es imprescindible esperar: el `lifespan` de la app corre en ese hilo y es
    quien detiene el planificador y llama a `RuleEnforcer.stop_all()`, que
    restaura las entradas ARP de los dispositivos bloqueados. Si el proceso
    terminara antes (el hilo de Uvicorn es daemon), un equipo bloqueado se
    quedaria sin internet hasta que su cache ARP expirara. [cierre seguro]
    """
    server.should_exit = True
    if thread is None:
        return True
    thread.join(timeout=timeout)
    if thread.is_alive():
        log.warning("El servidor no termino en %.0fs; se fuerza la restauracion ARP.", timeout)
        return False
    log.info("Servidor detenido de forma ordenada.")
    return True


def emergency_restore() -> None:
    """Ultima linea de defensa: deshace TODO lo que la aplicacion cambio fuera de si.

    Son dos efectos que sobreviven al proceso si nadie los revierte: los bloqueos
    ARP (dejarian a un equipo sin internet) y las rutas IPv4 temporales de las
    redes enrutadas (desviarian trafico hacia un gateway que ya no las atiende).
    """
    try:
        from agent.arp_cutter import restore_all_sessions
        restored = restore_all_sessions()
        if restored:
            log.info("Restauracion de emergencia: %d bloqueo(s) ARP revertido(s).", restored)
    except Exception:
        log.exception("Fallo la restauracion de emergencia de los bloqueos ARP")
    try:
        from agent.routed_presence import remove_all_routes
        limpiados = remove_all_routes()
        if limpiados:
            log.info("Retirada de emergencia: rutas temporales de %d servicio(s).", limpiados)
    except Exception:
        log.exception("Fallo la retirada de emergencia de las rutas temporales")
    # [CI2] Entradas ARP estaticas fijadas por la defensa: tambien sobreviven al
    # proceso si nadie las quita y pueden dejar este equipo sin salida.
    try:
        from agent.arp_defense import remove_all_pins
        retiradas = remove_all_pins()
        if retiradas:
            log.info("Retirada de emergencia: %d entrada(s) ARP fijada(s).", retiradas)
    except Exception:
        log.exception("Fallo la retirada de emergencia de las entradas ARP fijadas")


def install_console_close_handler(on_close) -> None:
    """Atiende el cierre de la consola/sesion de Windows para restaurar la red.

    Cerrar la ventana de `run_server.bat` con la X envia CTRL_CLOSE_EVENT: sin
    manejador, Windows mata el proceso y los bloqueos ARP quedan aplicados.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _handler(event):  # CTRL_C=0 CTRL_BREAK=1 CTRL_CLOSE=2 LOGOFF=5 SHUTDOWN=6
            if event in (0, 1, 2, 5, 6):
                try:
                    on_close()
                except Exception:
                    pass
            return False  # dejar que el manejador por defecto siga su curso

        # Referencia global: si se recolecta, Windows llamaria a memoria liberada.
        global _CONSOLE_HANDLER
        _CONSOLE_HANDLER = handler_type(_handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_CONSOLE_HANDLER, True)
    except Exception:
        log.debug("No se pudo instalar el manejador de cierre de consola", exc_info=True)


_CONSOLE_HANDLER = None


class Relevo:
    """«Cerrar y abrir ahora», del lado que se cierra. El panel llama a `abrir` y,
    ya contestado, a `cerrar` (POST /api/restart)."""

    def __init__(self, server, thread, exe: str):
        self._server, self._thread, self._exe = server, thread, exe
        self._candado = threading.Lock()
        self._abierta = self._cerrando = False
        self.icono = None                       # lo pone run_tray
        self.bandeja_cerrada = threading.Event()

    def abrir(self, abrir_panel: bool = False) -> None:
        """Deja la nueva lista y en espera. NoSePudoAbrir: aqui no ha pasado nada.
        `abrir_panel`: la direccion cambia y la pestaña de ahora no podra seguirla."""
        from agent import relaunch
        with self._candado:                     # dos pulsaciones: una sola nueva
            if not self._abierta:
                relaunch.lanzar(self._exe, abrir_panel=abrir_panel)
                self._abierta = True

    def cerrar(self) -> None:
        """Vuelve enseguida: apagar desde la propia peticion la dejaria esperandose a si misma."""
        with self._candado:
            if self._cerrando:
                return
            self._cerrando = True
        log.info("Cerrando para volver a abrirse (pedido desde el panel).")
        threading.Thread(target=self._apagar, name="relevo", daemon=True).start()

    def _apagar(self) -> None:
        try:
            # Lo primero y con su plazo entero: aqui se devuelve internet a los bloqueados.
            shutdown_server(self._server, self._thread)
        except Exception:
            log.exception("Fallo al apagar el servidor para volver a abrirse")
        finally:
            # Con el icono puesto el proceso no termina y la nueva no entra. Se insiste
            # porque pystray ignora stop() si la bandeja todavia no esta en marcha.
            while not self.bandeja_cerrada.wait(0.3):
                try:
                    if self.icono is not None:
                        self.icono.stop()
                except Exception:
                    log.exception("No se pudo quitar el icono de la bandeja")


def _relevo_de(server):
    return getattr(server.config.app.state, "relevo", None)


def esperar_relevo(turno: str) -> bool:
    """Del lado que se abre: avisa de que esta lista y espera a que la otra termine.

    False: no hay que seguir. O la otra ya no espera, o con este config.ini no se
    podria abrir, y entonces es mejor que la otra no se cierre.
    """
    from agent import relaunch
    from api.config import Config
    try:
        Config.load()
    except Exception as exc:
        log.error("No se toma el relevo: config.ini no se puede leer (%s)", exc)
        return False
    if not relaunch.esperar_turno(turno):
        log.warning("No se toma el relevo: la aplicacion anterior ya no lo espera.")
        return False
    return True


def esperar_puerto_libre(cfg, timeout: float = 10.0) -> None:
    limite = time.monotonic() + timeout
    while loopback_port_in_use(cfg) and time.monotonic() < limite:
        time.sleep(0.25)


def restablecer_contrasena(auth, abrir) -> None:
    """La salida de quien olvido la contraseña: solo desde la bandeja de esta PC."""
    if auth.is_configured() and message_box(
            "Se quitará la contraseña del panel y se cerrarán todas las sesiones abiertas.\n"
            "Tus equipos, nombres, reglas e historial no se tocan.\n\n"
            "Al aceptar se abre el panel para que crees una contraseña nueva.",
            style=MB_OKCANCEL | MB_ICONWARNING) != IDOK:
        return
    if auth.is_configured():
        auth.olvidar_cuenta()
        log.warning("Contraseña del panel restablecida desde la bandeja de esta PC.")
    abrir()


def run_tray(cfg, server, thread=None) -> None:
    try:
        import pystray
    except Exception:
        log.warning("pystray no disponible; el servidor sigue corriendo. Ctrl+C para salir.")
        try:
            while not server.should_exit:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        shutdown_server(server, thread)
        return

    def on_open(icon, item):
        webbrowser.open(dashboard_url(cfg))

    def on_forgot(icon, item):
        try:
            restablecer_contrasena(server.config.app.state.auth, lambda: on_open(icon, item))
        except Exception:
            log.exception("No se pudo restablecer la contraseña")
            message_box("No se pudo quitar la contraseña. Revisa logs\\launcher.log.", style=MB_ICONERROR)

    def on_quit(icon, item):
        log.info("Cerrando por peticion del usuario (bandeja).")
        # Detener el icono primero para que la ventana desaparezca de inmediato y
        # el usuario no crea que la app se colgo mientras se restaura la red.
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Abrir el panel", on_open, default=True),
        pystray.MenuItem("Olvidé la contraseña…", on_forgot),
        pystray.MenuItem("Salir", on_quit),
    )
    icon = pystray.Icon("AdministradorLAN", make_tray_image(),
                        "Administrador de Conexiones LAN", menu)
    relevo = _relevo_de(server)
    if relevo is not None:
        relevo.icono = icon
    try:
        icon.run()
    finally:
        if relevo is not None:
            relevo.bandeja_cerrada.set()
    # icon.run() vuelve cuando el usuario elige "Salir": recien aqui se apaga el
    # servidor y se espera a que termine de restaurar la red. Si vuelve por «Cerrar y
    # abrir», ya esta apagado y esto no espera nada.
    shutdown_server(server, thread)


# --------------------------------------------------------------------------- #
# Modos de ejecucion
# --------------------------------------------------------------------------- #
def ofrecer_recuperacion(cfg) -> bool:
    """La base no se puede leer: ofrece la ultima copia buena, o empezar de cero.

    Sin esto la aplicacion no abria y las copias habia que ponerlas a mano. Nada
    se borra: lo danado se queda en la carpeta de copias.
    """
    from datetime import datetime

    from db.backup import recuperar_base, ultima_copia_buena
    copia = ultima_copia_buena(cfg.db_path)
    cuando = lambda iso: f"{datetime.fromisoformat(iso).astimezone():%d/%m/%Y a las %H:%M}"  # noqa: E731
    if copia and not copia["file"]:
        message_box("La base de datos está dañada y no se puede abrir.\n\n"
                    f"Hay una copia del {cuando(copia['busy'])}, pero ahora la tiene abierta otro programa (un "
                    "antivirus o uno de copias). Espera un minuto y vuelve a abrir la aplicación.", style=MB_ICONWARNING)
        return False
    otra = (f"\n\nHay otra más reciente, del {cuando(copia['busy'])}, pero ahora la tiene abierta otro programa. Para "
            "usar esa, responde No, espera un minuto y vuelve a abrir la aplicación." if copia and copia["busy"] else "")
    apartada = "\n\nEl archivo dañado no se borra: se guarda en la carpeta «backups»."
    if copia:
        n = copia["devices"]
        pregunta = ("La base de datos está dañada y no se puede abrir.\n\n"
                    f"La última copia buena es del {cuando(copia['at'])}, con {n} "
                    f"equipo{'' if n == 1 else 's'}. Lo que cambió después de esa hora no está en ella."
                    f"{otra}{apartada}\n\n¿Volver a esa copia y abrir la aplicación?")
    else:
        pregunta = ("La base de datos está dañada y no se puede abrir, y no hay ninguna copia que sirva."
                    f"{apartada}\n\n¿Empezar con una base vacía? Tendrás que crear la contraseña y poner otra vez "
                    "los nombres.")
    if message_box(pregunta, style=MB_YESNO | MB_ICONWARNING) != IDYES:
        log.warning("La base esta danada y se eligio no recuperarla ahora.")
        return False
    motivo = recuperar_base(cfg.db_path, copia["file"] if copia else None)
    if motivo:
        message_box(f"No se pudo recuperar la base de datos.\n\n{motivo}", style=MB_ICONERROR)
        return False
    log.warning("Base recuperada: %s", copia["file"] if copia else "vacia")
    return True


def selftest() -> int:
    """Prueba no interactiva: arranca el servidor y verifica el endpoint publico."""
    try:
        return _selftest_inner()
    except Exception as exc:  # registrar cualquier fallo de arranque para diagnostico
        import traceback
        tb = traceback.format_exc()
        _safe_print("RESULTADO SELFTEST: ERROR\n" + tb)
        try:
            (apppaths.log_dir() / "selftest_result.txt").write_text(
                "RESULTADO SELFTEST: ERROR\n" + tb, encoding="utf-8")
        except Exception:
            pass
        return 1


def _selftest_inner() -> int:
    from api.config import Config
    cfg = Config.load()
    cfg.host = "127.0.0.1"
    cfg.port = free_loopback_port()
    cfg.auto_scan = False
    _safe_print(f"[selftest] arrancando servidor en 127.0.0.1:{cfg.port} ...")
    server, thread = start_server(cfg, watch_internet=False)
    ok = wait_until_ready(cfg, timeout=40)
    _safe_print(f"[selftest] servidor listo: {ok}")
    if ok:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{cfg.port}/api/auth/status", timeout=3) as r:
                _safe_print(f"[selftest] /api/auth/status -> {r.status}")
        except Exception as e:
            _safe_print(f"[selftest] error consultando status: {e}")
            ok = False
    server.should_exit = True
    thread.join(timeout=5)
    result = "RESULTADO SELFTEST: " + ("OK" if ok else "ERROR")
    _safe_print(result)
    # Escribir tambien a archivo (util cuando el .exe es windowed y no hay consola)
    try:
        (apppaths.log_dir() / "selftest_result.txt").write_text(
            f"{result}\nfrozen={apppaths.is_frozen()}\n"
            f"dashboard_exists={apppaths.dashboard_dir().exists()}\n"
            f"oui_exists={apppaths.oui_csv_path().exists()}\n",
            encoding="utf-8",
        )
    except Exception:
        pass
    return 0 if ok else 1


def main() -> int:
    ensure_std_streams()   # imprescindible antes de uvicorn en el .exe windowed
    setup_launcher_logging()
    if "--selftest" in sys.argv:
        return selftest()
    from agent import relaunch, startup
    turno = relaunch.turno_de(sys.argv)
    # En un relevo la pestaña que hay se recarga sola, salvo que cambie la direccion.
    con_navegador = turno is None or relaunch.ABRIR_PANEL in sys.argv
    if turno is not None and not esperar_relevo(turno):
        return 1

    try:
        from api.config import Config
        cfg = Config.load()
        log.info("Iniciando AdministradorLAN (host=%s port=%s)", cfg.host, cfg.port)

        if turno is not None:
            esperar_puerto_libre(cfg)
        if existing_instance(cfg):
            log.info("Ya existe una instancia en el puerto %s; abriendo su dashboard.", cfg.port)
            if con_navegador:
                webbrowser.open(dashboard_url(cfg))
            return 0
        if loopback_port_in_use(cfg):
            message_box(
                f"El puerto {cfg.port} ya esta siendo usado por otro programa.\n\n"
                "Cierra ese programa o cambia el puerto en config.ini y vuelve a intentarlo.",
                style=MB_ICONERROR,
            )
            log.error("Puerto %s ocupado por un servicio que no es AdministradorLAN.", cfg.port)
            return 1

        ensure_npcap()

        try:
            server, thread = start_server(cfg)
        except sqlite3.DatabaseError as exc:
            from db.backup import base_rota
            if not base_rota(exc, cfg.db_path):
                raise
            log.error("La base de datos esta danada: %s", exc)
            if not ofrecer_recuperacion(cfg):
                return 1
            server, thread = start_server(cfg)
        # Cerrar la consola o la sesion de Windows tambien debe devolver la red.
        install_console_close_handler(lambda: shutdown_server(server, thread, timeout=4.0))
        exe = startup.ejecutable()
        if exe is not None:         # sin .exe (desarrollo) no hay nada que volver a abrir
            server.config.app.state.relevo = Relevo(server, thread, exe)
        if wait_until_ready(cfg):
            log.info("Servidor listo%s.", "; abriendo navegador" if con_navegador else "")
            if con_navegador:
                webbrowser.open(dashboard_url(cfg))
        else:
            shutdown_server(server, thread, timeout=5.0)
            message_box(
                "El servidor no respondio a tiempo. Revisa logs\\launcher.log y logs\\app.log "
                "junto al ejecutable.",
                style=MB_ICONWARNING,
            )
            return 1

        run_tray(cfg, server, thread)
        return 0
    except Exception as exc:
        from db.backup import VueltaAMedias
        if isinstance(exc, VueltaAMedias):
            message_box(str(exc), style=MB_ICONWARNING)
            return 1
        try:
            from api.config import ConfigError
            es_config = isinstance(exc, ConfigError)
        except Exception:  # pragma: no cover - el propio import fallo
            es_config = False
        if es_config:
            # config.ini mal escrito: no es un fallo del programa y el mensaje ya
            # dice que clave y que valor. Sin traza en el registro.
            log.error("Configuracion no valida: %s", exc)
            message_box(f"Error de configuración en config.ini:\n\n{exc}\n\n"
                        "Corrígelo y vuelve a abrir el programa.",
                        style=MB_ICONERROR)
            return 1
        log.exception("Error fatal en el launcher")
        message_box(f"Error inesperado al iniciar:\n\n{exc}\n\n"
                    "Revisa logs\\launcher.log junto al ejecutable.",
                    style=MB_ICONERROR)
        return 1
    finally:
        # Pase lo que pase (salida normal, excepcion o cierre abrupto atendido),
        # ningun dispositivo puede quedar bloqueado tras cerrar la aplicacion.
        emergency_restore()


if __name__ == "__main__":
    raise SystemExit(main())
