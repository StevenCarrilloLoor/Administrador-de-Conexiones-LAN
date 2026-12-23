"""Que routers hay en la casa y que parte de ella no se ve desde esta PC.

La lista de equipos solo tiene los de la red de esta PC. En una casa con varios routers eso
no es la casa entera: lo que cuelga de un router con red propia no contesta aqui, y lo que
esta conectado a otro que haya por delante tampoco. Este modulo no pregunta nada a esos
routers ni busca detras de ellos: junta lo que ya se sabe y dice lo que no se puede saber.
Cada frase lleva su grado: «repartia» (se vio) nunca pasa a «reparte» (no se ha visto hoy).
"""
from __future__ import annotations

import ipaddress
import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from db.repositories import iso, parse_iso

from .device_type import familia_de_tipo
from .en_palabras import MESES
from .router_upnp import tipo_de_ip

RECIENTE = timedelta(days=7)        # un router sin verse desde hace mas ya no se cuenta en la casa
CADA = timedelta(hours=6)           # cada cuanto se le pregunta al router por donde sale
PASADO = timedelta(days=30)         # lo que conto hace mas se dice con su fecha, no en presente
MAX_REDES = 12
# Redes que montan un telefono, Windows o un Wi-Fi Direct al compartir: no son routers de casa.
_PASAJERAS = tuple(map(ipaddress.ip_network, (
    "192.168.43.0/24", "192.168.49.0/24", "192.168.137.0/24", "172.20.10.0/28")))
_CERCA = 8                          # las MAC de un mismo aparato (su red, internet, radios) van seguidas
PROPIA, AMPLIA, NADIE, CIEGA = "own", "extends", "nobody", "blind"
PAPELES = {PROPIA, AMPLIA}
_SOLO_CONOCIDOS = "pero solo los equipos que ya se conocían: uno nuevo no sale en la lista."
_ORDEN = {CIEGA: 0, PROPIA: 0, "was_own": 1, "unknown": 2}

DOS_A_LA_VEZ = {
    "title": "Conectar esta PC a los dos",
    "text": "A tu router principal por cable y a ese otro por Wi‑Fi, a la vez. Si cada uno reparte direcciones distintas, "
            "salen los equipos de los dos."}
COMO_VERLO = [
    {"title": "Cambiarlo a punto de acceso",
     "text": "Escribe en el navegador la dirección que sale junto a su nombre y cambia su modo de funcionamiento a «punto de "
             "acceso». Desde entonces, lo que se conecte a él sale en la lista. Antes de cambiarlo, apunta cómo está."},
    DOS_A_LA_VEZ,
    {"title": "Mirarlo en su página",
     "text": "La del router que quieras ver. Casi todos tienen una lista de «clientes» o «dispositivos conectados»."}]


def _valor(mac: object) -> Optional[int]:
    limpia = "".join(c for c in str(mac or "") if c in "0123456789abcdefABCDEF")
    return int(limpia, 16) if len(limpia) == 12 else None


def distancia(a: object, b: object) -> Optional[int]:
    """Cuanto se separan dos MAC que parecen del mismo aparato; None si no lo parecen."""
    x, y = _valor(a), _valor(b)
    if x is None or y is None or (x >> 24) & ~0x020000 != (y >> 24) & ~0x020000:
        return None                 # el segundo bit del primer byte lo encienden los routers en sus otras redes
    lejos = abs((x & 0xFFFFFF) - (y & 0xFFFFFF))
    return lejos if lejos <= _CERCA else None


def _el_mismo(mac: object, equipos: list[dict]) -> Optional[dict]:
    """El equipo de la lista que es ese aparato. La misma MAC no deja duda; dos igual de cerca: no se sabe cual."""
    if exacto := next((e for e in equipos if e["mac"] == mac), None):
        return exacto
    cerca = sorted(((d, n) for n, e in enumerate(equipos) if (d := distancia(mac, e["mac"])) is not None))
    if not cerca or len(cerca) > 1 and cerca[1][0] <= cerca[0][0] * 2 + 2:
        return None
    return equipos[cerca[0][1]]


def _red(ip: object) -> Optional[ipaddress.IPv4Network]:
    try:
        return ipaddress.IPv4Network(f"{ip}/24", strict=False)
    except ValueError:
        return None


def _dentro(ip: object, red: object) -> bool:
    try:
        return ipaddress.ip_address(str(ip)) in ipaddress.ip_network(str(red), strict=False)
    except ValueError:
        return False


def corta(red: object) -> str:
    """«192.168.0.x», como la escribe el resto del panel."""
    n = ipaddress.ip_network(str(red), strict=False)
    return ".".join(str(n.network_address).split(".")[:3]) + ".x" if n.prefixlen == 24 else str(n)


def _dia(marca: object, ahora: datetime) -> Optional[str]:
    t = parse_iso(marca)
    if t is None:
        return None
    local = t.astimezone()
    return f"{local.day} {MESES[local.month - 1]}" + (f" de {local.year}" if local.year != ahora.astimezone().year else "")


def por_delante(salida: Optional[dict], nadie: bool = False, *, tambien: Optional[str] = None, ciega: Optional[str] = None,
                por_ruta: bool = False, quizas: Optional[str] = None, ahora: Optional[datetime] = None) -> dict:
    """¿Hay otro router entre el principal e internet? `salida`: lo ultimo que conto el principal. `tambien`: el nombre de
    ese otro ("" si no se sabe) cuando su red tambien se mira: esta PC esta conectada a los dos o, `por_ruta`, llega a
    traves del principal, y entonces solo sigue a los que ya se conocian (`partial`). `quizas`: la red de esta PC que puede
    ser la de ese otro, sin que se sepa. `ciega`: por que no se puede mirar ahora la una o la otra. `since`: el dia, si lo
    conto hace mucho."""
    ahora = ahora or datetime.now(timezone.utc)
    tipo, cuando = (salida or {}).get("tipo"), (salida or {}).get("at")
    leido = parse_iso(cuando) if tipo else None
    dia = _dia(cuando, ahora) if leido is not None and ahora - leido > PASADO else None
    if tambien is not None and (tipo in ("privada", None) or dia):
        # Se ve ahora mismo, en las dos redes: da igual cuando lo conto el router.
        cuando, dia = None if dia else cuando, None
        estado, titulo = CIEGA if ciega else "watched", "Hay otro router por delante"
        texto = (f"Tu router principal cuelga de otro. Su red también se mira, a través del principal, pero ahora no se puede: {ciega}."
                 if por_ruta and ciega else
                 f"Tu router principal cuelga de otro. Su red también se mira, a través del principal, {_SOLO_CONOCIDOS}"
                 if por_ruta else
                 f"Tu router principal cuelga de {tambien or 'otro'}. Esta PC también está conectada a él, pero ahora no se puede "
                 f"mirar su red: {ciega}." if ciega else
                 f"Tu router principal cuelga de {tambien or 'otro'}, y esta PC también está conectada a él: lo suyo sale en "
                 "la lista.")
    elif tipo == "privada" and nadie:
        estado, titulo, texto = "nobody", "Hay otro router por delante", "Dijiste que no tiene nada más conectado."
    elif tipo == "privada":
        ip = (salida or {}).get("ip")
        estado, titulo = "yes", "Hay otro router por delante"
        texto = ("Tu router principal no sale directo a internet: cuelga de otro"
                 + (f", que le da la dirección {ip}" if ip else "")
                 + (f". Esta PC también está en una red con esas direcciones ({quizas}): si es la de ese otro, lo suyo "
                    + (f"sale en la lista, aunque ahora no se puede mirar ({ciega})" if ciega else "ya sale en la lista")
                    + "; si no, no sale." if quizas else ". Lo que esté conectado a ese otro no sale en la lista.")
                 + " Suele ser el aparato que puso el proveedor.")
    elif tipo == "cgnat":
        estado, titulo = "provider", "Sales a internet por la red del proveedor"
        texto = "Te da una dirección compartida con otras casas. Es cosa suya: no es otro router tuyo."
    elif tipo == "publica":
        estado, titulo = "none", "No se ve otro router por delante"
        texto = "Tu router principal sale a internet con dirección propia."
    else:
        estado, titulo = "unknown", "No se sabe si hay otro router por delante"
        texto = ("Tu router principal no cuenta por dónde sale a internet. Mira a dónde va su cable de internet: si va a otro "
                 "aparato que también da Wi‑Fi, hay otro por delante.")
    if dia:
        titulo = titulo.replace("Hay ", "Había ").replace("se ve ", "se veía ")
        texto += f" Lo contó el router el {dia}; desde entonces no ha vuelto a decirlo, así que no se sabe si sigue igual."
    return {"state": estado, "title": titulo, "text": texto, "checked_at": None if dia else cuando, "since": dia,
            "maybe": estado == "yes" and bool(quizas), "partial": estado == "watched" and por_ruta}


def _repartian(equipos: list[dict], principales: list[dict], antiguas: Iterable[tuple[str, str]], filas: list[dict],
               anotadas: dict, propias: set[str], aqui: list) -> dict[int, dict]:
    """{equipo de aqui: la red que se le vio repartir}. `antiguas`: (ip, MAC) de los routers de otras redes donde se estuvo.
    Los principales compiten por la MAC: los satelites de una malla la tienen casi igual, y no repartieron nada."""
    salida: dict[int, dict] = {}
    for ip, mac in antiguas:
        red = _red(ip)
        if red is None or any(red.overlaps(p) for p in _PASAJERAS) or any(red.overlaps(a) for a in aqui) or mac in propias:
            continue
        es = _el_mismo(mac, [*equipos, *principales])
        if es is None or es in principales:
            continue
        # Otra casa pudo usar las mismas direcciones: si consta que se vio detras de otro router, no cuenta.
        suyos = [f for f in filas if f["mac"] not in propias and (r := _red(f.get("ip"))) is not None and r == red]
        fila = next((f for f in suyos if f["mac"] == mac), None)
        otros = [f for f in suyos if f["mac"] != mac and anotadas.get(int(f["id"]), mac) == mac]
        visto = max((str(f["last_seen"]) for f in (*otros, *filter(None, [fila])) if f.get("last_seen")), default=None)
        previo = salida.get(es["id"])
        if previo is None or (visto or "") > (previo["last_seen"] or ""):
            salida[es["id"]] = {"network": corta(red), "last_seen": visto, "missing": len(otros)}
    return salida


def _papel(principal: str, puesto: Optional[str], detras: list[dict], repartia: Optional[dict],
           ahora: datetime) -> tuple[str, str]:
    if detras:
        ven = ", ".join(corta(d["cidr"]) for d in detras if not d.get("blind"))
        no = [(corta(d["cidr"]), d["blind"]) for d in detras if d.get("blind")]
        if not no:
            return "watched", (f"También se mira la red que hay detrás de él ({ven})"
                               + (f", {_SOLO_CONOCIDOS}" if any(d.get("partial") for d in detras) else "."))
        if not ven and len(no) == 1:
            return PROPIA, f"Reparte su propia red ({no[0][0]}), pero ahora no se puede mirar: {no[0][1]}."
        cuales = "; ".join(f"{red}: {motivo}" for red, motivo in no)
        if not ven:
            return PROPIA, f"Reparte varias redes, pero ahora no se pueden mirar ({cuales})."
        return PROPIA, (f"También se mira la red que hay detrás de él ({ven}), pero ahora "
                        f"{'otra no se puede' if len(no) == 1 else 'otras no se pueden'} mirar ({cuales}).")
    if puesto == AMPLIA:
        return AMPLIA, "Solo amplía el Wi‑Fi: lo que se conecte a él sale en la lista. Lo dijiste tú."
    if puesto == PROPIA:
        return PROPIA, "Reparte su propia red: lo que se conecte a él no sale en la lista. Lo dijiste tú."
    if repartia:
        dia, n = _dia(repartia["last_seen"], ahora), repartia["missing"]
        texto = (f"{f'El {dia}' if dia else 'La última vez que se vio'} repartía su propia red ({repartia['network']}); no se "
                 "sabe si la sigue repartiendo. Si es así, lo que se conecte a él no sale en la lista.")
        if n:
            texto += (" Un equipo que se vio en ella no ha vuelto a salir." if n == 1 else
                      f" {n} equipos que se vieron en ella no han vuelto a salir.")
        return "was_own", texto
    return "unknown", ("No se sabe si reparte su propia red. Para saberlo, conecta el móvil a su Wi‑Fi y mira qué dirección le "
                       f"da: si es del tipo {principal}, lo suyo sale en la lista; si no, no.")


def _linea(redes: list[str], delante: dict, routers: list[dict], contado: bool = False,
           conocidas: Iterable[str] = (), calladas: Iterable[tuple[str, str]] = ()) -> Optional[str]:
    """La frase que va bajo la lista de equipos. None: no hay nada que advertir. `redes`: las que se pueden mirar.
    `contado`: el de delante es uno de `routers`. `conocidas`: las que se miran por una ruta, donde un equipo nuevo no sale.
    `calladas`: (red, motivo) de las que tienen ruta y ahora no se pueden mirar, si ningun router de la lista lo dice ya."""
    ciegos = [r for r in routers if r["role"] in (CIEGA, PROPIA, "was_own", "unknown")]
    hay, dia = delante["state"] in ("yes", CIEGA) and not contado, delante.get("since")
    seguros = all(r["role"] in (PROPIA, CIEGA) for r in ciegos) and not (hay and (dia or delante.get("maybe")))
    n, conocidas, calladas = len(ciegos), list(conocidas), list(calladas)
    if not redes or not hay and not ciegos and not conocidas and not calladas:
        return None
    solo = "" if not conocidas else (
        f" De la red de otro router ({conocidas[0]})" if len(conocidas) == 1 else
        f" De las redes de otros routers ({', '.join(conocidas[:-1])} y {conocidas[-1]})") + " solo salen los equipos que ya se conocían."
    if calladas:
        solo += (f" La red de otro router ({calladas[0][0]}) ahora no se puede mirar: {calladas[0][1]}." if len(calladas) == 1 else
                 f" Las redes de otros routers ahora no se pueden mirar ({'; '.join(f'{red}: {motivo}' for red, motivo in calladas)}).")
    if hay and dia:
        quien = f"El {dia} había otro router por delante" + (f", y hay {'otro' if n == 1 else n} más en casa" if n else "")
    elif hay:
        quien = "Hay otro router por delante" + (f" y {'uno' if n == 1 else n} más en casa" if n else "")
    else:
        quien = "Hay otro router en casa" if n == 1 else f"Hay otros {n} routers en casa"
    de = (f"la de tu router principal ({redes[0]})" if len(redes) == 1 else
          f"la de los routers a los que está conectada esta PC ({', '.join(redes[:-1])} y {redes[-1]})")
    a_quien = "él" if hay + n == 1 else "ellos"
    if not hay and not ciegos:
        return f"La lista de equipos es {de}.{solo}"
    if all(r["role"] == CIEGA for r in ciegos) and (not hay or delante["state"] == CIEGA):
        return f"La lista de equipos es {de}. {quien}: ahora no se puede mirar lo que se conecte a {a_quien}.{solo}"
    return f"La lista de equipos es {de}. {quien}: lo que se conecte a {a_quien} {'no sale' if seguros else 'puede no salir'}.{solo}"


def describir(*, filas: list[dict], redes: list[dict], salida: Optional[dict] = None,
              antiguas: Iterable[tuple[str, str]] = (), papeles: Optional[dict[str, str]] = None, nadie: bool = False,
              anotadas: Optional[dict[int, str]] = None, propias: Iterable[str] = (), ahora: Optional[datetime] = None) -> dict:
    """`filas`: equipos (id, mac, ip, name, type, brand, brand_only, online, last_seen). `brand_only`: de ese equipo no se
    sabe mas que la marca. `redes`: las de ahora ({cidr, gateway, routed, blind, silent}), primero aquella por la que se sale
    a internet. `silent`: a ciegas solo porque su router callo.
    `anotadas`: la MAC del router con el que se vio cada equipo.
    `papeles`: lo que dijo el dueño, por MAC. `propias`: las MAC de esta PC."""
    ahora, papeles, propias = ahora or datetime.now(timezone.utc), papeles or {}, set(propias)
    en_linea = [ipaddress.ip_address(f["ip"]) for f in filas if f.get("online") and f["mac"] not in propias and _red(f.get("ip"))]

    def a_ciegas(r: dict) -> Optional[str]:
        """`blind` es que no se pueden confirmar bajas: basta con que el router calle un escaneo. Con alguien de esa red en
        linea, lo suyo sale en la lista. El router que lleva a una red con ruta esta en otra: si solo callo el y sigue en
        linea, tambien."""
        red = ipaddress.ip_network(r["cidr"], strict=False)
        lleva = str(r.get("gateway")) if r.get("routed") and r.get("silent") else None
        return str(r["blind"]) if r.get("blind") and not any(ip in red or str(ip) == lleva for ip in en_linea) else None
    redes = [{**r, "blind": a_ciegas(r)} for r in redes]
    fisicas = [r for r in redes if not r.get("routed") and r.get("gateway")]
    aqui = [ipaddress.ip_network(r["cidr"], strict=False) for r in fisicas]
    puertas = [str(r["gateway"]) for r in fisicas]
    # A la red de otro router se llega por una ruta: se sigue a los que ya se conocian y uno nuevo no se descubre, salvo que
    # esta PC este ademas conectada a toda ella.
    conectada = [ipaddress.ip_network(r["cidr"], strict=False) for r in redes if not r.get("routed")]
    for r in redes:
        r["partial"] = bool(r.get("routed")) and not any(ipaddress.ip_network(r["cidr"], strict=False).subnet_of(a) for a in conectada)
    detras: dict[str, list[dict]] = {}
    for r in redes:
        if r.get("routed") and r.get("gateway"):
            detras.setdefault(str(r["gateway"]), []).append(r)

    def donde(ip: object) -> Optional[int]:
        """En cual de las redes de ahora cae esa direccion."""
        try:
            return next((n for n, red in enumerate(aqui) if ipaddress.ip_address(str(ip)) in red), None)
        except ValueError:
            return None

    def de_aqui(f: dict) -> bool:
        visto = parse_iso(f.get("last_seen"))
        return visto is not None and ahora - visto <= RECIENTE and f["mac"] not in propias and donde(f.get("ip")) is not None
    candidatos = [f for f in filas if de_aqui(f)]
    # Tras cambiar de router quedan dos filas con su direccion: el de ahora es el que se vio el ultimo.
    ultimo = {f["ip"]: f for f in sorted(candidatos, key=lambda f: str(f["last_seen"])) if f["ip"] in puertas}
    principales = sorted(ultimo.values(), key=lambda f: puertas.index(f["ip"]))
    # El mismo rango en otra casa: si se vio con otro router y ahora no contesta, no es de esta. Dispositivos dice lo mismo.
    con = {donde(f["ip"]): f["mac"] for f in principales}
    candidatos = [f for f in candidatos if f.get("online") or not (suyo := (anotadas or {}).get(int(f["id"])))
                  or con.get(donde(f["ip"]), suyo) == suyo]
    # Con esta PC en dos redes, uno de sus routers cuelga del otro: lo que sale en la de fuera es su otra cara, no un
    # tercer router. Y el que hay por delante ya se esta mirando.
    sueltos = [f for f in candidatos if f["ip"] not in puertas]
    caras = {f["id"]: suyo for f in sueltos if (suyo := _el_mismo(f["mac"], principales)) is not None
             and donde(suyo["ip"]) != donde(f["ip"])}
    # De que red cuelga el principal: donde este su otra cara.
    otra = next((donde(f["ip"]) for f in sueltos if (caras.get(f["id"]) or {}).get("ip") == puertas[0]), None)
    leida, contada = parse_iso((salida or {}).get("at")), (salida or {}).get("ip")
    ruta_delante = next((r for r in detras.get(puertas[0] if puertas else "", ()) if _dentro(contada, r["cidr"])), None)
    por_ruta, duda, reciente = None, None, leida is not None and ahora - leida <= PASADO
    if otra is None and (salida or {}).get("tipo") == "privada" and reciente:
        # O donde otro router tenga la direccion que conto, si su MAC no lo dice. El rango solo no basta, porque dos routers
        # repiten 192.168.0.x: tampoco vale un movil con esa direccion, la red de uno que cuelga del principal, ni una
        # direccion de hace meses. Por su cara de internet muchos routers no dicen que lo son: ahi vale la marca del principal,
        # si es lo unico que se sabe de el. Una tele de la misma marca no es el router.
        cuelgan = {donde(suyo["ip"]) for f in sueltos if (suyo := caras.get(f["id"])) is not None and donde(f["ip"]) == 0}
        marca = next((f.get("brand") for f in principales if f["ip"] == puertas[0]), None)
        cara = next((f for f in sueltos if f["ip"] == contada and donde(f["ip"]) not in {0, *cuelgan} and (
            familia_de_tipo(f.get("type")) == "red" or marca and f.get("brand") == marca and f.get("brand_only"))), None)
        if cara is not None:
            otra, caras[cara["id"]] = donde(cara["ip"]), cara
        else:
            # Ni que si ni que no: la misma MAC en sus dos caras, una copiada de otro aparato, o una red puesta a mano.
            duda = next((r for r in redes if not r.get("routed") and _dentro(contada, r["cidr"]) and donde(contada) not in {0, *cuelgan}), None)
    # Si el dueño dijo que ese otro no tiene nada mas, que nadie conteste alli es lo normal. Lo que el router conto hace meses
    # vale si la ruta contesta hoy.
    if otra is None and not nadie and ruta_delante and ruta_delante["partial"] and (reciente or not ruta_delante["blind"]):
        por_ruta = ruta_delante
    resto = [f for f in sueltos if f["id"] not in caras]
    # El que se vio repartiendo una red es un router aunque hoy se identifique mal: no depende del tipo.
    repartian = _repartian(resto, principales, antiguas, filas, anotadas or {}, propias, aqui)
    otros = [f for f in resto if f["ip"] in detras or f["id"] in repartian or familia_de_tipo(f.get("type")) == "red"]
    nombres = list(dict.fromkeys(corta(n) for n in aqui))
    ciegas = {n: str(r["blind"]) for n, r in enumerate(fisicas) if n and r.get("blind")}
    se_ven = list(dict.fromkeys(corta(red) for n, red in enumerate(aqui) if n not in ciegas))

    def ficha(f: dict, papel: str, texto: str, puesto: bool = False, se_puede: bool = False, parte: bool = False) -> dict:
        return {"device_id": int(f["id"]), "name": f["name"], "ip": f["ip"], "online": bool(f.get("online")), "role": papel,
                "text": texto, "set_by_user": puesto, "can_set": se_puede,
                "partial": parte}

    def principal(f: dict) -> dict:
        if f["ip"] == puertas[0]:
            return ficha(f, "main", "Es el de tu red: por él sale esta PC a internet.")
        if motivo := ciegas.get(donde(f["ip"])):
            return ficha(f, CIEGA, f"Esta PC también está conectada a él, pero ahora no se puede mirar su red: {motivo}.")
        return ficha(f, "watched", "Esta PC también está conectada a él: lo suyo sale en la lista.")
    lista = [principal(f) for f in principales]
    suyos = []
    for f in otros:
        puesto, sin_ruta = papeles.get(f["mac"]), f["ip"] not in detras
        papel, texto = _papel(nombres[donde(f["ip"])] if len(nombres) == len(aqui) else nombres[0], puesto,
                              detras.get(f["ip"], []), repartian.get(f["id"]), ahora)
        if (motivo := ciegas.get(donde(f["ip"]))) and papel in (AMPLIA, "unknown"):
            suyos.append(ficha(f, CIEGA, f"Está en una red que ahora no se puede mirar: {motivo}."))
            continue
        suyos.append(ficha(f, papel, texto, papel == puesto and sin_ruta, sin_ruta,
                           parte=papel == "watched" and any(r["partial"] for r in detras[f["ip"]])))
    # Primero los que tapan algo: con ocho routers, el que hay que mirar quedaba al final.
    suyos.sort(key=lambda r: (_ORDEN.get(r["role"], len(_ORDEN) - r["partial"]), not r["online"], str(r["name"]).lower()))
    lista += suyos
    nombre = next((str(f["name"]) for f in principales if otra is not None and donde(f["ip"]) == otra), "")
    delante = por_delante(salida, nadie, tambien=nombre if otra is not None or por_ruta else None, por_ruta=bool(por_ruta),
                          ciega=ciegas.get(otra) if otra is not None else (por_ruta or duda or {}).get("blind"),
                          quizas=corta(duda["cidr"]) if duda else None, ahora=ahora)
    rutas = [r for r in redes if r["partial"] and not (r is ruta_delante and delante["state"] == NADIE)]
    conocidas = dict.fromkeys(corta(r["cidr"]) for r in rutas if not r.get("blind"))
    con_fila = {f["ip"] for f in otros}
    calladas = [(corta(r["cidr"]), str(r["blind"])) for r in rutas
                if r.get("blind") and r is not por_ruta and str(r.get("gateway")) not in con_fila and corta(r["cidr"]) not in conocidas]
    linea = _linea(se_ven, delante, lista, contado=bool(nombre), conocidas=conocidas, calladas=calladas)
    falta = delante["state"] == "yes" or conocidas or any(r["role"] in (PROPIA, "was_own", "unknown") for r in lista)
    # Con esta PC ya en dos redes, aconsejar que se conecte a dos no ayuda a saber cual es la del otro.
    como = [c for c in COMO_VERLO if c is not DOS_A_LA_VEZ] if delante["maybe"] else COMO_VERLO
    return {"network": nombres[0] if nombres else None, "upstream": delante, "routers": lista, "line": linea,
            "how": como if linea and falta else []}


class TopologyService:
    """Guarda por donde sale el router y lo que el dueño dijo de cada uno. No toca la lista de equipos."""
    SALIDA, PAPELES = "topology_outside", "topology_roles"

    def __init__(self, settings, *, router_ip: Callable[[], Optional[str]], clave: Callable[[], Optional[str]],
                 direccion: Callable[[str], Optional[str]], now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.settings, self._router_ip, self._clave, self._direccion, self._now = settings, router_ip, clave, direccion, now
        self._candado = threading.Lock()

    def _leer(self, clave: str) -> dict:
        try:
            datos = json.loads(self.settings.get(clave) or "{}")
            return datos if isinstance(datos, dict) else {}
        except (TypeError, ValueError):
            return {}

    def _red_de_ahora(self) -> Optional[str]:
        """"rango@MAC". Sin la MAC no se sabe que router es: 192.168.0.1 lo usa media ciudad."""
        clave = self._clave()
        return clave if clave and "@" in clave else None

    def salida(self) -> Optional[dict]:
        guardada = self._leer(self.SALIDA).get(self._red_de_ahora() or "")
        return guardada if isinstance(guardada, dict) else None

    def anotar(self, externa: Optional[str], red: Optional[str] = None) -> None:
        """Lo que acaba de contar el router. Que calle no borra lo que dijo: sigue, con su hora."""
        tipo, red = tipo_de_ip(externa), red or self._red_de_ahora()
        if tipo is None or red is None:
            return
        with self._candado:
            todas = self._leer(self.SALIDA)
            # La direccion publica de la casa no hace falta para nada: no se guarda.
            todas[red] = {"tipo": tipo, "ip": externa if tipo == "privada" else None, "at": iso(self._now())}
            recientes = sorted(todas.items(), key=lambda kv: str(kv[1].get("at")), reverse=True)[:MAX_REDES]
            self.settings.set(self.SALIDA, json.dumps(dict(recientes)))

    def mirar(self) -> None:
        """La llama el planificador. Una pregunta de solo lectura al router, como mucho cada seis horas."""
        ip, red, ultima = self._router_ip(), self._red_de_ahora(), self.salida()
        leida = parse_iso((ultima or {}).get("at"))
        if not ip or not red or leida is not None and self._now() - leida < CADA:
            return
        externa = self._direccion(ip)
        if self._red_de_ahora() == red:         # si mientras tanto se cambio de red, no es de esta
            self.anotar(externa, red)

    # -- lo que dice el dueño --------------------------------------------------------
    def papeles(self) -> dict[str, str]:
        return {m: p for m, p in self._leer(self.PAPELES).items() if p in PAPELES}

    def nadie_delante(self) -> bool:
        red = self._red_de_ahora()
        return bool(red) and self._leer(self.PAPELES).get(red) == NADIE

    def poner(self, mac: Optional[str], papel: Optional[str]) -> bool:
        """`mac` None: el router que hay por delante de la red de ahora. `papel` None: volver a «no se sabe»."""
        clave = mac or self._red_de_ahora()
        if clave is None or papel is not None and papel not in (PAPELES if mac else {NADIE}):
            return False
        with self._candado:
            todos = self._leer(self.PAPELES)
            todos.pop(clave, None)
            if papel:
                todos[clave] = papel
            self.settings.set(self.PAPELES, json.dumps(todos))
        return True
