"""Inferencia heuristica del tipo de dispositivo.

IMPORTANTE: es una *suposicion* basada en el fabricante (OUI) y el hostname.
No es un dato autoritativo; la interfaz debe mostrarlo como inferencia. Nunca se
inventa: si no hay señal suficiente, se devuelve None (la UI muestra "Desconocido").
"""
from __future__ import annotations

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
    ("amazon", "IoT / Echo / Fire"),
    ("google", "IoT / Chromecast / Nest"),
    ("nest", "IoT / Nest"),
    ("ring", "Camara / Timbre"),
    ("hikvision", "Camara IP"),
    ("dahua", "Camara IP"),
    ("ezviz", "Camara IP"),
    ("reolink", "Camara IP"),
    ("vivotek", "Camara IP"),
    ("uniview", "Camara IP"),
    ("axis communications", "Camara IP"),
    # Comunicadores IP de paneles de alarma (receptoras Sur-Gard de DSC).
    ("sur-gard", "Seguridad (comunicador de alarma)"),
    ("roku", "TV / Streaming"),
    ("konka", "TV / movil (Konka)"),
    ("hisense", "Hisense (TV/movil)"),
    ("apple", "Apple (iPhone/Mac/iPad)"),
    ("samsung", "Samsung (movil/TV)"),
    ("lg electronics", "LG (TV/electrodomestico)"),
    ("xiaomi", "Xiaomi (movil/IoT)"),
    ("huawei", "Huawei (movil/red)"),
    ("oneplus", "Movil"),
    ("motorola mobility", "Movil"),
    ("sony interactive", "Consola (PlayStation)"),
    ("sony", "Sony (consola/TV)"),
    ("nintendo", "Consola de juegos"),
    # "Microsoft Corporation" (Hyper-V, Surface, Xbox) cae aqui: la entrada
    # especifica de Hyper-V que habia al final nunca se alcanzaba.
    ("microsoft", "PC / Xbox / Surface"),
    ("intel", "PC / laptop (NIC)"),
    ("realtek", "PC / laptop (NIC)"),
    ("dell", "PC / laptop"),
    ("lenovo", "Lenovo (PC/tablet)"),
    ("hewlett packard", "PC / impresora HP"),
    ("hp inc", "PC / impresora HP"),
    ("asustek", "PC / router ASUS"),
    ("giga-byte", "PC (Gigabyte)"),
    ("liteon", "PC / laptop"),
    ("lite-on", "PC / laptop"),
    ("azurewave", "PC / laptop (WiFi)"),
    ("brother", "Impresora"),
    ("canon", "Impresora / Camara"),
    ("epson", "Impresora"),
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
    ("iphone", "Apple (iPhone)"),
    ("ipad", "Apple (iPad)"),
    ("macbook", "Apple (Mac)"),
    ("android", "Movil (Android)"),
    ("galaxy", "Samsung (movil)"),
    ("desktop-", "PC (Windows)"),
    ("laptop-", "PC (Windows)"),
    ("pc-", "PC"),
    ("printer", "Impresora"),
    ("epson", "Impresora"),
    ("chromecast", "TV / Streaming"),
    ("roku", "TV / Streaming"),
    ("tv", "TV / Streaming"),
    ("raspberrypi", "SBC / Raspberry Pi"),
    ("switch", "Consola / Red"),
    ("xbox", "Consola (Xbox)"),
    ("playstation", "Consola (PlayStation)"),
    ("ps5", "Consola (PlayStation)"),
    ("nvr", "Grabador NVR"),
    ("router", "Red (router)"),
    ("gateway", "Red (gateway)"),
    ("esp_", "IoT (ESP)"),
    ("shelly", "IoT (Shelly)"),
    ("tasmota", "IoT (Tasmota)"),
]

# Pistas de hostname demasiado cortas para buscarlas como subcadena: deben
# tocar un borde del nombre o un separador ("SamsungTV", "tv-sala" si;
# "Stv4n" o "kinvra" no).
_SHORT_HOST_TOKENS = {"tv", "nvr"}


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
    host = (hostname or "").lower()
    for needle, label in _HOSTNAME_HINTS:
        if _host_hint(host, needle):
            return label
    vend = (vendor or "").lower()
    for needle, label in _VENDOR_HINTS:
        if needle in vend and contains_word(vend, needle):
            return label
    return None
