"""Quien esta en casa, el resumen del dia y «¿que le pasa a este equipo?». Sin red."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agent.device_diagnosis import diagnosticar
from agent.device_events import cambios_de_perfil, puertos_desde
from agent.household import DigestService, PeopleService, es_personal, mirando_desde, resumen_del_dia
from db.repositories import iso

T0 = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)


class Casa:
    def __init__(self, repos, vigilar=("Ana",)):
        self.ahora, self.abierta, self.avisos = T0, T0 - timedelta(hours=5), []
        self.movil = {"id": 1, "owner": "Ana", "effective_type": "Movil (Android)", "online": True,
                      "last_seen": iso(T0), "presence_unknown": None}
        self.filas = [self.movil]
        self.svc = PeopleService(repos["set"], filas=lambda: self.filas, mirando=lambda ahora: self.abierta,
                                 vigilar=lambda: list(vigilar), notify=lambda t, m: self.avisos.append((t, m)),
                                 now=lambda: self.ahora, local_tz=timezone.utc)

    def pasar(self, minutos, dentro):
        """Avanza de minuto en minuto, como el planificador."""
        for _ in range(minutos):
            self.ahora += timedelta(minutes=1)
            self.movil["online"] = dentro
            if dentro:
                self.movil["last_seen"] = iso(self.ahora)
            r = self.svc.tick()
        return r[0]


def test_salir_y_volver_avisa_una_vez_con_su_hora(repos):
    c = Casa(repos)
    assert c.svc.tick()[0]["state"] == "en_casa"
    p = c.pasar(40, dentro=False)
    assert p["state"] == "fuera" and p["since"] == iso(T0)
    p = c.pasar(30, dentro=True)
    assert p["state"] == "en_casa" and p["exact"] and p["since"] == iso(T0 + timedelta(minutes=41))
    assert [t for t, _ in c.avisos] == ["Ana salió de casa", "Ana llegó a casa"]
    assert "20:00" in c.avisos[0][1] and "20:41" in c.avisos[1][1]


def test_un_movil_que_duerme_no_se_va_de_casa(repos):
    c = Casa(repos)
    c.svc.tick()
    for _ in range(5):
        c.pasar(12, dentro=False)
        c.pasar(1, dentro=True)
    assert c.avisos == []


def test_al_abrir_la_app_no_se_inventa_una_salida(repos):
    c = Casa(repos)
    c.svc.tick()
    c.ahora += timedelta(hours=9)
    c.abierta, c.movil["online"] = c.ahora, False
    p = c.svc.tick()[0]
    assert p["state"] is None and "15 minutos" in p["reason"] and c.avisos == []
    p = c.pasar(20, dentro=False)
    assert p["state"] == "fuera" and "22/12" in c.avisos[0][1]


def test_llegar_con_la_app_cerrada_no_da_una_hora_falsa(repos):
    c = Casa(repos)
    c.svc.tick()
    c.pasar(30, dentro=False)
    c.ahora += timedelta(hours=3)
    c.abierta = c.ahora
    p = c.pasar(1, dentro=True)
    assert p["state"] == "en_casa" and p["exact"] is False
    assert c.avisos[-1][0] == "Ana está en casa" and "Pudo llegar antes" in c.avisos[-1][1]


def test_si_la_app_no_puede_ver_esa_red_no_se_sabe(repos):
    c = Casa(repos)
    c.svc.tick()
    c.movil["presence_unknown"] = "esta PC está en otra red"
    p = c.pasar(60, dentro=False)
    assert p["state"] is None and "otra red" in p["reason"] and c.avisos == []
    c.movil["presence_unknown"] = None
    assert c.pasar(1, dentro=True)["since"] == iso(T0) and c.avisos == []


def test_de_quien_no_se_pide_aviso_no_se_avisa(repos):
    c = Casa(repos, vigilar=())
    c.svc.tick()
    c.pasar(40, dentro=False)
    assert c.avisos == []


def test_sin_movil_asignado_no_se_sabe(repos):
    c = Casa(repos)
    c.movil["effective_type"] = "Smart TV"
    p = c.svc.tick()[0]
    assert p["state"] is None and "móvil" in p["reason"]


@pytest.mark.parametrize("tipo,si", [("Apple (iPhone)", True), ("Movil / Tablet Android", True), ("Reloj", True),
                                     ("Teléfono IP (VoIP)", False), ("Telefono IP (VoIP)", False), ("PC", False),
                                     ("Apple (iPad)", False), (None, False)])
def test_que_lleva_alguien_encima(tipo, si):
    assert es_personal(tipo) is si


def test_mirando_desde_solo_vale_si_sigue_mirando(db):
    with db.connect() as c:
        c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)",
                  (iso(T0), iso(T0 + timedelta(minutes=30))))
    assert mirando_desde(db, T0 + timedelta(minutes=31)) == T0
    assert mirando_desde(db, T0 + timedelta(minutes=50)) is None


# -- resumen ------------------------------------------------------------------- #
def lineas(db, **kw):
    kw.setdefault("internet", {"outages": 0, "down_seconds": 0, "coverage_pct": 100})
    with db.connect() as c:
        c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)",
                  (iso(T0 - timedelta(hours=20)), iso(T0)))       # la app miro todo el dia
        return {x["key"]: (x["level"], x["text"]) for x in resumen_del_dia(
            c, desde=T0 - timedelta(hours=20), hasta=T0, nombre=lambda i: f"Equipo {i}", **kw)}


def test_dia_tranquilo(db):
    r = lineas(db)
    assert r["internet"] == ("ok", "Internet sin cortes.") and r["nuevos"][0] == "ok" and "vigilados" not in r


def test_sin_mediciones_no_es_sin_cortes(db):
    assert lineas(db, internet=None)["internet"][0] == "none"
    assert lineas(db, internet={"outages": 0, "down_seconds": 0, "coverage_pct": 0})["internet"][0] == "none"
    assert "40 %" in lineas(db, internet={"outages": 0, "down_seconds": 0, "coverage_pct": 40})["internet"][1]


def test_dia_movido_pone_lo_grave_primero(db, repos):
    with db.connect() as c:
        i = c.execute("INSERT INTO devices (mac, ip, first_seen, last_seen, is_watched) VALUES (?, ?, ?, ?, 1)",
                      ("A4:00:00:00:00:01", "192.168.1.9", iso(T0 - timedelta(hours=1)), iso(T0))).lastrowid
        c.execute("INSERT INTO watch_incidents (device_id, kind, since, detected_at) VALUES (?, 'caida', ?, ?)",
                  (i, iso(T0), iso(T0)))
        filas = resumen_del_dia(c, desde=T0 - timedelta(hours=20), hasta=T0, nombre=lambda i: "Cámara",
                                internet={"outages": 2, "down_seconds": 600, "coverage_pct": 100},
                                seguridad={"counts": {"alta": 1}})
    assert [x["level"] for x in filas] == ["bad", "bad", "warn", "info"]
    texto = " ".join(x["text"] for x in filas)
    assert "Vigilados que no están: Cámara." in texto and "2 veces, 10 min" in texto and "1 equipo nuevo" in texto


def digest(repos, ahora, **pref):
    enviados, prefs = [], {"daily_digest": True, "daily_digest_time": "20:30", **pref}
    s = DigestService(repos["set"], preferencias=prefs.get, notify=lambda t, m: enviados.append(m),
                      construir=lambda a, b: [{"key": "x", "level": "ok", "text": f"{a:%d %H:%M}-{b:%d %H:%M}"}],
                      now=lambda: ahora[0], local_tz=timezone.utc)
    return s, enviados


def test_el_resumen_sale_una_vez_al_dia_y_a_su_hora(repos):
    ahora = [T0]
    s, enviados = digest(repos, ahora)
    assert s.tick() is None
    ahora[0] = T0 + timedelta(minutes=45)
    s.tick()
    s.tick()
    assert enviados == ["🟢 22 00:00-22 20:45"]
    ahora[0] += timedelta(days=1)
    s.tick()
    assert len(enviados) == 2


def test_apagado_no_envia_y_de_madrugada_resume_ayer(repos):
    ahora = [datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)]
    s, enviados = digest(repos, ahora, daily_digest=False, daily_digest_time="00:30")
    assert s.tick() is None and enviados == []
    r = s.hoy()
    assert r["label"] == "ayer" and r["day"] == "2026-12-22" and r["lines"][0]["text"] == "22 00:00-23 00:00"


# -- diagnostico ----------------------------------------------------------------- #
BIEN = {"reachable": True, "latency_ms": 4.0, "packet_loss_pct": 0.0}
MAL = {"reachable": True, "latency_ms": 180.0, "packet_loss_pct": 30.0}
NADA = {"reachable": False, "latency_ms": None, "packet_loss_pct": 100.0}


@pytest.mark.parametrize("equipo,router,kw,espera", [
    (BIEN, BIEN, {}, "ok"), (MAL, BIEN, {}, "equipo"), (MAL, MAL, {}, "pc"), (BIEN, MAL, {}, "pc"),
    (NADA, BIEN, {}, "mudo"), (NADA, BIEN, {"habitual": True}, "equipo"), (NADA, BIEN, {"en_linea": False}, "ausente"),
    (NADA, BIEN, {"puertos": (80,), "sirve": True}, "ok"), (NADA, BIEN, {"puertos": (80,)}, "mudo"),
    (NADA, NADA, {"en_linea": False, "desconocido": "la app no escanea"}, "no_se_sabe")])
def test_de_quien_es_la_culpa(equipo, router, kw, espera):
    kw = dict(kw)
    sirve, en_linea = kw.pop("sirve", False), kw.pop("en_linea", True)
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=en_linea,
                     ping=lambda ip, **k: router if ip == "192.168.1.1" else equipo,
                     tcp=lambda ip, p: {"reachable": sirve}, **kw)
    assert r["verdict"] == espera and r["title"] and r["text"]


def test_el_propio_router_no_se_compara_consigo_mismo():
    pedidos = []
    r = diagnosticar("192.168.1.1", "192.168.1.1", nombre="Router", en_linea=True, es_router=True,
                     ping=lambda ip, **k: pedidos.append(ip) or MAL, tcp=lambda *a: {})
    assert pedidos == ["192.168.1.1"] and r["verdict"] == "pc"


def test_si_el_router_no_contesta_no_se_dice_que_va_bien():
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=True,
                     ping=lambda ip, **k: NADA if ip == "192.168.1.1" else MAL, tcp=lambda *a: {})
    assert r["verdict"] == "equipo" and "no se pudo comparar" in r["text"] and r["steps"][0]["ok"] is None


# -- puertos que se empiezan a probar ----------------------------------------------- #
def test_un_puerto_que_se_empieza_a_probar_no_sale_como_recien_abierto(repos):
    def perfil(puertos, t):
        return {"open_ports": puertos, "last_identified": iso(t)}
    viejo, t1, t2 = perfil([80], T0 - timedelta(days=9)), T0, T0 + timedelta(hours=1)
    desde = puertos_desde(repos["set"], [23, 80], t1)
    assert cambios_de_perfil(viejo, perfil([23, 80], t1), desde) == []
    desde = puertos_desde(repos["set"], [21, 23, 80], t2)
    assert cambios_de_perfil(perfil([80], t1), perfil([21, 23, 80], t2), desde) == [("port_open", None, "23")]


# -- la falsa alarma de esta PC no se envia como critica ----------------------- #
def _critica(db, mensaje, tipo="arp_spoof_detected"):
    with db.connect() as c:
        c.execute("INSERT INTO alerts (alert_type, message, severity, timestamp, acknowledged)"
                  " VALUES (?, ?, 'critical', ?, 0)", (tipo, mensaje, iso(T0)))


CAMBIO = "Posible ARP spoofing del gateway 192.168.1.1: la MAC cambio de A4:00:00:00:00:01 a {}."


def test_esta_pc_no_cuenta_como_alerta_critica(db):
    """La portada la baja a informativa; el resumen decia «2 alertas criticas sin leer»."""
    _critica(db, CAMBIO.format("B8:00:00:00:00:09"))
    assert "criticas" not in lineas(db, propias={"B8:00:00:00:00:09"})
    assert lineas(db)["criticas"][1] == "1 alerta crítica sin leer."


def test_la_critica_de_verdad_si_cuenta(db):
    _critica(db, CAMBIO.format("B8:00:00:00:00:09"))
    _critica(db, CAMBIO.format("B8:00:00:00:00:77"))
    # Suplantan a ESTA PC: su MAC es la de antes, no la nueva. Es de verdad.
    _critica(db, CAMBIO.replace("A4:00:00:00:00:01", "B8:00:00:00:00:09").format("B8:00:00:00:00:66"))
    # Otro tipo de alerta critica no se descarta por nombrar esa MAC.
    _critica(db, CAMBIO.format("B8:00:00:00:00:09"), tipo="otra_critica")
    assert lineas(db, propias={"B8:00:00:00:00:09"})["criticas"] == ("bad", "3 alertas críticas sin leer.")


async def test_el_resumen_de_la_api_usa_las_mac_de_esta_pc(client, app, monkeypatch):
    from api.routers import devices
    monkeypatch.setattr(devices, "local_mac_addresses", lambda: frozenset({"B8:00:00:00:00:09"}))
    _critica(app.state.db, CAMBIO.format("B8:00:00:00:00:09"))
    claves = [x["key"] for x in (await client.get("/api/digest")).json()["lines"]]
    assert "criticas" not in claves and claves
