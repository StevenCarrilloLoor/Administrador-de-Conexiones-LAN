"""El código tiene que servir en Python 3.11, que es la versión más vieja que se prueba en GitHub.

Desde la 3.12, dentro de las llaves de una f-string se puede repetir la misma comilla, partir la línea o poner una barra
invertida. En 3.11 eso es un error de sintaxis y la aplicación entera deja de abrir. Con un Python más nuevo no se nota al
escribirlo, así que se busca aquí.
"""
from __future__ import annotations

import subprocess
import sys
import tokenize
from io import StringIO
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="con 3.11 ya lo dice el propio Python al abrir el archivo")


def solo_desde_312(texto: str) -> list[int]:
    """Las líneas con una f-string que 3.11 no sabe leer."""
    malas, abiertas = [], []
    for t in tokenize.generate_tokens(StringIO(texto).readline):
        nombre = tokenize.tok_name[t.type]
        if nombre in ("STRING", "FSTRING_START") and abiertas:
            comilla = t.string.lstrip("rRbBuUfF")
            if any(fuera in comilla for fuera in abiertas):     # repite la comilla de fuera: ahí se corta
                malas.append(t.start[0])
            if nombre == "STRING" and "\\" in t.string:
                malas.append(t.start[0])
        if nombre == "FSTRING_START":
            comilla = t.string.lstrip("rRbBuUfF")
            abiertas.append(comilla)
        elif nombre == "FSTRING_END":
            abiertas.pop()
        elif nombre in ("NL", "COMMENT") and abiertas and len(abiertas[-1]) == 1:
            malas.append(t.start[0])
    return sorted(set(malas))


@pytest.mark.parametrize("codigo, mala", [
    ("x = f'{a['b']}'", True), ('x = f"{a[\'b\']}"', False), ("x = f'{a[\"b\"]}'", False), ("x = f'{f'{a}'}'", True),
    ("x = f'{\"\\n\".join(a)}'", True), ('x = f"""{a["b"]}"""', False), ("x = f'{a\n}'", True), ("x = '\\n' + f'{a}'", False),
    ("x = f'{a}\\n'", False)])
def test_la_busqueda_distingue_lo_que_311_no_lee(codigo, mala):
    assert bool(solo_desde_312(codigo + "\n")) is mala


def test_ningun_archivo_usa_lo_que_311_no_lee():
    archivos = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.py", "*.spec"], cwd=RAIZ, capture_output=True,
                              text=True, encoding="utf-8", check=False).stdout.split("\n")
    archivos = [a for a in archivos if a and (RAIZ / a).is_file()] or [str(p.relative_to(RAIZ)) for c in (
        "agent", "api", "db", "tests", "tools") for p in (RAIZ / c).rglob("*.py")]
    assert len(archivos) > 100, "se están mirando los archivos de verdad"
    malas = [f"{a}:{n}" for a in archivos for n in solo_desde_312((RAIZ / a).read_text(encoding="utf-8-sig"))]
    assert malas == []
