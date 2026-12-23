"""Informe de la conexion en texto llano, para enviarselo al proveedor.

Texto y no PDF: se pega en un mensaje o en un correo, que es como se reclama.
Solo cuenta lo medido y dice cuanto se pudo medir: un informe que promete mas de
lo que sabe se cae a la primera pregunta del tecnico.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from db.repositories import parse_iso

from .internet_monitor import PROVEEDOR, SIN_DISTINGUIR, causa_corta, con_coma, duracion


def _fecha(d: Optional[datetime], tz=None, con_hora: bool = True) -> str:
    if d is None:
        return "—"
    return d.astimezone(tz).strftime("%d/%m/%Y %H:%M" if con_hora else "%d/%m/%Y")


def _parte(caido: float, medido: float) -> str:
    pct = round(100 * caido / medido, 2)
    return f"{con_coma(pct)} %" if pct else "menos del 0,01 %"


def informe_texto(informe: dict, velocidad: dict, *, dias: int, tz=None) -> str:
    diarios = informe["daily"]
    medido = sum(d["observed_ms"] for d in diarios) / 1000
    caido = sum(d["down_ms"] for d in diarios) / 1000
    cortes = informe["outages"]
    # La lista viene recortada; los totales, no.
    cuantos = informe["outage_counts"]
    total, ajenos = sum(cuantos.values()), sum(cuantos.get(c, 0) for c in (PROVEEDOR, SIN_DISTINGUIR))
    lineas = ["INFORME DE LA CONEXIÓN A INTERNET",
              f"Generado el {_fecha(parse_iso(informe['generated_at']), tz)}", ""]
    if medido <= 0:
        lineas += ["Todavía no hay mediciones: deja la aplicación abierta unas horas."]
        return "\n".join(lineas) + "\n"
    primero = min(d["day"] for d in diarios)
    lineas += [
        "RESUMEN",
        f"- Período: desde el {'/'.join(reversed(primero.split('-')))} (últimos {dias} días como máximo).",
        f"- Tiempo medido: {duracion(medido)}. Con la PC apagada no se mide.",
        f"- Tiempo sin internet: {duracion(caido)} "
        f"({_parte(caido, medido)} de lo medido)." if caido else "- Sin tiempo de corte medido.",
        f"- Cortes: {total}; de ellos {ajenos} con el fallo fuera de casa o sin poder descartarlo.",
        ""]
    if cortes:
        lineas.append("CORTES (del más reciente al más antiguo)")
        for c in cortes[:60]:
            desde, hasta = parse_iso(c["started_at"]), parse_iso(c["ended_at"])
            if hasta is None:
                rango = f"{_fecha(desde, tz)}, sigue"
            else:
                marca = "al menos " if c.get("unknown_end") else ""
                rango = f"{_fecha(desde, tz)}, {marca}{duracion((hasta - desde).total_seconds())}"
            lineas.append(f"- {rango}. {causa_corta(c['cause'], sigue=hasta is None)}")
        if total > 60:
            lineas.append(f"- … y {total - 60} más.")
        lineas.append("")
    pruebas = velocidad["tests"]
    if pruebas:
        plan = velocidad["plan"].get("down_mbps")
        lineas.append("PRUEBAS DE VELOCIDAD" + (f" (contratado: {con_coma(plan)} Mbps de bajada)" if plan else ""))
        for p in pruebas[:20]:
            numero = lambda v, u: f"{con_coma(v)} {u}" if v is not None else "sin dato"  # noqa: E731
            medio = {"cable": "por cable", "wifi": "por Wi‑Fi", "vpn": "por VPN"}.get(p["medium"], "")
            lineas.append(
                f"- {_fecha(parse_iso(p['timestamp']), tz)}: bajada {numero(p['download_mbps'], 'Mbps')}, "
                f"subida {numero(p['upload_mbps'], 'Mbps')}, respuesta {numero(p['latency_ms'], 'ms')}"
                + (f", {medio}" if medio else "") + ".")
        lineas.append("")
    lineas += ["CÓMO SE MIDE",
               "- Cada 30 segundos se comprueba si responden el router y tres servidores de operadores distintos.",
               "- Un corte se cuenta cuando fallan dos mediciones seguidas.",
               "- «El router funcionaba» quiere decir que el router contestaba en ese mismo momento."]
    return "\n".join(lineas) + "\n"
