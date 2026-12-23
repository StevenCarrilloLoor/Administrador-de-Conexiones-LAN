"""Qué routers hay en la casa y qué parte no se ve desde esta PC (agent/topology.py). Todo inventado y sin red."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent import topology as tp

AHORA = datetime(2026, 5, 20, 15, 0, tzinfo=timezone.utc)
RED = [{"cidr": "192.168.1.0/24", "gateway": "192.168.1.1"}]
HACE_MUCHO = datetime(2026, 2, 3, 15, 0, tzinfo=timezone.utc)


def equipo(i, mac, ip, nombre="", tipo="Red (router/AP Acme)", visto=AHORA, online=True):
    return {"id": i, "mac": mac, "ip": ip, "name": nombre or f"Equipo {i}", "type": tipo, "online": online,
            "last_seen": visto.isoformat()}


PRINCIPAL = equipo(1, "A4:00:00:00:00:01", "192.168.1.1", "Principal")
PASILLO = equipo(2, "A8:00:00:00:10:20", "192.168.1.50", "Pasillo")
SALA = equipo(3, "A8:00:00:00:77:20", "192.168.1.51", "Sala")
PRIVADA = {"tipo": "privada", "ip": "10.20.30.5", "at": AHORA.isoformat()}


def ver(*filas, **kw):
    kw.setdefault("redes", RED)
    return tp.describir(filas=list(filas), ahora=AHORA, **kw)


def papel(r, i):
    return next(x for x in r["routers"] if x["device_id"] == i)


@pytest.mark.parametrize("tipo, estado, dice", [
    ("privada", "yes", "10.20.30.5"), ("cgnat", "provider", "compartida"), ("publica", "none", "dirección propia"),
    (None, "unknown", "no cuenta")])
def test_por_delante_dice_solo_lo_que_se_sabe(tipo, estado, dice):
    r = tp.por_delante({"tipo": tipo, "ip": "10.20.30.5", "at": "x"} if tipo else None)
    assert r["state"] == estado and dice in r["text"] and "seguro" not in (r["title"] + r["text"]).lower()


def test_un_solo_router_que_sale_directo_no_avisa_de_nada():
    r = ver(PRINCIPAL, equipo(9, "A4:00:00:00:00:09", "192.168.1.9", tipo="Televisor"), salida={"tipo": "publica"})
    assert r["line"] is None and r["how"] == [] and [x["role"] for x in r["routers"]] == ["main"]


def test_el_principal_es_la_puerta_de_enlace_y_no_se_puede_cambiar():
    p = papel(ver(PRINCIPAL, PASILLO), 1)
    assert p["role"] == "main" and not p["can_set"]


def test_un_router_del_que_no_se_sabe_nada_lo_dice_y_cuenta_como_averiguarlo():
    r = ver(PRINCIPAL, PASILLO)
    x = papel(r, 2)
    assert x["role"] == "unknown" and "si es del tipo 192.168.1.x, lo suyo sale" in x["text"] and x["can_set"]
    assert r["line"] == ("La lista de equipos es la de tu router principal (192.168.1.x). Hay otro router en casa: lo que se "
                         "conecte a él puede no salir.")
    assert len(r["how"]) == 3


def test_la_linea_con_uno_delante_y_varios_en_casa():
    r = ver(PRINCIPAL, PASILLO, SALA, salida=PRIVADA)
    assert r["line"].endswith("Hay otro router por delante y 2 más en casa: lo que se conecte a ellos puede no salir.")
    solo = ver(PRINCIPAL, salida=PRIVADA)
    assert solo["line"].endswith("Hay otro router por delante: lo que se conecte a él no sale.")


def test_lo_que_dijo_el_dueno_manda_y_si_todos_amplian_no_se_avisa():
    macs = {PASILLO["mac"]: tp.AMPLIA, SALA["mac"]: tp.AMPLIA}
    r = ver(PRINCIPAL, PASILLO, SALA, papeles=macs, salida=PRIVADA, nadie=True)
    assert [x["role"] for x in r["routers"]] == ["main", "extends", "extends"] and r["line"] is None
    assert r["upstream"]["state"] == "nobody" and all(x["set_by_user"] for x in r["routers"][1:])
    otro = ver(PRINCIPAL, PASILLO, papeles={PASILLO["mac"]: tp.PROPIA})
    assert otro["line"].endswith("lo que se conecte a él no sale.")


def viejos(*ids, red="10.9.9", visto=HACE_MUCHO):
    return [equipo(i, f"B0:00:00:00:00:{i:02X}", f"{red}.{i}", tipo="Televisor", visto=visto, online=False) for i in ids]


def test_el_que_repartia_su_red_se_dice_en_pasado_con_su_fecha():
    """Se estuvo en su red en febrero y su otra cara (una MAC más allá) sigue en la de ahora."""
    otra_cara = equipo(20, "A8:00:00:00:10:1F", "10.9.9.1", visto=HACE_MUCHO, online=False)
    r = ver(PRINCIPAL, PASILLO, SALA, otra_cara, *viejos(21, 22, 23), antiguas=[("10.9.9.1", otra_cara["mac"])])
    x = papel(r, 2)
    assert x["role"] == "was_own" and "El 3 feb repartía su propia red (10.9.9.x)" in x["text"]
    assert "3 equipos que se vieron en ella" in x["text"] and "no se sabe si la sigue" in x["text"]
    assert papel(r, 3)["role"] == "unknown", "el otro de la misma marca no hereda nada"


def test_el_que_repartia_es_un_router_aunque_hoy_se_identifique_mal():
    pc = equipo(2, PASILLO["mac"], "192.168.1.50", tipo="PC con Windows")
    assert papel(ver(PRINCIPAL, pc, antiguas=[("10.9.9.1", "A8:00:00:00:10:1F")]), 2)["role"] == "was_own"
    assert len(ver(PRINCIPAL, pc)["routers"]) == 1


@pytest.mark.parametrize("caso", ["telefono", "esta_pc", "empate", "lejos", "misma_red"])
def test_cuando_no_se_puede_decir_que_repartia(caso):
    mac, ip, filas, propias = "A8:00:00:00:10:1F", "10.9.9.1", [PRINCIPAL, PASILLO], set()
    if caso == "telefono":
        ip = "192.168.43.1"
    if caso == "esta_pc":
        propias = {mac}
    if caso == "empate":
        filas = [*filas, equipo(4, "A8:00:00:00:10:1E", "192.168.1.52")]
    if caso == "lejos":
        mac = "A8:00:00:00:10:40"
    if caso == "misma_red":
        ip = "192.168.1.254"
    assert papel(ver(*filas, antiguas=[(ip, mac)], propias=propias), 2)["role"] == "unknown"


def test_los_equipos_de_otra_casa_con_las_mismas_direcciones_no_se_cuentan():
    mac = "A8:00:00:00:10:1F"
    r = ver(PRINCIPAL, PASILLO, *viejos(21, 22), antiguas=[("10.9.9.1", mac)], anotadas={21: mac, 22: "C0:00:00:00:00:99"})
    assert "Un equipo que se vio en ella no ha vuelto a salir." in papel(r, 2)["text"]


def test_el_router_con_su_red_ya_configurada_no_cuenta_como_ciego():
    r = ver(PRINCIPAL, PASILLO, redes=[*RED, {"cidr": "10.9.9.0/24", "gateway": "192.168.1.50", "routed": True}])
    assert papel(r, 2)["role"] == "watched" and "10.9.9.x" in papel(r, 2)["text"] and r["line"] is None


def test_si_su_red_esta_configurada_y_no_se_puede_mirar_se_dice_por_que():
    r = ver(PRINCIPAL, PASILLO, papeles={PASILLO["mac"]: tp.AMPLIA}, redes=[
        *RED, {"cidr": "10.9.9.0/24", "gateway": "192.168.1.50", "routed": True, "blind": "no está puesta la ruta"}])
    x = papel(r, 2)
    assert x["role"] == "own" and x["text"].endswith("(10.9.9.x), pero ahora no se puede mirar: no está puesta la ruta.")
    assert not x["can_set"] and not x["set_by_user"] and r["line"].endswith("no sale.")


@pytest.mark.parametrize("cambio", [{"tipo": "Televisor"}, {"visto": AHORA - timedelta(days=8)}, {"tipo": "PC / router ASUS"},
                                    {"tipo": "Huawei (movil/red)"}])
def test_solo_cuentan_los_routers_que_siguen_aqui(cambio):
    r = ver(PRINCIPAL, equipo(2, PASILLO["mac"], "192.168.1.50", **cambio))
    assert [x["device_id"] for x in r["routers"]] == [1] and r["line"] is None


def test_sin_red_no_se_inventa_una():
    r = tp.describir(filas=[PASILLO], redes=[], ahora=AHORA)
    assert r["network"] is None and r["routers"] == [] and r["line"] is None


@pytest.mark.parametrize("a, b, d", [("A8:00:00:00:10:20", "A8:00:00:00:10:1F", 1), ("AA:00:00:00:10:20", "A8:00:00:00:10:20", 0),
                                     ("A8:00:00:00:10:20", "A8:00:00:00:10:29", None), ("A9:00:00:00:10:20", "A8:00:00:00:10:20", None),
                                     ("A8:00:00:00:10:20", "A8:00:01:00:10:20", None), (None, "A8:00:00:00:10:20", None)])
def test_distancia_entre_dos_mac(a, b, d):
    assert tp.distancia(a, b) == d


# -- el servicio --------------------------------------------------------------------- #
def servicio(repos, dice="10.20.30.5"):
    s = type("S", (), {"red": "192.168.1.0/24@A4:00:00:00:00:01", "hora": AHORA, "pedidos": [], "dice": dice})()

    def direccion(ip):
        s.pedidos.append(ip)
        return s.dice() if callable(s.dice) else s.dice
    s.t = tp.TopologyService(repos["set"], router_ip=lambda: "192.168.1.1", clave=lambda: s.red, direccion=direccion,
                             now=lambda: s.hora)
    return s


def test_se_guarda_y_no_se_pregunta_otra_vez_hasta_seis_horas_despues(repos):
    s = servicio(repos)
    s.t.mirar()
    s.t.mirar()
    assert s.pedidos == ["192.168.1.1"] and s.t.salida() == PRIVADA
    s.hora += tp.CADA
    s.dice = None                                     # calla: lo que dijo sigue, con la hora en que lo dijo
    s.t.mirar()
    assert len(s.pedidos) == 2 and s.t.salida() == PRIVADA


def test_la_direccion_publica_de_la_casa_no_se_guarda(repos):
    s = servicio(repos, dice="8.8.4.4")
    s.t.mirar()
    assert s.t.salida()["tipo"] == "publica" and "8.8.4.4" not in repos["set"].get(tp.TopologyService.SALIDA)


def test_cada_red_tiene_lo_suyo_y_sin_saber_que_router_es_no_se_guarda(repos):
    s = servicio(repos)
    s.t.mirar()
    s.t.poner(None, tp.NADIE)
    assert s.t.nadie_delante()
    s.red = "192.168.1.0/24@C0:00:00:00:00:77"         # la casa de un amigo, con las mismas direcciones
    assert s.t.salida() is None and not s.t.nadie_delante()
    s.red = "192.168.1.0/24"
    s.t.mirar()
    assert len(s.pedidos) == 1 and s.t.salida() is None and not s.t.poner(None, tp.NADIE)


def test_si_se_cambia_de_red_mientras_contesta_no_se_apunta_a_la_nueva(repos):
    s = servicio(repos)

    def cambia():
        s.red = "192.168.1.0/24@C0:00:00:00:00:77"
        return "10.20.30.5"
    s.dice = cambia
    s.t.mirar()
    assert s.t.salida() is None and not repos["set"].get(tp.TopologyService.SALIDA)


def test_poner_y_quitar_lo_que_dice_el_dueno(repos):
    t = servicio(repos).t
    assert t.poner(PASILLO["mac"], tp.PROPIA) and t.papeles() == {PASILLO["mac"]: tp.PROPIA}
    assert not t.poner(PASILLO["mac"], "main") and not t.poner(PASILLO["mac"], tp.NADIE) and not t.poner(None, tp.PROPIA)
    assert t.poner(PASILLO["mac"], None) and t.papeles() == {}


@pytest.mark.parametrize("roto", ["", "[]", "{", '{"192.168.1.0/24@A4:00:00:00:00:01": 3}'])
def test_un_ajuste_estropeado_es_no_saber(repos, roto):
    t = servicio(repos).t
    repos["set"].set(t.SALIDA, roto)
    repos["set"].set(t.PAPELES, roto)
    assert t.salida() is None and t.papeles() == {} and not t.nadie_delante()


# -- la app entera ------------------------------------------------------------------ #
@pytest.fixture
def casa(app, seed, monkeypatch):
    """Un router principal, otro en el pasillo y la red donde se estuvo detrás de él. Nada puede salir a la red."""
    from agent.interfaces import ActiveSubnet
    from api.routers import devices, overview, topology
    red = [ActiveSubnet("eth0", "192.168.1.2", "192.168.1.0/24", "192.168.1.1", 254, "Ethernet")]
    for modulo in (devices, overview, topology):
        monkeypatch.setattr(modulo, "current_networks", lambda *a, **k: red)
        monkeypatch.setattr(modulo, "local_mac_addresses", lambda: frozenset({"A4:00:00:00:00:02"}))
    st = app.state
    monkeypatch.setattr(st.topology, "_clave", lambda: "192.168.1.0/24@A4:00:00:00:00:01")
    monkeypatch.setattr(st.topology, "_direccion", lambda ip: pytest.fail("pintar no pregunta nada al router"))
    monkeypatch.setattr(st.router_service, "upnp", None)
    seed(app, mac="A4:00:00:00:00:01", ip="192.168.1.1", vendor="Acme", dtype="Router / Gateway")
    st.pasillo = seed(app, mac="A8:00:00:00:10:20", ip="192.168.1.50", vendor="Acme", dtype="Red (router/AP Acme)").device_id
    return st


async def test_la_portada_y_la_pantalla_dicen_lo_mismo_sin_preguntar_a_nadie(client, casa):
    casa.topology.anotar("10.20.30.5")
    r = (await client.get("/api/topology")).json()
    assert r["upstream"]["state"] == "yes" and [x["role"] for x in r["routers"]] == ["main", "unknown"]
    assert (await client.get("/api/overview")).json()["scope_line"] == r["line"] and "por delante" in r["line"]


async def test_decir_que_hace_un_router_y_arrepentirse(client, casa):
    async def poner(**k):
        return await client.put("/api/topology/role", json=k)
    r = (await poner(device_id=casa.pasillo, role="extends")).json()
    assert r["routers"][1]["role"] == "extends" and r["line"] is None
    assert (await client.get("/api/overview")).json()["scope_line"] is None
    assert (await poner(device_id=casa.pasillo, role=None)).json()["routers"][1]["role"] == "unknown"
    assert (await poner(device_id=None, role="nobody")).status_code == 200 and casa.topology.nadie_delante()
    assert [(await poner(**k)).status_code for k in ({"device_id": 999, "role": "own"}, {"device_id": casa.pasillo, "role": "nobody"},
                                                     {"device_id": None, "role": "own"}, {"role": "main"})] == [404, 422, 422, 422]


async def test_la_red_donde_se_estuvo_sale_de_lo_que_vigila_la_app(client, casa, seed, app):
    casa.settings_repo.set("arp_baseline_10.9.9.1", "A8:00:00:00:10:1F")
    casa.settings_repo.set("arp_baseline_192.168.1.1", "A4:00:00:00:00:01")
    seed(app, mac="B0:00:00:00:00:21", ip="10.9.9.7", dtype="Televisor")
    x = (await client.get("/api/topology")).json()["routers"][1]
    assert x["role"] == "was_own" and "10.9.9.x" in x["text"] and "Un equipo" in x["text"]


async def test_comprobar_en_seguridad_tambien_apunta_por_donde_se_sale(client, casa, monkeypatch):
    leido = {"available": True, "complete": True, "mappings": [], "external_ip": "10.20.30.5", "router_ip": "192.168.1.1",
             "read_at": AHORA.isoformat(), "failed_at": None, "wan_status": None, "uptime_seconds": None}
    monkeypatch.setattr(casa.router_service, "leer", lambda: leido)
    monkeypatch.setattr(type(casa.router_service), "ultima", property(lambda self: leido))
    assert (await client.post("/api/security/check", json={})).status_code == 200
    assert casa.topology.salida()["ip"] == "10.20.30.5"


def test_al_router_solo_se_le_pide_la_direccion(monkeypatch):
    from tests.test_router_y_seguridad import ROUTER, RouterFalso, upnp
    falso = RouterFalso(ip="10.20.30.5")
    assert upnp(falso).direccion_de_salida(ROUTER) == "10.20.30.5"
    assert not any("PortMapping" in str(p) for p in falso.pedidos) and falso.pedidos


def test_leer_por_prefijo_no_trae_otros_ajustes(repos):
    for k, v in {"arp_baseline_10.0.0.1": "x", "arp_baselineX": "no", "auth_secret": "no", "zarp_baseline_1": "no"}.items():
        repos["set"].set(k, v)
    assert repos["set"].with_prefix("arp_baseline_") == {"10.0.0.1": "x"}
