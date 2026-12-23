"""Cuánto dura lo que se sabe de un equipo (agent/evidence_memory.py y merge_profiles).

El caso que lo destapó: un router contestó un día por NetBIOS, y por los puertos 139 y 445, como si fuera el
ordenador que tenía detrás. Cinco meses después seguía saliendo como «PC / Servidor Windows», porque la
fusión comparaba puntos y no fechas, y los servicios se acumulaban sin caducar.

La regla: el tiempo no borra lo que nadie contradice. Un dato viejo pierde fuerza solo frente a otro que choca
con él, y solo cuenta el silencio de un equipo que en esa ronda estaba despierto.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

import agent.identity_service as identity
from agent.evidence_memory import DIAS_DE_GRACIA, DIAS_DE_SERVICIO, RONDAS, vigencia
from agent.identity_service import IdentityService, merge_profiles, reclassify_profile

AHORA = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)
RONDA = timedelta(minutes=15)

CUDY = {"id": 7, "mac": "80:AF:CA:00:00:01", "ip": "192.168.0.100", "hostname": None,
        "vendor": "Shenzhen Cudy Technology Co., Ltd.", "device_type": "Red (router/AP Cudy)",
        "custom_name": None}
IPHONE = {"id": 8, "mac": "7E:00:00:00:00:01", "ip": "192.168.0.50", "hostname": None,
          "vendor": "MAC aleatoria / localmente administrada", "device_type": None, "custom_name": None}


def _servicio(nombre, puerto, **mas):
    return {"name": nombre, "port": puerto, "protocol": "tcp", **mas}


def _perfil(db, equipo, cuando, *, puertos=(), mdns=None, ssdp=(), nb=None, web=None):
    """Lo que daría una ronda de identificación, sin red."""
    fresco = IdentityService(db)._profile(equipo, mdns or {}, list(ssdp), [], nb, list(puertos), {}, web)
    for item in fresco["evidence"]:
        item["observed_at"] = cuando.isoformat()
    return fresco


def _rondas(db, equipo, perfil, desde, cuantas, cada=RONDA, **senales):
    for i in range(cuantas):
        cuando = desde + cada * i
        perfil = merge_profiles(perfil, _perfil(db, equipo, cuando, **senales), device=equipo, now=cuando)
        perfil["last_identified"] = cuando.isoformat()
    return perfil


def _como_windows(db, hace):
    """El router el día que contestó con lo que tenía detrás, tal como quedó guardado: servicios sin fecha.

    Sin el 53: con él y su página ya se reconoce como router ese mismo día (test_router_de_marca.py).
    """
    perfil = _perfil(db, CUDY, AHORA - hace, puertos=[139, 443, 445], nb="PRINCIPAL")
    perfil["last_identified"] = (AHORA - hace).isoformat()
    for s in perfil["services"]:
        s.pop("seen_at", None)
    assert perfil["detected_type"] == "PC / Servidor Windows" and perfil["detected_name"] == "PRINCIPAL"
    return perfil


def test_un_router_que_un_dia_parecio_un_windows_vuelve_a_ser_router(db):
    perfil = _rondas(db, CUDY, _como_windows(db, timedelta(days=144)), AHORA, RONDAS + 1, puertos=[443])
    assert perfil["detected_type"] == "Red (router/AP Cudy)"
    assert perfil["detected_name"] is None, "el nombre era del mismo día y del mismo equipo de detrás"
    assert {s["port"] for s in perfil["services"]} == {443}
    assert perfil["confidence"] < 60, "sin aquel saludo solo queda el fabricante"


def test_y_se_queda_asi_ronda_tras_ronda_y_al_reclasificar_sin_red(db):
    perfil = _rondas(db, CUDY, _como_windows(db, timedelta(days=144)), AHORA, RONDAS + 40, puertos=[443])
    quieto = reclassify_profile(CUDY, perfil)
    for p in (perfil, quieto):
        assert (p["detected_type"], p["detected_name"]) == ("Red (router/AP Cudy)", None)


def test_una_tarde_sin_contestar_no_cambia_nada(db):
    """Muchas rondas seguidas, pero todas del mismo día: puede estar ocupado."""
    perfil = _rondas(db, CUDY, _como_windows(db, timedelta(hours=1)), AHORA, 40, puertos=[443])
    assert perfil["detected_type"] == "PC / Servidor Windows"
    assert perfil["detected_name"] == "PRINCIPAL"


def test_un_equipo_que_vuelve_tras_meses_apagado_no_pierde_nada_en_la_primera_ronda(db):
    """Meses sin verlo no son meses callado: solo cuentan las rondas en que se le preguntó."""
    perfil = _rondas(db, CUDY, _como_windows(db, timedelta(days=144)), AHORA, 1, puertos=[443])
    assert perfil["detected_type"] == "PC / Servidor Windows"


def test_las_rondas_en_que_no_da_senales_de_vida_no_cuentan(db):
    perfil = _rondas(db, CUDY, _como_windows(db, timedelta(days=144)), AHORA, 500, puertos=[])
    assert perfil["detected_type"] == "PC / Servidor Windows"


def test_un_iphone_con_el_puerto_cerrado_sigue_siendo_un_iphone(db):
    """Nada lo contradice: olvidarlo dejaría «sin tipo» un equipo ya reconocido."""
    primero = _perfil(db, IPHONE, AHORA - timedelta(days=200), puertos=[62078])
    assert primero["detected_type"] == "Apple (iPhone/iPad probable)"
    perfil = _rondas(db, IPHONE, primero, AHORA, 60, puertos=[7000], cada=timedelta(days=1))
    assert perfil["detected_type"] == "Apple (iPhone/iPad probable)"
    assert reclassify_profile(IPHONE, perfil)["detected_type"] == "Apple (iPhone/iPad probable)"


def test_una_pista_vaga_no_rebaja_un_tipo_concreto(db):
    """«Apple (iPhone/Mac/iPad)» sale del fabricante y vale para los tres: no contradice «iPhone»."""
    apple = {**IPHONE, "mac": "00:03:93:00:00:01", "vendor": "Apple, Inc.", "device_type": None}
    primero = _perfil(db, apple, AHORA - timedelta(days=300),
                      ssdp=[{"friendly_name": "Salón", "model": "iPhone15,2"}])
    tipo = primero["detected_type"]
    assert "iPhone" in tipo
    perfil = _rondas(db, apple, primero, AHORA, 60, puertos=[7000], cada=timedelta(days=1))
    assert perfil["detected_type"] == tipo and perfil["detected_name"] == "Salón"


def test_un_pc_con_adaptador_de_marca_de_router_sigue_siendo_pc_por_su_nombre(db):
    """El Wi‑Fi USB de TP‑Link pone fabricante de router a un PC que cerró sus puertos."""
    pc = {**CUDY, "vendor": "TP-Link Systems Inc", "device_type": "Red (router/AP TP-Link)",
          "hostname": "DESKTOP-ABC123.lan"}
    primero = _perfil(db, pc, AHORA - timedelta(days=300), puertos=[139, 445], nb="DESKTOP-ABC123")
    perfil = _rondas(db, pc, primero, AHORA, 60, puertos=[5000], cada=timedelta(days=1))
    assert perfil["detected_type"].startswith("PC") and perfil["detected_name"] == "DESKTOP-ABC123"


def test_quitar_el_nombre_que_puso_la_persona_quita_el_tipo_que_salia_de_el(db):
    con_nombre = {**IPHONE, "custom_name": "CAMARA DEL PATIO"}
    primero = _perfil(db, con_nombre, AHORA, puertos=[7000])
    assert primero["detected_type"] == "Camara IP"
    perfil = _rondas(db, IPHONE, primero, AHORA + RONDA, 1, puertos=[7000])
    assert perfil["detected_type"] is None


def test_un_modelo_anunciado_hoy_gana_al_de_hace_meses_aunque_valga_menos_puntos(db):
    primero = _perfil(db, CUDY, AHORA - timedelta(days=150), ssdp=[{"model": "WR1300"}])
    anuncio = {"services": [{"name": "_http._tcp.local", "port": 80, "protocol": "tcp",
                             "instance": "x", "properties": {"model": "M1300"}}]}
    assert _rondas(db, CUDY, primero, AHORA, 1, mdns=anuncio)["model"] == "WR1300"
    assert _rondas(db, CUDY, primero, AHORA, RONDAS + 1, mdns=anuncio)["model"] == "M1300"


def test_el_fabricante_de_la_tarjeta_no_desmiente_al_que_dijo_el_aparato(db):
    """La MAC ya estaba ahí cuando el televisor dijo su marca: no es una noticia."""
    tele = {**CUDY, "vendor": "Hon Hai Precision Ind. Co.,Ltd.", "device_type": None}
    primero = _perfil(db, tele, AHORA - timedelta(days=400),
                      ssdp=[{"friendly_name": "Tele", "manufacturer": "TCL", "model": "55P635"}])
    perfil = _rondas(db, tele, primero, AHORA, 60, puertos=[8008], cada=timedelta(days=1))
    assert perfil["manufacturer"] == "TCL"


def test_los_servicios_caducan_y_los_que_parpadean_no(db):
    primero = _perfil(db, CUDY, AHORA, puertos=[53, 443])
    assert all(s.get("seen_at") for s in merge_profiles(primero, primero, device=CUDY, now=AHORA)["services"])
    perfil = primero
    for i in range(DIAS_DE_SERVICIO * 2):                 # el 443 siempre; el 53, un día sí y otro no
        cuando = AHORA + timedelta(days=i)
        perfil = merge_profiles(perfil, _perfil(db, CUDY, cuando, puertos=[53, 443] if i % 2 else [443]),
                                device=CUDY, now=cuando)
        assert {s["port"] for s in perfil["services"]} == {53, 443}
    fin = AHORA + timedelta(days=DIAS_DE_SERVICIO * 2)
    perfil = _rondas(db, CUDY, perfil, fin, DIAS_DE_SERVICIO + 3, cada=timedelta(days=1), puertos=[443])
    assert {s["port"] for s in perfil["services"]} == {443}


@pytest.mark.parametrize("dias, perdida, esperado", [
    (0, 0, 88), (400, 0, 88), (400, RONDAS - 1, 88), (DIAS_DE_GRACIA, RONDAS, 88),
    (DIAS_DE_GRACIA + 30, RONDAS, 44), (DIAS_DE_GRACIA + 60, RONDAS, 22),
])
def test_vigencia(dias, perdida, esperado):
    item = {"confidence": 88, "observed_at": (AHORA - timedelta(days=dias)).isoformat(), "missed": perdida}
    assert vigencia(item, AHORA) == esperado


@pytest.mark.parametrize("fecha", [None, "", "ayer", (AHORA + timedelta(days=3)).isoformat()])
def test_vigencia_con_una_fecha_que_no_sirve_no_castiga(fecha):
    assert vigencia({"confidence": 88, "observed_at": fecha, "missed": 99}, AHORA) == 88


def test_fusionar_no_toca_lo_que_le_dan_y_no_crece(db):
    primero = _perfil(db, CUDY, AHORA, puertos=[53, 443], nb="OFICINA")
    copia = copy.deepcopy(primero)
    fresco = _perfil(db, CUDY, AHORA + RONDA, puertos=[443])
    otra = copy.deepcopy(fresco)
    merge_profiles(primero, fresco, device=CUDY, now=AHORA + RONDA)
    assert (primero, fresco) == (copia, otra)
    perfil = _rondas(db, CUDY, primero, AHORA, 200, puertos=[53, 443], nb="OFICINA")
    assert len(perfil["evidence"]) == len(primero["evidence"])
    assert len(perfil["services"]) == len(primero["services"])


def test_en_la_ronda_de_verdad_tambien(db, monkeypatch):
    """Por IdentityService.refresh, que es quien pasa el equipo y la hora."""
    from db.repositories import DeviceProfileRepository, DeviceRepository
    fila = DeviceRepository(db).upsert_seen(CUDY["mac"], CUDY["ip"], None, CUDY["vendor"], CUDY["device_type"],
                                            False, seen_at=datetime.now(timezone.utc))
    viejo = _como_windows(db, timedelta(days=144))
    DeviceProfileRepository(db).upsert(
        fila.device_id, detected_name=viejo["detected_name"], manufacturer=viejo["manufacturer"],
        detected_type=viejo["detected_type"], confidence=viejo["confidence"], evidence=viejo["evidence"],
        services=viejo["services"], identified_at=AHORA - timedelta(minutes=15))
    for nombre in ("mdns_discover", "ssdp_discover", "wsd_discover"):
        monkeypatch.setattr(identity, nombre, lambda *a, **k: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [443], {}, {})))
    servicio = IdentityService(db, online_ttl=600)
    for _ in range(RONDAS + 1):
        assert servicio.refresh()["status"] == "ok"
    perfil = DeviceProfileRepository(db).map_all()[fila.device_id]
    assert (perfil["detected_type"], perfil["detected_name"]) == ("Red (router/AP Cudy)", None)
