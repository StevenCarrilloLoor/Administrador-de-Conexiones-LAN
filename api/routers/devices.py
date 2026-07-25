"""Endpoints de dispositivos."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from agent.presence_history import analyze_presence
from db.repositories import parse_iso
from ..logging_setup import audit
from ..models import DeviceDetailOut, DeviceOut, DeviceUpdateIn, WatchIn

router = APIRouter(prefix="/api/devices", tags=["devices"])

_LIMIT_MSG = ("El limite de ancho de banda aun no esta implementado. "
              "No se guardo ningun limite que la aplicacion no pueda cumplir.")

# Ventana de historial que necesita la LISTA de dispositivos. Es mayor que los 7
# dias del contador "conexiones (7 dias)" para que ese dato siga siendo exacto, y
# el evento de arrastre que devuelve el repositorio conserva la hora real de
# inicio de una sesion abierta hace mas tiempo. El detalle de un dispositivo sigue
# leyendo su historial completo. [rendimiento]
PRESENCE_WINDOW_DAYS = 8


def usable_hostname(value: str | None) -> str | None:
    if not value:
        return None
    if value.lower().rstrip(".") in {
        "localhost", "host.docker.internal", "gateway.docker.internal",
    }:
        return None
    return value


def compute_online(last_seen: str | None, ttl_seconds: int) -> bool:
    dt = parse_iso(last_seen)
    if dt is None:
        return False
    return (datetime.now(timezone.utc) - dt).total_seconds() <= ttl_seconds


def display_name(row: dict) -> str:
    preferred = row.get("custom_name") or usable_hostname(row.get("hostname"))
    if preferred:
        return str(preferred)
    # Varios equipos del mismo fabricante no son duplicados. Poner la IP primero
    # permite distinguirlos incluso cuando el titulo de la tarjeta se recorta.
    identity = row.get("vendor") or row.get("mac") or "?"
    return f"{row['ip']} · {identity}" if row.get("ip") else str(identity)


def to_device_out(row: dict, ttl: int, profile: dict | None = None,
                  metric: dict | None = None, events: list[dict] | None = None,
                  scan_interval: int = 30, presence: dict | None = None) -> dict:
    out = dict(row)
    out["hostname"] = usable_hostname(row.get("hostname"))
    out["is_random_mac"] = bool(row.get("is_random_mac"))
    out["is_blocked"] = bool(row.get("is_blocked"))
    out["is_watched"] = bool(row.get("is_watched"))
    profile = profile or {}
    out["online"] = compute_online(row.get("last_seen"), ttl)
    name_score = max((
        int(item.get("confidence") or 0)
        for item in (profile.get("evidence") or [])
        if item.get("kind") == "name"
    ), default=0)
    # Un alias DHCP/mDNS/UPnP bien enlazado es mas informativo que un DNS
    # inverso debil. El nombre manual conserva siempre la prioridad absoluta.
    if row.get("custom_name"):
        out["display_name"] = str(row["custom_name"])
    elif profile.get("detected_name") and name_score >= 75:
        out["display_name"] = str(profile["detected_name"])
    elif usable_hostname(row.get("hostname")):
        out["display_name"] = str(usable_hostname(row.get("hostname")))
    elif profile.get("detected_name"):
        out["display_name"] = str(profile["detected_name"])
    else:
        out["display_name"] = display_name(row)
    out["detected_name"] = profile.get("detected_name")
    out["detected_manufacturer"] = profile.get("manufacturer")
    out["detected_model"] = profile.get("model")
    out["detected_type"] = profile.get("detected_type")
    out["identity_confidence"] = int(profile.get("confidence") or 0)
    evidence = profile.get("evidence") or []
    out["identity_evidence"] = evidence
    field_confidence: dict[str, int] = {}
    for item in evidence:
        kind = str(item.get("kind") or "")
        if kind not in {"name", "manufacturer", "model", "type"}:
            continue
        field_confidence[kind] = max(
            field_confidence.get(kind, 0), int(item.get("confidence") or 0)
        )
    out["identity_confidence_by_field"] = field_confidence
    out["services"] = profile.get("services") or []
    out["open_ports"] = profile.get("open_ports") or []
    out["last_identified"] = profile.get("last_identified")
    metric = metric or {}
    out["reachable"] = metric.get("reachable")
    out["latency_ms"] = metric.get("latency_ms")
    out["packet_loss_pct"] = metric.get("packet_loss_pct")
    out["metric_at"] = metric.get("timestamp")
    presence = presence or analyze_presence(
        row, events or [], online=out["online"],
        connection_accuracy_seconds=scan_interval,
        disconnection_delay_seconds=ttl + scan_interval,
    )
    out.update({key: value for key, value in presence.items() if key != "sessions"})
    return out


@router.get("", response_model=list[DeviceOut])
def list_devices(request: Request):
    st = request.app.state
    ttl = st.config.online_ttl
    profiles = st.profile_repo.map_all()
    metrics = st.metric_repo.latest_map()
    events = st.event_repo.map_by_device(window_days=PRESENCE_WINDOW_DAYS)
    return [to_device_out(
                r, ttl, profiles.get(int(r["id"])), metrics.get(int(r["id"])),
                events.get(int(r["id"]), []), st.config.scan_interval,
            )
            for r in st.device_repo.all()]


@router.get("/{device_id}", response_model=DeviceDetailOut)
def get_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    events = st.event_repo.list_for_device(device_id, limit=2000)
    presence = analyze_presence(
        row, events, online=compute_online(row.get("last_seen"), st.config.online_ttl),
        connection_accuracy_seconds=st.config.scan_interval,
        disconnection_delay_seconds=st.config.online_ttl + st.config.scan_interval,
    )
    out = to_device_out(
        row, st.config.online_ttl, st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id), events,
        st.config.scan_interval, presence,
    )
    out["history"] = events[:200]
    out["sessions"] = presence["sessions"][:100]
    return out


@router.patch("/{device_id}", response_model=DeviceOut)
def update_device(device_id: int, body: DeviceUpdateIn, request: Request):
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    row = st.device_repo.update_meta(
        device_id, custom_name=body.custom_name, device_group=body.device_group
    )
    audit("device_update", device_id=device_id,
          custom_name=body.custom_name, group=body.device_group)
    return to_device_out(
        row, st.config.online_ttl, st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id),
        st.event_repo.list_for_device(device_id, limit=2000), st.config.scan_interval,
    )


@router.post("/{device_id}/watch", response_model=DeviceOut)
def watch_device(device_id: int, body: WatchIn, request: Request):
    """Marca/desmarca un equipo como 'vigilado' (siempre conectado).

    Si un equipo vigilado se cae, el escaner genera una alerta 'device_down'
    y dispara las notificaciones configuradas. [Fase 3]
    """
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    st.device_repo.set_watched(device_id, body.watched)
    audit("device_watch", device_id=device_id, watched=body.watched)
    return to_device_out(
        st.device_repo.get(device_id), st.config.online_ttl,
        st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id),
        st.event_repo.list_for_device(device_id, limit=2000), st.config.scan_interval,
    )


# --- Control activo de Internet por ARP ---
@router.post("/{device_id}/block")
def block_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    
    if not row.get("ip"):
        raise HTTPException(status_code=400, detail="El dispositivo no tiene una dirección IP asignada actualmente.")

    rule = st.rule_repo.find_active("block", device_id=device_id)
    rule_id = int(rule["id"]) if rule else st.rule_repo.add("block", device_id=device_id)
    report = st.rule_enforcer.reconcile()
    audit("block_requested", device_id=device_id, ip=row["ip"], rule_id=rule_id,
          result=report.get("status"))
    if device_id not in report.get("active_device_ids", []):
        raise HTTPException(status_code=503, detail={
            "message": "La regla se guardo, pero no se pudo aplicar el bloqueo.",
            "enforcement": report,
        })
    return {"status": "active", "message": f"Internet bloqueado para {row['ip']}.",
            "rule_id": rule_id, "enforcement": report}


@router.post("/{device_id}/unblock")
def unblock_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    
    if not row.get("ip"):
        raise HTTPException(status_code=400, detail="El dispositivo no tiene una dirección IP asignada actualmente.")

    removed = st.rule_repo.delete_for_device("block", device_id)
    report = st.rule_enforcer.reconcile()
    audit("unblock_requested", device_id=device_id, ip=row["ip"], removed=removed,
          result=report.get("status"))
    if device_id in report.get("active_device_ids", []):
        raise HTTPException(status_code=409, detail={
            "message": "El dispositivo sigue bloqueado por otra regla o por un horario activo.",
            "enforcement": report,
        })
    return {"status": "restored", "message": f"Conexion restaurada para {row['ip']}.",
            "enforcement": report}


@router.post("/{device_id}/limit", status_code=501)
def limit_device(device_id: int, request: Request):
    audit("limit_requested", device_id=device_id, result="not_implemented")
    raise HTTPException(status_code=501, detail=_LIMIT_MSG)


@router.delete("/{device_id}/limit", status_code=501)
def remove_limit(device_id: int, request: Request):
    audit("limit_remove_requested", device_id=device_id, result="not_implemented")
    raise HTTPException(status_code=501, detail=_LIMIT_MSG)
