"""Punto de entrada del Administrador de Conexiones LAN.

Arranca el servidor FastAPI (API + WebSocket + dashboard) con Uvicorn.

Uso:
    python main.py                     # usa config.ini / valores por defecto
    python main.py --host 0.0.0.0      # exponer en la LAN (usar autenticacion)
    python main.py --port 9000
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

# Asegurar que la raiz del proyecto este en sys.path (agent/, api/, db/)
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


_CONSOLE_HANDLER = None


def _install_console_close_handler() -> None:
    """Restaura los bloqueos ARP si se cierra la ventana de la consola.

    Cerrar `run_server.bat` con la X envia CTRL_CLOSE_EVENT y Windows mata el
    proceso sin ejecutar los manejadores `atexit`: sin esto, un dispositivo
    bloqueado se quedaria sin internet. [cierre seguro]
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        from agent.arp_cutter import restore_all_sessions
        from agent.routed_presence import remove_all_routes

        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _handler(event):  # CTRL_C=0 BREAK=1 CLOSE=2 LOGOFF=5 SHUTDOWN=6
            if event in (0, 1, 2, 5, 6):
                # Los dos efectos que sobreviven al proceso: bloqueos ARP y rutas
                # temporales. Cada uno en su try para que el fallo de uno no
                # impida deshacer el otro.
                try:
                    restore_all_sessions()
                except Exception:
                    pass
                try:
                    remove_all_routes()
                except Exception:
                    pass
            return False

        global _CONSOLE_HANDLER
        _CONSOLE_HANDLER = handler_type(_handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_CONSOLE_HANDLER, True)
    except Exception:
        pass


def _say(text: str) -> None:
    """Imprime sin que la codificacion de la consola pueda tumbar el aviso.

    Un mensaje de error cita el valor recibido tal cual; si la salida esta
    redirigida a un archivo con una codificacion que no admite algun caracter,
    `print` lanzaria UnicodeEncodeError y el aviso se perderia tras una traza.
    """
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "backslashreplace").decode("ascii"))


def _config_error(exc: Exception) -> int:
    """Explica un fallo de configuracion en dos lineas y devuelve el codigo 2."""
    _say("ERROR de configuracion: revisa config.ini (o las variables de entorno LANMGR_*).")
    _say(f"  Detalle: {exc}")
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Administrador de Conexiones LAN")
    parser.add_argument("--host", help="direccion de escucha (override)")
    parser.add_argument("--port", type=int, help="puerto (override)")
    args = parser.parse_args()

    if args.host:
        os.environ["LANMGR_HOST"] = args.host
    if args.port:
        os.environ["LANMGR_PORT"] = str(args.port)

    import uvicorn

    from agent.platform_checks import check_capabilities
    from api.config import Config, ConfigError, url_host

    try:
        cfg = Config.load()
    except ValueError as exc:
        # Un config.ini mal escrito no debe reventar con un traceback.
        return _config_error(exc)
    caps = check_capabilities()
    _install_console_close_handler()

    # 0.0.0.0 no es direccionable por el navegador: mostrar localhost. [M11]
    # Una IPv6 concreta va entre corchetes: "http://::1:puerto/" no es una URL.
    shown_host = ("localhost" if cfg.host in ("0.0.0.0", "::", "")
                  else url_host(cfg.host))
    print("=" * 70)
    print("  Administrador de Conexiones LAN - analisis avanzado")
    print("=" * 70)
    print(f"  Dashboard:  http://{shown_host}:{cfg.port}/")
    print(f"  API:        http://{shown_host}:{cfg.port}/api/status")
    print(f"  Admin: {'SI' if caps.is_admin else 'NO'}   Npcap: {'SI' if caps.npcap else 'NO'}"
          f"   Puede escanear: {'SI' if caps.can_scan else 'NO'}")
    if not caps.can_scan:
        print("  ! Requisitos incompletos — el escaneo no arrancara hasta corregirlos:")
        for m in caps.messages:
            print(f"    - {m}")
    if cfg.exposed_on_lan and not cfg.auth_required:
        print("  ! Expuesto en la LAN SIN autenticacion. Activa auth_required antes de usarlo asi.")
    elif cfg.exposed_on_lan:
        print("  Acceso desde la LAN protegido por autenticacion.")
    print("=" * 70)

    # Construye la app una sola vez (sin efectos secundarios al importar el modulo).
    from api.app import create_app
    from db.backup import VueltaAMedias
    try:
        app = create_app(cfg)
    except ConfigError as exc:
        # Lo que create_app rechace de la configuracion se explica igual que lo
        # que rechaza Config.load. Solo ConfigError: un ValueError ajeno (un
        # archivo de datos danado, un defecto del programa) sigue saliendo con su
        # traza completa en vez de presentarse como "revisa config.ini".
        return _config_error(exc)
    except VueltaAMedias as exc:
        _say(f"ERROR al iniciar: {exc}")
        return 2
    except (sqlite3.Error, OSError) as exc:
        # La base o la carpeta de registros no se pueden abrir (ruta sin
        # permisos, disco lleno, archivo dañado): se dice cual es y donde esta.
        _say("ERROR al iniciar: no se pudo abrir la base de datos o la carpeta de registros.")
        _say(f"  Base de datos: {cfg.db_path}")
        _say(f"  Registros:     {cfg.log_dir}")
        _say(f"  Detalle: {type(exc).__name__}: {exc}")
        return 2
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
