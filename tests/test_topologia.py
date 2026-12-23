"""Qué routers hay en la casa y qué parte no se ve desde esta PC (agent/topology.py). Todo inventado y sin red."""
from __future__ import annotations

import dataclasses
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


def test_de_la_red_de_otro_router_por_una_ruta_solo_salen_los_ya_conocidos():
    """Al otro lado de un router no se ve la MAC de nadie: un equipo nuevo no se puede apuntar, y no se promete."""
    ruta = {"cidr": "10.9.9.0/24", "gateway": "192.168.1.50", "routed": True}
    r = ver(PRINCIPAL, PASILLO, redes=[*RED, ruta])
    x = papel(r, 2)
    assert x["role"] == "watched" and x["partial"] and "(10.9.9.x), pero solo los equipos que ya se conocían: uno nuevo no sale" in x["text"]
    assert r["line"] == ("La lista de equipos es la de tu router principal (192.168.1.x). De la red de otro router (10.9.9.x) solo salen los "
                         "equipos que ya se conocían.") and len(r["how"]) == 3
    dos = ver(PRINCIPAL, PASILLO, SALA, redes=[*RED, ruta, {**ruta, "cidr": "10.9.8.0/24"}])
    assert "a él puede no salir. De las redes de otros routers (10.9.9.x y 10.9.8.x) solo salen" in dos["line"]
    fijo = {**equipo(9, "C4:00:00:00:00:01", "192.168.1.60", "Ampliador"), "online": True}
    r = ver(PRINCIPAL, fijo, PASILLO, redes=[*RED, ruta], papeles={fijo["mac"]: "extends"})
    assert [x["device_id"] for x in r["routers"]] == [1, 2, 9], "antes el que tapa algo"
    # A ciegas ya se dice que no se puede mirar; y con esta PC conectada también a esa red, salen todos.
    assert "solo salen" not in ver(PRINCIPAL, PASILLO, redes=[*RED, {**ruta, "blind": "no contestó"}])["line"]
    entera = ver(PRINCIPAL, PASILLO, redes=[*RED, {"cidr": "10.9.9.0/24", "gateway": "10.9.9.1"}, ruta])
    assert not papel(entera, 2)["partial"] and papel(entera, 2)["text"].endswith("(10.9.9.x).") and entera["line"] is None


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


# -- esta PC en dos redes a la vez, que es lo que aconseja la propia pantalla ----------- #
DOS = [*RED, {"cidr": "10.20.30.0/24", "gateway": "10.20.30.1"}]
DE_FUERA = equipo(6, "C4:00:00:00:00:01", "10.20.30.1", "El del proveedor")
OTRA_CARA = equipo(7, "A4:00:00:00:00:02", "10.20.30.5", "Principal (otra cara)")


def test_conectada_a_los_dos_no_falta_nada_por_ver():
    r = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=DOS, salida=PRIVADA)
    assert [(x["device_id"], x["role"]) for x in r["routers"]] == [(1, "main"), (6, "watched")], "su otra cara no es otro router"
    assert r["line"] is None and r["how"] == []
    assert r["upstream"]["state"] == "watched" and "cuelga de El del proveedor, y esta PC también" in r["upstream"]["text"]
    assert "por él sale" in papel(r, 1)["text"] and "por él sale" not in papel(r, 6)["text"]
    # Reconocida por la dirección que contó el router, aunque su MAC no se parezca.
    clonada = {**OTRA_CARA, "mac": "00:11:22:33:44:55"}
    assert [x["device_id"] for x in ver(PRINCIPAL, clonada, DE_FUERA, redes=DOS, salida=PRIVADA)["routers"]] == [1, 6]
    sin_nombre = ver(PRINCIPAL, OTRA_CARA, redes=DOS, salida=PRIVADA)
    assert sin_nombre["upstream"]["state"] == "watched" and "cuelga de otro, y esta PC" in sin_nombre["upstream"]["text"]
    # Se ve en las dos: no hace falta que el router lo cuente, ni que lo contara hace poco.
    for salida in (None, {**PRIVADA, "at": HACE_MUCHO.isoformat()}):
        u = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=DOS, salida=salida)["upstream"]
        assert u["state"] == "watched" and u["since"] is None and u["checked_at"] is None and "había" not in u["text"]


def _proveedor_y_patio():
    """Proveedor (192.168.0.x) › Principal (192.168.1.x) › Patio, que reparte de fábrica el mismo 192.168.0.x que el proveedor.
    Esta PC, por cable en el Principal y por Wi‑Fi en el Patio."""
    redes = [*RED, {"cidr": "192.168.0.0/24", "gateway": "192.168.0.1"}]
    patio = equipo(3, "A8:00:00:00:10:21", "192.168.0.1", "Patio")
    return redes, [PRINCIPAL, PASILLO, patio], {**PRIVADA, "ip": "192.168.0.5"}


def test_dos_redes_con_el_mismo_rango_no_son_la_misma():
    redes, filas, salida = _proveedor_y_patio()
    repetidor = equipo(4, "B8:00:00:00:10:21", "192.168.0.5", "Repetidor del patio")
    for extra in ([], [repetidor]):
        r = ver(*filas, *extra, redes=redes, salida=salida)
        assert r["upstream"]["state"] == "yes" and "192.168.0.5" in r["upstream"]["text"] and "Patio" not in r["upstream"]["text"]
        assert "Hay otro router por delante" in r["line"] and papel(r, 3)["role"] == "watched"
        assert not any(x["device_id"] == 2 for x in r["routers"]), "el Pasillo es la otra cara del Patio"
    assert papel(r, 4)["role"] == "unknown", "el que tiene esa dirección en la red del Patio no es el principal"


def test_la_direccion_de_hace_meses_no_esconde_al_router_que_la_tiene_hoy():
    patio = equipo(8, "A8:00:00:00:99:20", "10.20.30.5", "Router del patio")
    r = ver(PRINCIPAL, DE_FUERA, patio, redes=DOS, salida={**PRIVADA, "at": HACE_MUCHO.isoformat()})
    assert papel(r, 8)["role"] == "unknown" and r["upstream"]["since"] == "3 feb" and r["line"]
    assert ver(PRINCIPAL, DE_FUERA, patio, redes=DOS, salida={**PRIVADA, "at": None})["upstream"]["state"] == "yes"


def test_si_nadie_tiene_esa_direccion_no_se_da_por_vista():
    r = ver(PRINCIPAL, DE_FUERA, redes=DOS, salida=PRIVADA)
    assert r["upstream"]["state"] == "yes" and "Hay otro router por delante" in r["line"]
    sin_principal = ver(OTRA_CARA, DE_FUERA, redes=DOS, salida=PRIVADA)
    assert sin_principal["upstream"]["state"] == "watched", "aunque del principal no haya ni fila"


CIEGA = [RED[0], {**DOS[1], "blind": "ningún equipo contestó al último escaneo"}]
CALLADOS = [{**f, "online": False} for f in (OTRA_CARA, DE_FUERA)]


def test_una_red_que_ahora_no_se_puede_mirar_no_se_da_por_vista():
    ciega = CIEGA
    r = ver(PRINCIPAL, *CALLADOS, redes=ciega, salida=PRIVADA)
    x = papel(r, 6)
    assert x["role"] == "blind" and not x["can_set"] and not x["set_by_user"]
    assert x["text"] == ("Esta PC también está conectada a él, pero ahora no se puede mirar su red: ningún equipo contestó al último "
                         "escaneo.")
    assert r["upstream"]["state"] == "blind" and r["upstream"]["text"].endswith("su red: ningún equipo contestó al último escaneo.")
    assert r["line"] == ("La lista de equipos es la de tu router principal (192.168.1.x). Hay otro router en casa: ahora no se puede "
                         "mirar lo que se conecte a él."), "es el mismo: se cuenta una vez, y su red no se da por incluida"
    assert r["how"] == [], "«Conectar esta PC a los dos» ya está hecho"
    sin_fila = ver(PRINCIPAL, CALLADOS[0], redes=ciega, salida=PRIVADA)
    assert "Hay otro router por delante: ahora no se puede mirar lo que se conecte a él." in sin_fila["line"], "ni sin haberlo visto"
    # Si la que no contesta es la del principal, sigue siendo el principal: eso ya lo dice «Red actual».
    primera = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=[{**RED[0], "blind": "x"}, DOS[1]], salida=PRIVADA)
    assert primera["line"] is None and papel(primera, 1)["role"] == "main"
    con_otro = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, PASILLO, redes=[{**RED[0], "blind": "x"}, DOS[1]], salida=PRIVADA)
    assert "(192.168.1.x y 10.20.30.x)" in con_otro["line"], "no se llama principal a la red del otro"


def test_si_alguien_de_esa_red_esta_en_linea_lo_suyo_sale():
    """`blind` también se pone si el router calló un escaneo o si no dio tiempo a mirarla entera: la línea iba y venía."""
    portatil = equipo(9, "D0:00:00:00:00:09", "10.20.30.77", "Portátil de Ana", tipo="PC")
    r = ver(PRINCIPAL, *CALLADOS, portatil, redes=CIEGA, salida=PRIVADA)
    assert papel(r, 6)["role"] == r["upstream"]["state"] == "watched" and r["line"] is None
    # Esta PC también tiene dirección en esa red, y siempre está en línea: no cuenta.
    sola = ver(PRINCIPAL, *CALLADOS, portatil, redes=CIEGA, salida=PRIVADA, propias={portatil["mac"]})
    assert papel(sola, 6)["role"] == "blind"


def test_en_una_red_a_ciegas_ningun_router_dice_que_lo_suyo_sale():
    repetidor, otro = (equipo(i, f"D8:00:00:00:{i}0:21", f"10.20.30.{i}", online=False) for i in (30, 31))
    r = ver(PRINCIPAL, PASILLO, *CALLADOS, repetidor, otro, redes=CIEGA, salida=PRIVADA,
            papeles={repetidor["mac"]: "extends", PASILLO["mac"]: "extends"})
    for i in (30, 31):
        assert papel(r, i)["role"] == "blind" and "sale en la lista" not in papel(r, i)["text"] and not papel(r, i)["can_set"]
    assert papel(r, 2)["role"] == "extends" and "otros 3 routers en casa: ahora no se puede mirar lo que se conecte a ellos" in r["line"]
    # Con uno del que de verdad falta saber algo, los consejos vuelven a servir.
    assert len(ver(PRINCIPAL, PASILLO, *CALLADOS, redes=CIEGA, salida=PRIVADA)["how"]) == 3


def test_un_movil_con_la_direccion_que_conto_el_router_no_es_su_otra_cara():
    """Proveedor y patio reparten los dos 192.168.0.x, y la dirección de internet del patio no se parece a la de su red."""
    redes, _, salida = _proveedor_y_patio()
    patio, movil = equipo(3, "BC:00:00:00:10:21", "192.168.0.1", "Patio"), equipo(4, "D0:00:00:00:00:04", "192.168.0.5", tipo="Teléfono")
    r = ver(PRINCIPAL, PASILLO, patio, movil, redes=redes, salida=salida)
    assert r["upstream"]["state"] == "yes" and "Patio" not in r["upstream"]["text"] and "por delante" in r["line"]


@pytest.mark.parametrize("tipo", ["Huawei (movil/red)", "PC / router ASUS", "Red / Movil (ZTE)", "Xiaomi (movil/IoT)", None])
def test_la_otra_cara_vale_si_es_de_la_marca_del_principal(tipo):
    """Por el lado de internet un router no dice que lo es: su tipo sale solo de la marca, y su MAC puede no parecerse."""
    marca = {**PRINCIPAL, "brand": "Acme"}
    cara = {**equipo(7, "00:11:22:33:44:55", "10.20.30.5", tipo=tipo), "brand": "Acme", "brand_only": True}
    r = ver(marca, cara, DE_FUERA, redes=DOS, salida=PRIVADA)
    assert r["upstream"]["state"] == "watched" and r["line"] is None and r["how"] == [] and not r["upstream"]["maybe"]
    assert [x["device_id"] for x in r["routers"]] == [1, 6]
    # De otra marca, sin saber la del principal, o si se sabe que es otra cosa (una tele de la marca), no se asegura nada.
    for principal, otra in ((marca, {**cara, "brand": "Otra"}), ({**PRINCIPAL, "brand": None}, {**cara, "brand": None}),
                            (marca, {**cara, "type": "TV (Acme)", "brand_only": False})):
        u = ver(principal, otra, DE_FUERA, redes=DOS, salida=PRIVADA)["upstream"]
        assert u["state"] == "yes" and u["maybe"]


def test_si_puede_ser_una_red_que_ya_se_mira_no_se_dice_que_no_sale():
    """La lista va por MAC: si el principal usa la misma en sus dos lados, la dirección que contó no la tiene nadie."""
    r = ver(PRINCIPAL, DE_FUERA, redes=DOS, salida=PRIVADA)
    assert r["upstream"]["maybe"] and r["line"].endswith("Hay otro router por delante: lo que se conecte a él puede no salir.")
    assert "en una red con esas direcciones (10.20.30.x)" in r["upstream"]["text"] and "Lo que esté conectado" not in r["upstream"]["text"]
    assert [c["title"] for c in r["how"]] == ["Cambiarlo a punto de acceso", "Mirarlo en su página"], "ya está conectada a dos"
    # Si esa red no se puede mirar ahora, no se dice que lo suyo ya sale; y vale también una red puesta a mano, sin router.
    ciega = ver(PRINCIPAL, redes=[RED[0], {**DOS[1], "blind": "nadie contestó"}], salida=PRIVADA)["upstream"]["text"]
    assert "sale en la lista, aunque ahora no se puede mirar (nadie contestó); si no, no sale." in ciega and "ya sale" not in ciega
    assert ver(PRINCIPAL, redes=[RED[0], {**DOS[1], "gateway": None}], salida=PRIVADA)["upstream"]["maybe"]
    # Sin ninguna red con esas direcciones, o si es la de un router que cuelga del principal, no hay duda.
    redes, filas, salida = _proveedor_y_patio()
    for r in (ver(PRINCIPAL, salida=PRIVADA), ver(*filas, redes=redes, salida=salida),
              ver(PRINCIPAL, salida={**PRIVADA, "ip": "192.168.1.5"})):
        assert r["upstream"]["state"] == "yes" and not r["upstream"]["maybe"] and "no sale en la lista" in r["upstream"]["text"]


def test_la_red_de_delante_puesta_como_ruta_tambien_se_mira():
    ruta = {"cidr": "10.20.30.0/24", "gateway": "192.168.1.1", "routed": True}
    r = ver(PRINCIPAL, redes=[*RED, ruta], salida=PRIVADA)
    assert r["upstream"]["state"] == "watched" and r["upstream"]["partial"] and "pero solo los equipos que ya se conocían" in r["upstream"]["text"]
    assert r["line"].endswith("De la red de otro router (10.20.30.x) solo salen los equipos que ya se conocían.") and r["how"]
    ciega = ver(PRINCIPAL, redes=[*RED, {**ruta, "blind": "nadie contestó"}], salida=PRIVADA)
    assert ciega["upstream"]["state"] == "blind" and ciega["upstream"]["text"].endswith("pero ahora no se puede: nadie contestó.")
    assert "ahora no se puede mirar lo que se conecte a él" in ciega["line"] and ciega["how"] == [] and not ciega["upstream"]["partial"]
    # Quien dijo que ese otro no tiene nada más lo sigue diciendo: que nadie conteste allí es lo normal.
    for motivo in (None, "nadie contestó"):
        nada = ver(PRINCIPAL, redes=[*RED, {**ruta, "blind": motivo}], salida=PRIVADA, nadie=True)
        assert nada["upstream"]["state"] == "nobody" and nada["line"] is None and nada["how"] == []
    # Una ruta a otra red, o por otro router, no dice nada del de delante.
    for otra in ({**ruta, "cidr": "10.9.9.0/24"}, {**ruta, "gateway": "192.168.1.50"}):
        assert ver(PRINCIPAL, redes=[*RED, otra], salida=PRIVADA)["upstream"]["state"] == "yes"


def test_una_ruta_mas_ancha_que_la_red_de_casa_tampoco_se_ve_entera():
    ancha = {"cidr": "192.168.0.0/20", "gateway": PASILLO["ip"], "routed": True}
    r = ver(PRINCIPAL, PASILLO, redes=[*RED, ancha])
    assert papel(r, 2)["partial"] and "(192.168.0.0/20) solo salen los equipos que ya se conocían." in r["line"]


def test_de_una_red_a_la_que_esta_pc_esta_conectada_no_se_dice_que_uno_nuevo_no_sale():
    ruta = {"cidr": "10.20.30.0/24", "gateway": "192.168.1.1", "routed": True}
    for tarjeta in (DOS[1], {**DOS[1], "gateway": None}):
        r = ver(PRINCIPAL, DE_FUERA, redes=[RED[0], tarjeta, ruta], salida=PRIVADA)
        assert "ya se conocían" not in r["upstream"]["text"] + r["line"] and r["upstream"]["maybe"]
    # Y la fila de un router al que está conectada habla de su red, no de la que haya detrás: esa la dice la línea.
    for motivo, dice in ((None, "(10.9.9.x) solo salen"), ("nadie contestó", "(10.9.9.x) ahora no se puede mirar: nadie contestó.")):
        r = ver(PRINCIPAL, DE_FUERA, redes=[*DOS, {"cidr": "10.9.9.0/24", "gateway": DE_FUERA["ip"], "routed": True, "blind": motivo}])
        fila = papel(r, DE_FUERA["id"])
        assert fila["role"] == "watched" and not fila["partial"] and fila["text"].endswith("lo suyo sale en la lista.") and dice in r["line"]


def test_lo_que_el_router_conto_hace_meses_vale_si_la_ruta_contesta_hoy():
    vieja, ruta = {**PRIVADA, "at": HACE_MUCHO.isoformat()}, {"cidr": "10.20.30.0/24", "gateway": "192.168.1.1", "routed": True}
    r = ver(PRINCIPAL, redes=[*RED, ruta], salida=vieja)
    assert r["upstream"]["state"] == "watched" and r["upstream"]["partial"] and r["upstream"]["since"] is None
    # Si no contesta, no se sabe si sigue ahí: se dice con su fecha, y que esa red no se puede mirar.
    r = ver(PRINCIPAL, redes=[*RED, {**ruta, "blind": "nadie contestó"}], salida=vieja)
    assert r["upstream"]["since"] and "(10.20.30.x) ahora no se puede mirar: nadie contestó." in r["line"]


def test_la_misma_red_por_dos_rutas_no_sale_como_vista_y_como_ciega():
    una = {"cidr": "10.9.9.0/24", "gateway": "192.168.1.1", "routed": True}
    r = ver(PRINCIPAL, redes=[*RED, una, {**una, "gateway": "192.168.1.77", "blind": "nadie contestó"}])
    assert "solo salen" in r["line"] and "no se puede mirar" not in r["line"]


def test_una_ruta_que_no_se_puede_mirar_se_dice_aunque_su_router_no_tenga_fila():
    """Se avisaba de que solo salían los conocidos y, al caerse la ruta, la línea se iba: parecía que ya se veía todo."""
    ruta = {"cidr": "10.9.9.0/24", "gateway": "192.168.1.1", "routed": True, "blind": "no está puesta la ruta"}
    r = ver(PRINCIPAL, redes=[*RED, ruta])
    assert r["line"] == ("La lista de equipos es la de tu router principal (192.168.1.x). La red de otro router (10.9.9.x) ahora no se puede "
                         "mirar: no está puesta la ruta.") and r["how"] == []
    dos = ver(PRINCIPAL, redes=[*RED, ruta, {**ruta, "cidr": "10.9.8.0/24", "blind": "nadie contestó"}])["line"]
    assert dos.endswith("Las redes de otros routers ahora no se pueden mirar (10.9.9.x: no está puesta la ruta; 10.9.8.x: nadie contestó).")
    # Si lo dice ya la fila de su router, o la del de delante, no se repite.
    assert "La red de otro router" not in ver(PRINCIPAL, PASILLO, redes=[*RED, {**ruta, "gateway": PASILLO["ip"]}])["line"]
    assert "La red de otro router" not in ver(PRINCIPAL, redes=[*RED, {**ruta, "cidr": "10.20.30.0/24"}], salida=PRIVADA)["line"]


def test_que_calle_el_router_que_lleva_a_una_red_no_la_deja_a_ciegas_si_sigue_en_linea():
    ruta = {"cidr": "10.9.9.0/24", "gateway": "192.168.1.50", "routed": True, "blind": "no contestó", "silent": True}
    assert papel(ver(PRINCIPAL, PASILLO, redes=[*RED, ruta]), 2)["role"] == "watched"
    # Apagado, o a ciegas por otra razón (la ruta caída, nadie detrás), sí.
    for pasillo, red in (({**PASILLO, "online": False}, ruta), (PASILLO, {**ruta, "silent": False})):
        assert papel(ver(PRINCIPAL, pasillo, redes=[*RED, red]), 2)["role"] == "own"


def test_un_router_visto_en_otra_casa_con_el_mismo_rango_no_es_de_esta():
    anteayer = {**PASILLO, "online": False, "last_seen": (AHORA - timedelta(days=2)).isoformat()}
    alla, aqui = {2: "F0:00:00:00:00:01", 1: PRINCIPAL["mac"]}, {2: PRINCIPAL["mac"], 1: PRINCIPAL["mac"]}
    assert [x["device_id"] for x in ver(PRINCIPAL, anteayer, anotadas=alla)["routers"]] == [1]
    # Con el router de esta casa, sin saber con cuál se vio, si contesta ahora mismo o si no se sabe cuál es el de aquí: sí.
    for filas, con in (([PRINCIPAL, anteayer], aqui), ([PRINCIPAL, anteayer], {}), ([PRINCIPAL, PASILLO], alla), ([anteayer], alla)):
        assert 2 in [x["device_id"] for x in ver(*filas, anotadas=con)["routers"]]


def test_lo_que_se_ve_hoy_manda_sobre_lo_que_conto_hace_meses():
    hoy = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=DOS, salida={"tipo": "publica", "at": HACE_MUCHO.isoformat()})["upstream"]
    assert hoy["state"] == "watched" and hoy["since"] is None
    assert ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=DOS, salida={"tipo": "publica", "at": AHORA.isoformat()})["upstream"]["state"] == "none"


def test_un_ajuste_guardado_a_medias_no_tumba_la_portada():
    assert ver(PRINCIPAL, DE_FUERA, PASILLO, redes=DOS, salida={"tipo": "privada", "at": AHORA.isoformat()})["upstream"]["state"] == "yes"


def test_tras_cambiar_de_router_solo_hay_un_principal():
    viejo = equipo(5, "E4:00:00:00:00:50", "192.168.1.1", "El de antes", visto=AHORA - timedelta(days=2), online=False)
    for filas in ([PRINCIPAL, viejo], [viejo, PRINCIPAL]):
        assert [(x["device_id"], x["role"]) for x in ver(*filas)["routers"]] == [(1, "main")]


def test_conectada_a_los_dos_saliendo_por_el_de_fuera():
    r = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, redes=DOS[::-1], salida={"tipo": "publica", "at": AHORA.isoformat()})
    assert [(x["device_id"], x["role"]) for x in r["routers"]] == [(6, "main"), (1, "watched")] and r["line"] is None
    assert r["network"] == "10.20.30.x"


def test_con_dos_redes_la_linea_nombra_las_dos_y_cada_router_la_suya():
    alla = equipo(8, "A8:00:00:00:99:20", "10.20.30.40", "Patio")
    r = ver(PRINCIPAL, OTRA_CARA, DE_FUERA, PASILLO, alla, redes=DOS, salida=PRIVADA)
    assert r["line"] == ("La lista de equipos es la de los routers a los que está conectada esta PC (192.168.1.x y 10.20.30.x). "
                         "Hay otros 2 routers en casa: lo que se conecte a ellos puede no salir.")
    assert "del tipo 192.168.1.x" in papel(r, 2)["text"] and "del tipo 10.20.30.x" in papel(r, 8)["text"]


def test_un_router_por_delante_con_el_mismo_rango_no_es_la_red_de_esta_pc():
    r = ver(PRINCIPAL, salida={"tipo": "privada", "ip": "192.168.1.5", "at": AHORA.isoformat()})
    assert r["upstream"]["state"] == "yes" and r["line"].endswith("lo que se conecte a él no sale.")


def test_el_satelite_no_hereda_lo_que_repartia_el_principal():
    satelite = equipo(2, "A4:00:00:00:00:05", "192.168.1.50", "Satélite")
    r = ver(PRINCIPAL, satelite, antiguas=[("10.9.9.1", PRINCIPAL["mac"])])
    assert papel(r, 2)["role"] == "unknown"
    # Pero si la MAC es exactamente la suya, no hay duda aunque el principal esté al lado.
    pegado = {**satelite, "mac": "A4:00:00:00:00:02"}
    assert papel(ver(PRINCIPAL, pegado, antiguas=[("10.9.9.1", pegado["mac"])]), 2)["role"] == "was_own"


def test_de_dos_redes_detras_se_dice_cual_no_se_puede_mirar():
    una, otra = ({"cidr": f"10.9.{n}.0/24", "gateway": "192.168.1.50", "routed": True} for n in (9, 8))
    x = papel(ver(PRINCIPAL, PASILLO, redes=[*RED, una, {**otra, "blind": "no está puesta la ruta"}]), 2)
    assert x["role"] == "own" and x["text"] == ("También se mira la red que hay detrás de él (10.9.9.x), pero ahora otra no se "
                                                "puede mirar (10.9.8.x: no está puesta la ruta).")
    x = papel(ver(PRINCIPAL, PASILLO, redes=[*RED, {**una, "blind": "a"}, {**otra, "blind": "b"}]), 2)
    assert x["text"] == "Reparte varias redes, pero ahora no se pueden mirar (10.9.9.x: a; 10.9.8.x: b)."


@pytest.mark.parametrize("tipo, titulo", [("privada", "Había otro router por delante"), ("publica", "No se veía otro router por delante")])
def test_lo_que_conto_hace_meses_se_dice_con_su_fecha(tipo, titulo):
    r = ver(PRINCIPAL, salida={"tipo": tipo, "ip": "10.20.30.5", "at": HACE_MUCHO.isoformat()})
    d = r["upstream"]
    assert d["title"] == titulo and d["since"] == "3 feb" and d["checked_at"] is None
    assert "Lo contó el router el 3 feb; desde entonces no ha vuelto a decirlo" in d["text"]
    if tipo == "privada":
        assert r["line"].endswith("El 3 feb había otro router por delante: lo que se conecte a él puede no salir.")
        r = ver(PRINCIPAL, PASILLO, papeles={PASILLO["mac"]: tp.PROPIA}, salida={**PRIVADA, "at": HACE_MUCHO.isoformat()})
        assert r["line"].endswith("había otro router por delante, y hay otro más en casa: lo que se conecte a ellos puede no salir.")
    reciente = tp.por_delante({**PRIVADA, "at": (AHORA - timedelta(days=30)).isoformat()}, ahora=AHORA)
    assert reciente["since"] is None and reciente["title"].startswith("Hay ") and reciente["checked_at"]


def test_primero_salen_los_que_tapan_algo():
    filas = [equipo(n, f"A8:00:00:{n:02X}:00:00", f"192.168.1.{n}", nombre, online=n != 14)
             for n, nombre in ((11, "A"), (12, "B"), (13, "C"), (14, "0"), (15, "D"))]
    papeles = {filas[0]["mac"]: tp.AMPLIA, filas[4]["mac"]: tp.PROPIA}
    r = ver(PRINCIPAL, *filas, papeles=papeles)
    assert [x["name"] for x in r["routers"]] == ["Principal", "D", "B", "C", "0", "A"]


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


async def test_que_el_router_calle_un_escaneo_no_hace_ir_y_venir_la_linea(client, casa, seed, app, monkeypatch):
    from agent.interfaces import ActiveSubnet
    from api.routers import devices, overview, topology
    cable = ActiveSubnet("eth0", "192.168.1.2", "192.168.1.0/24", "192.168.1.1", 254, "Ethernet")
    wifi = ActiveSubnet("wlan0", "10.20.30.7", "10.20.30.0/24", "10.20.30.1", 254, "Wi-Fi")
    for m in (devices, overview, topology):
        monkeypatch.setattr(m, "current_networks", lambda *a, **k: [cable, wifi])
    escaner = app.state.scanner
    escaner._scheduler, escaner._last_scan_at = object(), datetime.now(timezone.utc)
    seed(app, mac="C4:00:00:00:00:01", ip="10.20.30.1", hostname="proveedor", dtype="Red (router/AP Acme)")
    ana = seed(app, mac="D0:00:00:00:00:09", ip="10.20.30.77", hostname="Portatil-de-Ana", dtype="PC").device_id
    todos, lineas = {"192.168.1.1", "10.20.30.1", "10.20.30.77"}, []

    async def fila():
        return next(x for x in (await client.get("/api/topology")).json()["routers"] if x["ip"] == "10.20.30.1")
    for vistos in (todos, todos - {"10.20.30.1"}, todos, todos - {"10.20.30.1"}):
        escaner._observability([cable, wifi], vistos, True)
        lineas.append((await client.get("/api/overview")).json()["scope_line"])
    assert escaner.presence_gaps()["blind"] and len(set(lineas)) == 1 and (await fila())["role"] == "watched"
    # Un escaneo sin el Wi‑Fi, y Windows ya lo da otra vez: no se dice a la vez que está y que ya no está.
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET last_seen = '2026-01-01T00:00:00+00:00' WHERE ip LIKE '10.20.30.%' AND id = ?", (ana,))
        c.execute("UPDATE devices SET last_seen = ? WHERE ip = '10.20.30.1'", ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),))
    escaner._observability([cable], {"192.168.1.1"}, True)
    assert (await fila())["text"] == ("Esta PC también está conectada a él, pero ahora no se puede mirar su red: todavía no se ha "
                                      "escaneado desde que esta PC se conectó a ella.")
    de_ana = next(d for d in (await client.get("/api/devices")).json() if d["id"] == ana)
    assert "todavía no se ha escaneado" in de_ana["presence_unknown"]


async def test_la_marca_llega_a_la_otra_cara_del_principal(client, casa, seed, app, monkeypatch):
    from agent.interfaces import ActiveSubnet
    from api.routers import devices, overview, topology
    dos = [ActiveSubnet("eth0", "192.168.1.2", "192.168.1.0/24", "192.168.1.1", 254, "Ethernet"),
           ActiveSubnet("wlan0", "10.20.30.7", "10.20.30.0/24", "10.20.30.1", 254, "Wi-Fi")]
    for m in (devices, overview, topology):
        monkeypatch.setattr(m, "current_networks", lambda *a, **k: dos)
    seed(app, mac="A4:00:00:55:00:02", ip="10.20.30.5", vendor="Huawei Device Co., Ltd.", dtype="Huawei (movil/red)")
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET vendor = 'HUAWEI TECHNOLOGIES CO.,LTD' WHERE ip = '192.168.1.1'")
    casa.topology.anotar("10.20.30.5")
    assert (await client.get("/api/topology")).json()["upstream"]["state"] == "watched"
    # Una cámara de la marca no es el router. Ni son marca en común dos MAC al azar o dos prefijos sin dueño publicado.
    for cambio in ("device_type = 'Cámara'", "device_type = NULL, vendor = 'MAC aleatoria / localmente administrada'",
                   "vendor = 'IEEE Registration Authority'", "vendor = 'Private'"):
        with app.state.db.connect() as c:
            c.execute(f"UPDATE devices SET {cambio} WHERE ip IN ('192.168.1.1', '10.20.30.5')")
        assert (await client.get("/api/topology")).json()["upstream"]["maybe"], cambio
    with app.state.db.connect() as c:
        c.execute("UPDATE devices SET vendor = 'zte corporation' WHERE ip IN ('192.168.1.1', '10.20.30.5')")
    assert (await client.get("/api/topology")).json()["upstream"]["state"] == "watched"


async def test_que_calle_el_router_que_lleva_a_otra_red_tampoco_hace_ir_y_venir_la_linea(client, casa, monkeypatch):
    """De noche, sin nadie en línea detrás del Pasillo: su red parecía a ciegas un escaneo sí y otro no."""
    from agent.interfaces import ActiveSubnet
    from api.routers import devices, overview, topology
    cable = ActiveSubnet("eth0", "192.168.1.2", "192.168.1.0/24", "192.168.1.1", 254, "Ethernet")
    ruta = ActiveSubnet("routed:10.9.9.0/24", "", "10.9.9.0/24", "192.168.1.50", 254, "Red enrutada")
    for m in (devices, overview, topology):
        monkeypatch.setattr(m, "current_networks", lambda *a, **k: [cable, ruta])
    escaner, estado = casa.scanner, {"cidr": "10.9.9.0/24", "gateway": "192.168.1.50", "installed": True, "answers": True}
    escaner._scheduler, escaner._last_scan_at = object(), datetime.now(timezone.utc)
    monkeypatch.setattr(escaner, "routed_presence", type("Rutas", (), {"status": {"routes": [estado]}, "stop": lambda self: None})())
    lineas = []
    for vistos in ({"192.168.1.1", "192.168.1.50"}, {"192.168.1.1"}, {"192.168.1.1", "192.168.1.50"}):
        escaner._observability([cable], vistos, True)
        lineas.append((await client.get("/api/overview")).json()["scope_line"])
    assert len(set(lineas)) == 1 and lineas[0].endswith("(10.9.9.x) solo salen los equipos que ya se conocían.")
    escaner._observability([cable], {"192.168.1.1"}, True)
    assert "10.9.9.0/24" in escaner.presence_gaps()["silent"], "y el escáner sigue sin confirmar bajas"
    # Callado y además sin ruta: eso no lo arregla que el router esté en línea.
    caida = dataclasses.replace(ruta, down="Windows quitó la ruta")
    monkeypatch.setattr(topology, "current_networks", lambda *a, **k: [cable, caida])
    assert "Windows quitó la ruta" in next(x for x in (await client.get("/api/topology")).json()["routers"] if x["ip"] == "192.168.1.50")["text"]
    monkeypatch.setattr(topology, "current_networks", lambda *a, **k: [cable, ruta])
    # Si falla la consulta, o si nadie ha contestado nunca detrás, no es que callara el router.
    for rutas_bien, contesta in ((False, True), (True, False)):
        estado["answers"] = contesta
        escaner._observability([cable], {"192.168.1.1", "192.168.1.50"}, rutas_bien)
        assert "10.9.9.0/24" in (vista := escaner.presence_gaps())["blind"] and not vista["silent"]
        assert "no sale" in (await client.get("/api/overview")).json()["scope_line"]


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
