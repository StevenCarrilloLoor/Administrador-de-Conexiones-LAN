"""Tests del gestor de notificaciones (Fase 3), con los backends mockeados."""
from agent.notifier import (
    NotificationManager,
    NtfyNotifier,
    SmtpNotifier,
    TelegramNotifier,
    _as_bool,
)
from db.repositories import SettingsRepository


def test_as_bool():
    assert _as_bool("true") and _as_bool("1") and _as_bool("si") and _as_bool("on")
    assert not _as_bool("false") and not _as_bool("0") and not _as_bool("")


def test_manager_disabled_by_default(db):
    nm = NotificationManager(SettingsRepository(db))
    assert nm.enabled is False
    assert nm.backends() == []
    # notify() no falla aunque no haya backends
    assert nm.notify("t", "m") == []


def test_backends_built_from_settings(db):
    s = SettingsRepository(db)
    s.set("notif_telegram_enabled", "true")
    s.set("notif_telegram_token", "123:ABC")
    s.set("notif_telegram_chat_id", "999")
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "mi-red")
    nm = NotificationManager(s)
    names = {b.name for b in nm.backends()}
    assert names == {"telegram", "ntfy"}
    assert nm.enabled is True


def test_backend_incomplete_is_skipped(db):
    s = SettingsRepository(db)
    s.set("notif_telegram_enabled", "true")  # sin token ni chat_id
    nm = NotificationManager(s)
    assert nm.backends() == []


def test_public_config_hides_secrets(db):
    s = SettingsRepository(db)
    s.set("notif_telegram_enabled", "true")
    s.set("notif_telegram_token", "SECRETO")
    s.set("notif_telegram_chat_id", "999")
    cfg = NotificationManager(s).public_config()
    # el token NO debe aparecer en la config publica
    assert "SECRETO" not in str(cfg)
    assert cfg["telegram"]["chat_id"] == "999"


def test_notify_aggregates_backend_results(db, monkeypatch):
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    nm = NotificationManager(s)
    monkeypatch.setattr(NtfyNotifier, "send", lambda self, t, m: (True, "HTTP 200"))
    res = nm.notify("titulo", "cuerpo")
    assert len(res) == 1
    assert res[0]["backend"] == "ntfy" and res[0]["ok"] is True
    assert res[0]["detail"] == "HTTP 200" and res[0]["attempts"] == 1


def test_notify_survives_backend_exception(db, monkeypatch):
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    nm = NotificationManager(s, sleeper=lambda _s: None)  # sin esperas reales

    def boom(self, t, m):
        raise RuntimeError("sin red")
    monkeypatch.setattr(NtfyNotifier, "send", boom)
    res = nm.notify("t", "m")
    assert res[0]["ok"] is False  # no propaga la excepcion


def test_reintento_con_backoff_acotado(db, monkeypatch):
    """Un backend que falla se reintenta un numero ACOTADO de veces, con esperas
    que crecen pero tienen techo (nunca reintentos ni esperas infinitas)."""
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    esperas: list[float] = []
    nm = NotificationManager(s, retries=3, backoff_base=0.5, backoff_max=1.0,
                             sleeper=esperas.append)
    intentos = {"n": 0}

    def siempre_falla(self, t, m):
        intentos["n"] += 1
        return (False, "HTTP 500")
    monkeypatch.setattr(NtfyNotifier, "send", siempre_falla)
    res = nm.notify("t", "m")
    assert intentos["n"] == 4                 # 1 inicial + 3 reintentos
    assert res[0]["ok"] is False and res[0]["attempts"] == 4
    assert esperas == [0.5, 1.0, 1.0]         # backoff con techo en 1.0


def test_reintento_se_detiene_al_primer_exito(db, monkeypatch):
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    nm = NotificationManager(s, retries=5, sleeper=lambda _s: None)
    intentos = {"n": 0}

    def falla_una_vez(self, t, m):
        intentos["n"] += 1
        return (intentos["n"] >= 2, "ok" if intentos["n"] >= 2 else "temporal")
    monkeypatch.setattr(NtfyNotifier, "send", falla_una_vez)
    res = nm.notify("t", "m")
    assert res[0]["ok"] is True and res[0]["attempts"] == 2


def test_deduplicacion_suprime_el_mismo_aviso(db, monkeypatch):
    reloj = {"t": 1000.0}
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    enviados = {"n": 0}
    nm = NotificationManager(s, dedup_seconds=120, now=lambda: reloj["t"],
                             sleeper=lambda _s: None)

    def cuenta(self, t, m):
        enviados["n"] += 1
        return (True, "HTTP 200")
    monkeypatch.setattr(NtfyNotifier, "send", cuenta)

    assert nm.notify("ALERTA", "spoof") != []       # primero: se envia
    assert nm.notify("ALERTA", "spoof") == []        # repetido dentro de 120s: suprimido
    assert enviados["n"] == 1
    # force ignora la deduplicacion (boton de prueba).
    assert nm.notify("ALERTA", "spoof", force=True) != []
    assert enviados["n"] == 2
    # Pasada la ventana, vuelve a enviarse.
    reloj["t"] += 121
    assert nm.notify("ALERTA", "spoof") != []
    assert enviados["n"] == 3
    # Un mensaje distinto nunca se deduplica contra otro.
    assert nm.notify("ALERTA", "otro") != []
    assert enviados["n"] == 4


def test_retries_y_dedup_configurables_por_settings(db):
    s = SettingsRepository(db)
    s.set("notif_retries", "4")
    s.set("notif_dedup_seconds", "300")
    nm = NotificationManager(s)
    assert nm.retries == 4
    assert nm.dedup_seconds == 300.0


def test_telegram_send_builds_request(monkeypatch):
    calls = {}

    class FakeResp:
        ok = True
        status_code = 200

    def fake_post(url, json=None, timeout=None):
        calls["url"] = url
        calls["json"] = json
        return FakeResp()

    # send() hace `import requests` internamente; inyectamos un modulo falso
    # via sys.modules (monkeypatch.setitem lo restaura al terminar el test).
    import sys
    fake_requests = type("R", (), {"post": staticmethod(fake_post)})
    monkeypatch.setitem(sys.modules, "requests", fake_requests)
    ok, detail = TelegramNotifier("123:ABC", "999").send("Hola", "Mundo")
    assert ok is True
    assert "bot123:ABC/sendMessage" in calls["url"]
    assert calls["json"]["chat_id"] == "999"
