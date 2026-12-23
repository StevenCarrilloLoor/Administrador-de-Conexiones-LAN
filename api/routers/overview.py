"""Portada "Resumen": todo lo que necesita en un solo viaje."""
from __future__ import annotations

import ipaddress
import re
import statistics
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query, Request

from agent.en_palabras import varios
from agent.household import cobertura
from agent.interfaces import ActiveSubnet
from db.repositories import iso, parse_iso
from ..models import OverviewOut
from .devices import (
    compute_online,
    current_networks,
    is_identified,
    local_mac_addresses,
    metric_window_minutes,
    network_context,
    network_identity,
    normalize_mac,
    presence_gaps,
    presence_unknown,
    visible_name,
)
from .topology import topologia

router = APIRouter(prefix="/api", tags=["overview"])

# Titulo corto por tipo de alerta para la lista "requiere atencion".
ALERT_TITLES = {
    "arp_spoof_detected": "Posible suplantación del router",
    "device_down": "Equipo vigilado caido",
    "new_device": "Equipo nuevo en la red",
    "internet_down": "Corte de internet",
    "device_unstable": "Equipo vigilado inestable",
    "ip_conflict": "Dos equipos con la misma dirección",
    "blocked_returned": "Un equipo bloqueado ha vuelto",
    "network_changed": "Esta PC cambió de red",
    "risky_port": "Puerto peligroso abierto",
}
_MAC_EN_TEXTO = re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b")


def describe_network(subnet: ActiveSubnet) -> dict:
    """Etiqueta, tipo y datos de una red activa, como los ve el inventario."""
    sonda = subnet.local_ip or None
    if not sonda:
        try:
            red = ipaddress.ip_network(str(subnet.cidr), strict=False)
            sonda = str(red.network_address + 1)
        except ValueError:
            sonda = None
    contexto = network_context(sonda, [subnet])
    return {
        "label": contexto["network_label"],
        "kind": contexto["network_kind"],
        "cidr": contexto["network_cidr"] or str(subnet.cidr),
        "gateway": str(subnet.gateway) if subnet.gateway else None,
        "local_ip": subnet.local_ip or None,
        "interface": subnet.iface,
        "description": subnet.description or None,
    }


@router.get("/overview", response_model=OverviewOut)
def overview(request: Request,
             activity_limit: int = Query(default=15, ge=1, le=100),
             attention_limit: int = Query(default=50, ge=1, le=200)):
    """Resumen de la red en una sola respuesta para la portada.

    Contrato (todos los campos siempre presentes; marcas ISO-8601 UTC):
      generated_at: str
      counts: {total, online, new_24h, watched, watched_offline, blocked,
               unidentified, random_mac}
          - watched_offline: vigilados que CONSTA que no estan.
      not_visible: {total, watched}: los que la app no puede ver ahora (otra red,
          red sin barrer, escaner parado): no se sabe si estan encendidos.
          - new_24h: primera vez visto en las ultimas 24 h.
      looked_24h_pct: que parte de esas 24 h se miro la red (0-100).
          - unidentified: sin nombre manual, DNS, anunciado ni modelo.
      network: red principal (la primera fisica con gateway) o null:
          {label, kind, cidr, gateway, local_ip, interface, description}
          kind: 'wifi' | 'ethernet' | 'lan' | 'routed'
      networks: todas las redes activas (fisicas y enrutadas), mismo formato.
      scanner: {auto_scan, interval_seconds, last_scan_at, scanning,
                online_count, last_error}
      alerts_unread: {total, critical, warning, info}
      attention: [{kind, device_id, title, detail, at, severity, alert_id}]
          kind: 'critical_alert'   alerta critica sin leer (alert_id != null)
                'watched_down'     equipo vigilado fuera de linea (at = su caida)
                'new_unidentified' equipo nuevo (24 h) sin identificar
                'new_private_macs' resumen de MAC privadas nuevas sin
                                   identificar (device_id null): un movil que
                                   rota su MAC no merece una fila por rotacion.
          Orden: criticas, vigilados caidos, nuevos; cada bloque del mas reciente
          al mas antiguo. Como mucho `attention_limit` elementos.
      recent_activity: ultimos `activity_limit` eventos de conexion:
          [{id, device_id, event_type, detail, at, device_name, online, is_self,
            timestamp, display_name, name, ip}]
          (timestamp = at; display_name = name = device_name: alias del panel)
          event_type: 'connected' | 'disconnected' | 'ip_changed'
      scope_line: qué parte de la casa no sale en la lista (otros routers), en una frase; null si no hay nada que advertir.
      elsewhere_line: cuántos de los registrados son de redes donde esta PC no está; null si ninguno.
      activity: la MISMA lista que recent_activity (nombre que usa el panel).
      latency: {median_ms, samples, window_minutes}: mediana de la ultima
          latencia de cada equipo alcanzable medida en la ventana (3 rondas de
          health_interval, minimo 10 min); median_ms null si no hay muestras.
      self_device_ids: ids cuya MAC es de un adaptador de esta PC.
    """
    st = request.app.state
    cfg = st.config
    ahora = datetime.now(timezone.utc)
    hace_24h = ahora - timedelta(hours=24)
    ttl = cfg.online_ttl

    rows = st.device_repo.all()
    profiles = st.profile_repo.map_all()
    macs = local_mac_addresses()
    por_id = {int(row["id"]): row for row in rows}

    counts = {"total": len(rows), "online": 0, "new_24h": 0, "watched": 0,
              "watched_offline": 0, "blocked": 0, "unidentified": 0, "random_mac": 0}
    sin_ver = {"total": 0, "watched": 0}
    en_otras = 0
    subredes = current_networks(request)
    anotadas, actuales = network_identity(st)
    vista = presence_gaps(st)
    online_ids: set[int] = set()
    self_ids: list[int] = []
    vigilados_caidos: list[dict] = []
    nuevos: list[dict] = []
    for row in rows:
        device_id = int(row["id"])
        profile = profiles.get(device_id) or {}
        en_linea = compute_online(row.get("last_seen"), ttl)
        primera = parse_iso(row.get("first_seen"))
        es_nuevo = primera is not None and primera >= hace_24h
        identificado = is_identified(row, profile)
        if en_linea:
            counts["online"] += 1
            online_ids.add(device_id)
        if es_nuevo:
            counts["new_24h"] += 1
        contexto = network_context(row.get("ip"), subredes, gateway_mac=anotadas.get(device_id),
                                   current_gateways=actuales)
        no_se_sabe = presence_unknown(en_linea, contexto, vista)
        en_otras += not (en_linea or contexto["network_active"] or contexto.get("network_down"))
        if no_se_sabe:
            sin_ver["total"] += 1
        if row.get("is_watched"):
            counts["watched"] += 1
            if no_se_sabe:
                sin_ver["watched"] += 1
            elif not en_linea:
                counts["watched_offline"] += 1
                vigilados_caidos.append(row)
        if row.get("is_blocked"):
            counts["blocked"] += 1
        if not identificado:
            counts["unidentified"] += 1
        if row.get("is_random_mac"):
            counts["random_mac"] += 1
        if normalize_mac(row.get("mac")) in macs:
            self_ids.append(device_id)
        if es_nuevo and not identificado:
            nuevos.append(row)

    # --- requiere atencion ---------------------------------------------------
    attention: list[dict] = []
    for alerta in st.alert_repo.query(acknowledged=False, severities=["critical"],
                                      limit=attention_limit):
        device_id = alerta.get("device_id")
        fila = por_id.get(int(device_id)) if device_id is not None else None
        titulo = ALERT_TITLES.get(alerta["alert_type"], "Alerta critica")
        if fila is not None:
            titulo = f"{titulo}: {visible_name(fila, profiles.get(int(device_id)))}"
        detalle = str(alerta["message"])
        # En la red real, las alertas de suplantacion señalaban como "MAC nueva"
        # la del cable de esta misma PC: decirlo evita salir a buscar un intruso
        # que es el propio equipo (p. ej. conexion compartida o un puente).
        mencionadas = {normalize_mac(m) for m in _MAC_EN_TEXTO.findall(detalle)}
        if mencionadas & macs:
            detalle += " Una MAC del aviso pertenece a un adaptador de ESTA PC."
        attention.append({
            "kind": "critical_alert", "device_id": device_id, "title": titulo,
            "detail": detalle, "at": alerta["timestamp"],
            "severity": "critical", "alert_id": int(alerta["id"]),
        })

    caidas = st.event_repo.last_of_type([int(r["id"]) for r in vigilados_caidos],
                                        "disconnected")
    bloque = []
    for row in vigilados_caidos:
        device_id = int(row["id"])
        # La ultima baja puede ser de otra vez: manda lo ultimo que se supo de el.
        cuando = max(caidas.get(device_id) or "", row.get("last_seen") or "") or None
        bloque.append({
            "kind": "watched_down", "device_id": device_id,
            "title": f"{visible_name(row, profiles.get(device_id))} no responde",
            "detail": (f"Equipo vigilado fuera de linea"
                       f"{' (IP ' + str(row['ip']) + ')' if row.get('ip') else ''}."),
            "at": cuando, "severity": "warning", "alert_id": None,
        })
    bloque.sort(key=lambda item: item["at"] or "", reverse=True)
    attention.extend(bloque)

    bloque = []
    privadas = [row for row in nuevos if row.get("is_random_mac")]
    for row in nuevos:
        if row.get("is_random_mac"):
            continue
        device_id = int(row["id"])
        bloque.append({
            "kind": "new_unidentified", "device_id": device_id,
            "title": f"Equipo nuevo sin identificar: {visible_name(row, profiles.get(device_id))}",
            "detail": " · ".join(str(v) for v in (row.get("ip"), row.get("mac"),
                                                  row.get("vendor")) if v),
            "at": row.get("first_seen"), "severity": "info", "alert_id": None,
        })
    bloque.sort(key=lambda item: item["at"] or "", reverse=True)
    attention.extend(bloque)
    if privadas:
        ultima = max((row.get("first_seen") or "") for row in privadas) or None
        conectadas = sum(1 for row in privadas if int(row["id"]) in online_ids)
        attention.append({
            "kind": "new_private_macs", "device_id": None,
            "title": f"{varios(len(privadas), 'equipo nuevo', 'equipos nuevos')} con dirección cambiante, sin identificar",
            "detail": ("Suelen ser móviles que cambian de dirección por privacidad; "
                       f"{conectadas} en línea ahora."),
            "at": ultima, "severity": "info", "alert_id": None,
        })
    attention = attention[:attention_limit]

    # --- actividad reciente -------------------------------------------------
    actividad = []
    for evento in st.event_repo.recent(limit=activity_limit):
        device_id = int(evento["device_id"])
        fila = por_id.get(device_id)
        if fila is None:
            continue
        nombre = visible_name(fila, profiles.get(device_id))
        actividad.append({
            "id": int(evento["id"]), "device_id": device_id,
            "event_type": evento["event_type"], "detail": evento.get("detail"),
            # La app dejo de mirar (PC apagada, dormida o en otra red): no consta
            # que el equipo se desconectara.
            "inferred": (evento["event_type"] == "disconnected"
                         and str(evento.get("detail") or "").startswith("Inferido")),
            "at": evento["timestamp"],
            "device_name": nombre,
            "online": device_id in online_ids,
            "is_self": device_id in self_ids,
            # Alias que consume el panel nuevo.
            "timestamp": evento["timestamp"], "display_name": nombre, "name": nombre,
            "ip": fila.get("ip"),
        })

    # --- latencia de la red ----------------------------------------------------
    # Mediana de la ULTIMA medicion de cada equipo alcanzable, solo si es
    # reciente: un equipo que dejo de medirse hace horas no describe la red de
    # ahora. La ventana se adapta a health_interval (3 rondas, minimo 10 min).
    ventana_min = metric_window_minutes(getattr(cfg, "health_interval", 60))
    corte_latencia = ahora - timedelta(minutes=ventana_min)
    latencias = sorted(
        float(m["latency_ms"]) for m in st.metric_repo.latest_map().values()
        if m.get("reachable") and m.get("latency_ms") is not None
        and (parse_iso(m.get("timestamp")) or corte_latencia) > corte_latencia
    )
    latencia = {"median_ms": round(statistics.median(latencias), 2) if latencias else None,
                "samples": len(latencias), "window_minutes": ventana_min}

    # --- red y escaner --------------------------------------------------------
    redes = [describe_network(subnet) for subnet in subredes if not subnet.down]
    fisicas = [red for red in redes if red["kind"] != "routed"]
    principal = next((red for red in fisicas if red["gateway"]), None) \
        or (fisicas[0] if fisicas else (redes[0] if redes else None))

    escaner = st.scanner.status
    alertas = st.alert_repo.unack_by_severity()
    with st.db.connect() as c:
        mirado = round(cobertura(c, hace_24h, ahora))       # «0 nuevos» habiendo mirado el 9 % no es «ninguno»

    return {
        "generated_at": iso(ahora),
        "counts": counts,
        "not_visible": sin_ver,
        "looked_24h_pct": mirado,
        "network": principal,
        "networks": redes,
        "scope_line": topologia(st, rows, profiles)["line"],
        "elsewhere_line": f"{en_otras} de los {len(rows)} registrados {'es' if en_otras == 1 else 'son'} de otras redes donde "
                          f"estuvo esta PC: desde aquí no se ve si {'está encendido' if en_otras == 1 else 'están encendidos'}." if en_otras and subredes else None,
        "scanner": {
            "auto_scan": bool(cfg.auto_scan and st.capabilities.can_scan),
            "interval_seconds": int(escaner.get("interval_seconds") or cfg.scan_interval),
            "last_scan_at": escaner.get("last_scan_at"),
            "scanning": bool(escaner.get("scanning")),
            "online_count": int(escaner.get("online_count") or 0),
            "last_error": escaner.get("last_error"),
        },
        "alerts_unread": {"total": sum(alertas.values()), **alertas},
        "attention": attention,
        "recent_activity": actividad,
        "activity": actividad,
        "latency": latencia,
        "self_device_ids": self_ids,
    }
