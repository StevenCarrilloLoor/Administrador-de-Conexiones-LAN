"""Lo que el router cuenta de si mismo por UPnP (IGD), en SOLO LECTURA.

Que puertos tiene abiertos a internet y hacia que equipo, su IP publica, cuanto
lleva conectado y cuanto trafico ha pasado en total. No abre, cierra ni cambia
nada: `ACCIONES` es la lista cerrada de lo que se le puede preguntar.

Todo viaja solo al router: la direccion que anuncia tiene que ser la suya.
"""
from __future__ import annotations

import http.client
import ipaddress
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html import escape
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

from .http_fingerprint import HardDeadline, read_bounded

log = logging.getLogger("lanmanager.upnp")

ACCIONES = frozenset({"GetExternalIPAddress", "GetStatusInfo", "GetGenericPortMappingEntry",
                      "GetCommonLinkProperties", "GetTotalBytesReceived", "GetTotalBytesSent"})
_CONEXION = ("WANIPConnection", "WANPPPConnection")
_COMUN = "WANCommonInterfaceConfig"
MAX_PUERTOS = 128
# Codigos UPnP con los que un router dice "no hay mas entradas" (713/714; algunos
# contestan 402, argumento no valido). Cualquier otro error no es el final.
FIN_DE_LISTA = frozenset({"713", "714", "402"})
REBUSCAR = 600.0           # como mucho una busqueda por la red cada diez minutos
SIN_CONTAR_MAX = 3         # veces seguidas sin dar el consumo para decir que no lo da: un silencio suelto no basta
_LIMITE = 256 * 1024


@dataclass(frozen=True)
class Servicio:
    tipo: str
    control: str


def _pedir(ip: str, metodo: str, url: str, cuerpo: bytes = b"", cabeceras: Optional[dict] = None,
           espera: float = 3.0) -> tuple[int, bytes]:
    """Una peticion HTTP al router y a nadie mas. Lanza OSError/ValueError."""
    destino = urlparse(url)
    if destino.scheme != "http" or destino.hostname != ip or not ipaddress.ip_address(ip).is_private:
        raise ValueError(f"direccion fuera del router: {destino.hostname}")
    conexion = http.client.HTTPConnection(ip, destino.port or 80, timeout=espera)
    limite = time.monotonic() + espera
    try:
        with HardDeadline(conexion, espera):
            conexion.request(metodo, (destino.path or "/") + (f"?{destino.query}" if destino.query else ""),
                             body=cuerpo or None, headers={"Connection": "close",
                                                           "Accept-Encoding": "identity", **(cabeceras or {})})
            respuesta = conexion.getresponse()
            datos = read_bounded(respuesta, _LIMITE, limite)
            return respuesta.status, datos
    finally:
        conexion.close()


def servicios(xml: bytes, base: str) -> dict[str, Servicio]:
    """{nombre corto: Servicio} de la descripcion del router."""
    raiz = ET.fromstring(xml)
    declarada = (raiz.findtext("{*}URLBase") or "").strip() or base
    salida: dict[str, Servicio] = {}
    for nodo in raiz.iterfind(".//{*}service"):
        tipo = (nodo.findtext("{*}serviceType") or "").strip()
        control = (nodo.findtext("{*}controlURL") or "").strip()
        for nombre in (*_CONEXION, _COMUN):
            if f":{nombre}:" in tipo and control:
                salida.setdefault(nombre, Servicio(tipo, urljoin(declarada, control)))
    return salida


def _entero(v: Optional[str]) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def descubrir(router_ip: str) -> list[str]:
    """Direcciones de descripcion que anuncia ese router (pregunta por multicast)."""
    from .identity_service import SSDP_GROUP, _multicast_exchange, parse_ssdp_headers
    peticion = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\n"
                "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:{v}\r\n\r\n")
    urls = []
    for datos, origen in _multicast_exchange([peticion.format(v=v).encode() for v in (1, 2)], SSDP_GROUP, 1.5):
        url = parse_ssdp_headers(datos).get("location")
        if origen[0] == router_ip and url and url not in urls:
            urls.append(url)
    return urls


class RouterUpnp:
    def __init__(self, *, pedir: Callable = _pedir, buscar: Callable[[str], list[str]] = descubrir,
                 mono: Callable[[], float] = time.monotonic):
        self._pedir, self._buscar, self._mono = pedir, buscar, mono
        self._servicios: dict[str, dict[str, Servicio]] = {}
        self._buscado: dict[str, float] = {}       # {ip: cuando se pregunto a la red}
        self._sin_contar: dict[str, int] = {}      # {ip: veces seguidas que se le pidio el consumo y no lo dio}
        self._candado = threading.Lock()

    def _caducar(self, ip: str) -> None:
        """El router dejo de contestar ahi (al reiniciarse puede cambiar de direccion
        interna): la proxima vez se vuelve a buscar."""
        with self._candado:
            if self._mono() - self._buscado.get(ip, float("-inf")) >= REBUSCAR:
                self._servicios.pop(ip, None)

    def _de(self, ip: str, *, renovar: bool = False) -> dict[str, Servicio]:
        with self._candado:
            sabido = self._servicios.get(ip)
            # Una busqueda vacia no vale para siempre: pudo perderse el paquete.
            vieja = self._mono() - self._buscado.get(ip, float("-inf")) >= REBUSCAR
            if not renovar and sabido is not None and (sabido or not vieja):
                return sabido
            self._buscado[ip] = self._mono()
        hallados: dict[str, Servicio] = {}
        for url in self._buscar(ip):
            try:
                estado, xml = self._pedir(ip, "GET", url)
                if estado == 200:
                    hallados = servicios(xml, url)
            except Exception as exc:
                log.debug("Descripcion UPnP del router no disponible: %s", exc)
            if hallados:
                break
        with self._candado:
            self._servicios[ip] = hallados
        return hallados

    def _preguntar(self, ip: str, servicio: Servicio, accion: str, **datos) -> Optional[dict]:
        """La respuesta de una accion de lectura; None si el router no la da."""
        return self._respuesta(ip, servicio, accion, **datos)[0]

    def _respuesta(self, ip: str, servicio: Servicio, accion: str, **datos) -> tuple[Optional[dict], Optional[str]]:
        """(respuesta, None) o (None, codigo de error UPnP). (None, None): no contesto."""
        if accion not in ACCIONES:
            raise ValueError(f"accion no permitida: {accion}")
        campos = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in datos.items())
        cuerpo = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                  's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                  f'<u:{accion} xmlns:u="{escape(servicio.tipo)}">{campos}</u:{accion}></s:Body></s:Envelope>')
        try:
            estado, xml = self._pedir(ip, "POST", servicio.control, cuerpo.encode(), {
                "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{servicio.tipo}#{accion}"'})
            if estado != 200:
                fallo = re.search(rb"<errorCode>\s*(\d+)\s*</", xml)
                return None, fallo.group(1).decode() if fallo else None
            nodo = next((n for n in ET.fromstring(xml).iter() if n.tag.endswith(f"{accion}Response")), None)
            return (None if nodo is None else
                    {h.tag.split("}")[-1]: (h.text or "").strip() for h in nodo}), None
        except (OSError, ValueError, ET.ParseError, http.client.HTTPException) as exc:
            log.debug("El router no contesto a %s: %s", accion, exc)
            return None, None

    def leer(self, ip: str) -> dict:
        """Todo lo que el router cuenta. `available` False = no tiene UPnP o esta apagado."""
        s = self._de(ip, renovar=True)
        conexion = next((s[n] for n in _CONEXION if n in s), None)
        if conexion is None:
            return {"available": False, "router_ip": ip, "mappings": [], "external_ip": None,
                    "uptime_seconds": None, "wan_status": None, "complete": True}
        estado = self._preguntar(ip, conexion, "GetStatusInfo") or {}
        externa = (self._preguntar(ip, conexion, "GetExternalIPAddress") or {}).get("NewExternalIPAddress")
        puertos, completo = [], False
        for i in range(MAX_PUERTOS):
            r, error = self._respuesta(ip, conexion, "GetGenericPortMappingEntry", NewPortMappingIndex=i)
            if r is None:
                # Solo el router puede decir que no hay mas: un silencio no lo dice.
                completo = error in FIN_DE_LISTA
                break
            puertos.append({
                "external_port": _entero(r.get("NewExternalPort")), "protocol": r.get("NewProtocol") or "TCP",
                "internal_ip": r.get("NewInternalClient") or "", "internal_port": _entero(r.get("NewInternalPort")),
                "description": (r.get("NewPortMappingDescription") or "")[:80],
                "enabled": r.get("NewEnabled", "1") != "0", "remote": r.get("NewRemoteHost") or "",
                "lease_seconds": _entero(r.get("NewLeaseDuration"))})
        return {"available": True, "router_ip": ip, "mappings": puertos, "external_ip": externa or None,
                "wan_status": estado.get("NewConnectionStatus"), "complete": completo,
                "uptime_seconds": _entero(estado.get("NewUptime"))}

    def direccion_de_salida(self, ip: str) -> Optional[str]:
        """Solo por donde sale a internet, sin pedirle sus reglas. None = no lo cuenta."""
        s = self._de(ip)
        conexion = next((s[n] for n in _CONEXION if n in s), None)
        if conexion is None:
            return None
        return (self._preguntar(ip, conexion, "GetExternalIPAddress") or {}).get("NewExternalIPAddress") or None

    def da_consumo(self, ip: str) -> Optional[bool]:
        """False: ni lo anuncia, o lo anuncia y no contesta al pedirselo. None = todavia no se sabe."""
        if self._sin_contar.get(ip, 0) >= SIN_CONTAR_MAX:
            return False                  # antes que lo anunciado, que se olvida para volver a buscarlo
        sabido = self._servicios.get(ip)
        return None if sabido is None or _COMUN in sabido else False

    def contadores(self, ip: str) -> Optional[tuple[int, int]]:
        """(bytes recibidos, bytes enviados) de internet desde que arranco el router."""
        comun = self._de(ip).get(_COMUN)
        if comun is None:
            return None
        rx = _entero((self._preguntar(ip, comun, "GetTotalBytesReceived") or {}).get("NewTotalBytesReceived"))
        tx = _entero((self._preguntar(ip, comun, "GetTotalBytesSent") or {}).get("NewTotalBytesSent"))
        if rx is None or tx is None:
            self._sin_contar[ip] = self._sin_contar.get(ip, 0) + 1
            self._caducar(ip)
            return None
        self._sin_contar.pop(ip, None)
        return rx, tx


def clave_de_regla(m: dict) -> str:
    """La misma regla da siempre la misma clave: con ella se acepta en Seguridad y se pregunta si sigue."""
    return f"abierto:{m['protocol']}:{m['external_port']}:{m['internal_ip']}:{m['internal_port']}"


def avance(antes: int, ahora: int, segundos: float) -> Optional[int]:
    """Bytes entre dos lecturas del contador; None si no se puede saber.

    Muchos routers cuentan en 32 bits y dan la vuelta a los 4 GB. Si baja, o dio
    la vuelta o el router se reinicio: solo se acepta la vuelta si el resultado es
    posible (menos de 2,5 Gb/s sostenidos).
    """
    if ahora >= antes:
        return ahora - antes
    vuelta = ahora + 2 ** 32 - antes
    if antes < 2 ** 32 and 0 <= vuelta <= max(segundos, 1.0) * 312_500_000 and antes > 2 ** 31:
        return vuelta
    return None


_DE_CASA = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def tipo_de_ip(ip: Optional[str]) -> Optional[str]:
    """'publica' | 'cgnat' | 'privada' (doble router); None si no se sabe."""
    try:
        d = ipaddress.ip_address(str(ip))
    except ValueError:
        return None
    if d.version == 4 and d in ipaddress.ip_network("100.64.0.0/10"):
        return "cgnat"
    # Las tres redes de casa, dichas una a una: is_private incluye tambien rangos
    # de pruebas y de documentacion, que no son «otro router por delante».
    if d.version == 4 and any(d in red for red in _DE_CASA):
        return "privada"
    if d.is_unspecified or d.is_loopback or d.is_link_local or d.is_multicast:
        return None
    return "publica"
