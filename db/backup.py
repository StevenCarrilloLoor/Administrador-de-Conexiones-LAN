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
pisa una buena.

Volver a una copia (`preparar_vuelta`) no toca nada con la aplicacion abierta: deja
una nota (`<prefijo>-volver.json`) y el cambio se hace al abrirla la proxima vez
(`aplicar_vuelta`, antes de abrir la base). La base de hoy se guarda antes como
`<prefijo>-antes-de-volver-AAAAMMDD-HHMMSS.db`, asi que tambien se puede deshacer.
Mientras la nota este pendiente, la copia elegida ni se rota ni se rehace.

Con la base de hoy danada tambien se vuelve (`esta_danada` la distingue de una
ocupada): se aparta entera, con su -wal, y se sigue. Si ni siquiera abre, el
lanzador ofrece `ultima_copia_buena` y la aplica con `recuperar_base`.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger("lanmanager.backup")

DEFAULT_KEEP = 7
# Copias previas a olvidar equipos que se conservan (rotan aparte de las diarias).
FORGET_KEEP = 5
# Copias de "antes de volver a otra copia" que se conservan (tambien aparte).
RESTORE_KEEP = 5
# Limite de ruta para las copias. MAX_PATH de Windows es 260 con el nulo
# final, pero SQLite falla ya desde 255 caracteres ("unable to open database
# file", medido por la revision); se deja margen.
_MAX_PATH = 250
# Ajuste donde la base recuerda la ultima vuelta que se le aplico.
_APLICADA = "restore_applied"


def backup_dir_for(db_path: str | Path) -> Path:
    return Path(db_path).resolve().parent / "backups"


def backup_prefix(db_path: str | Path) -> str:
    """Prefijo de las copias de una base: su nombre sin extension."""
    return Path(db_path).stem or "lanmanager"


def _tipos(prefijo: str) -> tuple:
    """((kind, patron), ...) de los nombres que usan las copias de esa base."""
    p, sello = re.escape(prefijo), r"\d{8}-\d{6}"
    return (("diaria", re.compile(rf"^{p}-(\d{{4}}-\d{{2}}-\d{{2}})\.db$")),
            ("olvido", re.compile(rf"^{p}-olvido-({sello})(?:-(\d+))?\.db$")),
            ("actualizacion", re.compile(rf"^{p}-v\d+-previa-{sello}\.db$")),
            ("antes_de_volver", re.compile(rf"^{p}-antes-de-volver-{sello}\.db$")))


class _NoPasaLaRevision(sqlite3.DatabaseError):
    """Se copio entera, pero `quick_check` encuentra danos."""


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
                raise _NoPasaLaRevision(f"la copia no supera quick_check: {check!r}")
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


class CopiaNoValida(ValueError):
    """Esa copia no existe, esta danada o es de una version mas nueva."""


def _solo_lectura(ruta: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{ruta.resolve().as_uri()}?mode=ro", uri=True)


def _revisar_copia(ruta: Path, *, version_maxima: int, a_fondo: bool) -> dict:
    """{devices, named, rules}: que hay dentro. CopiaNoValida si no se puede usar."""
    try:
        con = _solo_lectura(ruta)
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            cuenta = lambda q: int(con.execute(q).fetchone()[0])  # noqa: E731
            dentro = {"devices": cuenta("SELECT COUNT(*) FROM devices"),
                      "named": cuenta("SELECT COUNT(*) FROM devices WHERE COALESCE(custom_name, '') != ''"),
                      "rules": cuenta("SELECT COUNT(*) FROM rules WHERE active = 1")}
            sana = not a_fondo or str(con.execute("PRAGMA quick_check").fetchone()[0]).lower() == "ok"
        finally:
            con.close()
    except (sqlite3.Error, OSError) as exc:
        if _codigo(exc) & 0xFF == sqlite3.SQLITE_CANTOPEN or isinstance(exc, OSError):
            raise CopiaNoValida(f"No se pudo abrir la copia {ruta.name}. Puede tenerla otro programa.") from exc
        raise CopiaNoValida(f"La copia {ruta.name} está dañada y no se puede usar.") from exc
    if not sana:
        raise CopiaNoValida(f"La copia {ruta.name} está dañada y no se puede usar.")
    if version > version_maxima:
        raise CopiaNoValida(f"La copia {ruta.name} es de una versión más nueva de la aplicación. "
                            "Actualízala para poder usarla.")
    return dentro


def _nota(db_path: str | Path) -> Path:
    return backup_dir_for(db_path) / f"{backup_prefix(db_path)}-volver.json"


def _leer_nota(db_path: str | Path) -> Optional[dict]:
    try:
        datos = json.loads(_nota(db_path).read_text(encoding="utf-8"))
        return datos if isinstance(datos, dict) and datos.get("state") and datos.get("file") else None
    except (OSError, ValueError):
        return None


def _escribir_nota(db_path: str | Path, datos: dict) -> None:
    nota = _nota(db_path)
    tmp = nota.with_name(nota.name + ".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, nota)


def _codigo(exc: BaseException) -> int:
    return int(getattr(exc, "sqlite_errorcode", 0) or 0)


def esta_danada(exc: BaseException) -> bool:
    """Ese error dice que el archivo de la base esta roto (no que este ocupada)."""
    if isinstance(exc, _NoPasaLaRevision):
        return True
    codigo = _codigo(exc)
    return isinstance(exc, sqlite3.Error) and (
        codigo & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB) or codigo == sqlite3.SQLITE_IOERR_SHORT_READ)


def _no_se_puede_leer(ruta: Path) -> bool:
    """El disco no devuelve el archivo entero (sectores malos)."""
    try:
        with open(ruta, "rb") as f:
            while f.read(1 << 20):
                pass
        return False
    except PermissionError:
        return False            # lo tiene otro programa: no es un disco roto
    except OSError:
        return True


def _por_que_fallo(exc: BaseException) -> str:
    if isinstance(exc, CopiaNoValida):
        return str(exc)
    codigo = _codigo(exc) & 0xFF
    if codigo == sqlite3.SQLITE_FULL or getattr(exc, "errno", None) == 28 or getattr(exc, "winerror", None) == 112:
        return "No hay espacio en el disco para hacer el cambio. Libera espacio e inténtalo de nuevo."
    if isinstance(exc, PermissionError) or codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return ("La base de datos está en uso. Cierra todas las ventanas de la aplicación e inténtalo de nuevo.")
    return f"No se pudo leer o escribir en el disco ({exc}). Inténtalo de nuevo."


def _anotar(db_path: str | Path, datos: dict) -> None:
    """Escribe la nota; si no se puede, la aplicacion abre igual."""
    try:
        _escribir_nota(db_path, datos)
    except OSError as exc:
        log.error("No se pudo escribir %s: %s", _nota(db_path), exc)


def _vuelta_aplicada(base: Path) -> dict:
    """Lo que la propia base recuerda de la ultima vuelta: {} si nada."""
    if not base.exists():
        return {}
    try:
        con = _solo_lectura(base)
        try:
            fila = con.execute("SELECT value FROM settings WHERE key = ?", (_APLICADA,)).fetchone()
        finally:
            con.close()
        datos = json.loads(fila[0]) if fila else {}
        return datos if isinstance(datos, dict) else {}
    except (sqlite3.Error, OSError, ValueError):
        return {}


def _nombre_antes(db_path: str | Path) -> Path:
    momento = datetime.now()
    while True:
        antes = backup_dir_for(db_path) / f"{backup_prefix(db_path)}-antes-de-volver-{momento:%Y%m%d-%H%M%S}.db"
        if not antes.exists():
            return antes
        momento += timedelta(seconds=1)


def _guardar_la_de_hoy(base: Path, antes: Path) -> tuple[bool, Optional[list]]:
    """Copia la base de hoy en `antes` y lee su cuenta. (esta sana, cuenta o None).

    La cuenta es la de HOY: volver a una copia no puede dejarte fuera ni hacer
    valer otra vez una contrasena que ya cambiaste. None: no se ha podido leer.
    """
    actual = sqlite3.connect(str(base), timeout=2)
    try:
        # Si esta rota hay que guardarla como estaba: cerrar no debe volcarle el -wal.
        actual.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        sana = True
        try:
            copy_database(actual, antes)
        except (sqlite3.Error, OSError) as exc:
            if not esta_danada(exc) and not (_codigo(exc) & 0xFF == sqlite3.SQLITE_IOERR and _no_se_puede_leer(base)):
                raise
            log.warning("La base de hoy esta danada (%s): se aparta tal cual", exc)
            sana = False
        try:
            cuenta = actual.execute("SELECT key, value FROM settings WHERE key LIKE 'auth\\_%' ESCAPE '\\'").fetchall()
        except sqlite3.Error:
            if sana:
                raise
            cuenta = None
        if sana:
            # Falla si otro programa la tiene abierta: entonces no se cambia nada.
            modo = actual.execute("PRAGMA journal_mode = DELETE").fetchone()
            if str(modo[0]).lower() != "delete":
                raise PermissionError("otro programa tiene abierta la base")
        return sana, cuenta
    finally:
        actual.close()


def _apartar(base: Path, antes: Path) -> None:
    """Mueve la base danada (y su -wal) a `antes`. Nada cambia si otro la usa.

    Se mueve y no se copia: vale con el disco lleno o con sectores que no se leen.
    El -wal va primero: junto a la base nueva, SQLite se lo aplicaria a ella.
    """
    antes.parent.mkdir(parents=True, exist_ok=True)
    wal, su_wal = base.with_name(base.name + "-wal"), antes.with_name(antes.name + "-wal")
    con_wal = wal.exists()
    if con_wal:
        os.replace(wal, su_wal)
    try:
        base.with_name(base.name + "-shm").unlink(missing_ok=True)
        if base.exists():
            os.replace(base, antes)
    except OSError:
        if con_wal:
            os.replace(su_wal, wal)
        raise


def aplicar_vuelta(db_path: str | Path, nota: Optional[dict] = None) -> bool:
    """Cambia la base por la copia pedida. Se llama al arrancar, ANTES de abrirla.

    Si algo falla, la base de hoy se queda como esta y la nota dice por que: no
    se reintenta en cada arranque. Con la base de hoy danada se vuelve igual: lo
    danado se aparta entero, y si no se puede leer su cuenta se crea otra desde
    esta PC (la de la copia no: podria ser una contrasena que ya cambiaste).
    """
    from .database import BASE_SCHEMA_VERSION
    base = Path(db_path)
    nota = nota or _leer_nota(db_path)
    if not nota or nota["state"] != "pendiente":
        return False
    aplicada = _vuelta_aplicada(base)
    if nota.get("requested_at") and aplicada.get("requested_at") == nota["requested_at"]:
        # Ya se hizo, pero no se pudo anotar: repetirla se llevaria lo de despues.
        _anotar(db_path, {**nota, **aplicada, "state": "hecha"})
        return False
    nueva = base.with_name(base.name + ".volver")
    try:
        copia = backup_dir_for(db_path) / Path(str(nota["file"])).name
        if not copia.is_file():
            raise CopiaNoValida(f"La copia {copia.name} ya no está en la carpeta de copias. Elige otra.")
        _revisar_copia(copia, version_maxima=BASE_SCHEMA_VERSION, a_fondo=True)
        antes, habia = _nombre_antes(db_path), base.exists()
        origen = _solo_lectura(copia)
        try:
            copy_database(origen, nueva)
        finally:
            origen.close()
        sana, cuenta = _guardar_la_de_hoy(base, antes) if habia else (False, None)
        hecha = {"requested_at": nota.get("requested_at"), "previous": antes.name if habia else None,
                 "applied_at": datetime.now(timezone.utc).isoformat(), "account_lost": cuenta is None}
        destino = sqlite3.connect(str(nueva))
        try:
            with destino:
                destino.execute("DELETE FROM settings WHERE key LIKE 'auth\\_%' ESCAPE '\\' OR key = ?", (_APLICADA,))
                destino.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                                    [*(cuenta or []), (_APLICADA, json.dumps(hecha))])
        finally:
            destino.close()
        if not sana:
            _apartar(base, antes)
        os.replace(nueva, base)
    except (CopiaNoValida, sqlite3.Error, OSError) as exc:
        try:
            nueva.unlink(missing_ok=True)
        except OSError:
            pass
        log.error("No se pudo volver a la copia %s: %s", nota["file"], exc)
        _anotar(db_path, {**nota, "state": "fallo", "error": _por_que_fallo(exc)})
        return False
    log.info("Se volvio a la copia %s; la base anterior queda en %s", copia.name, hecha["previous"])
    _anotar(db_path, {**nota, **hecha, "state": "hecha"})
    viejas = sorted(backup_dir_for(db_path).glob(f"{backup_prefix(db_path)}-antes-de-volver-*.db"))[:-RESTORE_KEEP]
    for vieja in viejas:
        for archivo in (vieja, vieja.with_name(vieja.name + "-wal")):
            try:
                archivo.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("No se pudo retirar la copia antigua %s: %s", archivo, exc)
    return True


def ultima_copia_buena(db_path: str | Path) -> Optional[dict]:
    """La copia mas reciente que se puede usar: {file, at, devices, named, rules}.

    Las de «antes de volver» van al final: son lo que alguien decidio dejar atras.
    """
    from .database import BASE_SCHEMA_VERSION
    candidatas = []
    try:
        archivos = list(backup_dir_for(db_path).iterdir())
    except OSError:
        return None
    for ruta in archivos:
        tipo = next((t for t, patron in _tipos(backup_prefix(db_path)) if patron.match(ruta.name)), None)
        try:
            if tipo:
                candidatas.append((tipo != "antes_de_volver", ruta.stat().st_mtime, ruta.name, ruta))
        except OSError:
            continue
    for _, hora, nombre, ruta in sorted(candidatas, reverse=True):
        try:
            dentro = _revisar_copia(ruta, version_maxima=BASE_SCHEMA_VERSION, a_fondo=True)
        except CopiaNoValida:
            continue
        return {"file": nombre, "at": datetime.fromtimestamp(hora, timezone.utc).isoformat(), **dentro}
    return None


def recuperar_base(db_path: str | Path, file: Optional[str]) -> Optional[str]:
    """Con la base ilegible: vuelve a esa copia o, sin ninguna, empieza de cero.

    Lo danado se aparta entero en la carpeta de copias. Devuelve None si fue bien
    o el motivo por el que no se pudo (y entonces no se ha cambiado nada).
    """
    if file is None:
        try:
            _apartar(Path(db_path), _nombre_antes(db_path))
            return None
        except OSError as exc:
            log.error("No se pudo apartar la base danada: %s", exc)
            return _por_que_fallo(exc)
    nota = {"state": "pendiente", "file": file, "requested_at": datetime.now(timezone.utc).isoformat()}
    if aplicar_vuelta(db_path, nota):
        return None
    return (_leer_nota(db_path) or {}).get("error") or "No se pudo volver a esa copia."


class VueltaPendiente(RuntimeError):
    """Hacer esa copia ahora pisaria la que se eligio para volver."""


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
        self._tipos = _tipos(self.prefix)
        self._daily_re, self._forget_re = self._tipos[0][1], self._tipos[1][1]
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
        hoy = self.daily_path(self._day(now))
        if not self.enabled or hoy.exists() or hoy.name == self._elegida():
            return None
        return self.backup_now(now)

    def _elegida(self) -> Optional[str]:
        """La copia a la que se ha pedido volver: ni se borra ni se rehace."""
        nota = _leer_nota(self.db.path)
        return Path(str(nota["file"])).name if nota and nota["state"] == "pendiente" else None

    def backup_now(self, now: Optional[datetime] = None) -> dict:
        """Copia la base AHORA como la copia de hoy (rehace la de hoy si ya habia)."""
        if not self.enabled:
            raise BackupDisabled("Las copias de seguridad están desactivadas (backup_keep = 0).")
        with self._lock:
            destino = self.daily_path(self._day(now))
            if destino.name == self._elegida():
                raise VueltaPendiente(
                    "Has pedido volver a la copia de hoy y hacer otra ahora la cambiaría por lo que hay en este "
                    "momento. Reinicia la aplicación para volver a ella, o cancela la vuelta y repite la copia.")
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
            otras = [p for p in self.forget_copies() if p.name not in (destino.name, self._elegida())]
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
        Tampoco la elegida para volver, que no cuenta en el cupo.
        """
        elegida = self._elegida()
        otras = [p for p in self.daily_copies() if p != recien_hecha and p.name != elegida]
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
            "restore": _leer_nota(self.db.path),
        }

    # -- volver a una copia ----------------------------------------------------
    def listar(self) -> list[dict]:
        """Todas las copias, de la mas reciente a la mas antigua, con lo que hay dentro.

        kind: 'diaria' | 'olvido' (antes de olvidar equipos) | 'actualizacion' |
        'antes_de_volver'. `usable` es falso si esta danada o es de otra version.
        """
        copias = []
        try:
            archivos = list(self.directory.iterdir())
        except OSError:
            return []
        version = self.db.schema_version()
        for ruta in archivos:
            tipo = next((t for t, patron in self._tipos if patron.match(ruta.name)), None)
            if tipo is None:
                continue
            try:
                info = ruta.stat()
            except OSError:
                continue
            try:
                dentro = {**_revisar_copia(ruta, version_maxima=version, a_fondo=False), "usable": True}
            except CopiaNoValida as exc:
                dentro = {"devices": None, "named": None, "rules": None, "usable": False, "problem": str(exc)}
            copias.append({"file": ruta.name, "kind": tipo, "size": info.st_size,
                           "at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(), **dentro})
        return sorted(copias, key=lambda c: (c["at"], c["file"]), reverse=True)

    def preparar_vuelta(self, file: str) -> dict:
        """Deja apuntado que al abrir la aplicacion se vuelva a esa copia."""
        nombre = str(file or "")
        ruta = self.directory / nombre
        if not any(patron.match(nombre) for _, patron in self._tipos) or not ruta.is_file():
            raise CopiaNoValida("Esa copia ya no existe. Elige una de la lista.")
        dentro = _revisar_copia(ruta, version_maxima=self.db.schema_version(), a_fondo=True)
        _escribir_nota(self.db.path, {"state": "pendiente", "file": nombre, **dentro,
                                      "requested_at": datetime.now(timezone.utc).isoformat()})
        return self.status()

    def cancelar_vuelta(self) -> dict:
        _nota(self.db.path).unlink(missing_ok=True)
        return self.status()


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
