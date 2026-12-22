"""«¿Que le pasa a este equipo?»: lo mide junto al router y dice de quien es la culpa.

Si el router tambien pierde, el problema esta entre esta PC y el router, no en el
equipo: comparar los dos a la vez es lo que evita culpar a quien no es.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from .network_insights import ping_probe, tcp_confirm

MEDIDAS = 10
LENTO_MS, PERDIDA_PCT = 60.0, 10.0


def _paso(key: str, name: str, ok: Optional[bool], detail: str) -> dict:
    return {"key": key, "name": name, "ok": ok, "detail": detail}


def _en_palabras(m: dict) -> str:
    if not m.get("reachable"):
        return "no contesta al ping"
    perdida = m.get("packet_loss_pct") or 0
    return f"{m['latency_ms']:.0f} ms" + (f", pierde el {perdida:.0f} %" if perdida else ", sin pérdidas")


def _malo(m: dict) -> bool:
    return bool(m.get("reachable")) and ((m.get("packet_loss_pct") or 0) >= PERDIDA_PCT
                                         or (m.get("latency_ms") or 0) >= LENTO_MS)


def diagnosticar(ip: str, router_ip: Optional[str], *, nombre: str, en_linea: bool,
                 desconocido: Optional[str] = None, puertos: tuple[int, ...] = (), es_router: bool = False,
                 habitual: bool = False, router_habitual: bool = False, medio_pc: Optional[str] = None,
                 ping: Callable = ping_probe, tcp: Callable = tcp_confirm) -> dict:
    """{verdict, title, text, action, steps}. verdict: ok | equipo | pc | ausente | mudo | no_se_sabe"""
    if desconocido and not en_linea:
        return {"verdict": "no_se_sabe", "title": f"No se puede comprobar {nombre} desde aquí",
                "text": f"No se sabe si está encendido: {desconocido}.",
                "action": "Conecta esta PC a la misma red que el equipo y vuelve a probar.", "steps": []}
    medir = lambda destino: ping(destino, count=MEDIDAS, timeout_ms=1000)  # noqa: E731
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuro = pool.submit(medir, router_ip) if router_ip and not es_router else None
        equipo = medir(ip)
        router = futuro.result() if futuro else None
    router_mudo = router is not None and not router["reachable"]
    if router_mudo and tcp(router_ip, [80, 443, 53]).get("reachable", False):
        router_mudo = router_habitual = False      # filtra el ping, pero esta ahi
    pasos = []
    if router is not None:
        pasos.append(_paso("router", "De esta PC al router", None if not router["reachable"] else not _malo(router),
                           _en_palabras(router)))
    contesta = equipo["reachable"]
    if not contesta and puertos:
        contesta = tcp(ip, list(puertos)).get("reachable", False)
    pasos.append(_paso("equipo", f"De esta PC a {nombre}",
                       False if not contesta and (habitual or not en_linea) else
                       None if not equipo["reachable"] else not _malo(equipo), _en_palabras(equipo)))
    if puertos:
        pasos.append(_paso("servicio", "Sus servicios", contesta or None,
                           "contestan" if contesta else "no contestan"))
    r = lambda v, t, x, a="": {"verdict": v, "title": t, "text": x, "action": a, "steps": pasos}  # noqa: E731
    wifi = medio_pc == "wifi"
    del_router = equipo if es_router else router
    if del_router is not None and _malo(del_router):
        return r("pc", "El problema está entre esta PC y el router",
                 f"El router contesta con {_en_palabras(del_router)}: a todos los equipos los verás lentos desde aquí.",
                 "Acércate al router o conecta esta PC por cable y vuelve a probar." if wifi
                 else "Revisa el cable de esta PC al router, o prueba otro puerto.")
    if not contesta and router_mudo and router_habitual:
        return r("pc", "Esta PC no llega al router ahora mismo",
                 f"El router suele contestar y ahora tampoco lo hace, así que no se sabe nada de {nombre}: el "
                 "problema está entre esta PC y el router, o en el propio router.",
                 "Mira si esta PC sigue conectada al Wi‑Fi y si el router está encendido." if wifi
                 else "Mira el cable de esta PC y si el router está encendido.")
    if not contesta:
        if not en_linea:
            return r("ausente", f"{nombre} no está en la red",
                     "No contesta y el último barrido tampoco lo vio.",
                     "Comprueba que esté encendido y conectado al Wi‑Fi de casa.")
        if habitual:
            return r("equipo", f"{nombre} ha dejado de contestar",
                     "Está en la red, pero suele contestar siempre y ahora no.",
                     "Reinícialo. Si se repite, mira su señal Wi‑Fi o su cable.")
        return r("mudo", f"{nombre} está en la red y no contesta a las pruebas",
                 "Muchos móviles y teles ahorran batería o ignoran el ping: no significa que falle.",
                 "Úsalo un momento (enciende su pantalla) y vuelve a probar.")
    if _malo(equipo):
        comparado = "y el router va bien: el problema está en su lado" if router and router["reachable"] \
            else "pero el router no contesta al ping, así que no se pudo comparar"
        return r("equipo", f"La conexión de {nombre} va mal", f"Contesta con {_en_palabras(equipo)}, {comparado}.",
                 "Casi siempre es poca señal Wi‑Fi donde está. Acércalo al router, usa la banda de 5 GHz o ponlo "
                 "por cable.")
    return r("ok", f"{nombre} se conecta bien",
             f"Contesta con {_en_palabras(equipo)}." if equipo["reachable"] else
             "No contesta al ping, pero sus servicios sí.",
             "Si aun así va lento, el problema está en internet o en el propio equipo, no en tu red.")
