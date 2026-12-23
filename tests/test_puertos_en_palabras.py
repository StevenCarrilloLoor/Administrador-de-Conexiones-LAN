"""Cada riesgo de puerto, contado para quien no sabe de puertos (lienzo aprobado, 22-dic-2026).

Qué pasa (para uno y para varios), su nombre técnico aparte, por qué importa, qué hacer y si
«se cierra» o «se protege», que es de donde salen los botones. Sin red.
"""
from __future__ import annotations

import re

import pytest

from agent.port_review import CERRAR, PROTEGER, RIESGOS, botones, evaluar, explicar, resultado

PATIO = {"name": "Cámara patio", "ip": "192.168.1.31", "type": "Camara IP", "page_url": "http://192.168.1.31:80/"}


def varias(n, tipo="Camara IP", **k):
    return [{"name": f"Equipo {i}", "ip": f"192.168.1.{30 + i}", "type": tipo,
             "page_url": f"http://192.168.1.{30 + i}:80/", **k} for i in range(n)]


@pytest.mark.parametrize("puerto,tipo,uno,varios,tecnico", [
    (23, "Camara IP", "Cámara patio se puede manejar desde tu red", "3 cámaras se pueden manejar desde tu red",
     "Telnet, puerto 23"),
    (37777, "Camara IP", "Cámara patio deja entrar a su control", "3 cámaras Dahua dejan entrar a su control",
     "Control de cámaras Dahua, puerto 37777"),
    (3389, "PC con Windows", "Cámara patio deja entrar a su escritorio", "3 PC dejan entrar a su escritorio",
     "Escritorio remoto de Windows, puerto 3389"),
    (554, "Camara IP", "Comprueba que el vídeo de Cámara patio pida contraseña",
     "Comprueba que el vídeo de 3 cámaras pida contraseña", "Vídeo en directo (RTSP), puerto 554"),
    (5900, None, "Cámara patio deja entrar a su pantalla", "3 equipos dejan entrar a su pantalla",
     "Pantalla compartida (VNC), puerto 5900"),
])
def test_primero_lo_que_pasa_y_detras_el_nombre_tecnico(puerto, tipo, uno, varios, tecnico):
    a, b = explicar(puerto, [PATIO]), explicar(puerto, varias(3, tipo))
    assert (a["title"], a["technical"]) == (uno, tecnico) and (b["title"], b["technical"]) == (varios, tecnico)


@pytest.mark.parametrize("tipos,como", [
    (["Camara IP", "Cámara / IoT"], "2 cámaras"), (["PC / laptop", "Portátil"], "2 PC"),
    (["Camara IP", "PC"], "2 equipos"), ([None, None], "2 equipos"),
    # Lo que puede ser otra cosa no se llama PC ni cámara: sería inventar.
    (["PC / impresora HP", "PC"], "2 equipos"), (["Camara/grabador Dahua", "Camara IP"], "2 equipos")])
def test_varios_solo_se_llaman_por_su_clase_si_todos_lo_son(tipos, como):
    r = explicar(23, [{"name": "x", "type": t} for t in tipos])
    assert r["title"] == f"{como} se pueden manejar desde tu red"


def test_todos_los_riesgos_llevan_cada_cosa_por_separado():
    for puerto in RIESGOS:
        for equipos in ([PATIO], varias(2)):
            r = explicar(puerto, equipos)
            assert r["title"] and r["action"].endswith(".") and r["mode"] in (CERRAR, PROTEGER), puerto
            assert r["technical"].endswith(f", puerto {puerto}")
            assert r["text"].endswith(".") or puerto == 554 and r["text"] == ""
            todo = " ".join([r["title"], r["text"], r["action"], *r["steps"]])
            assert not re.search(r"[{}]", todo), "quedó un hueco sin rellenar"
            assert not (r["text"] and r["text"] in r["action"]), "el porqué va aparte de qué hacer"
        if puerto != 1883:                      # habla de la domótica; quién es va en «qué hacer»
            assert "Cámara patio" in explicar(puerto, [PATIO])["title"]


def test_telnet_paso_a_paso_con_y_sin_pagina():
    r = explicar(23, [PATIO])
    assert r["text"] == ("Cuando alguien entra por ahí, su contraseña queda a la vista de cualquiera en tu red. Además, "
                         "es por donde entran los virus de cámaras y routers.")
    assert r["steps"] == ["Abre su página.", "Busca «Telnet» en Red o en Seguridad y apágalo.",
                          "Si no aparece, actualiza su programa interno o quítale internet."]
    # Sin página web no se manda a pulsar un botón que no existe.
    assert explicar(23, [{**PATIO, "page_url": None}])["steps"][0] == "Entra en su configuración."
    assert explicar(23, varias(2))["steps"][0] == "Abre la página de cada una (botón junto a su nombre)."
    assert explicar(23, varias(2, None))["steps"][0] == "Abre la página de cada uno (botón junto a su nombre)."
    assert explicar(23, varias(2, page_url=None))["steps"][0] == "Entra en la configuración de cada una."
    mezcla = explicar(23, [*varias(1), {**PATIO, "page_url": None}])["steps"][0]
    assert mezcla.endswith("Si no tiene botón, entra en su configuración.")
    sin_pagina = explicar(23, [*varias(1), {**PATIO, "page_url": None}])["action"]
    assert "«Telnet» en su configuración" in sin_pagina, "basta uno sin página para no mandar a ella"


def test_el_consejo_nombra_al_equipo_y_con_varios_no_repite_uno_solo():
    assert explicar(3389, [PATIO])["action"] == (
        "Si no lo usas, apágalo en Cámara patio: Configuración → Sistema → Escritorio remoto.")
    assert "apágalo en cada una de esas PC:" in explicar(3389, varias(2, "PC"))["action"]
    assert "escribe rtsp://192.168.1.31. " in explicar(554, [PATIO])["action"]
    assert "rtsp:// y la dirección que sale junto a su nombre" in explicar(554, varias(2))["action"]
    assert "None" not in explicar(554, [{"name": "x", "ip": None}])["action"]


def test_un_nombre_con_llaves_no_rompe_la_frase():
    assert explicar(23, [{**PATIO, "name": "Cámara {ip} {0}"}])["title"].startswith("Cámara {ip} {0} se puede")


@pytest.mark.parametrize("puerto,uno,varios", [
    (23, ("Ya lo cerré, compruébalo", None), ("Ya lo cerré en todas, compruébalo", None)),
    (5900, ("Ya lo cerré, compruébalo", None), ("Ya lo cerré en todas, compruébalo", None)),
    (3389, ("Ya lo cerré, compruébalo", "Está bien así"), ("Ya lo cerré en todas, compruébalo", "Están bien así")),
    # Actualizar o poner contraseña no cierra el puerto: comprobarlo diría siempre «sigue abierto».
    (37777, (None, "Ya lo hice"), (None, "Ya lo hice en todas")), (554, (None, "Ya lo hice"), (None, "Ya lo hice en todas"))])
def test_los_botones_salen_de_si_se_cierra_o_se_protege(puerto, uno, varios):
    par = lambda r: (r["buttons"]["check"], r["buttons"]["accept"])  # noqa: E731
    assert par(explicar(puerto, [PATIO])) == uno and par(explicar(puerto, varias(2))) == varios
    assert "todos" in "".join(filter(None, par(explicar(puerto, varias(2, None))))), "2 equipos: «en todos»"


def test_lo_que_no_es_un_riesgo_no_lleva_titulo_ni_botones():
    for r in (evaluar(8009), evaluar(48123), evaluar(445, "PC con Windows")):
        assert (r["severity"], r["title"], r["mode"], r["buttons"]) == (None, None, None, botones(None))
    assert evaluar(8009)["technical"] == "Google Cast, puerto 8009" and evaluar(48123)["technical"] == "Puerto 48123"
    r = evaluar(23, "Camara IP", nombre="Cámara patio", page_url="http://192.168.1.31:80/")
    assert r["title"] == "Cámara patio se puede manejar desde tu red" and r["steps"][0] == "Abre su página."


def test_tras_comprobar_hay_tres_respuestas_distintas():
    assert resultado(23, "Cámara patio", True) == {
        "title": "Cerrado", "text": "Cámara patio: el puerto 23 ya está cerrado.",
        "note": "Queda guardado en «Ya cerrado» con su fecha."}
    sigue = resultado(23, "Cámara patio", False, "http://192.168.1.20/")
    assert (sigue["title"], sigue["text"]) == ("Sigue abierto", "Cámara patio: el puerto 23 sigue abierto.")
    assert sigue["note"] == ("Si «Telnet» no aparece en su página, actualiza su programa interno o quítale internet."), (
        "solo el paso que falta, no todo otra vez")
    nose = resultado(23, "Cámara patio", None)
    assert nose["title"] == "No se sabe" and "no contestó" in nose["text"] and "cerrado." in nose["text"]
    assert "PC sala: Configuración" in resultado(3389, "PC sala", False)["note"]
    assert resultado(48123, "PC sala", False)["note"] == ""
