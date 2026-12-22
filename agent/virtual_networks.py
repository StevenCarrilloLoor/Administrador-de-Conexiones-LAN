"""Redes virtuales de esta PC: Tailscale, ZeroTier, Radmin VPN y Hamachi.

Mucha gente juega "en LAN" con amigos a traves de una red virtual. El escaner solo
barre las redes fisicas: una /8 o una /16 virtual no se puede barrer, y sus
equipos no son de la casa. Aqui se ensena lo que se sabe de esas redes:

* Tailscale: su propia lista de equipos (`tailscale status --json`), con nombre,
  sistema, si esta en linea y si la conexion es directa o por rele.
* ZeroTier, Radmin VPN y Hamachi (redes de nivel 2): la tabla de vecinos de
  Windows de ese adaptador, es decir, los equipos con los que esta PC hablo hace
  poco. "Reachable" es activo ahora; el resto, visto antes sin confirmar. La
  puerta virtual de la red (su gateway) no es un equipo y no se lista.

Leer no envia nada a la red. "Comprobar ahora" (`check=True`) pregunta con
SendARP SOLO a los equipos ya conocidos de esas redes, uno a uno y con plazo;
nunca se barre el rango entero. Nada de esto se guarda en la base ni genera
alertas.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("lanmanager.virtual")

# Clase de red virtual por la descripcion del adaptador.
_TIPOS = (
    ("zerotier", "ZeroTier"),
    ("radmin", "Radmin VPN"),
    ("hamachi", "Hamachi"),
)
# Nodos de servicio de cada red que no son equipos de nadie: la puerta virtual
# de Radmin (26.0.0.1, la anuncia como gateway) y la de Hamachi (25.0.0.1, MAC
# 7a:79:19:00:00:01 en la PC del usuario; Hamachi no la anuncia como gateway,
# asi que se excluye por su direccion: supuesto, no lo documenta el fabricante).
_NODOS_DE_SERVICIO = {"radmin": {"26.0.0.1"}, "hamachi": {"25.0.0.1"}}
TAILSCALE_EXE = r"C:\Program Files\Tailscale\tailscale.exe"
CACHE_SECONDS = 15.0
CHECK_BUDGET = 6.0
# Lo que espera una peticion que se une a una lectura ya en marcha.
JOIN_TIMEOUT = 60.0
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_NEIGHBOR_RE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+"
    r"([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\S+)\s*$")


def tipo_de(descripcion: Optional[str]) -> Optional[tuple[str, str]]:
    """("zerotier", "ZeroTier")... para las redes de pares que se muestran."""
    texto = (descripcion or "").lower()
    return next(((clave, nombre) for clave, nombre in _TIPOS if clave in texto), None)


def parse_neighbors(salida: str, red: str, *, excluir: set[str]) -> list[dict]:
    """Vecinos con MAC de `netsh ... show neighbors` dentro de `red`.

    Se quedan los utiles para saber quien hay: Reachable (activo ahora) y los
    vistos antes (Stale, Delay, Probe). No cuentan Unreachable, Incomplete ni
    Permanent (entradas fijas), ni multidifusion o difusion, ni las direcciones
    de `excluir` (la propia PC y la puerta virtual).
    """
    from .oui import normalize_mac
    try:
        network = ipaddress.ip_network(red, strict=False)
    except ValueError:
        return []
    filas: dict[str, dict] = {}
    for linea in salida.splitlines():
        m = _NEIGHBOR_RE.match(linea)
        if not m:
            continue
        estado = m.group(3).lower()
        if estado not in {"reachable", "stale", "delay", "probe"}:
            continue
        try:
            ip = ipaddress.ip_address(m.group(1))
        except ValueError:
            continue
        mac = normalize_mac(m.group(2))
        if (ip not in network or ip in (network.network_address, network.broadcast_address)
                or str(ip) in excluir or not mac or int(mac.split(":", 1)[0], 16) & 1):
            continue
        filas[str(ip)] = {"ip": str(ip), "mac": mac,
                          "online": True if estado == "reachable" else None,
                          "state": "activo ahora" if estado == "reachable" else "visto antes"}
    return sorted(filas.values(), key=lambda f: tuple(int(x) for x in f["ip"].split(".")))


def parse_tailscale(texto: str) -> dict:
    """Resumen de `tailscale status --json`: estado y equipos."""
    try:
        datos = json.loads(texto)
    except (TypeError, ValueError):
        datos = None
    if not isinstance(datos, dict):
        return {"state": "desconocido", "self": None, "peers": []}
    estado = str(datos.get("BackendState") or "desconocido")
    yo = datos.get("Self") or {}
    pares = []
    for p in (datos.get("Peer") or {}).values():
        ips = [ip for ip in (p.get("TailscaleIPs") or []) if ":" not in str(ip)]
        en_linea = bool(p.get("Online"))
        # Solo con trafico reciente (Active) se sabe por donde va la conexion:
        # directa si hay CurAddr, por rele si no. Un equipo en linea sin trafico
        # trae Relay (su region DERP de origen) y CurAddr vacio, y eso no
        # significa que la conexion vaya por rele.
        activo = en_linea and bool(p.get("Active"))
        directa = bool(p.get("CurAddr"))
        visto = p.get("LastSeen")
        if not visto or str(visto).startswith("0001-01-01"):
            visto = None                      # valor cero de Go: no se sabe
        pares.append({
            "name": p.get("HostName") or (p.get("DNSName") or "").split(".", 1)[0] or None,
            "ip": ips[0] if ips else None,
            "os": p.get("OS") or None,
            "online": en_linea,
            "active": activo,
            "state": ("en línea" if activo else "en línea, sin tráfico ahora") if en_linea
                     else "desconectado",
            "last_seen": None if en_linea else visto,
            "direct": directa if activo else None,
            "relay": (p.get("Relay") or None) if activo and not directa else None,
        })
    pares.sort(key=lambda f: (not f["online"], (f["name"] or "").lower()))
    yo_ips = [ip for ip in (yo.get("TailscaleIPs") or []) if ":" not in str(ip)]
    return {"state": estado,
            "self": {"name": yo.get("HostName"), "ip": yo_ips[0] if yo_ips else None} if yo else None,
            "peers": pares}


_TAILSCALE_ESTADOS = {
    "Running": "Conectada",
    "Stopped": "Detenida: Tailscale está desconectado en esta PC",
    "NeedsLogin": "Sin iniciar sesión en Tailscale",
    "NeedsMachineAuth": "Esta PC espera la aprobación del administrador de la red",
    "Starting": "Conectando…",
    "NoState": "Tailscale no está conectado ahora mismo",
}


class VirtualNetworks:
    """Estado de las redes virtuales, con una cache corta (leer no es gratis)."""

    def __init__(self, *, tailscale_exe: Optional[str] = None,
                 subnets_provider=None, ifindex_provider=None, neighbors_runner=None,
                 tailscale_runner=None, sendarp=None, on_check=None):
        self._lock = threading.Lock()
        self._cache: Optional[dict] = None
        self._cache_at = 0.0
        # Lectura en curso de cada clase (False = leer, True = comprobar): las
        # peticiones que llegan mientras tanto esperan esa misma, no lanzan otra.
        self._en_curso: dict[bool, threading.Event] = {}
        # Resultado (o error) de la ultima lectura de cada clase, para quien la
        # esperaba: si fallo, recibe el error y no "no hay redes".
        self._ultimo: dict[bool, dict] = {}
        self._on_check = on_check
        self._tailscale_exe = tailscale_exe
        self._subnets = subnets_provider or _subredes_virtuales
        self._ifindex = ifindex_provider or _indices_por_ip
        self._neighbors = neighbors_runner or _netsh_neighbors
        self._tailscale = tailscale_runner or self._tailscale_status
        self._sendarp = sendarp

    def status(self, *, force: bool = False, check: bool = False) -> dict:
        """Estado de las redes virtuales.

        El candado solo protege la cache y el reparto: la lectura y la
        comprobacion (segundos) van fuera. Mientras se comprueba, una lectura
        normal recibe la ultima conocida al momento; varias comprobaciones a la
        vez se unen a la que ya esta en marcha.
        """
        with self._lock:
            fresca = (self._cache is not None
                      and time.monotonic() - self._cache_at < CACHE_SECONDS)
            if not force and not check and (fresca or (self._cache is not None
                                                       and self._en_curso)):
                return self._cache
            evento = self._en_curso.get(check)
            propio = evento is None
            if propio:
                evento = self._en_curso[check] = threading.Event()
        if not propio:
            if not evento.wait(timeout=JOIN_TIMEOUT):
                return self._vacio(error="La lectura de las redes virtuales tardó demasiado; "
                                         "vuelve a intentarlo.")
            with self._lock:
                return self._ultimo.get(check) or self._cache or self._vacio()
        try:
            try:
                resultado = self._build(check=check)
            except Exception as exc:
                log.warning("No se pudo leer el estado de las redes virtuales", exc_info=True)
                resultado = self._vacio(
                    error=f"No se pudo leer el estado de las redes virtuales: {exc}")
                with self._lock:
                    self._ultimo[check] = resultado
                return resultado
            with self._lock:
                self._cache, self._cache_at = resultado, time.monotonic()
                self._ultimo[check] = resultado
            return resultado
        finally:
            with self._lock:
                self._en_curso.pop(check, None)
            evento.set()

    @staticmethod
    def _vacio(error: Optional[str] = None) -> dict:
        datos = {"networks": [], "generated_at": datetime.now(timezone.utc).isoformat(),
                 "checked": False}
        if error:
            datos["error"] = error
        return datos

    # -- construccion ---------------------------------------------------------
    def _build(self, *, check: bool) -> dict:
        redes: list[dict] = []
        error = None
        try:
            subredes = list(self._subnets())
        except Exception as exc:
            log.warning("No se pudieron enumerar los adaptadores virtuales", exc_info=True)
            subredes = []
            # Sin adaptadores no se sabe si hay redes: se dice, no se calla.
            error = f"No se pudieron leer los adaptadores de red de esta PC: {exc}"
        try:
            indices = self._ifindex()
        except Exception:
            indices = {}
        for sub in subredes:
            tipo = tipo_de(getattr(sub, "description", ""))
            if not tipo:
                continue
            excluir = ({str(sub.local_ip)} | ({str(sub.gateway)} if sub.gateway else set())
                       | _NODOS_DE_SERVICIO.get(tipo[0], set()))
            red = {"kind": tipo[0], "name": tipo[1], "adapter": sub.description,
                   "local_ip": sub.local_ip, "cidr": sub.cidr, "source": "vecinos",
                   "state": "Conectada", "peers": [], "checked": False}
            indice = indices.get(str(sub.local_ip))
            if indice is None:
                red["note"] = "No se pudo leer la tabla de vecinos de este adaptador."
            else:
                try:
                    red["peers"] = parse_neighbors(self._neighbors(indice), sub.cidr,
                                                   excluir=excluir)
                except Exception:
                    log.warning("No se pudo leer la tabla de vecinos de %s", sub.description,
                                exc_info=True)
                    red["note"] = "No se pudo leer la tabla de vecinos de este adaptador."
            redes.append(red)
        if check:
            self._comprobar([r for r in redes if r["peers"]])
        for red in redes:
            red["note"] = red.get("note") or _nota_vecinos(red)
        ts = self._tailscale_red()
        if ts is not None:
            redes.insert(0, ts)
        datos = {"networks": redes, "generated_at": datetime.now(timezone.utc).isoformat(),
                 "checked": check}
        if error:
            datos["error"] = error
        return datos

    def _comprobar(self, redes: list[dict]) -> None:
        """Pregunta con SendARP solo a los equipos ya conocidos de esas redes.

        Todas las redes a la vez y con UN plazo total (antes eran 6 s por red,
        una tras otra). Como mucho 64 equipos por red.
        """
        from . import discovery
        preguntar = self._sendarp or discovery._sendarp
        pares = [p for red in redes for p in red["peers"][:64]]
        if not pares:
            self._anotar_comprobacion(0)
            return
        # Hilos propios daemon (no un ThreadPoolExecutor, cuyos hilos espera el
        # interprete al salir): una IP que no contesta tiene ocupado el suyo unos
        # 3 s mas alla del plazo, y ni el ciclo ni el cierre de la app lo esperan.
        # Lo que contesta despues del corte no se escribe en nada ya devuelto.
        cola: "queue.Queue[dict]" = queue.Queue()
        for p in pares:
            cola.put(p)
        cerrojo = threading.Lock()
        corte = threading.Event()
        resultado: dict[int, tuple] = {}

        def trabajador() -> None:
            while not corte.is_set():
                try:
                    p = cola.get_nowait()
                except queue.Empty:
                    return
                with cerrojo:
                    if corte.is_set():
                        return
                    resultado[id(p)] = ("en curso",)
                try:
                    r = ("hecho", preguntar(p["ip"]))
                except Exception:
                    r = ("fallo",)
                with cerrojo:
                    # Tras el corte ya no cuenta: se trabaja con la foto de abajo.
                    resultado[id(p)] = r

        hilos: list[threading.Thread] = []
        limite = time.monotonic() + CHECK_BUDGET
        try:
            for _ in range(min(32, len(pares))):
                hilo = threading.Thread(target=trabajador, name="lanmanager-virtual", daemon=True)
                hilo.start()
                hilos.append(hilo)
            for hilo in hilos:
                while hilo.is_alive() and not discovery._PARAR.is_set():
                    restante = limite - time.monotonic()
                    if restante <= 0:
                        break
                    hilo.join(min(0.2, restante))
                if discovery._PARAR.is_set() or time.monotonic() >= limite:
                    break
        finally:
            with cerrojo:
                corte.set()
                foto = dict(resultado)
        # Cuentan como preguntados los que contestaron (si o no) y los que seguian
        # esperando respuesta; no aquellos a los que no se llego ni aquellos cuya
        # pregunta fallo.
        preguntados: set[int] = set()
        for p in pares:
            estado = foto.get(id(p))
            p["online"] = None
            if estado is None:
                p["state"] = "sin comprobar: no dio tiempo"
            elif estado[0] == "fallo":
                # No se llego a preguntar: no es lo mismo que "no contesta".
                p["state"] = "no se pudo comprobar"
            elif estado[0] == "en curso":
                preguntados.add(id(p))
                p["state"] = "sin respuesta a tiempo"
            else:
                preguntados.add(id(p))
                p["online"] = bool(estado[1])
                p["state"] = "en línea" if estado[1] else "no contesta"
        for red in redes:
            red["checked"] = True
            red["checked_count"] = sum(1 for p in red["peers"] if id(p) in preguntados)
        self._anotar_comprobacion(len(preguntados))

    def _anotar_comprobacion(self, preguntados: int) -> None:
        if self._on_check is None:
            return
        try:
            self._on_check(preguntados)
        except Exception:
            log.debug("No se pudo anotar la comprobacion", exc_info=True)

    def _tailscale_red(self) -> Optional[dict]:
        try:
            texto = self._tailscale()
        except Exception as exc:
            # Instalado pero sin respuesta (se colgo o no arranca): se dice, en
            # vez de esconderlo como si no estuviera instalado.
            log.warning("No se pudo leer el estado de Tailscale: %s", exc)
            return {"kind": "tailscale", "name": "Tailscale", "adapter": "Tailscale",
                    "local_ip": None, "cidr": "100.64.0.0/10", "source": "tailscale",
                    "state": "No se pudo leer el estado de Tailscale", "backend": None,
                    "connected": None,
                    "peers": [], "checked": False,
                    "note": ("Tailscale está instalado pero no contestó a tiempo; vuelve a "
                             "intentarlo en un momento.")}
        if texto is None:
            return None             # Tailscale no esta instalado
        datos = parse_tailscale(texto)
        conectada = datos["state"] == "Running"
        # `backend` es el BackendState de Tailscale tal cual (Running, Stopped,
        # NeedsLogin...): el panel elige con él qué aconsejar; `state`, la frase.
        red = {"kind": "tailscale", "name": "Tailscale", "adapter": "Tailscale",
               "local_ip": (datos["self"] or {}).get("ip"), "cidr": "100.64.0.0/10",
               "source": "tailscale", "state": _TAILSCALE_ESTADOS.get(datos["state"],
                                                                      datos["state"]),
               "backend": datos["state"],
               "connected": conectada, "peers": datos["peers"] if conectada else [],
               "checked": False}
        if not conectada:
            red["note"] = ("Mientras Tailscale no esté conectado en esta PC no se puede saber "
                           "quién está en línea.")
        elif not red["peers"]:
            red["note"] = "No hay otros equipos en esta red de Tailscale."
        return red

    def _tailscale_status(self) -> Optional[str]:
        exe = self._tailscale_exe or shutil.which("tailscale") or (
            TAILSCALE_EXE if os.path.exists(TAILSCALE_EXE) else None)
        if not exe:
            return None
        resultado = subprocess.run([exe, "status", "--json"], capture_output=True, text=True,
                                   errors="replace", timeout=4, check=False,
                                   creationflags=_CREATE_NO_WINDOW)
        return resultado.stdout or "{}"


def _nota_vecinos(red: dict) -> str:
    if not red["peers"]:
        return ("Esta PC no ha hablado todavía con ningún otro equipo de esta red. Cuando "
                "juguéis o compartáis algo, aparecerá aquí.")
    return ("Equipos con los que esta PC habló hace poco. «Comprobar ahora» les pregunta "
            "uno a uno si siguen conectados.")


def _subredes_virtuales():
    from .interfaces import is_virtual_description, list_active_subnets
    return [s for s in list_active_subnets(max_prefixlen_hosts=2 ** 32, include_virtual=True)
            if is_virtual_description(getattr(s, "description", ""))]


def _indices_por_ip() -> dict[str, int]:
    """IP local -> indice de interfaz de Windows (el que espera netsh)."""
    if sys.platform != "win32":
        return {}
    from scapy.arch.windows import get_windows_if_list
    indices: dict[str, int] = {}
    for item in get_windows_if_list():
        for ip in item.get("ips") or []:
            if ":" not in str(ip) and item.get("index") is not None:
                indices.setdefault(str(ip), int(item["index"]))
    return indices


def _netsh_neighbors(indice: int) -> str:
    resultado = subprocess.run(
        ["netsh", "interface", "ipv4", "show", "neighbors", f"interface={int(indice)}"],
        capture_output=True, text=True, errors="replace", timeout=5, check=False,
        creationflags=_CREATE_NO_WINDOW)
    return resultado.stdout or ""
