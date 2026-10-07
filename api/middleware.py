"""Middlewares HTTP de transporte: compresion para la LAN, ETag en la API, HEAD,
tope del cuerpo y rechazo de peticiones lanzadas desde otra web.

Son ASGI puros (no BaseHTTPMiddleware) para no añadir una tarea ni una cola por
peticion. Solo la comprobacion de origen mira tambien el WebSocket.
"""
from __future__ import annotations

import hashlib
import logging
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_log = logging.getLogger("lanmanager.api")


class LanGZipMiddleware:
    """GZip para clientes de la LAN; sin compresion para la propia PC.

    La lista de dispositivos ocupa ~155 KB con 96 equipos y viaja tras cada
    escaneo; comprimida (nivel 5) queda en ~11 KB, lo que importa a un movil por
    Wi-Fi. En 127.0.0.1 no hay red que ahorrar y comprimir solo costaria CPU
    (~1,3 ms por lista), asi que esas peticiones pasan tal cual.
    """

    def __init__(self, app: ASGIApp, *, minimum_size: int = 1024,
                 compresslevel: int = 5) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size,
                                   compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        if client and str(client[0]) in _LOOPBACK:
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)


def _etag_values(header: str) -> set[str]:
    """Etiquetas de If-None-Match normalizadas (comparacion debil, RFC 9110)."""
    valores = set()
    for parte in header.split(","):
        parte = parte.strip()
        if parte.startswith("W/"):
            parte = parte[2:]
        if parte:
            valores.add(parte)
    return valores


class ETagMiddleware:
    """ETag debil en las respuestas JSON 200 de GET /api/* y 304 si no cambiaron.

    Sirve a los clientes que reenvian la etiqueta en `If-None-Match` (guiones,
    monitores): si la respuesta no cambio, reciben 304 sin cuerpo. El panel NO
    la reenvia y el navegador tampoco revalida por su cuenta (la API responde
    `no-store` para no dejar el inventario en disco), asi que al panel no le
    ahorra nada. Ademas la etiqueta cubre el cuerpo entero, campos que cambian con
    el reloj incluidos: en cuanto hay un equipo en linea, `current_session_seconds`
    hace que GET /api/devices cambie de etiqueta cada segundo y no de 304. La
    exportacion queda fuera (son descargas) y una respuesta mayor que `max_body`
    pasa sin etiqueta.
    """

    def __init__(self, app: ASGIApp, *, prefix: str = "/api/",
                 exclude: tuple[str, ...] = ("/api/export/", "/api/auth/"),
                 max_body: int = 8 * 1024 * 1024) -> None:
        self.app = app
        self.prefix = prefix
        self.exclude = exclude
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") != "GET"
                or not path.startswith(self.prefix) or path.startswith(self.exclude)):
            await self.app(scope, receive, send)
            return

        if_none_match = ""
        for name, value in scope.get("headers") or []:
            if name == b"if-none-match":
                if_none_match = value.decode("latin-1")
                break

        start: Message | None = None
        chunks: list[bytes] = []
        size = 0
        passthrough = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start, size, passthrough
            if passthrough:
                await send(message)
                return
            if message["type"] == "http.response.start":
                start = message
                headers = {k.lower(): v for k, v in message.get("headers") or []}
                content_type = headers.get(b"content-type", b"")
                if (message.get("status") != 200
                        or not content_type.startswith(b"application/json")
                        or b"content-encoding" in headers):
                    passthrough = True
                    await send(message)
                return
            if message["type"] != "http.response.body":
                await send(message)
                return
            body = message.get("body", b"")
            chunks.append(body)
            size += len(body)
            if size > self.max_body:
                # Demasiado grande para retenerla: se entrega tal cual.
                passthrough = True
                await send(start)
                await send({"type": "http.response.body", "body": b"".join(chunks),
                            "more_body": message.get("more_body", False)})
                return
            if message.get("more_body", False):
                return
            completo = b"".join(chunks)
            etag = 'W/"' + hashlib.blake2b(completo, digest_size=12).hexdigest() + '"'
            headers = [(k, v) for k, v in start.get("headers") or []
                       if k.lower() != b"etag"]
            headers.append((b"etag", etag.encode("latin-1")))
            if if_none_match and (etag[2:] in _etag_values(if_none_match)
                                  or if_none_match.strip() == "*"):
                # 304: mismas cabeceras (seguridad, no-store) sin cuerpo ni tipo.
                headers = [(k, v) for k, v in headers
                           if k.lower() not in (b"content-length", b"content-type")]
                await send({"type": "http.response.start", "status": 304,
                            "headers": headers})
                await send({"type": "http.response.body", "body": b""})
                return
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": completo})

        await self.app(scope, receive, send_wrapper)


class HeadAsGetMiddleware:
    """HEAD sobre /api/* se atiende como el GET de la misma ruta, sin cuerpo.

    Starlette añade HEAD a sus rutas GET, pero las de FastAPI solo declaran GET:
    un HEAD no casaba con ninguna, caia en los estaticos montados en "/" y daba
    404 en una ruta que funciona (un monitor veia "no existe"). Declarar HEAD en
    cada ruta ensuciaria /openapi.json; aqui se cambia el metodo en una COPIA del
    scope (el servidor sigue sabiendo que es HEAD) y se descarta el cuerpo, con
    las mismas cabeceras que tendria el GET.
    """

    def __init__(self, app: ASGIApp, *, prefix: str = "/api/") -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or scope.get("method") != "HEAD"
                or not scope.get("path", "").startswith(self.prefix)):
            await self.app(scope, receive, send)
            return
        scope = dict(scope)
        scope["method"] = "GET"

        async def send_without_body(message: Message) -> None:
            if message["type"] == "http.response.body":
                if message.get("more_body", False):
                    return
                message = {"type": "http.response.body", "body": b"", "more_body": False}
            await send(message)

        await self.app(scope, receive, send_without_body)


# Tope del cuerpo de una peticion. Lo mas grande que envia el panel es la
# importacion de etiquetas: 1 MB de CSV en base64 dentro de un JSON (~1,4 MB).
MAX_REQUEST_BODY = 2 * 1024 * 1024
_TOO_LARGE_DETAIL = "La petición es demasiado grande (máximo 2 MB)."


class BodySizeLimitMiddleware:
    """413 para los cuerpos de peticion de mas de `max_body` bytes.

    Sin tope, un cuerpo de 40 MB se leia, se analizaba en el bucle de eventos
    (19 s con el servidor entero parado) y el 422 lo devolvia entero. Se mira el
    Content-Length y, si no lo hay (chunked), se cuentan los trozos al leerlos.
    """

    def __init__(self, app: ASGIApp, *, max_body: int = MAX_REQUEST_BODY) -> None:
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = 0
                if declared > self.max_body:
                    response = JSONResponse({"detail": _TOO_LARGE_DETAIL}, status_code=413)
                    await response(scope, receive, send)
                    return
                break

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body:
                    # La ruta esta leyendo el cuerpo: FastAPI deja pasar la
                    # HTTPException y ExceptionMiddleware responde el 413.
                    raise HTTPException(status_code=413, detail=_TOO_LARGE_DETAIL)
            return message

        await self.app(scope, limited_receive, send)


_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _host_port(netloc: str, scheme: str) -> tuple[str, int] | None:
    """(host, puerto) de un `host[:puerto]`, con el puerto por defecto del esquema."""
    try:
        parts = urlsplit("//" + netloc)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        port = 443 if scheme in ("https", "wss") else 80
    return host, port


def origin_allowed(scope: Scope) -> bool:
    """False si la peticion la lanza otra web desde el navegador.

    Otra web es: `Sec-Fetch-Site: cross-site`, o un `Origin` cuyo host:puerto no
    es el de `Host` (incluido `Origin: null`, el de un iframe aislado o un
    archivo local). Sin `Origin` (curl, guiones, el propio lanzador) se permite:
    los navegadores siempre lo mandan en estos metodos y en el WebSocket.
    """
    origin = host = fetch_site = None
    for name, value in scope.get("headers") or []:
        if name == b"origin" and origin is None:
            origin = value.decode("latin-1").strip()
        elif name == b"host" and host is None:
            host = value.decode("latin-1").strip()
        elif name == b"sec-fetch-site" and fetch_site is None:
            fetch_site = value.decode("latin-1").strip().lower()
    if fetch_site == "cross-site":
        return False
    if origin is None:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc or not host:
        return False
    requested = _host_port(parts.netloc, parts.scheme)
    served = _host_port(host, scope.get("scheme", "http"))
    return requested is not None and requested == served


class OriginCheckMiddleware:
    """403 a lo que otra web abierta en el navegador lanza contra la aplicacion.

    El JSON obligatorio solo protegia las rutas con cuerpo: un POST sin cuerpo
    (bloquear, escanear, fijar la ARP...) se podia disparar con un formulario o
    un fetch no-cors, y el WebSocket (que no pasa por CORS) entregaba el
    inventario a cualquier pagina. Se comprueba en los metodos que cambian algo
    y en el saludo del WebSocket, con y sin autenticacion.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "websocket" and not origin_allowed(scope):
            _log.warning("WebSocket rechazado: origen ajeno %r", _origin_of(scope))
            # Cerrar antes de aceptar hace que el servidor responda 403.
            await send({"type": "websocket.close", "code": 1008})
            return
        if (kind == "http" and scope.get("method") in _UNSAFE_METHODS
                and not origin_allowed(scope)):
            _log.warning("Peticion %s %s rechazada: origen ajeno %r",
                         scope.get("method"), scope.get("path"), _origin_of(scope))
            response = JSONResponse(
                {"detail": "Petición rechazada: no viene de esta aplicación (Origin ajeno)."},
                status_code=403,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _origin_of(scope: Scope) -> str | None:
    for name, value in scope.get("headers") or []:
        if name == b"origin":
            return value.decode("latin-1")[:200]
    return None


__all__ = [
    "LanGZipMiddleware", "ETagMiddleware", "HeadAsGetMiddleware",
    "BodySizeLimitMiddleware", "OriginCheckMiddleware", "origin_allowed",
    "MAX_REQUEST_BODY",
]
