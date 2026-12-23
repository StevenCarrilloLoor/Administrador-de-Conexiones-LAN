"""Lo que las pantallas nuevas de internet piden al servidor: frases y datos.

Sin red ni reloj reales: la casa simulada es la de test_internet_monitor.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import agent.internet_monitor as im
from agent.internet_report import informe_texto
from test_conectividad_app import Casa as Conectada
from test_conectividad_app import app, client  # noqa: F401
from test_internet_monitor import T0, UTC, casa  # noqa: F401

SIN_VELOCIDAD = {"tests": [], "plan": {"down_mbps": None}}


def corte(causa, minutos=14, **extra):
    inicio = datetime(2026, 12, 21, 21, 3, tzinfo=UTC)
    fin = None if minutos is None else (inicio + timedelta(minutes=minutos)).isoformat()
    return {"cause": causa, "started_at": inicio.isoformat(), "ended_at": fin, **extra}


# -- frases ------------------------------------------------------------------------ #
def test_un_corte_acabado_va_en_pasado_y_uno_en_marcha_en_presente():
    assert im.frase_corte(corte(im.PROVEEDOR), UTC) == (
        "De 21:03 a 21:17 (14 min). El router funcionaba; falló el módem, la línea o el proveedor.")
    assert im.frase_corte(corte(im.PROVEEDOR, None), UTC) == (
        "Desde las 21:03, y sigue. El router funciona; el fallo está en el módem, la línea o el proveedor.")
    assert im.frase_corte(corte(im.ROUTER, 6), UTC) == "De 21:03 a 21:09 (6 min). Esta PC no llegaba al router."
    assert "Esta PC no llega al router." in im.frase_corte(corte(im.ROUTER, None), UTC)
    for causa in im.MALOS:
        assert im.causa_corta(causa) != im.causa_corta(causa, sigue=True), causa


def test_un_corte_sin_final_conocido_sigue_diciendo_lo_que_no_se_sabe():
    frase = im.frase_corte(corte(im.PROVEEDOR, unknown_end=1, end_reason=im.SIN_RED), UTC)
    assert frase.startswith("Desde las 21:03, al menos 14 min. El router funcionaba; falló")
    assert "No se sabe cuándo volvió, porque esta PC se quedó sin red" in frase


def test_pantalla_aviso_e_informe_dicen_lo_mismo(db):
    c = Conectada(db)
    c.pasar(60)
    c.internet = False
    c.pasar(600)

    def informe():
        return informe_texto(c.svc.monitor.report(), SIN_VELOCIDAD, dias=30, tz=UTC)
    ahora = "El router funciona; el fallo está en el módem, la línea o el proveedor."
    assert c.svc.monitor.current()["outage"]["text"] == f"Desde las 21:01, y sigue. {ahora}"
    assert c.svc.alerts.query()[0]["message"] == f"Sin internet. Desde las 21:01, y sigue. {ahora}"
    assert f"- 22/12/2026 21:01, sigue. {ahora}" in informe()
    c.internet = True
    c.pasar(30)
    antes = "El router funcionaba; falló el módem, la línea o el proveedor."
    frase = f"De 21:01 a 21:11 (10 min). {antes}"
    assert c.svc.monitor.report()["outages"][0]["text"] == frase
    assert c.avisos == [("Volvió internet", frase)]
    assert f"- 22/12/2026 21:01, 10 min. {antes}" in informe()


def test_el_informe_escribe_los_decimales_con_coma():
    dia = {"day": "2026-12-22", "observed_ms": 1_000_000_000, "down_ms": 900_000}
    informe = {"daily": [dia], "outages": [], "outage_counts": {}, "generated_at": T0.isoformat()}
    prueba = {"timestamp": T0.isoformat(), "download_mbps": 94.5, "upload_mbps": 38.0, "latency_ms": 7.4,
              "medium": "cable"}
    texto = informe_texto(informe, {"tests": [prueba], "plan": {"down_mbps": 300.0}}, dias=30, tz=UTC)
    assert "15 min (0,09 % de lo medido)" in texto
    assert "bajada 94,5 Mbps, subida 38 Mbps, respuesta 7,4 ms" in texto and "contratado: 300 Mbps" in texto


def test_las_explicaciones_son_las_del_lienzo():
    e = im.explicar
    assert e(im.OK)["explanation"] == "Esta PC llega al router y a internet, y encuentra las páginas."
    assert e(im.OK, dns_ok=None)["explanation"] == \
        "Esta PC llega al router y a internet. Falta comprobar si se encuentran las páginas."
    assert e(im.SIN_RED)["explanation"] == \
        "Ni por cable ni por Wi‑Fi, así que no se puede saber si internet funciona en casa."
    assert e(im.DNS)["explanation"].endswith(
        "El navegador dirá «No se puede acceder a este sitio» con cualquier página.")
    assert e(im.DNS)["action"] == ("Reinicia el router. Si se repite, llama a tu proveedor y dile que hay conexión, "
                                   "pero no se encuentran las páginas.")
    assert e(im.VPN)["action"].endswith("si no, del módem, de la línea o del proveedor.")


def test_sin_distinguir_dice_que_direccion_escribir(casa):  # noqa: F811
    casa.router = (False, None)
    casa.cae_el_proveedor()
    casa.medir(2, cada=5)
    actual = casa.m.current()
    assert actual["status"] == im.SIN_DISTINGUIR and actual["action"] == (
        "Escribe 192.168.1.1 en el navegador. Si se abre la página del router, el fallo es del módem, de la línea "
        "o del proveedor; si no se abre, reinicia el router.")
    assert "None" not in im.explicar(im.SIN_DISTINGUIR)["action"]


# -- las cuatro capas en la portada -------------------------------------------------- #
def capas(actual):
    return {c["layer"]: c for c in actual["layers"]}


def test_la_portada_trae_las_cuatro_capas_con_su_frase(casa):  # noqa: F811
    casa.medium, casa.router, casa.internet, casa.dns = "wifi", (True, 3.4), (True, 21.3), (True, 12.0)
    casa.medir(2)
    c = capas(casa.m.current())
    assert [(x["label"], x["state"], x["detail"]) for x in c.values()] == [
        ("Esta PC", "ok", "Conectada por Wi‑Fi, señal 25 %"), ("Router", "ok", "Responde en 3,4 ms"),
        ("Internet", "ok", "Responde en 21 ms"), ("Las páginas", "ok", "Se encuentran en 12 ms")]
    assert [x["short"] for x in c.values()] == ["Por Wi‑Fi, 25 %", "3,4 ms", "21 ms", "12 ms"]


@pytest.mark.parametrize("romper, estados", [
    (lambda c: c.cae_el_proveedor(), ["ok", "ok", "mal", "nd"]),
    (lambda c: (c.cae_el_proveedor(), setattr(c, "router", (False, None))), ["ok", "mal", "nd", "nd"]),
    (lambda c: setattr(c, "dns", (False, None)), ["ok", "ok", "ok", "mal"]),
    (lambda c: setattr(c, "portal", True), ["ok", "ok", "nd", "nd"]),
    (lambda c: setattr(c, "gateway", None), ["mal", "nd", "nd", "nd"]),
])
def test_tras_la_capa_que_falla_no_se_sabe(casa, romper, estados):  # noqa: F811
    casa.medir(2)
    casa.pasar(700)                       # la comprobacion de portal caduca a los diez minutos
    romper(casa)
    casa.medir(2, cada=5)
    actual = casa.m.current()
    assert [c["state"] for c in actual["layers"]] == estados
    assert all(c["detail"] for c in actual["layers"]), "un hueco no dice nada: se escribe «No se sabe»"


def test_mientras_se_comprueba_las_capas_no_contradicen_al_titulo(casa):  # noqa: F811
    casa.medir(3)
    casa.cae_el_proveedor()
    casa.medir(1, cada=5)                 # una mala suelta: sigue «Internet funciona»
    actual = casa.m.current()
    assert actual["checking"] and [c["state"] for c in actual["layers"]] == ["ok"] * 4
    otra = casa.nuevo()                   # la app se abre en pleno corte
    casa.medir(1, cada=5)
    actual = otra.current()
    assert actual["title"] == "Comprobando la conexión…"
    assert actual["explanation"] == "Se mide otra vez: lo de antes ya no vale."
    assert [(c["state"], c["short"]) for c in actual["layers"]] == [
        ("ok", "Por cable"), ("nd", "Midiendo…"), ("nd", "En espera"), ("nd", "En espera")]


# -- sin una medicion reciente --------------------------------------------------------- #
@pytest.mark.parametrize("espera, cuando", [(600, "hoy a las 15:00"), (86400, "ayer a las 15:00"),
                                            (6 * 86400, "el 20 dic a las 15:00")])
def test_sin_medicion_reciente_dice_la_ultima_y_si_funcionaba(casa, espera, cuando):  # noqa: F811
    casa.medir(1)
    casa.pasar(espera)
    actual = casa.m.current()
    assert actual["explanation"] == f"La última es de {cuando}, y entonces funcionaba. Lo de ahora no se sabe.".replace(
        "de el ", "del ")
    assert actual["last"] == {"measured_at": T0.isoformat(), "status": "ok", "worked": True}
    assert {c["state"] for c in actual["layers"]} == {"nd"} and actual["quality"] is None and actual["slow"] is None


def test_al_reabrir_la_app_se_cuenta_la_ultima_medicion_guardada(casa):  # noqa: F811
    assert casa.m.current()["title"] == "Aún no se ha medido la conexión" and casa.m.current()["last"] is None
    casa.cae_el_proveedor()
    casa.medir(2, cada=5)
    casa.pasar(3600)
    actual = casa.nuevo().current()
    assert actual["title"] == "Sin una medición reciente" and actual["last"]["worked"] is False
    assert actual["measured_at"] == (T0 + timedelta(seconds=5)).isoformat()
    assert "y entonces no funcionaba" in actual["explanation"]


def test_si_entonces_la_pc_no_tenia_red_no_se_dice_ni_si_ni_no(casa):  # noqa: F811
    casa.gateway = None
    casa.medir(1)
    casa.pasar(600)
    actual = casa.m.current()
    assert actual["last"]["worked"] is None and "y entonces esta PC no tenía red" in actual["explanation"]


def test_con_una_medicion_reciente_no_hay_last(casa):  # noqa: F811
    casa.medir(1)
    assert casa.m.current()["last"] is None


# -- va lento o a ratos ------------------------------------------------------------------ #
def test_va_a_ratos_cuando_se_pierde_en_varias_mediciones(casa):  # noqa: F811
    casa.medir(8)
    casa.internet, casa.perdida = (True, 180.0), 25.0
    casa.medir(1)
    casa.internet = (True, 18.0)
    casa.medir(1)
    actual = casa.m.current()             # 2 de 10 con un ping perdido de 4: 5 % de media
    assert actual["status"] == im.OK, "sigue habiendo internet: lo usan el panel y la prueba programada"
    assert actual["slow"] is True and actual["title"] == "Va lento o a ratos"
    assert actual["explanation"] == ("Responde, pero se pierde el 5 % de lo que se envía. "
                                     "Las videollamadas pueden cortarse.")
    assert actual["action"].startswith("Mira si alguien está descargando algo grande y mide la velocidad.")
    assert actual["quality"]["uses"]["videollamadas"] is False
    internet = capas(actual)["internet"]
    assert internet["state"] == "aviso" and internet["ok"] is True and internet["short"] == "18 ms, a ratos"


def test_va_lento_sin_perder_nada(casa):  # noqa: F811
    casa.internet = (True, 180.0)
    casa.medir(1)
    assert casa.m.current()["slow"] is None, "con una sola medicion no se sabe"
    casa.medir(1)
    actual = casa.m.current()
    assert actual["slow"] is True and actual["explanation"] == (
        "Responde, pero tarda mucho (180 ms). Las videollamadas pueden cortarse.")
    assert capas(actual)["internet"]["short"] == "180 ms"


def test_un_ping_perdido_suelto_no_es_ir_a_ratos(casa):  # noqa: F811
    casa.medir(1)
    casa.perdida = 25.0
    casa.medir(1)
    actual = casa.m.current()
    assert actual["slow"] is False and actual["title"] == "Internet funciona"
    assert actual["quality"]["uses"] == {"videollamadas": True, "juegos": True, "video": True}
    internet = capas(actual)["internet"]
    assert (internet["state"], internet["detail"]) == ("ok", "Responde en 18 ms"), "ni «se pierde el 25 %» al lado"


@pytest.mark.parametrize("latencia, lento", [(149.0, False), (150.0, True)])
def test_el_umbral_de_lento_es_el_de_las_videollamadas(casa, latencia, lento):  # noqa: F811
    casa.internet = (True, latencia)
    casa.medir(2)
    actual = casa.m.current()
    assert actual["slow"] is lento and actual["quality"]["uses"]["videollamadas"] is not lento


def test_lo_lento_de_antes_de_un_corte_no_cuenta(casa):  # noqa: F811
    casa.internet = (True, 300.0)
    casa.medir(4)
    casa.cae_el_proveedor()
    casa.medir(3, cada=15)
    casa.vuelve()
    casa.medir(1)
    assert casa.m.current()["slow"] is None, "con una sola medicion desde que volvio, no se sabe"
    casa.medir(1)
    assert casa.m.current()["slow"] is False


def test_con_la_vigilancia_apagada_solo_vale_la_medicion_de_ahora(casa):  # noqa: F811
    casa.internet = (True, 300.0)
    casa.medir(4)
    casa.m._enabled = lambda: False
    casa.internet = (True, 18.0)
    r = casa.m.diagnosticar()
    assert r["title"] == "Internet funciona" and r["slow"] is None
    assert capas(r)["internet"]["detail"] == "Responde en 18 ms"


def test_lo_lento_de_otra_red_o_de_antes_de_un_hueco_no_cuenta(casa):  # noqa: F811
    casa.internet = (True, 300.0)
    casa.medir(4)
    assert casa.m.current()["slow"] is True
    casa.internet, casa.cidr = (True, 18.0), "10.0.0.0/24"
    casa.medir(2)
    assert casa.m.current()["slow"] is False
    casa.internet = (True, 300.0)
    casa.medir(10)
    casa.pasar(3600)
    casa.internet = (True, 18.0)
    casa.medir(2)
    assert casa.m.current()["slow"] is False


def test_que_falla_tambien_dice_que_va_lento(casa):  # noqa: F811
    casa.internet = (True, 180.0)
    casa.medir(3)
    r = casa.m.diagnosticar()
    assert r["status"] == im.OK and r["slow"] is True and r["title"] == "Va lento o a ratos"


def test_cada_paso_de_que_falla_llega_con_su_frase(casa):  # noqa: F811
    casa.medium = "wifi"
    pasos = []
    casa.m.diagnosticar(lambda capa, datos: pasos.append((capa, datos)))
    assert [(c, d["label"], d["state"], d["detail"]) for c, d in pasos] == [
        ("pc", "Esta PC", "ok", "Conectada por Wi‑Fi, señal 25 %"), ("router", "Router", "ok", "Responde en 2 ms"),
        ("internet", "Internet", "ok", "Responde en 18 ms"), ("dns", "Las páginas", "ok", "Se encuentran en 9 ms")]
    assert pasos[1][1]["ip"] == "192.168.1.1" and pasos[1][1]["ms"] == 2.0      # lo de antes sigue


def test_con_el_router_caido_los_pasos_dicen_lo_mismo_que_el_final(casa):  # noqa: F811
    """Paso a paso decia «Nadie de fuera contesta» y, al acabar, «No se sabe»."""
    casa.medir(2)                         # el router ya contesto alguna vez
    casa.cae_el_proveedor()
    casa.router, pasos = (False, None), []
    final = capas(casa.m.diagnosticar(lambda capa, d: pasos.append((capa, d["state"], d["detail"], d["ok"]))))
    assert pasos[1:4] == [("router", "mal", "No contesta", False), ("internet", "nd", "No se sabe", None),
                          ("dns", "nd", "No se sabe", None)]
    assert [(c, x["state"], x["detail"], x["ok"]) for c, x in final.items()] == pasos[:4]


@pytest.mark.parametrize("conocido", [0, 2])
def test_un_router_callado_que_deja_pasar_internet_no_falla_en_ningun_paso(casa, conocido):  # noqa: F811
    casa.medir(conocido)
    casa.router, pasos = (False, None), []
    final = capas(casa.m.diagnosticar(lambda capa, d: pasos.append((capa, d["state"], d["ok"]))))
    assert [(c, x["state"], x["ok"]) for c, x in final.items()] == pasos and pasos[1][1] != "mal"


# -- el historial, por periodos ------------------------------------------------------------ #
def con_cortes(casa):  # noqa: F811
    """Tres dias midiendo: un corte de 10 min hace dos dias y otro de 5 hace una hora."""
    casa.medir(20)
    casa.cae_el_proveedor()
    casa.medir(20)
    casa.vuelve()
    casa.medir(20)
    casa.pasar(47 * 3600)
    casa.medir(20)
    casa.cae_el_proveedor()
    casa.medir(10)
    casa.vuelve()
    casa.medir(121)
    casa.t -= timedelta(seconds=30)


def test_la_pestana_de_un_dia_ensena_solo_sus_cortes(casa):  # noqa: F811
    con_cortes(casa)
    r = casa.m.report(hours=24)
    assert len(r["outages"]) == 2 and r["outages_total"] == 2      # los 30 dias siguen ahi
    assert [c["text"] for c in r["period_outages"]] == [r["outages"][0]["text"]]
    assert r["summary"]["outages"] == 1 and r["summary"]["down_seconds"] == 300 and r["summary"]["ongoing"] is False
    assert r["week"] is None
    casa.pasar(30)
    casa.cae_el_proveedor()
    casa.medir(3)
    assert casa.m.report(hours=24)["summary"]["ongoing"] is True


def test_los_tramos_llevan_las_horas_exactas(casa):  # noqa: F811
    con_cortes(casa)
    r = casa.m.report(hours=24)
    tramos = [(s["state"], s["seconds"]) for s in r["segments"]]
    assert tramos[0][0] == "sin_datos" and tramos[1:] == [("ok", 600), ("corte", 300), ("ok", 3600)]
    corte = r["period_outages"][0]
    assert (r["segments"][2]["from"], r["segments"][2]["to"]) == (corte["started_at"], corte["ended_at"])
    assert sum(s["seconds"] for s in r["segments"]) == 86400
    assert all(a["to"] == b["from"] for a, b in zip(r["segments"], r["segments"][1:]))


def test_un_rato_con_perdidas_sale_a_ratos(casa):  # noqa: F811
    casa.medir(30)                        # 15:00 a 15:15
    casa.perdida = 25.0
    casa.medir(60)                        # 15:15 a 15:45
    casa.perdida = 0.0
    casa.medir(31)
    casa.t -= timedelta(seconds=30)
    casa.t = T0 + timedelta(hours=1)
    r = casa.m.report(hours=1)
    assert [(s["state"], s["seconds"]) for s in r["segments"]] == [("ok", 900), ("inestable", 1800), ("ok", 900)]
    assert r["summary"]["unstable_seconds"] == 1800


def test_el_primer_tramo_no_empieza_en_no_se_sabe_por_medio_minuto(casa):  # noqa: F811
    casa.t = casa.t + timedelta(seconds=10)
    casa.medir(240)
    casa.t -= timedelta(seconds=20)
    r = casa.m.report(hours=1)
    assert [s["state"] for s in r["segments"]] == ["ok"], "la medicion de antes de la hora tambien cubre"
    assert r["summary"]["samples"] == 120


def test_siete_dias_una_fila_por_dia(casa):  # noqa: F811
    con_cortes(casa)                      # 20 y 22 de diciembre; el 21, nada
    semana = casa.m.report(hours=168)["week"]
    assert [d["day"] for d in semana["days"]] == [f"2026-12-{d}" for d in range(16, 23)]
    assert [(d["text"], d["level"]) for d in semana["days"][4:]] == [
        ("10 min de corte", "bad"), ("No se midió", "none"), ("5 min de corte", "bad")]
    assert semana["summary"]["outages"] == 2 and semana["summary"]["down_seconds"] == 900
    hoy, domingo = semana["days"][-1], semana["days"][5]
    assert hoy["segments"][-1]["to"] == casa.t.isoformat(), "lo que queda de hoy no se dibuja"
    assert domingo["segments"] == [{"state": "sin_datos", "from": "2026-12-21T00:00:00+00:00",
                                    "to": "2026-12-22T00:00:00+00:00", "seconds": 86400}]


def test_un_dia_del_que_solo_queda_el_resumen_no_es_no_se_midio(casa):  # noqa: F811
    """Las mediciones se borran antes que el resumen del dia (ajuste «Mediciones»)."""
    con_cortes(casa)                      # 20 y 22 de diciembre
    antes = casa.m.report(hours=168)["week"]
    casa.m.samples_retention_days = 1
    casa.m.prune()
    semana = casa.m.report(hours=168)["week"]
    domingo, lunes = semana["days"][4], semana["days"][5]
    assert (domingo["text"], domingo["level"]) == ("10 min de corte", "bad") and domingo["note"] == im.SOLO_RESUMEN
    assert domingo["observed_seconds"] == antes["days"][4]["observed_seconds"] > 0
    assert domingo["down_seconds"] == 600 and domingo["unstable_seconds"] is None, "eso el resumen no lo guarda"
    assert [s["state"] for s in domingo["segments"]] == ["sin_datos"], "las horas ya no se saben"
    assert (lunes["text"], lunes["note"]) == ("No se midió", None)
    for clave in ("observed_seconds", "down_seconds", "availability_pct", "outages"):
        assert semana["summary"][clave] == antes["summary"][clave], clave
    assert semana["days"][6]["note"] is None and semana["days"][6]["segments"] == antes["days"][6]["segments"]


def test_un_corte_guardado_sale_aunque_de_ese_dia_no_quede_nada_medido(casa):  # noqa: F811
    casa.medir(2)
    ayer = T0 - timedelta(days=1)
    n = casa.repo.open_outage(network="192.168.1.0/24", cause=im.PROVEEDOR, started_at=ayer, last_bad_at=ayer,
                              last_ok_at=None)
    casa.repo.close_outage(n, ended_at=ayer + timedelta(minutes=3))
    dia = casa.m.report(hours=168)["week"]["days"][-2]
    assert (dia["text"], dia["level"], dia["outages"]) == ("1 corte", "bad", 1)


def test_un_dia_en_otra_red_lo_dice(casa):  # noqa: F811
    casa.cidr = "10.0.0.0/24"
    casa.medir(20)
    casa.m.rollup()
    casa.pasar(86400)
    casa.cidr = "192.168.1.0/24"
    casa.medir(20)
    ayer = casa.m.report(hours=168)["week"]["days"][-2]
    assert (ayer["text"], ayer["level"], ayer["note"]) == ("Medido en otra red", "none", im.OTRA_RED)
    assert ayer["observed_seconds"] == 0


def test_una_perdida_suelta_en_la_casilla_no_es_ir_a_ratos(casa):  # noqa: F811
    casa.medir(2)
    casa.perdida = 100.0
    casa.medir(1)
    casa.perdida = 0.0
    casa.medir(10)
    assert [s["state"] for s in casa.m.report(hours=1)["segments"] if s["state"] != "sin_datos"] == ["ok"]


def test_un_dia_sin_cortes_y_otro_a_ratos(casa):  # noqa: F811
    casa.medir(30)
    casa.pasar(86400 - 900)
    casa.perdida = 25.0
    casa.medir(60)
    semana = casa.m.report(hours=168)["week"]["days"]
    assert [(d["text"], d["level"]) for d in semana[-2:]] == [("Sin cortes", "ok"), ("A ratos, 30 min", "warn")]


def test_con_los_cortes_no_se_pierde_ninguno_de_la_cuenta(casa):  # noqa: F811
    for i in range(3):
        casa.repo.open_outage(network="192.168.1.0/24", cause=im.PROVEEDOR, started_at=T0 - timedelta(days=i),
                              last_bad_at=T0, last_ok_at=None)
    casa.medir(1)
    assert casa.m.report()["outages_total"] == 3


async def test_la_api_difunde_cada_paso_con_su_frase(app, client, monkeypatch):  # noqa: F811
    dicho = []
    monkeypatch.setattr(app.state.ws, "broadcast_state_threadsafe", dicho.append)
    r = (await client.post("/api/internet/check")).json()
    assert r["slow"] is None and r["layers"][1]["detail"] == "No se sabe"
    pasos = [m["data"] for m in dicho if m["type"] == "internet_check"]
    assert pasos and pasos[0]["layer"] == "pc" and pasos[0]["detail"] == "Sin red" and pasos[0]["state"] == "mal"


async def test_la_api_acepta_la_semana(client):  # noqa: F811
    r = (await client.get("/api/internet?hours=168")).json()
    assert len(r["week"]["days"]) == 7 and r["period_outages"] == [] and r["outages_total"] == 0
    assert {d["text"] for d in r["week"]["days"]} == {"No se midió"}
    assert r["current"]["last"] is None and len(r["current"]["layers"]) == 4


def test_t0_es_de_dia_para_que_hoy_sea_hoy():
    assert T0.tzinfo is timezone.utc and T0.hour == 15


def test_un_corte_de_segundos_no_sale_como_cero_por_ciento():
    dia = {"day": "2026-12-22", "observed_ms": 2_000_000_000, "down_ms": 60_000}
    informe = {"daily": [dia], "outages": [], "outage_counts": {}, "generated_at": T0.isoformat()}
    assert "1 min (menos del 0,01 % de lo medido)" in informe_texto(informe, SIN_VELOCIDAD, dias=30, tz=UTC)
