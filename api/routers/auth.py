"""Endpoints de autenticacion (login/logout/setup/status). Publicos (no requieren sesion)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import COOKIE_NAME, validate_password_strength
from ..logging_setup import audit

router = APIRouter(prefix="/api/auth", tags=["auth"])

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "desconocido"


def _set_cookie(response: Response, request: Request, token: str) -> None:
    secure = request.url.scheme == "https"
    response.set_cookie(
        COOKIE_NAME, token, httponly=True, samesite="lax", secure=secure, path="/",
        max_age=7 * 24 * 3600,
    )


def _enforce_throttle(request: Request) -> str:
    """Bloquea temporalmente a quien acumula fallos de acceso."""
    key = _client_key(request)
    wait = request.app.state.login_throttle.retry_after(key)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {wait} segundos.",
            headers={"Retry-After": str(wait)},
        )
    return key


@router.get("/status")
def status(request: Request):
    auth = request.app.state.auth
    token = request.cookies.get(COOKIE_NAME)
    user = auth.verify_session_token(token)
    return {
        "configured": auth.is_configured(),
        "authenticated": user is not None,
        "username": user,
        "auth_required": request.app.state.config.auth_required,
        # Permite que la pagina de acceso explique por que no puede crear la
        # cuenta cuando se abre desde otro equipo de la red.
        "local_client": _client_key(request) in _LOOPBACK,
    }


@router.post("/setup")
def setup(body: Credentials, request: Request, response: Response):
    auth = request.app.state.auth
    if auth.is_configured():
        raise HTTPException(status_code=409, detail="La cuenta ya esta configurada. Inicia sesion.")
    # La creacion de la cuenta solo puede hacerse desde ESTE equipo. Si no, en una
    # instalacion expuesta en la LAN el primero que abra la pagina se quedaria con
    # el panel del dueño (la cuenta se crea sin credencial previa). [alta segura]
    if _client_key(request) not in _LOOPBACK:
        audit("auth_setup_rejected", client=_client_key(request))
        raise HTTPException(
            status_code=403,
            detail=("La cuenta de administrador debe crearse desde la propia computadora "
                    "que ejecuta la aplicacion (http://localhost). Luego podras entrar "
                    "desde el resto de la red."),
        )
    try:
        auth.setup(body.username, body.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    # La cookie se firma con el usuario tal como quedo guardado (sin los espacios
    # de alrededor): firmada con el texto recibido, "  admin  " recibia "ok" y una
    # cookie que verify_session_token rechazaba.
    username = auth.username() or ""
    token = auth.create_session_token(username)
    _set_cookie(response, request, token)
    audit("auth_setup", username=username)
    return {"ok": True, "username": username}


def _reserve_attempt(request: Request, key: str) -> int:
    """Reserva el intento antes de comprobar la contraseña (429 si ya esta bloqueado).

    Devuelve los segundos de bloqueo que aplico la reserva (0 si aun no).
    """
    wait, locked = request.app.state.login_throttle.reserve(key)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {wait} segundos.",
            headers={"Retry-After": str(wait)},
        )
    return locked


@router.post("/login")
def login(body: Credentials, request: Request, response: Response):
    auth = request.app.state.auth
    key = _enforce_throttle(request)
    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="No hay cuenta configurada. Crea el administrador primero.")
    # El intento cuenta como fallo ANTES del bcrypt: con muchas peticiones en
    # paralelo, ninguna pasa el control sin haber dejado anotado su intento.
    locked = _reserve_attempt(request, key)
    if not auth.verify_credentials(body.username, body.password):
        audit("auth_login_failed", username=body.username, client=key, locked_seconds=locked)
        if locked:
            raise HTTPException(
                status_code=429,
                detail=f"Demasiados intentos fallidos. Espera {locked} segundos.",
                headers={"Retry-After": str(locked)},
            )
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    request.app.state.login_throttle.register_success(key)
    username = auth.username() or ""
    token = auth.create_session_token(username)
    _set_cookie(response, request, token)
    audit("auth_login", username=username, client=key)
    return {"ok": True, "username": username}


@router.post("/password")
def change_password(body: PasswordChange, request: Request, response: Response):
    """Cambia la contraseña y cierra todas las sesiones abiertas."""
    auth = request.app.state.auth
    if not auth.verify_session_token(request.cookies.get(COOKIE_NAME)):
        raise HTTPException(status_code=401, detail="Inicia sesion para cambiar la contraseña.")
    key = _enforce_throttle(request)
    # La fortaleza de la NUEVA se mira antes de comprobar nada: proponer una debil
    # no es un intento de acceso y no debe contar para el freno. Antes, seis
    # propuestas debiles con la actual correcta bloqueaban al propio usuario.
    try:
        validate_password_strength(body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    _reserve_attempt(request, key)
    try:
        auth.change_password(body.old_password, body.new_password)
    except ValueError as exc:
        # La actual no coincide: el fallo ya quedo anotado al reservar.
        raise HTTPException(status_code=422, detail=str(exc))
    request.app.state.login_throttle.register_success(key)
    audit("auth_password_changed", username=auth.username())
    # Las conexiones en vivo abiertas con las sesiones revocadas se cierran ya;
    # si no, seguian recibiendo el inventario hasta desconectarse solas.
    request.app.state.ws.close_sessions_threadsafe(None)
    # La sesion actual tambien quedo invalidada: se emite una cookie nueva para no
    # echar de la aplicacion a quien acaba de cambiar su propia contraseña.
    _set_cookie(response, request, auth.create_session_token(auth.username() or ""))
    return {"ok": True, "sessions_revoked": True}


@router.post("/logout")
def logout(request: Request, response: Response):
    """Cierra esta sesion en el servidor (no solo en el navegador)."""
    sid = request.app.state.auth.revoke_session(request.cookies.get(COOKIE_NAME))
    if sid:
        request.app.state.ws.close_sessions_threadsafe({sid})
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}
