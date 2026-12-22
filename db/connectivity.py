"""Datos de la conexion a internet: muestras, cortes, resumen por dia y velocidad.

Las escribe la vigilancia (agent/internet_monitor.py) y el test de velocidad.
Un NULL siempre significa "no se pudo saber": ninguna consulta lo cuenta como
fallo ni como acierto.
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from .database import Database
from .repositories import iso, storable_id, utcnow

_COLUMNAS_MUESTRA = ("network", "status", "router_ok", "router_ms", "internet_ok",
                     "internet_ms", "loss_pct", "dns_ok", "dns_ms", "medium", "signal_pct")


def _bit(valor: Optional[bool]) -> Optional[int]:
    return None if valor is None else int(bool(valor))


class InternetRepository:
    def __init__(self, db: Database):
        self.db = db

    # -- muestras ---------------------------------------------------------------
    def add_sample(self, ts: datetime, muestra: dict) -> None:
        valores = [muestra.get(c) for c in _COLUMNAS_MUESTRA]
        for i, columna in enumerate(_COLUMNAS_MUESTRA):
            if columna.endswith("_ok"):
                valores[i] = _bit(valores[i])
        valores[0] = valores[0] or ""
        with self.db.connect() as c:
            c.execute(
                f"INSERT INTO internet_samples (timestamp, {', '.join(_COLUMNAS_MUESTRA)})"
                f" VALUES ({', '.join('?' * (len(_COLUMNAS_MUESTRA) + 1))})",
                (iso(ts), *valores))

    def samples(self, start: datetime, end: datetime,
                network: Optional[str] = None) -> list[dict]:
        q = "SELECT * FROM internet_samples WHERE timestamp >= ? AND timestamp < ?"
        params: list = [iso(start), iso(end)]
        if network is not None:
            q += " AND network = ?"
            params.append(network)
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY timestamp, id", params)]

    def last_sample(self) -> Optional[dict]:
        with self.db.connect() as c:
            row = c.execute(
                "SELECT * FROM internet_samples ORDER BY timestamp DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def rename_network(self, antes: str, ahora: str) -> None:
        """Lo medido antes de saber que router era pasa a la red ya identificada."""
        with self.db.connect() as c:
            for tabla in ("internet_samples", "internet_outages"):
                c.execute(f"UPDATE {tabla} SET network = ? WHERE network = ?", (ahora, antes))

    def last_network(self, cidr: Optional[str] = None) -> Optional[str]:
        """La ultima red medida (de ese rango, con el router identificado).

        Las mediciones "sin red" no cuentan: con el cable suelto, el historial
        que se quiere ver es el de la red de antes. Si las muestras ya se
        borraron, manda el resumen por dia, que dura mucho mas."""
        filtro, valor = ("network <> ''", ()) if cidr is None else \
            ("substr(network, 1, ?) = ?", (len(cidr) + 1, cidr + "@"))
        with self.db.connect() as c:
            for tabla, orden in (("internet_samples", "timestamp DESC, id DESC"),
                                 ("internet_daily", "day DESC")):
                fila = c.execute(f"SELECT network FROM {tabla} WHERE {filtro}"
                                 f" ORDER BY {orden} LIMIT 1", valor).fetchone()
                if fila:
                    return fila[0]
        return None

    def first_sample_at(self) -> Optional[str]:
        with self.db.connect() as c:
            return c.execute("SELECT MIN(timestamp) FROM internet_samples").fetchone()[0]

    def router_replied(self, network: str) -> bool:
        """Si el router de esa red contesto alguna vez a un sondeo.

        Sin esto, un router que filtra el ping pareceria apagado en cada corte
        del proveedor."""
        with self.db.connect() as c:
            return c.execute(
                "SELECT 1 FROM internet_samples WHERE network = ? AND router_ok = 1 LIMIT 1",
                (network,)).fetchone() is not None

    # -- cortes -----------------------------------------------------------------
    def open_outage(self, *, network: str, cause: str, started_at: datetime,
                    last_bad_at: datetime, last_ok_at: Optional[datetime]) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                "INSERT INTO internet_outages (network, cause, last_ok_at, started_at,"
                " last_bad_at) VALUES (?, ?, ?, ?, ?)",
                (network, cause, iso(last_ok_at) if last_ok_at else None,
                 iso(started_at), iso(last_bad_at)))
            return int(cur.lastrowid)

    def touch_outage(self, outage_id: int, *, last_bad_at: datetime, cause: str,
                     alert_id: Optional[int] = None) -> None:
        with self.db.connect() as c:
            c.execute(
                "UPDATE internet_outages SET last_bad_at = ?, cause = ?,"
                " alert_id = COALESCE(?, alert_id) WHERE id = ?",
                (iso(last_bad_at), cause, alert_id, int(outage_id)))

    def close_outage(self, outage_id: int, *, ended_at: datetime, unknown_end: bool = False,
                     reason: Optional[str] = None, back_by: Optional[datetime] = None) -> None:
        with self.db.connect() as c:
            c.execute(
                "UPDATE internet_outages SET ended_at = ?, unknown_end = ?, end_reason = ?,"
                " back_by = ? WHERE id = ?",
                (iso(ended_at), int(unknown_end), reason, iso(back_by) if back_by else None,
                 int(outage_id)))

    def reopen_outage(self, outage_id: int) -> None:
        with self.db.connect() as c:
            c.execute("UPDATE internet_outages SET ended_at = NULL, unknown_end = 0,"
                      " end_reason = NULL, back_by = NULL WHERE id = ?", (int(outage_id),))

    def open_outages(self) -> list[dict]:
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM internet_outages WHERE ended_at IS NULL ORDER BY id")]

    def close_dangling(self) -> int:
        """Cierra los cortes que quedaron abiertos al cerrarse la app.

        No se sabe cuando volvio internet: se cierran en la ultima medicion
        mala, marcados como final desconocido."""
        with self.db.connect() as c:
            return c.execute(
                "UPDATE internet_outages SET ended_at = last_bad_at, unknown_end = 1"
                " WHERE ended_at IS NULL").rowcount

    @staticmethod
    def _filtro_cortes(start: Optional[datetime], end: Optional[datetime],
                       network: Optional[str]) -> tuple[list[str], list]:
        condiciones, params = [], []
        if start is not None:
            condiciones.append("(ended_at IS NULL OR ended_at > ?)")
            params.append(iso(start))
        if end is not None:
            condiciones.append("started_at < ?")
            params.append(iso(end))
        if network is not None:
            condiciones.append("network = ?")
            params.append(network)
        return condiciones, params

    def outages(self, start: Optional[datetime] = None, end: Optional[datetime] = None,
                *, network: Optional[str] = None, limit: int = 200) -> list[dict]:
        """Cortes que tocan [start, end), del mas reciente al mas antiguo."""
        condiciones, params = self._filtro_cortes(start, end, network)
        q = "SELECT * FROM internet_outages"
        if condiciones:
            q += " WHERE " + " AND ".join(condiciones)
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(
                q + " ORDER BY started_at DESC, id DESC LIMIT ?", (*params, max(1, int(limit))))]

    def count_outages(self, start: Optional[datetime] = None, end: Optional[datetime] = None,
                      *, network: Optional[str] = None) -> dict[str, int]:
        """{causa: cuantos}, sin el tope de la lista: un total recortado miente."""
        condiciones, params = self._filtro_cortes(start, end, network)
        q = "SELECT cause, COUNT(*) FROM internet_outages"
        if condiciones:
            q += " WHERE " + " AND ".join(condiciones)
        with self.db.connect() as c:
            return {causa: n for causa, n in c.execute(q + " GROUP BY cause", params)}

    # -- resumen por dia --------------------------------------------------------
    def upsert_daily(self, filas: Iterable[dict]) -> int:
        columnas = ("day", "network", "observed_ms", "down_ms", "outages", "samples",
                    "latency_p50_ms", "latency_p95_ms", "loss_avg_pct")
        lote = [tuple(f.get(c) for c in columnas) for f in filas]
        if not lote:
            return 0
        cambios = ", ".join(f"{c} = excluded.{c}" for c in columnas[2:])
        with self.db.connect() as c:
            c.executemany(
                f"INSERT INTO internet_daily ({', '.join(columnas)})"
                f" VALUES ({', '.join('?' * len(columnas))})"
                f" ON CONFLICT(day, network) DO UPDATE SET {cambios}", lote)
        return len(lote)

    def daily(self, first_day: str, last_day: str,
              network: Optional[str] = None) -> list[dict]:
        q = "SELECT * FROM internet_daily WHERE day >= ? AND day <= ?"
        params: list = [first_day, last_day]
        if network is not None:
            q += " AND network = ?"
            params.append(network)
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY day, network", params)]

    def prune(self, *, samples_before: datetime, outages_before: datetime,
              days_before: str) -> dict:
        with self.db.connect() as c:
            muestras = c.execute("DELETE FROM internet_samples WHERE timestamp < ?",
                                 (iso(samples_before),)).rowcount
            cortes = c.execute(
                "DELETE FROM internet_outages WHERE ended_at IS NOT NULL AND ended_at < ?",
                (iso(outages_before),)).rowcount
            dias = c.execute("DELETE FROM internet_daily WHERE day < ?",
                             (days_before,)).rowcount
        return {"samples": muestras, "outages": cortes, "days": dias}


class WifiSpotRepository:
    """Medidor de cobertura: lo que dio el Wi-Fi en cada sitio de la casa."""
    _COLUMNAS = ("place", "ssid", "bssid", "band", "channel", "signal_pct", "rssi_dbm",
                 "rx_mbps", "tx_mbps", "router_ms", "loss_pct")

    def __init__(self, db: Database):
        self.db = db

    def add(self, fila: dict, ts: Optional[datetime] = None) -> int:
        with self.db.connect() as c:
            cur = c.execute(
                f"INSERT INTO wifi_spots (timestamp, {', '.join(self._COLUMNAS)})"
                f" VALUES ({', '.join('?' * (len(self._COLUMNAS) + 1))})",
                (iso(ts or utcnow()), *(fila.get(col) for col in self._COLUMNAS)))
            return int(cur.lastrowid)

    def all(self, limit: int = 300) -> list[dict]:
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM wifi_spots ORDER BY timestamp DESC, id DESC LIMIT ?", (int(limit),))]

    def delete(self, spot_id: int) -> bool:
        if not storable_id(spot_id):
            return False
        with self.db.connect() as c:
            return c.execute("DELETE FROM wifi_spots WHERE id = ?", (int(spot_id),)).rowcount > 0


class SpeedTestRepository:
    _COLUMNAS = ("network", "medium", "signal_pct", "download_mbps", "upload_mbps",
                 "latency_ms", "jitter_ms", "loaded_latency_ms", "truncated", "server")

    def __init__(self, db: Database):
        self.db = db

    def add(self, resultado: dict, ts: Optional[datetime] = None) -> int:
        valores = [resultado.get(c) for c in self._COLUMNAS]
        valores[0] = valores[0] or ""
        valores[8] = int(bool(valores[8]))
        with self.db.connect() as c:
            cur = c.execute(
                f"INSERT INTO speed_tests (timestamp, {', '.join(self._COLUMNAS)})"
                f" VALUES ({', '.join('?' * (len(self._COLUMNAS) + 1))})",
                (iso(ts or utcnow()), *valores))
            return int(cur.lastrowid)

    def recent(self, limit: int = 50, network: Optional[str] = None) -> list[dict]:
        q, params = "SELECT * FROM speed_tests", []
        if network is not None:
            q += " WHERE network = ?"
            params.append(network)
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(
                q + " ORDER BY timestamp DESC, id DESC LIMIT ?",
                (*params, max(1, min(1000, int(limit)))))]
