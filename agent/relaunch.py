"""«Cerrar y abrir ahora»: el relevo entre la aplicacion que se cierra y la que se abre.

La nueva se lanza ANTES de cerrar la vieja y espera su turno sin tocar nada. Asi
nunca se queda la PC sin aplicacion: si Windows no la deja abrir (el .exe se movio,
el antivirus la retiene, faltan permisos), la vieja sigue como estaba y lo dice.

  vieja                                   nueva (AdministradorLAN.exe --relevo=<turno>)
  crea un aviso de Windows y la lanza
                                          abre el aviso y el proceso de la vieja
                                          comprueba config.ini y da el aviso
  contesta al panel, restaura la red,
  quita el icono y termina
                                          la ve terminar y sigue con el arranque normal

`<turno>` es «<pid>-<azar>»: el azar da nombre al aviso, que solo existe mientras la
vieja espera. Una nueva que llega tarde no lo encuentra y se va.

El .exe es de un solo archivo (PyInstaller): sin PYINSTALLER_RESET_ENVIRONMENT, desde
la 6.10 el hijo se toma por un ayudante de la vieja y usa su carpeta temporal, que se
borra al cerrar. Un hijo de un proceso elevado hereda la elevacion: no vuelve a salir
el aviso de permisos de Windows.
"""
from __future__ import annotations

import contextlib
import logging
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger("lanmanager.launcher")

ARGUMENTO = "--relevo="
# La nueva abre el navegador solo si la direccion cambia: si no, la pestaña que hay se recarga sola.
ABRIR_PANEL = "--abrir-panel"
# El .exe se descomprime entero en cada arranque y el antivirus lo mira: en un disco
# lento son muchos segundos. Mientras, la vieja sigue funcionando.
ESPERA_ARRANQUE = 60.0
# De sobra para los 12 s del apagado ordenado y lo que tarde una busqueda en curso.
ESPERA_CIERRE = 120.0


class NoSePudoAbrir(RuntimeError):
    """La nueva no llego a estar lista: la vieja no se cierra."""


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #
_SYNCHRONIZE = 0x00100000
_EVENT_MODIFY_STATE = 0x0002
_WAIT_OBJECT_0 = 0


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    # Sin declararlos, ctypes recorta los manejadores a 32 bits.
    k.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    k.OpenEventW.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.OpenProcess.restype = wintypes.HANDLE
    k.SetEvent.argtypes = (wintypes.HANDLE,)
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.GetDllDirectoryW.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
    k.GetDllDirectoryW.restype = wintypes.DWORD
    k.SetDllDirectoryW.argtypes = (wintypes.LPCWSTR,)
    return k


class Objeto:
    """Un aviso o un proceso de Windows por el que se puede esperar."""

    def __init__(self, k, manejador):
        self._k, self._h = k, manejador

    def esperar(self, segundos: float) -> bool:
        """True si ya ocurrio (el aviso se dio, el proceso termino) antes de `segundos`."""
        return self._k.WaitForSingleObject(self._h, max(0, int(segundos * 1000))) == _WAIT_OBJECT_0

    def dar(self) -> bool:
        return bool(self._k.SetEvent(self._h))

    def cerrar(self) -> None:
        h, self._h = self._h, None
        if h:
            self._k.CloseHandle(h)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cerrar()


def _nombre(turno: str) -> str:
    return "Local\\AdministradorLAN-relevo-" + turno


def crear_aviso(turno: str) -> Objeto:
    k = _kernel32()
    h = k.CreateEventW(None, True, False, _nombre(turno))
    if not h:
        import ctypes
        raise ctypes.WinError(ctypes.get_last_error())
    return Objeto(k, h)


def abrir_aviso(turno: str) -> Optional[Objeto]:
    """El aviso de la vieja, o None si ya no lo espera."""
    k = _kernel32()
    h = k.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, _nombre(turno))
    return Objeto(k, h) if h else None


def abrir_proceso(pid: int) -> Optional[Objeto]:
    k = _kernel32()
    h = k.OpenProcess(_SYNCHRONIZE, False, pid)
    return Objeto(k, h) if h else None


@contextlib.contextmanager
def _sin_carpeta_de_dll():
    """PyInstaller apunta la busqueda de DLL a su carpeta temporal y los hijos lo
    heredan: la nueva podria retener archivos de la vieja, que no se borrarian."""
    if not getattr(sys, "_MEIPASS", None):
        yield
        return
    import ctypes
    k = _kernel32()
    n = k.GetDllDirectoryW(0, None)
    antes = ctypes.create_unicode_buffer(n + 1)
    k.GetDllDirectoryW(n + 1, antes)
    k.SetDllDirectoryW(None)
    try:
        yield
    finally:
        k.SetDllDirectoryW(antes.value or None)     # la vieja puede tener que seguir


# --------------------------------------------------------------------------- #
# La que se cierra
# --------------------------------------------------------------------------- #
def entorno_nuevo() -> dict:
    """El entorno para una aplicacion independiente, y no para un ayudante de esta."""
    entorno = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    propia = getattr(sys, "_MEIPASS", None)
    if propia:
        raiz = os.path.normcase(os.path.abspath(propia))
        entorno["PATH"] = os.pathsep.join(
            p for p in entorno.get("PATH", "").split(os.pathsep)
            if p and not (os.path.normcase(os.path.abspath(p)) + os.sep).startswith(raiz + os.sep))
    return entorno


def lanzar(exe: str, *, espera: float = ESPERA_ARRANQUE, abrir_panel: bool = False) -> None:
    """Lanza `exe` en espera y vuelve cuando avisa de que esta listo para el relevo.
    `abrir_panel`: que abra el navegador al terminar (ver ABRIR_PANEL).

    NoSePudoAbrir si no se puede lanzar, si se cierra sola o si no avisa a tiempo.
    """
    turno = f"{os.getpid()}-{secrets.token_hex(8)}"
    try:
        aviso = crear_aviso(turno)
    except OSError as exc:
        raise NoSePudoAbrir(f"no se pudo preparar el relevo: {exc}") from exc
    with aviso:
        try:
            with _sin_carpeta_de_dll():
                proceso = subprocess.Popen([exe, ARGUMENTO + turno, *([ABRIR_PANEL] if abrir_panel else [])], env=entorno_nuevo(),
                                           cwd=str(Path(exe).parent))
        except OSError as exc:
            raise NoSePudoAbrir(f"Windows no dejó abrir {exe}: {exc}") from exc
        limite = time.monotonic() + espera
        while not aviso.esperar(0.25):
            codigo = proceso.poll()
            if codigo is not None:
                raise NoSePudoAbrir(f"la nueva se cerró nada más abrirse (código {codigo})")
            if time.monotonic() >= limite:
                raise NoSePudoAbrir(f"la nueva no contestó en {espera:.0f} s")


# --------------------------------------------------------------------------- #
# La que se abre
# --------------------------------------------------------------------------- #
def turno_de(argv: list[str]) -> Optional[str]:
    """El turno que trae la linea de ordenes, o None si es un arranque normal."""
    return next((a[len(ARGUMENTO):] for a in argv[1:] if a.startswith(ARGUMENTO)), None)


def esperar_turno(turno: str, *, espera: float = ESPERA_CIERRE) -> bool:
    """Avisa a la vieja de que puede cerrarse y espera a que termine de verdad.

    False si ya no hay relevo que tomar. Si la vieja no termina a tiempo se sigue igual:
    si el puerto continua cogido se vera al arrancar, y es mejor que quedarse sin ninguna.
    El proceso de la vieja se abre ANTES de avisarla: mientras espera, su numero no puede
    ser de otro programa.
    """
    pid = turno.partition("-")[0]
    aviso = abrir_aviso(turno) if pid.isdigit() else None
    if aviso is None:
        return False
    with aviso:
        vieja = abrir_proceso(int(pid))
        if vieja is None:       # sin poder verla terminar, no se le dice que se cierre
            return False
        with vieja:
            aviso.dar()
            if vieja.esperar(espera):
                log.info("La aplicacion anterior ha terminado: se sigue con el arranque.")
            else:
                log.warning("La aplicacion anterior sigue abierta despues de %.0f s: se intenta arrancar.", espera)
    return True
