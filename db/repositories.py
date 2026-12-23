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


# SQLite guarda los enteros en 64 bits con signo. Un id mayor (una peticion
# fabricada: /api/devices/99999999999999999999) no existe en ninguna tabla, pero
# pasarlo como parametro lanza OverflowError y la API respondia 500.
SQLITE_INT_MAX = 2 ** 63 - 1
SQLITE_INT_MIN = -(2 ** 63)


def storable_id(value: Any) -> bool:
    """Si `value` cabe en un INTEGER de SQLite (lo contrario nunca es un id real)."""
    try:
        return SQLITE_INT_MIN <= int(value) <= SQLITE_INT_MAX
    except (TypeError, ValueError):
        return False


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

    # Historial que se va con un equipo al olvidarlo (ON DELETE CASCADE), y sus
    # alertas, que se conservan sin equipo (ON DELETE SET NULL).
    _FOOTPRINT = (("connection_events", "events"), ("device_daily", "presence_days"),
                  ("device_metrics", "metrics"), ("alerts", "alerts"))

    def footprint(self, device_ids) -> dict[int, dict]:
        """Filas de historial de cada equipo, por tabla."""
        ids = sorted({int(i) for i in device_ids if storable_id(i)})
        res = {i: {clave: 0 for _, clave in self._FOOTPRINT} for i in ids}
        if not ids:
            return res
        marcas = ",".join("?" * len(ids))
        with self.db.connect() as c:
            for tabla, clave in self._FOOTPRINT:
                for fila in c.execute(
                        f"SELECT device_id, COUNT(*) FROM {tabla} "
                        f"WHERE device_id IN ({marcas}) GROUP BY device_id", ids):
                    res[int(fila[0])][clave] = int(fila[1])
        return res

    def delete_many(self, device_ids) -> list[int]:
        """Borra equipos y, en cascada, su historial. Devuelve los borrados.

        Usar a traves de ScannerService.forget_devices, que coordina el borrado
        con el guardado de los ciclos y limpia lo que el escaner recuerda del
        equipo en memoria.
        """
        ids = sorted({int(i) for i in device_ids if storable_id(i)})
        if not ids:
            return []
        marcas = ",".join("?" * len(ids))
        with self.db.connect() as c:
            borrados = [int(r[0]) for r in c.execute(
                f"SELECT id FROM devices WHERE id IN ({marcas})", ids)]
            c.execute(f"DELETE FROM devices WHERE id IN ({marcas})", ids)
        return borrados

    def get(self, device_id: int) -> Optional[dict]:
        if not storable_id(device_id):
            return None
        with self.db.connect() as c:
            return row_to_dict(
                c.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
            )

    def get_many(self, device_ids) -> dict[int, dict]:
        """{id: fila} de los dispositivos pedidos que existen (una consulta)."""
        ids = sorted({int(value) for value in device_ids if storable_id(value)})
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
            # «Private» es lo que ponia la lista de la IEEE cuando el dueño no se publicaba.
            conocido = existing["vendor"] if (existing["vendor"] or "").casefold() != "private" else None
            new_vendor = conocido or vendor
            new_type = device_type or existing["device_type"]
            if ip_changed and not device_type and new_type == "Router / Gateway":
                new_type = None         # lo era en la red donde tenia la otra direccion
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
        notes: Optional[str] = None,
        custom_type: Optional[str] = None,
        owner: Optional[str] = None,
        trust: Optional[str] = None,
    ) -> Optional[dict]:
        sets, params = self._meta_sets(custom_name, device_group, notes,
                                       custom_type, owner, trust)
        if not sets:
            return self.get(device_id)
        params.append(device_id)
        with self.db.connect() as c:
            c.execute(f"UPDATE devices SET {', '.join(sets)} WHERE id = ?", params)
        return self.get(device_id)

    # Valores validos de `trust`; cualquier otro (o vacio) deja "sin revisar" (NULL).
    TRUST_VALUES = frozenset({"mio", "casa", "visita", "desconocido"})

    @staticmethod
    def _meta_sets(custom_name: Optional[str], device_group: Optional[str],
                   notes: Optional[str], custom_type: Optional[str] = None,
                   owner: Optional[str] = None,
                   trust: Optional[str] = None) -> tuple[list[str], list]:
        """Columnas SET de update_meta: None = no tocar; vacio = quitar.

        Se normaliza igual que en la importacion CSV: nombre y grupo sin
        espacios a los lados (solo espacios = quitar; antes "   " dejaba el
        equipo con un nombre visible en blanco y un grupo "   " en el filtro),
        y las notas con saltos de linea \\n. Asi exportar y volver a importar
        sin tocar nada no propone cambios. `custom_type` y `owner` igual que el
        nombre; `trust` solo acepta la lista cerrada (lo demas = sin revisar).
        """
        sets, params = [], []
        if custom_name is not None:
            sets.append("custom_name = ?"); params.append(custom_name.strip() or None)
        if device_group is not None:
            sets.append("device_group = ?"); params.append(device_group.strip() or None)
        if notes is not None:
            # Texto libre; vacio = sin notas (la columna no admite NULL).
            sets.append("notes = ?")
            params.append(notes.replace("\r\n", "\n").replace("\r", "\n").strip())
        if custom_type is not None:
            sets.append("custom_type = ?"); params.append(custom_type.strip() or None)
        if owner is not None:
            sets.append("owner = ?"); params.append(owner.strip() or None)
        if trust is not None:
            value = trust.strip().lower()
            sets.append("trust = ?")
            params.append(value if value in DeviceRepository.TRUST_VALUES else None)
        return sets, params

    def update_meta_many(self, changes: list[tuple[int, dict]]) -> int:
        """Aplica varias ediciones de update_meta en UNA transaccion.

        `changes` es [(device_id, {"custom_name"|"device_group"|"notes": valor})].
        O se guardan todas o ninguna: una importacion a medias dejaria el
        inventario con la mitad de los nombres nuevos. Devuelve las filas tocadas.
        """
        tocadas = 0
        with self.db.connect() as c:
            for device_id, campos in changes:
                sets, params = self._meta_sets(campos.get("custom_name"),
                                               campos.get("device_group"),
                                               campos.get("notes"),
                                               campos.get("custom_type"),
                                               campos.get("owner"),
                                               campos.get("trust"))
                if not sets:
                    continue
                params.append(int(device_id))
                cur = c.execute(f"UPDATE devices SET {', '.join(sets)} WHERE id = ?",
                                params)
                tocadas += cur.rowcount
        return tocadas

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
        if not storable_id(device_id):
            return None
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
        ids = sorted({int(value) for value in device_ids if storable_id(value)})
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
            if not storable_id(device_id):
                return {}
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
            # Un id que no cabe en un INTEGER de SQLite no existe: no se consulta
            # (evita el OverflowError que daba 500 en GET /api/network/health).
            if not storable_id(device_id):
                return []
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
            if when is None or not start <= when <= end:
                continue
            # La medida de este mismo instante cae justo en el borde: es del ultimo tramo.
            index = min(buckets - 1, int((when - start).total_seconds() // span))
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
                # Cuantas hay detras: con pocas, «lo peor del 95 %» es solo una de
                # ellas y el panel ensena la maxima.
                "latency_samples": len(todas_latencias),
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

    def list_for_device(self, device_id: int, limit: Optional[int] = 100) -> list[dict]:
        """Eventos de un equipo, del mas reciente al mas antiguo.

        `limit=None` devuelve todo el historial retenido: el detalle cuenta las
        conexiones "en total" con el, igual que la exportacion (antes leia los
        2000 ultimos y daba 1000 conexiones donde la exportacion daba 2601).
        """
        # Desempate por id: dos eventos del mismo escaneo comparten marca de
        # tiempo y, sin el, su orden dependia del plan de la consulta.
        if not storable_id(device_id):
            return []
        query = ("SELECT * FROM connection_events WHERE device_id = ?"
                 " ORDER BY timestamp DESC, id DESC")
        params: list[Any] = [device_id]
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self.db.connect() as c:
            rows = c.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def list_for_device_since(self, device_id: int, since: datetime) -> list[dict]:
        """Eventos de un equipo desde `since`, en orden cronologico, MAS el ultimo
        evento de presencia ('connected' o 'disconnected') anterior.

        Ese evento de arrastre dice si la sesion ya estaba abierta en `since`
        (el mismo criterio que map_by_device con ventana). La linea de tiempo
        corta asi por fecha y no por numero de filas: con un tope de 5000 filas,
        un equipo con 5202 eventos en 30 dias perdia sus primeras sesiones y
        esas horas salian como "sin datos".
        """
        if not storable_id(device_id):
            return []
        corte = iso(since)
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT * FROM connection_events
                 WHERE device_id = ? AND timestamp >= ?
                UNION ALL
                SELECT * FROM (
                    SELECT * FROM connection_events
                     WHERE device_id = ? AND timestamp < ?
                       AND event_type IN ('connected', 'disconnected')
                     ORDER BY timestamp DESC, id DESC
                     LIMIT 1
                )
                 ORDER BY timestamp, id
                """,
                (device_id, corte, device_id, corte),
            ).fetchall()
        return [dict(r) for r in rows]

    def map_by_device(self, window_days: Optional[int] = None) -> dict[int, list[dict]]:
        """Eventos agrupados por dispositivo, en orden cronologico.

        Con `window_days` se traen solo los eventos recientes MAS el ultimo evento
        DE PRESENCIA ('connected' o 'disconnected') anterior a la ventana de cada
        dispositivo. Ese evento de arrastre es lo que permite saber si la sesion
        ya estaba abierta antes del corte, asi que la hora de conexion que muestra
        el panel sigue siendo exacta aunque el equipo lleve semanas encendido.
        Tiene que ser de presencia: el escaner escribe el 'ip_changed' con la
        MISMA marca que el alta y un id mayor, asi que "el ultimo evento de
        cualquier tipo" era ese cambio de IP; la lista se quedaba sin el alta y
        daba como "conectado desde" la primera deteccion del equipo.
        Evita materializar todo el historial de la red en cada refresco. Sin
        ventana devuelve todo lo retenido. [rendimiento]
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
                          AND e2.event_type IN ('connected', 'disconnected')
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
        ids = sorted({int(value) for value in device_ids if storable_id(value)})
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
        if device_id is not None and not storable_id(device_id):
            return []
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

    def update_message(self, alert_id: int, message: str, *,
                       reopen: bool = False) -> bool:
        """Cambia el texto de una alerta (p. ej. «y volvió a las 21:17»).

        No la marca como nueva salvo `reopen`: quien ya la leyo no vuelve a verla.
        """
        if not storable_id(alert_id):
            return False
        with self.db.connect() as c:
            return c.execute(
                "UPDATE alerts SET message = ?"
                + (", acknowledged = 0" if reopen else "") + " WHERE id = ?",
                (message, int(alert_id))).rowcount > 0

    def acknowledge(self, alert_id: int) -> bool:
        if not storable_id(alert_id):
            return False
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
        if device_id is not None and not storable_id(device_id):
            return 0
        condiciones = ["acknowledged = 0"]
        params: list[Any] = []
        if alert_ids is not None:
            unicos = sorted({int(value) for value in alert_ids if storable_id(value)})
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


class DailyPresenceRepository:
    """Presencia y salud por dia local (`device_daily`) y tramos de escaneo (`scan_runs`).

    El dia es texto AAAA-MM-DD en la hora LOCAL de la PC: lo calcula quien
    llama (ver agent.presence_daily), aqui solo se compara como texto.

    Las tres escrituras insertan con `SELECT ... FROM devices WHERE id = ?` en
    vez de `VALUES`: un equipo borrado entre la lectura y la escritura se salta
    sin violar la clave foranea, que tumbaria el lote entero.
    """

    SINCE_KEY = "presence_daily_since"                  # dia de estreno del registro
    BACKFILLED_KEY = "presence_daily_backfilled_days"   # dias reconstruidos del historial
    RUNS_SINCE_KEY = "presence_runs_since"              # instante del primer tramo de escaneo
    HEALTH_ROLLUP_KEY = "presence_daily_health_rollup"  # ultimo resumen de salud

    _COLUMNS = (
        "day", "online_ms", "observed_ms", "blocked_ms", "connections", "estimated",
        "samples", "icmp_ok", "tcp_ok", "silent",
        "latency_p50_ms", "latency_p95_ms", "latency_max_ms",
    )

    def __init__(self, db: Database):
        self.db = db

    # -- escritura de cada ciclo ------------------------------------------------
    def add_cycle(self, rows: list[tuple]) -> int:
        """Suma un ciclo. `rows`: (day, online_ms, observed_ms, blocked_ms, connections, device_id)."""
        if not rows:
            return 0
        with self.db.connect() as c:
            c.executemany(
                """
                INSERT INTO device_daily
                    (day, device_id, online_ms, observed_ms, blocked_ms, connections)
                SELECT ?, id, ?, ?, ?, ? FROM devices WHERE id = ?
                ON CONFLICT(day, device_id) DO UPDATE SET
                    online_ms = online_ms + excluded.online_ms,
                    observed_ms = observed_ms + excluded.observed_ms,
                    blocked_ms = blocked_ms + excluded.blocked_ms,
                    connections = connections + excluded.connections
                """,
                rows,
            )
        return len(rows)

    def touch_run(self, run_id: Optional[int], now: datetime, *, extend: bool,
                  networks: str = "", since: Optional[datetime] = None) -> int:
        """Alarga el tramo de escaneo actual o abre uno nuevo; devuelve su id.

        `extend=False` (arranque, hueco, salto de reloj) abre siempre un tramo:
        el intervalo anterior no se contabilizo y no puede figurar como
        escaneado.

        `networks` son las redes locales observadas en este ciclo (ver
        agent.presence_daily.network_spec). Un tramo solo se alarga si son las
        mismas con las que nacio: si cambian (la PC paso a otra red, un barrido
        quedo ciego) se abre otro. Ese tramo nuevo empieza en `since`, el ciclo
        confirmado anterior, cuando el intervalo SI se contabilizo: device_daily
        lo apunto con las redes de este ciclo, y asi no queda entre los dos
        tramos un hueco que la suma diaria si conto.
        """
        moment = iso(now)
        with self.db.connect() as c:
            if extend and run_id is not None:
                updated = c.execute(
                    "UPDATE scan_runs SET last_cycle_at = ? WHERE id = ? AND networks = ?",
                    (moment, run_id, networks),
                ).rowcount
                if updated:
                    return int(run_id)
            started = iso(since) if (extend and since is not None) else moment
            cur = c.execute(
                "INSERT INTO scan_runs (started_at, last_cycle_at, networks) VALUES (?, ?, ?)",
                (started, moment, networks),
            )
            # Antes de este instante no se sabe si la app escaneaba: es el limite
            # desde el que el complemento de scan_runs significa "sin datos".
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                      (self.RUNS_SINCE_KEY, moment))
            return int(cur.lastrowid)

    # -- salud diaria -----------------------------------------------------------
    def upsert_health(self, rows: list[tuple], rolled_at: Optional[datetime] = None) -> int:
        """Guarda el resumen de salud de uno o varios dias (idempotente).

        `rows`: (day, samples, icmp_ok, tcp_ok, silent, p50, p95, max, device_id).
        Solo reemplaza si trae al menos tantas muestras como las guardadas: la
        purga rodante de device_metrics va dejando cada dia a medias, y sin la
        guarda un dia completo se pisaria con uno parcial.
        """
        with self.db.connect() as c:
            if rows:
                c.executemany(
                    """
                    INSERT INTO device_daily
                        (day, device_id, samples, icmp_ok, tcp_ok, silent,
                         latency_p50_ms, latency_p95_ms, latency_max_ms)
                    SELECT ?, id, ?, ?, ?, ?, ?, ?, ? FROM devices WHERE id = ?
                    ON CONFLICT(day, device_id) DO UPDATE SET
                        samples = excluded.samples,
                        icmp_ok = excluded.icmp_ok,
                        tcp_ok = excluded.tcp_ok,
                        silent = excluded.silent,
                        latency_p50_ms = excluded.latency_p50_ms,
                        latency_p95_ms = excluded.latency_p95_ms,
                        latency_max_ms = excluded.latency_max_ms
                    WHERE excluded.samples >= device_daily.samples
                    """,
                    rows,
                )
            if rolled_at is not None:
                c.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (self.HEALTH_ROLLUP_KEY, iso(rolled_at)),
                )
        return len(rows)

    def last_health_day(self) -> Optional[str]:
        with self.db.connect() as c:
            return c.execute(
                "SELECT MAX(day) FROM device_daily WHERE samples > 0"
            ).fetchone()[0]

    # -- reconstruccion del historial previo ------------------------------------
    def backfill(self, rows: list[tuple], *, since_day: str, days: int) -> None:
        """Guarda la estimacion unica y deja constancia del dia de estreno.

        `rows`: (day, online_ms, device_id). Todo va en una transaccion: si
        falla no queda la marca y se reintenta en el siguiente arranque. Una
        fila ya MEDIDA por los ciclos (observed_ms > 0) nunca se pisa con una
        estimacion.
        """
        with self.db.connect() as c:
            if rows:
                c.executemany(
                    """
                    INSERT INTO device_daily (day, device_id, online_ms, estimated)
                    SELECT ?, id, ?, 1 FROM devices WHERE id = ?
                    ON CONFLICT(day, device_id) DO UPDATE SET
                        online_ms = excluded.online_ms, estimated = 1
                    WHERE device_daily.observed_ms = 0
                    """,
                    rows,
                )
            c.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(self.SINCE_KEY, since_day), (self.BACKFILLED_KEY, str(int(days)))],
            )

    def state(self) -> dict:
        """Marcas guardadas en `settings` (una consulta)."""
        keys = (self.SINCE_KEY, self.BACKFILLED_KEY, self.RUNS_SINCE_KEY,
                self.HEALTH_ROLLUP_KEY)
        with self.db.connect() as c:
            found = {row[0]: row[1] for row in c.execute(
                f"SELECT key, value FROM settings WHERE key IN ({','.join('?' * len(keys))})",
                keys,
            ).fetchall()}
        try:
            backfilled = int(found.get(self.BACKFILLED_KEY) or 0)
        except ValueError:
            backfilled = 0
        return {
            "since": found.get(self.SINCE_KEY) or None,
            "backfilled_days": backfilled,
            "runs_since": found.get(self.RUNS_SINCE_KEY) or None,
            "health_rollup": found.get(self.HEALTH_ROLLUP_KEY) or None,
        }

    # -- lectura ----------------------------------------------------------------
    def for_device(self, device_id: int, days: list[str]) -> dict[str, dict]:
        """{dia: fila} de un equipo: una busqueda por clave primaria por dia."""
        if not days or not storable_id(device_id):
            return {}
        with self.db.connect() as c:
            rows = c.execute(
                f"SELECT {', '.join(self._COLUMNS)} FROM device_daily"
                f" WHERE day IN ({','.join('?' * len(days))}) AND device_id = ?",
                [*days, int(device_id)],
            ).fetchall()
        return {str(row["day"]): dict(row) for row in rows}

    def for_window(self, first_day: str, last_day: str) -> dict[int, dict[str, dict]]:
        """{equipo: {dia: fila}} de TODOS los equipos en [first_day, last_day].

        Una sola consulta para la exportacion: pedirlo equipo a equipo con
        for_device serian cientos de consultas con un inventario grande.
        """
        with self.db.connect() as c:
            rows = c.execute(
                f"SELECT device_id, {', '.join(self._COLUMNS)} FROM device_daily"
                " WHERE day >= ? AND day <= ? ORDER BY device_id, day",
                (first_day, last_day),
            ).fetchall()
        out: dict[int, dict[str, dict]] = {}
        for row in rows:
            data = dict(row)
            out.setdefault(int(data.pop("device_id")), {})[str(data["day"])] = data
        return out

    def summaries(self, first_day: str, last_day: str) -> list[dict]:
        """Resumen por equipo de la ventana [first_day, last_day], en UNA consulta.

        Los tiempos salen solo de las filas MEDIDAS; una fila reconstruida no
        tiene cobertura conocida y falsearia el porcentaje. Los dias con
        presencia si cuentan las reconstruidas: que el equipo se vio ese dia es
        un hecho del historial.
        """
        with self.db.connect() as c:
            rows = c.execute(
                """
                SELECT device_id,
                       SUM(CASE WHEN estimated = 0 THEN observed_ms ELSE 0 END) AS observed_ms,
                       SUM(CASE WHEN estimated = 0 THEN online_ms ELSE 0 END) AS online_ms,
                       SUM(CASE WHEN estimated = 0 AND observed_ms > online_ms
                                THEN observed_ms - online_ms ELSE 0 END) AS absent_ms,
                       SUM(CASE WHEN estimated = 0 THEN blocked_ms ELSE 0 END) AS blocked_ms,
                       SUM(online_ms > 0) AS days_present,
                       MAX(CASE WHEN online_ms > 0 THEN day END) AS last_present_day
                  FROM device_daily
                 WHERE day >= ? AND day <= ?
                 GROUP BY device_id
                 ORDER BY device_id
                """,
                (first_day, last_day),
            ).fetchall()
        return [dict(row) for row in rows]

    def runs_between(self, start: datetime, end: datetime) -> list[tuple[str, str, str]]:
        """Tramos de escaneo que tocan [start, end], por orden de inicio.

        Cada uno: (inicio, ultimo ciclo, redes locales observadas).
        """
        with self.db.connect() as c:
            rows = c.execute(
                "SELECT started_at, last_cycle_at, networks FROM scan_runs"
                " WHERE last_cycle_at >= ? AND started_at <= ? ORDER BY started_at, id",
                (iso(start), iso(end)),
            ).fetchall()
        return [(str(row[0]), str(row[1]), str(row[2] or "")) for row in rows]

    # -- red fisica de cada equipo ----------------------------------------------
    def gateways(self) -> dict[int, str]:
        """{equipo: MAC del gateway de la red local donde se le vio por ultima vez}."""
        with self.db.connect() as c:
            return {int(row[0]): str(row[1]) for row in c.execute(
                "SELECT device_id, gateway_mac FROM device_networks").fetchall()}

    def gateway_of(self, device_id: int) -> Optional[str]:
        if not storable_id(device_id):
            return None
        with self.db.connect() as c:
            row = c.execute("SELECT gateway_mac FROM device_networks WHERE device_id = ?",
                            (int(device_id),)).fetchone()
        return str(row[0]) if row else None

    def set_gateways(self, rows: list[tuple]) -> int:
        """Anota la red de varios equipos. `rows`: (gateway_mac, device_id)."""
        if not rows:
            return 0
        with self.db.connect() as c:
            c.executemany(
                """
                INSERT INTO device_networks (device_id, gateway_mac)
                SELECT id, ? FROM devices WHERE id = ?
                ON CONFLICT(device_id) DO UPDATE SET gateway_mac = excluded.gateway_mac
                """,
                rows,
            )
        return len(rows)

    # -- retencion --------------------------------------------------------------
    def prune_days_before(self, day: str) -> int:
        with self.db.connect() as c:
            return int(c.execute("DELETE FROM device_daily WHERE day < ?", (day,)).rowcount)

    def prune_runs_before(self, cutoff: datetime) -> int:
        with self.db.connect() as c:
            return int(c.execute(
                "DELETE FROM scan_runs WHERE last_cycle_at < ?", (iso(cutoff),)
            ).rowcount)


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
        if not storable_id(rule_id):
            return None
        with self.db.connect() as c:
            return row_to_dict(
                c.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            )

    def find_active(self, rule_type: str, *, device_id: Optional[int] = None,
                    device_group: Optional[str] = None) -> Optional[dict]:
        if device_id is not None and not storable_id(device_id):
            return None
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

    EDITABLES = ("active", "schedule_start", "schedule_end", "days_of_week")

    def update(self, rule_id: int, cambios: dict) -> bool:
        campos = [k for k in self.EDITABLES if k in cambios]
        if not campos or not storable_id(rule_id):
            return False
        valores = [int(bool(cambios[k])) if k == "active" else (cambios[k] or None) for k in campos]
        with self.db.connect() as c:
            cur = c.execute(f"UPDATE rules SET {', '.join(k + ' = ?' for k in campos)} WHERE id = ?",
                            (*valores, int(rule_id)))
            return cur.rowcount > 0

    def delete_for_device(self, rule_type: str, device_id: int) -> int:
        if not storable_id(device_id):
            return 0
        with self.db.connect() as c:
            cur = c.execute(
                "DELETE FROM rules WHERE rule_type = ? AND device_id = ?",
                (rule_type, device_id),
            )
            return int(cur.rowcount)

    def delete(self, rule_id: int) -> bool:
        if not storable_id(rule_id):
            return False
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
        value = secret_store.unprotect(raw)
        if value and secret_store.is_legacy(raw):
            self.set_secret(key, value)      # el de una version antigua deja de estar en claro
        return value or default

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

    def with_prefix(self, prefix: str) -> dict[str, str]:
        """{lo que sigue al prefijo: valor}, sin leer los demas ajustes (hay secretos entre ellos)."""
        with self.db.connect() as c:
            return {r["key"][len(prefix):]: r["value"] for r in c.execute(
                "SELECT key, value FROM settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)).fetchall()}
