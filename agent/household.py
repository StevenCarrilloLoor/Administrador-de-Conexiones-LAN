"""La casa en palabras: quien esta, y el resumen del dia.

Una persona esta en casa si lo esta su movil o su reloj. Los moviles duermen y
sueltan el Wi-Fi a ratos: solo se dice que alguien se fue tras 15 minutos sin
verlo, y solo si la app estaba mirando; si no, no se sabe.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from db.repositories import iso, parse_iso

log = logging.getLogger("lanmanager.household")

MARGEN = timedelta(minutes=15)
_PERSONAL = re.compile(r"m[oó]vil|tel[eé]fono|celular|smartphone|iphone|reloj|watch", re.I)
_FIJO = re.compile(r"tel[eé]fono ip|voip|videoportero", re.I)

EN_CASA, FUERA = "en_casa", "fuera"


def mirando_desde(db, now: datetime, hueco: float = 180.0) -> Optional[datetime]:
    """Desde cuando la app mira esta red sin interrupcion; None si ahora no mira."""
    with db.connect() as c:
        r = c.execute("SELECT started_at, last_cycle_at FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
    if r is None or (now - parse_iso(r["last_cycle_at"])).total_seconds() > hueco:
        return None
    return parse_iso(r["started_at"])


def es_personal(tipo: object) -> bool:
    """Lo que alguien lleva encima. Una tableta o un portatil se quedan en casa."""
    texto = str(tipo or "")
    return bool(_PERSONAL.search(texto)) and not _FIJO.search(texto)


class PeopleService:
    CLAVE = "people_state"

    def __init__(self, settings, *, filas: Callable[[], list[dict]],
                 mirando: Callable[[datetime], Optional[datetime]],
                 vigilar: Callable[[], list[str]] = list,
                 notify: Callable[[str, str], None] = lambda t, m: None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), local_tz=None):
        """`filas`: equipos ya enriquecidos (owner, effective_type, online, last_seen,
        presence_unknown). `mirando`: ver mirando_desde(). `vigilar`: personas de
        las que se avisa."""
        self.settings, self._filas, self._vigilar, self._mirando = settings, filas, vigilar, mirando
        self._notify, self._now, self.local_tz = notify, now, local_tz
        self._candado = threading.Lock()

    def _guardado(self) -> dict:
        try:
            datos = json.loads(self.settings.get(self.CLAVE) or "{}")
            return datos if isinstance(datos, dict) else {}
        except (TypeError, ValueError):
            return {}

    def tick(self) -> list[dict]:
        with self._candado:
            previo, ahora = self._guardado(), self._now()
            desde = self._mirando(ahora)
            # Con la app recien abierta, un movil dormido parece ausente.
            asentado = desde is not None and ahora - desde > MARGEN
            personas: dict[str, list[dict]] = {}
            for fila in self._filas():
                if str(fila.get("owner") or "").strip():
                    personas.setdefault(str(fila["owner"]).strip(), []).append(fila)
            salida, nuevo = [], {}
            for nombre in sorted(personas, key=str.casefold):
                p = self._persona(nombre, personas[nombre], previo.get(nombre) or {}, ahora, asentado)
                salida.append(p)
                nuevo[nombre] = {"state": p["_estado"], "since": p["_desde"], "exact": p["exact"]}
                self._avisar(nombre, previo.get(nombre) or {}, p)
            if nuevo != previo:
                self.settings.set(self.CLAVE, json.dumps(nuevo, ensure_ascii=False))
            return [{k: v for k, v in p.items() if not k.startswith("_")} for p in salida]

    def _persona(self, nombre: str, filas: list[dict], previo: dict, ahora: datetime, asentado: bool) -> dict:
        personales = [f for f in filas if es_personal(f.get("effective_type"))]
        base = {"name": nombre, "devices": [int(f["id"]) for f in filas], "_estado": previo.get("state"),
                "_desde": previo.get("since"), "exact": bool(previo.get("exact")),
                "last_seen": max((f.get("last_seen") or "" for f in filas), default="") or None}
        if not personales:
            return {**base, "state": None, "since": None, "_estado": None, "_desde": None,
                    "reason": "No tiene ningún móvil ni reloj asignado."}
        vistos = [v for f in personales if (v := parse_iso(f.get("last_seen")))]
        ultimo = max(vistos) if vistos else None
        dentro = any(f.get("online") for f in personales)
        base["last_seen"] = iso(ultimo) if ultimo else None
        if not dentro and (ultimo is None or ahora - ultimo > MARGEN):
            motivo = next((f["presence_unknown"] for f in personales if f.get("presence_unknown")), None)
            if motivo is None and not asentado:
                motivo = "la app lleva menos de 15 minutos mirando la red"
            if motivo:
                # No se cambia lo guardado: al volver a mirar se sigue desde ahi.
                return {**base, "state": None, "since": None, "reason": f"No se sabe: {motivo}."}
            # La hora de salida es la ultima vez que se le vio: buena aunque la app se cerrara luego,
            # pero entonces pudo irse mas tarde.
            estado, desde, exacta = FUERA, iso(ultimo) if ultimo else None, bool(previo.get("state"))
        else:
            # `exact`: la app ya miraba y lo vio llegar. Si no, solo se sabe que esta.
            estado, desde, exacta = EN_CASA, iso(ahora), asentado and bool(previo.get("state"))
        if previo.get("state") == estado:
            desde, exacta = previo.get("since") or desde, bool(previo.get("exact"))
        return {**base, "state": estado, "since": desde, "exact": exacta, "reason": None,
                "_estado": estado, "_desde": desde}

    def _avisar(self, nombre: str, previo: dict, p: dict) -> None:
        if not previo.get("state") or p["_estado"] == previo["state"] or p["state"] is None \
                or nombre not in set(self._vigilar() or ()):
            return
        hoy = self._now().astimezone(self.local_tz).date()

        def hora(s: Optional[str]) -> str:
            if not s:
                return "en un momento que no se sabe"
            t = parse_iso(s).astimezone(self.local_tz)
            return f"a las {t:%H:%M}" + ("" if t.date() == hoy else f" del {t:%d/%m}")
        if p["state"] == FUERA:
            self._notify(f"{nombre} salió de casa", f"Su móvil se vio por última vez {hora(p['since'])}.")
        elif p["exact"]:
            self._notify(f"{nombre} llegó a casa", f"Su móvil se conectó {hora(p['since'])}.")
        else:
            self._notify(f"{nombre} está en casa", "Su móvil está en la red. Pudo llegar antes: la app no miraba.")


# --------------------------------------------------------------------------- #
# Resumen del dia
# --------------------------------------------------------------------------- #
def _lista(nombres: list[str], tope: int = 4) -> str:
    muestra = nombres[:tope]
    resto = len(nombres) - len(muestra)
    if resto:
        return f"{', '.join(muestra)} y {resto} más"
    return " y ".join([", ".join(muestra[:-1]), muestra[-1]]) if len(muestra) > 1 else "".join(muestra)


def cobertura(c, desde: datetime, hasta: datetime) -> float:
    """Que parte del periodo se estuvo mirando la red (0-100), por los tramos de escaneo."""
    visto = 0.0
    for r in c.execute("SELECT started_at, last_cycle_at FROM scan_runs"
                       " WHERE last_cycle_at > ? AND started_at < ?", (iso(desde), iso(hasta))):
        a, b = parse_iso(r["started_at"]), parse_iso(r["last_cycle_at"])
        visto += max(0.0, (min(b, hasta) - max(a, desde)).total_seconds())
    return min(100.0, 100.0 * visto / max(1.0, (hasta - desde).total_seconds()))


# La misma regla que alertaPropia() del panel.
_CAMBIO_ROUTER = re.compile(r"gateway\s+[\d.]+.*?de\s+[0-9A-F:]{17}\s+a\s+([0-9A-F:]{17})", re.I)


def es_de_esta_pc(alerta: dict, propias: set[str] | frozenset[str]) -> bool:
    """«El router cambió de MAC» hacia la de esta misma PC: no hay intruso que buscar."""
    if alerta["alert_type"] != "arp_spoof_detected":
        return False
    m = _CAMBIO_ROUTER.search(alerta["message"] or "")
    return bool(m) and m.group(1).upper() in propias


def resumen_del_dia(c, *, desde: datetime, hasta: datetime, nombre: Callable[[int], str],
                    internet: Optional[dict] = None, seguridad: Optional[dict] = None,
                    propias: set[str] | frozenset[str] = frozenset()) -> list[dict]:
    """Lineas del resumen: [{"key", "level", "text"}], lo importante primero.

    `internet`: {"outages": n, "down_seconds", "coverage_pct"} o None si la
    vigilancia esta apagada; entonces se dice, no se da por bueno.
    """
    from .internet_monitor import duracion
    a, b = iso(desde), iso(hasta)
    lineas: list[dict] = []
    # Lo que nadie miro no se da por bueno: ni «no se cayo» ni «ninguno nuevo».
    mirado = cobertura(c, desde, hasta)
    en_parte = f" en el {round(mirado)} % del día que se miró la red" if mirado < 90 else ""

    def linea(key: str, level: str, text: str) -> None:
        lineas.append({"key": key, "level": level, "text": text})

    criticas = sum(not es_de_esta_pc(a, propias) for a in c.execute(
        "SELECT alert_type, message FROM alerts WHERE severity = 'critical' AND acknowledged = 0"))
    if criticas:
        linea("criticas", "bad", f"{criticas} alerta{'s' if criticas > 1 else ''} "
                                 f"crítica{'s' if criticas > 1 else ''} sin leer.")
    if internet is None:
        linea("internet", "none", "Internet: la vigilancia está apagada, no hay datos.")
    elif internet["outages"]:
        n = internet["outages"]
        linea("internet", "warn", f"Internet se cortó {n} {'vez' if n == 1 else 'veces'}, "
                                  f"{duracion(internet['down_seconds'])} en total.")
    elif internet["coverage_pct"] >= 1:
        parcial = f" en el {round(internet['coverage_pct'])} % del día que se midió" \
            if internet["coverage_pct"] < 90 else ""
        linea("internet", "ok", f"Internet sin cortes{parcial}.")
    else:
        linea("internet", "none", "Internet: hoy no hay mediciones.")
    caidos = [r["device_id"] for r in c.execute(
        "SELECT i.device_id FROM watch_incidents i JOIN devices d ON d.id = i.device_id"
        " WHERE i.kind = 'caida' AND i.ended_at IS NULL AND d.is_watched = 1 ORDER BY i.since")]
    if caidos:
        linea("vigilados", "bad", f"Vigilados que no están: {_lista([nombre(i) for i in caidos])}.")
    else:
        hoy = [r["device_id"] for r in c.execute(
            "SELECT DISTINCT device_id FROM watch_incidents WHERE kind = 'caida' AND alert_id IS NOT NULL"
            " AND detected_at >= ? AND detected_at < ?", (a, b))]
        filas = c.execute("SELECT id, last_seen FROM devices WHERE is_watched = 1 ORDER BY id").fetchall()
        vigilados = len(filas)
        sin_ver = [r["id"] for r in filas if not r["last_seen"] or r["last_seen"] < a]
        if hoy:
            linea("vigilados", "warn", f"Se cayeron y ya volvieron: {_lista([nombre(i) for i in hoy])}.")
        elif vigilados and mirado < 1:
            linea("vigilados", "none", "Vigilados: no se miró la red, así que no se sabe cómo están.")
        elif sin_ver:
            linea("vigilados", "info", f"Vigilados que no se vieron en todo el día: {_lista([nombre(i) for i in sin_ver])}.")
        elif vigilados:
            linea("vigilados", "ok", f"{'El equipo vigilado' if vigilados == 1 else f'Los {vigilados} vigilados'}"
                                     f"{' no se cayó' if vigilados == 1 else ' no se cayeron'}{en_parte}.")
    nuevos = [r["id"] for r in c.execute(
        "SELECT id FROM devices WHERE first_seen >= ? AND first_seen < ? ORDER BY first_seen DESC", (a, b))]
    if nuevos:
        linea("nuevos", "info", f"{len(nuevos)} equipo{'s' if len(nuevos) > 1 else ''} "
                                f"nuevo{'s' if len(nuevos) > 1 else ''}: {_lista([nombre(i) for i in nuevos])}.")
    elif mirado < 1:
        linea("nuevos", "none", "Equipos nuevos: no se miró la red, no hay datos.")
    else:
        linea("nuevos", "ok", f"Ningún equipo nuevo{en_parte}.")
    if seguridad and seguridad["counts"].get("alta"):
        n = seguridad["counts"]["alta"]
        linea("seguridad", "bad", f"Seguridad: {n} {'punto' if n == 1 else 'puntos'} de gravedad alta por revisar.")
    v = c.execute("SELECT download_mbps, upload_mbps FROM speed_tests WHERE timestamp >= ? AND timestamp < ?"
                  " AND download_mbps IS NOT NULL ORDER BY timestamp DESC LIMIT 1", (a, b)).fetchone()
    if v:
        subida = f" y {v['upload_mbps']:.0f} de subida" if v["upload_mbps"] is not None else ""
        linea("velocidad", "info", f"Última velocidad: {v['download_mbps']:.0f} Mbps de bajada{subida}.")
    orden = {"bad": 0, "warn": 1, "info": 2, "ok": 3, "none": 4}
    return sorted(lineas, key=lambda x: orden[x["level"]])


class DigestService:
    CLAVE = "digest_last_day"

    def __init__(self, settings, *, preferencias: Callable[[str], object], construir: Callable[[datetime, datetime], list[dict]],
                 notify: Callable[[str, str], None],
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), local_tz=None):
        self.settings, self._pref, self._construir = settings, preferencias, construir
        self._notify, self._now, self.local_tz = notify, now, local_tz

    def hoy(self) -> dict:
        ahora = self._now()
        local = ahora.astimezone(self.local_tz)
        inicio = local.replace(hour=0, minute=0, second=0, microsecond=0)
        # Con el dia recien empezado, el resumen que interesa es el de ayer.
        if local.hour < 4:
            desde, hasta, etiqueta = inicio - timedelta(days=1), inicio, "ayer"
        else:
            desde, hasta, etiqueta = inicio, ahora, "hoy"
        return {"day": f"{desde:%Y-%m-%d}", "label": etiqueta,
                "lines": self._construir(desde.astimezone(timezone.utc), hasta.astimezone(timezone.utc))}

    def tick(self) -> Optional[dict]:
        """Lo envia una vez al dia, a su hora o en cuanto se abra la app despues."""
        if not self._pref("daily_digest"):
            return None
        local = self._now().astimezone(self.local_tz)
        dia = f"{local:%Y-%m-%d}"
        if f"{local:%H:%M}" < str(self._pref("daily_digest_time")) or self.settings.get(self.CLAVE) == dia:
            return None
        r = self.hoy()
        self.settings.set(self.CLAVE, dia)
        marca = {"bad": "🔴", "warn": "🟠", "info": "🔵", "ok": "🟢", "none": "⚪"}
        self._notify("Tu red hoy", "\n".join(f"{marca[x['level']]} {x['text']}" for x in r["lines"]))
        return r
