"""Endpoints de utilidades y seguridad (Fase 3):
exportacion CSV/JSON, Wake-on-LAN, notificaciones y defensa anti-spoofing."""
from __future__ import annotations

import csv
import io
import json as _json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, field_validator

from ..logging_setup import audit

router = APIRouter(tags=["tools"])


# --------------------------------------------------------------------------- #
# Exportacion CSV / JSON
# --------------------------------------------------------------------------- #
def _csv(rows: list[dict], fields: list[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def _attachment(content: str, filename: str, media: str) -> Response:
    return Response(content, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _enriched_devices(request: Request) -> list[dict]:
    # La misma lista que GET /api/devices. Antes se montaba aparte y sin la
    # peticion, asi que los equipos de una red enrutada se exportaban como
    # "Red anterior" aunque el panel los mostrara bien.
    from .devices import build_device_list
    return build_device_list(request.app.state, request)


@router.get("/api/export/devices.json")
def export_devices_json(request: Request):
    data = _enriched_devices(request)
    return _attachment(_json.dumps(data, ensure_ascii=False, indent=2),
                       "dispositivos.json", "application/json")


@router.get("/api/export/devices.csv")
def export_devices_csv(request: Request):
    rows = _enriched_devices(request)
    for row in rows:
        row["services"] = _json.dumps(row.get("services") or [], ensure_ascii=False)
        row["open_ports"] = ",".join(str(value) for value in row.get("open_ports") or [])
    fields = ["id", "mac", "ip", "network_label", "network_cidr", "network_active",
              "hostname", "vendor", "device_type", "custom_name",
              "device_group", "is_random_mac", "first_seen", "last_seen",
              "is_blocked", "detected_name", "detected_manufacturer", "detected_model",
              "detected_type", "identity_confidence", "services", "open_ports",
              "reachable", "latency_ms", "packet_loss_pct", "metric_at",
              "connected_since", "last_disconnected", "current_session_seconds",
              "last_session_seconds", "connection_count", "connections_24h",
              "connections_7d", "recently_connected", "long_connection",
              "is_new_device",
              # Al final para no mover las columnas que ya usaba quien importe el CSV.
              "display_name", "is_self", "notes"]
    return _attachment(_csv(rows, fields), "dispositivos.csv", "text/csv")


# Un `limit` negativo llegaba tal cual al LIMIT de SQLite, que lo interpreta como
# "sin limite": `?limit=-1` volcaba el historial entero en memoria de una vez.
_EXPORT_LIMIT = Query(default=5000, ge=1, le=100000)


@router.get("/api/export/events.json")
def export_events_json(request: Request, limit: int = _EXPORT_LIMIT):
    data = request.app.state.event_repo.recent(limit=limit)
    return _attachment(_json.dumps(data, ensure_ascii=False, indent=2),
                       "eventos.json", "application/json")


@router.get("/api/export/events.csv")
def export_events_csv(request: Request, limit: int = _EXPORT_LIMIT):
    rows = request.app.state.event_repo.recent(limit=limit)
    fields = ["id", "device_id", "event_type", "detail", "timestamp"]
    return _attachment(_csv(rows, fields), "eventos.csv", "text/csv")


# Presencia por dia: los mismos numeros que la tira de 30/90 dias del panel.
_PRESENCE_DAYS = Query(default=30, ge=1, le=366)
_PRESENCE_FIELDS = [
    "device_id", "name", "mac", "ip", "basis", "day", "state",
    "online_seconds", "absent_seconds", "observed_seconds", "blocked_seconds",
    "presence_pct", "connections", "samples", "icmp_response_pct",
    "tcp_confirmed_pct", "silent_present_pct",
    "latency_p50_ms", "latency_p95_ms", "latency_max_ms",
]


def _presence_export(request: Request, days: int) -> dict:
    """Presencia de todos los equipos en los ultimos `days` dias.

    Cada equipo lleva su resumen de la ventana y sus dias conocidos (los
    anteriores a su primera deteccion se omiten: no son datos de nadie). El
    calculo es el de GET /api/devices/{id}/presence; la ventana se lee de una
    sola vez.
    """
    from datetime import datetime, timezone

    from agent.presence_daily import last_days, local_day, presence_report
    from .devices import _local_tz, _presence_basis, visible_name

    st = request.app.state
    tz = _local_tz(st)
    now = datetime.now(timezone.utc)
    ventana = last_days(local_day(now, tz), days)
    por_equipo = st.daily_repo.for_window(ventana[0], ventana[-1])
    perfiles = st.profile_repo.map_all()
    since = st.daily_repo.state()["since"]
    equipos = []
    for row in st.device_repo.all():
        device_id = int(row["id"])
        informe = presence_report(
            row, por_equipo.get(device_id, {}), days=days, now=now, tz=tz,
            tracking_since=since, basis=_presence_basis(st, row.get("ip")),
        )
        conocidos = [d for d in informe["series"] if d["state"] != "antes_de_conocerse"]
        if not conocidos:
            continue
        equipos.append({
            "device_id": device_id,
            "name": visible_name(row, perfiles.get(device_id)),
            "mac": row.get("mac"),
            "ip": row.get("ip"),
            "basis": informe["basis"],
            "summary": informe["summaries"][str(days)],
            "series": conocidos,
        })
    return {"days": days, "today": local_day(now, tz), "tracking_since": since,
            "generated_at": now.isoformat(), "devices": equipos}


@router.get("/api/export/presence.json")
def export_presence_json(request: Request, days: int = _PRESENCE_DAYS):
    data = _presence_export(request, days)
    return _attachment(_json.dumps(data, ensure_ascii=False, indent=2),
                       f"presencia_{days}d.json", "application/json")


@router.get("/api/export/presence.csv")
def export_presence_csv(request: Request, days: int = _PRESENCE_DAYS):
    data = _presence_export(request, days)
    rows = []
    for equipo in data["devices"]:
        comun = {k: equipo[k] for k in ("device_id", "name", "mac", "ip", "basis")}
        rows.extend({**comun, **dia} for dia in equipo["series"])
    return _attachment(_csv(rows, _PRESENCE_FIELDS), f"presencia_{days}d.csv", "text/csv")


# --------------------------------------------------------------------------- #
# Wake-on-LAN
# --------------------------------------------------------------------------- #
@router.post("/api/devices/{device_id}/wake")
def wake_device(device_id: int, request: Request):
    dev = request.app.state.device_repo.get(device_id)
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    from agent.wol import wake
    result = wake(dev["mac"])
    audit("wake_on_lan", device_id=device_id, mac=dev["mac"], ok=result.get("ok"))
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("error", "fallo WoL"))
    return result


# --------------------------------------------------------------------------- #
# Notificaciones
# --------------------------------------------------------------------------- #
class NotifConfig(BaseModel):
    telegram_enabled: Optional[bool] = None
    telegram_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    ntfy_enabled: Optional[bool] = None
    ntfy_server: Optional[str] = None
    ntfy_topic: Optional[str] = None
    smtp_enabled: Optional[bool] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[str] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None
    smtp_to: Optional[str] = None
    smtp_tls: Optional[bool] = None

    @field_validator("smtp_port")
    @classmethod
    def _validar_smtp_port(cls, value):
        # Un puerto no numerico o fuera de 1..65535 se rechaza con 422 en vez de
        # guardarse crudo y dejar /api/notifications respondiendo 500 para
        # siempre. [control-CO4 / contrato-CO6]
        if value is None or value == "":
            return value
        try:
            numero = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("smtp_port debe ser un numero entre 1 y 65535.")
        if not (1 <= numero <= 65535):
            raise ValueError("smtp_port debe estar entre 1 y 65535.")
        return str(numero)


@router.get("/api/notifications")
def get_notifications(request: Request):
    nm = request.app.state.notifier
    return {"enabled": nm.enabled, "config": nm.public_config()}


@router.put("/api/notifications")
def set_notifications(body: NotifConfig, request: Request):
    settings = request.app.state.settings_repo
    nm = request.app.state.notifier
    for key, value in body.model_dump(exclude_none=True).items():
        # El token del bot y la contraseña SMTP se guardan cifrados en reposo.
        if key in nm.SECRETS:
            settings.set_secret(f"notif_{key}", str(value))
            continue
        settings.set(f"notif_{key}", "true" if value is True else
                     ("false" if value is False else str(value)))
    audit("notifications_config_updated")
    return {"enabled": nm.enabled, "config": nm.public_config()}


@router.post("/api/notifications/test")
def test_notifications(request: Request):
    nm = request.app.state.notifier
    if not nm.enabled:
        raise HTTPException(status_code=400, detail="No hay backends de notificacion habilitados.")
    results = nm.notify("Administrador de Conexiones LAN",
                        "Notificacion de prueba: la configuracion funciona.")
    return {"results": results}


# --------------------------------------------------------------------------- #
# Defensa anti-spoofing (propio equipo)
# --------------------------------------------------------------------------- #
def _primary_gateway() -> Optional[str]:
    try:
        from agent.interfaces import list_active_subnets
        for s in list_active_subnets():
            if s.gateway:
                return s.gateway
    except Exception:
        pass
    return None


@router.get("/api/defense")
def defense_status(request: Request):
    from agent.arp_defense import pinned_mac
    gw = _primary_gateway()
    if not gw:
        return {"gateway": None, "spoofed": False, "detail": "No se detecto gateway.",
                "pinned": False, "pinned_mac": None}
    # observe=False: una consulta del panel no debe avanzar el contador de
    # confirmacion de la defensa (solo lo hacen las rondas del escaner). [contrato-CO7]
    result = request.app.state.defense.check(gw, observe=False)
    pinned = pinned_mac(gw)
    result["pinned"] = pinned is not None
    result["pinned_mac"] = pinned
    return result


@router.post("/api/defense/baseline")
def defense_reset_baseline(request: Request):
    gw = _primary_gateway()
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    mac = request.app.state.defense.set_baseline(gw)
    audit("defense_baseline_set", gateway=gw, mac=mac)
    return {"gateway": gw, "baseline": mac}


@router.post("/api/defense/pin")
def defense_pin(request: Request):
    gw = _primary_gateway()
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    from agent.arp_defense import gateway_mac, pin_gateway
    defense = request.app.state.defense
    # [control-CO2] Nunca fijar la MAC que hay AHORA en la tabla: bajo un ataque
    # de suplantacion seria la del atacante, y 'fijar' cementaria el man-in-the-
    # middle justo cuando el usuario intenta defenderse. Si se sospecha
    # suplantacion, negarse; si no, fijar la MAC de REFERENCIA (arp_baseline_<ip>).
    status = defense.check(gw, observe=False)
    if status.get("spoofed"):
        raise HTTPException(
            status_code=409,
            detail=("Se sospecha una suplantación ARP del gateway: no se fija la MAC "
                    "actual (sería la del atacante). Verifica la red y restablece la "
                    "referencia desde una conexión de confianza antes de fijar."),
        )
    mac = status.get("baseline") or gateway_mac(gw)
    if not mac:
        raise HTTPException(status_code=400,
                            detail="No se pudo determinar la MAC de referencia del gateway.")
    ok, detail = pin_gateway(gw, mac)
    audit("defense_pin", gateway=gw, mac=mac, ok=ok)
    if not ok:
        raise HTTPException(status_code=500, detail=f"No se pudo fijar la ARP (¿admin?): {detail}")
    return {"gateway": gw, "mac": mac, "detail": detail}


@router.post("/api/defense/unpin")
def defense_unpin(request: Request):
    # [CI2] Retira la entrada ARP estatica fijada antes (arp -d), el unico camino
    # de reversion desde la app. Una entrada estatica que apunta a una MAC vieja
    # deja a este equipo sin salida si el gateway cambia de MAC.
    gw = _primary_gateway()
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    from agent.arp_defense import pinned_mac, unpin_gateway
    if pinned_mac(gw) is None:
        audit("defense_unpin", gateway=gw, ok=True, note="no_fijada")
        return {"ok": True, "gateway": gw,
                "message": "La entrada ARP del gateway no estaba fijada."}
    ok, detail = unpin_gateway(gw)
    audit("defense_unpin", gateway=gw, ok=ok)
    if not ok:
        raise HTTPException(status_code=500,
                            detail=f"No se pudo desfijar la ARP (¿admin?): {detail}")
    return {"ok": True, "gateway": gw, "message": detail}
