"""Endpoints de red: escaneo inmediato y test de velocidad."""
from __future__ import annotations

import ipaddress

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..config import Config
from ..logging_setup import audit
from ..models import ScanResult

router = APIRouter(prefix="/api/network", tags=["network"])


class RouterIntegrationIn(BaseModel):
    base_url: str | None = Field(default=None, max_length=200)
    username: str | None = Field(default=None, max_length=120)
    password: str | None = Field(default=None, max_length=300)


class RoutedInterfaceIn(BaseModel):
    interface: str = Field(default="auto", min_length=1, max_length=80)


def _require_local_secret_action(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(
            status_code=403,
            detail=(
                "Por seguridad, las credenciales del router solo pueden "
                "introducirse desde esta misma computadora usando localhost."
            ),
        )


@router.post("/scan", response_model=ScanResult)
def force_scan(request: Request):
    """Fuerza un escaneo inmediato y devuelve el resumen.

    Es POST (no GET) porque tiene efectos secundarios: escribe dispositivos,
    eventos y alertas en la BD. [B2]
    """
    return request.app.state.scanner.scan_once()


@router.get("/subnets")
def subnets(request: Request):
    """Subredes físicas y rutas privadas configuradas (solo lectura)."""
    from agent.interfaces import list_active_subnets
    try:
        physical = [{**s.as_dict(), "kind": "physical", "installed": True}
                    for s in list_active_subnets()]
        routed = request.app.state.routed_presence.status.get("routes", [])
        return physical + routed
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/routed-interface")
def routed_interface_status(request: Request):
    service = request.app.state.routed_presence
    return {
        **service.status,
        "interfaces": service.interface_options(),
    }


@router.put("/routed-interface")
def configure_routed_interface(body: RoutedInterfaceIn, request: Request):
    _require_local_secret_action(request)
    service = request.app.state.routed_presence
    try:
        # Primero se comprueba que config.ini se podra guardar: si no, se
        # responde 400 SIN haber cambiado la interfaz en uso.
        Config.check_routed_interface(service.lasting_preference(body.interface))
        status = service.set_interface_preference(body.interface)
        Config.save_routed_interface(status["interface_preference"])
        request.app.state.config.routed_interface = status["interface_preference"]
        scan = request.app.state.scanner.scan_once()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo guardar la interfaz: {exc}") from exc
    audit(
        "routed_interface_updated",
        interface=status["interface_preference"],
        installed=status["installed_count"],
    )
    return {
        **status,
        "interfaces": service.interface_options(),
        "scan": scan,
    }


@router.post("/speedtest")
async def speedtest(request: Request):
    """Mide latencia/descarga/subida contra Cloudflare (Fase 3).

    Es POST porque genera trafico de red real. La medicion (bloqueante) corre en
    un threadpool para no bloquear el event loop.
    """
    from agent.connectivity_service import Ocupado
    from agent.speedtest import run_speedtest
    try:
        result = await run_in_threadpool(
            lambda: request.app.state.connectivity.probar_velocidad(medir=lambda _: run_speedtest()))
    except Ocupado as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit("speedtest", ok=result.get("ok"),
          download_mbps=result.get("download_mbps"),
          upload_mbps=result.get("upload_mbps"))
    if not result.get("ok"):
        raise HTTPException(status_code=502,
                            detail=result.get("error", "fallo el test de velocidad"))
    return result


@router.post("/identify")
async def identify_devices(request: Request, device_id: int | None = None):
    """Ejecuta mDNS, SSDP, NetBIOS y sondeo TCP seguro para enriquecer identidades."""
    service = request.app.state.identity_service
    result = await run_in_threadpool(
        service.refresh, [device_id] if device_id is not None else None,
    )
    audit("device_identification", device_id=device_id, status=result.get("status"),
          scanned=result.get("scanned"), identified=result.get("identified"))
    if result.get("status") == "error":
        raise HTTPException(status_code=502, detail=result.get("message"))
    return result


@router.post("/health/refresh")
async def refresh_health(request: Request, device_id: int | None = None):
    result = await run_in_threadpool(
        request.app.state.health_service.refresh,
        [device_id] if device_id is not None else None,
    )
    if result.get("status") == "error":
        raise HTTPException(status_code=502, detail=result.get("message"))
    return result


@router.get("/health")
def health_summary(request: Request, hours: int = 24, device_id: int | None = None):
    st = request.app.state
    hours = max(1, min(24 * 30, int(hours)))
    return {
        "hours": hours,
        # Resumen del servicio de salud: conserva las columnas de siempre y AÑADE
        # icmp_response_pct / tcp_confirmed_pct / silent_present_pct y una nota,
        # para que el panel no presente como caída a un equipo que solo ignora
        # el ping mientras el escáner lo sigue viendo en la red.
        "summaries": st.health_service.summaries(hours=hours),
        "samples": st.metric_repo.recent(hours=hours, device_id=device_id) if device_id else [],
        "status": st.health_service.status,
    }


@router.get("/router")
async def router_status(request: Request, refresh: bool = False):
    result = await run_in_threadpool(
        request.app.state.router_monitor.status, force=refresh,
    )
    result["integration"] = request.app.state.router_identity.status
    return result


def _por(red: dict) -> str:
    from agent.internet_monitor import medio_de
    return "Wi‑Fi" if medio_de(red.get("description"), red.get("iface")) == "wifi" else "cable"


def _aviso_otra_red_igual(b: dict) -> str:
    aqui, alli, mirada = _por(b), _por(b["other_network"]), ""
    if aqui == alli:
        aqui, alli = f"«{b['description']}»", f"«{b['other_network']['description']}»"
        mirada = "la primera"
    return ("Esta PC parece estar conectada a dos redes distintas que usan las mismas direcciones "
            f"({b['cidr']}): una por {aqui} y otra por {alli}. Solo se mira "
            f"{mirada or 'la del ' + aqui}, así que los equipos de la otra no salen en la lista. Si en "
            "uno de los dos routers cambias las direcciones que reparte, saldrán los de las dos.")


def _aviso_varias_ip(ips: list[str]) -> str:
    # La lista va por direccion fisica: de los que tape un repetidor solo se ve uno.
    from agent.household import _lista
    return (f"{_lista(ips)} contestan como si fueran un solo equipo, y en la lista solo sale uno. "
            "Puede ser un repetidor o un aparato que contesta por los que tiene detrás, y a esos no "
            "se les ve desde esta PC; o un solo equipo con varias direcciones.")


def _fuera(b: dict) -> bool:
    """El router queda en la parte de la red que no se mira: no se le pregunto."""
    return bool(b.get("full_cidr") and b["gateway"]
                and ipaddress.ip_address(b["gateway"]) not in ipaddress.ip_network(b["cidr"]))


def _aviso_recortada(b: dict) -> str:
    entera, parte = ipaddress.ip_network(b["full_cidr"]), ipaddress.ip_network(b["cidr"])
    miles = f"{entera.num_addresses - 2:,}".replace(",", ".")
    texto = (f"Esta red tiene {miles} direcciones y solo se miran {parte.num_addresses - 2}, las que rodean a "
             f"esta PC (de {parte[1]} a {parte[-2]}). Los equipos con otra dirección no salen en la lista.")
    if _fuera(b):
        texto += (f" El router ({b['gateway']}) tampoco está en esa parte, así que no se sabe si contesta."
                  + (" En esa parte no contestó nadie." if b["total"] == 0 and b["complete"] else ""))
    return texto


def _consejo_redes(redes: list[dict]) -> str | None:
    """Con la PC conectada a dos routers ya se ven las dos redes, y nada lo contaba."""
    from agent.household import _lista
    if not redes:
        return None
    if any(r.get("other_network") for r in redes):
        return None                 # ya lo está, y el aviso de esa red cuenta qué hacer
    distintas = list(dict.fromkeys(r.get("full_cidr") or r["cidr"] for r in redes))
    if len(distintas) > 1:
        todas = "" if any(r.get("full_cidr") for r in redes) else " y se miran todas"
        return f"Esta PC está conectada a {len(distintas)} redes con direcciones distintas ({_lista(distintas)}){todas}."
    return ("¿Hay otro router en casa con su propia red? Conecta esta PC a los dos a la vez, a uno por cable "
            "y al otro por Wi‑Fi. Si cada uno reparte direcciones distintas, aquí salen los equipos de los dos.")


@router.get("/visibility")
def network_visibility():
    """Que vio el ultimo barrido de cada red fisica y como interpretarlo.

    Cuenta lo que encontro cada metodo (captura directa, tabla de Windows,
    SendARP) y explica en palabras los casos que confunden: Npcap ciego en ese
    adaptador, solo contesta el router (red que aisla a los clientes) o no
    contesta nadie.
    """
    from agent.discovery import explicar_incompleto, ultimos_barridos
    redes = []
    for b in ultimos_barridos():
        avisos = []
        if b["total"] == 0 and b["complete"] and not _fuera(b):
            avisos.append({"kind": "nadie", "text": (
                "No contestó nadie, ni el router: el adaptador puede estar desconectado "
                "o la red no responde.")})
        elif b["gateway"] and b["gateway_seen"] and b["others"] == 0 and b["complete"] and not b.get("full_cidr"):
            avisos.append({"kind": "solo_router", "text": (
                "Solo contesta el router. Si sabes que hay más equipos conectados, esta red "
                "aísla a los clientes entre sí (habitual en el Wi-Fi de invitados o de "
                "hoteles) y desde esta PC no se pueden ver.")})
        if b["npcap_blind"] and b["direct"] == 0 and b["sendarp"]:
            avisos.append({"kind": "npcap_ciego", "text": (
                "Npcap no recibió respuestas en este adaptador (pasa con algunos Wi-Fi); "
                "los equipos se confirmaron uno a uno con Windows.")})
        elif b["npcap_blind"] and b["direct"] > 0:
            # "Se completo" solo si de verdad se pregunto a todas; si no, el aviso
            # "incompleto" dice por que.
            como = ("la lista se completó preguntando uno a uno con Windows."
                    if b["complete"] else
                    "la lista no se pudo completar preguntando uno a uno con Windows.")
            avisos.append({"kind": "npcap_sin_router", "text": (
                f"Npcap oyó {b['direct']} equipos pero no al router de esta red; {como}")})
        if not b["complete"]:
            motivo = explicar_incompleto(b)
            if b.get("incomplete_reason") == "fallo":
                cifras = (f" ({b['failed']} preguntas fallaron)" if b.get("failed") else "")
            elif b.get("incomplete_reason") == "parada":
                cifras = ""
            else:
                cifras = (f" ({b['not_asked']} sin preguntar y {b['unanswered']} sin "
                          "respuesta a tiempo)")
            avisos.append({"kind": "incompleto", "text": (
                f"{motivo[:1].upper()}{motivo[1:]}{cifras}: en este barrido no se dan bajas "
                "en esta red.")})
        if b.get("full_cidr"):
            avisos.append({"kind": "recortada", "text": _aviso_recortada(b)})
        if b.get("other_network"):
            avisos.append({"kind": "otra_red_igual", "text": _aviso_otra_red_igual(b)})
        avisos += [{"kind": "varias_ip", "text": _aviso_varias_ip(fila["ips"])}
                   for fila in b.get("multi_ip") or () if fila["repeated"]]
        # Al router que queda en la parte que no se mira no se le preguntó: null, «no se sabe».
        redes.append({**b, "gateway_seen": None if _fuera(b) else b["gateway_seen"], "notices": avisos})
    return {"networks": redes, "hint": _consejo_redes(redes)}


@router.get("/virtual")
async def virtual_networks(request: Request, refresh: bool = False, check: bool = False):
    """Redes virtuales de esta PC (Tailscale, ZeroTier, Radmin VPN, Hamachi).

    Leer no envia nada a la red. `check=true` pregunta con SendARP solo a los
    equipos ya conocidos de ZeroTier, Radmin VPN y Hamachi.
    """
    servicio = request.app.state.virtual_networks
    return await run_in_threadpool(servicio.status, force=refresh, check=check)


@router.get("/router/integration")
def router_integration_status(request: Request):
    return request.app.state.router_identity.status


@router.put("/router/integration")
def configure_router_integration(body: RouterIntegrationIn, request: Request):
    _require_local_secret_action(request)
    service = request.app.state.router_identity
    current = service.status
    try:
        status = service.configure(
            body.base_url or current.get("base_url") or "",
            body.username or current.get("username") or "",
            body.password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit("router_identity_configured", password_loaded=status["password_in_memory"])
    return status


@router.post("/router/integration/sync")
async def sync_router_integration(body: RouterIntegrationIn, request: Request):
    _require_local_secret_action(request)
    service = request.app.state.router_identity
    try:
        result = await run_in_threadpool(
            service.sync,
            base_url=body.base_url,
            username=body.username,
            password=body.password,
        )
    except (ValueError, RuntimeError) as exc:
        audit("router_identity_sync", ok=False)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    identity = await run_in_threadpool(request.app.state.identity_service.refresh)
    audit(
        "router_identity_sync", ok=True, clients=result.get("read"),
        matched=result.get("matched_by_mac"),
    )
    return {**result, "identity": identity}


@router.delete("/router/integration")
def forget_router_integration(request: Request):
    _require_local_secret_action(request)
    status = request.app.state.router_identity.forget()
    audit("router_identity_forgotten")
    return status
