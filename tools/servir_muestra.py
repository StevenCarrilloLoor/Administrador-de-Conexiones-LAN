"""Sirve el panel real sobre una COPIA de la base, sin tocar la red.

    python tools/servir_muestra.py --db <copia.db> [--puerto 8791] [--raiz <carpeta del proyecto>]

Para mirar y probar pantallas: mismas rutas, mismos datos guardados y mismo WebSocket, pero
con las sondas de mentira y toda salida a la red cortada (sin escaneos, pings, ARP, avisos
ni pruebas de velocidad). El «escaneo» devuelve los equipos que la copia vio los últimos en
su red principal. Lo que se quiera ver se elige por HTTP:

    POST /muestra/enlinea/<cuántos>       cuántos equipos contestan (0 = ninguno)
    POST /muestra/internet/<ok|lento|proveedor|router|sin_red|dns|portal>
    POST /muestra/respuesta   {"metodo":"GET","ruta":"/api/security","estado":200,"cuerpo":{…}}
                              desde ahora esa ruta contesta eso (sin mirar ?parámetros), para
                              enseñar un estado que esta copia no tiene; "cuerpo": null lo quita
    POST /muestra/aviso       {"type":"ports","data":{…}}   lo manda por el WebSocket

Nunca se le pasa la base en uso: si la ruta es la de dist\\data o data\\, no arranca.
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ESTADO = {"que": "ok", "enlinea": 14}
FORZADAS: dict[tuple[str, str], tuple[int, object]] = {}


def cortar_la_red() -> None:
    """Solo se puede hablar con esta misma PC."""
    def local(direccion) -> bool:
        return not isinstance(direccion, tuple) or str(direccion[0]) in ("127.0.0.1", "::1", "localhost")

    for nombre in ("connect", "connect_ex", "sendto"):
        original = getattr(socket.socket, nombre)

        def vigilado(self, *args, _original=original):
            if not local(args[-1]):
                raise OSError("servir_muestra: la red está cortada a propósito")
            return _original(self, *args)
        setattr(socket.socket, nombre, vigilado)

    popen = subprocess.Popen.__init__

    def sin_ordenes_de_red(self, args, *a, **k):
        orden = args if isinstance(args, str) else str(args[0])
        if os.path.basename(orden.split()[0]).lower().removesuffix(".exe") in ("ping", "arp", "route", "netsh", "tracert"):
            raise OSError("servir_muestra: la red está cortada a propósito")
        return popen(self, args, *a, **k)
    subprocess.Popen.__init__ = sin_ordenes_de_red


def red_de_la_copia(base: Path):
    """La red con más equipos en la copia: (cidr, prefijo). Se lee sin escribir."""
    import sqlite3
    from collections import Counter
    con = sqlite3.connect(f"file:{base.as_posix()}?mode=ro", uri=True)
    try:
        ips = [r[0] for r in con.execute("SELECT ip FROM devices WHERE ip IS NOT NULL")]
    finally:
        con.close()
    prefijo = Counter(ip.rsplit(".", 1)[0] for ip in ips if ip.count(".") == 3).most_common(1)
    return (prefijo[0][0] if prefijo else "192.168.1") + "."


def escaneo_de_mentira(base: Path, red: str):
    """(subredes, descubrir): la forma de las funciones reales, con lo que ya está guardado."""
    import sqlite3

    from agent import discovery
    from agent.interfaces import ActiveSubnet
    sub = ActiveSubnet(iface="muestra", local_ip=red + "2", cidr=red + "0/24", gateway=red + "1", host_count=254, description="Wi-Fi de muestra")

    def descubrir(subnets=None, **_k):
        time.sleep(1)
        con = sqlite3.connect(f"file:{base.as_posix()}?mode=ro", uri=True)
        try:
            filas = con.execute("SELECT mac, ip, vendor, hostname, is_random_mac FROM devices WHERE ip LIKE ? ORDER BY ip = ? DESC, is_watched DESC, "
                                "id LIMIT ?", (red + "%", red + "1", ESTADO["enlinea"])).fetchall()
        finally:
            con.close()
        vistos, salen = set(), []
        for mac, ip, marca, nombre, cambia in filas:
            if ip not in vistos:
                vistos.add(ip)
                salen.append(discovery.DiscoveredDevice(mac=mac, ip=ip, iface="muestra", vendor=marca, hostname=nombre,
                                                        is_gateway=ip == red + "1", is_random_mac=bool(cambia)))
        return salen
    return (lambda *_a, **_k: [sub]), descubrir


def sondas_de_mentira(RED: str):
    from agent.internet_monitor import Sondas

    def que() -> str:
        return ESTADO["que"]

    def tarda(valor):
        time.sleep(0.25)          # como en una red de verdad: las respuestas no llegan a la vez
        return valor

    fuera = lambda: que() in ("ok", "lento", "dns")  # noqa: E731
    return Sondas(
        entorno=lambda: {"gateway": None, "cidr": None, "medium": None, "iface": None, "dns": []} if que() == "sin_red" else {
            "cidr": RED + "0/24", "gateway": RED + "1", "medium": "wifi", "iface": "muestra", "dns": [RED + "1"]},
        router=lambda gw: tarda((que() != "router", 3.0 if que() != "router" else None)),
        internet=lambda: tarda((fuera() or que() == "portal", (180.0 if que() == "lento" else 21.0) if fuera() else None)),
        perdida=lambda: 12.0 if que() == "lento" else 0.0 if fuera() or que() == "portal" else None,
        dns=lambda servidores: tarda((que() in ("ok", "lento"), 14.0 if que() in ("ok", "lento") else None)),
        portal=lambda: True if que() == "portal" else False if fuera() else None,
        senal=lambda: 94,
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--puerto", type=int, default=8791)
    p.add_argument("--raiz", type=Path, default=Path(__file__).resolve().parents[1])
    a = p.parse_args()
    raiz, base = a.raiz.resolve(), a.db.resolve()
    if raiz in base.parents and base.parent.name == "data":
        sys.exit("Esa es una base de la aplicación. Haz antes una copia (con su -wal y su -shm) en otra carpeta.")
    if not base.is_file():
        sys.exit(f"No existe {base}")

    os.environ.update({"LANMGR_DB_PATH": str(base), "LANMGR_LOG_DIR": str(base.parent / "logs"), "LANMGR_AUTO_SCAN": "true",
                       "LANMGR_AUTH_REQUIRED": "false", "LANMGR_HOST": "127.0.0.1", "LANMGR_PORT": str(a.puerto)})
    os.chdir(raiz)
    sys.path.insert(0, str(raiz))
    cortar_la_red()

    import uvicorn
    from fastapi import HTTPException

    import scapy.all as scapy

    from agent import discovery, interfaces, network_insights, passive_listener
    from api import app as aplicacion
    from api.config import Config

    def cortada(*_a, **_k):
        raise OSError("servir_muestra: la red está cortada a propósito")

    red = red_de_la_copia(base)
    subredes, descubrir = escaneo_de_mentira(base, red)

    def ping(ip, **_k):
        return {"reachable": True, "latency_ms": 2.0 + sum(map(int, ip.split("."))) % 9, "packet_loss_pct": 0.0, "source": "muestra"}
    for nombre in ("srp", "srp1", "sr", "sr1", "send", "sendp"):
        setattr(scapy, nombre, cortada)
    # Cada módulo las importó por su nombre: se cambian en todos, no solo donde nacen.
    en_su_sitio = {discovery.discover: descubrir, interfaces.list_active_subnets: subredes, network_insights.ping_probe: ping, discovery._sendarp: cortada}
    for modulo in [m for n, m in list(sys.modules.items()) if n.split(".")[0] in ("agent", "api") and m]:
        for nombre, valor in list(vars(modulo).items()):
            if callable(valor) and getattr(valor, "__hash__", None) and valor in en_su_sitio:
                setattr(modulo, nombre, en_su_sitio[valor])
    passive_listener.PassiveListener.start = lambda self, *_a, **_k: None
    app = aplicacion.create_app(Config.load())
    app.state.connectivity.monitor.sondas = sondas_de_mentira(red)

    @app.post("/muestra/internet/{que}")
    def poner(que: str):
        if que not in ("ok", "lento", "proveedor", "router", "sin_red", "dns", "portal"):
            raise HTTPException(404, "No conozco ese estado")
        ESTADO["que"] = que
        # El portal se pregunta cada diez minutos: sin esto, el cambio no se vería.
        app.state.connectivity.monitor._portal = (float("-inf"), "", False)
        return {"internet": que}

    @app.post("/muestra/enlinea/{cuantos}")
    def en_linea(cuantos: int):
        ESTADO["enlinea"] = max(0, min(254, cuantos))
        return {"enlinea": ESTADO["enlinea"]}

    @app.post("/muestra/respuesta")
    def forzar(cuerpo: dict):
        clave = (str(cuerpo.get("metodo") or "GET").upper(), str(cuerpo["ruta"]))
        if cuerpo.get("cuerpo") is None:
            FORZADAS.pop(clave, None)
        else:
            FORZADAS[clave] = (int(cuerpo.get("estado") or 200), cuerpo["cuerpo"])
        return {"forzadas": [" ".join(k) for k in FORZADAS]}

    @app.post("/muestra/aviso")
    def avisar(mensaje: dict):
        app.state.ws.broadcast_threadsafe(mensaje)
        return {"ok": True}

    # Lo añadido va antes que los archivos estáticos, que se quedan con todo lo demás.
    app.router.routes[:0] = [app.router.routes.pop() for _ in range(4)]

    async def con_forzadas(scope, receive, send):
        puesta = FORZADAS.get((scope.get("method"), scope.get("path"))) if scope["type"] == "http" else None
        if puesta is None:
            await app(scope, receive, send)
        else:
            from starlette.responses import JSONResponse
            await JSONResponse(puesta[1], status_code=puesta[0], headers={"Cache-Control": "no-store"})(scope, receive, send)
    uvicorn.run(con_forzadas, host="127.0.0.1", port=a.puerto, log_level="warning")


if __name__ == "__main__":
    main()
