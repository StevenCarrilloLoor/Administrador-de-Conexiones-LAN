"""«Marcar varios»: confianza y dueño en lote, con las reglas de uno en uno y lo que hace falta para deshacer."""
from __future__ import annotations

import pytest

import api.routers.devices as rutas


@pytest.fixture
async def tres(client, app, seed):
    ids = [seed(app, mac=f"A4:00:00:00:20:{n:02X}", ip=f"192.168.1.{n}").device_id for n in (21, 22, 23)]
    await client.patch(f"/api/devices/{ids[0]}", json={"trust": "visita", "owner": "Luis"})
    await client.patch(f"/api/devices/{ids[1]}", json={"trust": "casa", "device_group": "Sala"})
    return ids


async def _lote(client, accion, ids, **k):
    return await client.post("/api/devices/bulk", json={"action": accion, "device_ids": ids, **k})


async def _ver(client, ids, campo):
    return [(await client.get(f"/api/devices/{i}")).json()[campo] for i in ids]


@pytest.mark.parametrize("accion, valor, antes", [
    ("trust", "mio", ["visita", "casa", None]), ("owner", "Ana", ["Luis", None, None]),
    ("group", "Cuarto", [None, "Sala", None])])
async def test_marca_varios_y_devuelve_lo_que_habia(client, tres, accion, valor, antes):
    campo = "device_group" if accion == "group" else accion
    r = (await _lote(client, accion, tres, **{campo: valor})).json()
    assert r["succeeded"] == tres and r["failed"] == []
    assert await _ver(client, tres, campo) == [valor] * 3
    assert r["previous"] == [{"device_id": i, campo: a} for i, a in zip(tres, antes)]
    # «Deshacer»: una llamada por cada valor distinto; null se manda como "".
    for a in dict.fromkeys(antes):
        await _lote(client, accion, [p["device_id"] for p in r["previous"] if p[campo] == a], **{campo: a or ""})
    assert await _ver(client, tres, campo) == antes


@pytest.mark.parametrize("campo, valor", [("trust", " CASA "), ("trust", "jefe"), ("trust", ""),
                                          ("owner", "  Ana  "), ("owner", "   "), ("owner", "")])
async def test_un_valor_se_entiende_igual_que_de_uno_en_uno(client, tres, campo, valor):
    await client.patch(f"/api/devices/{tres[0]}", json={campo: valor})
    assert (await _lote(client, campo, tres[1:2], **{campo: valor})).status_code == 200
    uno, varios = await _ver(client, tres[:2], campo)
    assert uno == varios


@pytest.mark.parametrize("cuerpo", [{"trust": "x" * 21}, {"owner": "x" * 61}, {}])
async def test_lo_que_no_admite_de_uno_en_uno_tampoco_en_lote(client, tres, cuerpo):
    accion = next(iter(cuerpo), "trust")
    assert (await _lote(client, accion, tres, **cuerpo)).status_code == 422
    assert await _ver(client, tres, "trust") == ["visita", "casa", None]
    if cuerpo:
        assert (await client.patch(f"/api/devices/{tres[0]}", json=cuerpo)).status_code == 422


async def test_solo_cambia_el_campo_de_la_accion(client, tres):
    """Con los dos campos en la petición manda la acción: lo demás no se toca sin decirlo."""
    r = (await _lote(client, "trust", tres, trust="mio", owner="Ana", device_group="Otro")).json()
    assert await _ver(client, tres, "owner") == ["Luis", None, None]
    assert await _ver(client, tres, "device_group") == [None, "Sala", None]
    assert all(set(p) == {"device_id", "trust"} for p in r["previous"])


async def test_un_equipo_que_ya_no_existe_sale_como_fallido_y_no_en_lo_anterior(client, app, tres, monkeypatch):
    real = app.state.device_repo.update_meta
    # Se olvida entre que se mira y se guarda (otra ventana abierta).
    monkeypatch.setattr(app.state.device_repo, "update_meta",
                        lambda i, **k: None if i == tres[1] else real(i, **k))
    r = (await _lote(client, "trust", [*tres, 99999], trust="mio")).json()
    assert r["succeeded"] == [tres[0], tres[2]] == [p["device_id"] for p in r["previous"]]
    assert {f["device_id"]: f["reason"] for f in r["failed"]} == {
        99999: "El dispositivo ya no existe.", tres[1]: "El dispositivo ya no existe."}


async def test_vigilar_varios_dice_cuales_ya_lo_estaban(client, tres):
    await client.post(f"/api/devices/{tres[0]}/watch", json={"watched": True})
    r = (await _lote(client, "watch", tres)).json()
    assert r["previous"] == [{"device_id": i, "watched": i == tres[0]} for i in tres]


async def test_bloquear_no_promete_un_deshacer_que_no_sabe(client, tres):
    assert (await _lote(client, "unblock", tres)).json()["previous"] == []


async def test_queda_en_la_auditoria_como_de_uno_en_uno(client, tres, monkeypatch):
    apuntes = []
    monkeypatch.setattr(rutas, "audit", lambda que, **k: apuntes.append((que, k)))
    await _lote(client, "trust", tres, trust="mio")
    await _lote(client, "owner", tres, owner="Ana")
    assert [(q, k["kind"], k.get("trust"), k.get("owner")) for q, k in apuntes] == [
        ("bulk_action", "trust", "mio", None), ("bulk_action", "owner", None, "Ana")]
