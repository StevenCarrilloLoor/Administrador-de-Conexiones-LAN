"""Copias de seguridad de la base: una al dia con rotacion, y antes de migrar.

La base guarda lo que no se puede volver a medir: los nombres, grupos y notas que
puso el usuario, el historial de conexiones y la presencia de cientos de dias.
Un disco que falla, un corte de luz en mal momento o una migracion de esquema que
saliera mal se lo llevarian todo. Las copias van a `backups\\` junto a la base:

- `lanmanager-AAAA-MM-DD.db`: la del dia (fecha local); se conservan las
  `keep` mas recientes y se borran solo las que siguen ESE patron.
- `lanmanager-vN-previa-AAAAMMDD-HHMMSS.db`: la base tal cual estaba antes de
  subir el esquema desde la version N. No se rotan (una por migracion).
- `lanmanager-olvido-AAAAMMDD-HHMMSS.db`: la base justo antes de olvidar
  equipos (POST /api/devices/forget), con hora local. Se conservan las
  `FORGET_KEEP` mas recientes de ESE patron; la diaria no se toca.

El prefijo es el nombre de la base (`lanmanager` para `lanmanager.db`): otra base
en la misma carpeta (una de pruebas) tiene sus propias copias y su propia
rotacion, y no ocupa "la copia de hoy" de la buena.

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

DEFAULT_KEEP = 7
# Copias previas a olvidar equipos que se conservan (rotan aparte de las diarias).
FORGET_KEEP = 5
# Limite de ruta para las copias. MAX_PATH de Windows es 260 con el nulo
# final, pero SQLite falla ya desde 255 caracteres ("unable to open database
# file", medido por la revision); se deja margen.
_MAX_PATH = 250


def backup_dir_for(db_path: str | Path) -> Path:
    return Path(db_path).resolve().parent / "backups"


def backup_prefix(db_path: str | Path) -> str:
    """Prefijo de las copias de una base: su nombre sin extension."""
    return Path(db_path).stem or "lanmanager"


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
        self.prefix = backup_prefix(db.path)
        self._daily_re = re.compile(rf"^{re.escape(self.prefix)}-(\d{{4}}-\d{{2}}-\d{{2}})\.db$")
        self._forget_re = re.compile(
            rf"^{re.escape(self.prefix)}-olvido-(\d{{8}}-\d{{6}})(?:-(\d+))?\.db$")
        self._tmp_re = re.compile(rf"^{re.escape(self.prefix)}-.+\.db\.tmp$")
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
        return self.directory / f"{self.prefix}-{day}.db"

    def daily_copies(self) -> list[Path]:
        """Copias diarias, de la mas antigua a la mas reciente."""
        try:
            nombres = [p for p in self.directory.iterdir()
                       if p.is_file() and self._daily_re.match(p.name)]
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
            self._clean_leftovers()
            try:
                with self.db.connect() as conn:
                    size = copy_database(conn, destino)
            except (sqlite3.Error, OSError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.error("No se pudo hacer la copia de seguridad en %s: %s", destino, exc)
                raise
            self.last_error = None
            borradas = self._prune(destino)
            log.info("Copia de seguridad hecha: %s (%d bytes; %d antigua(s) retirada(s))",
                     destino, size, borradas)
        return self.status()

    def forget_copies(self) -> list[Path]:
        """Copias previas a olvidar equipos, de la mas antigua a la mas reciente."""
        try:
            copias = [p for p in self.directory.iterdir()
                      if p.is_file() and self._forget_re.match(p.name)]
        except OSError:
            return []

        def orden(copia: Path) -> tuple[str, int]:
            # Por la hora del nombre y, dentro del mismo segundo, por el "-N".
            m = self._forget_re.match(copia.name)
            return m.group(1), int(m.group(2) or 1)
        return sorted(copias, key=orden)

    def backup_before_forget(self, now: Optional[datetime] = None) -> Path:
        """Copia la base con nombre propio antes de olvidar equipos.

        Antes se rehacia la copia diaria: olvidar otro equipo el mismo dia (o
        pulsar "Hacer copia ahora") la sobrescribia, y la unica copia con el
        primer equipo y su historial de hoy se perdia. Cada borrado tiene ahora
        la suya (`<prefijo>-olvido-AAAAMMDD-HHMMSS.db`, hora local; si ya
        existe una de ese segundo se anade "-2", "-3"...) y solo se rotan
        entre ellas: se conservan las FORGET_KEEP mas recientes.
        """
        if not self.enabled:
            raise BackupDisabled("Las copias de seguridad están desactivadas (backup_keep = 0).")
        momento = now or datetime.now(timezone.utc)
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=timezone.utc)
        sello = momento.astimezone().strftime("%Y%m%d-%H%M%S")
        with self._lock:
            # Dentro del mismo segundo, el sufijo siguiente al MAYOR que haya: si
            # se reutilizaba el primero libre (porque la rotacion lo acababa de
            # borrar), la copia nueva se ordenaba como la mas antigua y era la
            # siguiente en borrarse.
            usados = [self._forget_re.match(p.name) for p in self.forget_copies()]
            usados = [int(m.group(2) or 1) for m in usados if m and m.group(1) == sello]
            n = max(usados) + 1 if usados else 1
            nombre = f"{self.prefix}-olvido-{sello}" + (f"-{n}" if n > 1 else "")
            destino = self.directory / f"{nombre}.db"
            self._clean_leftovers()
            try:
                with self.db.connect() as conn:
                    size = copy_database(conn, destino)
            except (sqlite3.Error, OSError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.error("No se pudo copiar la base antes de olvidar equipos en %s: %s",
                          destino, exc)
                raise
            otras = [p for p in self.forget_copies() if p != destino]
            for vieja in otras[:max(0, len(otras) - (FORGET_KEEP - 1))]:
                try:
                    vieja.unlink()
                except OSError as exc:
                    log.warning("No se pudo retirar la copia antigua %s: %s", vieja, exc)
            self.last_error = None
            log.info("Copia previa a olvidar equipos: %s (%d bytes)", destino, size)
        return destino

    def _clean_leftovers(self) -> None:
        """Temporales de una copia que se corto de golpe (proceso cerrado a la
        fuerza, apagon). Solo los de esta base; nunca hay dos copias a la vez."""
        try:
            restos = [p for p in self.directory.iterdir() if self._tmp_re.match(p.name)]
        except OSError:
            return
        for resto in restos:
            try:
                resto.unlink()
                log.info("Retirado un temporal de una copia interrumpida: %s", resto.name)
            except OSError:
                pass

    def _prune(self, recien_hecha: Optional[Path] = None) -> int:
        """Borra las copias diarias que sobran (solo las de ese patron).

        Se ordenan por la fecha del nombre, pero la recien hecha no se borra
        nunca: con el reloj de la PC mal puesto (una copia con fecha futura, o
        una del ano 2000) la rotacion se llevaba la copia que acababa de hacer.
        """
        otras = [p for p in self.daily_copies() if p != recien_hecha]
        cupo = self.keep - (1 if recien_hecha is not None else 0)
        sobran = otras[:max(0, len(otras) - max(0, cupo))] if self.keep else []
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
        fechadas = []
        for copia in copias:
            try:
                fechadas.append((copia.stat(), copia))
            except OSError:
                continue
        if fechadas:
            # La ultima HECHA (por hora de escritura), no la de nombre mayor: con
            # el reloj mal puesto puede haber una copia con fecha futura.
            info, copia = max(fechadas, key=lambda par: par[0].st_mtime)
            ultima = {
                "file": copia.name,
                "at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                "size": info.st_size,
            }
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
    destino = (backup_dir_for(db_path)
               / f"{backup_prefix(db_path)}-v{version}-previa-{sello}.db")
    try:
        size = copy_database(conn, destino)
    except (sqlite3.Error, OSError) as exc:
        log.warning("No se pudo copiar la base antes de migrar el esquema: %s", exc)
        return None
    log.info("Copia previa a la migracion del esquema v%d: %s (%d bytes)",
             version, destino, size)
    return destino
