"""Fabrica de la aplicacion FastAPI.

Sirve la API REST, el WebSocket en vivo y el dashboard estatico desde el mismo
proceso (arquitectura agente + dashboard de la especificacion, seccion 2).
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from agent.arp_defense import ArpDefense
from agent.arp_cutter import ArpCutController
from agent.notifier import NotificationManager
from agent.oui import shared_lookup
from agent.platform_checks import check_capabilities
from agent.scanner_service import ScannerService
from agent.rule_enforcer import RuleEnforcer
from agent.identity_service import IdentityService
from agent.network_insights import DeviceHealthService, RouterMonitor
from agent.router_integration import RouterIdentityService
from agent.routed_presence import RoutedPresenceService, parse_routed_subnets
from db.backup import BackupService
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
from .logging_setup import setup_logging
from .middleware import ETagMiddleware, LanGZipMiddleware
from .routers import alerts as alerts_router
from .routers import auth as auth_router
from .routers import devices as devices_router
from .routers import network as network_router
from .routers import overview as overview_router
from .routers import rules as rules_router
from .routers import tools as tools_router
from .ws import ConnectionManager, DeviceDeltaTracker

# Rutas publicas (accesibles sin sesion): endpoints de auth, la pagina de login y
# su script. La lista es EXACTA para que un prefijo suelto como "/login" no deje
# accesible cualquier otra ruta que empiece igual.
_PUBLIC_PREFIXES = ("/api/auth/",)
_PUBLIC_EXACT: set[str] = {"/login", "/login.js"}

log = logging.getLogger("lanmanager.api")


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or Config.load()
    setup_logging(cfg.log_dir)
    log.info("Iniciando Administrador de Conexiones LAN")

    db = Database(cfg.db_path)
    db.init()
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
        if scan_enabled:
            log.info("Escaneo automatico iniciado")
        elif cfg.auto_scan:
            log.warning("Escaneo automatico NO iniciado: faltan requisitos "
                        "(ver /api/status). Instala Npcap y ejecuta como administrador.")
        try:
            yield
        finally:
            # shutdown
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
        version="2.0.0",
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
    st.db = db
    st.device_repo = DeviceRepository(db)
    st.profile_repo = DeviceProfileRepository(db)
    st.metric_repo = DeviceMetricRepository(db)
    st.event_repo = ConnectionEventRepository(db)
    st.daily_repo = DailyPresenceRepository(db)
    st.alert_repo = AlertRepository(db)
    st.rule_repo = RuleRepository(db)
    st.settings_repo = SettingsRepository(db)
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
    )
    st.health_service = DeviceHealthService(
        db, online_ttl=cfg.online_ttl,
        fallback_probe=st.routed_presence.probe_ip,
    )
    st.router_monitor = RouterMonitor()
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
    st.identity_service = IdentityService(
        db, online_ttl=cfg.online_ttl,
        router_clients_provider=st.router_identity.clients_by_mac,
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
        backup_service=st.backup,
    )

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

    # Middleware de autenticacion: protege API y dashboard. Deja pasar las rutas
    # publicas (login/setup/status y la pagina de login). [Fase 3]
    @app.middleware("http")
    async def _auth_guard(request: Request, call_next):
        if not cfg.auth_required:
            return await call_next(request)
        path = request.url.path
        if path in _PUBLIC_EXACT or any(path.startswith(p) for p in _PUBLIC_PREFIXES):
            return await call_next(request)
        token = request.cookies.get(COOKIE_NAME)
        if st.auth.verify_session_token(token):
            return await call_next(request)
        # No autenticado
        if path.startswith("/api") or path.startswith("/ws"):
            return JSONResponse({"detail": "No autenticado"}, status_code=401)
        return RedirectResponse(url="/login", status_code=302)

    # IMPORTANTE: este middleware se registra DESPUES del de autenticacion, y en
    # Starlette el ultimo en registrarse es el mas EXTERNO. Asi las cabeceras
    # tambien acompañan a las respuestas que el guardia corta antes de llegar a la
    # ruta (401 de la API y redireccion a /login), que si no saldrian desnudas.
    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", _CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=(), interest-cohort=()",
        )
        # El inventario de la red no debe quedar cacheado en disco por el navegador.
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Transporte (ASGI puro). El ultimo registrado es el mas externo: la GZip
    # comprime lo que ya lleva cabeceras y ETag, y el ETag se calcula sobre el
    # JSON sin comprimir (etiqueta debil, valida para cualquier codificacion).
    app.add_middleware(ETagMiddleware)
    app.add_middleware(LanGZipMiddleware)

    # Routers
    app.include_router(auth_router.router)
    app.include_router(devices_router.router)
    app.include_router(rules_router.router)
    app.include_router(alerts_router.router)
    app.include_router(network_router.router)
    app.include_router(overview_router.router)
    app.include_router(tools_router.router)

    @app.get("/api/status", tags=["status"])
    def status():
        caps = st.capabilities.as_dict()
        return {
            "app": "Administrador de Conexiones LAN",
            "version": app.version,
            "phase": 3,
            "capabilities": caps,
            "scanner": st.scanner.status,
            "rule_enforcement": st.rule_enforcer.status,
            "identity": st.identity_service.status,
            "router_identity": st.router_identity.status,
            "health": st.health_service.status,
            "counts": {
                "devices": st.device_repo.count(),
                "alerts_unack": st.alert_repo.unack_count(),
                "rules": st.rule_repo.count(),
            },
            "oui_prefixes": oui.size,
            "config": {
                "host": cfg.host, "port": cfg.port,
                "scan_interval": cfg.scan_interval, "online_ttl": cfg.online_ttl,
                "exposed_on_lan": cfg.exposed_on_lan,
                # Configurado en config.ini; si el equipo no puede escanear (falta
                # Npcap o privilegios) lo dice capabilities.can_scan.
                "auto_scan": bool(cfg.auto_scan),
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
        from fastapi.responses import FileResponse
        import os
        return FileResponse(os.path.join(cfg.dashboard_dir, "login.html"))

    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket):
        # Autenticacion del WebSocket por cookie (el middleware HTTP no cubre WS).
        if cfg.auth_required and not st.auth.verify_session_token(ws.cookies.get(COOKIE_NAME)):
            await ws.close(code=1008)  # policy violation
            return
        await st.ws.connect(ws)
        try:
            # Estado inicial al conectar: la MISMA lista que GET /api/devices, en
            # un solo salto al threadpool (SQLite bloquea). Antes eran cinco
            # saltos y se omitian las redes enrutadas. [M4]
            devices = await run_in_threadpool(devices_router.build_device_list, st)
            await ws.send_json({"type": "hello", "data": {
                "devices": devices,
                "scanner": st.scanner.status,
                "rev": st.device_delta.rev,
            }})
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

    # Dashboard estatico (montado al final para no tapar las rutas de la API)
    app.mount("/", StaticFiles(directory=cfg.dashboard_dir, html=True), name="dashboard")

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
