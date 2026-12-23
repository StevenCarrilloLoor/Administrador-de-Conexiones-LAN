"""De un equipo de otra red no se sabe nada: ni «no se vio» en el resumen ni «no contesta» en Seguridad.

Sale de la revisión de la interfaz del 22-dic-2026: con la PC en otra red, el resumen daba por ausentes a los vigilados de
la de siempre, y Seguridad mandaba comprobar puertos de equipos a los que desde ahí no se llega.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.household import _lista, resumen_del_dia
from agent.interfaces import ActiveSubnet
from db.repositories import iso
from tests.test_casa_y_resumen import T0
from tests.test_puertos_dificiles import router  # noqa: F401  (fixture)
from tests.test_puertos_dificiles import OTRA_MAC as OTRO_ROUTER
from tests.test_puertos_segunda_revision import _con_puertos
from tests.test_revision_puertos import red  # noqa: F401  (fixture)
from tests.test_router_y_seguridad import fila, hacer

DESDE, CASA_MAC, OTRA_MAC = T0 - timedelta(hours=20), "A4:00:00:00:00:F1", "B8:00:00:00:00:F2"
CASA, OTRA = f"192.168.1.0/24@{CASA_MAC}", f"10.0.0.0/24@{OTRA_MAC}"


def vigilado(db, n, ip, *, puerta=CASA_MAC, visto=T0 - timedelta(days=3)):
    with db.connect() as c:
        i = c.execute("INSERT INTO devices (mac, ip, first_seen, last_seen, is_watched) VALUES (?, ?, ?, ?, 1)",
                      (f"A4:00:00:00:00:{n:02X}", ip, iso(T0 - timedelta(days=30)), iso(visto))).lastrowid
        if puerta:
            c.execute("INSERT INTO device_networks (device_id, gateway_mac) VALUES (?, ?)", (i, puerta))
    return i


def linea(db, *redes, clave="vigilados"):
    """El día entero mirando esas redes, una detrás de otra."""
    with db.connect() as c:
        paso = (T0 - DESDE) / max(1, len(redes))
        for k, red in enumerate(redes):
            c.execute("INSERT INTO scan_runs (started_at, last_cycle_at, networks) VALUES (?, ?, ?)",
                      (iso(DESDE + paso * k), iso(DESDE + paso * (k + 1)), red))
        filas = resumen_del_dia(c, desde=DESDE, hasta=T0, nombre=lambda i: f"Equipo {i}", internet=None)
    return next(((x["level"], x["text"]) for x in filas if x["key"] == clave), None)


# -- el resumen del día ------------------------------------------------------------------- #
def test_un_vigilado_de_otra_red_no_es_un_vigilado_que_no_se_vio(db):
    vigilado(db, 1, "192.168.1.9")
    assert linea(db, OTRA) == ("none", "No se sabe del vigilado Equipo 1: no se miró su red en todo el día.")


def test_si_su_red_se_miro_aunque_fuera_un_rato_si_se_dice(db):
    vigilado(db, 1, "192.168.1.9")
    assert linea(db, OTRA, CASA) == ("info", "Vigilados que no se vieron en todo el día: Equipo 1.")


def test_el_mismo_rango_con_otro_router_no_es_su_red(db):
    vigilado(db, 1, "192.168.1.9")
    assert linea(db, f"192.168.1.0/24@{OTRA_MAC}")[0] == "none"


def test_cada_uno_en_lo_suyo(db):
    vigilado(db, 1, "192.168.1.9")
    vigilado(db, 2, "10.0.0.7", puerta=OTRA_MAC)
    vigilado(db, 3, "10.0.0.8", puerta=OTRA_MAC, visto=T0)
    assert linea(db, OTRA) == ("info", "Vigilados que no se vieron en todo el día: Equipo 2. "
                                       "No se sabe de Equipo 1: no se miró su red.")


@pytest.mark.parametrize("n, dice", [(1, "El otro vigilado no se cayó"), (2, "Los otros 2 vigilados no se cayeron")])
def test_los_que_si_se_vieron_se_cuentan_sin_los_de_otra_red(db, n, dice):
    vigilado(db, 1, "192.168.1.9")
    vigilado(db, 2, "192.168.1.8")
    for k in range(n):
        vigilado(db, 3 + k, f"10.0.0.{7 + k}", puerta=OTRA_MAC, visto=T0)
    nivel, texto = linea(db, OTRA)
    assert nivel == "none" and texto.startswith("No se sabe de los vigilados Equipo 1 y Equipo 2: ") and dice in texto


def test_un_tramo_de_antes_de_guardar_las_redes_sigue_como_estaba(db):
    vigilado(db, 1, "192.168.1.9", puerta=None)
    assert linea(db, "") == ("info", "Vigilados que no se vieron en todo el día: Equipo 1.")


@pytest.mark.parametrize("ultimo, junta", [
    ("Inés", "Luis e Inés"), ("Hilda", "Luis e Hilda"), ("iPhone de Ana", "Luis y iPhone de Ana"), ("Hielo", "Luis y Hielo"),
    ("Ana", "Luis y Ana"), ("iMac", "Luis y iMac")])
def test_la_y_cambia_ante_el_sonido_i(ultimo, junta):
    assert _lista(["Luis", ultimo]) == junta


# -- Seguridad ----------------------------------------------------------------------------- #
def test_cada_equipo_de_un_hallazgo_dice_si_esta_en_otra_red():
    dos = [fila(i, f"A4:00:00:00:00:{i:02X}", f"192.168.1.{19 + i}", custom_type="Cámara IP") for i in (1, 2)]
    r = hacer(dos, {i: {"open_ports": [554]} for i in (1, 2)}, otra_red={2})
    assert [(d["device_id"], d["other_network"]) for g in r["groups"] for d in g["devices"]] == [(1, False), (2, True)]


@pytest.mark.parametrize("red, visto, lejos", [("192.168.1", 0, False), ("10.0.0", 3, True), ("10.0.0", 0, False)])
async def test_la_api_lo_sabe_por_la_red_de_esta_pc(app, client, seed, monkeypatch, red, visto, lejos):
    """Con la PC en 10.0.0.0/24, un equipo de 192.168.1.0/24 es de otra red, salvo que se le esté viendo ahora."""
    from api.routers import devices
    monkeypatch.setattr(devices, "_physical_subnets", lambda max_age=None: [
        ActiveSubnet(iface="Wi-Fi", local_ip=f"{red}.5", cidr=f"{red}.0/24", gateway=f"{red}.1", host_count=254)])
    seed(app, mac="A4:00:00:00:00:01", ip="192.168.1.20")
    with app.state.db.connect() as c:
        i = c.execute("SELECT id FROM devices").fetchone()["id"]
        if visto:
            c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (iso(datetime.now(timezone.utc) - timedelta(days=visto)), i))
    app.state.profile_repo.upsert(i, open_ports=[23])
    r = (await client.get("/api/security")).json()
    assert [d["other_network"] for g in r["groups"] for d in g["devices"] if d["device_id"] == i] == [lejos]


async def test_puertos_lo_dice_igual_que_seguridad(client, app, red, router):  # noqa: F811
    await _con_puertos(client, app, red, 23)

    async def dice():
        return {ruta: [d["other_network"] for g in (await client.get(ruta)).json()["groups"] for d in g["devices"] if d["device_id"] == red]
                for ruta in ("/api/ports", "/api/security")}
    assert await dice() == {"/api/ports": [False], "/api/security": [False]}
    router.update(escaner=OTRO_ROUTER, arp=OTRO_ROUTER)   # la PC pasa a otra red con las mismas direcciones
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ?", (iso(datetime.now(timezone.utc) - timedelta(hours=2)),))
    assert (await dice())["/api/ports"] == [True]


# -- la portada ----------------------------------------------------------------------------- #
async def test_la_portada_sabe_cuanto_se_miro_en_24_horas(app, client):
    assert (await client.get("/api/overview")).json()["looked_24h_pct"] == 0
    ahora = datetime.now(timezone.utc)
    with app.state.db.connect() as c:
        c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)", (iso(ahora - timedelta(hours=6)), iso(ahora)))
    assert (await client.get("/api/overview")).json()["looked_24h_pct"] == 25
