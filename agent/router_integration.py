"""Integracion opcional y de solo lectura con clientes del router Huawei.

La contraseña permanece exclusivamente en memoria. No se prueban credenciales
por defecto, no hay reintentos automaticos y todas las correlaciones se hacen
por MAC exacta, nunca solo por IP.
"""
from __future__ import annotations

import ast
import base64
import http.cookiejar
import ipaddress
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Optional

from db.database import Database
from db.repositories import DeviceRepository, SettingsRepository

from .http_fingerprint import read_bounded
from .oui import normalize_mac

log = logging.getLogger("lanmanager.router_identity")

HUAWEI_DEVICE_FIELDS = (
    "domain", "ip", "mac", "port", "port_id", "status", "ip_type",
    "connected_time", "hostname", "ipv4_enabled", "ipv6_enabled",
    "device_type", "user_alias", "user_device_type", "lease_remaining",
)
MAX_RESPONSE = 1024 * 1024


class RouterIntegrationError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_SOLO_IPV4 = "La integración del router solo admite IPv4 por ahora."


def validate_router_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlparse((value or "").strip())
        hostname = parsed.hostname
    except ValueError as exc:
        # urlparse lanza en ingles ante corchetes mal cerrados ("http://[fd00::1").
        raise ValueError("Usa una URL HTTP/HTTPS con la IP privada del router.") from exc
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise ValueError("Usa una URL HTTP/HTTPS con la IP privada del router.")
    try:
        host = ipaddress.ip_address(hostname)
    except ValueError as exc:
        # "http://fd00::1" (IPv6 sin corchetes): urlparse corta el host en el
        # primer ':' y deja "fd00", que no es un dominio que haya escrito nadie.
        if parsed.netloc.rpartition("@")[2].count(":") > 1:
            raise ValueError(_SOLO_IPV4) from exc
        raise ValueError("La URL debe usar la IP literal del router, no un dominio.") from exc
    # Una IPv6 se guardaba sin corchetes ("http://fd00::1"): esa URL ya no se
    # puede volver a leer y la sincronizacion fallaba despues diciendo que era
    # un dominio. Hasta soportarla de verdad, se rechaza aqui con claridad.
    if host.version != 4:
        raise ValueError(_SOLO_IPV4)
    if not host.is_private or host.is_loopback or host.is_link_local:
        raise ValueError("La URL no corresponde a un router privado de la LAN.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("La URL no debe incluir credenciales, consultas ni fragmentos.")
    if parsed.path not in {"", "/"}:
        raise ValueError("Indica solo la URL base del router.")
    port = parsed.port
    if port not in {None, 80, 443}:
        raise ValueError("Solo se permiten los puertos de administración 80 y 443.")
    return f"{parsed.scheme}://{parsed.hostname}" + (f":{port}" if port else "")


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _join_surrogates(text: str) -> str:
    """Junta los pares de sustitutos UTF-16 y cambia los sueltos por U+FFFD.

    JavaScript escapa los caracteres fuera del plano basico como dos ``\\uXXXX``
    (un emoji: ``\\ud83d\\udcf1``) y ``ast.literal_eval`` o ``chr`` los dejan como
    dos sustitutos sueltos. Ese texto no se puede codificar en UTF-8: al guardar
    los perfiles en SQLite saltaba UnicodeEncodeError y se perdia la ronda de
    identificacion entera, tambien la de los equipos sin emoji.
    """
    if not _SURROGATE_RE.search(text):
        return text
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _decode_js_string(token: str) -> str:
    token = token.strip()
    if token.lower() in {"null", "undefined"}:
        return ""
    if len(token) >= 2 and token[0] in {"'", '"'} and token[-1] == token[0]:
        try:
            return _join_surrogates(str(ast.literal_eval(token)))
        except (SyntaxError, ValueError):
            raw = token[1:-1]
            return _join_surrogates(re.sub(
                r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))",
                lambda match: (
                    chr(int(match.group(1), 16)) if match.group(1)
                    else chr(int(match.group(2), 16)) if match.group(2)
                    else {"n": "\n", "r": "\r", "t": "\t"}.get(
                        match.group(3), match.group(3)
                    )
                ),
                raw,
            ))
    return token[:500]


def _split_js_arguments(text: str) -> list[str]:
    values, start, depth = [], 0, 0
    quote, escaped = None, False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            values.append(text[start:index])
            start = index + 1
    values.append(text[start:])
    return values


# Una fila de cliente ocupa menos de 4 KB (15 campos de hasta 200 caracteres).
_CONSTRUCTOR_WINDOW = 16 * 1024
_CONSTRUCTOR_RE = re.compile(
    r"\bnew\s+([A-Za-z_$][\w$]*(?:User|Dev)[A-Za-z0-9_$]*)\s*\(",
    re.I,
)


def _constructor_arguments(script: str) -> list[list[str]]:
    """Argumentos de cada ``new XxxUser/Dev(...)`` sin ejecutar JavaScript.

    Recorrido lineal: el texto ya examinado no se vuelve a recorrer. Antes cada
    constructor sin cerrar releia hasta 128 KB, y una respuesta rota u hostil
    de 0,9 MB costaba ~178 s de CPU con el bloqueo de sincronizacion tomado.
    """
    results: list[list[str]] = []
    resume = 0
    for match in _CONSTRUCTOR_RE.finditer(script):
        if match.start() < resume:
            continue
        start = match.end()
        window_end = min(len(script), start + _CONSTRUCTOR_WINDOW)
        depth, quote, escaped = 1, None, False
        resume = window_end  # si no cierra, se salta lo ya recorrido
        for index in range(start, window_end):
            char = script[index]
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                continue
            if char in {"'", '"'}:
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    results.append(_split_js_arguments(script[start:index]))
                    resume = index + 1
                    break
    return results


def parse_huawei_user_devices(payload: bytes | str) -> list[dict]:
    """Parsea el subconjunto de JS de GetUserDevInfoList sin ejecutar codigo."""
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
    if len(text) > MAX_RESPONSE:
        raise RouterIntegrationError("La respuesta de clientes excede el limite seguro.")

    # Algunos firmwares/devices de prueba devuelven JSON directamente.
    try:
        raw = json.loads(text)
        if isinstance(raw, dict):
            raw = raw.get("devices") or raw.get("hosts") or []
        if isinstance(raw, list):
            parsed = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                lower = {str(key).lower(): value for key, value in item.items()}
                parsed.append({
                    "domain": lower.get("domain", ""),
                    "ip": lower.get("ipaddr", lower.get("ip", "")),
                    "mac": lower.get("macaddr", lower.get("mac", "")),
                    "port": lower.get("port", ""),
                    "port_id": lower.get("portid", ""),
                    "status": lower.get("devstatus", lower.get("status", "")),
                    "hostname": lower.get("hostname", ""),
                    "device_type": lower.get("devicetype", ""),
                    "user_alias": lower.get("userdevalias", lower.get("alias", "")),
                    "user_device_type": lower.get("userspecifieddevicetype", ""),
                    "lease_remaining": lower.get("leasetimeremaining", ""),
                })
            return _normalize_clients(parsed)
    except json.JSONDecodeError:
        pass

    rows = []
    for args in _constructor_arguments(text):
        if len(args) < 8:
            continue
        values = [_decode_js_string(value) for value in args[:len(HUAWEI_DEVICE_FIELDS)]]
        values.extend([""] * (len(HUAWEI_DEVICE_FIELDS) - len(values)))
        rows.append(dict(zip(HUAWEI_DEVICE_FIELDS, values)))
    if not rows and "GetUserDevInfoList" in text:
        raise RouterIntegrationError(
            "El router respondió, pero este firmware usa un formato de clientes no reconocido."
        )
    return _normalize_clients(rows)


def _normalize_clients(rows: list[dict]) -> list[dict]:
    output, seen = [], set()
    for row in rows:
        try:
            mac = normalize_mac(str(row.get("mac") or ""))
        except Exception:
            continue
        if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac) or mac in seen:
            continue
        try:
            ip = str(ipaddress.ip_address(str(row.get("ip") or "")))
        except ValueError:
            ip = ""
        seen.add(mac)
        # Tambien la rama JSON: json.loads junta los pares, pero deja un
        # "\ud83d" suelto tal cual. Se arregla antes de recortar a 200 para no
        # partir un emoji por la mitad.
        cleaned = {
            key: " ".join(
                _join_surrogates(str(value or "")).replace("\x00", " ").split()
            )[:200]
            for key, value in row.items()
        }
        cleaned["mac"] = mac
        cleaned["ip"] = ip
        cleaned["online"] = cleaned.get("status", "").lower() in {
            "online", "up", "active", "1", "true",
        }
        output.append(cleaned)
    return output


class HuaweiEG8145V5Client:
    """Cliente de una sola sesion para endpoints de lectura del EG8145V5."""

    def __init__(self, base_url: str, username: str, password: str,
                 timeout: float = 4.0):
        self.base_url = validate_router_url(base_url)
        self.username = username
        self.password = password
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), _NoRedirect(),
        )

    def _request(self, path: str, *, data: bytes | None = None,
                 headers: Optional[dict[str, str]] = None) -> tuple[int, bytes, object]:
        request = urllib.request.Request(
            self.base_url + path, data=data, method="POST" if data is not None else "GET",
            headers={
                "User-Agent": "LANManager/2.0",
                "Accept-Encoding": "identity",
                "Connection": "close",
                **(headers or {}),
            },
        )
        deadline = time.monotonic() + self.timeout * 4
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            # NoRedirect convierte 30x en HTTPError; necesitamos sus cookies/status.
            response = exc
        with response:
            # Tope de bytes Y de tiempo total: `timeout` es por operacion y un
            # router que gotea bytes mantenia la sincronizacion bloqueada.
            body = read_bounded(response, MAX_RESPONSE, deadline)
            if len(body) > MAX_RESPONSE:
                raise RouterIntegrationError("El router devolvió una respuesta demasiado grande.")
            if time.monotonic() >= deadline:
                raise RouterIntegrationError("El router tardó demasiado en responder.")
            return int(response.status), body, response.headers

    def _token(self) -> str:
        _, body, _ = self._request(
            "/asp/GetRandCount.asp", data=b"",
            headers={"Referer": self.base_url + "/"},
        )
        raw = body.decode("ascii", "ignore").strip()
        if len(raw) < 48 or not re.fullmatch(r"[0-9A-Fa-f]+", raw):
            raise RouterIntegrationError("El router no entregó un token de sesión válido.")
        return raw[-48:]

    def login(self) -> None:
        token = self._token()
        form = urllib.parse.urlencode({
            "UserName": self.username,
            "PassWord": base64.b64encode(self.password.encode("utf-8")).decode("ascii"),
            "Language": "english",
            "x.X_HW_Token": token,
        }).encode("ascii")
        before = len(list(self.jar))
        status, _, headers = self._request("/login.cgi", data=form, headers={
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": "Cookie=body:Language:english:id=-1",
        })
        if status not in {200, 302, 303} or (
            len(list(self.jar)) <= before and not headers.get_all("Set-Cookie")
        ):
            raise RouterIntegrationError(
                "El router rechazó el acceso. No se reintentó para evitar bloquear la cuenta."
            )

    def list_clients(self) -> list[dict]:
        status, body, _ = self._request(
            "/html/bbsp/common/GetLanUserDevInfo.asp", data=b"",
            headers={
                "Referer": self.base_url + "/html/bbsp/userdevinfo/userdevinfo.asp",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        if status != 200:
            raise RouterIntegrationError(
                f"El endpoint de clientes respondió HTTP {status}."
            )
        return parse_huawei_user_devices(body)

    def logout(self) -> None:
        try:
            token = self._token()
            form = urllib.parse.urlencode({"x.X_HW_Token": token}).encode("ascii")
            self._request("/logout.cgi?RequestFile=html/logout.html", data=form, headers={
                "Origin": self.base_url,
                "Referer": self.base_url + "/index.asp",
                "Content-Type": "application/x-www-form-urlencoded",
            })
        except Exception:
            # Cerrar sesion es cortesia: si falla, el router la caduca solo.
            # No se reintenta, pero queda constancia en el log.
            log.debug("No se pudo cerrar la sesion del router", exc_info=True)

    def fetch_once(self) -> list[dict]:
        self.login()
        try:
            return self.list_clients()
        finally:
            self.logout()


class RouterIdentityService:
    CACHE_TTL = 15 * 60

    def __init__(self, db: Database, settings: SettingsRepository,
                 gateway_provider: Optional[Callable[[], Optional[str]]] = None):
        self.devices = DeviceRepository(db)
        self.settings = settings
        self.gateway_provider = gateway_provider
        self._password: Optional[str] = None
        self._clients: dict[str, dict] = {}
        self._last_sync: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_report: Optional[dict] = None
        self._cache_at = 0.0
        self._lock = threading.Lock()
        # Cambia con cada configure/forget que invalida la cache. Un sync en
        # curso solo publica su resultado si nadie la invalido mientras tanto:
        # antes, "olvidar" durante una sincronizacion quedaba deshecho al
        # terminar esta (clientes del router de nuevo en cache 15 minutos).
        self._generation = 0

    def _config(self) -> tuple[str, str]:
        base_url = str(self.settings.get("router_identity_url", "") or "")
        username = str(self.settings.get("router_identity_username", "") or "")
        return base_url, username

    @property
    def status(self) -> dict:
        base_url, username = self._config()
        return {
            "configured": bool(base_url and username),
            "base_url": base_url or None,
            "username": username or None,
            "password_in_memory": bool(self._password),
            "running": self._lock.locked(),
            "last_sync": self._last_sync,
            "last_error": self._last_error,
            "cached_clients": len(self._clients) if self._cache_at else 0,
            "last_report": self._last_report,
            "password_storage": "memory_only",  # NOSONAR(S2068) es un rotulo, no una clave
            "read_only": True,
        }

    def configure(self, base_url: str, username: str,
                  password: Optional[str] = None) -> dict:
        normalized = validate_router_url(base_url)
        username = (username or "").strip()
        if not username:
            raise ValueError("Ingresa el usuario local del router.")
        gateway = self.gateway_provider() if self.gateway_provider else None
        if gateway and urllib.parse.urlparse(normalized).hostname != gateway:
            raise ValueError(
                f"La URL debe corresponder al gateway activo {gateway}."
            )
        previous = self._config()
        self.settings.set("router_identity_url", normalized)
        self.settings.set("router_identity_username", username)
        if previous != (normalized, username):
            self._generation += 1
            self._password = None
            self._clients = {}
            self._cache_at = 0.0
        if password:
            self._password = password
        return self.status

    def forget(self) -> dict:
        self._generation += 1
        self.settings.set("router_identity_url", "")
        self.settings.set("router_identity_username", "")
        self._password = None
        self._clients = {}
        self._cache_at = 0.0
        self._last_error = None
        self._last_report = None
        return self.status

    def clients_by_mac(self) -> dict[str, dict]:
        if not self._cache_at or time.monotonic() - self._cache_at > self.CACHE_TTL:
            return {}
        return {mac: dict(item) for mac, item in self._clients.items()}

    def sync(self, *, base_url: Optional[str] = None,
             username: Optional[str] = None,
             password: Optional[str] = None) -> dict:
        if not self._lock.acquire(blocking=False):
            raise RouterIntegrationError("Ya hay una sincronización del router en curso.")
        try:
            current_url, current_user = self._config()
            if base_url is not None or username is not None:
                self.configure(
                    base_url or current_url, username or current_user, password,
                )
                current_url, current_user = self._config()
            elif password:
                self._password = password
            if not current_url or not current_user:
                raise RouterIntegrationError("Configura la URL y el usuario del router.")
            if not self._password:
                raise RouterIntegrationError(
                    "Ingresa la contraseña para esta sesión; nunca se guarda en disco."
                )
            client = HuaweiEG8145V5Client(
                current_url, current_user, self._password,
            )
            generation = self._generation
            clients = client.fetch_once()  # exactamente un intento
            if generation != self._generation:
                raise RouterIntegrationError(
                    "La configuración del router cambió durante la sincronización; "
                    "se descartó el resultado."
                )
            cached = {item["mac"]: item for item in clients}
            known = {str(row["mac"]).upper(): row for row in self.devices.all()}
            matched = sum(1 for mac in cached if mac in known)
            names = sum(
                1 for mac, item in cached.items()
                if mac in known and (item.get("user_alias") or item.get("hostname"))
            )
            self._clients = cached
            self._cache_at = time.monotonic()
            self._last_sync = datetime.now(timezone.utc).isoformat()
            self._last_error = None
            self._last_report = {
                "read": len(clients), "matched_by_mac": matched,
                "with_names": names, "ignored_unknown_mac": len(clients) - matched,
            }
            return {"status": "ok", **self._last_report, "synced_at": self._last_sync}
        except Exception as exc:
            self._last_error = str(exc)
            # Un fallo nunca se repite solo. Tambien obliga a volver a introducir
            # el secreto para que una accion accidental no acerque la cuenta al lock.
            self._password = None
            if isinstance(exc, (RouterIntegrationError, ValueError)):
                raise
            log.exception("Fallo la sincronizacion de clientes del router")
            raise RouterIntegrationError(
                "No se pudo leer la lista del router con este firmware."
            ) from exc
        finally:
            self._lock.release()
