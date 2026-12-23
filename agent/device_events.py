"""Hechos que se deducen comparando: que cambio en un equipo, dos equipos con la
misma IP y un bloqueado que volvio con otra direccion.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from db.repositories import (
    AlertRepository, DeviceProfileRepository, DeviceRepository, iso, parse_iso, storable_id,
)

from .en_palabras import minuscula
from .port_review import CERRADO, nombre_tecnico

log = logging.getLogger("lanmanager.events")

# --------------------------------------------------------------------------- #
# Cambios de identidad
# --------------------------------------------------------------------------- #
_CAMPOS = {"manufacturer": "manufacturer", "model": "model", "detected_type": "type"}


def puertos_desde(settings, puertos: Iterable[int], now: datetime) -> dict[int, datetime]:
    """{puerto: desde cuando lo prueba la app}. Al ampliar la lista de puertos, uno
    que siempre estuvo abierto no puede salir como «se abrio hoy»."""
    clave = "probe_ports_since"
    try:
        guardado = {int(p): parse_iso(t) for p, t in json.loads(settings.get(clave) or "{}").items()}
    except (TypeError, ValueError, AttributeError):
        guardado = {}
    salida = {int(p): guardado.get(int(p)) or now for p in puertos}
    if salida != guardado:
        settings.set(clave, json.dumps({p: iso(t) for p, t in salida.items()}))
    return salida


def cambios_de_perfil(antes: Optional[dict], ahora: dict, desde: Optional[dict[int, datetime]] = None
                      ) -> list[tuple[str, Optional[str], Optional[str]]]:
    """[(kind, antes, despues)]: solo lo que paso de un valor conocido a OTRO, y
    los puertos que se abren. Aprender algo nuevo no es un cambio del equipo.
    `desde`: ver puertos_desde()."""
    if not antes:
        return []
    salida = []
    for campo, kind in _CAMPOS.items():
        a, b = antes.get(campo), ahora.get(campo)
        x, y = str(a or "").casefold(), str(b or "").casefold()
        # «Camara IP» → «Camara IP PTZ» es el mismo equipo, mejor descrito.
        if x and y and x not in y and y not in x:
            salida.append((kind, str(a), str(b)))
    previos = {int(p) for p in antes.get("open_ports") or []}
    if previos:                       # sin puertos previos puede ser el primer sondeo
        visto = parse_iso(antes.get("last_identified"))
        salida += [("port_open", None, str(p))
                   for p in sorted({int(p) for p in ahora.get("open_ports") or []} - previos)
                   if desde is None or (visto and p in desde and desde[p] <= visto)]
    return salida


def guardar_cambios(c: sqlite3.Connection, device_id: int, cambios: Iterable[tuple],
                    now: datetime) -> int:
    n = 0
    for kind, antes, despues in cambios:
        # Un puerto que se pierde en un sondeo y vuelve en el siguiente no es
        # nuevo: solo se anota la primera vez que se ve.
        if kind == "port_open" and c.execute(
                "SELECT 1 FROM device_changes WHERE device_id = ? AND kind = ? AND after = ?",
                (device_id, kind, despues)).fetchone():
            continue
        n += c.execute(
            "INSERT INTO device_changes (device_id, timestamp, kind, before, after)"
            " SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM devices WHERE id = ?)",
            (device_id, iso(now), kind, antes, despues, device_id)).rowcount
    return n


# El fabricante y el tipo no los cambia el aparato: cambia lo que la app reconoce.
_RECONOCE = {"manufacturer": str, "type": minuscula}


def contar_cambios(cambios: list[dict], ficha: dict) -> list[dict]:
    """Los cambios (del mas nuevo al mas viejo) con {title, technical, severity, accepted, open_now, before_text, port}.

    `ficha`: la de sus puertos (`ports` y `closed`). Un puerto con riesgo que AHORA esta abierto lleva el mismo
    titulo que en Seguridad, y solo en su ultimo cambio: los de antes son historia, no un riesgo.
    """
    abiertos = {p["port"]: p for p in ficha["ports"]}
    cerrados = {p["port"] for p in ficha["closed"] if p["state"] == CERRADO}
    vistos: set = set()                   # puertos y clases de cambio de los que ya salió el último
    salida = []
    for c in cambios:
        mas = {"port": None, "title": "Cambió de modelo", "technical": None, "severity": None, "accepted": False,
               "open_now": None, "before_text": None}
        if c["kind"] in _RECONOCE:
            como = _RECONOCE[c["kind"]]
            # «Ahora» solo el último: los de antes ya no son verdad.
            mas.update(title=f"{'Se reconoció' if c['kind'] in vistos else 'Ahora se reconoce'} como {como(c['after'])}",
                       before_text=f"Antes, como {como(c['before'])}" if c["before"] else None)
            vistos.add(c["kind"])
        elif c["kind"] in ("port_open", "port_closed"):
            puerto, abrio = int(c["after"] or c["before"]), c["kind"] == "port_open"
            ahora = abiertos.get(puerto)
            mas.update(port=puerto, title=f"{'Abrió' if abrio else 'Cerró'} el puerto {puerto}",
                       technical=nombre_tecnico(puerto),
                       open_now=True if ahora else False if puerto in cerrados else None)
            if abrio and ahora and ahora["severity"] and puerto not in vistos:
                mas.update({k: ahora[k] for k in ("title", "technical", "severity", "accepted")})
            vistos.add(puerto)
        salida.append({**c, **mas})
    return salida


class DeviceChangeRepository:
    def __init__(self, db):
        self.db = db

    def for_device(self, device_id: int, limit: int = 100) -> list[dict]:
        if not storable_id(device_id):
            return []
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT id, timestamp, kind, before, after FROM device_changes"
                " WHERE device_id = ? ORDER BY timestamp DESC, id DESC LIMIT ?",
                (int(device_id), int(limit)))]

    def prune_older_than(self, days: int) -> int:
        limite = iso(datetime.now(timezone.utc) - timedelta(days=days))
        with self.db.connect() as c:
            # Los puertos vistos se conservan: son la memoria de "ya lo tenia".
            return c.execute("DELETE FROM device_changes WHERE timestamp < ? AND kind NOT IN ('port_open', 'port_closed')",
                             (limite,)).rowcount


# --------------------------------------------------------------------------- #
# Dos equipos con la misma IP
# --------------------------------------------------------------------------- #
class IpConflicts:
    """Detecta A→B→A en una IP en pocos minutos.

    A→B a secas es normal (el router le dio a B la IP que dejo A). Volver a A
    solo pasa si los dos la usan. Un repetidor Wi-Fi contesta por varias IP con
    su propia MAC: quien aparece en mas de una IP no cuenta.
    """
    VENTANA = 600.0

    def __init__(self):
        self._dueno: dict[str, list[tuple[str, float]]] = {}
        self._ips: dict[str, dict[str, float]] = {}

    def anotar(self, vistos: dict[str, str], mono: float, *,
               ignorar_macs: Iterable[str] = (), ignorar_ips: Iterable[str] = ()) -> list[tuple]:
        """`vistos` = {mac: ip} del ciclo. Devuelve [(ip, mac_a, mac_b)]."""
        ignorar_macs = {str(m).upper() for m in ignorar_macs}
        ignorar_ips = {str(i) for i in ignorar_ips}
        limite = mono - self.VENTANA
        for mac, ip in vistos.items():
            self._ips.setdefault(mac, {})[ip] = mono
        for mac in list(self._ips):
            self._ips[mac] = {ip: t for ip, t in self._ips[mac].items() if t >= limite}
            if not self._ips[mac]:
                del self._ips[mac]
        conflictos = []
        for mac, ip in vistos.items():
            if str(mac).upper() in ignorar_macs or ip in ignorar_ips:
                continue
            cadena = [x for x in self._dueno.get(ip, []) if x[1] >= limite]
            if not cadena or cadena[-1][0] != mac:
                cadena.append((mac, mono))
            else:
                cadena[-1] = (mac, mono)
            self._dueno[ip] = cadena[-3:]
            if len(cadena) >= 3 and cadena[-3][0] == mac and cadena[-2][0] != mac:
                otro = cadena[-2][0]
                if len(self._ips.get(mac, ())) < 2 and len(self._ips.get(otro, ())) < 2:
                    conflictos.append((ip, mac, otro))
                    self._dueno[ip] = cadena[-1:]      # el siguiente aviso exige otra vuelta
        # Dos MAC en la misma IP en el MISMO ciclo no hace falta que alternen.
        self._dueno = {ip: v for ip, v in self._dueno.items() if v and v[-1][1] >= limite}
        return conflictos


def avisar_conflicto(alerts: AlertRepository, c: sqlite3.Connection, ip: str,
                     a: dict, b: dict, now: datetime) -> Optional[str]:
    """Una alerta por IP y dia. Devuelve el texto si se creo."""
    if c.execute("SELECT 1 FROM alerts WHERE alert_type = 'ip_conflict' AND message LIKE ?"
                 " AND timestamp > ?",
                 (f"%dirección {ip}:%", iso(now - timedelta(hours=24)))).fetchone():
        return None
    nombre = lambda d: d.get("custom_name") or d.get("hostname") or d.get("mac")  # noqa: E731
    texto = (f"Dos equipos usan la misma dirección {ip}: '{nombre(a)}' ({a['mac']}) y '{nombre(b)}' "
             f"({b['mac']}). A los dos les fallará la conexión a ratos. Reinícialos; si uno tiene la IP "
             "puesta a mano, cámbiala o resérvala en el router.")
    alerts.add("ip_conflict", texto, device_id=a.get("id"), severity="warning", ts=now)
    return texto


# --------------------------------------------------------------------------- #
# Un equipo bloqueado que vuelve con otra direccion
# --------------------------------------------------------------------------- #
class BlockedReturns:
    """Un movil bloqueado que cambia su MAC privada entra como equipo nuevo y
    navega. Tras cada identificacion se mira si alguno nuevo es uno bloqueado."""
    CONFIANZA = 80
    RECIENTE = timedelta(hours=48)

    def __init__(self, db, *, notify: Callable[[str, str], None] = lambda t, m: None,
                 related: Optional[Callable] = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.devices, self.alerts = DeviceRepository(db), AlertRepository(db)
        self.profiles = DeviceProfileRepository(db)
        self._notify, self._related, self._now = notify, related, now
        self._candado = threading.Lock()

    def revisar(self, _ids: Optional[Iterable[int]] = None) -> list[dict]:
        with self._candado:
            return self._revisar()

    def _revisar(self) -> list[dict]:
        filas = {int(r["id"]): r for r in self.devices.all()}
        bloqueados = {i for i, r in filas.items() if r.get("is_blocked")}
        limite = iso(self._now() - self.RECIENTE)
        nuevos = {i for i, r in filas.items()
                  if i not in bloqueados and str(r.get("first_seen") or "") >= limite}
        if not bloqueados or not nuevos:
            return []
        related = self._related
        if related is None:
            from .identity_links import find_related as related
        hallados = []
        for grupo in related(list(filas.values()), self.profiles.map_all()) or []:
            if int(grupo.get("confidence") or 0) < self.CONFIANZA:
                continue
            ids = {int(i) for i in grupo.get("device_ids") or []}
            for nuevo in sorted(ids & nuevos):
                if filas[nuevo].get("device_type") == "Router / Gateway":
                    continue        # aconsejar que se bloquee dejaria la casa sin internet
                antiguo = next(iter(sorted(ids & bloqueados)), None)
                if antiguo is None or self.alerts.query(
                        limit=1, alert_types=["blocked_returned"], device_id=nuevo):
                    continue
                nombre = (filas[antiguo].get("custom_name") or filas[antiguo].get("hostname")
                          or filas[antiguo]["mac"])
                texto = (f"'{nombre}', que tienes bloqueado, parece haber vuelto con otra dirección "
                         f"({filas[nuevo]['mac']}, IP {filas[nuevo].get('ip') or 'desconocida'}) y navega sin "
                         "bloqueo. Los teléfonos cambian su dirección por privacidad. Si es él, bloquea "
                         "también este registro.")
                self.alerts.add("blocked_returned", texto, device_id=nuevo, severity="warning",
                                ts=self._now())
                self._notify("Un equipo bloqueado ha vuelto", texto)
                hallados.append({"device_id": nuevo, "blocked_id": antiguo})
        return hallados
