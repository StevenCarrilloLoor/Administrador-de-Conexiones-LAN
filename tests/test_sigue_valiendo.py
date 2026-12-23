"""Lo que se aceptó o se supo un día, cuando cambia lo de alrededor: ¿sigue valiendo?

Cada prueba reproduce un caso que encontró un revisor en contexto limpio (23-dic-2026). Todo inventado y sin red.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

import agent.internet_monitor as im
from agent import security_review as sr
from agent.connectivity_service import ConnectivityService
from agent.evidence_memory import (DIAS_DE_GRACIA, DIAS_DE_SERVICIO, RONDAS, SILENCIO, confirmar, fusionar_servicios, sigue_abierto,
                                   sin_repetir, vigencia)
from agent.identity_service import _type_from_services, merge_profiles, reclassify_profile
from api.preferences import DEFINICION
from api.routers import ports
from api.routers.devices import is_identified, visible_name
from db.repositories import iso
from test_casa_api import con_router  # noqa: F401
from test_revision_panel import con_node, js  # noqa: F401
from test_router_y_seguridad import puerto

AHORA = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
DELANTE, DIRECTO = "10.20.30.5", "8.8.4.4"


# -- una regla del router aceptada con otro router por delante -------------------------- #
def lectura(ip):
    return {"available": True, "complete": True, "failed_at": None, "read_at": iso(AHORA), "external_ip": ip, "mappings": [
        {"external_port": 23, "internal_port": 23, "internal_ip": "192.168.1.30", "protocol": "TCP", "description": "",
         "enabled": True}]}


REGLA = "abierto:TCP:23:192.168.1.30:23"


def revisar(ip, aceptados):
    r = sr.revisar([], {}, now=AHORA, nombre=str, igd=lectura(ip), aceptados=aceptados)
    return {h["key"]: h for h in r["findings"]}, {h["key"] for h in r["accepted"]}


def test_lo_aceptado_con_otro_router_delante_vuelve_si_deja_de_haberlo(db):
    repo = sr.AceptadosRepository(db)
    repo.aceptar(REGLA, AHORA, sr.condiciones(REGLA, lectura(DELANTE), []))
    assert revisar(DELANTE, repo.todos())[1] == {REGLA}, "mientras siga igual, no se pregunta otra vez"
    assert revisar(None, repo.todos())[1] == {REGLA}, "sin saber por dónde sale, tampoco"
    assert revisar("100.64.3.2", repo.todos())[1] == {REGLA}
    pendientes, aceptados = revisar(DIRECTO, repo.todos())
    assert aceptados == set() and pendientes[REGLA]["severity"] == "alta"
    assert pendientes[REGLA]["title"].startswith("Desde internet se puede entrar")
    assert pendientes[REGLA]["text"].startswith("Lo diste por bueno cuando tu router no salía directo a internet; ahora sale con")
    # Aceptada otra vez, sabiendo ya que se llega desde internet, no vuelve más.
    repo.aceptar(REGLA, AHORA, sr.condiciones(REGLA, lectura(DIRECTO), []))
    assert revisar(DIRECTO, repo.todos())[1] == {REGLA} and revisar(DELANTE, repo.todos())[1] == {REGLA}


def test_con_direccion_compartida_del_proveedor_no_se_habla_de_otro_router(db):
    repo = sr.AceptadosRepository(db)
    repo.aceptar(REGLA, AHORA, sr.condiciones(REGLA, lectura("100.64.3.2"), []))
    pendientes, _ = revisar(DIRECTO, repo.todos())
    assert "Lo diste por bueno" in pendientes[REGLA]["text"] and "otro router" not in pendientes[REGLA]["text"]


def test_recuperar_un_punto_se_lleva_sus_condiciones(db):
    repo = sr.AceptadosRepository(db)
    repo.aceptar(REGLA, AHORA, [sr.CON_OTRO_DELANTE])
    repo.aceptar("sin_revisar", AHORA, ["A4:00:00:00:00:01"])
    repo.aceptar("sin_revisar_nada", AHORA)
    assert repo.quitar(REGLA) and repo.quitar("sin_revisar") and not repo.quitar(REGLA)
    assert set(repo.todos()) == {"sin_revisar_nada"}


async def test_aceptar_en_la_app_recuerda_como_estaba(client, app, con_router, seed, monkeypatch):  # noqa: F811
    st = app.state
    ausente = seed(app, mac="A4:00:00:00:00:31", ip="192.168.1.31").device_id
    i = seed(app, mac="A4:00:00:00:00:30", ip="192.168.1.30").device_id
    ahora = iso(datetime.now(timezone.utc))
    with st.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (iso(datetime.now(timezone.utc) - timedelta(days=60)), ausente))
        c.execute("INSERT INTO device_ports (device_id, port, first_seen, last_open, last_checked, state)"
                  " VALUES (?, 23, ?, ?, ?, 'abierto')", (i, ahora, ahora, ahora))
    con_router.puertos, con_router.ip = [puerto(23, "192.168.1.30", 23)], DELANTE
    await client.post("/api/security/check")
    assert (await client.post("/api/security/accept", json={"key": REGLA})).status_code == 200
    assert (await client.post("/api/security/accept", json={"key": "sin_revisar"})).status_code == 200
    guardado = set(sr.AceptadosRepository(st.db).todos())
    assert {f"{REGLA}|delante", "sin_revisar|A4:00:00:00:00:30"} < guardado
    assert "sin_revisar|A4:00:00:00:00:31" not in guardado, "el que no se veía desde hace dos meses no se dio por bueno"

    async def ver():
        r = (await client.get("/api/security")).json()
        ficha = (await client.get(f"/api/devices/{i}/ports")).json()
        reglas = next(p for p in ficha["ports"] if p["port"] == 23)["rules"]
        return {h["key"] for h in r["findings"]}, {h["key"] for h in r["accepted"]}, [x["accepted"] for x in reglas]
    # Con lo que se compara al revisar puertos: por esa regla, ¿queda algo que arreglar en el 23?
    monkeypatch.setattr(ports, "_clasificar", lambda *a, **k: ([{"mac": "A4:00:00:00:00:30", "ip": "192.168.1.30"}], []))
    por_regla = lambda: ports.objetivos(st)[0][0]["by_rule"][23]  # noqa: E731
    pendientes, aceptados, en_la_ficha = await ver()
    assert REGLA in aceptados and "sin_revisar" in aceptados and REGLA not in pendientes and en_la_ficha == [True]
    assert por_regla() is None
    con_router.ip = DIRECTO
    await client.post("/api/security/check")
    pendientes, aceptados, en_la_ficha = await ver()
    assert REGLA in pendientes and REGLA not in aceptados and en_la_ficha == [False], "la ficha y Seguridad dicen lo mismo"
    assert por_regla() == "alta"


# -- «los que hay por revisar están bien»: ¿cuáles había? ------------------------------- #
def equipo(n, primera, ultima):
    return {"id": n, "mac": f"A4:00:00:00:00:{n:02X}", "ip": f"192.168.1.{n}", "first_seen": iso(primera),
            "last_seen": iso(ultima), "trust": None}


def test_el_que_vuelve_tras_meses_no_estaba_entre_los_que_se_dieron_por_buenos(db):
    hace = lambda d: AHORA - timedelta(days=d)  # noqa: E731
    de_casa, extrano = equipo(1, hace(90), AHORA), equipo(2, hace(60), hace(60))
    repo = sr.AceptadosRepository(db)
    faltan = [f for f in (de_casa, extrano) if sr.por_revisar(f, AHORA)]
    repo.aceptar("sin_revisar", AHORA, sr.condiciones("sin_revisar", None, faltan))

    def pendientes(*filas, dias=1):
        r = sr.revisar(list(filas), {}, now=AHORA + timedelta(days=dias), nombre=str, aceptados=repo.todos())
        return [h["key"] for h in r["findings"]]
    assert pendientes(de_casa, extrano) == []
    assert pendientes(de_casa, {**extrano, "last_seen": iso(AHORA + timedelta(days=1))}) == ["sin_revisar"]
    assert pendientes({**de_casa, "last_seen": iso(AHORA + timedelta(days=80))}, dias=80) == [], "el que sí estaba, sí"
    # Dar por buenos a los de hoy no olvida a los de ayer que hoy están fuera.
    repo.aceptar("sin_revisar", AHORA, sr.condiciones("sin_revisar", None, [{**extrano, "last_seen": iso(AHORA)}]))
    assert pendientes({**de_casa, "last_seen": iso(AHORA + timedelta(days=80))}, dias=80) == []


# -- la velocidad de esta casa, con la vigilancia apagada ------------------------------- #
CASA = {"gateway": "192.168.1.1", "cidr": "192.168.1.0/24", "medium": "cable", "iface": "eth", "dns": [], "mac": "aa:bb:cc:00:00:01"}
OTRA = {**CASA, "gateway": "10.0.0.1", "cidr": "10.0.0.0/24", "mac": "aa:bb:cc:00:00:99"}
MEDIDA = {"ok": True, "download_mbps": 50.0, "upload_mbps": 20.0, "latency_ms": 11.0, "loaded_latency_ms": 20.0,
          "jitter_ms": 1.0, "truncated": False, "server": "x"}


def servicio(db, red, **prefs):
    valores = {**{k: v[0] for k, v in DEFINICION.items()}, **prefs}
    return ConnectivityService(
        db, preferencias=valores.__getitem__, now=lambda: AHORA, gateways=lambda: {red["cidr"]: red["mac"]} if red else {},
        local_tz=timezone.utc, sondas=im.Sondas(
            entorno=lambda: dict(red or {"cidr": None}), router=lambda ip: (True, 2.0), internet=lambda: (True, 20.0),
            perdida=lambda: 0.0, dns=lambda s: (True, 9.0), portal=lambda: False))


def test_la_prueba_recien_hecha_sale_aunque_no_se_vigile_internet(db):
    servicio(db, OTRA).monitor.tick()                              # ayer, en otra casa
    s = servicio(db, CASA, internet_monitor=False)
    s.probar_velocidad(medir=lambda avisar: dict(MEDIDA))
    h = s.historial_velocidad()
    assert [t["download_mbps"] for t in h["tests"]] == [50.0] and h["elsewhere"] == 0
    assert s.red_de_ahora() == "192.168.1.0/24@AA:BB:CC:00:00:01"
    # Sin ninguna red, se enseña la última en la que se midió.
    assert servicio(db, None, internet_monitor=False).red_de_ahora() == "10.0.0.0/24@AA:BB:CC:00:00:99"


async def test_la_pantalla_de_internet_es_de_la_red_de_ahora(client, app, monkeypatch):
    """Con la vigilancia apagada, los cortes salían de la última casa medida y la velocidad, de esta."""
    otra = servicio(app.state.db, OTRA)
    otra.monitor.tick()
    s = servicio(app.state.db, CASA, internet_monitor=False)
    monkeypatch.setattr(app.state, "connectivity", s)
    assert s.monitor.report()["network"] == "10.0.0.0/24@AA:BB:CC:00:00:99"
    assert (await client.get("/api/internet")).json()["network"] == "192.168.1.0/24@AA:BB:CC:00:00:01"


async def test_el_informe_para_el_proveedor_es_de_la_red_de_ahora(client, app, monkeypatch):
    pedidas = []
    servicio_ = app.state.connectivity
    informe = servicio_.monitor.report
    monkeypatch.setattr(servicio_, "red_de_ahora", lambda: "192.168.1.0/24@AA:BB:CC:00:00:01")
    monkeypatch.setattr(servicio_.monitor, "report", lambda **k: pedidas.append(k["network"]) or informe(**k))
    assert (await client.get("/api/internet/report.txt")).status_code == 200
    assert pedidas == ["192.168.1.0/24@AA:BB:CC:00:00:01"]


# -- lo que se recuerda de un equipo ---------------------------------------------------- #
EQUIPO = {"id": 1, "mac": "A8:00:00:00:10:20", "ip": "192.168.1.50", "vendor": None, "hostname": None, "device_type": None,
          "custom_name": None}


def dato(kind, fuente, valor, puntos, cuando):
    return {"kind": kind, "source": fuente, "value": valor, "confidence": puntos, "observed_at": cuando.isoformat()}


def ronda(datos, servicios):
    de = lambda k: next((e["value"] for e in datos if e["kind"] == k), None)  # noqa: E731
    return {"detected_name": de("name"), "manufacturer": de("manufacturer"), "model": de("model"), "detected_type": de("type"),
            "confidence": 0, "evidence": datos, "open_ports": [p for _, p in servicios],
            "services": [{"name": n, "port": p, "protocol": "tcp"} for n, p in servicios]}


def test_un_tipo_de_puertos_ya_cerrados_no_va_y_viene():
    """Contestó un día como un Windows y desde entonces solo es la web de un router: cambia una vez, no cada 25 días."""
    web, archivos = ("http", 80), [("microsoft-ds", 445), ("netbios-ssn", 139)]
    marca = lambda t: dato("manufacturer", "Interfaz web", "TP-Link", 80, t)  # noqa: E731
    perfil = merge_profiles(None, ronda([marca(AHORA), dato("type", "Servicios de red", "PC / Servidor Windows", 78, AHORA)],
                                        [web, *archivos]), device=EQUIPO, now=AHORA)
    tipos, dias = [perfil["detected_type"]], []
    for i in range(1, 4 * 90):
        t = AHORA + timedelta(hours=6 * i)
        perfil = merge_profiles(copy.deepcopy(perfil), ronda(
            [marca(t), dato("type", "Fabricante (Interfaz web)", "Red (router/AP TP-Link)", 60, t)], [web]), device=EQUIPO, now=t)
        guardado = reclassify_profile(EQUIPO, {**copy.deepcopy(perfil), "last_identified": t.isoformat()})
        assert guardado["detected_type"] == perfil["detected_type"], f"ronda {i}: al arrancar diría otra cosa"
        if perfil["detected_type"] != tipos[-1]:
            tipos.append(perfil["detected_type"])
            dias.append(i / 4)
    assert tipos == ["PC / Servidor Windows", "Red (router/AP TP-Link)"]
    assert DIAS_DE_GRACIA < dias[0] < DIAS_DE_SERVICIO, "cede porque lo dijeron hace mucho, no porque caduquen los puertos"


def test_un_ordenador_que_cierra_un_puerto_no_pasa_unos_dias_por_router():
    """Cierra el 139 y sigue con el 445, detrás de una web con marca de red: sigue siendo un ordenador todo el rato."""
    marca = lambda t: dato("manufacturer", "Interfaz web", "TP-Link", 80, t)  # noqa: E731
    perfil = merge_profiles(None, ronda([marca(AHORA), dato("type", "Servicios de red", "PC / Servidor Windows", 78, AHORA)],
                                        [("http", 80), ("microsoft-ds", 445), ("netbios-ssn", 139)]), device=EQUIPO, now=AHORA)
    tipos = [perfil["detected_type"]]
    for i in range(1, 4 * 70):
        t = AHORA + timedelta(hours=6 * i)
        perfil = merge_profiles(copy.deepcopy(perfil), ronda(
            [marca(t), dato("type", "Servicios de red", "Computadora / Servidor", 72, t)], [("http", 80), ("microsoft-ds", 445)]),
            device=EQUIPO, now=t)
        guardado = reclassify_profile(EQUIPO, {**copy.deepcopy(perfil), "last_identified": t.isoformat()})
        assert guardado["detected_type"] == perfil["detected_type"], f"ronda {i}: al arrancar diría otra cosa"
        if perfil["detected_type"] != tipos[-1]:
            tipos.append(perfil["detected_type"])
    assert tipos == ["PC / Servidor Windows"], "lo que contesta hoy (Computadora / Servidor) no lo desmiente: se queda lo más concreto"


@pytest.mark.parametrize("puertos, a_veces, tipo", [
    ([("http", 80), ("rtsp", 554)], ("_hap._tcp.local.", 5353), "IoT / Hogar inteligente"),
    ([("http", 80), ("microsoft-ds", 445)], ("jetdirect", 9100), "Impresora (probable)")])
def test_un_anuncio_que_falta_una_ronda_no_cambia_el_tipo(puertos, a_veces, tipo):
    """Con menos señales puede salir un tipo con más puntos («Cámara IP»): competía desde el primer silencio, 66 cambios a la semana."""
    perfil, tipos = None, set()
    for n in range(4 * 24 * 7):
        t = AHORA + timedelta(minutes=15 * n)
        hoy = puertos if n % 20 == 19 else [*puertos, a_veces]
        dicho, vale = _type_from_services([{"name": n, "port": p} for n, p in hoy], [p for _, p in hoy])
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([dato("type", "Servicios de red", dicho, vale, t)], hoy), device=EQUIPO, now=t)
        tipos.add(perfil["detected_type"])
    assert tipos == {tipo}
    # Si deja de anunciarlo del todo, sí: una vez, y con la fecha de lo que contesta hoy.
    dicho, vale = _type_from_services([{"name": n, "port": p} for n, p in puertos], [p for _, p in puertos])
    cambios = [tipo]
    for n in range(4 * 24):
        t = AHORA + timedelta(days=7, hours=6 * n)
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([dato("type", "Servicios de red", dicho, vale, t)], puertos), device=EQUIPO, now=t)
        cambios += [perfil["detected_type"]] if perfil["detected_type"] != cambios[-1] else []
    assert cambios == [tipo, dicho] and next(e for e in perfil["evidence"] if e["kind"] == "type")["observed_at"] == t.isoformat()
    for n in range(1, 10):
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([], []), device=EQUIPO, now=t + timedelta(days=n))
        assert next(e for e in perfil["evidence"] if e["kind"] == "type")["observed_at"] == t.isoformat(), f"dormido {n} días"


def test_al_perder_fuerza_lo_viejo_no_va_y_viene_con_cada_ronda():
    """La dirección pasó de una impresora a un ordenador que solo contesta por el 139 una ronda sí y otra no."""
    perfil, cambios = None, []
    for n in range(4 * 40):
        t = AHORA + timedelta(hours=6 * n)
        hoy = [("ipp", 631)] if n == 0 else [("microsoft-ds", 445), *([("netbios-ssn", 139)] if n % 2 else [])]
        dicho, vale = _type_from_services([{"name": x, "port": p} for x, p in hoy], [p for _, p in hoy])
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([dato("type", "Servicios de red", dicho, vale, t)], hoy), device=EQUIPO, now=t)
        cambios += [perfil["detected_type"]] if perfil["detected_type"] not in cambios[-1:] else []
    assert cambios == ["Impresora", "PC / Servidor Windows"]


@pytest.mark.parametrize("dias", [13, 20, 29, 45, 200])
@pytest.mark.parametrize("dormido", [False, True])
def test_los_dias_en_que_nadie_pregunto_no_son_silencio(dias, dormido):
    """Una impresora que no siempre dice que lo es y vuelve de vacaciones: pasaba una hora por ordenador, y volvía."""
    siempre = [("http", 80), ("netbios-ssn", 139), ("microsoft-ds", 445)]
    perfil, cambios, t = None, [], AHORA

    def otra(puertos):
        nonlocal perfil
        dicho, vale = _type_from_services([{"name": x, "port": p} for x, p in puertos], [p for _, p in puertos])
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([dato("type", "Servicios de red", dicho, vale, t)] if puertos else [], puertos),
                                device=EQUIPO, now=t)
        cambios.extend([perfil["detected_type"]] if perfil["detected_type"] not in cambios[-1:] else [])
    for n in range(20):         # calla las diez últimas rondas antes de irse, y las seis primeras al volver
        t += timedelta(minutes=15)
        otra([*siempre, ("ipp", 631)] if n < 10 else siempre)
    for _ in range(dias if dormido else 0):
        t += timedelta(days=1)
        otra([])
    t += timedelta(days=0 if dormido else dias)
    for _ in range(6):
        t += timedelta(minutes=15)
        otra(siempre)
    assert cambios == ["Impresora"]
    # Si de verdad dejó de serlo, dos semanas largas preguntándole bastan para enterarse.
    for _ in range(4 * DIAS_DE_SERVICIO):
        t += timedelta(hours=8)
        otra(siempre)
    assert cambios == ["Impresora", "PC / Servidor Windows"]


@pytest.mark.parametrize("cuales", [{9}, {66}, set(range(3, 200, 3))], ids=["al_principio", "ya_corregido", "cada_dia"])
@pytest.mark.parametrize("mal", [timedelta(days=-2300), timedelta(days=-40), timedelta(days=60), timedelta(days=800)])
def test_una_ronda_con_la_hora_mal_no_deshace_lo_contado(mal, cuales):
    """La pila de la placa agotada: la aplicación abre antes de que Windows corrija la hora. El salto parecía años sin preguntar:
    lo viejo se quedaba fijo, o lo ya corregido volvía durante semanas."""
    viejos, nuevos = [("ipp", 631), ("http", 80)], [("http", 80), ("netbios-ssn", 139), ("microsoft-ds", 445)]

    def otra(perfil, puertos, nombre, t):
        dicho, vale = _type_from_services([{"name": x, "port": p} for x, p in puertos], [p for _, p in puertos])
        fuente, puntos = ("mDNS", 90) if puertos is viejos else ("NetBIOS", 70)
        return merge_profiles(copy.deepcopy(perfil), ronda([dato("name", fuente, nombre, puntos, t), dato("type", "Servicios de red", dicho, vale, t)],
                                                           puertos), device=EQUIPO, now=t)
    perfil, cambio = otra(None, viejos, "Sala-Vieja", AHORA), {}
    for n in range(1, 3 * (DIAS_DE_SERVICIO + 6)):
        t = AHORA + timedelta(hours=8 * n)
        perfil = otra(perfil, nuevos, "PC-NUEVA", t + (mal if n in cuales else timedelta(0)))
        for que in ("detected_name", "detected_type"):
            cambio.setdefault(que, []).extend([(perfil[que], n / 3)] if perfil[que] not in [x for x, _ in cambio.get(que, [])[-1:]] else [])
    assert [x for x, _ in cambio["detected_name"]] == ["Sala-Vieja", "PC-NUEVA"], "una vez y sin vuelta"
    assert [x for x, _ in cambio["detected_type"]] == ["Impresora", "PC / Servidor Windows"]
    assert all(8 < cambio[que][1][1] < DIAS_DE_GRACIA + 12 for que in cambio)
    assert 631 not in [s["port"] for s in perfil["services"]], "y el puerto que ya no tiene se olvida"


def test_de_un_silencio_apuntado_sin_su_fecha_no_se_sabe_cuando_se_pregunto():
    """Un equipo que ya había pasado a ordenador volvía a impresora al estrenar la cuenta de los días sin preguntar."""
    callado = {**dato("name", "mDNS", "Sala-Vieja", 90, AHORA), "missed": RONDAS}
    hoy = AHORA + timedelta(days=DIAS_DE_GRACIA + 6)
    contado = sin_repetir(callado, True, hoy, recien=True)
    assert contado["asked"] == DIAS_DE_GRACIA + 6 and vigencia(contado, hoy) < 90
    # Sin ninguno apuntado, y sabiendo que no se le ha preguntado desde entonces, es un día y no veinte.
    assert sin_repetir({**callado, "missed": 0}, True, hoy, recien=True)["asked"] == 1
    assert sin_repetir({**callado, "missed": 0}, True, hoy)["asked"] == DIAS_DE_GRACIA + 6
    # Dormido no cambia nada, y al dato no se le toca lo que traía.
    assert sin_repetir(callado, False, hoy) == callado and "asked_at" not in callado


def test_un_nombre_tampoco_se_gasta_en_vacaciones():
    def nombre(perfil, dicho, t):
        fresco = ronda([dato("name", "mDNS" if dicho == "Sala-Portatil" else "NetBIOS", dicho, 90 if dicho == "Sala-Portatil" else 70, t)],
                       [("microsoft-ds", 445)])
        return merge_profiles(copy.deepcopy(perfil), fresco, device=EQUIPO, now=t)
    perfil = nombre(None, "Sala-Portatil", AHORA)
    for n in range(12):         # recién visto por última vez al apagar la PC: ni un silencio apuntado
        perfil = nombre(perfil, "OTRO-NOMBRE", AHORA + timedelta(days=60, minutes=15 * n))
    suyo = next(e for e in perfil["evidence"] if e["kind"] == "name")
    assert suyo["value"] == "Sala-Portatil" and suyo["missed"] == 12 and 1 <= suyo["asked"] < 1.2
    for n in range(DIAS_DE_GRACIA * 2):
        perfil = nombre(perfil, "OTRO-NOMBRE", AHORA + timedelta(days=61 + n))
    assert perfil["detected_name"] == "OTRO-NOMBRE"
    # Y al repetirse, la cuenta empieza de cero.
    perfil = nombre(perfil, "Sala-Portatil", AHORA + timedelta(days=100))
    assert not set(SILENCIO) & set(next(e for e in perfil["evidence"] if e["kind"] == "name"))


@pytest.mark.parametrize("dormido", [False, True])
def test_de_vacaciones_tampoco_gana_otro_tipo_que_ya_perdia(dormido):
    """Los puertos dicen impresora y su anuncio, con menos puntos, ordenador: a la vuelta no se cambian los papeles."""
    perfil, t = None, AHORA
    dicho, vale = _type_from_services([{"name": "ipp", "port": 631}], [631])

    def otra(puertos, despierto=True):
        nonlocal perfil
        tipos = [dato("type", "Servicios de red", dicho, vale, t)] if puertos == [("ipp", 631)] else []
        anuncio = [dato("type", "SSDP/UPnP", "PC / Servidor Windows", vale - 8, t)] if despierto else []
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([*tipos, *anuncio], puertos), device=EQUIPO, now=t)
        return perfil["detected_type"]
    assert otra([("ipp", 631)]) == "Impresora"
    for _ in range(RONDAS + 2):
        t += timedelta(minutes=15)
        assert otra([("http", 80)]) == "Impresora"
    for _ in range(60 if dormido else 0):
        t += timedelta(days=1)
        assert otra([], despierto=False) == "Impresora"
    t += timedelta(days=0 if dormido else 60)
    assert otra([("http", 80)]) == "Impresora"


def test_un_tipo_que_solo_se_recuerda_no_recupera_fuerza():
    """Preguntado a diario durante 32 días sin que el puerto volviera: el día que algo dice otra cosa, gana lo de hoy."""
    dicho, vale = _type_from_services([{"name": "ipp", "port": 631}], [631])
    perfil = merge_profiles(None, ronda([dato("type", "Servicios de red", dicho, vale, AHORA)], [("ipp", 631), ("http", 80)]), device=EQUIPO,
                            now=AHORA)
    for n in range(1, DIAS_DE_SERVICIO + 3):
        t = AHORA + timedelta(days=n)
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([], [("http", 80)]), device=EQUIPO, now=t)
    assert perfil["detected_type"] == "Impresora" and [s["port"] for s in perfil["services"]] == [80], "nada lo contradice aún"
    perfil = merge_profiles(perfil, ronda([dato("type", "SSDP/UPnP", "PC / Servidor Windows", vale - 8, t)], [("http", 80)]), device=EQUIPO,
                            now=t + timedelta(minutes=15))
    assert perfil["detected_type"] == "PC / Servidor Windows"


def test_un_servicio_no_se_da_por_cerrado_por_los_dias_de_vacaciones():
    ipp, web = {"name": "ipp", "port": 631}, {"name": "http", "port": 80}
    servicios, _ = fusionar_servicios((), [ipp, web], AHORA, True)
    for n in range(RONDAS + 1):                 # contestaba al irse: ni un silencio apuntado
        t = AHORA + timedelta(days=45, minutes=15 * n)
        servicios, caduco = fusionar_servicios(servicios, [web], t, True)
        assert not caduco
    callado = next(s for s in servicios if s["port"] == 631)
    assert callado["missed"] == RONDAS + 1 and 1 <= callado["asked"] < 1.2 and sigue_abierto(callado, t)
    assert not sigue_abierto({**callado, "asked": 45}, t)
    for n in range(1, DIAS_DE_SERVICIO + 2):    # y preguntándole a diario, se va a los treinta
        servicios, caduco = fusionar_servicios(servicios, [web], t + timedelta(days=n), True)
    assert [s["port"] for s in servicios] == [80]
    # El que vuelve a contestar empieza de cero, aunque llegue con lo apuntado.
    otra_vez, _ = fusionar_servicios((), [callado], t, True)
    assert otra_vez == [{**ipp, "seen_at": t.isoformat()}]


def test_lo_que_otra_fuente_confirma_empieza_a_contar_desde_ahi():
    viejo = {**dato("name", "mDNS", "Sala-Portatil", 90, AHORA), "missed": 30, "asked": 10, "asked_at": (AHORA + timedelta(days=210)).isoformat()}
    hoy = AHORA + timedelta(days=211)
    nuevo = confirmar(viejo, hoy)
    assert not set(SILENCIO) & set(nuevo) and nuevo["confirmed_at"] == hoy.isoformat()
    callado = {**nuevo, "missed": RONDAS, "asked": DIAS_DE_GRACIA + 30}
    assert vigencia(callado, hoy + timedelta(days=400)) == 45, "la mitad a los treinta días, y dormido no baja más"


def test_dormido_no_parece_visto_hoy():
    perfil = merge_profiles(None, ronda([dato("type", "Servicios de red", "PC / Servidor Windows", 78, AHORA)],
                                        [("microsoft-ds", 445), ("netbios-ssn", 139)]), device=EQUIPO, now=AHORA)
    for i in range(1, 40):
        perfil = merge_profiles(copy.deepcopy(perfil), ronda([], []), device=EQUIPO, now=AHORA + timedelta(days=i))
    tipo = next(e for e in perfil["evidence"] if e["kind"] == "type")
    assert tipo["value"] == "PC / Servidor Windows" and tipo["observed_at"] == AHORA.isoformat() and not tipo.get("missed")


def _con_nombre(t, nombre=None, fuente="SNMP sysName", puntos=82):
    return ronda([dato("name", fuente, nombre, puntos, t)] if nombre else [], [("ssh", 22)])


@pytest.mark.parametrize("cada", [1, 3])
def test_el_nombre_guardado_no_se_confirma_a_si_mismo(cada):
    """El «DNS inverso» de cada ronda es la columna guardada, que nunca se vacía: repetía el nombre viejo para siempre."""
    perfil = merge_profiles(None, ronda([dato("name", "mDNS", "Sala-Portatil", 90, AHORA)], [("ssh", 22)]), device=EQUIPO, now=AHORA)
    for i in range(1, 24 * 40):
        t = AHORA + timedelta(hours=i)
        perfil = merge_profiles(perfil, _con_nombre(t, "Ana-Portatil") if i % cada == 0 else
                                _con_nombre(t, "Sala-Portatil", "DNS inverso", 58), device=EQUIPO, now=t)
        if perfil["detected_name"] != "Sala-Portatil":
            break
    assert perfil["detected_name"] == "Ana-Portatil" and DIAS_DE_GRACIA < i / 24 < DIAS_DE_GRACIA + 7
    assert merge_profiles(perfil, _con_nombre(t, "Sala-Portatil", "DNS inverso", 58), device=EQUIPO,
                          now=t)["detected_name"] == "Ana-Portatil"


def test_el_nombre_viejo_no_se_va_con_el_tipo_si_se_confirmo_hace_poco():
    """Al pasar a ser otro aparato se van los datos de entonces, y «de entonces» es la última vez que se supo, no la primera."""
    def acaba(confirmado):
        viejo = {**dato("name", "mDNS", "Sala-Portatil", 90, AHORA), "missed": RONDAS}
        if confirmado:
            viejo["confirmed_at"] = (AHORA + timedelta(days=50)).isoformat()
        antes = {**ronda([viejo, {**dato("type", "SSDP/UPnP", "PC / Servidor Windows", 80, AHORA), "missed": RONDAS}], []),
                 "last_identified": AHORA.isoformat()}
        t = AHORA + timedelta(days=60)
        return merge_profiles(antes, ronda([dato("type", "SSDP/UPnP", "Router / Gateway", 75, t)], [("http", 80)]), device=EQUIPO, now=t)
    assert acaba(False)["detected_type"] == acaba(True)["detected_type"] == "Router / Gateway"
    assert acaba(False)["detected_name"] is None and acaba(True)["detected_name"] == "Sala-Portatil"


def test_un_nombre_que_se_confirma_a_diario_no_se_pierde_por_una_ronda():
    perfil = merge_profiles(None, ronda([dato("name", "mDNS", "Sala-Portatil", 90, AHORA)], [("ssh", 22)]), device=EQUIPO, now=AHORA)
    t = AHORA
    for i in range(24 * 60):                                       # dos meses; una ronda de cada quince, nadie lo dice
        t += timedelta(hours=1)
        perfil = merge_profiles(perfil, _con_nombre(t, None if i % 15 == 0 else "Sala-Portatil"), device=EQUIPO, now=t)
    nombre = next(e for e in perfil["evidence"] if e["kind"] == "name")
    assert nombre["source"] == "mDNS" and nombre["observed_at"] == AHORA.isoformat(), "la fecha que se enseña es la de su fuente"
    otro = merge_profiles(copy.deepcopy(perfil), _con_nombre(t + timedelta(minutes=15), "Movil-de-Otro"), device=EQUIPO,
                          now=t + timedelta(minutes=15))
    assert otro["detected_name"] == "Sala-Portatil", "una ronda con otro nombre no lo cambia"
    for i in range(3 * RONDAS):                                    # ni en un día entero: hace un rato que se confirmó
        otro = merge_profiles(otro, _con_nombre(t + timedelta(hours=i + 1), "Movil-de-Otro"), device=EQUIPO,
                              now=t + timedelta(hours=i + 1))
    assert otro["detected_name"] == "Sala-Portatil"
    # Si de verdad cambió, ocho rondas seguidas y pasada la gracia, sí.
    for i in range(24 * 60):
        t += timedelta(hours=1)
        perfil = merge_profiles(perfil, _con_nombre(t, "Movil-de-Otro"), device=EQUIPO, now=t)
    assert perfil["detected_name"] == "Movil-de-Otro"


def test_las_rondas_en_silencio_se_cuentan_seguidas():
    perfil = merge_profiles(None, ronda([dato("name", "mDNS", "Sala-Portatil", 90, AHORA)], [("ssh", 22)]), device=EQUIPO, now=AHORA)
    for i in range(1, 3 * RONDAS):
        t = AHORA + timedelta(hours=i)
        perfil = merge_profiles(perfil, _con_nombre(t, "Sala-Portatil" if i % 3 == 0 else None), device=EQUIPO, now=t)
    assert next(e for e in perfil["evidence"] if e["kind"] == "name").get("missed", 0) == 2


@pytest.mark.parametrize("marca", [None, "Zhejiang Dahua", "TP-LINK TECHNOLOGIES CO.,LTD."])
def test_releer_un_perfil_no_lo_cambia(marca):
    """El modelo solo se da por cámara si algo dice que lo es; al releerlo, ese algo ya no estaba y perdía el tipo."""
    equipo_ = {**EQUIPO, "vendor": marca}
    perfil = {**ronda([dato("model", "WS-Discovery", "SD22A204TN", 90, AHORA), dato("type", "WS-Discovery", "Camara IP (ONVIF)", 90, AHORA)], []),
              "last_identified": AHORA.isoformat()}
    dichos = []
    for _ in range(3):
        perfil = {**perfil, **reclassify_profile(equipo_, copy.deepcopy(perfil))}
        dichos.append((perfil["detected_type"], perfil["confidence"]))
    assert len(set(dichos)) == 1 and "PTZ" in dichos[0][0]


@pytest.mark.parametrize("nombre", ["android-3", "android-1f2e3d4c5b6a7980.lan", "Android."])
def test_el_nombre_de_fabrica_tampoco_vale_si_llega_por_el_router(nombre):
    fila = {**EQUIPO, "hostname": nombre, "vendor": "Xiaomi Communications"}
    assert "android" not in visible_name(fila, {}).lower() and not is_identified(fila, {})
    assert visible_name({**fila, "hostname": "android-de-ana"}, {}) == "android-de-ana"


# -- el editor de reglas dice lo mismo que la lista -------------------------------------- #
@con_node
def test_el_editor_de_reglas_no_llama_sin_conexion_al_que_quiza_duerme(js):  # noqa: F811
    lista, previa = js("""
        state.devices = [{ id: 5, display_name: "Tele", ip: "192.168.1.5", online: false, maybe_asleep: "suele dormirse" },
                         { id: 6, display_name: "Nevera", ip: "192.168.1.6", online: false }];
        state.subnets = []; state.rules = []; populateRuleTargets();
        const lista = __el("#rule-target").innerHTML;
        __el("#rule-target").value = "dev:5"; draftRule = () => ({ target: "dev:5", mode: "block", days: [] }); renderRulePreview();
        return [lista, __el("#rule-preview").innerHTML];""")
    assert "Tele · 192.168.1.5 (quizá dormido)" in lista and "Nevera · 192.168.1.6 (sin conexión)" in lista
    assert "quizá esté dormido" in previa and "sin conexión" not in previa
