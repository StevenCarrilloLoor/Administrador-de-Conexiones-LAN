"""Gestor de conexiones WebSocket para el stream en vivo (/ws/live)."""
from __future__ import annotations

import asyncio
import hashlib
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

    # Codigo de cierre cuando la sesion de la conexion deja de valer (logout,
    # cambio de contraseña): "policy violation", el mismo que en el saludo.
    SESSION_CLOSE_CODE = 1008
    # Cada cuanto revalida su sesion una conexion abierta (caducidad, revocacion
    # hecha desde otro proceso). Logout y cambio de contraseña cierran al momento.
    SESSION_RECHECK_SECONDS = 60.0

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        # Sesion con la que se abrio cada conexion (None sin autenticacion).
        self._sessions: dict[WebSocket, str | None] = {}
        # Conexiones que ya recibieron su saludo (ver broadcast_state_threadsafe).
        self._greeted: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Guarda el loop principal para poder difundir desde hilos (scanner)."""
        self._loop = loop

    async def connect(self, ws: WebSocket, session: str | None = None) -> None:
        await ws.accept()
        if self._loop is None:
            # Sin lifespan (pruebas en proceso) el loop se conoce aqui.
            self._loop = asyncio.get_running_loop()
        async with self._lock:
            self._clients.add(ws)
            self._sessions[ws] = session
            total = len(self._clients)
        log.info("Cliente WS conectado (total=%d)", total)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)
            self._greeted.discard(ws)
            self._sessions.pop(ws, None)
            total = len(self._clients)
        log.info("Cliente WS desconectado (total=%d)", total)

    async def close_sessions(self, sessions: set[str] | None = None) -> int:
        """Cierra (1008) las conexiones de esas sesiones, o todas con None.

        Antes la cookie solo se comprobaba al abrir el WebSocket: tras un logout o
        un cambio de contraseña, la conexion ya abierta seguia recibiendo el
        inventario. Devuelve cuantas se cerraron.
        """
        async with self._lock:
            victims = [ws for ws in self._clients
                       if sessions is None or self._sessions.get(ws) in sessions]
            for ws in victims:
                self._clients.discard(ws)
                self._greeted.discard(ws)
                self._sessions.pop(ws, None)
        for ws in victims:
            try:
                await asyncio.wait_for(ws.close(code=self.SESSION_CLOSE_CODE), timeout=2.0)
            except Exception:
                pass
        if victims:
            log.info("Conexiones WS cerradas por fin de sesion: %d", len(victims))
        return len(victims)

    def close_sessions_threadsafe(self, sessions: set[str] | None = None,
                                  wait_seconds: float = 3.0) -> int:
        """`close_sessions` desde un hilo (las rutas sincronas corren en el pool).

        Espera a que terminen los cierres (con tope) para que, cuando la ruta
        responda, esas conexiones ya esten cerradas. Desde el propio loop no se
        puede esperar: solo se programa.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return 0
        try:
            future = asyncio.run_coroutine_threadsafe(self.close_sessions(sessions), loop)
        except RuntimeError:
            return 0
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            return 0
        try:
            return future.result(timeout=wait_seconds)
        except Exception:
            log.warning("No se pudieron cerrar a tiempo las conexiones WS de la sesion")
            return 0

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

    def mark_greeted(self, ws: WebSocket) -> None:
        """El saludo de esta conexion ya salio: puede recibir avisos de estado."""
        if ws in self._clients:
            self._greeted.add(ws)

    async def _broadcast(self, message: dict[str, Any], solo_saludados: bool = False) -> None:
        destino = self._greeted if solo_saludados else self._clients
        if not destino:
            return
        # Se serializa UNA vez para todos los clientes (send_json lo hacia por
        # cliente) y se envia en paralelo.
        text = encode(message)
        clients = list(destino)
        results = await asyncio.gather(
            *(self._send(ws, text) for ws in clients), return_exceptions=True,
        )
        dead = [ws for ws, result in zip(clients, results) if isinstance(result, BaseException)]
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)
                    self._greeted.discard(ws)
                    self._sessions.pop(ws, None)
            for ws in dead:
                await self._close_quietly(ws)
            log.info("Clientes WS descartados por no responder: %d", len(dead))

    def broadcast_state_threadsafe(self, message: dict[str, Any]) -> None:
        """Difunde un aviso de ESTADO (internet, velocidad) a quien ya fue saludado.

        El saludo es siempre lo primero que recibe un cliente. Un cambio del
        inventario no se puede perder y por eso va a todos; un estado se repite
        solo y el panel lo pide al conectar.
        """
        self.broadcast_threadsafe(message, solo_saludados=True)

    def broadcast_threadsafe(self, message: dict[str, Any], *,
                             solo_saludados: bool = False) -> None:
        """Difunde desde un hilo distinto al del loop (lo usa el scanner)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(message, solo_saludados), loop)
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

    Los saludos enviados desde la ultima difusion cuentan como bases ADICIONALES
    (`note_hello`), sin mover el rev ni la base comun: la siguiente difusion
    tambien cubre lo que cambio respecto a cada uno. Sin esto, la primera tras
    arrancar no podia anunciar ningun equipo retirado (la base estaba vacia) y un
    equipo olvidado se quedaba como fantasma en los paneles abiertos.
    """

    VOLATILE_FIELDS = frozenset({"last_seen", "current_session_seconds"})
    # Saludos que se recuerdan entre dos difusiones. Pasado el tope (muchas
    # reconexiones sin escaneo), la siguiente difusion manda todos los equipos:
    # envios de mas, nunca de menos.
    MAX_HELLO_BASES = 16

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # De cada equipo se guarda solo una huella de su firma (16 bytes): con
        # la firma entera, 16 saludos sin escaneo entre medias retenian 16 copias
        # del inventario (unos 2,4 KB por equipo y copia; 77 MB con 2000 equipos).
        self._snapshot: dict[int, bytes] = {}
        self._hello_bases: list[dict[int, bytes]] = []
        self._hello_ids: set[int] = set()
        self._hello_overflow = False
        self.rev = 0

    def _firma(self, device: dict[str, Any]) -> bytes:
        estable = {k: v for k, v in device.items() if k not in self.VOLATILE_FIELDS}
        texto = json.dumps(estable, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.blake2b(texto.encode("utf-8", "surrogatepass"), digest_size=16).digest()

    def note_hello(self, devices: Iterable[dict[str, Any]]) -> None:
        """Anota la lista que un cliente acaba de recibir en su saludo."""
        with self._lock:
            firmas = {int(device["id"]): self._firma(device) for device in devices}
            self._hello_ids.update(firmas)
            if len(self._hello_bases) < self.MAX_HELLO_BASES:
                self._hello_bases.append(firmas)
            else:
                self._hello_overflow = True

    def diff(self, devices: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
        """Devuelve {"rev", "changed", "removed"} o None si nada cambio."""
        with self._lock:
            nuevos = {int(device["id"]): device for device in devices}
            firmas = {device_id: self._firma(device) for device_id, device in nuevos.items()}
            bases = [self._snapshot, *self._hello_bases]
            changed = [nuevos[device_id] for device_id, firma in firmas.items()
                       if self._hello_overflow
                       or any(base.get(device_id) != firma for base in bases)]
            removed = sorted((set(self._snapshot) | self._hello_ids) - set(nuevos))
            self._snapshot = firmas
            self._hello_bases = []
            self._hello_ids = set()
            self._hello_overflow = False
            if not changed and not removed:
                return None
            self.rev += 1
            return {"rev": self.rev, "changed": changed, "removed": removed}
