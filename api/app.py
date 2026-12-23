"""Fabrica de la aplicacion FastAPI.

Sirve la API REST, el WebSocket en vivo y el dashboard estatico desde el mismo
proceso (arquitectura agente + dashboard de la especificacion, seccion 2).
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import math
import os
import posixpath
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from agent import internet_monitor, wifi_info
from agent.arp_defense import ArpDefense
from agent.arp_cutter import ArpCutController
from agent.connectivity_service import ConnectivityService
from agent.device_events import BlockedReturns
from agent.household import DigestService, PeopleService, mirando_desde, ultima_mirada
from agent.notifier import NotificationManager
from agent.oui import shared_lookup
from agent.platform_checks import check_capabilities
from agent.scanner_service import ScannerService
from agent.rule_enforcer import RuleEnforcer
from agent.identity_service import IdentityService
from agent.passive_listener import PassiveListener
from agent.port_review import PortReviewService
from agent.network_insights import DeviceHealthService, RouterMonitor
from agent.router_integration import RouterIdentityService
from agent.router_service import RouterService
from agent.topology import TopologyService
from agent.routed_presence import RoutedPresenceService, parse_routed_subnets
from agent.virtual_networks import VirtualNetworks
from db.backup import BackupService, aplicar_vuelta
from db.anchors import DeviceAnchorRepository
from db.database import Database
from db.repositories import (
    AlertRepository,
    ConnectionEventRepository,
    DailyPresenceRepository,
    DeviceRepository,
    DeviceMetricRepository,
    DeviceProfileRepository,
    RuleRepository,
    SettingsRepository,
)

from .auth import COOKIE_NAME, AuthService, LoginThrottle
from .config import Config
from .logging_setup import audit, setup_logging
from .preferences import Preferencias
from .middleware import (
    BodySizeLimitMiddleware,
    ETagMiddleware,
    HeadAsGetMiddleware,
    LanGZipMiddleware,
    OriginCheckMiddleware,
)
from .routers import alerts as alerts_router
from .routers import auth as auth_router
from .routers import devices as devices_router
from .routers import home as home_router
from .routers import internet as internet_router
from .routers import network as network_router
from .routers import overview as overview_router
from .routers import ports as ports_router
from .routers import rules as rules_router
from .routers import settings as settings_router
from .routers import tools as tools_router
from .routers import topology as topology_router
from .routers import wifi as wifi_router
from .ws import ConnectionManager, DeviceDeltaTracker

# Rutas publicas (accesibles sin sesion): endpoints de auth, la pagina de login y
# su script. La lista es EXACTA para que un prefijo suelto como "/login" no deje
# accesible cualquier otra ruta que empiece igual.
_PUBLIC_PREFIXES = ("/api/auth/",)
_PUBLIC_EXACT: set[str] = {"/login", "/login.js"}

log = logging.getLogger("lanmanager.api")


def _normalized_path(path: str) -> str:
    """La ruta tal como la resuelven los estaticos: barras invertidas como
    separador y sin "." ni "..".

    El guardia decidia sobre la ruta cruda: "/api/auth/../../index.html" empezaba
    por el prefijo publico y StaticFiles, que si normaliza, servia el panel sin
    sesion. Se usa scope["path"] (ya decodificado por el servidor), no
    request.url.path, que vuelve a partir la ruta por un "?" o "#" decodificado.
    """
    return posixpath.normpath("/" + path.replace("\\", "/").lstrip("/"))


_RECURSO_RE = re.compile(r'(src|href)="(app\.js|styles\.css|login\.js|vistas/[\w-]+\.(?:js|css))"')


@functools.lru_cache(maxsize=32)
def _huella(ruta: str, mtime_ns: int, size: int) -> str:
    """Huella corta del contenido (la fecha y el tamano solo invalidan la cache)."""
    with open(ruta, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def _panel_html(ruta: str) -> HTMLResponse:
    """index.html / login.html con cada recurso pedido como `app.js?v=<huella>`.

    Una copia de app.js guardada por el navegador SIN Cache-Control (versiones
    anteriores) se reutilizaba hasta caducar: tras actualizar la app corria el
    JS viejo junto al HTML nuevo. Con la huella del contenido en la URL, un
    archivo cambiado es otra URL. Los archivos del disco no se tocan.
    """
    carpeta = os.path.dirname(ruta)
    with open(ruta, encoding="utf-8") as f:
        html = f.read()

    def poner(m: re.Match) -> str:
        recurso = os.path.join(carpeta, m.group(2))
        try:
            info = os.stat(recurso)
            return f'{m.group(1)}="{m.group(2)}?v={_huella(recurso, info.st_mtime_ns, info.st_size)}"'
        except OSError:
            return m.group(0)

    return HTMLResponse(_RECURSO_RE.sub(poner, html))


class _PanelStaticFiles(StaticFiles):
    """StaticFiles que responde 404, nunca 500, a nombres que Windows no admite.

    "index.html::$INDEX_ALLOCATION" (un flujo NTFS) hacia que realpath lanzara
    NotADirectoryError sin capturar: 500 con la traza en la consola. Ningun
    archivo del panel lleva ":" ni los demas caracteres prohibidos.
    """

    _INVALID = frozenset('<>:"|?*')

    def lookup_path(self, path: str):
        if any(c in self._INVALID or ord(c) < 32 for c in path):
            return "", None
        try:
            return super().lookup_path(path)
        except OSError:
            return "", None

    async def get_response(self, path: str, scope):
        if posixpath.basename(path.replace("\\", "/")).lower() in ("", ".", "index.html"):
            # El HTML servido lleva huellas y no es el del disco: un 304 calculado
            # con la fecha/ETag del archivo dejaba al navegador con su HTML viejo.
            scope = dict(scope, headers=[(k, v) for k, v in scope.get("headers", [])
                                         if k not in (b"if-none-match", b"if-modified-since")])
        respuesta = await super().get_response(path, scope)
        ruta = getattr(respuesta, "path", None)
        if (respuesta.status_code == 200 and ruta
                and os.path.basename(ruta).lower() == "index.html"):
            return await run_in_threadpool(_panel_html, ruta)
        return respuesta


# Tope de errores y de longitud de cada texto en un 422: una lista de dos
# millones de valores invalidos no debe producir otra respuesta de megas.
_MAX_VALIDATION_ERRORS = 50
_MAX_ERROR_TEXT = 500


def _json_safe(value, depth: int = 0):
    """Copia serializable de un error de validacion: sin NaN/Infinity (el JSON
    estricto no los admite) ni sustitutos sueltos (UTF-8 no puede codificarlos)."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {_json_safe(str(k), depth + 1): _json_safe(v, depth + 1)
                for k, v in value.items() if k != "input"}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v, depth + 1) for v in value]
    text = str(value)
    if len(text) > _MAX_ERROR_TEXT:
        text = text[:_MAX_ERROR_TEXT] + "…"
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or Config.load()
    setup_logging(cfg.log_dir)
    log.info("Iniciando Administrador de Conexiones LAN")

    aplicar_vuelta(cfg.db_path)      # si se pidio volver a una copia, antes de abrir la base
    db = Database(cfg.db_path)
    try:
        db.init()
        return _montar(cfg, db)
    except BaseException:
        db.close()      # si la base esta rota, el lanzador tiene que poder apartarla
        raise


def _montar(cfg: Config, db: Database) -> FastAPI:
    oui = shared_lookup()
    log.info("Base OUI cargada: %d prefijos", oui.size)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # startup
        app.state.ws.bind_loop(asyncio.get_running_loop())
        scan_enabled = cfg.auto_scan and app.state.capabilities.can_scan
        # El planificador siempre se inicia: los horarios de bloqueo deben entrar y
        # salir a tiempo incluso cuando el escaneo automatico este desactivado.
        app.state.scanner.start(scan_enabled=scan_enabled)
        # Escucha pasiva de DHCP (frente P): solo si el dueno la activo
        # (scan.passive_dhcp) y hay captura. No envia nada.
        if app.state.preferences.get("passive_dhcp") and app.state.capabilities.can_scan:
            try:
                app.state.passive_listener.start()
            except Exception:
                log.exception("No se pudo iniciar la escucha pasiva de DHCP")
        try:
            # Solo lo apaga el autotest del .exe: probar que arranca no puede salir a la red.
            if getattr(app.state, "watch_internet", True):
                app.state.connectivity.start()
        except Exception:
            log.exception("No se pudo iniciar la vigilancia de internet")
        if scan_enabled:
            log.info("Escaneo automatico iniciado")
        elif cfg.auto_scan:
            log.warning("Escaneo automatico NO iniciado: faltan requisitos "
                        "(ver /api/status). Instala Npcap y ejecuta como administrador.")
        try:
            yield
        finally:
            # shutdown
            # La escucha pasiva se para ANTES de cerrar la base: su ultimo
            # volcado de anclas necesita la conexion.
            try:
                app.state.passive_listener.stop()
            except Exception:
                log.exception("Fallo al detener la escucha pasiva")
            try:
                app.state.connectivity.stop()
            except Exception:
                log.exception("Fallo al detener la vigilancia de internet")
            app.state.port_review.detener()
            app.state.scanner.stop()
            # [CI1] scanner.stop() detiene el planificador sin esperar al ciclo en
            # vuelo, que puede terminar DESPUES y llamar a reconcile(). shutdown()
            # marca el control como detenido: a partir de aqui reconcile() restaura
            # en vez de volver a cortar, asi un ciclo tardio no re-crea un bloqueo
            # ya revertido. Es idempotente (el escaner tambien puede llamarla).
            try:
                getattr(app.state.rule_enforcer, "shutdown",
                        app.state.rule_enforcer.stop_all)()
            except Exception:
                log.exception("Fallo al detener el control de reglas en el cierre")
            # [CI2] Retira las entradas ARP estaticas fijadas por la defensa
            # (arp -d): son un cambio persistente del sistema que no debe
            # sobrevivir al cierre de la aplicacion.
            try:
                from agent.arp_defense import remove_all_pins
                remove_all_pins()
            except Exception:
                log.exception("Fallo al retirar las entradas ARP fijadas en el cierre")
            # El pool se cierra al final: con el control ya detenido, ningun
            # reconcile posterior volvera a escribir cortes en la base. [pool]
            db.close()

    app = FastAPI(
        title="Administrador de Conexiones LAN",
        version="2.3.0",
        description=("Descubrimiento, identificacion multicapa y salud de la red local, "
                     "con autenticacion, reglas/horarios, notificaciones, utilidades "
                     "(Wake-on-LAN, test de velocidad, exportacion), control ARP y "
                     "defensa anti-spoofing del propio equipo."),
        lifespan=lifespan,
        # Swagger UI y ReDoc cargan su bundle y un script en linea desde un CDN
        # externo, que la CSP de la app (script-src 'self') bloquea: /docs y /redoc
        # salian en blanco y contradecian el "sin CDN ni internet". Se desactivan;
        # el contrato de la API queda en /openapi.json (sin scripts). [contrato-CO3/EM4]
        docs_url=None,
        redoc_url=None,
    )
    # Sin CORS: el dashboard se sirve desde el MISMO origen que la API (app.mount("/")),
    # asi que no se necesita CORS. No habilitar comodin cross-origin en un servicio local
    # sin autenticacion (evita que cualquier web lea/modifique el inventario). [B1]

    # Estado compartido
    st = app.state
    st.config = cfg
    st.run_id, st.started_at = secrets.token_hex(8), datetime.now(timezone.utc).isoformat()
    st.db = db
    st.device_repo = DeviceRepository(db)
    st.profile_repo = DeviceProfileRepository(db)
    st.metric_repo = DeviceMetricRepository(db)
    st.event_repo = ConnectionEventRepository(db)
    st.daily_repo = DailyPresenceRepository(db)
    st.alert_repo = AlertRepository(db)
    st.rule_repo = RuleRepository(db)
    st.settings_repo = SettingsRepository(db)
    # config.ini da el valor de partida de lo que tambien se cambia en el panel.
    st.preferences = Preferencias(st.settings_repo,
                                  por_defecto={"passive_dhcp": bool(cfg.passive_dhcp)})
    st.auth = AuthService(st.settings_repo)
    st.login_throttle = LoginThrottle()
    st.notifier = NotificationManager(st.settings_repo)
    # confirm_reads=2: una MAC ajena debe verse en dos rondas seguidas antes de
    # declararse suplantacion, para no alertar por un parpadeo aislado de la ARP.
    st.defense = ArpDefense(st.settings_repo, confirm_reads=2)
    st.capabilities = check_capabilities()
    # ownership_confirmations=2: una lectura que ve el objetivo con una MAC AJENA
    # distinta de la esperada debe repetirse antes de cancelar el bloqueo, para que
    # una resolucion ARP intermitente (Wi-Fi/Npcap) no derribe un corte sano. Las
    # MAC propias nunca lo derriban. [control-CO1]
    st.arp_control = ArpCutController(ownership_confirmations=2)
    st.routed_presence = RoutedPresenceService(
        parse_routed_subnets(cfg.routed_subnets),
        interface_preference=cfg.routed_interface,
    )
    st.rule_enforcer = RuleEnforcer(
        db,
        cutter=st.arp_control,
        control_allowed=lambda: st.capabilities.can_control,
        online_ttl=cfg.online_ttl,
        # Con el escaneo automatico desactivado nadie refresca last_seen; en ese
        # caso la presencia la decide la resolucion ARP del cortador, no last_seen,
        # para que bloqueos y horarios no caduquen a los online_ttl. [control-CO3]
        scan_enabled=lambda: bool(cfg.auto_scan and st.capabilities.can_scan),
        protegido=lambda equipo: devices_router.motivo_no_bloqueable(st, equipo),
    )
    st.health_service = DeviceHealthService(
        db, online_ttl=cfg.online_ttl,
        fallback_probe=st.routed_presence.probe_ip,
    )
    st.router_monitor = RouterMonitor()
    # Solo la peticion que hace la comprobacion la anota (no las que se unen),
    # con los equipos a los que de verdad se llego a preguntar.
    st.virtual_networks = VirtualNetworks(
        on_check=lambda preguntados: audit("virtual_networks_check", peers=preguntados))
    def _active_gateway():
        try:
            from agent.interfaces import list_active_subnets
            return next(
                (str(item.gateway) for item in list_active_subnets() if item.gateway),
                None,
            )
        except Exception:
            return None
    st.router_identity = RouterIdentityService(
        db, st.settings_repo, gateway_provider=_active_gateway,
    )
    def _interfaces_lan() -> list[str]:
        from agent.interfaces import list_active_subnets
        return [s.iface for s in list_active_subnets() if s.iface]

    st.anchor_repo = DeviceAnchorRepository(db)
    st.identity_service = IdentityService(
        db, online_ttl=cfg.online_ttl,
        router_clients_provider=st.router_identity.clients_by_mac,
        # Las MAC de esta PC: para reconocerla como "Esta PC" y no sondearse. [M1]
        local_macs_provider=devices_router.local_mac_addresses,
        # Lo que cada equipo dijo de si mismo por DHCP (escucha pasiva). [P]
        anchors_provider=st.anchor_repo.by_device,
    )
    st.passive_listener = PassiveListener(
        ifaces_provider=_interfaces_lan,
        own_macs_provider=devices_router.local_mac_addresses,
        store=st.anchor_repo.upsert_by_mac,
    )
    st.ws = ConnectionManager()
    st.device_delta = DeviceDeltaTracker()
    st.backup = BackupService(db, keep=cfg.backup_keep)

    def _broadcast_from_scanner(message: dict) -> None:
        """Difunde el resumen del escaneo y, detras, los equipos que cambiaron.

        Corre en el hilo del escaner. Solo se monta la lista si hay alguien
        escuchando: sin panel abierto no se gasta nada. El mensaje
        `devices_delta` ({"rev", "changed": [DeviceOut...], "removed": [id...]})
        permite al panel actualizar solo esas filas en vez de volver a pedir el
        inventario completo; los clientes que no lo conocen lo ignoran.
        """
        st.ws.broadcast_threadsafe(message)
        if message.get("type") != "scan" or not st.ws.client_count:
            return
        try:
            delta = st.device_delta.diff(devices_router.build_device_list(st))
        except Exception:
            log.exception("No se pudieron calcular los cambios de dispositivos")
            return
        if delta:
            st.ws.broadcast_threadsafe({"type": "devices_delta", "data": delta})

    st.scanner = ScannerService(
        db, interval_seconds=cfg.scan_interval,
        broadcast=_broadcast_from_scanner, scan_timeout=cfg.scan_timeout,
        retention_days=cfg.retention_days, notifier=st.notifier, defense=st.defense,
        rule_enforcer=st.rule_enforcer,
        identity_service=st.identity_service, health_service=st.health_service,
        online_ttl=cfg.online_ttl,
        metrics_retention_days=cfg.metrics_retention_days,
        health_interval=cfg.health_interval,
        routed_presence=st.routed_presence,
        down_grace=cfg.down_grace,
        down_rearm=cfg.down_rearm,
        daily_retention_days=cfg.daily_retention_days,
        backup_service=st.backup, wifi_name=wifi_info.nombre_de_red,
    )

    st.connectivity = ConnectivityService(
        db, preferencias=st.preferences.get, notify=st.scanner.queue_notification,
        broadcast=st.ws.broadcast_state_threadsafe,
        gateways=lambda: st.scanner.current_gateways,
        sondas=internet_monitor.Sondas(senal=wifi_info.senal_pct),
        samples_retention_days=cfg.metrics_retention_days,
        outages_retention_days=cfg.daily_retention_days,
    )
    st.identity_service.after_refresh = BlockedReturns(
        db, notify=st.scanner.queue_notification).revisar
    def _router_actual():
        """Que router es: "rango@MAC", la misma clave que usa la vigilancia de internet."""
        from agent.interfaces import list_active_subnets
        red = next((s for s in list_active_subnets() if s.gateway), None)
        return st.connectivity.red(red.cidr) if red else None
    st.router_service = RouterService(
        db, router_ip=_active_gateway, activo=lambda: bool(st.preferences.get("router_traffic")),
        clave=_router_actual, retention_days=cfg.metrics_retention_days)
    st.topology = TopologyService(
        st.settings_repo, router_ip=_active_gateway, clave=_router_actual,
        direccion=st.router_service.upnp.direccion_de_salida)
    st.people = PeopleService(
        st.settings_repo, filas=lambda: home_router.filas_con_dueno(st),
        mirando=lambda ahora: mirando_desde(db, ahora, 3 * cfg.scan_interval + 90), vista=lambda: ultima_mirada(db),
        vigilar=lambda: st.preferences.get("notify_people"), notify=st.scanner.queue_notification)
    st.digest = DigestService(
        st.settings_repo, preferencias=st.preferences.get, notify=st.scanner.queue_notification,
        construir=lambda desde, hasta: home_router.lineas_del_dia(st, desde, hasta))
    st.port_review = PortReviewService(
        db, objetivos=lambda ids: ports_router.objetivos(st, ids), perfiles=st.profile_repo.map_all,
        automatica=lambda: bool(st.preferences.get("port_review_auto")),
        avisar=lambda equipo, riesgos: ports_router.avisar(st, equipo, riesgos),
        cambio=lambda equipo: ports_router.cambio(st, equipo),
        difundir=st.ws.broadcast_state_threadsafe)
    st.scanner.extra_jobs += [
        ("ports_recheck", st.port_review.repasar, 600, 420),
        ("ports_weekly", st.port_review.semanal, 1800, 900),
        ("internet_retention", st.connectivity.prune, 6 * 3600, 330),
        ("speedtest_auto", st.connectivity.prueba_programada, 300, 240),
        ("router_traffic", st.router_service.muestrear, 60, 45),
        ("router_retention", st.router_service.prune, 6 * 3600, 360),
        ("topology", st.topology.mirar, 1800, 55),
        ("people", st.people.tick, 60, 75),
        ("digest", st.digest.tick, 60, 100),
    ]

    for msg in st.capabilities.messages:
        (log.warning if not st.capabilities.can_scan else log.info)("Capacidad: %s", msg)
    if cfg.exposed_on_lan and not cfg.auth_required:
        log.warning(
            "El dashboard esta escuchando en %s y expuesto en la LAN SIN autenticacion. ",
            cfg.host,
        )

    # Cabeceras de seguridad. El dashboard viaja por HTTP dentro de la LAN, asi que
    # la CSP es la barrera que impide que un dato publicado por un dispositivo
    # (nombre mDNS, titulo HTTP, alias del router) llegue a ejecutarse como script.
    # Todo el frontend es local: no hace falta permitir ningun origen externo.
    _CSP = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self' ws: wss:; "
        "form-action 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "object-src 'none'"
    )
    _SECURITY_HEADERS = {
        "Content-Security-Policy": _CSP,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Permissions-Policy": "geolocation=(), microphone=(), camera=(), interest-cohort=()",
    }

    def _security_headers_for(path: str) -> dict[str, str]:
        headers = dict(_SECURITY_HEADERS)
        # El inventario de la red no debe quedar cacheado en disco por el navegador.
        if path.startswith("/api/"):
            headers["Cache-Control"] = "no-store"
        else:
            # El panel (index.html, app.js, styles.css) se revalida SIEMPRE con su
            # ETag: sin esto la cache heuristica del navegador ejecutaba un app.js
            # viejo junto al index.html nuevo tras actualizar la app.
            headers["Cache-Control"] = "no-cache"
        return headers

    # Orden de los middlewares: en Starlette el ultimo en registrarse es el mas
    # EXTERNO. De dentro hacia fuera quedan: tope del cuerpo, guardia de sesion,
    # comprobacion de origen, cabeceras de seguridad, ETag, GZip y HEAD.

    # Tope del cuerpo (413). Va por dentro del guardia, pegado a las rutas: la
    # HTTPException que lanza al contar los trozos la convierte en 413 la propia
    # FastAPI mientras lee el cuerpo, sin pasar por las capas BaseHTTPMiddleware.
    app.add_middleware(BodySizeLimitMiddleware)

    # Middleware de autenticacion: protege API y dashboard. Deja pasar las rutas
    # publicas (login/setup/status y la pagina de login). [Fase 3]
    @app.middleware("http")
    async def _auth_guard(request: Request, call_next):
        if not cfg.auth_required:
            return await call_next(request)
        # Se decide sobre la ruta normalizada, la misma que serviran los estaticos.
        path = _normalized_path(request.scope.get("path", ""))
        if path in _PUBLIC_EXACT or any(path.startswith(p) for p in _PUBLIC_PREFIXES):
            return await call_next(request)
        token = request.cookies.get(COOKIE_NAME)
        if st.auth.verify_session_token(token):
            return await call_next(request)
        # No autenticado
        if path.startswith("/api") or path.startswith("/ws"):
            return JSONResponse({"detail": "No autenticado"}, status_code=401)
        return RedirectResponse(url="/login", status_code=302)

    # Peticiones lanzadas desde otra web (Origin ajeno o Sec-Fetch-Site:
    # cross-site): 403 en POST/PUT/PATCH/DELETE y en el saludo del WebSocket, con y
    # sin autenticacion. Por fuera del guardia, para que decida antes que la sesion.
    app.add_middleware(OriginCheckMiddleware)

    # IMPORTANTE: este middleware se registra DESPUES del de autenticacion, y en
    # Starlette el ultimo en registrarse es el mas EXTERNO. Asi las cabeceras
    # tambien acompañan a las respuestas que el guardia corta antes de llegar a la
    # ruta (401 de la API y redireccion a /login), que si no saldrian desnudas, y a
    # los 403 y 413 de los middlewares de dentro.
    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in _security_headers_for(request.url.path).items():
            response.headers.setdefault(name, value)
        return response

    # Un error no controlado lo responde ServerErrorMiddleware, que esta por fuera
    # de todos los middlewares: sin esto el 500 salia sin CSP, nosniff ni las
    # demas cabeceras. La traza sigue llegando al registro (Starlette la relanza).
    async def _internal_error(request: Request, exc: Exception):
        return PlainTextResponse("Internal Server Error", status_code=500,
                                 headers=_security_headers_for(request.url.path))

    app.add_exception_handler(Exception, _internal_error)

    # 422 propio: el de FastAPI repetia la entrada recibida ("input") y fallaba con
    # 500 al serializar NaN, Infinity o un sustituto suelto ("\ud800"), y con un
    # cuerpo enorme devolvia otro igual de grande. Aqui van los errores sin la
    # entrada, en un JSON que siempre se puede codificar.
    async def _validation_error(request: Request, exc: RequestValidationError):
        errors = list(exc.errors())
        detail = [_json_safe(error) for error in errors[:_MAX_VALIDATION_ERRORS]]
        if len(errors) > _MAX_VALIDATION_ERRORS:
            detail.append({"type": "too_many_errors", "loc": [],
                           "msg": f"Y {len(errors) - _MAX_VALIDATION_ERRORS} errores más."})
        return JSONResponse({"detail": detail}, status_code=422)

    app.add_exception_handler(RequestValidationError, _validation_error)

    # Transporte (ASGI puro). El ultimo registrado es el mas externo: la GZip
    # comprime lo que ya lleva cabeceras y ETag, y el ETag se calcula sobre el
    # JSON sin comprimir (etiqueta debil, valida para cualquier codificacion).
    app.add_middleware(ETagMiddleware)
    app.add_middleware(LanGZipMiddleware)
    # HEAD de /api/* como GET sin cuerpo; el mas externo, para que todo lo de
    # dentro (ETag incluido) vea un GET corriente.
    app.add_middleware(HeadAsGetMiddleware)

    # Routers
    app.include_router(auth_router.router)
    app.include_router(devices_router.router)
    app.include_router(rules_router.router)
    app.include_router(alerts_router.router)
    app.include_router(network_router.router)
    app.include_router(overview_router.router)
    app.include_router(topology_router.router)
    app.include_router(ports_router.router)
    app.include_router(tools_router.router)
    app.include_router(internet_router.router)
    app.include_router(wifi_router.router)
    app.include_router(home_router.router)
    app.include_router(settings_router.router)

    @app.get("/api/status", tags=["status"])
    def status(request: Request):
        caps = st.capabilities.as_dict()
        return {
            "app": "Administrador de Conexiones LAN",
            "version": app.version,
            "phase": 3,
            # Cambian en cada arranque: asi sabe el panel que la aplicacion ya
            # volvio despues de «Cerrar y abrir ahora».
            "run_id": st.run_id, "started_at": st.started_at,
            # Si «Cerrar y abrir ahora» se puede usar desde donde se esta mirando.
            "can_restart": getattr(st, "relevo", None) is not None and settings_router.desde_esta_pc(request),
            "from_this_pc": settings_router.desde_esta_pc(request),
            # En esta PC, pero entrando por su direccion de red: por donde entrar para cambiar algo.
            "local_url": settings_router.direccion_local(request),
            "capabilities": caps,
            "scanner": st.scanner.status,
            "rule_enforcement": st.rule_enforcer.status,
            "identity": st.identity_service.status,
            "router_identity": st.router_identity.status,
            "health": st.health_service.status,
            "internet": st.connectivity.monitor.current(),
            "counts": {
                "devices": st.device_repo.count(),
                "alerts_unack": st.alert_repo.unack_count(),
                "rules": st.rule_repo.count(),
            },
            "oui_prefixes": oui.size,
            "config": {
                "host": cfg.host, "port": cfg.port,
                "scan_interval": cfg.scan_interval, "online_ttl": cfg.online_ttl,
                "health_interval": cfg.health_interval,
                # Lo anterior se borra: sin esto, el panel decia «0 en total» de un
                # equipo con decenas de conexiones antiguas.
                "retention_days": cfg.retention_days,
                "exposed_on_lan": cfg.exposed_on_lan,
                # Configurado en config.ini; si el equipo no puede escanear (falta
                # Npcap o privilegios) lo dice capabilities.can_scan.
                "auto_scan": bool(cfg.auto_scan),
                # Escucha pasiva de DHCP (scan.passive_dhcp, apagada por defecto) y
                # si de verdad esta escuchando: el panel la propone cuando no lo esta.
                "passive_dhcp": bool(st.preferences.get("passive_dhcp")),
                "passive_dhcp_running": bool(st.passive_listener.status.get("running")),
                "auth_enabled": bool(cfg.auth_required),
                "auth_configured": st.auth.is_configured(),
            },
            "limitations": LIMITATIONS_ES,
        }

    @app.get("/api/stats/vendors", tags=["status"])
    def vendor_stats():
        return st.device_repo.vendor_breakdown()

    @app.get("/login", include_in_schema=False)
    def login_page():
        return _panel_html(os.path.join(cfg.dashboard_dir, "login.html"))

    async def _watch_session(ws: WebSocket, token: str | None) -> None:
        """Revalida la sesion de la conexion cada cierto tiempo; si ya no vale
        (caducada, cerrada en otro sitio), la cierra con 1008. Complementa el
        cierre inmediato que hacen el logout y el cambio de contraseña."""
        while True:
            await asyncio.sleep(st.ws.SESSION_RECHECK_SECONDS)
            if not await run_in_threadpool(st.auth.verify_session_token, token):
                await st.ws.disconnect(ws)
                try:
                    await ws.close(code=st.ws.SESSION_CLOSE_CODE)
                except Exception:
                    pass
                return

    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket):
        # El saludo desde otra web (Origin ajeno) ya lo rechaza OriginCheckMiddleware.
        # Autenticacion del WebSocket por cookie (el middleware HTTP no cubre WS).
        token = ws.cookies.get(COOKIE_NAME)
        session = None
        if cfg.auth_required:
            if not st.auth.verify_session_token(token):
                await ws.close(code=1008)  # policy violation
                return
            # Cada conexion queda asociada a su sesion: el logout cierra las de
            # esa sesion y un cambio de contraseña, todas.
            session = st.auth.session_id(token)
        await st.ws.connect(ws, session=session)
        watcher = asyncio.create_task(_watch_session(ws, token)) if cfg.auth_required else None
        try:
            # Estado inicial al conectar: la MISMA lista que GET /api/devices, en
            # un solo salto al threadpool (SQLite bloquea). Antes eran cinco
            # saltos y se omitian las redes enrutadas. [M4]
            devices = await run_in_threadpool(devices_router.build_device_list, st)
            # La proxima difusion de cambios tambien cubrira lo que cambie (o se
            # retire) respecto a ESTA lista, sin mover la base de los demas.
            st.device_delta.note_hello(devices)
            await ws.send_json({"type": "hello", "data": {
                "devices": devices,
                "scanner": st.scanner.status,
                "rev": st.device_delta.rev,
            }})
            st.ws.mark_greeted(ws)
            while True:
                # Latido: el cliente envia "ping" periodicamente y necesita una
                # respuesta para distinguir un servidor vivo de una conexion que
                # murio en silencio (Wi-Fi caido, suspension). Sin contestar, el
                # panel se quedaba mostrando "en vivo" sobre datos congelados.
                message = await ws.receive_text()
                if message == "ping":
                    await ws.send_text("pong")
        except WebSocketDisconnect:
            await st.ws.disconnect(ws)
        except Exception:
            await st.ws.disconnect(ws)
        finally:
            if watcher is not None:
                watcher.cancel()

    # Dashboard estatico (montado al final para no tapar las rutas de la API)
    app.mount("/", _PanelStaticFiles(directory=cfg.dashboard_dir, html=True), name="dashboard")

    return app


LIMITATIONS_ES = [
    "El descubrimiento solo alcanza dispositivos del mismo segmento de red (misma LAN/Wi-Fi); no cruza VLANs.",
    "No detecta equipos si el router tiene aislamiento de clientes (AP client isolation) en el Wi-Fi.",
    "El escaneo puede ser parcial si el router usa ARP estatico o Dynamic ARP Inspection (redes gestionadas).",
    "El bloqueo activo usa ARP sobre IPv4 en el mismo segmento, requiere Npcap y ejecutar como administrador; "
    "no corta datos moviles, VPN ni trafico IPv6.",
    "Al eliminar una regla o cerrar la aplicacion se intenta restaurar inmediatamente la relacion ARP "
    "entre el dispositivo y el router.",
    "La deteccion de 'equipo caido' depende del intervalo de escaneo y del TTL en linea: una caida muy breve "
    "puede no registrarse.",
    "La defensa anti-spoofing vigila y alerta sobre la tabla ARP de ESTE equipo; no protege a terceros ni "
    "bloquea al atacante (es defensiva, no ofensiva).",
    "Las notificaciones y el test de velocidad requieren salida a internet; sin conexion, se registran los fallos.",
    "La identidad avanzada depende de lo que cada dispositivo publique por DNS-SD/mDNS, SSDP/UPnP, "
    "WS-Discovery/ONVIF, SNMP, NetBIOS, HTTP/TLS y servicios locales; una marca o una MAC por si solas no "
    "prueban el modelo exacto.",
    "La lista DHCP del Huawei es opcional y requiere credenciales locales. En el EG8145V5/NETLIFE2 "
    "la administracion usa HTTP sin cifrado; la aplicacion hace un solo intento explicito desde localhost "
    "y no guarda la contraseña en disco.",
    "El consumo por dispositivo requiere contadores reales y autenticados del router. Una PC conectada por "
    "cable no puede observar de forma fiable el trafico entre el router y los demas equipos.",
    "Las redes enrutadas (scan.routed_subnets) NO descubren equipos nuevos: solo refrescan la presencia "
    "de equipos que ya tienen una MAC real guardada. Detras de un router la MAC visible es la del propio "
    "router, y asignarsela a un cliente seria inventar un dato.",
    "Comprobar una red enrutada crea una ruta IPv4 TEMPORAL en Windows mientras la aplicacion esta abierta "
    "(requiere administrador) y la retira al salir. Sin routed_subnets configurado no se toca la tabla de "
    "rutas del sistema en ningun momento.",
    "El bloqueo de internet sigue funcionando solo dentro del propio segmento: alcanzar una red enrutada "
    "para comprobar presencia no convierte el corte ARP en control remoto.",
]


# Para servir con uvicorn en modo factory:  uvicorn api.app:create_app --factory
# El punto de entrada normal es main.py, que construye la app una sola vez.
