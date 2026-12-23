"""La conexión a internet: cómo está, qué falló y cuánto rinde."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from agent.connectivity_service import Ocupado
from agent.internet_report import informe_texto

from ..logging_setup import audit

router = APIRouter(prefix="/api/internet", tags=["internet"])


@router.get("")
def internet(request: Request,
             hours: int = Query(default=24, ge=1, le=168),
             days: int = Query(default=30, ge=1, le=400),
             buckets: int = Query(default=96, ge=12, le=336)):
    """Estado de ahora, línea de tiempo, cortes y resumen por día.

    current.status: 'ok' | 'sin_red' | 'router' | 'proveedor' | 'sin_distinguir' |
    'dns' | 'portal' | 'vpn', o null si no hay una medición reciente. Todo null
    significa «no se sabe», nunca «falló». Sin medición reciente, `current.last` dice de
    cuándo es la última y si entonces funcionaba.

    `segments` y `period_outages` son los de `hours`; `outages`, los de `days`. Con más de
    24 horas viene `week`: los últimos siete días del calendario, uno por fila.
    """
    servicio = request.app.state.connectivity
    # La misma red que el historial de velocidad y el informe: con la vigilancia apagada, la última medida puede ser de otra casa.
    informe = servicio.monitor.report(hours=hours, days=days, buckets=buckets, network=servicio.red_de_ahora() or None)
    return {"current": servicio.monitor.current(), **informe}


@router.post("/check")
async def check(request: Request):
    """«¿Qué falla?»: mide ahora capa por capa y dice cuál es la primera que falla.

    Cada capa se difunde por el WebSocket ({"type": "internet_check"}) en cuanto
    se sabe, ya con su frase, para que el panel la vaya pintando. Si algo falla se mide
    otra vez y las capas se repiten: la respuesta final manda.
    """
    st = request.app.state

    def paso(capa: str, datos: dict) -> None:
        st.ws.broadcast_state_threadsafe({"type": "internet_check", "data": {"layer": capa, **datos}})
    resultado = await run_in_threadpool(st.connectivity.monitor.diagnosticar, paso)
    audit("internet_check", status=resultado["status"])
    return resultado


@router.get("/speedtests")
def speedtests(request: Request, limit: int = Query(default=60, ge=1, le=500)):
    """Historial de pruebas de velocidad y comparación con el plan contratado."""
    return request.app.state.connectivity.historial_velocidad(limit)


@router.post("/speedtest")
async def speedtest(request: Request):
    """Prueba de velocidad con progreso por el WebSocket ({"type": "speedtest"}).

    `phase` es la última fase acabada; `steps`, las tres con su estado y lo medido hasta ahora.
    """
    try:
        r = await run_in_threadpool(request.app.state.connectivity.probar_velocidad)
    except Ocupado as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit("speedtest", ok=r.get("ok"), download_mbps=r.get("download_mbps"),
          upload_mbps=r.get("upload_mbps"))
    if not r.get("ok"):
        raise HTTPException(status_code=502, detail=r.get("error", "falló la prueba de velocidad"))
    return r


@router.get("/report.txt", response_class=PlainTextResponse)
def report_text(request: Request, days: int = Query(default=30, ge=1, le=400)):
    """Informe para el proveedor: se copia y se envía tal cual por mensaje o correo."""
    servicio = request.app.state.connectivity
    informe = servicio.monitor.report(hours=24, days=days, buckets=12, network=servicio.red_de_ahora() or None)
    texto = informe_texto(informe, servicio.historial_velocidad(200), dias=days,
                          tz=servicio.local_tz)
    return PlainTextResponse(texto, media_type="text/plain; charset=utf-8")
