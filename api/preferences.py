"""Preferencias que se cambian desde el panel y se aplican al momento.

Viven en la tabla `settings` (clave pref_*). Los ajustes que solo se leen al
arrancar (puerto, intervalos...) siguen en config.ini: ver api/settings_spec.py.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

_HORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _si_no(v: Any) -> bool:
    if not isinstance(v, bool):
        raise ValueError("tiene que ser sí o no")
    return v


def _mbps(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("tiene que ser un número de Mbps, o vacío si no lo sabes")
    if not 0.1 <= float(v) <= 100_000:
        raise ValueError("tiene que estar entre 0,1 y 100.000 Mbps")
    return float(v)


def _hora(v: Any) -> str:
    if not isinstance(v, str) or not _HORA.match(v.strip()):
        raise ValueError("tiene que ser una hora como 20:30")
    return v.strip()


def _nombres(v: Any) -> list[str]:
    if not isinstance(v, list) or any(not isinstance(n, str) for n in v):
        raise ValueError("tiene que ser una lista de nombres")
    limpios = [n.strip()[:60] for n in v if n.strip()]
    return list(dict.fromkeys(limpios))[:50]


def _frecuencia(v: Any) -> str:
    if v not in ("off", "daily", "6h"):
        raise ValueError("tiene que ser off, daily o 6h")
    return v


# nombre -> (valor por defecto, validador)
DEFINICION: dict[str, tuple[Any, Callable[[Any], Any]]] = {
    # Vigilancia de internet: dos conexiones minimas cada 30 s. Encendida, porque
    # un historial que empieza el dia que se cae internet no sirve para reclamar.
    "internet_monitor": (True, _si_no),
    # Escucha de DHCP sin enviar nada (ver config.example.ini).
    "passive_dhcp": (False, _si_no),
    # Lo que se paga al proveedor, para decir que parte llega.
    "plan_down_mbps": (None, _mbps),
    "plan_up_mbps": (None, _mbps),
    # Cada prueba gasta hasta 350 MB: apagada salvo que se pida.
    "speedtest_auto": ("off", _frecuencia),
    # Preguntar al router cada minuto cuanto trafico ha pasado (UPnP, solo lectura).
    "router_traffic": (False, _si_no),
    # Revisar los puertos cada semana, solo de los equipos registrados a mano. Apagada:
    # son unas 80 conexiones por equipo.
    "port_review_auto": (False, _si_no),
    # Resumen del dia por el canal de avisos configurado.
    "daily_digest": (False, _si_no),
    "daily_digest_time": ("20:30", _hora),
    # Personas de las que se avisa cuando llegan o se van.
    "notify_people": ([], _nombres),
}


# Como se llama cada una para la persona: los errores la nombran, y el nombre
# interno (plan_down_mbps) no le dice nada a nadie.
NOMBRES = {
    "internet_monitor": "Vigilar internet",
    "passive_dhcp": "Escuchar a los equipos al conectarse",
    "plan_down_mbps": "Bajada contratada",
    "plan_up_mbps": "Subida contratada",
    "speedtest_auto": "Prueba de velocidad automática",
    "router_traffic": "Preguntar al router cuánto se ha usado",
    "port_review_auto": "Revisar los puertos cada semana",
    "daily_digest": "Resumen del día",
    "daily_digest_time": "Hora del resumen",
    "notify_people": "Avisar de quién llega o se va",
}


class PreferenciaInvalida(ValueError):
    """`campo`: la clave junto a la que se pinta el error (None si no existe)."""

    def __init__(self, texto: str, campo: Optional[str] = None):
        super().__init__(texto)
        self.campo = campo


class Preferencias:
    def __init__(self, settings, *, por_defecto: Optional[dict] = None):
        self.settings = settings
        self._base = {k: v[0] for k, v in DEFINICION.items()}
        self._base.update(por_defecto or {})

    def get(self, nombre: str) -> Any:
        crudo = self.settings.get(f"pref_{nombre}")
        if crudo is None:
            return self._base[nombre]
        try:
            return DEFINICION[nombre][1](json.loads(crudo))
        except (ValueError, TypeError):
            return self._base[nombre]       # un valor ilegible no rompe la app

    def todas(self) -> dict:
        return {nombre: self.get(nombre) for nombre in DEFINICION}

    def actualizar(self, cambios: dict) -> dict:
        """Valida TODO antes de guardar nada. PreferenciaInvalida con el campo y el motivo."""
        limpios = {}
        for nombre, valor in cambios.items():
            if nombre not in DEFINICION:
                raise PreferenciaInvalida(f"No existe el ajuste «{nombre}».")
            try:
                limpios[nombre] = DEFINICION[nombre][1](valor)
            except ValueError as exc:
                raise PreferenciaInvalida(f"«{NOMBRES.get(nombre, nombre)}» {exc}.", nombre) from exc
        for nombre, valor in limpios.items():
            self.settings.set(f"pref_{nombre}", json.dumps(valor, ensure_ascii=False))
        return self.todas()
