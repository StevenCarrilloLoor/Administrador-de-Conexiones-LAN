"""Test de velocidad de internet contra los endpoints publicos de Cloudflare
(https://speed.cloudflare.com). Sin dependencias pesadas: solo `requests`.

Que mide y como, porque una cifra equivocada es peor que ninguna:

* Latencia: mediana de varias peticiones vacias por una conexion YA abierta,
  menos el tiempo que el servidor declara haber usado. Una sola peticion con
  conexion nueva sumaba los saludos TCP y TLS y triplicaba la cifra (62 ms con
  20 reales, medido).
* Bajada y subida: varias conexiones a la vez durante unos segundos, sin contar
  el arranque (TCP empieza despacio). Se mide el caudal sostenido.
* Demora con carga: la latencia MIENTRAS se descarga. Es lo que se nota cuando
  "internet va lento" porque alguien baja algo (bufferbloat).
* Un codigo HTTP de error es un error: un 429 se media como 0 Mbps de bajada y
  500 de subida.

Todo va acotado por reloj y por bytes: una linea a goteo se corta en el plazo y
una de fibra no gasta gigas. Las duraciones usan el reloj monotonico.
"""
from __future__ import annotations

import logging
import re
import statistics
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("lanmanager.speedtest")

_ENDPOINT = "https://speed.cloudflare.com"

SEGUNDOS_BAJADA = 8.0
SEGUNDOS_SUBIDA = 7.0
ARRANQUE = 1.5                      # primeros segundos que no cuentan
CONEXIONES = 4
TOPE_BAJADA = 250_000_000           # bytes: con fibra se llega antes que al plazo
TOPE_SUBIDA = 100_000_000
TROZO_BAJADA = 25_000_000
TROZO_SUBIDA = 1_000_000
MUESTRAS_LATENCIA = 12
AVISO_CADA = 0.5                    # segundos entre dos «por ahora» de la misma fase


class PruebaRechazada(Exception):
    """El servidor no acepto la prueba: no hay medida que dar."""


def _revisar(respuesta) -> None:
    codigo = int(respuesta.status_code)
    if codigo < 400:
        return
    if codigo == 429:
        raise PruebaRechazada("El servidor de la prueba pide esperar: se han hecho demasiadas "
                              "seguidas. Inténtalo dentro de unos minutos.")
    raise PruebaRechazada(f"El servidor de la prueba respondió con un error (HTTP {codigo}).")


_PROCESO_RE = re.compile(r"cfRequestDuration;dur=([\d.]+)")


def _tiempo_servidor(respuesta) -> float:
    """Milisegundos que el servidor dice haber tardado; no son de la linea."""
    m = _PROCESO_RE.search(str((getattr(respuesta, "headers", None) or {}).get("Server-Timing", "")))
    return float(m.group(1)) if m else 0.0


def caudal_mbps(marcas: list[tuple], *, arranque: float) -> Optional[float]:
    """Mbps sostenidos: [(segundos al acabar el trozo, bytes[, segundos al empezarlo])].

    Descarta el arranque si despues queda al menos un segundo medido; en una
    prueba muy corta usa todo lo que hay (mejor eso que nada). Un trozo grande que
    empezo durante el arranque cuenta solo por su parte de despues: anotarlo entero
    inflaba la subida un 20 % en lineas normales.
    """
    if not marcas:
        return None
    marcas = sorted(marcas)
    fin = marcas[-1][0]
    desde = arranque if fin - arranque >= 1.0 else 0.0
    bytes_ = 0.0
    for t, n, *resto in marcas:
        if t > desde:
            inicio = resto[0] if resto else t
            bytes_ += n * (t - max(desde, inicio)) / (t - inicio) if t > inicio else n
    duracion = fin - desde
    return round(bytes_ * 8 / 1e6 / duracion, 2) if duracion > 0 and bytes_ else None


def demora_por_carga(reposo_ms: Optional[float], cargada_ms: Optional[float]) -> Optional[dict]:
    """Cuanto empeora la conexion mientras alguien descarga, en palabras."""
    if reposo_ms is None or cargada_ms is None:
        return None
    extra = max(0.0, cargada_ms - reposo_ms)
    nivel, texto = (
        ("bien", "Aunque alguien descargue, las llamadas y los juegos no lo notan.") if extra < 30 else
        ("regular", "Cuando alguien descarga, las llamadas y los juegos pueden dar tirones.") if extra < 100 else
        ("mal", "Cuando alguien descarga o sube algo, todo lo demás va lento. Suele mejorar activando QoS "
                "o «SQM» en el router, o limitando esa descarga."))
    return {"level": nivel, "extra_ms": round(extra, 1), "text": texto}


class _Medidor:
    """Una prueba completa. La sesion y el reloj se inyectan para probarla sin red."""

    def __init__(self, sesiones: Callable[[], object], *, timeout: float, max_seconds: float,
                 conexiones: int, avisar: Optional[Callable[[str, dict], None]],
                 avance: Optional[Callable[[str, float], None]] = None):
        self.sesiones = sesiones
        self.max_seconds = max(1.0, float(max_seconds))
        # Cada operacion de socket se acota al menor de los dos: una fase nunca
        # espera mas que el plazo entero.
        self.timeout = max(1.0, min(float(timeout), self.max_seconds))
        self.conexiones = max(1, int(conexiones))
        self.avisar = avisar or (lambda fase, datos: None)
        self.avance = avance
        self._avisado = 0.0
        self._candado = threading.Lock()

    # -- latencia ---------------------------------------------------------------
    def _una(self, sesion) -> float:
        t0 = time.monotonic()
        r = sesion.get(f"{_ENDPOINT}/__down?bytes=0", timeout=min(10.0, self.timeout))
        ms = (time.monotonic() - t0) * 1000.0
        _revisar(r)
        return max(0.1, ms - _tiempo_servidor(r))

    def latencia(self, veces: int) -> list[float]:
        sesion = self.sesiones()
        self._una(sesion)                         # abre la conexion: no cuenta
        return [self._una(sesion) for _ in range(max(1, veces))]

    def _latencia_mientras(self, parar: threading.Event, salida: list[float]) -> None:
        try:
            sesion = self.sesiones()
            self._una(sesion)
            while not parar.wait(0.25):
                salida.append(self._una(sesion))
        except Exception:
            log.debug("Sin latencia con carga", exc_info=True)

    # -- transferencias -----------------------------------------------------------
    def _repartir(self, trabajo: Callable[[object, float, float, list], None],
                  segundos: float) -> list[tuple[float, int]]:
        marcas: list[tuple[float, int]] = []
        errores: list[Exception] = []
        inicio = time.monotonic()
        limite = inicio + min(segundos, self.max_seconds)

        def uno() -> None:
            try:
                trabajo(self.sesiones(), inicio, limite, marcas)
            except Exception as exc:
                errores.append(exc)

        if self.conexiones == 1:
            uno()
        else:
            hilos = [threading.Thread(target=uno, daemon=True) for _ in range(self.conexiones)]
            for h in hilos:
                h.start()
            for h in hilos:
                h.join(self.timeout + segundos + 2.0)
        rechazo = next((e for e in errores if isinstance(e, PruebaRechazada)), None)
        if rechazo is not None and not marcas:
            raise rechazo
        if errores and not marcas:
            raise errores[0]
        return marcas

    def _anotar(self, marcas: list, inicio: float, n: int, tope: int,
                empezo: Optional[float] = None) -> bool:
        """Anota un trozo; False si ya se llego al tope de bytes."""
        with self._candado:
            ahora = time.monotonic()
            fin = ahora - inicio
            marcas.append((fin, n) if empezo is None else (fin, n, empezo - inicio))
            sigue = sum(m[1] for m in marcas) < tope
            copia = None
            if self.avance is not None and ahora - self._avisado >= AVISO_CADA:
                self._avisado, copia = ahora, list(marcas)
        if copia:
            self._contar("bajada" if empezo is None else "subida", copia)
        return sigue

    def _contar(self, fase: str, marcas: list) -> None:
        """Lo que va saliendo. Contarlo no puede estropear la medida."""
        try:
            mbps = caudal_mbps(marcas, arranque=ARRANQUE)
            if mbps is not None:
                self.avance(fase, mbps)
        except Exception:
            log.debug("No se pudo contar el avance de la prueba", exc_info=True)

    def bajada(self, total: int) -> list[tuple[float, int]]:
        trozo = min(TROZO_BAJADA, total)

        def trabajo(sesion, inicio, limite, marcas):
            while time.monotonic() < limite:
                with sesion.get(f"{_ENDPOINT}/__down?bytes={trozo}", stream=True,
                                timeout=self.timeout) as r:
                    _revisar(r)
                    for parte in r.iter_content(65536):
                        sigue = self._anotar(marcas, inicio, len(parte), total)
                        if time.monotonic() >= limite or not sigue:
                            return
        return self._repartir(trabajo, SEGUNDOS_BAJADA)

    def subida(self, total: int) -> list[tuple[float, int]]:
        datos = b"0" * min(TROZO_SUBIDA, total)

        def trabajo(sesion, inicio, limite, marcas):
            while time.monotonic() < limite:
                empezo = time.monotonic()
                _revisar(sesion.post(f"{_ENDPOINT}/__up", data=datos, timeout=self.timeout))
                if not self._anotar(marcas, inicio, len(datos), total, empezo):
                    return
        return self._repartir(trabajo, SEGUNDOS_SUBIDA)


def run_speedtest(download_bytes: int = TOPE_BAJADA,
                  upload_bytes: int = TOPE_SUBIDA,
                  timeout: float = 30.0,
                  max_seconds: float = 30.0,
                  *, connections: int = CONEXIONES,
                  latency_samples: int = MUESTRAS_LATENCIA,
                  on_phase: Optional[Callable[[str, dict], None]] = None,
                  on_progress: Optional[Callable[[str, float], None]] = None,
                  sesiones: Optional[Callable[[], object]] = None) -> dict:
    """Mide la conexion. Nunca lanza: {"ok": False, "error": ...} si no se pudo.

    `on_phase("latencia"|"bajada"|"subida", datos)` avisa al acabar cada fase y
    `on_progress("bajada"|"subida", mbps)` dice, un par de veces por segundo, lo que va.
    """
    if sesiones is None:
        try:
            import requests
        except Exception as exc:  # pragma: no cover
            return {"ok": False, "error": f"falta 'requests': {exc}"}
        sesiones = requests.Session
    m = _Medidor(sesiones, timeout=timeout, max_seconds=max_seconds, conexiones=connections,
                 avisar=on_phase, avance=on_progress)
    try:
        reposo = m.latencia(latency_samples)
        latencia = round(statistics.median(reposo), 1)
        saltos = [abs(a - b) for a, b in zip(reposo, reposo[1:])]
        jitter = round(sum(saltos) / len(saltos), 1) if saltos else None
        m.avisar("latencia", {"latency_ms": latencia, "jitter_ms": jitter})

        cargadas: list[float] = []
        parar = threading.Event()
        testigo = None
        if connections > 1:
            testigo = threading.Thread(target=m._latencia_mientras, args=(parar, cargadas),
                                       daemon=True)
            testigo.start()
        try:
            bajada = m.bajada(max(1, int(download_bytes)))
        finally:
            parar.set()
            if testigo is not None:
                testigo.join(3.0)
        mbps_bajada = caudal_mbps(bajada, arranque=ARRANQUE)
        cargada = round(statistics.median(cargadas), 1) if len(cargadas) >= 3 else None
        m.avisar("bajada", {"download_mbps": mbps_bajada, "loaded_latency_ms": cargada})

        subida = m.subida(max(1, int(upload_bytes)))
        mbps_subida = caudal_mbps(subida, arranque=ARRANQUE)
        m.avisar("subida", {"upload_mbps": mbps_subida})
    except PruebaRechazada as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        log.info("Fallo el test de velocidad", exc_info=True)
        return {"ok": False, "error": "No se pudo completar la prueba: se perdió la conexión con el "
                                      f"servidor ({type(exc).__name__})."}
    if mbps_bajada is None and mbps_subida is None:
        return {"ok": False, "error": "La conexión no llegó a transferir nada en el tiempo de la prueba."}
    return {
        "ok": True, "latency_ms": latencia, "jitter_ms": jitter, "loaded_latency_ms": cargada,
        "bufferbloat": demora_por_carga(latencia, cargada),
        "download_mbps": mbps_bajada, "upload_mbps": mbps_subida,
        "downloaded_bytes": sum(m[1] for m in bajada), "uploaded_bytes": sum(m[1] for m in subida),
        # La prueba acaba siempre por reloj: ya no hay medidas "a medias".
        "truncated": False, "server": _ENDPOINT,
    }


def _en_mbps(valor: float) -> str:
    """212.34 -> «212»; por debajo de 10, con un decimal y coma."""
    return f"{round(valor) if valor >= 10 else round(valor, 1):g}".replace(".", ",")


def frente_al_plan(resultado: dict, plan_bajada: Optional[float],
                   plan_subida: Optional[float] = None) -> Optional[dict]:
    """Que parte de lo contratado llega. None si no se dijo cuanto se contrato."""
    if not plan_bajada or resultado.get("download_mbps") is None:
        return None
    pct = round(100.0 * resultado["download_mbps"] / float(plan_bajada))
    nivel = "bien" if pct >= 80 else "regular" if pct >= 50 else "mal"
    texto = (f"Llegan {_en_mbps(resultado['download_mbps'])} de los {_en_mbps(float(plan_bajada))} Mbps "
             f"contratados ({pct} %).")
    if nivel != "bien":
        texto += {
            "cable": " Se midió por cable, así que el límite no es tu Wi‑Fi: puedes reclamar al proveedor "
                     "con esta cifra.",
            "wifi": " La prueba se hizo por Wi‑Fi: repítela por cable antes de reclamar, porque el Wi‑Fi "
                    "también limita.",
            "vpn": " La prueba salió por una VPN, que también limita: apágala y repítela por cable antes de "
                   "reclamar.",
        }.get(resultado.get("medium"), " Repítela con la PC conectada por cable antes de reclamar.")
    salida = {"level": nivel, "download_pct": pct, "text": texto}
    if plan_subida and resultado.get("upload_mbps") is not None:
        salida["upload_pct"] = round(100.0 * resultado["upload_mbps"] / float(plan_subida))
    return salida
