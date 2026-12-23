"""Inferencia heuristica del tipo de dispositivo.

IMPORTANTE: es una *suposicion* basada en el fabricante (OUI) y el hostname.
No es un dato autoritativo; la interfaz debe mostrarlo como inferencia. Nunca se
inventa: si no hay señal suficiente, se devuelve None (la UI muestra "Desconocido").
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Optional

from .oui import contains_word

# (subcadena_en_minusculas, etiqueta). Orden: primero lo mas especifico.
# El fabricante se compara como PALABRA (ver oui.contains_word): antes "ring"
# convertia en "Camara / Timbre" a 215 razones sociales del registro IEEE con
# "Engineering", "Monitoring" o "Manufacturing", e "intel" a 130 "Intelligent".
_VENDOR_HINTS: list[tuple[str, str]] = [
    ("raspberry pi", "SBC / Raspberry Pi"),
    ("espressif", "IoT (ESP8266/ESP32)"),
    ("tuya", "IoT (smart home)"),
    ("lumi united", "IoT (Aqara)"),
    ("aqara", "IoT (Aqara)"),
    ("shelly", "IoT (Shelly)"),
    ("itead", "IoT (Sonoff)"),
    ("sonos", "Altavoz / Audio"),
    ("bose", "Altavoz / Audio"),
    ("harman", "Altavoz / Audio (JBL/Harman)"),
    # El fabricante por si solo no dice que es: Amazon vende Echo, Fire TV y
    # tablets; Google vende el Pixel ademas de Chromecast y Nest. La etiqueta
    # nombra la marca y deja ver que es una conjetura (confianza 50).
    ("amazon", "Amazon (Echo/Fire/tablet)"),
    ("google", "Google (móvil/Chromecast/Nest)"),
    ("nest", "IoT / Nest"),
    ("ring", "Camara / Timbre"),
    ("hikvision", "Camara IP"),
    ("dahua", "Camara IP"),
    ("ezviz", "Camara IP"),
    ("imou", "Camara IP"),
    ("reolink", "Camara IP"),
    ("vivotek", "Camara IP"),
    ("uniview", "Camara IP"),
    ("amcrest", "Camara IP"),
    ("foscam", "Camara IP"),
    ("hanwha", "Camara IP"),
    ("wyze", "Camara / IoT"),
    ("eufy", "Camara / IoT (Eufy)"),
    ("arlo", "Camara (Arlo)"),
    ("axis communications", "Camara IP"),
    # Comunicadores IP de paneles de alarma (receptoras Sur-Gard de DSC).
    ("sur-gard", "Seguridad (comunicador de alarma)"),
    ("roku", "TV / Streaming"),
    ("konka", "TV / movil (Konka)"),
    ("hisense", "Hisense (TV/movil)"),
    ("tcl", "TV / movil (TCL)"),
    ("vizio", "TV (Vizio)"),
    ("skyworth", "TV (Skyworth)"),
    ("philips", "TV / IoT (Philips)"),
    ("panasonic", "TV / electrodomestico (Panasonic)"),
    ("sharp", "TV / electrodomestico (Sharp)"),
    ("apple", "Apple (iPhone/Mac/iPad)"),
    ("samsung", "Samsung (movil/TV)"),
    ("lg electronics", "LG (TV/electrodomestico)"),
    ("xiaomi", "Xiaomi (movil/IoT)"),
    ("huawei", "Huawei (movil/red)"),
    ("oneplus", "Movil"),
    ("motorola mobility", "Movil"),
    ("oppo", "Movil (OPPO)"),
    ("realme", "Movil (realme)"),
    ("vivo mobile", "Movil (vivo)"),
    ("guangdong oppo", "Movil (OPPO)"),
    ("nothing technology", "Movil (Nothing)"),
    ("sony interactive", "Consola (PlayStation)"),
    ("sony", "Sony (consola/TV)"),
    ("nintendo", "Consola de juegos"),
    ("valve", "Consola (Steam Deck)"),
    # "Microsoft Corporation" (Hyper-V, Surface, Xbox): la marca no dice cual.
    ("microsoft", "Microsoft (PC/Xbox/Surface)"),
    # Intel y Realtek hacen la TARJETA de red; el equipo puede ser PC, servidor
    # o incluso un TV o NAS que monta ese chip. La etiqueta no afirma "PC".
    ("intel", "Equipo con tarjeta de red Intel"),
    ("realtek", "Equipo con tarjeta de red Realtek"),
    ("dell", "PC / laptop"),
    ("lenovo", "Lenovo (PC/tablet)"),
    ("acer", "PC / laptop (Acer)"),
    ("toshiba", "PC / laptop (Toshiba)"),
    ("micro-star", "PC (MSI)"),
    ("hewlett packard", "PC / impresora HP"),
    ("hp inc", "PC / impresora HP"),
    ("asustek", "PC / router ASUS"),
    ("giga-byte", "PC (Gigabyte)"),
    ("nvidia", "PC / Shield (NVIDIA)"),
    ("liteon", "PC / laptop"),
    ("lite-on", "PC / laptop"),
    ("azurewave", "PC / laptop (WiFi)"),
    ("brother", "Impresora"),
    ("canon", "Impresora / Camara"),
    ("epson", "Impresora"),
    ("ricoh", "Impresora"),
    ("kyocera", "Impresora"),
    ("lexmark", "Impresora"),
    ("xerox", "Impresora"),
    ("synology", "NAS / Servidor"),
    ("qnap", "NAS / Servidor"),
    ("tp-link", "Red (router/AP TP-Link)"),
    ("mercusys", "Red (router/AP Mercusys)"),
    ("cudy", "Red (router/AP Cudy)"),
    ("tenda", "Red (router/AP Tenda)"),
    ("zyxel", "Red (Zyxel)"),
    ("ubiquiti", "Red (Ubiquiti)"),
    ("mikrotik", "Red (MikroTik)"),
    ("cisco", "Red (Cisco)"),
    ("netgear", "Red (Netgear)"),
    ("d-link", "Red (D-Link)"),
    ("zte", "Red / Movil (ZTE)"),
    ("fiberhome", "Router / ONT"),
    ("sagemcom", "Router / Modem"),
    ("askey", "Router / Modem"),
    ("arris", "Router / Modem"),
    ("technicolor", "Router / Modem"),
    # Fabricantes de modulos/chips Wi-Fi: el equipo final puede ser cualquiera
    # (TV, caja Android, IoT); la etiqueta dice solo lo que se sabe.
    ("gaoshengda", "Equipo con modulo Wi-Fi (Gaoshengda)"),
    ("icomm semiconductor", "IoT / TV box (chip Wi-Fi iComm)"),
    ("vmware", "Maquina virtual"),
    ("virtualbox", "Maquina virtual"),
    ("xensource", "Maquina virtual"),
]

_HOSTNAME_HINTS: list[tuple[str, str]] = [
    # ChromeOS primero: "Pixelbook" es un Chromebook, no un movil Pixel.
    ("pixelbook", "Chromebook (ChromeOS)"),
    ("chromebook", "Chromebook (ChromeOS)"),
    ("iphone", "Apple (iPhone)"),
    ("ipad", "Apple (iPad)"),
    ("macbook", "Apple (Mac)"),
    ("mac-mini", "Apple (Mac)"),
    ("macmini", "Apple (Mac)"),
    ("mac-studio", "Apple (Mac)"),
    ("macstudio", "Apple (Mac)"),
    ("imac", "Apple (Mac)"),
    ("android", "Movil (Android)"),
    ("galaxy-book", "PC (Windows)"),     # «Galaxy» tambien son portatiles, tabletas y relojes
    ("galaxy-tab", "Tablet"),
    ("galaxy-watch", "Reloj (Samsung)"),
    ("galaxy", "Samsung (movil)"),
    ("sm-", "Samsung (movil)"),          # modelos Samsung: SM-G991B, SM-A546E
    ("pixel", "Movil (Android)"),
    ("redmi", "Movil (Android)"),
    ("poco", "Movil (Android)"),
    ("realme", "Movil (Android)"),
    ("oppo", "Movil (Android)"),
    ("honor", "Movil (Android)"),
    ("oneplus", "Movil (Android)"),
    ("vivo-", "Movil (Android)"),        # con guion: no confundir con "Vivobook"
    ("moto", "Movil (Android)"),
    ("desktop-", "PC (Windows)"),
    ("laptop-", "PC (Windows)"),
    ("win-", "PC (Windows)"),
    ("pc-", "PC"),
    ("npi", "Impresora"),                # impresoras HP: NPI seguido de 6 hex
    ("printer", "Impresora"),
    ("epson", "Impresora"),
    ("chromecast", "TV / Streaming"),
    ("fire-tv", "TV / Streaming"),
    ("firetv", "TV / Streaming"),
    ("apple-tv", "TV / Streaming (Apple TV)"),
    ("appletv", "TV / Streaming (Apple TV)"),
    ("homepod", "Altavoz / Audio (HomePod)"),
    ("shield", "TV / Streaming (NVIDIA Shield)"),
    ("roku", "TV / Streaming"),
    ("tv", "TV / Streaming"),
    ("raspberrypi", "SBC / Raspberry Pi"),
    ("nintendo", "Consola (Nintendo)"),
    ("switch", "Consola / Red"),
    ("steamdeck", "Consola (Steam Deck)"),
    ("steam-deck", "Consola (Steam Deck)"),
    ("xbox", "Consola (Xbox)"),
    ("playstation", "Consola (PlayStation)"),
    ("ps5", "Consola (PlayStation)"),
    ("ps4", "Consola (PlayStation)"),
    ("ps3", "Consola (PlayStation)"),
    ("nvr", "Grabador NVR"),
    ("synology", "NAS / Servidor"),
    ("diskstation", "NAS / Servidor"),
    ("qnap", "NAS / Servidor"),
    ("truenas", "NAS / Servidor"),
    ("unraid", "NAS / Servidor"),
    ("nas", "NAS / Servidor"),
    ("deco", "Red (mesh TP-Link Deco)"),
    ("eero", "Red (mesh Eero)"),
    ("orbi", "Red (mesh Orbi)"),
    ("router", "Red (router)"),
    ("gateway", "Red (gateway)"),
    ("ubuntu", "PC / servidor (Linux)"),
    ("debian", "PC / servidor (Linux)"),
    ("fedora", "PC / servidor (Linux)"),
    ("linux", "PC / servidor (Linux)"),
    ("esp_", "IoT (ESP)"),
    ("shelly", "IoT (Shelly)"),
    ("tasmota", "IoT (Tasmota)"),
]

# Pistas de hostname demasiado cortas para buscarlas como subcadena: deben
# tocar un borde del nombre o un separador ("SamsungTV", "tv-sala" si;
# "Stv4n" o "kinvra" no). "nas" evita "Panasonic"; "imac" evita "primacy";
# "ps3"/"ps4" evitan "oops4u"; "moto" cubre "Motorola".
_SHORT_HOST_TOKENS = {"tv", "nvr", "nas", "imac", "ps3", "ps4", "ps5", "moto"}


def _host_hint(host: str, needle: str) -> bool:
    if needle not in _SHORT_HOST_TOKENS:
        return needle in host
    start = host.find(needle)
    while start >= 0:
        end = start + len(needle)
        before = start == 0 or not host[start - 1].isalpha()
        after = end == len(host) or not host[end].isalpha()
        if before or after:
            return True
        start = host.find(needle, start + 1)
    return False


@lru_cache(maxsize=4096)
def infer_device_type(
    vendor: Optional[str],
    hostname: Optional[str] = None,
    is_gateway: bool = False,
) -> Optional[str]:
    if is_gateway:
        return "Router / Gateway"
    host = (hostname or "").lower().replace("galaxy ", "galaxy-")
    for needle, label in _HOSTNAME_HINTS:
        if _host_hint(host, needle):
            return label
    vend = (vendor or "").lower()
    for needle, label in _VENDOR_HINTS:
        if needle in vend and contains_word(vend, needle):
            return label
    return None


# Familias de tipo, para saber si dos etiquetas pueden ser el mismo aparato. Una
# que cae en varias ("Apple (iPhone/Mac/iPad)") no dice familia.
_FAMILIAS = (
    ("video", ("camara", "nvr", "dvr", "xvr", "videoportero", "onvif",
               "timbre", "grabador")),
    ("movil", ("movil", "iphone", "ipad", "telefono", "android", "smartphone",
               "tablet")),
    ("computadora", ("pc", "mac", "computadora", "windows", "laptop",
                     "portatil", "servidor", "nas")),
    ("red", ("router", "gateway", "modem", "ont", "repetidor", "mesh")),
    ("tv", ("tv", "streaming", "chromecast")),
    ("impresora", ("impresora", "escaner")),
    ("consola", ("consola", "playstation", "xbox")),
)
# "Red (Cisco)", "Red / Movil (ZTE)", "Consola / Red". Como palabra suelta no
# vale: "Equipo con tarjeta de red Intel" es casi siempre un PC.
_ES_RED = re.compile(r"(?:^|/ )red\b")


@lru_cache(maxsize=1024)
def familia_de_tipo(etiqueta: object) -> Optional[str]:
    """«red», «computadora», «movil»… o None si no se sabe o puede ser varias."""
    texto = unicodedata.normalize("NFKD", str(etiqueta or "")).encode("ascii", "ignore").decode().lower()
    halladas = {nombre for nombre, palabras in _FAMILIAS
                if any(contains_word(texto, palabra) for palabra in palabras)}
    if _ES_RED.search(texto):
        halladas.add("red")
    return halladas.pop() if len(halladas) == 1 else None
