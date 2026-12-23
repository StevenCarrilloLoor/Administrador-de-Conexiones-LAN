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
MAX_REDES = 12
# Redes que montan un telefono, Windows o un Wi-Fi Direct al compartir: no son routers de casa.
_PASAJERAS = tuple(map(ipaddress.ip_network, (
    "192.168.43.0/24", "192.168.49.0/24", "192.168.137.0/24", "172.20.10.0/28")))
_CERCA = 8                          # las MAC de un mismo aparato (su red, internet, radios) van seguidas
PROPIA, AMPLIA, NADIE = "own", "extends", "nobody"
PAPELES = {PROPIA, AMPLIA}

COMO_VERLO = [
    {"title": "Que solo amplíe el Wi‑Fi",
     "text": "En la página de ese router, cambia su modo de funcionamiento a «punto de acceso». Desde entonces, lo que se "
             "conecte a él sale en la lista. Antes de cambiarlo, apunta cómo está."},
    {"title": "Conectar esta PC a los dos",
     "text": "A uno por cable y al otro por Wi‑Fi, a la vez. Si cada uno reparte direcciones distintas, salen los equipos de "
             "los dos; si solo se conecta a ese, los de ese."},
    {"title": "Mirarlo en su página", "text": "Casi todos tienen una lista de «clientes» o «dispositivos conectados»."}]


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
    """El equipo de la lista que es ese aparato. Dos igual de cerca: no se sabe cual."""
    cerca = sorted(((d, n) for n, e in enumerate(equipos) if (d := distancia(mac, e["mac"])) is not None))
    if not cerca or len(cerca) > 1 and cerca[1][0] <= cerca[0][0] * 2 + 2:
        return None
    return equipos[cerca[0][1]]


def _red(ip: object) -> Optional[ipaddress.IPv4Network]:
    try:
        return ipaddress.IPv4Network(f"{ip}/24", strict=False)
    except ValueError:
        return None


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


def por_delante(salida: Optional[dict], nadie: bool = False) -> dict:
    """¿Hay otro router entre el principal e internet? `salida`: lo ultimo que conto el principal."""
    tipo, cuando = (salida or {}).get("tipo"), (salida or {}).get("at")
    if tipo == "privada" and nadie:
        estado, titulo, texto = "nobody", "Hay otro router por delante", "Dijiste que no tiene nada más conectado."
    elif tipo == "privada":
        ip = (salida or {}).get("ip")
        estado, titulo = "yes", "Hay otro router por delante"
        texto = ("Tu router principal no sale directo a internet: cuelga de otro"
                 + (f", que le da la dirección {ip}" if ip else "")
                 + ". Lo que esté conectado a ese otro no sale en la lista. Suele ser el aparato que puso el proveedor.")
    elif tipo == "cgnat":
        estado, titulo = "provider", "Sales a internet por la red del proveedor"
        texto = "Te da una dirección compartida con otras casas. Es cosa suya: no es otro router tuyo."
    elif tipo == "publica":
        estado, titulo = "none", "No se ve otro router por delante"
        texto = "Tu router principal sale a internet con dirección propia."
    else:
        estado, titulo = "unknown", "No se sabe si hay otro router por delante"
        texto = "Tu router principal no cuenta por dónde sale a internet (lo diría con UPnP encendido)."
    return {"state": estado, "title": titulo, "text": texto, "checked_at": cuando}


def _repartian(equipos: list[dict], antiguas: Iterable[tuple[str, str]], filas: list[dict], anotadas: dict,
               propias: set[str], aqui: list) -> dict[int, dict]:
    """{equipo de aqui: la red que se le vio repartir}. `antiguas`: (ip, MAC) de los routers de otras redes donde se estuvo."""
    salida: dict[int, dict] = {}
    for ip, mac in antiguas:
        red = _red(ip)
        if red is None or any(red.overlaps(p) for p in _PASAJERAS) or any(red.overlaps(a) for a in aqui) or mac in propias:
            continue
        es = _el_mismo(mac, equipos)
        if es is None:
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
        suyas, motivo = ", ".join(corta(d["cidr"]) for d in detras), next((d["blind"] for d in detras if d.get("blind")), None)
        if motivo:
            return PROPIA, f"Reparte su propia red ({suyas}), pero ahora no se puede mirar: {motivo}."
        return "watched", f"También se mira la red que hay detrás de él ({suyas})."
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


def _linea(red: Optional[str], delante: dict, routers: list[dict]) -> Optional[str]:
    """La frase que va bajo la lista de equipos. None: no hay nada que advertir."""
    ciegos = [r for r in routers if r["role"] in (PROPIA, "was_own", "unknown")]
    hay, seguros = delante["state"] == "yes", all(r["role"] == PROPIA for r in ciegos)
    if red is None or not hay and not ciegos:
        return None
    n = len(ciegos)
    if hay:
        quien = "Hay otro router por delante" + (f" y {'uno' if n == 1 else n} más en casa" if n else "")
    else:
        quien = "Hay otro router en casa" if n == 1 else f"Hay otros {n} routers en casa"
    return (f"La lista de equipos es la de tu router principal ({red}). {quien}: lo que se conecte a "
            f"{'él' if hay + n == 1 else 'ellos'} {'no sale' if seguros else 'puede no salir'}.")


def describir(*, filas: list[dict], redes: list[dict], salida: Optional[dict] = None,
              antiguas: Iterable[tuple[str, str]] = (), papeles: Optional[dict[str, str]] = None, nadie: bool = False,
              anotadas: Optional[dict[int, str]] = None, propias: Iterable[str] = (), ahora: Optional[datetime] = None) -> dict:
    """`filas`: equipos (id, mac, ip, name, type, online, last_seen). `redes`: las de ahora ({cidr, gateway, routed, blind}).
    `papeles`: lo que dijo el dueño, por MAC. `propias`: las MAC de esta PC."""
    ahora, papeles, propias = ahora or datetime.now(timezone.utc), papeles or {}, set(propias)
    fisicas = [r for r in redes if not r.get("routed") and r.get("gateway")]
    aqui = [ipaddress.ip_network(r["cidr"], strict=False) for r in fisicas]
    puertas = {str(r["gateway"]) for r in fisicas}
    detras: dict[str, list[dict]] = {}
    for r in redes:
        if r.get("routed") and r.get("gateway"):
            detras.setdefault(str(r["gateway"]), []).append(r)

    def de_aqui(f: dict) -> bool:
        visto = parse_iso(f.get("last_seen"))
        if visto is None or ahora - visto > RECIENTE or f["mac"] in propias:
            return False
        try:
            return any(ipaddress.ip_address(str(f.get("ip"))) in n for n in aqui)
        except ValueError:
            return False
    candidatos = [f for f in filas if de_aqui(f)]
    principales = [f for f in candidatos if f["ip"] in puertas]
    resto = [f for f in candidatos if f["ip"] not in puertas]
    # El que se vio repartiendo una red es un router aunque hoy se identifique mal: no depende del tipo.
    repartian = _repartian(resto, antiguas, filas, anotadas or {}, propias, aqui)
    otros = [f for f in resto if f["ip"] in detras or f["id"] in repartian or familia_de_tipo(f.get("type")) == "red"]
    red = corta(aqui[0]) if aqui else None
    lista = [{"device_id": int(f["id"]), "name": f["name"], "ip": f["ip"], "online": bool(f.get("online")), "role": "main",
              "text": "Es el de tu red: por él sale esta PC a internet.", "set_by_user": False, "can_set": False}
             for f in principales]
    for f in sorted(otros, key=lambda f: (not f.get("online"), str(f["name"]).lower())):
        puesto = papeles.get(f["mac"])
        papel, texto = _papel(red or "", puesto, detras.get(f["ip"], []), repartian.get(f["id"]), ahora)
        lista.append({"device_id": int(f["id"]), "name": f["name"], "ip": f["ip"], "online": bool(f.get("online")), "role": papel,
                      "text": texto, "set_by_user": papel == puesto and f["ip"] not in detras, "can_set": f["ip"] not in detras})
    delante = por_delante(salida, nadie)
    linea = _linea(red, delante, lista)
    return {"network": red, "upstream": delante, "routers": lista, "line": linea, "how": COMO_VERLO if linea else []}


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
