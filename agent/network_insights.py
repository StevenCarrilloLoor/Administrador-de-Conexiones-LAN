"""Metricas de salud de la LAN y deteccion no autenticada del router."""
from __future__ import annotations

import logging
import http.client
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from db.database import Database
from db.repositories import (
    DeviceMetricRepository,
    DeviceProfileRepository,
    DeviceRepository,
    iso,
    parse_iso,
    utcnow,
)

from .http_fingerprint import HardDeadline, read_bounded
from .interfaces import list_active_subnets

log = logging.getLogger("lanmanager.insights")

# --------------------------------------------------------------------------- #
# Presencia frente a respuesta ICMP
# --------------------------------------------------------------------------- #
# Muchos equipos presentes no contestan al ping o lo limitan: camaras Dahua,
# televisores, moviles en reposo. Medido sobre una captura real, las camaras
# salian con un 39-45 % de "disponibilidad" mientras el escaner ARP las veia
# conectadas todo el tiempo: la cifra media "responde a ping", no "esta ahi".
#
# Cada muestra lleva ahora en `source` como se confirmo:
#   icmp        respondio al ping (latencia y perdida del propio ping).
#   tcp-routed  red enrutada: confirmado con el sondeo TCP de la presencia enrutada.
#   tcp         no responde a ping, pero completo un handshake TCP con un puerto
#               que su perfil YA tenia abierto (latencia = tiempo de conexion).
#   presence    no respondio a nada, pero el escaner lo ve presente: se guarda
#               como "sin respuesta" (reachable=0) SIN perdida (packet_loss_pct
#               vacio). No es una caida ni un 100 % de perdida.
# `reachable` conserva su significado: "respondio a un sondeo activo".
HEALTH_SOURCES = {
    "icmp": "Respondio al ping ICMP.",
    "tcp-routed": "Red enrutada: confirmado con un sondeo TCP de presencia.",
    "tcp": "No responde a ping; confirmado con una conexion TCP a un puerto "
           "que su perfil ya tenia abierto.",
    "presence": "Presente segun el escaner (ARP o presencia enrutada), pero no "
                "respondio a ping ni a TCP. No cuenta como perdida ni como caida.",
}

HEALTH_CRITERIA = {
    "availability_pct": (
        "Porcentaje de muestras en que el equipo respondio a un sondeo activo: "
        "ping ICMP o, si no responde a ping, una conexion TCP a un puerto que su "
        "perfil ya tenia abierto."
    ),
    "icmp_response_pct": (
        "Porcentaje de muestras con respuesta al ping. Camaras, televisores y "
        "moviles en reposo suelen filtrarlo: un valor bajo no significa caida."
    ),
    "silent_present_pct": (
        "Porcentaje de muestras en que el equipo estaba presente segun el "
        "escaner pero no respondio a ningun sondeo."
    ),
    "avg_loss_pct": (
        "La perdida solo se mide con ping. Las muestras confirmadas por TCP o "
        "por presencia no la tienen y no la penalizan."
    ),
    "sampling": (
        "Solo se miden equipos en linea segun el escaner; un equipo ausente no "
        "genera muestras."
    ),
    "sources": HEALTH_SOURCES,
}

# Orden de preferencia para la confirmacion TCP: primero servicios que casi
# nunca duermen (web, RTSP, Cast), al final los de escritorio.
_TCP_CONFIRM_PREFERENCE = (
    80, 443, 554, 8080, 8443, 8008, 8009, 62078, 7000, 5000, 5001,
    1883, 8883, 9100, 631, 515, 22, 53, 3389, 445, 139,
)
TCP_CONFIRM_TIMEOUT = 0.8
TCP_CONFIRM_MAX_PORTS = 2


def known_tcp_ports(profile: Optional[dict]) -> list[int]:
    """Puertos TCP que la identificacion ya vio abiertos; nunca se adivinan.

    Primero los del ultimo sondeo (``open_ports``) y despues los acumulados en
    ``services``; dentro de cada grupo, por preferencia de confirmacion.
    """
    if not profile:
        return []
    latest: set[int] = set()
    for value in profile.get("open_ports") or []:
        try:
            port = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < port < 65536:
            latest.add(port)
    historic: set[int] = set()
    for item in profile.get("services") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("protocol") or "").lower() != "tcp":
            continue
        try:
            port = int(item.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < port < 65536:
            historic.add(port)
    preference = {port: index for index, port in enumerate(_TCP_CONFIRM_PREFERENCE)}

    def rank(port: int) -> tuple[int, int, int]:
        return (0 if port in latest else 1,
                preference.get(port, len(preference)), port)

    return sorted(latest | historic, key=rank)


def tcp_confirm(ip: str, ports: Iterable[int], *,
                timeout: float = TCP_CONFIRM_TIMEOUT,
                max_ports: int = TCP_CONFIRM_MAX_PORTS) -> dict:
    """Confirma con un handshake TCP (sin enviar datos) que el equipo responde.

    Solo se usa como confirmacion cuando el ping falla y siempre contra puertos
    ya observados abiertos. Un RST tambien prueba que el equipo esta vivo, pero
    entonces no se informa latencia: Windows reintenta el SYN tras un RST y el
    tiempo medido no seria el de ida y vuelta.
    """
    for port in list(ports)[:max(1, int(max_ports))]:
        started = time.perf_counter()
        try:
            with socket.create_connection((ip, int(port)), timeout=timeout):
                elapsed = (time.perf_counter() - started) * 1000.0
            return {"reachable": True, "latency_ms": round(max(0.1, elapsed), 2),
                    "packet_loss_pct": None, "source": "tcp", "port": int(port)}
        except ConnectionRefusedError:
            return {"reachable": True, "latency_ms": None,
                    "packet_loss_pct": None, "source": "tcp", "port": int(port)}
        except OSError:
            continue
    return {"reachable": False, "latency_ms": None,
            "packet_loss_pct": None, "source": "tcp"}


def ping_probe(ip: str, *, count: int = 2, timeout_ms: int = 650) -> dict:
    """Ping localizado de Windows; TTL permite contar respuestas sin depender del idioma."""
    command = ["ping", "-n", str(max(1, count)), "-w", str(max(100, timeout_ms)), ip]
    startupinfo = None
    creationflags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, errors="replace",
            timeout=max(3.0, count * timeout_ms / 1000 + 2.0),
            startupinfo=startupinfo, creationflags=creationflags, check=False,
        )
        output = (completed.stdout or "") + "\n" + (completed.stderr or "")
        reply_lines = [line for line in output.splitlines() if "ttl=" in line.lower()]
        times = []
        for line in reply_lines:
            match = re.search(r"[=<]\s*(\d+(?:[.,]\d+)?)\s*ms", line, re.I)
            if match:
                times.append(max(0.1, float(match.group(1).replace(",", "."))))
        replies = len(reply_lines)
        return {
            "reachable": replies > 0,
            "latency_ms": round(sum(times) / len(times), 2) if times else None,
            "packet_loss_pct": round(100.0 * (max(1, count) - replies) / max(1, count), 1),
            "source": "icmp",
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "reachable": False, "latency_ms": None, "packet_loss_pct": 100.0,
            "source": "icmp", "error": str(exc),
        }


class DeviceHealthService:
    def __init__(self, db: Database, *, online_ttl: int = 90,
                 fallback_probe=None,
                 tcp_probe: Optional[Callable[[str, list[int]], dict]] = None,
                 presence_window: Optional[int] = None):
        self.devices = DeviceRepository(db)
        self.metrics = DeviceMetricRepository(db)
        self.profiles = DeviceProfileRepository(db)
        self.online_ttl = max(30, int(online_ttl))
        self.fallback_probe = fallback_probe
        # None = tcp_confirm del modulo, resuelto en cada uso (sustituible en pruebas).
        self.tcp_probe = tcp_probe
        # Ventana en la que una observacion del escaner cuenta como "presente".
        # Por defecto, la misma que usa la lista para decir "en linea".
        self.presence_window = max(
            1, int(presence_window if presence_window is not None else self.online_ttl)
        )
        self._lock = threading.Lock()
        self._habito_lock = threading.Lock()
        self._habito: set[int] = set()
        self._habito_hasta = 0.0
        self._last_refresh: Optional[str] = None
        self._last_error: Optional[str] = None
        # Parada cooperativa (ver stop): una medicion en curso al cerrar la app
        # abandona lo pendiente en vez de escribir despues del cierre.
        self._stop = threading.Event()

    def stop(self) -> None:
        """Pide a una medicion en curso que no guarde nada mas y no empiece otra.

        Las mediciones que aun no han empezado se cancelan; las que ya estan
        sondeando terminan (acotadas por sus propios tiempos de espera) pero su
        resultado se descarta. Nunca se corta una escritura a medias.
        """
        self._stop.set()

    # Un equipo que casi siempre contesta al ping y deja de hacerlo esta fallando,
    # aunque el escaner lo vea: tratar su silencio como el de un movil dormido
    # dejaba la columna «Sin respuesta» en 0 % para todo el mundo.
    HABITO_PCT, HABITO_MUESTRAS, HABITO_DIAS, HABITO_VIGENCIA = 90.0, 50, 7, 3600.0

    def habitual_responders(self) -> set[int]:
        """Equipos que contestan al ping por costumbre: en la mayoria de los dias
        medidos de la ultima semana (sin contar el de hoy, que es el que se juzga)
        respondieron el 90 % de las veces o mas."""
        with self._habito_lock:
            if time.monotonic() < self._habito_hasta:
                return self._habito
            ahora = utcnow()
            with self.metrics.db.connect() as c:
                dias = c.execute(
                    """
                    SELECT m.device_id AS id, substr(m.timestamp, 1, 10) AS dia, COUNT(*) AS n,
                           SUM(m.source = 'icmp' AND m.reachable = 1) AS ok
                      FROM devices d JOIN device_metrics m INDEXED BY idx_metrics_device_time
                        ON m.device_id = d.id AND m.timestamp >= ? AND m.timestamp < ?
                     GROUP BY m.device_id, dia HAVING n >= ?
                    """, (iso(ahora - timedelta(days=self.HABITO_DIAS)),
                          iso(ahora - timedelta(hours=24)), self.HABITO_MUESTRAS)).fetchall()
            votos: dict[int, list[bool]] = {}
            for fila in dias:
                votos.setdefault(int(fila["id"]), []).append(
                    100.0 * int(fila["ok"] or 0) / int(fila["n"]) >= self.HABITO_PCT)
            self._habito = {i for i, v in votos.items() if 2 * sum(v) > len(v)}
            self._habito_hasta = time.monotonic() + self.HABITO_VIGENCIA
            return self._habito

    @property
    def status(self) -> dict:
        return {
            "running": self._lock.locked(),
            "last_refresh": self._last_refresh,
            "last_error": self._last_error,
            # Criterio de cada cifra, para que la interfaz pueda explicarlo.
            "criteria": HEALTH_CRITERIA,
        }

    def _measure(self, row: dict, profile: Optional[dict], now: datetime) -> dict:
        """Mide un equipo. Un fallo aqui nunca aborta la medicion del resto."""
        ip = str(row["ip"])
        try:
            result = ping_probe(ip)
        except Exception:
            log.warning("Fallo el ping de %s", ip, exc_info=True)
            result = {"reachable": False, "latency_ms": None,
                      "packet_loss_pct": None, "source": "icmp"}
        if result.get("reachable"):
            return result
        enrutado = False
        if self.fallback_probe is not None:
            try:
                fallback = self.fallback_probe(ip)
                if fallback.get("reachable"):
                    return fallback
                enrutado = not fallback.get("not_routed")
            except Exception:
                log.warning("Fallo el sondeo enrutado de %s", ip, exc_info=True)
        # Detras de otro router, un rechazo (o el 443 aceptado) puede ser del
        # router y no del equipo: alli solo vale la sonda enrutada.
        ports = [] if enrutado else known_tcp_ports(profile)
        if ports:
            probe = self.tcp_probe or tcp_confirm
            try:
                confirmed = probe(ip, ports)
                if confirmed.get("reachable"):
                    return confirmed
            except Exception:
                log.warning("Fallo la confirmacion TCP de %s", ip, exc_info=True)
        seen = parse_iso(row.get("last_seen"))
        if seen is not None and (now - seen).total_seconds() <= self.presence_window:
            # Presente pero mudo: "sin respuesta", no caida ni 100 % de perdida.
            return {"reachable": False, "latency_ms": None,
                    "packet_loss_pct": None, "source": "presence"}
        return result

    def refresh(self, device_ids: Optional[list[int]] = None) -> dict:
        if self._stop.is_set():
            return {"status": "stopped", "message": "La aplicacion se esta cerrando.",
                    "measured": 0}
        if not self._lock.acquire(blocking=False):
            return {"status": "busy", "message": "La medicion ya esta en curso."}
        try:
            now = datetime.now(timezone.utc)
            selected = set(device_ids) if device_ids is not None else None
            rows = []
            for row in self.devices.all():
                seen = parse_iso(row.get("last_seen"))
                if not row.get("ip") or not seen:
                    continue
                if (now - seen).total_seconds() > self.online_ttl:
                    continue
                if selected is not None and int(row["id"]) not in selected:
                    continue
                rows.append(row)
            profiles: dict[int, dict] = {}
            if rows:
                try:
                    profiles = self.profiles.map_all()
                except Exception:
                    log.warning("No se pudieron leer los perfiles para la "
                                "confirmacion TCP", exc_info=True)

            results = []
            with ThreadPoolExecutor(max_workers=min(16, max(1, len(rows)))) as pool:
                futures = {
                    pool.submit(self._measure, row, profiles.get(int(row["id"])), now): row
                    for row in rows
                }
                for future in as_completed(futures):
                    if self._stop.is_set():
                        # Cierre en curso: lo que no ha empezado no empieza y lo
                        # que ya se midio no se guarda.
                        for pendiente in futures:
                            pendiente.cancel()
                        break
                    row = futures[future]
                    try:
                        result = future.result()
                    except Exception:
                        log.warning("Medicion descartada para %s", row.get("ip"),
                                    exc_info=True)
                        continue
                    self.metrics.add(
                        int(row["id"]), reachable=bool(result.get("reachable")),
                        latency_ms=result.get("latency_ms"),
                        packet_loss_pct=result.get("packet_loss_pct"),
                        source=result.get("source", "icmp"), ts=now,
                    )
                    results.append({"device_id": int(row["id"]), "ip": row["ip"], **result})
            if self._stop.is_set():
                return {"status": "stopped", "message": "La aplicacion se esta cerrando.",
                        "measured": len(results), "results": results}
            self._last_refresh = now.isoformat()
            self._last_error = None
            return {"status": "ok", "measured": len(results), "results": results}
        except Exception as exc:
            self._last_error = str(exc)
            log.exception("Fallo la medicion de salud")
            return {"status": "error", "message": str(exc), "measured": 0}
        finally:
            self._lock.release()

    def summaries(self, *, hours: int = 24) -> list[dict]:
        """Resumen por equipo con la respuesta a ping separada de la presencia.

        Conserva las columnas de ``DeviceMetricRepository.summaries`` con su
        significado y ANADE: ``icmp_response_pct``, ``tcp_confirmed_pct``,
        ``silent_present_pct``, ``samples_by_source`` y ``health_note`` (frase
        lista para mostrar). El criterio de cada cifra esta en
        ``status["criteria"]``.
        """
        hours = max(1, min(24 * 30, int(hours)))
        base = {int(row["device_id"]): dict(row)
                for row in self.metrics.summaries(hours=hours)}
        cutoff = iso(utcnow() - timedelta(hours=hours))
        with self.metrics.db.connect() as c:
            rows = c.execute(
                """
                SELECT device_id, source, reachable, COUNT(*) AS n
                  FROM device_metrics WHERE timestamp >= ?
                 GROUP BY device_id, source, reachable
                """, (cutoff,)
            ).fetchall()
        breakdown: dict[int, dict[str, dict[str, int]]] = {}
        for row in rows:
            per_source = breakdown.setdefault(int(row["device_id"]), {})
            bucket = per_source.setdefault(
                str(row["source"] or "icmp"), {"reachable": 0, "unreachable": 0},
            )
            bucket["reachable" if row["reachable"] else "unreachable"] += int(row["n"])

        habituales = self.habitual_responders()
        output = []
        for device_id, summary in base.items():
            per_source = breakdown.get(device_id, {})
            total = sum(b["reachable"] + b["unreachable"] for b in per_source.values())
            total = total or int(summary.get("samples") or 0) or 1
            icmp_ok = per_source.get("icmp", {}).get("reachable", 0)
            tcp_ok = sum(per_source.get(key, {}).get("reachable", 0)
                         for key in ("tcp", "tcp-routed"))
            silent = per_source.get("presence", {}).get("unreachable", 0)

            habitual = device_id in habituales
            fallos = total - icmp_ok - tcp_ok - (0 if habitual else silent)

            def pct(value: int) -> float:
                return round(100.0 * value / total, 1)

            summary.update({
                "icmp_response_pct": pct(icmp_ok),
                "tcp_confirmed_pct": pct(tcp_ok),
                "silent_present_pct": pct(0 if habitual else silent),
                "habitual_icmp": habitual,
                "failed_pct": pct(fallos),
                "samples_by_source": per_source,
                "health_note": (
                    f"Suele responder siempre a ping y en este periodo falló {fallos} de {total} "
                    "veces: mira su señal Wi‑Fi o su cable."
                    if habitual and fallos else _health_note(icmp_ok, tcp_ok, silent, total)),
            })
            output.append(summary)
        return output


def _health_note(icmp_ok: int, tcp_ok: int, silent: int, total: int) -> str:
    """Frase corta que explica de donde sale la disponibilidad de un equipo."""
    if total <= 0:
        return "Sin muestras."
    if not (icmp_ok or tcp_ok or silent):
        return "No respondio a ningun sondeo en este periodo."
    if icmp_ok == total:
        return "Responde siempre a ping."
    if tcp_ok and not icmp_ok:
        return "No responde a ping; su disponibilidad se confirma por TCP."
    if tcp_ok:
        return ("Responde a ping solo a veces; el resto se confirma por TCP "
                "a un puerto conocido.")
    if silent and not icmp_ok:
        return ("Presente segun el escaner, pero no responde a ping ni tiene "
                "puertos conocidos para confirmarlo.")
    if silent:
        return "Responde a ping solo a veces; el resto estaba presente sin responder."
    return "Responde a ping solo a veces."


def parse_huawei_login_page(html: str) -> dict:
    fields = {}
    patterns = {
        "model": r"\bProductName\s*=\s*['\"]([^'\"]+)",
        "firmware_ui": r"\bAPPVersion\s*=\s*['\"]([^'\"]+)",
        "provider_profile": r"\bCfgMode\s*=\s*['\"]([^'\"]+)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, html, re.I)
        if match:
            fields[key] = match.group(1).strip()
    if fields.get("model", "").upper().startswith(("EG", "HG")):
        fields["manufacturer"] = "Huawei"
    return fields


class RouterMonitor:
    """Detecta el gateway y declara honestamente qué telemetría puede obtener."""

    CACHE_TTL = 300.0
    # Un fallo (sin gateway, error) se recuerda poco: suele ser transitorio
    # (arranque, cambio de red) y no debe ocultar el router durante 5 minutos.
    FAILURE_TTL = 30.0
    WEB_TIMEOUT = 2.0
    WEB_TOTAL_TIMEOUT = 4.0
    WEB_LIMIT = 256 * 1024

    def __init__(self):
        self._lock = threading.Lock()
        self._cached: Optional[dict] = None
        self._cached_at = 0.0

    def status(self, *, force: bool = False) -> dict:
        with self._lock:
            ttl = (self.CACHE_TTL if (self._cached or {}).get("status") == "detected"
                   else self.FAILURE_TTL)
            if not force and self._cached and time.monotonic() - self._cached_at < ttl:
                return dict(self._cached)
            result = self._inspect()
            self._cached = result
            self._cached_at = time.monotonic()
            return dict(result)

    def _inspect(self) -> dict:
        try:
            subnet = next((item for item in list_active_subnets() if item.gateway), None)
            if subnet is None:
                return {"status": "unavailable", "reason": "No se encontró el router de esta red."}
            gateway = str(subnet.gateway)
            info = {
                "status": "detected", "router_ip": gateway,
                "admin_url": f"http://{gateway}/",  # NOSONAR(S5332) el router de casa no tiene certificado
                "connection": (
                    "Ethernet/LAN"
                    if "ether" in f"{subnet.description} {subnet.iface}".lower()
                    else (subnet.description or str(subnet.iface))
                ),
                "per_device_bandwidth": False,
                "aggregate_bandwidth": False,
                "top_consumers": [],
            }
            try:
                # Conexion directa al gateway: http.client no sigue redirecciones.
                connection = http.client.HTTPConnection(
                    gateway, 80, timeout=self.WEB_TIMEOUT,
                )
                deadline = time.monotonic() + self.WEB_TOTAL_TIMEOUT
                try:
                    # Tope TOTAL: el lock de status() se mantiene durante la
                    # inspeccion y un router que gotea bytes bloqueaba la API.
                    with HardDeadline(connection, self.WEB_TOTAL_TIMEOUT):
                        connection.request("GET", "/", headers={
                            "Host": gateway,
                            "User-Agent": "LANManager/2.0",
                            "Accept-Encoding": "identity",
                            "Connection": "close",
                        })
                        response = connection.getresponse()
                        raw = read_bounded(response, self.WEB_LIMIT, deadline)
                finally:
                    connection.close()
                if len(raw) <= self.WEB_LIMIT:
                    info.update(parse_huawei_login_page(raw.decode("utf-8", "replace")))
            except Exception as exc:
                log.debug("Pagina del router no disponible", exc_info=True)
                info["web_probe_error"] = str(exc)
            if info.get("model"):
                info["reason"] = f"El {info['model']} solo dice cuánto usa cada equipo entrando con su clave."
            else:
                info["reason"] = "Este router no dice cuánto usa cada equipo."
            return info
        except Exception as exc:
            log.exception("No se pudo inspeccionar el router")
            return {"status": "error", "reason": "No se pudo preguntar al router.", "technical": str(exc),
                    "per_device_bandwidth": False, "top_consumers": []}
