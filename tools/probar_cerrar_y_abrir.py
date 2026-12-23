"""Prueba «Cerrar y abrir ahora» con el ejecutable de verdad, sin red ni navegador.

    .venv\\Scripts\\python.exe tools\\probar_cerrar_y_abrir.py --db <copia.db> [--exe dist\\AdministradorLAN-test.exe]

Las pruebas de tests/test_cerrar_y_abrir.py no ven lo que solo pasa en el .exe: la carpeta
temporal de PyInstaller, el proceso doble del arranque y que Windows deje abrir la nueva.
Copia el .exe y la base en una carpeta propia, apaga en esa copia todo lo que sale a la red
(búsquedas, vigilancia de internet, reglas), pulsa POST /api/restart dos veces seguidas y mira en
Windows que el proceso viejo termina, que vuelve otro en la misma dirección, que no queda la
carpeta temporal del viejo y que no se abre otra pestaña. Sale con 0 si todo eso se cumple.

Usa el ejecutable de prueba (sin elevación): el de entrega pide permiso de administrador. Solo
cierra los procesos que nacieron aquí, por su número y su ruta. No acepta la base en uso.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
APAGADAS = ("internet_monitor", "passive_dhcp", "router_traffic", "speedtest_auto", "port_review_auto",
            "daily_digest", "notify_people")


def esperar(que, segundos: float, cada: float = 0.25):
    """Lo que devuelva `que` en cuanto sea verdad; None si no llega a tiempo."""
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        try:
            valor = que()
        except OSError:         # todavía no contesta
            valor = None
        if valor:
            return valor
        time.sleep(cada)
    return None


class Prueba:
    def __init__(self, exe: Path, base: Path, puerto: int, carpeta: Path):
        self.url, self.carpeta, self.exe = f"http://127.0.0.1:{puerto}", carpeta, carpeta / exe.name
        shutil.copy2(exe, self.exe)
        self.db = carpeta / "copia.db"
        for cola in ("", "-wal", "-shm"):
            if Path(f"{base}{cola}").is_file():
                shutil.copyfile(f"{base}{cola}", f"{self.db}{cola}")
        self._apagar_la_red()
        self.temporal, self.pestanas = carpeta / "tmp", carpeta / "pestanas.txt"
        self.temporal.mkdir()
        # Hace de navegador: apunta la dirección que le piden abrir y nada más.
        falso = carpeta / "navegador.py"
        falso.write_text("import sys\nopen(sys.argv[1], 'a').write(sys.argv[2] + '\\n')\n", encoding="utf-8")
        python = Path(sys.prefix) / "Scripts" / "pythonw.exe"
        self.entorno = {k: v for k, v in os.environ.items() if not k.startswith("LANMGR_")} | {
            "LANMGR_DB_PATH": str(self.db), "LANMGR_LOG_DIR": str(carpeta / "logs"), "LANMGR_AUTO_SCAN": "false",
            "LANMGR_AUTH_REQUIRED": "false", "LANMGR_HOST": "127.0.0.1", "LANMGR_PORT": str(puerto),
            "TEMP": str(self.temporal), "TMP": str(self.temporal),
            "BROWSER": f'"{python.as_posix()}" "{falso.as_posix()}" "{self.pestanas.as_posix()}" %s'}

    def _apagar_la_red(self) -> None:
        con = sqlite3.connect(self.db)
        try:
            con.execute("UPDATE rules SET active = 0")
            con.executemany("INSERT INTO settings(key, value) VALUES(?, 'false') "
                            "ON CONFLICT(key) DO UPDATE SET value = 'false'", [(f"pref_{p}",) for p in APAGADAS])
            con.commit()
        finally:
            con.close()

    def pedir(self, ruta: str, cuerpo=None) -> dict:
        peticion = urllib.request.Request(self.url + ruta, headers={"Content-Type": "application/json", "Origin": self.url},
                                          data=None if cuerpo is None else json.dumps(cuerpo).encode())
        with urllib.request.urlopen(peticion, timeout=90) as respuesta:
            return json.loads(respuesta.read())

    def procesos(self) -> set[int]:
        """Los de ESTA copia del .exe y ninguno más. Son dos: el que descomprime y la aplicación."""
        orden = (f"Get-CimInstance Win32_Process -Filter \"Name='{self.exe.name}'\" | "
                 "ForEach-Object { \"$($_.ProcessId)|$($_.ExecutablePath)\" }")
        salida = subprocess.run(["powershell", "-NoProfile", "-Command", orden], capture_output=True, text=True).stdout
        filas = (linea.split("|", 1) for linea in salida.splitlines() if "|" in linea)
        return {int(pid) for pid, ruta in filas if Path(ruta.strip()) == self.exe}

    def temporales(self) -> set[str]:
        return {p.name for p in self.temporal.glob("_MEI*")}

    def correr(self) -> list[str]:
        """Lo que salió mal; vacía si nada."""
        mal: list[str] = []
        subprocess.Popen([str(self.exe)], env=self.entorno, cwd=self.carpeta)
        antes = esperar(lambda: self.pedir("/api/status"), 60)
        if not antes:
            return ["no llegó a arrancar"]
        if not antes["can_restart"]:
            return ["no ofrece «Cerrar y abrir ahora»"]
        for vuelta in (1, 2):       # dos: la segunda la hace una aplicación que ya nació de un relevo
            viejos, carpetas, desde = self.procesos(), self.temporales(), time.monotonic()
            self.pedir("/api/restart", {})
            contesto = time.monotonic() - desde
            anterior = antes["run_id"]
            antes = esperar(lambda: next((s for s in [self.pedir("/api/status")] if s["run_id"] != anterior), None), 90)
            if not antes:
                return [*mal, f"vuelta {vuelta}: no volvió"]
            print(f"vuelta {vuelta}: contestó en {contesto:.1f} s y volvió en {time.monotonic() - desde:.1f} s")
            if not esperar(lambda: not viejos & self.procesos(), 20):
                mal.append(f"vuelta {vuelta}: el proceso viejo sigue abierto")
            if not esperar(lambda: not carpetas & self.temporales(), 20):
                mal.append(f"vuelta {vuelta}: quedó la carpeta temporal del viejo")
        time.sleep(1)
        abiertas = self.pestanas.read_text(encoding="utf-8").split() if self.pestanas.exists() else []
        if len(abiertas) != 1:
            mal.append(f"se abrieron {len(abiertas)} pestañas y tenía que ser una")
        return mal

    def cerrar(self) -> None:
        for pid in self.procesos():
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        esperar(lambda: not self.procesos(), 10)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, type=Path, help="una COPIA de la base")
    p.add_argument("--exe", type=Path, default=RAIZ / "dist" / "AdministradorLAN-test.exe")
    p.add_argument("--puerto", type=int, default=8797)
    a = p.parse_args()
    if a.db.resolve().is_relative_to(RAIZ / "dist"):
        p.error("Esa es la base en uso. Copia el archivo (con -wal y -shm) a otra carpeta.")
    with tempfile.TemporaryDirectory(prefix="cerrar-y-abrir-", ignore_cleanup_errors=True) as carpeta:
        prueba = Prueba(a.exe.resolve(), a.db.resolve(), a.puerto, Path(carpeta))
        try:
            mal = prueba.correr()
            registro = prueba.carpeta / "logs" / "launcher.log"
            if mal and registro.exists():
                print(registro.read_text(encoding="utf-8", errors="replace")[-4000:])
        finally:
            prueba.cerrar()
    print("RESULTADO:", "BIEN" if not mal else "MAL: " + "; ".join(mal))
    return 1 if mal else 0


if __name__ == "__main__":
    raise SystemExit(main())
