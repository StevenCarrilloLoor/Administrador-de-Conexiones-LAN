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
import re
import ssl
from typing import Iterable, Optional

WEB_PORTS = (80, 443, 8080, 8443, 5000, 5001, 8008)
HTTPS_PORTS = {443, 8443, 5001}
MAX_BODY = 32 * 1024
MAX_ENDPOINTS = 2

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


def _probe_http(ip: str, port: int, timeout: float) -> dict:
    secure = port in HTTPS_PORTS
    context = None
    if secure:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        try:
            context.set_alpn_protocols(["http/1.1"])
        except NotImplementedError:
            pass
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            ip, port, timeout=timeout, context=context,
        )
    else:
        conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request("GET", "/", headers={
            "Host": ip,
            "User-Agent": "LANManager/2.0",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
            "Range": f"bytes=0-{MAX_BODY - 1}",
            "Connection": "close",
        })
        response = conn.getresponse()
        headers = {
            str(key).lower(): str(value)
            for key, value in response.getheaders()
            if str(key).lower() not in {"set-cookie", "authorization", "proxy-authorization"}
        }
        body = response.read(MAX_BODY + 1)
        truncated = len(body) > MAX_BODY
        body = body[:MAX_BODY]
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


def fingerprint_web_services(ip: str, open_ports: Iterable[int],
                             timeout: float = 0.9) -> dict:
    """Sondea como maximo dos servicios web ya confirmados como abiertos."""
    if not eligible_private_ip(ip):
        return {"observations": [], "services": []}
    available = {int(port) for port in open_ports}
    selected = [port for port in WEB_PORTS if port in available][:MAX_ENDPOINTS]
    observations: list[dict] = []
    services: list[dict] = []
    for port in selected:
        scheme = "https" if port in HTTPS_PORTS else "http"
        try:
            result = _probe_http(ip, port, timeout)
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
            continue
        metadata = result["metadata"]
        source = f"{scheme.upper()} {port}"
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
    return {"observations": observations, "services": services}
