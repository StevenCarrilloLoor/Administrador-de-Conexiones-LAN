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
from agent.evidence_memory import DIAS_DE_GRACIA, DIAS_DE_SERVICIO, RONDAS
from agent.identity_service import merge_profiles, reclassify_profile
from api.preferences import DEFINICION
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
    assert pendientes[REGLA]["text"].startswith("Lo diste por bueno cuando había otro router por delante; ya no lo hay.")
    # Aceptada otra vez, sabiendo ya que se llega desde internet, no vuelve más.
    repo.aceptar(REGLA, AHORA, sr.condiciones(REGLA, lectura(DIRECTO), []))
    assert revisar(DIRECTO, repo.todos())[1] == {REGLA} and revisar(DELANTE, repo.todos())[1] == {REGLA}


def test_recuperar_un_punto_se_lleva_sus_condiciones(db):
    repo = sr.AceptadosRepository(db)
    repo.aceptar(REGLA, AHORA, [sr.CON_OTRO_DELANTE])
    repo.aceptar("sin_revisar", AHORA, ["A4:00:00:00:00:01"])
    repo.aceptar("sin_revisar_nada", AHORA)
    assert repo.quitar(REGLA) and repo.quitar("sin_revisar") and not repo.quitar(REGLA)
    assert set(repo.todos()) == {"sin_revisar_nada"}


async def test_aceptar_en_la_app_recuerda_como_estaba(client, app, con_router, seed):  # noqa: F811
    st = app.state
    i = seed(app, mac="A4:00:00:00:00:30", ip="192.168.1.30").device_id
    ahora = iso(datetime.now(timezone.utc))
    with st.db.connect() as c:
        c.execute("INSERT INTO device_ports (device_id, port, first_seen, last_open, last_checked, state)"
                  " VALUES (?, 23, ?, ?, ?, 'abierto')", (i, ahora, ahora, ahora))
    con_router.puertos, con_router.ip = [puerto(23, "192.168.1.30", 23)], DELANTE
    await client.post("/api/security/check")
    assert (await client.post("/api/security/accept", json={"key": REGLA})).status_code == 200
    assert (await client.post("/api/security/accept", json={"key": "sin_revisar"})).status_code == 200
    assert {f"{REGLA}|delante", "sin_revisar|A4:00:00:00:00:30"} < set(sr.AceptadosRepository(st.db).todos())

    async def ver():
        r = (await client.get("/api/security")).json()
        ficha = (await client.get(f"/api/devices/{i}/ports")).json()
        reglas = next(p for p in ficha["ports"] if p["port"] == 23)["rules"]
        return {h["key"] for h in r["findings"]}, {h["key"] for h in r["accepted"]}, [x["accepted"] for x in reglas]
    pendientes, aceptados, en_la_ficha = await ver()
    assert REGLA in aceptados and "sin_revisar" in aceptados and REGLA not in pendientes and en_la_ficha == [True]
    con_router.ip = DIRECTO
    await client.post("/api/security/check")
    pendientes, aceptados, en_la_ficha = await ver()
    assert REGLA in pendientes and REGLA not in aceptados and en_la_ficha == [False], "la ficha y Seguridad dicen lo mismo"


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


def _con_nombre(t, nombre=None):
    return ronda([dato("name", "DNS inverso", nombre, 58, t)] if nombre else [], [("ssh", 22)])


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
    assert otro["detected_name"] == "Sala-Portatil", "un DNS atrasado no cambia el nombre"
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
