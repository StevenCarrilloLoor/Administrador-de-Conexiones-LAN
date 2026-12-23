"""Revisión de puertos: qué tiene abierto cada equipo de la red, qué riesgo es y cómo cerrarlo.

La hace agent/port_review.py. Aquí se decide A QUIÉN se puede mirar: solo equipos
encendidos de la red a la que está conectada esta PC.
"""
from __future__ import annotations

import ipaddress
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from agent.arp_defense import read_arp_tables
from agent.en_palabras import cuando, mayuscula
from agent.port_review import (
    ABIERTO, CERRAR, CONOCIDOS, PESO, WEB, CambioDeRed, RevisionEnMarcha, abiertos, botones, direccion_web, evaluar,
    ip_de_casa, pagina, resultado, tecnico,
)
from agent.security_review import (
    ORDEN, RECIENTE, AceptadosRepository, agrupar, contar_regla, desde_fuera, manda_la_regla, vigentes)
from db.repositories import iso

from ..logging_setup import audit
from .devices import (
    build_device_list, compute_online, current_networks, local_mac_addresses, network_context, network_identity,
    normalize_mac, presence_unknown, visible_name,
)

router = APIRouter(tags=["puertos"])

ALERTA = "risky_port"
# Por qué no se le puede mirar ahora, y qué hacer (vacío si no hay nada que hacer).
MOTIVOS = {
    "esta_pc": ("Es esta PC: desde ella misma no se ve lo que ven los demás.", ""),
    "sin_direccion": ("No tiene una dirección conocida en tu red.", "Vuelve a probar cuando esté en línea."),
    "otro_router": ("Está detrás de otro router.", "Conecta esta PC a ese router para revisarlos."),
    "otra_red": ("Es de otra red.", "Conecta esta PC a esa red para revisarlos."),
    "sin_conexion": ("Está sin conexión: puede estar apagado, dormido o fuera de casa.",
                     "Enciéndelo, mira que tenga Wi‑Fi y vuelve a probar."),
    "no_se_sabe": ("No se sabe si está en línea: {}.", "Vuelve a probar dentro de un momento."),
    "direccion_repetida": ("Otro equipo usa su misma dirección y no se sabe cuál contesta.",
                           "Reinicia el router para que reparta direcciones nuevas y revisa puertos otra vez."),
    "direccion_de_otro": ("Otro equipo usa ahora su dirección.", "Vuelve a probar cuando esté en línea."),
}


class RevisarIn(BaseModel):
    device_id: Optional[int] = None
    level: Literal["rapida", "completa"] = "rapida"


# --------------------------------------------------------------------------- #
# A quién se puede mirar
# --------------------------------------------------------------------------- #
_arp: dict[str, Any] = {"hasta": 0.0, "tablas": {}}
# Para decidir a quién se llama no vale una lista de redes de hace 15 s.
RECIEN = 2.0


def leer_arp(local_ip: Optional[str] = None) -> dict[str, str]:
    """{ip: MAC} que Windows tiene ahora en el adaptador con esa dirección. No pregunta a la red.

    Se relee cada segundo como mucho. Si Windows no dice cuál es ese adaptador, todas juntas.
    """
    if time.monotonic() >= _arp["hasta"]:
        _arp.update(tablas=read_arp_tables(), hasta=time.monotonic() + 1.0)
    tablas = _arp["tablas"]
    if local_ip in tablas:
        return tablas[local_ip]
    return {ip: mac for tabla in tablas.values() for ip, mac in tabla.items()}


def _subred_de(ip: Any, subredes: list) -> Any:
    """La red de esta PC que contiene esa direccion (no las que estan detras de otro router)."""
    for s in subredes:
        try:
            if s.local_ip and ipaddress.ip_address(str(ip)) in ipaddress.ip_network(str(s.cidr), strict=False):
                return s
        except ValueError:
            continue
    return None


def _routers(subred: Any, actuales: dict[str, str]) -> set[str]:
    """MAC del router de esa red segun el ultimo escaneo y segun Windows.

    Dos distintas = la PC acaba de cambiar de red y una es la de antes: no se
    sabe en cual esta. Muchas casas usan el mismo rango, asi que con el no basta.
    """
    if subred is None:
        return set()
    cidr = str(ipaddress.ip_network(str(subred.cidr), strict=False))
    return {str(m).upper() for m in (actuales.get(cidr), leer_arp(subred.local_ip).get(str(subred.gateway))) if m}


def de_quien_es(filas: list[dict], subredes: list) -> dict[str, Optional[int]]:
    """{ip: id del equipo que la usa AHORA}: el último que se vio con ella.

    Dos vistos en el mismo barrido se la disputan: es del que diga Windows y, si
    no lo dice, de ninguno (None), porque no se sabe quién contestaría.
    """
    por_ip: dict[str, list[dict]] = {}
    for f in filas:
        if f.get("ip"):
            por_ip.setdefault(f["ip"], []).append(f)
    salida: dict[str, Optional[int]] = {}
    for ip, suyas in por_ip.items():
        ultima = max(str(f.get("last_seen") or "") for f in suyas)
        empatan = [f for f in suyas if str(f.get("last_seen") or "") == ultima]
        if len(empatan) > 1:
            subred = _subred_de(ip, subredes)
            mac = subred and normalize_mac(leer_arp(subred.local_ip).get(ip))
            empatan = [f for f in empatan if mac and normalize_mac(f.get("mac")) == mac]
        salida[ip] = int(empatan[0]["id"]) if empatan else None
    return salida


def _por_que_no(fila: dict, contexto: dict, en_linea: bool, propias: frozenset[str],
                no_se_sabe: Optional[str] = None) -> Optional[str]:
    """La clave de MOTIVOS, o None si por aquí no hay pega."""
    if normalize_mac(fila.get("mac")) in propias:
        return "esta_pc"
    if not ip_de_casa(fila.get("ip")):
        return "sin_direccion"
    if contexto["network_kind"] == "routed":
        return "otro_router"
    if not contexto["network_active"]:
        return "otra_red"
    if en_linea:
        return None
    return "no_se_sabe" if no_se_sabe else "sin_conexion"


def registrado(fila: dict) -> bool:
    """Alguien le puso nombre, dueño o confianza, o lo vigila: no es uno que pasaba por aquí."""
    return bool(str(fila.get("custom_name") or "").strip() or str(fila.get("owner") or "").strip()
                or fila.get("trust") or fila.get("is_watched"))


def _clasificar(st: Any, ids: Optional[list[int]] = None,
                max_age: Optional[float] = None) -> tuple[list[dict], list[dict]]:
    """(equipos que se pueden revisar ahora, los demás y por qué no)."""
    filas, perfiles = st.device_repo.all(), st.profile_repo.map_all()
    anotadas, actuales = network_identity(st)
    subredes = current_networks(None, state=st, max_age=max_age)
    propias, huecos, dueno = local_mac_addresses(), st.scanner.presence_gaps(), de_quien_es(filas, subredes)
    pedidos = None if ids is None else {int(i) for i in ids}
    si, no = [], []
    for f in filas:
        i = int(f["id"])
        if pedidos is not None and i not in pedidos:
            continue
        perfil = perfiles.get(i) or {}
        contexto = network_context(f.get("ip"), subredes, gateway_mac=anotadas.get(i), current_gateways=actuales)
        en_linea = compute_online(f.get("last_seen"), st.config.online_ttl)
        no_se_sabe = presence_unknown(en_linea, contexto, huecos)
        motivo = _por_que_no(f, contexto, en_linea, propias, no_se_sabe)
        subred = _subred_de(f.get("ip"), subredes)
        routers = _routers(subred, actuales)
        otra_red = subred is None or bool(anotadas.get(i) and routers - {str(anotadas[i]).upper()})
        suya = dueno.get(f.get("ip"), i) == i
        if motivo is None and otra_red:
            motivo = "otra_red"
        if motivo is None and not suya:
            motivo = "direccion_de_otro" if dueno[f["ip"]] is not None else "direccion_repetida"
        nombre = visible_name(f, perfil)
        tipo = f.get("custom_type") or perfil.get("detected_type") or f.get("device_type")
        if motivo is None:
            si.append({"id": i, "name": nombre, "ip": f["ip"], "mac": f["mac"], "type": tipo, "pc_ip": subred.local_ip,
                       "gateway": subred.gateway,
                       # Sin saber qué router contesta no se puede decir que sea la misma casa.
                       "network": f"{contexto['network_cidr']}@{routers.pop()}" if len(routers) == 1 else None,
                       "registered": registrado(f)})
        else:
            frase, accion = MOTIVOS[motivo]
            no.append({"device_id": i, "name": nombre, "type": tipo, "ip": f.get("ip"), "code": motivo,
                       "reason": frase.format(no_se_sabe), "action": accion, "online": en_linea,
                       # Lo que se diga de esa dirección, ¿es de este equipo? ¿Y se llega a ella desde aquí?
                       "owns_ip": suya, "reachable": suya and contexto["network_active"] and not otra_red})
    return si, no


def objetivos(st: Any, ids: Optional[list[int]] = None) -> tuple[list[dict], list[dict]]:
    """(equipos que se pueden revisar ahora, los que se saltan y por qué).

    Sin `ids`, los apagados no cuentan como saltados: no se ha pedido nada de ellos.
    """
    si, no = _clasificar(st, ids, max_age=RECIEN)
    # Con qué se compara lo que se encuentre, para decir en marcha lo mismo que dirá luego su ficha.
    igd = st.router_service.ultima
    fuera, buenos = desde_fuera(igd) or {}, vigentes(AceptadosRepository(st.db).todos(), igd)
    for e in si:
        suyos = f"puerto:{e['mac']}:"
        e["accepted"] = {int(k[len(suyos):]) for k in buenos if k.startswith(suyos)}
        e["by_rule"] = {puerto: min((r["severity"] for r in reglas if r["key"] not in buenos), key=PESO.get, default=None)
                        for (ip, puerto), reglas in fuera.items() if ip == e["ip"]}
    return si, [{k: n[k] for k in ("device_id", "name", "type", "reason", "action", "code")}
                for n in no if ids is not None or n["online"]]


def cambio(st: Any, equipo: dict) -> Optional[tuple[str, bool]]:
    """Por qué ya no se puede seguir mirando a ese equipo: (motivo, es cosa de esta PC). None = todo igual.

    No mira si sigue encendido: de un equipo que se duerme se ocupa la propia revisión.
    """
    subredes = current_networks(None, state=st, max_age=0)      # en qué red se está AHORA
    subred = _subred_de(equipo["ip"], subredes)
    routers = _routers(subred, dict(st.scanner.current_gateways))
    esperado = str(equipo["network"]).rpartition("@")[2] if equipo.get("network") else None
    if (subred is None or subred.local_ip != equipo["pc_ip"] or subred.gateway != equipo["gateway"]
            or (esperado and routers - {esperado})):
        return "Esta PC cambió de red.", True
    filas = st.device_repo.all()
    fila = next((f for f in filas if int(f["id"]) == int(equipo["id"])), None)
    if fila is None:
        return "Ya no está en la lista.", False
    if fila["ip"] != equipo["ip"]:
        return "Cambió de dirección a mitad.", False
    if de_quien_es([f for f in filas if f["ip"] == equipo["ip"]], subredes)[equipo["ip"]] != int(equipo["id"]):
        return MOTIVOS["direccion_de_otro"][0], False
    return None


def avisar(st: Any, equipo: dict, riesgos: list[dict]) -> None:
    """Un puerto peligroso que antes estaba cerrado. Lo que el dueño dio por bueno no se repite."""
    fila = st.device_repo.get(int(equipo["id"]))
    if not fila:
        return
    buenos = AceptadosRepository(st.db).todos()
    hace_un_dia = iso(datetime.now(timezone.utc) - timedelta(days=1))
    nombre = equipo.get("name") or visible_name(fila, st.profile_repo.get(int(fila["id"])))
    for r in riesgos:
        marca = f"el puerto {r['port']}, que antes no lo estaba"
        texto = " ".join(filter(None, (f"{nombre} tiene abierto {marca}. {r['service']}.", r["text"], r["action"])))
        # Un programa que se abre y se cierra a diario no puede avisar cada vez.
        repetida = any(marca in a["message"] and (not a["acknowledged"] or a["timestamp"] >= hace_un_dia)
                       for a in st.alert_repo.query(limit=50, alert_types=[ALERTA], device_id=int(fila["id"])))
        if repetida or f"puerto:{fila['mac']}:{r['port']}" in buenos:
            continue
        st.alert_repo.add(ALERTA, texto, device_id=int(fila["id"]), severity="warning")
        st.scanner.queue_notification("Puerto peligroso abierto", texto)
        st.ws.broadcast_threadsafe({"type": "alerts"})


# --------------------------------------------------------------------------- #
# Lo que se enseña
# --------------------------------------------------------------------------- #
def _ficha(d: dict, filas: dict[int, dict], revision: Optional[dict], igd: Optional[dict], buenos: dict,
           pega: Optional[dict]) -> dict:
    """`pega`: por qué no se le puede revisar ahora (de `_clasificar`), o None."""
    puertos, i, nombre = [], int(d["id"]), d["display_name"]
    # La dirección de un equipo ausente puede ser ya la de otro: lo que el router abre hacia ella no es suyo.
    fuera = desde_fuera(igd) if pega is None or pega["owns_ip"] else None
    se_llega = pega is None or pega["reachable"]
    sin_leer = fuera is None or not igd.get("complete", True) or bool(igd.get("failed_at"))
    vistos = abiertos(d, filas)
    web = pagina(d["ip"], vistos) if se_llega else None
    for puerto, visto in vistos.items():
        r, fila = evaluar(puerto, d["effective_type"], nombre=nombre, ip=d["ip"], page_url=web), filas.get(puerto) or {}
        # Desde internet se ataca a diario: manda ese riesgo, con la misma clave que en Seguridad.
        reglas = (fuera or {}).get((d["ip"], puerto), [])
        clave = f"puerto:{d['mac']}:{puerto}"
        if reglas:
            pendientes = [x for x in reglas if x["key"] not in buenos] or reglas
            peor = min(pendientes, key=lambda x: ORDEN[x["severity"]])
            reglas = [{**contar_regla(x, nombre, device_id=i, type=d["effective_type"], page_url=web),
                       "accepted": x["key"] in buenos} for x in reglas]
        if manda_la_regla(reglas, r["severity"]):
            r["severity"], clave = peor["severity"], peor["key"]
            if r["mode"] == CERRAR:       # cerrarlo en el equipo se comprueba; darlo por bueno se hace con la regla
                r["buttons"] = botones(CERRAR)
            else:                         # aquí no hay nada que cerrar: el riesgo es que se llegue desde internet
                suya = next(x for x in reglas if x["key"] == clave)
                r.update({k: suya[k] for k in ("title", "text", "action", "steps", "mode", "buttons")})
        # Una regla que el router ya no contesta (`sin_leer`): se llegaba, y no se sabe si se llega.
        # Con otro router por delante, su regla sola tampoco lo dice.
        dudosa = any(x["internet"] is None for x in reglas)
        llegan = any(x["internet"] for x in reglas) or (None if sin_leer or dudosa else False)
        puertos.append({**r, "internet": llegan, "last_open": visto,
                        "first_seen": fila.get("first_seen"), "last_checked": fila.get("last_checked") or visto,
                        "banner": fila.get("banner"), "accepted": clave in buenos, "accepted_at": buenos.get(clave),
                        "security_key": clave, "rules": reglas,
                        "open_url": direccion_web(d["ip"], puerto) if puerto in WEB and se_llega else None})
    puertos.sort(key=lambda p: (PESO[p["severity"]], p["port"]))
    vivos = [p["severity"] for p in puertos if p["severity"] and not p["accepted"]]
    return {"device_id": d["id"], "name": nombre, "type": d["effective_type"], "ip": d["ip"], "page_url": web,
            "online": d["online"], "can_review": pega is None, "why_not": pega and pega["reason"],
            "why_not_action": pega and pega["action"], "why_not_code": pega and pega["code"],
            "reviewed_at": revision and revision["reviewed_at"], "level": revision and revision["level"],
            # None = nunca se revisó; False = no contestó a nada, así que no se sabe.
            "answered": revision and bool(revision["answered"]), "complete": revision and bool(revision["complete"]),
            "checked": revision["checked"] if revision else 0,
            "worst": min(vivos, key=PESO.get) if vivos else None, "ports": puertos,
            "closed": [{"port": p, "service": evaluar(p)["service"], "technical": tecnico(p), "closed_at": f["closed_at"],
                        "state": f["state"]}
                       for p, f in sorted(filas.items()) if f["state"] != ABIERTO and p not in {x["port"] for x in puertos}]}


def _fichas(st: Any, request: Request, solo: Optional[int] = None) -> list[dict]:
    servicio = st.port_review
    registro, revisiones = servicio.repo.registro(solo), servicio.repo.revisiones()
    igd = st.router_service.ultima
    buenos = vigentes(AceptadosRepository(st.db).todos(), igd)
    pegas = {n["device_id"]: n for n in _clasificar(st, None if solo is None else [solo])[1]}
    limite = iso(datetime.now(timezone.utc) - RECIENTE)
    salida = []
    for d in build_device_list(st, request, full_history=False):
        i = int(d["id"])
        if solo is not None and i != solo:
            continue
        ficha = _ficha(d, registro.get(i, {}), revisiones.get(i), igd, buenos, pegas.get(i))
        # El mismo plazo que la revisión de seguridad: las dos cifras tienen que coincidir.
        reciente = str(d.get("last_seen") or "") >= limite
        if solo is not None or ficha["can_review"] or reciente and (ficha["ports"] or ficha["reviewed_at"]):
            salida.append(ficha)
    salida.sort(key=lambda f: (PESO[f["worst"]], not f["online"], str(f["name"]).casefold()))
    return salida


def _grupos(fichas: list[dict]) -> list[dict]:
    """Los puertos con riesgo pendientes, los iguales juntos: la misma forma que `groups` de /api/security.

    Si el router deja entrar a él desde internet, sale como allí: con su regla y el botón de preguntar por ella.
    """
    return agrupar([
        {**p, "key": p["security_key"], "device_id": f["device_id"], "name": f["name"], "ip": f["ip"], "type": f["type"],
         "page_url": f["page_url"], "seen_at": p["last_open"], "to_review": None, "rule": None, "failed_at": None,
         "other_network": not f["online"] and f["why_not_code"] == "otra_red",
         **{k: r[k] for r in p["rules"] if r["key"] == p["security_key"]
            for k in ("title", "text", "action", "steps", "mode", "buttons", "rule", "seen_at", "failed_at")},
         "checked_at": p["last_checked"]}
        for f in fichas for p in f["ports"] if p["severity"] and not p["accepted"]])


def cuantos_revisados(st: Any, si: list[dict], no: list[dict]) -> dict:
    """De los que están en línea, a cuántos se les revisaron los puertos y cuándo. `si` y `no`: de `_clasificar`.

    `unknown`: de quién no se sabe, porque no contestó, no se le ha revisado o no se le puede revisar.
    """
    revisiones, horas, faltan = st.port_review.repo.revisiones(), [], []
    en_linea = [{"device_id": e["id"], **{k: e[k] for k in ("name", "type", "ip")}} for e in si] + [
        n for n in no if n["online"]]
    for e in en_linea:
        r = revisiones.get(e["device_id"])
        if r:
            horas.append(r["reviewed_at"])
        if r and r["answered"]:
            continue
        codigo, frase, accion = (
            ("no_contesto", "No contestó: no se sabe.", "Prueba otra vez con el equipo encendido.") if r else
            (e["code"], e["reason"], e["action"]) if "code" in e else
            ("sin_revisar", "Todavía no se han revisado sus puertos.", ""))
        faltan.append({**{k: e[k] for k in ("device_id", "name", "type", "ip")}, "code": codigo, "reason": frase,
                       "action": accion, "can_review": "code" not in e})
    n, total, ahora = len(horas), len(en_linea), datetime.now(timezone.utc)
    texto = corto = None
    if total:
        todos = "el único equipo" if total == 1 else f"los {total} equipos"
        donde = f"en {todos if n == total else f'{n} de {todos}'} en línea."
        if not n:
            texto = corto = "Todavía no se han revisado los puertos " + (
                "del único equipo en línea." if total == 1 else f"de ninguno de {todos} en línea.")
        else:
            primero, ultimo = cuando(min(horas), ahora), cuando(max(horas), ahora)
            un_dia = primero.split(" a las ")[0] == ultimo.split(" a las ")[0]
            detras = "" if un_dia else f" El último, {ultimo}; el primero, {primero}."
            texto = f"Puertos revisados {f'{ultimo} ' if un_dia else ''}{donde}{detras}"
            corto = mayuscula(f"{f'{ultimo}, ' if un_dia else ''}{donde}{detras}")
    return {"text": texto, "short": corto, "reviewed": n, "online": total, "reviewed_at": max(horas, default=None),
            "since": min(horas, default=None), "unknown": sorted(faltan, key=lambda f: str(f["name"]).casefold())}


def paginas_web(st: Any, si: list[dict], no: list[dict]) -> dict[int, str]:
    """{id: su página web} de los equipos a los que se llega desde aquí. `si` y `no`: de `_clasificar`."""
    registro, perfiles = st.port_review.repo.registro(), st.profile_repo.map_all()
    llegan = {e["id"]: e["ip"] for e in si} | {n["device_id"]: n["ip"] for n in no if n["reachable"]}
    webs = {i: pagina(ip, abiertos(perfiles.get(i) or {}, registro.get(i))) for i, ip in llegan.items()}
    return {i: w for i, w in webs.items() if w}


def del_router(st: Any) -> dict:
    """Qué se le preguntó al router y a qué hora. `text`: None si hay reglas, que ya salen en su equipo."""
    igd, ahora = st.router_service.ultima, datetime.now(timezone.utc)
    ip = (igd or {}).get("router_ip") or st.router_service.router_ip()
    hora, fallo = cuando((igd or {}).get("read_at"), ahora), cuando((igd or {}).get("failed_at"), ahora)
    if igd is None:
        texto = ("Solo se le consulta al pulsar «Comprobar». Hasta entonces no se sabe si deja entrar desde internet.")
    elif not igd["available"]:
        texto = (f"El router no contestó ({hora}). Puede tener apagado UPnP, que es por donde se le pregunta: no se sabe si "
                 "deja entrar desde internet.")
    elif fallo:
        texto = f"El router no contestó ({fallo}). Lo que se ve es lo que contó {hora}."
    elif not igd.get("complete", True):
        texto = f"El router dejó de contestar a mitad ({hora}): puede haber puertos abiertos que no salen aquí."
    elif any(m["enabled"] for m in igd["mappings"]):
        texto = None
    else:
        texto = (f"El router no anuncia ningún puerto abierto hacia estos equipos ({hora}). Si alguien abrió uno a mano "
                 "en el router, puede no salir aquí.")
    return {"asked": igd is not None, "available": igd and igd["available"], "complete": igd and igd.get("complete", True),
            "read_at": igd and igd.get("read_at"), "failed_at": igd and igd.get("failed_at"),
            "admin_url": f"http://{ip}/" if ip else None,  # NOSONAR(S5332) el router de casa no tiene certificado
            "text": texto}


@router.get("/api/ports")
def ports(request: Request):
    """Los puertos abiertos que se conocen, por equipo y con el peor primero. No pregunta a nadie."""
    st = request.app.state
    # Antes que los puertos: si la revisión acaba entre medias, que se vuelva a preguntar.
    marcha = st.port_review.estado()
    fichas = _fichas(st, request)
    pendientes = [p for f in fichas for p in f["ports"] if p["severity"] and not p["accepted"]]
    si, no = _clasificar(st)
    cubre, revisada, resumen = len(st.port_review.cubiertos()), st.port_review.red_revisada(), cuantos_revisados(st, si, no)
    return {"review": marcha, "automatic": bool(st.preferences.get("port_review_auto")),
            "automatic_covers": cubre,
            # False: la automática no hace nada aquí hasta que alguien revise esta red a mano.
            "network_reviewed": revisada,
            # Si no cubre a ninguno, la pantalla dice qué falta: «son 0» no ayuda a nadie.
            "automatic_note": None if not (revisada and cubre and resumen["online"]) else
            "Ahora es el único en línea." if resumen["online"] == 1 else
            f"Ahora {'es 1' if cubre == 1 else f'son {cubre}'} de los {resumen['online']} en línea.",
            "known_devices": sum(registrado(f) for f in st.device_repo.all()), "summary": resumen, "groups": _grupos(fichas),
            "not_reviewable": [{k: n[k] for k in ("device_id", "name", "type", "ip", "code", "reason", "action")}
                               for n in sorted(no, key=lambda n: str(n["name"]).casefold()) if n["online"]],
            "router": del_router(st),
            "known_ports": len(CONOCIDOS), "router_read": desde_fuera(st.router_service.ultima) is not None,
            "counts": {g: sum(p["severity"] == g for p in pendientes) for g in ("alta", "media", "baja")},
            "never_reviewed": sum(1 for f in fichas if f["can_review"] and not f["reviewed_at"]), "devices": fichas}


@router.post("/api/ports/review", status_code=202)
def review(body: RevisarIn, request: Request):
    """Empieza a revisar toda la red, o un equipo. El avance llega por WebSocket (`port_review`)."""
    st = request.app.state
    if body.device_id is not None and not st.device_repo.get(body.device_id):
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    try:
        estado = st.port_review.iniciar(None if body.device_id is None else [body.device_id], body.level)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RevisionEnMarcha as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if body.device_id is not None and not estado["total"]:
        n = estado["skipped"][0] if estado["skipped"] else {"reason": "Ahora no se puede llegar a él.", "action": ""}
        raise HTTPException(status_code=409,
                            detail=f"No se pueden revisar sus puertos. {n['reason']} {n['action']}".rstrip())
    audit("port_review", device_id=body.device_id, level=body.level, devices=estado["total"])
    return estado


@router.delete("/api/ports/review")
def cancel(request: Request):
    """Para la revisión en marcha. Lo ya revisado se queda."""
    return request.app.state.port_review.cancelar()


@router.get("/api/devices/{device_id}/ports")
def device_ports(device_id: int, request: Request):
    """Los puertos de un equipo: los abiertos, los que se cerraron y si se puede revisar ahora."""
    marcha = request.app.state.port_review.estado()      # antes que los puertos, como en /api/ports
    fichas = _fichas(request.app.state, request, solo=device_id)
    if not fichas:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    return {**fichas[0], "review": marcha, "known_ports": len(CONOCIDOS), "router": del_router(request.app.state)}


@router.post("/api/devices/{device_id}/ports/{port}/check")
async def check_port(device_id: int, request: Request, port: int = Path(ge=1, le=65535)):
    """«Ya lo cerré»: pregunta otra vez por ese puerto (hasta 7 s)."""
    st = request.app.state
    si, no = await run_in_threadpool(objetivos, st, [device_id])
    if not si and not no:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    if not si:
        raise HTTPException(status_code=409, detail=f"No se puede comprobar el puerto {port}. {no[0]['reason']} "
                                                    f"{no[0]['action']}".rstrip())
    preguntado = iso(datetime.now(timezone.utc))
    try:
        r = await run_in_threadpool(st.port_review.comprobar, si[0], port)
    except CambioDeRed as exc:
        raise HTTPException(status_code=409, detail=f"No se pudo comprobar el puerto {port}. {exc}") from exc
    audit("port_check", device_id=device_id, port=port, state=r["state"])
    web = paginas_web(st, si, []).get(device_id)
    return {"device_id": device_id, **r, "checked_at": preguntado, "page_url": web, **resultado(port, si[0]["name"], r["fixed"], web)}
