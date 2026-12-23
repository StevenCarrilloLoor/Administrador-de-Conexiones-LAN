"""Endpoints de dispositivos."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import importlib
import ipaddress
import logging
import re
import threading
import time
import uuid
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query, Request

from agent import apple_models
from agent import identity_explain
from agent.en_palabras import con_tildes, varios
from agent.household import DORMIDO, quiza_dormido
from agent.identity_service import NOMBRES_DE_NADIE, es_de_fabrica
from agent.interfaces import ActiveSubnet, list_active_subnets
from agent.oui import short_vendor
from agent.presence_daily import (
    device_coverage,
    gaps_between,
    last_days,
    local_day,
    merge_spans,
    overlap_seconds,
    presence_report,
    ranking_report,
    uncovered,
)
from agent.presence_history import analyze_presence
from agent.security_review import por_revisar
from agent.watch_guard import CAIDA
from agent.watch_guard import abrir as abrir_incidencia
from db.repositories import parse_iso
from ..logging_setup import audit
from .rules import describir_regla
from ..models import (
    BulkActionIn,
    BulkResultOut,
    DeviceDetailOut,
    DeviceOut,
    DeviceUpdateIn,
    ForgetIn,
    RelatedDevicesOut,
    WatchIn,
)

router = APIRouter(prefix="/api/devices", tags=["devices"])
log = logging.getLogger("lanmanager.api")

_LIMIT_MSG = ("El limite de ancho de banda aun no esta implementado. "
              "No se guardo ningun limite que la aplicacion no pueda cumplir.")

# Ventana de historial que necesita la LISTA de dispositivos. Es mayor que los 7
# dias del contador "conexiones (7 dias)" para que ese dato siga siendo exacto, y
# el evento de arrastre que devuelve el repositorio conserva la hora real de
# inicio de una sesion abierta hace mas tiempo. El detalle de un dispositivo sigue
# leyendo su historial completo. [rendimiento]
PRESENCE_WINDOW_DAYS = 8
# Rutas de exportacion (api/routers/tools.py): piden la misma lista, pero con el
# historial completo (ver build_device_list).
EXPORT_PREFIX = "/api/export/"


# --------------------------------------------------------------------------- #
# Adaptadores de ESTE equipo (con cache)
# --------------------------------------------------------------------------- #
# Enumerar los adaptadores de Windows (GetAdaptersAddresses, via scapy) cuesta
# 23-35 ms y se hacia en CADA peticion de la lista, del detalle, de cada PATCH y
# del saludo del WebSocket: era el 40-60 % del tiempo de GET /api/devices. Los
# adaptadores cambian muy rara vez; el TTL acota cuanto tarda en verse un cambio
# (conectar el cable, cambiar de Wi-Fi) sin pagarlo en cada refresco. [rendimiento]
NETWORKS_TTL_SECONDS = 15.0
LOCAL_MACS_TTL_SECONDS = 60.0

_MAC_RE = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")


class TtlCache:
    """Cache de un solo valor con caducidad, segura entre hilos.

    Tambien se invalida si cambia la funcion que produce el valor (por ejemplo,
    un monkeypatch en pruebas): nunca sirve un dato calculado por otra fuente.
    Los fallos no se cachean: el siguiente uso lo vuelve a intentar.
    """

    def __init__(self, ttl_seconds: float):
        self.ttl = float(ttl_seconds)
        self._lock = threading.Lock()
        self._source: Callable[[], Any] | None = None
        self._at = 0.0
        self._value: Any = None

    def get(self, producer: Callable[[], Any], ttl: float | None = None) -> Any:
        """`ttl`: con cuanta antiguedad vale esta vez (0 = calcularlo ahora)."""
        # El calculo va DENTRO del candado: peticiones simultaneas esperan al
        # mismo resultado en vez de enumerar los adaptadores N veces a la vez.
        with self._lock:
            if (self._source is producer and self._value is not None
                    and time.monotonic() - self._at < (self.ttl if ttl is None else ttl)):
                return self._value
            value = producer()
            self._source, self._value, self._at = producer, value, time.monotonic()
            return value

    def clear(self) -> None:
        with self._lock:
            self._source, self._value, self._at = None, None, 0.0


_networks_cache = TtlCache(NETWORKS_TTL_SECONDS)
_local_macs_cache = TtlCache(LOCAL_MACS_TTL_SECONDS)


def normalize_mac(value: Any) -> str | None:
    """'b8-f7-75-d0-6c-db' -> 'B8:F7:75:D0:6C:DB'; None si no es una MAC util."""
    if not value:
        return None
    texto = str(value).strip().upper().replace("-", ":")
    if not _MAC_RE.match(texto) or texto in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}:
        return None
    return texto


def _read_local_macs() -> frozenset[str]:
    """MAC de TODOS los adaptadores de esta PC (fisicos, virtuales y apagados).

    Se incluyen todos a proposito: la PC aparece en el inventario con la MAC del
    adaptador por el que la vio el escaner, y ese puede no ser el activo ahora
    (cable y Wi-Fi a la vez, o una red anterior).
    """
    macs: set[str] = set()
    try:
        from scapy.arch.windows import get_windows_if_list  # solo Windows
        for item in get_windows_if_list():
            mac = normalize_mac(item.get("mac"))
            if mac:
                macs.add(mac)
    except Exception:
        try:
            from scapy.all import get_if_hwaddr, get_if_list
            for name in get_if_list():
                try:
                    mac = normalize_mac(get_if_hwaddr(name))
                except Exception:
                    continue
                if mac:
                    macs.add(mac)
        except Exception:
            pass
    if not macs:
        # Ultimo recurso: la MAC que conoce el propio Python. Si el bit de
        # multidifusion esta activo, getnode() la invento al azar y no sirve.
        node = uuid.getnode()
        if not (node >> 40) & 1:
            mac = normalize_mac(":".join(f"{(node >> s) & 0xFF:02X}" for s in range(40, -1, -8)))
            if mac:
                macs.add(mac)
    return frozenset(macs)


def local_mac_addresses() -> frozenset[str]:
    """MAC locales con cache (TTL de LOCAL_MACS_TTL_SECONDS). Nunca lanza."""
    try:
        return _local_macs_cache.get(_read_local_macs)
    except Exception:
        return frozenset()


def _physical_subnets(max_age: float | None = None) -> list[ActiveSubnet]:
    return _networks_cache.get(list_active_subnets, max_age)


def current_networks(request: Request | None = None, *,
                     state: Any = None, max_age: float | None = None) -> list[ActiveSubnet]:
    """Interfaces físicas y redes enrutadas activas para presentación.

    Las redes remotas se añaden solo a este contexto visual. No entran en
    ``list_active_subnets`` ni en el controlador ARP, porque un equipo situado
    detrás de otro router no puede bloquearse de forma segura mediante ARP.

    `state` permite llamarla sin peticion HTTP (saludo del WebSocket,
    diferencias en vivo): antes esos caminos omitian las redes enrutadas y un
    equipo remoto aparecia como "Red anterior" hasta el siguiente refresco.

    `max_age`: segundos que puede tener la lista. Para pintar vale la de hace
    15 s; para decidir a quien se llama hay que saber en que red se esta AHORA.
    """
    try:
        networks = list(_physical_subnets(max_age))
        if state is None:
            state = getattr(getattr(request, "app", None), "state", None)
        service = getattr(state, "routed_presence", None)
        if service is not None:
            activas = service.active_specs()
            for spec in [*activas, *(s for s in service.specs if s not in activas)]:
                networks.append(ActiveSubnet(
                    iface=f"routed:{spec.gateway}",
                    local_ip="",
                    cidr=str(spec.network),
                    gateway=spec.gateway,
                    host_count=max(0, spec.network.num_addresses - 2),
                    description="Red enrutada",
                    # Una ruta caida no es una mudanza: sin esto, los equipos de detras pasaban a «Red anterior».
                    down="" if spec in activas else f"no está puesta la ruta que pasa por {spec.gateway}",
                ))
        return networks
    except Exception:
        return []


@lru_cache(maxsize=1024)
def _short_network(cidr: str) -> str:
    try:
        network = ipaddress.ip_network(cidr, strict=False)
        if isinstance(network, ipaddress.IPv4Network) and network.prefixlen == 24:
            return ".".join(str(network.network_address).split(".")[:3]) + ".x"
        return str(network)
    except ValueError:
        return str(cidr)


# `network_context` corre una vez por equipo y por red en cada refresco: volver a
# interpretar las mismas cadenas con `ipaddress` costaba ~8 ms por lista de 96
# equipos. Los textos son pocos y estables, asi que se interpretan una sola vez.
@lru_cache(maxsize=512)
def _parse_network(cidr: str):
    return ipaddress.ip_network(cidr, strict=False)


@lru_cache(maxsize=8192)
def _parse_ip(ip: str):
    return ipaddress.ip_address(ip)


@lru_cache(maxsize=8192)
def _historical_cidr(ip: str) -> str:
    return str(ipaddress.ip_network(f"{ip}/24", strict=False))


def network_context(ip: str | None, subnets: list[ActiveSubnet], *,
                    gateway_mac: str | None = None,
                    current_gateways: dict[str, str] | None = None) -> dict:
    """Clasifica una IP por el adaptador físico que alcanza su segmento.

    El rango no basta para decir que un equipo es de la red ACTUAL: dos redes
    físicas distintas pueden usar el mismo (192.168.0.0/24 viene de fábrica en
    medio mundo). Si se conoce la red en la que se vio al equipo (`gateway_mac`,
    MAC de su gateway) y la MAC del gateway que contesta ahora en ese rango
    (`current_gateways`), y no coinciden, el equipo es de otra red y sale como
    "Red anterior". Sin alguno de los dos datos, decide el rango, como siempre.
    """
    address = None
    try:
        address = _parse_ip(str(ip)) if ip else None
    except ValueError:
        pass

    if address is not None:
        for subnet in subnets:
            try:
                network = _parse_network(str(subnet.cidr))
            except ValueError:
                continue
            if address.version != network.version or address not in network:
                continue
            description = f"{subnet.description} {subnet.iface}".lower()
            routed = "red enrutada" in description or "routed:" in description
            actual = (current_gateways or {}).get(str(network)) if not routed else None
            if actual and gateway_mac and actual.upper() != str(gateway_mac).upper():
                # Mismo rango, otra red física: el equipo NO está en la red actual.
                break
            if routed:
                kind, prefix = "routed", "Enrutada"
            elif any(token in description for token in ("wi-fi", "wifi", "wireless")):
                kind, prefix = "wifi", "Wi-Fi"
            elif "ether" in description:
                kind, prefix = "ethernet", "Cable"
            else:
                kind, prefix = "lan", "LAN"
            cidr = str(network)
            return {
                **({"network_down": subnet.down} if subnet.down else {}),
                "network_key": cidr,
                "network_kind": kind,
                "network_label": f"{prefix} · {_short_network(cidr)}",
                "network_cidr": cidr,
                "network_active": not subnet.down,
            }

    # Un equipo de otra subred no se borra del inventario: queda identificado
    # explícitamente como histórico en lugar de confundirse con los conectados.
    historical_cidr = None
    if isinstance(address, ipaddress.IPv4Address):
        historical_cidr = _historical_cidr(str(address))
    return {
        "network_key": f"historical:{historical_cidr or 'unknown'}",
        "network_kind": "historical",
        "network_label": (
            f"Red anterior · {_short_network(historical_cidr)}"
            if historical_cidr else "Red anterior"
        ),
        "network_cidr": historical_cidr,
        "network_active": False,
    }


def usable_hostname(value: str | None) -> str | None:
    """None para el que no dice nada del equipo. «tv» si dice, aunque haya dos."""
    return value if value and value.lower().rstrip(".") not in NOMBRES_DE_NADIE and not es_de_fabrica(value) else None


def compute_online(last_seen: str | None, ttl_seconds: int) -> bool:
    dt = parse_iso(last_seen)
    if dt is None:
        return False
    # Una marca del FUTURO (se atraso el reloj de la PC) no es una presencia: con
    # solo el tope superior, todo salia «en linea» hasta que el reloj la alcanzara.
    return abs((datetime.now(timezone.utc) - dt).total_seconds()) <= ttl_seconds


def presence_unknown(online: bool, contexto: dict, vista: dict | None) -> str | None:
    """Por que no se sabe si un equipo esta encendido; None si si se sabe.

    `vista` es ScannerService.presence_gaps(); `contexto`, network_context().
    """
    if online or not vista:
        return None
    if vista.get("stale"):
        return vista["stale"]
    if contexto.get("network_down"):
        return f"no se pudo mirar su red: {contexto['network_down']}"
    if not contexto.get("network_active"):
        return "es de otra red y desde aquí no se puede ver"
    ciega = (vista.get("blind") or {}).get(contexto.get("network_cidr"))
    return f"no se pudo mirar su red: {ciega}" if ciega is not None else None


# --------------------------------------------------------------------------- #
# Nombre visible
# --------------------------------------------------------------------------- #
# Prefijos de catalogo que solo abrevian la marca: en "Dahua DHI-NVR2108HS-I2" el
# "DHI-" repite "Dahua". El fabricante vende ese equipo como "NVR2108HS-I2".
_PREFIJOS_DE_MARCA: dict[str, tuple[str, ...]] = {
    "dahua": ("DHI-", "DH-"),
}
# Numero de serie o MAC pegados al modelo: "DH-SD22A204TN-GNI-W-1A00BC1DEF2GH3J"
# (mayusculas y digitos) o "80afcad00384@m1300" (MAC en hexadecimal).
_SERIE_RE = re.compile(r"[A-Z0-9]{6,}")
_HEX_RE = re.compile(r"[0-9A-Fa-f]{6,}")


def _parece_serie(texto: str) -> bool:
    if sum(ch.isdigit() for ch in texto) < 2:
        return False
    return bool(_SERIE_RE.fullmatch(texto) or _HEX_RE.fullmatch(texto))


def _clave(texto: Any) -> str:
    """Forma comparable de un nombre: minusculas y solo letras y digitos."""
    return "".join(ch for ch in str(texto or "").casefold() if ch.isalnum())


def _marca(row: dict, profile: dict) -> str | None:
    marca = short_vendor(profile.get("manufacturer") or row.get("vendor"))
    # "MAC aleatoria" describe la direccion, no a un fabricante.
    if marca and marca.casefold() == "mac aleatoria":
        return None
    return marca


def model_name(row: dict, profile: dict | None = None) -> str | None:
    """Marca + modelo legible ("Dahua NVR2108HS-I2"); None si no hay modelo."""
    profile = profile or {}
    modelo = str(profile.get("model") or "").strip()
    if not modelo:
        return None
    if comercial := apple_models.comercial(modelo):
        return comercial
    marca = _marca(row, profile)
    if not marca:
        return modelo
    for prefijo in _PREFIJOS_DE_MARCA.get(marca.casefold(), ()):
        if modelo.upper().startswith(prefijo) and len(modelo) > len(prefijo):
            modelo = modelo[len(prefijo):]
            break
    # "TP-Link EC220" ya lleva la marca: no se antepone dos veces.
    if _clave(marca) in _clave(modelo):
        return modelo
    return f"{marca} {modelo}"


def _nombre_poco_informativo(nombre: str, row: dict, profile: dict) -> bool:
    """El nombre detectado no dice mas que la marca o es el modelo en bruto.

    Pasa con las camaras Dahua, que por ONVIF anuncian como nombre "Dahua" a
    secas (o el modelo con el numero de serie pegado) mientras publican el modelo
    exacto en otro campo. Solo se considera cuando HAY modelo con que mejorarlo.
    """
    modelo = str(profile.get("model") or "").strip()
    if not modelo:
        return False
    clave = _clave(nombre)
    if not clave:
        return True
    marcas = {
        _clave(valor) for valor in (
            profile.get("manufacturer"), row.get("vendor"),
            short_vendor(profile.get("manufacturer")), short_vendor(row.get("vendor")),
        ) if valor
    }
    if clave in marcas:
        return True
    if clave == _clave(modelo):
        return True
    # El modelo con un numero de serie o una MAC delante o detras.
    texto = nombre.strip()
    posicion = texto.upper().find(modelo.upper())
    if posicion >= 0:
        resto = (texto[:posicion] + " " + texto[posicion + len(modelo):]).strip(" -_#:/@.")
        if resto and _parece_serie(resto):
            return True
    return False


def _detected_visible(row: dict, profile: dict) -> str | None:
    detected = str(profile.get("detected_name") or "").strip()
    if not detected:
        return None
    if _nombre_poco_informativo(detected, row, profile):
        return model_name(row, profile) or detected
    return detected


def display_name(row: dict, profile: dict | None = None) -> str:
    """Nombre legible del dispositivo cuando el equipo no anuncia ninguno.

    Antes se componia "192.168.100.30 · HUAWEI TECHNOLOGIES CO.,LTD", que en la
    interfaz se recortaba a "192.168.100.30..." y no identificaba nada: la IP ya
    se muestra en su propia linea, asi que el titulo repetia el unico dato que no
    hacia falta repetir.

    Ahora el titulo responde a "que es esto": marca y tipo ("Huawei · Router"), y
    el ultimo octeto de la IP como distintivo corto para separar varios equipos
    iguales ("Tuya · IoT · .82"). Si se conoce el modelo exacto, va en lugar de
    marca y tipo ("Dahua IPC-HDW1239T1-LED-S5 · .51"). Si no hay ni marca ni
    tipo, se cae a la MAC, que al menos es estable. [legibilidad]
    """
    preferred = row.get("custom_name") or usable_hostname(row.get("hostname"))
    if preferred:
        return str(preferred)

    profile = profile or {}
    ip = row.get("ip")
    sufijo = f".{str(ip).rsplit('.', 1)[-1]}" if ip and "." in str(ip) else None

    por_modelo = model_name(row, profile)
    if por_modelo:
        return " · ".join([por_modelo] + ([sufijo] if sufijo else []))

    marca = short_vendor(profile.get("manufacturer") or row.get("vendor"))
    tipo = profile.get("detected_type") or row.get("device_type")
    if marca == "MAC aleatoria":
        # Una MAC privada no es una marca: el titulo no lleva esa jerga. Se dice
        # la categoria ("Teléfono · .35") o, si no hay nada, "Sin identificar".
        cat = identity_explain.categoria(tipo)
        if cat:
            return " · ".join([cat] + ([sufijo] if sufijo else []))
        if sufijo:
            return f"Sin identificar · {sufijo}"
        return str(row.get("mac") or "Desconocido")
    # El tipo inferido viene con parentesis explicativos y alternativas separadas
    # por barra ("Red (router/AP TP-Link)", "Router / Gateway"). En un titulo que
    # se recorta, la primera palabra ya dice lo que el usuario necesita saber.
    if tipo:
        if str(tipo).startswith("Red ("):       # «Red» suelto no dice que aparato es
            tipo = "Router" if re.search(r"router|gateway|mesh", str(tipo)) else "Equipo de red"
        tipo = con_tildes(str(tipo).split("(")[0].split("/")[0].strip(" ·"))

    partes = [p for p in (marca, tipo) if p]
    # Marca y tipo repetidos ("TP-Link" + "Red (router/AP TP-Link)") no aportan dos veces.
    if len(partes) == 2 and partes[0].lower() in partes[1].lower():
        partes = [partes[1]]

    if partes:
        return " · ".join(partes + ([sufijo] if sufijo else []))
    if sufijo:
        return f"Sin identificar · {sufijo}"
    return str(row.get("mac") or "Desconocido")


def _name_score(profile: dict) -> int:
    return max((
        int(item.get("confidence") or 0)
        for item in (profile.get("evidence") or [])
        if item.get("kind") == "name"
    ), default=0)


def visible_name(row: dict, profile: dict | None = None) -> str:
    """El `display_name` que publica la API, reutilizable fuera de la lista.

    Prioridad: nombre manual > nombre detectado con evidencia fuerte > nombre DNS
    > nombre detectado debil > nombre deducido (`display_name`). Un nombre
    detectado que es solo la marca se sustituye por marca + modelo.
    """
    profile = profile or {}
    if row.get("custom_name"):
        return str(row["custom_name"])
    detected = _detected_visible(row, profile)
    # Un alias DHCP/mDNS/UPnP bien enlazado es mas informativo que un DNS
    # inverso debil. El nombre manual conserva siempre la prioridad absoluta.
    if detected and _name_score(profile) >= 75:
        return detected
    host = usable_hostname(row.get("hostname"))
    if host:
        return str(host)
    if detected:
        return detected
    return display_name(row, profile)


def is_identified(row: dict, profile: dict | None = None) -> bool:
    """Tiene un nombre propio: manual, DNS, anunciado por el equipo o un modelo."""
    profile = profile or {}
    return bool(row.get("custom_name") or usable_hostname(row.get("hostname"))
                or profile.get("detected_name") or profile.get("model"))


# Tipos que, por si solos, no dicen mas que la marca en un titulo corto.
_TIPO_REDUNDANTE = {"red", "pc", "otro", "desconocido"}


def metric_window_minutes(health_interval: int | None) -> int:
    """Minutos durante los que la ultima muestra de salud describe el presente.

    Tres rondas de `health_interval`, con un minimo de 10 minutos: el mismo
    criterio con el que la portada calcula la latencia de la red.
    """
    return max(10, -(-3 * int(health_interval or 60) // 60))


def _metric_is_recent(metric: dict, health_interval: int | None) -> bool:
    taken = parse_iso(metric.get("timestamp"))
    if taken is None:
        return False
    limit = timedelta(minutes=metric_window_minutes(health_interval))
    return datetime.now(timezone.utc) - taken < limit


def to_device_out(row: dict, ttl: int, profile: dict | None = None,
                  metric: dict | None = None, events: list[dict] | None = None,
                  scan_interval: int = 30, presence: dict | None = None,
                  networks: list[ActiveSubnet] | None = None, *,
                  local_macs: frozenset[str] | None = None,
                  health_interval: int | None = None,
                  gateway_mac: str | None = None,
                  current_gateways: dict[str, str] | None = None,
                  vista: dict | None = None) -> dict:
    out = dict(row)
    out["hostname"] = usable_hostname(row.get("hostname"))
    out["is_random_mac"] = bool(row.get("is_random_mac"))
    out["is_blocked"] = bool(row.get("is_blocked"))
    out["is_watched"] = bool(row.get("is_watched"))
    profile = profile or {}
    out["online"] = compute_online(row.get("last_seen"), ttl)
    out["display_name"] = visible_name(row, profile)
    out["detected_name"] = profile.get("detected_name")
    out["detected_manufacturer"] = profile.get("manufacturer")
    # Marca corta para la interfaz; el nombre legal completo sigue en `vendor`.
    out["vendor_short"] = short_vendor(profile.get("manufacturer") or row.get("vendor"))
    out["detected_model"] = apple_models.nombrar(profile.get("model"))
    out["detected_type"] = profile.get("detected_type")
    # El tipo que se usa de verdad: el que fijo el usuario manda sobre el detectado.
    out["effective_type"] = (row.get("custom_type") or profile.get("detected_type")
                             or row.get("device_type"))
    # Identidad en lenguaje llano (v7).
    out["name_source"] = identity_explain.name_source(row, profile)
    out["identity_summary"] = identity_explain.summary(row, profile)
    reason = identity_explain.unknown_reason(row, profile, online=out["online"])
    out["unknown_reason"] = reason
    out["next_step"] = identity_explain.next_step(reason, out["display_name"])
    out["identity_confidence"] = int(profile.get("confidence") or 0)
    evidence = profile.get("evidence") or []
    # Cada evidencia lleva su fuente en palabras del dueño y su grupo (lo vio en
    # la red / lo deduce del fabricante / lo escribió el usuario): el panel no
    # repite la traducción, que vive solo en agent/identity_explain.py.
    out["identity_evidence"] = [
        dict(item, source_llana=identity_explain.fuente_llana(item.get("source")),
             grupo=identity_explain.grupo_evidencia(item.get("source")))
        if isinstance(item, dict) else item
        for item in evidence
    ]
    field_confidence: dict[str, int] = {}
    for item in evidence:
        kind = str(item.get("kind") or "")
        if kind not in {"name", "manufacturer", "model", "type"}:
            continue
        field_confidence[kind] = max(
            field_confidence.get(kind, 0), int(item.get("confidence") or 0)
        )
    out["identity_confidence_by_field"] = field_confidence
    out["services"] = profile.get("services") or []
    out["open_ports"] = profile.get("open_ports") or []
    out["last_identified"] = profile.get("last_identified")
    metric = metric or {}
    # La ultima muestra solo se publica como estado ACTUAL si el equipo esta en
    # linea o si es reciente. `latest_map` devuelve la ultima que exista, y un
    # equipo apagado hace dias salia con "reachable: true" y su ultimo ping en
    # la columna de latencia, mezclado con los vivos al ordenar. `metric_at`
    # se conserva: dice de cuando es lo ultimo que se midio.
    vigente = out["online"] or _metric_is_recent(metric, health_interval)
    out["reachable"] = metric.get("reachable") if vigente else None
    out["latency_ms"] = metric.get("latency_ms") if vigente else None
    out["packet_loss_pct"] = metric.get("packet_loss_pct") if vigente else None
    out["metric_at"] = metric.get("timestamp")
    presence = presence or analyze_presence(
        row, events or [], online=out["online"],
        connection_accuracy_seconds=scan_interval,
        disconnection_delay_seconds=ttl + scan_interval,
    )
    out.update({key: value for key, value in presence.items() if key != "sessions"})
    out.update(network_context(row.get("ip"), networks or [],
                               gateway_mac=gateway_mac, current_gateways=current_gateways))
    out["presence_unknown"] = presence_unknown(out["online"], out, vista)
    # La propia PC aparece en el inventario (una vez por adaptador con el que la
    # vio el escaner). Sin esta marca, cable y Wi-Fi parecian dos equipos ajenos.
    macs = local_macs if local_macs is not None else local_mac_addresses()
    out["is_self"] = normalize_mac(row.get("mac")) in macs
    # De un vigilado se quiere saber al momento: ese sigue saliendo «Sin conexión».
    duerme = not (out["online"] or out["presence_unknown"] or out["is_self"] or row.get("is_watched")) and quiza_dormido(
        row, out["effective_type"], datetime.now(timezone.utc))
    out["maybe_asleep"] = DORMIDO if duerme else None
    out["needs_review"] = por_revisar(row, datetime.now(timezone.utc), propia=out["is_self"])
    return out


def _is_export(request: Request | None) -> bool:
    try:
        return str(request.url.path).startswith(EXPORT_PREFIX)
    except AttributeError:
        return False


def build_device_list(state: Any, request: Request | None = None, *,
                      full_history: bool | None = None) -> list[dict]:
    """Inventario enriquecido completo (lo que devuelve GET /api/devices).

    Una sola implementacion para la API, el saludo y las diferencias del
    WebSocket y la exportacion: antes cada camino montaba su propia lista y dos
    de ellos olvidaban las redes enrutadas.

    `full_history=True` reconstruye las sesiones con TODO el historial retenido
    en vez de con la ventana de PRESENCE_WINDOW_DAYS. La ventana basta para lo
    que pinta el panel ("conectado desde", conexiones de 24 h y 7 dias), pero
    los TOTALES que salen de ella no son totales: `connection_count`,
    `last_disconnected` y `last_session_seconds` de un equipo cuya ultima sesion
    acabo hace mas de 8 dias quedaban en 0 y vacios, mientras su detalle daba 16
    conexiones y una fecha (95 de 98 equipos en la base real). La exportacion
    es un volcado, no un refresco: paga leer el historial entero para que sus
    columnas digan lo mismo que el detalle. Sin indicarlo (None) se activa
    sola en las rutas de exportacion.
    """
    cfg = state.config
    rows = state.device_repo.all()
    profiles = state.profile_repo.map_all()
    metrics = state.metric_repo.latest_map()
    if full_history is None:
        full_history = _is_export(request)
    events = state.event_repo.map_by_device(
        window_days=None if full_history else PRESENCE_WINDOW_DAYS)
    networks = current_networks(request, state=state)
    macs = local_mac_addresses()
    gateways, actuales = network_identity(state)
    vista = presence_gaps(state)
    return [
        to_device_out(
            row, cfg.online_ttl, profiles.get(int(row["id"])), metrics.get(int(row["id"])),
            events.get(int(row["id"]), []), cfg.scan_interval,
            networks=networks, local_macs=macs,
            health_interval=getattr(cfg, "health_interval", None),
            gateway_mac=gateways.get(int(row["id"])), current_gateways=actuales,
            vista=vista,
        )
        for row in rows
    ]


def _identidad_de(state: Any, device_id: int) -> dict:
    anotadas, actuales = network_identity(state, device_id)
    return {"gateway_mac": anotadas.get(int(device_id)), "current_gateways": actuales,
            "vista": presence_gaps(state)}


def presence_gaps(state: Any) -> dict | None:
    leer = getattr(getattr(state, "scanner", None), "presence_gaps", None)
    try:
        return leer() if leer else None
    except Exception:
        log.exception("No se pudo saber de que redes responde el escaner")
        return None


def network_identity(state: Any, device_id: int | None = None) -> tuple[dict, dict]:
    """(red anotada de los equipos, gateway que contesta ahora en cada rango).

    Con `device_id` solo se lee la de ese equipo. Un fallo deja ambos vacios y la
    etiqueta de red vuelve al criterio del rango: nunca rompe la lista.
    """
    try:
        daily = getattr(state, "daily_repo", None)
        if daily is None:
            anotadas: dict = {}
        elif device_id is None:
            anotadas = daily.gateways()
        else:
            propia = daily.gateway_of(device_id)
            anotadas = {int(device_id): propia} if propia else {}
        scanner = getattr(state, "scanner", None)
        actuales = dict(getattr(scanner, "current_gateways", None) or {})
        return anotadas, actuales
    except Exception:
        return {}, {}


@router.get("", response_model=list[DeviceOut])
def list_devices(request: Request):
    return build_device_list(request.app.state, request)


@router.get("/related", response_model=RelatedDevicesOut)
def related_devices(request: Request):
    """Grupos de dispositivos que probablemente son el MISMO equipo.

    Un movil que rota su MAC privada, o un PC con cable y Wi-Fi, aparecen como
    varias filas del inventario. La deteccion vive en
    `agent.identity_links.find_related(devices, profiles)`; si ese modulo no esta
    disponible en esta version, la respuesta lo dice en vez de inventar grupos.

    Contrato (siempre 200):
        {
          "available": bool,     # false si agent.identity_links no existe
          "groups": [
            {"key": str, "reason": str, "confidence": int 0-100,
             "device_ids": [int, ...],          # >= 2, todos existentes
             "devices": [{"id", "display_name", "mac", "ip", "online",
                          "is_random_mac", "is_self", "last_seen"}]}
          ],                     # de mayor a menor confianza
          "clusters": [...],     # los MISMOS grupos (nombre que usa el panel)
          "detail": str | null   # motivo cuando no hay deteccion o fallo
        }
    `find_related` recibe las filas de `devices` (dicts) y el mapa
    {device_id: perfil} de `device_profiles` ya decodificado.
    """
    try:
        modulo = importlib.import_module("agent.identity_links")
        find_related = getattr(modulo, "find_related")
    except (ImportError, AttributeError):
        return {"available": False, "groups": [], "clusters": [],
                "detail": "La deteccion de equipos relacionados no esta disponible."}

    st = request.app.state
    rows = st.device_repo.all()
    profiles = st.profile_repo.map_all()
    try:
        crudos = find_related(rows, profiles) or []
    except Exception as exc:
        log.exception("Fallo find_related: %s", exc)
        return {"available": True, "groups": [], "clusters": [],
                "detail": "No se pudo calcular los equipos relacionados."}

    por_id = {int(row["id"]): row for row in rows}
    ttl = st.config.online_ttl
    macs = local_mac_addresses()
    grupos = []
    for item in crudos:
        try:
            ids = list(dict.fromkeys(int(value) for value in item.get("device_ids") or []))
        except (TypeError, ValueError, AttributeError):
            continue
        ids = [device_id for device_id in ids if device_id in por_id]
        if len(ids) < 2:
            continue   # un "grupo" de un solo equipo no relaciona nada
        try:
            confianza = max(0, min(100, int(item.get("confidence") or 0)))
        except (TypeError, ValueError):
            confianza = 0
        grupos.append({
            "key": str(item.get("key") or "-".join(str(i) for i in sorted(ids))),
            "reason": str(item.get("reason") or ""),
            "confidence": confianza,
            "device_ids": ids,
            "devices": [{
                "id": device_id,
                "display_name": visible_name(por_id[device_id], profiles.get(device_id)),
                "mac": por_id[device_id].get("mac"),
                "ip": por_id[device_id].get("ip"),
                "online": compute_online(por_id[device_id].get("last_seen"), ttl),
                "is_random_mac": bool(por_id[device_id].get("is_random_mac")),
                "is_self": normalize_mac(por_id[device_id].get("mac")) in macs,
                "last_seen": por_id[device_id].get("last_seen"),
            } for device_id in ids],
        })
    grupos.sort(key=lambda grupo: (-grupo["confidence"], grupo["key"]))
    return {"available": True, "groups": grupos, "clusters": grupos, "detail": None}


# --------------------------------------------------------------------------- #
# Presencia diaria (barra de 30/90 dias)
# --------------------------------------------------------------------------- #
def _local_tz(state: Any):
    """Zona con la que el escaner asigna cada instante a un dia (None = la de la PC)."""
    return getattr(getattr(state, "scanner", None), "local_tz", None)


def _presence_basis(state: Any, ip: str | None) -> str:
    """Con que se mide la presencia de un equipo: "arp" o "tcp".

    En una red enrutada no hay barrido ARP: solo se sabe que el equipo esta
    cuando contesta a la sonda TCP, y su silencio no prueba que se fuera. El
    panel lo necesita para no leer como ausencia lo que es falta de respuesta.
    """
    service = getattr(state, "routed_presence", None)
    try:
        address = _parse_ip(str(ip)) if ip else None
    except ValueError:
        address = None
    if service is None or address is None:
        return "arp"
    for spec in getattr(service, "specs", None) or ():
        try:
            if address in spec.network:
                return "tcp"
        except (AttributeError, TypeError, ValueError):
            continue
    return "arp"


# IMPORTANTE: esta ruta literal va ANTES de "/{device_id}". Declarada despues,
# FastAPI intentaria leer "presence" como un id entero y responderia 422.
@router.get("/presence")
def presence_ranking(request: Request,
                     days: int = Query(default=30, ge=1, le=366)):
    """Resumen de presencia por equipo en los ultimos `days` dias (para un ranking).

    Una sola consulta agrupada. Solo aparecen los equipos con alguna fila en la
    ventana. Los tiempos salen de los dias MEDIDOS (los reconstruidos del
    historial no tienen cobertura conocida); `days_present` y
    `last_present_day` si los cuentan. `presence_pct` es null con menos de un
    dia observado en total: con menos, comparar equipos seria injusto.
    """
    st = request.app.state
    today = local_day(datetime.now(timezone.utc), _local_tz(st))
    ventana = last_days(today, days)
    return ranking_report(st.daily_repo.summaries(ventana[0], ventana[-1]),
                          days=days, today=today)


# --- Olvidar equipos ----------------------------------------------------------
# Un inventario de casa acumula equipos que no vuelven: sobre todo moviles que
# estrenan MAC privada en cada red o cada cierto tiempo. Olvidar uno borra su
# historial (conexiones, presencia diaria, mediciones) y deja sus alertas sin
# equipo. Solo se puede con equipos desconectados y sin nada que dependa de ellos.
_STALE_DAYS = Query(default=30, ge=1, le=3650)
_FOOTPRINT_KEYS = ("events", "presence_days", "metrics", "alerts")


def _forget_reasons(st: Any, rows: list[dict]) -> dict[int, str | None]:
    """Por que NO se puede olvidar cada equipo (None = se puede)."""
    ttl = st.config.online_ttl
    propias = local_mac_addresses()
    reglas = st.rule_repo.all()
    con_regla = {int(r["device_id"]) for r in reglas if r.get("device_id") is not None}
    grupos = {str(r["device_group"]).strip().lower() for r in reglas if r.get("device_group")}
    motivos: dict[int, str | None] = {}
    for row in rows:
        grupo = str(row.get("device_group") or "").strip().lower()
        if normalize_mac(row.get("mac")) in propias:
            motivo = "Es esta PC."
        elif compute_online(row.get("last_seen"), ttl):
            motivo = ("Está conectado ahora: volvería a aparecer como equipo nuevo "
                      "en el siguiente escaneo.")
        elif row.get("is_watched"):
            motivo = "Está vigilado: quita la vigilancia primero."
        elif row.get("is_blocked") or int(row["id"]) in con_regla or (grupo and grupo in grupos):
            # Borrar el equipo borraria sus reglas en cascada (o lo sacaria de
            # las de su grupo) sin que el usuario lo haya decidido.
            motivo = ("Tiene reglas de bloqueo u horarios, propias o de su grupo: "
                      "bórralas primero en Reglas.")
        else:
            motivo = None
        motivos[int(row["id"])] = motivo
    return motivos


def _forget_items(st: Any, rows: list[dict]) -> list[dict]:
    motivos = _forget_reasons(st, rows)
    huellas = st.device_repo.footprint([row["id"] for row in rows])
    perfiles = st.profile_repo.map_all()
    items = []
    for row in rows:
        device_id = int(row["id"])
        items.append({
            "id": device_id,
            "name": visible_name(row, perfiles.get(device_id)),
            "mac": row.get("mac"),
            "ip": row.get("ip"),
            "first_seen": row.get("first_seen"),
            "last_seen": row.get("last_seen"),
            "is_random_mac": bool(row.get("is_random_mac")),
            "labeled": bool(row.get("custom_name") or row.get("device_group")
                            or row.get("notes")),
            "forgettable": motivos[device_id] is None,
            "reason": motivos[device_id],
            "footprint": huellas.get(device_id) or {k: 0 for k in _FOOTPRINT_KEYS},
        })
    return items


def _totals(items: list[dict]) -> dict[str, int]:
    return {k: sum(it["footprint"][k] for it in items if it["forgettable"])
            for k in _FOOTPRINT_KEYS}


def _broadcast_devices(st: Any) -> None:
    """Avisa a los paneles abiertos de los equipos que ya no estan."""
    try:
        if getattr(st.ws, "client_count", 0):
            delta = st.device_delta.diff(build_device_list(st))
            if delta:
                st.ws.broadcast_threadsafe({"type": "devices_delta", "data": delta})
    except Exception:
        log.exception("No se pudieron difundir los cambios de dispositivos")


@router.get("/stale")
def stale_devices(request: Request, days: int = _STALE_DAYS,
                  random_only: bool = True, unlabeled: bool = True):
    """Equipos que no se ven desde hace `days` dias: candidatos a olvidar.

    Por defecto solo los de MAC privada y sin nombre, grupo ni notas: lo que
    casi seguro no va a volver y nadie se molesto en etiquetar. Cada uno dice
    si se puede olvidar y, si no, por que.
    """
    st = request.app.state
    limite = datetime.now(timezone.utc) - timedelta(days=days)
    filas = []
    for row in st.device_repo.all():
        visto = parse_iso(row.get("last_seen"))
        if visto is None or visto > limite:
            continue
        if random_only and not row.get("is_random_mac"):
            continue
        if unlabeled and (row.get("custom_name") or row.get("device_group") or row.get("notes")):
            continue
        filas.append(row)
    filas.sort(key=lambda row: str(row.get("last_seen") or ""))
    items = _forget_items(st, filas)
    return {"days": days, "random_only": random_only, "unlabeled": unlabeled,
            "devices": items, "forgettable": sum(1 for it in items if it["forgettable"]),
            "totals": _totals(items)}


@router.post("/forget")
def forget_devices(body: ForgetIn, request: Request):
    """Olvida equipos: con `apply=false` dice que se borraria; con `true` lo borra.

    Antes de borrar se guarda una copia de la base con nombre propio
    (`<prefijo>-olvido-AAAAMMDD-HHMMSS.db`, ver db/backup.py; `backup` dice
    cual) y, si no se puede, no se borra nada. Con las copias desactivadas
    (backup_keep = 0) se borra sin copia y el mensaje lo dice. Los que no se
    pueden olvidar se devuelven con su motivo.
    """
    st = request.app.state
    ids = list(dict.fromkeys(int(value) for value in body.device_ids))
    filas = [row for row in (st.device_repo.get(i) for i in ids) if row]
    encontrados = {int(row["id"]) for row in filas}
    items = _forget_items(st, filas)
    se_pueden = [it for it in items if it["forgettable"]]
    respuesta = {"devices": items, "missing": [i for i in ids if i not in encontrados],
                 "forgettable": len(se_pueden), "totals": _totals(items)}
    if not body.apply:
        n = len(se_pueden)
        respuesta.update(applied=False, forgotten=[], message=(
            f"Se {'olvidaría' if n == 1 else 'olvidarían'} {varios(n, 'equipo', 'equipos')}." if n else "Ninguno se puede olvidar."))
        return respuesta
    copia = None
    if se_pueden and st.backup.enabled:
        import sqlite3

        from db.backup import BackupDisabled
        # Una copia propia por borrado, no la diaria: rehacer la de hoy
        # sobrescribia la que guardaba al equipo olvidado antes ese mismo dia.
        try:
            copia = st.backup.backup_before_forget().name
        except BackupDisabled:
            copia = None
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=500, detail=(
                f"No se pudo hacer la copia de seguridad previa y no se ha borrado "
                f"nada: {exc}"))
    borrados = st.scanner.forget_devices([it["id"] for it in se_pueden]) if se_pueden else []
    olvidados = [int(row["id"]) for row in borrados]
    if olvidados:
        audit("devices_forget", count=len(olvidados),
              ids=",".join(str(i) for i in olvidados), backup=copia)
        _broadcast_devices(st)
    # Volvio a conectarse entre la vista previa y la confirmacion.
    for it in se_pueden:
        if it["id"] not in olvidados:
            it.update(forgettable=False,
                      reason="Se volvió a conectar: no se ha olvidado.")
    n = len(olvidados)
    mensaje = f"{varios(n, 'equipo olvidado', 'equipos olvidados')}." if n else "No se olvidó ningún equipo."
    if n and copia is None:
        mensaje += (" Las copias de seguridad están apagadas: "
                    "no se hizo copia previa y no se puede recuperar.")
    respuesta.update(
        applied=True, forgotten=olvidados, backup=copia,
        forgettable=n, totals=_totals(items), message=mensaje,
    )
    return respuesta


@router.get("/{device_id}", response_model=DeviceDetailOut)
def get_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    # Todo el historial retenido: `connection_count` es un total y tiene que
    # coincidir con el de la exportacion (con los 2000 ultimos eventos daba la
    # mitad). `history` sigue llevando solo los 200 mas recientes.
    events = st.event_repo.list_for_device(device_id, limit=None)
    # Un solo reloj por respuesta: las sesiones y "conexiones en 24 h" se miden
    # con la misma hora que el resto de la ruta.
    presence = analyze_presence(
        row, events, online=compute_online(row.get("last_seen"), st.config.online_ttl),
        connection_accuracy_seconds=st.config.scan_interval,
        disconnection_delay_seconds=st.config.online_ttl + st.config.scan_interval,
        now=datetime.now(timezone.utc),
    )
    out = to_device_out(
        row, st.config.online_ttl, st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id), events,
        st.config.scan_interval, presence, current_networks(request),
        health_interval=getattr(st.config, "health_interval", None),
        **_identidad_de(st, device_id),
    )
    out["history"] = events[:200]
    out["sessions"] = presence["sessions"][:100]
    return out


@router.get("/{device_id}/metrics")
def device_metrics(device_id: int, request: Request,
                   hours: int = Query(default=24, ge=1, le=24 * 30),
                   buckets: int = Query(default=96, ge=6, le=500)):
    """Serie temporal de latencia y disponibilidad de un dispositivo.

    Alimenta la grafica del detalle. Los tramos sin muestras viajan como `null`
    para que la grafica dibuje un hueco en vez de una linea inventada.
    """
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    return st.metric_repo.series(device_id, hours=hours, buckets=buckets)


@router.get("/{device_id}/presence")
def device_presence(device_id: int, request: Request,
                    days: int = Query(default=30, ge=1, le=366)):
    """Presencia dia a dia de un equipo: siempre `days` elementos, del mas antiguo a hoy.

    Cada dia lleva su estado:

    * ``datos``               al menos 10 minutos observados (o es hoy y hay algo);
    * ``sin_datos``           la aplicacion no estaba mirando: no es una ausencia;
    * ``estimado``            reconstruido del historial anterior al registro
                              diario: se sabe cuanto se le vio, no cuanto se miro;
    * ``antes_de_conocerse``  anterior a la primera vez que se vio el equipo.

    Los tres porcentajes del dia (en linea, ausente, sin datos) suman 100. En
    ``summaries`` los tiempos salen de los dias medidos y lo reconstruido va
    aparte en ``estimated_online_seconds``. ``known_seconds`` es la parte de la
    ventana desde el dia en que se conocio el equipo, y ``nodata_seconds`` se
    mide sobre ella: los dias anteriores no son "sin datos".
    """
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    tz = _local_tz(st)
    now = datetime.now(timezone.utc)
    return presence_report(
        row, st.daily_repo.for_device(device_id, last_days(local_day(now, tz), days)),
        days=days, now=now, tz=tz,
        tracking_since=st.daily_repo.state()["since"],
        basis=_presence_basis(st, row.get("ip")),
    )


@router.get("/{device_id}/timeline")
def device_timeline(device_id: int, request: Request,
                    hours: int = Query(default=24, ge=1, le=24 * 30)):
    """Franjas de presencia listas para dibujar una barra temporal.

    Devuelve los tramos en los que el equipo estuvo conectado dentro de la
    ventana pedida, recortados a esa ventana, mas la parte del periodo del que no
    se tiene informacion (la aplicacion no estaba corriendo o el equipo no existia
    todavia). Distinguir "ausente" de "sin datos" evita afirmar lo que no se sabe.

    ``unobserved`` son los tramos, posteriores a ``known_from``, en que NO se
    pudo saber si ESTE equipo estaba: la app cerrada o la PC suspendida, pero
    tambien la app escaneando otra red, un barrido ciego o un equipo de una red
    enrutada que no contesta. Antes esas horas se pintaban como ausencia. Es el
    mismo criterio con el que el escaner suma la presencia diaria (red local
    observada e identificada por la MAC de su gateway, o un avistamiento), asi
    que esta barra y la de 30/90 dias casan salvo un ciclo por baja. Lo OBSERVADO solo se
    calcula desde el primer tramo de escaneo registrado. De lo anterior no se
    sabe si la app escaneaba: si ese inicio cae dentro de la ventana, el tiempo
    previo que no cubre ninguna sesion sale tambien en ``unobserved`` (es "sin
    datos", no ausencia), sin sumar nada a lo observado. Mientras no haya
    ningun tramo registrado la lista queda vacia. Con una ventana mayor que
    ``scan.retention_days``, lo anterior a la retencion sale tambien como
    ``unobserved`` porque sus tramos y eventos ya se purgaron: para periodos
    largos esta ``/presence``.

    ``observed_seconds`` es lo observado de este equipo,
    ``online_observed_seconds`` el tiempo en linea DENTRO de ello (null mientras
    no haya tramos registrados) y ``presence_pct`` su proporcion (null con menos
    de 10 minutos observados).
    """
    return _linea_de_tiempo(request.app.state, device_id, hours)[0]


@router.get("/{device_id}/absences")
def device_absences(device_id: int, request: Request,
                    days: int = Query(default=30, ge=1, le=30)):
    """Las veces que el equipo no estuvo, de la mas reciente a la mas antigua.

    Contesta «¿se cayo la camara y cuanto tiempo?», que con la lista de sesiones
    habia que restar a mano. ``unknown_seconds`` es la parte de cada hueco en que
    nadie miraba (app cerrada, PC suspendida u otra red): de esas horas no se
    puede decir que no estuviera.
    """
    linea, ausencias = _linea_de_tiempo(request.app.state, device_id, days * 24)
    return {"device_id": device_id, "days": days, "known_from": linea["known_from"],
            "absences": ausencias}


def _linea_de_tiempo(st, device_id: int, hours: int) -> tuple[dict, list[dict]]:
    """(respuesta de /timeline, ausencias) de un equipo en las ultimas ``hours``."""
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")

    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)
    retraso = st.config.online_ttl + st.config.scan_interval
    # Se lee por FECHA, no por numero de filas: los eventos desde el inicio de
    # la ventana mas el anterior que abre la sesion en curso. El corte se
    # adelanta lo que `analyze_presence` une como microcorte (`retraso`): una
    # sesion que acaba justo antes de la ventana y otra que empieza dentro se
    # funden igual que con el historial completo, asi que los tramos de la
    # ventana salen identicos y sin leer semanas de eventos.
    events = st.event_repo.list_for_device_since(
        device_id, start - timedelta(seconds=retraso))
    presence = analyze_presence(
        row, events, online=compute_online(row.get("last_seen"), st.config.online_ttl),
        connection_accuracy_seconds=st.config.scan_interval,
        disconnection_delay_seconds=retraso,
        now=now,
    )

    segments = []
    tramos = []
    for session in presence["sessions"]:
        desde = parse_iso(session["connected_at"])
        hasta = parse_iso(session.get("disconnected_at")) or now
        if desde is None:
            continue
        desde, hasta = max(desde, start), min(hasta, now)
        if hasta <= desde:
            continue
        tramos.append((desde, hasta))
        segments.append({
            "from": desde.isoformat(),
            "to": hasta.isoformat(),
            "seconds": int((hasta - desde).total_seconds()),
            "active": bool(session.get("active")),
            "inferred": bool(session.get("inferred")),
        })
    segments.sort(key=lambda item: item["from"])

    primera = parse_iso(row.get("first_seen"))
    conocido_desde = max(start, primera) if primera else start
    en_linea = sum(item["seconds"] for item in segments)
    ventana = max(1, int((now - conocido_desde).total_seconds()))

    # Que parte de la ventana se observo de verdad PARA ESTE EQUIPO: los tramos
    # en que la app miraba su red y el tiempo en que se le vio. El resto es "sin
    # datos". El tramo en curso llega hasta ahora mientras su ultimo ciclo sea
    # reciente (el tope que el escaner acepta entre dos ciclos, TTL + 2
    # intervalos): si no, la barra acabaria siempre en unos segundos sin datos
    # que el ciclo siguiente va a confirmar.
    huecos: list[tuple[datetime, datetime]] = []
    observado = 0.0
    presencia_pct = None
    en_linea_observado = None
    escaneo_desde = parse_iso(st.daily_repo.state()["runs_since"])
    desde_runs = max(conocido_desde, escaneo_desde) if escaneo_desde else None
    if escaneo_desde is not None and escaneo_desde > conocido_desde:
        # El registro de tramos empieza DENTRO de la ventana (el primer dia
        # tras estrenarlo: 22 de las 24 horas en la base real). De lo anterior
        # no se sabe si la app escaneaba: lo que no cubre una sesion es "sin
        # datos". Antes quedaba en blanco y la barra lo pintaba como ausencia.
        huecos.extend(uncovered(tramos, conocido_desde, min(escaneo_desde, now)))
    if desde_runs is not None and desde_runs < now:
        cubierto = device_coverage(
            st.daily_repo.runs_between(desde_runs, now), tramos, desde_runs, now,
            ip=row.get("ip"), gateway_mac=st.daily_repo.gateway_of(device_id),
            live_seconds=st.config.online_ttl + 2 * st.config.scan_interval,
        )
        observado = sum((fin - inicio).total_seconds() for inicio, fin in cubierto)
        huecos.extend(gaps_between(cubierto, desde_runs, now))
        # Solo cuenta el tiempo en linea que cae dentro de lo observado: una
        # sesion que cruza una suspension de la PC sigue abierta, pero de esas
        # horas no se sabe nada.
        visto = min(observado, overlap_seconds(tramos, cubierto))
        en_linea_observado = int(visto)
        if observado >= 600:
            presencia_pct = round(100.0 * visto / observado, 1)
    # Los dos trozos pueden tocarse en el inicio del registro: se unen para que
    # la barra reciba un solo tramo.
    sin_observar = [
        {"from": inicio.isoformat(), "to": fin.isoformat(),
         "seconds": int((fin - inicio).total_seconds())}
        for inicio, fin in merge_spans(huecos)
    ]
    sin_mirar = merge_spans(huecos)
    ausencias = [
        {"from": desde.isoformat(), "to": hasta.isoformat(),
         "seconds": int((hasta - desde).total_seconds()),
         "unknown_seconds": int(overlap_seconds([(desde, hasta)], sin_mirar)),
         "ongoing": hasta >= now,
         # Empezo antes de la ventana: dura al menos esto.
         "clipped": desde <= start}
        for desde, hasta in uncovered(tramos, conocido_desde, now)
        if (hasta - desde).total_seconds() >= 1
    ]
    return {
        "device_id": device_id,
        "hours": hours,
        "window_start": start.isoformat(),
        "window_end": now.isoformat(),
        "known_from": conocido_desde.isoformat(),
        "segments": segments,
        "online_seconds": en_linea,
        "uptime_pct": round(100.0 * min(en_linea, ventana) / ventana, 1),
        "unobserved": sin_observar,
        "observed_seconds": int(observado),
        "online_observed_seconds": en_linea_observado,
        "presence_pct": presencia_pct,
    }, ausencias[::-1]


@router.patch("/{device_id}", response_model=DeviceOut)
def update_device(device_id: int, body: DeviceUpdateIn, request: Request):
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    row = st.device_repo.update_meta(
        device_id, custom_name=body.custom_name, device_group=body.device_group,
        notes=body.notes, custom_type=body.custom_type, owner=body.owner,
        trust=body.trust,
    )
    if row is None:
        # Se olvido entre la comprobacion y la escritura (otro panel, la
        # limpieza de equipos viejos): no hay nada que editar ni que anotar.
        # Antes to_device_out(None) lanzaba TypeError y la API daba 500.
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    # Las notas pueden llevar datos personales: la auditoria anota que cambiaron
    # y su longitud, no su texto.
    audit("device_update", device_id=device_id,
          custom_name=body.custom_name, group=body.device_group,
          notes_len=None if body.notes is None else len(row.get("notes") or ""),
          custom_type=body.custom_type, owner=body.owner, trust=body.trust)
    return to_device_out(
        row, st.config.online_ttl, st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id),
        st.event_repo.list_for_device(device_id, limit=None), st.config.scan_interval,
        networks=current_networks(request),
        health_interval=getattr(st.config, "health_interval", None),
        **_identidad_de(st, device_id),
    )


ADOPT_MIN_CONFIDENCE = 85


def _related_confidence(rows: list[dict], profiles: dict, a: int, b: int) -> int:
    """La confianza del grupo de 'mismo equipo' que une a y b; 0 si no los une.

    Usa la misma deteccion que GET /related (agent.identity_links.find_related):
    adoptar una etiqueta de otro registro solo tiene sentido si la app cree de
    verdad que son el mismo equipo fisico.
    """
    try:
        modulo = importlib.import_module("agent.identity_links")
        grupos = getattr(modulo, "find_related")(rows, profiles) or []
    except (ImportError, AttributeError):
        return 0
    except Exception as exc:                            # pragma: no cover - defensivo
        log.warning("Fallo find_related en adopt: %s", exc)
        return 0
    mejor = 0
    for grupo in grupos:
        ids = {int(x) for x in grupo.get("device_ids", [])}
        if a in ids and b in ids:
            mejor = max(mejor, int(grupo.get("confidence") or 0))
    return mejor


@router.post("/{device_id}/adopt", response_model=DeviceOut)
def adopt_identity(device_id: int, request: Request,
                   from_id: int = Query(..., description="Registro del que copiar la etiqueta")):
    """Copia nombre, grupo, dueno, confianza, notas y tipo de OTRO registro.

    Pensado para cuando un movil rota su MAC privada y aparece como una fila
    nueva sin etiqueta: en vez de volver a escribir "IPHONE MARINA" cada vez, se
    adopta de un clic. Solo se permite si la deteccion de "mismo equipo" une
    ambos registros con confianza alta (>= 85); si no, 409 con el motivo. Es
    siempre una accion explicita del usuario: nada se copia solo.
    """
    st = request.app.state
    destino = st.device_repo.get(device_id)
    origen = st.device_repo.get(from_id)
    if not destino or not origen:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    if device_id == from_id:
        raise HTTPException(status_code=400, detail="Un equipo no se adopta a si mismo.")
    rows = st.device_repo.all()
    profiles = st.profile_repo.map_all()
    confianza = _related_confidence(rows, profiles, device_id, from_id)
    if confianza < ADOPT_MIN_CONFIDENCE:
        raise HTTPException(
            status_code=409,
            detail=("Estos equipos no se parecen lo suficiente como para adoptar su "
                    f"etiqueta (confianza {confianza}, se necesita {ADOPT_MIN_CONFIDENCE})."),
        )
    # Solo se copia lo que el origen TIENE: un campo vacio en el origen deja el
    # del destino como estaba (None = no tocar). Copiar los vacios borraba el
    # nombre y las notas del equipo actual cuando el viejo solo tenia confianza.
    row = st.device_repo.update_meta(
        device_id,
        custom_name=origen.get("custom_name") or None,
        device_group=origen.get("device_group") or None,
        notes=origen.get("notes") or None,
        custom_type=origen.get("custom_type") or None,
        owner=origen.get("owner") or None,
        trust=origen.get("trust") or None,
    )
    audit("device_adopt", device_id=device_id, from_id=from_id, confidence=confianza)
    return to_device_out(
        row, st.config.online_ttl, st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id),
        st.event_repo.list_for_device(device_id, limit=None), st.config.scan_interval,
        networks=current_networks(request),
        health_interval=getattr(st.config, "health_interval", None),
        **_identidad_de(st, device_id),
    )


def poner_vigilancia(st: Any, device_id: int, vigilar: bool) -> dict | None:
    """Marca o desmarca un equipo como vigilado y devuelve su fila."""
    st.device_repo.set_watched(device_id, vigilar)
    row = st.device_repo.get(device_id)
    if row is not None and vigilar and not compute_online(row.get("last_seen"),
                                                          st.config.online_ttl):
        # Ya faltaba al empezar a vigilarlo y su dueño lo sabe: se anota sin
        # aviso, para no decirle a los diez minutos «no está en la red».
        ahora = datetime.now(timezone.utc)
        with st.db.connect() as c:
            abrir_incidencia(c, device_id, CAIDA, now=ahora, alert_id=None,
                             since=parse_iso(row.get("last_seen")) or ahora)
    return row


@router.post("/{device_id}/watch", response_model=DeviceOut)
def watch_device(device_id: int, body: WatchIn, request: Request):
    """Marca/desmarca un equipo como 'vigilado' (siempre conectado).

    Si un equipo vigilado se cae, el escaner genera una alerta 'device_down'
    y dispara las notificaciones configuradas. [Fase 3]
    """
    st = request.app.state
    if not st.device_repo.get(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    row = poner_vigilancia(st, device_id, body.watched)
    if row is None:
        # Olvidado en mitad de la peticion: 404 como si llegara despues (antes,
        # 500), y sin anotar en la auditoria un cambio que no quedo en ningun sitio.
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    audit("device_watch", device_id=device_id, watched=body.watched)
    return to_device_out(
        row, st.config.online_ttl,
        st.profile_repo.get(device_id),
        st.metric_repo.latest_map(device_id).get(device_id),
        st.event_repo.list_for_device(device_id, limit=None), st.config.scan_interval,
        networks=current_networks(request),
        health_interval=getattr(st.config, "health_interval", None),
        **_identidad_de(st, device_id),
    )


# Acciones que escriben un dato del equipo, con el mismo nombre que en PATCH.
_BULK_CAMPO = {"group": "device_group", "trust": "trust", "owner": "owner"}
_BULK_ACTIONS = {"block", "unblock", "watch", "unwatch", *_BULK_CAMPO}


def _pending_reasons(report: dict | None) -> dict[int, str]:
    """{device_id: motivo} de los equipos cuyo bloqueo quedo sin aplicar.

    El reconciliador explica en ``pending`` por que no pudo cortar a CADA
    equipo ("No se puede bloquear el router/gateway.", "El dispositivo no esta
    en linea; ..."). Su ``message`` general solo dice que algo quedo pendiente:
    como motivo de un equipo concreto no informa de nada.
    """
    reasons: dict[int, str] = {}
    for item in (report or {}).get("pending") or []:
        device_id, reason = item.get("device_id"), item.get("reason")
        if device_id is not None and reason:
            reasons.setdefault(int(device_id), str(reason))
    return reasons


@router.post("/bulk", response_model=BulkResultOut)
def bulk_action(body: BulkActionIn, request: Request):
    """Aplica una accion a varios dispositivos con una sola reconciliacion.

    Repetir la llamada individual N veces desde el navegador funcionaria, pero
    cada bloqueo dispara una reconciliacion completa de todas las reglas: con 20
    equipos seleccionados eso son 20 barridos de la tabla. Aqui se preparan todos
    los cambios y se reconcilia UNA vez.

    Nunca falla en bloque: devuelve que dispositivos salieron bien y cuales no,
    con el motivo de cada fallo, para que la interfaz pueda decir la verdad.
    """
    st = request.app.state
    if body.action not in _BULK_ACTIONS:
        raise HTTPException(status_code=422,
                            detail=f"accion invalida; use una de {sorted(_BULK_ACTIONS)}")
    campo = _BULK_CAMPO.get(body.action)
    valor = getattr(body, campo) if campo else None
    if campo and valor is None:
        raise HTTPException(status_code=422,
                            detail=f"La accion '{body.action}' requiere {campo} (usa \"\" para quitarlo).")

    solicitados = list(dict.fromkeys(int(value) for value in body.device_ids))
    ok: list[int] = []
    fallidos: list[dict] = []
    anteriores: list[dict] = []

    for device_id in solicitados:
        row = st.device_repo.get(device_id)
        if not row:
            fallidos.append({"device_id": device_id, "reason": "El dispositivo ya no existe."})
            continue
        try:
            if body.action == "block":
                if not row.get("ip"):
                    fallidos.append({"device_id": device_id,
                                     "reason": "El dispositivo no tiene una IP asignada."})
                    continue
                imposible = motivo_no_bloqueable(st, row)
                if imposible:
                    fallidos.append({"device_id": device_id, "reason": imposible})
                    continue
                if not st.rule_repo.find_active("block", device_id=device_id):
                    st.rule_repo.add("block", device_id=device_id)
            elif body.action == "unblock":
                st.rule_repo.delete_for_device("block", device_id)
            elif body.action in {"watch", "unwatch"}:
                poner_vigilancia(st, device_id, body.action == "watch")
                anteriores.append({"device_id": device_id, "watched": bool(row.get("is_watched"))})
            elif campo:
                if st.device_repo.update_meta(device_id, **{campo: valor}) is None:
                    fallidos.append({"device_id": device_id, "reason": "El dispositivo ya no existe."})
                    continue
                anteriores.append({"device_id": device_id, campo: row.get(campo) or None})
            ok.append(device_id)
        except Exception as exc:                       # pragma: no cover - defensivo
            fallidos.append({"device_id": device_id, "reason": str(exc)})

    enforcement = None
    guardadas = 0
    if body.action in {"block", "unblock"}:
        enforcement = st.rule_enforcer.reconcile()
        activos = set(enforcement.get("active_device_ids", []))
        # La regla se guardo, pero aplicarla puede fallar (sin privilegios, equipo
        # fuera de la LAN...). Solo se cuenta como exito lo que de verdad se aplico.
        if body.action == "block":
            aplicados = [device_id for device_id in ok if device_id in activos]
            # El motivo es el de ESE equipo; el mensaje general del
            # reconciliador ("Algunas reglas se aplicaron y otras quedaron
            # pendientes.") solo queda como respaldo.
            motivos = _pending_reasons(enforcement)
            for device_id in ok:
                if device_id not in activos:
                    guardadas += 1
                    fallidos.append({
                        "device_id": device_id,
                        "reason": motivos.get(device_id) or enforcement.get(
                            "message", "No se pudo aplicar el bloqueo."),
                    })
            ok = aplicados
        else:
            todavia = [device_id for device_id in ok if device_id in activos]
            for device_id in todavia:
                fallidos.append({
                    "device_id": device_id,
                    "reason": "Sigue bloqueado por otra regla o por un horario activo.",
                })
            ok = [device_id for device_id in ok if device_id not in activos]

    # `audit()` ya recibe la accion como primer parametro posicional: reutilizar
    # ese nombre como clave adicional choca con el propio argumento.
    audit("bulk_action", kind=body.action, requested=len(solicitados),
          succeeded=len(ok), failed=len(fallidos), **({campo: valor} if campo else {}))
    mensaje = (
        f"Hecho en {len(ok)} de {varios(len(solicitados), 'equipo', 'equipos')}."
        if fallidos else f"Hecho en {varios(len(ok), 'equipo', 'equipos')}."
    )
    if guardadas:
        # Sin esto el aviso era "0 de N" y nadie sabia que quedaban
        # N reglas guardadas que se aplicaran solas (al abrir como administrador,
        # cuando el equipo vuelva...).
        mensaje += (
            " 1 regla de bloqueo quedó guardada sin aplicar: se aplicará sola cuando sea posible, "
            "o puedes borrarla en Reglas." if guardadas == 1 else
            f" {guardadas} reglas de bloqueo quedaron guardadas sin aplicar: "
            "se aplicarán solas cuando sea posible, o puedes borrarlas en Reglas."
        )
    return {
        "action": body.action,
        "requested": len(solicitados),
        "succeeded": ok,
        "failed": fallidos,
        "previous": anteriores,
        "enforcement": enforcement,
        "message": mensaje,
    }


# --- Control activo de Internet por ARP ---
def es_router_actual(state: Any, row: dict) -> bool:
    """Si ese equipo es ahora mismo el router de una de las redes de esta PC."""
    _, actuales = network_identity(state, int(row["id"]))
    return str(row.get("mac") or "").upper() in {str(m).upper() for m in actuales.values()}


def motivo_no_bloqueable(state: Any, row: dict) -> str | None:
    """Por que no tiene sentido bloquear ese equipo (None = se puede)."""
    if es_router_actual(state, row):
        return "Este equipo es el router: si se bloqueara, se quedaría sin internet toda la red."
    if normalize_mac(row.get("mac")) in local_mac_addresses():
        return "Es esta misma PC: no puede bloquearse a sí misma."
    return None


@router.post("/{device_id}/block")
def block_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    
    if not row.get("ip"):
        raise HTTPException(status_code=400, detail="El dispositivo no tiene una dirección IP asignada actualmente.")

    # Se rechaza ANTES de guardar: la regla quedaba pendiente para siempre.
    imposible = motivo_no_bloqueable(st, row)
    if imposible:
        raise HTTPException(status_code=400, detail=imposible)

    rule = st.rule_repo.find_active("block", device_id=device_id)
    rule_id = int(rule["id"]) if rule else st.rule_repo.add("block", device_id=device_id)
    report = st.rule_enforcer.reconcile()
    audit("block_requested", device_id=device_id, ip=row["ip"], rule_id=rule_id,
          result=report.get("status"))
    if device_id not in report.get("active_device_ids", []):
        # El panel muestra detail.message: tiene que llevar el motivo de ESTE
        # equipo, que antes se quedaba en enforcement.pending sin verse.
        motivo = _pending_reasons(report).get(device_id) or report.get("message")
        raise HTTPException(status_code=503, detail={
            "message": (
                "La regla quedó guardada, pero el bloqueo no se aplicó"
                + (f": {motivo}" if motivo else ".")
            ),
            "enforcement": report,
        })
    return {"status": "active", "message": f"Internet bloqueado para {row['ip']}.",
            "rule_id": rule_id, "enforcement": report}


@router.post("/{device_id}/unblock")
def unblock_device(device_id: int, request: Request):
    st = request.app.state
    row = st.device_repo.get(device_id)
    if not row:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    
    if not row.get("ip"):
        raise HTTPException(status_code=400, detail="El dispositivo no tiene una dirección IP asignada actualmente.")

    removed = st.rule_repo.delete_for_device("block", device_id)
    report = st.rule_enforcer.reconcile()
    audit("unblock_requested", device_id=device_id, ip=row["ip"], removed=removed,
          result=report.get("status"))
    if device_id in report.get("active_device_ids", []):
        cortando = {s["rule_id"] for s in report.get("schedules", []) if s.get("currently_blocking")}
        raise HTTPException(status_code=409, detail={
            "message": "Sigue bloqueado por " + (" y por ".join(
                describir_regla(r) for r in st.rule_repo.all(active_only=True)
                if (r["rule_type"] == "block" or r["id"] in cortando)
                and (r["device_id"] == device_id
                     or (r["device_group"] and r["device_group"] == row.get("device_group"))))
                or "otra regla") + ". Páusalo o bórralo en Reglas para devolverle internet.",
            "enforcement": report,
        })
    return {"status": "restored", "message": f"Conexión restaurada para {row['ip']}.",
            "enforcement": report}


@router.post("/{device_id}/limit", status_code=501)
def limit_device(device_id: int, request: Request):
    audit("limit_requested", device_id=device_id, result="not_implemented")
    raise HTTPException(status_code=501, detail=_LIMIT_MSG)


@router.delete("/{device_id}/limit", status_code=501)
def remove_limit(device_id: int, request: Request):
    audit("limit_remove_requested", device_id=device_id, result="not_implemented")
    raise HTTPException(status_code=501, detail=_LIMIT_MSG)
