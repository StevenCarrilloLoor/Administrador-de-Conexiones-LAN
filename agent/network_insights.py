"""Metricas de salud de la LAN y deteccion no autenticada del router."""
from __future__ import annotations

import logging
import http.client
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional

from db.database import Database
from db.repositories import DeviceMetricRepository, DeviceRepository, parse_iso

from .interfaces import list_active_subnets

log = logging.getLogger("lanmanager.insights")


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
                 fallback_probe=None):
        self.devices = DeviceRepository(db)
        self.metrics = DeviceMetricRepository(db)
        self.online_ttl = max(30, int(online_ttl))
        self.fallback_probe = fallback_probe
        self._lock = threading.Lock()
        self._last_refresh: Optional[str] = None
        self._last_error: Optional[str] = None

    @property
    def status(self) -> dict:
        return {
            "running": self._lock.locked(),
            "last_refresh": self._last_refresh,
            "last_error": self._last_error,
        }

    def refresh(self, device_ids: Optional[list[int]] = None) -> dict:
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

            def measure(row: dict) -> dict:
                result = ping_probe(str(row["ip"]))
                if not result.get("reachable") and self.fallback_probe is not None:
                    fallback = self.fallback_probe(str(row["ip"]))
                    if fallback.get("reachable"):
                        return fallback
                return result

            results = []
            with ThreadPoolExecutor(max_workers=min(16, max(1, len(rows)))) as pool:
                futures = {pool.submit(measure, row): row for row in rows}
                for future in as_completed(futures):
                    row = futures[future]
                    result = future.result()
                    self.metrics.add(
                        int(row["id"]), reachable=result["reachable"],
                        latency_ms=result.get("latency_ms"),
                        packet_loss_pct=result.get("packet_loss_pct"),
                        source=result.get("source", "icmp"), ts=now,
                    )
                    results.append({"device_id": int(row["id"]), "ip": row["ip"], **result})
            self._last_refresh = now.isoformat()
            self._last_error = None
            return {"status": "ok", "measured": len(results), "results": results}
        except Exception as exc:
            self._last_error = str(exc)
            log.exception("Fallo la medicion de salud")
            return {"status": "error", "message": str(exc), "measured": 0}
        finally:
            self._lock.release()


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

    def __init__(self):
        self._lock = threading.Lock()
        self._cached: Optional[dict] = None
        self._cached_at = 0.0

    def status(self, *, force: bool = False) -> dict:
        with self._lock:
            if not force and self._cached and time.monotonic() - self._cached_at < 300:
                return dict(self._cached)
            result = self._inspect()
            self._cached = result
            self._cached_at = time.monotonic()
            return dict(result)

    def _inspect(self) -> dict:
        try:
            subnet = next((item for item in list_active_subnets() if item.gateway), None)
            if subnet is None:
                return {"status": "unavailable", "reason": "No se detecto un gateway IPv4."}
            gateway = str(subnet.gateway)
            info = {
                "status": "detected", "router_ip": gateway,
                "admin_url": f"http://{gateway}/",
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
                connection = http.client.HTTPConnection(gateway, 80, timeout=2.0)
                try:
                    connection.request("GET", "/", headers={
                        "Host": gateway,
                        "User-Agent": "LANManager/2.0",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    })
                    response = connection.getresponse()
                    raw = response.read(256 * 1024 + 1)
                finally:
                    connection.close()
                if len(raw) <= 256 * 1024:
                    info.update(parse_huawei_login_page(raw.decode("utf-8", "replace")))
            except Exception as exc:
                info["web_probe_error"] = str(exc)
            if info.get("model"):
                info["reason"] = (
                    f"El {info['model']} no publica contadores por cliente sin una sesion "
                    "autenticada del router. No se muestran cifras inventadas."
                )
            else:
                info["reason"] = (
                    "El gateway no publico contadores por cliente mediante una interfaz "
                    "estandar sin autenticacion."
                )
            return info
        except Exception as exc:
            log.exception("No se pudo inspeccionar el router")
            return {"status": "error", "reason": str(exc),
                    "per_device_bandwidth": False, "top_consumers": []}
