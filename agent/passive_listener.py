"""Escucha PASIVA de DHCP: lo que cada equipo dice de si mismo al conectarse.

Cada movil o PC que entra en la red pide su IP con un DHCPDISCOVER/REQUEST en
broadcast, y el punto de acceso lo reparte a todas las estaciones: esta PC lo
oye sin enviar nada. Ese paquete trae lo que el barrido ARP no ve:

* opcion 12 (nombre del equipo): el nombre que puso el dueno en Windows y en
  muchos Android de marca; Apple con MAC privada manda uno generico ("iPhone");
* opcion 60 (vendor class): "android-dhcp-15" = Android 15, "MSFT 5.0" =
  Windows, "MSFT 5.0 XBOX" = Xbox, "dhcpcd-..." / "udhcp" = Linux / IoT;
* opcion 55 (lista de parametros pedidos): huella de sistema (debil sola);
* opcion 50 (IP pedida) y 81 (FQDN).

Cero paquetes enviados. Se guarda por MAC como "anclas" (tabla device_anchors,
v7) solo para equipos que ya estan en el inventario: no crea equipos (eso es del
barrido). Nace APAGADO (config `scan.passive_dhcp`): es una funcion nueva que
escucha la red de forma continua. Leccion H1: se descartan los paquetes cuya MAC
de origen es de esta PC.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from .oui import normalize_mac

log = logging.getLogger("lanmanager.passive")

# Tipos de mensaje DHCP que describen al CLIENTE (los del servidor no).
_DHCP_CLIENTE = {1: "discover", 3: "request", 8: "inform"}

# Nombres que no identifican a nadie: Apple con MAC privada, valores de fabrica.
_NOMBRES_GENERICOS = {
    "iphone", "ipad", "macbookpro", "macbookair", "macbook", "imac", "localhost",
    "android", "unknown", "espressif", "esp32", "esp8266",
}

ANCLAS_MAX_POR_EQUIPO = 50
VOLCADO_CADA_S = 10.0


def _texto(valor) -> Optional[str]:
    if valor is None:
        return None
    if isinstance(valor, bytes):
        valor = valor.decode("utf-8", errors="replace")
    texto = str(valor).strip().strip("\x00").strip()
    return texto[:120] or None


def nombre_generico(nombre: Optional[str]) -> bool:
    bajo = (nombre or "").strip().lower()
    return (not bajo or bajo in _NOMBRES_GENERICOS
            or bajo.startswith(("android-", "galaxy-", "localhost")))


def parse_dhcp(pkt) -> Optional[dict]:
    """De un paquete scapy con BOOTP/DHCP, lo que identifica al cliente.

    Devuelve None si no es un mensaje DHCP de cliente o esta mal formado.
    Funcion pura: no toca la red ni la base.
    """
    try:
        from scapy.layers.dhcp import BOOTP, DHCP  # import diferido
    except Exception:                                  # pragma: no cover
        return None
    try:
        if not pkt.haslayer(BOOTP) or not pkt.haslayer(DHCP):
            return None
        bootp = pkt[BOOTP]
        if int(bootp.op) != 1:                          # 1 = peticion de cliente
            return None
        chaddr = bytes(bootp.chaddr or b"")[:6]
        if len(chaddr) != 6:
            return None
        mac = normalize_mac(chaddr.hex())
        opciones: dict = {}
        for item in pkt[DHCP].options:
            if isinstance(item, tuple) and len(item) >= 2:
                opciones[str(item[0])] = item[1] if len(item) == 2 else item[1:]
        tipo = opciones.get("message-type")
        if isinstance(tipo, bytes):
            tipo = tipo.decode("ascii", errors="ignore")
        if isinstance(tipo, str):                       # paquete construido a mano
            tipo = {"discover": 1, "request": 3, "inform": 8}.get(tipo.lower())
        if tipo not in _DHCP_CLIENTE:
            return None
        lista = opciones.get("param_req_list")
        if isinstance(lista, (bytes, bytearray)):
            lista = list(lista)
        fqdn = opciones.get("client_FQDN")
        if isinstance(fqdn, (bytes, bytearray)) and len(fqdn) > 3:
            fqdn = bytes(fqdn)[3:]                      # flags, rcode1, rcode2
        return {
            "mac": mac,
            "message": _DHCP_CLIENTE[tipo],
            "hostname": _texto(opciones.get("hostname")),
            "vendor_class": _texto(opciones.get("vendor_class_id")),
            "param_req_list": (",".join(str(int(x)) for x in lista)
                               if isinstance(lista, (list, tuple)) else None),
            "requested_ip": _texto(opciones.get("requested_addr")),
            "fqdn": _texto(fqdn),
        }
    except Exception:
        log.debug("Paquete DHCP malformado descartado", exc_info=True)
        return None


def anclas_de(dhcp: dict) -> list[tuple[str, str]]:
    """(tipo, valor) que se guardan de un mensaje DHCP. La opcion 61 (client id)
    no se guarda: sigue a la MAC y no sobrevive a su rotacion."""
    out: list[tuple[str, str]] = []
    if dhcp.get("hostname"):
        out.append(("dhcp_hostname", dhcp["hostname"]))
    if dhcp.get("vendor_class"):
        out.append(("dhcp_vendor_class", dhcp["vendor_class"]))
    if dhcp.get("param_req_list"):
        out.append(("dhcp_param_list", dhcp["param_req_list"]))
    if dhcp.get("fqdn"):
        out.append(("dhcp_fqdn", dhcp["fqdn"]))
    return out


def sistema_por_vendor_class(vendor_class: Optional[str]) -> tuple[Optional[str], Optional[str], int]:
    """(sistema, tipo, confianza) a partir de la opcion 60. None si no dice nada.

    "android-dhcp-15" -> ("Android 15", "Movil (Android)", 72): una caja de TV
    Android manda lo mismo, por eso la confianza es moderada.
    """
    vc = (vendor_class or "").strip()
    bajo = vc.lower()
    if not bajo:
        return None, None, 0
    if bajo.startswith("android-dhcp-"):
        version = vc.split("-")[-1]
        return f"Android {version}", "Movil (Android)", 72
    if bajo.startswith("msft 5.0 xbox"):
        return "Xbox", "Consola (Xbox)", 90
    if bajo.startswith("msft"):
        return "Windows", None, 0
    if bajo.startswith("dhcpcd"):
        return "Linux (dhcpcd)", None, 0
    if bajo.startswith("udhcp"):
        return "Linux embebido (udhcp)", None, 0
    return None, None, 0


class PassiveListener:
    """Hilo de captura de DHCP (solo escucha) con anclas en memoria y volcado
    periodico a la base.

    `sniffer_factory(filter, prn, iface)` crea el capturador; por defecto
    `scapy.AsyncSniffer`. Las pruebas inyectan uno falso (sin Npcap).
    """

    FILTRO = "udp and (port 67 or port 68)"

    def __init__(self, *, ifaces_provider: Callable[[], Iterable[str]],
                 own_macs_provider: Callable[[], Iterable[str]],
                 store: Optional[Callable[[dict], int]] = None,
                 sniffer_factory: Optional[Callable] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._ifaces_provider = ifaces_provider
        self._own_macs_provider = own_macs_provider
        self._store = store
        self._sniffer_factory = sniffer_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._anclas: dict[str, dict[tuple[str, str], dict]] = {}
        self._pendiente: dict[str, dict[tuple[str, str], dict]] = {}
        self._sniffers: list = []
        self._stop = threading.Event()
        self._volcador: Optional[threading.Thread] = None
        self.status = {"running": False, "detail": "apagado", "paquetes": 0, "descartados": 0}

    # -- recepcion ---------------------------------------------------------
    def _propias(self) -> set[str]:
        try:
            return {normalize_mac(m) for m in self._own_macs_provider() or ()}
        except Exception:
            return set()

    def handle(self, pkt) -> None:
        """Procesa un paquete (callback del capturador). Nunca lanza."""
        try:
            dhcp = parse_dhcp(pkt)
            if not dhcp:
                return
            origen = None
            try:
                from scapy.layers.l2 import Ether
                if pkt.haslayer(Ether):
                    origen = normalize_mac(pkt[Ether].src)
            except Exception:
                origen = None
            propias = self._propias()
            # Leccion H1: lo que sale de esta PC no es un dato de la red.
            if dhcp["mac"] in propias or (origen and origen in propias):
                self.status["descartados"] += 1
                return
            ahora = self._clock().isoformat()
            with self._lock:
                self.status["paquetes"] += 1
                for kind, value in anclas_de(dhcp):
                    for destino in (self._anclas, self._pendiente):
                        por_mac = destino.setdefault(dhcp["mac"], {})
                        item = por_mac.get((kind, value))
                        if item:
                            item["last_seen"] = ahora
                            item["count"] += 1
                        elif len(por_mac) < ANCLAS_MAX_POR_EQUIPO:
                            por_mac[(kind, value)] = {"first_seen": ahora, "last_seen": ahora,
                                                      "count": 1}
        except Exception:
            log.debug("Fallo procesando un paquete pasivo", exc_info=True)

    # -- lectura -----------------------------------------------------------
    def anchors_by_mac(self) -> dict[str, list[dict]]:
        """{MAC: [{kind, value, first_seen, last_seen, count}]} de lo oido."""
        with self._lock:
            return {mac: [{"kind": k, "value": v, **dict(meta)} for (k, v), meta in items.items()]
                    for mac, items in self._anclas.items()}

    def flush(self) -> int:
        """Vuelca lo pendiente a la base (lotes, nunca por paquete)."""
        with self._lock:
            pendiente, self._pendiente = self._pendiente, {}
        if not pendiente or self._store is None:
            return 0
        lote = {mac: [{"kind": k, "value": v, **dict(meta)} for (k, v), meta in items.items()]
                for mac, items in pendiente.items()}
        try:
            return int(self._store(lote) or 0)
        except Exception:
            log.warning("No se pudieron guardar las anclas pasivas", exc_info=True)
            return 0

    # -- ciclo de vida -----------------------------------------------------
    def start(self) -> bool:
        if self.status["running"]:
            return True
        factory = self._sniffer_factory
        if factory is None:
            try:
                from scapy.all import AsyncSniffer  # import diferido

                def factory(filter, prn, iface):     # noqa: A002 - firma de scapy
                    return AsyncSniffer(filter=filter, prn=prn, iface=iface, store=False)
            except Exception as exc:
                self.status.update(running=False, detail=f"sin captura: {exc}")
                log.info("Escucha pasiva no disponible: %s", exc)
                return False
        self._stop.clear()
        arrancados = 0
        for iface in list(self._ifaces_provider() or ()):
            try:
                sniffer = factory(self.FILTRO, self.handle, iface)
                sniffer.start()
                self._sniffers.append(sniffer)
                arrancados += 1
            except Exception as exc:
                log.info("No se pudo escuchar DHCP en %s: %s", iface, exc)
        if not arrancados:
            self.status.update(running=False, detail="ninguna interfaz disponible")
            return False
        self._volcador = threading.Thread(target=self._bucle_volcado, name="passive-flush",
                                          daemon=True)
        self._volcador.start()
        self.status.update(running=True, detail=f"escuchando en {arrancados} interfaz(es)")
        log.info("Escucha pasiva de DHCP activa en %d interfaz(es)", arrancados)
        return True

    def _bucle_volcado(self) -> None:
        while not self._stop.wait(VOLCADO_CADA_S):
            self.flush()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        for sniffer in self._sniffers:
            try:
                sniffer.stop()
            except Exception:
                pass
        self._sniffers.clear()
        if self._volcador is not None:
            self._volcador.join(timeout)
            self._volcador = None
        self.flush()
        self.status.update(running=False, detail="apagado")
