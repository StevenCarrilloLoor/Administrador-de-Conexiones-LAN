"""«¿Se cayo la camara anoche y cuanto tiempo?»: GET /api/devices/{id}/absences."""
from __future__ import annotations

from datetime import timedelta

from test_presencia_diaria import MARCA, ROUTER, TV, _tramo, api_fija, iso  # noqa: F401


def hace(horas, segundos=0):
    return MARCA - timedelta(hours=horas, seconds=segundos)


def _equipo(st, visto):
    dev = st.device_repo.upsert_seen(TV.mac, TV.ip, None, None, None, False,
                                     seen_at=hace(72)).device_id
    st.daily_repo.set_gateways([(ROUTER.mac, dev)])
    with st.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (iso(visto), dev))
    return dev


async def test_una_caida_observada_dice_cuanto_duro(client, api_fija):  # noqa: F811
    st = api_fija.state
    dev = _equipo(st, hace(0, 5))
    tramo = _tramo(st.daily_repo, None, hace(20), extend=False)
    _tramo(st.daily_repo, tramo, hace(0, 10), extend=True)
    st.event_repo.add(dev, "connected", ts=hace(19))
    st.event_repo.add(dev, "disconnected", ts=hace(9))
    st.event_repo.add(dev, "connected", ts=hace(6))

    r = (await client.get(f"/api/devices/{dev}/absences?days=1")).json()

    primera = r["absences"][0]
    assert primera == {"from": hace(9).isoformat(), "to": hace(6).isoformat(),
                       "seconds": 3 * 3600, "unknown_seconds": 0,
                       "ongoing": False, "clipped": False}


async def test_las_horas_sin_mirar_se_cuentan_aparte(client, api_fija):  # noqa: F811
    """Con la app cerrada 6 de las 10 horas del hueco no se sabe si estaba."""
    st = api_fija.state
    dev = _equipo(st, hace(0, 5))
    primero = _tramo(st.daily_repo, None, hace(20), extend=False)
    _tramo(st.daily_repo, primero, hace(12), extend=True)
    segundo = _tramo(st.daily_repo, None, hace(6), extend=False)
    _tramo(st.daily_repo, segundo, hace(0, 10), extend=True)
    st.event_repo.add(dev, "connected", ts=hace(19))
    st.event_repo.add(dev, "disconnected", ts=hace(15))
    st.event_repo.add(dev, "connected", ts=hace(5))

    r = (await client.get(f"/api/devices/{dev}/absences?days=1")).json()

    assert r["absences"][0]["seconds"] == 10 * 3600
    assert r["absences"][0]["unknown_seconds"] == 6 * 3600


async def test_si_sigue_fuera_la_ausencia_esta_en_curso(client, api_fija):  # noqa: F811
    st = api_fija.state
    dev = _equipo(st, hace(2))
    tramo = _tramo(st.daily_repo, None, hace(20), extend=False)
    _tramo(st.daily_repo, tramo, hace(0, 10), extend=True)
    st.event_repo.add(dev, "connected", ts=hace(19))
    st.event_repo.add(dev, "disconnected", ts=hace(2))

    r = (await client.get(f"/api/devices/{dev}/absences?days=1")).json()

    assert r["absences"][0]["ongoing"] is True
    assert r["absences"][0]["seconds"] == 2 * 3600


async def test_un_equipo_que_no_existe_da_404(client, api_fija):  # noqa: F811
    assert (await client.get("/api/devices/999/absences")).status_code == 404
