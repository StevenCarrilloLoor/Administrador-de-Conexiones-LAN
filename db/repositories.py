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

    def latest_map(self) -> dict[int, dict]:
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT m.* FROM device_metrics m
                JOIN (SELECT device_id, MAX(id) AS max_id FROM device_metrics
                      GROUP BY device_id) latest ON latest.max_id = m.id
                """
            ).fetchall()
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

    def summaries(self, *, hours: int = 24) -> list[dict]:
        cutoff = iso(utcnow() - timedelta(hours=max(1, min(24 * 30, hours))))
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT device_id, COUNT(*) AS samples,
                       ROUND(AVG(CASE WHEN reachable=1 THEN latency_ms END), 2) AS avg_latency_ms,
                       ROUND(MAX(latency_ms), 2) AS max_latency_ms,
                       ROUND(100.0 * AVG(reachable), 1) AS availability_pct,
                       ROUND(AVG(packet_loss_pct), 1) AS avg_loss_pct
                  FROM device_metrics WHERE timestamp >= ?
                 GROUP BY device_id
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
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT * FROM connection_events WHERE device_id = ?"
                " ORDER BY timestamp DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def map_by_device(self) -> dict[int, list[dict]]:
        """Todos los eventos retenidos, agrupados y en orden cronologico."""
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT * FROM connection_events ORDER BY device_id, timestamp, id"
            ).fetchall()
        result: dict[int, list[dict]] = {}
        for row in rows:
            item = dict(row)
            result.setdefault(int(item["device_id"]), []).append(item)
        return result

    def recent(self, limit: int = 200) -> list[dict]:
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT * FROM connection_events ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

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

    def list_recent(self, limit: int = 100, include_ack: bool = True) -> list[dict]:
        q = "SELECT * FROM alerts"
        if not include_ack:
            q += " WHERE acknowledged = 0"
        q += " ORDER BY timestamp DESC LIMIT ?"
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q, (limit,)).fetchall()]

    def acknowledge(self, alert_id: int) -> bool:
        with self.db.connect() as c:
            cur = c.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
            return cur.rowcount > 0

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
        q += " ORDER BY created_at DESC"
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q).fetchall()]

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
    def __init__(self, db: Database):
        self.db = db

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
