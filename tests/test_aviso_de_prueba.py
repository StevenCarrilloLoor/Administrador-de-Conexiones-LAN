"""El aviso de prueba: lo que llega al móvil y lo que contesta la aplicación."""
from __future__ import annotations

from datetime import datetime

import pytest

from agent.notifier import NtfyNotifier


@pytest.fixture
async def enviados(client, app, monkeypatch):
    """Un canal de ntfy de mentira: `sale` decide si el envío llega. Nada sale a la red."""
    llegan = type("Llegan", (), {"textos": [], "sale": True})()

    def send(self, titulo, texto):
        llegan.textos.append((titulo, texto))
        return (True, "HTTP 200") if llegan.sale else (False, "HTTP 403")
    monkeypatch.setattr(NtfyNotifier, "send", send)
    monkeypatch.setattr(app.state.notifier, "_sleep", lambda s: None)      # sin esperar entre intentos
    await client.put("/api/notifications", json={"ntfy_enabled": True, "ntfy_topic": "canal-inventado"})
    return llegan


async def test_dice_de_quien_es_y_que_funciona(client, enviados):
    r = (await client.post("/api/notifications/test")).json()
    assert enviados.textos == [("Administrador LAN", "Aviso de prueba: los avisos funcionan.")]
    assert r["results"][0]["ok"] is True
    assert datetime.fromisoformat(r["sent_at"].replace("Z", "+00:00")).tzinfo is not None


async def test_si_no_llego_a_ningun_sitio_no_hay_hora_de_envio(client, enviados):
    enviados.sale = False
    r = (await client.post("/api/notifications/test")).json()
    assert r["results"][0]["ok"] is False and r["sent_at"] is None
    assert datetime.fromisoformat(r["tried_at"]).tzinfo is not None, "cuándo se intentó sí se sabe"
