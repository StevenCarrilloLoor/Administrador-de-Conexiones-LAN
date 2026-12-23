"""Lo que la pantalla de puertos necesita y antes no llegaba: el avance equipo a equipo, los
riesgos iguales juntos, por qué no se puede mirar a alguien y qué contó el router.

Sin red: sondas, adaptadores y router son dobles.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from agent.en_palabras import cuando, minuscula
from agent.port_review import ABIERTO, CERRADO, MUDO, RespondeATodo, revisar_equipo
from db.repositories import iso
from tests.test_puertos_dificiles import router  # noqa: F401  (fixture)
from tests.test_puertos_segunda_revision import _con_puertos, igd  # noqa: F401  (fixture)
from tests.test_revision_puertos import Casa, Equipo, hacer, poner_sonda, red  # noqa: F401  (fixture)


def estados(c):
    return [(d["name"], d["status"]) for d in c.s.estado()["devices"]]


# -- la hora, dicha como se dice ----------------------------------------------------------- #
def test_la_hora_se_dice_en_la_de_esta_pc_y_con_el_dia():
    ahora = datetime(2026, 12, 22, 21, 0).astimezone()
    assert cuando(iso(ahora.replace(hour=19, minute=20)), ahora) == "hoy a las 19:20"
    assert cuando(ahora - timedelta(days=1), ahora) == "ayer a las 21:00"
    assert cuando(ahora - timedelta(days=3), ahora) == "el 19 dic a las 21:00"
    assert cuando(ahora - timedelta(days=365), ahora) == "el 22 dic de 2025 a las 21:00"
    assert cuando(None, ahora) is None and cuando("no es una fecha", ahora) is None


def test_minusculas_sin_romper_las_siglas():
    assert [minuscula(t) for t in ("Cámara IP", "PC con Windows", "", "X")] == ["cámara IP", "PC con Windows", "", "x"]


# -- el avance, equipo a equipo ------------------------------------------------------------ #
def test_mientras_revisa_se_sabe_quien_va_quien_espera_y_quien_ya_esta(db, repos):
    c = Casa(db, repos)
    c.s.EQUIPOS_A_LA_VEZ = 1
    dentro, seguir = threading.Event(), threading.Event()

    def lenta(ip, nivel, *, avance, **k):
        if ip.endswith(".2"):
            avance(40, 78)
            dentro.set()
            seguir.wait(10)
        return {"states": {23: ABIERTO} if ip.endswith(".1") else {80: ABIERTO}, "banners": {}, "answered": True,
                "complete": True}
    c.s._revisar = lenta
    c.s.iniciar()
    hilo = c.s._hilo
    try:
        assert dentro.wait(10)
        e = c.s.estado()
        assert e["devices"] == [
            {"device_id": c.ids[0], "name": "Equipo 1", "type": None, "status": "hecho", "checked": 0, "total": None,
             "answered": True, "worst": "alta"},
            {"device_id": c.ids[1], "name": "Equipo 2", "type": None, "status": "mirando", "checked": 40, "total": 78,
             "answered": None, "worst": None}]
        # Lo que ya usa el panel de hoy sigue igual.
        assert e["current"] == [{"device_id": c.ids[1], "name": "Equipo 2", "checked": 40, "total": 78}] and e["done"] == 1
    finally:
        seguir.set()
        hilo.join(20)
    e = c.s.estado()
    assert estados(c) == [("Equipo 1", "hecho"), ("Equipo 2", "hecho")] and e["current"] == []
    assert e["devices"][1]["worst"] is None and e["devices"][1]["answered"] is True


def test_los_que_esperan_salen_desde_el_principio(db, repos):
    c = Casa(db, repos)
    c.s.iniciar()
    hilo = c.s._hilo
    primero = c.mensajes[0]["data"]
    assert [d["status"] for d in primero["devices"]] == ["espera", "espera"] and primero["total"] == 2
    if hilo:
        hilo.join(20)


def test_quien_no_contesta_no_sale_como_sin_riesgo(db, repos):
    c = Casa(db, repos, Equipo(resto=MUDO))
    c.revisar([c.ids[0]])
    (d,) = c.s.estado()["devices"]
    assert (d["status"], d["answered"], d["worst"]) == ("hecho", False, None)


def test_lo_dado_por_bueno_y_lo_abierto_a_internet_cuentan_igual_que_en_la_ficha(db, repos):
    c = Casa(db, repos, Equipo({23: ABIERTO, 80: ABIERTO, 1883: ABIERTO}))
    a, b = c.equipos
    a["accepted"] = {23}
    b["accepted"], b["by_rule"] = {23, 1883}, {80: "alta", 23: None}
    c.revisar()
    assert [d["worst"] for d in c.s.estado()["devices"]] == ["baja", "alta"]


def test_al_parar_los_que_faltaban_quedan_sin_mirar(db, repos):
    c = Casa(db, repos)
    c.s.EQUIPOS_A_LA_VEZ = 1
    mirar = c.s._revisar

    def revisar(ip, nivel, **k):
        if ip.endswith(".1"):
            r = mirar(ip, nivel, **k)
            c.s.cancelar()
            return r
        raise AssertionError("ya se había parado")
    c.s._revisar = revisar
    c.revisar()
    assert estados(c) == [("Equipo 1", "sin_mirar"), ("Equipo 2", "sin_mirar")] and c.s.estado()["cancelled"]


def test_un_fallo_dice_que_hacer_y_deja_el_detalle_aparte(db, repos):
    def revienta(ip, nivel, **k):
        if ip.endswith(".1"):
            raise ZeroDivisionError("algo interno")
        raise RespondeATodo(ip)
    c = Casa(db, repos, revisar=revienta)
    c.revisar()
    uno, otro = sorted(c.s.estado()["failed"], key=lambda f: f["device_id"])
    assert uno["reason"] == "La revisión se cortó a la mitad. Prueba otra vez."
    assert uno["at"] == iso(c.ahora) and uno["detail"] == (
        f"El fallo de hoy a las {c.ahora.astimezone():%H:%M} está apuntado en el archivo app.log, en la carpeta logs de "
        "la aplicación.")
    assert otro["reason"].startswith("Acepta conexiones en cualquier puerto") and otro["detail"] is None
    assert [e for _, e in estados(c)] == ["fallo", "fallo"]
    c.ahora += timedelta(days=5)                     # la frase envejece: «hoy» ya no es verdad
    assert "El fallo del " in sorted(c.s.estado()["failed"], key=lambda f: f["device_id"])[0]["detail"]


def test_si_no_puede_ni_empezar_tambien_lo_dice(db, repos):
    c = Casa(db, repos)
    registro, c.s.repo.registro = c.s.repo.registro, lambda *a: 1 / 0
    c.revisar()
    c.s.repo.registro = registro
    e = c.s.estado()
    assert e["interrupted"] == "La revisión se cortó a la mitad. Prueba otra vez." and "app.log" in e["interrupted_detail"]
    assert [x for _, x in estados(c)] == ["sin_mirar", "sin_mirar"]


# -- por qué no se le puede mirar ------------------------------------------------------------ #
@pytest.mark.parametrize("caso,codigo,frase,hacer_", [
    ("apagado", "sin_conexion", "Está sin conexión: puede estar apagado, dormido o fuera de casa.",
     "Enciéndelo, mira que tenga Wi‑Fi y vuelve a probar."),
    ("pc", "esta_pc", "Es esta PC: desde ella misma no se ve lo que ven los demás.", ""),
    ("fuera", "otra_red", "Es de otra red.", "Conecta esta PC a esa red para revisarlos."),
])
async def test_el_motivo_y_que_hacer_van_por_separado(client, app, red, seed, caso, codigo, frase, hacer_):  # noqa: F811
    datos = {"pc": ("A4:00:00:00:00:02", "192.168.1.2"), "fuera": ("A4:00:00:00:00:03", "192.168.7.3"),
             "apagado": ("A4:00:00:00:00:04", "192.168.1.4")}[caso]
    i = seed(app, mac=datos[0], ip=datos[1]).device_id
    if caso == "apagado":
        with app.state.db.connect() as c:
            c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE id = ?", (i,))
    f = (await client.get(f"/api/devices/{i}/ports")).json()
    assert (f["can_review"], f["why_not_code"], f["why_not"], f["why_not_action"]) == (False, codigo, frase, hacer_)
    r = await client.post("/api/ports/review", json={"device_id": i})
    assert r.status_code == 409 and frase in r.json()["detail"] and "  " not in r.json()["detail"]


async def test_quien_se_puede_mirar_no_lleva_motivo(client, app, red):  # noqa: F811
    f = (await client.get(f"/api/devices/{red}/ports")).json()
    assert (f["can_review"], f["why_not_code"], f["why_not"], f["why_not_action"]) == (True, None, None, None)
    assert f["known_ports"] > 70 and f["page_url"] is None


async def test_la_misma_direccion_para_dos_dice_como_arreglarlo(client, app, red, seed, monkeypatch):  # noqa: F811
    seed(app, mac="A4:00:00:00:00:44", ip="192.168.1.9", hostname="visita")
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = (SELECT MAX(last_seen) FROM devices)")
    f = (await client.get(f"/api/devices/{red}/ports")).json()
    assert f["why_not"] == "Otro equipo usa su misma dirección y no se sabe cuál contesta."
    assert f["why_not_action"] == ("Reinicia el router para que reparta direcciones nuevas y revisa puertos otra vez.")
    # Los que ahora no se revisan, aunque estén en línea: esta PC y los que comparten dirección. Los apagados, no.
    seed(app, mac="A4:00:00:00:00:02", ip="192.168.1.2", hostname="pc-estudio")
    fuera = (await client.get("/api/ports")).json()["not_reviewable"]
    assert sorted((n["name"], n["code"]) for n in fuera) == [
        ("camara-patio", "direccion_repetida"), ("pc-estudio", "esta_pc"), ("visita", "direccion_repetida")]
    assert all(n["reason"].endswith(".") and n["ip"] for n in fuera)


# -- cada puerto, y los iguales juntos --------------------------------------------------------- #
async def camaras(client, app, seed, n, abiertos):
    ids = [seed(app, mac=f"A4:00:00:00:01:{i:02X}", ip=f"192.168.1.{30 + i}", hostname=f"camara-{i}").device_id
           for i in range(1, n + 1)]
    with app.state.db.connect() as c:
        c.execute(f"UPDATE devices SET custom_type = 'Cámara IP' WHERE id IN ({','.join('?' * len(ids))})", ids)
    poner_sonda(app, Equipo({p: ABIERTO for p in abiertos}))
    await hacer(client, app, {})
    return ids


async def test_los_iguales_salen_juntos_con_la_solucion_una_vez(client, app, red, seed):  # noqa: F811
    ids = await camaras(client, app, seed, 3, (23, 80, 37777))
    with app.state.db.connect() as c:                  # `red` también es una cámara
        c.execute("UPDATE devices SET custom_type = 'Cámara IP' WHERE id = ?", (red,))
    r = (await client.get("/api/ports")).json()
    assert [(g["id"], g["title"], g["count"]) for g in r["groups"]] == [
        ("alta:23", "4 cámaras se pueden manejar desde tu red", 4),
        ("media:37777", "4 cámaras Dahua dejan entrar a su control", 4)]
    g = r["groups"][0]
    assert g["mode"] == "cerrar" and g["buttons"]["check"] == "Ya lo cerré en todas, compruébalo"
    assert g["steps"][0].startswith("Abre la página de cada una") and len(g["steps"]) == 3
    e = next(x for x in g["devices"] if x["device_id"] == ids[0])
    assert e["key"] == "puerto:A4:00:00:00:01:01:23" and e["key"] in g["keys"] and e["ip"] == "192.168.1.31"
    assert e["page_url"] == "http://192.168.1.31:80/" and e["banner"] == "BusyBox telnetd" and e["checked_at"]
    assert e["buttons"] == {"check": "Ya lo cerré, compruébalo", "accept": None} and e["name"] == "camara-1"
    # Dar por buena una no se lleva a las demás, y el título cuenta las que quedan.
    await client.post("/api/security/accept", json={"key": e["key"]})
    g = (await client.get("/api/ports")).json()["groups"][0]
    assert g["count"] == 3 and e["key"] not in g["keys"] and g["title"].startswith("3 cámaras")


async def test_el_puerto_de_la_ficha_lleva_su_propio_titulo(client, app, red):  # noqa: F811
    poner_sonda(app, Equipo({23: ABIERTO, 80: ABIERTO}))
    await hacer(client, app, {"device_id": red})
    f = (await client.get(f"/api/devices/{red}/ports")).json()
    telnet, web = f["ports"]
    assert telnet["title"] == "camara-patio se puede manejar desde tu red" and telnet["technical"] == "Telnet, puerto 23"
    assert telnet["steps"][0] == "Abre su página." and f["page_url"] == "http://192.168.1.9:80/"
    assert (web["title"], web["mode"], web["steps"], web["technical"]) == (None, None, [], "Página web, puerto 80")
    assert (telnet["accepted"], telnet["accepted_at"]) == (False, None)
    await client.post("/api/security/accept", json={"key": telnet["security_key"]})
    dado = (await client.get(f"/api/devices/{red}/ports")).json()["ports"][0]
    guardado = (await client.get("/api/security")).json()["accepted"][0]
    assert dado["accepted"] is True and dado["accepted_at"] == guardado["accepted_at"] and dado["title"] == telnet["title"]


# -- lo que contó el router ------------------------------------------------------------------------ #
async def test_la_regla_del_router_llega_con_sus_puertos_y_su_hora(client, app, red, router, igd):  # noqa: F811
    igd["mappings"][0].update(internal_port=23, external_port=23, description="")
    await _con_puertos(client, app, red, 23, 80)
    f = (await client.get(f"/api/devices/{red}/ports")).json()
    p = next(p for p in f["ports"] if p["port"] == 23)
    (regla,) = p["rules"]
    assert regla["title"] == "Desde internet se puede entrar a camara-patio por el puerto 23"
    assert regla["action"] == ("Si no lo abriste tú, bórralo en el router, en su sección de puertos (NAT o UPnP). Es la "
                               "regla que lleva el puerto 23 a 192.168.1.9.")
    assert regla["rule"] == {"external_port": 23, "internal_port": 23, "internal_ip": "192.168.1.9", "protocol": "TCP",
                             "description": ""}
    assert regla["buttons"] == {"check": "Ya lo borré, pregunta al router", "accept": "Está bien así"}
    assert regla["key"] == p["security_key"] and regla["accepted"] is False
    # Cerrarlo en el equipo se puede comprobar; darlo por bueno aquí taparía lo de internet.
    assert p["title"] == "camara-patio se puede manejar desde tu red" and p["mode"] == "cerrar"
    assert p["buttons"] == {"check": "Ya lo cerré, compruébalo", "accept": None}
    assert f["router"]["read_at"] == igd["read_at"] and f["router"]["admin_url"] == "http://192.168.1.1/"
    assert next(p for p in f["ports"] if p["port"] == 80)["rules"] == []
    g = next(g for g in (await client.get("/api/ports")).json()["groups"] if g["port"] == 23)
    assert (g["mode"], g["title"], g["buttons"], g["rule"]) == ("router", regla["title"], regla["buttons"], regla["rule"])


async def test_lo_que_solo_se_protege_no_se_da_por_hecho_si_se_llega_desde_internet(  # noqa: F811
        client, app, red, router, igd):
    """«Ya lo hice» lo apartaría entero, y la puerta desde internet seguiría abierta."""
    igd["mappings"][0].update(internal_port=554, external_port=8554)
    await _con_puertos(client, app, red, 554)
    p = next(p for p in (await client.get(f"/api/devices/{red}/ports")).json()["ports"] if p["port"] == 554)
    assert p["severity"] == "alta" and p["mode"] == "router" and p["title"].startswith("Desde internet se puede entrar")
    assert "el puerto 8554 al puerto 554 de 192.168.1.9" in p["action"]
    (g,) = (await client.get("/api/ports")).json()["groups"]
    assert g["mode"] == "router" and g["devices"][0]["internet"] is True and g["keys"] == [p["security_key"]]


@pytest.mark.parametrize("caso,frase", [
    ("sin preguntar", "Solo se le consulta al pulsar «Comprobar»"), ("no contesta", "El router no contestó"),
    ("a medias", "dejó de contestar a mitad"), ("sin reglas", "no anuncia ningún puerto abierto hacia estos equipos"),
    ("con reglas", None)])
async def test_que_se_dice_del_router(client, app, red, router, igd, caso, frase, monkeypatch):  # noqa: F811
    from agent.router_service import RouterService
    await _con_puertos(client, app, red, 80)
    igd.update({"no contesta": {"available": False, "mappings": []}, "a medias": {"complete": False, "mappings": []},
                "sin reglas": {"mappings": []}}.get(caso, {}))
    igd["read_at"] = iso(datetime.now(timezone.utc))
    if caso == "sin preguntar":
        monkeypatch.setattr(RouterService, "ultima", property(lambda self: None))
    r = (await client.get("/api/ports")).json()["router"]
    assert (r["text"] is None) if frase is None else (frase in r["text"])
    assert r["asked"] is (caso != "sin preguntar") and (caso == "sin preguntar") == (r["read_at"] is None)
    if caso == "sin reglas":
        assert "(hoy a las " in r["text"] and r["text"].endswith("puede no salir aquí.")


# -- comprobar un puerto ------------------------------------------------------------------------------ #
@pytest.mark.parametrize("sonda,titulo,arreglado", [
    (Equipo({80: ABIERTO}), "Cerrado", True), (Equipo({23: ABIERTO}), "Sigue abierto", False),
    (Equipo(resto=MUDO), "No se sabe", None)])
async def test_comprobar_responde_con_su_frase_y_su_hora(client, app, red, sonda, titulo, arreglado):  # noqa: F811
    poner_sonda(app, Equipo({23: ABIERTO, 80: ABIERTO}))
    await hacer(client, app, {"device_id": red})
    antes = datetime.now(timezone.utc)
    poner_sonda(app, sonda)
    r = (await client.post(f"/api/devices/{red}/ports/23/check")).json()
    assert (r["title"], r["fixed"]) == (titulo, arreglado) and r["text"].startswith("camara-patio")
    assert iso(antes) <= r["checked_at"] <= iso(datetime.now(timezone.utc))
    assert r["page_url"] == "http://192.168.1.9:80/"


# -- cuántos, y a qué hora ------------------------------------------------------------------------------- #
async def test_en_cuantos_de_los_que_estan_en_linea_y_a_que_hora(client, app, red, seed):  # noqa: F811
    seed(app, mac="A4:00:00:00:00:02", ip="192.168.1.2", hostname="pc-estudio")       # esta PC no se mira
    s = (await client.get("/api/ports")).json()["summary"]
    assert (s["reviewed"], s["online"], s["reviewed_at"]) == (0, 2, None)
    assert s["text"] == "Todavía no se han revisado los puertos de ninguno de los 2 equipos en línea."
    poner_sonda(app, Equipo(resto=MUDO))
    await hacer(client, app, {})
    r = (await client.get("/api/ports")).json()
    s, hora = r["summary"], r["devices"][0]["reviewed_at"]
    assert (s["reviewed"], s["online"], s["reviewed_at"]) == (1, 2, hora)
    assert s["text"] == (f"Puertos revisados {cuando(hora, datetime.now(timezone.utc))} en 1 de los 2 equipos en línea.")
    assert s["short"].startswith("Hoy a las ") and s["short"].endswith(", en 1 de los 2 equipos en línea.")
    # Revisado no es sabido: el que no contestó sale entre lo que quedó sin mirar.
    assert [(n["name"], n["code"]) for n in s["unknown"]] == [("camara-patio", "no_contesto"), ("pc-estudio", "esta_pc")]
    assert s["unknown"][0]["can_review"] is True and s["unknown"][1]["can_review"] is False


async def test_si_no_fue_el_mismo_dia_no_se_dice_que_fue_hoy(client, app, red, seed):  # noqa: F811
    otro = seed(app, mac="A4:00:00:00:00:10", ip="192.168.1.10").device_id
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {})
    with app.state.db.connect() as c:
        c.execute("UPDATE port_reviews SET reviewed_at = '2026-11-03T17:00:00+00:00' WHERE device_id = ?", (otro,))
    s = (await client.get("/api/ports")).json()["summary"]
    assert s["text"].startswith("Puertos revisados en los 2 equipos en línea. El último, hoy a las ")
    assert "; el primero, el 3 nov" in s["text"] and s["since"] == "2026-11-03T17:00:00+00:00"


async def test_un_equipo_apagado_no_cuenta_entre_los_que_estan_en_linea(client, app, red, seed):  # noqa: F811
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {})
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ?", (iso(datetime.now(timezone.utc) - timedelta(hours=5)),))
    s = (await client.get("/api/ports")).json()["summary"]
    assert (s["reviewed"], s["online"], s["text"], s["unknown"]) == (0, 0, None, [])


# -- la automática --------------------------------------------------------------------------------------------- #
async def test_la_automatica_dice_que_le_falta(client, app, red, monkeypatch):  # noqa: F811
    from api.routers import ports
    monkeypatch.setattr(ports, "network_identity", lambda st, *a: ({}, {"192.168.1.0/24": "A4:00:00:00:00:FE"}))
    r = (await client.get("/api/ports")).json()
    assert (r["automatic_covers"], r["known_devices"], r["network_reviewed"], r["automatic_note"]) == (0, 0, False, None)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET owner = 'Ana' WHERE id = ?", (red,))
    poner_sonda(app, Equipo({80: ABIERTO}))
    await hacer(client, app, {})
    r = (await client.get("/api/ports")).json()
    assert (r["automatic_covers"], r["known_devices"], r["network_reviewed"]) == (1, 1, True)
    assert r["automatic_note"] == "Ahora es el único en línea."
    with app.state.db.connect() as c:                   # la red está revisada, pero no conoce a nadie
        c.execute("UPDATE devices SET owner = NULL WHERE id = ?", (red,))
    r = (await client.get("/api/ports")).json()
    # «Ahora son 0» no ayuda: la pantalla dice en su lugar qué falta.
    assert (r["automatic_covers"], r["network_reviewed"], r["automatic_note"]) == (0, True, None)
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET owner = 'Ana' WHERE id = ?", (red,))
    with app.state.db.connect() as c:                   # lo conoce y revisó la red, pero ese equipo no está
        c.execute("UPDATE devices SET last_seen = ?", (iso(datetime.now(timezone.utc) - timedelta(hours=5)),))
    r = (await client.get("/api/ports")).json()
    assert r["automatic_covers"] == 0 and r["known_devices"] == 1


async def test_el_aviso_lleva_el_porque_y_que_hacer(client, app, red):  # noqa: F811
    sonda = Equipo({80: ABIERTO})
    poner_sonda(app, sonda)
    await hacer(client, app, {})
    sonda.estados[3389] = ABIERTO
    await hacer(client, app, {})
    (alerta,) = app.state.alert_repo.query(alert_types=["risky_port"])
    assert "Es normal si lo usas. Si no lo usas, apágalo en camara-patio:" in alerta["message"]


def test_cerrado_no_es_lo_mismo_que_tapado_en_la_revision():
    r = revisar_equipo("192.168.1.9", probar=Equipo({80: ABIERTO, 23: CERRADO}), saludo=lambda *a: None)
    assert r["states"][23] == CERRADO
