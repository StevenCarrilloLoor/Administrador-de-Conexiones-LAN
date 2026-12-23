"""Une la vigilancia de internet, sus avisos y el test de velocidad.

agent/internet_monitor.py mide y decide; aqui se convierte en alertas, en avisos
al movil y en historial. La app monta UNA instancia en `app.state.connectivity`.

El aviso de «se fue internet» no puede salir por Telegram ni ntfy mientras no hay
internet: se guarda como alerta en el momento y se manda al volver, con cuanto
duro y que fallo.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from db.connectivity import InternetRepository, SpeedTestRepository
from db.repositories import AlertRepository, parse_iso

from . import internet_monitor as im
from . import speedtest
from .en_palabras import varios

log = logging.getLogger("lanmanager.connectivity")

ALERTA_INTERNET = "internet_down"
# Una prueba automatica nunca coincide con otra ni empieza en pleno corte.
PERIODO_AUTO = {"daily": timedelta(hours=24), "6h": timedelta(hours=6)}


# Las fases de una prueba de velocidad, en orden, y el dato que da cada una.
FASES = (("latencia", "Respuesta", "latency_ms", "ms"), ("bajada", "Bajada", "download_mbps", "Mbps"),
         ("subida", "Subida", "upload_mbps", "Mbps"))


def _misma_red(a: str, b: str) -> bool:
    """«rango@MAC del router». Donde falta la MAC basta el rango; si no se sabe ni eso, no se descarta."""
    (ra, _, ma), (rb, _, mb) = a.partition("@"), b.partition("@")
    return not ra or not rb or (ra == rb and (not ma or not mb or ma == mb))


class Ocupado(Exception):
    """Ya hay una prueba de velocidad en marcha."""


class ConnectivityService:
    def __init__(self, db, *, preferencias: Callable[[str], object],
                 notify: Optional[Callable[[str, str], None]] = None,
                 broadcast: Optional[Callable[[dict], None]] = None,
                 gateways: Callable[[], dict] = dict,
                 sondas: Optional[im.Sondas] = None,
                 samples_retention_days: int = 7, outages_retention_days: int = 400,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 local_tz=None):
        self.alerts = AlertRepository(db)
        self.speeds = SpeedTestRepository(db)
        self._pref = preferencias
        self._notify = notify or (lambda titulo, texto: None)
        self._broadcast = broadcast or (lambda mensaje: None)
        self._gateways = gateways
        self._now = now
        self.local_tz = local_tz
        self._redes: dict[str, str] = {}         # {rango: "rango@MAC" mas reciente}
        self._probando = threading.Lock()
        self.fase: Optional[dict] = None
        self._medido: dict[str, float] = {}      # {fase: valor} de la prueba en curso
        self._en_curso: Optional[str] = None     # la fase que se esta midiendo ahora
        self._auto_intentado: Optional[datetime] = None
        self.monitor = im.InternetMonitor(
            InternetRepository(db), sondas=sondas, red_provider=self.red,
            on_outage=self._al_cortarse, on_sample=self._al_medir,
            enabled=lambda: bool(self._pref("internet_monitor")), now=now,
            samples_retention_days=samples_retention_days,
            outages_retention_days=outages_retention_days, local_tz=local_tz)
        self._ultimo_estado: Optional[str] = None

    # -- ciclo de vida ----------------------------------------------------------
    def start(self) -> None:
        self.monitor.start()

    def stop(self) -> None:
        self.monitor.stop()

    def red(self, cidr: str) -> str:
        """"cidr@MAC-del-router": dos casas con el mismo rango no se mezclan."""
        cidr = str(cidr)
        mac = (self._gateways() or {}).get(cidr)
        previa = self._redes.get(cidr)
        if mac:
            self._redes[cidr] = f"{cidr}@{str(mac).upper()}"
            if previa == cidr:
                self.monitor.repo.rename_network(cidr, self._redes[cidr])
        elif previa is None:
            # Recien abierta, o el router no contesta: que calle no lo convierte en
            # otro. Se sigue en la ultima red de ese rango hasta ver otra MAC.
            self._redes[cidr] = self.monitor.repo.last_network(cidr) or cidr
        return self._redes[cidr]

    # -- cortes -----------------------------------------------------------------
    def _al_cortarse(self, evento: str, corte: dict) -> Optional[int]:
        frase = im.frase_corte(corte, self.local_tz)
        alerta = corte.get("alert_id")
        if evento == "volvio":                   # se cerro sin saber el final, y ya hay internet
            if alerta:
                self.alerts.update_message(alerta, f"Volvió internet. {frase}")
                if corte.get("end_reason") == im.SIN_RED:
                    self._notify("Volvió internet", frase)
            return alerta
        if evento != "cerrado":
            if not alerta:
                return self.alerts.add(ALERTA_INTERNET, f"Sin internet. {frase}", severity="warning")
            if evento == "reabierto":
                self.alerts.update_message(alerta, f"Sin internet. {frase}")
            return alerta
        texto = frase if corte.get("unknown_end") else f"Volvió internet. {frase}"
        if alerta:
            self.alerts.update_message(alerta, texto)
        else:
            alerta = self.alerts.add(ALERTA_INTERNET, texto, severity="warning")
        if not corte.get("unknown_end"):
            self._notify("Volvió internet", frase)
        return alerta

    def _al_medir(self, estado: dict) -> None:
        # Al panel, solo si alguien mira y sin repetir el informe entero.
        self._broadcast({"type": "internet", "data": estado})

    # -- velocidad --------------------------------------------------------------
    def _contexto(self) -> dict:
        try:
            entorno = self.monitor.sondas.entorno()
        except Exception:
            log.debug("Sin datos de por donde sale la PC", exc_info=True)
            return {"network": "", "medium": None, "signal_pct": None}
        medio = entorno.get("medium")
        return {"network": self.red(entorno.get("cidr") or ""), "medium": medio,
                "signal_pct": self.monitor.sondas.senal() if medio == "wifi" else None}

    def probar_velocidad(self, *, origen: str = "manual",
                         medir: Optional[Callable[[Callable], dict]] = None) -> dict:
        """Una prueba completa, guardada. Lanza Ocupado si ya hay una en curso."""
        if not self._probando.acquire(blocking=False):
            raise Ocupado("Ya hay una prueba de velocidad en marcha.")
        try:
            self._fase("empezando", {})
            contexto = self._contexto()
            medir = medir or (lambda avisar: speedtest.run_speedtest(on_phase=avisar, on_progress=self._avance))
            resultado = {**medir(self._fase), **contexto, "origin": origen}
            if resultado.get("ok"):
                resultado["id"] = self.speeds.add(resultado, self._now())
                resultado["measured_at"] = self._now().isoformat()
                resultado["plan"] = self.frente_al_plan(resultado)
            return resultado
        finally:
            self.fase = self._en_curso = None
            self._probando.release()
            self._broadcast({"type": "speedtest", "data": {"phase": "fin"}})

    def _fase(self, fase: str, datos: dict) -> None:
        """Acabo una fase (`phase`) y empieza la siguiente."""
        claves = [f[0] for f in FASES]
        hechas = claves.index(fase) + 1 if fase in claves else 0
        if not hechas:
            self._medido = {}
        for clave, _, campo, _ in FASES:
            if clave == fase:
                self._medido[clave] = datos.get(campo)
        self._en_curso = claves[hechas] if hechas < len(claves) else None
        self._difundir_fase({"phase": fase, **datos})

    def _avance(self, fase: str, valor: float) -> None:
        """Lo que va saliendo en la fase en curso; un hilo rezagado no pisa lo que ya acabo."""
        if fase == self._en_curso and self.fase is not None:
            self._medido[fase] = valor
            self._difundir_fase(self.fase)

    def _difundir_fase(self, datos: dict) -> None:
        """`steps`: las tres fases con su estado (hecho, va o falta) y lo medido hasta ahora."""
        claves = [f[0] for f in FASES]
        va = claves.index(self._en_curso) if self._en_curso else len(claves)
        pasos = [{"key": clave, "name": nombre, "state": "hecho" if i < va else "va" if i == va else "falta",
                  "value": self._medido.get(clave), "unit": unidad}
                 for i, (clave, nombre, _, unidad) in enumerate(FASES)]
        self.fase = {**datos, "steps": pasos}
        self._broadcast({"type": "speedtest", "data": self.fase})

    def frente_al_plan(self, resultado: dict) -> Optional[dict]:
        return speedtest.frente_al_plan(resultado, self._pref("plan_down_mbps"),
                                        self._pref("plan_up_mbps"))

    def red_de_ahora(self) -> str:
        """La red en la que está esta PC, se vigile internet o no. Sin ninguna, la última que se midió.

        Con la vigilancia apagada, la última medida puede ser la de otra casa: el historial y el informe eran de allí."""
        if red := (self.monitor.current() or {}).get("network"):
            return red
        try:
            cidr = self.monitor.sondas.entorno().get("cidr")
        except Exception:
            log.debug("Sin datos de por donde sale la PC", exc_info=True)
            cidr = None
        return (self.red(cidr) if cidr else self.monitor.repo.last_network()) or ""

    def historial_velocidad(self, limit: int = 60) -> dict:
        """Las pruebas de la red en la que está esta PC. Las de otra casa no dicen si llega lo contratado en esta:
        solo se cuenta cuántas hay (`elsewhere`)."""
        todas = self.speeds.recent(1000)
        aqui = self.red_de_ahora()
        propias = [f for f in todas if _misma_red(f["network"], aqui)]
        filas, otras = propias[:limit], len(todas) - len(propias)
        for f in filas:
            f["truncated"] = bool(f["truncated"])
            f["plan"] = self.frente_al_plan(f)
            f["bufferbloat"] = speedtest.demora_por_carga(f["latency_ms"], f["loaded_latency_ms"])
        bajadas = sorted(f["download_mbps"] for f in filas if f["download_mbps"] is not None)
        return {"tests": filas, "running": self._probando.locked(), "phase": self.fase, "elsewhere": otras,
                "elsewhere_text": f"Hay {varios(otras, 'prueba hecha', 'pruebas hechas')} en otras redes: no se comparan "
                                  "con las de esta." if otras else None,
                "typical_download_mbps": bajadas[len(bajadas) // 2] if len(bajadas) >= 3 else None,
                "plan": {"down_mbps": self._pref("plan_down_mbps"),
                         "up_mbps": self._pref("plan_up_mbps")}}

    def prueba_programada(self) -> Optional[dict]:
        """La llama el planificador cada pocos minutos; casi siempre no hace nada."""
        periodo = PERIODO_AUTO.get(str(self._pref("speedtest_auto")))
        if periodo is None or self.monitor.current().get("status") not in (None, im.OK):
            return None
        ahora = self._now()
        ultimas = self.speeds.recent(1)
        previa = parse_iso(ultimas[0]["timestamp"]) if ultimas else None
        # Un fallo tambien cuenta como intento: no se reintenta cada 5 minutos.
        marcas = [m for m in (previa, self._auto_intentado) if m is not None]
        if marcas and ahora - max(marcas) < periodo:
            return None
        self._auto_intentado = ahora
        try:
            return self.probar_velocidad(origen="programada")
        except Ocupado:
            return None

    def prune(self) -> dict:
        return self.monitor.prune()
