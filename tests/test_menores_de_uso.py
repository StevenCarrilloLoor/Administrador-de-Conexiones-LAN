"""Arreglos menores de la auditoria de uso (22-dic-2026) en el servidor."""
from __future__ import annotations

import base64
import re
from pathlib import Path

import api.routers.devices as devices_router

RAIZ = Path(__file__).resolve().parent.parent


async def test_esta_pc_y_el_router_no_admiten_ninguna_regla(client, app, seed, monkeypatch):
    pc = seed(app, mac="A4:BB:CC:00:00:21", ip="192.168.0.21").device_id
    router = seed(app, mac="A4:BB:CC:00:00:01", ip="192.168.0.1").device_id
    otro = seed(app, mac="A4:BB:CC:00:00:22", ip="192.168.0.22").device_id
    monkeypatch.setattr(devices_router, "local_mac_addresses", lambda: frozenset({"A4:BB:CC:00:00:21"}))
    app.state.scanner._current_gateways = {"192.168.0.0/24": "A4:BB:CC:00:00:01"}
    horario = {"rule_type": "schedule", "schedule_start": "22:00", "schedule_end": "07:00"}

    r = await client.post(f"/api/devices/{pc}/block")
    assert r.status_code == 400 and "esta misma PC" in r.json()["detail"]
    for equipo, texto in ((pc, "esta misma PC"), (router, "es el router")):
        r = await client.post("/api/rules", json={**horario, "device_id": equipo})
        assert r.status_code == 400 and texto in r.json()["detail"]
    lote = (await client.post("/api/devices/bulk", json={"action": "block", "device_ids": [pc]})).json()
    assert "esta misma PC" in lote["failed"][0]["reason"]
    assert app.state.rule_repo.all() == [], "no queda ninguna regla pendiente para siempre"
    assert (await client.post("/api/rules", json={**horario, "device_id": otro})).status_code == 201


async def test_los_eventos_legibles_llevan_nombre_y_suceso(client, app, seed):
    dev = seed(app, mac="A4:BB:CC:00:00:23", ip="192.168.0.23").device_id
    app.state.device_repo.update_meta(dev, custom_name="Cámara patio", owner="Ana")
    app.state.event_repo.add(dev, "disconnected", detail="sin respuesta")
    r = await client.get("/api/export/events.csv?excel=1&legible=1")
    lineas = r.content.decode("utf-8-sig").splitlines()
    assert lineas[0] == "fecha;equipo;dueño;mac;suceso;detalle"
    caida = next(x for x in lineas if "Se desconectó" in x)
    assert "Cámara patio;Ana;A4:BB:CC:00:00:23;Se desconectó;sin respuesta" in caida
    assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d;", caida)


async def _previsualizar(client, texto):
    r = await client.post("/api/import/labels", json={
        "content_b64": base64.b64encode(texto.encode("utf-8")).decode()})
    assert r.status_code == 200, r.text
    return r.json()


async def test_la_confianza_se_entiende_como_la_escribe_una_persona(client, app, seed):
    for i in (31, 32, 33):
        seed(app, mac=f"A4:BB:CC:00:00:{i}", ip=f"192.168.0.{i}")
    r = await _previsualizar(client, "mac;confianza\nA4:BB:CC:00:00:31;Es mío\n"
                                     "A4:BB:CC:00:00:32;No lo conozco\nA4:BB:CC:00:00:33;vecino\n")
    assert [c["fields"]["trust"]["after"] for c in r["changes"]] == ["mio", "desconocido"]
    assert len(r["errors"]) == 1 and "«vecino»" in r["errors"][0]["reason"]


def test_los_textos_tratan_de_tu_y_llevan_tildes():
    """Ni vosotros ni voseo: el panel tutea."""
    malos = re.compile(r"\b(jugáis|compartís|vuestr[ao]s?|tenéis|podéis|[Ss]egui los|[Pp]odes|volve a|[Cc]ompletá|"
                       r"continuara|automaticamente\.|instalacion\.)\b")
    revisados = 0
    from panel import GUIONES
    for ruta in (*(f"dashboard/{g}" for g in GUIONES), "dashboard/index.html", "dashboard/login.js", "launcher.py"):
        for n, linea in enumerate((RAIZ / ruta).read_text(encoding="utf-8").splitlines(), 1):
            revisados += 1
            if not linea.strip().startswith(("#", "//", "/*", "*")):
                assert not malos.search(linea), f"{ruta}:{n}: {linea.strip()[:120]}"
    assert revisados > 3000
