"""Resolucion de fabricante por el prefijo de la MAC (24, 28 o 36 bits).

Usa los registros oficiales de la IEEE (MA-L, MA-M y MA-S), incluidos en
`data/oui.csv` y consultados 100% sin conexion. El CSV lo genera
`tools/actualizar_fabricantes.py`. No hay mapeos inventados.
"""
from __future__ import annotations

import csv
import re
import sys
import threading
from functools import lru_cache
from pathlib import Path
from typing import Optional

# apppaths es un modulo de nivel raiz; garantizar que la raiz este en sys.path.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import apppaths  # noqa: E402

_OUI_CSV = apppaths.oui_csv_path()

_HEX_RE = re.compile(r"[0-9A-Fa-f]")


def normalize_mac(mac: str) -> str:
    """Normaliza a formato AA:BB:CC:DD:EE:FF en mayusculas."""
    hexchars = "".join(_HEX_RE.findall(mac or "")).upper()
    if len(hexchars) < 12:
        return (mac or "").upper()
    hexchars = hexchars[:12]
    return ":".join(hexchars[i:i + 2] for i in range(0, 12, 2))


def oui_prefix(mac: str) -> str:
    hexchars = "".join(_HEX_RE.findall(mac or "")).upper()
    return hexchars[:6]


def _mac_hex(mac: str) -> str:
    return "".join(_HEX_RE.findall(mac or "")).upper()


# Texto que la IEEE pone en un bloque de 24 bits que luego cede en trozos de 28
# o 36 bits (MA-M / MA-S): por si solo no nombra a ningun fabricante. Si no hay
# un prefijo mas largo que lo concrete, vale como "sin fabricante".
_AUTORIDAD_IEEE = ("ieee registration authority", "ieee registration")


def _es_autoridad(vendor: Optional[str]) -> bool:
    bajo = (vendor or "").strip().lower()
    return any(bajo.startswith(m) for m in _AUTORIDAD_IEEE)


def is_locally_administered(mac: str) -> bool:
    """True si el bit 'localmente administrado' (U/L) esta activo.

    Las MAC aleatorias de privacidad de moviles modernos tienen este bit en 1
    y NO figuran en el registro IEEE, por eso el vendor no resolvera.
    """
    hexchars = "".join(_HEX_RE.findall(mac or "")).upper()
    if len(hexchars) < 2:
        return False
    try:
        first_octet = int(hexchars[0:2], 16)
    except ValueError:
        return False
    return bool(first_octet & 0b00000010)


def contains_word(text: str, token: str) -> bool:
    """True si ``token`` aparece en ``text`` como palabra, no dentro de otra.

    Las marcas se buscaban como subcadena: "intel" casaba con "Intelligent"
    (130 razones sociales del registro IEEE), "zte" con "Aztech", "asus" con
    "Pegasus", "vivo" con "Vivotek" y "ring" con "Engineering". Ambos textos
    deben llegar ya en minusculas.
    """
    start = text.find(token)
    size = len(token)
    while start >= 0:
        end = start + size
        if ((start == 0 or not text[start - 1].isalnum())
                and (end == len(text) or not text[end].isalnum())):
            return True
        start = text.find(token, start + 1)
    return False


def _cargar_manuf() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Prefijos de 28 y 36 bits (MA-M / MA-S) de la base que ya trae scapy, y los
    de 24 (unos 400 mas nuevos que el CSV: Apple, Samsung, Espressif...).

    La IEEE cede muchos bloques en trozos de 28 y 36 bits a sub-fabricantes, y sin
    ellos un equipo sale como "IEEE Registration Authority". `data/oui.csv` trae
    los vigentes; scapy (`scapy.libs.manuf`, que ya viaja en el .exe) añade los
    del registro antiguo (IAB), que la IEEE publica aparte. Devuelve ({7 hex: fabricante}, {9 hex: ...}, {6 hex: ...}).
    """
    mam: dict[str, str] = {}
    mas: dict[str, str] = {}
    mal: dict[str, str] = {}
    try:
        from scapy.libs.manuf import DATA  # import diferido: solo al cargar OUI
    except Exception:
        return mam, mas, mal
    for linea in DATA.splitlines():
        if not linea or linea.startswith("#"):
            continue
        campos = linea.split("\t")
        # Sin mascara son 24 bits; el "/" debe ir en el prefijo, no en el nombre
        # del fabricante (que puede llevar "/").
        if len(campos) < 2:
            continue
        if "/" not in campos[0]:
            clave, vendor = _mac_hex(campos[0]), campos[-1].strip()
            # Con el bit "local" puesto no es un fabricante: seria una MAC aleatoria.
            if len(clave) == 6 and vendor and vendor.casefold() != "private" and not int(clave[:2], 16) & 2:
                mal.setdefault(clave, vendor)
            continue
        prefijo, mascara = campos[0].split("/", 1)
        try:
            bits = int(mascara.strip())
        except ValueError:
            continue
        clave = _mac_hex(prefijo)[: bits // 4]
        # El nombre completo (3er campo) es mas util que el corto (2o campo).
        vendor = (campos[2] if len(campos) >= 3 else campos[1]).strip()
        if not vendor or vendor.casefold() == "private":
            continue                      # el dueño pidio no publicarse: no es un nombre
        if bits == 28 and len(clave) == 7:
            mam.setdefault(clave, vendor)
        elif bits == 36 and len(clave) == 9:
            mas.setdefault(clave, vendor)
    return mam, mas, mal


class OUILookup:
    """Carga perezosa del CSV (24 bits) y de los prefijos largos (28/36 bits)."""

    def __init__(self, csv_path: Path = _OUI_CSV, usar_prefijos_largos: bool = True):
        self.csv_path = csv_path
        self._usar_largos = usar_prefijos_largos
        self._table: dict[str, str] = {}       # 24 bits (MA-L), 6 hex
        self._mam: dict[str, str] = {}          # 28 bits (MA-M), 7 hex
        self._mas: dict[str, str] = {}          # 36 bits (MA-S), 9 hex
        self._mal: dict[str, str] = {}          # 24 bits que el CSV no trae
        self._loaded = False
        self._load_lock = threading.Lock()

    def load(self) -> "OUILookup":
        if self._loaded:
            return self
        # Dos hilos que piden el primer lookup a la vez (escaneo y API) leian
        # el CSV de 55 000 filas dos veces.
        with self._load_lock:
            if self._loaded:
                return self
            table: dict[str, str] = {}
            if self.csv_path.exists():
                with open(self.csv_path, encoding="utf-8", newline="") as fh:
                    reader = csv.reader(fh)
                    next(reader, None)  # cabecera
                    for row in reader:
                        if len(row) >= 2 and row[0]:
                            table[row[0].strip().upper()] = row[1].strip()
            self._table = {k: v for k, v in table.items() if len(k) == 6}
            if self._usar_largos:
                self._mam, self._mas, mal = _cargar_manuf()
                self._mam.update((k, v) for k, v in table.items() if len(k) == 7)
                self._mas.update((k, v) for k, v in table.items() if len(k) == 9)
                # Un CSV propio manda en sus 24 bits: solo se completa el de la app.
                self._mal = mal if self.csv_path == _OUI_CSV else {}
            self._loaded = True
        return self

    @property
    def size(self) -> int:
        """Numero de prefijos que se reconocen, de cualquier largo."""
        return len(self._table) + len(self._mam) + len(self._mas)

    def lookup(self, mac: str) -> Optional[str]:
        if not self._loaded:
            self.load()
        hexa = _mac_hex(mac)
        # Prefijo mas largo primero: 36 -> 28 -> 24 bits. Un fabricante de un
        # sub-bloque concreto manda sobre la etiqueta generica del bloque padre.
        vendor = self._mas.get(hexa[:9]) or self._mam.get(hexa[:7])
        if vendor:
            return vendor
        vendor = self._table.get(hexa[:6]) or self._mal.get(hexa[:6])
        if vendor and not _es_autoridad(vendor):
            return vendor
        if is_locally_administered(mac):
            return "MAC aleatoria / localmente administrada"
        # Un bloque que la IEEE aun no ha cedido a nadie concreto: se devuelve su
        # etiqueta tal cual (es cierta), pero no cuenta como fabricante util.
        return vendor or None


# --------------------------------------------------------------------------- #
# Nombre corto de fabricante (solo para mostrar)
# --------------------------------------------------------------------------- #
# El registro de la IEEE guarda la razon social completa: "HUAWEI TECHNOLOGIES
# CO.,LTD", "Hangzhou Hikvision Digital Technology Co.,Ltd". Puesto en una
# tarjeta o en una columna, eso desplaza al dato util y se corta a la mitad.
# Aqui se reduce a la MARCA, que es lo que el usuario reconoce. El valor completo
# se conserva intacto en la base y se sigue mostrando en el detalle.

# Marcas conocidas: la razon social a menudo empieza por la ciudad ("Hangzhou
# Hikvision"), asi que quedarse con las primeras palabras no basta.
_MARCAS = (
    ("hikvision", "Hikvision"), ("dahua", "Dahua"), ("huawei", "Huawei"),
    ("tp-link", "TP-Link"), ("tplink", "TP-Link"), ("d-link", "D-Link"),
    ("mercusys", "Mercusys"), ("netgear", "NETGEAR"), ("ubiquiti", "Ubiquiti"),
    ("mikrotik", "MikroTik"), ("cisco", "Cisco"), ("aruba", "Aruba"),
    ("zyxel", "Zyxel"), ("technicolor", "Technicolor"), ("arris", "ARRIS"), ("commscope", "CommScope"),
    ("sagemcom", "Sagemcom"), ("askey", "Askey"), ("zte", "ZTE"),
    ("apple", "Apple"), ("samsung", "Samsung"), ("xiaomi", "Xiaomi"),
    ("oneplus", "OnePlus"), ("motorola", "Motorola"), ("google", "Google"),
    ("amazon", "Amazon"), ("sonos", "Sonos"), ("roku", "Roku"),
    ("espressif", "Espressif"), ("tuya", "Tuya"), ("shelly", "Shelly"),
    ("sonoff", "Sonoff"), ("lumi", "Lumi (Aqara)"), ("aqara", "Aqara"),
    ("raspberry", "Raspberry Pi"), ("intel", "Intel"), ("realtek", "Realtek"),
    ("azurewave", "AzureWave"), ("liteon", "Liteon"), ("mediatek", "MediaTek"),
    ("broadcom", "Broadcom"), ("qualcomm", "Qualcomm"), ("asustek", "ASUS"),
    ("asus", "ASUS"), ("gigabyte", "Gigabyte"), ("giga-byte", "Gigabyte"),
    ("micro-star", "MSI"), ("msi", "MSI"), ("dell", "Dell"), ("lenovo", "Lenovo"),
    ("hewlett", "HP"), ("hp inc", "HP"), ("acer", "Acer"), ("toshiba", "Toshiba"),
    ("sony", "Sony"), ("nintendo", "Nintendo"), ("microsoft", "Microsoft"),
    ("lg electronics", "LG"), ("tcl", "TCL"), ("hisense", "Hisense"),
    ("philips", "Philips"), ("bose", "Bose"), ("jbl", "JBL"),
    ("epson", "Epson"), ("brother", "Brother"), ("canon", "Canon"),
    ("xerox", "Xerox"), ("ricoh", "Ricoh"), ("synology", "Synology"),
    ("qnap", "QNAP"), ("western digital", "Western Digital"), ("seagate", "Seagate"),
    ("icomm", "iComm"), ("vivo", "vivo"), ("oppo", "OPPO"), ("honor", "HONOR"),
    ("cudy", "Cudy"), ("wavlink", "Wavlink"), ("totolink", "TOTOLINK"),
    ("ruijie", "Ruijie"), ("h3c", "H3C"), ("gl.inet", "GL.iNet"),
    ("reyee", "Reyee"), ("ezviz", "EZVIZ"), ("imou", "Imou"),
    ("sur-gard", "Sur-Gard"), ("konka", "Konka"), ("gaoshengda", "Gaoshengda"),
    ("phicomm", "Phicomm"), ("lite-on", "Liteon"), ("tenda", "Tenda"),
    ("fiberhome", "FiberHome"), ("reolink", "Reolink"), ("vivotek", "Vivotek"),
    ("uniview", "Uniview"), ("lenovoemc", "Lenovo"),
    ("nokia", "Nokia"), ("ericsson", "Ericsson"), ("juniper", "Juniper"),
    ("vmware", "VMware"), ("virtualbox", "VirtualBox"), ("oracle", "Oracle"),
)

# Ciudades y regiones que encabezan muchas razones sociales del registro IEEE
# ("Shenzhen Cudy Technology", "Hui Zhou Gaoshengda"). La ciudad de la sede no
# identifica al fabricante: se descarta SOLO si va delante y queda algo detras.
_LUGARES = {
    "shenzhen", "shen", "zhen", "hangzhou", "hang", "zhou", "beijing", "shanghai",
    "guangzhou", "guang", "dongguan", "dong", "guan", "ningbo", "chengdu",
    "nanjing", "xiamen", "suzhou", "tianjin", "zhuhai", "fuzhou", "huizhou",
    "hui", "qingdao", "wuhan", "chongqing", "foshan", "zhongshan", "quanzhou",
    "zhejiang", "jiangsu", "guangdong", "fujian", "sichuan", "shandong", "anhui",
    "hunan", "hubei", "henan", "hebei", "taipei", "taiwan", "china", "shenzhentr",
}

# Palabras que no distinguen a nadie: forma juridica y ruido corporativo.
_RUIDO = {
    "co", "co.", "corp", "corp.", "corporation", "inc", "inc.", "incorporated",
    "ltd", "ltd.", "limited", "llc", "gmbh", "s.a.", "sa", "s.l.", "sl", "bv",
    "b.v.", "ab", "oy", "plc", "pte", "pty", "kg", "ag", "srl", "spa",
    "technologies", "technology", "technologie", "tech", "electronics",
    "electronic", "electric", "electrical", "digital", "systems", "system",
    "solutions", "solution", "networks", "network", "communications",
    "communication", "industries", "industrial", "international", "group",
    "holdings", "holding", "company", "cooperation", "enterprise", "enterprises",
    "science", "sciences", "information", "computer", "computers", "device",
    "devices", "innovation", "innovations", "smart", "global", "and", "of", "the",
}


@lru_cache(maxsize=4096)
def brand_of(text: Optional[str]) -> Optional[str]:
    """Marca conocida mencionada como palabra en ``text``; None si no hay.

    A diferencia de short_vendor no recorta ni adivina: solo responde si el
    texto nombra una marca de la lista ("Dahua" -> "Dahua", "Mi router" -> None).
    """
    bajo = str(text or "").lower()
    for token, etiqueta in _MARCAS:
        if token in bajo and contains_word(bajo, token):
            return etiqueta
    return None


@lru_cache(maxsize=4096)
def short_vendor(vendor: Optional[str], max_words: int = 2) -> Optional[str]:
    """Reduce la razon social del fabricante a la marca reconocible.

    "HUAWEI TECHNOLOGIES CO.,LTD"                 -> "Huawei"
    "Hangzhou Hikvision Digital Technology Co."   -> "Hikvision"
    "Shenzhen iComm Semiconductor CO.,LTD"        -> "iComm"

    La marca se busca como PALABRA ("Intelligent" ya no es Intel, ni "Pegasus"
    ASUS). Funcion pura con cache: la lista de dispositivos la llama dos veces
    por equipo en cada refresco y los fabricantes se repiten mucho.

    Es SOLO para mostrar: el valor original se conserva en la base y en el detalle.
    """
    if not vendor:
        return None
    texto = str(vendor).strip()
    if not texto:
        return None
    bajo = texto.lower()
    if bajo.startswith("mac aleatoria"):
        return "MAC aleatoria"
    marca = brand_of(texto)
    if marca:
        return marca
    # Sin marca conocida: quitar el ruido corporativo y quedarse con lo distintivo.
    limpio = re.sub(r"[.,;]+", " ", texto)
    palabras = [p for p in limpio.split() if p.lower().strip(".,") not in _RUIDO]
    # Quitar la ciudad/region de la sede cuando encabeza el nombre, siempre que
    # quede algo detras: "Shenzhen Cudy" -> "Cudy", pero "Shenzhen" a secas se
    # conserva, porque sin ella no quedaria nada que mostrar.
    while len(palabras) > 1 and palabras[0].lower().strip(".,") in _LUGARES:
        palabras = palabras[1:]
    if not palabras:
        palabras = limpio.split()[:1]
    elegidas = palabras[:max(1, max_words)]
    # Las razones sociales suelen venir en mayusculas: se normaliza salvo siglas.
    return " ".join(p if (p.isupper() and len(p) <= 4) else p.capitalize()
                    if p.isupper() else p
                    for p in elegidas) or None


# Instancia compartida (singleton perezoso)
_shared: Optional[OUILookup] = None
_shared_lock = threading.Lock()


def maker_brand(vendor: Optional[str]) -> Optional[str]:
    """La marca, para comparar dos equipos. Una MAC al azar o un prefijo sin dueño publicado no son una marca en comun."""
    corta = short_vendor(vendor)
    return None if corta in (None, "MAC aleatoria", "Private") or _es_autoridad(vendor) else corta


def shared_lookup() -> OUILookup:
    global _shared
    if _shared is None:
        with _shared_lock:
            if _shared is None:
                _shared = OUILookup().load()
    return _shared
