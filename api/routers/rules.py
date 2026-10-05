"""Endpoints de reglas persistentes con aplicacion inmediata del bloqueo."""
from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from ..logging_setup import audit
from ..models import RuleIn, RuleOut

router = APIRouter(prefix="/api/rules", tags=["rules"])

_VALID = {"block", "bandwidth_limit", "schedule"}
# Se comprueba con fullmatch: con match, el `$` de Python tambien casa ANTES de
# un salto de linea final y "22:00\n" pasaba la validacion y se guardaba asi.
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def _to_out(row: dict, enforcement: dict | None = None) -> dict:
    out = dict(row)
    out["active"] = bool(row.get("active"))
    if enforcement is not None:
        out["enforcement"] = enforcement
    return out


@router.get("", response_model=list[RuleOut])
def list_rules(request: Request, active_only: bool = False):
    return [_to_out(r) for r in request.app.state.rule_repo.all(active_only=active_only)]


@router.post("", response_model=RuleOut, status_code=201)
def create_rule(body: RuleIn, request: Request):
    st = request.app.state

    # --- validaciones de entrada (devuelven 4xx, no 500) [B5] ---
    if body.rule_type not in _VALID:
        raise HTTPException(status_code=422,
                            detail=f"rule_type invalido; use uno de {sorted(_VALID)}")
    if body.rule_type == "bandwidth_limit":
        raise HTTPException(
            status_code=501,
            detail=("El limite de ancho de banda aun no esta implementado. "
                    "No se guardo una regla que la aplicacion no pueda cumplir."),
        )
    if body.device_group and not body.device_group.strip():
        # Un grupo de solo espacios no es el de ningun equipo: la regla quedaba
        # guardada y pendiente para siempre.
        raise HTTPException(status_code=422,
                            detail="device_group no puede estar en blanco.")
    if body.device_id is None and not body.device_group:
        raise HTTPException(status_code=422,
                            detail="Indica device_id o device_group para la regla.")
    if body.device_id is not None and body.device_group:
        raise HTTPException(status_code=422,
                            detail="Indica device_id o device_group, no ambos.")
    if body.device_id is not None and not st.device_repo.get(body.device_id):
        raise HTTPException(status_code=404,
                            detail=f"El dispositivo device_id={body.device_id} no existe.")
    if body.rule_type == "bandwidth_limit" and (body.limit_kbps is None or body.limit_kbps <= 0):
        raise HTTPException(status_code=422,
                            detail="La regla 'bandwidth_limit' requiere limit_kbps > 0.")
    if body.rule_type == "schedule":
        if not body.schedule_start or not body.schedule_end:
            raise HTTPException(status_code=422,
                                detail="La regla 'schedule' requiere schedule_start y schedule_end.")
        for label, val in (("schedule_start", body.schedule_start),
                           ("schedule_end", body.schedule_end)):
            if not _HHMM.fullmatch(val):
                raise HTTPException(status_code=422,
                                    detail=f"{label} debe tener formato HH:MM (00:00-23:59).")
        if body.days_of_week:
            try:
                days = [int(value) for value in body.days_of_week.split(",")]
            except ValueError as exc:
                raise HTTPException(status_code=422,
                                    detail="days_of_week debe ser CSV de numeros 0..6.") from exc
            if not days or len(days) != len(set(days)) or any(day not in range(7) for day in days):
                raise HTTPException(status_code=422,
                                    detail="days_of_week debe contener dias unicos entre 0 y 6.")

    duplicate = st.rule_repo.find_active(
        body.rule_type, device_id=body.device_id, device_group=body.device_group,
    )
    if duplicate and body.rule_type == "block":
        report = st.rule_enforcer.reconcile()
        return _to_out(duplicate, report)

    try:
        rid = st.rule_repo.add(
            rule_type=body.rule_type, device_id=body.device_id,
            device_group=body.device_group, limit_kbps=body.limit_kbps,
            schedule_start=body.schedule_start, schedule_end=body.schedule_end,
            days_of_week=body.days_of_week, active=body.active,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail=f"No se pudo crear la regla: {exc}")

    report = st.rule_enforcer.reconcile()
    audit("rule_create", rule_id=rid, rule_type=body.rule_type,
          device_id=body.device_id, group=body.device_group,
          enforcement=report.get("status"))
    return _to_out(st.rule_repo.get(rid), report)


@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: int, request: Request):
    st = request.app.state
    if not st.rule_repo.delete(rule_id):
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    report = st.rule_enforcer.reconcile()
    audit("rule_delete", rule_id=rule_id, enforcement=report.get("status"))
