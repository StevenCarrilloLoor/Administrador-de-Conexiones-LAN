"""Capa de acceso a datos (repositorios).

Cada repositorio encapsula el SQL de una tabla. No hay logica de red aqui:
recibe datos ya normalizados por el agente y los persiste. Las marcas de tiempo
se almacenan como texto ISO-8601 en UTC.
"""
from __future__ import annotations

import sqlite3
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from . import secret_store
from .database import Database


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Resultado de un upsert de escaneo
# ---------------------------------------------------------------------------
@dataclass
class UpsertResult:
    device_id: int
    is_new: bool
    ip_changed: bool
    previous_ip: Optional[str]
    new_ip: Optional[str]


class DeviceRepository:
    def __init__(self, db: Database):
        self.db = db

    def all(self) -> list[dict]:
        with self.db.connect() as c:
            rows = c.execute("SELECT * FROM devices ORDER BY last_seen DESC").fetchall()
            return [dict(r) for r in rows]

    def get(self, device_id: int) -> Optional[dict]:
        with self.db.connect() as c:
            return row_to_dict(
                c.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
            )

    def get_many(self, device_ids) -> dict[int, dict]:
        """{id: fila} de los dispositivos pedidos que existen (una consulta)."""
        ids = sorted({int(value) for value in device_ids})
        if not ids:
            return {}
        with self.db.connect() as c:
            rows = c.execute(
                f"SELECT * FROM devices WHERE id IN ({','.join('?' * len(ids))})", ids,
            ).fetchall()
        return {int(row["id"]): dict(row) for row in rows}

    def get_by_mac(self, mac: str) -> Optional[dict]:
        with self.db.connect() as c:
            return row_to_dict(
                c.execute("SELECT * FROM devices WHERE mac = ?", (mac,)).fetchone()
            )

    def count(self) -> int:
        with self.db.connect() as c:
            return int(c.execute("SELECT COUNT(*) FROM devices").fetchone()[0])

    def upsert_seen(
        self,
        mac: str,
        ip: Optional[str],
        hostname: Optional[str],
        vendor: Optional[str],
        device_type: Optional[str],
        is_random_mac: bool,
        seen_at: Optional[datetime] = None,
    ) -> UpsertResult:
        """Inserta o actualiza un dispositivo a partir de una observacion de escaneo.

        No sobreescribe hostname/vendor validos con valores nulos, ni pisa el
        vendor si ya existia (el OUI es estable). Devuelve si es nuevo y si cambio
        de IP para que el servicio de escaneo genere los eventos correspondientes.
        """
        now = seen_at or utcnow()
        now_s = iso(now)
        with self.db.connect() as c:
            existing = c.execute("SELECT * FROM devices WHERE mac = ?", (mac,)).fetchone()
            if existing is None:
                cur = c.execute(
                    """
                    INSERT INTO devices
                        (mac, ip, hostname, vendor, device_type, is_random_mac,
                         first_seen, last_seen)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (mac, ip, hostname, vendor, device_type,
                     1 if is_random_mac else 0, now_s, now_s),
                )
                return UpsertResult(int(cur.lastrowid), True, False, None, ip)

            prev_ip = existing["ip"]
            ip_changed = bool(ip) and prev_ip != ip
            new_hostname = hostname or existing["hostname"]
            new_vendor = existing["vendor"] or vendor
            new_type = device_type or existing["device_type"]
            c.execute(
                """
                UPDATE devices
                   SET ip = COALESCE(?, ip),
                       hostname = ?,
                       vendor = ?,
                       device_type = ?,
                       last_seen = ?
                 WHERE id = ?
                """,
                (ip, new_hostname, new_vendor, new_type, now_s, existing["id"]),
            )
            return UpsertResult(int(existing["id"]), False, ip_changed, prev_ip, ip)

    def update_meta(
        self,
        device_id: int,
        custom_name: Optional[str] = None,
        device_group: Optional[str] = None,
    ) -> Optional[dict]:
        sets, params = [], []
        if custom_name is not None:
            sets.append("custom_name = ?"); params.append(custom_name or None)
        if device_group is not None:
            sets.append("device_group = ?"); params.append(device_group or None)
        if not sets:
            return self.get(device_id)
        params.append(device_id)
        with self.db.connect() as c:
            c.execute(f"UPDATE devices SET {', '.join(sets)} WHERE id = ?", params)
        return self.get(device_id)

    def set_blocked(self, device_id: int, blocked: bool) -> None:
        with self.db.connect() as c:
            c.execute("UPDATE devices SET is_blocked = ? WHERE id = ?",
                      (1 if blocked else 0, device_id))

    def set_bandwidth_limit(self, device_id: int, kbps: Optional[int]) -> None:
        with self.db.connect() as c:
            c.execute("UPDATE devices SET bandwidth_limit_kbps = ? WHERE id = ?",
                      (kbps, device_id))

    def set_watched(self, device_id: int, watched: bool) -> None:
        with self.db.connect() as c:
            c.execute("UPDATE devices SET is_watched = ? WHERE id = ?",
                      (1 if watched else 0, device_id))

    def vendor_breakdown(self) -> list[dict]:
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT COALESCE(vendor, 'Desconocido') AS vendor, COUNT(*) AS n
                  FROM devices GROUP BY COALESCE(vendor, 'Desconocido')
                 ORDER BY n DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]


class DeviceProfileRepository:
    """Persistencia de identidad detectada, con evidencia serializada y auditable."""

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _decode(row: Optional[sqlite3.Row]) -> Optional[dict]:
        if row is None:
            return None
        out = dict(row)
        for key in ("evidence_json", "services_json", "open_ports_json"):
            public = key.removesuffix("_json")
            try:
                out[public] = json.loads(out.pop(key) or "[]")
            except (TypeError, ValueError):
                out[public] = []
        return out

    def get(self, device_id: int) -> Optional[dict]:
        with self.db.connect() as c:
            return self._decode(c.execute(
                "SELECT * FROM device_profiles WHERE device_id = ?", (device_id,)
            ).fetchone())

    def map_all(self) -> dict[int, dict]:
        with self.db.connect() as c:
            rows = c.execute("SELECT * FROM device_profiles").fetchall()
        return {int(row["device_id"]): self._decode(row) for row in rows}

    def map_for(self, device_ids) -> dict[int, dict]:
        """Como `map_all`, pero solo de los equipos pedidos: decodificar el JSON
        de evidencias de TODOS para nombrar 40 alertas era la mitad del coste."""
        ids = sorted({int(value) for value in device_ids})
        if not ids:
            return {}
        with self.db.connect() as c:
            rows = c.execute(
                f"SELECT * FROM device_profiles WHERE device_id IN ({','.join('?' * len(ids))})",
                ids,
            ).fetchall()
        return {int(row["device_id"]): self._decode(row) for row in rows}

    def upsert(self, device_id: int, *, detected_name: Optional[str] = None,
               manufacturer: Optional[str] = None, model: Optional[str] = None,
               detected_type: Optional[str] = None, confidence: int = 0,
               evidence: Optional[list] = None, services: Optional[list] = None,
               open_ports: Optional[list[int]] = None,
               identified_at: Optional[datetime] = None) -> dict:
        when = iso(identified_at or utcnow())
        with self.db.connect() as c:
            c.execute(
                """
                INSERT INTO device_profiles
                    (device_id, detected_name, manufacturer, model, detected_type,
                     confidence, evidence_json, services_json, open_ports_json,
                     last_identified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    detected_name=excluded.detected_name,
                    manufacturer=excluded.manufacturer,
                    model=excluded.model,
                    detected_type=excluded.detected_type,
                    confidence=excluded.confidence,
                    evidence_json=excluded.evidence_json,
                    services_json=excluded.services_json,
                    open_ports_json=excluded.open_ports_json,
                    last_identified=excluded.last_identified
                """,
                (device_id, detected_name, manufacturer, model, detected_type,
                 max(0, min(100, int(confidence))),
                 json.dumps(evidence or [], ensure_ascii=False),
                 json.dumps(services or [], ensure_ascii=False),
                 json.dumps(open_ports or []), when),
            )
        return self.get(device_id)


class DeviceMetricRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, device_id: int, *, reachable: bool,
            latency_ms: Optional[float], packet_loss_pct: Optional[float],
            source: str = "icmp", ts: Optional[datetime] = None) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                """INSERT INTO device_metrics
                   (device_id, timestamp, reachable, latency_ms, packet_loss_pct, source)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (device_id, iso(ts or utcnow()), 1 if reachable else 0,
                 latency_ms, packet_loss_pct, source),
            )
            return int(cur.lastrowid)

    def latest_map(self, device_id: Optional[int] = None) -> dict[int, dict]:
        """Ultima medicion de cada dispositivo (o de uno solo).

        Se resuelve con una busqueda indexada POR DISPOSITIVO en vez de agrupar la
        tabla entera: `device_metrics` acumula una fila por equipo y por minuto, de
        modo que el GROUP BY global recorria cientos de miles de filas en cada
        refresco del panel. Ahora usa idx_metrics_device_time. [rendimiento]
        """
        query = """
            SELECT m.* FROM devices d
            JOIN device_metrics m ON m.id = (
                SELECT m2.id FROM device_metrics m2
                 WHERE m2.device_id = d.id
                 ORDER BY m2.timestamp DESC, m2.id DESC
                 LIMIT 1
            )
        """
        params: list[Any] = []
        if device_id is not None:
            query += " WHERE d.id = ?"
            params.append(int(device_id))
        with self.db.connect() as c:
            rows = c.execute(query, params).fetchall()
        result = {}
        for row in rows:
            item = dict(row)
            item["reachable"] = bool(item["reachable"])
            result[int(item["device_id"])] = item
        return result

    def recent(self, *, hours: int = 24, device_id: Optional[int] = None) -> list[dict]:
        cutoff = iso(utcnow() - timedelta(hours=max(1, min(24 * 30, hours))))
        query = "SELECT * FROM device_metrics WHERE timestamp >= ?"
        params: list[Any] = [cutoff]
        if device_id is not None:
            query += " AND device_id = ?"
            params.append(device_id)
        query += " ORDER BY timestamp ASC"
        with self.db.connect() as c:
            rows = c.execute(query, params).fetchall()
        return [{**dict(row), "reachable": bool(row["reachable"])} for row in rows]

    def series(self, device_id: int, *, hours: int = 24,
               buckets: int = 96) -> dict:
        """Serie temporal agregada de la salud de un dispositivo.

        La aplicacion ya guardaba una medicion por minuto y por equipo, pero solo
        mostraba la ultima y un ranking: el historial estaba desperdiciado. Aqui se
        agrega en tramos de igual duracion para poder dibujarlo sin mandar miles de
        puntos al navegador.

        Un tramo SIN muestras devuelve `null` en vez de cero: un equipo apagado no
        tiene latencia 0 ms, y rellenarlo con ceros dibujaria una linea que miente.
        """
        hours = max(1, min(24 * 30, int(hours)))
        buckets = max(6, min(500, int(buckets)))
        end = utcnow()
        start = end - timedelta(hours=hours)
        span = (end - start).total_seconds() / buckets

        with self.db.connect() as c:
            rows = c.execute(
                """SELECT timestamp, reachable, latency_ms, packet_loss_pct
                     FROM device_metrics
                    WHERE device_id = ? AND timestamp >= ?
                    ORDER BY timestamp ASC""",
                (int(device_id), iso(start)),
            ).fetchall()

        acc: list[dict] = [
            {"latencias": [], "alcanzables": 0, "muestras": 0, "perdidas": []}
            for _ in range(buckets)
        ]
        todas_latencias: list[float] = []
        for row in rows:
            when = parse_iso(row["timestamp"])
            if when is None:
                continue
            index = int((when - start).total_seconds() // span) if span > 0 else 0
            if index < 0 or index >= buckets:
                continue
            slot = acc[index]
            slot["muestras"] += 1
            if row["reachable"]:
                slot["alcanzables"] += 1
                if row["latency_ms"] is not None:
                    slot["latencias"].append(float(row["latency_ms"]))
                    todas_latencias.append(float(row["latency_ms"]))
            if row["packet_loss_pct"] is not None:
                slot["perdidas"].append(float(row["packet_loss_pct"]))

        puntos = []
        for index, slot in enumerate(acc):
            marca = start + timedelta(seconds=span * (index + 0.5))
            latencias = slot["latencias"]
            puntos.append({
                "t": iso(marca),
                "samples": slot["muestras"],
                "latency_ms": round(sum(latencias) / len(latencias), 2) if latencias else None,
                "latency_min_ms": round(min(latencias), 2) if latencias else None,
                "latency_max_ms": round(max(latencias), 2) if latencias else None,
                "availability_pct": (
                    round(100.0 * slot["alcanzables"] / slot["muestras"], 1)
                    if slot["muestras"] else None
                ),
                "packet_loss_pct": (
                    round(sum(slot["perdidas"]) / len(slot["perdidas"]), 1)
                    if slot["perdidas"] else None
                ),
            })

        con_datos = [p for p in puntos if p["latency_ms"] is not None]
        total = sum(p["samples"] for p in puntos)
        alcanzables = sum(s["alcanzables"] for s in acc)

        def percentil(valores: list[float], fraccion: float) -> Optional[float]:
            """Percentil sobre las muestras CRUDAS, no sobre los promedios.

            La media suaviza justo lo que molesta al usar la red: un pico de
            300 ms cada tanto desaparece dentro de un promedio de 12 ms. La
            mediana describe el dia a dia y el p95 describe lo malo que llega a
            ponerse, que es lo que se percibe como "va lento a ratos".
            """
            if not valores:
                return None
            ordenados = sorted(valores)
            posicion = min(len(ordenados) - 1,
                           max(0, int(round(fraccion * (len(ordenados) - 1)))))
            return round(ordenados[posicion], 2)

        return {
            "device_id": int(device_id),
            "hours": hours,
            "bucket_seconds": int(span),
            "points": puntos,
            "summary": {
                "samples": total,
                "availability_pct": round(100.0 * alcanzables / total, 1) if total else None,
                "avg_latency_ms": (
                    round(sum(todas_latencias) / len(todas_latencias), 2)
                    if todas_latencias else None
                ),
                "p50_latency_ms": percentil(todas_latencias, 0.50),
                "p95_latency_ms": percentil(todas_latencias, 0.95),
                "max_latency_ms": (
                    round(max(p["latency_max_ms"] for p in con_datos), 2)
                    if con_datos else None
                ),
                "gaps": sum(1 for p in puntos if p["samples"] == 0),
            },
        }

    def summaries(self, *, hours: int = 24) -> list[dict]:
        """Resumen de salud por equipo en la ventana pedida.

        Sin estadisticas (no se ejecuta ANALYZE), SQLite recorria ENTERO el indice
        (device_id, timestamp) y descartaba lo que quedaba fuera de la ventana: con
        una semana de retencion leia siete veces mas filas de las necesarias. Por
        fecha leia solo la ventana, pero tenia que ordenar 78k filas para agrupar.
        Aqui se recorre equipo a equipo SOLO su tramo de la ventana, que ya sale
        agrupado: 201 ms -> 54 ms con 544k mediciones (mediana intercalada, mismo
        resultado fila a fila). [rendimiento]
        """
        cutoff = iso(utcnow() - timedelta(hours=max(1, min(24 * 30, hours))))
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT d.id AS device_id, COUNT(*) AS samples,
                       ROUND(AVG(CASE WHEN m.reachable=1 THEN m.latency_ms END), 2)
                           AS avg_latency_ms,
                       ROUND(MAX(m.latency_ms), 2) AS max_latency_ms,
                       ROUND(100.0 * AVG(m.reachable), 1) AS availability_pct,
                       ROUND(AVG(m.packet_loss_pct), 1) AS avg_loss_pct
                  FROM devices d
                  JOIN device_metrics m INDEXED BY idx_metrics_device_time
                    ON m.device_id = d.id AND m.timestamp >= ?
                 GROUP BY d.id
                """, (cutoff,)
            ).fetchall()
        return [dict(row) for row in rows]

    def prune_older_than(self, days: int = 7) -> int:
        cutoff = iso(utcnow() - timedelta(days=max(1, days)))
        with self.db.connect() as c:
            cur = c.execute("DELETE FROM device_metrics WHERE timestamp < ?", (cutoff,))
            return int(cur.rowcount)


class RouterTrafficRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, *, rx_bytes: Optional[int], tx_bytes: Optional[int], source: str,
            router_ip: Optional[str], model: Optional[str],
            ts: Optional[datetime] = None) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                """INSERT INTO router_traffic_samples
                   (timestamp, rx_bytes, tx_bytes, source, router_ip, model)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (iso(ts or utcnow()), rx_bytes, tx_bytes, source, router_ip, model),
            )
            return int(cur.lastrowid)

    def latest(self, limit: int = 2) -> list[dict]:
        with self.db.connect() as c:
            return [dict(row) for row in c.execute(
                "SELECT * FROM router_traffic_samples ORDER BY id DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()]


class ConnectionEventRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, device_id: int, event_type: str,
            detail: Optional[str] = None, ts: Optional[datetime] = None) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                "INSERT INTO connection_events (device_id, event_type, detail, timestamp)"
                " VALUES (?, ?, ?, ?)",
                (device_id, event_type, detail, iso(ts or utcnow())),
            )
            return int(cur.lastrowid)

    def list_for_device(self, device_id: int, limit: int = 100) -> list[dict]:
        # Desempate por id: dos eventos del mismo escaneo comparten marca de
        # tiempo y, sin el, su orden dependia del plan de la consulta.
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT * FROM connection_events WHERE device_id = ?"
                " ORDER BY timestamp DESC, id DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def map_by_device(self, window_days: Optional[int] = None) -> dict[int, list[dict]]:
        """Eventos agrupados por dispositivo, en orden cronologico.

        Con `window_days` se traen solo los eventos recientes MAS el ultimo evento
        anterior a la ventana de cada dispositivo. Ese evento de arrastre es lo que
        permite saber si la sesion ya estaba abierta antes del corte, asi que la
        hora de conexion que muestra el panel sigue siendo exacta aunque el equipo
        lleve semanas encendido. Evita materializar todo el historial de la red en
        cada refresco. Sin ventana devuelve todo lo retenido. [rendimiento]
        """
        if window_days is None:
            query = "SELECT * FROM connection_events ORDER BY device_id, timestamp, id"
            params: list[Any] = []
        else:
            cutoff = iso(utcnow() - timedelta(days=max(1, int(window_days))))
            # El evento de arrastre se busca POR DISPOSITIVO con el indice
            # (device_id, timestamp DESC, id DESC): una busqueda O(log n) por equipo.
            # La version anterior numeraba con ROW_NUMBER() TODO el historial previo
            # a la ventana en cada refresco: 7,7 ms frente a 0,97 ms con 30 dias de
            # eventos (9135 filas), mismo resultado fila a fila. [rendimiento]
            query = """
                SELECT id, device_id, event_type, detail, timestamp
                  FROM connection_events
                 WHERE timestamp >= ?
                UNION ALL
                SELECT e.id, e.device_id, e.event_type, e.detail, e.timestamp
                  FROM devices d
                  JOIN connection_events e ON e.id = (
                       SELECT e2.id FROM connection_events e2
                        WHERE e2.device_id = d.id AND e2.timestamp < ?
                        ORDER BY e2.timestamp DESC, e2.id DESC
                        LIMIT 1
                  )
                 ORDER BY 2, 5, 1
            """
            params = [cutoff, cutoff]
        with self.db.connect() as c:
            rows = c.execute(query, params).fetchall()
        result: dict[int, list[dict]] = {}
        for row in rows:
            item = dict(row)
            result.setdefault(int(item["device_id"]), []).append(item)
        return result

    def recent(self, limit: int = 200) -> list[dict]:
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT * FROM connection_events ORDER BY timestamp DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def last_of_type(self, device_ids: list[int], event_type: str) -> dict[int, str]:
        """Marca del ultimo evento `event_type` de cada dispositivo pedido.

        Una busqueda indexada por equipo; sirve para decir DESDE CUANDO esta
        caido un vigilado sin reconstruir todas sus sesiones.
        """
        ids = sorted({int(value) for value in device_ids})
        if not ids:
            return {}
        with self.db.connect() as c:
            rows = c.execute(
                f"""
                SELECT d.id AS device_id,
                       (SELECT e.timestamp FROM connection_events e
                         WHERE e.device_id = d.id AND e.event_type = ?
                         ORDER BY e.timestamp DESC, e.id DESC LIMIT 1) AS at
                  FROM devices d
                 WHERE d.id IN ({','.join('?' * len(ids))})
                """,
                [event_type, *ids],
            ).fetchall()
        return {int(row["device_id"]): row["at"] for row in rows if row["at"]}

    def prune_older_than(self, days: int) -> int:
        """Purga eventos viejos sin perder el inicio de una sesion aun activa."""
        cutoff = iso(utcnow() - timedelta(days=max(1, days)))
        with self.db.connect() as c:
            # Conservar el ultimo evento de presencia si es "connected": puede ser
            # el inicio de una sesion que lleva mas que la ventana de retencion.
            cur = c.execute(
                """
                DELETE FROM connection_events
                 WHERE timestamp < ?
                   AND id NOT IN (
                       SELECT id FROM (
                           SELECT id, event_type,
                                  ROW_NUMBER() OVER (
                                      PARTITION BY device_id
                                      ORDER BY timestamp DESC, id DESC
                                  ) AS rn
                             FROM connection_events
                            WHERE event_type IN ('connected', 'disconnected')
                       ) latest
                       WHERE rn = 1 AND event_type = 'connected'
                   )
                """,
                (cutoff,),
            )
            return cur.rowcount


class AlertRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, alert_type: str, message: str, device_id: Optional[int] = None,
            severity: str = "info", ts: Optional[datetime] = None) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                "INSERT INTO alerts (alert_type, device_id, message, severity, timestamp)"
                " VALUES (?, ?, ?, ?, ?)",
                (alert_type, device_id, message, severity, iso(ts or utcnow())),
            )
            return int(cur.lastrowid)

    SEVERITIES = ("info", "warning", "critical")

    def list_recent(self, limit: int = 100, include_ack: bool = True) -> list[dict]:
        return self.query(limit=limit, acknowledged=None if include_ack else False)

    def query(self, *, limit: Optional[int] = 100, acknowledged: Optional[bool] = None,
              severities: Optional[list[str]] = None,
              alert_types: Optional[list[str]] = None,
              device_id: Optional[int] = None) -> list[dict]:
        """Alertas filtradas, de la mas reciente a la mas antigua.

        `acknowledged`: None = todas, False = sin leer, True = ya vistas.
        `limit=None` devuelve todas las que cumplan (la agrupacion las necesita
        enteras; las no leidas tienen techo por `prune_excess`).
        """
        condiciones: list[str] = []
        params: list[Any] = []
        if acknowledged is not None:
            condiciones.append("acknowledged = ?")
            params.append(1 if acknowledged else 0)
        if severities:
            condiciones.append(f"severity IN ({','.join('?' * len(severities))})")
            params.extend(severities)
        if alert_types:
            condiciones.append(f"alert_type IN ({','.join('?' * len(alert_types))})")
            params.extend(alert_types)
        if device_id is not None:
            condiciones.append("device_id = ?")
            params.append(int(device_id))
        q = "SELECT * FROM alerts"
        if condiciones:
            q += " WHERE " + " AND ".join(condiciones)
        # Desempate por id: el escaner registra varias alertas con la misma marca.
        q += " ORDER BY timestamp DESC, id DESC"
        if limit is not None:
            q += " LIMIT ?"
            params.append(max(1, int(limit)))
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q, params).fetchall()]

    def unack_by_severity(self) -> dict[str, int]:
        """Alertas sin leer por severidad, con las tres claves siempre presentes."""
        out = {name: 0 for name in self.SEVERITIES}
        with self.db.connect() as c:
            for row in c.execute(
                "SELECT severity, COUNT(*) AS n FROM alerts"
                " WHERE acknowledged = 0 GROUP BY severity"
            ).fetchall():
                out[str(row["severity"])] = int(row["n"])
        return out

    def acknowledge(self, alert_id: int) -> bool:
        with self.db.connect() as c:
            cur = c.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
            return cur.rowcount > 0

    def acknowledge_many(self, *, alert_ids: Optional[list[int]] = None,
                         alert_type: Optional[str] = None,
                         device_id: Optional[int] = None) -> int:
        """Marca como vistas varias alertas de una vez. Devuelve cuantas cambiaron.

        Sin esto, "marcar todas" desde el panel lanzaba una peticion HTTP y una
        transaccion por alerta: con las 131 acumuladas de una red real eso son 131
        viajes al servidor. Aqui es un solo UPDATE.
        """
        condiciones = ["acknowledged = 0"]
        params: list[Any] = []
        if alert_ids is not None:
            unicos = sorted({int(value) for value in alert_ids})
            if not unicos:
                return 0
            condiciones.append(f"id IN ({','.join('?' * len(unicos))})")
            params.extend(unicos)
        if alert_type:
            condiciones.append("alert_type = ?")
            params.append(alert_type)
        if device_id is not None:
            condiciones.append("device_id = ?")
            params.append(int(device_id))
        with self.db.connect() as c:
            cur = c.execute(
                f"UPDATE alerts SET acknowledged = 1 WHERE {' AND '.join(condiciones)}",
                params,
            )
            return int(cur.rowcount)

    def unack_count(self) -> int:
        with self.db.connect() as c:
            return int(c.execute("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0").fetchone()[0])

    def prune_older_than(self, days: int) -> int:
        """Borra alertas YA VISTAS con antiguedad mayor a `days` dias (conserva las no
        leidas sin importar su edad, para no perder avisos). Devuelve filas borradas. [M2]"""
        cutoff = iso(utcnow() - timedelta(days=max(1, days)))
        with self.db.connect() as c:
            cur = c.execute(
                "DELETE FROM alerts WHERE acknowledged = 1 AND timestamp < ?", (cutoff,))
            return cur.rowcount

    def prune_excess(self, keep: int = 2000) -> int:
        """Cota superior de alertas SIN LEER, conservando las mas recientes.

        Las no leidas se conservaban sin limite de edad para no perder avisos; en
        una red con moviles que rotan su MAC eso podia crecer sin techo si el
        usuario nunca las marca como vistas. Se conservan las `keep` mas nuevas,
        que son justamente las que aportan informacion. [retencion]
        """
        keep = max(100, int(keep))
        with self.db.connect() as c:
            cur = c.execute(
                """
                DELETE FROM alerts
                 WHERE acknowledged = 0
                   AND id NOT IN (
                       SELECT id FROM alerts WHERE acknowledged = 0
                        ORDER BY timestamp DESC, id DESC LIMIT ?
                   )
                """,
                (keep,),
            )
            return cur.rowcount


class RuleRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, rule_type: str, device_id: Optional[int] = None,
            device_group: Optional[str] = None, limit_kbps: Optional[int] = None,
            schedule_start: Optional[str] = None, schedule_end: Optional[str] = None,
            days_of_week: Optional[str] = None, active: bool = True) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                """
                INSERT INTO rules
                    (device_id, device_group, rule_type, limit_kbps,
                     schedule_start, schedule_end, days_of_week, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (device_id, device_group, rule_type, limit_kbps,
                 schedule_start, schedule_end, days_of_week,
                 1 if active else 0, iso(utcnow())),
            )
            return int(cur.lastrowid)

    def all(self, active_only: bool = False) -> list[dict]:
        q = "SELECT * FROM rules"
        if active_only:
            q += " WHERE active = 1"
        q += " ORDER BY created_at DESC, id DESC"
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q).fetchall()]

    def count(self) -> int:
        with self.db.connect() as c:
            return int(c.execute("SELECT COUNT(*) FROM rules").fetchone()[0])

    def get(self, rule_id: int) -> Optional[dict]:
        with self.db.connect() as c:
            return row_to_dict(
                c.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            )

    def find_active(self, rule_type: str, *, device_id: Optional[int] = None,
                    device_group: Optional[str] = None) -> Optional[dict]:
        with self.db.connect() as c:
            return row_to_dict(c.execute(
                """
                SELECT * FROM rules
                 WHERE rule_type = ? AND active = 1
                   AND ((? IS NOT NULL AND device_id = ?)
                     OR (? IS NOT NULL AND device_group = ?))
                 ORDER BY created_at DESC LIMIT 1
                """,
                (rule_type, device_id, device_id, device_group, device_group),
            ).fetchone())

    def delete_for_device(self, rule_type: str, device_id: int) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                "DELETE FROM rules WHERE rule_type = ? AND device_id = ?",
                (rule_type, device_id),
            )
            return int(cur.rowcount)

    def delete(self, rule_id: int) -> bool:
        with self.db.connect() as c:
            cur = c.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0


class SettingsRepository:
    # Claves cuyo valor es un secreto y se guarda cifrado en reposo (ver secret_store).
    SECRET_KEYS = frozenset({
        "auth_secret",
        "notif_telegram_token",
        "notif_smtp_password",
    })

    def __init__(self, db: Database):
        self.db = db

    def get_secret(self, key: str, default: str = "") -> str:
        """Lee un secreto descifrandolo. Acepta valores antiguos en texto plano."""
        raw = self.get(key)
        if raw in (None, ""):
            return default
        return secret_store.unprotect(raw) or default

    def set_secret(self, key: str, value: str) -> None:
        """Guarda un secreto cifrado con la proteccion de datos del sistema."""
        self.set(key, secret_store.protect(value))

    def has_secret(self, key: str) -> bool:
        return bool(self.get(key))

    def get(self, key: str, default: Any = None) -> Any:
        with self.db.connect() as c:
            row = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else default

    def set(self, key: str, value: str) -> None:
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def all(self) -> dict:
        with self.db.connect() as c:
            return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings").fetchall()}
