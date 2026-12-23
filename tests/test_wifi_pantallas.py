"""Lo que la pantalla del Wi‑Fi necesita: qué hacer aparte, a qué hora se BUSCARON las redes (no a qué hora
se leyó la lista) y cómo se llaman las de cada canal. Sin tarjeta inalámbrica: Windows es un doble.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import agent.wifi_info as w
from tests.test_wifi_info import MIA, YO, red

FALSA = red(1, ssid="Casa", bssid="DE:AD:00:00:00:01", security="abierta")


@pytest.fixture
def windows(monkeypatch):
    """Un Windows con Wi‑Fi: `redes` es lo que ve, `reloj` los segundos que pasan."""
    e = SimpleNamespace(redes=[MIA], reloj=1000.0, barridos=0, estado=w._CONECTADA, interfaces=1, falla=None)

    class Falso:
        def __enter__(self):
            if e.falla:
                raise w.WifiError(e.falla)
            return self

        def __exit__(self, *a):
            return False

        def interfaces(self):
            return [SimpleNamespace(guid=None, descripcion="Wi‑Fi de prueba", estado=e.estado)] * e.interfaces

        def barrer(self, guid):
            e.barridos += 1

        def redes(self, guid):
            return list(e.redes)
    monkeypatch.setattr(w, "_Wlan", Falso)
    monkeypatch.setattr(w, "_conexion", lambda *a: dict(YO))
    monkeypatch.setattr(w, "_reloj", lambda: e.reloj)
    monkeypatch.setattr(w, "_hora", lambda: f"hora-{e.reloj:.0f}")
    monkeypatch.setattr(w, "_busqueda", {"en_marcha": None, "hecha": None})
    return e


# -- a qué hora se buscaron ------------------------------------------------------------------- #
def test_sin_haberlo_pedido_no_se_sabe_a_que_hora_se_buscaron(windows):
    """Windows busca cuando quiere: la hora de lectura no es la de la búsqueda."""
    r = w.leer()
    assert (r["searched_at"], r["searching"]) == (None, False) and windows.barridos == 0


def test_la_hora_es_la_de_la_busqueda_y_solo_cuando_ha_terminado(windows):
    r = w.leer(scan=True)
    assert (r["searched_at"], r["searching"]) == (None, True), "la lista todavía es la de antes"
    windows.reloj += w.TARDA_EN_BUSCAR - 1
    assert w.leer()["searching"] is True
    windows.reloj += 1
    r = w.leer()
    assert (r["searched_at"], r["searching"]) == ("hora-1000", False)
    # Otra búsqueda: mientras dura vale la anterior.
    windows.reloj = 1060.0
    r = w.leer(scan=True)
    assert (r["searched_at"], r["searching"]) == ("hora-1000", True)
    windows.reloj += w.TARDA_EN_BUSCAR
    assert w.leer()["searched_at"] == "hora-1060"


def test_pulsar_buscar_varias_veces_seguidas_no_aplaza_la_hora_para_siempre(windows):
    for _ in range(4):
        w.leer(scan=True)
        windows.reloj += w.TARDA_EN_BUSCAR / 2
    r = w.leer()
    assert windows.barridos == 4 and r["searched_at"] == "hora-1004" and r["searching"] is False


def test_pasado_un_rato_la_lista_ya_es_de_otra_busqueda(windows):
    w.leer(scan=True)
    windows.reloj += w.BUSQUEDA_VALE
    assert w.leer()["searched_at"] == "hora-1000"
    windows.reloj += 1
    assert w.leer()["searched_at"] is None


@pytest.mark.parametrize("que", ["sin permiso", "sin tarjeta", "sin conexion"])
def test_todas_las_respuestas_llevan_la_hora_aunque_no_se_sepa(windows, que):
    if que == "sin permiso":
        windows.falla = "sin_permiso"
    elif que == "sin tarjeta":
        windows.interfaces = 0
    else:
        windows.estado = 4
    r = w.leer(scan=True)
    assert "searched_at" in r and r["searched_at"] is None
    assert r["searching"] is (que == "sin conexion"), "solo busca si hay con qué"


# -- los avisos -------------------------------------------------------------------------------- #
def test_el_aviso_de_la_red_gemela_dice_que_pasa_y_que_hacer_por_separado(windows):
    windows.redes = [MIA, FALSA]
    w.leer(scan=True)
    windows.reloj += w.TARDA_EN_BUSCAR
    (a,) = w.leer()["analysis"]["warnings"]
    assert a["title"] == "Hay otra red llamada «Casa» y sin contraseña" and a["bssid"] == FALSA.bssid
    assert a["text"] == "Tu red pide contraseña y esta no: puede que la hayan puesto para que te conectes por error."
    assert a["action"] == ("Si no es tuya, no entres. En los equipos que la hayan usado, borra «Casa» de las redes "
                           "guardadas. También se borrará la tuya: ten a mano la contraseña de tu Wi‑Fi.")
    assert a["seen_at"] == "hora-1000"


def test_la_red_propia_sin_proteccion_tambien_separa_que_hacer():
    (a,) = w.analizar(YO, [red(6, rssi=-45, ssid="Casa", bssid=MIA.bssid, security="wep")])["warnings"]
    assert a["text"].endswith("pasa por ella.") and a["action"].startswith("Pon WPA2 o WPA3")
    assert a["seen_at"] is None


async def test_la_pantalla_puede_decir_es_mia_y_queda_dicho(client, windows):
    windows.redes = [MIA, FALSA]
    (a,) = (await client.get("/api/wifi")).json()["analysis"]["warnings"]
    assert (a["security_key"], a["accepted"]) == ("wifi:red_gemela:DE:AD:00:00:00:01", False)
    # La misma clave que en Seguridad: decirlo en un sitio vale para los dos.
    seguridad = (await client.get("/api/security")).json()
    (h,) = [f for f in seguridad["findings"] if f["key"] == a["security_key"]]
    assert h["action"] == a["action"] and h["buttons"]["accept"] == "Es mía"
    assert next(f for f in seguridad["looked"] if f["key"] == "wifi")["text"] == "1 aviso."
    await client.post("/api/security/accept", json={"key": a["security_key"]})
    (a,) = (await client.get("/api/wifi")).json()["analysis"]["warnings"]
    assert a["accepted"] is True
    r = (await client.get("/api/security")).json()
    assert next(f for f in r["looked"] if f["key"] == "wifi")["text"] == "Sin avisos."


# -- las redes de cada canal --------------------------------------------------------------------- #
def test_cada_canal_dice_como_se_llaman_sus_redes_de_mas_fuerte_a_menos():
    redes = [MIA, red(6, rssi=-70, ssid="Lejana", bssid="BB:11:22:33:44:01"),
             red(6, rssi=-40, ssid="Vecina", bssid="CC:11:22:33:44:02"),
             red(11, rssi=-55, ssid="", bssid="DD:11:22:33:44:03")]
    a = w.analizar(YO, redes)
    canales = {c["channel"]: c for c in a["channels"]}
    assert canales[6]["names"] == ["Vecina", "Lejana"] and a["current_channel"]["names"] == ["Vecina", "Lejana"]
    assert canales[11]["names"] == [None], "una red que oculta su nombre no se llama «»"
    assert canales[1]["names"] == []
    assert all(len(c["names"]) == c["networks"] for c in [*a["channels"], a["current_channel"]])


# -- cuando no se puede medir ----------------------------------------------------------------------- #
def test_sin_tarjeta_y_sin_conectar_dicen_que_se_puede_hacer(windows):
    windows.interfaces = 0
    r = w.leer()
    assert (r["title"], r["explanation"]) == (
        "Esta PC no tiene Wi‑Fi", "Aquí no se puede medir la señal. Todo lo demás funciona igual. Para medirla, abre la "
                                  "aplicación en un portátil.")
    windows.interfaces, windows.estado = 1, 4
    r = w.leer()
    assert (r["title"], r["explanation"], r["action"]) == (
        "El Wi‑Fi de esta PC no está conectado", "Puede que vaya por cable o que no tenga ninguna conexión.",
        "Conéctate a tu Wi‑Fi para medir su señal.")


def test_una_red_que_aparece_despues_no_lleva_la_hora_de_la_busqueda(windows):
    """Windows busca también por su cuenta: diría «vista a las 19:30» de una red que a esa hora no estaba."""
    aviso = lambda: w.leer()["analysis"]["warnings"]  # noqa: E731
    windows.redes = [MIA]
    w.leer(scan=True)
    windows.reloj += w.TARDA_EN_BUSCAR
    assert aviso() == []
    windows.redes, windows.reloj = [MIA, FALSA], windows.reloj + 600
    assert aviso()[0]["seen_at"] is None and w.leer()["searched_at"] == "hora-1000"
    w.leer(scan=True)
    windows.reloj += w.TARDA_EN_BUSCAR
    assert aviso()[0]["seen_at"] == f"hora-{windows.reloj - w.TARDA_EN_BUSCAR:.0f}"


def test_si_la_lista_se_lee_tarde_no_se_sabe_que_encontro_la_busqueda(windows):
    windows.redes = [MIA, FALSA]
    w.leer(scan=True)
    windows.reloj += w.TARDA_EN_BUSCAR + w.RECIEN_BUSCADO + 1
    assert w.leer()["analysis"]["warnings"][0]["seen_at"] is None
