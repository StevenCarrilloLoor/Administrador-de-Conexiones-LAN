"""Servicio de escaneo periodico.

Orquesta el ciclo: descubrir -> persistir (upsert) -> calcular diferencias
(altas/bajas/cambios de IP) -> generar eventos y alertas -> aplicar reglas ->
notificar en vivo.
"""
from __future__ import annotations

import ctypes
import ipaddress
import logging
import queue
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional

from apscheduler.schedulers.background import BackgroundScheduler

from db.database import Database
from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DailyPresenceRepository,
    DeviceRepository,
    iso,
    parse_iso,
)

from .en_palabras import con_tildes, varios
from .discovery import (DiscoveredDevice, cobertura_completa, discover,
                        interrumpir_barridos, macs_con_varias_ip, macs_propias,
                        motivo_incompleto, reanudar_barridos)
from .interfaces import list_active_subnets
from .device_events import DeviceChangeRepository, IpConflicts, avisar_conflicto
from .oui import is_locally_administered, short_vendor
from .presence_daily import (
    absence_provable,
    aggregate_health,
    day_bounds,
    estimate_days,
    local_day,
    network_spec,
    shift_day,
)
from .presence_history import analyze_presence
from .watch_guard import CAIDA, WatchGuard
from .watch_guard import abiertas as incidencias_abiertas
from .watch_guard import abrir as abrir_incidencia

log = logging.getLogger("lanmanager.scanner")

BroadcastFn = Callable[[dict], None]


class _BatchDatabase:
    """Sustituto de ``Database`` que agrupa un lote en UNA transaccion.

    Los repositorios solo usan ``db.connect()``. Con la base normal cada llamada
    abre una conexion y hace su propio commit, y en Windows cerrar una conexion
    que escribio cuesta ~5 ms: el ciclo de escaneo de 96 equipos abria 97
    conexiones y tardaba ~1 s solo en persistir. Aqui todas las operaciones del
    lote comparten la conexion y cada una es un SAVEPOINT: si una falla se
    deshace solo ella (la misma atomicidad por operacion de antes) y el resto
    del lote sigue adelante. [rendimiento]
    """

    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection
        self._depth = 0

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self._depth += 1
        name = f"lote_{self._depth}"
        self._connection.execute(f"SAVEPOINT {name}")
        try:
            yield self._connection
        except BaseException:
            try:
                self._connection.execute(f"ROLLBACK TO {name}")
                self._connection.execute(f"RELEASE {name}")
            except sqlite3.Error:
                # La transaccion ya no existe (SQLite la aborto entera): el
                # error original es el que hay que propagar, no este.
                pass
            raise
        else:
            self._connection.execute(f"RELEASE {name}")
        finally:
            self._depth -= 1


@dataclass
class _Batch:
    connection: sqlite3.Connection
    devices: DeviceRepository
    events: ConnectionEventRepository
    alerts: AlertRepository
    daily: DailyPresenceRepository


@dataclass
class _Cycle:
    """Estado de UN ciclo de escaneo mientras se persiste."""
    now: datetime
    summary: dict
    # Avisos pendientes: salen DESPUES del commit (ver _do_scan).
    notifications: list = field(default_factory=list)
    # Subredes en fase de inventario inicial y altas acumuladas en cada una.
    inventory: dict = field(default_factory=dict)
    inventory_new: dict = field(default_factory=dict)
    inventory_state: dict = field(default_factory=dict)
    # Subredes cuyo inventario EMPIEZA en este ciclo (no continuan el anterior):
    # {cidr: ids de las filas que ya se conocian, pero de otra red}.
    inventory_fresh: dict = field(default_factory=dict)
    # Copias de trabajo del estado de caidas de vigilados (se aplican tras el commit).
    pending_down: dict = field(default_factory=dict)
    down_alerted: dict = field(default_factory=dict)
    suppressed_flaps: int = 0
    # Redes observadas con fiabilidad en este ciclo y redes "ciegas" (ver
    # ScannerService._observability).
    observed: list = field(default_factory=list)
    blind: dict = field(default_factory=dict)
    # Solo las LOCALES (barridas por ARP): las unicas en las que no ver a un
    # equipo prueba que no esta (ver ScannerService._absence_provable).
    observed_local: list = field(default_factory=list)
    # Las mismas con su identidad fisica: (red, MAC del gateway que contesto o
    # None). El rango solo no distingue dos redes distintas con el mismo CIDR.
    observed_ids: list = field(default_factory=list)
    networks: str = ""
    # IP con la que se vio a cada MAC en este ciclo.
    seen_ips: dict = field(default_factory=dict)
    # Presencia diaria: milisegundos contabilizables desde el ultimo ciclo
    # confirmado (0 = sin datos) y tramo de escaneo que deja abierto el ciclo.
    elapsed_ms: int = 0
    scan_run_id: Optional[int] = None
    mono: float = 0.0
    # El ciclo llega tras un hueco sin ciclos (arranque, suspension, salto de
    # reloj, ciclos saltados): de lo que paso en medio el escaner no responde.
    after_gap: bool = False
    # Sesiones cerradas en este ciclo: {mac: marca del evento 'disconnected'}, y
    # copia de trabajo de las ausencias retenidas (ver ScannerService._held).
    closed: dict = field(default_factory=dict)
    held: dict = field(default_factory=dict)
    # Bajas de este ciclo que no se pueden atribuir al equipo (ver
    # ScannerService._unattributed) y redes anotadas a los equipos vistos.
    unattributed: dict = field(default_factory=dict)
    gateway_changes: dict = field(default_factory=dict)
    # {equipo: MAC del gateway de la red donde se le vio} al empezar el ciclo, y
    # {cidr: MAC que contesta AHORA en la IP del gateway de esa subred}.
    gateways: dict = field(default_factory=dict)
    gateway_macs: dict = field(default_factory=dict)
    # Vigilados cuya ausencia se viene comprobando (ver watch_guard).
    watch_absent: Optional[dict] = None
    # {cidr: {MAC del gateway anterior: MAC del actual}} cuando el barrido prueba
    # que es la MISMA red con otro router (ver _gateway_aliases).
    gateway_aliases: dict = field(default_factory=dict)


# Una subred entra en "inventario inicial" la primera vez que se escanea y sigue
# en esa fase mientras todos sus equipos conocidos se hayan visto por primera vez
# hace menos de este plazo. Cubre los barridos iniciales incompletos: el primer
# ARP de una red recien unida rara vez contesta todo el mundo a la primera.
INVENTORY_WINDOW = timedelta(minutes=5)

# Equipos ya conocidos de una red (MAC fija, sin contar la propia PC) que deben
# contestar bajo un gateway NUEVO en el mismo barrido para dar por hecho que es
# la misma red con otro router y no otra red fisica con el mismo rango. A otra
# red solo viajan los equipos que lleva el usuario encima, casi siempre moviles
# con MAC privada (que no cuentan); tres equipos fijos de casa no viajan juntos.
ROUTER_CHANGE_EVIDENCE = 3

# Ciclos seguidos en que una red contesta pero su gateway no. El gateway es el
# "canario" de que el barrido funciono (un router que da salida a Internet
# siempre contesta ARP); si en una red concreta no lo hace nunca, tras este
# numero de ciclos se deja de exigir para no silenciar sus avisos para siempre.
CANARY_MISS_LIMIT = 10

# A un equipo visto hace menos de esto que el barrido no oiga se le pregunta uno a
# uno. Cada apagado cuesta unos 3 s de ciclo (todos a la vez): por eso no a todos
# los que se han visto alguna vez.
CONOCIDO_RECIENTE = timedelta(days=7)

# Presencia diaria: diferencia tolerada entre el reloj de pared y el monotono en
# el intervalo entre dos ciclos. Si se separan mas, hubo un ajuste de hora o una
# suspension y ese intervalo no se puede atribuir a nadie.
CLOCK_JUMP_TOLERANCE = 5.0
# Cada cuanto se resume la salud del dia (device_metrics -> device_daily).
HEALTH_ROLLUP_MINUTES = 15
# Cierre: cuanto espera stop() a que termine de GUARDARSE un ciclo que ya estaba
# escribiendo (milisegundos en la practica). Al descubrimiento no se le espera:
# puede tardar varios segundos y un cierre brusco de Windows no los concede.
STOP_COMMIT_WAIT = 3.0
_STOPPED = {"skipped": True, "reason": "servicio detenido"}


def _windows_awake_clock() -> Optional[float]:
    """Segundos que la maquina lleva DESPIERTA; la suspension no cuenta.

    En Windows `time.monotonic()` es QueryPerformanceCounter, que SIGUE contando
    mientras la PC esta suspendida: comparado con el reloj de pared no delata
    ninguna suspension. QueryUnbiasedInterruptTime si la excluye, asi que la
    diferencia entre ambos es justo el tiempo dormido. En otros sistemas el
    monotono ya no avanza al suspender y basta la comparacion con la hora de
    pared: aqui se devuelve None.
    """
    if sys.platform != "win32":
        return None
    try:
        value = ctypes.c_ulonglong(0)
        if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(value)):
            return value.value / 10_000_000          # unidades de 100 ns
    except Exception:
        log.debug("No se pudo leer el tiempo despierto de Windows", exc_info=True)
    return None


# Sustituible en las pruebas, que mueven el reloj monotono a mano.
awake_clock = _windows_awake_clock


def _etiqueta_legible(d: DiscoveredDevice) -> str:
    """Nombre del equipo para un aviso, en palabras que el dueno reconozca.

    Antes era `hostname or vendor or mac`: salian razones sociales enteras ("Hui
    Zhou Gaoshengda Technology Co.,LTD") o el texto tecnico "MAC aleatoria /
    localmente administrada" como si fuera un nombre. Ahora: el nombre de red si
    lo hay; si no, marca corta y tipo; con direccion cambiante y sin nombre, lo dice asi.
    """
    host = str(d.hostname or "").strip()
    if host:
        return host
    if d.is_random_mac:
        return "equipo con dirección cambiante (aún sin nombre)"
    marca = short_vendor(d.vendor)
    tipo = con_tildes(str(d.device_type or "").split("(")[0].split("/")[0].strip(" ·"))
    partes = [p for p in (marca, tipo) if p]
    if len(partes) == 2 and partes[0].lower() in partes[1].lower():
        partes = [partes[1]]
    if len(partes) == 2 and partes[1].lower() in partes[0].lower():
        partes = [partes[0]]
    return " · ".join(partes) or "equipo sin identificar"


class ScannerService:
    def __init__(
        self,
        db: Database,
        interval_seconds: int = 30,
        broadcast: Optional[BroadcastFn] = None,
        scan_timeout: float = 3.0,
        retention_days: int = 30,
        notifier=None,
        defense=None,
        rule_enforcer=None,
        identity_service=None,
        health_service=None,
        online_ttl: int = 90,
        metrics_retention_days: int = 7,
        health_interval: int = 60,
        routed_presence=None,
        down_grace: int = 0,
        down_rearm: int = 0,
        daily_retention_days: int = 400,
        local_tz=None,
        backup_service=None,
        wifi_name: Optional[Callable[[], Optional[str]]] = None,
    ):
        self.db = db
        self.wifi_name = wifi_name            # nombre del Wi-Fi de esta PC, si lo hay
        self.interval = max(5, int(interval_seconds))
        self.broadcast = broadcast
        self.scan_timeout = scan_timeout
        self.retention_days = max(1, int(retention_days))
        self.metrics_retention_days = max(1, int(metrics_retention_days))
        self.daily_retention_days = max(1, int(daily_retention_days))
        # Zona con la que se decide a que DIA pertenece un instante. None = la de
        # la PC; se puede fijar para probar sin depender de la maquina.
        self.local_tz = local_tz
        self.health_interval = max(15, int(health_interval))
        self.routed_presence = routed_presence
        self.notifier = notifier
        self.defense = defense
        self.rule_enforcer = rule_enforcer
        self.identity_service = identity_service
        self.health_service = health_service
        # Copia diaria de la base (db/backup.py); None = sin copias.
        self.backup_service = backup_service
        self.online_ttl = max(0, int(online_ttl))
        # Histeresis de "equipo vigilado caido" (ver _process_down_alerts). Con 0
        # se avisa en cuanto se confirma la baja, como antes; la aplicacion usa
        # scan.down_grace y scan.down_rearm de config.ini.
        self.down_grace = max(0, int(down_grace))
        self.down_rearm = max(0, int(down_rearm))

        self.devices = DeviceRepository(db)
        self.events = ConnectionEventRepository(db)
        self.alerts = AlertRepository(db)
        self.daily = DailyPresenceRepository(db)

        # Presencia diaria (ver _record_daily). Marcas del ultimo ciclo cuya
        # presencia quedo CONFIRMADA en la base: reloj monotono para medir el
        # intervalo y hora de pared para detectar saltos. None = aun ninguno.
        self._daily_mono: Optional[float] = None
        self._daily_wall: Optional[datetime] = None
        self._daily_awake: Optional[float] = None
        self._scan_run_id: Optional[int] = None
        # Las mismas marcas del ultimo ciclo GUARDADO, se contabilizara o no su
        # presencia diaria: dicen si el ciclo siguiente llega tras un hueco.
        self._cycle_mono: Optional[float] = None
        self._cycle_wall: Optional[datetime] = None
        # {rango: MAC del gateway que contesto} de las redes locales observadas
        # en el ultimo ciclo guardado. La API lo usa para no dar por "de la red
        # actual" a un equipo de otra red fisica con el mismo rango.
        self._current_gateways: dict[str, str] = {}
        self._cycle_awake: Optional[float] = None
        # {equipo: MAC del gateway de la red donde se le vio}; None = sin cargar.
        self._device_gateways: Optional[dict[int, str]] = None
        # MAC cuya sesion se cerro sin poder atribuirlo al equipo: su red dejo de
        # observarse, o la baja se decidio en el primer barrido tras un hueco.
        # Cuando reaparecen, esa "reconexion" la provoco la PC y no se cuenta en
        # `connections`. Valor: limite en reloj monotono (None = hasta que se vea).
        self._unattributed: dict[str, Optional[float]] = {}
        # Ausencias RETENIDAS de equipos recien dados de baja (ver _record_daily):
        # {mac: {"closed_at": marca de la baja, "days": {dia: ms ausente sin
        # escribir todavia}}}. Si el equipo vuelve dentro de la ventana de fusion
        # de las sesiones, ese tiempo era un silencio breve y se escribe como en
        # linea; si la supera, como ausencia. Solo vive en memoria: lo que se
        # pierda al cerrar queda sin datos.
        self._held: dict[str, dict] = {}
        # Copia en memoria de las marcas guardadas en settings (ver _daily_status).
        self._daily_since: Optional[str] = None
        self._daily_backfilled = 0
        self._last_health_rollup: Optional[str] = None
        self._health_rollup_lock = threading.Lock()
        self._health_caught_up = False

        # Trabajos periodicos de otros servicios: (nombre, funcion, cada cuantos
        # segundos, segundos hasta la primera). Se anaden antes de start().
        self.extra_jobs: list[tuple[str, Callable[[], object], int, int]] = []

        self._online_macs: set[str] = set()
        self._baseline_loaded = False
        self._reconciliation: dict = {}
        # Alerta resumen del inventario inicial de cada subred: {cidr: (id, total, privadas)}.
        self._inventory_alerts: dict[str, tuple[int, int, int]] = {}
        # Inventario en curso de cada subred: {cidr: (cuando empezo, MAC del
        # gateway o None, ids de las filas que ya se conocian de OTRA red)}.
        # Ver _inventory_networks.
        self._inventory_started: dict[str, tuple[datetime, Optional[str], frozenset]] = {}
        # Bajas de vigilados confirmadas que aun estan dentro del periodo de gracia.
        self._pending_down: dict[str, dict] = {}
        # Vigilados por estado, IP repetidas y ultimo barrido {mac: ip} guardado.
        self._watch = WatchGuard(grace=self.down_grace, rearm=self.down_rearm, local_tz=local_tz)
        self._ip_conflicts = IpConflicts()
        self._last_seen_ips: dict[str, str] = {}
        # Vigilados con alerta ya emitida: mac -> desde cuando se le vuelve a ver
        # (None mientras siga fuera). Sirve para no repetir el aviso si parpadea.
        self._down_alerted: dict[str, Optional[datetime]] = {}
        self._suppressed_flaps = 0
        # Observabilidad por red (ver _observability).
        self._known_networks: dict[str, ipaddress.IPv4Network] = {}
        self._canary_misses: dict[str, int] = {}
        self._blind: dict[str, dict] = {}
        self._notify_queue: Optional[queue.Queue] = None
        self._identity_pending: set[int] = set()
        # Ultima observacion de cada equipo en linea segun el reloj monotono.
        self._seen_monotonic: dict[str, float] = {}
        self._stopping = False
        self._lock = threading.Lock()
        # Cierre ordenado (ver stop). `_commit_lock` cubre la fase en que un
        # ciclo escribe en la base y avanza el estado en memoria: stop() lo toma
        # para saber que ya no hay ningun ciclo guardando. `_enforce_lock` cubre
        # cada reconciliacion de reglas pedida por el escaner, para que la
        # restauracion del cierre sea siempre la ultima palabra.
        self._commit_lock = threading.RLock()
        self._enforce_lock = threading.RLock()
        self._scheduler: Optional[BackgroundScheduler] = None
        self._last_scan_at: Optional[datetime] = None
        self._last_error: Optional[str] = None
        self._scanning = False
        # Gateways que ya dispararon una alerta en el episodio actual. Evita una
        # alerta idéntica cada dos minutos mientras la tabla ARP siga alterada.
        self._spoofed_gateways: set[str] = set()

    # -- ciclo de vida -------------------------------------------------------
    def start(self, *, scan_enabled: bool = True) -> None:
        if self._scheduler is not None:
            return
        self._stopping = False
        reanudar_barridos()
        self._start_notify_worker()
        self._load_online_baseline()
        if self.routed_presence is not None:
            # Debe ocurrir antes del primer escaneo inmediato: las sondas TCP
            # necesitan que Windows conozca el siguiente salto de la red remota.
            self.routed_presence.start()
        self._scheduler = BackgroundScheduler(daemon=True)
        if scan_enabled:
            self._scheduler.add_job(
                self.scan_once, "interval", seconds=self.interval,
                id="periodic_scan", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc),
            )
        # Cada 6 h en vez de 24: las metricas de salud entran a razon de una fila
        # por equipo y por minuto, asi que esperar un dia entero dejaba crecer la
        # base mucho mas de lo necesario entre purgas. [retencion]
        self._scheduler.add_job(
            self.prune_now, "interval", hours=6,
            id="retention_prune", max_instances=1, coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        if self.defense is not None:
            self._scheduler.add_job(
                self.defense_check, "interval", minutes=2,
                id="defense_check", max_instances=1, coalesce=True,
            )
        if self.rule_enforcer is not None:
            self._scheduler.add_job(
                self.enforce_rules, "interval", seconds=5,
                id="rule_enforcement", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc),
            )
        # Salud e identificacion SONDEAN la red (ping, TCP, mDNS, SSDP, HTTP...).
        # Con el escaneo automatico desactivado nadie espera trafico periodico de
        # la app; ademas, sin escaneo la lista de presentes no se actualiza y se
        # sondearia una foto vieja. Siguen disponibles a demanda desde el panel.
        if self.health_service is not None and scan_enabled:
            self._scheduler.add_job(
                self.refresh_health, "interval", seconds=self.health_interval,
                id="device_health", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=4),
            )
            # Resumen diario de esas mismas muestras: mismo criterio que la
            # salud (sin escaneo automatico no entran muestras que resumir). La
            # primera pasada recupera los dias pendientes desde el ultimo
            # resumen; el resto solo repasa hoy y ayer. La purga lo ejecuta
            # tambien por su cuenta antes de borrar (ver prune_now).
            self._scheduler.add_job(
                self.rollup_health, "interval", minutes=HEALTH_ROLLUP_MINUTES,
                id="daily_health_rollup", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=20),
            )
        # La copia de seguridad no toca la red: corre aunque no se escanee. Se
        # mira cada 30 min si falta la de hoy (la PC pudo estar apagada a la
        # hora en que tocaba), y la primera vez poco despues de arrancar.
        if self.backup_service is not None and self.backup_service.enabled:
            self._scheduler.add_job(
                self.backup_if_due, "interval", minutes=30,
                id="daily_backup", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
        if self.identity_service is not None and scan_enabled:
            self._scheduler.add_job(
                self.identify_devices, "interval", minutes=15,
                id="device_identity", max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=8),
            )
        for nombre, tarea, segundos, primera in self.extra_jobs:
            self._scheduler.add_job(
                self._tarea_externa, "interval", seconds=segundos, args=(nombre, tarea),
                id=nombre, max_instances=1, coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=primera),
            )
        self._scheduler.start()
        log.info(
            "ScannerService iniciado (escaneo_automatico=%s, intervalo=%ss, retencion=%sd)",
            scan_enabled, self.interval, self.retention_days,
        )

    def _tarea_externa(self, nombre: str, tarea: Callable[[], object]) -> None:
        """Trabajo periodico de otro servicio en este planificador (ver extra_jobs)."""
        if self._stopping:
            return
        try:
            tarea()
        except Exception:
            log.exception("Fallo la tarea periodica %s", nombre)

    def forget_devices(self, device_ids) -> list[dict]:
        """Borra equipos DESCONECTADOS del inventario. Devuelve las filas borradas.

        Va con el candado del guardado de los ciclos (y el del resumen de salud),
        asi que nunca borra en mitad de un guardado. Un ciclo que leyo la lista
        de equipos antes del borrado no escribe nada del olvidado: sus
        escrituras por equipo ya pasan por `INSERT ... SELECT FROM devices` y la
        baja sale de la memoria que se limpia aqui (sesion, bajas pendientes,
        ausencias retenidas). Dentro del candado se comprueba otra vez que cada
        equipo sigue desconectado: pudo volver mientras el usuario confirmaba.
        """
        limite = datetime.now(timezone.utc) - timedelta(seconds=self.online_ttl)
        with self._commit_lock, self._health_rollup_lock:
            filas = []
            for device_id in dict.fromkeys(int(i) for i in device_ids):
                row = self.devices.get(device_id)
                visto = parse_iso(row.get("last_seen")) if row else None
                if row is None or (visto is not None and visto > limite):
                    continue
                filas.append(row)
            borrados = set(self.devices.delete_many([row["id"] for row in filas]))
            filas = [row for row in filas if int(row["id"]) in borrados]
            for row in filas:
                mac = str(row.get("mac") or "")
                for memoria in (self._held, self._pending_down, self._down_alerted,
                                self._unattributed, self._seen_monotonic):
                    memoria.pop(mac, None)
                self._online_macs.discard(mac)
            with self._lock:
                self._identity_pending.difference_update(borrados)
        if filas:
            log.info("Olvidados %d equipo(s) del inventario", len(filas))
        return filas

    def backup_if_due(self) -> Optional[dict]:
        """Copia de seguridad diaria (ver db/backup.py). Nunca rompe el planificador."""
        if self._stopping or self.backup_service is None:
            return None
        try:
            return self.backup_service.run_if_due()
        except Exception:
            log.exception("Fallo la copia de seguridad diaria de la base")
            return None

    def prune_now(self) -> dict:
        if self._stopping:
            return dict(_STOPPED)
        # La salud del dia se resume SIEMPRE antes de purgar: una muestra
        # borrada de device_metrics ya no se puede agregar. Si el resumen falla
        # queda registrado y la purga sigue (la base no puede crecer sin techo).
        self.rollup_health()
        try:
            ev = self.events.prune_older_than(self.retention_days)
            al = self.alerts.prune_older_than(self.retention_days)
            al += self.alerts.prune_excess()
            metrics = (
                self.health_service.metrics.prune_older_than(self.metrics_retention_days)
                if self.health_service else 0
            )
            # La presencia diaria tiene su propia retencion (por defecto 400 dias:
            # una fila por equipo y dia ocupa muy poco); los tramos de escaneo
            # solo sirven a la linea de tiempo, que no pasa de 30 dias.
            now = datetime.now(timezone.utc)
            daily = self.daily.prune_days_before(
                shift_day(local_day(now, self.local_tz), -self.daily_retention_days))
            runs = self.daily.prune_runs_before(now - timedelta(days=self.retention_days))
            DeviceChangeRepository(self.db).prune_older_than(self.daily_retention_days)
            with self.db.connect() as c:
                c.execute("DELETE FROM watch_incidents WHERE ended_at < ?",
                          (iso(now - timedelta(days=self.daily_retention_days)),))
            # VACUUM reescribe la base entera con un bloqueo exclusivo: solo vale la
            # pena cuando hay espacio real que recuperar, no tras borrar unas filas.
            compacted = self.db.maybe_vacuum() if (ev or al or metrics) else False
            log.info(
                "Retencion: %d eventos, %d alertas, %d metricas, %d filas de presencia "
                "diaria y %d tramos de escaneo purgados (compactado=%s)",
                ev, al, metrics, daily, runs, compacted,
            )
            return {"events_pruned": ev, "alerts_pruned": al,
                    "metrics_pruned": metrics, "daily_pruned": daily,
                    "runs_pruned": runs, "compacted": compacted}
        except Exception as exc:
            log.exception("Fallo en la purga de retencion: %s", exc)
            return {"error": str(exc)}

    def rollup_health(self) -> dict:
        """Resume `device_metrics` por dia local en `device_daily`. Idempotente.

        La primera pasada de cada proceso recupera lo pendiente: desde el ultimo
        dia que ya tiene muestras resumidas hasta hoy, sin retroceder mas alla de
        la metrica mas antigua que conserva la retencion. Despues solo repasa hoy
        y ayer (ayer, por las muestras que entraron tras el ultimo resumen del
        dia).

        Cada dia se lee por su rango UTC con el indice por fecha
        (`idx_metrics_time`) y FUERA de cualquier transaccion de escritura:
        agrupar la tabla entera con `date(timestamp, 'localtime')` costaba 3,5 s
        reteniendo el bloqueo de escritura. Aqui la escritura es un unico
        `executemany` con las filas ya calculadas.
        """
        if self._stopping:
            return dict(_STOPPED)
        with self._health_rollup_lock:
            try:
                now = datetime.now(timezone.utc)
                today = local_day(now, self.local_tz)
                first = shift_day(today, -1)
                # Desde el dia del ultimo resumen correcto: si el proceso paso
                # varios dias sin resumir (PC suspendida de viernes a lunes con
                # la app abierta), las muestras que entraron entre aquel resumen
                # y la suspension siguen en device_metrics y hay que releer ese
                # dia. En regimen coincide con hoy o ayer y no cuesta nada.
                previous = parse_iso(self._last_health_rollup)
                if previous is not None:
                    first = min(first, local_day(previous, self.local_tz))
                if not self._health_caught_up:
                    first = min(first, self._health_pending_since() or first)
                # Tope defensivo: una marca absurda (un reloj puesto en el 2000)
                # no puede convertir la puesta al dia en miles de consultas.
                first = max(first, shift_day(today, -366))
                payload: list[tuple] = []
                day = first
                while day <= today:
                    start, end = day_bounds(day, self.local_tz)
                    with self.db.connect() as c:
                        totals = aggregate_health(c.execute(
                            "SELECT device_id, source, reachable, latency_ms"
                            "  FROM device_metrics INDEXED BY idx_metrics_time"
                            " WHERE timestamp >= ? AND timestamp < ?",
                            (iso(start), iso(end)),
                        ))
                    payload.extend((day, *values, device_id)
                                   for device_id, values in totals.items())
                    day = shift_day(day, 1)
                self.daily.upsert_health(payload, rolled_at=now)
                self._health_caught_up = True
                self._last_health_rollup = now.isoformat()
                return {"days": [first, today], "rows": len(payload)}
            except Exception as exc:
                log.exception("Fallo el resumen diario de salud: %s", exc)
                return {"error": str(exc)}

    def _health_pending_since(self) -> Optional[str]:
        """Primer dia que falta por resumir, o None si no hay metricas."""
        with self.db.connect() as c:
            oldest = c.execute("SELECT MIN(timestamp) FROM device_metrics").fetchone()[0]
        oldest_at = parse_iso(oldest)
        if oldest_at is None:
            return None
        oldest_day = local_day(oldest_at, self.local_tz)
        return max(self.daily.last_health_day() or oldest_day, oldest_day)

    @contextmanager
    def _batch(self) -> Iterator[_Batch]:
        """Repositorios que escriben todos en una sola transaccion.

        ``BEGIN IMMEDIATE`` toma el bloqueo de escritura al empezar: un lote que
        empieza leyendo y luego escribe podria recibir SQLITE_BUSY sin esperar
        (el busy_timeout no aplica al promocionar una lectura en WAL). El
        bloqueo dura lo que tarda el lote en memoria (milisegundos): la red ya
        se consulto antes de abrirlo.
        """
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            batch_db = _BatchDatabase(connection)
            yield _Batch(
                connection=connection,
                devices=DeviceRepository(batch_db),
                events=ConnectionEventRepository(batch_db),
                alerts=AlertRepository(batch_db),
                daily=DailyPresenceRepository(batch_db),
            )

    # -- notificaciones -------------------------------------------------------
    # Cada backend (Telegram, ntfy, SMTP) es una llamada de red sincrona con 10-15
    # s de espera maxima. Antes se enviaban DENTRO del ciclo, una por equipo: sin
    # Internet, diez altas nuevas podian bloquear el escaneo varios minutos, y
    # mientras tanto el planificador se salta los ciclos (el registro real tiene
    # 80 ejecuciones de scan_once saltadas por seguir la anterior en curso).
    # Mientras el servicio esta en marcha los avisos salen por un hilo propio con
    # cola acotada; sin start() (CLI, pruebas) se envian en linea, como antes.
    NOTIFY_QUEUE_LIMIT = 50
    _PLURAL_TITLES = {
        "Dispositivo nuevo en la red": "{n} dispositivos nuevos en la red",
        "Equipo vigilado caido": "{n} equipos vigilados caidos",
    }

    def _deliver(self, title: str, message: str) -> None:
        try:
            self.notifier.notify(title, message)
        except Exception:
            log.exception("Fallo al enviar notificacion")

    def _notify(self, title: str, message: str) -> None:
        # Tras stop() ya no hay hilo de avisos: enviar aqui seria hacerlo en
        # linea, 10-15 s por canal, justo mientras la aplicacion se cierra.
        if self.notifier is None or self._stopping:
            return
        pending = self._notify_queue
        if pending is None:
            self._deliver(title, message)
            return
        try:
            pending.put_nowait((title, message))
        except queue.Full:
            log.warning("Cola de notificaciones llena: se descarta el aviso %r", title)

    def queue_notification(self, title: str, message: str) -> None:
        """Aviso de otro servicio por la misma cola (no bloquea a quien avisa)."""
        self._notify(title, message)

    def _notify_grouped(self, notifications: list[tuple[str, str]]) -> None:
        """Un aviso por TIPO y ciclo: cinco altas a la vez son una notificacion."""
        grouped: dict[str, list[str]] = {}
        for title, message in notifications:
            grouped.setdefault(title, []).append(message)
        for title, messages in grouped.items():
            if len(messages) == 1:
                self._notify(title, messages[0])
                continue
            plural = self._PLURAL_TITLES.get(title, title + " ({n})").format(n=len(messages))
            shown = messages[:20]
            extra = len(messages) - len(shown)
            self._notify(plural, "\n".join(shown) + (f"\n... y {extra} mas." if extra else ""))

    def _notify_worker(self, pending: "queue.Queue") -> None:
        while True:
            item = pending.get()
            if item is None:
                return
            self._deliver(*item)

    def _start_notify_worker(self) -> None:
        if self.notifier is None or self._notify_queue is not None:
            return
        pending: queue.Queue = queue.Queue(maxsize=self.NOTIFY_QUEUE_LIMIT)
        worker = threading.Thread(target=self._notify_worker, args=(pending,),
                                  name="lanmanager-avisos", daemon=True)
        self._notify_queue = pending
        worker.start()

    def _stop_notify_worker(self) -> None:
        pending, self._notify_queue = self._notify_queue, None
        if pending is not None:
            try:
                # Los avisos ya encolados salen antes que la marca de fin.
                pending.put_nowait(None)
            except queue.Full:
                pass        # hilo daemon: termina con el proceso

    def defense_check(self) -> dict:
        if self.defense is None or self._stopping:
            return {}
        try:
            gateways = list(dict.fromkeys(
                str(subnet.gateway)
                for subnet in list_active_subnets()
                if subnet.gateway
            ))
            if not gateways:
                return {}
            results = []
            for gateway in gateways:
                result = self.defense.check(gateway)
                if result.get("spoofed") and gateway not in self._spoofed_gateways:
                    result = self._juzgar_router(gateway, result)
                elif not result.get("spoofed"):
                    self._anotar_vecinos(gateway, result)
                results.append(result)
                if self._stopping:
                    # La lectura coincidio con el cierre: no se escribe ni se
                    # avisa con la aplicacion ya detenida.
                    continue
                if result.get("spoofed") and gateway not in self._spoofed_gateways:
                    msg = (
                        f"Posible ARP spoofing del gateway {gateway}: la MAC cambio "
                        f"de {result.get('baseline')} a {result.get('current')}."
                        f"{result.get('evidence', '')}"
                    )
                    self.alerts.add("arp_spoof_detected", msg, severity="critical")
                    self._notify("ALERTA de seguridad", msg)
                    log.warning(msg)
                    self._spoofed_gateways.add(gateway)
                elif not result.get("spoofed"):
                    self._spoofed_gateways.discard(gateway)
            # Conserva los campos históricos para clientes que esperaban un solo
            # gateway y añade el detalle completo para equipos con cable + Wi-Fi.
            response = dict(results[0])
            response["spoofed"] = any(item.get("spoofed") for item in results)
            response["gateways"] = results
            return response
        except Exception as exc:
            log.exception("Fallo en defense_check: %s", exc)
            return {"error": str(exc)}

    def _vecinos(self, gateway: str) -> tuple[Optional[str], dict[str, str]]:
        """Lo que vio el ULTIMO barrido en la red de ese router: (MAC que contesto
        como router, {mac: ip} del resto sin contar esta PC)."""
        red = next((r for r in self._current_gateways
                    if ipaddress.ip_address(gateway) in ipaddress.ip_network(r)), None)
        if red is None:
            return None, {}
        propias, rango = self._propias(), ipaddress.ip_network(red)
        return self._current_gateways[red], {
            str(mac).upper(): ip for mac, ip in self._last_seen_ips.items()
            if ip != gateway and str(mac).upper() not in propias
            and ipaddress.ip_address(ip) in rango}

    def _anotar_vecinos(self, gateway: str, result: dict) -> None:
        """Aprende que equipos fijos viven detras de este router: es lo que luego
        distingue «cambie de red» de «alguien se hace pasar por el router»."""
        recordar = getattr(self.defense, "remember_members", None)
        router, vecinos = self._vecinos(gateway) if recordar else (None, {})
        if router and router == str(result.get("baseline") or "").upper():
            recordar(router, [m for m in vecinos if not is_locally_administered(m)])
            self.defense.remember_name(router, self._nombre_wifi())

    def _nombre_wifi(self) -> Optional[str]:
        try:
            return self.wifi_name() if self.wifi_name else None
        except Exception:
            log.debug("No se pudo leer el nombre del Wi-Fi", exc_info=True)
            return None

    def _juzgar_router(self, gateway: str, result: dict) -> dict:
        """Contrasta el cambio de MAC del router con lo que se ve en la red."""
        miembros = getattr(self.defense, "members", None)
        if miembros is None:
            return result
        if self._cycle_mono is not None and self._scheduler is not None \
                and time.monotonic() - self._cycle_mono > 100:
            self.scan_once()               # la evidencia tiene que ser de ahora
        antes = str(result.get("baseline") or "").upper()
        ahora = str(result.get("current") or "").upper()
        router, vecinos = self._vecinos(gateway)
        conocidos = set(miembros(antes))
        # El Wi-Fi al que esta conectada la PC no lo puede cambiar quien ataca la red.
        wifi_antes, wifi = self.defense.network_name(antes), self._nombre_wifi()
        # Con dos redes a la vez no se sabe a cual pertenece ese Wi-Fi: no cuenta.
        comparable = bool(wifi_antes and wifi) and len(self._current_gateways) == 1
        otro_wifi, mismo_wifi = comparable and wifi != wifi_antes, comparable and wifi == wifi_antes
        hacer = " No entres al banco ni escribas contraseñas en esta red hasta aclararlo."
        if ahora in vecinos:
            fila = self.devices.get_by_mac(ahora) or {}
            nombre = fila.get("custom_name") or fila.get("hostname") or ahora
            return {**result, "verdict": "equipo", "evidence":
                    f" Quien contesta ahora como router es '{nombre}' ({vecinos[ahora]}), un equipo de tu red."
                    + hacer}
        if router == antes:
            return {**result, "verdict": "router_sigue", "evidence":
                    " El router de siempre sigue contestando, así que otro equipo se hace pasar por él."
                    + hacer}
        if router == ahora and not conocidos & set(vecinos) and (
                otro_wifi or (not mismo_wifi and len(conocidos) >= 2 and vecinos)):
            # Otro Wi-Fi, o ninguno de los equipos fijos de aquella red: es OTRA
            # red con el mismo rango (la casa de un amigo, el trabajo), no un ataque.
            self.defense.accept_network(gateway, ahora)
            log.info("Otra red con el mismo rango: el router %s ahora es %s", gateway, ahora)
            self.alerts.add("network_changed", (
                f"Esta PC pasó a otra red{f' («{wifi}»)' if wifi else ''} que usa las mismas direcciones "
                f"que la anterior: el router {gateway} es otro ({ahora})."), severity="info")
            return {**result, "spoofed": False, "verdict": "otra_red", "baseline": ahora,
                    "detail": "Esta PC está en otra red con el mismo rango de direcciones."}
        return {**result, "verdict": "sin_aclarar", "evidence":
                " Si acabas de cambiar de router es normal: dilo en Ajustes, en la defensa del router. Si no,"
                " no entres al banco ni escribas contraseñas en esta red hasta aclararlo."}

    def presence_gaps(self) -> Optional[dict]:
        """De que NO puede responder la app ahora: {"stale": motivo o None,
        "blind": {cidr: motivo}}. None si el escaner no se ha puesto en marcha.

        Sin esto, un equipo que la app no podia ver salia «sin conexion» igual que
        uno apagado: «no lo se» y «no» no son lo mismo.
        """
        if self._scheduler is None:
            return None
        ciegas = {cidr: str(item.get("reason") or "") for cidr, item in list(self._blind.items())}
        ultimo = self._last_scan_at
        motivo = None
        if ultimo is None:
            motivo = "la app aún no ha terminado el primer escaneo"
        elif (datetime.now(timezone.utc) - ultimo).total_seconds() > self.online_ttl + 2 * self.interval:
            motivo = f"la app no escanea la red desde las {ultimo.astimezone(self.local_tz):%H:%M}"
        return {"stale": motivo, "blind": ciegas}

    @property
    def current_gateways(self) -> dict[str, str]:
        """{rango: MAC del gateway} de las redes locales vistas en el ultimo ciclo.

        Vacio hasta el primer ciclo guardado o si ninguna red local tiene un
        gateway identificado; quien lo use debe caer entonces al criterio del
        rango.
        """
        return dict(self._current_gateways)

    def stop(self) -> None:
        """Detiene el servicio y deja la red como estaba. Tras volver, ningun
        ciclo de escaneo escribe en la base ni vuelve a aplicar reglas.

        El planificador se apaga sin esperar (`wait=False`), asi que un ciclo
        puede estar EN VUELO: en el registro real, un escaneo completo se
        guardo 4 s despues de "Servidor detenido" y, de haber tenido reglas
        activas, habria vuelto a cortar el ARP que este cierre acababa de
        restaurar. Para que no pase:

        * `_stopping` se levanta lo primero y lo consultan todos los trabajos.
          Un ciclo que sale del descubrimiento con el servicio detenido se
          descarta entero: ni persiste, ni reconcilia reglas, ni programa la
          identificacion, ni notifica (ver _do_scan y scan_once).
        * La restauracion (cortes ARP y rutas) va ANTES de cualquier espera: en
          un cierre brusco Windows concede unos 5 s y lo que no puede quedar a
          medias es eso. El control se detiene con `shutdown()` si el
          reconciliador lo ofrece (deja de cortar para siempre en este
          proceso) y, si no, con `stop_all()`.
        * NO se espera al descubrimiento en vuelo: son segundos de red (barrido
          ARP, DNS inverso, sondas enrutadas) y el lanzador solo da 4-12 s al
          cierre antes de forzar la restauracion de emergencia. Solo se espera,
          acotado a STOP_COMMIT_WAIT, a que termine de GUARDARSE un ciclo que
          ya estaba escribiendo (milisegundos): asi, cuando el llamador cierra
          la base, no queda ninguna escritura del escaneo en curso.

        Los trabajos de salud e identificacion reciben la orden de parar: lo
        que no habia empezado se cancela y lo que estaba sondeando termina sin
        guardar nada (una escritura ya empezada se completa entera).
        """
        self._stopping = True
        # Un barrido SendARP en curso deja de preguntar: sus hilos son daemon y
        # el cierre no los espera.
        interrumpir_barridos()
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        # Salud e identidad: lo que no ha empezado no empieza y lo que esta en
        # curso no guarda nada mas (ver sus metodos stop).
        for servicio in (self.health_service, self.identity_service):
            parar = getattr(servicio, "stop", None)
            if callable(parar):
                try:
                    parar()
                except Exception:
                    log.debug("No se pudo detener %r", servicio, exc_info=True)
        self._stop_notify_worker()
        if self.rule_enforcer is not None:
            # Con el candado, una reconciliacion ya empezada termina antes y
            # ninguna otra del escaner empieza despues (ver enforce_rules).
            with self._enforce_lock:
                getattr(self.rule_enforcer, "shutdown", self.rule_enforcer.stop_all)()
        if self.routed_presence is not None:
            self.routed_presence.stop()
        if self._commit_lock.acquire(timeout=STOP_COMMIT_WAIT):
            self._commit_lock.release()
        else:
            log.warning(
                "Un ciclo de escaneo seguia guardando tras %.0f s de espera; el "
                "cierre continua sin el", STOP_COMMIT_WAIT,
            )
        log.info("ScannerService detenido")

    def enforce_rules(self) -> dict:
        if self.rule_enforcer is None:
            return {}
        with self._enforce_lock:
            if self._stopping:
                # stop() ya restauro (o esta a punto): reconciliar ahora
                # volveria a cortar con la aplicacion cerrandose.
                return {}
            try:
                return self.rule_enforcer.reconcile()
            except Exception as exc:
                log.exception("Fallo al reconciliar reglas de control: %s", exc)
                return {"status": "error", "message": str(exc)}

    def refresh_health(self) -> dict:
        if self.health_service is None or self._stopping:
            return {}
        return self.health_service.refresh()

    def identify_devices(self, device_ids=None) -> dict:
        if self.identity_service is None or self._stopping:
            return {}
        return self.identity_service.refresh(device_ids)

    @property
    def status(self) -> dict:
        result = {
            "interval_seconds": self.interval,
            "last_scan_at": self._last_scan_at.isoformat() if self._last_scan_at else None,
            "online_count": len(self._online_macs),
            "last_error": self._last_error,
            "scanning": self._scanning,
            "startup_reconciliation": dict(self._reconciliation),
            "down_alerts": self._down_status(),
            "blind_networks": [dict(item) for item in list(self._blind.values())],
            "presence_daily": self._daily_status(),
        }
        if self.routed_presence is not None:
            result["routed_presence"] = self.routed_presence.status
        return result

    # -- escaneo -------------------------------------------------------------
    def scan_once(self) -> dict:
        with self._lock:
            if self._stopping:
                return {"skipped": True, "reason": "servicio detenido"}
            if self._scanning:
                return {"skipped": True, "reason": "escaneo en curso"}
            self._scanning = True
        try:
            scan_result = self._do_scan()
            if scan_result is None:
                return dict(_STOPPED)
            if self._stopping:
                # Guardado justo antes del cierre: ni se reconcilian reglas (el
                # cierre ya restauro la red) ni se programa la identificacion.
                return scan_result
            # Reaplica inmediatamente si el objetivo obtuvo una IP nueva.
            self.enforce_rules()
            changed = [item["id"] for key in ("new", "reconnected", "ip_changed")
                       for item in scan_result.get(key, []) if item.get("id") is not None]
            if changed and self.identity_service is not None:
                self._schedule_identity(changed)
            return scan_result
        except Exception as exc:
            if self._stopping:
                # Un ciclo que coincide con el cierre (p. ej. "cannot schedule new
                # futures after interpreter shutdown") no es un fallo del escaneo.
                log.info("Escaneo interrumpido por el cierre de la aplicacion: %s", exc)
                return {"skipped": True, "reason": "servicio detenido"}
            self._last_error = str(exc)
            log.exception("Fallo en scan_once: %s", exc)
            return {"error": str(exc)}
        finally:
            self._scanning = False

    def _schedule_identity(self, device_ids: list[int]) -> None:
        """Identifica cuanto antes los equipos que acaban de aparecer o cambiar.

        El trabajo se reprograma con el mismo id en cada ciclo; antes eso
        REEMPLAZABA la lista de un trabajo aun pendiente y esos equipos se
        quedaban sin identificar hasta la ronda de 15 minutos. Ahora los ids se
        acumulan y el trabajo los consume todos.
        """
        with self._lock:
            self._identity_pending.update(int(item) for item in device_ids)
        scheduler = self._scheduler          # stop() puede anularlo en paralelo
        if scheduler is None:
            return
        try:
            scheduler.add_job(
                self._identify_pending, "date",
                run_date=datetime.now(timezone.utc) + timedelta(seconds=1),
                id="identity_after_scan", replace_existing=True, max_instances=1,
            )
        except Exception:
            log.debug("No se pudo programar la identificacion tras el escaneo",
                      exc_info=True)

    def _identify_pending(self) -> dict:
        with self._lock:
            pending = sorted(self._identity_pending)
            self._identity_pending.clear()
        return self.identify_devices(pending) if pending else {}

    def _do_scan(self) -> Optional[dict]:
        """Un ciclo: descubrir, guardar y avisar. None si el servicio se detuvo
        mientras se descubria (el ciclo se descarta sin guardar nada)."""
        subnets = list_active_subnets()
        known_rows = self.devices.all()
        # Si hay que preguntar IP a IP (Npcap ciego), los equipos ya conocidos
        # van justo despues del router: en una red grande, a ellos se les
        # pregunta siempre dentro del plazo.
        discovered: list[DiscoveredDevice] = discover(
            subnets=subnets, timeout=self.scan_timeout,
            prioridad=[row["ip"] for row in known_rows if row.get("ip")],
            conocidos=self._conocidos_recientes(known_rows),
        )
        local_ips = self._ips_que_contestaron(subnets, discovered)
        routed_ok = True
        if self.routed_presence is not None:
            # Una red enrutada no publica las MAC de sus clientes en la WAN.
            # Solo refrescamos filas cuya MAC ya se obtuvo en un escaneo local
            # anterior y preferimos siempre una observacion ARP local real.
            local_macs = {item.mac for item in discovered}
            try:
                seguir = getattr(self.routed_presence, "follow_network", None)
                if seguir is not None:
                    seguir(subnets)
                routed = self.routed_presence.probe_known(known_rows)
            except Exception:
                # Fallo PARCIAL: lo observado en la LAN local sigue valiendo. Las
                # redes enrutadas quedan como no observadas en este ciclo.
                routed_ok, routed = False, []
                log.exception("Fallo la comprobacion de redes enrutadas")
            for item in routed:
                if item.mac not in local_macs:
                    discovered.append(item)
                    local_macs.add(item.mac)
        # El descubrimiento tarda segundos y stop() no lo espera. La decision
        # de guardar se toma con el candado que stop() comprueba al final: o el
        # ciclo se guarda entero antes de que stop() vuelva, o no guarda nada.
        with self._commit_lock:
            if self._stopping:
                log.info("Ciclo de escaneo descartado: el servicio se detuvo "
                         "durante el descubrimiento")
                return None
            cycle = self._commit_cycle(subnets, known_rows, discovered, local_ips, routed_ok)
        summary = cycle.summary
        if self._stopping:
            # Se guardo justo antes del cierre: ya no se avisa ni se difunde.
            return summary
        self._notify_grouped(cycle.notifications)
        if self.broadcast:
            try:
                self.broadcast({"type": "scan", "data": summary})
            except Exception:
                log.exception("Fallo al difundir el resultado del escaneo")
        return summary

    def _conocidos_recientes(self, known_rows: list[dict]) -> list[dict]:
        """Los equipos por los que el barrido pregunta si no los oye, con el router de
        la red donde se les vio (el rango no basta: ver discovery._conocidos_que_faltan)
        y la direccion que ya tenian (quien contesta en varias la conserva)."""
        desde = datetime.now(timezone.utc) - CONOCIDO_RECIENTE
        gateways = self._known_gateways()
        conocidos = [{"mac": row.get("mac"), "ip": row["ip"],
                      "gateway_mac": gateways.get(row.get("id"))}
                     for row in known_rows
                     if row.get("ip") and (parse_iso(row.get("last_seen")) or desde) > desde]
        # Y quien se anuncio en la red sin que ningun barrido lo viera.
        oidos = getattr(self.identity_service, "oidos_sin_ver", list)()
        if oidos:
            log.info("Se pregunta a %d direcciones que se anunciaron sin estar en linea", len(oidos))
        return [*conocidos, *({"mac": None, "ip": ip, "gateway_mac": None} for ip in oidos)]

    def _commit_cycle(self, subnets, known_rows: list[dict],
                      discovered: list[DiscoveredDevice], local_ips: set[str],
                      routed_ok: bool) -> _Cycle:
        """Persiste lo descubierto y avanza el estado en memoria.

        Corre con `_commit_lock` tomado. Devuelve el ciclo con su resumen y los
        avisos pendientes, que salen despues y fuera del candado.
        """
        now = datetime.now(timezone.utc)
        mono_now = time.monotonic()
        awake_now = awake_clock()
        self._load_online_baseline(now)
        previous_by_mac = {str(row["mac"]): row for row in known_rows}
        observed, blind, observed_local = self._observability(subnets, local_ips, routed_ok)

        current_macs = {d.mac for d in discovered}
        summary = {
            "new": [], "reconnected": [], "disconnected": [],
            "ip_changed": [], "online_count": 0, "failed": 0,
            "blind_networks": [dict(item) for item in blind.values()],
            "scanned_subnets": [s.as_dict() for s in subnets] + (
                self.routed_presence.status.get("routes", [])
                if self.routed_presence is not None else []
            ),
            "timestamp": now.isoformat(),
        }
        # Las notificaciones salen DESPUES del commit: un aviso de algo que luego
        # se deshizo por un fallo de la base seria una mentira, y enviar por red
        # dentro de la transaccion retendria el bloqueo de escritura.
        cycle = _Cycle(now=now, summary=summary,
                       pending_down=dict(self._pending_down),
                       down_alerted=dict(self._down_alerted),
                       observed=observed, blind=blind, observed_local=observed_local,
                       seen_ips={d.mac: d.ip for d in discovered}, mono=mono_now,
                       elapsed_ms=self._daily_elapsed_ms(now, mono_now, awake_now))
        gateway_macs = self._gateway_macs(subnets, discovered)
        cycle.gateway_macs = gateway_macs
        cycle.observed_ids = [(network, gateway_macs.get(str(network)))
                              for network in observed_local]
        cycle.networks = network_spec(cycle.observed_ids)
        # La red se identifica por la MAC de su gateway, no solo por su rango:
        # hace falta ANTES de decidir bajas, avisos e inventario.
        cycle.gateways = self._known_gateways()
        cycle.gateway_aliases = self._gateway_aliases(cycle, discovered, previous_by_mac)
        cycle.inventory = self._inventory_networks(subnets, known_rows, now, cycle)
        cycle.held = {mac: {**hold, "days": dict(hold["days"])}
                      for mac, hold in self._held.items()}
        # Primer ciclo del proceso, o el anterior queda demasiado lejos (o al
        # otro lado de una suspension o de un salto de reloj): hubo un hueco.
        cycle.after_gap = self._interval_ms(
            now, mono_now, awake_now, self._cycle_mono, self._cycle_wall,
            self._cycle_awake, quiet=True) <= 0
        # Hasta donde responde el escaner de una ausencia: TTL + dos ciclos. Con
        # la CADENCIA REAL, no solo la configurada: si los barridos tardan mas
        # que el intervalo (el planificador agrupa las ejecuciones), la baja se
        # confirma mas tarde sin que haya habido ningun hueco, y fecharla en la
        # ultima observacion separaba sesiones y presencia diaria hasta 180 s.
        paso = float(self.interval)
        if not cycle.after_gap and self._cycle_mono is not None:
            paso = max(paso, mono_now - self._cycle_mono)
        limite_baja = self.online_ttl + 2 * paso
        confirmed_online = set(current_macs)

        with self._batch() as batch:
            for d in discovered:
                try:
                    self._persist_seen(batch, d, cycle)
                except Exception:
                    # Un equipo con datos inesperados no puede tumbar el ciclo
                    # entero: su SAVEPOINT ya se deshizo y los demas siguen.
                    # Su estado de presencia se queda como estaba.
                    summary["failed"] += 1
                    if d.mac not in self._online_macs:
                        confirmed_online.discard(d.mac)
                    log.exception("No se pudo registrar %s (%s)", d.mac, d.ip)
            if not self._isolated(batch, "resumir el inventario inicial",
                                  self._record_inventory, batch, cycle):
                cycle.inventory_state.clear()

            # Bajas confirmadas: una sola respuesta perdida no corta la sesion. Se
            # conserva como online hasta superar el mismo TTL que usa la API/UI.
            gone = self._online_macs - current_macs
            for mac in gone:
                try:
                    dev = previous_by_mac.get(mac) or batch.devices.get_by_mac(mac)
                    if dev:
                        age = self._absence_seconds(dev, mac, now, mono_now)
                        if age <= self.online_ttl:
                            confirmed_online.add(mac)
                            continue
                        # En regimen la baja se confirma entre TTL y TTL + un
                        # intervalo despues de la ultima respuesta, y se fecha
                        # AHORA. Tras un hueco, o si la ausencia ya supera lo
                        # que el escaner puede responder, ese "ahora" esta a
                        # horas de lo ultimo que se observo: se fecha alli.
                        closed_at = None
                        if cycle.after_gap or age > limite_baja:
                            closed_at = self._last_observation(batch, dev, now)
                        if self._device_observable(cycle, dev):
                            self._persist_gone(batch, dev, mac, cycle, closed_at)
                            if cycle.elapsed_ms <= 0:
                                # Baja decidida en el primer barrido tras un
                                # hueco: no se sabe si se fue o aun no ha vuelto.
                                cycle.unattributed[mac] = (
                                    mono_now + self.online_ttl + 2 * self.interval)
                        else:
                            self._persist_unobserved(batch, dev, mac, cycle, closed_at)
                            cycle.unattributed[mac] = None
                except Exception:
                    # Si no se pudo registrar la baja, sigue en linea para
                    # reintentarlo en el proximo ciclo en vez de perderla.
                    summary["failed"] += 1
                    confirmed_online.add(mac)
                    cycle.closed.pop(mac, None)
                    log.exception("No se pudo registrar la baja de %s", mac)
            pending_before, alerted_before = dict(cycle.pending_down), dict(cycle.down_alerted)
            if not self._isolated(batch, "procesar los avisos de caida",
                                  self._process_down_alerts,
                                  batch, cycle, current_macs, previous_by_mac):
                # Se reintenta en el ciclo siguiente con el estado anterior.
                cycle.pending_down, cycle.down_alerted = pending_before, alerted_before
            self._isolated(batch, "revisar los equipos vigilados", self._watch_cycle,
                           batch, cycle, current_macs, confirmed_online)
            self._isolated(batch, "buscar direcciones repetidas", self._ip_conflict_cycle,
                           batch, cycle, subnets, discovered, previous_by_mac)
            # Presencia diaria: lo ultimo del lote, con `confirmed_online` ya
            # definitivo y en la MISMA transaccion (o se guarda con el ciclo o no
            # se guarda). Si falla, su SAVEPOINT se deshace y el ciclo sigue.
            daily_ok = self._isolated(batch, "contabilizar la presencia diaria",
                                      self._record_daily, batch, cycle, known_rows,
                                      confirmed_online, current_macs)

        # El estado en memoria solo avanza si la transaccion llego a confirmarse.
        self._cycle_mono, self._cycle_wall, self._cycle_awake = mono_now, now, awake_now
        self._current_gateways = {str(network): str(gateway).upper()
                                  for network, gateway in cycle.observed_ids if gateway}
        if daily_ok:
            # La marca avanza solo cuando el intervalo quedo escrito: si la
            # presencia fallo, el ciclo siguiente mide desde la marca anterior y
            # recupera este tramo (o lo descarta entero si ya supera el tope).
            # Nunca se cuenta dos veces: lo que fallo se deshizo.
            self._daily_mono, self._daily_wall = mono_now, now
            self._daily_awake = awake_now
            self._scan_run_id = cycle.scan_run_id
            self._device_gateways = {**(self._device_gateways or {}),
                                     **cycle.gateway_changes}
            self._held = cycle.held
        else:
            # La contabilidad del ciclo se deshizo y su intervalo se recupera en
            # el siguiente. Lo retenido sigue como estaba; solo se anotan los
            # hechos del ciclo, que si quedaron guardados: las bajas nuevas y
            # cuando reaparecio cada equipo con una ausencia retenida.
            for mac, closed_at in cycle.closed.items():
                self._held[mac] = {"closed_at": closed_at, "days": {}}
            for mac in current_macs:
                if mac in self._held:
                    self._held[mac].setdefault("returned_at", now)
        # Reconexiones que no son del equipo: se olvidan al volver a verlo o al
        # caducar; las bajas de este ciclo ya estan confirmadas en la base.
        self._unattributed = {
            mac: deadline for mac, deadline in self._unattributed.items()
            if mac not in current_macs and (deadline is None or deadline >= mono_now)
        }
        self._unattributed.update(cycle.unattributed)
        for mac in current_macs:
            self._seen_monotonic[mac] = mono_now
        for mac in set(self._seen_monotonic) - confirmed_online:
            del self._seen_monotonic[mac]
        self._pending_down = cycle.pending_down
        self._down_alerted = cycle.down_alerted
        self._suppressed_flaps += cycle.suppressed_flaps
        if cycle.watch_absent is not None:
            self._watch.ausentes = cycle.watch_absent
        self._last_seen_ips = dict(cycle.seen_ips)
        self._inventory_alerts = {
            cidr: state
            for cidr, state in {
                **{cidr: state for cidr, state in self._inventory_alerts.items()
                   if cidr not in cycle.inventory_fresh},
                **cycle.inventory_state,
            }.items()
            if cidr in cycle.inventory
        }
        self._remember_inventory(cycle)
        self._online_macs = confirmed_online
        self._last_scan_at = now
        self._last_error = None
        summary["online_count"] = len(confirmed_online)

        log.info(
            "Escaneo: %d en linea (nuevos=%d, reconectados=%d, bajas=%d, ip_cambiada=%d)",
            len(confirmed_online), len(summary["new"]), len(summary["reconnected"]),
            len(summary["disconnected"]), len(summary["ip_changed"]),
        )
        return cycle

    def _known_gateways(self) -> dict[int, str]:
        """{equipo: MAC del gateway de la red fisica donde se le vio por ultima vez}.

        Se lee una vez por proceso y despues se mantiene en memoria con lo que
        anota cada ciclo (ver _record_daily). Un fallo al leerla no puede tumbar
        el ciclo: sin ella todo sigue con el criterio del rango.
        """
        if self._device_gateways is None:
            try:
                self._device_gateways = self._sin_redes_propias(self.daily.gateways())
            except Exception:
                log.exception("No se pudo leer la red anotada de cada equipo")
                return {}
        return self._device_gateways

    @staticmethod
    def _propias() -> set[str]:
        try:
            return {str(mac).upper() for mac in macs_propias()}
        except Exception:
            return set()

    def _sin_redes_propias(self, gateways: dict[int, str]) -> dict[int, str]:
        """Quita las redes anotadas con una MAC de esta PC: esta PC nunca es el router.

        Las dejo el fallo de los ecos del bloqueo (17-oct-2026): la PC parecia
        contestar en la IP del router, se dio por "cambio de router" y todos los
        equipos de la red quedaron anotados con su MAC. Leidas tal cual, esos
        equipos parecian de OTRA red fisica: la de casa se quedaba sin conocidos,
        entraba en inventario y un equipo nuevo de verdad no avisaba. Se leen como
        "sin anotar" y cada equipo se vuelve a anotar en cuanto se le ve.
        """
        propias = self._propias()
        limpias = {device_id: gateway for device_id, gateway in gateways.items()
                   if str(gateway).upper() not in propias}
        if len(limpias) != len(gateways):
            log.info("Se ignoran %d redes anotadas con la MAC de esta PC; cada equipo se "
                     "vuelve a anotar en cuanto se le ve", len(gateways) - len(limpias))
        return limpias

    @staticmethod
    def _ips_que_contestaron(subnets, discovered) -> set[str]:
        """IPs que contestaron al barrido. Esta PC solo cuenta en su propia IP: en
        cualquier otra (la del router) es un eco de sus propios paquetes, no una
        respuesta, y no puede hacer de canario de la red."""
        propias_ip = {str(sub.local_ip) for sub in subnets or ()
                      if getattr(sub, "local_ip", None)}
        return {item.ip for item in discovered
                if not getattr(item, "is_self", False) or str(item.ip) in propias_ip}

    @staticmethod
    def _same_network(noted: Optional[str], current: Optional[str]) -> bool:
        """Si dos MAC de gateway pueden ser la misma red fisica (None = no se sabe)."""
        return not noted or not current or str(noted).upper() == str(current).upper()

    def _misma_red(self, cycle: Optional[_Cycle], cidr, noted: Optional[str],
                   current: Optional[str]) -> bool:
        """Como _same_network, contando ademas un cambio de router probado en
        este ciclo: un gateway anterior de ESA red sigue siendo la misma red."""
        if self._same_network(noted, current):
            return True
        aliases = (cycle.gateway_aliases if cycle is not None else {}).get(str(cidr), {})
        return str(noted).upper() in aliases

    def _gateway_aliases(self, cycle: _Cycle, discovered, previous_by_mac: dict) -> dict:
        """Gateways anteriores que este barrido prueba que son la MISMA red.

        Si cambia la MAC que contesta en la IP del gateway de una red, puede ser
        otra red fisica con el mismo rango (la PC se fue a otro sitio) o la misma
        red con el router sustituido. Lo distingue el propio barrido: si al menos
        ROUTER_CHANGE_EVIDENCE equipos anotados con el gateway anterior (con MAC
        fija y que no sean esta PC) contestan ahora bajo el nuevo, es la misma
        red. Sin esa evidencia se sigue tratando como otra red (lo prudente: no
        se afirman ausencias ni se avisa de caidas).
        """
        aliases: dict[str, dict[str, str]] = {}
        for network, actual in cycle.observed_ids:
            if not actual:
                continue
            actual = str(actual).upper()
            cuenta: dict[str, int] = {}
            for item in discovered:
                if getattr(item, "is_random_mac", False) or getattr(item, "is_self", False):
                    continue
                row = previous_by_mac.get(item.mac)
                if not row:
                    continue
                try:
                    if ipaddress.ip_address(str(item.ip)) not in network:
                        continue
                except ValueError:
                    continue
                noted = cycle.gateways.get(row.get("id"))
                if noted and str(noted).upper() != actual:
                    cuenta[str(noted).upper()] = cuenta.get(str(noted).upper(), 0) + 1
            for anterior, veces in cuenta.items():
                if veces >= ROUTER_CHANGE_EVIDENCE:
                    aliases.setdefault(str(network), {})[anterior] = actual
                    log.info(
                        "La red %s cambio de router (%s -> %s): %d equipos conocidos "
                        "contestan con el nuevo; se trata como la misma red",
                        network, anterior, actual, veces,
                    )
        return aliases

    def _inventory_networks(self, subnets, known_rows: list[dict], now: datetime,
                            cycle: Optional[_Cycle] = None) -> dict:
        """Subredes locales en fase de inventario inicial.

        Al arrancar por primera vez, o cuando la PC se une a una red nueva, TODOS
        los equipos son "nuevos": en la base real el primer escaneo genero 26
        alertas de una vez y el primer escaneo de 192.168.0.x otras 15 (45 de las
        96 alertas new_device caen en el primer minuto de cada red). Una alerta
        por equipo ahi no avisa de nada: es el inventario. Una subred esta en
        esta fase si no tiene equipos conocidos o si todos se vieron por primera
        vez hace menos de INVENTORY_WINDOW.

        Dos precisiones (con `cycle`, que trae la identidad de red):

        * "Equipos conocidos" son los de ESA red fisica: una fila anotada con
          otro gateway pertenece a otra red que usa el mismo rango (el de
          fabrica de medio mundo) y no cuenta. Asi una pareja (rango, gateway)
          nueva entra como inventario en vez de avisar equipo por equipo. Una
          fila sin red anotada (anterior a esta version) cuenta por su rango.
        * Mientras dura un inventario ya empezado no cuentan las filas que
          entonces ya se conocian de OTRA red (se recuerdan en memoria). Sin
          esto la fase se cortaba en el segundo barrido: la propia PC, conocida
          desde hace meses, entra en la red nueva con el primero, su fila pasa
          a tener una IP de ese rango y la red dejaba de parecer nueva. El
          plazo sigue saliendo de `first_seen`: los equipos descubiertos en el
          primer barrido lo fijan.
        """
        networks = {}
        for subnet in subnets or ():
            try:
                networks[str(subnet.cidr)] = ipaddress.ip_network(str(subnet.cidr), strict=False)
            except (AttributeError, ValueError):
                continue
        if not networks:
            return {}
        gateways = cycle.gateways if cycle is not None else {}
        current = {cidr: (cycle.gateway_macs.get(str(network)) if cycle is not None else None)
                   for cidr, network in networks.items()}
        # Filas de cada subred (de ESA red fisica): (id, primera vez vista).
        members: dict[str, list[tuple]] = {cidr: [] for cidr in networks}
        for row in known_rows:
            try:
                address = ipaddress.ip_address(str(row.get("ip")))
            except ValueError:
                continue
            first_seen = parse_iso(row.get("first_seen")) or now - INVENTORY_WINDOW
            noted = gateways.get(row.get("id"))
            for cidr, network in networks.items():
                if address in network and self._misma_red(cycle, network, noted, current[cidr]):
                    members[cidr].append((row.get("id"), first_seen))

        def recent(rows, skip=frozenset()) -> bool:
            return all(now - first_seen < INVENTORY_WINDOW
                       for device_id, first_seen in rows if device_id not in skip)

        inventory = {}
        for cidr, network in networks.items():
            started = self._inventory_started.get(cidr)
            if (started is not None and self._same_network(started[1], current[cidr])
                    and timedelta(0) <= now - started[0] < INVENTORY_WINDOW):
                # Sigue el inventario ya empezado.
                if recent(members[cidr], started[2]):
                    inventory[cidr] = network
            elif recent(members[cidr]):
                inventory[cidr] = network
                if cycle is not None:
                    own = {device_id for device_id, _ in members[cidr]}
                    cycle.inventory_fresh[cidr] = frozenset(
                        row.get("id") for row in known_rows if row.get("id") not in own)
        return inventory

    def _remember_inventory(self, cycle: _Cycle) -> None:
        """Anota (tras el commit) cuando empezo el inventario de cada subred."""
        now = cycle.now
        started = dict(self._inventory_started)
        for cidr, network in cycle.inventory.items():
            current = cycle.gateway_macs.get(str(network))
            if cidr in cycle.inventory_fresh:
                started[cidr] = (now, current, cycle.inventory_fresh[cidr])
            elif cidr in started and started[cidr][1] is None and current:
                # El gateway no contesto al primer barrido: se anota al conocerlo.
                started[cidr] = (started[cidr][0], current, started[cidr][2])
        self._inventory_started = {
            cidr: item for cidr, item in started.items()
            if timedelta(0) <= now - item[0] < INVENTORY_WINDOW
        }

    def _observability(self, subnets, local_ips: set[str],
                       routed_ok: bool) -> tuple[list, dict, list]:
        """Que redes se observaron de verdad en este ciclo.

        No ver a un equipo solo prueba su ausencia si el barrido de SU red
        funciono. Antes cualquier ciclo ciego (Npcap que deja de entregar
        respuestas, Wi-Fi reasociandose, PC desconectada o movida a otra red)
        se leia como "todos se fueron": bajas en masa y un aviso de caida por
        cada equipo vigilado. Ahora una red cuenta como observada si:

        * local: contesto al menos un equipo de esa subred y, si su gateway esta
          dentro de ella, el gateway tambien (el canario: un router que da
          salida contesta siempre). Si en una red el gateway no contesta nunca
          aunque otros si, tras CANARY_MISS_LIMIT ciclos se deja de exigir.
        * enrutada: la ruta esta instalada, la sonda no fallo y su siguiente
          salto contesto en la LAN local.

        Las redes conocidas que no cumplen (incluidas las que ya no estan
        activas porque la PC se fue) son "ciegas": en ellas no se confirman
        caidas. Un equipo cuya IP no cae en ninguna red conocida conserva el
        comportamiento anterior.

        Devuelve tambien, aparte, las redes LOCALES observadas: la presencia
        diaria solo cuenta una ausencia en ellas (en una red enrutada, que un
        equipo no conteste por TCP no prueba que no este).
        """
        local_addresses = []
        for ip in local_ips:
            try:
                local_addresses.append(ipaddress.ip_address(str(ip)))
            except ValueError:
                continue
        observed: list = []
        observed_local: list = []
        blind: dict[str, dict] = {}
        listed: set[str] = set()
        for subnet in subnets or ():
            try:
                network = ipaddress.ip_network(str(subnet.cidr), strict=False)
            except (AttributeError, ValueError):
                continue
            cidr = str(network)
            listed.add(cidr)
            self._known_networks[cidr] = network
            answered = any(address in network for address in local_addresses)
            gateway = getattr(subnet, "gateway", None)
            try:
                canary = bool(gateway) and ipaddress.ip_address(str(gateway)) in network
            except ValueError:
                canary = False
            canary_seen = not canary or str(gateway) in local_ips
            misses = self._canary_misses.get(cidr, 0)
            self._canary_misses[cidr] = misses + 1 if answered and not canary_seen else 0
            # Con el barrido a medias (SendARP sin tiempo para todas las
            # direcciones), no contestar no prueba ausencia: no se dan bajas.
            completa = cobertura_completa(cidr)
            if answered and completa and (canary_seen or misses >= CANARY_MISS_LIMIT):
                observed.append(network)
                observed_local.append(network)
            elif not answered:
                blind[cidr] = {"cidr": cidr, "reason": "ningún equipo contestó al último escaneo"}
            elif not completa:
                blind[cidr] = {"cidr": cidr, "reason": motivo_incompleto(cidr) or (
                    "no dio tiempo a preguntar a todas las direcciones del barrido")}
            else:
                blind[cidr] = {"cidr": cidr,
                               "reason": f"el router ({gateway}) no contestó al último escaneo"}
        if self.routed_presence is not None:
            try:
                routes = list(self.routed_presence.status.get("routes", []))
            except Exception:
                routes = []
            for route in routes:
                try:
                    network = ipaddress.ip_network(str(route.get("cidr")), strict=False)
                except ValueError:
                    continue
                if not route.get("installed"):
                    continue
                cidr = str(network)
                listed.add(cidr)
                self._known_networks[cidr] = network
                next_hop = route.get("gateway")
                if route.get("answers") is False:
                    # Nadie de detras ha contestado nunca por su cuenta: que uno
                    # calle no prueba que se fuera.
                    blind[cidr] = {"cidr": cidr, "reason": (
                        f"nadie ha contestado detrás de {next_hop}, así que desde aquí no se ve quién está")}
                elif routed_ok and (not next_hop or str(next_hop) in local_ips):
                    observed.append(network)
                else:
                    blind[cidr] = {"cidr": cidr, "reason": (
                        "falló la consulta a la red que está detrás del otro router" if not routed_ok
                        else f"el router que lleva a esa red ({next_hop}) no contestó"
                    )}
        for cidr in self._known_networks.keys() - listed:
            blind[cidr] = {"cidr": cidr, "reason": "esta PC ya no está en esa red"}

        for cidr, item in blind.items():
            if cidr not in self._blind:
                log.warning(
                    "No se pudo observar %s (%s): no se confirman bajas ni se avisan "
                    "caidas en esa red mientras dure", cidr, item["reason"],
                )
        for cidr in self._blind.keys() - blind.keys():
            log.info("La red %s vuelve a observarse con normalidad", cidr)
        self._blind = blind
        return observed, blind, observed_local

    def _observable(self, cycle: _Cycle, ip: Optional[str]) -> bool:
        """Si la ausencia de un equipo con esta IP se puede confirmar ahora."""
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return True
        if any(address in network for network in cycle.observed):
            return True
        return not any(
            address in network for cidr, network in self._known_networks.items()
            if cidr in cycle.blind
        )

    def _device_observable(self, cycle: _Cycle, dev: dict) -> bool:
        """Si la ausencia de ESTE equipo se puede confirmar ahora.

        Ademas de `_observable` (el barrido de su rango funciono) exige que la
        red que contesta sea la misma red fisica en la que se le vio: en otra
        red con el mismo rango y la misma IP de gateway (192.168.0.0/24,
        192.168.100.0/24...) el barrido funciona y los equipos de casa, claro,
        no contestan. Sin esto recibian una baja real y, los vigilados, el aviso
        "Equipo vigilado caido". Se compara la MAC del gateway anotada al
        equipo con la que contesta ahora; si alguna de las dos no se conoce
        (fila anterior a esta version, red sin gateway identificable) vale el
        criterio del rango.
        """
        ip = dev.get("ip")
        if not self._observable(cycle, ip):
            return False
        noted = cycle.gateways.get(dev.get("id"))
        if not noted:
            return True
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return True
        return all(self._misma_red(cycle, network, noted, gateway)
                   for network, gateway in cycle.observed_ids if address in network)

    @staticmethod
    def _absence_provable(cycle: _Cycle, ip: Optional[str],
                          gateway_mac: Optional[str] = None) -> bool:
        """Si NO ver a un equipo con esta IP prueba, en este ciclo, que no esta.

        Version estricta de `_observable` para la presencia diaria. Aquel
        devuelve True cuando no sabe (IP nula, red que este proceso no ha
        listado, ruta sin instalar): sirve para no retener bajas, pero aqui
        marcaria como "ausentes" a todos los equipos de una red que la PC ni
        siquiera esta mirando (los 42 de la otra red del usuario). Solo vale una
        IP valida dentro de una red LOCAL barrida con fiabilidad en este ciclo;
        las enrutadas no cuentan: alli solo prueban algo los avistamientos.

        Y tiene que ser la MISMA red fisica en la que se vio al equipo: el rango
        no basta (192.168.0.0/24 y 192.168.100.0/24 vienen de fabrica en medio
        mundo). Se compara `gateway_mac`, la MAC del gateway con el que se vio
        al equipo por ultima vez, con la que contesta ahora; si difieren o aun
        no se conoce, no se afirma nada (ver presence_daily.absence_provable).
        """
        return absence_provable(cycle.observed_ids, ip, gateway_mac)

    @staticmethod
    def _gateway_macs(subnets, discovered) -> dict[str, str]:
        """MAC que contesto en la IP del gateway de cada subred local, por CIDR.

        Esta PC nunca es el gateway de la red en la que esta (ver _sin_redes_propias)."""
        by_ip = {str(item.ip): str(item.mac).upper()
                 for item in discovered
                 if item.ip and item.mac and not getattr(item, "is_self", False)}
        result: dict[str, str] = {}
        for subnet in subnets or ():
            gateway = getattr(subnet, "gateway", None)
            if not gateway:
                continue
            try:
                network = ipaddress.ip_network(str(subnet.cidr), strict=False)
                inside = ipaddress.ip_address(str(gateway)) in network
            except (AttributeError, ValueError):
                continue
            mac = by_ip.get(str(gateway))
            if inside and mac:
                result[str(network)] = mac
        return result

    # -- presencia diaria ------------------------------------------------------
    def _daily_elapsed_ms(self, now: datetime, mono_now: float,
                          awake_now: Optional[float] = None) -> int:
        """Milisegundos contabilizables desde el ultimo ciclo confirmado.

        0 significa "sin datos" para ese intervalo, y pasa en cuatro casos:

        * primer ciclo tras arrancar: no hay ciclo anterior con el que medir;
        * el reloj de pared y el monotono no coinciden (ajuste de hora; fuera de
          Windows, tambien una suspension): no se sabe cuanto duro;
        * la PC estuvo suspendida en medio. En Windows el monotono sigue
          contando mientras duerme, asi que se compara con el tiempo despierto
          (ver _windows_awake_clock): de lo que paso dormida no se sabe nada,
          por corta que fuera la siesta;
        * el intervalo supera TTL + 2 intervalos (ciclos saltados): el escaner
          ya no puede responder de lo que paso en medio. Se DESCARTA entero en
          vez de recortarlo: recortar seria inventar presencia.
        """
        return self._interval_ms(now, mono_now, awake_now, self._daily_mono,
                                 self._daily_wall, self._daily_awake)

    def _interval_ms(self, now: datetime, mono_now: float, awake_now: Optional[float],
                     since_mono: Optional[float], since_wall: Optional[datetime],
                     since_awake: Optional[float], *, quiet: bool = False) -> int:
        """Milisegundos de los que el escaner responde desde unas marcas dadas.

        0 = no responde (ver `_daily_elapsed_ms`, que la usa con las marcas del
        ultimo ciclo contabilizado). `quiet` omite los avisos del registro.
        """
        if since_mono is None or since_wall is None:
            return 0
        elapsed = mono_now - since_mono
        wall = (now - since_wall).total_seconds()
        if abs(wall - elapsed) > CLOCK_JUMP_TOLERANCE:
            if not quiet:
                log.warning(
                    "Presencia diaria: el reloj salto entre dos ciclos (%.0f s de pared "
                    "frente a %.0f s reales); ese intervalo queda sin datos", wall, elapsed,
                )
            return 0
        if awake_now is not None and since_awake is not None:
            asleep = elapsed - (awake_now - since_awake)
            if asleep > CLOCK_JUMP_TOLERANCE:
                if not quiet:
                    log.info(
                        "Presencia diaria: la PC estuvo suspendida %.0f s entre dos "
                        "ciclos; ese intervalo queda sin datos", asleep,
                    )
                return 0
        limit = self.online_ttl + 2 * self.interval
        if elapsed > limit:
            if not quiet:
                log.info(
                    "Presencia diaria: %.0f s sin un ciclo confirmado (tope %d s); "
                    "ese intervalo queda sin datos", elapsed, limit,
                )
            return 0
        return max(0, int(round(elapsed * 1000)))

    def _record_daily(self, batch: _Batch, cycle: _Cycle, known_rows: list[dict],
                      confirmed_online: set[str], current_macs: set[str]) -> None:
        """Suma el intervalo del ciclo a la presencia del dia local de `now`.

        Para cada equipo conocido:

        * en linea (`confirmed_online`): en linea y observado (y bloqueado si lo
          esta);
        * ausente con la ausencia demostrable (ver `_absence_provable`): solo
          observado, es decir, tiempo ausente;
        * cualquier otro caso (red sin observar, red enrutada sin respuesta, IP
          nula, o visto en el ciclo pero sin poder registrarlo): nada. Es "sin
          datos", no ausencia.

        UN SILENCIO BREVE NO ES UNA AUSENCIA. Las sesiones (y con ellas la barra
        de 24 h) funden la baja con el alta siguiente cuando entre ambas no
        pasan mas de TTL + un intervalo: un movil que duerme el Wi-Fi 2-3 min
        sigue "conectado". Aqui se contaba cada uno de esos silencios como
        ausencia y como conexion, y el mismo equipo daba 100 % en una vista y
        93,8 % con 29 conexiones en la otra. Manda la regla de las sesiones, y
        se aplica SIN corregir hacia atras lo ya escrito: el tiempo ausente de
        un equipo recien dado de baja no se escribe, se RETIENE en memoria
        (`_held`), empezando por el intervalo del ciclo que confirma la baja.

        * Si vuelve dentro de la ventana de fusion (misma cuenta que
          `analyze_presence`: de la marca de la baja a la del alta), lo
          retenido se escribe como en linea y esa reaparicion no cuenta en
          `connections`.
        * Si la ausencia supera la ventana, lo retenido se escribe como
          ausencia y desde ahi se sigue escribiendo ciclo a ciclo, como antes.

        Para una ausencia larga el resultado es identico al de antes, solo que
        sus dos primeros minutos se escriben con retraso. Lo retenido que se
        pierda al cerrar la aplicacion queda como "sin datos": no se inventa.

        Todo el intervalo va al dia de `now`, sin partirlo a medianoche: como
        mucho desplaza un ciclo de un dia al siguiente. `connections` cuenta
        las altas y reconexiones del ciclo solo si el intervalo se contabilizo
        y la reconexion es del equipo: no cuentan los arranques de la app, la
        vuelta tras un hueco ni la reaparicion de un equipo cuya sesion cerro
        la propia PC (red que dejo de observarse, primer barrido tras reanudar;
        ver `_unattributed`).

        De paso anota, para cada equipo visto por ARP en una red local con
        gateway identificado, la MAC de ese gateway: es lo que permite despues
        afirmar su ausencia solo en ESA red fisica.

        Si este paso falla, su SAVEPOINT se deshace y el TIEMPO se recupera en
        el ciclo siguiente (la marca no avanza, ver _commit_cycle), pero las
        conexiones de ese ciclo no se cuentan. Lo retenido se trabaja sobre una
        copia (`cycle.held`) que solo pasa a memoria si el paso se guardo.
        """
        elapsed = cycle.elapsed_ms
        # Tramo de escaneo: se alarga si el intervalo conto y las redes
        # observadas son las mismas; si no (arranque, hueco, salto de reloj,
        # cambio de red) empieza uno nuevo.
        cycle.scan_run_id = batch.daily.touch_run(
            self._scan_run_id, cycle.now, extend=elapsed > 0,
            networks=cycle.networks, since=self._daily_wall)

        gateways = self._device_gateways
        if gateways is None:
            # Solo si la lectura del principio del ciclo fallo (ver _known_gateways).
            gateways = self._sin_redes_propias(batch.daily.gateways())
            cycle.gateway_changes = dict(gateways)       # primera carga: pasa a memoria

        def note_network(device_id: int, mac: str) -> None:
            """Anota en que red fisica se acaba de ver a este equipo."""
            try:
                address = ipaddress.ip_address(str(cycle.seen_ips.get(mac)))
            except ValueError:
                return
            gateway = next((gw for network, gw in cycle.observed_ids
                            if gw and address in network), None)
            if gateway and gateways.get(device_id) != gateway:
                changes[device_id] = gateway

        changes: dict[int, str] = {}
        known: set[str] = set()
        identified = {gw for _, gw in cycle.observed_ids if gw}
        # Lo normal es una sola red local y el equipo ya anotado en ella: ahi no
        # hay nada que comprobar y se ahorra interpretar su IP en cada ciclo.
        single = next(iter(identified)) if len(identified) == 1 else None
        for row in known_rows:
            mac = str(row["mac"])
            known.add(mac)
            if identified and mac in current_macs:
                device_id = int(row["id"])
                if single is None or gateways.get(device_id) != single:
                    note_network(device_id, mac)
        for item in cycle.summary["new"]:
            if identified and item["mac"] not in known:
                note_network(int(item["id"]), item["mac"])
        # Router sustituido (ver _gateway_aliases): TODOS los anotados con el
        # anterior en esa red pasan al nuevo, tambien los que hoy no contestan;
        # si no, en el ciclo siguiente volverian a parecer de otra red.
        for cidr, mapa in cycle.gateway_aliases.items():
            red = ipaddress.ip_network(cidr, strict=False)
            for row in known_rows:
                device_id = int(row["id"])
                anterior = str(gateways.get(device_id) or "").upper()
                if device_id in changes or anterior not in mapa:
                    continue
                try:
                    dentro = ipaddress.ip_address(str(row.get("ip"))) in red
                except ValueError:
                    dentro = False
                if dentro:
                    changes[device_id] = mapa[anterior]
        batch.daily.set_gateways([(gateway, device_id)
                                  for device_id, gateway in changes.items()])
        cycle.gateway_changes.update(changes)
        # Sin intervalo contabilizable (arranque, hueco) no se suma tiempo, pero
        # las ausencias retenidas se resuelven igual: sus marcas siguen valiendo.
        held = cycle.held
        if elapsed <= 0 and not held and not cycle.closed:
            return

        day = local_day(cycle.now, self.local_tz)
        connected = {item["id"] for key in ("new", "reconnected")
                     for item in cycle.summary[key]}
        # La misma ventana con la que analyze_presence funde dos sesiones.
        merge_window = self.online_ttl + self.interval

        def own_connection(mac: str) -> bool:
            """Si la reconexion es del equipo y no la provoco la propia PC."""
            if mac not in self._unattributed:
                return True
            deadline = self._unattributed[mac]
            return deadline is not None and cycle.mono > deadline

        rows: list[tuple] = []

        def brief(hold: dict) -> bool:
            """Si el silencio retenido cabe (hasta ahora) en la ventana de fusion."""
            until = hold.get("returned_at") or cycle.now
            return max(0, int((until - hold["closed_at"]).total_seconds())) <= merge_window

        def settle(hold: dict, device_id: int, online: bool, blocked: bool = False) -> None:
            """Escribe lo retenido: como en linea (silencio breve) o como ausencia."""
            for held_day, amount in hold["days"].items():
                if amount > 0:
                    rows.append((held_day, amount if online else 0, amount,
                                 amount if online and blocked else 0, 0, device_id))

        for row in known_rows:
            mac = str(row["mac"])
            device_id = int(row["id"])
            hold = held.get(mac)
            if mac in cycle.closed:
                if hold is not None:
                    # Volvio y se fue otra vez sin que el ciclo de su vuelta
                    # llegara a contabilizarse: se resuelve con lo anotado.
                    settle(hold, device_id, online="returned_at" in hold and brief(hold))
                hold = held[mac] = {"closed_at": cycle.closed[mac], "days": {}}
            if mac in confirmed_online:
                merged = False
                if hold is not None and mac in current_macs:
                    del held[mac]
                    merged = brief(hold)
                    settle(hold, device_id, online=merged,
                           blocked=bool(row.get("is_blocked")))
                if elapsed > 0:
                    counts = device_id in connected and not merged and own_connection(mac)
                    rows.append((day, elapsed, elapsed,
                                 elapsed if row.get("is_blocked") else 0,
                                 1 if counts else 0, device_id))
            elif mac not in current_macs:
                provable = elapsed > 0 and self._absence_provable(
                    cycle, row.get("ip"), changes.get(device_id) or gateways.get(device_id))
                if hold is not None:
                    if brief(hold):
                        if provable:
                            hold["days"][day] = hold["days"].get(day, 0) + elapsed
                        continue
                    # La ausencia ya supera la ventana: lo retenido era ausencia.
                    del held[mac]
                    settle(hold, device_id, online=False)
                if provable:
                    rows.append((day, 0, elapsed, 0, 0, device_id))
        for mac in [mac for mac in held if mac not in known]:
            del held[mac]                       # su fila ya no existe
        if elapsed > 0:
            for item in cycle.summary["new"]:
                # Descubiertos en este ciclo: aun no estaban entre las filas leidas.
                if item["mac"] not in known and item["mac"] in confirmed_online:
                    rows.append((day, elapsed, elapsed, 0, 1, int(item["id"])))
        batch.daily.add_cycle(rows)

    def _backfill_daily(self, rows: list[dict], now: datetime) -> None:
        """Reconstruye UNA vez la presencia de los dias anteriores al registro diario.

        Corre en el primer arranque con el esquema v5, tras reconciliar las
        sesiones y antes del primer escaneo. Reparte por dia local las sesiones
        de cada equipo (las mismas de la pestaña Actividad) y las guarda como
        `estimated = 1` con `observed_ms = 0`: se sabe cuanto se le vio, no
        cuanto se miro. Solo dias ANTERIORES al de estreno, que queda anotado en
        `settings` (`presence_daily_since`): la suma de cada ciclo empieza ese
        dia y nunca toca los reconstruidos.

        Se pide `online=False` a proposito: asi una sesion aun abierta se
        cierra en la ultima observacion real (`last_seen`) y `analyze_presence`
        no fabrica una sesion estimada desde `first_seen` para un equipo que
        esta en linea sin alta registrada. Sin sesiones no hay fila.
        """
        state = self.daily.state()
        if state["since"]:
            self._apply_daily_state(state)
            return
        since = local_day(now, self.local_tz)
        events = self.events.map_by_device()
        payload: list[tuple] = []
        days: set[str] = set()
        for row in rows:
            history = events.get(int(row["id"]))
            if not history:
                continue
            presence = analyze_presence(
                row, history, online=False, now=now,
                connection_accuracy_seconds=self.interval,
                disconnection_delay_seconds=self.online_ttl + self.interval,
            )
            estimate = estimate_days(presence["sessions"], now=now, before_day=since,
                                     tz=self.local_tz)
            for day, online_ms in estimate.items():
                payload.append((day, online_ms, int(row["id"])))
                days.add(day)
        self.daily.backfill(payload, since_day=since, days=len(days))
        self._daily_since, self._daily_backfilled = since, len(days)
        log.info(
            "Presencia diaria estrenada el %s: %d dia(s) anteriores reconstruidos "
            "del historial (%d filas estimadas)", since, len(days), len(payload),
        )

    def _apply_daily_state(self, state: dict) -> None:
        self._daily_since = state.get("since")
        self._daily_backfilled = int(state.get("backfilled_days") or 0)
        # El resumen hecho por este proceso es mas reciente que el guardado.
        self._last_health_rollup = self._last_health_rollup or state.get("health_rollup")

    def _daily_status(self) -> dict:
        if self._daily_since is None:
            # Aun sin arrancar (o sin estrenar): se consulta lo guardado. Un
            # fallo aqui no puede romper /api/status.
            try:
                self._apply_daily_state(self.daily.state())
            except Exception:
                log.debug("No se pudo leer el estado de la presencia diaria", exc_info=True)
        return {
            "tracking_since": self._daily_since,
            "backfilled_days": self._daily_backfilled,
            "last_health_rollup": self._last_health_rollup,
        }

    def _persist_unobserved(self, batch: _Batch, dev: dict, mac: str,
                            cycle: _Cycle, closed_at: Optional[datetime] = None) -> None:
        """Cierra la sesion de un equipo cuya red no se pudo observar.

        Se registra la baja (lleva mas que el TTL sin verse y la sesion no puede
        quedar abierta sobre un periodo sin observar), marcada como inferida y
        SIN aviso de caida: no se sabe si el equipo se fue o si fallo la vista.
        `closed_at` la fecha en la ultima observacion cuando el ciclo llega
        tras un hueco (ver `_last_observation`).
        """
        label = dev.get("custom_name") or dev.get("hostname") or mac
        batch.events.add(dev["id"], "disconnected", ts=closed_at or cycle.now,
                         detail="Inferido: su red no se pudo observar")
        cycle.closed[mac] = closed_at or cycle.now
        cycle.summary["disconnected"].append({"id": dev["id"], "mac": mac, "label": label,
                                              "unobserved": True})

    @staticmethod
    def _inventory_cidr(cycle: _Cycle, ip: Optional[str]) -> Optional[str]:
        if not cycle.inventory or not ip:
            return None
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return None
        return next((cidr for cidr, network in cycle.inventory.items()
                     if address in network), None)

    def _record_inventory(self, batch: _Batch, cycle: _Cycle) -> None:
        """Una alerta informativa por subred inventariada, sin notificacion push.

        Si el inventario de la misma red continua en ciclos siguientes (barrido
        inicial incompleto), se actualiza el texto de esa misma alerta en vez de
        crear otra: una red nueva = una alerta.
        """
        for cidr, items in cycle.inventory_new.items():
            previous_id, previous_total, previous_private = (
                (None, 0, 0) if cidr in cycle.inventory_fresh
                else self._inventory_alerts.get(cidr, (None, 0, 0)))
            total = previous_total + len(items)
            private = previous_private + sum(1 for item in items if item["random_mac"])
            message = (
                f"Inventario inicial de {cidr}: {varios(total, 'equipo', 'equipos')}"
                + (f", {private} con dirección cambiante" if private else "")
                + ". No se avisa uno por uno; los equipos que aparezcan a partir de "
                "ahora sí generarán su propia alerta."
            )
            alert_id = None
            if previous_id is not None:
                updated = batch.connection.execute(
                    "UPDATE alerts SET message = ?, timestamp = ? WHERE id = ?",
                    (message, cycle.now.isoformat(), previous_id),
                ).rowcount
                alert_id = previous_id if updated else None
            if alert_id is None:
                alert_id = batch.alerts.add("new_device", message, severity="info",
                                            ts=cycle.now)
            # Se aplica a memoria tras el commit (ver _do_scan).
            cycle.inventory_state[cidr] = (alert_id, total, private)
            log.info("Inventario inicial de %s: %d equipo(s)", cidr, total)

    def _absence_seconds(self, dev: dict, mac: str, now: datetime, mono_now: float) -> float:
        """Segundos sin ver al equipo, a prueba de un reloj que retrocede.

        La edad sale de ``last_seen`` (hora de pared, la misma que usa la API).
        Si esa marca queda en el FUTURO, el reloj del sistema retrocedio (ajuste
        manual, pila de la BIOS, sincronizacion brusca): con la cuenta ingenua la
        edad salia negativa y el equipo seguia "en linea" -sin baja ni aviso de
        caida- durante todo el salto. En ese caso se usa el reloj monotono del
        proceso, que no retrocede, si este proceso llego a verlo.
        """
        last_seen = parse_iso(dev.get("last_seen"))
        if last_seen is None:
            return float("inf")
        age = (now - last_seen).total_seconds()
        if age < 0 and mac in self._seen_monotonic:
            return mono_now - self._seen_monotonic[mac]
        return age

    @staticmethod
    def _isolated(batch: _Batch, what: str, func, *args) -> bool:
        """Ejecuta un paso accesorio del ciclo en su propio SAVEPOINT.

        Un fallo en los avisos o en el resumen del inventario se registra y se
        deshace solo: la presencia observada en el ciclo se guarda igual.
        """
        try:
            with batch.devices.db.connect():
                func(*args)
            return True
        except Exception:
            log.exception("No se pudo %s en este ciclo", what)
            return False

    def _persist_seen(self, batch: _Batch, d: DiscoveredDevice, cycle: _Cycle) -> None:
        """Registra una observacion: alta, reconexion y cambio de IP."""
        now, summary, notifications = cycle.now, cycle.summary, cycle.notifications
        res = batch.devices.upsert_seen(
            mac=d.mac, ip=d.ip, hostname=d.hostname, vendor=d.vendor,
            device_type=d.device_type, is_random_mac=d.is_random_mac, seen_at=now,
        )
        label = _etiqueta_legible(d)
        if res.is_new:
            batch.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
            item = {"id": res.device_id, "mac": d.mac, "ip": d.ip, "label": label,
                    "random_mac": bool(d.is_random_mac)}
            inventory_cidr = self._inventory_cidr(cycle, d.ip)
            if inventory_cidr is not None:
                # Parte del inventario inicial de su red: va en la alerta
                # resumen (ver _record_inventory), no en una propia.
                item["baseline"] = True
                cycle.inventory_new.setdefault(inventory_cidr, []).append(item)
                summary["new"].append(item)
                return
            # Los moviles modernos rotan su MAC por privacidad: cada rotacion
            # parece un equipo nuevo. Se registra igual (es informacion real),
            # pero sin gritar: severidad informativa y sin notificacion push,
            # para que las alertas de verdad no queden sepultadas. [ruido]
            if d.is_random_mac:
                batch.alerts.add(
                    "new_device",
                    f"Equipo nuevo con dirección cambiante: {label} ({d.ip} / {d.mac}). "
                    "Suele ser un móvil de casa que cambió de dirección, no necesariamente un equipo distinto.",
                    device_id=res.device_id, severity="info", ts=now,
                )
            else:
                batch.alerts.add(
                    "new_device",
                    f"Dispositivo nuevo detectado: {label} ({d.ip} / {d.mac})",
                    device_id=res.device_id, severity="warning", ts=now,
                )
                notifications.append((
                    "Dispositivo nuevo en la red",
                    f"Se detectó un equipo nuevo: {label} ({d.ip} / {d.mac}).",
                ))
            summary["new"].append(item)
            return
        if d.mac not in self._online_macs:
            batch.events.add(res.device_id, "connected", detail=f"IP {d.ip}", ts=now)
            summary["reconnected"].append({"id": res.device_id, "mac": d.mac,
                                           "ip": d.ip, "label": label})
        if res.ip_changed:
            batch.events.add(
                res.device_id,
                "ip_changed",
                detail=f"{res.previous_ip} -> {res.new_ip}",
                ts=now,
            )
            summary["ip_changed"].append({"id": res.device_id, "mac": d.mac,
                                          "from": res.previous_ip, "to": res.new_ip})

    @staticmethod
    def _last_observation(batch: _Batch, dev: dict, now: datetime) -> datetime:
        """Ultima vez que consta que se vio a un equipo cuya sesion sigue abierta.

        Es `last_seen`, pero nunca anterior a su ultimo evento de presencia (una
        baja fechada antes de su alta dejaria la sesion abierta) ni posterior a
        ahora (un reloj que retrocedio). Mismo criterio con el que
        `_reconcile_sessions` cierra las sesiones al arrancar.
        """
        marks = [parse_iso(dev.get("last_seen"))]
        row = batch.connection.execute(
            "SELECT timestamp FROM connection_events"
            " WHERE device_id = ? AND event_type IN ('connected', 'disconnected')"
            " ORDER BY timestamp DESC, id DESC LIMIT 1", (dev["id"],),
        ).fetchone()
        if row is not None:
            marks.append(parse_iso(row[0]))
        known = [mark for mark in marks if mark is not None]
        return min(now, max(known)) if known else now

    def _persist_gone(self, batch: _Batch, dev: dict, mac: str, cycle: _Cycle,
                      closed_at: Optional[datetime] = None) -> None:
        """Registra una baja confirmada; si el equipo es vigilado, arma su aviso.

        La baja (el evento) se registra siempre: es un hecho observado. Lo que
        se retrasa es la ALERTA, que pasa por el periodo de gracia.

        `closed_at` es la ultima observacion cuando la baja se decide tras un
        hueco sin ciclos (PC suspendida, ciclos saltados, salto de reloj). Sin
        el, la baja se fechaba en el primer barrido al reanudar y la sesion se
        alargaba sobre horas que nadie observo: 8 h 2 min de "conectado" para
        un movil visto 120 s antes de suspender. El periodo de gracia del aviso
        se sigue contando desde ahora, que es cuando se confirmo.
        """
        now = cycle.now
        label = dev.get("custom_name") or dev.get("hostname") or mac
        item = {"id": dev["id"], "mac": mac, "label": label}
        if closed_at is None:
            batch.events.add(dev["id"], "disconnected", ts=now)
        else:
            batch.events.add(
                dev["id"], "disconnected", ts=closed_at,
                detail="Inferido: ultima observacion antes de un hueco sin escaneo")
            item["inferred"] = True
        cycle.closed[mac] = closed_at or now
        cycle.summary["disconnected"].append(item)
        if not dev.get("is_watched"):
            return
        back_since = cycle.down_alerted.get(mac)
        if (
            back_since is not None and self.down_rearm
            and (now - back_since).total_seconds() < self.down_rearm
        ):
            # Ya se aviso de este equipo y volvio hace muy poco: es el mismo
            # episodio inestable, no una caida nueva. No se repite la alerta.
            cycle.down_alerted[mac] = None
            cycle.suppressed_flaps += 1
            log.info("Vigilado %s cae de nuevo %.0f s despues de volver: aviso ya enviado",
                     mac, (now - back_since).total_seconds())
            return
        cycle.pending_down[mac] = {
            "device_id": int(dev["id"]), "mac": mac, "label": label,
            "confirmed_at": now, "last_seen": dev.get("last_seen"),
        }

    def _process_down_alerts(self, batch: _Batch, cycle: _Cycle,
                             current_macs: set[str], previous_by_mac: dict) -> None:
        """Histeresis de "equipo vigilado caido".

        Criterio (medido sobre las 89 alertas device_down reales: 75 eran de un
        mismo iPhone que duerme el Wi-Fi, y 67 equipos volvieron en menos de dos
        minutos):

        1. Periodo de gracia (``down_grace``): una baja confirmada (sin respuesta
           mas alla del TTL) solo se avisa si el equipo SIGUE ausente
           ``down_grace`` segundos despues. Si vuelve antes, era un parpadeo: se
           cuenta en el estado y no se avisa. La baja y la vuelta quedan igual
           registradas en el historial.
        2. Rearme (``down_rearm``): tras un aviso, el mismo equipo no vuelve a
           avisar hasta haber estado presente ``down_rearm`` segundos seguidos.
           Una caida real no se pierde: el primer aviso ya salio y el equipo
           sigue figurando como desconectado en el panel.

        Con 0 en ambos se avisa en el mismo ciclo que confirma la baja.
        """
        now = cycle.now
        for mac in [mac for mac in cycle.pending_down if mac in current_macs]:
            pending = cycle.pending_down.pop(mac)
            cycle.suppressed_flaps += 1
            log.info(
                "Vigilado %s volvio %.0f s despues de confirmar su baja: no se avisa",
                mac, (now - pending["confirmed_at"]).total_seconds(),
            )
        for mac, back_since in list(cycle.down_alerted.items()):
            if mac in current_macs and back_since is None:
                cycle.down_alerted[mac] = now
            elif back_since is not None and (now - back_since).total_seconds() >= self.down_rearm:
                # Estable de nuevo: el proximo aviso de este equipo vuelve a salir.
                del cycle.down_alerted[mac]

        for mac, pending in list(cycle.pending_down.items()):
            if (now - pending["confirmed_at"]).total_seconds() < self.down_grace:
                continue
            row = previous_by_mac.get(mac)
            if row is not None and not self._device_observable(cycle, row):
                # Si su red quedo ciega durante la gracia (o la PC esta ahora en
                # otra red fisica con el mismo rango) no se sabe si volvio: el
                # aviso espera a que se pueda volver a mirar.
                continue
            del cycle.pending_down[mac]
            if row is None or not row.get("is_watched"):
                continue          # se borro o se dejo de vigilar mientras tanto
            label = row.get("custom_name") or row.get("hostname") or mac
            msg = f"El equipo vigilado '{label}' ({mac}) se desconecto de la red."
            last_seen = parse_iso(row.get("last_seen") or pending.get("last_seen"))
            if self.down_grace and last_seen is not None:
                minutes = max(1, round((now - last_seen).total_seconds() / 60))
                msg = msg[:-1] + f": sin respuesta desde hace {minutes} min."
            alerta = batch.alerts.add("device_down", msg, device_id=pending["device_id"],
                                      severity="warning", ts=now)
            with batch.devices.db.connect() as c:
                abrir_incidencia(c, pending["device_id"], CAIDA, now=now, alert_id=alerta,
                                 since=last_seen or pending["confirmed_at"])
            cycle.notifications.append(("Equipo vigilado caido", msg))
            cycle.down_alerted[mac] = None

    def _watch_cycle(self, batch: _Batch, cycle: _Cycle, current_macs: set[str],
                     confirmed_online: set[str]) -> None:
        """Vigilados por estado (agent/watch_guard.py), tras los avisos por transicion."""
        def demostrable(fila: dict) -> bool:
            return self._absence_provable(cycle, fila.get("ip"), cycle.gateways.get(fila["id"]))
        with batch.devices.db.connect() as c:
            cycle.watch_absent, avisos = self._watch.evaluar(
                c, batch.alerts, now=cycle.now, vistos=current_macs, en_linea=confirmed_online,
                pendientes=cycle.pending_down, avisados=cycle.down_alerted,
                tras_hueco=cycle.after_gap, demostrable=demostrable)
        cycle.notifications += avisos

    def _ip_conflict_cycle(self, batch: _Batch, cycle: _Cycle, subnets, discovered,
                           previous_by_mac: dict) -> None:
        """Dos equipos que se turnan la misma IP (agent/device_events.py)."""
        propias = self._propias() | {d.mac for d in discovered if getattr(d, "is_self", False)}
        # Un repetidor contesta por los que tiene detras: turnarse con ellos es lo normal.
        for ip, mac_a, mac_b in self._ip_conflicts.anotar(
                cycle.seen_ips, cycle.mono, ignorar_macs=propias | macs_con_varias_ip(),
                ignorar_ips=[s.gateway for s in subnets if getattr(s, "gateway", None)]):
            a, b = (previous_by_mac.get(m) or batch.devices.get_by_mac(m) or {"mac": m}
                    for m in (mac_a, mac_b))
            with batch.devices.db.connect() as c:
                texto = avisar_conflicto(batch.alerts, c, ip, a, b, cycle.now)
            if texto:
                cycle.notifications.append(("Dos equipos con la misma dirección", texto))

    def _down_status(self) -> dict:
        now = datetime.now(timezone.utc)
        return {
            "grace_seconds": self.down_grace,
            "rearm_seconds": self.down_rearm,
            "suppressed_flaps": self._suppressed_flaps,
            "pending": [
                {
                    "device_id": item["device_id"], "mac": item["mac"],
                    "label": item["label"],
                    "confirmed_at": item["confirmed_at"].isoformat(),
                    "alert_in_seconds": max(0, int(
                        self.down_grace - (now - item["confirmed_at"]).total_seconds()
                    )),
                }
                for item in list(self._pending_down.values())
            ],
        }

    def _load_online_baseline(self, now: Optional[datetime] = None) -> None:
        """Reconstruye presencia al arrancar sin inventar reconexiones por reinicio.

        Un equipo visto dentro del TTL sigue en linea y no recibe otro alta. El
        resto de sesiones que quedaron abiertas se cierran antes del primer
        escaneo (ver _reconcile_sessions): si no, el alta que emite el escaner al
        volver a verlo queda detras de otra alta sin baja en medio, y la sesion
        anterior se estiraba sobre todo el tiempo que la aplicacion estuvo
        cerrada.
        """
        if self._baseline_loaded:
            return
        current = now or datetime.now(timezone.utc)
        rows = self.devices.all()
        try:
            self._reconciliation = self._reconcile_sessions(rows, current)
        except Exception:
            # Reparar el historial es una mejora, no un requisito para escanear.
            log.exception("No se pudo reconciliar el historial de presencia al arrancar")
        try:
            # Despues de reconciliar (las sesiones ya no cruzan el tiempo con la
            # app cerrada) y antes del primer escaneo (que ya suma al dia de hoy).
            self._backfill_daily(rows, current)
        except Exception:
            log.exception("No se pudo reconstruir la presencia diaria del historial previo")
        for row in rows:
            last_seen = parse_iso(row.get("last_seen"))
            if last_seen and (current - last_seen).total_seconds() <= self.online_ttl:
                self._online_macs.add(str(row["mac"]))
        try:
            # Vigilados que ya faltaban, con su aviso enviado, al cerrar la app.
            with self.db.connect() as c:
                for item in incidencias_abiertas(c):
                    if item["kind"] == CAIDA and item["alert_id"] is not None:
                        self._down_alerted.setdefault(str(item["mac"]), None)
        except Exception:
            log.exception("No se pudieron leer las incidencias abiertas de los vigilados")
        self._baseline_loaded = True

    def _reconcile_sessions(self, rows: list[dict], now: datetime) -> dict:
        """Cierra las sesiones abiertas que nadie observo terminar.

        Dos casos, ambos con un ``disconnected`` fechado en la ULTIMA OBSERVACION
        conocida y marcado como inferido en su detalle:

        * Sesion abierta al arrancar: el equipo no se ve desde hace mas que el
          TTL, asi que su sesion termino en ``last_seen`` (mientras la
          aplicacion estaba cerrada). Sin esto, el alta del primer escaneo
          quedaba detras de otra alta sin baja.
        * Altas duplicadas que dejaron versiones anteriores (420 en la base real
          del usuario, concentradas en los arranques): entre las dos altas la
          ultima observacion es el ultimo evento o la ultima muestra de salud del
          equipo (que solo existe si su ``last_seen`` ARP estaba dentro del TTL;
          el resultado ICMP no se mira). Si la siguiente alta llega dentro de la
          ventana de confirmacion (TTL + intervalo) no hubo hueco real y no se
          toca nada. Es idempotente: tras repararlas ya no quedan duplicadas.
        """
        # La cadencia real de las muestras de salud cuenta: con health_interval
        # largo (p. ej. 300 s) dos muestras de un equipo PRESENTE quedan mas
        # separadas que TTL + intervalo, y eso no es una ausencia.
        tolerance = self.online_ttl + self.interval + self.health_interval
        by_id = {int(row["id"]): row for row in rows}
        repaired = closed = skipped = 0
        with self._batch() as batch:
            duplicates = batch.connection.execute(
                """
                SELECT device_id, previous_ts, timestamp FROM (
                    SELECT device_id, event_type, timestamp,
                           LAG(event_type) OVER w AS previous_type,
                           LAG(timestamp) OVER w AS previous_ts
                      FROM connection_events
                     WHERE event_type IN ('connected', 'disconnected')
                    WINDOW w AS (PARTITION BY device_id ORDER BY timestamp, id)
                )
                 WHERE event_type = 'connected' AND previous_type = 'connected'
                """
            ).fetchall()
            for device_id, opened_at, reopened_at in duplicates:
                evidence = [opened_at]
                for table in ("connection_events", "device_metrics"):
                    found = batch.connection.execute(
                        f"SELECT MAX(timestamp) FROM {table}"
                        " WHERE device_id = ? AND timestamp >= ? AND timestamp < ?",
                        (device_id, opened_at, reopened_at),
                    ).fetchone()[0]
                    if found:
                        evidence.append(found)
                last = max(filter(None, (parse_iso(value) for value in evidence)), default=None)
                reopened = parse_iso(reopened_at)
                if last is None or reopened is None:
                    continue
                if (reopened - last).total_seconds() <= tolerance:
                    continue
                opened = parse_iso(opened_at)
                if opened is not None and last <= opened:
                    # Sin ninguna observacion del equipo tras el alta: solo es una
                    # ausencia si la app estaba midiendo entonces. Si no hay ni una
                    # muestra de NINGUN equipo poco despues del alta (la retencion
                    # las borro o la salud estaba parada), no se sabe nada, y una
                    # baja en ese instante inventaria una sesion de duracion cero.
                    covered = batch.connection.execute(
                        "SELECT 1 FROM device_metrics WHERE timestamp >= ? AND timestamp < ? LIMIT 1",
                        (opened_at, (opened + timedelta(seconds=tolerance)).isoformat()),
                    ).fetchone() is not None
                    if not covered:
                        skipped += 1
                        continue
                batch.events.add(
                    int(device_id), "disconnected", ts=last,
                    detail="Inferido: sin observaciones hasta el siguiente arranque",
                )
                repaired += 1

            latest = batch.connection.execute(
                """
                SELECT device_id, timestamp FROM (
                    SELECT device_id, event_type, timestamp,
                           ROW_NUMBER() OVER (
                               PARTITION BY device_id ORDER BY timestamp DESC, id DESC
                           ) AS rn
                      FROM connection_events
                     WHERE event_type IN ('connected', 'disconnected')
                )
                 WHERE rn = 1 AND event_type = 'connected'
                """
            ).fetchall()
            for device_id, opened_at in latest:
                row = by_id.get(int(device_id))
                opened = parse_iso(opened_at)
                last_seen = parse_iso(row.get("last_seen")) if row else None
                end = max(filter(None, (opened, last_seen)), default=None)
                if end is None or (now - end).total_seconds() <= self.online_ttl:
                    continue
                batch.events.add(
                    int(device_id), "disconnected", ts=end,
                    detail="Inferido al arrancar: ultima observacion antes del cierre",
                )
                closed += 1
        if repaired or closed:
            log.info(
                "Historial de presencia reconciliado: %d sesiones abiertas cerradas en su "
                "ultima observacion y %d huecos sin observar reparados", closed, repaired,
            )
        return {"closed_open_sessions": closed, "repaired_gaps": repaired,
                "skipped_unobserved": skipped}

    def online_macs(self) -> set[str]:
        return set(self._online_macs)
