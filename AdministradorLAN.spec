# -*- mode: python ; coding: utf-8 -*-
"""Spec de PyInstaller para AdministradorLAN.

Genera un unico ejecutable onefile con FastAPI + dashboard + base OUI embebidos.

Dos variantes segun la variable de entorno ACL_BUILD_TEST:
  * (sin definir)  -> AdministradorLAN.exe      : windowed + requireAdministrator (entrega real)
  * ACL_BUILD_TEST -> AdministradorLAN-test.exe : windowed + sin elevacion (para verificacion)
"""
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

TEST = bool(os.environ.get("ACL_BUILD_TEST"))
# Permite producir una variante paralela cuando Windows mantiene bloqueado un
# ejecutable elevado que sigue abierto. El build normal no define esta variable.
OUTPUT_NAME = os.environ.get("ACL_BUILD_NAME") or (
    "AdministradorLAN-test" if TEST else "AdministradorLAN"
)

datas = [
    ("dashboard", "dashboard"),
    ("data/oui.csv", "data"),
    ("db/schema.sql", "db"),
]
binaries = []
hiddenimports = []

# Paquetes que cargan submodulos/datos dinamicamente.
#  - bcrypt: extension nativa (_bcrypt) para el hashing de contraseñas (Fase 3).
#  - requests/certifi: cliente HTTP + bundle de CA para notificaciones (Telegram/
#    ntfy) y el test de velocidad por HTTPS (Fase 3).
for pkg in ("uvicorn", "scapy", "apscheduler", "tzdata", "pystray", "fastapi",
            "starlette", "bcrypt", "requests", "certifi"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += collect_submodules("uvicorn")
# Modulos propios cargados con importlib (PyInstaller no ve el import por texto):
# sin esta linea, "probablemente el mismo equipo" desaparece del .exe sin error.
hiddenimports += ["agent.identity_links"]
hiddenimports += [
    "anyio", "h11", "click", "websockets", "httptools", "pydantic",
    "pydantic_core", "PIL.Image", "PIL.ImageDraw",
]

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=OUTPUT_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    # Ambas variantes son windowed (console=False) para que la de prueba reproduzca
    # fielmente el path del .exe real (sys.stdout/stderr = None). La diferencia es solo
    # la elevacion: la de prueba NO pide UAC, para poder verificarla sin intervencion.
    console=False,
    disable_windowed_traceback=False,
    uac_admin=(not TEST),
    icon="build_assets/app.ico",
)
