"""Notificaciones desacopladas (Fase 3).

Interfaz `Notifier` con tres backends: Telegram, email (SMTP) y ntfy. Un
`NotificationManager` lee la configuracion desde `settings` y difunde el aviso a
todos los backends habilitados. Se dispara en alertas (dispositivo nuevo, caida).

La configuracion se guarda en la tabla `settings` con el prefijo `notif_`.
"""
from __future__ import annotations

import html
import logging
import smtplib
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime
from email.mime.text import MIMEText
from typing import Callable, Optional

log = logging.getLogger("lanmanager.notifier")


def _as_bool(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on", "si")


# Un fallo asi no lo arregla reintentar mas tarde: es la configuracion.
_DEFINITIVOS = ("HTTP 400", "HTTP 401", "HTTP 403", "HTTP 404", "Authentication", "535")

_MOTIVOS = {
    "telegram": (("HTTP 401", "El código del bot no es válido. Cópialo otra vez de @BotFather."),
                 ("HTTP 404", "El código del bot no es válido. Cópialo otra vez de @BotFather."),
                 ("HTTP 400", "Telegram no encuentra ese chat. Escríbele algo al bot desde tu cuenta y revisa "
                              "el número del chat."),
                 ("HTTP 403", "Bloqueaste al bot o lo sacaste del grupo. Vuelve a escribirle.")),
    "ntfy": (("HTTP 403", "Ese canal está protegido: elige otro nombre."),
             ("HTTP 404", "La dirección del servidor de ntfy no es correcta."),
             ("HTTP 400", "El nombre del canal no es válido: usa letras, números y guiones.")),
    "email": (("535", "El correo rechazó el usuario o la contraseña. Gmail y Outlook piden una contraseña de "
                      "aplicación."),
              ("Authentication", "El correo rechazó el usuario o la contraseña. Gmail y Outlook piden una "
                                 "contraseña de aplicación."),
              ("getaddrinfo", "No se encuentra el servidor de correo: revisa su nombre.")),
}


def motivo(backend: str, detalle: str) -> str:
    """El fallo de un canal en palabras, con lo que hay que corregir."""
    for pista, texto in _MOTIVOS.get(backend, ()):
        if pista in detalle:
            return texto
    if "HTTP 429" in detalle:
        return "El servicio pide ir más despacio: se reintentará con el próximo aviso."
    if detalle.startswith("HTTP 5"):
        return "El servicio está fallando ahora; no es tu configuración."
    return "No se pudo conectar con el servicio. Comprueba que esta PC tiene internet."


class Notifier(ABC):
    name = "base"
    # Bytes que caben en un mensaje; None = sin limite. Lo que pase de ahi se pierde
    # (Telegram, ntfy), asi que los atrasados se mandan en tandas que quepan.
    max_bytes: Optional[int] = None

    @abstractmethod
    def send(self, title: str, message: str) -> tuple[bool, str]:
        ...


class TelegramNotifier(Notifier):
    name = "telegram"
    max_bytes = 3400

    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = chat_id

    def send(self, title: str, message: str) -> tuple[bool, str]:
        try:
            import requests
            url = f"https://api.telegram.org/bot{self.token}/sendMessage"
            # HTML y no Markdown: un «_» o un «*» en el nombre de un equipo
            # (PC_SALA) hacia que Telegram rechazara el aviso entero.
            text = f"<b>{html.escape(title, quote=False)}</b>\n{html.escape(message[:3500], quote=False)}"
            r = requests.post(url, json={"chat_id": self.chat_id, "text": text,
                                         "parse_mode": "HTML"}, timeout=10)
            return (r.ok, f"HTTP {r.status_code}")
        except Exception as exc:
            # El texto del error trae la URL, y la URL lleva el token.
            return (False, str(exc).replace(self.token, "***"))


class NtfyNotifier(Notifier):
    name = "ntfy"
    max_bytes = 3800

    def __init__(self, server: str, topic: str):
        self.server = (server or "https://ntfy.sh").rstrip("/")
        self.topic = topic

    def send(self, title: str, message: str) -> tuple[bool, str]:
        try:
            import requests
            r = requests.post(f"{self.server}/{self.topic}",
                              data=message.encode("utf-8"),
                              headers={"Title": title.encode("utf-8")}, timeout=10)
            return (r.ok, f"HTTP {r.status_code}")
        except Exception as exc:
            return (False, str(exc))


class SmtpNotifier(Notifier):
    name = "email"

    def __init__(self, host: str, port: int, user: str, password: str,
                 sender: str, recipient: str, use_tls: bool = True):
        self.host = host
        # Un puerto invalido guardado en settings (p. ej. 'abc' por un error de
        # tecleo) NO debe tumbar la construccion del backend: degrada a 587 en
        # vez de lanzar, para que GET/PUT /api/notifications y los avisos sigan
        # funcionando. La validacion dura (422) esta en la API. [control-CO4]
        try:
            self.port = int(str(port).strip()) if port not in (None, "") else 587
        except (TypeError, ValueError):
            self.port = 587
        self.user = user
        self.password = password
        self.sender = sender or user
        self.recipient = recipient
        self.use_tls = use_tls

    def send(self, title: str, message: str) -> tuple[bool, str]:
        try:
            msg = MIMEText(message, _charset="utf-8")
            msg["Subject"] = title
            msg["From"] = self.sender
            msg["To"] = self.recipient
            with smtplib.SMTP(self.host, self.port, timeout=15) as s:
                if self.use_tls:
                    s.starttls()
                if self.user:
                    s.login(self.user, self.password)
                s.sendmail(self.sender, [self.recipient], msg.as_string())
            return (True, "enviado")
        except Exception as exc:
            return (False, str(exc))


class NotificationManager:
    """Construye los backends desde settings y difunde a todos los habilitados.

    Dos refuerzos frente a una red inestable:

    * **Reintento con backoff acotado.** Un backend que falla se reintenta hasta
      `retries` veces mas, con una espera que se duplica (`backoff_base`,
      `backoff_base*2`, ...) con techo `backoff_max`. El numero de intentos y la
      espera total estan acotados: un backend caido no bloquea el aviso para
      siempre ni dispara reintentos infinitos.
    * **Deduplicacion.** El mismo aviso (titulo+mensaje) no se reenvia si ya se
      mando hace menos de `dedup_seconds`. Evita repetir la misma alerta en cada
      ronda de vigilancia. Desactivada por defecto (0); configurable.
    """

    def __init__(
        self,
        settings,
        *,
        retries: Optional[int] = None,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
        dedup_seconds: Optional[float] = None,
        sleeper: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.monotonic,
    ):
        self.settings = settings
        # Permite configurar sin tocar codigo: notif_retries / notif_dedup_seconds.
        self.retries = max(0, int(self._setting_num("retries", retries, 2)))
        self.backoff_base = max(0.0, float(backoff_base))
        self.backoff_max = max(self.backoff_base, float(backoff_max))
        self.dedup_seconds = max(0.0, float(self._setting_num("dedup_seconds", dedup_seconds, 0)))
        self._sleep = sleeper
        self._now = now
        self._last_sent: dict[tuple[str, str], float] = {}
        # Avisos que un canal no pudo sacar (sin internet, servicio caido): salen
        # juntos con el siguiente que si pase. {canal: [(hora, titulo, mensaje)]}
        self._pendientes: dict[str, list[tuple[datetime, str, str]]] = {}
        self._pendientes_lock = threading.Lock()

    MAX_PENDIENTES = 50

    def _reenviar_pendientes(self, backend: "Notifier") -> None:
        with self._pendientes_lock:
            cola = self._pendientes.pop(backend.name, [])
        if not cola:
            return
        tandas = self._tandas(cola, backend.max_bytes)
        titulo = ("Un aviso que no pudo salir a tiempo" if len(cola) == 1
                  else f"{len(cola)} avisos que no pudieron salir a tiempo")
        enviados = 0
        for i, (cuantos, texto) in enumerate(tandas, 1):
            parte = f" ({i} de {len(tandas)})" if len(tandas) > 1 else ""
            try:
                ok, _ = backend.send(titulo + parte, texto)
            except Exception:
                ok = False
            if not ok:
                break
            enviados += cuantos
        if enviados < len(cola):                # solo sale de la cola lo que llego
            with self._pendientes_lock:
                nueva = cola[enviados:] + self._pendientes.get(backend.name, [])
                self._pendientes[backend.name] = nueva[-self.MAX_PENDIENTES:]

    @staticmethod
    def _tandas(cola: list[tuple[datetime, str, str]], limite: Optional[int]) -> list[tuple[int, str]]:
        """[(cuantos avisos, texto)]: agrupados sin pasar de `limite` bytes por mensaje."""
        tandas: list[tuple[int, str]] = []
        for hora, titulo, mensaje in cola:
            uno = f"{hora:%d/%m %H:%M} · {titulo}\n{mensaje}"
            if tandas and (limite is None or len(f"{tandas[-1][1]}\n\n{uno}".encode()) <= limite):
                tandas[-1] = (tandas[-1][0] + 1, f"{tandas[-1][1]}\n\n{uno}")
            else:
                tandas.append((1, uno))
        return tandas

    def _guardar_pendiente(self, backend: "Notifier", title: str, message: str, detail: str) -> None:
        if any(pista in detail for pista in _DEFINITIVOS):
            return
        with self._pendientes_lock:
            cola = self._pendientes.setdefault(backend.name, [])
            cola.append((datetime.now(), title, message))
            del cola[:-self.MAX_PENDIENTES]

    def _setting_num(self, key: str, override, default):
        if override is not None:
            return override
        raw = self.settings.get(f"notif_{key}")
        if raw in (None, ""):
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    # Claves cuyo valor viaja cifrado en la base (ver db/secret_store.py).
    SECRETS = ("telegram_token", "smtp_password")

    def _cfg(self, key: str, default: str = "") -> str:
        if key in self.SECRETS:
            return self.settings.get_secret(f"notif_{key}", default)
        return self.settings.get(f"notif_{key}", default)

    def backends(self) -> list[Notifier]:
        out: list[Notifier] = []
        if _as_bool(self._cfg("telegram_enabled")):
            tok, chat = self._cfg("telegram_token"), self._cfg("telegram_chat_id")
            if tok and chat:
                out.append(TelegramNotifier(tok, chat))
        if _as_bool(self._cfg("ntfy_enabled")):
            topic = self._cfg("ntfy_topic")
            if topic:
                out.append(NtfyNotifier(self._cfg("ntfy_server", "https://ntfy.sh"), topic))
        if _as_bool(self._cfg("smtp_enabled")):
            host, to = self._cfg("smtp_host"), self._cfg("smtp_to")
            if host and to:
                out.append(SmtpNotifier(
                    host, self._cfg("smtp_port", "587"), self._cfg("smtp_user"),
                    self._cfg("smtp_password"), self._cfg("smtp_from"), to,
                    _as_bool(self._cfg("smtp_tls", "true")),
                ))
        return out

    @property
    def enabled(self) -> bool:
        return len(self.backends()) > 0

    def _send_with_retry(self, backend: "Notifier", title: str, message: str) -> dict:
        """Envia por un backend con reintentos y backoff acotados."""
        attempts = 0
        ok, detail = False, "sin intentos"
        for attempt in range(self.retries + 1):
            attempts = attempt + 1
            try:
                ok, detail = backend.send(title, message)
            except Exception as exc:
                ok, detail = False, str(exc)
            if ok:
                break
            log.warning("Notificacion via %s fallo (intento %d/%d): %s",
                        backend.name, attempts, self.retries + 1, detail)
            if attempt < self.retries:
                # Backoff exponencial con techo: espera acotada, nunca infinita.
                self._sleep(min(self.backoff_max, self.backoff_base * (2 ** attempt)))
        salida = {"backend": backend.name, "ok": ok, "detail": detail, "attempts": attempts}
        if not ok:
            salida["reason"] = motivo(backend.name, str(detail))
        return salida

    def notify(self, title: str, message: str, *, force: bool = False) -> list[dict]:
        """Envia a todos los backends habilitados. Nunca lanza; loguea fallos.

        Con `force=True` se ignora la deduplicacion (util para el boton de prueba).
        Devuelve una lista con el resultado por backend; si el aviso se suprimio
        por deduplicacion, devuelve [] (no se intento ningun envio).
        """
        signature = (title, message)
        if not force and self.dedup_seconds > 0:
            last = self._last_sent.get(signature)
            now = self._now()
            if last is not None and (now - last) < self.dedup_seconds:
                log.debug("Aviso duplicado suprimido (%.0fs < %.0fs): %s",
                          now - last, self.dedup_seconds, title)
                return []
            self._prune_dedup(now)

        results = []
        for backend in self.backends():
            result = self._send_with_retry(backend, title, message)
            results.append(result)
            if result["ok"]:
                self._reenviar_pendientes(backend)
            elif not force:
                self._guardar_pendiente(backend, title, message, str(result["detail"]))
        # Registrar la firma solo si se intento algun envio, para que un aviso sin
        # backends no "consuma" la ventana de deduplicacion.
        if results and self.dedup_seconds > 0:
            self._last_sent[signature] = self._now()
        return results

    def _prune_dedup(self, now: float) -> None:
        if len(self._last_sent) < 256:
            return
        horizon = now - self.dedup_seconds
        for key in [k for k, ts in self._last_sent.items() if ts < horizon]:
            self._last_sent.pop(key, None)

    def missing(self) -> dict[str, str]:
        """Canales activados a los que les falta un dato: {canal: que falta}.

        Sin esto el panel decia «Activo» de un Telegram sin token, que no avisa.
        """
        falta = {}
        listos = {b.name for b in self.backends()}
        for canal, clave, datos in (
                ("telegram", "telegram_enabled", (("telegram_token", "el código del bot"),
                                                  ("telegram_chat_id", "el número del chat"))),
                ("ntfy", "ntfy_enabled", (("ntfy_topic", "el nombre del canal"),)),
                ("email", "smtp_enabled", (("smtp_host", "el servidor"), ("smtp_to", "el destinatario")))):
            if _as_bool(self._cfg(clave)) and canal not in listos:
                falta[canal] = "Falta " + " y ".join(n for k, n in datos if not self._cfg(k))
        return falta

    def saved_secrets(self) -> dict[str, bool]:
        """Qué claves hay guardadas, sin decir ninguna: el panel dice «Ya está puesto» sin adivinarlo."""
        return {"telegram": bool(self._cfg("telegram_token")), "email": bool(self._cfg("smtp_password"))}

    def public_config(self) -> dict:
        """Config sin secretos, para mostrar en el dashboard.

        En email se devuelven host, port, user, from, to y tls (bool) para que el
        panel refleje lo guardado y no reenvie valores por defecto al recargar; la
        contrasena SMTP y el token de Telegram NUNCA salen de aqui. [contrato-CO6]
        """
        return {
            "telegram": {"enabled": _as_bool(self._cfg("telegram_enabled")),
                         "chat_id": self._cfg("telegram_chat_id")},
            "ntfy": {"enabled": _as_bool(self._cfg("ntfy_enabled")),
                     "server": self._cfg("ntfy_server", "https://ntfy.sh"),
                     "topic": self._cfg("ntfy_topic")},
            "email": {"enabled": _as_bool(self._cfg("smtp_enabled")),
                      "host": self._cfg("smtp_host"),
                      "port": self._cfg("smtp_port"),
                      "user": self._cfg("smtp_user"),
                      "from": self._cfg("smtp_from"),
                      "to": self._cfg("smtp_to"),
                      "tls": _as_bool(self._cfg("smtp_tls", "true"))},
        }
