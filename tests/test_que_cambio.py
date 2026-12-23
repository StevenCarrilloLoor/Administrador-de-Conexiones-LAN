"""«Qué cambió» en un equipo, con el mismo título que lleva en Seguridad si el puerto es un riesgo de ahora."""
from __future__ import annotations

from agent.device_events import contar_cambios
from tests.test_puertos_dificiles import router  # noqa: F401  (fixture)
from tests.test_revision_puertos import (  # noqa: F401  (fixture)
    ABIERTO, CERRADO, MUDO, Equipo, hacer, poner_sonda, red,
)

ABIERTO_23 = {"port": 23, "title": "Cámara patio se puede manejar desde tu red", "technical": "Telnet, puerto 23",
              "severity": "alta", "accepted": False}


def cambio(i, kind, antes, despues):
    return {"id": i, "timestamp": f"2026-12-{i:02d}T12:00:00+00:00", "kind": kind, "before": antes, "after": despues}


def contar(*cambios, abiertos=(), cerrados=()):
    return contar_cambios(list(cambios), {"ports": list(abiertos), "closed": list(cerrados)})


def test_un_puerto_con_riesgo_se_cuenta_como_en_seguridad():
    (c,) = contar(cambio(22, "port_open", None, "23"), abiertos=[ABIERTO_23])
    assert {k: c[k] for k in ("title", "technical", "severity", "accepted", "open_now", "before_text", "port")} == {
        "title": "Cámara patio se puede manejar desde tu red", "technical": "Telnet, puerto 23", "severity": "alta",
        "accepted": False, "open_now": True, "before_text": None, "port": 23}
    assert (c["id"], c["kind"], c["before"], c["after"]) == (22, "port_open", None, "23"), "lo de antes sigue igual"


def test_lo_que_ya_se_cerro_no_se_cuenta_como_un_riesgo_de_ahora():
    """Se abrió, se cerró y se volvió a abrir: solo la última vez es lo que hay ahora."""
    nuevo, cierre, viejo = contar(cambio(22, "port_open", None, "23"), cambio(20, "port_closed", "23", None),
                                  cambio(4, "port_open", None, "23"), abiertos=[ABIERTO_23])
    assert nuevo["severity"] == "alta"
    assert (cierre["title"], cierre["technical"], cierre["severity"]) == ("Cerró el puerto 23", "Telnet", None)
    assert (viejo["title"], viejo["technical"], viejo["severity"]) == ("Abrió el puerto 23", "Telnet", None)
    (c,) = contar(cambio(2, "port_closed", "5900", None), cerrados=[{"port": 5900, "state": CERRADO}])
    assert (c["title"], c["technical"], c["open_now"]) == ("Cerró el puerto 5900", "Pantalla compartida (VNC)", False)


def test_un_puerto_sin_riesgo_o_desconocido_se_dice_sin_adornos():
    a, b = contar(cambio(3, "port_open", None, "8009"), cambio(2, "port_open", None, "48123"),
                  abiertos=[{"port": 8009, "title": None, "technical": "Google Cast, puerto 8009", "severity": None,
                             "accepted": False}], cerrados=[{"port": 48123, "state": MUDO}])
    assert (a["title"], a["technical"], a["severity"], a["open_now"]) == ("Abrió el puerto 8009", "Google Cast", None, True)
    # Tapado o sin mirar no es cerrado.
    assert (b["title"], b["technical"], b["open_now"]) == ("Abrió el puerto 48123", None, None)


def test_el_fabricante_y_el_tipo_no_los_cambia_el_aparato():
    tipo, marca, modelo = contar(cambio(9, "type", "Dispositivo multimedia", "Cámara IP"),
                                 cambio(8, "manufacturer", "Dahua", "Imou"), cambio(7, "model", "IPC-T22", "IPC-A42"))
    assert (tipo["title"], tipo["before_text"]) == ("Ahora se reconoce como cámara IP", "Antes, como dispositivo multimedia")
    assert (marca["title"], marca["before_text"]) == ("Ahora se reconoce como Imou", "Antes, como Dahua")
    assert (modelo["title"], modelo["before_text"]) == ("Cambió de modelo", None)
    assert all(c["severity"] is None and c["open_now"] is None and c["port"] is None for c in (tipo, marca, modelo))
    (pc,) = contar(cambio(9, "type", None, "PC con Windows"))
    assert (pc["title"], pc["before_text"]) == ("Ahora se reconoce como PC con Windows", None)


async def test_la_ruta_lo_junta_con_los_puertos_de_ahora(client, app, red):  # noqa: F811
    sonda = Equipo({80: ABIERTO, 5900: ABIERTO})
    poner_sonda(app, sonda)
    await hacer(client, app, {"device_id": red})
    sonda.estados.update({23: ABIERTO, 5900: CERRADO})
    await hacer(client, app, {"device_id": red})
    r = (await client.get(f"/api/devices/{red}/changes")).json()
    assert r["device_id"] == red and r["first_seen"] == app.state.device_repo.get(red)["first_seen"]
    por = {(c["kind"], c["port"]): c for c in r["changes"]}
    assert por["port_open", 23]["title"] == "camara-patio se puede manejar desde tu red"
    assert por["port_open", 23]["severity"] == "alta" and por["port_open", 23]["accepted"] is False
    assert por["port_closed", 5900]["title"] == "Cerró el puerto 5900" and por["port_closed", 5900]["open_now"] is False
    await client.post("/api/security/accept", json={"key": "puerto:A4:00:00:00:00:09:23"})
    r = (await client.get(f"/api/devices/{red}/changes")).json()
    assert next(c for c in r["changes"] if c["port"] == 23)["accepted"] is True


async def test_sin_cambios_se_sabe_desde_cuando_sigue_igual(client, app, red):  # noqa: F811
    r = (await client.get(f"/api/devices/{red}/changes")).json()
    assert r["changes"] == [] and r["first_seen"]


def test_ahora_solo_se_dice_de_lo_que_se_reconoce_ahora():
    nuevo, viejo, marca = contar(cambio(20, "type", "Camara IP", "Apple (iPhone/iPad)"), cambio(9, "type", None, "Camara IP"),
                                 cambio(8, "manufacturer", None, "Imou"))
    assert nuevo["title"] == "Ahora se reconoce como Apple (iPhone/iPad)", "una marca no va en minúscula"
    assert viejo["title"] == "Se reconoció como camara IP" and marca["title"] == "Ahora se reconoce como Imou"
