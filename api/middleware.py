"""Middlewares HTTP de transporte: compresion para la LAN y ETag en la API.

Los dos son ASGI puros (no BaseHTTPMiddleware) para no añadir una tarea ni una
cola por peticion, y no tocan el WebSocket.
"""
from __future__ import annotations

import hashlib

from starlette.middleware.gzip import GZipMiddleware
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


__all__ = ["LanGZipMiddleware", "ETagMiddleware"]
