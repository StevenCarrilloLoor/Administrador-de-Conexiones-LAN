"""Construccion auditable de sesiones a partir de eventos de presencia.

No intenta adivinar la asociacion Wi-Fi del router. Las horas representan cuando
el escaner local confirmo una presencia o una ausencia, con la precision indicada
por el intervalo de escaneo y el TTL configurado.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from db.repositories import parse_iso


def _seconds(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds()))


def _as_utc(value: Optional[str]) -> Optional[datetime]:
    parsed = parse_iso(value)
    return parsed.astimezone(timezone.utc) if parsed else None


def analyze_presence(
    device: dict,
    events: Iterable[dict],
    *,
    online: bool,
    now: Optional[datetime] = None,
    connection_accuracy_seconds: int = 30,
    disconnection_delay_seconds: int = 120,
) -> dict:
    """Normaliza eventos consecutivos y devuelve resumen + sesiones.

    Eventos ``connected`` duplicados (por ejemplo, de versiones antiguas al
    reiniciar la aplicacion) se colapsan dentro de la misma sesion. Tambien se
    fusionan cortes menores o iguales al TTL de desconexion: corresponden a una
    ausencia que el escaner actual ya considera demasiado breve para confirmar.
    """
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    parsed_events: list[tuple[datetime, dict]] = []
    for event in events:
        timestamp = _as_utc(event.get("timestamp"))
        if timestamp is not None:
            parsed_events.append((timestamp, event))
    parsed_events.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)))

    sessions: list[dict] = []
    open_start: Optional[datetime] = None
    last_disconnected: Optional[datetime] = None

    for timestamp, event in parsed_events:
        event_type = str(event.get("event_type") or "").lower()
        if event_type == "connected":
            if open_start is None:
                open_start = timestamp
        elif event_type == "disconnected":
            last_disconnected = timestamp
            if open_start is not None:
                end = max(timestamp, open_start)
                sessions.append({
                    "connected_at": open_start.isoformat(),
                    "disconnected_at": end.isoformat(),
                    "duration_seconds": _seconds(open_start, end),
                    "active": False,
                    "inferred": False,
                })
                open_start = None

    session_source = "event"
    if online:
        if open_start is None:
            first_seen = _as_utc(device.get("first_seen"))
            last_seen = _as_utc(device.get("last_seen"))
            # Si hubo una baja registrada pero despues volvimos a observar el
            # equipo sin evento de alta, la estimacion mas prudente es last_seen.
            fallback = (
                last_seen if last_disconnected and last_seen
                and last_seen > last_disconnected else first_seen or last_seen or current
            )
            open_start = min(fallback, current)
            session_source = (
                "estimated_last_seen"
                if last_disconnected and last_seen and last_seen > last_disconnected
                else "estimated_first_seen"
            )
        sessions.append({
            "connected_at": open_start.isoformat(),
            "disconnected_at": None,
            "duration_seconds": _seconds(open_start, current),
            "active": True,
            "inferred": session_source != "event",
        })
    elif open_start is not None:
        # Compatibilidad con historiales incompletos: si la API ya confirma que
        # esta fuera de linea pero falta el evento de baja, cerrar en last_seen.
        end = _as_utc(device.get("last_seen")) or current
        end = max(open_start, min(end, current))
        sessions.append({
            "connected_at": open_start.isoformat(),
            "disconnected_at": end.isoformat(),
            "duration_seconds": _seconds(open_start, end),
            "active": False,
            "inferred": True,
        })

    # Versiones anteriores cerraban una sesion despues de una sola respuesta
    # perdida. Reinterpretar esos microcortes con la misma regla de confirmacion
    # usada por el escaner actual evita mostrar decenas de falsos reingresos.
    merged_sessions: list[dict] = []
    merge_window = max(1, int(disconnection_delay_seconds))
    for session in sessions:
        if merged_sessions:
            previous = merged_sessions[-1]
            previous_end = _as_utc(previous.get("disconnected_at"))
            next_start = _as_utc(session.get("connected_at"))
            gap = (
                _seconds(previous_end, next_start)
                if previous_end is not None and next_start is not None
                else merge_window + 1
            )
            if gap <= merge_window:
                previous["disconnected_at"] = session["disconnected_at"]
                previous["active"] = session["active"]
                previous["inferred"] = True
                start = _as_utc(previous["connected_at"]) or current
                end = (
                    current if session["active"]
                    else _as_utc(session.get("disconnected_at")) or start
                )
                previous["duration_seconds"] = _seconds(start, end)
                continue
        merged_sessions.append(dict(session))
    sessions = merged_sessions

    sessions.sort(key=lambda item: item["connected_at"], reverse=True)
    active = next((item for item in sessions if item["active"]), None)
    closed = [item for item in sessions if not item["active"]]
    last_disconnected = (
        max(
            (_as_utc(item.get("disconnected_at")) for item in closed),
            default=None,
        )
        if closed else None
    )
    first_seen = _as_utc(device.get("first_seen"))
    day_ago = current - timedelta(hours=24)
    week_ago = current - timedelta(days=7)

    def starts_since(cutoff: datetime) -> int:
        return sum(
            1 for item in sessions
            if (_as_utc(item["connected_at"]) or datetime.min.replace(tzinfo=timezone.utc))
            >= cutoff
        )

    return {
        "connected_since": active["connected_at"] if active else None,
        "last_disconnected": last_disconnected.isoformat() if last_disconnected else None,
        "current_session_seconds": active["duration_seconds"] if active else None,
        "last_session_seconds": closed[0]["duration_seconds"] if closed else None,
        "connection_count": len(sessions),
        "connections_24h": starts_since(day_ago),
        "connections_7d": starts_since(week_ago),
        "recently_connected": bool(
            active and active["duration_seconds"] <= 15 * 60
        ),
        "long_connection": bool(
            active and active["duration_seconds"] >= 24 * 60 * 60
        ),
        "is_new_device": bool(first_seen and first_seen >= day_ago),
        "session_source": session_source if active else None,
        "presence_accuracy_seconds": max(1, int(connection_accuracy_seconds)),
        "disconnection_delay_seconds": max(1, int(disconnection_delay_seconds)),
        "sessions": sessions,
    }
