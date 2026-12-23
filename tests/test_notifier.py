"""Tests del gestor de notificaciones (Fase 3), con los backends mockeados."""
import pytest

from agent.notifier import (
    NotificationManager,
    NtfyNotifier,
    SmtpNotifier,
    TelegramNotifier,
    _as_bool,
    motivo,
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


# -- avisos que no se pierden, fallos en palabras y el token fuera del registro -------------
@pytest.fixture
def ntfy(db, monkeypatch):
    """Un canal ntfy cuya red se puede cortar: `estado["r"]` es lo que contesta."""
    s = SettingsRepository(db)
    s.set("notif_ntfy_enabled", "true")
    s.set("notif_ntfy_topic", "t")
    estado = {"r": (True, "HTTP 200"), "enviados": []}

    def enviar(self, titulo, mensaje):
        if estado["r"][0]:
            estado["enviados"].append((titulo, mensaje))
        return estado["r"]
    monkeypatch.setattr(NtfyNotifier, "send", enviar)
    estado["nm"] = NotificationManager(s, sleeper=lambda _s: None)
    return estado


def test_lo_que_no_pudo_salir_sale_junto_al_volver_la_red(ntfy):
    ntfy["r"] = (False, "Connection refused")
    ntfy["nm"].notify("Cayó la cámara", "a las 3")
    ntfy["nm"].notify("Cayó la tele", "a las 4")
    ntfy["r"] = (True, "HTTP 200")
    ntfy["nm"].notify("Volvió internet", "ya")
    titulos = [t for t, _ in ntfy["enviados"]]
    assert titulos == ["Volvió internet", "2 avisos que no pudieron salir a tiempo"]
    assert "Cayó la cámara" in ntfy["enviados"][1][1] and "a las 4" in ntfy["enviados"][1][1]
    ntfy["nm"].notify("Otro", "x")
    assert len(ntfy["enviados"]) == 3                      # no se repiten


def test_lo_pendiente_sobrevive_a_otro_fallo_y_esta_acotado(ntfy):
    ntfy["r"] = (False, "timeout")
    for n in range(60):
        ntfy["nm"].notify(f"aviso {n}", "x")
    cola = ntfy["nm"]._pendientes["ntfy"]
    assert len(cola) == 50 and cola[0][1] == "aviso 10" and cola[-1][1] == "aviso 59"


def test_un_fallo_de_configuracion_no_se_guarda_para_luego(ntfy):
    ntfy["r"] = (False, "HTTP 403")
    r = ntfy["nm"].notify("a", "b")
    assert ntfy["nm"]._pendientes.get("ntfy") in (None, []) and "protegido" in r[0]["reason"]


def test_la_prueba_no_deja_pendientes(ntfy):
    ntfy["r"] = (False, "timeout")
    assert "internet" in ntfy["nm"].notify("prueba", "x", force=True)[0]["reason"]
    assert not ntfy["nm"]._pendientes


def test_el_token_de_telegram_no_sale_en_el_error(monkeypatch):
    import sys

    def falla(url, **_k):
        raise ConnectionError(f"Max retries exceeded with url: {url}")
    monkeypatch.setitem(sys.modules, "requests", type("R", (), {"post": staticmethod(falla)}))
    ok, detalle = TelegramNotifier("123:ABC", "999").send("t", "m")
    assert ok is False and "ABC" not in detalle and "***" in detalle


def test_telegram_admite_nombres_con_signos(monkeypatch):
    import sys
    enviado = {}

    def post(url, json=None, timeout=None):
        enviado.update(json)
        return type("X", (), {"ok": True, "status_code": 200})()
    monkeypatch.setitem(sys.modules, "requests", type("R", (), {"post": staticmethod(post)}))
    TelegramNotifier("1", "2").send("PC_SALA *caída*", "<b> & co")
    assert enviado["parse_mode"] == "HTML"
    assert enviado["text"] == "<b>PC_SALA *caída*</b>\n&lt;b&gt; &amp; co"


def test_un_canal_activado_a_medias_dice_que_le_falta(db):
    s = SettingsRepository(db)
    nm = NotificationManager(s)
    assert nm.missing() == {}
    s.set("notif_telegram_enabled", "true")
    s.set("notif_telegram_chat_id", "9")
    assert nm.missing() == {"telegram": "Falta el código del bot"}


@pytest.mark.parametrize("canal, detalle, parte", [
    ("telegram", "HTTP 401", "BotFather"), ("telegram", "HTTP 400", "chat"),
    ("email", "(535, b'5.7.8 Username and Password not accepted')", "contraseña de aplicación"),
    ("ntfy", "HTTP 503", "no es tu configuración"), ("email", "timed out", "internet")])
def test_el_motivo_dice_que_corregir(canal, detalle, parte):
    assert parte in motivo(canal, detalle)
