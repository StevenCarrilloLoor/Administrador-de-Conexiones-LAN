"""«¿Que le pasa?»: frases del lienzo, el dibujo de cada veredicto y el paso a paso. Sin red."""
from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest

from agent.device_diagnosis import diagnosticar
from test_casa_api import con_router  # noqa: F401

ROUTER, TELE = "192.168.1.1", "192.168.1.18"


def m(ms, pierde=0.0):
    return {"reachable": True, "latency_ms": ms, "packet_loss_pct": pierde}


NADA = {"reachable": False, "latency_ms": None, "packet_loss_pct": 100.0}
ABRE = {"reachable": True, "latency_ms": 2.0}
RECHAZA = {"reachable": True, "latency_ms": None}


def probar(equipo, router=m(3.0), *, tcp=None, nombre="Tele", en_linea=True, medio_pc="wifi", **kw):
    """`tcp`: {ip: lo que contesta}; por defecto nadie."""
    return diagnosticar(TELE, ROUTER, nombre=nombre, en_linea=en_linea, medio_pc=medio_pc,
                        ping=lambda ip, **k: router if ip == ROUTER else equipo,
                        tcp=lambda ip, puertos: (tcp or {}).get(ip, {"reachable": False}), **kw)


def dibujo(r):
    return [(x["layer"], x["state"], x["short"]) for x in r["layers"]], r["links"]


def pasos(r):
    return [(p["key"], p["state"], p["detail"]) for p in r["steps"]]


# -- las frases -------------------------------------------------------------------- #
def test_el_equipo_va_mal():
    r = probar(m(92.0, 20.0), puertos=(80,), tcp={TELE: ABRE})
    assert r["title"] == "La conexión de Tele va mal"
    assert r["text"] == ("Tarda en responder (92 ms; el router, 3 ms) y pierde 2 de cada 10 mensajes: "
                         "el problema está en su lado.")
    assert r["action"] == ("Acércalo al router o ponlo por cable. Si está lejos y usa la red de 5 GHz, prueba la de "
                           "2,4 GHz, que llega más lejos.")
    assert pasos(r) == [("router", "ok", "3 ms, sin pérdidas"), ("equipo", "mal", "92 ms, pierde 2 de cada 10"),
                        ("servicio", "ok", "contestan")]
    assert r["steps"][2]["name"] == "Sus funciones de red"
    assert dibujo(r) == ([("pc", "ok", "Por Wi‑Fi"), ("router", "ok", "3 ms"), ("equipo", "mal", "Pierde 2 de cada 10")],
                         ["ok", "mal"])
    assert [x["label"] for x in r["layers"]] == ["Esta PC", "Router", "Tele"]


@pytest.mark.parametrize("equipo, texto, corto", [
    (m(92.0), "Tarda en responder (92 ms; el router, 3 ms): el problema está en su lado.", "92 ms"),
    (m(4.0, 30.0), "Pierde 3 de cada 10 mensajes: el problema está en su lado.", "Pierde 3 de cada 10")])
def test_solo_se_dice_lo_que_falla(equipo, texto, corto):
    r = probar(equipo)
    assert r["text"] == texto and r["layers"][2]["short"] == corto


def test_sin_router_con_que_comparar_se_dice():
    assert probar(m(92.0, 20.0), NADA)["text"] == (
        "Tarda en responder (92 ms) y pierde 2 de cada 10 mensajes, pero el router no contesta, así que no se pudo "
        "comparar.")
    r = diagnosticar(TELE, None, nombre="Tele", en_linea=True, ping=lambda ip, **k: m(92.0), tcp=lambda *a: {})
    assert "no se sabe cuál es el router, así que no se pudo comparar" in r["text"]
    assert dibujo(r) == ([("pc", "ok", "Conectada"), ("router", "nd", "No se sabe"), ("equipo", "mal", "92 ms")],
                         ["nd", "mal"])
    assert [p["key"] for p in r["steps"]] == ["equipo"]


def test_se_conecta_bien():
    r = probar(m(4.0), nombre="PC sala")
    assert r["text"] == "Responde rápido (4 ms) y sin pérdidas."
    assert r["action"] == ("Ahora mismo la red va bien hasta PC sala. Si va lento, mira internet o el propio equipo; "
                           "si falla a ratos, repite la prueba cuando pase.")
    assert dibujo(r)[0][2] == ("equipo", "ok", "4 ms") and r["links"] == ["ok", "ok"]
    r = probar(NADA, puertos=(80,), tcp={TELE: ABRE})
    assert r["text"] == "No contesta a la prueba, pero sus funciones de red sí."
    assert pasos(r)[1:] == [("equipo", "nd", "no contesta"), ("servicio", "ok", "contestan")]
    assert dibujo(r)[0][2] == ("equipo", "ok", "Responde")


def test_el_problema_es_de_esta_pc():
    r = probar(m(190.0, 30.0), m(180.0, 30.0))
    assert r["text"] == ("El router tarda en responder (180 ms) y pierde 3 de cada 10 mensajes. "
                         "Desde aquí verás lentos todos los equipos.")
    assert dibujo(r) == ([("pc", "neutro", "Por Wi‑Fi"), ("router", "neutro", "180 ms"),
                          ("equipo", "neutro", "Lento desde aquí")], ["mal", "nd"])
    solo_pierde = probar(NADA, m(3.0, 30.0))
    assert solo_pierde["text"].startswith("El router pierde 3 de cada 10 mensajes. Desde aquí")
    assert dibujo(solo_pierde)[0][1:] == [("router", "neutro", "Pierde 3 de cada 10"), ("equipo", "nd", "No se sabe")]


def test_sin_conexion():
    r = probar(NADA, en_linea=False)
    assert (r["title"], r["text"]) == (
        "Tele está sin conexión", "No contesta, y la última vez que se miró la red tampoco estaba.")
    assert dibujo(r) == ([("pc", "ok", "Por Wi‑Fi"), ("router", "ok", "3 ms"), ("equipo", "ausente", "Sin conexión")],
                         ["ok", "suelto"])
    assert pasos(r)[1] == ("equipo", "no", "no contesta")


def test_en_linea_y_callado():
    r = probar(NADA)
    assert (r["title"], r["text"]) == (
        "Tele está en línea, pero no contesta a las pruebas",
        "Muchos móviles y teles no contestan a estas pruebas: no significa que falle.")
    assert dibujo(r)[0][2] == ("equipo", "callado", "En línea, no contesta") and r["links"] == ["ok", "ok"]
    assert pasos(r)[1] == ("equipo", "nd", "no contesta")


def test_ha_dejado_de_contestar():
    r = probar(NADA, habitual=True)
    assert r["text"] == "Está en línea, pero suele contestar siempre y ahora no."
    assert dibujo(r)[0][2] == ("equipo", "mal", "No contesta") and r["links"] == ["ok", "mal"]


def test_si_esta_pc_no_llega_al_router_del_equipo_no_se_dice_nada():
    r = probar(NADA, NADA, router_habitual=True, habitual=True, medio_pc="cable")
    assert dibujo(r) == ([("pc", "neutro", "Por cable"), ("router", "mal", "No contesta"),
                          ("equipo", "nd", "No se sabe")], ["roto", "nd"])
    assert [(p["state"], p["ok"]) for p in r["steps"]] == [("mal", False), ("nd", None)]


def test_un_router_que_solo_contesta_por_sus_puertos_esta_ahi():
    r = probar(m(4.0), NADA, tcp={ROUTER: ABRE}, router_habitual=True)
    assert r["verdict"] == "ok" and dibujo(r)[0][1] == ("router", "ok", "Responde") and r["links"] == ["ok", "ok"]
    assert r["steps"][0]["ok"] is None and r["steps"][0]["detail"] == "está, pero no se pudo medir"


def test_el_propio_router_no_sale_dos_veces():
    r = diagnosticar(ROUTER, ROUTER, nombre="Router", en_linea=True, es_router=True, medio_pc="cable",
                     ping=lambda ip, **k: m(180.0), tcp=lambda *a: {})
    assert dibujo(r) == ([("pc", "neutro", "Por cable"), ("equipo", "neutro", "180 ms")], ["mal"])
    assert r["text"].startswith("El router tarda en responder (180 ms). Desde aquí")


def test_de_otra_red_no_se_mide_nada():
    r = probar(NADA, en_linea=False, desconocido="es de otra red y desde aquí no se puede ver", red="Casa")
    assert r["text"] == "No se sabe si está en línea: es de otra red y desde aquí no se puede ver."
    assert r["other_network"] is True and r["steps"] == []
    assert dibujo(r) == ([("pc", "ok", "En «Casa»"), ("router", "neutro", "De «Casa»"), ("equipo", "nd", "No se sabe")],
                         ["ok", "nd"])
    sin_nombre = probar(NADA, en_linea=False, desconocido="es de otra red")
    assert dibujo(sin_nombre)[0][:2] == [("pc", "ok", "Por Wi‑Fi"), ("router", "neutro", "De esta red")]


def test_si_solo_falta_mirar_la_red_no_se_manda_a_cambiar_de_red():
    r = probar(NADA, en_linea=False, desconocido="la app no escanea la red desde las 14:20", otra_red=False)
    assert r["other_network"] is False and "misma red" not in r["action"]
    assert "En «" not in r["layers"][0]["short"]


@pytest.mark.parametrize("caso", [dict(en_linea=False, desconocido="es de otra red"), dict(en_linea=False),
                                  dict(en_linea=True)])
def test_sin_red_el_veredicto_es_de_esta_pc_y_no_se_mide(caso):
    """Decia «Tele no está conectada» y mandaba a mirar si estaba encendida: la que no tenia red era la PC."""
    def nadie(*a, **k):
        raise AssertionError("sin red no se pregunta a nadie")
    r = diagnosticar(TELE, ROUTER, nombre="Tele", medio_pc="sin_red", ping=nadie, tcp=nadie, **caso)
    assert r["verdict"] == "pc" and r["title"] == "Esta PC no está conectada a ninguna red"
    assert r["text"] == "Ni por cable ni por Wi‑Fi, así que no se puede saber qué le pasa a Tele."
    assert r["action"] == "Conecta el Wi‑Fi o el cable de esta PC y vuelve a probar." and r["steps"] == []
    assert dibujo(r) == ([("pc", "mal", "Sin red"), ("router", "nd", "No se sabe"), ("equipo", "nd", "No se sabe")],
                         ["roto", "nd"])
    solo = diagnosticar(ROUTER, ROUTER, nombre="Router", medio_pc="sin_red", es_router=True, ping=nadie, tcp=nadie,
                        **caso)
    assert [x["layer"] for x in solo["layers"]] == ["pc", "equipo"] and solo["links"] == ["roto"]


def test_sin_saber_si_esta_pc_tiene_red_no_se_pinta_en_verde():
    """Con la vigilancia de internet apagada no se sabe: solo lo dice que alguien conteste."""
    r = probar(NADA, NADA, medio_pc=None)
    assert dibujo(r)[0][0] == ("pc", "nd", "No se sabe")
    for contesta in (dict(equipo=NADA), dict(equipo=m(4.0), router=NADA),
                     dict(equipo=NADA, router=NADA, tcp={ROUTER: ABRE})):
        assert dibujo(probar(medio_pc=None, **contesta))[0][0] == ("pc", "ok", "Conectada"), contesta
    lejos = probar(NADA, en_linea=False, desconocido="es de otra red", medio_pc=None)
    assert dibujo(lejos) == ([("pc", "nd", "No se sabe"), ("router", "nd", "No se sabe"), ("equipo", "nd", "No se sabe")],
                             ["nd", "nd"])
    for pista in (dict(red="Casa"), dict(otra_red=False)):
        r = probar(NADA, en_linea=False, desconocido="no se sabe", medio_pc=None, **pista)
        assert r["layers"][0]["state"] == "ok" and r["links"] == ["ok", "nd"], pista


def test_un_router_que_esta_pero_no_se_pudo_medir_no_es_uno_que_no_contesta():
    r = probar(m(92.0), NADA, tcp={ROUTER: ABRE}, router_habitual=True)
    assert "pero el router no se pudo medir, así que no se pudo comparar" in r["text"]


# -- sus funciones de red se comprueban de verdad ------------------------------------- #
@pytest.mark.parametrize("respuesta, detalle, estado, ok", [
    (ABRE, "contestan", "ok", True), (RECHAZA, "cerradas ahora mismo", "no", None),
    ({"reachable": False}, "no contestan", "no", None)])
def test_que_conteste_al_ping_no_dice_que_funcione_lo_demas(respuesta, detalle, estado, ok):
    r = probar(m(4.0), puertos=(80, 554), tcp={TELE: respuesta})
    servicio = r["steps"][-1]
    assert (servicio["detail"], servicio["state"], servicio["ok"]) == (detalle, estado, ok) and r["verdict"] == "ok"


def test_rechazar_la_conexion_tambien_es_estar_ahi():
    r = probar(NADA, puertos=(80,), tcp={TELE: RECHAZA})
    assert r["verdict"] == "ok" and r["text"] == "No contesta a la prueba, pero está en línea: respondió por otra vía."


# -- paso a paso ------------------------------------------------------------------------ #
def test_cada_paso_se_cuenta_en_cuanto_se_sabe():
    """El equipo no contesta hasta que ya se conto lo del router."""
    contado, router_dicho = [], threading.Event()

    def paso(d):
        contado.append(d)
        if d["layer"] == "router":
            router_dicho.set()

    def ping(ip, **k):
        if ip == TELE:
            assert router_dicho.wait(10), "el router se conto antes de acabar el equipo"
        return m(3.0) if ip == ROUTER else m(92.0, 20.0)
    r = diagnosticar(TELE, ROUTER, nombre="Tele", en_linea=True, puertos=(80,), medio_pc="wifi", ping=ping,
                     tcp=lambda *a: ABRE, paso=paso)
    assert [d["layer"] for d in contado] == ["pc", "router", "equipo", "servicio"]
    assert [[p["state"] for p in d["steps"]] for d in contado] == [
        ["va", "va", "falta"], ["ok", "va", "falta"], ["ok", "mal", "va"], ["ok", "mal", "ok"]]
    assert [d["links"] for d in contado] == [["mide", "nd"], ["ok", "mide"], ["ok", "mal"], ["ok", "mal"]]
    assert contado[0]["title"] == "Midiendo Tele…" and contado[0]["text"] == "Tarda unos 10 segundos."
    assert contado[1]["text"] == "Tarda unos 10 segundos. El router ya contestó."
    assert [(x["state"], x["short"]) for x in contado[1]["layers"]] == [
        ("ok", "Por Wi‑Fi"), ("ok", "3 ms"), ("nd", "Midiendo…")]
    assert (contado[1]["ok"], contado[1]["state"], contado[1]["detail"]) == (True, "ok", "3 ms, sin pérdidas")
    assert contado[-1]["steps"] == r["steps"] and contado[-1]["links"] == r["links"]


def test_si_acaba_antes_el_equipo_no_se_dice_que_el_router_contesto():
    contado, equipo_dicho = [], threading.Event()

    def paso(d):
        contado.append((d["layer"], d["links"], d["text"]))
        if d["layer"] == "equipo":
            equipo_dicho.set()
    diagnosticar(TELE, ROUTER, nombre="Tele", en_linea=True, paso=paso, tcp=lambda *a: {},
                 ping=lambda ip, **k: m(4.0) if ip == TELE else (equipo_dicho.wait(10), NADA)[1])
    assert contado[1] == ("equipo", ["mide", "ok"], "Tarda unos 10 segundos.")
    assert contado[2][2] == "Tarda unos 10 segundos. El router no contesta."


def test_contarlo_no_puede_estropear_la_prueba():
    def paso(d):
        raise RuntimeError("se cerro el panel")
    assert probar(m(4.0), paso=paso)["verdict"] == "ok"


# -- por la API ---------------------------------------------------------------------------- #
async def test_la_api_difunde_los_pasos_y_contesta_al_final(app, client, seed, monkeypatch, con_router):  # noqa: F811
    import agent.device_diagnosis as dd
    import api.routers.home as home
    seed(app)
    i = (await client.get("/api/devices")).json()[0]["id"]
    monkeypatch.setattr(home, "diagnosticar", lambda *a, **k: dd.diagnosticar(
        *a, ping=lambda ip, **kw: m(3.0), tcp=lambda *x: {}, **k))
    dicho = []
    monkeypatch.setattr(app.state.ws, "broadcast_state_threadsafe", dicho.append)
    antes = datetime.now(timezone.utc)
    r = (await client.post(f"/api/devices/{i}/diagnose")).json()
    dicho = [x["data"] for x in dicho if x["type"] == "device_diagnose"]
    assert dicho[0]["layer"] == "pc" and {x["layer"] for x in dicho} >= {"pc", "equipo"}
    assert {x["device_id"] for x in dicho} == {i} and r["verdict"] == "ok" and r["layers"]
    assert antes <= datetime.fromisoformat(r["measured_at"]) <= datetime.now(timezone.utc)


async def test_la_api_sabe_que_esta_pc_no_tiene_red(app, client, seed, monkeypatch):
    import api.routers.home as home
    visto = []
    monkeypatch.setattr(home, "diagnosticar", lambda *a, **k: visto.append(k) or {"verdict": "x"})
    ident = seed(app).device_id
    app.state.scanner._current_gateways = {"192.168.1.0/24": "3C:5A:10:00:00:01"}
    app.state.defense.remember_name("3C:5A:10:00:00:01", "Casa")
    for estado, medio in (("sin_red", "sin_red"), ("ok", "wifi")):
        monkeypatch.setattr(app.state.connectivity.monitor, "current", lambda: {"status": estado, "medium": "wifi"})
        await client.post(f"/api/devices/{ident}/diagnose")
        assert visto[-1]["medio_pc"] == medio
    assert [v["red"] for v in visto] == [None, "Casa"], "sin red no esta en ninguna"


async def test_la_api_distingue_otra_red_de_red_sin_mirar(app, client, seed, monkeypatch):
    import api.routers.home as home
    visto = []
    monkeypatch.setattr(home, "diagnosticar", lambda *a, **k: visto.append(k["otra_red"]) or {"verdict": "x"})
    ident = seed(app).device_id
    for activa in (True, False):
        monkeypatch.setattr(home, "network_context", lambda *a, **k: {"network_active": activa})
        await client.post(f"/api/devices/{ident}/diagnose")
    assert visto == [False, True]


async def test_la_api_dice_el_nombre_de_la_red(app, client, seed, monkeypatch):
    import api.routers.home as home
    visto = []
    monkeypatch.setattr(home, "diagnosticar", lambda *a, **k: visto.append((k["red"], k["otra_red"])) or {"verdict": "x"})
    ident = seed(app).device_id
    await client.post(f"/api/devices/{ident}/diagnose")
    app.state.scanner._current_gateways = {"192.168.1.0/24": "3C:5A:10:00:00:01"}
    app.state.defense.remember_name("3C:5A:10:00:00:01", "Casa")
    await client.post(f"/api/devices/{ident}/diagnose")
    app.state.scanner._current_gateways["192.168.7.0/24"] = "3C:5A:10:00:00:02"
    await client.post(f"/api/devices/{ident}/diagnose")
    assert [v[0] for v in visto] == [None, "Casa", None], "con dos redes a la vez no se sabe cual nombrar"
