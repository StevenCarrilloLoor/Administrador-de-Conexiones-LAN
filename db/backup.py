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

El cambio aguanta un corte en cualquier paso: la copia se prepara al lado
(`<base>.volver`, ya con la cuenta de hoy) y, si la luz se va con la danada
apartada y la nueva sin poner, el arranque siguiente lo termina.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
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
# Un antivirus abre un archivo recien escrito y lo suelta enseguida: se insiste.
_INTENTOS, _ESPERA = 10, 0.3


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


class BaseVacia(sqlite3.DatabaseError):
    """El archivo se quedo en 0 bytes. SQLite lo tomaria por una base nueva."""


class VueltaAMedias(RuntimeError):
    """La copia esta lista y no se deja poner en su sitio: el arranque siguiente lo termina."""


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


class CopiaOcupada(CopiaNoValida):
    """Puede estar bien, pero ahora la tiene abierta otro programa."""


class CopiaMasNueva(CopiaNoValida):
    """La hizo una version posterior: con esta no se puede usar."""

    def __init__(self, texto: str, version: int):
        super().__init__(texto)
        self.version = version


_DANADA = "Esta copia está dañada y no se puede usar."


def _solo_lectura(ruta: Path, espera: float = 5) -> sqlite3.Connection:
    return sqlite3.connect(f"{ruta.resolve().as_uri()}?mode=ro", uri=True, timeout=espera)


def _revisar_copia(ruta: Path, *, version_maxima: int) -> dict:
    """{devices, named, rules, schema_version}: que hay dentro. CopiaNoValida si no se
    puede usar; el texto no nombra el archivo porque lo lee la persona, junto a su fila."""
    try:
        # Si otro programa la tiene, SQLite insiste segundo y medio antes de decirlo
        # y aqui se pregunta diez veces: 18 s con la ventana sin salir. Abrirla a
        # secas contesta al momento.
        open(ruta, "rb").close()
        con = _solo_lectura(ruta)
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            dentro = {**_contar(con), "schema_version": int(version)}
            sana = str(con.execute("PRAGMA quick_check").fetchone()[0]).lower() == "ok"
        finally:
            con.close()
    except (sqlite3.Error, OSError) as exc:
        if _la_tiene_otro(exc, ruta):
            raise CopiaOcupada("Ahora no se puede abrir esta copia: quizá la tiene otro programa, como el "
                               "antivirus. Espera un minuto y vuelve a mirar.") from exc
        raise CopiaNoValida(_DANADA) from exc
    if not sana:
        raise CopiaNoValida(_DANADA)
    if version > version_maxima:
        raise CopiaMasNueva("Esta copia es de una versión más nueva de la aplicación. "
                            "Actualízala para poder usarla.", int(version))
    return dentro


def _la_tiene_otro(exc: BaseException, ruta: Path) -> bool:
    """Ese error es de otro programa (un antivirus, uno de copias), no de la copia."""
    codigo = _codigo(exc) & 0xFF
    return (isinstance(exc, OSError) or codigo in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            # Con un trozo bloqueado, SQLite dice lo mismo que con el disco roto.
            or (codigo == sqlite3.SQLITE_IOERR and not _no_se_puede_leer(ruta)))


def _contar(con: sqlite3.Connection) -> dict:
    """Lo mismo en una copia que en la base de hoy: si no, compararlas engañaria."""
    cuenta = lambda q: int(con.execute(q).fetchone()[0])  # noqa: E731
    return {"devices": cuenta("SELECT COUNT(*) FROM devices"),
            "named": cuenta("SELECT COUNT(*) FROM devices WHERE COALESCE(custom_name, '') != ''"),
            "rules": cuenta("SELECT COUNT(*) FROM rules WHERE active = 1")}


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
    if isinstance(exc, (_NoPasaLaRevision, BaseVacia)):
        return True
    codigo = _codigo(exc)
    return isinstance(exc, sqlite3.Error) and (
        codigo & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB) or codigo == sqlite3.SQLITE_IOERR_SHORT_READ)


def _no_se_puede_leer(ruta: Path) -> bool:
    """El disco no devuelve el archivo entero (sectores malos)."""
    try:
        f = open(ruta, "rb")
    except PermissionError:
        return False            # lo tiene otro programa: no es un disco roto
    except OSError:
        return True
    with f:
        try:
            while _leer_trozo(f):
                pass
            return False
        except OSError as exc:
            # Un sector malo tambien llega como PermissionError (Windows: 23, CRC).
            # Solo el 33 dice que otro programa tiene bloqueado ese trozo.
            return getattr(exc, "winerror", None) != 33


def _leer_trozo(f) -> bytes:
    """Como f.read(1 MB), pero conservando el codigo de error de Windows."""
    if os.name != "nt":
        return f.read(1 << 20)
    import _winapi
    import msvcrt
    return _winapi.ReadFile(msvcrt.get_osfhandle(f.fileno()), 1 << 20)[0]


def base_rota(exc: BaseException, db_path: str | Path) -> bool:
    """¿La base no se puede usar y hay que ofrecer una copia? (No si esta ocupada.)"""
    return esta_danada(exc) or (
        _codigo(exc) & 0xFF == sqlite3.SQLITE_IOERR and _no_se_puede_leer(Path(db_path)))


def se_quedo_vacia(db_path: str | Path) -> bool:
    """0 bytes donde habia una base: quedan copias, o su diario. Una recien creada no tiene nada de eso."""
    base = Path(db_path)
    try:
        if base.stat().st_size:
            return False
        wal = base.with_name(base.name + "-wal")
        if wal.exists() and wal.stat().st_size:
            return True
        tipos = _tipos(backup_prefix(base))
        return any(patron.match(p.name) for p in backup_dir_for(base).iterdir() for _, patron in tipos)
    except OSError:
        return False


def _por_que_fallo(exc: BaseException) -> str:
    if isinstance(exc, CopiaNoValida):
        return str(exc)
    codigo = _codigo(exc) & 0xFF
    if codigo == sqlite3.SQLITE_FULL or getattr(exc, "errno", None) == 28 or getattr(exc, "winerror", None) == 112:
        return "No hay espacio en el disco para hacer el cambio. Libera espacio e inténtalo de nuevo."
    if isinstance(exc, PermissionError) or codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return ("Otro programa, quizá el antivirus, tenía abierto el archivo de tus datos. "
                "Espera un minuto e inténtalo de nuevo.")
    if codigo == sqlite3.SQLITE_READONLY:
        return ("Windows no deja escribir en la base de datos. Comprueba en sus Propiedades que no esté marcada como "
                "«Solo lectura» e inténtalo de nuevo.")
    return f"No se pudo leer o escribir en el disco ({exc}). Inténtalo de nuevo."


def _anotar(db_path: str | Path, datos: dict) -> None:
    """Escribe la nota; si no se puede, la aplicacion abre igual."""
    try:
        _escribir_nota(db_path, datos)
    except OSError as exc:
        log.error("No se pudo escribir %s: %s", _nota(db_path), exc)


def _vuelta_aplicada(base: Path) -> dict:
    """Lo que la propia base recuerda de la ultima vuelta: {} si nada."""
    try:
        if not base.stat().st_size:      # ni abrirla: SQLite borraria su -wal
            return {}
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


# Python 3.12 o posterior. En 3.11 no existe y se abre en solo lectura (ver abajo).
_CON_SETCONFIG = hasattr(sqlite3.Connection, "setconfig")


def _guardar_la_de_hoy(base: Path, antes: Path) -> tuple[bool, Optional[list]]:
    """Copia la base de hoy en `antes` y lee su cuenta. (esta sana, cuenta o None).

    La cuenta es la de HOY: volver a una copia no puede dejarte fuera ni hacer
    valer otra vez una contrasena que ya cambiaste. None: no se ha podido leer.
    """
    # Si esta rota hay que guardarla como estaba: cerrar no debe volcarle el -wal.
    actual = sqlite3.connect(str(base), timeout=2) if _CON_SETCONFIG else _solo_lectura(base, espera=2)
    try:
        if _CON_SETCONFIG:
            actual.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        sana = True
        try:
            copy_database(actual, antes)
        except (sqlite3.Error, OSError) as exc:
            if not base_rota(exc, base):
                raise
            log.warning("La base de hoy esta danada (%s): se aparta tal cual", exc)
            sana = False
        if sana and not actual.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone():
            log.warning("La base de hoy no tiene tablas: se aparta tal cual")
            sana = False
        try:
            cuenta = actual.execute("SELECT key, value FROM settings WHERE key LIKE 'auth\\_%' ESCAPE '\\'").fetchall()
        except sqlite3.Error:
            if sana:
                raise
            cuenta = None
        if sana:
            if not _CON_SETCONFIG:      # esta sana: ya se puede abrir para escribir
                actual.close()
                actual = sqlite3.connect(str(base), timeout=2)
            # Falla si otro programa la tiene abierta: entonces no se cambia nada.
            modo = actual.execute("PRAGMA journal_mode = DELETE").fetchone()
            if str(modo[0]).lower() != "delete":
                raise PermissionError("otro programa tiene abierta la base")
    finally:
        actual.close()
    if sana and base.with_name(base.name + "-wal").exists():
        # SQLite dice «delete» aunque no haya podido borrarlo, y ese diario se le
        # aplicaria a la base nueva: una mezcla de las dos.
        raise PermissionError("otro programa tiene abierto el diario de la base")
    return sana, cuenta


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


def _devolver(base: Path, antes: Path) -> bool:
    """Deshace `_apartar`: la base danada vuelve a su sitio con su -wal."""
    try:
        os.replace(antes, base)
        su_wal = antes.with_name(antes.name + "-wal")
        if su_wal.exists():
            os.replace(su_wal, base.with_name(base.name + "-wal"))
    except OSError as exc:
        log.error("No se pudo devolver la base a su sitio: %s", exc)
    return base.exists()


def _poner(nueva: Path, base: Path) -> None:
    for quedan in reversed(range(_INTENTOS)):
        try:
            os.replace(nueva, base)
            return
        except PermissionError:
            if not quedan:
                raise
            time.sleep(_ESPERA)


def _a_medias(exc: BaseException) -> VueltaAMedias:
    log.error("La copia esta lista pero no se pudo poner en su sitio: %s", exc)
    return VueltaAMedias(
        "La copia está lista, pero otro programa (un antivirus o uno de copias) tiene abierto el archivo y no deja "
        "ponerla en su sitio. Espera un minuto y vuelve a abrir la aplicación: se terminará sola. No se ha perdido nada.")


def _terminar_la_cortada(db_path: str | Path, base: Path, nueva: Path) -> bool:
    """La luz se fue con la base danada ya apartada y la nueva sin poner: se pone ahora."""
    if base.exists() or not (hecha := _vuelta_aplicada(nueva)) or not hecha.get("file"):
        return False
    try:
        con = _solo_lectura(nueva)
        try:
            if str(con.execute("PRAGMA quick_check").fetchone()[0]).lower() != "ok":
                return False
        finally:
            con.close()
    except sqlite3.Error:
        return False
    try:
        _poner(nueva, base)
    except OSError as exc:
        raise _a_medias(exc) from exc
    nota = _leer_nota(db_path) or {}
    if nota.get("requested_at") != hecha.get("requested_at"):
        nota = {}
    log.warning("Se termino la vuelta a la copia %s, que se habia cortado", hecha["file"])
    _anotar(db_path, {**nota, **hecha, "state": "hecha"})
    return True


def aplicar_vuelta(db_path: str | Path, nota: Optional[dict] = None) -> bool:
    """Cambia la base por la copia pedida. Se llama al arrancar, ANTES de abrirla.

    Si algo falla, la base de hoy se queda como esta y la nota dice por que: no
    se reintenta en cada arranque. Con la base de hoy danada se vuelve igual: lo
    danado se aparta entero, y si no se puede leer su cuenta se crea otra desde
    esta PC (la de la copia no: podria ser una contrasena que ya cambiaste).
    """
    from .database import BASE_SCHEMA_VERSION
    base = Path(db_path)
    nueva = base.with_name(base.name + ".volver")
    if _terminar_la_cortada(db_path, base, nueva):
        return True
    if base.exists():
        try:
            nueva.unlink(missing_ok=True)       # resto de un intento que no se hizo
        except OSError:
            pass
    nota = nota or _leer_nota(db_path)
    if not nota or nota["state"] != "pendiente":
        return False
    aplicada = _vuelta_aplicada(base)
    if nota.get("requested_at") and aplicada.get("requested_at") == nota["requested_at"]:
        # Ya se hizo, pero no se pudo anotar: repetirla se llevaria lo de despues.
        _anotar(db_path, {**nota, **aplicada, "state": "hecha"})
        return False
    habia, lista = base.exists(), False
    try:
        copia = backup_dir_for(db_path) / Path(str(nota["file"])).name
        if not copia.is_file():
            raise CopiaNoValida("Esa copia ya no está en la carpeta de copias. Elige otra.")
        dentro = _revisar_copia(copia, version_maxima=BASE_SCHEMA_VERSION)
        antes = _nombre_antes(db_path)
        origen = _solo_lectura(copia)
        try:
            copy_database(origen, nueva)
        finally:
            origen.close()
        # Con 0 bytes ni se abre: SQLite la daria por buena y borraria su -wal.
        sana, cuenta = _guardar_la_de_hoy(base, antes) if habia and base.stat().st_size else (False, None)
        hecha = {"file": copia.name, "requested_at": nota.get("requested_at"), "previous": antes.name if habia else None,
                 "applied_at": datetime.now(timezone.utc).isoformat(), "account_lost": cuenta is None,
                 # Lo de antes solo sirve para deshacer si estaba sano.
                 "previous_damaged": habia and not sana}
        destino = sqlite3.connect(str(nueva))
        try:
            destino.execute("PRAGMA journal_mode = MEMORY")      # sin un -journal que otro intento heredaria
            with destino:
                destino.execute("DELETE FROM settings WHERE key LIKE 'auth\\_%' ESCAPE '\\' OR key = ?", (_APLICADA,))
                destino.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                                    [*(cuenta or []), (_APLICADA, json.dumps(hecha))])
        finally:
            destino.close()
        lista = True
        if not sana:
            _apartar(base, antes)
        _poner(nueva, base)
    except (CopiaNoValida, sqlite3.Error, OSError) as exc:
        # Nunca se sigue sin base: la aplicacion crearia una vacia en su lugar.
        if lista and not base.exists() and not (habia and _devolver(base, antes)):
            raise _a_medias(exc) from exc
        try:
            nueva.unlink(missing_ok=True)
        except OSError:
            pass
        log.error("No se pudo volver a la copia %s: %s", nota["file"], exc)
        _anotar(db_path, {**nota, "state": "fallo", "error": _por_que_fallo(exc)})
        return False
    log.info("Se volvio a la copia %s; la base anterior queda en %s", copia.name, hecha["previous"])
    _anotar(db_path, {**nota, **dentro, **hecha, "state": "hecha"})
    patron = dict(_tipos(backup_prefix(db_path)))["antes_de_volver"]
    viejas = sorted(p for p in backup_dir_for(db_path).iterdir() if patron.match(p.name))[:-RESTORE_KEEP]
    for vieja in viejas:
        for archivo in (vieja, vieja.with_name(vieja.name + "-wal")):
            try:
                archivo.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("No se pudo retirar la copia antigua %s: %s", archivo, exc)
    return True


def ultima_copia_buena(db_path: str | Path) -> Optional[dict]:
    """La copia mas reciente que se puede usar: {file, at, devices, named, rules, busy}.

    Las de «antes de volver» van al final: son lo que alguien decidio dejar atras.
    `busy`: hora de una mas reciente que ahora tiene abierta otro programa. Si solo
    hay de esas, `file` es None: no se sabe si sirven, que no es que no haya.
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
    ocupada, intentos = None, _INTENTOS
    for _, hora, nombre, ruta in sorted(candidatas, reverse=True):
        cuando = datetime.fromtimestamp(hora, timezone.utc).isoformat()
        while True:
            try:
                dentro = _revisar_copia(ruta, version_maxima=BASE_SCHEMA_VERSION)
                return {"file": nombre, "at": cuando, "busy": ocupada, **dentro}
            except CopiaOcupada:
                if intentos > 1:              # entre todas, unos tres segundos
                    intentos -= 1
                    time.sleep(_ESPERA)
                    continue
                ocupada = ocupada or cuando
            except CopiaNoValida:
                pass
            break
    return {"file": None, "at": None, "busy": ocupada} if ocupada else None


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
    try:
        if aplicar_vuelta(db_path, nota):
            return None
    except VueltaAMedias as exc:
        return str(exc)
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
        self._avisadas: set = set()         # copias que no sirven ya apuntadas en el registro
        self._miradas: dict = {}            # lo que hay en cada copia, mientras el archivo no cambie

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
            raise BackupDisabled("Las copias de seguridad están apagadas.")
        with self._lock:
            destino = self.daily_path(self._day(now))
            if destino.name == self._elegida():
                raise VueltaPendiente(
                    "Has pedido volver a la copia de hoy y hacer otra ahora la cambiaría por lo que hay en este "
                    "momento. Cierra y abre la aplicación para volver a ella, o cancela la vuelta y repite la copia.")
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
            raise BackupDisabled("Las copias de seguridad están apagadas.")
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

    @staticmethod
    def _ficha(ruta: Path) -> Optional[dict]:
        """{file, at, size} de una copia; None si no esta."""
        try:
            info = ruta.stat()
        except OSError:
            return None
        return {"file": ruta.name, "size": info.st_size,
                "at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}

    def _vuelta(self) -> Optional[dict]:
        """Como va la vuelta pedida, siempre con los mismos campos (None: no se sabe).

        `state`: 'pendiente' (se hara al cerrar y abrir), 'hecha' o 'fallo' (y `error`
        dice por que). `undo_file`: la copia de lo que habia antes, si sigue ahi: volver
        a ella es deshacer. `previous_damaged`: lo de antes estaba dañado; quedo apartado, pero
        no sirve para deshacer. `copy_exists`: si la elegida sigue ahi para intentarlo otra vez.
        """
        nota = _leer_nota(self.db.path)
        if nota is None:
            return None
        nombre, previa = Path(str(nota["file"])).name, nota.get("previous")
        copia = self._ficha(self.directory / nombre)
        quedo = self._ficha(self.directory / Path(str(previa)).name) if previa and nota["state"] == "hecha" else None
        danada = quedo is not None and (nota.get("previous_damaged") or self._mirar(
            self.directory / quedo["file"], quedo, self.db.schema_version())["state"] in ("danada", "mas_nueva"))
        return {"state": nota["state"], "file": nombre, "kind": self._tipo(nombre),
                "copy_at": nota.get("copy_at") or (copia or {}).get("at"), "copy_exists": copia is not None,
                **{k: nota.get(k) for k in ("devices", "named", "rules", "requested_at", "applied_at", "previous",
                                            "account_lost", "error")},
                "previous_damaged": bool(danada), "undo_file": quedo["file"] if quedo and not danada else None}

    def _tipo(self, nombre: str) -> Optional[str]:
        return next((t for t, patron in self._tipos if patron.match(nombre)), None)

    def status(self, now: Optional[datetime] = None) -> dict:
        """`last`: la ultima diaria hecha. `today`: la de hoy, que «Hacer una copia
        ahora» sustituiria (None si aun no hay)."""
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
            "today": self._ficha(self.daily_path(self._day(now))),
            "last_error": self.last_error,
            "restore": self._vuelta(),
        }

    def ahora(self) -> Optional[dict]:
        """{devices, named, rules} de la base de hoy, contado como en las copias."""
        try:
            with self.db.connect() as con:
                return _contar(con)
        except sqlite3.Error as exc:
            log.warning("No se pudo contar lo que hay ahora en la base: %s", exc)
            return None

    # -- volver a una copia ----------------------------------------------------
    def listar(self) -> list[dict]:
        """Todas las copias, de la mas reciente a la mas antigua, con lo que hay dentro.

        kind: 'diaria' | 'olvido' (antes de olvidar equipos) | 'actualizacion' |
        'antes_de_volver'. `state`: 'ok', 'danada', 'mas_nueva' (la hizo una version
        posterior) u 'ocupada' (ahora la tiene otro programa: puede estar bien).
        `usable` es solo el primero, y `problem` dice lo que pasa en los demas.
        """
        copias = []
        try:
            archivos = list(self.directory.iterdir())
        except OSError:
            return []
        version = self.db.schema_version()
        for ruta in archivos:
            tipo, ficha = self._tipo(ruta.name), self._ficha(ruta)
            if tipo is None or ficha is None:
                continue
            copias.append({**ficha, "kind": tipo, **self._mirar(ruta, ficha, version)})
        return sorted(copias, key=lambda c: (c["at"], c["file"]), reverse=True)

    def _mirar(self, ruta: Path, ficha: dict, version: int) -> dict:
        """Una copia revisada ENTERA: con mirarla por encima, una rota salia como buena hasta
        pulsar «Volver a esta». Una vez por archivo; si estaba ocupada, se mira otra vez."""
        clave = (ficha["file"], ficha["at"], ficha["size"])
        if clave in self._miradas:
            return dict(self._miradas[clave])
        try:
            dentro = {**_revisar_copia(ruta, version_maxima=version),
                      "state": "ok", "newer": False, "usable": True, "problem": None}
        except CopiaNoValida as exc:
            nueva = isinstance(exc, CopiaMasNueva)
            estado = "mas_nueva" if nueva else "ocupada" if isinstance(exc, CopiaOcupada) else "danada"
            dentro = {"devices": None, "named": None, "rules": None, "state": estado, "usable": False,
                      "schema_version": getattr(exc, "version", None), "newer": True if nueva else None,
                      "problem": str(exc)}
            if (*clave, estado) not in self._avisadas:      # una vez, no en cada visita
                self._avisadas.add((*clave, estado))
                log.warning("La copia %s no se puede usar (%s): %s", ruta, estado, exc.__cause__ or exc)
        if dentro["state"] != "ocupada":
            self._miradas[clave] = dentro
        return dict(dentro)

    def preparar_vuelta(self, file: str) -> dict:
        """Deja apuntado que al abrir la aplicacion se vuelva a esa copia."""
        try:        # la ruta sale de mirar la carpeta, no del nombre que llega en la peticion
            ruta = next((p for p in self.directory.iterdir() if p.name == file and p.is_file()
                         and any(patron.match(p.name) for _, patron in self._tipos)), None)
        except OSError:
            ruta = None
        if ruta is None:
            raise CopiaNoValida("Esa copia ya no existe. Elige una de la lista.")
        with self._lock:        # si se esta rehaciendo ahora mismo, se elige la que quede
            dentro = _revisar_copia(ruta, version_maxima=self.db.schema_version())
            _escribir_nota(self.db.path, {"state": "pendiente", "file": ruta.name, **dentro,
                                          "copy_at": (self._ficha(ruta) or {}).get("at"),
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
