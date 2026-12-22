"""Ajustes de la aplicación desde el panel: preferencias, config.ini y arranque."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from agent import startup

from .. import settings_spec
from ..config import ConfigError
from ..logging_setup import audit
from .network import _require_local_secret_action

router = APIRouter(prefix="/api", tags=["settings"])

# Deciden quién puede abrir el panel: solo desde esta PC, para que un móvil con la
# contraseña no pueda quitarla ni abrir el panel a toda la red.
SOLO_LOCAL = {"host", "port", "auth_required"}


class CambiosIn(BaseModel):
    changes: dict[str, Any]


def _solo_local(request: Request) -> None:
    try:
        _require_local_secret_action(request)
    except HTTPException as exc:
        raise HTTPException(status_code=403, detail="Por seguridad, esto solo se cambia desde la PC "
                                                    "donde está instalada la aplicación.") from exc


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
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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


@router.get("/settings")
def get_settings(request: Request):
    """Los ajustes de config.ini con su explicación, sus límites y su valor en uso."""
    try:
        return settings_spec.describir(request.app.state.config)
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
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo escribir config.ini: {exc}") from exc
    audit("settings_updated", keys=",".join(sorted(body.changes)))
    return settings_spec.describir(request.app.state.config)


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
