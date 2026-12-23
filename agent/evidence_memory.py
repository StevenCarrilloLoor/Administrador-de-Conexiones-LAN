"""Cuánto vale hoy lo que se supo de un equipo ayer.

La identificación junta lo de ahora con lo guardado, y antes comparaba solo puntos: un dato fuerte ganaba para
siempre, aunque fuera de hace meses y el equipo llevara miles de rondas diciendo otra cosa. Aquí se decide cuándo
un dato viejo deja paso.

La regla: **el tiempo no borra lo que nadie contradice.** Un teléfono dormido no pierde su nombre por callar. Un
dato pierde fuerza cuando se cumplen las dos cosas, y solo frente a otro que choca con él:

* lleva RONDAS rondas sin repetirse estando el equipo despierto (`missed`). Un equipo apagado o dormido no
  contesta a nada, y su silencio no dice nada;
* ha pasado más de DIAS_DE_GRACIA desde la última vez que se vio (`observed_at`) o que otra fuente dijo lo mismo
  (`confirmed_at`). Una tarde ocupado no basta. Los días en que nadie le preguntó (la PC apagada, el equipo dormido
  o de viaje) no cuentan: se apartan en `away`, y `asked_at` es la última ronda en que calló despierto.

Los servicios (puertos y anuncios) sí se olvidan, porque son lo que el equipo tiene abierto y no quién es.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from db.repositories import parse_iso

from .device_type import familia_de_tipo

RONDAS = 8                # dos horas a una ronda cada 15 min
DIAS_DE_GRACIA = 14
VIDA_MEDIA = 30           # pasada la gracia, cada 30 días vale la mitad
DIAS_DE_SERVICIO = 30
_SILENCIO = ("missed", "asked_at", "away")


def _dias(fecha: object, ahora: datetime) -> Optional[float]:
    cuando = parse_iso(str(fecha)) if fecha else None
    if cuando is None:
        return None
    if cuando.tzinfo is None:
        cuando = cuando.replace(tzinfo=timezone.utc)
    return (ahora - cuando).total_seconds() / 86400


def puntos(item: dict) -> int:
    return int(item.get("confidence") or 0)


def ultima_vez(item: dict) -> object:
    """Cuándo se supo por última vez, lo dijera su fuente u otra."""
    return item.get("confirmed_at") or item.get("observed_at")


def _dias_preguntando(item: dict, fecha: object, ahora: datetime) -> Optional[float]:
    """Los días desde `fecha` en que se le pudo oír: hasta la última ronda en que calló, que dormido no gasta nada."""
    dias = _dias(fecha, parse_iso(item.get("asked_at")) or ahora)
    return None if dias is None else dias - float(item.get("away") or 0)


def confirmar(item: dict, cuando: datetime) -> dict:
    """El mismo dato, repetido hoy por otra fuente: las rondas en silencio se cuentan seguidas y desde aquí.

    `observed_at` no se toca: es cuándo lo dijo la fuente que se enseña."""
    return {**{k: v for k, v in item.items() if k not in _SILENCIO}, "confirmed_at": cuando.isoformat()}


def callado(item: dict) -> bool:
    """Se le ha preguntado bastantes veces, despierto, y no lo ha repetido."""
    return int(item.get("missed") or 0) >= RONDAS


def vigencia(item: dict, ahora: datetime) -> int:
    """Los puntos que le quedan a un dato frente a otro que lo contradice."""
    dias = _dias_preguntando(item, ultima_vez(item), ahora)
    if not callado(item) or dias is None or dias <= DIAS_DE_GRACIA:
        return puntos(item)
    return round(puntos(item) * 0.5 ** ((dias - DIAS_DE_GRACIA) / VIDA_MEDIA))


def sigue_abierto(servicio: dict, ahora: datetime) -> bool:
    """Un servicio no se da por cerrado porque falte unas rondas: la misma regla que `vigencia`, con su fecha."""
    dias = _dias_preguntando(servicio, servicio.get("seen_at"), ahora)
    return not callado(servicio) or dias is not None and dias <= DIAS_DE_GRACIA


def da_senales(fresco: dict) -> bool:
    """Si en esta ronda el equipo contestó o anunció algo: despierto."""
    return bool(fresco.get("services") or fresco.get("open_ports") or any(
        str(item.get("source") or "").startswith(("NetBIOS", "SSDP", "mDNS", "DNS-SD", "WS-Discovery", "SNMP", "Dahua"))
        for item in fresco.get("evidence") or ()))


def sin_repetir(item: dict, despierto: bool, ahora: datetime, visto: object = None) -> dict:
    """El mismo dato, un silencio más viejo si el equipo estaba para contestar.

    `visto`: cuándo se supo por última vez, si se puede asegurar que desde entonces no se le ha preguntado. De un
    dato guardado antes de que se apuntaran los silencios, o que ya lleva alguno sin su fecha, no se puede: ahí
    cuentan todos los días."""
    copia = dict(item)
    if despierto:
        hueco = _dias(copia.get("asked_at") or (None if copia.get("missed") else visto), ahora) or 0
        fuera = float(copia.pop("away", 0) or 0) + max(hueco - 1, 0)        # una ronda gasta como mucho un día
        # Nunca más días que los que han pasado: con la hora mal en una sola ronda, el salto se quedaba para siempre.
        fuera = min(fuera, max(_dias(copia.get("seen_at") or ultima_vez(copia), ahora) or 0, 0))
        copia.update(missed=int(copia.get("missed") or 0) + 1, asked_at=ahora.isoformat(), **({"away": round(fuera, 2)} if fuera else {}))
    return copia


def silencio(items: Iterable[dict]) -> dict:
    """El silencio de lo que depende de varios datos a la vez: el del que más lleva callado."""
    callados = [i for i in items if i.get("missed")]
    if not callados:
        return {}
    junto = {"missed": max(int(i["missed"]) for i in callados), "away": max(float(i.get("away") or 0) for i in callados),
             "asked_at": max(str(i.get("asked_at") or "") for i in callados)}
    return {k: v for k, v in junto.items() if v}


def _clave(servicio: dict) -> tuple:
    return (str(servicio.get("name", "")), int(servicio.get("port") or 0), str(servicio.get("instance") or ""))


def fusionar_servicios(antes: Iterable[dict], ahora: Iterable[dict], cuando: datetime,
                       despierto: bool) -> tuple[list[dict], bool]:
    """(servicios, si caducó alguno). Lo que contesta hoy lleva la fecha de hoy.

    Uno guardado antes de que se apuntaran las fechas no dice de cuándo es: para él solo cuentan las rondas.
    """
    salida, vistos = [], set()
    for servicio in ahora:
        if _clave(servicio) not in vistos:
            vistos.add(_clave(servicio))
            nuevo = {k: v for k, v in servicio.items() if k not in _SILENCIO}
            salida.append({**nuevo, "seen_at": cuando.isoformat()})
    caduco = False
    for servicio in antes:
        if not isinstance(servicio, dict) or _clave(servicio) in vistos:
            continue
        vistos.add(_clave(servicio))
        viejo = sin_repetir(servicio, despierto, cuando, servicio.get("seen_at"))
        dias = _dias_preguntando(viejo, viejo.get("seen_at"), cuando)
        if callado(viejo) and (dias is None or dias > DIAS_DE_SERVICIO):
            caduco = True
        else:
            salida.append(viejo)
    return salida, caduco


def chocan(a: object, b: object) -> bool:
    """Dos tipos que no pueden ser el mismo aparato: se sabe la familia de los dos, y son distintas."""
    una, otra = familia_de_tipo(a), familia_de_tipo(b)
    return bool(una and otra and una != otra)


def elegir_tipo(candidatos: Iterable[tuple[int, dict]]) -> Optional[dict]:
    """El mejor de [(vigencia, dato)].

    Gana el que más vale HOY; pero si no contradice al más fuerte de todos, se queda el más fuerte, que suele ser
    el más concreto: «Apple (iPhone/Mac/iPad)», del fabricante, no desmiente a «iPhone 15».
    """
    lista = sorted(candidatos, key=lambda c: (c[0], str(c[1].get("value")), str(c[1].get("source"))), reverse=True)
    if not lista:
        return None
    hoy = lista[0][1]
    fuerte = max((d for _, d in lista), key=lambda d: (puntos(d), str(d.get("value")), str(d.get("source"))))
    return hoy if puntos(fuerte) == puntos(hoy) or chocan(hoy.get("value"), fuerte.get("value")) else fuerte
