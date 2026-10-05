"""Presencia diaria: dias locales, reparto por dia y forma de las respuestas.

Logica pura, sin red ni SQL: el escaner y la API le pasan los datos ya leidos.
Asi se puede probar con una zona horaria inyectada en vez de depender de la de
la maquina.

Tres ideas que no hay que mezclar:

* ``online``    el escaner tenia al equipo en linea.
* ``observed``  se podia saber si estaba o no (en linea, o ausente en una red
                LOCAL barrida con fiabilidad). Lo que no es observado es "sin
                datos": la app cerrada, la PC suspendida o una red que no se
                pudo mirar NO son ausencias.
* ``estimado``  dia reconstruido del historial de eventos anterior al registro
                diario: se sabe cuanto se le vio, no cuanto se miro.
"""
from __future__ import annotations

import ipaddress
from datetime import date, datetime, timedelta, timezone, tzinfo
from functools import lru_cache
from typing import Iterable, Iterator, Optional

from db.repositories import parse_iso

# Un dia con menos de 10 minutos observados no da para un porcentaje honesto;
# una ventana, con menos de una hora; un ranking entre equipos, con menos de un dia.
MIN_OBSERVED_DAY_SECONDS = 600
MIN_OBSERVED_WINDOW_SECONDS = 3600
MIN_OBSERVED_RANKING_SECONDS = 86400
# Ventanas que el panel resume siempre que quepan en los dias pedidos.
SUMMARY_WINDOWS = (30, 90)


# --------------------------------------------------------------------------- #
# Dias locales
# --------------------------------------------------------------------------- #
def local_day(moment: datetime, tz: Optional[tzinfo] = None) -> str:
    """Dia local (AAAA-MM-DD) de un instante. ``tz=None`` = zona de la PC.

    Una marca como 2026-08-01T22:30:41+00:00 es el 1 de agosto en UTC-5 y ya el
    2 de agosto en UTC+2: el dia depende de DONDE esta la PC, no de UTC.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).date().isoformat()


def shift_day(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def day_start(day: str, tz: Optional[tzinfo] = None) -> datetime:
    """Medianoche local de ``day`` como instante UTC."""
    naive = datetime.combine(date.fromisoformat(day), datetime.min.time())
    # Sin zona explicita, astimezone() interpreta la hora ingenua como local y
    # aplica el horario de verano que tocara ESE dia.
    local = naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()
    return local.astimezone(timezone.utc)


def day_bounds(day: str, tz: Optional[tzinfo] = None) -> tuple[datetime, datetime]:
    """[inicio, fin) del dia local en UTC (23, 24 o 25 horas segun el cambio de hora)."""
    return day_start(day, tz), day_start(shift_day(day, 1), tz)


def last_days(today: str, count: int) -> list[str]:
    """``count`` dias consecutivos que acaban en ``today``, del mas antiguo a hoy."""
    end = date.fromisoformat(today)
    return [(end - timedelta(days=offset)).isoformat()
            for offset in range(max(1, int(count)) - 1, -1, -1)]


def split_by_day(start: datetime, end: datetime,
                 tz: Optional[tzinfo] = None) -> Iterator[tuple[str, int]]:
    """Reparte [start, end) entre los dias locales que toca: (dia, milisegundos)."""
    cursor = start
    while cursor < end:
        day = local_day(cursor, tz)
        boundary = day_start(shift_day(day, 1), tz)
        if boundary <= cursor:                 # zona sin medianoche ese dia
            boundary = cursor + timedelta(days=1)
        stop = min(end, boundary)
        yield day, int(round((stop - cursor).total_seconds() * 1000))
        cursor = stop


# --------------------------------------------------------------------------- #
# Reconstruccion del historial previo
# --------------------------------------------------------------------------- #
def estimate_days(sessions: Iterable[dict], *, now: datetime, before_day: str,
                  tz: Optional[tzinfo] = None) -> dict[str, int]:
    """Milisegundos en linea por dia local, solo de dias ANTERIORES a ``before_day``.

    Recibe las sesiones de ``analyze_presence``. Una sesion sin duracion no
    aporta nada: sin tiempo visto no hay fila que guardar.
    """
    limit = min(now, day_start(before_day, tz))
    totals: dict[str, int] = {}
    for session in sessions:
        start = parse_iso(session.get("connected_at"))
        if start is None:
            continue
        end = min(parse_iso(session.get("disconnected_at")) or now, limit)
        if end <= start:
            continue
        for day, amount in split_by_day(start, end, tz):
            if day < before_day and amount > 0:
                totals[day] = totals.get(day, 0) + amount
    for day, amount in totals.items():
        first, last = day_bounds(day, tz)
        totals[day] = min(amount, int((last - first).total_seconds() * 1000))
    return totals


# --------------------------------------------------------------------------- #
# Salud diaria
# --------------------------------------------------------------------------- #
def _percentile(ordered: list[float], fraction: float) -> Optional[float]:
    """Mismo criterio que DeviceMetricRepository.series: sobre muestras crudas."""
    if not ordered:
        return None
    position = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return round(ordered[position], 2)


def aggregate_health(rows: Iterable) -> dict[int, tuple]:
    """Resume las muestras de UN dia: {device_id: (samples, icmp_ok, tcp_ok, silent, p50, p95, max)}.

    ``rows``: (device_id, source, reachable, latency_ms). Con el mismo criterio
    que DeviceHealthService.summaries: 'icmp' con respuesta, 'tcp'/'tcp-routed'
    con respuesta y 'presence' sin respuesta. La latencia solo cuenta en las
    muestras que respondieron.
    """
    acc: dict[int, list] = {}
    for device_id, source, reachable, latency in rows:
        item = acc.get(device_id)
        if item is None:
            item = acc[device_id] = [0, 0, 0, 0, []]
        item[0] += 1
        if reachable:
            if source == "icmp":
                item[1] += 1
            elif source in ("tcp", "tcp-routed"):
                item[2] += 1
            if latency is not None:
                item[4].append(float(latency))
        elif source == "presence":
            item[3] += 1
    output: dict[int, tuple] = {}
    for device_id, (samples, icmp_ok, tcp_ok, silent, latencies) in acc.items():
        latencies.sort()
        output[int(device_id)] = (
            samples, icmp_ok, tcp_ok, silent,
            _percentile(latencies, 0.50), _percentile(latencies, 0.95),
            round(latencies[-1], 2) if latencies else None,
        )
    return output


# --------------------------------------------------------------------------- #
# Identidad de red: en que red se puede afirmar la ausencia de un equipo
# --------------------------------------------------------------------------- #
def network_spec(observed: Iterable[tuple]) -> str:
    """Texto estable de las redes locales observadas en un ciclo.

    ``observed``: (red, MAC del gateway o None). Sale "cidr@MAC" (o solo "cidr"
    si la red no tiene un gateway identificable), ordenado y unido por comas: es
    lo que se guarda en ``scan_runs.networks`` y lo que decide si un tramo se
    alarga o se parte.
    """
    items = sorted(
        f"{network}@{str(gateway).upper()}" if gateway else str(network)
        for network, gateway in observed
    )
    return ",".join(items)


@lru_cache(maxsize=512)
def parse_networks(spec: str) -> tuple:
    """Inverso de ``network_spec``: ((red, MAC del gateway o None), ...)."""
    pairs = []
    for item in str(spec or "").split(","):
        cidr, _, gateway = item.strip().partition("@")
        if not cidr:
            continue
        try:
            pairs.append((ipaddress.ip_network(cidr, strict=False), gateway.upper() or None))
        except ValueError:
            continue
    return tuple(pairs)


def absence_provable(observed: Iterable[tuple], ip: Optional[str],
                     gateway_mac: Optional[str]) -> bool:
    """Si NO ver a un equipo, con estas redes observadas, prueba que no esta.

    Hace falta una IP valida dentro de una red LOCAL observada y que esa red sea
    la MISMA red fisica en la que se vio al equipo por ultima vez: el rango no
    basta (192.168.0.0/24 se repite en medio mundo), asi que se compara la MAC
    del gateway. Si la red observada tiene gateway identificado y el del equipo
    no coincide o no se conoce todavia, no se afirma nada: es "sin datos". Una
    red sin gateway identificable se queda con el criterio del rango.
    """
    try:
        address = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    known = str(gateway_mac).upper() if gateway_mac else None
    for network, gateway in observed:
        if address in network and (gateway is None or gateway == known):
            return True
    return False


# --------------------------------------------------------------------------- #
# Tramos de escaneo: que parte de una ventana se observo de verdad
# --------------------------------------------------------------------------- #
def _merge(spans: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Une tramos solapados o contiguos, ordenados por inicio."""
    merged: list[list[datetime]] = []
    for first, last in sorted(spans):
        if last <= first:
            continue
        if merged and first <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return [(first, last) for first, last in merged]


def intersect_spans(a: list[tuple[datetime, datetime]],
                    b: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Tramos comunes a dos listas (cada una sin solapes internos)."""
    common = []
    for a_first, a_last in a:
        for b_first, b_last in b:
            first, last = max(a_first, b_first), min(a_last, b_last)
            if last > first:
                common.append((first, last))
    return _merge(common)


def device_coverage(runs: Iterable[tuple], sessions: Iterable[tuple[datetime, datetime]],
                    start: datetime, end: datetime, *, ip: Optional[str],
                    gateway_mac: Optional[str],
                    live_seconds: float) -> list[tuple[datetime, datetime]]:
    """Tramos de [start, end] en que se pudo saber si ESTE equipo estaba o no.

    ``runs``: (started_at, last_cycle_at, networks) de scan_runs. Que la app
    escaneara no basta: tiene que haber mirado la red del equipo. Cuentan

    * los tramos cuyas redes observadas prueban su ausencia (ver
      ``absence_provable``): alli, no verlo es saber que no estaba;
    * y el tiempo en que se le vio (``sessions``) mientras la app escaneaba: un
      avistamiento vale en cualquier red, tambien en una enrutada.

    Todo lo demas -app cerrada, PC suspendida, la PC en otra red, un barrido
    ciego, un equipo enrutado que calla- es "sin datos". Es el mismo criterio
    con el que el escaner suma ``device_daily``, asi que la barra de 24 h y la
    de 30/90 dias casan salvo, como mucho, un ciclo por baja (un silencio breve
    tras una baja se retiene y cuenta como presencia en ambas; ver _record_daily).

    La cola (entre el ultimo ciclo confirmado y ``end``) se da por en curso si
    ese ciclo es reciente; ver ``observed_spans``.
    """
    parsed = []
    for run in runs:
        first = run[0] if isinstance(run[0], datetime) else parse_iso(run[0])
        last = run[1] if isinstance(run[1], datetime) else parse_iso(run[1])
        if first is None or last is None or last < first:
            continue
        parsed.append([first, last, run[2] if len(run) > 2 else ""])
    if parsed:
        newest = max(parsed, key=lambda item: item[1])
        if 0 <= (end - newest[1]).total_seconds() <= live_seconds:
            newest[1] = end

    def clip(spans):
        return [(max(first, start), min(last, end)) for first, last in spans
                if min(last, end) > max(first, start)]

    scanning = clip(_merge((first, last) for first, last, _ in parsed))
    provable = clip(_merge(
        (first, last) for first, last, networks in parsed
        if absence_provable(parse_networks(networks), ip, gateway_mac)
    ))
    seen = intersect_spans(_merge(sessions), scanning)
    return _merge(provable + seen)


def observed_spans(runs: Iterable[tuple], start: datetime, end: datetime, *,
                   live_seconds: float) -> list[tuple[datetime, datetime]]:
    """Tramos de [start, end] en que la aplicacion estaba escaneando.

    ``runs``: (started_at, last_cycle_at) de scan_runs. Los huecos entre tramos
    se respetan tal cual, por cortos que sean: son justo los intervalos que el
    escaner NO contabilizo (arranque, suspension, salto de reloj), y asi la
    linea de tiempo cuadra con device_daily.

    La unica excepcion es la cola: entre el ultimo ciclo confirmado y ``end``
    aun no ha podido haber otro ciclo. Si ese ultimo ciclo es reciente
    (``live_seconds`` = el tope que el escaner acepta entre dos ciclos), el
    tramo sigue en curso y llega hasta ``end``; el ciclo siguiente lo
    confirmara. Sin esto la barra acabaria siempre en unos segundos "sin datos".
    """
    spans: list[tuple[datetime, datetime]] = []
    for run in runs:
        started_at, last_cycle_at = run[0], run[1]      # el tercero, si viene, son sus redes
        first = started_at if isinstance(started_at, datetime) else parse_iso(started_at)
        last = last_cycle_at if isinstance(last_cycle_at, datetime) else parse_iso(last_cycle_at)
        if first is None or last is None or last < first:
            continue
        spans.append((first, last))
    spans.sort()
    merged: list[list[datetime]] = []
    for first, last in spans:
        if merged and first <= merged[-1][1]:        # solapados (reloj hacia atras)
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    if merged and 0 <= (end - merged[-1][1]).total_seconds() <= live_seconds:
        merged[-1][1] = end
    clipped = []
    for first, last in merged:
        first, last = max(first, start), min(last, end)
        if last > first:
            clipped.append((first, last))
    return clipped


def gaps_between(spans: list[tuple[datetime, datetime]], start: datetime,
                 end: datetime) -> list[tuple[datetime, datetime]]:
    """Complemento de ``spans`` dentro de [start, end] (huecos de al menos 1 s)."""
    gaps = []
    cursor = start
    for first, last in spans:
        if (first - cursor).total_seconds() >= 1:
            gaps.append((cursor, first))
        cursor = max(cursor, last)
    if (end - cursor).total_seconds() >= 1:
        gaps.append((cursor, end))
    return gaps


def merge_spans(spans: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Une tramos solapados o contiguos y los devuelve ordenados."""
    return _merge(spans)


def uncovered(spans: Iterable[tuple[datetime, datetime]], start: datetime,
              end: datetime) -> list[tuple[datetime, datetime]]:
    """Parte de [start, end] que no cubre ninguno de ``spans`` (huecos de 1 s o mas).

    ``spans`` puede venir desordenado y con solapes; se recorta a la ventana.
    """
    if end <= start:
        return []
    clipped = [(max(first, start), min(last, end)) for first, last in spans]
    return gaps_between(_merge(clipped), start, end)


def overlap_seconds(a: list[tuple[datetime, datetime]],
                    b: list[tuple[datetime, datetime]]) -> float:
    """Segundos comunes a dos listas de tramos (cada una sin solapes internos)."""
    total = 0.0
    for a_first, a_last in a:
        for b_first, b_last in b:
            first, last = max(a_first, b_first), min(a_last, b_last)
            if last > first:
                total += (last - first).total_seconds()
    return total


# --------------------------------------------------------------------------- #
# Forma de las respuestas de la API
# --------------------------------------------------------------------------- #
def _pct(part: float, total: float) -> Optional[float]:
    if total <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * part / total)), 1)


def _tenths(part_ms: int, day_seconds: int) -> int:
    """Porcentaje del dia en decimas enteras, recortado a [0, 1000]."""
    if day_seconds <= 0:
        return 0
    return max(0, min(1000, int(round(part_ms / day_seconds))))


def _summary(series: list[dict], raw: list[dict]) -> dict:
    """Resumen de una ventana. ``raw`` lleva los milisegundos sin redondear."""
    observed = sum(item["observed_ms"] for item in raw)
    online = sum(item["online_ms"] for item in raw)
    absent = sum(item["absent_ms"] for item in raw)
    estimated = sum(item["estimated_ms"] for item in raw)
    window = sum(item["day_seconds"] for item in series)
    # Lo anterior a la primera deteccion no es "sin datos": el equipo no existia
    # para la aplicacion. Lo desconocido se mide sobre lo conocido, al segundo.
    known = sum(item["known_seconds"] for item in raw)
    present = [item["day"] for item, extra in zip(series, raw)
               if extra["online_ms"] + extra["estimated_ms"] > 0]
    return {
        "window_days": len(series),
        "window_seconds": window,
        "known_seconds": known,
        "observed_seconds": observed // 1000,
        "online_seconds": online // 1000,
        "absent_seconds": absent // 1000,
        "blocked_seconds": sum(item["blocked_ms"] for item in raw) // 1000,
        "estimated_online_seconds": estimated // 1000,
        "nodata_seconds": max(0, known - observed // 1000 - estimated // 1000),
        "presence_pct": (
            _pct(online, observed)
            if observed // 1000 >= MIN_OBSERVED_WINDOW_SECONDS else None
        ),
        "days_with_data": sum(1 for item in series if item["state"] == "datos"),
        "days_present": len(present),
        "last_present_day": present[-1] if present else None,
    }


def presence_report(device: dict, rows: dict[str, dict], *, days: int, now: datetime,
                    tz: Optional[tzinfo] = None, tracking_since: Optional[str] = None,
                    basis: str = "arp") -> dict:
    """Respuesta de GET /api/devices/{id}/presence.

    ``rows``: {dia: fila de device_daily}. Siempre devuelve ``days`` elementos,
    del mas antiguo a hoy, y en cada uno los tres porcentajes del dia suman 100.
    """
    today = local_day(now, tz)
    first_seen = parse_iso(device.get("first_seen"))
    first_seen_day = local_day(first_seen, tz) if first_seen else None
    series: list[dict] = []
    raw: list[dict] = []
    for day in last_days(today, days):
        is_today = day == today
        first, last = day_bounds(day, tz)
        day_seconds = max(0, int(((now if is_today else last) - first).total_seconds()))
        row = rows.get(day) or {}
        online_ms = int(row.get("online_ms") or 0)
        observed_ms = int(row.get("observed_ms") or 0)
        blocked_ms = int(row.get("blocked_ms") or 0)
        estimated_ms = 0
        if first_seen_day is not None and day < first_seen_day:
            state = "antes_de_conocerse"
            online_ms = observed_ms = blocked_ms = 0
        elif row.get("estimated"):
            # Se sabe cuanto se le vio, no cuanto se miro: lo que no es en linea
            # es "sin datos", nunca ausencia.
            state = "estimado"
            estimated_ms, online_ms, observed_ms, blocked_ms = online_ms, 0, 0, 0
        elif observed_ms // 1000 >= MIN_OBSERVED_DAY_SECONDS or (is_today and observed_ms > 0):
            state = "datos"
        else:
            state = "sin_datos"
        absent_ms = max(0, observed_ms - online_ms)
        # Tiempo del dia desde que se conoce el equipo: el dia de la primera
        # deteccion solo cuenta desde ese instante, no desde la medianoche.
        if state == "antes_de_conocerse":
            known_seconds = 0
        elif first_seen is not None and day == first_seen_day:
            known_seconds = max(0, min(day_seconds, int(
                ((now if is_today else last) - max(first, first_seen)).total_seconds())))
        else:
            known_seconds = day_seconds
        # Nunca menos que lo que consta: un reloj corregido no puede dejar mas
        # tiempo registrado que tiempo conocido.
        known_seconds = max(known_seconds, min(day_seconds, (observed_ms + estimated_ms) // 1000))
        shown_online_ms = online_ms + estimated_ms
        online_tenths = _tenths(shown_online_ms, day_seconds)
        absent_tenths = min(_tenths(absent_ms, day_seconds), 1000 - online_tenths)
        samples = int(row.get("samples") or 0)
        series.append({
            "day": day,
            "is_today": is_today,
            "state": state,
            "day_seconds": day_seconds,
            "online_seconds": shown_online_ms // 1000,
            "absent_seconds": absent_ms // 1000,
            "observed_seconds": observed_ms // 1000,
            "blocked_seconds": blocked_ms // 1000,
            "online_pct_of_day": online_tenths / 10,
            "absent_pct_of_day": absent_tenths / 10,
            "nodata_pct_of_day": (1000 - online_tenths - absent_tenths) / 10,
            "presence_pct": (
                _pct(online_ms, observed_ms)
                if state == "datos" and observed_ms // 1000 >= MIN_OBSERVED_DAY_SECONDS
                else None
            ),
            "connections": int(row.get("connections") or 0),
            "samples": samples,
            "icmp_response_pct": _pct(int(row.get("icmp_ok") or 0), samples),
            "tcp_confirmed_pct": _pct(int(row.get("tcp_ok") or 0), samples),
            "silent_present_pct": _pct(int(row.get("silent") or 0), samples),
            "latency_p50_ms": row.get("latency_p50_ms"),
            "latency_p95_ms": row.get("latency_p95_ms"),
            "latency_max_ms": row.get("latency_max_ms"),
        })
        raw.append({"online_ms": online_ms, "observed_ms": observed_ms,
                    "absent_ms": absent_ms, "blocked_ms": blocked_ms,
                    "estimated_ms": estimated_ms, "known_seconds": known_seconds})
    windows = sorted({window for window in SUMMARY_WINDOWS if window <= days} | {days})
    return {
        "device_id": int(device["id"]),
        "days": days,
        "today": today,
        "tracking_since": tracking_since,
        "first_seen_day": first_seen_day,
        "basis": basis,
        "series": series,
        "summaries": {
            str(window): _summary(series[-window:], raw[-window:]) for window in windows
        },
    }


def ranking_report(rows: Iterable[dict], *, days: int, today: str) -> dict:
    """Respuesta de GET /api/devices/presence: un resumen por equipo."""
    devices = []
    for row in rows:
        observed = int(row.get("observed_ms") or 0)
        online = int(row.get("online_ms") or 0)
        devices.append({
            "device_id": int(row["device_id"]),
            "observed_seconds": observed // 1000,
            "online_seconds": online // 1000,
            "absent_seconds": int(row.get("absent_ms") or 0) // 1000,
            "blocked_seconds": int(row.get("blocked_ms") or 0) // 1000,
            "days_present": int(row.get("days_present") or 0),
            "last_present_day": row.get("last_present_day"),
            "presence_pct": (
                _pct(online, observed)
                if observed // 1000 >= MIN_OBSERVED_RANKING_SECONDS else None
            ),
        })
    return {"days": days, "today": today, "devices": devices}
