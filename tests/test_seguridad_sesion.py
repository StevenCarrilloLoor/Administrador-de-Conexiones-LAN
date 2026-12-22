"""Endurecimiento del acceso: sesiones, fuerza bruta, alta de cuenta y secretos."""
import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

from api.auth import (
    AuthService,
    LoginThrottle,
    hash_password,
    validate_password_strength,
    verify_password,
)
from db import secret_store


# --------------------------------------------------------------------------- #
# Sesiones firmadas
# --------------------------------------------------------------------------- #
def test_cambiar_la_contrasena_invalida_las_sesiones_abiertas(repos):
    """Si cambias la contraseña por sospecha de acceso ajeno, el intruso debe salir."""
    auth = AuthService(repos["set"])
    auth.setup("steven", "ClaveBuena1")
    token = auth.create_session_token("steven")
    assert auth.verify_session_token(token) == "steven"

    auth.change_password("ClaveBuena1", "OtraClave99")

    assert auth.verify_session_token(token) is None
    nuevo = auth.create_session_token("steven")
    assert auth.verify_session_token(nuevo) == "steven"


def test_revocar_todas_las_sesiones(repos):
    auth = AuthService(repos["set"])
    auth.setup("steven", "ClaveBuena1")
    token = auth.create_session_token("steven")
    auth.revoke_all_sessions()
    assert auth.verify_session_token(token) is None


def test_token_de_usuario_inexistente_se_rechaza(repos):
    auth = AuthService(repos["set"])
    auth.setup("steven", "ClaveBuena1")
    ajeno = auth.create_session_token("otro_usuario")
    assert auth.verify_session_token(ajeno) is None


def test_token_expirado_se_rechaza(repos):
    auth = AuthService(repos["set"])
    auth.setup("steven", "ClaveBuena1")
    assert auth.verify_session_token(auth.create_session_token("steven", ttl=-1)) is None


# --------------------------------------------------------------------------- #
# Contraseñas
# --------------------------------------------------------------------------- #
def test_contrasena_larga_no_se_trunca_en_72_bytes():
    """bcrypt ignora lo que pasa de 72 bytes: sin pre-condensar, dos claves muy
    largas con el mismo prefijo abrian la misma cuenta."""
    base = "A" * 72
    almacenado = hash_password(base + "SUFIJO-CORRECTO")
    assert verify_password(base + "SUFIJO-CORRECTO", almacenado) is True
    assert verify_password(base + "SUFIJO-DISTINTO", almacenado) is False


def test_contrasena_con_acentos_larga_funciona():
    clave = "contraseñaÑ" * 12          # supera 72 bytes en UTF-8
    almacenado = hash_password(clave)
    assert verify_password(clave, almacenado) is True


@pytest.mark.parametrize("mala", ["corta1", "1234567", "password", "aaaaaaaa", ""])
def test_contrasenas_debiles_rechazadas(mala):
    with pytest.raises(ValueError):
        validate_password_strength(mala)


def test_contrasena_aceptable():
    validate_password_strength("Rojo-Verde-42")


def test_setup_exige_la_longitud_minima(repos):
    auth = AuthService(repos["set"])
    with pytest.raises(ValueError):
        auth.setup("steven", "corta1")


# --------------------------------------------------------------------------- #
# Freno a la fuerza bruta
# --------------------------------------------------------------------------- #
def test_el_freno_bloquea_tras_los_fallos_permitidos():
    freno = LoginThrottle(allowed_failures=3, base_lock_seconds=30)
    for intento in range(3):
        assert freno.register_failure("10.0.0.5", now=100.0) == 0, intento
        assert freno.retry_after("10.0.0.5", now=100.0) == 0

    bloqueo = freno.register_failure("10.0.0.5", now=100.0)
    assert bloqueo == 30
    assert freno.retry_after("10.0.0.5", now=100.0) == 30
    # Pasado el tiempo, se puede volver a intentar.
    assert freno.retry_after("10.0.0.5", now=131.0) == 0


def test_el_bloqueo_crece_y_tiene_techo():
    freno = LoginThrottle(allowed_failures=1, base_lock_seconds=10, max_lock_seconds=60)
    assert freno.register_failure("ip", now=0.0) == 0       # el primero se tolera
    assert freno.register_failure("ip", now=0.0) == 10
    assert freno.register_failure("ip", now=0.0) == 20
    assert freno.register_failure("ip", now=0.0) == 40
    assert freno.register_failure("ip", now=0.0) == 60
    assert freno.register_failure("ip", now=0.0) == 60      # techo


def test_un_acierto_reinicia_el_freno():
    freno = LoginThrottle(allowed_failures=2, base_lock_seconds=30)
    freno.register_failure("ip", now=0.0)
    freno.register_failure("ip", now=0.0)
    freno.register_failure("ip", now=0.0)
    assert freno.retry_after("ip", now=0.0) > 0
    freno.register_success("ip")
    assert freno.retry_after("ip", now=0.0) == 0


def test_el_freno_es_por_origen():
    freno = LoginThrottle(allowed_failures=1, base_lock_seconds=30)
    freno.register_failure("10.0.0.5", now=0.0)
    freno.register_failure("10.0.0.5", now=0.0)
    assert freno.retry_after("10.0.0.5", now=0.0) > 0
    assert freno.retry_after("10.0.0.9", now=0.0) == 0


# --------------------------------------------------------------------------- #
# Secretos cifrados en reposo
# --------------------------------------------------------------------------- #
def test_los_secretos_no_quedan_en_claro_en_la_base(repos):
    ajustes = repos["set"]
    ajustes.set_secret("notif_smtp_password", "mi-clave-smtp")
    guardado = ajustes.get("notif_smtp_password")

    assert guardado != "mi-clave-smtp"          # no legible al abrir el archivo
    assert "mi-clave-smtp" not in str(guardado)
    assert ajustes.get_secret("notif_smtp_password") == "mi-clave-smtp"


def test_secretos_heredados_en_texto_plano_se_siguen_leyendo(repos):
    """Actualizar la aplicacion no puede obligar a reconfigurar las notificaciones."""
    ajustes = repos["set"]
    ajustes.set("notif_telegram_token", "token-de-una-version-anterior")
    assert ajustes.get_secret("notif_telegram_token") == "token-de-una-version-anterior"


def test_secret_store_ida_y_vuelta():
    assert secret_store.unprotect(secret_store.protect("valor")) == "valor"
    assert secret_store.protect("") == ""
    assert secret_store.unprotect("") == ""
    assert secret_store.unprotect(None) == ""


def test_secret_store_con_blob_corrupto_no_lanza():
    assert secret_store.unprotect("dpapi:@@no-es-base64@@") == ""


# --- clave de las sesiones: la de una version antigua estaba en claro -------- #
def test_la_clave_de_sesiones_en_claro_se_cambia_por_otra_cifrada(repos):
    ajustes = repos["set"]
    AuthService(ajustes).setup("steven", "Clave-Larga-2026")
    ajustes.set("auth_secret", "a" * 64)          # como la guardaban las primeras versiones
    auth = AuthService(ajustes)
    token = auth.create_session_token("steven")

    assert ajustes.get("auth_secret") != "a" * 64
    assert ajustes.get_secret("auth_secret") not in ("", "a" * 64)
    assert ajustes.get("auth_secret").startswith(("dpapi:", "plain:"))
    assert auth.verify_session_token(token) == "steven"


def test_una_cookie_firmada_con_la_clave_antigua_ya_no_vale(repos):
    ajustes = repos["set"]
    AuthService(ajustes).setup("steven", "Clave-Larga-2026")
    ajustes.set("auth_secret", "b" * 64)
    raw = base64.urlsafe_b64encode(json.dumps(
        {"u": "steven", "exp": int(time.time()) + 999, "v": 1, "j": "x"}).encode()).decode()
    firma = hmac.new(b"b" * 64, raw.encode(), hashlib.sha256).hexdigest()

    assert AuthService(ajustes).verify_session_token(f"{raw}.{firma}") is None


def test_la_clave_ya_cifrada_no_se_cambia_y_nadie_pierde_la_sesion(repos):
    ajustes = repos["set"]
    AuthService(ajustes).setup("steven", "Clave-Larga-2026")
    antes = ajustes.get("auth_secret")
    token = AuthService(ajustes).create_session_token("steven")

    assert AuthService(ajustes).verify_session_token(token) == "steven"
    assert ajustes.get("auth_secret") == antes


def test_sin_dpapi_la_clave_no_se_cambia_en_cada_peticion(repos, monkeypatch):
    """Con el prefijo «plain:» (sin cifrado del sistema) no es una clave antigua."""
    monkeypatch.setattr(secret_store, "_windows", lambda: False)
    ajustes = repos["set"]
    AuthService(ajustes).setup("steven", "Clave-Larga-2026")
    token = AuthService(ajustes).create_session_token("steven")
    assert AuthService(ajustes).verify_session_token(token) == "steven"


def test_un_secreto_antiguo_de_los_avisos_deja_de_estar_en_claro_al_leerlo(repos):
    ajustes = repos["set"]
    ajustes.set("notif_smtp_password", "clave-antigua")
    assert ajustes.get_secret("notif_smtp_password") == "clave-antigua"
    assert "clave-antigua" not in ajustes.get("notif_smtp_password")
    assert ajustes.get_secret("notif_smtp_password") == "clave-antigua"


# --------------------------------------------------------------------------- #
# Alta de la cuenta y cabeceras (HTTP)
# --------------------------------------------------------------------------- #
async def test_el_alta_de_administrador_se_rechaza_desde_la_red(app_auth):
    """Con el panel expuesto en la LAN, el primero en abrirlo no puede quedarse
    con la cuenta del dueño: el alta solo vale desde el propio equipo."""
    transport = httpx.ASGITransport(app=app_auth, client=("192.168.1.77", 5555))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as remoto:
        r = await remoto.post("/api/auth/setup",
                              json={"username": "intruso", "password": "ClaveBuena1"})
        assert r.status_code == 403
        assert "localhost" in r.json()["detail"]

        estado = await remoto.get("/api/auth/status")
        assert estado.json()["configured"] is False
        assert estado.json()["local_client"] is False


async def test_el_alta_desde_el_propio_equipo_funciona(client_auth):
    r = await client_auth.post("/api/auth/setup",
                               json={"username": "admin", "password": "ClaveBuena1"})
    assert r.status_code == 200
    assert (await client_auth.get("/api/auth/status")).json()["local_client"] is True


async def test_login_repetido_acaba_bloqueado(client_auth):
    await client_auth.post("/api/auth/setup",
                           json={"username": "admin", "password": "ClaveBuena1"})
    await client_auth.post("/api/auth/logout")

    codigos = []
    for _ in range(8):
        r = await client_auth.post("/api/auth/login",
                                   json={"username": "admin", "password": "incorrecta"})
        codigos.append(r.status_code)

    assert 401 in codigos
    assert 429 in codigos, "la fuerza bruta debe acabar bloqueada"
    bloqueado = await client_auth.post("/api/auth/login",
                                       json={"username": "admin", "password": "ClaveBuena1"})
    # Incluso con la clave correcta, mientras dure el bloqueo no se entra.
    assert bloqueado.status_code == 429
    assert bloqueado.headers.get("Retry-After")


async def test_cambio_de_contrasena_requiere_sesion(client_auth):
    r = await client_auth.post("/api/auth/password",
                               json={"old_password": "x", "new_password": "ClaveBuena1"})
    assert r.status_code == 401


async def test_cambio_de_contrasena_renueva_la_cookie(client_auth):
    await client_auth.post("/api/auth/setup",
                           json={"username": "admin", "password": "ClaveBuena1"})
    r = await client_auth.post("/api/auth/password",
                               json={"old_password": "ClaveBuena1",
                                     "new_password": "NuevaClave99"})
    assert r.status_code == 200
    assert r.json()["sessions_revoked"] is True
    # La sesion actual sigue viva gracias a la cookie renovada.
    assert (await client_auth.get("/api/devices")).status_code == 200


async def test_cabeceras_de_seguridad_presentes(client):
    r = await client.get("/api/status")
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp        # sin scripts en linea ni CDN
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"] == "no-store"


async def test_las_cabeceras_acompanan_tambien_a_las_respuestas_no_autenticadas(client_auth):
    """El guardia de sesion corta la peticion antes de la ruta: si el middleware de
    cabeceras quedara por dentro, esas respuestas saldrian sin CSP."""
    r = await client_auth.get("/api/devices")
    assert r.status_code == 401
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"

    redir = await client_auth.get("/", follow_redirects=False)
    assert redir.status_code == 302
    assert "content-security-policy" in redir.headers


async def test_rutas_publicas_son_exactas(client_auth):
    """Un prefijo suelto '/login' dejaba accesible cualquier ruta que empezara igual."""
    assert (await client_auth.get("/login", follow_redirects=False)).status_code == 200
    r = await client_auth.get("/loginsecreto", follow_redirects=False)
    assert r.status_code in (302, 401, 404)
    assert r.status_code != 200
