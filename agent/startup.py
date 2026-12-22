"""Abrir la aplicacion al iniciar sesion en Windows.

Usa una TAREA PROGRAMADA y no la carpeta Inicio: la app pide permisos de
administrador, y una tarea "con los privilegios mas altos" es la unica via que
arranca elevada sin preguntar cada vez. Solo la crea o la quita el usuario
desde el panel; aqui nada se programa solo.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional
from xml.sax.saxutils import escape

TAREA = "Administrador de Conexiones LAN"


def _ejecutar(args: list[str]) -> tuple[int, str]:
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=20, **extra)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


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
    codigo, salida = correr(["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/RL", "HIGHEST",
                             "/DELAY", "0000:30", "/TN", TAREA, "/TR", f'"{exe}"'])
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
