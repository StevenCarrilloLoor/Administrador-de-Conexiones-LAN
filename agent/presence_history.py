"""Construccion auditable de sesiones a partir de eventos de presencia.

No intenta adivinar la asociacion Wi-Fi del router. Las horas representan cuando
el escaner local confirmo una presencia o una ausencia, con la precision indicada
por el intervalo de escaneo y el TTL configurado.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Union

from db.repositories import parse_iso


def _seconds(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds()))


def _as_utc(value: Union[str, datetime, None]) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    else:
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
    observations: Iterable[Union[str, datetime]] = (),
) -> dict:
    """Normaliza eventos consecutivos y devuelve resumen + sesiones.

    REGLA DE OBSERVACION: una sesion no puede extenderse sobre un periodo en el
    que nadie observo el equipo. El escaner solo registra ``connected`` cuando el
    equipo pasa de ausente a presente, asi que dos ``connected`` seguidos sin
    ``disconnected`` en medio prueban que entre ambos hubo un hueco sin
    observaciones (tipicamente la aplicacion estuvo cerrada). Antes se
    colapsaban en una sola sesion: un televisor visto el 26/7 y de nuevo el 1/8
    aparecia "conectado" casi seis dias seguidos aunque la aplicacion estuvo
    cerrada casi todo ese tiempo.

    Ahora la sesion abierta se cierra en su ULTIMA OBSERVACION CONOCIDA anterior
    al nuevo ``connected``: el propio inicio, cualquier evento intermedio (un
    cambio de IP tambien es una observacion) y, si se aportan, las marcas de
    ``observations``. Una muestra de salud sirve como observacion porque el
    servicio de salud solo mide equipos cuyo ``last_seen`` ARP esta dentro del
    TTL; su resultado ICMP (alcanzable o no) no se usa para nada aqui.

    Los duplicados legitimos siguen colapsandose: si el hueco entre esa ultima
    observacion y el nuevo ``connected`` no supera la ventana de confirmacion,
    la fusion de microcortes de abajo vuelve a unir ambos tramos en una sola
    sesion (marcada como inferida). Tambien se fusionan cortes menores o iguales
    al TTL de desconexion: corresponden a una ausencia que el escaner actual ya
    considera demasiado breve para confirmar.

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
    seen_marks = sorted(
        mark for mark in (_as_utc(value) for value in observations) if mark is not None
    )

    def last_observation(start: datetime, before: datetime, evidence: datetime) -> datetime:
        """Ultima observacion conocida en [start, before): evento o muestra."""
        index = bisect_left(seen_marks, before) - 1
        if index >= 0 and seen_marks[index] >= start:
            return max(evidence, seen_marks[index])
        return evidence

    # Sesion interna: [inicio, fin (None si sigue activa), activa, inferida].
    sessions: list[list] = []
    open_start: Optional[datetime] = None
    open_evidence: Optional[datetime] = None
    last_disconnected: Optional[datetime] = None

    for timestamp, _, event_type in parsed_events:
        if event_type == "connected":
            if open_start is None:
                open_start = open_evidence = timestamp
            else:
                # Alta sin baja previa: hubo un hueco sin observar (ver REGLA).
                end = last_observation(open_start, timestamp, open_evidence)
                sessions.append([open_start, end, False, True])
                open_start = open_evidence = timestamp
        elif event_type == "disconnected":
            last_disconnected = timestamp
            if open_start is not None:
                sessions.append([open_start, max(timestamp, open_start), False, False])
                open_start = open_evidence = None
        elif open_start is not None:
            # Cualquier otro evento (p. ej. ip_changed) solo se registra al VER
            # el equipo: cuenta como observacion de la sesion abierta.
            open_evidence = timestamp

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
