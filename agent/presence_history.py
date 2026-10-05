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

    Rendimiento: se ejecuta una vez por equipo en CADA refresco de la lista, asi
    que las sesiones se construyen y fusionan sobre ``datetime`` y solo se pasan
    a texto ISO al final. Antes cada marca se convertia a texto y se volvia a
    analizar hasta tres veces (fusion, recuento 24 h / 7 d y ultima baja).
    [rendimiento]
    """
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    parsed_events: list[tuple[datetime, int, str]] = []
    for event in events:
        timestamp = _as_utc(event.get("timestamp"))
        if timestamp is not None:
            parsed_events.append((
                timestamp, int(event.get("id") or 0),
                str(event.get("event_type") or "").lower(),
            ))
    parsed_events.sort(key=lambda item: (item[0], item[1]))

    # Sesion interna: [inicio, fin (None si sigue activa), activa, inferida].
    sessions: list[list] = []
    open_start: Optional[datetime] = None
    last_disconnected: Optional[datetime] = None

    for timestamp, _, event_type in parsed_events:
        if event_type == "connected":
            if open_start is None:
                open_start = timestamp
        elif event_type == "disconnected":
            last_disconnected = timestamp
            if open_start is not None:
                sessions.append([open_start, max(timestamp, open_start), False, False])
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
        sessions.append([open_start, None, True, session_source != "event"])
    elif open_start is not None:
        # Compatibilidad con historiales incompletos: si la API ya confirma que
        # esta fuera de linea pero falta el evento de baja, cerrar en last_seen.
        end = _as_utc(device.get("last_seen")) or current
        end = max(open_start, min(end, current))
        sessions.append([open_start, end, False, True])

    # Versiones anteriores cerraban una sesion despues de una sola respuesta
    # perdida. Reinterpretar esos microcortes con la misma regla de confirmacion
    # usada por el escaner actual evita mostrar decenas de falsos reingresos.
    merged: list[list] = []
    merge_window = max(1, int(disconnection_delay_seconds))
    for session in sessions:
        if merged:
            previous = merged[-1]
            previous_end = previous[1]
            gap = (
                _seconds(previous_end, session[0])
                if previous_end is not None else merge_window + 1
            )
            if gap <= merge_window:
                previous[1] = session[1]
                previous[2] = session[2]
                previous[3] = True
                continue
        merged.append(list(session))

    # Orden estable de mas reciente a mas antigua (el mismo que daba ordenar el
    # texto ISO, que en UTC coincide con el orden cronologico).
    merged.sort(key=lambda item: item[0], reverse=True)
    output = [
        {
            "connected_at": start.isoformat(),
            "disconnected_at": end.isoformat() if end is not None else None,
            "duration_seconds": _seconds(start, current if active else end),
            "active": active,
            "inferred": inferred,
        }
        for start, end, active, inferred in merged
    ]

    active = next((item for item in output if item["active"]), None)
    closed = [item for item in output if not item["active"]]
    closed_ends = [item[1] for item in merged if not item[2]]
    last_disconnected = max(closed_ends) if closed_ends else None
    first_seen = _as_utc(device.get("first_seen"))
    day_ago = current - timedelta(hours=24)
    week_ago = current - timedelta(days=7)
    starts = [item[0] for item in merged]

    return {
        "connected_since": active["connected_at"] if active else None,
        "last_disconnected": last_disconnected.isoformat() if last_disconnected else None,
        "current_session_seconds": active["duration_seconds"] if active else None,
        "last_session_seconds": closed[0]["duration_seconds"] if closed else None,
        "connection_count": len(output),
        "connections_24h": sum(1 for start in starts if start >= day_ago),
        "connections_7d": sum(1 for start in starts if start >= week_ago),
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
        "sessions": output,
    }
