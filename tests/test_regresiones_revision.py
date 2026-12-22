"""Regresiones que senalaron los revisores de las correcciones de las pruebas
profundas, ya corregidas."""
import random
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest


# --------------------------------------------------------------------------- #
# Importacion ANSI: comprobacion lineal
# --------------------------------------------------------------------------- #
def _oraculo(antes, despues):
    """La version por conjuntos de posiciones (cuadratica, pero obvia)."""
    from api.routers.tools import _cabe_en_cp1252
    largos = sum(1 for c in antes if ord(c) > 0xFFFF)
    if not len(antes) <= len(despues) <= len(antes) + largos:
        return False
    pos, sustituye, n = {0}, False, len(despues)
    for c in antes:
        sig = set()
        if _cabe_en_cp1252(c):
            sig = {p + 1 for p in pos if p < n and despues[p] == c}
        else:
            sustituye = True
            for p in pos:
                if p < n and despues[p] == "?":
                    sig.add(p + 1)
                    if ord(c) > 0xFFFF and p + 1 < n and despues[p + 1] == "?":
                        sig.add(p + 2)
        if not sig:
            return False
        pos = sig
    return sustituye and n in pos


def test_la_comprobacion_ansi_coincide_con_la_version_obvia():
    from api.routers.tools import _cabe_en_cp1252, _sustituido_por_ansi
    alfabeto = ["a", "?", "b", "☕", "日", "\U0001F600", "\U0001F4F1", "ñ"]
    azar = random.Random(7)
    verdaderos = 0
    for _ in range(20000):
        antes = "".join(azar.choice(alfabeto) for _ in range(azar.randint(0, 8)))
        if azar.random() < 0.6:
            despues = "".join(c if _cabe_en_cp1252(c) else
                              ("??" if ord(c) > 0xFFFF and azar.random() < 0.5 else "?")
                              for c in antes)
            if azar.random() < 0.3 and despues:
                i = azar.randrange(len(despues))
                despues = despues[:i] + azar.choice("a?b") + despues[i + 1:]
        else:
            despues = "".join(azar.choice("a??b") for _ in range(azar.randint(0, 12)))
        esperado = _oraculo(antes, despues)
        assert _sustituido_por_ansi(antes, despues) is esperado, (ascii(antes), ascii(despues))
        verdaderos += esperado
    assert verdaderos > 1000, "la prueba cubre tambien los casos verdaderos"


@pytest.mark.parametrize("despues_extra", [0, -1])
def test_una_fila_llena_de_emojis_ya_no_congela_el_servidor(despues_extra):
    # Con la expresion regular, 30 emojis y una racha de '?' que no encajaba
    # probaban 2^30 combinaciones. Ahora es lineal (la nota admite 2000).
    from api.routers.tools import _sustituido_por_ansi
    antes = "Fiesta " + "\U0001F600" * 1993
    despues = "Fiesta " + "?" * (2 * 1993 + despues_extra) + "."
    inicio = time.perf_counter()
    assert _sustituido_por_ansi(antes, despues) is False
    assert time.perf_counter() - inicio < 0.5


# --------------------------------------------------------------------------- #
# DeviceDeltaTracker: huellas, no copias del inventario
# --------------------------------------------------------------------------- #
def test_el_tracker_guarda_huellas_y_sigue_detectando_cambios_y_retirados():
    from api.ws import DeviceDeltaTracker
    t = DeviceDeltaTracker()
    a = {"id": 1, "display_name": "TV", "notes": "x" * 2000, "last_seen": "1"}
    b = {"id": 2, "display_name": "PC", "notes": "", "last_seen": "1"}
    for _ in range(16):
        t.note_hello([a, b])
    assert all(isinstance(v, bytes) and len(v) == 16
               for base in t._hello_bases for v in base.values()), "16 bytes por equipo"
    d = t.diff([{**a, "display_name": "Tele"}])
    assert [x["id"] for x in d["changed"]] == [1] and d["removed"] == [2]
    assert all(isinstance(v, bytes) and len(v) == 16 for v in t._snapshot.values())
    # Lo volatil no cuenta como cambio; lo demas si.
    assert t.diff([{**a, "display_name": "Tele", "last_seen": "2"}]) is None


# --------------------------------------------------------------------------- #
# Sesiones: tope de revocadas y usuarios no ASCII
# --------------------------------------------------------------------------- #
def _auth(db):
    from api.auth import AuthService
    from db.repositories import SettingsRepository
    auth = AuthService(SettingsRepository(db))
    auth.setup("José", "Xy7#kq2Lmn")
    return auth


def test_un_usuario_no_ascii_puede_volver_a_entrar(db):
    auth = _auth(db)
    assert auth.verify_credentials("José", "Xy7#kq2Lmn") is True
    assert auth.verify_credentials(" José ", "Xy7#kq2Lmn") is True
    assert auth.verify_credentials("Jose", "Xy7#kq2Lmn") is False
    assert auth.verify_credentials("x \ud800", "Xy7#kq2Lmn") is False, "sin 500"


def test_pasado_el_tope_de_revocadas_no_vuelve_a_valer_ninguna(db, monkeypatch):
    import api.auth as modulo
    monkeypatch.setattr(modulo, "_MAX_REVOKED", 5)
    auth = _auth(db)
    primera = auth.create_session_token("José")
    viva = auth.create_session_token("José")
    auth.revoke_session(primera)
    assert auth.verify_session_token(primera) is None
    for _ in range(5):
        auth.revoke_session(auth.create_session_token("José"))
    # Antes se descartaban las mas antiguas y la primera volvia a valer.
    assert auth.verify_session_token(primera) is None
    assert auth.verify_session_token(viva) is None, "se cerraron todas (nueva generacion)"
    assert auth.verify_session_token(auth.create_session_token("José")) == "José"


async def test_el_login_con_un_usuario_no_ascii_no_da_500(client_auth):
    r = await client_auth.post("/api/auth/setup", json={"username": "José", "password": "Xy7#kq2Lmn"})
    assert r.status_code == 200
    r = await client_auth.post("/api/auth/login", json={"username": "José", "password": "Xy7#kq2Lmn"})
    assert r.status_code == 200
    r = await client_auth.post("/api/auth/login", json={"username": "José ", "password": "mala-1234"})
    assert r.status_code == 401


# --------------------------------------------------------------------------- #
# Copias de olvido: nombres, limite de ruta y ultimo error
# --------------------------------------------------------------------------- #
def _servicio(tmp_path):
    from db.backup import BackupService
    from db.database import Database
    db = Database(str(tmp_path / "lanmanager.db"))
    db.init()
    return BackupService(db, keep=7)


def test_en_el_mismo_segundo_no_se_reutilizan_sufijos_ni_se_pierden_las_nuevas(tmp_path):
    svc = _servicio(tmp_path)
    momento = datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc)
    hechas = [svc.backup_before_forget(momento).name for _ in range(9)]
    assert len(set(hechas)) == 9, "cada olvido con su nombre"
    quedan = [p.name for p in svc.forget_copies()]
    assert quedan == hechas[-5:], "se conservan las 5 MAS RECIENTES, en orden"


def test_una_copia_de_olvido_correcta_limpia_el_error_anterior(tmp_path, monkeypatch):
    svc = _servicio(tmp_path)
    import db.backup as modulo
    original = modulo.copy_database

    def falla(source, dest):
        raise OSError("disco lleno")
    monkeypatch.setattr(modulo, "copy_database", falla)
    with pytest.raises(OSError):
        svc.backup_before_forget()
    assert svc.status()["last_error"] == "OSError: disco lleno"
    monkeypatch.setattr(modulo, "copy_database", original)
    svc.backup_before_forget()
    assert svc.status()["last_error"] is None


@pytest.mark.skipif(__import__("os").name != "nt", reason="limite de rutas de Windows")
def test_el_limite_de_ruta_deja_margen_para_sqlite(tmp_path):
    from db.backup import _MAX_PATH, copy_database
    from db.database import Database
    assert _MAX_PATH <= 254, "SQLite falla ya desde 255 caracteres"
    db = Database(str(tmp_path / "x.db"))
    db.init()
    base = str(tmp_path.resolve())
    relleno = "c" * (_MAX_PATH + 1 - len(base) - len("\\copia.db.tmp") - 1)
    destino = Path(base) / relleno / "copia.db"
    assert len(str(destino) + ".tmp") == _MAX_PATH + 1
    with db.connect() as conn, pytest.raises(OSError, match="demasiado larga"):
        copy_database(conn, destino)


# --------------------------------------------------------------------------- #
# Interfaz enrutada: no se aplica si no se puede guardar
# --------------------------------------------------------------------------- #
async def test_si_config_ini_no_se_puede_guardar_la_interfaz_no_se_cambia(app, client, tmp_path, monkeypatch):
    import api.config as config_module
    ini = tmp_path / "config.ini"
    original = b"[scan]\nrouted_interface = 12\nrouted_interface = 13\n"
    ini.write_bytes(original)
    monkeypatch.setattr(config_module, "CONFIG_FILE", ini)
    aplicadas = []
    app.state.routed_presence.set_interface_preference = lambda value: aplicadas.append(value) or {
        "interface_preference": value, "installed_count": 0}
    r = await client.put("/api/network/routed-interface", json={"interface": "auto"})
    assert r.status_code == 400 and "No se guardo la interfaz" in r.json()["detail"]
    assert aplicadas == [], "antes se aplicaba en memoria aunque el guardado fallara"
    assert ini.read_bytes() == original
