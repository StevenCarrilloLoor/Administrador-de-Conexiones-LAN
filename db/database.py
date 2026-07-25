"""Conexion y ciclo de vida de la base de datos SQLite.

Diseño: conexiones de vida corta por operacion. SQLite en modo WAL soporta bien
multiples lectores concurrentes (la API) con un escritor (el servicio de escaneo),
que es exactamente el patron de esta aplicacion.
"""
from __future__ import annotations

import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# apppaths es un modulo de nivel raiz; garantizar que la raiz este en sys.path.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import apppaths  # noqa: E402

# schema.sql se resuelve via apppaths para funcionar tambien empaquetado (PyInstaller).
SCHEMA_PATH = apppaths.resource_path("db", "schema.sql")

# Versionado de esquema (M1). La version base (schema.sql) es la 1. Las futuras
# migraciones incrementales van en MIGRATIONS: {version: "SQL"} y se aplican en orden
# a las BD existentes. Se usa PRAGMA user_version para registrar el estado.
BASE_SCHEMA_VERSION = 4
MIGRATIONS: dict[int, str] = {
    # v2: marca de "vigilado" para alertar si un equipo importante se cae (Fase 3)
    2: "ALTER TABLE devices ADD COLUMN is_watched INTEGER NOT NULL DEFAULT 0;",
    # v3: identificacion avanzada, salud historica y telemetria del router.
    3: """
        CREATE TABLE IF NOT EXISTS device_profiles (
            device_id INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
            detected_name TEXT, manufacturer TEXT, model TEXT, detected_type TEXT,
            confidence INTEGER NOT NULL DEFAULT 0,
            evidence_json TEXT NOT NULL DEFAULT '[]',
            services_json TEXT NOT NULL DEFAULT '[]',
            open_ports_json TEXT NOT NULL DEFAULT '[]',
            last_identified DATETIME
        );
        CREATE TABLE IF NOT EXISTS device_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            timestamp DATETIME NOT NULL,
            reachable INTEGER NOT NULL,
            latency_ms REAL, packet_loss_pct REAL,
            source TEXT NOT NULL DEFAULT 'icmp'
        );
        CREATE INDEX IF NOT EXISTS idx_metrics_device_time
            ON device_metrics(device_id, timestamp DESC);
        CREATE TABLE IF NOT EXISTS router_traffic_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME NOT NULL,
            rx_bytes INTEGER, tx_bytes INTEGER, source TEXT NOT NULL,
            router_ip TEXT, model TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_router_traffic_time
            ON router_traffic_samples(timestamp DESC);
    """,
    # v4: indices compuestos para las consultas que corren en CADA refresco del
    # panel y para la purga por antiguedad. Sin ellos, el historial y las metricas
    # se recorren enteros varias veces por minuto.
    4: """
        CREATE INDEX IF NOT EXISTS idx_events_device_time
            ON connection_events(device_id, timestamp DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_metrics_time
            ON device_metrics(timestamp);
        CREATE INDEX IF NOT EXISTS idx_alerts_ack_time
            ON alerts(acknowledged, timestamp DESC);
    """,
}


def default_db_path() -> Path:
    return apppaths.db_path()


class Database:
    """Envoltorio delgado sobre sqlite3 con inicializacion de esquema."""

    def __init__(self, path: str | Path | None = None):
        self.path = str(path or default_db_path())
        self._journal_ready = False

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        # PRAGMAs por conexion. `journal_mode` NO va aqui: es persistente en el
        # archivo y reaplicarlo en cada operacion pide un bloqueo exclusivo breve
        # que compite con el escaneo de fondo. Se fija una sola vez (ver _ensure_journal).
        conn.execute("PRAGMA foreign_keys = ON")
        # Espera a que el escritor libere en vez de fallar con "database is locked".
        conn.execute("PRAGMA busy_timeout = 5000")
        # En WAL, NORMAL evita un fsync por commit sin arriesgar corrupcion: solo
        # se pierde la ultima transaccion ante un corte electrico, no la base.
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA cache_size = -16000")   # ~16 MB de cache de paginas
        conn.execute("PRAGMA temp_store = MEMORY")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _ensure_journal(self, conn: sqlite3.Connection) -> None:
        if self._journal_ready:
            return
        conn.execute("PRAGMA journal_mode = WAL")
        # Evita que el archivo -wal crezca sin techo tras una rafaga de escrituras.
        conn.execute("PRAGMA journal_size_limit = 67108864")
        self._journal_ready = True

    def init(self) -> None:
        """Inicializa/migra el esquema (idempotente y versionado). [M1]

        - BD nueva (user_version=0): aplica schema.sql base y marca version 1.
        - BD existente: aplica las migraciones incrementales pendientes en orden.
        schema.sql usa CREATE TABLE IF NOT EXISTS, asi que re-ejecutarlo es seguro.
        """
        with self.connect() as conn:
            self._ensure_journal(conn)
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current == 0:
                conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
                current = BASE_SCHEMA_VERSION
            for version in sorted(MIGRATIONS):
                if version > current:
                    conn.executescript(MIGRATIONS[version])
                    conn.execute(f"PRAGMA user_version = {version}")
                    current = version

    def schema_version(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def vacuum(self) -> None:
        """Compacta la base. Bloquea el archivo completo: usar solo en la purga."""
        with self.connect() as conn:
            conn.execute("VACUUM")

    def maybe_vacuum(self, min_free_pages: int = 512) -> bool:
        """Compacta SOLO si hay suficiente espacio libre que recuperar.

        `VACUUM` reescribe la base entera y toma un bloqueo exclusivo; ejecutarlo
        tras cada purga penalizaba a la API sin ganancia cuando apenas se borraron
        unas filas. Devuelve True si llego a compactar.
        """
        with self.connect() as conn:
            free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        if free < max(1, int(min_free_pages)):
            return False
        self.vacuum()
        return True

    def integrity_ok(self) -> bool:
        """Comprobacion rapida de integridad (util tras un corte de energia)."""
        with self.connect() as conn:
            result = conn.execute("PRAGMA quick_check").fetchone()
        return bool(result) and str(result[0]).lower() == "ok"
