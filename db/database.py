"""Conexion y ciclo de vida de la base de datos SQLite.

Diseño: cada bloque `with db.connect()` es su propia transaccion, con una conexion
en uso EXCLUSIVO mientras dura. SQLite en modo WAL soporta bien multiples lectores
concurrentes (la API) con un escritor (el servicio de escaneo), que es exactamente
el patron de esta aplicacion.

Las conexiones se reutilizan mediante un pool pequeño y acotado. Abrir una
conexion, aplicar sus PRAGMAs y cerrarla costaba ~2,1 ms en Windows (el cierre de
la ultima conexion de un WAL hace checkpoint y borra el -wal), frente a ~0,006 ms
de reutilizarla; `/api/status` abria seis por peticion y `/api/devices` cuatro.
"""
from __future__ import annotations

import sqlite3
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Union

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
BASE_SCHEMA_VERSION = 9


def _add_column_if_missing(table: str, column: str, ddl: str) -> Callable:
    """Migracion que anade una columna solo si aun no existe.

    `ALTER TABLE ... ADD COLUMN` no es idempotente: si el proceso se cortara
    entre anadir la columna y anotar la version, el siguiente arranque fallaria
    con "duplicate column name" y la aplicacion no abriria.
    """
    def step(conn: sqlite3.Connection) -> None:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    return step


def _migrate_v7(conn: sqlite3.Connection) -> None:
    """v7: tipo y dueno elegidos por el usuario, confianza y anclas por MAC."""
    for column in ("custom_type", "owner", "trust"):
        _add_column_if_missing("devices", column, "TEXT")(conn)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS device_anchors (
            device_id  INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            kind       TEXT NOT NULL,
            value      TEXT NOT NULL,
            source     TEXT NOT NULL,
            first_seen DATETIME NOT NULL,
            last_seen  DATETIME NOT NULL,
            count      INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (device_id, kind, value)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_anchors_kind_value
            ON device_anchors(kind, value);
    """)


def _desde_la_marca(conn: sqlite3.Connection, marca: str) -> None:
    """v8 (internet, Wi-Fi, velocidad y cambios por equipo) y v9 (puertos). Solo tablas nuevas.

    El SQL se lee de schema.sql desde su marca ("-- v8:"): todo es CREATE ... IF NOT
    EXISTS y tener dos copias del mismo esquema es la forma de que se separen.
    """
    texto = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(texto[texto.index(marca):])  # NOSONAR(S3649) es el schema.sql del propio programa


# Cada migracion es SQL (executescript) o una funcion que recibe la conexion.
MIGRATIONS: dict[int, Union[str, Callable]] = {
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
    # v5: presencia y salud agregadas por dia local (barra de 30/90 dias),
    # tramos en que la aplicacion estuvo escaneando (con las redes que observo)
    # y red fisica de cada equipo (MAC del gateway). Los contadores que se suman
    # son NOT NULL DEFAULT 0: `col + excluded.col` da NULL si la fila la creo
    # antes la otra parte (el ciclo de escaneo o el resumen de salud).
    5: """
        CREATE TABLE IF NOT EXISTS device_daily (
            day TEXT NOT NULL,
            device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            online_ms INTEGER NOT NULL DEFAULT 0,
            observed_ms INTEGER NOT NULL DEFAULT 0,
            blocked_ms INTEGER NOT NULL DEFAULT 0,
            connections INTEGER NOT NULL DEFAULT 0,
            estimated INTEGER NOT NULL DEFAULT 0,
            samples INTEGER NOT NULL DEFAULT 0,
            icmp_ok INTEGER NOT NULL DEFAULT 0,
            tcp_ok INTEGER NOT NULL DEFAULT 0,
            silent INTEGER NOT NULL DEFAULT 0,
            latency_p50_ms REAL, latency_p95_ms REAL, latency_max_ms REAL,
            PRIMARY KEY (day, device_id)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS scan_runs (
            id INTEGER PRIMARY KEY,
            started_at DATETIME NOT NULL,
            last_cycle_at DATETIME NOT NULL,
            networks TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS device_networks (
            device_id INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
            gateway_mac TEXT NOT NULL
        );
    """,
    # v6: notas libres del usuario por equipo (donde esta, de quien es, numero
    # de serie...). Solo se anade la columna vacia: no se toca ningun dato.
    6: _add_column_if_missing("devices", "notes", "TEXT NOT NULL DEFAULT ''"),
    # v7: utilidad de la identidad. El usuario puede fijar el TIPO (custom_type)
    # y el DUENO (owner), y marcar la CONFIANZA de un equipo (trust: NULL = sin
    # revisar; 'mio','casa','visita','desconocido'). device_anchors guarda, por
    # MAC, los identificadores estables que un equipo anuncia (nombre DHCP, UUID
    # de UPnP, id de Cast/HAP...): sirven para no perder su identidad cuando rota
    # la MAC. Todo aditivo y NULL: no se rellena ni se toca ningun dato.
    7: _migrate_v7,
    # v8: vigilancia de internet (muestras, cortes y resumen por dia), historial
    # de velocidad, cobertura Wi-Fi por habitacion, cambios de cada equipo y
    # puntos debiles aceptados. No toca ninguna tabla anterior.
    8: lambda conn: _desde_la_marca(conn, "-- v8:"),
    # v9: redes revisadas a mano, calendario de la revision de puertos y avisos por dar.
    9: lambda conn: _desde_la_marca(conn, "-- v9:"),
}


def default_db_path() -> Path:
    return apppaths.db_path()


class Database:
    """Envoltorio delgado sobre sqlite3 con inicializacion de esquema."""

    # Conexiones ociosas que se conservan abiertas. Cada una puede llegar a
    # ocupar su cache de paginas (16 MB como maximo), asi que el techo de memoria
    # del pool queda acotado a pool_size x 16 MB aunque haya rafagas de hilos: las
    # conexiones que sobran en una rafaga se cierran al devolverse.
    DEFAULT_POOL_SIZE = 4

    def __init__(self, path: str | Path | None = None, *,
                 pool_size: int = DEFAULT_POOL_SIZE):
        self.path = str(path or default_db_path())
        self._journal_ready = False
        self._pool_size = max(0, int(pool_size))
        self._idle: list[sqlite3.Connection] = []
        self._pool_lock = threading.Lock()

    def _open(self) -> sqlite3.Connection:
        # check_same_thread=False: una conexion del pool puede servir a hilos
        # distintos a lo largo de su vida, pero NUNCA a dos a la vez (se presta
        # en exclusiva durante el bloque `with`).
        conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        try:
            self._ajustar(conn)
        except sqlite3.Error:
            conn.close()        # una base ilegible no puede quedarse abierta: hay que poder apartarla
            raise
        return conn

    @staticmethod
    def _ajustar(conn: sqlite3.Connection) -> None:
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

    def _acquire(self) -> sqlite3.Connection:
        with self._pool_lock:
            if self._idle:
                return self._idle.pop()
        return self._open()

    def _release(self, conn: sqlite3.Connection, reusable: bool) -> None:
        # Solo vuelve al pool una conexion sana y sin transaccion abierta: un
        # bloque que la dejara a medias contaminaria al siguiente usuario.
        if reusable and not conn.in_transaction:
            with self._pool_lock:
                if len(self._idle) < self._pool_size:
                    self._idle.append(conn)
                    return
        try:
            conn.close()
        except sqlite3.Error:
            pass

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Conexion en exclusiva para un bloque; commit al salir, rollback si falla.

        Cada bloque es una transaccion independiente, igual que cuando se abria
        una conexion nueva por bloque: un `with` anidado recibe OTRA conexion.
        """
        conn = self._acquire()
        reusable = True
        try:
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                # Conexion cerrada o rota dentro del bloque: no se recicla.
                reusable = False
            raise
        finally:
            self._release(conn, reusable)

    def close(self) -> None:
        """Cierra las conexiones ociosas (al apagar). Las nuevas se reabren solas."""
        with self._pool_lock:
            idle, self._idle = self._idle, []
        for conn in idle:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    @property
    def idle_connections(self) -> int:
        with self._pool_lock:
            return len(self._idle)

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
        Si falla, no deja el archivo abierto: el lanzador puede tener que apartarlo.
        """
        from .backup import BaseVacia, se_quedo_vacia
        if se_quedo_vacia(self.path):
            raise BaseVacia("el archivo de la base se quedó en 0 bytes")
        try:
            self._migrar()
        except sqlite3.Error:
            self.close()
            raise

    def _migrar(self) -> None:
        with self.connect() as conn:
            self._ensure_journal(conn)
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if 0 < current < max(MIGRATIONS):
                # La base del usuario esta a punto de cambiar de esquema: se
                # guarda tal cual estaba por si la migracion saliera mal.
                from .backup import backup_before_migration
                backup_before_migration(conn, self.path, current)
            if current == 0:
                conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
                current = BASE_SCHEMA_VERSION
            for version in sorted(MIGRATIONS):
                if version > current:
                    step = MIGRATIONS[version]
                    if callable(step):
                        step(conn)
                    else:
                        conn.executescript(step)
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

    def table_counts(self) -> dict[str, int]:
        """Filas de cada tabla de la aplicacion (no las internas de SQLite)."""
        with self.connect() as conn:
            tablas = [str(r[0]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            return {t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                    for t in tablas}

    def integrity_report(self, limit: int = 20) -> list[str]:
        """Mensajes de `quick_check` (["ok"] si la base esta sana)."""
        with self.connect() as conn:
            return [str(r[0]) for r in conn.execute(f"PRAGMA quick_check({int(limit)})")]

    def integrity_ok(self) -> bool:
        """Comprobacion rapida de integridad (util tras un corte de energia)."""
        with self.connect() as conn:
            result = conn.execute("PRAGMA quick_check").fetchone()
        return bool(result) and str(result[0]).lower() == "ok"
