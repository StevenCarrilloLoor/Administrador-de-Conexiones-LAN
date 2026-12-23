"""Modelos Pydantic para la API (entrada/salida)."""
from __future__ import annotations

from typing import Annotated, Optional

from pydantic import BaseModel, Field

from db.repositories import SQLITE_INT_MAX, SQLITE_INT_MIN

# Identificador que SQLite puede guardar (64 bits con signo). Un valor mayor en
# el cuerpo de una peticion no es un id real: se rechaza con 422 en vez de
# llegar a la consulta y reventar con OverflowError (500).
DbId = Annotated[int, Field(ge=SQLITE_INT_MIN, le=SQLITE_INT_MAX)]


class DeviceOut(BaseModel):
    id: int
    mac: str
    ip: Optional[str] = None
    hostname: Optional[str] = None
    vendor: Optional[str] = None
    device_type: Optional[str] = None
    custom_name: Optional[str] = None
    device_group: Optional[str] = None
    notes: str = ""
    # Correccion e identidad del usuario (v7).
    custom_type: Optional[str] = None
    owner: Optional[str] = None
    trust: Optional[str] = None
    is_random_mac: bool = False
    first_seen: Optional[str] = None
    last_seen: Optional[str] = None
    is_blocked: bool = False
    bandwidth_limit_kbps: Optional[int] = None
    is_watched: bool = False
    # derivados
    online: bool = False
    display_name: str = ""
    vendor_short: Optional[str] = None
    detected_name: Optional[str] = None
    detected_manufacturer: Optional[str] = None
    detected_model: Optional[str] = None
    detected_type: Optional[str] = None
    # Tipo que se usa de verdad: el que eligio el usuario, si no el detectado.
    effective_type: Optional[str] = None
    # Identidad en lenguaje llano (v7): de donde sale el nombre, por que se cree
    # lo que se cree, y -si no se sabe- por que y que hacer.
    name_source: Optional[str] = None
    identity_summary: Optional[str] = None
    unknown_reason: Optional[str] = None
    next_step: Optional[str] = None
    identity_confidence: int = 0
    identity_confidence_by_field: dict[str, int] = Field(default_factory=dict)
    identity_evidence: list[dict] = Field(default_factory=list)
    services: list[dict] = Field(default_factory=list)
    open_ports: list[int] = Field(default_factory=list)
    last_identified: Optional[str] = None
    reachable: Optional[bool] = None
    latency_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    metric_at: Optional[str] = None
    connected_since: Optional[str] = None
    # OJO: last_disconnected, last_session_seconds y connection_count salen de
    # las sesiones que se reconstruyen. En la LISTA (GET /api/devices y el
    # WebSocket) eso es la ventana de 8 dias mas un evento de arrastre; en el
    # detalle y en la exportacion, todo el historial retenido. Solo estos dos
    # ultimos son totales.
    last_disconnected: Optional[str] = None
    current_session_seconds: Optional[int] = None
    last_session_seconds: Optional[int] = None
    connection_count: int = 0
    connections_24h: int = 0
    connections_7d: int = 0
    recently_connected: bool = False
    long_connection: bool = False
    is_new_device: bool = False
    session_source: Optional[str] = None
    presence_accuracy_seconds: int = 30
    disconnection_delay_seconds: int = 120
    # Segmento desde el que se ve el equipo. No se persiste: se deriva de las
    # interfaces físicas activas para distinguir Wi-Fi, cable y redes antiguas.
    network_key: Optional[str] = None
    network_kind: str = "historical"
    network_label: str = "Red anterior"
    network_cidr: Optional[str] = None
    network_active: bool = False
    # Por que no se sabe si esta encendido (otra red, red sin barrer, la app no
    # escanea); None si si se sabe. Con motivo, `online: false` NO es «apagado».
    presence_unknown: Optional[str] = None
    # No contesta, pero es de los que duermen y se vio hace nada: por qué no se puede decir que se fue.
    maybe_asleep: Optional[str] = None
    # La MAC pertenece a un adaptador de ESTA PC (cualquiera, no solo el activo).
    is_self: bool = False
    # «Por revisar»: visto esta semana y sin decir de quien es. La unica cuenta (security_review.por_revisar).
    needs_review: bool = False


class RelatedDeviceRefOut(BaseModel):
    id: int
    display_name: str
    mac: Optional[str] = None
    ip: Optional[str] = None
    online: bool = False
    is_random_mac: bool = False
    is_self: bool = False
    last_seen: Optional[str] = None


class RelatedGroupOut(BaseModel):
    key: str
    reason: str = ""
    confidence: int = 0
    device_ids: list[int] = Field(default_factory=list)
    devices: list[RelatedDeviceRefOut] = Field(default_factory=list)


class RelatedDevicesOut(BaseModel):
    """Grupos de 'probablemente el mismo equipo' (ver GET /api/devices/related)."""
    available: bool = False
    groups: list[RelatedGroupOut] = Field(default_factory=list)
    # Los mismos grupos con el nombre que consume el panel nuevo.
    clusters: list[RelatedGroupOut] = Field(default_factory=list)
    detail: Optional[str] = None


class ConnectionEventOut(BaseModel):
    id: int
    device_id: int
    event_type: str
    detail: Optional[str] = None
    timestamp: str


class ConnectionSessionOut(BaseModel):
    connected_at: str
    disconnected_at: Optional[str] = None
    duration_seconds: int = 0
    active: bool = False
    inferred: bool = False


class DeviceDetailOut(DeviceOut):
    history: list[ConnectionEventOut] = Field(default_factory=list)
    sessions: list[ConnectionSessionOut] = Field(default_factory=list)


class DeviceUpdateIn(BaseModel):
    custom_name: Optional[str] = Field(default=None, max_length=120)
    device_group: Optional[str] = Field(default=None, max_length=60)
    # Notas libres (ubicacion, propietario, numero de serie...). None = no tocar.
    notes: Optional[str] = Field(default=None, max_length=2000)
    # Correccion de la identidad (v7). None = no tocar; "" = quitar.
    custom_type: Optional[str] = Field(default=None, max_length=60)
    owner: Optional[str] = Field(default=None, max_length=60)
    # Confianza: 'mio'|'casa'|'visita'|'desconocido' (otro valor = sin revisar).
    trust: Optional[str] = Field(default=None, max_length=20)


class WatchIn(BaseModel):
    watched: bool = True


class BulkActionIn(BaseModel):
    """Accion aplicada a varios dispositivos de una vez."""
    action: str = Field(description="'block' | 'unblock' | 'watch' | 'unwatch' | 'group' | 'trust' | 'owner'")
    device_ids: list[DbId] = Field(min_length=1, max_length=500)
    # El valor de su accion ("" = quitar). Mismos limites que en DeviceUpdateIn.
    device_group: Optional[str] = Field(default=None, max_length=60)
    trust: Optional[str] = Field(default=None, max_length=20)
    owner: Optional[str] = Field(default=None, max_length=60)


class ForgetIn(BaseModel):
    """Equipos que olvidar; con apply=false solo se describe que pasaria."""
    device_ids: list[DbId] = Field(min_length=1, max_length=500)
    apply: bool = False


class BulkResultOut(BaseModel):
    action: str
    requested: int
    succeeded: list[int] = Field(default_factory=list)
    failed: list[dict] = Field(default_factory=list)
    # Lo que tenia cada equipo cambiado, para «Deshacer»: {device_id, <campo>: valor o
    # null}. Vacio en bloquear y desbloquear: ahi mandan las reglas, no un valor.
    previous: list[dict] = Field(default_factory=list)
    enforcement: Optional[dict] = None
    message: str = ""


class BlockIn(BaseModel):
    permanent: bool = True


class LimitIn(BaseModel):
    kbps: int = Field(gt=0, description="limite de ancho de banda en kbps")


class AlertOut(BaseModel):
    id: int
    alert_type: str
    device_id: Optional[int] = None
    message: str
    severity: str = "info"
    timestamp: str
    acknowledged: bool = False
    # Nombre visible actual del equipo (None si la alerta no tiene equipo o ya
    # no existe). Evita que la interfaz cruce cada alerta con el inventario.
    device_name: Optional[str] = None
    is_random_mac: Optional[bool] = None


class AlertGroupOut(BaseModel):
    """Alertas repetidas resumidas en una fila (GET /api/alerts?group=...)."""
    key: str
    alert_type: str
    device_id: Optional[int] = None
    device_ids: list[int] = Field(default_factory=list)
    device_name: Optional[str] = None
    severity: str = "info"
    count: int = 0
    unread: int = 0
    first_at: str
    last_at: str
    last_message: str = ""
    last_alert_id: int
    alert_ids: list[int] = Field(default_factory=list)
    random_mac: bool = False


class SeverityCountsOut(BaseModel):
    total: int = 0
    critical: int = 0
    warning: int = 0
    info: int = 0


class OverviewCountsOut(BaseModel):
    total: int = 0
    online: int = 0
    new_24h: int = 0
    watched: int = 0
    watched_offline: int = 0
    blocked: int = 0
    unidentified: int = 0
    random_mac: int = 0


class NotVisibleOut(BaseModel):
    """Equipos de los que no se sabe si estan: la app no puede ver su red ahora."""
    total: int = 0
    watched: int = 0


class OverviewNetworkOut(BaseModel):
    label: str
    kind: str
    cidr: Optional[str] = None
    gateway: Optional[str] = None
    local_ip: Optional[str] = None
    interface: Optional[str] = None
    description: Optional[str] = None


class OverviewScannerOut(BaseModel):
    auto_scan: bool = False
    interval_seconds: int = 30
    last_scan_at: Optional[str] = None
    scanning: bool = False
    online_count: int = 0
    last_error: Optional[str] = None


class AttentionItemOut(BaseModel):
    kind: str = Field(description="'watched_down' | 'new_unidentified' | 'critical_alert'")
    device_id: Optional[int] = None
    title: str
    detail: str = ""
    at: Optional[str] = None
    severity: str = "warning"
    alert_id: Optional[int] = None


class ActivityItemOut(BaseModel):
    id: int
    device_id: int
    event_type: str
    detail: Optional[str] = None
    at: str
    device_name: str
    online: bool = False
    is_self: bool = False
    # Alias con los nombres que usa el panel nuevo (mismo valor que at/device_name).
    timestamp: Optional[str] = None
    display_name: Optional[str] = None
    name: Optional[str] = None
    ip: Optional[str] = None
    # Baja deducida: la app dejo de mirar (PC apagada, dormida o en otra red).
    inferred: bool = False


class OverviewLatencyOut(BaseModel):
    """Mediana de la ultima latencia medida de cada equipo alcanzable."""
    median_ms: Optional[float] = None
    samples: int = 0
    window_minutes: int = 10


class OverviewOut(BaseModel):
    generated_at: str
    counts: OverviewCountsOut
    not_visible: NotVisibleOut = Field(default_factory=NotVisibleOut)
    looked_24h_pct: Optional[int] = None
    network: Optional[OverviewNetworkOut] = None
    networks: list[OverviewNetworkOut] = Field(default_factory=list)
    scope_line: Optional[str] = None
    elsewhere_line: Optional[str] = None
    scanner: OverviewScannerOut
    alerts_unread: SeverityCountsOut
    attention: list[AttentionItemOut] = Field(default_factory=list)
    recent_activity: list[ActivityItemOut] = Field(default_factory=list)
    # La misma lista con el nombre que consume el panel nuevo.
    activity: list[ActivityItemOut] = Field(default_factory=list)
    latency: OverviewLatencyOut = Field(default_factory=OverviewLatencyOut)
    self_device_ids: list[int] = Field(default_factory=list)


class RuleOut(BaseModel):
    id: int
    device_id: Optional[int] = None
    device_group: Optional[str] = None
    rule_type: str
    limit_kbps: Optional[int] = None
    schedule_start: Optional[str] = None
    schedule_end: Optional[str] = None
    days_of_week: Optional[str] = None
    active: bool = True
    created_at: str
    enforcement: Optional[dict] = None


class RuleEdit(BaseModel):
    """Cambios de una regla: solo se toca lo que viene."""
    active: Optional[bool] = None
    schedule_start: Optional[str] = None
    schedule_end: Optional[str] = None
    days_of_week: Optional[str] = None


class RuleIn(BaseModel):
    rule_type: str = Field(description="'block' | 'bandwidth_limit' | 'schedule'")
    device_id: Optional[DbId] = None
    # Mismo tope que el grupo de un equipo (DeviceUpdateIn): uno mas largo no
    # puede coincidir con ninguno.
    device_group: Optional[str] = Field(default=None, max_length=60)
    limit_kbps: Optional[int] = None
    schedule_start: Optional[str] = None
    schedule_end: Optional[str] = None
    days_of_week: Optional[str] = None
    active: bool = True


class ScanResult(BaseModel):
    online_count: int = 0
    new: list = Field(default_factory=list)
    reconnected: list = Field(default_factory=list)
    disconnected: list = Field(default_factory=list)
    ip_changed: list = Field(default_factory=list)
    scanned_subnets: list = Field(default_factory=list)
    timestamp: Optional[str] = None
    # Equipos cuyo registro fallo en el ciclo y redes que no se pudieron
    # observar (sus bajas no generan avisos de caida mientras dure).
    failed: int = 0
    blind_networks: list = Field(default_factory=list)
    # Estados alternativos que puede devolver scan_once (M9)
    skipped: bool = False
    reason: Optional[str] = None
    error: Optional[str] = None
