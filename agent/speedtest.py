"""Test de velocidad de internet (Fase 3).

Mide latencia, descarga y subida usando los endpoints publicos de Cloudflare
(https://speed.cloudflare.com). Sin dependencias pesadas: solo `requests`.

El `timeout` de `requests` solo acota cada lectura del socket, no la duracion
total: una descarga a goteo (cada trozo llega justo dentro del plazo) podria
prolongarse mucho mas que `timeout`. Por eso la descarga lleva ademas un limite
de RELOJ (`max_seconds`): al alcanzarlo se corta y se mide con lo recibido,
marcando la medicion como truncada. Las duraciones usan el reloj monotonico, que
no se ve afectado por ajustes de la hora del sistema.
"""
from __future__ import annotations

import time

_ENDPOINT = "https://speed.cloudflare.com"


def run_speedtest(download_bytes: int = 25_000_000,
                  upload_bytes: int = 5_000_000,
                  timeout: float = 30.0,
                  max_seconds: float = 30.0) -> dict:
    try:
        import requests
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": f"falta 'requests': {exc}"}

    # Cada operacion de socket se acota a lo que sea menor entre `timeout` y el
    # presupuesto total, para no esperar mas que el plazo global en una sola fase.
    socket_timeout = max(1.0, min(float(timeout), float(max_seconds)))
    truncated = False
    result: dict = {"ok": False}
    try:
        # Latencia: tiempo de una respuesta de 0 bytes
        t0 = time.monotonic()
        requests.get(f"{_ENDPOINT}/__down?bytes=0", timeout=min(10.0, socket_timeout))
        latency_ms = (time.monotonic() - t0) * 1000.0

        # Descarga, con limite de reloj ademas del timeout por lectura.
        got = 0
        t0 = time.monotonic()
        deadline = t0 + max(1.0, float(max_seconds))
        with requests.get(f"{_ENDPOINT}/__down?bytes={download_bytes}",
                          stream=True, timeout=socket_timeout) as r:
            for chunk in r.iter_content(65536):
                got += len(chunk)
                if time.monotonic() >= deadline:
                    truncated = True
                    break
        down_dt = time.monotonic() - t0
        down_mbps = (got * 8 / 1e6) / down_dt if down_dt > 0 else 0.0

        # Subida (una sola peticion, acotada por el timeout por lectura).
        payload = b"0" * upload_bytes
        t0 = time.monotonic()
        requests.post(f"{_ENDPOINT}/__up", data=payload, timeout=socket_timeout)
        up_dt = time.monotonic() - t0
        up_mbps = (len(payload) * 8 / 1e6) / up_dt if up_dt > 0 else 0.0

        result = {
            "ok": True,
            "latency_ms": round(latency_ms, 1),
            "download_mbps": round(down_mbps, 2),
            "upload_mbps": round(up_mbps, 2),
            "downloaded_bytes": got,
            "truncated": truncated,
            "server": _ENDPOINT,
        }
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
    return result
