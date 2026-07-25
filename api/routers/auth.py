"""Endpoints de autenticacion (login/logout/setup/status). Publicos (no requieren sesion)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import COOKIE_NAME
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
    token = auth.create_session_token(body.username)
    _set_cookie(response, request, token)
    audit("auth_setup", username=body.username)
    return {"ok": True, "username": body.username}


@router.post("/login")
def login(body: Credentials, request: Request, response: Response):
    auth = request.app.state.auth
    key = _enforce_throttle(request)
    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="No hay cuenta configurada. Crea el administrador primero.")
    if not auth.verify_credentials(body.username, body.password):
        locked = request.app.state.login_throttle.register_failure(key)
        audit("auth_login_failed", username=body.username, client=key, locked_seconds=locked)
        if locked:
            raise HTTPException(
                status_code=429,
                detail=f"Demasiados intentos fallidos. Espera {locked} segundos.",
                headers={"Retry-After": str(locked)},
            )
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    request.app.state.login_throttle.register_success(key)
    token = auth.create_session_token(body.username)
    _set_cookie(response, request, token)
    audit("auth_login", username=body.username, client=key)
    return {"ok": True, "username": body.username}


@router.post("/password")
def change_password(body: PasswordChange, request: Request, response: Response):
    """Cambia la contraseña y cierra todas las sesiones abiertas."""
    auth = request.app.state.auth
    if not auth.verify_session_token(request.cookies.get(COOKIE_NAME)):
        raise HTTPException(status_code=401, detail="Inicia sesion para cambiar la contraseña.")
    key = _enforce_throttle(request)
    try:
        auth.change_password(body.old_password, body.new_password)
    except ValueError as exc:
        request.app.state.login_throttle.register_failure(key)
        raise HTTPException(status_code=422, detail=str(exc))
    request.app.state.login_throttle.register_success(key)
    audit("auth_password_changed", username=auth.username())
    # La sesion actual tambien quedo invalidada: se emite una cookie nueva para no
    # echar de la aplicacion a quien acaba de cambiar su propia contraseña.
    _set_cookie(response, request, auth.create_session_token(auth.username() or ""))
    return {"ok": True, "sessions_revoked": True}


@router.post("/logout")
def logout(request: Request, response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}
