"""El Wi-Fi de esta PC: señal, canales vecinos y cobertura por habitación."""
from __future__ import annotations

import statistics
import time

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from agent import wifi_info
from agent.network_insights import ping_probe
from agent.security_review import AceptadosRepository, clave_de_wifi
from db.connectivity import WifiSpotRepository

from ..logging_setup import audit

router = APIRouter(prefix="/api/wifi", tags=["wifi"])


class SpotIn(BaseModel):
    place: str = Field(min_length=1, max_length=60)


@router.get("")
def wifi(request: Request, scan: bool = Query(default=False)):
    """Conexión propia, redes vecinas y si conviene cambiar de canal.

    `scan=true` pide a Windows un barrido nuevo: la lista nueva sale en la
    lectura siguiente, unos 4 s después (`searching`), y entonces `searched_at` dice
    cuándo se buscaron. `searched_at` null = no se sabe: Windows buscó por su cuenta.
    """
    r = wifi_info.leer(scan=scan)
    avisos = r["analysis"]["warnings"]
    buenos = AceptadosRepository(request.app.state.db).todos() if avisos else {}
    for a in avisos:
        a.update(security_key=clave_de_wifi(a), accepted=clave_de_wifi(a) in buenos)
    return r


@router.get("/signal")
def signal():
    """Solo la señal propia (milisegundos): para el medidor que se mueve en vivo."""
    return wifi_info.senal()


# Lecturas por sitio: la señal baila varios puntos de un segundo a otro.
LECTURAS = 6
ESPERA = 0.4


def medir_sitio(place: str, gateway: str | None, *, leer=wifi_info.senal, ping=ping_probe,
                dormir=time.sleep) -> dict:
    """Mediana de varias lecturas de señal y ping al router en ese punto."""
    conexiones = []
    for i in range(LECTURAS):
        r = leer()
        if not r.get("available"):
            raise HTTPException(status_code=409, detail=r.get("title") or "No se pudo leer el Wi‑Fi.")
        conexiones.append(r["connection"])
        if i < LECTURAS - 1:
            dormir(ESPERA)
    ultima = conexiones[-1]
    mediana = lambda c: (statistics.median_low(v) if (v := [x[c] for x in conexiones  # noqa: E731
                                                            if x.get(c) is not None]) else None)
    eco = ping(gateway, count=8) if gateway else {}
    return {"place": place, "ssid": ultima.get("ssid"), "bssid": ultima.get("bssid"),
            "band": ultima.get("band"), "channel": ultima.get("channel"),
            "signal_pct": mediana("signal_pct"), "rssi_dbm": mediana("rssi_dbm"),
            "rx_mbps": mediana("rx_mbps"), "tx_mbps": mediana("tx_mbps"),
            "router_ms": eco.get("latency_ms"),
            # Un router que nunca contesta al ping no es un 100 % de perdida.
            "loss_pct": eco.get("packet_loss_pct") if eco.get("reachable") else None}


def _con_palabras(fila: dict) -> dict:
    return {**fila, "quality": wifi_info.senal_en_palabras(fila.get("signal_pct"))}


@router.get("/spots")
def spots(request: Request):
    """Lo medido en cada sitio de la casa; la última medición de cada uno primero."""
    filas = [_con_palabras(f) for f in WifiSpotRepository(request.app.state.db).all()]
    ultimas = {}
    for f in filas:
        ultimas.setdefault((f["place"].casefold(), f["ssid"]), f)
    orden = sorted(ultimas.values(), key=lambda f: -(f["signal_pct"] or 0))
    return {"places": orden, "history": filas}


@router.post("/spots")
async def add_spot(body: SpotIn, request: Request):
    """Mide el Wi-Fi donde está la PC ahora mismo y lo guarda con ese nombre."""
    lugar = " ".join(body.place.split())
    if not lugar:
        raise HTTPException(status_code=422, detail="Escribe el nombre del sitio, por ejemplo «Cocina».")
    st = request.app.state
    entorno = await run_in_threadpool(st.connectivity.monitor.sondas.entorno)
    fila = await run_in_threadpool(medir_sitio, lugar, entorno.get("gateway"))
    fila["id"] = await run_in_threadpool(WifiSpotRepository(st.db).add, fila)
    audit("wifi_spot", place=lugar, signal_pct=fila["signal_pct"])
    return _con_palabras(fila)


@router.delete("/spots/{spot_id}")
def delete_spot(spot_id: int, request: Request):
    if not WifiSpotRepository(request.app.state.db).delete(spot_id):
        raise HTTPException(status_code=404, detail="Esa medición ya no existe.")
    return {"deleted": spot_id}
