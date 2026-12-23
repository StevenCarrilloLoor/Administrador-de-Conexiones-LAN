"""«¿Que le pasa a este equipo?»: lo mide junto al router y dice de quien es la culpa.

Si el router tambien pierde, el problema esta entre esta PC y el router, no en el
equipo: comparar los dos a la vez es lo que evita culpar a quien no es.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

from .internet_monitor import SIN_RED, capa_pc, ms_en_palabras
from .network_insights import ping_probe, tcp_confirm

log = logging.getLogger("lanmanager.diagnosis")

MEDIDAS = 10
LENTO_MS, PERDIDA_PCT = 60.0, 10.0
TARDA = "Tarda unos 10 segundos."

# state de cada paso: ok · mal · no (no lo hace, pero no es un fallo) · nd (no se sabe) ·
#   va (se esta midiendo) · falta (todavia no le toca).
# state de cada nodo del dibujo: ok · mal · nd · neutro (ni bien ni mal: el fallo esta en
#   otro tramo) · ausente (no esta) · callado (esta, pero no contesta a las pruebas).
# links, el tramo entre un nodo y el siguiente: ok · mal · nd · mide (se esta midiendo) ·
#   suelto (no llega a nadie) · roto (esta cortado).


def _paso(key: str, name: str, ok: Optional[bool], detail: str, state: Optional[str] = None) -> dict:
    return {"key": key, "name": name, "ok": ok, "detail": detail,
            "state": state or {True: "ok", False: "mal", None: "nd"}[ok]}


def _nodo(layer: str, label: str, state: str, short: str) -> dict:
    return {"layer": layer, "label": label, "state": state, "short": short}


def _lento(m: dict) -> bool:
    return bool(m.get("reachable")) and (m.get("latency_ms") or 0) >= LENTO_MS


def _pierde(m: dict) -> bool:
    return bool(m.get("reachable")) and (m.get("packet_loss_pct") or 0) >= PERDIDA_PCT


def _malo(m: dict) -> bool:
    return _lento(m) or _pierde(m)


def _perdidos(m: dict) -> str:
    """Se envian diez: «pierde 2 de cada 10» es lo que paso, no una estimacion."""
    return f"pierde {max(1, round(m['packet_loss_pct'] / 10))} de cada 10"


def _tarda(m: dict) -> str:
    return ms_en_palabras(m["latency_ms"]) if m.get("latency_ms") is not None else "responde"


def _en_palabras(m: dict) -> str:
    if not m.get("reachable"):
        return "no contesta"
    if m.get("packet_loss_pct") is None:
        return _tarda(m)
    return f"{_tarda(m)}, {_perdidos(m) if m['packet_loss_pct'] else 'sin pérdidas'}"


def _corto(m: dict, *, primero_perdida: bool = False) -> str:
    """Lo mas importante de una medida, para debajo del dibujo."""
    if not m.get("reachable"):
        return "No contesta"
    texto = _perdidos(m) if _pierde(m) and (primero_perdida or not _lento(m)) else _tarda(m)
    return texto[0].upper() + texto[1:]


def _lo_que_falla(m: dict, junto_a: Optional[dict] = None) -> str:
    """Solo lo que falla: puede ser una cosa sin la otra."""
    partes = []
    if _lento(m):
        otro = f"; el router, {_tarda(junto_a)}" if junto_a and junto_a.get("latency_ms") is not None else ""
        partes.append(f"tarda en responder ({_tarda(m)}{otro})")
    if _pierde(m):
        partes.append(f"{_perdidos(m)} mensajes")
    return " y ".join(partes)


class _Marcha:
    """Los pasos de la prueba y, mientras se mide, lo que ya se sabe de ellos.

    Cada aviso lleva la foto entera (pasos y dibujo), para que quien lo reciba no tenga
    que recordar los anteriores. Contarlo no puede estropear la prueba.
    """
    def __init__(self, avisar: Optional[Callable[[dict], None]], *, nombre: str, pc: dict,
                 router: Optional[str], servicios: bool):
        """`router`: 'mide', 'nd' (no se sabe cual es) o None (se pregunta por el propio router)."""
        self.avisar, self.nombre, self.pc = avisar, nombre, pc
        self.texto = TARDA
        midiendo = dict(ok=None, detail="midiendo", state="va")
        self.pasos = [_paso("router", "De esta PC al router", **midiendo)] if router == "mide" else []
        self.pasos.append(_paso("equipo", f"De esta PC a {nombre}", **midiendo))
        if servicios:
            self.pasos.append(_paso("servicio", "Sus funciones de red", None, "después", "falta"))
        self.nodos = {"equipo": _nodo("equipo", nombre, "nd", "Midiendo…")}
        self.tramos = {"equipo": "mide" if router != "mide" else "nd"}
        if router:
            self.nodos["router"] = _nodo("router", "Router", "nd", "Midiendo…" if router == "mide" else "No se sabe")
            self.tramos["router"] = router

    def poner(self, key: str, ok: Optional[bool], detail: str, state: Optional[str] = None) -> None:
        for p in self.pasos:
            if p["key"] == key:
                p.update(_paso(key, p["name"], ok, detail, state))

    def dibujar(self, key: str, state: str, short: str, tramo: str) -> None:
        self.nodos[key].update(state=state, short=short)
        self.tramos[key] = tramo
        if key == "router" and self.tramos["equipo"] == "nd" and self.nodos["equipo"]["short"] == "Midiendo…":
            self.tramos["equipo"] = "mide"      # la bola pasa al siguiente tramo

    def dibujo(self) -> dict:
        claves = [k for k in ("router", "equipo") if k in self.nodos]
        return {"layers": [dict(self.pc), *(dict(self.nodos[k]) for k in claves)],
                "links": [self.tramos[k] for k in claves]}

    def contar(self, layer: str, ok: Optional[bool], detail: str, state: str) -> None:
        if self.avisar is None:
            return
        try:
            self.avisar({"layer": layer, "ok": ok, "state": state, "detail": detail,
                         "title": f"Midiendo {self.nombre}…", "text": self.texto,
                         "steps": [dict(p) for p in self.pasos], **self.dibujo()})
        except Exception:
            log.debug("No se pudo contar un paso de la prueba", exc_info=True)

    def contar_paso(self, key: str) -> None:
        p = next(p for p in self.pasos if p["key"] == key)
        self.contar(key, p["ok"], p["detail"], p["state"])


def _paso_del_router(m: dict) -> tuple[Optional[bool], str]:
    if m["reachable"]:
        return not _malo(m), _en_palabras(m)
    return None, "está, pero no se pudo medir" if m["por_puerto"] else "no contesta"


def _rechaza(respuesta: dict) -> bool:
    """tcp_confirm: contesta, pero sin tiempo, cuando el equipo rechaza la conexion."""
    return bool(respuesta.get("reachable")) and respuesta.get("latency_ms", 0) is None


def _paso_de_servicios(respuesta: dict) -> tuple[Optional[bool], str, str]:
    """Un rechazo prueba que el equipo esta vivo, no que esa funcion ande."""
    if not respuesta.get("reachable"):
        return None, "no contestan", "no"
    if _rechaza(respuesta):
        return None, "cerradas ahora mismo", "no"
    return True, "contestan", "ok"


def _medir(ip: str, router_ip: Optional[str], puertos: tuple[int, ...], marcha: _Marcha,
           ping: Callable, tcp: Callable) -> tuple[dict, Optional[dict], dict]:
    """(equipo, router o None, sus puertos). El equipo y el router, a la vez."""
    def medir(destino: str, clave: str) -> dict:
        m = ping(destino, count=MEDIDAS, timeout_ms=1000)
        if clave == "router" and not m["reachable"]:     # puede filtrar el ping y estar ahi
            m = {**m, "por_puerto": bool(tcp(router_ip, [80, 443, 53]).get("reachable", False))}
        return m
    destinos = {"equipo": ip, **({"router": router_ip} if router_ip else {})}
    medidas: dict[str, dict] = {}
    marcha.contar("pc", marcha.pc["state"] == "ok", marcha.pc["short"], marcha.pc["state"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        futuros = {pool.submit(medir, destino, clave): clave for clave, destino in destinos.items()}
        for futuro in as_completed(futuros):
            clave = futuros[futuro]
            m = medidas[clave] = futuro.result()
            if clave == "router":
                ok, detalle = _paso_del_router(m)
                marcha.texto = f"{TARDA} El router {'no contesta' if detalle == 'no contesta' else 'ya contestó'}."
            else:
                ok, detalle = not _malo(m) if m["reachable"] else None, _en_palabras(m)
                if puertos:
                    marcha.poner("servicio", None, "midiendo", "va")
            marcha.poner(clave, ok, detalle)
            esta = m["reachable"] or m.get("por_puerto", False)
            estado = ("mal" if ok is False else "ok") if esta else "nd"
            corto = _corto(m, primero_perdida=clave == "equipo") if m["reachable"] or not esta else "Responde"
            marcha.dibujar(clave, estado, corto, estado)
            marcha.contar_paso(clave)
    respuesta: dict = {}
    if puertos:
        respuesta = tcp(ip, list(puertos))
        marcha.poner("servicio", *_paso_de_servicios(respuesta))
        marcha.contar_paso("servicio")
    return medidas["equipo"], medidas.get("router"), respuesta


def diagnosticar(ip: str, router_ip: Optional[str], *, nombre: str, en_linea: bool,
                 desconocido: Optional[str] = None, puertos: tuple[int, ...] = (), es_router: bool = False,
                 habitual: bool = False, router_habitual: bool = False, medio_pc: Optional[str] = None,
                 red: Optional[str] = None, otra_red: bool = True, paso: Optional[Callable[[dict], None]] = None,
                 ping: Callable = ping_probe, tcp: Callable = tcp_confirm) -> dict:
    """{verdict, title, text, action, steps, layers, links}.

    verdict: ok | equipo | pc | ausente | mudo | no_se_sabe. `desconocido`: por que no se
    sabe si esta en linea; `otra_red`: si el motivo es que es de otra red. `red`: nombre de
    la red de esta PC. `medio_pc`: wifi, cable, SIN_RED o None (no se sabe). `paso` recibe
    lo que se va sabiendo (ver _Marcha).
    """
    conectada = medio_pc != SIN_RED
    pc = _nodo("pc", "Esta PC", "ok" if conectada else "mal",
               capa_pc(conectada, medio_pc if medio_pc in ("wifi", "cable") else None, None)["short"])
    if not conectada:                    # sin red no hay prueba que valga: nadie iba a contestar
        lejos = [] if es_router else [_nodo("router", "Router", "nd", "No se sabe")]
        return {"verdict": "pc", "title": "Esta PC no está conectada a ninguna red",
                "text": f"Ni por cable ni por Wi‑Fi, así que no se puede saber qué le pasa a {nombre}.",
                "action": "Conecta el Wi‑Fi o el cable de esta PC y vuelve a probar.",
                "steps": [], "other_network": False, "links": ["roto", "nd"][:len(lejos) + 1],
                "layers": [pc, *lejos, _nodo("equipo", nombre, "nd", "No se sabe")]}
    if desconocido and not en_linea:
        # Sin la vigilancia de internet no se sabe ni si esta PC tiene red.
        sabe = medio_pc is not None or bool(red) or not otra_red
        if not sabe:
            pc = _nodo("pc", "Esta PC", "nd", "No se sabe")
        if red and otra_red:
            pc["short"] = f"En «{red}»"
        suyo = ("neutro", f"De «{red}»" if red and otra_red else "De esta red") if sabe else ("nd", "No se sabe")
        return {"verdict": "no_se_sabe", "title": f"No se puede comprobar {nombre} desde aquí",
                "text": f"No se sabe si está en línea: {desconocido}.",
                "action": "Conecta esta PC a la misma red que el equipo y vuelve a probar." if otra_red
                else "Vuelve a probar en unos minutos, cuando la app haya mirado la red.",
                "steps": [], "other_network": otra_red, "links": ["ok" if sabe else "nd", "nd"],
                "layers": [pc, _nodo("router", "Router", *suyo), _nodo("equipo", nombre, "nd", "No se sabe")]}
    if es_router:
        router_ip = None
    marcha = _Marcha(paso, nombre=nombre, pc=pc, servicios=bool(puertos),
                     router=None if es_router else "mide" if router_ip else "nd")
    equipo, router, respuesta = _medir(ip, router_ip, puertos, marcha, ping, tcp)
    contesta = equipo["reachable"] or bool(respuesta.get("reachable"))
    router_mudo = router is not None and not router["reachable"] and not router["por_puerto"]
    wifi = medio_pc == "wifi"
    if medio_pc is None and not contesta and not (router and (router["reachable"] or router["por_puerto"])):
        marcha.pc.update(state="nd", short="No se sabe")      # nadie contesto: puede ser ella la que no tiene red

    def r(veredicto: str, titulo: str, texto: str, accion: str) -> dict:
        return {"verdict": veredicto, "title": titulo, "text": texto, "action": accion, "steps": marcha.pasos,
                **marcha.dibujo()}
    del_router = equipo if es_router else router
    if del_router is not None and _malo(del_router):
        marcha.pc["state"] = "neutro"
        if es_router:
            marcha.dibujar("equipo", "neutro", _corto(equipo), "mal")
        else:
            marcha.dibujar("router", "neutro", _corto(router), "mal")
            marcha.dibujar("equipo", *(("neutro", "Lento desde aquí") if contesta else ("nd", "No se sabe")), "nd")
        return r("pc", "El problema está entre esta PC y el router",
                 f"El router {_lo_que_falla(del_router)}. Desde aquí verás lentos todos los equipos.",
                 "Acércate al router o conecta esta PC por cable y vuelve a probar." if wifi
                 else "Revisa el cable de esta PC al router, o prueba otro puerto.")
    if not contesta and router_mudo and router_habitual:
        marcha.pc["state"] = "neutro"
        marcha.poner("router", False, "no contesta")
        marcha.dibujar("router", "mal", "No contesta", "roto")
        marcha.dibujar("equipo", "nd", "No se sabe", "nd")
        return r("pc", "Esta PC no llega al router ahora mismo",
                 f"El router suele contestar y ahora tampoco lo hace, así que no se sabe nada de {nombre}: el "
                 "problema está entre esta PC y el router, o en el propio router.",
                 "Mira si esta PC sigue conectada al Wi‑Fi y si el router está encendido." if wifi
                 else "Mira el cable de esta PC y si el router está encendido.")
    if not contesta:
        if not en_linea:
            marcha.poner("equipo", False, "no contesta", "no")
            marcha.dibujar("equipo", "ausente", "Sin conexión", "suelto")
            return r("ausente", f"{nombre} está sin conexión",
                     "No contesta, y la última vez que se miró la red tampoco estaba.",
                     "Comprueba que esté encendido y conectado al Wi‑Fi de casa.")
        if habitual:
            marcha.poner("equipo", False, "no contesta")
            marcha.dibujar("equipo", "mal", "No contesta", "mal")
            return r("equipo", f"{nombre} ha dejado de contestar",
                     "Está en línea, pero suele contestar siempre y ahora no.",
                     "Reinícialo. Si se repite, mira su señal Wi‑Fi o su cable.")
        marcha.dibujar("equipo", "callado", "En línea, no contesta", "ok")
        return r("mudo", f"{nombre} está en línea, pero no contesta a las pruebas",
                 "Muchos móviles y teles no contestan a estas pruebas: no significa que falle.",
                 "Úsalo un momento (enciende su pantalla) y vuelve a probar.")
    if _malo(equipo):
        if router and router["reachable"]:
            texto = f"{_lo_que_falla(equipo, router)}: el problema está en su lado."
        else:
            motivo = ("no se sabe cuál es el router" if router is None else
                      "el router no se pudo medir" if router["por_puerto"] else "el router no contesta")
            texto = f"{_lo_que_falla(equipo)}, pero {motivo}, así que no se pudo comparar."
        return r("equipo", f"La conexión de {nombre} va mal", texto[0].upper() + texto[1:],
                 "Acércalo al router o ponlo por cable. Si está lejos y usa la red de 5 GHz, prueba la de 2,4 GHz, "
                 "que llega más lejos.")
    if not equipo["reachable"]:
        marcha.dibujar("equipo", "ok", "Responde", "ok")
        texto = "No contesta a la prueba, pero " + (
            "está en línea: respondió por otra vía." if _rechaza(respuesta)
            else "sus funciones de red sí.")
    else:
        texto = f"Responde rápido ({_tarda(equipo)}) y sin pérdidas." if equipo.get("latency_ms") is not None \
            else "Responde a la prueba."
    return r("ok", f"{nombre} se conecta bien", texto,
             f"Ahora mismo la red va bien hasta {nombre}. Si va lento, mira internet o el propio equipo; si falla a "
             "ratos, repite la prueba cuando pase.")
