"""Endpoints de alertas."""
from __future__ import annotations

from typing import Optional, Union

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agent.en_palabras import varios
from db.repositories import SQLITE_INT_MAX, SQLITE_INT_MIN
from ..logging_setup import audit
from ..models import AlertGroupOut, AlertOut, DbId

router = APIRouter(prefix="/api/alerts", tags=["alerts"])

_SEVERIDADES = ("info", "warning", "critical")
_RANGO = {nombre: indice for indice, nombre in enumerate(_SEVERIDADES)}
_ESTADOS = {"all": None, "unread": False, "read": True}
# `?group=1` y `?group=true` significan agrupar por tipo + equipo.
_AGRUPACIONES = {"1": "device", "true": "device", "device": "device", "type": "type"}


def _to_out(row: dict) -> dict:
    out = dict(row)
    out["acknowledged"] = bool(row.get("acknowledged"))
    return out


def _lista(valor: Optional[str], permitidos: Optional[tuple[str, ...]], campo: str) -> list[str] | None:
    """'critical,warning' -> ['critical', 'warning'] validado (422 si no)."""
    if valor is None or not valor.strip():
        return None
    elementos = list(dict.fromkeys(p.strip() for p in valor.split(",") if p.strip()))
    if permitidos is not None:
        malos = [p for p in elementos if p not in permitidos]
        if malos:
            raise HTTPException(status_code=422,
                                detail=f"{campo} invalido: {malos}; use {list(permitidos)}")
    return elementos or None


def _nombres(st, device_ids: set[int]) -> dict[int, dict]:
    """{device_id: {"name", "random"}} de los equipos que siguen existiendo."""
    if not device_ids:
        return {}
    from .devices import visible_name
    filas = st.device_repo.get_many(device_ids)
    perfiles = st.profile_repo.map_for(filas)
    return {device_id: {"name": visible_name(row, perfiles.get(device_id)),
                        "random": bool(row.get("is_random_mac"))}
            for device_id, row in filas.items()}


def _agrupar(filas: list[dict], equipos: dict[int, dict], modo: str,
             juntar_privadas: bool) -> list[dict]:
    grupos: dict[str, dict] = {}
    for fila in filas:   # llegan de la mas reciente a la mas antigua
        device_id = fila.get("device_id")
        equipo = equipos.get(int(device_id)) if device_id is not None else None
        privada = bool(equipo and equipo["random"])
        if modo == "type":
            clave = fila["alert_type"]
        elif juntar_privadas and privada and fila["alert_type"] == "new_device":
            # Cada rotacion de MAC privada es un "equipo" distinto: agrupar por
            # equipo dejaria un grupo por rotacion, que es justo el ruido a quitar.
            clave = "new_device:random_mac"
        else:
            clave = f"{fila['alert_type']}:{device_id if device_id is not None else 'none'}"
        grupo = grupos.get(clave)
        if grupo is None:
            grupo = grupos[clave] = {
                "key": clave, "alert_type": fila["alert_type"],
                "device_ids": [], "severity": fila["severity"], "count": 0,
                "unread": 0, "first_at": fila["timestamp"], "last_at": fila["timestamp"],
                "last_message": fila["message"], "last_alert_id": int(fila["id"]),
                "alert_ids": [], "random_mac": clave == "new_device:random_mac",
            }
        grupo["count"] += 1
        grupo["unread"] += 0 if fila.get("acknowledged") else 1
        grupo["first_at"] = fila["timestamp"]
        grupo["alert_ids"].append(int(fila["id"]))
        if _RANGO.get(fila["severity"], -1) > _RANGO.get(grupo["severity"], -1):
            grupo["severity"] = fila["severity"]
        if device_id is not None and int(device_id) not in grupo["device_ids"]:
            grupo["device_ids"].append(int(device_id))

    salida = []
    for grupo in grupos.values():
        unico = grupo["device_ids"][0] if len(grupo["device_ids"]) == 1 else None
        grupo["device_id"] = unico
        grupo["device_name"] = equipos.get(unico, {}).get("name") if unico is not None else None
        if grupo["random_mac"] and grupo["device_name"] is None:
            grupo["device_name"] = varios(len(grupo["device_ids"]), "dirección cambiante", "direcciones cambiantes")
        salida.append(grupo)
    # Primero lo pendiente; dentro de cada bloque, lo mas reciente.
    pendientes =sorted((g for g in salida if g["unread"]), key=lambda g: g["last_at"], reverse=True)
    vistos = sorted((g for g in salida if not g["unread"]), key=lambda g: g["last_at"], reverse=True)
    return pendientes + vistos


@router.get("", response_model=Union[list[AlertOut], list[AlertGroupOut]])
def list_alerts(request: Request,
                limit: int = Query(default=100, ge=1, le=500),  # [M6]
                include_ack: bool = True,
                severity: Optional[str] = Query(default=None, description="CSV: info,warning,critical"),
                state: Optional[str] = Query(default=None, description="all | unread | read"),
                alert_type: Optional[str] = Query(default=None, description="CSV de tipos"),
                device_id: Optional[int] = Query(default=None, ge=SQLITE_INT_MIN,
                                                 le=SQLITE_INT_MAX),
                group: Optional[str] = Query(default=None, description="1|device|type"),
                group_random: bool = True):
    """Alertas recientes, filtrables y, si se pide, agrupadas.

    Sin parametros nuevos responde EXACTAMENTE como antes (lista de alertas).

    Filtros (combinables):
      severity=critical,warning   severidades (info | warning | critical)
      state=unread|read|all       tiene prioridad sobre include_ack
      alert_type=new_device,...   tipos de alerta
      device_id=N                 alertas de un equipo
    Cada alerta incluye ademas `device_name` (nombre visible actual) e
    `is_random_mac` del equipo, o null si no tiene equipo o ya no existe.

    Agrupacion (`group=1` o `group=device`): una fila por tipo + equipo; con
    `group=type`, una por tipo. Con `group_random=true` (por defecto) las alertas
    `new_device` de MAC privadas se resumen en UN grupo `new_device:random_mac`.
    Cada grupo: {key, alert_type, device_id (si es de un solo equipo), device_ids,
    device_name, severity (la mas alta), count, unread, first_at, last_at,
    last_message, last_alert_id, alert_ids, random_mac}. Orden: grupos con
    pendientes primero, cada bloque del mas reciente al mas antiguo. `limit`
    acota el numero de GRUPOS; los grupos se calculan sobre todas las alertas
    que cumplen los filtros. Para marcar un grupo: POST /api/alerts/ack con
    {"alert_ids": grupo.alert_ids}.
    """
    st = request.app.state
    severidades = _lista(severity, _SEVERIDADES, "severity")
    tipos = _lista(alert_type, None, "alert_type")
    if state is not None:
        if state not in _ESTADOS:
            raise HTTPException(status_code=422,
                                detail=f"state invalido; use uno de {sorted(_ESTADOS)}")
        leidas = _ESTADOS[state]
    else:
        leidas = None if include_ack else False
    modo = None
    if group is not None and group.strip().lower() not in ("", "0", "false"):
        modo = _AGRUPACIONES.get(group.strip().lower())
        if modo is None:
            raise HTTPException(status_code=422,
                                detail="group invalido; use 1, device o type")

    filas = st.alert_repo.query(
        limit=None if modo else limit, acknowledged=leidas,
        severities=severidades, alert_types=tipos, device_id=device_id,
    )
    equipos = _nombres(st, {int(f["device_id"]) for f in filas if f.get("device_id") is not None})
    if modo:
        return _agrupar(filas, equipos, modo, group_random)[:limit]
    salida = []
    for fila in filas:
        out = _to_out(fila)
        equipo = equipos.get(int(fila["device_id"])) if fila.get("device_id") is not None else None
        out["device_name"] = equipo["name"] if equipo else None
        out["is_random_mac"] = equipo["random"] if equipo else None
        salida.append(out)
    return salida


class AckManyIn(BaseModel):
    """Seleccion de alertas a marcar. Sin campos = todas las no leidas.

    Un campo desconocido es un 422: como el cuerpo vacio significa "todas",
    un nombre mal escrito ({"ids": [5]} en vez de alert_ids) se ignoraba y
    marcaba como leidas TODAS las pendientes, sin forma de deshacerlo.
    """
    model_config = ConfigDict(extra="forbid")

    alert_ids: Optional[list[DbId]] = Field(default=None, max_length=5000)
    alert_type: Optional[str] = Field(default=None, max_length=40)
    device_id: Optional[DbId] = None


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
