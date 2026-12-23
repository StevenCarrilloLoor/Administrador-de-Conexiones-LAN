"""Vigilancia de la conexion a internet: que falla, desde cuando y de quien es.

El inventario dice quien esta en la red; esto dice si la red SIRVE. Cada
medicion sube por capas (esta PC -> el router -> internet -> los nombres) y el
veredicto es la primera capa que falla. Asi se responde lo que de verdad se
pregunta en casa: ¿es mi router o es mi proveedor?, ¿cuanto estuvo caido?

Reglas de honestidad:

* Un corte se confirma con DOS mediciones malas seguidas: un paquete perdido no
  es un corte (los falsos "caido" son la queja mas repetida de estas apps).
* Un router que nunca contesto a un sondeo no se declara culpable: puede filtrar
  el ping. Se dice "no se puede distinguir".
* Con la PC apagada, suspendida o en otra red no hay datos, y eso NO es "sin
  cortes" ni "caido". Un corte que quedo abierto se cierra como "no se sabe
  cuando volvio".
* La PC sin red (cable suelto, Wi-Fi apagado) no es un corte de internet.

La logica es pura (veredicto, SeguimientoCortes, resumir...) y se prueba sin
red; las sondas van aparte y se inyectan.
"""
from __future__ import annotations

import logging
import random
import re
import socket
import struct
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from db.connectivity import InternetRepository
from db.repositories import parse_iso

from .en_palabras import dia_y_hora
from .presence_daily import day_bounds, local_day, shift_day

log = logging.getLogger("lanmanager.internet")

# --------------------------------------------------------------------------- #
# Ritmo
# --------------------------------------------------------------------------- #
INTERVALO = 30.0          # entre mediciones cuando todo va bien
INTERVALO_FALLO = 5.0     # tras una medicion mala: confirmar pronto
INTERVALO_CORTE = 15.0    # durante un corte confirmado
CONFIRMAR = 2             # mediciones malas seguidas para declarar un corte
# Dos mediciones mas separadas que esto no cubren lo que hay en medio (la PC
# estuvo suspendida o la app parada): ese tramo es "sin datos".
HUECO_MAX = 120.0
# Un corte mas breve queda en el historial, pero no genera alerta ni aviso.
AVISO_MINIMO = 60.0
REINICIO_MAX = 900.0      # sin red menos que esto en pleno corte: reinicio del router
RELOJ_ATRAS = 30.0        # un retroceso mayor es una correccion de hora, no ruido
PORTAL_CADA = 600.0       # comprobacion de portal cautivo (hoteles, cafeterias)
# «Va lento o a ratos» se decide con las ultimas mediciones (unos cinco minutos): un
# ping perdido de los cuatro de una sola son 25 puntos y no dice nada de la linea.
RECIENTES = 10
LENTO_MS = 150.0          # desde aqui se nota en una videollamada (ver CRITERIOS_CALIDAD)
INESTABLE_PCT = 3.0       # de perdida: el video ya no la tapa con su reserva
CASILLA = timedelta(minutes=15)      # tramo en el que se mira si hubo perdidas

# Tres operadores distintos: que falle uno no es "no hay internet".
OBJETIVOS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
NOMBRE_DNS = "www.msftconnecttest.com"
URL_PORTAL = ("www.msftconnecttest.com", "/connecttest.txt", "Microsoft Connect Test")

OK = "ok"
SIN_RED = "sin_red"
ROUTER = "router"
PROVEEDOR = "proveedor"
SIN_DISTINGUIR = "sin_distinguir"
DNS = "dns"
PORTAL = "portal"
VPN = "vpn"
MALOS = frozenset({ROUTER, PROVEEDOR, SIN_DISTINGUIR, DNS, VPN})


@dataclass(frozen=True)
class Muestra:
    """Una medicion. None = no se pudo saber (nunca "fallo")."""
    ts: datetime
    mono: float
    network: str = ""
    gateway: Optional[str] = None
    router_ok: Optional[bool] = None
    router_ms: Optional[float] = None
    internet_ok: Optional[bool] = None
    internet_ms: Optional[float] = None
    loss_pct: Optional[float] = None
    dns_ok: Optional[bool] = None
    dns_ms: Optional[float] = None
    portal: bool = False
    medium: Optional[str] = None
    signal_pct: Optional[int] = None
    status: str = OK

    def como_fila(self) -> dict:
        return {c: getattr(self, c) for c in (
            "network", "status", "router_ok", "router_ms", "internet_ok", "internet_ms",
            "loss_pct", "dns_ok", "dns_ms", "medium", "signal_pct")}


def veredicto(*, gateway: Optional[str], router_ok: Optional[bool],
              internet_ok: Optional[bool], dns_ok: Optional[bool],
              portal: bool = False, router_conocido: bool = False,
              via_vpn: bool = False) -> str:
    """La primera capa que falla.

    Si internet responde, el router funciona aunque filtre el ping. Si no
    responde ninguno de los dos, solo se culpa al router cuando se sabe que
    ese router SI suele contestar.
    """
    if not gateway:
        return SIN_RED
    if internet_ok:
        if portal:
            return PORTAL
        return DNS if dns_ok is False else OK
    if router_ok:
        # Con una VPN de por medio no se sabe si cayo la VPN o el proveedor.
        return VPN if via_vpn else PROVEEDOR
    return ROUTER if router_conocido else SIN_DISTINGUIR


# --------------------------------------------------------------------------- #
# Explicaciones: que pasa y que hacer, en palabras de quien no sabe de redes
# --------------------------------------------------------------------------- #
_TEXTOS = {
    OK: ("Internet funciona", "Esta PC llega al router y a internet, y encuentra las páginas.", ""),
    SIN_RED: (
        "Esta PC no está conectada a ninguna red",
        "Ni por cable ni por Wi‑Fi, así que no se puede saber si internet funciona en casa.",
        "Conecta el Wi‑Fi o el cable de esta PC."),
    ROUTER: (
        "Esta PC no llega al router",
        "El router suele contestar y ahora no lo hace: puede estar apagado o reiniciándose, o la señal "
        "de esta PC se perdió.",
        "Mira si el router tiene las luces encendidas. Si las tiene, acércate o prueba con cable; si no, "
        "revisa el enchufe."),
    PROVEEDOR: (
        "El router funciona, pero no hay internet",
        "Esta PC llega al router sin problema y desde ahí nadie de fuera contesta. El fallo está en el "
        "módem, en la línea o en tu proveedor, no en tu Wi‑Fi.",
        "Apaga el router y el módem 30 segundos y enciéndelos. Si sigue igual a los 5 minutos, llama a "
        "tu proveedor y dile la hora de inicio que ves aquí."),
    SIN_DISTINGUIR: (
        "No hay internet",
        "Nadie de fuera contesta. Tu router tampoco responde a la comprobación, pero nunca lo hace, así "
        "que no se puede saber si el fallo es suyo o del proveedor.",
        "Abre la página del router en el navegador. Si se abre, el fallo es del módem, de la línea o del "
        "proveedor; si no se abre, reinicia el router."),
    DNS: (
        "Hay conexión, pero no se encuentran las páginas",
        "Internet responde, pero falla el servicio que traduce los nombres de las páginas (DNS). El "
        "navegador dirá «No se puede acceder a este sitio» con cualquier página.",
        "Reinicia el router. Si se repite, llama a tu proveedor y dile que hay conexión, pero no se "
        "encuentran las páginas."),
    VPN: (
        "No hay internet a través de la VPN",
        "Esta PC sale a internet por una VPN y por ahí no contesta nadie. El router sí responde.",
        "Desconecta la VPN y mira si vuelve: si vuelve, el fallo es de la VPN; si no, del módem, de la línea "
        "o del proveedor."),
    PORTAL: (
        "La red pide iniciar sesión",
        "Es una red con página de entrada (hotel, universidad, cafetería): hasta que entres no deja "
        "pasar nada.",
        "Abre el navegador y completa la página que aparece."),
}


def explicar(estado: str, *, medium: Optional[str] = None,
             signal_pct: Optional[int] = None, dns_ok: Optional[bool] = True,
             gateway: Optional[str] = None, lento: Optional[dict] = None) -> dict:
    """{title, explanation, action} del estado, afinado con lo que se sabe: la senal del
    Wi-Fi, la direccion del router (`gateway`) y si va lento (`lento`, ver reciente())."""
    titulo, porque, hacer = _TEXTOS.get(estado, _TEXTOS[SIN_DISTINGUIR])
    if estado == ROUTER and medium == "wifi" and signal_pct is not None and signal_pct < 40:
        porque = (f"La señal Wi‑Fi de esta PC está en {int(signal_pct)} %, muy baja: lo más probable es que "
                  "estés demasiado lejos del router.")
        hacer = "Acércate al router o conecta la PC por cable y mira si vuelve."
    if estado == OK and dns_ok is None:
        porque = "Esta PC llega al router y a internet. Falta comprobar si se encuentran las páginas."
    if estado == SIN_DISTINGUIR and gateway:
        hacer = (f"Escribe {gateway} en el navegador. Si se abre la página del router, el fallo es del módem, de "
                 "la línea o del proveedor; si no se abre, reinicia el router.")
    if estado == OK and lento and lento["slow"]:
        titulo = "Va lento o a ratos"
        porque = (f"Responde, pero se pierde el {lento['loss_pct']:.0f} % de lo que se envía. " if lento["loss_pct"]
                  else f"Responde, pero tarda mucho ({ms_en_palabras(lento['latency_ms'])}). ") \
            + "Las videollamadas pueden cortarse."
        hacer = ("Mira si alguien está descargando algo grande y mide la velocidad. Si sigue así, llama a tu "
                 "proveedor.")
    return {"title": titulo, "explanation": porque, "action": hacer}


# Que se nota con cada calidad. Referencias: ITU-T G.114 (150 ms en un sentido
# para voz) y la practica habitual de videollamada (<1 % de perdida) y juego
# (<60 ms de ida y vuelta).
CRITERIOS_CALIDAD = {
    "videollamadas": "Menos de 150 ms y menos del 1 % de paquetes perdidos.",
    "juegos": "Menos de 60 ms y menos del 1 % de paquetes perdidos.",
    "video": "Menos del 3 % de paquetes perdidos (el vídeo lleva reserva y tolera la demora).",
}


def calidad(latencia_ms: Optional[float], perdida_pct: Optional[float]) -> Optional[dict]:
    """Para que da la conexion ahora mismo. None si no hay latencia medida."""
    if latencia_ms is None:
        return None
    perdida = perdida_pct or 0.0
    usos = {
        "videollamadas": latencia_ms < LENTO_MS and perdida < 1.0,
        "juegos": latencia_ms < 60 and perdida < 1.0,
        "video": perdida < INESTABLE_PCT,
    }
    if all(usos.values()):
        nivel = "buena"
    elif usos["videollamadas"]:
        nivel = "correcta"
    elif usos["video"]:
        nivel = "floja"
    else:
        nivel = "mala"
    return {"level": nivel, "uses": usos, "loss_known": perdida_pct is not None}


def reciente(muestras: Iterable[Muestra]) -> dict:
    """{slow, latency_ms, loss_pct} de las ultimas mediciones buenas.

    Una perdida cuenta cuando aparece en CONFIRMAR mediciones, igual que un corte.
    slow None: con tan pocas mediciones no se sabe.
    """
    buenas = [m for m in muestras if m.internet_ok]
    perdidas = [m.loss_pct for m in buenas if m.loss_pct is not None]
    con_perdida = sum(p > 0 for p in perdidas)
    perdida: Optional[float] = None
    if con_perdida >= CONFIRMAR:
        perdida = round(sum(perdidas) / len(perdidas), 1)
    elif perdidas and (not con_perdida or len(perdidas) >= CONFIRMAR):
        perdida = 0.0
    latencia = percentil((m.internet_ms for m in buenas), 0.5)
    lento = None if len(buenas) < CONFIRMAR else \
        (latencia or 0.0) >= LENTO_MS or (perdida or 0.0) > INESTABLE_PCT
    return {"slow": lento, "latency_ms": latencia, "loss_pct": perdida}


# --------------------------------------------------------------------------- #
# Cortes
# --------------------------------------------------------------------------- #
@dataclass
class Corte:
    network: str
    started_at: datetime
    last_bad_at: datetime
    last_ok_at: Optional[datetime] = None
    causas: Counter = field(default_factory=Counter)
    orden: list = field(default_factory=list)
    ended_at: Optional[datetime] = None
    unknown_end: bool = False
    end_reason: Optional[str] = None
    back_by: Optional[datetime] = None
    id: Optional[int] = None
    alert_id: Optional[int] = None

    def anotar(self, estado: str, ts: datetime) -> None:
        if estado not in self.causas:
            self.orden.append(estado)
        self.causas[estado] += 1
        self.last_bad_at = ts

    @property
    def cause(self) -> str:
        """La causa mas repetida; en empate, la que aparecio antes."""
        maximo = max(self.causas.values())
        return next(c for c in self.orden if self.causas[c] == maximo)

    def segundos(self, hasta: Optional[datetime] = None) -> float:
        fin = self.ended_at or hasta or self.last_bad_at
        return max(0.0, (fin - self.started_at).total_seconds())


class SeguimientoCortes:
    """Convierte mediciones sueltas en cortes confirmados.

    `procesar` devuelve lo que paso: [("abierto"|"sigue"|"cerrado"|"volvio"|"reabierto", Corte)].
    "volvio" llega despues de un "cerrado" sin final conocido: la primera medicion
    buena, que acota por arriba cuando volvio internet (`Corte.back_by`).
    """

    def __init__(self, *, confirmar: int = CONFIRMAR, hueco_max: float = HUECO_MAX):
        self.confirmar = max(1, int(confirmar))
        self.hueco_max = float(hueco_max)
        self.corte: Optional[Corte] = None
        self.racha: list[Muestra] = []
        self._previa: Optional[Muestra] = None
        self._ultimo_ok: Optional[datetime] = None
        self.sin_final: Optional[Corte] = None

    def _hueco(self, m: Muestra) -> Optional[str]:
        """Por que esta medicion no continua la anterior; None si la continua."""
        previa = self._previa
        if previa is None:
            return None
        if m.status == SIN_RED:
            return SIN_RED
        if (m.ts - previa.ts).total_seconds() < -RELOJ_ATRAS:
            return "reloj"        # con la hora corregida, restar daria tiempo negativo
        # El mayor de los dos relojes: el monotono puede no contar la suspension
        # y el de pared puede haberse corregido. Un falso hueco solo hace que un
        # corte se cierre como "no se sabe cuando volvio".
        separacion = max(m.mono - previa.mono, (m.ts - previa.ts).total_seconds())
        if separacion > self.hueco_max:
            return "app"
        # Tras un "sin red" la medicion anterior no tiene red con la que comparar, y
        # "rango" pasa a "rango@MAC" cuando se averigua que router es: no es otra.
        cambio = previa.network and m.network != previa.network \
            and not m.network.startswith(previa.network + "@")
        return "otra_red" if cambio else None

    def cerrar_sin_final(self, motivo: str) -> list[tuple[str, Corte]]:
        corte, self.corte = self.corte, None
        self.racha, self._ultimo_ok = [], None
        if corte is None:
            return []
        corte.ended_at, corte.unknown_end = corte.last_bad_at, True
        corte.end_reason = None if motivo == "app" else motivo
        self.sin_final = corte
        return [("cerrado", corte)]

    def _acotar_final(self, m: Muestra) -> list[tuple[str, Corte]]:
        """Primera medicion tras un corte sin final, si es de la misma red: buena, ya se
        sabe que volvio ANTES de ahora; mala tras reiniciar el router, es el mismo
        corte y no otro."""
        corte, self.sin_final = self.sin_final, None
        if corte is None or m.network != corte.network or m.ts < corte.last_bad_at:
            return []                       # otra red, o un reloj que fue hacia atras
        if m.status in MALOS:
            if corte.end_reason != SIN_RED or (m.ts - corte.last_bad_at).total_seconds() > REINICIO_MAX:
                return []
            corte.ended_at, corte.unknown_end, corte.end_reason = None, False, None
            corte.anotar(m.status, m.ts)
            self.corte = corte
            return [("reabierto", corte)]
        corte.back_by = m.ts
        return [("volvio", corte)]

    def procesar(self, m: Muestra) -> list[tuple[str, Corte]]:
        eventos: list[tuple[str, Corte]] = []
        motivo = self._hueco(m) or (SIN_RED if m.status == SIN_RED else None)
        if motivo:
            eventos += self.cerrar_sin_final(motivo)
        self._previa = m
        if m.status == SIN_RED:
            return eventos
        eventos += self._acotar_final(m)
        if eventos and eventos[-1][0] == "reabierto":
            return eventos
        if self.corte is not None:
            self.corte.network = m.network
        if m.status in MALOS:
            if self.corte is not None:
                self.corte.anotar(m.status, m.ts)
                eventos.append(("sigue", self.corte))
                return eventos
            self.racha.append(m)
            if len(self.racha) >= self.confirmar:
                corte = Corte(m.network, self.racha[0].ts, m.ts, self._ultimo_ok)
                for mala in self.racha:
                    corte.anotar(mala.status, mala.ts)
                self.corte, self.racha = corte, []
                eventos.append(("abierto", corte))
            return eventos
        self.racha = []
        if self.corte is not None:
            corte, self.corte = self.corte, None
            corte.ended_at = m.ts
            eventos.append(("cerrado", corte))
        self._ultimo_ok = m.ts
        return eventos

    @property
    def ultimo_ok(self) -> Optional[datetime]:
        """Ultima medicion buena de este tramo; None si aun no hubo ninguna."""
        return self._ultimo_ok

    @property
    def dudando(self) -> bool:
        """Hay una medicion mala sin confirmar todavia."""
        return bool(self.racha)


# --------------------------------------------------------------------------- #
# Resumenes (puros)
# --------------------------------------------------------------------------- #
def percentil(valores: Iterable[Optional[float]], fraccion: float) -> Optional[float]:
    orden = sorted(v for v in valores if v is not None)
    if not orden:
        return None
    pos = (len(orden) - 1) * fraccion
    bajo = int(pos)
    alto = min(bajo + 1, len(orden) - 1)
    return round(orden[bajo] + (orden[alto] - orden[bajo]) * (pos - bajo), 1)


def tramos_medidos(muestras: list[dict], *, hueco_max: float = HUECO_MAX,
                   ahora: Optional[datetime] = None) -> list[tuple[datetime, datetime, dict]]:
    """[(desde, hasta, muestra)]: el tiempo que cada medicion cubre de verdad.

    Una muestra vale hasta la siguiente si estan juntas; si despues hay un hueco,
    no cubre nada mas: no se sabe que paso. Las de "sin red" tampoco cubren.
    """
    tramos = []
    fechas = [(parse_iso(m["timestamp"]), m) for m in muestras]
    fechas = [(t, m) for t, m in fechas if t is not None]
    for i, (t, m) in enumerate(fechas):
        if m["status"] == SIN_RED:
            continue
        if i + 1 < len(fechas):
            siguiente, otra = fechas[i + 1]
            if otra["network"] != m["network"]:
                continue
        elif ahora is not None:
            siguiente = ahora
        else:
            continue
        if 0 < (siguiente - t).total_seconds() <= hueco_max:
            tramos.append((t, siguiente, m))
    return tramos


def _solape(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def _rangos(cortes: list[dict], ahora: datetime) -> list[tuple[datetime, datetime]]:
    rangos = []
    for c in cortes:
        desde = parse_iso(c["started_at"])
        hasta = parse_iso(c["ended_at"]) or ahora
        if desde and hasta > desde:
            rangos.append((desde, hasta))
    return rangos


def resumir(muestras: list[dict], cortes: list[dict], desde: datetime, hasta: datetime,
            *, ahora: datetime) -> dict:
    """Lo que paso entre `desde` y `hasta`, contando solo lo que se midio.

    La disponibilidad es tiempo con internet / tiempo MEDIDO. Sin tiempo medido
    es None: "no lo se", nunca 100 % ni 0 %.
    """
    tramos = tramos_medidos(muestras, ahora=ahora)
    rangos = _rangos(cortes, ahora)
    medido = caido = 0.0
    for t0, t1, _ in tramos:
        t0, t1 = max(t0, desde), min(t1, hasta)
        if t1 <= t0:
            continue
        medido += (t1 - t0).total_seconds()
        caido += sum(_solape(t0, t1, r0, r1) for r0, r1 in rangos)
    buenas = [m for m in muestras if m["internet_ok"]]
    perdidas = [m["loss_pct"] for m in buenas if m["loss_pct"] is not None]
    return {
        "observed_seconds": round(medido),
        "down_seconds": round(min(caido, medido)),
        "availability_pct": (round(100.0 * (medido - min(caido, medido)) / medido, 2)
                             if medido > 0 else None),
        "outages": sum(1 for r0, r1 in rangos if _solape(r0, r1, desde, hasta) > 0),
        "samples": len(muestras),
        "latency_p50_ms": percentil((m["internet_ms"] for m in buenas), 0.5),
        "latency_p95_ms": percentil((m["internet_ms"] for m in buenas), 0.95),
        "loss_avg_pct": round(sum(perdidas) / len(perdidas), 2) if perdidas else None,
        "router_p50_ms": percentil((m["router_ms"] for m in muestras if m["router_ok"]), 0.5),
    }


def cubetas(muestras: list[dict], cortes: list[dict], desde: datetime, hasta: datetime,
            *, cuantas: int, ahora: datetime) -> list[dict]:
    """La linea de tiempo en `cuantas` casillas iguales.

    state: 'sin_datos' (no se midio), 'corte' (hubo un corte dentro), 'inestable'
    (mas del 3 % de perdida) u 'ok'.
    """
    paso = (hasta - desde) / max(1, cuantas)
    tramos = tramos_medidos(muestras, ahora=ahora)
    rangos = _rangos(cortes, ahora)
    fechas = [(parse_iso(m["timestamp"]), m) for m in muestras]
    salida = []
    for i in range(max(1, cuantas)):
        c0, c1 = desde + paso * i, desde + paso * (i + 1)
        medido = sum(_solape(c0, c1, t0, t1) for t0, t1, _ in tramos)
        caido = min(medido, sum(_solape(max(c0, t0), min(c1, t1), r0, r1)
                                for t0, t1, _ in tramos if _solape(c0, c1, t0, t1) > 0
                                for r0, r1 in rangos))
        dentro = [m for t, m in fechas if t is not None and c0 <= t < c1 and m["internet_ok"]]
        perdidas = [m["loss_pct"] for m in dentro if m["loss_pct"] is not None]
        perdida = round(sum(perdidas) / len(perdidas), 1) if perdidas else None
        if medido <= 0:
            estado = "sin_datos"
        elif caido > 0:
            estado = "corte"
        elif perdida is not None and perdida > INESTABLE_PCT:
            estado = "inestable"
        else:
            estado = "ok"
        salida.append({"from": c0.isoformat(), "to": c1.isoformat(), "state": estado,
                       "observed_seconds": round(medido), "down_seconds": round(caido),
                       "latency_ms": percentil((m["internet_ms"] for m in dentro), 0.5),
                       "loss_pct": perdida})
    return salida


def segmentos(muestras: list[dict], cortes: list[dict], desde: datetime, hasta: datetime,
              *, ahora: datetime) -> list[dict]:
    """La linea de tiempo con sus horas exactas: [{state, from, to, seconds}], sin huecos.

    Los mismos estados que cubetas(). «inestable» se decide por casillas de 15 minutos
    contadas desde `desde`, que es lo que dura lo que alguien nota como «a ratos».
    """
    rangos = _rangos(cortes, ahora)
    perdidas: dict[int, list[float]] = {}
    for m in muestras:
        t = parse_iso(m["timestamp"])
        if t is not None and desde <= t < hasta and m["internet_ok"] and m["loss_pct"] is not None:
            perdidas.setdefault((t - desde) // CASILLA, []).append(m["loss_pct"])
    inestables = {i for i, p in perdidas.items()
                  if sum(x > 0 for x in p) >= CONFIRMAR and sum(p) / len(p) > INESTABLE_PCT}
    salida: list[list] = []

    def poner(estado: str, a: datetime, b: datetime) -> None:
        if b <= a:
            return
        if salida and salida[-1][0] == estado:
            salida[-1][2] = b
        else:
            salida.append([estado, a, b])

    hecho = desde
    for t0, t1, _ in tramos_medidos(muestras, ahora=ahora):
        t0, t1 = max(t0, hecho), min(t1, hasta)
        if t1 <= t0:
            continue
        poner("sin_datos", hecho, t0)
        cortan = [r for r in rangos if r[0] < t1 and r[1] > t0]
        casilla = desde + CASILLA * ((t0 - desde) // CASILLA + 1)
        marcas = sorted({t0, t1, *(x for r in cortan for x in r if t0 < x < t1),
                         *([casilla] if casilla < t1 else [])})
        for a, b in zip(marcas, marcas[1:]):
            poner("corte" if any(r0 <= a < r1 for r0, r1 in cortan) else
                  "inestable" if (a - desde) // CASILLA in inestables else "ok", a, b)
        hecho = t1
    poner("sin_datos", hecho, hasta)
    return [{"state": e, "from": a.isoformat(), "to": b.isoformat(), "seconds": round((b - a).total_seconds())}
            for e, a, b in salida]


def _segundos(tramos: list[dict], *estados: str) -> int:
    return sum(t["seconds"] for t in tramos if t["state"] in estados)


SOLO_RESUMEN = "De ese día ya solo se guarda el resumen, sin las horas."
OTRA_RED = "Ese día esta PC estaba en otra red."


def dia_en_palabras(tramos: list[dict], cortes: int) -> tuple[str, str]:
    """(texto, nivel) de un dia: «14 min de corte», «A ratos, 2 h», «Sin cortes»..."""
    caido, inestable = _segundos(tramos, "corte"), _segundos(tramos, "inestable")
    if caido:
        return f"{duracion(caido)} de corte", "bad"
    if cortes:                          # quedo tan al borde que no hay tiempo que contar
        return f"{cortes} {'corte' if cortes == 1 else 'cortes'}", "bad"
    if inestable:
        return f"A ratos, {duracion(inestable)}", "warn"
    return ("Sin cortes", "ok") if _segundos(tramos, "ok") else ("No se midió", "none")


def con_coma(valor: float) -> str:
    """12.5 -> «12,5»; 12.0 -> «12»."""
    return f"{valor:g}".replace(".", ",")


def ms_en_palabras(ms: float) -> str:
    """«21 ms»; por debajo de 10, con un decimal: ahi si se nota."""
    return f"{con_coma(round(ms) if ms >= 10 else round(ms, 1))} ms"


def duracion(segundos: float) -> str:
    s = int(round(segundos))
    if s < 60:
        return f"{s} s"
    minutos, resto = divmod(s, 60)
    if minutos < 60:
        return f"{minutos} min" + (f" {resto} s" if resto and minutos < 5 else "")
    horas, minutos = divmod(minutos, 60)
    return f"{horas} h" + (f" {minutos} min" if minutos else "")


# {causa: (corte acabado, corte en marcha)}. La pantalla, el aviso y el informe la toman de
# causa_corta(): dicen lo mismo.
CAUSA_CORTA = {
    ROUTER: ("Esta PC no llegaba al router.", "Esta PC no llega al router."),
    PROVEEDOR: ("El router funcionaba; falló el módem, la línea o el proveedor.",
                "El router funciona; el fallo está en el módem, la línea o el proveedor."),
    SIN_DISTINGUIR: ("No se pudo distinguir si fue el router o el proveedor.",
                     "No se puede distinguir si es el router o el proveedor."),
    VPN: ("El router funcionaba; dejó de responder la VPN por la que sale esta PC.",
          "El router funciona; no responde la VPN por la que sale esta PC."),
    DNS: ("Había conexión, pero no se encontraban las páginas.", "Hay conexión, pero no se encuentran las páginas."),
}


def causa_corta(causa: str, *, sigue: bool = False) -> str:
    return CAUSA_CORTA.get(causa, CAUSA_CORTA[SIN_DISTINGUIR])[bool(sigue)]


def frase_corte(corte: dict, tz=None) -> str:
    """«De 21:03 a 21:17 (14 min). …», con lo que se sabe y lo que no."""
    desde, hasta = parse_iso(corte["started_at"]), parse_iso(corte.get("ended_at"))
    local = lambda d: d.astimezone(tz).strftime("%H:%M")  # noqa: E731
    causa = causa_corta(corte["cause"], sigue=hasta is None)
    if hasta is None:
        return f"Desde las {local(desde)}, y sigue. {causa}"
    dura = duracion((hasta - desde).total_seconds())
    if corte.get("unknown_end"):
        motivo = _SIN_FINAL.get(corte.get("end_reason") or "", "la PC o la aplicación se detuvo antes")
        frase = (f"Desde las {local(desde)}, al menos {dura}. {causa} No se sabe cuándo volvió, porque "
                 f"{motivo}.")
        vuelta = parse_iso(corte.get("back_by"))
        # Al dia siguiente, la hora suelta ya no acota nada.
        if vuelta and timedelta(0) <= vuelta - hasta < timedelta(hours=12):
            frase += f" A las {local(vuelta)} ya había internet."
        return frase
    return f"De {local(desde)} a {local(hasta)} ({dura}). {causa}"


# Por que no se sabe cuando volvio. Sin motivo guardado, la app o la PC se detuvo.
_SIN_FINAL = {
    SIN_RED: "esta PC se quedó sin red (por ejemplo, al reiniciar el router)",
    "otra_red": "esta PC se cambió a otra red",
    "reloj": "se corrigió la hora de esta PC",
    "apagada": "se apagó la vigilancia",
}


# --------------------------------------------------------------------------- #
# Las cuatro capas en palabras: esta PC -> router -> internet -> las paginas
# --------------------------------------------------------------------------- #
NO_SE_SABE = "No se sabe"
_CAPAS = (("pc", "Esta PC"), ("router", "Router"), ("internet", "Internet"), ("dns", "Las páginas"))
_ESTADO_CAPA = {True: "ok", False: "mal", None: "nd"}


def capa(clave: str, ok: Optional[bool], detalle: str = NO_SE_SABE, corto: Optional[str] = None,
         estado: Optional[str] = None) -> dict:
    """ok: true, false o null (no se sabe). state: como se dibuja (ok, aviso, mal o nd).
    `detail` es la frase; `short`, la misma idea para donde no cabe."""
    return {"layer": clave, "label": dict(_CAPAS)[clave], "ok": ok, "state": estado or _ESTADO_CAPA[ok],
            "detail": detalle, "short": corto or detalle}


def capa_pc(en_red: bool, medio: Optional[str], senal: Optional[int]) -> dict:
    if not en_red:
        return capa("pc", False, "Sin red")
    por = {"wifi": "por Wi‑Fi", "cable": "por cable", "vpn": "por VPN"}.get(medio or "")
    fuerza = "" if senal is None else f"{senal} %"
    return capa("pc", True, "Conectada" + (f" {por}" if por else "") + (f", señal {fuerza}" if fuerza else ""),
                ((por[0].upper() + por[1:]) if por else "Conectada") + (f", {fuerza}" if fuerza else ""))


def capa_router(contesta: Optional[bool], ms: Optional[float], *, pasa_internet: bool = False,
                culpable: bool = False) -> dict:
    if contesta:
        cuanto = None if ms is None else ms_en_palabras(ms)
        return capa("router", True, f"Responde en {cuanto}" if cuanto else "Responde", cuanto)
    if pasa_internet:                    # filtra la prueba, pero funciona
        return capa("router", True, "No contesta a la prueba, pero deja pasar internet", "Funciona")
    if culpable:
        return capa("router", False, "No contesta")
    return capa("router", None, "No contesta", NO_SE_SABE)


def capa_internet(contesta: Optional[bool], ms: Optional[float], *, portal: bool = False,
                  lento: Optional[dict] = None) -> dict:
    """`lento`: ver reciente(). Un ping perdido en una sola medicion no dice nada de la linea, asi que lo que se
    pierde sale solo de ahi: «Internet funciona» no puede llevar al lado «se pierde el 25 %»."""
    if portal:
        return capa("internet", True, "Pide iniciar sesión en su página", "Falta entrar", "nd")
    if not contesta:
        return capa("internet", False, "Nadie de fuera contesta", "No contesta")
    va_lento, perdida = bool(lento and lento["slow"]), lento["loss_pct"] if lento else None
    if va_lento:
        ms = lento["latency_ms"]
    cuanto = None if ms is None else ms_en_palabras(ms)
    return capa("internet", True,
                (f"Responde en {cuanto}" if cuanto else "Responde")
                + (f", se pierde el {con_coma(round(perdida))} %" if perdida else ""),
                (cuanto or "Responde") + (", a ratos" if va_lento and perdida else ""),
                "aviso" if va_lento else None)


def capa_dns(contesta: Optional[bool], ms: Optional[float]) -> dict:
    if contesta is None:
        return capa("dns", None, "Sin comprobar")
    if not contesta:
        return capa("dns", False, "No se encuentran")
    cuanto = None if ms is None else ms_en_palabras(ms)
    return capa("dns", True, f"Se encuentran en {cuanto}" if cuanto else "Se encuentran", cuanto)


# --------------------------------------------------------------------------- #
# Sondas (lo unico que toca la red)
# --------------------------------------------------------------------------- #
_WIFI_RE = re.compile(r"wi-?fi|wireless|wlan|802\.11|inal[aá]mbric", re.I)


def medio_de(descripcion: object, iface: object = "") -> str:
    return "wifi" if _WIFI_RE.search(f"{descripcion or ''} {iface or ''}") else "cable"


def _tarjeta(iface: object) -> object:
    """El adaptador de una ruta. scapy >= 2.6 da su NOMBRE (\\Device\\NPF_{...}), y
    un texto no tiene ni DNS ni descripcion: hay que buscar el objeto."""
    from scapy.all import conf
    if hasattr(iface, "nameservers"):
        return iface
    try:
        return conf.ifaces.dev_from_networkname(str(iface))
    except Exception:
        log.debug("Adaptador desconocido: %s", iface)
        return iface


def leer_entorno() -> dict:
    """Por donde sale esta PC a internet. Solo lee tablas de Windows."""
    from .interfaces import is_virtual_description, list_active_subnets
    from scapy.all import conf

    redes = [s for s in list_active_subnets() if s.gateway]
    if not redes:
        return {"gateway": None, "cidr": None, "medium": None, "iface": None, "dns": []}
    elegida = redes[0]
    via_vpn = False
    try:
        # La ruta REAL hacia fuera: con cable y Wi-Fi a la vez, la de menor metrica.
        iface, origen, _ = conf.route.route(OBJETIVOS[0][0])
        tarjeta = _tarjeta(iface)
        propia = next((s for s in redes if s.local_ip == str(origen)), None)
        if propia is not None:
            elegida = propia
        else:
            via_vpn = is_virtual_description(getattr(tarjeta, "description", "") or str(iface))
        servidores = [str(d) for d in (getattr(tarjeta, "nameservers", None) or [])]
    except Exception:
        log.debug("No se pudo leer la ruta a internet", exc_info=True)
        servidores = []
    return {
        "gateway": str(elegida.gateway), "cidr": elegida.cidr, "iface": str(elegida.iface),
        "medium": "vpn" if via_vpn else medio_de(elegida.description, elegida.iface),
        "dns": [d for d in servidores if ":" not in d][:2],
    }


def sondear_router(gateway: str) -> tuple[bool, Optional[float]]:
    """Ping al router; si lo filtra, una conexion TCP (un rechazo tambien es vida)."""
    from .network_insights import ping_probe, tcp_confirm
    r = ping_probe(gateway, count=2, timeout_ms=800)
    if r.get("reachable"):
        return True, r.get("latency_ms")
    r = tcp_confirm(gateway, (80, 443, 53), timeout=0.8, max_ports=3)
    return bool(r.get("reachable")), r.get("latency_ms")


def _conectar(destino: tuple[str, int], timeout: float) -> Optional[float]:
    inicio = time.perf_counter()
    try:
        with socket.create_connection(destino, timeout=timeout):
            return (time.perf_counter() - inicio) * 1000.0
    except OSError:
        return None


def sondear_internet(objetivos=OBJETIVOS, timeout: float = 2.5) -> tuple[bool, Optional[float]]:
    """¿Contesta alguien de fuera? Basta uno de tres operadores distintos."""
    primero = _conectar(objetivos[0], timeout)
    if primero is not None:
        return True, round(primero, 1)
    with ThreadPoolExecutor(max_workers=max(1, len(objetivos) - 1)) as pool:
        otros = [ms for ms in pool.map(lambda o: _conectar(o, timeout), objetivos[1:])
                 if ms is not None]
    return (True, round(min(otros), 1)) if otros else (False, None)


def sondear_perdida(ip: str = OBJETIVOS[0][0], count: int = 4) -> Optional[float]:
    """Porcentaje de pings sin respuesta. None si ninguno vuelve (los filtran)."""
    from .network_insights import ping_probe
    r = ping_probe(ip, count=count, timeout_ms=1500)
    return r.get("packet_loss_pct") if r.get("reachable") else None


def consulta_dns(nombre: str, ident: int) -> bytes:
    cabecera = struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0)
    etiquetas = b"".join(bytes([len(p)]) + p.encode("ascii") for p in nombre.split("."))
    return cabecera + etiquetas + b"\x00" + struct.pack(">HH", 1, 1)


def respuesta_dns_valida(datos: bytes, ident: int) -> bool:
    """El servidor contesto a ESTA pregunta y sin error propio (SERVFAIL...)."""
    if len(datos) < 12:
        return False
    recibido, banderas = struct.unpack(">HH", datos[:4])
    return recibido == ident and bool(banderas & 0x8000) and (banderas & 0x000F) in (0, 3)


def sondear_dns(servidores: Iterable[str], nombre: str = NOMBRE_DNS,
                timeout: float = 2.0) -> tuple[Optional[bool], Optional[float]]:
    """Pregunta directa a los DNS de esta PC, sin pasar por la memoria de Windows.

    `getaddrinfo` contestaria desde la cache con el servidor caido. Sin
    servidores conocidos no se sabe nada: (None, None).
    """
    servidores = list(servidores)
    if not servidores:
        return None, None
    for servidor in servidores:
        for _ in range(2):      # UDP: un datagrama perdido no es un DNS caido
            ident = random.randrange(1, 0xFFFF)
            inicio = time.perf_counter()
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.settimeout(timeout)
                    s.sendto(consulta_dns(nombre, ident), (servidor, 53))
                    datos, _origen = s.recvfrom(1024)
            except OSError:
                continue
            if respuesta_dns_valida(datos, ident):
                return True, round((time.perf_counter() - inicio) * 1000.0, 1)
    return False, None


def sondear_portal(timeout: float = 4.0) -> Optional[bool]:
    """True si la red secuestra la navegacion (pagina de entrada). None = no se sabe.

    Es la misma comprobacion que hace Windows: una pagina con un texto exacto.
    """
    import http.client
    host, ruta, esperado = URL_PORTAL
    conexion = http.client.HTTPConnection(host, 80, timeout=timeout)
    try:
        conexion.request("GET", ruta, headers={"User-Agent": "LANManager/2.0",
                                               "Connection": "close"})
        respuesta = conexion.getresponse()
        cuerpo = respuesta.read(256).decode("latin-1", "replace")
        if respuesta.status in (301, 302, 303, 307, 308, 511):
            return True
        return respuesta.status == 200 and esperado not in cuerpo
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conexion.close()


@dataclass
class Sondas:
    """Las sondas reales; las pruebas pasan otras."""
    entorno: Callable[[], dict] = leer_entorno
    router: Callable[[str], tuple] = sondear_router
    internet: Callable[[], tuple] = sondear_internet
    perdida: Callable[[], Optional[float]] = sondear_perdida
    dns: Callable[[Iterable[str]], tuple] = sondear_dns
    portal: Callable[[], Optional[bool]] = sondear_portal
    senal: Callable[[], Optional[int]] = lambda: None


# --------------------------------------------------------------------------- #
# Servicio
# --------------------------------------------------------------------------- #
class InternetMonitor:
    """Mide en su propio hilo, guarda y avisa. `tick()` hace una medicion."""

    def __init__(self, repo: InternetRepository, *, sondas: Optional[Sondas] = None,
                 red_provider: Optional[Callable[[str], str]] = None,
                 on_outage: Optional[Callable[[str, dict], Optional[int]]] = None,
                 on_sample: Optional[Callable[[dict], None]] = None,
                 enabled: Callable[[], bool] = lambda: True,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 mono: Callable[[], float] = time.monotonic,
                 samples_retention_days: int = 7, outages_retention_days: int = 400,
                 local_tz=None):
        self.repo = repo
        self.sondas = sondas or Sondas()
        # Rango -> clave de red ("cidr@MAC"): dos casas con 192.168.0.0/24 no
        # comparten historial.
        self._red = red_provider or (lambda cidr: cidr)
        self._on_outage = on_outage
        self._on_sample = on_sample
        self._enabled = enabled
        self._now, self._mono = now, mono
        self.samples_retention_days = max(1, int(samples_retention_days))
        self.outages_retention_days = max(1, int(outages_retention_days))
        self.local_tz = local_tz
        self.cortes = SeguimientoCortes()
        self._ultima: Optional[Muestra] = None
        # Las ultimas buenas seguidas de esta red: de ellas sale si va lento. Una tupla
        # nueva cada vez: current() la lee desde otros hilos.
        self._recientes: tuple[Muestra, ...] = ()
        self._portal: tuple[float, str, bool] = (float("-inf"), "", False)
        self._router_conocido: dict[str, bool] = {}
        self._tick_lock = threading.Lock()
        self._stop = threading.Event()
        self._despierta = threading.Event()
        self._hilo: Optional[threading.Thread] = None
        self._error: Optional[str] = None
        # Cierres que la base no dejo escribir: se reintentan en cada medicion.
        self._sin_guardar: list[tuple[str, Corte]] = []
        self._resumido: Optional[str] = None     # ultimo dia al que llego rollup()

    # -- ciclo de vida ----------------------------------------------------------
    def _cerrar_colgados(self) -> None:
        """Cortes que quedaron abiertos al cerrarse la app: final desconocido.

        Tambien se corrige su alerta, que si no diria «y sigue» para siempre."""
        colgados = self.repo.open_outages()
        self.repo.close_dangling()
        for fila in colgados:
            corte = Corte(fila["network"], parse_iso(fila["started_at"]), parse_iso(fila["last_bad_at"]),
                          id=fila["id"], alert_id=fila["alert_id"], ended_at=parse_iso(fila["last_bad_at"]),
                          unknown_end=True)
            corte.anotar(fila["cause"], corte.last_bad_at)
            self.cortes.sin_final = corte
            log.info("El corte de las %s quedo abierto al cerrarse la app", corte.started_at.isoformat())
            if corte.alert_id is not None:
                self._avisar("cerrado", corte)

    def start(self) -> None:
        if self._hilo is not None and self._hilo.is_alive():
            return
        try:
            self._cerrar_colgados()
        except Exception as exc:
            self._error = str(exc)
            log.exception("No se pudieron cerrar los cortes de la sesion anterior")
        self._stop.clear()
        self._hilo = threading.Thread(target=self._bucle, name="lanmanager-internet", daemon=True)
        self._hilo.start()

    def stop(self, wait: float = 1.0) -> None:
        """No espera a una sonda en curso (segundos); esta ya no guarda nada."""
        self._stop.set()
        self._despierta.set()
        hilo, self._hilo = self._hilo, None
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=wait)

    def wake(self) -> None:
        """Aplica ya un cambio de ajustes."""
        self._despierta.set()

    @property
    def running(self) -> bool:
        return (self._hilo is not None and self._hilo.is_alive() and not self._stop.is_set()
                and bool(self._enabled()))

    def espera(self) -> float:
        if self.cortes.dudando:
            return INTERVALO_FALLO
        return INTERVALO_CORTE if self.cortes.corte is not None else INTERVALO

    def _bucle(self) -> None:
        while not self._stop.is_set():
            self._vuelta()
            self._despierta.wait(self.espera())
            self._despierta.clear()

    def _vuelta(self) -> None:
        """Una vuelta del hilo. Nada de lo que falle aqui dentro puede matarlo."""
        try:
            if self._enabled():
                self.tick()
            elif self.cortes.corte is not None or self._sin_guardar:
                with self._tick_lock:           # se apago en pleno corte
                    self._guardar(self.cortes.cerrar_sin_final("apagada"), self._now())
                    self.cortes.sin_final = None
            self._error = None
        except Exception as exc:
            self._error = str(exc)
            log.exception("Fallo una medicion de internet")

    # -- medir ------------------------------------------------------------------
    def _conocido(self, network: str) -> bool:
        if not self._router_conocido.get(network):
            self._router_conocido[network] = self.repo.router_replied(network)
        return self._router_conocido[network]

    def _hay_portal(self, network: str, internet_ok: Optional[bool]) -> bool:
        cuando, red, valor = self._portal
        if not internet_ok:
            return False
        if red == network and self._mono() - cuando < (60.0 if valor else PORTAL_CADA):
            return valor
        resultado = self.sondas.portal()
        if resultado is None:
            return False
        self._portal = (self._mono(), network, bool(resultado))
        return bool(resultado)

    def medir(self, paso: Optional[Callable[[str, dict], None]] = None) -> Muestra:
        """Una medicion completa. `paso(capa, datos)` va contando el avance: lo medido y
        como se dice (label, state, detail, short). El veredicto final manda sobre el paso."""
        avisar = (lambda en_palabras, datos: paso(en_palabras["layer"], {**en_palabras, **datos})) if paso \
            else (lambda en_palabras, datos: None)
        entorno = self.sondas.entorno()
        gateway = entorno.get("gateway")
        ts, mono = self._now(), self._mono()
        medio = entorno.get("medium")
        senal = self.sondas.senal() if medio == "wifi" else None
        avisar(capa_pc(bool(gateway), medio, senal), {"medium": medio, "signal_pct": senal})
        if not gateway:
            return Muestra(ts=ts, mono=mono, status=SIN_RED)
        network = self._red(entorno.get("cidr") or "")
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="internet") as pool:
            f_router = pool.submit(self.sondas.router, gateway)
            f_internet = pool.submit(self.sondas.internet)
            f_perdida = pool.submit(self.sondas.perdida)
            f_dns = pool.submit(self.sondas.dns, entorno.get("dns") or [])
            router_ok, router_ms = f_router.result()
            del_router = {"ms": router_ms, "ip": gateway}
            if router_ok:
                avisar(capa_router(True, router_ms), del_router)
            internet_ok, internet_ms = f_internet.result()
            perdida = f_perdida.result()
            # Un ping contestado tambien es internet (hay redes que cierran el
            # puerto 443 hacia esos servidores y dejan pasar el ping).
            internet_ok = bool(internet_ok or perdida is not None)
            # Que el router calle solo se entiende sabiendo si pasa internet: puede filtrar la prueba.
            corta = not router_ok and not internet_ok and self._conocido(network)
            if not router_ok:
                avisar(capa_router(False, None, pasa_internet=internet_ok, culpable=corta), del_router)
            # Con el router caido, que nadie de fuera conteste no dice nada de internet.
            avisar(capa("internet", None) if corta else capa_internet(internet_ok, internet_ms),
                   {"ms": internet_ms, "loss_pct": perdida})
            dns_ok, dns_ms = f_dns.result()
        # Sin internet, que el DNS no conteste es consecuencia, no causa.
        if not internet_ok and dns_ok is False:
            dns_ok = None
        avisar(capa("dns", None) if corta else capa_dns(dns_ok, dns_ms), {"ms": dns_ms})
        portal = self._hay_portal(network, internet_ok)
        if router_ok:
            self._router_conocido[network] = True
        estado = veredicto(gateway=gateway, router_ok=router_ok, internet_ok=internet_ok,
                           dns_ok=dns_ok, portal=portal,
                           router_conocido=self._conocido(network), via_vpn=medio == "vpn")
        return Muestra(ts=ts, mono=mono, network=network, gateway=gateway,
                       router_ok=router_ok, router_ms=router_ms, internet_ok=internet_ok,
                       internet_ms=internet_ms, loss_pct=perdida if internet_ok else None,
                       dns_ok=dns_ok, dns_ms=dns_ms, portal=portal, medium=medio,
                       signal_pct=senal, status=estado)

    def tick(self, paso: Optional[Callable[[str, dict], None]] = None) -> Optional[Muestra]:
        """Mide, guarda y sigue los cortes. Una medicion a la vez."""
        with self._tick_lock:
            m = self.medir(paso)
            if self._stop.is_set():
                return None
            # Lo que se ve no depende de que la base deje escribir.
            previa, self._ultima = self._ultima, m
            eventos = self.cortes.procesar(m)
            self._anotar_reciente(previa, m)
            try:
                self.repo.add_sample(m.ts, m.como_fila())
            finally:
                self._guardar(eventos, m.ts)
        if self._on_sample is not None:
            try:
                self._on_sample(self.current())
            except Exception:
                log.exception("Fallo al difundir el estado de internet")
        return m

    def _anotar_reciente(self, previa: Optional[Muestra], m: Muestra) -> None:
        """Lo de otra red, lo de antes de un hueco o de un corte no dice como va ahora."""
        otra_red = previa is not None and m.network != previa.network \
            and not (previa.network and m.network.startswith(previa.network + "@"))
        hueco = previa is not None and abs((m.ts - previa.ts).total_seconds()) > HUECO_MAX
        antes = () if otra_red or hueco or self.cortes.corte is not None else self._recientes
        self._recientes = (*antes, m)[-RECIENTES:] if m.status in (OK, PORTAL) else antes

    def diagnosticar(self, paso: Optional[Callable[[str, dict], None]] = None) -> dict:
        """«¿Que falla?» a peticion: mide ya y, si sale mal, repite para confirmar.

        Con la vigilancia apagada se mide igual, sin guardar nada."""
        hacer = self.tick if self._enabled() else self.medir
        m = hacer(paso) or self.medir(paso)
        confirmado = True
        if m.status in MALOS:
            repetida = hacer(paso) or m
            confirmado = repetida.status in MALOS
            m = repetida
        # Apagada, las ultimas guardadas en memoria no son de ahora: solo vale esta.
        ultimas = reciente(self._recientes if self._enabled() else [m])
        texto = explicar(m.status, medium=m.medium, signal_pct=m.signal_pct, dns_ok=m.dns_ok,
                         gateway=m.gateway, lento=ultimas)
        if not confirmado and m.status == OK:
            texto["explanation"] += (" La primera comprobación falló y la segunda no: fue un parpadeo. Si "
                                     "se repite, mira el historial de cortes.")
        return {"status": m.status, **texto, "measured_at": m.ts.isoformat(),
                "blip": not confirmado, "layers": self.capas(m, ultimas), **self._calidad(m.status, ultimas)}

    @staticmethod
    def _calidad(estado: str, ultimas: dict) -> dict:
        """`slow` y `quality` salen de las mismas mediciones: no se contradicen."""
        if estado != OK:
            return {"slow": None, "quality": None}
        return {"slow": ultimas["slow"], "quality": calidad(ultimas["latency_ms"], ultimas["loss_pct"])}

    @staticmethod
    def capas(m: Muestra, ultimas: Optional[dict] = None) -> list[dict]:
        """PC → router → internet → las páginas. Tras la que falla, lo demás no se sabe."""
        if m.status == SIN_RED:
            return [capa_pc(False, None, None), capa("router", None), capa("internet", None), capa("dns", None)]
        portal = m.status == PORTAL
        return [
            capa_pc(True, m.medium, m.signal_pct),
            capa_router(m.router_ok, m.router_ms, pasa_internet=bool(m.internet_ok), culpable=m.status == ROUTER),
            # Con el router caido, que nadie de fuera conteste no dice nada de internet.
            capa("internet", None) if m.status == ROUTER else
            capa_internet(m.internet_ok, m.internet_ms, portal=portal, lento=ultimas),
            capa("dns", None) if m.status == ROUTER else capa_dns(None if portal else m.dns_ok, m.dns_ms),
        ]

    def _guardar(self, eventos: list[tuple[str, Corte]], ahora: datetime) -> None:
        """Escribe lo que paso. Un cierre que no se pudo escribir se queda en cola: sin
        eso el corte seguiria abierto en la base para siempre."""
        eventos = self._sin_guardar + eventos
        self._sin_guardar = [e for e in eventos if e[0] in ("cerrado", "volvio")]
        for par in eventos:
            self._guardar_corte(*par, ahora)
            self._sin_guardar = [e for e in self._sin_guardar if e is not par]

    def _guardar_corte(self, evento: str, corte: Corte, ahora: datetime) -> None:
        if corte.id is None:                    # nuevo, o la base fallo al abrirlo
            corte.id = self.repo.open_outage(
                network=corte.network, cause=corte.cause, started_at=corte.started_at,
                last_bad_at=corte.last_bad_at, last_ok_at=corte.last_ok_at)
            log.info("Corte de internet desde %s (%s)", corte.started_at.isoformat(), corte.cause)
        else:
            self.repo.touch_outage(corte.id, last_bad_at=corte.last_bad_at, cause=corte.cause)
        if evento == "reabierto":
            self.repo.reopen_outage(corte.id)
        elif evento in ("cerrado", "volvio"):
            self.repo.close_outage(corte.id, ended_at=corte.ended_at, unknown_end=corte.unknown_end,
                                   reason=corte.end_reason, back_by=corte.back_by)
            log.info("Corte cerrado tras %s (%s)", duracion(corte.segundos()), corte.cause)
        # Los microcortes quedan en el historial, pero no despiertan a nadie.
        if corte.segundos(ahora) >= AVISO_MINIMO:
            self._avisar(evento, corte)

    def _avisar(self, evento: str, corte: Corte) -> None:
        if self._on_outage is None:
            return
        try:
            alerta = self._on_outage(evento, self.outage_dict(corte))
            if alerta and corte.alert_id is None:
                corte.alert_id = int(alerta)
                self.repo.touch_outage(corte.id, last_bad_at=corte.last_bad_at,
                                       cause=corte.cause, alert_id=corte.alert_id)
        except Exception:
            log.exception("Fallo al avisar de un corte de internet")

    @staticmethod
    def outage_dict(corte: Corte) -> dict:
        return {"id": corte.id, "network": corte.network, "cause": corte.cause,
                "started_at": corte.started_at.isoformat(),
                "last_bad_at": corte.last_bad_at.isoformat(),
                "ended_at": corte.ended_at.isoformat() if corte.ended_at else None,
                "unknown_end": corte.unknown_end, "end_reason": corte.end_reason,
                "back_by": corte.back_by.isoformat() if corte.back_by else None,
                "alert_id": corte.alert_id}

    # -- consultar --------------------------------------------------------------
    def current(self) -> dict:
        """El estado de ahora. Una medicion vieja no se presenta como actual."""
        m = self._ultima
        base = {"enabled": bool(self._enabled()), "running": self.running, "error": self._error}
        vacio = {**base, "status": None, "explanation": "", "action": "", "checking": False,
                 "measured_at": m.ts.isoformat() if m else None, "outage": None, "quality": None,
                 "slow": None, "last": None, "layers": [capa(clave, None) for clave, _ in _CAPAS]}
        if m is None or (self._now() - m.ts).total_seconds() > HUECO_MAX:
            ultima = self._la_ultima()
            if ultima is None:
                return {**vacio, "title": "Aún no se ha medido la conexión"}
            return {**vacio, **ultima, "title": "Sin una medición reciente"}
        if self.cortes.dudando and self.cortes.ultimo_ok is None:
            # La app arranco en pleno corte: con una sola medicion mala no se
            # puede decir ni que funciona ni que no.
            return {**vacio, "title": "Comprobando la conexión…", "checking": True,
                    "explanation": "Se mide otra vez: lo de antes ya no vale.",
                    "layers": [capa_pc(True, m.medium, m.signal_pct), capa("router", None, "Midiendo…"),
                               capa("internet", None, "En espera"), capa("dns", None, "En espera")]}
        corte = self.cortes.corte
        # Una mala medicion suelta no cambia el estado: se esta confirmando.
        confirmando = self.cortes.dudando
        estado = OK if confirmando else m.status
        ultimas = reciente(self._recientes)
        texto = explicar(estado, medium=m.medium, signal_pct=m.signal_pct,
                         dns_ok=True if confirmando else m.dns_ok, gateway=m.gateway, lento=ultimas)
        # Mientras se confirma manda la ultima buena: el dibujo no contradice al titulo.
        vista = self._recientes[-1] if confirmando and self._recientes else m
        return {
            **base, "status": estado, "checking": confirmando, **texto,
            "measured_at": m.ts.isoformat(), "network": m.network, "gateway": m.gateway,
            "medium": m.medium, "signal_pct": m.signal_pct,
            "router": {"ok": m.router_ok, "ms": m.router_ms},
            "internet": {"ok": m.internet_ok, "ms": m.internet_ms, "loss_pct": m.loss_pct},
            "dns": {"ok": m.dns_ok, "ms": m.dns_ms},
            "outage": self._corte_en_palabras(self.outage_dict(corte)) if corte else None,
            "layers": self.capas(vista, ultimas), "last": None, **self._calidad(estado, ultimas),
        }

    def _corte_en_palabras(self, corte: dict) -> dict:
        return {**corte, "text": frase_corte(corte, self.local_tz)}

    def _la_ultima(self) -> Optional[dict]:
        """La ultima medicion y si entonces funcionaba; al reabrir la app, la guardada."""
        m = self._ultima
        if m is not None:
            ts, estado = m.ts, m.status
        else:
            fila = self.repo.last_sample()
            ts, estado = (parse_iso(fila["timestamp"]), fila["status"]) if fila else (None, None)
            if ts is None:
                return None
        funcionaba = True if estado == OK else False if estado in MALOS else None
        como = {SIN_RED: "esta PC no tenía red", PORTAL: "la red pedía iniciar sesión"}.get(
            estado, "funcionaba" if funcionaba else "no funcionaba")
        cuando = f"de {dia_y_hora(ts, self._now(), self.local_tz)}".replace("de el ", "del ")
        return {"measured_at": ts.isoformat(),
                "explanation": f"La última es {cuando}, y entonces {como}. Lo de ahora no se sabe.",
                "last": {"measured_at": ts.isoformat(), "status": estado, "worked": funcionaba}}

    def report(self, *, hours: int = 24, days: int = 30, buckets: int = 96,
               network: Optional[str] = None) -> dict:
        ahora = self._now()
        if network is None:
            network = self.repo.last_network()
        desde = ahora - timedelta(hours=max(1, int(hours)))
        # Desde un poco antes: la medicion anterior cubre los primeros segundos.
        cubren = self.repo.samples(desde - timedelta(seconds=HUECO_MAX), ahora, network)
        muestras = [m for m in cubren if parse_iso(m["timestamp"]) >= desde]
        cortes = self.repo.outages(desde, ahora, network=network)
        tramos = segmentos(cubren, cortes, desde, ahora, ahora=ahora)
        hoy = local_day(ahora, self.local_tz)
        primero = shift_day(hoy, -(max(1, int(days)) - 1))
        self.rollup()
        inicio_mes = day_bounds(primero, self.local_tz)[0]
        historial = self.repo.outages(inicio_mes, ahora, network=network)
        cuantos = self.repo.count_outages(inicio_mes, ahora, network=network)
        return {
            "network": network, "generated_at": ahora.isoformat(), "hours": int(hours),
            "summary": self._resumen(muestras, cortes, tramos, desde, ahora),
            "timeline": cubetas(muestras, cortes, desde, ahora, cuantas=buckets, ahora=ahora),
            "segments": tramos,
            "period_outages": [self._corte_en_palabras(c) for c in cortes],
            "week": self._semana(ahora, hoy, network) if int(hours) > 24 else None,
            "outages": [self._corte_en_palabras(c) for c in historial],
            "outage_counts": cuantos, "outages_total": sum(cuantos.values()),
            "daily": self.repo.daily(primero, hoy, network) if network is not None else [],
            "criteria": {
                "availability_pct": "Tiempo con internet dividido entre el tiempo que se pudo medir. "
                                    "Con la PC apagada o suspendida no se mide.",
                "outage": f"Se cuenta un corte cuando fallan {CONFIRMAR} mediciones seguidas.",
                **CRITERIOS_CALIDAD},
        }

    @staticmethod
    def _resumen(muestras: list[dict], cortes: list[dict], tramos: list[dict], desde: datetime,
                 ahora: datetime) -> dict:
        return {**resumir(muestras, cortes, desde, ahora, ahora=ahora),
                "unstable_seconds": _segundos(tramos, "inestable"),
                "ongoing": any(c["ended_at"] is None for c in cortes)}

    def _semana(self, ahora: datetime, hoy: str, network: Optional[str]) -> dict:
        """Los ultimos siete dias del calendario, uno por fila. El de hoy acaba ahora."""
        dias = [shift_day(hoy, -atras) for atras in range(6, -1, -1)]
        inicio = day_bounds(dias[0], self.local_tz)[0]
        muestras = self.repo.samples(inicio - timedelta(seconds=HUECO_MAX), ahora, network)
        cortes = self.repo.outages(inicio, ahora, network=network)
        tramos = segmentos(muestras, cortes, inicio, ahora, ahora=ahora)
        fechados = [(t["state"], parse_iso(t["from"]), parse_iso(t["to"])) for t in tramos]
        rangos, filas = _rangos(cortes, ahora), []
        guardados = self._dias_resumidos(dias, network)
        for dia in dias:
            t0, t1 = day_bounds(dia, self.local_tz)
            t1 = min(t1, ahora)
            suyos = [{"state": e, "from": max(a, t0).isoformat(), "to": min(b, t1).isoformat(),
                      "seconds": round(_solape(a, b, t0, t1))} for e, a, b in fechados if _solape(a, b, t0, t1) > 0]
            cuantos = sum(1 for r0, r1 in rangos if _solape(r0, r1, t0, t1) > 0)
            contados, nota = suyos, None
            if not _segundos(suyos, "ok", "inestable", "corte"):
                contados, nota = guardados.get(dia, (suyos, None))
            texto, nivel = dia_en_palabras(contados, cuantos)
            if nota == OTRA_RED:
                texto, nivel = "Medido en otra red", "none"
            filas.append({"day": dia, "from": t0.isoformat(), "to": t1.isoformat(), "text": texto, "level": nivel,
                          "note": nota, "observed_seconds": _segundos(contados, "ok", "inestable", "corte"),
                          "down_seconds": _segundos(contados, "corte"),
                          "unstable_seconds": None if nota == SOLO_RESUMEN else _segundos(contados, "inestable"),
                          "outages": cuantos, "segments": suyos})
        propias = [m for m in muestras if parse_iso(m["timestamp"]) >= inicio]
        resumen = self._resumen(propias, cortes, tramos, inicio, ahora)
        sin_horas = [f for f in filas if f["note"] == SOLO_RESUMEN]
        medido = resumen["observed_seconds"] + sum(f["observed_seconds"] for f in sin_horas)
        caido = resumen["down_seconds"] + sum(f["down_seconds"] for f in sin_horas)
        if sin_horas:
            resumen.update(observed_seconds=medido, down_seconds=caido,
                           availability_pct=round(100.0 * (medido - caido) / medido, 2))
        return {"from": inicio.isoformat(), "to": ahora.isoformat(), "summary": resumen,
                "outages": [self._corte_en_palabras(c) for c in cortes], "days": filas}

    def _dias_resumidos(self, dias: list[str], network: Optional[str]) -> dict[str, tuple[list[dict], str]]:
        """{dia: (cuanto se midio, nota)} de los dias cuyas mediciones no estan, pero su resumen si.

        Las mediciones se borran antes (ajuste «Mediciones») y las de otra red no son de esta: «No se midió» seria falso."""
        salida: dict[str, tuple[list[dict], str]] = {}
        for r in self.repo.daily(dias[0], dias[-1]):
            medido, caido = round((r["observed_ms"] or 0) / 1000), round((r["down_ms"] or 0) / 1000)
            if medido and r["network"] == network:
                salida[r["day"]] = ([{"state": "corte", "seconds": caido}, {"state": "ok", "seconds": medido - caido}],
                                    SOLO_RESUMEN)
            elif medido:
                salida.setdefault(r["day"], ([], OTRA_RED))
        return salida

    def rollup(self) -> int:
        """Resume por dia y red lo que aun tiene muestras. Idempotente."""
        ahora = self._now()
        primera = parse_iso(self.repo.first_sample_at())
        if primera is None:
            return 0
        hoy = local_day(ahora, self.local_tz)
        # Al arrancar, todo lo pendiente; despues, desde el ultimo dia resumido, que
        # pudo quedar a medias. «Ayer» no basta: la PC pudo dormir varios dias.
        dia = local_day(primera, self.local_tz)
        if self._resumido is not None:
            dia = max(dia, min(self._resumido, shift_day(hoy, -1)))
        filas = []
        while dia <= hoy:
            t0, t1 = day_bounds(dia, self.local_tz)
            muestras = self.repo.samples(t0, t1)
            for red in dict.fromkeys(m["network"] for m in muestras if m["status"] != SIN_RED):
                propias = [m for m in muestras if m["network"] == red]
                r = resumir(propias, self.repo.outages(t0, t1, network=red), t0, min(t1, ahora),
                            ahora=min(t1, ahora))
                filas.append({"day": dia, "network": red,
                              "observed_ms": r["observed_seconds"] * 1000,
                              "down_ms": r["down_seconds"] * 1000, "outages": r["outages"],
                              "samples": r["samples"], "latency_p50_ms": r["latency_p50_ms"],
                              "latency_p95_ms": r["latency_p95_ms"],
                              "loss_avg_pct": r["loss_avg_pct"]})
            dia = shift_day(dia, 1)
        guardadas = self.repo.upsert_daily(filas)
        self._resumido = hoy
        return guardadas

    def prune(self) -> dict:
        """Resume SIEMPRE antes de borrar: una muestra borrada ya no se agrega."""
        self.rollup()
        ahora = self._now()
        hoy = local_day(ahora, self.local_tz)
        # Por dias ENTEROS: con un dia a medio borrar, el resumen del siguiente
        # arranque pisaria el completo con uno parcial.
        return self.repo.prune(
            samples_before=day_bounds(shift_day(hoy, -self.samples_retention_days),
                                      self.local_tz)[0],
            outages_before=ahora - timedelta(days=self.outages_retention_days),
            days_before=shift_day(hoy, -self.outages_retention_days))
