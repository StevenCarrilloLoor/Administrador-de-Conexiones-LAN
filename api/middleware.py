"""Middlewares HTTP de transporte: compresion para la LAN, ETag en la API, HEAD
y tope del cuerpo.

Son ASGI puros (no BaseHTTPMiddleware) para no añadir una tarea ni una cola por
peticion, y no tocan el WebSocket.
"""
from __future__ import annotations

import hashlib

from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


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

    El navegador no reutiliza nada por su cuenta (la API responde `no-store` para
    no dejar el inventario en disco): el panel guarda la etiqueta y la reenvia en
    `If-None-Match`. Si la respuesta no cambio, recibe 304 sin cuerpo y puede
    ahorrarse volver a interpretar y pintar. La exportacion queda fuera (son
    descargas) y una respuesta mayor que `max_body` pasa sin etiqueta.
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


__all__ = [
    "LanGZipMiddleware", "ETagMiddleware", "HeadAsGetMiddleware",
    "BodySizeLimitMiddleware", "MAX_REQUEST_BODY",
]
