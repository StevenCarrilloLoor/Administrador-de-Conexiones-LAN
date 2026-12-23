"""«Por revisar»: una sola cuenta para la portada, el filtro de Dispositivos y Seguridad (los de esta semana)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.security_review import por_revisar
from db.repositories import iso
from tests.test_router_y_seguridad import AHORA, fila


@pytest.mark.parametrize("dias,mas,cuenta", [
    (0, {}, True), (7, {}, True), (7.01, {}, False),
    (0, {"trust": "mio"}, False), (0, {"trust": "desconocido"}, False),
    # Ponerle nombre no dice de quién es: en Dispositivos sigue saliendo sin marcar.
    (0, {"custom_name": "Tele"}, True)])
def test_por_revisar_son_los_de_esta_semana_sin_marcar(dias, mas, cuenta):
    f = fila(1, "A4:00:00:00:00:01", "192.168.1.20", dias=dias, **{"trust": None, "custom_name": None, **mas})
    assert por_revisar(f, AHORA) is cuenta and por_revisar(f, AHORA, propia=True) is False


def test_sin_fecha_no_se_cuenta():
    assert por_revisar({"trust": None, "last_seen": None}, AHORA) is False


async def test_la_portada_dispositivos_y_seguridad_dicen_el_mismo_numero(client, app, seed, monkeypatch):
    from api.routers import devices
    monkeypatch.setattr(devices, "local_mac_addresses", lambda: frozenset({"A4:00:00:00:00:02"}))
    ids = [seed(app, mac=f"A4:00:00:00:00:{i:02X}", ip=f"192.168.1.{i}").device_id for i in range(10, 16)]
    hace = lambda d: iso(datetime.now(timezone.utc) - timedelta(days=d))  # noqa: E731
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (hace(6), ids[0]))
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (hace(8), ids[1]))
        c.execute("UPDATE devices SET trust = 'casa' WHERE id = ?", (ids[2],))
        c.execute("UPDATE devices SET custom_name = 'Tele', last_seen = ? WHERE id = ?", (hace(1), ids[3]))
        c.execute("UPDATE devices SET mac = 'A4:00:00:00:00:02' WHERE id = ?", (ids[4],))       # esta PC
    lista = (await client.get("/api/devices")).json()
    marcados = {d["id"] for d in lista if d["needs_review"]}
    assert marcados == {ids[0], ids[3], ids[5]}
    r = (await client.get("/api/security")).json()
    aviso = next(f for f in r["findings"] if f["key"] == "sin_revisar")
    assert r["needs_review"] == 3 and aviso["title"] == "3 equipos de esta semana por revisar"
    assert {d["device_id"] for d in aviso["to_review"]} == marcados
    # Dar por bueno el aviso no cambia cuántos faltan.
    await client.post("/api/security/accept", json={"key": "sin_revisar"})
    assert (await client.get("/api/security")).json()["needs_review"] == 3


async def test_marcar_de_quien_es_lo_saca_de_la_cuenta(client, app, seed):
    i = seed(app, mac="A4:00:00:00:00:10", ip="192.168.1.10").device_id
    assert (await client.get(f"/api/devices/{i}")).json()["needs_review"] is True
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET trust = 'mio' WHERE id = ?", (i,))
    assert (await client.get(f"/api/devices/{i}")).json()["needs_review"] is False
    assert (await client.get("/api/security")).json()["needs_review"] == 0
