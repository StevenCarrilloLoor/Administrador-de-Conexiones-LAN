"""Comprueba que un .exe recién compilado lleva el panel y los módulos del repo.

Uso (desde la raíz del proyecto, tras build.bat):
    .venv\\Scripts\\python.exe tools\\verify_bundle.py dist\\AdministradorLAN.exe [modulo ...]

- Cada archivo de dashboard/ (salvo vendor/) debe ir dentro del exe y ser byte a
  byte el del repositorio: un exe con el panel viejo hace que el dueño pruebe lo
  que no es.
- Cada módulo pedido (p. ej. agent.identity_explain) debe estar en el PYZ.
Sale con 0 si todo cuadra; si no, dice qué falta y sale con 1. No ejecuta el exe.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

RAIZ = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    exe = Path(argv[0])
    modulos = argv[1:]
    archivo = CArchiveReader(str(exe))
    nombres = {nombre.replace("\\", "/"): nombre for nombre in archivo.toc}
    fallos = []

    panel = sorted(p for p in (RAIZ / "dashboard").rglob("*")
                   if p.is_file() and "vendor" not in p.relative_to(RAIZ / "dashboard").parts)
    for ruta in panel:
        clave = ruta.relative_to(RAIZ).as_posix()
        if clave not in nombres:
            fallos.append(f"falta en el exe: {clave}")
            continue
        if archivo.extract(nombres[clave]) != ruta.read_bytes():
            fallos.append(f"distinto del repo: {clave}")

    pyz = next((n for n in archivo.toc if n.upper().startswith("PYZ")), None)
    if modulos:
        if pyz is None:
            fallos.append("el exe no tiene PYZ")
        else:
            contenido = set(archivo.open_embedded_archive(pyz).toc)
            fallos += [f"modulo ausente del PYZ: {m}" for m in modulos if m not in contenido]

    print(f"{exe.name}: {len(panel)} archivos del panel comprobados, {len(modulos)} modulos")
    for fallo in fallos:
        print("  FALLO", fallo)
    print("RESULTADO:", "OK" if not fallos else "ERROR")
    return 0 if not fallos else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
