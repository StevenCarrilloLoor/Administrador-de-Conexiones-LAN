"""Ajustes de la aplicación desde el panel: preferencias, config.ini y arranque."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent import startup

from .. import settings_spec
from ..config import ConfigError
from ..logging_setup import audit
from ..settings_spec import SOLO_LOCAL
from .network import _require_local_secret_action

router = APIRouter(prefix="/api", tags=["settings"])

MOTIVO_SOLO_LOCAL = "Por seguridad, esto solo se cambia desde la PC donde está instalada la aplicación."


class CambiosIn(BaseModel):
    changes: dict[str, Any]


def _solo_local(request: Request) -> None:
    try:
        _require_local_secret_action(request)
    except HTTPException as exc:
        raise HTTPException(status_code=403, detail=MOTIVO_SOLO_LOCAL) from exc


def _desde_esta_pc(request: Request) -> bool:
    try:
        _solo_local(request)
    except HTTPException:
        return False
    return True


def _invalido(exc: ValueError) -> JSONResponse:
    """422 con el texto de siempre en `detail` y, aparte, a que campo pertenece.

    Se devuelve en vez de lanzarse porque HTTPException solo lleva `detail`, y el
    panel lee ahi una frase, no un objeto.
    """
    cuerpo = {"detail": str(exc), "field": getattr(exc, "campo", None)}
    if getattr(exc, "tecnico", None):
        cuerpo["technical"] = exc.tecnico
    return JSONResponse(cuerpo, status_code=422)


@router.get("/preferences")
def get_preferences(request: Request):
    """Lo que se aplica al momento (vigilancia de internet, plan contratado, avisos…)."""
    return request.app.state.preferences.todas()


@router.put("/preferences")
def put_preferences(body: CambiosIn, request: Request):
    st = request.app.state
    try:
        valores = st.preferences.actualizar(body.changes)
    except ValueError as exc:
        return _invalido(exc)
    audit("preferences_updated", keys=",".join(sorted(body.changes)))
    if "internet_monitor" in body.changes:
        st.connectivity.monitor.wake()
    aviso = None
    if "passive_dhcp" in body.changes:
        if valores["passive_dhcp"]:
            if not st.capabilities.can_scan or not st.passive_listener.start():
                aviso = ("Guardado, pero ahora mismo no se puede escuchar: abre la aplicación como "
                         "administrador y con Npcap instalado.")
        else:
            st.passive_listener.stop()
    return {**valores, "warning": aviso}


def _ajustes(request: Request) -> dict:
    return {**settings_spec.describir(request.app.state.config),
            "from_this_pc": _desde_esta_pc(request), "local_only_reason": MOTIVO_SOLO_LOCAL}


@router.get("/settings")
def get_settings(request: Request):
    """Los ajustes de config.ini con su explicación, sus límites y su valor en uso."""
    try:
        return _ajustes(request)
    except ConfigError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put("/settings")
def put_settings(body: CambiosIn, request: Request):
    if SOLO_LOCAL & set(body.changes):
        _solo_local(request)
    try:
        settings_spec.guardar(body.changes)
    except ConfigError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        return _invalido(exc)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo escribir config.ini: {exc}") from exc
    audit("settings_updated", keys=",".join(sorted(body.changes)))
    return _ajustes(request)


class StartupIn(BaseModel):
    enabled: bool


@router.get("/startup")
def get_startup():
    """Si la aplicación se abre sola al iniciar sesión en Windows."""
    return startup.estado()


@router.put("/startup")
def put_startup(body: StartupIn, request: Request):
    _solo_local(request)
    try:
        resultado = startup.activar() if body.enabled else startup.desactivar()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit("startup_changed", enabled=body.enabled)
    return resultado
