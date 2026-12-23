"""La casa: quién está, resumen del día, seguridad, y lo que cuenta el router."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from agent import security_review, wifi_info
from agent.device_diagnosis import diagnosticar
from agent.device_events import DeviceChangeRepository
from agent.household import NOTA_MOVIL, de_mas_a_menos, es_personal, resumen_del_dia
from agent.internet_monitor import SIN_RED, resumir
from agent.network_insights import known_tcp_ports
from agent.router_upnp import _COMUN as SERVICIO_DE_CONSUMO
from agent.security_review import AceptadosRepository
from db.repositories import iso

from ..logging_setup import audit
from . import devices as devices_router
from .devices import (compute_online, current_networks, es_router_actual, network_context,
                      network_identity, presence_gaps, presence_unknown, visible_name)
from .ports import de_quien_es

router = APIRouter(tags=["home"])


class ClaveIn(BaseModel):
    key: str = Field(min_length=1, max_length=200)


def _tipo(fila: dict, perfil: dict | None) -> str | None:
    return fila.get("custom_type") or (perfil or {}).get("detected_type") or fila.get("device_type")


def filas_con_dueno(st: Any) -> list[dict]:
    """Los equipos con dueño, con lo justo para saber quién está en casa."""
    filas = [dict(f) for f in st.device_repo.all() if str(f.get("owner") or "").strip()]
    if not filas:
        return []
    perfiles = st.profile_repo.map_for([int(f["id"]) for f in filas])
    anotadas, actuales = network_identity(st)
    subredes, vista = current_networks(None, state=st), presence_gaps(st)
    for f in filas:
        f["online"] = compute_online(f.get("last_seen"), st.config.online_ttl)
        perfil = perfiles.get(int(f["id"]))
        f["effective_type"], f["name"] = _tipo(f, perfil), visible_name(f, perfil)
        f["presence_unknown"] = presence_unknown(f["online"], network_context(
            f.get("ip"), subredes, gateway_mac=anotadas.get(int(f["id"])), current_gateways=actuales), vista)
    return filas


def revision(st: Any, *, avisos_wifi: list[dict] | None = None) -> dict:
    filas, perfiles = st.device_repo.all(), st.profile_repo.map_all()
    # A quién pertenece AHORA cada IP, con la misma regla que la revisión de puertos.
    por_id = {int(f["id"]): f for f in filas}
    por_ip = {ip: por_id[i] for ip, i in de_quien_es(filas, current_networks(None, state=st)).items() if i is not None}
    r = security_review.revisar(
        filas, perfiles, now=datetime.now(timezone.utc), igd=st.router_service.ultima, por_ip=por_ip,
        nombre=lambda f: visible_name(f, perfiles.get(int(f["id"]))), avisos_wifi=avisos_wifi,
        aceptados=AceptadosRepository(st.db).todos(), puertos=st.port_review.repo.registro(),
        revisados=st.port_review.repo.revisiones())
    igd = st.router_service.ultima
    return {**r, "router": igd and {k: igd[k] for k in ("available", "router_ip", "external_ip", "wan_status",
                                                        "uptime_seconds", "read_at", "mappings", "complete")}}


def moviles_sin_dueno(st: Any) -> list[int]:
    """Los móviles y relojes que podrían ser de alguien, primero los que están en línea."""
    perfiles, filas = st.profile_repo.map_all(), []
    for f in st.device_repo.all():
        if not str(f.get("owner") or "").strip() and es_personal(_tipo(f, perfiles.get(int(f["id"])))):
            filas.append({**f, "online": compute_online(f.get("last_seen"), st.config.online_ttl)})
    return [int(f["id"]) for f in de_mas_a_menos(filas)]


def lineas_del_dia(st: Any, desde: datetime, hasta: datetime) -> list[dict]:
    internet, ahora = None, datetime.now(timezone.utc)
    if st.preferences.get("internet_monitor"):
        repo = st.connectivity.monitor.repo
        cortes = repo.outages(desde, hasta)
        r = resumir(repo.samples(desde, hasta), cortes, desde, hasta, ahora=hasta)
        internet = {"outages": r["outages"], "down_seconds": r["down_seconds"],
                    # El resumen de ayer acaba a medianoche: ahí «hasta ahora» sería falso.
                    "ongoing": ahora - hasta <= timedelta(minutes=1) and any(c["ended_at"] is None for c in cortes),
                    "coverage_pct": 100.0 * r["observed_seconds"] / max(1.0, (hasta - desde).total_seconds())}
    perfiles = st.profile_repo.map_all()
    nombres = {int(f["id"]): visible_name(f, perfiles.get(int(f["id"]))) for f in st.device_repo.all()}
    with st.db.connect() as c:
        return resumen_del_dia(c, desde=desde, hasta=hasta, internet=internet, seguridad=revision(st),
                               propias=devices_router.local_mac_addresses(), mirada=st.people.mirada(), ahora=ahora,
                               nombre=lambda i: nombres.get(int(i), "un equipo borrado"))


@router.get("/api/people")
def people(request: Request):
    """Quién está en casa, según el móvil o el reloj de cada dueño.

    state: 'en_casa' | 'fuera' | null (no se sabe; `reason` dice por qué).
    watching: desde cuándo se mira la red y, si aún no se puede decir nada, por qué.
    candidates: móviles y relojes sin dueño, primero los que están en línea.
    """
    st = request.app.state
    return {"people": st.people.tick(), "notify": st.preferences.get("notify_people"),
            "watching": st.people.mirada(), "note": NOTA_MOVIL, "candidates": moviles_sin_dueno(st)}


@router.get("/api/digest")
def digest(request: Request):
    """El resumen del día, línea a línea (el mismo que se envía si se activa)."""
    return request.app.state.digest.hoy()


@router.get("/api/security")
def security(request: Request):
    """Lo expuesto en la red con lo que ya se sabe. No pregunta nada a nadie."""
    lectura = wifi_info.leer()
    return revision(request.app.state,
                    avisos_wifi=lectura["analysis"]["warnings"] if lectura.get("connection") else None)


@router.post("/api/security/check")
async def security_check(request: Request):
    """Pregunta al router (UPnP, solo lectura) y rehace la revisión."""
    st = request.app.state
    leido = await run_in_threadpool(st.router_service.leer)
    audit("security_check", router=leido.get("available"), mappings=len(leido["mappings"]))
    return await run_in_threadpool(security, request)


@router.post("/api/security/accept")
def accept(body: ClaveIn, request: Request):
    """Da por bueno un hallazgo: deja de contar, pero no se borra."""
    AceptadosRepository(request.app.state.db).aceptar(body.key, datetime.now(timezone.utc))
    audit("security_accept", key=body.key)
    return {"ok": True}


@router.post("/api/security/reopen")
def reopen(body: ClaveIn, request: Request):
    if not AceptadosRepository(request.app.state.db).quitar(body.key):
        raise HTTPException(status_code=404, detail="Ese punto no estaba dado por bueno.")
    audit("security_reopen", key=body.key)
    return {"ok": True}


@router.get("/api/router/traffic")
def traffic(request: Request, hours: int = Query(default=24, ge=1, le=168),
            buckets: int = Query(default=96, ge=12, le=336)):
    """Consumo total de internet de la casa, si el router lo cuenta por UPnP.

    `now` y los puntos van a null cuando no se sabe (apagado, router sin UPnP o
    reiniciado): nunca 0. available: false si se le preguntó y no da este dato, null si
    todavía no se sabe.
    """
    servicio = request.app.state.router_service
    datos = servicio.consumo(hours, buckets)
    return {**datos, "available": _da_consumo(servicio, datos)}


def _da_consumo(servicio: Any, datos: dict) -> bool | None:
    if datos["down_bytes"] is not None or datos["now"]:
        return True
    # Lo que el router anunció la última vez que se le buscó; sin entrada, nadie le ha preguntado.
    anunciado = servicio.upnp._servicios.get(servicio.router_ip()) if datos["enabled"] else None
    return False if anunciado is not None and SERVICIO_DE_CONSUMO not in anunciado else None


@router.get("/api/devices/{device_id}/changes")
def device_changes(device_id: int, request: Request, limit: int = Query(default=100, ge=1, le=500)):
    """Qué cambió en un equipo: fabricante, modelo, tipo y puertos que abrió."""
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    return {"device_id": device_id, "changes": DeviceChangeRepository(st.db).for_device(device_id, limit)}


def _red_de_esta_pc(st: Any) -> str | None:
    """Nombre del Wi-Fi al que está conectada; con dos redes a la vez no se sabe cuál decir."""
    routers = list(st.scanner.current_gateways.values())
    return st.defense.network_name(routers[0]) if len(routers) == 1 else None


@router.post("/api/devices/{device_id}/diagnose")
def diagnose(device_id: int, request: Request):
    """«¿Qué le pasa?»: mide el equipo y el router a la vez (unos 10 s).

    Lo que se va sabiendo se difunde por el WebSocket ({"type": "device_diagnose"}), siempre
    con la foto entera; la respuesta final manda.
    """
    st = request.app.state
    fila = st.device_repo.get(device_id)
    if not fila:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    if not fila.get("ip"):
        raise HTTPException(status_code=400, detail="Ese equipo no tiene una dirección IP conocida.")
    perfil = st.profile_repo.get(device_id) or {}
    anotadas, actuales = network_identity(st, device_id)
    en_linea = compute_online(fila.get("last_seen"), st.config.online_ttl)
    contexto = network_context(fila["ip"], current_networks(request), gateway_mac=anotadas.get(device_id),
                               current_gateways=actuales)
    monitor = st.connectivity.monitor
    conexion = monitor.current() or {}
    sin_red = conexion.get("status") == SIN_RED
    r = diagnosticar(
        fila["ip"], st.router_service.router_ip(), nombre=visible_name(fila, perfil), en_linea=en_linea,
        desconocido=presence_unknown(en_linea, contexto, presence_gaps(st)),
        puertos=tuple(known_tcp_ports(perfil)[:4]), es_router=es_router_actual(st, fila),
        red=None if sin_red else _red_de_esta_pc(st), otra_red=not contexto.get("network_active"),
        paso=lambda d: st.ws.broadcast_state_threadsafe(
            {"type": "device_diagnose", "data": {"device_id": device_id, **d}}),
        habitual=device_id in st.health_service.habitual_responders(), medio_pc=SIN_RED if sin_red else conexion.get("medium"),
        router_habitual=monitor.repo.router_replied(conexion.get("network") or monitor.repo.last_network() or ""))
    audit("device_diagnose", device_id=device_id, verdict=r["verdict"])
    return {"device_id": device_id, "measured_at": iso(datetime.now(timezone.utc)), **r}
