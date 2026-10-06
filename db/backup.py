"""Copias de seguridad de la base: una al dia con rotacion, y antes de migrar.

La base guarda lo que no se puede volver a medir: los nombres, grupos y notas que
puso el usuario, el historial de conexiones y la presencia de cientos de dias.
Un disco que falla, un corte de luz en mal momento o una migracion de esquema que
saliera mal se lo llevarian todo. Las copias van a `backups\\` junto a la base:

- `lanmanager-AAAA-MM-DD.db`: la del dia (fecha local); se conservan las
  `keep` mas recientes y se borran solo las que siguen ESE patron.
- `lanmanager-vN-previa-AAAAMMDD-HHMMSS.db`: la base tal cual estaba antes de
  subir el esquema desde la version N. No se rotan (una por migracion).

Cada copia se hace con la API de copia de SQLite (consistente aunque el escaner
este escribiendo), se convierte a un solo archivo (sin -wal), se comprueba con
`quick_check` y solo entonces sustituye a la anterior: una copia a medias nunca
pisa una buena. Para restaurar: cerrar la aplicacion, renombrar la copia a
`lanmanager.db` en lugar de la actual (borrando sus `-wal`/`-shm`) y abrirla.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger("lanmanager.backup")

DAILY_RE = re.compile(r"^lanmanager-(\d{4}-\d{2}-\d{2})\.db$")
DEFAULT_KEEP = 7
# MAX_PATH de Windows (260 con el nulo final). SQLite no usa rutas largas: con
# una carpeta muy profunda solo diria "unable to open database file".
_MAX_PATH = 259


def backup_dir_for(db_path: str | Path) -> Path:
    return Path(db_path).resolve().parent / "backups"


def copy_database(source: sqlite3.Connection, dest: Path) -> int:
    """Copia consistente de `source` en `dest`; devuelve su tamano en bytes."""
    tmp = dest.with_name(dest.name + ".tmp")
    largo = len(str(tmp.resolve()))
    if os.name == "nt" and largo > _MAX_PATH:
        raise OSError(f"la ruta de la copia es demasiado larga para Windows ({largo} "
                      f"caracteres; el maximo es {_MAX_PATH}): {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp.unlink(missing_ok=True)
        target = sqlite3.connect(str(tmp))
        try:
            # Sin diario en disco mientras se llena: si algo falla, el temporal
            # se descarta entero, y asi no hace falta un "-journal" al lado.
            target.execute("PRAGMA journal_mode = MEMORY")
            source.backup(target)
            # La copia hereda el modo WAL del original; en DELETE queda en un
            # solo archivo que se puede mover o restaurar sin companeros.
            target.execute("PRAGMA journal_mode = DELETE")
            check = target.execute("PRAGMA quick_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise sqlite3.DatabaseError(f"la copia no supera quick_check: {check!r}")
        finally:
            target.close()
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return dest.stat().st_size


class BackupDisabled(RuntimeError):
    """Las copias estan desactivadas (backup_keep = 0)."""


class BackupService:
    """Copia diaria de la base con rotacion. Seguro entre hilos."""

    def __init__(self, db, *, keep: int = DEFAULT_KEEP,
                 directory: str | Path | None = None):
        self.db = db
        self.keep = max(0, int(keep))
        self.directory = Path(directory) if directory else backup_dir_for(db.path)
        self.last_error: Optional[str] = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.keep > 0

    @staticmethod
    def _day(now: Optional[datetime]) -> str:
        # Fecha LOCAL de la PC: la copia "de hoy" es la del dia que ve el usuario.
        momento = now or datetime.now(timezone.utc)
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=timezone.utc)
        return momento.astimezone().date().isoformat()

    def daily_path(self, day: str) -> Path:
        return self.directory / f"lanmanager-{day}.db"

    def daily_copies(self) -> list[Path]:
        """Copias diarias, de la mas antigua a la mas reciente."""
        try:
            nombres = [p for p in self.directory.iterdir()
                       if p.is_file() and DAILY_RE.match(p.name)]
        except OSError:
            return []
        return sorted(nombres, key=lambda p: p.name)

    def run_if_due(self, now: Optional[datetime] = None) -> Optional[dict]:
        """Hace la copia de hoy si aun no existe. None si no tocaba."""
        if not self.enabled or self.daily_path(self._day(now)).exists():
            return None
        return self.backup_now(now)

    def backup_now(self, now: Optional[datetime] = None) -> dict:
        """Copia la base AHORA como la copia de hoy (rehace la de hoy si ya habia)."""
        if not self.enabled:
            raise BackupDisabled("Las copias de seguridad están desactivadas (backup_keep = 0).")
        with self._lock:
            destino = self.daily_path(self._day(now))
            try:
                with self.db.connect() as conn:
                    size = copy_database(conn, destino)
            except (sqlite3.Error, OSError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.error("No se pudo hacer la copia de seguridad en %s: %s", destino, exc)
                raise
            self.last_error = None
            borradas = self._prune()
            log.info("Copia de seguridad hecha: %s (%d bytes; %d antigua(s) retirada(s))",
                     destino, size, borradas)
        return self.status()

    def _prune(self) -> int:
        """Borra las copias diarias que sobran (solo las de ese patron)."""
        sobran = self.daily_copies()[:-self.keep] if self.keep else []
        borradas = 0
        for vieja in sobran:
            try:
                vieja.unlink()
                borradas += 1
            except OSError as exc:
                log.warning("No se pudo retirar la copia antigua %s: %s", vieja, exc)
        return borradas

    def status(self) -> dict:
        copias = self.daily_copies()
        ultima = None
        if copias:
            try:
                info = copias[-1].stat()
                ultima = {
                    "file": copias[-1].name,
                    "at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                    "size": info.st_size,
                }
            except OSError:
                ultima = None
        return {
            "enabled": self.enabled,
            "keep": self.keep,
            "directory": str(self.directory),
            "count": len(copias),
            "last": ultima,
            "last_error": self.last_error,
        }


def backup_before_migration(conn: sqlite3.Connection, db_path: str | Path,
                            version: int) -> Optional[Path]:
    """Copia la base antes de subir el esquema desde `version`.

    Si no se puede (disco lleno, permisos), se avisa y se sigue: las migraciones
    solo anaden, y una aplicacion que no abre por no poder copiar seria peor.
    """
    if str(db_path) == ":memory:" or not Path(db_path).exists():
        return None
    sello = datetime.now().strftime("%Y%m%d-%H%M%S")
    destino = backup_dir_for(db_path) / f"lanmanager-v{version}-previa-{sello}.db"
    try:
        size = copy_database(conn, destino)
    except (sqlite3.Error, OSError) as exc:
        log.warning("No se pudo copiar la base antes de migrar el esquema: %s", exc)
        return None
    log.info("Copia previa a la migracion del esquema v%d: %s (%d bytes)",
             version, destino, size)
    return destino
