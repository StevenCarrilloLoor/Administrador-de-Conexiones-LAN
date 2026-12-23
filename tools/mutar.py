"""Mutacion dirigida: romper a proposito lo que preocupa y ver si alguna prueba lo caza.

    .venv\\Scripts\\python.exe tools\\mutar.py lista.py

`lista.py` define LISTA = [(que se rompe, archivo, texto, texto roto, "tests/test_a.py tests/test_b.py")].
Cada mutante corre en su copia del arbol: el codigo de verdad no se toca. El que
SOBREVIVE pide una prueba que lo mate; «NO ENCAJA» es que el texto ya no esta.
Antes corre esas mismas pruebas sin romper nada: una que ya falle «mataria» a todos.
"""
from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pruebas import RAIZ, foto  # noqa: E402


def main() -> int:
    taller = RAIZ / "_local" / f"mutantes-{os.getpid()}"

    def uno(caso) -> tuple[str, str]:
        i, (que, archivo, texto, roto, pruebas) = caso
        arbol = taller / str(i)
        foto(arbol)
        codigo = (arbol / archivo).read_text(encoding="utf-8")
        if texto not in codigo:
            return "NO ENCAJA", que
        if texto != roto:
            (arbol / archivo).write_text(codigo.replace(texto, roto, 1), encoding="utf-8", newline="")
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--basetemp",
                                str(arbol / "tmp"), *pruebas.split()], cwd=arbol, capture_output=True, timeout=90,
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        except subprocess.TimeoutExpired:
            return "muerto (no termina)", que
        return {0: "SOBREVIVE", 1: "muerto"}.get(r.returncode, f"RARO ({r.returncode})"), que

    sys.stdout.reconfigure(encoding="utf-8")
    lista = runpy.run_path(sys.argv[1])["LISTA"]
    _, archivo, texto, _, _ = lista[0]
    controles = [(f"control: {p}", archivo, texto, texto, p) for p in dict.fromkeys(caso[4] for caso in lista)]
    with ThreadPoolExecutor(6) as grupo:
        salidas = list(grupo.map(uno, enumerate([*controles, *lista])))
    rotos = [que for resultado, que in salidas[:len(controles)] if resultado != "SOBREVIVE"]
    salidas = salidas[len(controles):]
    if rotos:
        print("Sin romper nada ya fallan, asi que esto no vale:", *rotos, sep="\n  ")
    for resultado, que in salidas:
        print(f"{resultado:20} {que}")
    shutil.rmtree(taller, ignore_errors=True)
    return 0 if not rotos and all(r.startswith("muerto") for r, _ in salidas) else 1


if __name__ == "__main__":
    sys.exit(main())
