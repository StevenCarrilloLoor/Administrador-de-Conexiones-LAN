"""Huellas HTTP/TLS locales, acotadas y sin autenticacion.

El modulo no sigue redirecciones, no ejecuta JavaScript, no envia cookies y no
conserva cuerpos de paginas. Solo devuelve metadatos sanitizados y conclusiones
conservadoras cuando una firma es suficientemente especifica.
"""
from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, Optional

log = logging.getLogger("lanmanager.http_fingerprint")

WEB_PORTS = (80, 443, 8080, 8443, 5000, 5001, 8008)
HTTPS_PORTS = {443, 8443, 5001}
MAX_BODY = 32 * 1024
MAX_ENDPOINTS = 2
# La entrada de los routers con LuCI (Cudy, OpenWrt). Constante: a donde mande el
# aparato no se le sigue. El modelo va al pie, y por eso se lee el doble.
RUTA_LUCI = "/cgi-bin/luci/"
MAX_LUCI = 64 * 1024
# Tiempo TOTAL maximo de un intercambio HTTP (conexion + cabeceras + cuerpo).
# El `timeout` de http.client es por operacion: un equipo que gotea un byte
# cada 0,8 s mantenia viva la lectura indefinidamente.
TOTAL_TIMEOUT = 2.5


class HardDeadline:
    """Corta la conexion si el intercambio completo supera ``seconds``.

    ``shutdown`` desbloquea al instante un ``recv`` en curso (tambien en
    Windows), aunque http.client tenga abierto un ``makefile`` sobre el socket.
    Se usa como context manager alrededor de request/getresponse/read.
    """

    def __init__(self, connection: object, seconds: float):
        self._connection = connection
        self.fired = False
        self._timer = threading.Timer(max(0.05, float(seconds)), self._abort)
        self._timer.daemon = True

    def _abort(self) -> None:
        self.fired = True
        sock = getattr(self._connection, "sock", None)
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass

    def __enter__(self) -> "HardDeadline":
        self._timer.start()
        return self

    def __exit__(self, *exc) -> bool:
        self._timer.cancel()
        return False


def read_bounded(response: object, limit: int, deadline: float) -> bytes:
    """Lee como maximo ``limit + 1`` bytes y deja de leer al llegar a ``deadline``.

    Devolver un byte de mas permite al llamador distinguir "cabia justo" de
    "estaba truncado"; si se agota el tiempo devuelve lo leido hasta entonces
    (el llamador lo detecta comparando con su propio plazo). Usa ``read1``
    cuando existe: ``read(n)`` de un BufferedReader espera a juntar n bytes y
    anulaba el limite de tiempo.
    """
    reader = getattr(response, "read1", None) or response.read
    chunks: list[bytes] = []
    size = 0
    while size <= limit:
        if time.monotonic() >= deadline:
            break
        chunk = reader(min(16 * 1024, limit + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)

_GENERIC_TITLES = {
    "", "login", "log in", "sign in", "web service", "webserver",
    "opening...", "index", "home", "welcome",
}
_GENERIC_SERVERS = {
    "", "nginx", "apache", "webs", "webserver", "goahead-webs",
}


def _clean(value: object, limit: int = 200) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(
        html.unescape(str(value)).replace("\x00", " ").split()
    ).strip(" .-")
    return text[:limit] or None


def eligible_private_ip(value: str) -> bool:
    """Acepta un host IPv4 privado normal; rechaza destinos especiales."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        ip.version == 4 and ip.is_private and not (
            ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_unspecified or ip.is_reserved
        )
    )


def parse_http_metadata(body: bytes, headers: dict[str, str],
                        status: int = 0) -> dict:
    """Extrae solo titulo, generator y banners seguros de una respuesta."""
    content_type = _clean(headers.get("content-type"), 120)
    charset = "utf-8"
    match = re.search(r"charset\s*=\s*([A-Za-z0-9._-]+)", content_type or "", re.I)
    if match:
        charset = match.group(1)
    try:
        text = body.decode(charset, "replace")
    except LookupError:
        text = body.decode("utf-8", "replace")

    title_match = re.search(r"<title\b[^>]*>(.*?)</title\s*>", text, re.I | re.S)
    generator_match = re.search(
        r"<meta\b(?=[^>]*\bname\s*=\s*['\"]?generator['\"]?)"
        r"(?=[^>]*\bcontent\s*=\s*(['\"])(.*?)\1)[^>]*>",
        text, re.I | re.S,
    )
    if generator_match is None:
        generator_match = re.search(
            r"<meta\b(?=[^>]*\bcontent\s*=\s*(['\"])(.*?)\1)"
            r"(?=[^>]*\bname\s*=\s*['\"]?generator['\"]?)[^>]*>",
            text, re.I | re.S,
        )
    realm = None
    auth = headers.get("www-authenticate", "")
    realm_match = re.search(r"\brealm\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^,\s]+))", auth, re.I)
    if realm_match:
        realm = next((item for item in realm_match.groups() if item is not None), None)
    location = headers.get("location")
    if location and not str(location).startswith("/"):
        # Una URL absoluta no se conserva: podria contener host, query o tokens.
        location = None
    elif location:
        location = str(location).split("?", 1)[0][:200]
    return {
        key: value for key, value in {
            "status": int(status or 0),
            "title": _clean(title_match.group(1), 200) if title_match else None,
            "generator": _clean(
                generator_match.group(2), 160
            ) if generator_match else None,
            "server": _clean(headers.get("server"), 160),
            "auth_realm": _clean(realm, 160),
            "content_type": content_type,
            "location_path": location,
        }.items() if value not in (None, "")
    }


def classify_http_fingerprint(metadata: dict, body: bytes = b"",
                              source: str = "HTTP") -> list[dict]:
    """Convierte banners inequívocos en evidencia; ignora servidores genéricos."""
    title = _clean(metadata.get("title")) or ""
    server = _clean(metadata.get("server")) or ""
    realm = _clean(metadata.get("auth_realm")) or ""
    generator = _clean(metadata.get("generator")) or ""
    body_text = body.decode("utf-8", "replace")
    joined = " ".join((title, server, realm, generator, body_text[:32768]))
    lower = joined.lower()
    observations: list[dict] = []

    def add(kind: str, value: str, confidence: int) -> None:
        marker = (kind, value.lower())
        if not any((item["kind"], item["value"].lower()) == marker for item in observations):
            observations.append({
                "kind": kind, "value": value, "confidence": confidence,
                "source": source,
            })

    # Variables publicas de las interfaces Huawei ONT.
    product = re.search(r"\bProductName\s*=\s*['\"]([^'\"]{2,80})", body_text, re.I)
    if product:
        model = _clean(product.group(1), 80)
        if model:
            add("manufacturer", "Huawei", 94)
            add("model", model, 96)
            if model.upper().startswith(("EG", "HG")):
                add("type", "Router / Gateway", 92)

    if "tp-link httpd" in server.lower() or "tp-link" in lower:
        add("manufacturer", "TP-Link", 88)
        if any(token in lower for token in ("wireless router", "dsl router", "access point")):
            add("type", "Router / Access Point", 82)
    if "hikvision" in lower:
        add("manufacturer", "Hikvision", 92)
        add("type", "Camara IP", 91)
        model = re.search(r"\bDS-[A-Z0-9][A-Z0-9-]{3,30}\b", joined, re.I)
        if model:
            add("model", model.group(0).upper(), 93)
    if "dahua" in lower:
        add("manufacturer", "Dahua Technology", 92)
        add("type", "Camara IP", 91)
    if "synology" in lower or "diskstation" in lower:
        add("manufacturer", "Synology", 91)
        add("type", "NAS / Servidor", 90)
    if re.search(r"\bqnap\b", lower):
        add("manufacturer", "QNAP", 91)
        add("type", "NAS / Servidor", 90)
    if "mikrotik" in lower or "routeros" in lower:
        add("manufacturer", "MikroTik", 91)
        add("type", "Router / Gateway", 90)
    if "ubiquiti" in lower or "unifi" in lower:
        add("manufacturer", "Ubiquiti", 91)
        add("type", "Router / Access Point", 87)
    if re.search(r"\basus\b", lower) and any(
        token in lower for token in ("router", "asuswrt", "wireless")
    ):
        add("manufacturer", "ASUS", 89)
        add("type", "Router / Access Point", 84)

    # Un titulo o servidor generico queda visible como detalle de servicio, pero
    # nunca se convierte por si solo en nombre, fabricante, modelo o tipo.
    if (not observations and title.lower() in _GENERIC_TITLES
            and server.lower() in _GENERIC_SERVERS):
        return []
    return observations


def contexto_de_aparato() -> ssl.SSLContext:
    """TLS con un aparato de casa. Su certificado es propio y no hay con quien comprobarlo:
    solo se lee lo que ensena, y nunca se le manda una clave."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # NOSONAR(S5527) ver arriba
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # NOSONAR(S4830) ver arriba
    return context


def _probe_http(ip: str, port: int, timeout: float,
                total_timeout: float = TOTAL_TIMEOUT, *,
                ruta: str = "/", tope: int = MAX_BODY) -> dict:
    secure = port in HTTPS_PORTS
    context = None
    if secure:
        context = contexto_de_aparato()
        try:
            context.set_alpn_protocols(["http/1.1"])
        except NotImplementedError:
            pass
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            ip, port, timeout=timeout, context=context,
        )
    else:
        conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    deadline = time.monotonic() + max(timeout, total_timeout)
    try:
        with HardDeadline(conn, max(timeout, total_timeout)) as guard:
            # Sin cabecera Range: los NVR/camaras Dahua de la captura real
            # contestaban "416 Range Not Satisfiable" y la huella quedaba vacia.
            # El cuerpo ya se acota leyendo como maximo ``tope`` bytes.
            conn.request("GET", ruta, headers={
                "Host": ip,
                "User-Agent": "LANManager/2.0",
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
                "Accept-Encoding": "identity",
                "Connection": "close",
            })
            response = conn.getresponse()
            headers = {
                str(key).lower(): str(value)
                for key, value in response.getheaders()
                if str(key).lower() not in {
                    "set-cookie", "authorization", "proxy-authorization",
                }
            }
            body = read_bounded(response, tope, deadline)
        # Si el vigilante corto la conexion, lo leido es parcial: se conserva
        # (el titulo suele ir al principio) pero marcado como truncado.
        truncated = (len(body) > tope or guard.fired
                     or time.monotonic() >= deadline)
        body = body[:tope]
        metadata = parse_http_metadata(body, headers, response.status)
        metadata["truncated"] = truncated
        tls = {}
        sock = getattr(conn, "sock", None)
        if secure and sock is not None:
            cert = sock.getpeercert(binary_form=True)
            if cert:
                tls["certificate_sha256"] = hashlib.sha256(cert).hexdigest()
            if sock.version():
                tls["version"] = sock.version()
            cipher = sock.cipher()
            if cipher:
                tls["cipher"] = cipher[0]
        return {"metadata": metadata, "body": body, "tls": tls}
    finally:
        conn.close()


def _safe_probe(ip: str, port: int, timeout: float, **mas) -> Optional[dict]:
    try:
        return _probe_http(ip, port, timeout, **mas)
    except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
        return None
    except Exception:
        # Un fallo inesperado de un puerto no debe tumbar la identificacion del
        # equipo (NetBIOS, puertos y SNMP ya medidos se perderian con el).
        log.debug("Huella HTTP fallida en %s:%s", ip, port, exc_info=True)
        return None


_HW_DE_CUDY = re.compile(r"<span>\s*HW:\s*([A-Za-z0-9 .\-]{2,40}?)\s*</span>")
_TITULO_DE_CUDY = re.compile(r"[A-Z]{1,4}\d{3,5}[A-Z]?")


def router_luci(ip: str, port: int, es_cudy: bool, timeout: float = 0.9) -> list[dict]:
    """Lo que ensena, antes de pedir la clave, la entrada de un router con LuCI.

    Una sola lectura, sin clave ni redirecciones: la pagina que ve cualquiera que
    lo abra. ``es_cudy`` es por la direccion: un «HW:» o un titulo con forma de
    modelo no valen en otro aparato. Un Cudy gobernado por otro de su malla no
    pide clave y puede que tampoco diga su modelo, pero sigue siendo un router.
    """
    if not eligible_private_ip(ip):
        return []
    result = _safe_probe(ip, port, timeout, ruta=RUTA_LUCI, tope=MAX_LUCI)
    if result is None or result["metadata"].get("status") not in (200, 403):
        return []
    texto = result["body"].decode("utf-8", "replace")
    hw = _HW_DE_CUDY.search(texto) if es_cudy else None
    if not hw and "luci_password" not in texto and "luci-static" not in texto:
        return []
    halladas = [("type", "Router / Access Point", 90)]
    if es_cudy:
        halladas.append(("manufacturer", "Cudy", 92))
        titulo = result["metadata"].get("title") or ""
        if hw:
            # «WR1300 1.0»: el modelo y la version de su placa. Con ella pegada, un aparato
            # que se llama como su modelo parece tener nombre propio.
            halladas.append(("model", re.sub(r"\s+[Vv]?\d+(?:\.\d+)+$", "", hw.group(1)), 95))
        elif _TITULO_DE_CUDY.fullmatch(titulo):
            halladas.append(("model", titulo, 88))
    source = f"{'HTTPS' if port in HTTPS_PORTS else 'HTTP'} {port}"
    return [{"kind": kind, "value": value, "confidence": confidence, "source": source}
            for kind, value, confidence in halladas]


def fingerprint_web_services(ip: str, open_ports: Iterable[int],
                             timeout: float = 0.9) -> dict:
    """Sondea como maximo dos servicios web ya confirmados como abiertos.

    Los dos extremos se sondean en paralelo: antes iban en serie y un equipo
    con dos paneles lentos sumaba ambos tiempos de espera.
    """
    if not eligible_private_ip(ip):
        return {"observations": [], "services": []}
    available = {int(port) for port in open_ports}
    selected = [port for port in WEB_PORTS if port in available][:MAX_ENDPOINTS]
    observations: list[dict] = []
    services: list[dict] = []
    luci_port = None
    if len(selected) > 1:
        with ThreadPoolExecutor(max_workers=len(selected)) as pool:
            results = list(pool.map(lambda port: _safe_probe(ip, port, timeout), selected))
    else:
        results = [_safe_probe(ip, port, timeout) for port in selected]
    for port, result in zip(selected, results):
        scheme = "https" if port in HTTPS_PORTS else "http"
        if result is None:
            continue
        metadata = result["metadata"]
        source = f"{scheme.upper()} {port}"
        if luci_port is None and (b"cgi-bin/luci" in result.get("body", b"")
                                  or "cgi-bin/luci" in str(metadata.get("location_path"))):
            luci_port = port
        observations.extend(classify_http_fingerprint(
            metadata, result.get("body", b""), source,
        ))
        detail = {
            key: value for key, value in {
                "title": metadata.get("title"),
                "server": metadata.get("server"),
                "generator": metadata.get("generator"),
                "auth_realm": metadata.get("auth_realm"),
                "status": metadata.get("status"),
                "tls": result.get("tls") or None,
            }.items() if value not in (None, "", {})
        }
        services.append({
            "name": f"{scheme.upper()} (huella web)",
            "port": port,
            "protocol": "tcp",
            "details": detail,
        })
    return {"observations": observations, "services": services,
            **({"luci_port": luci_port} if luci_port else {})}
