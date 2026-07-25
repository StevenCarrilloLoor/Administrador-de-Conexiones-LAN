"""Endpoints de alertas."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..logging_setup import audit
from ..models import AlertOut

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


def _to_out(row: dict) -> dict:
    out = dict(row)
    out["acknowledged"] = bool(row.get("acknowledged"))
    return out


@router.get("", response_model=list[AlertOut])
def list_alerts(request: Request,
                limit: int = Query(default=100, ge=1, le=500),  # [M6]
                include_ack: bool = True):
    return [_to_out(r) for r in
            request.app.state.alert_repo.list_recent(limit=limit, include_ack=include_ack)]


class AckManyIn(BaseModel):
    """Seleccion de alertas a marcar. Sin campos = todas las no leidas."""
    alert_ids: Optional[list[int]] = Field(default=None, max_length=5000)
    alert_type: Optional[str] = Field(default=None, max_length=40)
    device_id: Optional[int] = None


@router.post("/ack")
def ack_many(body: AckManyIn, request: Request):
    """Marca como vistas varias alertas con una sola operacion.

    El panel agrupa las alertas repetidas del mismo equipo, asi que necesita
    marcar un grupo entero (o todas) de golpe. Hacerlo alerta por alerta suponia
    una peticion por cada una.
    """
    marcadas = request.app.state.alert_repo.acknowledge_many(
        alert_ids=body.alert_ids, alert_type=body.alert_type, device_id=body.device_id,
    )
    audit("alerts_ack", count=marcadas, kind=body.alert_type or "todas",
          device_id=body.device_id)
    return {"acknowledged": marcadas}


@router.post("/{alert_id}/ack", status_code=204)
def ack_alert(alert_id: int, request: Request):
    if not request.app.state.alert_repo.acknowledge(alert_id):
        raise HTTPException(status_code=404, detail="Alerta no encontrada")
