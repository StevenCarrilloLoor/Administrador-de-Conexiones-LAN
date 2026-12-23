"""Ajustes de la aplicación desde el panel: preferencias, config.ini y arranque."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel

from agent import relaunch, startup

from .. import settings_spec
from ..config import Config, ConfigError, url_host
from ..logging_setup import audit
from ..settings_spec import SOLO_LOCAL
from .network import _require_local_secret_action

log = logging.getLogger("lanmanager.api")
router = APIRouter(prefix="/api", tags=["settings"])

MOTIVO_SOLO_LOCAL = "Por seguridad, esto solo se cambia desde la PC donde está instalada la aplicación."


class CambiosIn(BaseModel):
    changes: dict[str, Any]


def _solo_local(request: Request) -> None:
    try:
        _require_local_secret_action(request)
    except HTTPException as exc:
        raise HTTPException(status_code=403, detail=MOTIVO_SOLO_LOCAL) from exc


def desde_esta_pc(request: Request) -> bool:
    try:
        _solo_local(request)
    except HTTPException:
        return False
    return True


def _invalido(exc: ValueError, codigo: int = 422) -> JSONResponse:
    """422 con el texto de siempre en `detail` y, aparte, a que campo pertenece.

    Se devuelve en vez de lanzarse porque HTTPException solo lleva `detail`, y el
    panel lee ahi una frase, no un objeto.
    """
    cuerpo = {"detail": str(exc), "field": getattr(exc, "campo", None)}
    if getattr(exc, "tecnico", None):
        cuerpo["technical"] = exc.tecnico
    return JSONResponse(cuerpo, status_code=codigo)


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
            "from_this_pc": desde_esta_pc(request), "local_only_reason": MOTIVO_SOLO_LOCAL}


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


def _direccion(request: Request, cfg: Config) -> str:
    """Donde estara el panel, visto desde este mismo navegador. Se conserva el nombre
    con el que se entro (localhost o 127.0.0.1): la sesion es de ese nombre."""
    host = cfg.host
    if host in ("127.0.0.1", "localhost", "0.0.0.0", "::", ""):
        host = request.url.hostname if request.url.hostname in ("localhost", "127.0.0.1") else "localhost"
    return f"{request.url.scheme}://{url_host(host)}:{cfg.port}/"


@router.post("/restart")
def restart(request: Request):
    """«Cerrar y abrir ahora»: deja la aplicación nueva lista, contesta y luego se cierra.

    Si la nueva no se puede abrir, esta sigue como estaba (agent/relaunch.py).
    """
    _solo_local(request)
    st = request.app.state
    relevo = getattr(st, "relevo", None)
    if relevo is None:
        raise HTTPException(status_code=409, detail="Cierra y abre la aplicación a mano.")
    try:
        guardado = Config.load()
    except ConfigError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        if guardado.port != st.config.port:     # con el puerto ocupado no volveria a abrirse
            settings_spec.comprobar_puerto_libre(guardado.host, guardado.port)
    except ValueError as exc:
        return _invalido(exc, 409)
    try:
        relevo.abrir()
    except relaunch.NoSePudoAbrir as exc:
        log.warning("No se pudo cerrar y abrir: %s", exc)
        return JSONResponse({"detail": "No se pudo abrir la aplicación otra vez, así que esta sigue abierta y no ha "
                                       "cambiado nada. Ciérrala y ábrela a mano.", "technical": str(exc)},
                            status_code=500)
    audit("app_restart", run_id=st.run_id)
    url = _direccion(request, guardado)
    return JSONResponse({"restarting": True, "run_id": st.run_id, "url": url,
                         "same_address": url == _direccion(request, st.config),
                         "wait_seconds": int(relaunch.ESPERA_CIERRE + relaunch.ESPERA_ARRANQUE)},
                        background=BackgroundTask(relevo.cerrar))      # despues de contestar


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
