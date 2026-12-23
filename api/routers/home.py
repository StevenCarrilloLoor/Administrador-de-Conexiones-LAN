"""La casa: quién está, resumen del día, seguridad, y lo que cuenta el router."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from agent import security_review, wifi_info
from agent.device_diagnosis import diagnosticar
from agent.device_events import DeviceChangeRepository, contar_cambios
from agent.en_palabras import cuando, mayuscula
from agent.household import NOTA_MOVIL, de_mas_a_menos, es_personal, resumen_del_dia
from agent.internet_monitor import SIN_RED, resumir
from agent.network_insights import known_tcp_ports
from agent.port_review import CERRADO, abiertos, evaluar
from agent.security_review import AceptadosRepository, comprobar_regla, condiciones, partes_de_regla, por_revisar
from db.repositories import iso

from ..logging_setup import audit
from . import devices as devices_router
from .devices import (compute_online, current_networks, es_router_actual, is_identified, network_context,
                      network_identity, normalize_mac, presence_gaps, presence_unknown, visible_name)
from .ports import _clasificar, _fichas, cuantos_revisados, de_quien_es, del_router, paginas_web

router = APIRouter(tags=["home"])


class ClaveIn(BaseModel):
    key: str = Field(min_length=1, max_length=200)


class ComprobarIn(BaseModel):
    key: Optional[str] = Field(default=None, max_length=200)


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


def _en_otra_red(st: Any, filas: list[dict]) -> set[int]:
    """Los que están en una red a la que esta PC no está conectada: no se les puede preguntar nada."""
    anotadas, actuales = network_identity(st)
    subredes = current_networks(None, state=st)
    return {int(f["id"]) for f in filas if not compute_online(f.get("last_seen"), st.config.online_ttl) and not network_context(
        f.get("ip"), subredes, gateway_mac=anotadas.get(int(f["id"])), current_gateways=actuales)["network_active"]}


def _por_ip(st: Any, filas: list[dict]) -> dict[str, dict]:
    """A quién pertenece AHORA cada IP, con la misma regla que la revisión de puertos."""
    por_id = {int(f["id"]): f for f in filas}
    return {ip: por_id[i] for ip, i in de_quien_es(filas, current_networks(None, state=st)).items() if i is not None}


def revision(st: Any, *, avisos_wifi: list[dict] | None = None, paginas: dict[int, str] | None = None) -> dict:
    filas, perfiles = st.device_repo.all(), st.profile_repo.map_all()
    propias = devices_router.local_mac_addresses()
    igd = st.router_service.ultima
    r = security_review.revisar(
        filas, perfiles, now=datetime.now(timezone.utc), igd=igd, por_ip=_por_ip(st, filas),
        nombre=lambda f: visible_name(f, perfiles.get(int(f["id"]))), avisos_wifi=avisos_wifi,
        aceptados=AceptadosRepository(st.db).todos(), puertos=st.port_review.repo.registro(),
        revisados=st.port_review.repo.revisiones(), paginas=paginas, otra_red=_en_otra_red(st, filas),
        propias={int(f["id"]) for f in filas if normalize_mac(f.get("mac")) in propias})
    return {**r, "router": igd and {**{k: igd[k] for k in ("available", "router_ip", "external_ip", "wan_status",
                                                           "uptime_seconds", "read_at", "mappings", "complete")},
                                    **{k: v for k, v in del_router(st).items() if k in ("failed_at", "admin_url", "text")}}}


def _identificados(st: Any) -> dict:
    """{known, total, text}: de cuántos se sabe qué son."""
    filas, perfiles = st.device_repo.all(), st.profile_repo.map_all()
    total = len(filas)
    saben = sum(is_identified(f, perfiles.get(int(f["id"]))) for f in filas)
    faltan = total - saben
    resto = "" if not faltan else " Del otro no se sabe qué es." if faltan == 1 else (
        f" De los otros {faltan} no se sabe qué son.")
    return {"known": saben, "total": total, "text": f"{saben} de {total} identificados.{resto}" if total else None}


def _que_se_miro(r: dict) -> list[dict]:
    """Las filas de «Qué se miró»: {key, ok, title, text, device_id}. ok False = eso no se sabe."""
    fila = lambda clave, ok, titulo, texto, i=None: {  # noqa: E731
        "key": clave, "ok": ok, "title": titulo, "text": texto, "device_id": i}
    quienes, puertos, wifi, igd = r["identified"], r["ports"], r["wifi"], r["router"]
    filas = [fila("devices", bool(quienes["total"]) and quienes["known"] == quienes["total"], "Equipos",
                  quienes["text"] or "Todavía no se ha visto ningún equipo."),
             fila("ports", puertos["reviewed"] > 0, "Puertos", puertos["short"] or "Ahora no hay ningún equipo en línea.")]
    filas += [fila(f"ports:{n['device_id']}", False, f"Puertos de {n['name']}", n["reason"], n["device_id"])
              for n in puertos["unknown"] if n["code"] == "no_contesto"]
    filas.append(fila("wifi", wifi["looked"], "Tu Wi‑Fi", wifi["text"]))
    solo = "Solo se le consulta al pulsar «Comprobar»."
    hora = igd and cuando(igd["read_at"], datetime.now(timezone.utc))
    if igd is None:
        filas.append(fila("router", False, "Router", f"Sin preguntar. {solo}"))
    elif igd["available"] and igd["complete"] and not igd["failed_at"]:
        filas.append(fila("router", True, "Router", f"{mayuscula(hora)}. {solo}"))
    else:
        filas.append(fila("router", False, "Router", igd["text"]))
    return filas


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
    st, lectura = request.app.state, wifi_info.leer()
    avisos = lectura["analysis"]["warnings"] if lectura.get("connection") else None
    si, no = _clasificar(st)
    r = revision(st, avisos_wifi=avisos, paginas=paginas_web(st, si, no))
    n = sum(f["key"].startswith("wifi:") for f in r["findings"])
    r["wifi"] = {"looked": avisos is not None, "searched_at": lectura.get("searched_at"), "warnings": n if avisos is not None
                 else None, "text": f"{lectura.get('title') or 'No se pudo leer el Wi‑Fi'}." if avisos is None else
                 "Sin avisos." if not n else "1 aviso." if n == 1 else f"{n} avisos."}
    r["ports"], r["identified"] = cuantos_revisados(st, si, no), _identificados(st)
    return {**r, "looked": _que_se_miro(r)}


def _comprobar_regla(st: Any, clave: str, leido: dict) -> dict:
    """«Ya lo borré, pregunta al router», con lo que el router acaba de contestar."""
    partes, filas = partes_de_regla(clave), st.device_repo.all()
    fila = _por_ip(st, filas).get(partes["internal_ip"])
    if fila is None:
        return {**comprobar_regla(clave, leido), "device_id": None, "page_url": None}
    i, puerto = int(fila["id"]), partes["internal_port"]
    perfil, visto = st.profile_repo.get(i) or {}, st.port_review.repo.registro(i).get(i, {})
    nombre = visible_name(fila, perfil)
    tipo = fila.get("custom_type") or perfil.get("detected_type") or fila.get("device_type")
    # Los puertos que mira la app son TCP: de una regla UDP no se sabe si en casa sigue abierto.
    vistos, anotado = abiertos(perfil, visto), visto.get(puerto) or {}
    abierto = None if partes["protocol"].upper() != "TCP" else True if puerto in vistos else (
        False if anotado.get("state") == CERRADO else None)
    web = paginas_web(st, *_clasificar(st, [i])).get(i)
    return {**comprobar_regla(clave, leido, quien=nombre, puerto=evaluar(puerto, tipo, nombre=nombre, page_url=web),
                              abierto=abierto, mirado=max(filter(None, (vistos.get(puerto), anotado.get("last_checked"))),
                                                          default=None), page_url=web),
            "device_id": i, "page_url": web}


@router.post("/api/security/check")
async def security_check(request: Request, body: Optional[ComprobarIn] = None):
    """Pregunta al router (UPnP, solo lectura) y rehace la revisión.

    Con `key` (la de una regla del router) contesta además en `rule_check` si ESA sigue, ya no está o no se sabe.
    """
    st, clave = request.app.state, body and body.key
    if clave and not partes_de_regla(clave):
        raise HTTPException(status_code=422, detail="Eso no es una regla del router.")
    leido = await run_in_threadpool(st.router_service.leer)
    await run_in_threadpool(st.topology.anotar, leido.get("external_ip"))
    audit("security_check", router=leido.get("available"), mappings=len(leido["mappings"]))
    regla = await run_in_threadpool(_comprobar_regla, st, clave, leido) if clave else None
    return {**await run_in_threadpool(security, request), "rule_check": regla}


@router.post("/api/security/accept")
def accept(body: ClaveIn, request: Request):
    """Da por bueno un hallazgo: deja de contar, pero no se borra.

    `forgotten`: era una regla que el router ya no contesta y el dueño miró que no está; se olvida, no se da por
    buena, para que avise si vuelve. No hay nada que reabrir.
    """
    st = request.app.state
    olvidada = st.router_service.olvidar(body.key)
    if not olvidada:
        ahora, propias = datetime.now(timezone.utc), devices_router.local_mac_addresses()
        AceptadosRepository(st.db).aceptar(body.key, ahora, condiciones(body.key, st.router_service.ultima, [
            f for f in st.device_repo.all() if por_revisar(f, ahora, propia=normalize_mac(f.get("mac")) in propias)]))
    audit("security_accept", key=body.key, forgotten=olvidada)
    return {"ok": True, "forgotten": olvidada}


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
    # Anunciarlo no es haberlo contado: hasta tener una resta, «todavía no se sabe».
    return False if datos["enabled"] and servicio.upnp.da_consumo(servicio.router_ip()) is False else None


@router.get("/api/devices/{device_id}/changes")
def device_changes(device_id: int, request: Request, limit: int = Query(default=100, ge=1, le=500)):
    """Qué cambió en un equipo: fabricante, modelo, tipo y puertos que abrió o cerró, con sus palabras."""
    st = request.app.state
    fila = st.device_repo.get(device_id)
    if not fila:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    cambios, fichas = DeviceChangeRepository(st.db).for_device(device_id, limit), _fichas(st, request, solo=device_id)
    return {"device_id": device_id, "first_seen": fila.get("first_seen"),
            "changes": contar_cambios(cambios, fichas[0] if fichas else {"ports": [], "closed": []})}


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
