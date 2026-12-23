"""El router como fuente: ultima lectura UPnP y consumo total de la casa.

El consumo POR EQUIPO no se puede saber desde una PC de la red: solo el router ve
todo el trafico. Lo que si cuenta (si tiene UPnP) es el total, y de ahi sale cuanto
se esta usando ahora.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from db.repositories import iso, parse_iso

from .router_upnp import RouterUpnp, avance, clave_de_regla

FUENTE = "igd"
TRAMOS_MAX = 336            # el numero de tramos llega en la peticion: aqui tiene tope
HUECO_MAX = 300.0          # entre dos lecturas mas separadas no se reparte el consumo


class RouterService:
    def __init__(self, db, *, router_ip: Callable[[], Optional[str]], activo: Callable[[], bool],
                 upnp: Optional[RouterUpnp] = None, retention_days: int = 7,
                 clave: Optional[Callable[[], Optional[str]]] = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.db, self.upnp = db, upnp or RouterUpnp()
        self._router_ip, self._activo, self._now = router_ip, activo, now
        # Que router es, no solo su IP: medio mundo usa 192.168.1.1 y restar los
        # contadores de dos aparatos distintos inventa cientos de GB. Se guarda en
        # la columna `router_ip` de las muestras.
        self._clave = clave or router_ip
        self.retention_days = retention_days
        self._candado = threading.Lock()
        self._ultima: Optional[dict] = None
        self._ultima_de: Optional[str] = None

    def router_ip(self) -> Optional[str]:
        return self._router_ip()

    @property
    def ultima(self) -> Optional[dict]:
        """Lo ultimo que conto el router de ahora. `failed_at`: si despues se le pregunto y no contesto, cuando."""
        return self._ultima if self._ultima and self._ultima_de == self._clave() else None

    def leer(self) -> dict:
        """Le pregunta y devuelve lo que contesta AHORA. `ultima` conserva ademas lo que no quiso repetir."""
        ip = self._router_ip()
        if not ip:
            return {"available": None, "router_ip": None, "mappings": [], "external_ip": None,
                    "read_at": None, "wan_status": None, "uptime_seconds": None, "complete": True}
        with self._candado:
            antes, clave = self.ultima, self._clave()
            nueva = {**self.upnp.leer(ip), "read_at": iso(self._now()), "failed_at": None}
            # Preguntar tarda segundos: hasta tener la respuesta, lo de otro router no puede pasar por lo de este.
            self._ultima_de = None
            self._ultima = self._sin_olvidar(antes, nueva)
            self._ultima_de = clave
            return nueva

    @staticmethod
    def _sin_olvidar(antes: Optional[dict], nueva: dict) -> dict:
        """Que el router calle no cierra nada: lo que dejaba entrar se sigue enseñando, con la hora en que lo dijo."""
        if not antes or not antes["available"]:
            return nueva
        if not nueva["available"]:
            return {**antes, "failed_at": nueva["read_at"]}
        if nueva["complete"]:
            return nueva
        contadas = {clave_de_regla(m) for m in nueva["mappings"]}
        return {**nueva, "mappings": nueva["mappings"] + [
            {**m, "read_at": m.get("read_at") or antes["read_at"], "failed_at": nueva["read_at"]}
            for m in antes["mappings"] if clave_de_regla(m) not in contadas]}

    def olvidar(self, clave: str) -> bool:
        """El dueño miró en el router y esa regla ya no está. Solo si el router dejó de contarla: si contesta, manda él.

        Hace falta porque la propia app aconseja apagar UPnP, y con UPnP apagado el router no vuelve a contestar nunca.
        """
        with self._candado:
            igd = self.ultima
            quedan = [m for m in (igd or {}).get("mappings", ()) if clave_de_regla(m) != clave
                      or not (m.get("failed_at") or igd.get("failed_at"))]
            if igd is None or len(quedan) == len(igd["mappings"]):
                return False
            self._ultima = {**igd, "mappings": quedan}
            return True

    # -- consumo total ------------------------------------------------------------
    def muestrear(self) -> Optional[tuple[int, int]]:
        """La llama el planificador cada minuto; apagado, no pregunta nada."""
        ip = self._router_ip() if self._activo() else None
        datos = self.upnp.contadores(ip) if ip else None
        if datos:
            with self.db.connect() as c:
                c.execute("INSERT INTO router_traffic_samples (timestamp, rx_bytes, tx_bytes, source, router_ip)"
                          " VALUES (?, ?, ?, ?, ?)", (iso(self._now()), *datos, FUENTE, self._clave()))
        return datos

    def consumo(self, hours: int = 24, buckets: int = 96) -> dict:
        ahora, clave = self._now(), self._clave()
        buckets = min(buckets, TRAMOS_MAX)
        inicio = ahora - timedelta(hours=hours)
        with self.db.connect() as c:
            filas = [dict(r) for r in c.execute(
                "SELECT timestamp, rx_bytes, tx_bytes FROM router_traffic_samples"
                " WHERE source = ? AND router_ip = ? AND timestamp >= ? ORDER BY timestamp",
                (FUENTE, clave, iso(inicio)))]
        ancho = hours * 3600 / buckets
        cubos = [{"t": iso(inicio + timedelta(seconds=ancho * i)), "down_bytes": None, "up_bytes": None}
                 for i in range(TRAMOS_MAX)][:buckets]
        total: list[Optional[int]] = [None, None]     # None: ningun tramo se pudo restar
        actual = None
        for a, b in zip(filas, filas[1:]):
            ta, tb = parse_iso(a["timestamp"]), parse_iso(b["timestamp"])
            seg = (tb - ta).total_seconds()
            baja, sube = (avance(a[k], b[k], seg) for k in ("rx_bytes", "tx_bytes"))
            actual = None
            if seg <= 0 or baja is None or sube is None:
                continue                       # el router se reinicio: ese tramo no se sabe
            total = [(total[0] or 0) + baja, (total[1] or 0) + sube]
            if seg <= HUECO_MAX:
                cubo = cubos[min(buckets - 1, int((tb - inicio).total_seconds() // ancho))]
                cubo["down_bytes"] = (cubo["down_bytes"] or 0) + baja
                cubo["up_bytes"] = (cubo["up_bytes"] or 0) + sube
                if (ahora - tb).total_seconds() <= HUECO_MAX:
                    actual = {"down_mbps": round(baja * 8 / seg / 1e6, 2),
                              "up_mbps": round(sube * 8 / seg / 1e6, 2), "at": b["timestamp"]}
        return {"enabled": bool(self._activo()), "now": actual, "hours": hours, "points": cubos,
                "bucket_seconds": ancho, "down_bytes": total[0], "up_bytes": total[1]}

    def prune(self) -> int:
        with self.db.connect() as c:
            return c.execute("DELETE FROM router_traffic_samples WHERE timestamp < ?",
                             (iso(self._now() - timedelta(days=self.retention_days)),)).rowcount
