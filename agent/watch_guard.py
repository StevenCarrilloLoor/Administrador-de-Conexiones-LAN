"""Vigilados por ESTADO: lo que el aviso por transicion no puede ver.

`ScannerService._process_down_alerts` avisa cuando ve a un vigilado irse. Eso deja
fuera al que ya no estaba al abrir la app, al que cayo mientras la PC dormia y al
que cae otra vez justo despues de volver. Aqui se mira en cada ciclo como ESTA
cada vigilado y se guarda la incidencia abierta en la base, asi que reiniciar la
app ni la repite ni la olvida; al volver el equipo, la misma alerta dice cuanto
estuvo fuera.

Solo se afirma una ausencia en la red fisica donde se vio al equipo (con otra red,
o a ciegas, no se sabe nada) y nunca de lo que sale de casa con su dueno.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional

from db.repositories import iso, parse_iso

from .internet_monitor import duracion
from .nombres import en_un_aviso

CAIDA, INESTABLE = "caida", "inestable"
# Ausencia continua y comprobada para avisar de quien NO se vio irse (al abrir la
# app, al volver a casa, tras despertar la PC). Mas larga que la gracia de una
# caida vista: en los primeros minutos muchos equipos aun no han contestado.
MIN_AUSENCIA = 600.0
BAJAS_INESTABLE = 6
VENTANA_INESTABLE = timedelta(hours=6)

_VIAJA = re.compile(r"m[oó]vil|tel[eé]fono|celular|smartphone|iphone|ipad|tablet|reloj|watch|"
                    r"port[aá]til|laptop|notebook|macbook|auricular", re.I)


def viaja(tipo: object, mac_privada: object = False) -> bool:
    """Si el equipo sale de casa con alguien: que no este no es una averia."""
    texto = str(tipo or "")
    if re.search(r"tel[eé]fono ip|voip|videoportero", texto, re.I):
        return False
    return bool(_VIAJA.search(texto)) or (bool(mac_privada) and not texto.strip())


def _hora(d: Optional[datetime], ahora: datetime, tz=None) -> str:
    if d is None:
        return "hora desconocida"
    local, hoy = d.astimezone(tz), ahora.astimezone(tz)
    if local.date() == hoy.date():
        return f"hoy a las {local:%H:%M}"
    if local.date() == (hoy - timedelta(days=1)).date():
        return f"ayer a las {local:%H:%M}"
    return f"el {local:%d/%m} a las {local:%H:%M}"


def abrir(c: sqlite3.Connection, device_id: int, kind: str, *, since: datetime,
          now: datetime, alert_id: Optional[int]) -> None:
    """Abre la incidencia; si ya hay una igual abierta no hace nada."""
    c.execute(
        "INSERT INTO watch_incidents (device_id, kind, since, detected_at, alert_id)"
        " SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM devices WHERE id = ?)"
        " AND NOT EXISTS (SELECT 1 FROM watch_incidents"
        "   WHERE device_id = ? AND kind = ? AND ended_at IS NULL)",
        (int(device_id), kind, iso(since), iso(now), alert_id, int(device_id), int(device_id), kind))


def abiertas(c: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in c.execute(
        "SELECT i.*, d.mac FROM watch_incidents i JOIN devices d ON d.id = i.device_id"
        " WHERE i.ended_at IS NULL")]


class WatchGuard:
    def __init__(self, *, grace: float = 0, rearm: float = 0, local_tz=None):
        self.umbral = max(float(grace), MIN_AUSENCIA)
        self.umbral_repetida = max(float(rearm), MIN_AUSENCIA)
        self.local_tz = local_tz
        # {mac: desde cuando se comprueba, sin huecos, que no esta}
        self.ausentes: dict[str, datetime] = {}

    def evaluar(self, c: sqlite3.Connection, alerts, *, now: datetime, vistos: set[str],
                en_linea: set[str], pendientes: Iterable[str], avisados: Iterable[str],
                tras_hueco: bool, demostrable: Callable[[dict], bool]) -> tuple[dict, list]:
        """Un ciclo. Devuelve (ausentes nuevos, avisos) sin tocar su propio estado:
        quien llama lo aplica solo si la transaccion se confirma."""
        ausentes = {} if tras_hueco else dict(self.ausentes)
        avisos: list[tuple[str, str]] = []
        filas = [dict(r) for r in c.execute(
            "SELECT d.id, d.mac, d.ip, d.vendor, d.hostname, d.custom_name, d.custom_type, d.device_type,"
            " d.is_random_mac, d.last_seen, p.detected_type FROM devices d"
            " LEFT JOIN device_profiles p ON p.device_id = d.id WHERE d.is_watched = 1")]
        incidencias = {(i["device_id"], i["kind"]): i for i in abiertas(c)}
        vigilados = {f["id"] for f in filas}
        for (device_id, _), i in incidencias.items():
            if device_id not in vigilados:
                self._cerrar(c, i, now)               # se dejo de vigilar: sin aviso
        pendientes, avisados = set(pendientes), set(avisados)
        for f in filas:
            mac = str(f["mac"])
            tipo = f["custom_type"] or f["detected_type"] or f["device_type"]
            nombre = en_un_aviso({**f, "device_type": tipo})
            caida = incidencias.get((f["id"], CAIDA))
            if mac in vistos:
                ausentes.pop(mac, None)
                if caida:
                    avisos += self._volvio(c, caida, nombre, now, tras_hueco)
            elif caida or mac in pendientes:
                pass                                   # ya avisado, o en su margen
            elif mac in en_linea or viaja(tipo, f["is_random_mac"]) or not demostrable(f):
                ausentes.pop(mac, None)
            else:
                desde = ausentes.setdefault(mac, now)
                limite = self.umbral_repetida if mac in avisados else self.umbral
                if (now - desde).total_seconds() >= limite:
                    visto = parse_iso(f["last_seen"])
                    texto = (f"El equipo vigilado '{nombre}' ({mac}) no está en la red. Se vio por "
                             f"última vez {_hora(visto, now, self.local_tz)}.")
                    alerta = alerts.add("device_down", texto, device_id=f["id"],
                                        severity="warning", ts=now)
                    abrir(c, f["id"], CAIDA, since=visto or desde, now=now, alert_id=alerta)
                    avisos.append(("Equipo vigilado caido", texto))
                    ausentes.pop(mac, None)
            if not viaja(tipo, f["is_random_mac"]):
                avisos += self._inestable(c, alerts, f, nombre, incidencias, now,
                                          presente=mac in vistos and not tras_hueco)
        macs = {str(f["mac"]) for f in filas}
        return {m: d for m, d in ausentes.items() if m in macs}, avisos

    @staticmethod
    def _cerrar(c: sqlite3.Connection, i: dict, now: datetime) -> None:
        c.execute("UPDATE watch_incidents SET ended_at = ? WHERE id = ?", (iso(now), i["id"]))

    @staticmethod
    def _anadir(c: sqlite3.Connection, alert_id: Optional[int], frase: str) -> None:
        if alert_id is not None:
            c.execute("UPDATE alerts SET message = message || ? WHERE id = ?",
                      (" " + frase, int(alert_id)))

    @staticmethod
    def _sin_huecos(c: sqlite3.Connection, desde: str) -> bool:
        """La app no dejo de mirar desde entonces: ningun tramo de escaneo empezo despues."""
        return c.execute("SELECT 1 FROM scan_runs WHERE started_at > ? LIMIT 1",
                         (desde,)).fetchone() is None

    def _volvio(self, c, i: dict, nombre: str, now: datetime, tras_hueco: bool) -> list:
        self._cerrar(c, i, now)
        cuando = _hora(now, now, self.local_tz)
        if not tras_hueco and self._sin_huecos(c, i["since"]):
            fuera = duracion((now - (parse_iso(i["since"]) or now)).total_seconds())
            nota, aviso = f"Volvió {cuando}, tras {fuera}.", f"'{nombre}' ha vuelto: estuvo fuera {fuera}."
        else:
            duda = "no se sabe cuánto estuvo fuera, porque la aplicación no miró todo ese rato"
            nota = f"Está de vuelta: se vio {cuando}, pero {duda}."
            aviso = f"'{nombre}' está de vuelta; {duda}."
        self._anadir(c, i["alert_id"], nota)
        if i["alert_id"] is None:
            return []                                  # nunca se aviso: nada que cerrar
        return [("Equipo vigilado de vuelta", aviso)]

    def _inestable(self, c, alerts, f: dict, nombre: str, incidencias: dict,
                   now: datetime, *, presente: bool) -> list:
        """Muchas bajas OBSERVADAS en pocas horas (las deducidas no cuentan).

        «Estable de nuevo» pide tenerlo delante y haber mirado sin huecos las mismas
        horas: uno muerto del todo tampoco se desconecta."""
        veces = c.execute(
            "SELECT COUNT(*) FROM connection_events WHERE device_id = ?"
            " AND event_type = 'disconnected' AND detail IS NULL AND timestamp > ?",
            (f["id"], iso(now - VENTANA_INESTABLE))).fetchone()[0]
        abierta = incidencias.get((f["id"], INESTABLE))
        if abierta:
            if veces <= 1 and presente and self._sin_huecos(c, iso(now - VENTANA_INESTABLE)):
                self._cerrar(c, abierta, now)
                self._anadir(c, abierta["alert_id"], f"Estable de nuevo {_hora(now, now, self.local_tz)}.")
            return []
        if veces < BAJAS_INESTABLE or c.execute(
                "SELECT 1 FROM watch_incidents WHERE device_id = ? AND kind = ? AND detected_at > ?",
                (f["id"], INESTABLE, iso(now - timedelta(hours=24)))).fetchone():
            return []
        texto = (f"El equipo vigilado '{nombre}' ({f['mac']}) va y viene: se desconectó {veces} veces en las "
                 "últimas 6 horas. Suele ser poca señal Wi‑Fi donde está o un cargador que falla.")
        alerta = alerts.add("device_unstable", texto, device_id=f["id"], severity="warning", ts=now)
        abrir(c, f["id"], INESTABLE, since=now, now=now, alert_id=alerta)
        return [("Equipo vigilado inestable", texto)]
