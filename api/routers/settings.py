"""Ajustes de la aplicación desde el panel: preferencias, config.ini y arranque."""
from __future__ import annotations

import ipaddress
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
from .devices import current_networks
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
        raise HTTPException(status_code=403, detail=_motivo_solo_local(request)) from exc


def direccion_local(request: Request) -> str | None:
    """Por dónde entrar para poder cambiarlo, si se está en esta PC pero con su dirección de
    red (la que enseña «Ver desde el móvil»); None si ya se entró bien o es otro equipo."""
    servidor = request.scope.get("server")
    if desde_esta_pc(request) or not request.client or not servidor or request.client.host != servidor[0]:
        return None
    return f"http://localhost:{request.app.state.config.port}"


def _motivo_solo_local(request: Request) -> str:
    entrar = direccion_local(request)
    return MOTIVO_SOLO_LOCAL if entrar is None else (
        f"Por seguridad, esto solo se cambia entrando por {entrar} en esta misma PC.")


def desde_esta_pc(request: Request) -> bool:
    try:
        _require_local_secret_action(request)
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
            "from_this_pc": desde_esta_pc(request), "local_url": direccion_local(request),
            "local_only_reason": _motivo_solo_local(request)}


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


def _direcciones_en_casa(cfg: Config, redes: list) -> list[str]:
    """Como se escribe en el movil: http://<IP de esta PC en la red fisica>:<puerto>.

    Las redes enrutadas y las que no llegaron a dar direccion (169.254.x) no valen:
    vacia si no hay ninguna de fiar. Delante, las que tienen router.
    """
    if cfg.host not in ("0.0.0.0", "::"):       # escucha en una sola: en las demas no contesta
        return [f"http://{url_host(cfg.host)}:{cfg.port}"]  # NOSONAR(S5332) la app se sirve en casa, sin certificado
    validas = [r for r in redes if r.local_ip and not str(r.iface).startswith("routed:")
               and not ipaddress.ip_address(r.local_ip).is_link_local]
    validas.sort(key=lambda r: not r.gateway)
    return [f"http://{url_host(r.local_ip)}:{cfg.port}" for r in validas]  # NOSONAR(S5332) ver arriba


@router.get("/access")
def get_access(request: Request):
    """«Ver desde el móvil»: la dirección que se escribe allí, o por qué no la hay.

    `url` es la que contesta AHORA; `next_url`, la que habrá al cerrar y abrir.
    """
    st = request.app.state
    ahora: Config = st.config
    try:
        guardado = Config.load()
    except ConfigError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    redes = current_networks(state=st, max_age=0)       # la red de ahora, no la de hace un rato
    abiertas = _direcciones_en_casa(ahora, redes) if ahora.exposed_on_lan else []
    luego = _direcciones_en_casa(guardado, redes) if guardado.exposed_on_lan else []
    pendiente = ((ahora.exposed_on_lan or guardado.exposed_on_lan)      # cerrado antes y despues: nada que decir
                 and (ahora.host, ahora.port) != (guardado.host, guardado.port)
                 and not (abiertas and abiertas[:1] == luego[:1]))          # cambia el ajuste, no la direccion
    salida = {"state": "abierto", "url": next(iter(abiertas), None), "other_urls": abiertas[1:],
              "asks_password": bool(ahora.auth_required), "reason": None, "fix": None, "technical": None,
              "pending": pendiente, "pending_text": None, "next_url": luego[0] if pendiente and luego else None}
    if ahora.exposed_on_lan:
        if not abiertas:
            salida.update(state="sin_direccion", reason="No se sabe qué dirección tiene esta PC en la red de casa.",
                          fix="Comprueba que esté conectada al router, por cable o por Wi‑Fi, y vuelve a mirar.")
        if pendiente:
            salida["pending_text"] = "Al cerrar y abrir la aplicación, " + (
                "la dirección cambiará." if guardado.exposed_on_lan else "dejará de abrirse desde otros equipos.")
    elif guardado.exposed_on_lan:
        salida.update(state="falta_abrir", reason="Ya elegiste «Toda la red», pero falta cerrar y abrir la aplicación.",
                      fix="Cierra y abre la aplicación y podrás verlo en el móvil.")
    else:
        salida.update(state="solo_esta_pc", reason="Ahora el panel solo se abre en esta PC.",
                      fix="Para verlo en el móvil, elige «Toda la red» en Acceso.")
        fijo = settings_spec.fijado_por_windows("host")
        if fijo:
            salida.update(fix="Quién puede abrirlo lo fija un ajuste de Windows: quítalo para que "
                              "se pueda abrir desde otros equipos.",
                          technical=fijo)
    return salida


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
        # Con el puerto ocupado, o en una direccion que esta PC no tiene, no volveria a abrirse.
        # El puerto de siempre lo tiene esta misma: de ese solo se mira la direccion.
        settings_spec.comprobar_puerto_libre(guardado.host, guardado.port if guardado.port != st.config.port else 0)
    except ValueError as exc:
        return _invalido(exc, 409)
    url, actual = _direccion(request, guardado), _direccion(request, st.config)
    try:
        # Con otra direccion, la pestaña de ahora no puede preguntar si ya volvio (la CSP solo
        # la deja hablar con la suya): el navegador lo abre la nueva.
        relevo.abrir(abrir_panel=url != actual)
    except relaunch.NoSePudoAbrir as exc:
        log.warning("No se pudo cerrar y abrir: %s", exc)
        return JSONResponse({"detail": "No se pudo abrir la aplicación otra vez, así que esta sigue abierta y no ha "
                                       "cambiado nada. Ciérrala y ábrela a mano.", "technical": str(exc)},
                            status_code=500)
    audit("app_restart", run_id=st.run_id)
    return JSONResponse({"restarting": True, "run_id": st.run_id, "url": url,
                         "same_address": url == actual, "opens_tab": url != actual,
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
