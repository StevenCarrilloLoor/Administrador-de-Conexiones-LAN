"""Notificaciones desacopladas (Fase 3).

Interfaz `Notifier` con tres backends: Telegram, email (SMTP) y ntfy. Un
`NotificationManager` lee la configuracion desde `settings` y difunde el aviso a
todos los backends habilitados. Se dispara en alertas (dispositivo nuevo, caida).

La configuracion se guarda en la tabla `settings` con el prefijo `notif_`.
"""
from __future__ import annotations

import logging
import smtplib
import time
from abc import ABC, abstractmethod
from email.mime.text import MIMEText
from typing import Callable, Optional

log = logging.getLogger("lanmanager.notifier")


def _as_bool(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on", "si")


class Notifier(ABC):
    name = "base"

    @abstractmethod
    def send(self, title: str, message: str) -> tuple[bool, str]:
        ...


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = chat_id

    def send(self, title: str, message: str) -> tuple[bool, str]:
        try:
            import requests
            url = f"https://api.telegram.org/bot{self.token}/sendMessage"
            text = f"*{title}*\n{message}"
            r = requests.post(url, json={"chat_id": self.chat_id, "text": text,
                                         "parse_mode": "Markdown"}, timeout=10)
            return (r.ok, f"HTTP {r.status_code}")
        except Exception as exc:
            return (False, str(exc))


class NtfyNotifier(Notifier):
    name = "ntfy"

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
        return {"backend": backend.name, "ok": ok, "detail": detail, "attempts": attempts}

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

        results = [self._send_with_retry(b, title, message) for b in self.backends()]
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
