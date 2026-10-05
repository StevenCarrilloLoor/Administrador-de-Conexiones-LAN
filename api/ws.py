"""Gestor de conexiones WebSocket para el stream en vivo (/ws/live)."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any, Iterable

from fastapi import WebSocket

log = logging.getLogger("lanmanager.ws")


def encode(message: dict[str, Any]) -> str:
    """Mismo formato que `WebSocket.send_json` (compacto, UTF-8 sin escapar)."""
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False)


class ConnectionManager:
    # Un cliente que no acepta un mensaje en este plazo (pestaña congelada, Wi-Fi
    # caido sin cerrar el socket) se desconecta. Antes se enviaba en serie y un
    # solo cliente atascado retrasaba la difusion a todos los demas.
    SEND_TIMEOUT_SECONDS = 5.0

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Guarda el loop principal para poder difundir desde hilos (scanner)."""
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)
            total = len(self._clients)
        log.info("Cliente WS conectado (total=%d)", total)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)
            total = len(self._clients)
        log.info("Cliente WS desconectado (total=%d)", total)

    async def _send(self, ws: WebSocket, text: str) -> None:
        await asyncio.wait_for(ws.send_text(text), timeout=self.SEND_TIMEOUT_SECONDS)

    @staticmethod
    async def _close_quietly(ws: WebSocket) -> None:
        # Cerrar (1011) obliga al panel a reconectar y pedir el estado completo.
        # Solo descartarlo dejaba un socket que seguia contestando al ping pero
        # ya no recibia ninguna difusion: "en vivo" sobre datos congelados.
        try:
            await asyncio.wait_for(ws.close(code=1011), timeout=2.0)
        except Exception:
            pass

    async def _broadcast(self, message: dict[str, Any]) -> None:
        if not self._clients:
            return
        # Se serializa UNA vez para todos los clientes (send_json lo hacia por
        # cliente) y se envia en paralelo.
        text = encode(message)
        clients = list(self._clients)
        results = await asyncio.gather(
            *(self._send(ws, text) for ws in clients), return_exceptions=True,
        )
        dead = [ws for ws, result in zip(clients, results) if isinstance(result, BaseException)]
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)
            for ws in dead:
                await self._close_quietly(ws)
            log.info("Clientes WS descartados por no responder: %d", len(dead))

    def broadcast_threadsafe(self, message: dict[str, Any]) -> None:
        """Difunde desde un hilo distinto al del loop (lo usa el scanner)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(message), loop)
        except RuntimeError:
            # El loop ya se detuvo (apagado): no hay a quien difundir.
            pass
        except Exception:
            log.exception("No se pudo difundir por WS")

    @property
    def client_count(self) -> int:
        return len(self._clients)


class DeviceDeltaTracker:
    """Que dispositivos cambiaron desde la ultima difusion por WebSocket.

    Tras cada escaneo el panel volvia a pedir la lista ENTERA (155 KB con 96
    equipos) aunque no hubiera cambiado nada. Con esto el servidor difunde solo
    los equipos cuyo estado cambio, completos, para que el cliente los sustituya
    por id.

    Se ignoran los campos que cambian solos con el reloj o con cada escaneo sin
    aportar nada al panel: `last_seen` de un equipo que sigue en linea y la
    duracion de la sesion en curso (el cliente la calcula desde
    `connected_since`). Cuando un equipo se cae, `online` cambia y viaja entero,
    `last_seen` incluido.

    Garantia: cada difusion contiene, como minimo, todos los equipos que
    cambiaron desde la anterior. El instante base es la ultima difusion, nunca un
    saludo: si el saludo moviera la base, otro cliente ya conectado podria perder
    un cambio. Por eso la primera difusion tras arrancar puede llevar la lista
    entera, y una base vieja solo produce envios de mas, nunca de menos.
    """

    VOLATILE_FIELDS = frozenset({"last_seen", "current_session_seconds"})

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: dict[int, dict[str, Any]] = {}
        self.rev = 0

    def _firma(self, device: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in device.items() if k not in self.VOLATILE_FIELDS}

    def diff(self, devices: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
        """Devuelve {"rev", "changed", "removed"} o None si nada cambio."""
        with self._lock:
            nuevos = {int(device["id"]): device for device in devices}
            firmas = {device_id: self._firma(device) for device_id, device in nuevos.items()}
            changed = [nuevos[device_id] for device_id, firma in firmas.items()
                       if self._snapshot.get(device_id) != firma]
            removed = sorted(set(self._snapshot) - set(nuevos))
            self._snapshot = firmas
            if not changed and not removed:
                return None
            self.rev += 1
            return {"rev": self.rev, "changed": changed, "removed": removed}
