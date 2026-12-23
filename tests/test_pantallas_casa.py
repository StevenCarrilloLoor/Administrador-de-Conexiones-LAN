"""«En casa», el resumen del dia y el consumo: lo que piden sus pantallas nuevas. Sin red."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.household import DigestService, PeopleService, mirando_desde, resumen_del_dia, ultima_mirada
from db.repositories import DailyPresenceRepository, iso
from test_casa_api import con_router  # noqa: F401
from test_casa_y_resumen import T0, Casa, digest

UTC = timezone.utc
SIN_CORTES = {"outages": 0, "down_seconds": 0, "coverage_pct": 100}


def tramo(db, desde, hasta):
    with db.connect() as c:
        c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)", (iso(desde), iso(hasta)))


# -- quien esta en casa ------------------------------------------------------------- #
def abrir(repos, *, abierta=None, mira=None, vista=None, ahora=T0, **movil):
    """PeopleService con el movil de Ana dormido desde hace tres horas."""
    fila = {"id": 1, "owner": "Ana", "effective_type": "Movil", "online": False, "name": "Teléfono de Ana",
            "last_seen": iso(T0 - timedelta(hours=3)), "presence_unknown": None, **movil}
    return PeopleService(repos["set"], filas=lambda: [fila], mirando=lambda t: mira, vista=lambda: vista,
                         abierta=abierta, now=lambda: ahora, local_tz=UTC)


def test_con_la_app_recien_abierta_se_dice_a_que_hora_se_abrio(repos):
    s = abrir(repos, abierta=T0 - timedelta(minutes=5), mira=T0 - timedelta(minutes=4), vista=T0)
    assert s.tick()[0]["reason"] == "No se sabe: la app se abrió hace menos de 15 minutos."
    m = s.mirada()
    assert m["text"] == "La app se abrió a las 19:55. En unos minutos se sabrá."
    assert m["opened_at"] == iso(T0 - timedelta(minutes=5)) and m["settled"] is False


def test_si_no_se_cerro_se_dice_que_volvio_a_mirar(repos):
    """La PC despierta: la app seguia abierta desde la manana."""
    s = abrir(repos, abierta=T0 - timedelta(hours=9), mira=T0 - timedelta(minutes=6), vista=T0)
    assert s.tick()[0]["reason"] == "No se sabe: la app volvió a mirar la red hace menos de 15 minutos."
    assert s.mirada()["text"] == "La app volvió a mirar la red a las 19:54. En unos minutos se sabrá."


@pytest.mark.parametrize("vista, desde", [(T0 - timedelta(hours=2), "las 18:00"),
                                          (T0 - timedelta(hours=22), "ayer a las 22:00")])
def test_sin_mirar_la_red_se_dice_desde_cuando(repos, vista, desde):
    s = abrir(repos, abierta=T0 - timedelta(days=3), vista=vista, presence_unknown="la app no escanea la red")
    p = s.tick()[0]
    assert p["state"] is None and p["reason"] == f"No se sabe: la red no se mira desde {desde}."
    m = s.mirada()
    assert m["text"] == f"La red no se mira desde {desde}." and m["since"] is None and m["last_look"] == iso(vista)


def test_recien_abierta_y_sin_escanear_no_se_culpa_a_la_red(repos):
    s = abrir(repos, abierta=T0 - timedelta(minutes=1), vista=T0 - timedelta(hours=5))
    assert "se abrió hace menos de 15 minutos" in s.tick()[0]["reason"]
    assert s.mirada()["text"].startswith("La app se abrió a las 19:59.")
    sin_nada = abrir(repos, abierta=T0 - timedelta(hours=1))
    assert sin_nada.tick()[0]["reason"] == "No se sabe: la red todavía no se ha mirado."


def test_asentada_no_hay_nada_que_explicar(repos):
    s = abrir(repos, abierta=T0 - timedelta(hours=9), mira=T0 - timedelta(hours=9), vista=T0)
    assert s.mirada() == {"since": iso(T0 - timedelta(hours=9)), "last_look": iso(T0),
                          "opened_at": iso(T0 - timedelta(hours=9)), "settled": True, "text": None}


def test_a_los_quince_minutos_justos_todavia_no(repos):
    s = abrir(repos, abierta=T0 - timedelta(minutes=15), mira=T0 - timedelta(minutes=15), vista=T0)
    assert s.mirada()["settled"] is False and s.tick()[0]["state"] is None


def test_la_app_apunta_sola_a_que_hora_se_abrio(repos):
    s = PeopleService(repos["set"], filas=list, mirando=lambda t: None, now=lambda: T0)
    assert s.mirada()["opened_at"] == iso(T0)


def test_por_que_movil_se_sabe(repos):
    c = Casa(repos)
    c.movil["name"] = "Teléfono de Ana"
    c.filas += [{"id": 2, "owner": "Ana", "effective_type": "Reloj", "online": False, "name": "Reloj de Ana",
                 "last_seen": iso(T0), "presence_unknown": None},
                {"id": 3, "owner": "Ana", "effective_type": "Smart TV", "online": True, "name": "Tele",
                 "last_seen": iso(T0), "presence_unknown": None}]
    assert c.svc.tick()[0]["phones"] == [{"id": 1, "name": "Teléfono de Ana", "online": True},
                                         {"id": 2, "name": "Reloj de Ana", "online": False}]


def test_quien_no_tiene_movil_a_su_nombre_lo_dice(repos):
    c = Casa(repos)
    c.movil["effective_type"] = "Smart TV"
    p = c.svc.tick()[0]
    assert p["reason"] == "Ningún móvil ni reloj está a su nombre." and p["phones"] == []


def test_el_aviso_dice_en_linea(repos):
    c = Casa(repos)
    c.svc.tick()
    c.pasar(30, dentro=False)
    c.ahora += timedelta(hours=3)
    c.abierta = c.ahora
    c.pasar(1, dentro=True)
    assert c.avisos[-1] == ("Ana está en casa", "Su móvil está en línea. Pudo llegar antes: la app no miraba.")


def test_ultima_mirada(db):
    assert ultima_mirada(db) is None
    tramo(db, T0 - timedelta(hours=9), T0 - timedelta(hours=5))
    tramo(db, T0 - timedelta(hours=2), T0)
    assert ultima_mirada(db) == T0


# -- un tramo de escaneo nuevo no siempre es una interrupcion ------------------------------ #
CASA, OTRA = "192.168.1.0/24@3C:5A:10:00:00:01", "192.168.1.0/24@3C:5A:10:00:00:02"
CASA_Y_VPN = f"10.8.0.0/24,{CASA}"


def escanear(db, *ciclos):
    """Ciclos seguidos, como los apunta el escaner: (minutos desde T0, redes que vio)."""
    repo, tramo_id, previo = DailyPresenceRepository(db), None, None
    for minuto, redes in ciclos:
        t = T0 + timedelta(minutes=minuto)
        tramo_id = repo.touch_run(tramo_id, t, extend=previo is not None, networks=redes, since=previo)
        previo = t
    return previo


@pytest.mark.parametrize("cambio", [CASA_Y_VPN, "", "192.168.1.0/24"])
def test_encender_una_vpn_no_es_dejar_de_mirar(db, cambio):
    """Se abria otro tramo y «En casa» decia «la app volvió a mirar hace menos de 15 minutos» cada vez."""
    fin = escanear(db, (0, CASA), (60, CASA), (61, cambio), (62, CASA), (63, CASA))
    assert mirando_desde(db, fin) == T0
    abierta = T0 - timedelta(minutes=1)
    assert "sin_mirar" not in lineas(db, desde=T0, hasta=fin, ahora=fin, mirada=mirada(T0, abierta, fin))


def test_pasar_por_otra_casa_si_es_dejar_de_mirar_esta(db):
    fin = escanear(db, (0, CASA), (60, CASA), (61, OTRA), (90, OTRA), (91, CASA), (95, CASA))
    assert mirando_desde(db, fin) == T0 + timedelta(minutes=90), "de esta casa no se supo nada en media hora"
    assert mirando_desde(db, fin + timedelta(minutes=30)) is None


def test_media_hora_sin_ver_la_mac_del_router_sigue_siendo_esta_casa(db):
    fin = escanear(db, (0, CASA), (60, CASA), (61, "192.168.1.0/24"), (90, "192.168.1.0/24"), (91, CASA))
    assert mirando_desde(db, fin) == T0


@pytest.mark.parametrize("una, otra", [(CASA, "192.168.1.0/24"), ("192.168.1.0/24", CASA)])
def test_sin_ver_la_mac_del_router_no_se_junta_con_otra_casa(db, una, otra):
    """Las dos usan el mismo rango: en cuanto un tramo dice que router era, manda ese."""
    fin = escanear(db, (0, OTRA), (60, OTRA), (61, una), (90, una), (91, otra), (95, otra))
    assert mirando_desde(db, fin) == T0 + timedelta(minutes=60)


def test_con_la_app_cerrada_un_rato_se_empieza_a_contar_de_nuevo(db):
    escanear(db, (-300, CASA), (-40, CASA))
    fin = escanear(db, (-30, CASA), (0, CASA))
    assert mirando_desde(db, fin) == T0 - timedelta(minutes=30)


def test_el_rato_cerrada_se_dice_aunque_luego_se_abriera_otro_tramo(db):
    """Solo se comparaban los dos ultimos tramos: al encender una VPN desaparecia de «Resumen de hoy»."""
    tramo(db, T0 - timedelta(hours=12), T0 - timedelta(minutes=123))
    fin = escanear(db, (-36, CASA), (-20, CASA), (-19, CASA_Y_VPN), (0, CASA_Y_VPN))
    desde, abierta = T0 - timedelta(minutes=36), T0 - timedelta(minutes=37)
    assert lineas(db, hasta=fin, mirada=mirada(desde, abierta))["sin_mirar"][1] == (
        "La app estuvo cerrada de 17:57 a 19:24: de ese rato no se sabe nada.")


def test_se_cuenta_el_ultimo_hueco_que_importa_aunque_haya_otro_corto_despues(db):
    tramo(db, T0 - timedelta(hours=12), T0 - timedelta(hours=6))
    tramo(db, T0 - timedelta(hours=4), T0 - timedelta(hours=1))
    tramo(db, T0 - timedelta(minutes=55), T0)
    assert lineas(db, mirada=mirada(T0 - timedelta(minutes=55), T0 - timedelta(hours=20)))["sin_mirar"][1] == (
        "La red no se miró de 14:00 a 16:00: de ese rato no se sabe nada.")


# -- resumen del dia -------------------------------------------------------------------- #
def lineas(db, *, internet=SIN_CORTES, desde=T0 - timedelta(hours=20), hasta=T0, **kw):
    with db.connect() as c:
        return {x["key"]: (x["level"], x["text"]) for x in resumen_del_dia(
            c, desde=desde, hasta=hasta, nombre=lambda i: f"Equipo {i}", internet=internet, tz=UTC, **kw)}


def test_un_corte_en_marcha_va_como_grave_y_hasta_ahora(db):
    corte = {"outages": 2, "down_seconds": 900, "coverage_pct": 100}
    assert lineas(db, internet=corte)["internet"] == ("warn", "Internet se cortó 2 veces, 15 min en total.")
    assert lineas(db, internet={**corte, "ongoing": True})["internet"] == (
        "bad", "Internet se cortó 2 veces, 15 min hasta ahora.")


@pytest.mark.parametrize("n, texto", [(1, "1 riesgo alto"), (3, "3 riesgos altos")])
def test_seguridad_dice_riesgos_por_arreglar(db, n, texto):
    assert lineas(db, seguridad={"counts": {"alta": n}})["seguridad"] == ("bad", f"Seguridad: {texto} por arreglar.")


def test_la_velocidad_dice_a_que_hora_se_midio(db):
    with db.connect() as c:
        c.execute("INSERT INTO speed_tests (timestamp, network, download_mbps, upload_mbps, truncated)"
                  " VALUES (?, 'n', 212.3, 38.1, 0)", (iso(T0 - timedelta(minutes=115)),))
    assert lineas(db)["velocidad"] == (
        "info", "Última velocidad, hoy a las 18:05: 212 Mbps de bajada y 38 de subida.")
    ayer = lineas(db, ahora=T0 + timedelta(hours=5))["velocidad"][1]
    assert ayer.startswith("Última velocidad, ayer a las 18:05:"), "el resumen de madrugada es el de ayer"


def mirada(desde=None, abierta=None, ultima=T0):
    return {"since": iso(desde) if desde else None, "last_look": iso(ultima) if ultima else None,
            "opened_at": iso(abierta) if abierta else None}


def test_el_rato_con_la_app_cerrada_se_dice(db):
    tramo(db, T0 - timedelta(hours=12), T0 - timedelta(minutes=123))
    tramo(db, T0 - timedelta(minutes=36), T0)
    abierta, desde = T0 - timedelta(minutes=37), T0 - timedelta(minutes=36)
    assert lineas(db, mirada=mirada(desde, abierta))["sin_mirar"] == (
        "none", "La app estuvo cerrada de 17:57 a 19:24: de ese rato no se sabe nada.")
    # La misma app abierta desde antes: no estuvo cerrada, estuvo dormida la PC.
    assert lineas(db, mirada=mirada(desde, T0 - timedelta(hours=12)))["sin_mirar"][1].startswith(
        "La red no se miró de 17:57 a 19:24:")


def test_un_hueco_corto_o_de_otro_dia_no_ensucia_el_resumen(db):
    tramo(db, T0 - timedelta(hours=12), T0 - timedelta(hours=3))
    tramo(db, T0 - timedelta(hours=3) + timedelta(minutes=10), T0)
    desde = T0 - timedelta(hours=3) + timedelta(minutes=10)
    assert "sin_mirar" not in lineas(db, mirada=mirada(desde, desde))
    assert "sin_mirar" not in lineas(db), "sin saber si ahora mira, no se dice nada"


def test_un_silencio_dentro_del_margen_no_es_no_mirar(db):
    """Entre dos barridos siempre pasa un rato: no se puede decir que la red no se mira."""
    ultima = T0 - timedelta(minutes=14)
    tramo(db, T0 - timedelta(hours=12), ultima)
    assert "sin_mirar" not in lineas(db, mirada=mirada(None, T0 - timedelta(days=2), ultima))


def test_un_hueco_que_viene_de_ayer_se_cuenta_desde_medianoche(db):
    tramo(db, T0 - timedelta(hours=30), T0 - timedelta(hours=22))
    tramo(db, T0 - timedelta(hours=12), T0)
    desde = T0 - timedelta(hours=12)
    r = lineas(db, desde=T0.replace(hour=0), mirada=mirada(desde, desde))
    assert r["sin_mirar"][1].startswith("La app estuvo cerrada de 00:00 a 08:00:")


def test_si_ahora_no_se_mira_se_dice_desde_cuando(db):
    ultima = T0 - timedelta(hours=5, minutes=40)
    tramo(db, T0 - timedelta(hours=12), ultima)
    assert lineas(db, mirada=mirada(None, T0 - timedelta(days=2), ultima))["sin_mirar"] == (
        "none", "La red no se mira desde las 14:20: de ese rato no se sabe nada.")
    # Recien abierta, antes del primer barrido: ya se sabe que estuvo cerrada.
    assert lineas(db, mirada=mirada(None, T0, ultima))["sin_mirar"][1].startswith(
        "La app estuvo cerrada de 14:20 a 20:00:")


def test_el_resumen_dice_hasta_cuando_y_cuando_llega_el_proximo(repos):
    ahora = [T0]
    s, _ = digest(repos, ahora)
    r = s.hoy()
    assert r["until"] == iso(T0) and r["send"] == {"enabled": True, "time": "20:30",
                                                   "next": iso(T0 + timedelta(minutes=30))}
    ahora[0] = T0 + timedelta(minutes=45)
    assert s.hoy()["send"]["next"] == iso(ahora[0]), "ya toca: sale en la proxima vuelta"
    s.tick()
    assert s.hoy()["send"]["next"] == iso(T0 + timedelta(days=1, minutes=30))
    apagado, _ = digest(repos, ahora, daily_digest=False)
    assert apagado.hoy()["send"] == {"enabled": False, "time": "20:30", "next": None}


def test_el_primer_dia_dice_desde_que_hora_se_mira(repos):
    s, _ = digest(repos, [T0])
    assert s.hoy()["first_look"] is None
    repos["set"].set("presence_runs_since", iso(T0 - timedelta(minutes=12)))
    assert s.hoy()["first_look"] == iso(T0 - timedelta(minutes=12))
    otro, _ = digest(repos, [T0 + timedelta(days=1)])
    assert otro.hoy()["first_look"] is None, "ya no es el primer dia"


# -- por la API --------------------------------------------------------------------------- #
async def test_api_en_casa_trae_el_pie_y_de_quien_podria_ser(app, client, seed, con_router):  # noqa: F811
    for n, tipo in ((1, "Movil"), (2, "Movil"), (3, "PC"), (4, "Reloj")):
        seed(app, mac=f"AA:BB:CC:00:11:0{n}", ip=f"192.168.1.1{n}", hostname=f"equipo{n}")
    ids = {d["ip"]: d["id"] for d in (await client.get("/api/devices")).json()}
    for ip, tipo in (("192.168.1.11", "Movil"), ("192.168.1.12", "Movil"), ("192.168.1.13", "PC"),
                     ("192.168.1.14", "Reloj")):
        await client.patch(f"/api/devices/{ids[ip]}", json={"custom_type": tipo})
    await client.patch(f"/api/devices/{ids['192.168.1.11']}", json={"owner": "Ana", "custom_name": "Teléfono de Ana"})
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-12-01T10:00:00+00:00' WHERE id = ?", (ids["192.168.1.12"],))
    r = (await client.get("/api/people")).json()
    assert r["people"][0]["phones"] == [{"id": ids["192.168.1.11"], "name": "Teléfono de Ana", "online": True}]
    assert r["candidates"] == [ids["192.168.1.14"], ids["192.168.1.12"]], "primero los que estan en linea"
    assert r["note"].startswith("Un móvil dormido se desconecta a ratos: por eso esperamos 15 minutos")
    assert r["watching"]["opened_at"] and r["watching"]["text"].startswith("La app se abrió a las ")


async def test_api_resumen_con_un_corte_en_marcha(app, client):
    ahora = datetime.now(UTC)
    app.state.connectivity.monitor.repo.open_outage(
        network="n", cause="proveedor", started_at=ahora - timedelta(minutes=9), last_bad_at=ahora, last_ok_at=None)
    from api.routers.home import lineas_del_dia

    def internet(hasta):
        return next(x for x in lineas_del_dia(app.state, hasta - timedelta(hours=1), hasta) if x["key"] == "internet")
    assert internet(ahora)["level"] == "bad" and "hasta ahora" in internet(ahora)["text"]
    assert internet(ahora - timedelta(minutes=5))["level"] == "warn", "el resumen de ayer no habla de ahora"


async def test_el_consumo_distingue_apagado_sin_dato_y_todavia_no(app, client, con_router):  # noqa: F811
    async def disponible():
        r = (await client.get("/api/router/traffic?hours=1&buckets=12")).json()
        return r["enabled"], r["available"]
    assert await disponible() == (False, None)
    app.state.preferences.actualizar({"router_traffic": True})
    assert await disponible() == (True, None), "aun no se le ha preguntado"
    servicio = app.state.router_service
    servicio.muestrear()
    servicio.upnp._servicios[servicio.router_ip()] = {}
    assert await disponible() == (True, False)


async def test_un_router_que_anuncia_el_consumo_y_no_lo_da(app, client, con_router):  # noqa: F811
    """Se quedaba para siempre en «todavía no hay datos»: lo anuncia, pero no contesta al pedirselo."""
    async def disponible():
        return (await client.get("/api/router/traffic?hours=1&buckets=12")).json()["available"]
    app.state.preferences.actualizar({"router_traffic": True})
    servicio, con_router.bytes = app.state.router_service, ("", "")
    for _ in range(2):
        servicio.muestrear()
        assert await disponible() is None, "un silencio suelto no lo dice"
    servicio.muestrear()
    assert await disponible() is False
    con_router.bytes = (1000, 100)
    servicio.muestrear()
    assert await disponible() is None, "volvio a contar: en un minuto habra cifra"


async def test_con_la_red_sin_mirar_la_api_dice_desde_cuando(app, client, seed, monkeypatch):
    """Lo que lee la pantalla: PeopleService recibe de verdad la ultima mirada."""
    ahora = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)     # de madrugada toca el de ayer
    app.state.people._now = app.state.digest._now = lambda: ahora
    from api.routers import home
    monkeypatch.setattr(home, "datetime", type("Hora", (datetime,), {"now": classmethod(lambda cls, tz=None: ahora.astimezone(tz))}))
    ultima = ahora - timedelta(hours=3)
    tramo(app.state.db, ultima - timedelta(hours=1), ultima)
    app.state.people.opened_at = ultima - timedelta(days=1)
    m = (await client.get("/api/people")).json()["watching"]
    assert m["last_look"] == iso(ultima) and m["text"].startswith("La red no se mira desde ")
    lineas_hoy = {x["key"]: x["text"] for x in (await client.get("/api/digest")).json()["lines"]}
    assert "no se mira desde" in lineas_hoy["sin_mirar"]


async def test_con_consumo_medido_el_router_si_lo_da(app, client, con_router):  # noqa: F811
    app.state.preferences.actualizar({"router_traffic": True})
    servicio, reloj = app.state.router_service, [datetime.now(UTC) - timedelta(minutes=2)]
    servicio._now = lambda: reloj[0]
    servicio.muestrear()
    reloj[0] += timedelta(minutes=1)
    con_router.bytes = (9000, 900)
    servicio.muestrear()
    r = (await client.get("/api/router/traffic?hours=1&buckets=12")).json()
    assert r["available"] is True and r["down_bytes"] == 8000


def test_digest_acepta_que_la_hora_venga_de_las_preferencias(repos):
    s = DigestService(repos["set"], preferencias={"daily_digest": True, "daily_digest_time": "07:05"}.get,
                      construir=lambda a, b: [], notify=lambda *a: None, now=lambda: T0, local_tz=UTC)
    assert s.hoy()["send"]["time"] == "07:05"
