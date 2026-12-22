"""Abrir la aplicacion al iniciar sesion en Windows.

Usa una TAREA PROGRAMADA y no la carpeta Inicio: la app pide permisos de
administrador, y una tarea "con los privilegios mas altos" es la unica via que
arranca elevada sin preguntar cada vez. Solo la crea o la quita el usuario
desde el panel; aqui nada se programa solo.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional
from xml.sax.saxutils import escape

TAREA = "Administrador de Conexiones LAN"

# Con XML y no con /SC ONLOGON: los valores por defecto de Windows cierran la tarea a
# las 72 horas y ni la arrancan ni la mantienen con bateria, sin decir nada.
_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Abre el Administrador de Conexiones LAN al iniciar sesión.</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{usuario}</UserId><Delay>PT30S</Delay></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{usuario}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>{exe}</Command></Exec></Actions>
</Task>
"""


def _texto(datos: bytes, oem: str = "oem") -> str:
    """schtasks escribe en la pagina de codigos de la consola (850 aqui), no en la de
    Windows: leida como la otra, una ruta con tilde parecia la de otra copia."""
    if datos[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return datos.decode("utf-16", "replace")
    return datos.decode(oem, "replace")


def _ejecutar(args: list[str]) -> tuple[int, str]:
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    r = subprocess.run(args, capture_output=True, timeout=20, **extra)
    return r.returncode, _texto(r.stdout or b"") + _texto(r.stderr or b"")


def definicion(exe: str) -> str:
    usuario = "\\".join(p for p in (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME")) if p)
    return _XML.format(usuario=escape(usuario), exe=escape(exe))


def ejecutable() -> Optional[str]:
    """El .exe de la app; None si corre desde el codigo (no hay nada que arrancar)."""
    return str(Path(sys.executable).resolve()) if getattr(sys, "frozen", False) else None


def estado(correr: Callable[[list[str]], tuple[int, str]] = _ejecutar) -> dict:
    exe = ejecutable()
    if exe is None:
        return {"supported": False, "enabled": False, "stale": False,
                "detail": "Solo disponible en la aplicación instalada (.exe)."}
    codigo, salida = correr(["schtasks", "/Query", "/TN", TAREA, "/XML"])
    if codigo != 0:
        return {"supported": True, "enabled": False, "stale": False, "detail": ""}
    apunta = escape(exe).lower() in salida.lower()
    return {"supported": True, "enabled": True, "stale": not apunta,
            "detail": "" if apunta else "El arranque automático apunta a otra copia de la aplicación: "
                                        "vuelve a activarlo para corregirlo."}


def activar(correr: Callable[[list[str]], tuple[int, str]] = _ejecutar) -> dict:
    exe = ejecutable()
    if exe is None:
        raise ValueError("Solo disponible en la aplicación instalada (.exe).")
    descriptor, ruta = tempfile.mkstemp(suffix=".xml", prefix="lanmanager-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-16") as f:
            f.write(definicion(exe))
        codigo, salida = correr(["schtasks", "/Create", "/F", "/TN", TAREA, "/XML", ruta])
    finally:
        os.unlink(ruta)
    if codigo != 0:
        raise OSError("Windows no dejó crear el arranque automático. Abre la aplicación como "
                      f"administrador e inténtalo otra vez. ({salida.strip()[:160]})")
    return estado(correr)


def desactivar(correr: Callable[[list[str]], tuple[int, str]] = _ejecutar) -> dict:
    if ejecutable() is not None and estado(correr)["enabled"]:
        codigo, salida = correr(["schtasks", "/Delete", "/F", "/TN", TAREA])
        if codigo != 0:
            raise OSError("Windows no dejó quitar el arranque automático. Abre la aplicación como "
                          f"administrador e inténtalo otra vez. ({salida.strip()[:160]})")
    return estado(correr)
