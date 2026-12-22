"""Revisión de puertos: qué tiene abierto cada equipo de la red, qué riesgo es y cómo cerrarlo.

La hace agent/port_review.py. Aquí se decide A QUIÉN se puede mirar: solo equipos
encendidos de la red a la que está conectada esta PC.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from agent.port_review import ABIERTO, CONOCIDOS, WEB, RevisionEnMarcha, abiertos, evaluar, ip_de_casa
from agent.security_review import RECIENTE, SENSIBLES, AceptadosRepository
from db.repositories import iso

from ..logging_setup import audit
from .devices import (
    build_device_list, compute_online, current_networks, local_mac_addresses, network_context, network_identity,
    normalize_mac, visible_name,
)

router = APIRouter(tags=["puertos"])

ALERTA = "risky_port"
_PESO = {"alta": 0, "media": 1, "baja": 2, None: 3}


class RevisarIn(BaseModel):
    device_id: Optional[int] = None
    level: Literal["rapida", "completa"] = "rapida"


# --------------------------------------------------------------------------- #
# A quién se puede mirar
# --------------------------------------------------------------------------- #
def _por_que_no(fila: dict, contexto: dict, en_linea: bool, propias: frozenset[str]) -> Optional[str]:
    if normalize_mac(fila.get("mac")) in propias:
        return "es esta PC: desde ella misma no se ve lo que ven los demás"
    if not ip_de_casa(fila.get("ip")):
        return "no tiene una dirección conocida de tu red"
    if contexto["network_kind"] == "routed":
        return "está detrás de otro router"
    if not contexto["network_active"]:
        return "es de otra red"
    return None if en_linea else "está apagado o fuera de casa"


def registrado(fila: dict) -> bool:
    """Alguien le puso nombre, dueño o confianza, o lo vigila: no es uno que pasaba por aquí."""
    return bool(str(fila.get("custom_name") or "").strip() or str(fila.get("owner") or "").strip()
                or fila.get("trust") or fila.get("is_watched"))


def objetivos(st: Any, ids: Optional[list[int]] = None) -> tuple[list[dict], list[dict]]:
    """(equipos que se pueden revisar ahora, los que no y por qué)."""
    filas, perfiles = st.device_repo.all(), st.profile_repo.map_all()
    anotadas, actuales = network_identity(st)
    subredes, propias = current_networks(None, state=st), local_mac_addresses()
    # Dos filas con la misma IP: esa dirección es AHORA de la última que se vio.
    dueno = {f["ip"]: int(f["id"]) for f in sorted(filas, key=lambda f: f.get("last_seen") or "") if f.get("ip")}
    pedidos = None if ids is None else {int(i) for i in ids}
    si, no = [], []
    for f in filas:
        i = int(f["id"])
        if pedidos is not None and i not in pedidos:
            continue
        perfil = perfiles.get(i) or {}
        contexto = network_context(f.get("ip"), subredes, gateway_mac=anotadas.get(i), current_gateways=actuales)
        en_linea = compute_online(f.get("last_seen"), st.config.online_ttl)
        motivo = _por_que_no(f, contexto, en_linea, propias)
        if motivo is None and dueno.get(f["ip"]) != i:
            motivo = "otro equipo usa ahora su dirección"
        nombre = visible_name(f, perfil)
        if motivo is None:
            cidr = contexto["network_cidr"]
            router_mac = actuales.get(cidr)
            si.append({"id": i, "name": nombre, "ip": f["ip"], "mac": f["mac"],
                       "type": f.get("custom_type") or perfil.get("detected_type") or f.get("device_type"),
                       # Sin saber qué router contesta no se puede decir que sea la misma casa.
                       "network": f"{cidr}@{router_mac.upper()}" if router_mac else None,
                       "registered": registrado(f)})
        elif pedidos is not None or en_linea:
            no.append({"device_id": i, "name": nombre, "reason": motivo})
    return si, no


def avisar(st: Any, equipo: dict, riesgos: list[dict]) -> None:
    """Un puerto peligroso que antes estaba cerrado. Lo que el dueño dio por bueno no se repite."""
    fila = st.device_repo.get(int(equipo["id"]))
    if not fila:
        return
    buenos = AceptadosRepository(st.db).todos()
    hace_un_dia = iso(datetime.now(timezone.utc) - timedelta(days=1))
    nombre = equipo.get("name") or visible_name(fila, st.profile_repo.get(int(fila["id"])))
    for r in riesgos:
        marca = f"el puerto {r['port']}, que antes no lo estaba"
        texto = f"{nombre} tiene abierto {marca}. {r['service']}. {r['action']}"
        # Un programa que se abre y se cierra a diario no puede avisar cada vez.
        repetida = any(marca in a["message"] and (not a["acknowledged"] or a["timestamp"] >= hace_un_dia)
                       for a in st.alert_repo.query(limit=50, alert_types=[ALERTA], device_id=int(fila["id"])))
        if repetida or f"puerto:{fila['mac']}:{r['port']}" in buenos:
            continue
        st.alert_repo.add(ALERTA, texto, device_id=int(fila["id"]), severity="warning")
        st.scanner.queue_notification("Puerto peligroso abierto", texto)
        st.ws.broadcast_threadsafe({"type": "alerts"})


# --------------------------------------------------------------------------- #
# Lo que se enseña
# --------------------------------------------------------------------------- #
def _desde_internet(st: Any) -> Optional[set[tuple[str, int]]]:
    """(ip, puerto) que el router deja entrar desde fuera. None = no se le ha preguntado."""
    igd = st.router_service.ultima
    if not igd or not igd.get("available"):
        return None
    return {(m["internal_ip"], int(m["internal_port"])) for m in igd["mappings"]
            if m["enabled"] and str(m["protocol"]).upper() == "TCP"}


def _ficha(d: dict, filas: dict[int, dict], revision: Optional[dict], fuera: Optional[set], buenos: dict,
           motivo: Optional[str]) -> dict:
    puertos = []
    for puerto, visto in abiertos(d, filas).items():
        r, fila = evaluar(puerto, d["effective_type"]), filas.get(puerto) or {}
        internet = None if fuera is None else (d["ip"], puerto) in fuera
        if internet:
            r["severity"] = "alta" if puerto in SENSIBLES else "media"
        seguro = "s" if puerto in (443, 5001, 8443) else ""
        puertos.append({**r, "internet": internet, "last_open": visto, "first_seen": fila.get("first_seen"),
                        "last_checked": fila.get("last_checked") or visto, "banner": fila.get("banner"),
                        "accepted": f"puerto:{d['mac']}:{puerto}" in buenos,
                        "security_key": f"puerto:{d['mac']}:{puerto}",
                        "open_url": f"http{seguro}://{d['ip']}:{puerto}/" if puerto in WEB else None})
    puertos.sort(key=lambda p: (_PESO[p["severity"]], p["port"]))
    vivos = [p["severity"] for p in puertos if p["severity"] and not p["accepted"]]
    return {"device_id": d["id"], "name": d["display_name"], "type": d["effective_type"], "ip": d["ip"],
            "online": d["online"], "can_review": motivo is None, "why_not": motivo,
            "reviewed_at": revision and revision["reviewed_at"], "level": revision and revision["level"],
            # None = nunca se revisó; False = no contestó a nada, así que no se sabe.
            "answered": revision and bool(revision["answered"]), "complete": revision and bool(revision["complete"]),
            "checked": revision["checked"] if revision else 0,
            "worst": min(vivos, key=_PESO.get) if vivos else None, "ports": puertos,
            "closed": [{"port": p, "service": evaluar(p)["service"], "closed_at": f["closed_at"], "state": f["state"]}
                       for p, f in sorted(filas.items()) if f["state"] != ABIERTO]}


def _fichas(st: Any, request: Request, solo: Optional[int] = None) -> list[dict]:
    servicio = st.port_review
    registro, revisiones = servicio.repo.registro(solo), servicio.repo.revisiones()
    fuera, buenos = _desde_internet(st), AceptadosRepository(st.db).todos()
    si, _ = objetivos(st)
    se_puede = {e["id"] for e in si}
    propias, limite = local_mac_addresses(), iso(datetime.now(timezone.utc) - RECIENTE)
    salida = []
    for d in build_device_list(st, request, full_history=False):
        i = int(d["id"])
        if solo is not None and i != solo:
            continue
        motivo = None if i in se_puede else (
            _por_que_no(d, d, bool(d["online"]), propias) or "otro equipo usa ahora su dirección")
        ficha = _ficha(d, registro.get(i, {}), revisiones.get(i), fuera, buenos, motivo)
        # El mismo plazo que la revisión de seguridad: las dos cifras tienen que coincidir.
        reciente = str(d.get("last_seen") or "") >= limite
        if solo is not None or ficha["can_review"] or reciente and (ficha["ports"] or ficha["reviewed_at"]):
            salida.append(ficha)
    salida.sort(key=lambda f: (_PESO[f["worst"]], not f["online"], str(f["name"]).casefold()))
    return salida


@router.get("/api/ports")
def ports(request: Request):
    """Los puertos abiertos que se conocen, por equipo y con el peor primero. No pregunta a nadie."""
    st = request.app.state
    fichas = _fichas(st, request)
    pendientes = [p for f in fichas for p in f["ports"] if p["severity"] and not p["accepted"]]
    return {"review": st.port_review.estado(), "automatic": bool(st.preferences.get("port_review_auto")),
            "automatic_covers": len(st.port_review.cubiertos()),
            "known_ports": len(CONOCIDOS), "router_read": _desde_internet(st) is not None,
            "counts": {g: sum(p["severity"] == g for p in pendientes) for g in ("alta", "media", "baja")},
            "never_reviewed": sum(1 for f in fichas if f["can_review"] and not f["reviewed_at"]), "devices": fichas}


@router.post("/api/ports/review", status_code=202)
def review(body: RevisarIn, request: Request):
    """Empieza a revisar toda la red, o un equipo. El avance llega por WebSocket (`port_review`)."""
    st = request.app.state
    if body.device_id is not None and not st.device_repo.get(body.device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    try:
        estado = st.port_review.iniciar(None if body.device_id is None else [body.device_id], body.level)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RevisionEnMarcha as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if body.device_id is not None and not estado["total"]:
        motivo = estado["skipped"][0]["reason"] if estado["skipped"] else "ahora no se puede alcanzar"
        raise HTTPException(status_code=409, detail=f"No se puede revisar: {motivo}.")
    audit("port_review", device_id=body.device_id, level=body.level, devices=estado["total"])
    return estado


@router.delete("/api/ports/review")
def cancel(request: Request):
    """Para la revisión en marcha. Lo ya revisado se queda."""
    return request.app.state.port_review.cancelar()


@router.get("/api/devices/{device_id}/ports")
def device_ports(device_id: int, request: Request):
    """Los puertos de un equipo: los abiertos, los que se cerraron y si se puede revisar ahora."""
    fichas = _fichas(request.app.state, request, solo=device_id)
    if not fichas:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    return {**fichas[0], "review": request.app.state.port_review.estado()}


@router.post("/api/devices/{device_id}/ports/{port}/check")
async def check_port(device_id: int, request: Request, port: int = Path(ge=1, le=65535)):
    """«Ya lo cerré»: pregunta otra vez por ese puerto (hasta 4 s)."""
    st = request.app.state
    si, no = await run_in_threadpool(objetivos, st, [device_id])
    if not si and not no:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    if not si:
        raise HTTPException(status_code=409, detail=f"No se puede comprobar: {no[0]['reason']}.")
    r = await run_in_threadpool(st.port_review.comprobar, si[0], port)
    audit("port_check", device_id=device_id, port=port, state=r["state"])
    return {"device_id": device_id, **r}
