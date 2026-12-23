"""Revision de seguridad de la casa: que esta expuesto, por que importa y que hacer.

Solo usa lo que la app ya sabe (puertos vistos: agent/port_review.py, Wi-Fi, lo que el
router cuenta por UPnP). No prueba contrasenas ni busca fallos: un hallazgo es un hecho observado.
Cada uno tiene una clave estable para que su dueño pueda darlo por bueno.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from collections import Counter
from typing import Callable, Container, Iterable, Optional

from db.repositories import iso, parse_iso

from .en_palabras import cuando, mayuscula
from .port_review import (  # noqa: F401  (PUERTOS se importa desde aqui)
    CERRAR, PROTEGER, PUERTOS, RIESGOS, ROUTER, abiertos, botones, cerrar_del_todo, evaluar, explicar,
)
from .router_upnp import clave_de_regla, tipo_de_ip

ORDEN = {"alta": 0, "media": 1, "baja": 2, "info": 3}
RECIENTE = timedelta(days=30)
CON_OTRO_DELANTE = "delante"
ESTA_SEMANA = timedelta(days=7)
BIEN = "Está bien así"
YA_NO_ESTA = "Lo miré y ya no está"
AL_MOMENTO = timedelta(minutes=10)       # lo mirado hace más se dice con su hora, no en presente

# Expuestos a internet, estos son graves siempre: se atacan a diario y de forma automática.
SENSIBLES = {80, 443, 5000, 5001, 8000, 8080, 8443} | RIESGOS.keys()


def por_revisar(fila: dict, now: datetime, *, propia: bool = False) -> bool:
    """¿Falta decir de quien es? Se le ha visto esta semana, no se marco como mio, de casa, visita o desconocido, y no es
    esta PC (`propia`). Es la UNICA cuenta: la portada, el filtro de Dispositivos y Seguridad dicen el mismo numero.
    """
    visto = parse_iso(fila.get("last_seen"))
    return not propia and not fila.get("trust") and visto is not None and now - visto <= ESTA_SEMANA


def _hallazgo(key: str, severity: str, title: str, text: str, action: str, *, device_id: Optional[int] = None,
              seen_at: Optional[str] = None, bien: Optional[str] = BIEN, **mas) -> dict:
    """Todos los hallazgos llevan las mismas claves; las que no vienen al caso, a None (steps, a [])."""
    return {"key": key, "severity": severity, "title": title, "text": text, "action": action, "device_id": device_id,
            "seen_at": seen_at, "port": None, "technical": None, "steps": [], "mode": None,
            "buttons": botones(None, bien), "name": None, "ip": None, "type": None, "page_url": None, "checked_at": None,
            "banner": None, "internet": None, "rule": None, "failed_at": None, "to_review": None,
            "other_network": False, **mas}


def _por_delante(igd: dict) -> Optional[str]:
    """'privada' (otro router) | 'cgnat' (la red del proveedor); None = sale con la suya, o no se sabe."""
    tipo = tipo_de_ip(igd.get("external_ip"))
    return tipo if tipo in ("privada", "cgnat") else None


def _regla(m: dict, igd: dict) -> dict:
    """{key, severity, rule, seen_at, failed_at} de un puerto que el router deja entrar desde internet.

    `failed_at`: después se le volvió a preguntar y ya no la contó, pero tampoco dijo que no; no se sabe si sigue.
    `delante`: el router no sale a internet con dirección propia, así que tiene otro por delante (`privada`) o comparte la
    del proveedor (`cgnat`). Su regla sola no basta para entrar desde internet: es un escalón menos grave, y si se llega
    o no, no se sabe.
    """
    serio = m["internal_port"] in SENSIBLES or m["external_port"] in SENSIBLES
    delante = _por_delante(igd)
    gravedad = ("alta", "media", "baja")[(not serio) + (delante is not None)]
    return {"key": clave_de_regla(m), "severity": gravedad, "delante": delante,
            "seen_at": m.get("read_at") or igd.get("read_at"), "failed_at": m.get("failed_at") or igd.get("failed_at"),
            "rule": {k: m[k] for k in ("external_port", "internal_port", "internal_ip", "protocol", "description")}}


def contar_regla(regla: dict, quien: Optional[str] = None, *, now: Optional[datetime] = None, gemela: bool = False,
                 **mas) -> dict:
    """El hallazgo de una regla del router (lo que devuelve `desde_fuera`). `quien`: nombre del equipo al que lleva.

    `gemela`: hay otra igual por el otro protocolo (TCP y UDP), y sin decirlo las dos se leerían iguales.
    """
    r = regla["rule"]
    fuera, dentro, ip = r["external_port"], r["internal_port"], r["internal_ip"]
    lleva = f"el puerto {fuera} a {ip}" if fuera == dentro else f"el puerto {fuera} al puerto {dentro} de {ip}"
    fuera_dice = f"{fuera} ({r['protocol']})" if gemela else str(fuera)
    comun = {"seen_at": regla["seen_at"], "failed_at": regla["failed_at"], "name": quien, "ip": ip, "mode": ROUTER, "rule": r}
    delante = regla.get("delante")
    if regla["failed_at"]:
        ahora = now or datetime.now(timezone.utc)
        return _hallazgo(
            regla["key"], regla["severity"],
            f"{'El router dejaba pasar' if delante else 'Desde internet se podía entrar'} a {quien or ip} por el puerto "
            f"{fuera_dice}",
            f"Lo contó el router {cuando(regla['seen_at'], ahora)}. {mayuscula(cuando(regla['failed_at'], ahora))} se le "
            "preguntó otra vez y no llegó a contestarlo: no se sabe si sigue así.",
            f"Mira en la página del router, en su sección de puertos (NAT o UPnP), si está la regla que lleva {lleva}. Si "
            "apagaste UPnP, el router ya no contesta a esto: es normal.",
            **{**comun, "buttons": {"check": "Pregunta otra vez al router", "accept": YA_NO_ESTA}, **mas})
    borrar = f"bórralo en el router, en su sección de puertos (NAT o UPnP). Es la regla que lleva {lleva}."
    alta = fuera in SENSIBLES or dentro in SENSIBLES
    texto = [] if alta else ["Los juegos y las videollamadas abren puertos así."]
    if r["description"]:
        texto.append(f"La abrió «{r['description']}».")
    if delante:
        texto.insert(0, "Tienes otro router por delante: desde internet solo se llega si ese también lo deja pasar, y eso no "
                        "se ve desde aquí. Quien esté conectado al de delante sí puede entrar." if delante == "privada" else
                        "Tu proveedor te da una dirección compartida, así que normalmente desde internet no se llega. Quien "
                        "esté en la red del proveedor quizá sí.")
    titulo = "El router deja pasar" if delante else "Desde internet se puede entrar"
    return _hallazgo(regla["key"], regla["severity"], f"{titulo} a {quien or ip} por el puerto {fuera_dice}", " ".join(texto),
                     ("Si no lo abriste tú, " if alta else "Si no reconoces el programa, ") + borrar,
                     **{**comun, "buttons": botones(ROUTER, BIEN), "internet": None if delante else True, **mas})


def desde_fuera(igd: Optional[dict]) -> Optional[dict[tuple[str, int], list[dict]]]:
    """{(ip, puerto): reglas del router que llevan a el por TCP}. None = no se le ha podido preguntar."""
    if not igd or not igd.get("available"):
        return None
    salida: dict[tuple[str, int], list[dict]] = {}
    for m in igd["mappings"]:
        if m["enabled"] and str(m["protocol"]).upper() == "TCP":
            salida.setdefault((m["internal_ip"], int(m["internal_port"])), []).append(_regla(m, igd))
    return salida


def manda_la_regla(reglas: Optional[list[dict]], en_casa: Optional[str]) -> bool:
    """¿Se cuenta con la regla del router en vez de con el puerto? Salvo que el puerto sea más grave: con otro router por
    delante la regla baja un escalón, y un Telnet abierto en casa no puede bajar con ella."""
    return bool(reglas) and min(ORDEN[x["severity"]] for x in reglas) <= ORDEN.get(en_casa, len(ORDEN))


def clave_de_wifi(aviso: dict) -> str:
    """La misma en Seguridad y en la pantalla del Wi‑Fi: decir «es mía» en una vale para las dos."""
    return f"wifi:{aviso['key']}:{aviso.get('bssid') or ''}"


def _tipo(fila: dict, perfiles: dict) -> Optional[str]:
    """El que puso el dueño, el que se reconoció o el de la lista, en ese orden."""
    return (fila.get("custom_type") or (perfiles.get(int(fila["id"])) or {}).get("detected_type")
            or fila.get("device_type"))


def _de_equipos(filas: list[dict], perfiles: dict, nombre: Callable, now: datetime, puertos: dict,
                fuera: dict, por_ip: dict, paginas: dict[int, str], todo_leido: bool,
                otra_red: Container[int] = ()) -> list[dict]:
    salida = []
    for fila in filas:
        visto = parse_iso(fila.get("last_seen"))
        if visto is None or now - visto > RECIENTE:
            continue
        perfil = perfiles.get(int(fila["id"])) or {}
        tipo = _tipo(fila, perfiles)
        vistos = puertos.get(int(fila["id"])) or {}
        el = {"device_id": int(fila["id"]), "name": nombre(fila), "ip": fila.get("ip"), "type": tipo,
              "page_url": paginas.get(int(fila["id"])), "other_network": int(fila["id"]) in otra_red}
        for puerto, abierto_el in abiertos(perfil, vistos).items():
            r = evaluar(puerto, tipo, nombre=el["name"], ip=el["ip"], page_url=el["page_url"])
            suya = (por_ip.get(fila.get("ip")) or {}).get("id") == fila["id"]
            # Si se entra desde internet ya sale con la regla del router: dos veces lo mismo confunde.
            reglas = fuera.get((fila["ip"], puerto)) if suya else None
            if r["severity"] is None or manda_la_regla(reglas, r["severity"]):
                continue
            # La clave lleva la MAC: aceptar el Telnet de un equipo no acepta el de otro.
            anotado = vistos.get(puerto) or {}
            salida.append(_hallazgo(
                f"puerto:{fila['mac']}:{puerto}", r["severity"],
                **{k: r[k] for k in ("title", "text", "action", "port", "technical", "steps", "mode", "buttons")}, **el,
                # Si el router lo contó todo y aquí no llega ninguna regla, desde internet no se entra.
                internet=False if suya and todo_leido and not reglas else None, seen_at=abierto_el,
                checked_at=anotado.get("last_checked") or abierto_el, banner=anotado.get("banner")))
        if fila.get("trust") == "desconocido":
            salida.append(_hallazgo(f"desconocido:{fila['mac']}", "media",
                                    f"{el['name']}: marcado como desconocido y sigue entrando",
                                    "Tú lo marcaste como desconocido y se le ha visto en el último mes.",
                                    "Cambia la contraseña del Wi‑Fi: es la única forma de que no vuelva.",
                                    seen_at=fila.get("last_seen"), **el))
    return salida


def _del_router(igd: Optional[dict], por_ip: dict, nombre: Callable, now: datetime, paginas: dict[int, str],
                perfiles: dict) -> list[dict]:
    if not igd or not igd.get("available"):
        return []
    salida, fallo = [], igd.get("failed_at")
    abiertas = [m for m in igd["mappings"] if m["enabled"]]
    misma = lambda m: (m["external_port"], m["internal_ip"], m["internal_port"])  # noqa: E731
    veces = Counter(map(misma, abiertas))
    for m in abiertas:
        fila = por_ip.get(m["internal_ip"])
        salida.append(contar_regla(_regla(m, igd), nombre(fila) if fila else None, now=now, gemela=veces[misma(m)] > 1, **(
            {"device_id": int(fila["id"]), "type": _tipo(fila, perfiles), "page_url": paginas.get(int(fila["id"]))}
            if fila else {})))
    if not igd.get("complete", True):
        salida.append(_hallazgo(
            "puertos_sin_leer", "info", "No se pudo leer entera la lista de puertos abiertos",
            "El router dejó de contestar a mitad: puede haber puertos abiertos que no salen aquí.",
            "Vuelve a comprobarlo dentro de un momento, o míralo en la sección de puertos (NAT o UPnP) del router.",
            bien=None))                   # no es algo que se pueda dar por bueno: es algo que no se sabe
    elif not salida and not fallo:        # sin respuesta, lo mismo está apagado, que es lo que se aconseja aquí
        hora = cuando(igd.get("read_at"), now) or "cuando se le preguntó,"
        salida.append(_hallazgo(
            "upnp", "baja", "Los programas de tu red pueden abrir puertos del router",
            f"El router tiene UPnP encendido. {mayuscula(hora)} no había ningún puerto abierto así.",
            "Si nadie juega en línea con consola o PC, puedes apagar UPnP en el router."))
    tipo = tipo_de_ip(igd.get("external_ip"))
    if tipo in ("cgnat", "privada"):
        salida.append(_hallazgo(
            f"ip:{tipo}", "info",
            "Sales a internet con la misma dirección que otros clientes" if tipo == "cgnat"
            else "Tienes un router detrás de otro",
            "Eso te protege: desde fuera no se puede entrar directo. A cambio, no podrás abrir puertos ni crear partidas "
            "en línea desde tu casa." if tipo == "cgnat" else
            "El router recibe una dirección privada: hay otro aparato (normalmente el del proveedor) delante.",
            "Si necesitas entrar desde fuera, pide a tu proveedor una dirección solo para ti (él la llama «IP pública»)."
            if tipo == "cgnat" else
            "Pon el primero en modo puente si tienes problemas con juegos o al abrir puertos."))
    return salida


def agrupar(hallazgos: list[dict]) -> list[dict]:
    """Los hallazgos iguales de varios equipos, juntos: el título de varios, la solución una vez y los equipos dentro.

    Lo peor primero y, a igual gravedad, a lo que se llega desde internet y lo que afecta a más equipos. `id` es
    solo para distinguir los grupos: lo que se acepta son las `keys`, una por equipo, las de siempre.
    """
    juntos: dict[str, list[dict]] = {}
    for h in hallazgos:
        # Lo que deja entrar el router (modo ROUTER) va siempre solo: cada uno tiene su regla que borrar.
        igual = (f"{h['severity']}:{h['port']}" if h["mode"] in (CERRAR, PROTEGER) else
                 "desconocido" if h["key"].startswith("desconocido:") else h["key"])
        juntos.setdefault(igual, []).append(h)
    grupos = [_grupo(i, hs) for i, hs in juntos.items()]
    grupos.sort(key=lambda g: (ORDEN[g["severity"]], g["internet"] is not True, -g["count"]))
    return grupos


def _grupo(ident: str, hs: list[dict]) -> dict:
    uno, desde_internet = hs[0], [h["internet"] for h in hs]
    comunes = {k: uno[k] for k in ("title", "technical", "text", "action", "steps", "mode", "buttons")}
    if len(hs) > 1 and uno["port"] is not None:
        comunes = explicar(uno["port"], hs)
        if any(h["buttons"]["accept"] is None for h in hs):
            comunes["buttons"]["accept"] = None      # con uno que no se puede dar por bueno, no se aceptan todos de golpe
    elif len(hs) > 1:
        comunes.update(title=f"{len(hs)} equipos que marcaste como desconocidos siguen entrando",
                       text="Tú los marcaste como desconocidos y se les ha visto en el último mes.",
                       buttons=botones(None, "Están bien así"))
    return {"id": ident, "severity": uno["severity"], "port": uno["port"], "count": len(hs), "keys": [h["key"] for h in hs],
            **comunes, "internet": True if True in desde_internet else None if None in desde_internet else False,
            "rule": uno["rule"], "failed_at": uno["failed_at"], "to_review": uno["to_review"], "seen_at": uno["seen_at"],
            "devices": [{k: h[k] for k in ("key", "device_id", "name", "ip", "type", "page_url", "seen_at", "checked_at",
                                           "banner", "internet", "buttons", "other_network")} for h in hs if h["name"]]}


def revisar(filas: list[dict], perfiles: dict, *, now: datetime, nombre: Callable[[dict], str],
            igd: Optional[dict] = None, avisos_wifi: Optional[list[dict]] = None,
            aceptados: Optional[dict[str, str]] = None, por_ip: Optional[dict] = None,
            puertos: Optional[dict] = None, revisados: Optional[dict] = None,
            propias: Container[int] = (), paginas: Optional[dict[int, str]] = None,
            otra_red: Container[int] = ()) -> dict:
    """{findings, groups, accepted, counts, checked, ports_reviewed, needs_review}. `igd` None = no se le pregunto
    al router. `puertos` y `revisados`: PortRepository.registro() y .revisiones(). `propias`: ids de esta PC.
    `paginas`: {id: la pagina web del equipo, si se llega a ella}. `otra_red`: ids de los que están en una red a la
    que esta PC no está conectada: desde aquí no se puede comprobar ni arreglar nada suyo."""
    paginas = paginas or {}
    hallazgos = _de_equipos(filas, perfiles, nombre, now, puertos or {}, desde_fuera(igd) or {}, por_ip or {}, paginas,
                            bool(igd and igd.get("available") and igd.get("complete", True) and not igd.get("failed_at")),
                            otra_red)
    hallazgos += _del_router(igd, por_ip or {}, nombre, now, paginas, perfiles)
    for a in avisos_wifi or []:
        hallazgos.append(_hallazgo(clave_de_wifi(a), a["severity"], a["title"], a["text"],
                                   a.get("action") or "", seen_at=a.get("seen_at"),
                                   bien="Es mía" if a["key"] == "red_gemela" else BIEN))
    faltan = [f for f in filas if por_revisar(f, now, propia=int(f["id"]) in propias)]
    if faltan:
        hallazgos.append(_hallazgo(
            "sin_revisar", "baja",
            f"{len(faltan)} equipo{'s' if len(faltan) > 1 else ''} de esta semana por revisar",
            "Todavía no dijiste si son tuyos, de casa o de visita. Un intruso se escondería ahí.",
            "Repásalos en Dispositivos y marca de quién es cada uno.",
            to_review=[{"device_id": int(f["id"]), "name": nombre(f), "type": _tipo(f, perfiles)} for f in faltan]))
    dados, aceptados = dict(aceptados or {}), vigentes(aceptados, igd)
    # Se dio por bueno con los que había: uno que llegó después, o que vuelve tras meses, es otro asunto.
    visto = parse_iso(aceptados.get("sin_revisar"))
    habia = {k.partition("|")[2] for k in dados if k.startswith("sin_revisar|")}
    if visto and any(f["mac"] not in habia if habia else (parse_iso(f.get("first_seen")) or visto) > visto for f in faltan):
        del aceptados["sin_revisar"]
    for h in hallazgos:
        if h["rule"] and h["key"] in dados and h["key"] not in aceptados:
            h["text"] = ("Lo diste por bueno cuando tu router no salía directo a internet; ahora sale con dirección propia. "
                         + h["text"]).rstrip()
    hallazgos.sort(key=lambda h: (ORDEN[h["severity"]], h["title"]))
    pendientes = [h for h in hallazgos if h["key"] not in aceptados]
    return {
        "findings": pendientes,
        "groups": agrupar(pendientes),
        "accepted": [{**h, "accepted_at": aceptados[h["key"]]} for h in hallazgos if h["key"] in aceptados],
        "counts": {g: sum(h["severity"] == g for h in pendientes) for g in ORDEN},
        "checked": {"devices": sum(1 for f in filas if (perfiles.get(int(f["id"])) or {}).get("last_identified")),
                    "router": None if igd is None else bool(igd.get("available")),
                    "wifi": avisos_wifi is not None},
        # Los que contestaron a una revision de puertos; del resto solo se conoce la lista corta.
        "ports_reviewed": sum(1 for f in filas if ((revisados or {}).get(int(f["id"])) or {}).get("answered")),
        # Aunque el aviso se diera por bueno: cuantos faltan sigue siendo verdad.
        "needs_review": len(faltan)}


def buscar_regla(igd: dict, clave: str) -> Optional[dict]:
    """La regla del router con esa clave, encendida o apagada, tal como la contó. None = no está en lo que contó."""
    return next((m for m in igd.get("mappings") or [] if clave_de_regla(m) == clave), None)


def partes_de_regla(clave: str) -> Optional[dict]:
    """{protocol, external_port, internal_ip, internal_port} de una clave `abierto:TCP:23:192.168.1.31:23`."""
    trozos = str(clave).split(":")
    if len(trozos) != 5 or trozos[0] != "abierto" or not (trozos[2].isdecimal() and trozos[4].isdecimal()):
        return None
    return {"protocol": trozos[1], "external_port": int(trozos[2]), "internal_ip": trozos[3],
            "internal_port": int(trozos[4])}


def comprobar_regla(clave: str, leido: dict, *, quien: Optional[str] = None, puerto: Optional[dict] = None,
                    abierto: Optional[bool] = None, mirado: Optional[str] = None, page_url: Optional[str] = None,
                    now: Optional[datetime] = None) -> dict:
    """«Ya lo borré, pregunta al router»: {key, fixed, title, text, note, checked_at, port, port_open, port_checked_at}.

    `leido`: lo que el router contestó AHORA. fixed True = ya no está; False = sigue; None = no se sabe, porque no contestó o
    no acabó la lista. `puerto`: evaluar() del puerto de dentro; `abierto`: si estaba abierto en la red cuando se miró,
    que fue en `mirado` (None = no se sabe). Aquí no se vuelve a mirar: por eso, si no es de ahora, se dice la hora.
    """
    partes = partes_de_regla(clave) or {}
    ip, dentro = partes.get("internal_ip"), partes.get("internal_port")
    quien = quien or ip
    ahora = now or datetime.now(timezone.utc)
    base = {"key": clave, "checked_at": leido.get("read_at"), "port": dentro, "port_open": abierto,
            "port_checked_at": mirado if abierto is not None else None}
    regla = buscar_regla(leido, clave)
    delante = _por_delante(leido)
    if regla is not None and regla["enabled"]:
        sigue = "El router sigue dejando pasar" if delante else "Desde internet se sigue pudiendo entrar"
        return {**base, "fixed": False, "title": "El router todavía tiene esa regla",
                "text": f"{sigue} a {quien} por el puerto {partes['external_port']}.",
                "note": "Bórrala en la página del router, en su sección de puertos (NAT o UPnP), y guarda los cambios. Si "
                        "vuelve a salir, puede que la abra un programa: apagar UPnP en el router lo impide."}
    if regla is None and leido.get("available") is None:
        return {**base, "fixed": None, "title": "No se sabe si la regla sigue",
                "text": "Esta PC no está conectada a ningún router al que preguntar.",
                "note": "Conéctala a tu red y pregunta otra vez."}
    if regla is None and not leido["available"]:
        return {**base, "fixed": None, "title": "No se sabe si la regla sigue",
                "text": "El router no contestó. Puede estar ocupado, o tener apagado UPnP, que es por donde se le pregunta.",
                "note": "Espera un minuto y pregunta otra vez, o míralo en la página del router, en su sección de puertos "
                        f"(NAT o UPnP). Si ahí ya no está, pulsa «{YA_NO_ESTA}»."}
    if regla is None and not leido.get("complete", True):
        return {**base, "fixed": None, "title": "No se sabe si la regla sigue",
                "text": "El router dejó de contestar a mitad de la lista, y en lo que contó no sale.",
                "note": "Espera un momento y pregunta otra vez."}
    texto, nota, hora = "", "", parse_iso(mirado)
    vieja = "" if hora is None or ahora - hora <= AL_MOMENTO else f" cuando se miró, {cuando(hora, ahora)}"
    if abierto:
        texto = f"En tu red, el puerto {dentro} de {quien} {'estaba' if vieja else 'sigue'} abierto{vieja}"
        if puerto and puerto["severity"]:
            texto, nota = f"{texto}.", cerrar_del_todo(dentro, page_url) or puerto["action"]
        else:
            texto += ", pero ahí no es un riesgo conocido."
    elif abierto is False:
        texto = f"En tu red, el puerto {dentro} de {quien} {'estaba' if vieja else 'también está'} cerrado{vieja}."
    otra = next((m for m in leido["mappings"] if m["enabled"] and m["internal_ip"] == ip and m["internal_port"] == dentro
                 and clave_de_regla(m) != clave), None)
    if otra:                              # borrar una no quita la otra: decir solo «ya no esta» tranquilizaria de mas
        distinto = f" ({otra['protocol']})" if str(otra["protocol"]).upper() != str(partes.get("protocol")).upper() else ""
        texto = (f"Pero otra regla sigue dejando {'pasar' if delante else 'entrar'} a ese equipo"
                 f"{'' if delante else ' desde internet'}, por el puerto {otra['external_port']}{distinto}.")
        nota = "Bórrala también en la página del router."
    return {**base, "fixed": True, "text": texto, "note": nota,
            "title": "El router ya no tiene esa regla" if regla is None else "El router tiene esa regla apagada"}


def vigentes(aceptados: Optional[dict[str, str]], igd: Optional[dict]) -> dict[str, str]:
    """Lo dado por bueno que sigue valiendo. Una regla aceptada con otro router por delante deja de valer cuando el router
    pasa a salir con dirección propia: lo que se aceptó era un puerto al que no se llegaba desde internet."""
    todos = dict(aceptados or {})
    if tipo_de_ip((igd or {}).get("external_ip")) != "publica":      # sin saberlo, no se le pregunta otra vez lo mismo
        return todos
    return {k: v for k, v in todos.items() if f"{k}|{CON_OTRO_DELANTE}" not in todos}


def condiciones(clave: str, igd: Optional[dict], faltan: list[dict]) -> list[str]:
    """Lo que hay que recordar de cómo estaba todo al dar por bueno ese hallazgo. `faltan`: los que están por revisar."""
    if clave == "sin_revisar":
        return [str(f["mac"]) for f in faltan]
    return [CON_OTRO_DELANTE] if partes_de_regla(clave) and _por_delante(igd or {}) else []


class AceptadosRepository:
    """Hallazgos que el dueño ya vio y da por buenos. Las condiciones van en filas aparte, `clave|condición`."""

    def __init__(self, db):
        self.db = db

    def todos(self) -> dict[str, str]:
        with self.db.connect() as c:
            return {r["key"]: r["accepted_at"] for r in c.execute("SELECT key, accepted_at FROM security_accepted")}

    def aceptar(self, key: str, now: datetime, con: Iterable[str] = ()) -> None:
        with self.db.connect() as c:
            if key != "sin_revisar":        # ahí se suman: quien hoy no está ya se dio por bueno el día que estaba
                c.execute("DELETE FROM security_accepted WHERE substr(key, 1, ?) = ?", (len(key) + 1, f"{key}|"))
            c.executemany("INSERT INTO security_accepted (key, accepted_at) VALUES (?, ?)"
                          " ON CONFLICT(key) DO UPDATE SET accepted_at = excluded.accepted_at",
                          [(k, iso(now)) for k in (key, *(f"{key}|{x}" for x in con))])

    def quitar(self, key: str) -> bool:
        with self.db.connect() as c:
            c.execute("DELETE FROM security_accepted WHERE substr(key, 1, ?) = ?", (len(key) + 1, f"{key}|"))
            return c.execute("DELETE FROM security_accepted WHERE key = ?", (key,)).rowcount > 0
