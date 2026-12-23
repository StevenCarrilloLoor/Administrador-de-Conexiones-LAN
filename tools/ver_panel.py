"""Enciende el panel sobre una copia, lo captura y lo mide en Edge sin ventana, y lo apaga.

    python tools/ver_panel.py --db <copia.db> --ver "#internet" --salida <carpeta>
        [--anchos 375,768,1280,2560] [--temas claro,oscuro] [--alto 900] [--espera 1500]
        [--internet proveedor] [--enlinea 14] [--respuestas estados.json] [--pasos pasos.json]
        [--recorte "<selector css>"]      en vez de toda la página, solo ese trozo a doble tamaño

`--respuestas` es una lista de lo que admite POST /muestra/respuesta (ver servir_muestra.py): sirve
para enseñar un estado que la copia no tiene. Los pasos son los de web.mjs.

Escribe capturas, medidas.json y resumen.txt en la salida y repite aquí el resumen. Usa la
herramienta de la skill revision-de-interfaces (Node y Edge); en otra ruta, --web o WEB_MJS.
Sale con 0 si capturó, aunque haya incidencias: leerlas es cosa de quien mira.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
WEB = Path.home() / ".claude" / "skills" / "revision-de-interfaces" / "herramientas" / "web.mjs"


def pedir(url: str, cuerpo=None):
    datos = None if cuerpo is None else json.dumps(cuerpo).encode()
    pet = urllib.request.Request(url, data=datos, method="GET" if cuerpo is None else "POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(pet, timeout=10) as r:
        return r.read()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--ver", default="#resumen")
    ap.add_argument("--salida", required=True)
    ap.add_argument("--anchos", default="375,768,1280,2560")
    ap.add_argument("--temas", default="claro,oscuro")
    ap.add_argument("--alto", default="900")
    ap.add_argument("--espera", default="1500")
    ap.add_argument("--internet", default="ok")
    ap.add_argument("--enlinea", default="14")
    ap.add_argument("--respuestas")
    ap.add_argument("--pasos")
    ap.add_argument("--recorte")
    ap.add_argument("--web", default=os.environ.get("WEB_MJS", str(WEB)))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")   # la consola de Windows llega en cp1252
    node = shutil.which("node")
    if not node or not Path(a.web).is_file():
        ap.error("hacen falta Node y web.mjs (skill revision-de-interfaces); se indica con --web")
    if a.ver[:1] not in "#?":
        a.ver = f"#{a.ver}"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    base = f"http://localhost:{puerto}"
    # Cada vez, una copia de la copia: capturar no puede ir cambiando lo que se captura después.
    with tempfile.TemporaryDirectory(prefix="ver-panel-", ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "lanmanager.db"
        for cola in ("", "-wal", "-shm"):
            if Path(a.db + cola).is_file():
                shutil.copyfile(a.db + cola, str(db) + cola)
        servidor = subprocess.Popen([sys.executable, str(RAIZ / "tools" / "servir_muestra.py"), "--db", str(db), "--puerto", str(puerto)],
                                    cwd=RAIZ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(120):
                if servidor.poll() is not None:
                    print("El servidor de muestra no arrancó: ejecútalo a mano para ver por qué.", file=sys.stderr)
                    return 2
                try:
                    pedir(f"{base}/api/status")
                    break
                except OSError:
                    time.sleep(0.5)
            pedir(f"{base}/muestra/enlinea/{a.enlinea}", {})
            pedir(f"{base}/muestra/internet/{a.internet}", {})
            pedir(f"{base}/api/internet/check", {})
            # Herramienta de desarrollo: las rutas y opciones las escribe quien la lanza en su propia PC.
            for r in json.loads(Path(a.respuestas).read_text(encoding="utf-8")) if a.respuestas else []:  # NOSONAR(S8707)
                pedir(f"{base}/muestra/respuesta", r)
            orden = [node, a.web, "recorte" if a.recorte else "medir", f"{base}/{a.ver}", "--salida", a.salida, "--espera", a.espera, "--alto", a.alto]
            if a.recorte:
                orden += ["--selector", a.recorte, "--ancho", a.anchos.split(",")[0], "--tema", a.temas.split(",")[0]]
            else:
                orden += ["--anchos", a.anchos, "--temas", a.temas]
            if a.pasos:
                orden += ["--pasos", a.pasos]
            r = subprocess.run(orden, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)  # NOSONAR(S8705)
            resumen = Path(a.salida) / "resumen.txt"
            print(resumen.read_text(encoding="utf-8") if resumen.is_file() else r.stdout)  # NOSONAR(S8707)
            if r.returncode:
                print(r.stderr, file=sys.stderr)
            return r.returncode
        finally:
            servidor.terminate()
            servidor.wait(20)


if __name__ == "__main__":
    sys.exit(main())
