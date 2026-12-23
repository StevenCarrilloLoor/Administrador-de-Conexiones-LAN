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
from typing import Callable, Iterator, Optional

from db.repositories import DailyPresenceRepository, iso, parse_iso

from .en_palabras import dia_y_hora
from .internet_monitor import duracion
from .presence_daily import absence_provable, parse_networks

log = logging.getLogger("lanmanager.household")

MARGEN = timedelta(minutes=15)
_PERSONAL = re.compile(r"m[oó]vil|tel[eé]fono|celular|smartphone|iphone|reloj|watch", re.I)
_FIJO = re.compile(r"tel[eé]fono ip|voip|videoportero", re.I)

EN_CASA, FUERA = "en_casa", "fuera"
NOTA_MOVIL = ("Un móvil dormido se desconecta a ratos: por eso esperamos 15 minutos sin verlo antes de decir que "
              "alguien se fue.")


# Un tramo de escaneo nuevo no es siempre una interrupcion: tambien se abre, pegado al anterior, si se enciende una
# VPN o si en un ciclo no se ve al router (DailyRepository.touch_run).
PEGADOS = timedelta(seconds=1)


def _hacia_atras(c) -> Iterator[tuple[datetime, datetime, tuple]]:
    """Los tramos de escaneo, del ultimo al primero: (empieza, acaba, redes)."""
    for r in c.execute("SELECT started_at, last_cycle_at, networks FROM scan_runs ORDER BY id DESC"):
        yield parse_iso(r["started_at"]), parse_iso(r["last_cycle_at"]), parse_networks(r["networks"])


def _misma_red(a: tuple, b: tuple) -> bool:
    """Si en los dos se miraba la misma casa. Donde no se vio la MAC del router, basta el rango."""
    return any(ra == rb and (ma is None or mb is None or ma == mb) for ra, ma in a for rb, mb in b)


def mirando_desde(db, now: datetime, hueco: float = 180.0) -> Optional[datetime]:
    """Desde cuando la app mira esta red sin interrupcion; None si ahora no mira.

    Mirar otra red mas de `hueco` segundos si es una interrupcion: de esta no se supo nada."""
    with db.connect() as c:
        tramos = _hacia_atras(c)
        desde, acaba, redes = next(tramos, (None, None, ()))
        if desde is None or (now - acaba).total_seconds() > hueco:
            return None
        anterior, sin_verla = desde, 0.0 if redes else (acaba - desde).total_seconds()
        for empieza, acaba, suyas in tramos:
            if anterior - acaba > PEGADOS or sin_verla > hueco:
                break
            if suyas and (not redes or _misma_red(redes, suyas)):
                redes = redes if any(mac for _, mac in redes) else suyas
                desde, sin_verla = empieza, 0.0
            else:
                sin_verla += (acaba - empieza).total_seconds()
            anterior = empieza
    return desde


def ultima_mirada(db) -> Optional[datetime]:
    """La ultima vez que se miro la red, sea de esta sesion o de otra."""
    with db.connect() as c:
        r = c.execute("SELECT last_cycle_at FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
    return parse_iso(r["last_cycle_at"]) if r else None


def es_personal(tipo: object) -> bool:
    """Lo que alguien lleva encima. Una tableta o un portatil se quedan en casa."""
    texto = str(tipo or "")
    return bool(_PERSONAL.search(texto)) and not _FIJO.search(texto)


DORMIDO = "puede estar dormido: los móviles sueltan el Wi‑Fi a ratos"


def quiza_dormido(fila: dict, tipo: object, ahora: datetime) -> bool:
    """¿Es de los que duermen (un móvil, o una MAC privada) y hace menos de MARGEN que se vio?

    Solo para pintar: `online`, las reglas, los vigilados y el historial siguen con su plazo. Medido en una noche de
    la casa: las 67 bajas eran de móviles o de MAC privadas (que siguieran en casa se supone por la hora).
    """
    visto = parse_iso(fila.get("last_seen"))
    if visto is None or not (es_personal(tipo) or fila.get("is_random_mac")):
        return False
    return ahora - visto <= MARGEN


def de_mas_a_menos(filas: list[dict]) -> list[dict]:
    """Primero los que estan en linea; despues, los vistos hace menos."""
    return sorted(filas, key=lambda f: (bool(f.get("online")), str(f.get("last_seen") or "")), reverse=True)


class PeopleService:
    CLAVE = "people_state"

    def __init__(self, settings, *, filas: Callable[[], list[dict]],
                 mirando: Callable[[datetime], Optional[datetime]],
                 vigilar: Callable[[], list[str]] = list,
                 notify: Callable[[str, str], None] = lambda t, m: None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), local_tz=None,
                 vista: Callable[[], Optional[datetime]] = lambda: None, abierta: Optional[datetime] = None):
        """`filas`: equipos ya enriquecidos (owner, name, effective_type, online, last_seen,
        presence_unknown). `mirando`: ver mirando_desde(). `vista`: ver ultima_mirada().
        `vigilar`: personas de las que se avisa. `abierta`: cuando se abrio la app; se crea
        al abrirla, asi que por defecto es ahora."""
        self.settings, self._filas, self._vigilar, self._mirando = settings, filas, vigilar, mirando
        self._notify, self._now, self.local_tz, self._vista = notify, now, local_tz, vista
        self.opened_at = abierta or now()
        self._candado = threading.Lock()

    def _guardado(self) -> dict:
        try:
            datos = json.loads(self.settings.get(self.CLAVE) or "{}")
            return datos if isinstance(datos, dict) else {}
        except (TypeError, ValueError):
            return {}

    def _recien_abierta(self, ahora: datetime) -> bool:
        return ahora - self.opened_at <= MARGEN

    def mirada(self) -> dict:
        """Desde cuando se mira la red, y con que palabras se explica lo que aun no se sabe."""
        ahora = self._now()
        desde, ultima = self._mirando(ahora), self._vista()
        asentada = desde is not None and ahora - desde > MARGEN

        def hora(t: datetime) -> str:
            return dia_y_hora(t, ahora, self.local_tz, hoy="a las ")
        texto = None
        if not asentada:
            if self._recien_abierta(ahora):
                texto = f"La app se abrió {hora(self.opened_at)}. En unos minutos se sabrá."
            elif desde is not None:
                texto = f"La app volvió a mirar la red {hora(desde)}. En unos minutos se sabrá."
            else:
                motivo = self._sin_mirar(ahora)
                texto = f"{motivo[0].upper()}{motivo[1:]}."
        return {"since": iso(desde) if desde else None, "last_look": iso(ultima) if ultima else None,
                "opened_at": iso(self.opened_at), "settled": asentada, "text": texto}

    def _sin_mirar(self, ahora: datetime) -> str:
        ultima = self._vista()
        return "la red todavía no se ha mirado" if ultima is None else \
            f"la red no se mira desde {dia_y_hora(ultima, ahora, self.local_tz, hoy='las ')}"

    def _por_que_no(self, desde: Optional[datetime], filas: list[dict], ahora: datetime) -> Optional[str]:
        """Por que no se puede decir que alguien se fue; None si se puede."""
        if desde is None:
            return "la app se abrió hace menos de 15 minutos" if self._recien_abierta(ahora) else self._sin_mirar(ahora)
        ciego = next((f["presence_unknown"] for f in filas if f.get("presence_unknown")), None)
        if ciego or ahora - desde > MARGEN:
            return ciego
        return "la app se abrió hace menos de 15 minutos" if self._recien_abierta(ahora) else \
            "la app volvió a mirar la red hace menos de 15 minutos"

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
                p = self._persona(nombre, personas[nombre], previo.get(nombre) or {}, ahora, desde, asentado)
                salida.append(p)
                nuevo[nombre] = {"state": p["_estado"], "since": p["_desde"], "exact": p["exact"]}
                self._avisar(nombre, previo.get(nombre) or {}, p)
            if nuevo != previo:
                self.settings.set(self.CLAVE, json.dumps(nuevo, ensure_ascii=False))
            return [{k: v for k, v in p.items() if not k.startswith("_")} for p in salida]

    def _persona(self, nombre: str, filas: list[dict], previo: dict, ahora: datetime, desde_app: Optional[datetime],
                 asentado: bool) -> dict:
        personales = de_mas_a_menos([f for f in filas if es_personal(f.get("effective_type"))])
        base = {"name": nombre, "devices": [int(f["id"]) for f in filas],
                "phones": [{"id": int(f["id"]), "name": f.get("name"), "online": bool(f.get("online"))}
                           for f in personales],
                "_estado": previo.get("state"),
                "_desde": previo.get("since"), "exact": bool(previo.get("exact")),
                "last_seen": max((f.get("last_seen") or "" for f in filas), default="") or None}
        if not personales:
            return {**base, "state": None, "since": None, "_estado": None, "_desde": None,
                    "reason": "Ningún móvil ni reloj está a su nombre."}
        vistos = [v for f in personales if (v := parse_iso(f.get("last_seen")))]
        ultimo = max(vistos) if vistos else None
        dentro = any(f.get("online") for f in personales)
        base["last_seen"] = iso(ultimo) if ultimo else None
        if not dentro and (ultimo is None or ahora - ultimo > MARGEN):
            motivo = self._por_que_no(desde_app, personales, ahora)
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
            self._notify(f"{nombre} está en casa", "Su móvil está en línea. Pudo llegar antes: la app no miraba.")


# --------------------------------------------------------------------------- #
# Resumen del dia
# --------------------------------------------------------------------------- #
def _lista(nombres: list[str], tope: int = 4) -> str:
    muestra = nombres[:tope]
    resto = len(nombres) - len(muestra)
    if resto:
        return f"{', '.join(muestra)} y {resto} más"
    # «Luis e Inés», pero «Luis y iPhone»: esos no suenan a «i».
    y = " e " if re.match(r"h?[ií](?!e|phone|pad|pod|mac|os\b|cloud|ot\b)", muestra[-1] if muestra else "", re.I) else " y "
    return y.join([", ".join(muestra[:-1]), muestra[-1]]) if len(muestra) > 1 else "".join(muestra)


def _sin_mirar_su_red(c, filas: list, desde: datetime, hasta: datetime) -> set[int]:
    """De estos equipos (id, ip, gateway_mac), los de una red que no se miró en todo el periodo.

    No verlos no dice nada: es el mismo criterio que la barra de la ficha (`presence_daily.absence_provable`).
    Los tramos anotados antes de guardar las redes no permiten distinguirlo: entonces no se aparta a ninguno.
    """
    redes = {r["networks"] for r in c.execute(
        "SELECT DISTINCT networks FROM scan_runs WHERE last_cycle_at > ? AND started_at < ? AND networks <> ''",
        (iso(desde), iso(hasta)))}
    vistas = [par for spec in redes for par in parse_networks(spec)]
    return {int(f["id"]) for f in filas if vistas and not absence_provable(vistas, f["ip"], f["gateway_mac"])}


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


def rato_sin_mirar(c, desde: datetime, hasta: datetime, *, mirada: dict, ahora: datetime, tz=None) -> Optional[str]:
    """El ultimo rato del que no se sabe nada, si toca este periodo y dura mas del margen.

    `mirada`: ver PeopleService.mirada(). Que la app se abriera dentro del hueco es lo que
    distingue «estuvo cerrada» de «la PC dormia»."""
    tramos, abierta = [], parse_iso(mirada.get("opened_at"))
    for empieza, acaba, _ in _hacia_atras(c):
        tramos.append((empieza, acaba))
        if acaba <= desde:
            break
    if not tramos:
        return None
    ultima = tramos[0][1]
    huecos = [(antes[1], luego[0]) for luego, antes in zip(tramos, tramos[1:])]
    if mirada.get("since") is None:
        if abierta is None or abierta <= ultima:
            if ultima >= hasta or ahora - ultima <= MARGEN:
                return None
            return f"La red no se mira desde {dia_y_hora(ultima, ahora, tz, hoy='las ')}: de ese rato no se sabe nada."
        huecos.insert(0, (ultima, abierta))
    for a, b in huecos:
        cerrada = abierta is not None and a <= abierta <= b
        a, b = max(a, desde), min(b, hasta)
        if b - a > MARGEN:
            return (f"{'La app estuvo cerrada' if cerrada else 'La red no se miró'} de {a.astimezone(tz):%H:%M} a "
                    f"{b.astimezone(tz):%H:%M}: de ese rato no se sabe nada.")
    return None


def resumen_del_dia(c, *, desde: datetime, hasta: datetime, nombre: Callable[[int], str],
                    internet: Optional[dict] = None, seguridad: Optional[dict] = None,
                    propias: set[str] | frozenset[str] = frozenset(), mirada: Optional[dict] = None,
                    ahora: Optional[datetime] = None, tz=None) -> list[dict]:
    """Lineas del resumen: [{"key", "level", "text"}], lo importante primero.

    `internet`: {"outages": n, "down_seconds", "coverage_pct", "ongoing"} o None si la
    vigilancia esta apagada; entonces se dice, no se da por bueno. `ongoing`: el ultimo
    corte sigue ahora mismo.
    """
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
        n, sigue = internet["outages"], internet.get("ongoing")
        linea("internet", "bad" if sigue else "warn",
              f"Internet se cortó {n} {'vez' if n == 1 else 'veces'}, {duracion(internet['down_seconds'])} "
              f"{'hasta ahora' if sigue else 'en total'}.")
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
        filas = c.execute("SELECT d.id, d.ip, d.last_seen, n.gateway_mac FROM devices d"
                          " LEFT JOIN device_networks n ON n.device_id = d.id"
                          " WHERE d.is_watched = 1 ORDER BY d.id").fetchall()
        no_vistos = [r for r in filas if not r["last_seen"] or r["last_seen"] < a]
        otra_red = _sin_mirar_su_red(c, no_vistos, desde, hasta)
        sin_ver, vigilados = [r["id"] for r in no_vistos if r["id"] not in otra_red], len(filas) - len(otra_red)
        otros = _lista([nombre(i) for i in sorted(otra_red)])
        if hoy:
            linea("vigilados", "warn", f"Se cayeron y ya volvieron: {_lista([nombre(i) for i in hoy])}.")
        elif vigilados and mirado < 1:
            linea("vigilados", "none", "Vigilados: no se miró la red, así que no se sabe cómo están.")
        elif sin_ver:
            linea("vigilados", "info", f"Vigilados que no se vieron en todo el día: {_lista([nombre(i) for i in sin_ver])}."
                                       f"{f' No se sabe de {otros}: no se miró su red.' if otra_red else ''}")
        elif otra_red:
            resto = "" if not vigilados else (" El otro vigilado no se cayó" if vigilados == 1 else
                                              f" Los otros {vigilados} vigilados no se cayeron") + f"{en_parte}."
            linea("vigilados", "none", f"No se sabe {'del vigilado' if len(otra_red) == 1 else 'de los vigilados'} {otros}: "
                                       f"no se miró su red en todo el día.{resto}")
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
        linea("seguridad", "bad", f"Seguridad: {n} {'riesgo alto' if n == 1 else 'riesgos altos'} por arreglar.")
    v = c.execute("SELECT timestamp, download_mbps, upload_mbps FROM speed_tests WHERE timestamp >= ? AND timestamp < ?"
                  " AND download_mbps IS NOT NULL ORDER BY timestamp DESC LIMIT 1", (a, b)).fetchone()
    if v:
        subida = f" y {v['upload_mbps']:.0f} de subida" if v["upload_mbps"] is not None else ""
        medida = dia_y_hora(parse_iso(v["timestamp"]), ahora or hasta, tz)
        linea("velocidad", "info", f"Última velocidad, {medida}: {v['download_mbps']:.0f} Mbps de bajada{subida}.")
    sin_mirar = rato_sin_mirar(c, desde, hasta, mirada=mirada, ahora=ahora or hasta, tz=tz) if mirada else None
    if sin_mirar:
        linea("sin_mirar", "none", sin_mirar)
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
        desde_utc, hasta_utc = desde.astimezone(timezone.utc), hasta.astimezone(timezone.utc)
        primera = parse_iso(self.settings.get(DailyPresenceRepository.RUNS_SINCE_KEY))
        return {"day": f"{desde:%Y-%m-%d}", "label": etiqueta, "until": iso(hasta_utc),
                # Solo el primer dia: antes de esa hora no se miraba nada.
                "first_look": iso(primera) if primera and desde_utc < primera <= hasta_utc else None,
                "send": self._envio(local), "lines": self._construir(desde_utc, hasta_utc)}

    def _envio(self, local: datetime) -> dict:
        """Si se envia, a que hora y cuando sale el proximo (null: apagado)."""
        activo, hora = bool(self._pref("daily_digest")), str(self._pref("daily_digest_time"))
        sale = local.replace(hour=int(hora[:2]), minute=int(hora[3:5]), second=0, microsecond=0)
        if self.settings.get(self.CLAVE) == f"{local:%Y-%m-%d}":
            sale += timedelta(days=1)
        return {"enabled": activo, "time": hora,
                "next": iso(max(sale, local).astimezone(timezone.utc)) if activo else None}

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
