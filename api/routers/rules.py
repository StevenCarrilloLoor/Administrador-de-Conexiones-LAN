"""Endpoints de reglas persistentes con aplicacion inmediata del bloqueo."""
from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from ..logging_setup import audit
from ..models import RuleEdit, RuleIn, RuleOut

router = APIRouter(prefix="/api/rules", tags=["rules"])

_VALID = {"block", "bandwidth_limit", "schedule"}
# Se comprueba con fullmatch: con match, el `$` de Python tambien casa ANTES de
# un salto de linea final y "22:00\n" pasaba la validacion y se guardaba asi.
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def _validar_horario(inicio: str | None, fin: str | None, dias: str | None) -> None:
    if not inicio or not fin:
        raise HTTPException(status_code=422,
                            detail="La regla 'schedule' requiere schedule_start y schedule_end.")
    for label, val in (("schedule_start", inicio), ("schedule_end", fin)):
        if not _HHMM.fullmatch(val):
            raise HTTPException(status_code=422,
                                detail=f"{label} debe tener formato HH:MM (00:00-23:59).")
    if dias:
        try:
            days = [int(value) for value in dias.split(",")]
        except ValueError as exc:
            raise HTTPException(status_code=422,
                                detail="days_of_week debe ser CSV de numeros 0..6.") from exc
        if not days or len(days) != len(set(days)) or any(day not in range(7) for day in days):
            raise HTTPException(status_code=422,
                                detail="days_of_week debe contener dias unicos entre 0 y 6.")


def _dias_de(csv: str | None) -> frozenset[int]:
    """Los dias de la regla; sin dias son todos, como en schedule_is_active."""
    return frozenset(int(d) for d in str(csv or "").split(",") if d.strip().isdigit()) or frozenset(range(7))


def _rechazar_repetido(st, nueva: dict, propia: int | None = None) -> None:
    """Dos horarios iguales no hacen nada mas, y pausar uno parecia devolver internet."""
    for r in st.rule_repo.all():
        if (r["id"] == propia or r["rule_type"] != "schedule"
                or any(r.get(k) != nueva.get(k) for k in ("device_id", "device_group", "schedule_start", "schedule_end"))
                or _dias_de(r["days_of_week"]) != _dias_de(nueva.get("days_of_week"))):
            continue
        quien = "Ese equipo" if r.get("device_id") is not None else f"El grupo «{r['device_group']}»"
        raise HTTPException(status_code=409, detail=f"{quien} ya tiene ese mismo horario." if r["active"] else
                            f"{quien} ya tiene ese mismo horario, en pausa: reanúdalo en la lista.")


_DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


def describir_regla(regla: dict) -> str:
    """La regla en palabras: «el horario del grupo Niños, de 22:00 a 07:00»."""
    de = f" del grupo «{regla['device_group']}»" if regla.get("device_group") else ""
    if regla["rule_type"] != "schedule":
        return f"el bloqueo{de}" if de else "un bloqueo inmediato"
    dias = [int(d) for d in str(regla.get("days_of_week") or "").split(",") if d.strip().isdigit()]
    cuando = f" ({', '.join(_DIAS[d] for d in sorted(dias) if d < 7)})" if dias and len(dias) < 7 else ""
    inicio, fin = regla["schedule_start"], regla["schedule_end"]
    return f"el horario{de} {'de todo el día' if inicio == fin else f'de {inicio} a {fin}'}{cuando}"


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
    if body.device_id is not None:
        fila = st.device_repo.get(body.device_id)
        if not fila:
            raise HTTPException(status_code=404,
                                detail=f"El dispositivo device_id={body.device_id} no existe.")
        from .devices import motivo_no_bloqueable
        imposible = motivo_no_bloqueable(st, fila)
        if imposible:                      # se guardaba y quedaba pendiente para siempre
            raise HTTPException(status_code=400, detail=imposible)
    if body.rule_type == "bandwidth_limit" and (body.limit_kbps is None or body.limit_kbps <= 0):
        raise HTTPException(status_code=422,
                            detail="La regla 'bandwidth_limit' requiere limit_kbps > 0.")
    if body.rule_type == "schedule":
        _validar_horario(body.schedule_start, body.schedule_end, body.days_of_week)
        _rechazar_repetido(st, body.model_dump())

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


@router.patch("/{rule_id}", response_model=RuleOut)
def edit_rule(rule_id: int, body: RuleEdit, request: Request):
    """Pausa o reanuda una regla, o cambia las horas y los dias de un horario.

    Antes, para que un horario no cortara un dia suelto habia que borrarlo y
    volver a crearlo. Al pausar una regla que esta cortando, la conexion vuelve ya.
    """
    st = request.app.state
    regla = st.rule_repo.get(rule_id)
    if not regla:
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    cambios = body.model_dump(exclude_unset=True)
    if not cambios:
        raise HTTPException(status_code=422, detail="Indica qué cambiar de la regla.")
    if set(cambios) - {"active"}:
        if regla["rule_type"] != "schedule":
            raise HTTPException(status_code=422, detail="Solo un horario tiene horas y días que cambiar.")
        nueva = {**regla, **cambios}
        _validar_horario(nueva["schedule_start"], nueva["schedule_end"], nueva["days_of_week"])
        _rechazar_repetido(st, nueva, rule_id)
    if cambios.get("active", True) is None:
        raise HTTPException(status_code=422, detail="active debe ser true o false.")
    if cambios.get("active") and regla.get("device_id") is not None:
        from .devices import motivo_no_bloqueable
        fila = st.device_repo.get(regla["device_id"])
        imposible = motivo_no_bloqueable(st, fila) if fila else None
        if imposible:                      # lo mismo que al crearla
            raise HTTPException(status_code=400, detail=imposible)
    st.rule_repo.update(rule_id, cambios)
    report = st.rule_enforcer.reconcile()
    audit("rule_edit", rule_id=rule_id, changes=sorted(cambios), enforcement=report.get("status"))
    fila = st.rule_repo.get(rule_id)
    if fila is None:
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    return _to_out(fila, report)


@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: int, request: Request):
    st = request.app.state
    if not st.rule_repo.delete(rule_id):
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    report = st.rule_enforcer.reconcile()
    audit("rule_delete", rule_id=rule_id, enforcement=report.get("status"))
