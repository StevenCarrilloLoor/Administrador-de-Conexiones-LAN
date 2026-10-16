"""El color «fuera de línea» (--off) se distingue de cualquier fondo de la app.

--off pinta marcas con significado: el punto hueco de «fuera de línea» de la
lista de equipos, el punto neutro, el de actividad, las sesiones y las barras
atenuadas de Análisis. WCAG 2.2 (1.4.11) pide 3:1 a esas marcas frente a lo que
tienen al lado. Medido el 2026-10-16 en el navegador real: 2,99:1 en claro sobre
blanco y 2,56:1 en oscuro sobre el carril de las barras (--surface-3).

Se lee de dashboard/styles.css, así que comprueba los tokens de verdad y no una
copia. Pendiente de /design (docs/ENCARGO_DISENO_contraste_fuera_de_linea.md):
la marca xfail es estricta, de modo que, en cuanto el color pase, esta prueba
obliga a quitarla.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).resolve().parents[1] / "dashboard" / "styles.css").read_text(encoding="utf-8")
FONDOS = ("bg", "sidebar", "surface", "surface-2", "surface-3")


def _bloque(inicio: str) -> str:
    i = CSS.index(inicio)
    return CSS[i:CSS.index("}", i)]


TEMAS = {
    "oscuro": _bloque(":root{"),
    "claro (prefers-color-scheme)": _bloque(':root:not([data-theme="dark"]){'),
    "claro (interruptor)": _bloque(':root[data-theme="light"]{'),
}


def _token(bloque: str, nombre: str) -> str:
    encontrado = re.search(r"--" + re.escape(nombre) + r":(#[0-9a-fA-F]{6})\b", bloque)
    assert encontrado, f"falta --{nombre}"
    return encontrado.group(1)


def _luminancia(hexa: str) -> float:
    canales = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lineales = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canales]
    return 0.2126 * lineales[0] + 0.7152 * lineales[1] + 0.0722 * lineales[2]


def contraste(a: str, b: str) -> float:
    x, y = _luminancia(a), _luminancia(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


def test_la_formula_de_contraste_da_los_valores_conocidos():
    """Control de la propia medida: blanco y negro, 21:1; un color consigo, 1:1."""
    assert round(contraste("#ffffff", "#000000"), 2) == 21.0
    assert contraste("#8d96a3", "#8d96a3") == 1.0
    # El valor medido en el navegador para el punto hueco en claro.
    assert round(contraste("#8d96a3", "#ffffff"), 2) == 2.99


@pytest.mark.xfail(strict=True, reason="pendiente de /design: docs/ENCARGO_DISENO_contraste_fuera_de_linea.md")
@pytest.mark.parametrize("tema", list(TEMAS))
def test_fuera_de_linea_se_distingue_de_todos_los_fondos(tema):
    bloque = TEMAS[tema]
    off = _token(bloque, "off")
    malos = {f: round(contraste(off, _token(bloque, f)), 2) for f in FONDOS
             if contraste(off, _token(bloque, f)) < 3.0}
    assert not malos, f"--off {off} no llega a 3:1 en {tema}: {malos}"


@pytest.mark.parametrize("tema", list(TEMAS))
def test_fuera_de_linea_sigue_mas_apagado_que_el_texto_secundario(tema):
    """Que el arreglo no convierta «fuera de línea» en algo más llamativo que el
    texto secundario: --off debe contrastar menos que --muted-2 sobre la superficie."""
    bloque = TEMAS[tema]
    superficie = _token(bloque, "surface")
    assert contraste(_token(bloque, "off"), superficie) < contraste(_token(bloque, "muted-2"), superficie)
