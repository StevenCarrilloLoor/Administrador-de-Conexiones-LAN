"""Los routers de la casa y lo que no se ve desde esta PC. Leer no pregunta nada a la red."""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from agent.device_type import infer_device_type
from agent.oui import maker_brand
from agent.topology import describir

from ..logging_setup import audit
from .devices import (compute_online, current_networks, local_mac_addresses, network_identity, normalize_mac, presence_gaps,
                      red_ciega, visible_name)

router = APIRouter(prefix="/api/topology", tags=["topology"])


class PapelIn(BaseModel):
    device_id: Optional[int] = None         # None: el router que hay por delante del principal
    role: Optional[Literal["own", "extends", "nobody"]] = None


def topologia(st: Any, filas: Optional[list[dict]] = None, perfiles: Optional[dict] = None) -> dict:
    filas = st.device_repo.all() if filas is None else filas
    perfiles = st.profile_repo.map_all() if perfiles is None else perfiles
    equipos = []
    for f in filas:
        perfil = perfiles.get(int(f["id"])) or {}
        equipos.append({
            "id": int(f["id"]), "mac": normalize_mac(f["mac"]), "ip": f.get("ip"), "last_seen": f.get("last_seen"),
            "name": visible_name(f, perfil), "online": compute_online(f.get("last_seen"), st.config.online_ttl),
            "type": (tipo := f.get("custom_type") or perfil.get("detected_type") or f.get("device_type")),
            "brand": maker_brand(fabrica := perfil.get("manufacturer") or f.get("vendor")),
            "brand_only": tipo in (None, "", *(infer_device_type(v, None) for v in (fabrica, f.get("vendor"))))})
    vista = presence_gaps(st)
    redes = [{"cidr": str(s.cidr), "gateway": s.gateway and str(s.gateway), "routed": str(s.iface).startswith("routed:"),
              "blind": s.down or red_ciega(vista, str(s.cidr)),
              "silent": not s.down and str(s.cidr) in (vista or {}).get("silent", ())} for s in current_networks(None, state=st)]
    return describir(
        filas=equipos, redes=redes, salida=st.topology.salida(), papeles=st.topology.papeles(),
        nadie=st.topology.nadie_delante(), propias={normalize_mac(m) for m in local_mac_addresses()},
        antiguas=[(ip, normalize_mac(m)) for ip, m in st.defense.routers_de_otras_redes()],
        anotadas={i: normalize_mac(m) for i, m in network_identity(st)[0].items()})


@router.get("")
def ver(request: Request) -> dict:
    return topologia(request.app.state)


@router.put("/role")
def poner(body: PapelIn, request: Request) -> dict:
    """El dueño dice qué hace un router. Solo cambia las frases: ni la lista de equipos ni los avisos."""
    st = request.app.state
    fila = st.device_repo.get(body.device_id) if body.device_id is not None else None
    if body.device_id is not None and fila is None:
        raise HTTPException(status_code=404, detail="Ese equipo ya no está en la lista.")
    if not st.topology.poner(normalize_mac(fila["mac"]) if fila else None, body.role):
        raise HTTPException(status_code=422, detail="Eso no se puede decir de este router ahora.")
    audit("topology_role", device_id=body.device_id, role=body.role)
    return topologia(st)
