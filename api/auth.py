"""Autenticacion del panel (Fase 3).

- Contraseñas con bcrypt (hash + salt).
- Sesion por cookie firmada con HMAC-SHA256 (stdlib), con expiracion.
- Credenciales y clave de firma persistidas en la tabla `settings`.

Requisito de la especificacion: el dashboard queda expuesto en la red, asi que la
autenticacion es obligatoria antes de exponerlo (no opcional).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from typing import Optional

try:
    import bcrypt  # hashing de contraseñas
    _HAS_BCRYPT = True
except Exception:  # pragma: no cover - fallback si bcrypt no esta disponible
    _HAS_BCRYPT = False

from db import secret_store
from db.repositories import SettingsRepository

log = logging.getLogger("lanmanager.auth")

COOKIE_NAME = "acl_session"
_DEFAULT_TTL = 7 * 24 * 3600  # 7 dias
MIN_PASSWORD_LENGTH = 8

# Claves en settings
_K_USER = "auth_username"
_K_HASH = "auth_password_hash"
_K_SECRET = "auth_secret"
_K_TOKEN_VERSION = "auth_token_version"
# Sesiones cerradas con logout antes de caducar: {id: caducidad (epoch)}.
_K_REVOKED = "auth_revoked_sessions"
# Tope de la lista: cada entrada se purga sola al caducar (7 dias), asi que solo
# se alcanzaria con miles de logouts en una semana.
_MAX_REVOKED = 1000


# --------------------------------------------------------------------------- #
# Hashing de contraseñas
# --------------------------------------------------------------------------- #
def _bcrypt_input(password: str) -> bytes:
    """Prepara la contraseña para bcrypt respetando su limite de 72 bytes.

    bcrypt ignora (o rechaza, segun la version) todo lo que exceda 72 bytes. Una
    contraseña larga o con muchos caracteres no ASCII se pre-condensa con
    SHA-256 en base64 para que ningun caracter quede fuera del hash. La regla es
    deterministica, asi que la verificacion la reproduce sin necesidad de marcas.
    """
    raw = password.encode("utf-8")
    if len(raw) <= 72:
        return raw
    return base64.b64encode(hashlib.sha256(raw).digest())


def hash_password(password: str) -> str:
    if _HAS_BCRYPT:
        return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt()).decode("utf-8")
    # Fallback stdlib (PBKDF2) por si bcrypt no esta presente en el entorno.
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return "pbkdf2$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        if stored.startswith("pbkdf2$"):
            _, salt_b64, hash_b64 = stored.split("$")
            salt = base64.b64decode(salt_b64)
            expected = base64.b64decode(hash_b64)
            dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
            return hmac.compare_digest(dk, expected)
        if _HAS_BCRYPT:
            return bcrypt.checkpw(_bcrypt_input(password), stored.encode("utf-8"))
        return False
    except Exception:
        return False


def validate_password_strength(password: str) -> None:
    """Rechaza contraseñas triviales. Lanza ValueError con un motivo accionable.

    El panel puede quedar expuesto en la LAN, asi que la contraseña es la unica
    barrera real: se exige longitud y algo de variedad, sin pedir simbolos raros
    que empujen al usuario a apuntarla en un papel.
    """
    password = password or ""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"La contraseña debe tener al menos {MIN_PASSWORD_LENGTH} caracteres."
        )
    lowered = password.lower()
    if lowered in {
        "12345678", "123456789", "1234567890", "password", "contrasena",
        "contraseña", "qwertyui", "administrador", "adminadmin", "11111111",
    }:
        raise ValueError("Esa contraseña es demasiado comun. Elige otra.")
    if len(set(password)) < 4:
        raise ValueError("La contraseña repite demasiado los mismos caracteres.")


# --------------------------------------------------------------------------- #
# Servicio de autenticacion (sesiones firmadas)
# --------------------------------------------------------------------------- #
class LoginThrottle:
    """Freno progresivo contra fuerza bruta en el inicio de sesion.

    El panel puede escuchar en la LAN, donde cualquiera puede lanzar miles de
    intentos por minuto. Tras `allowed_failures` fallos desde la misma IP se
    bloquea el acceso durante un tiempo que se duplica en cada tanda, con techo.
    Un acierto lo reinicia. Vive en memoria a proposito: reiniciar la aplicacion
    es una accion que solo puede hacer quien ya esta en el equipo.
    """

    def __init__(self, allowed_failures: int = 5, base_lock_seconds: int = 30,
                 max_lock_seconds: int = 15 * 60, max_tracked: int = 2048):
        self.allowed_failures = max(1, int(allowed_failures))
        self.base_lock_seconds = max(1, int(base_lock_seconds))
        self.max_lock_seconds = max(self.base_lock_seconds, int(max_lock_seconds))
        self.max_tracked = max(16, int(max_tracked))
        self._state: dict[str, tuple[int, float]] = {}  # ip -> (fallos, bloqueado_hasta)
        self._lock = threading.Lock()

    def retry_after(self, key: str, now: Optional[float] = None) -> int:
        """Segundos que faltan para poder reintentar; 0 si puede intentar ya."""
        current = now if now is not None else time.monotonic()
        with self._lock:
            failures, locked_until = self._state.get(key, (0, 0.0))
            remaining = locked_until - current
            if remaining <= 0:
                return 0
            return max(1, int(remaining + 0.999))

    def register_failure(self, key: str, now: Optional[float] = None) -> int:
        """Suma un fallo y devuelve los segundos de bloqueo aplicados (0 si aun no)."""
        current = now if now is not None else time.monotonic()
        with self._lock:
            return self._add_failure_locked(key, current)

    def reserve(self, key: str, now: Optional[float] = None) -> tuple[int, int]:
        """Reserva un intento ANTES de comprobar la contraseña.

        Devuelve `(espera, bloqueo)`. Si `espera` > 0, la clave ya esta bloqueada
        y no se reserva nada. Si no, el intento cuenta YA como fallo (un acierto
        posterior lo borra con `register_success`) y `bloqueo` son los segundos
        de bloqueo que ese fallo aplico (0 si aun no).

        Consultar el bloqueo antes del bcrypt y anotar el fallo despues dejaba que
        N peticiones en paralelo pasaran todas el control: una tanda de 100
        comprobaba ~36 contraseñas en vez de 6. Con la reserva, comprobar y anotar
        son un solo paso bajo el cerrojo.
        """
        current = now if now is not None else time.monotonic()
        with self._lock:
            _, locked_until = self._state.get(key, (0, 0.0))
            remaining = locked_until - current
            if remaining > 0:
                return max(1, int(remaining + 0.999)), 0
            return 0, self._add_failure_locked(key, current)

    def _add_failure_locked(self, key: str, current: float) -> int:
        self._forget_expired(current)
        failures, _ = self._state.get(key, (0, 0.0))
        failures += 1
        # `allowed_failures` son los fallos TOLERADOS: el bloqueo empieza en el
        # siguiente. Con el valor por defecto (5), el sexto intento fallido es
        # el primero que espera.
        extra = failures - self.allowed_failures - 1
        if extra >= 0:
            lock = min(self.max_lock_seconds,
                       self.base_lock_seconds * (2 ** min(extra, 16)))
            self._state[key] = (failures, current + lock)
            return int(lock)
        self._state[key] = (failures, 0.0)
        return 0

    def register_success(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)

    def _forget_expired(self, current: float) -> None:
        if len(self._state) < self.max_tracked:
            return
        # Descartar las entradas ya cumplidas y sin fallos recientes para que una
        # LAN hostil no pueda hacer crecer el diccionario sin limite.
        for key, (_, locked_until) in list(self._state.items()):
            if locked_until <= current:
                self._state.pop(key, None)
        if len(self._state) >= self.max_tracked:
            self._state.clear()


class AuthService:
    def __init__(self, settings: SettingsRepository):
        self.settings = settings
        # Dos logouts a la vez no deben pisarse la lista de revocadas.
        self._revoked_lock = threading.Lock()
        self._secret_lock = threading.Lock()

    # -- estado --
    def is_configured(self) -> bool:
        return bool(self.settings.get(_K_USER))

    def username(self) -> Optional[str]:
        return self.settings.get(_K_USER)

    def _secret(self) -> bytes:
        # La clave de firma de las cookies se guarda cifrada (DPAPI en Windows).
        # Si no se puede descifrar —otra cuenta de usuario, otro equipo— se genera
        # una nueva: las sesiones antiguas dejan de valer, que es el comportamiento
        # seguro, en vez de firmar con una clave dudosa.
        # La de las primeras versiones se guardo en claro (tambien en las copias de
        # seguridad): quien la haya leido podria firmar una sesion. Se cambia por
        # otra una sola vez y hay que volver a entrar.
        sec = self._stored_secret()
        if not sec:
            with self._secret_lock:          # dos peticiones a la vez: una sola clave
                sec = self._stored_secret()
                if not sec:
                    if self.settings.get(_K_SECRET):
                        log.warning("La clave de las sesiones era antigua o ilegible: se cambia y hay que volver a entrar")
                    sec = secrets.token_hex(32)
                    self.settings.set_secret(_K_SECRET, sec)
        return sec.encode("utf-8")

    def _stored_secret(self) -> str:
        """La clave guardada, o "" si no hay, no se puede leer o estaba en claro."""
        if secret_store.is_legacy(self.settings.get(_K_SECRET)):
            return ""
        return self.settings.get_secret(_K_SECRET)

    def token_version(self) -> int:
        """Generacion de sesiones vigente. Al subirla, todas las cookies caducan."""
        try:
            return int(self.settings.get(_K_TOKEN_VERSION) or 1)
        except (TypeError, ValueError):
            return 1

    def revoke_all_sessions(self) -> int:
        """Invalida TODAS las sesiones emitidas hasta ahora."""
        version = self.token_version() + 1
        self.settings.set(_K_TOKEN_VERSION, str(version))
        # Las revocadas una a una ya no hacen falta: su generacion ya no vale.
        with self._revoked_lock:
            self.settings.set(_K_REVOKED, "{}")
        return version

    # -- revocacion de una sola sesion (logout) --
    def _revoked(self) -> dict[str, int]:
        try:
            data = json.loads(self.settings.get(_K_REVOKED) or "{}")
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        revoked: dict[str, int] = {}
        for sid, exp in data.items():
            try:
                revoked[str(sid)] = int(exp)
            except (TypeError, ValueError):
                continue
        return revoked

    def revoke_session(self, token: Optional[str]) -> Optional[str]:
        """Invalida en el servidor la sesion de `token` (cerrar sesion).

        Borrar la cookie solo se lo pide al navegador: una copia del token (por
        HTTP en la LAN viaja en claro) seguia valiendo los 7 dias. Se guarda su
        identificador con su caducidad; las entradas caducadas se purgan en cada
        escritura, asi la lista no crece sin limite. Devuelve el identificador
        revocado, o None si el token no era una sesion valida.
        """
        payload = self._valid_payload(token)
        if payload is None:
            return None
        sid = _session_id(token, payload)
        now = int(time.time())
        with self._revoked_lock:
            revoked = {k: v for k, v in self._revoked().items() if v >= now}
            revoked[sid] = int(payload.get("exp", now))
            lleno = len(revoked) > _MAX_REVOKED
            if not lleno:
                self.settings.set(_K_REVOKED, json.dumps(revoked, separators=(",", ":")))
        if lleno:
            # Mas de 1000 sesiones cerradas sin caducar en 7 dias no es un uso
            # normal. Antes se descartaban las mas antiguas y esas cookies
            # VOLVIAN a valer; lo seguro es cerrar todas (subir la generacion).
            self.revoke_all_sessions()
        return sid

    def session_id(self, token: Optional[str]) -> Optional[str]:
        """Identificador de la sesion de un token valido (None si no lo es)."""
        payload = self._valid_payload(token)
        return None if payload is None else _session_id(token, payload)

    # -- alta / verificacion --
    def setup(self, username: str, password: str) -> None:
        """Crea la cuenta admin. Solo permitido si aun no hay ninguna configurada."""
        if self.is_configured():
            raise ValueError("La cuenta de administrador ya esta configurada.")
        username = (username or "").strip()
        if len(username) < 3:
            raise ValueError("El usuario debe tener al menos 3 caracteres.")
        validate_password_strength(password)
        self.settings.set(_K_USER, username)
        self.settings.set(_K_HASH, hash_password(password))
        self._secret()  # generar clave de firma

    def olvidar_cuenta(self) -> None:
        """Quita la cuenta para poder crear otra: la salida de una contraseña olvidada.

        Solo la llama la bandeja de esta PC, y la cuenta nueva solo se puede crear
        desde localhost. Cambiar la clave de firma cierra todas las sesiones.
        """
        with self._secret_lock:
            self.settings.set_secret(_K_SECRET, secrets.token_hex(32))
        self.settings.set(_K_HASH, "")
        self.settings.set(_K_USER, "")

    def change_password(self, old_password: str, new_password: str) -> None:
        if not self.verify_credentials(self.username() or "", old_password):
            raise ValueError("La contraseña actual no coincide.")
        validate_password_strength(new_password)
        self.settings.set(_K_HASH, hash_password(new_password))
        # Cambiar la contraseña expulsa a cualquier sesion abierta con la anterior:
        # es justo lo que se espera cuando se cambia por sospecha de acceso ajeno.
        self.revoke_all_sessions()

    def verify_credentials(self, username: str, password: str) -> bool:
        stored_user = self.settings.get(_K_USER)
        stored_hash = self.settings.get(_K_HASH)
        if not stored_user or not stored_hash:
            return False
        # compare_digest solo admite str ASCII: con un usuario como "José" el
        # login daba 500. Se comparan los bytes en UTF-8.
        user_ok = hmac.compare_digest(
            (username or "").strip().encode("utf-8", "surrogatepass"),
            stored_user.encode("utf-8", "surrogatepass"))
        # Se verifica el hash SIEMPRE, incluso con el usuario equivocado, para que
        # el tiempo de respuesta no revele si el nombre de usuario existe.
        password_ok = verify_password(password, stored_hash)
        return user_ok and password_ok

    # -- sesiones (cookie firmada) --
    def create_session_token(self, username: str, ttl: int = _DEFAULT_TTL) -> str:
        payload = {
            "u": username,
            "exp": int(time.time()) + int(ttl),
            "v": self.token_version(),
            # Identificador propio de esta sesion: permite revocarla sola (logout)
            # y que dos accesos en el mismo segundo no compartan token.
            "j": secrets.token_urlsafe(12),
        }
        raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
        sig = hmac.new(self._secret(), raw.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{raw}.{sig}"

    def _valid_payload(self, token: Optional[str]) -> Optional[dict]:
        """Contenido de un token con firma, caducidad, generacion y usuario validos."""
        if not token or "." not in token:
            return None
        try:
            raw, sig = token.rsplit(".", 1)
            expected = hmac.new(self._secret(), raw.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            payload = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")))
            if int(payload.get("exp", 0)) < int(time.time()):
                return None
            # Las cookies emitidas antes de un cambio de contraseña dejan de valer.
            if int(payload.get("v", 1)) != self.token_version():
                return None
            username = payload.get("u")
            # La cuenta pudo renombrarse o borrarse despues de emitir la cookie.
            if not username or username != self.settings.get(_K_USER):
                return None
            return payload
        except Exception:
            return None

    def verify_session_token(self, token: Optional[str]) -> Optional[str]:
        payload = self._valid_payload(token)
        if payload is None:
            return None
        # Una sesion cerrada con logout ya no vale aunque la firma sea correcta.
        if _session_id(token, payload) in self._revoked():
            return None
        return payload.get("u")


def _session_id(token: str, payload: dict) -> str:
    """Identificador de sesion: el `j` del token o, en los emitidos antes de
    existir, el principio de la firma (igual de unico para ese token)."""
    sid = payload.get("j")
    if isinstance(sid, str) and sid:
        return sid
    return "s:" + token.rsplit(".", 1)[1][:32]
