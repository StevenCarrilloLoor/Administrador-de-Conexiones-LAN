"""La suite entera en un minuto y pico: la reparte entre varios procesos.

    .venv\\Scripts\\python.exe tools\\pruebas.py [procesos=8] [--zona UTC0] [--solo puertos seguridad]

`--solo` corre los archivos cuyo nombre o texto lleve alguna de esas palabras.

Corre sobre una FOTO del arbol (lo que git ve, este o no guardado), asi que se
puede seguir editando mientras. La foto va a _local, que Defender no mira: en
%TEMP% tarda varias veces mas. Lo que falle se repite aparte y sin carga, y se
dice: una prueba que solo falla con el PC cargado no es lo mismo que un error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CORTE = 420                         # una parte que pase de esto se da por colgada


def foto(destino: Path) -> None:
    lista = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=RAIZ, capture_output=True,
                           check=True).stdout.decode()
    for nombre in filter(None, lista.split("\0")):
        if (RAIZ / nombre).is_file():
            (destino / nombre).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(RAIZ / nombre, destino / nombre)


def repartir(archivos: list[Path], partes: int, tiempos: dict) -> list[list[str]]:
    """Los mas lentos primero, cada uno a la parte que menos lleva."""
    def peso(f: Path) -> float:
        return tiempos.get(f.name, f.stat().st_size / 1500) + 0.5
    cubos: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(partes)]
    for f in sorted(archivos, key=peso, reverse=True):
        i = min(range(partes), key=lambda n: cubos[n][0])
        cubos[i] = (cubos[i][0] + peso(f), [*cubos[i][1], f"tests/{f.name}"])
    return [c[1] for c in cubos if c[1]]


def main() -> int:
    que_correr = argparse.ArgumentParser()
    que_correr.add_argument("procesos", nargs="?", type=int, default=8)
    que_correr.add_argument("--zona")
    que_correr.add_argument("--solo", nargs="+", default=[])
    pedido = que_correr.parse_args()
    entorno = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **({"TZ": pedido.zona} if pedido.zona else {})}
    taller = RAIZ / "_local" / "pruebas"
    aqui = taller / str(os.getpid())
    arbol = aqui / "foto"
    foto(arbol)
    guardado = taller / "tiempos.json"
    tiempos = json.loads(guardado.read_text()) if guardado.exists() else {}

    def lanzar(nombre: str, que: list[str]):
        registro = open(aqui / f"{nombre}.log", "w", encoding="utf-8")
        return subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--durations=0",
                                 "--basetemp", str(aqui / f"tmp-{nombre}"), *que],
                                cwd=arbol, env=entorno, stdout=registro, stderr=subprocess.STDOUT), registro

    def leer(registro) -> str:
        registro.close()
        return Path(registro.name).read_text(encoding="utf-8", errors="replace")

    archivos = [f for f in sorted((arbol / "tests").glob("test_*.py")) if not pedido.solo
                or any(p in f.name or p in f.read_text(encoding="utf-8") for p in pedido.solo)]
    empezo = time.monotonic()
    en_marcha = [lanzar(str(i), que) for i, que in enumerate(repartir(archivos, pedido.procesos, tiempos))]
    bien, fallan, cortadas, nuevos = 0, [], [], {}
    for i, (proceso, registro) in enumerate(en_marcha):
        try:
            proceso.wait(timeout=max(1, CORTE - (time.monotonic() - empezo)))
        except subprocess.TimeoutExpired:       # es hijo nuestro: se cierra con lo que abrio
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proceso.pid)], capture_output=True)
            cortadas.append(i)
        texto = leer(registro)
        for m in re.finditer(r"^([\d.]+)s \w+ +tests[\\/](\w+\.py)", texto, re.M):
            nuevos[m[2]] = nuevos.get(m[2], 0) + float(m[1])
        bien += sum(linea.split("[")[0].count(".") for linea in texto.splitlines()
                    if re.match(r"^[.sFxEX]+ +\[ *\d+%\]", linea))
        fallan += re.findall(r"^(?:FAILED|ERROR) (tests/\S+)", texto, re.M)
        if proceso.returncode and i not in cortadas and not re.search(r"^(FAILED|ERROR) ", texto, re.M):
            cortadas.append(i)
            print(texto[-2000:])
    guardado.write_text(json.dumps({**tiempos, **nuevos}))
    print(f"{len(archivos)} archivos, {bien} pruebas bien, {len(fallan)} fallan, partes sin terminar: {cortadas or 'ninguna'}; "
          f"{time.monotonic() - empezo:.0f} s en {len(en_marcha)} procesos")
    siguen: list[str] = []
    if fallan:
        proceso, registro = lanzar("solas", sorted({f.split("[")[0] for f in fallan}))
        proceso.wait(timeout=CORTE)
        texto = leer(registro)
        siguen = re.findall(r"^(?:FAILED|ERROR) (tests/\S+)", texto, re.M)
        print("Fallaron con las demas:", *fallan, sep="\n  ")
        print("Siguen fallando solas:", *(siguen or ["ninguna"]), sep="\n  ")
        print("\n".join(linea for linea in texto.splitlines() if linea.startswith("E  "))[:6000])
    shutil.rmtree(aqui, ignore_errors=True)
    return 1 if siguen or cortadas or not bien else 0


if __name__ == "__main__":
    sys.exit(main())
