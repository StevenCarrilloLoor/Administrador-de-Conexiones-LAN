"""Rehace data/oui.csv con las tres listas oficiales de la IEEE.

    .venv\\Scripts\\python.exe tools\\actualizar_fabricantes.py <carpeta>

`<carpeta>` tiene los tres CSV tal como los publica la IEEE (la herramienta no se
conecta a nada; la orden para bajarlos esta en AGENTS.md):

    mal.csv  https://standards-oui.ieee.org/oui/oui.csv      bloques de 24 bits
    mam.csv  https://standards-oui.ieee.org/oui28/mam.csv    de 28 bits
    mas.csv  https://standards-oui.ieee.org/oui36/oui36.csv  de 36 bits

Solo se guarda prefijo y nombre. Si algo no cuadra (una pagina de error en vez del
CSV, una lista cortada) se para sin tocar la que hay.
"""
from __future__ import annotations

import csv
import io
import os
import re
import sys
import unicodedata
from pathlib import Path

LISTAS = {"mal.csv": ("MA-L", 6), "mam.csv": ("MA-M", 7), "mas.csv": ("MA-S", 9)}
DESTINO = Path(__file__).resolve().parents[1] / "data" / "oui.csv"


class ListaNoValida(ValueError):
    """El archivo no es la lista que se esperaba."""


def leer_actual(ruta: Path) -> dict[str, str]:
    if not ruta.exists():
        return {}
    with open(ruta, encoding="utf-8", newline="") as f:
        filas = csv.reader(f)
        next(filas, None)
        return {f_[0]: f_[1] for f_ in filas if len(f_) >= 2}


def _nombre(texto: str) -> str:
    # "CO.，LTD" y "（HongKong）" vienen con signos de ancho doble.
    return " ".join(unicodedata.normalize("NFKC", texto).split())


def leer_oficial(carpeta: Path, actual: dict[str, str]) -> dict[str, str]:
    tabla: dict[str, str] = {}
    for archivo, (registro, largo) in LISTAS.items():
        texto = (carpeta / archivo).read_text(encoding="utf-8")
        filas = csv.DictReader(io.StringIO(texto))
        if not {"Registry", "Assignment", "Organization Name"} <= set(filas.fieldnames or ()):
            raise ListaNoValida(f"{archivo} no es la lista de la IEEE (¿una página de error?)")
        for fila in filas:
            prefijo, nombre = (fila["Assignment"] or "").strip().upper(), _nombre(fila["Organization Name"] or "")
            if fila["Registry"] != registro or not re.fullmatch(rf"[0-9A-F]{{{largo}}}", prefijo):
                raise ListaNoValida(f"{archivo}: fila que no se entiende: {fila!r}")
            # «Private»: el dueño pidio no publicarse. No es un fabricante.
            if not nombre or nombre.casefold() == "private":
                continue
            # La IEEE repite algun prefijo con dos dueños: se conserva el que ya estaba.
            if prefijo not in tabla or actual.get(prefijo) == nombre:
                tabla[prefijo] = nombre
    return tabla


def comprobar(actual: dict[str, str], nueva: dict[str, str]) -> None:
    """La lista solo crece: si mengua, la descarga se corto."""
    for registro, largo in LISTAS.values():
        antes, ahora = (sum(len(p) == largo for p in t) for t in (actual, nueva))
        if not ahora or ahora < antes * 0.98:
            raise ListaNoValida(f"{registro}: {ahora} prefijos y antes había {antes}. ¿Descarga a medias?")


def main(argumentos: list[str], destino: Path = DESTINO) -> int:
    if len(argumentos) != 1:
        print(__doc__)
        return 2
    actual = leer_actual(destino)
    try:
        nueva = leer_oficial(Path(argumentos[0]), actual)
        comprobar(actual, nueva)
    except (ListaNoValida, OSError, UnicodeDecodeError) as exc:
        print(f"No se ha cambiado nada: {exc}")
        return 1
    tmp = destino.with_name(destino.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        escribir = csv.writer(f, lineterminator="\n")
        escribir.writerow(("oui", "vendor"))
        escribir.writerows(sorted(nueva.items()))
    os.replace(tmp, destino)
    print(f"{len(nueva)} prefijos ({len(nueva.keys() - actual.keys())} nuevos, "
          f"{sum(actual[p] != nueva[p] for p in actual.keys() & nueva.keys())} con otro nombre, "
          f"{len(actual.keys() - nueva.keys())} retirados)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
