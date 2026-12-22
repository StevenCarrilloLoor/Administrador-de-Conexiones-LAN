"""Lo que encontró la revisión adversarial del motor (22-dic-2026).

Cada prueba reproduce una situación en la que la app AFIRMABA algo que no sabía,
perdía un dato o se quedaba callada. Sin red ni reloj reales.
"""
from __future__ import annotations

import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest

import agent.internet_monitor as im
from agent import router_upnp as ru
from agent import speedtest, startup
from agent.connectivity_service import ConnectivityService
from agent.device_diagnosis import diagnosticar
from agent.household import resumen_del_dia
from agent.internet_report import informe_texto
from agent.notifier import NotificationManager, NtfyNotifier, TelegramNotifier
from agent.router_service import RouterService
from agent.security_review import revisar
from api.preferences import DEFINICION
from db.connectivity import InternetRepository
from db.repositories import SettingsRepository, iso
from test_router_y_seguridad import AHORA, DESC, RouterFalso, puerto, upnp
from test_vigilados_por_estado import CAM, red  # noqa: F401

UTC = timezone.utc
T0 = datetime(2026, 12, 22, 21, 0, tzinfo=UTC)
CIDR, MAC = "192.168.1.0/24", "AA:BB:CC:00:00:01"


class Casa:
    """El servicio de verdad con una casa simulada: se rompe lo que haga falta."""

    def __init__(self, db, empieza=0.0):
        self.t, self.internet, self.router, self.con_red = empieza, True, True, True
        self.salto = timedelta(0)
        self.avisos, self.gateways = [], {CIDR: MAC.lower()}
        self.prefs = {k: v[0] for k, v in DEFINICION.items()}
        entorno = {"gateway": "192.168.1.1", "cidr": CIDR, "medium": "cable", "iface": "eth", "dns": []}
        self.svc = ConnectivityService(
            db, preferencias=self.prefs.__getitem__, notify=lambda *a: self.avisos.append(a),
            now=self.ahora, gateways=lambda: self.gateways, local_tz=UTC,
            sondas=im.Sondas(entorno=lambda: dict(entorno) if self.con_red else {"gateway": None},
                             router=lambda ip: (self.router, 2.0),
                             internet=lambda: (self.internet, 20.0 if self.internet else None),
                             perdida=lambda: 0.0 if self.internet else None,
                             dns=lambda s: (self.internet or None, 9.0), portal=lambda: False))
        self.m = self.svc.monitor
        self.m._mono = lambda: self.t

    def ahora(self):
        return T0 + timedelta(seconds=self.t) + self.salto

    def pasar(self, segundos, paso=15):
        for _ in range(int(segundos // paso)):
            self.t += paso
            self.m._vuelta()

    @property
    def cortes(self):
        return self.m.repo.outages()

    @property
    def alertas(self):
        return [a["message"] for a in self.svc.alerts.query()]


@pytest.fixture
def casa(db):
    return Casa(db)


# -- 1. por dónde sale la PC ------------------------------------------------------------ #
class Adaptador:
    def __init__(self, descripcion, dns):
        self.description, self.nameservers = descripcion, dns


@pytest.fixture
def ruta(monkeypatch):
    """La ruta que da scapy 2.8: el NOMBRE de la interfaz, no el objeto."""
    from scapy.all import conf
    import agent.interfaces as ai
    fisica = ai.ActiveSubnet(iface="Wi-Fi", local_ip="192.168.1.50", cidr=CIDR, gateway="192.168.1.1",
                             host_count=254, description="Intel(R) Wi-Fi 6E AX211")
    monkeypatch.setattr(ai, "list_active_subnets", lambda *a, **k: [fisica])
    tarjetas = {r"\Device\NPF_{WIFI}": Adaptador("Intel(R) Wi-Fi 6E AX211", ["192.168.1.1", "fe80::1", "9.9.9.9"]),
                r"\Device\NPF_{VPN}": Adaptador("WireGuard Tunnel", ["10.8.0.1"])}

    class Interfaces:
        dev_from_networkname = staticmethod(tarjetas.__getitem__)
    monkeypatch.setattr(conf, "ifaces", Interfaces())
    return lambda nombre, origen: monkeypatch.setattr(
        type(conf.route), "route", lambda self, *a, **k: (nombre, origen, "192.168.1.1"))


def test_lee_los_dns_de_la_tarjeta_por_la_que_sale(ruta):
    ruta(r"\Device\NPF_{WIFI}", "192.168.1.50")
    e = im.leer_entorno()
    assert e["dns"] == ["192.168.1.1", "9.9.9.9"] and e["medium"] == "wifi"


def test_reconoce_que_sale_por_una_vpn(ruta):
    ruta(r"\Device\NPF_{VPN}", "10.8.0.2")
    e = im.leer_entorno()
    assert e["medium"] == "vpn" and e["dns"] == ["10.8.0.1"]


def test_no_dice_que_los_nombres_funcionan_si_no_se_comprobaron(casa):
    casa.m.sondas.dns = lambda s: (None, None)
    casa.pasar(30)
    e = casa.m.current()
    assert e["status"] == im.OK and "no se pudo comprobar" in e["explanation"]
    casa.m.sondas.dns = lambda s: (True, 9.0)
    casa.pasar(15)
    assert "no se pudo" not in casa.m.current()["explanation"]


# -- 2. la clave de la red no cambia porque el router calle ------------------------------ #
def test_un_router_colgado_es_un_solo_corte(casa):
    casa.pasar(600)
    casa.internet = casa.router = False
    casa.pasar(90)
    casa.gateways = {}                      # el barrido siguiente ya no lo oye
    casa.pasar(600)
    casa.internet = casa.router = True
    casa.pasar(30)
    casa.gateways = {CIDR: MAC}
    casa.pasar(120)
    corte, = casa.cortes
    assert corte["cause"] == im.ROUTER and corte["unknown_end"] == 0 and corte["network"].endswith(MAC)
    assert len(casa.alertas) == 1 and casa.alertas[0].startswith("Volvió internet")


def test_al_abrir_la_app_se_sigue_en_la_red_de_antes(db):
    Casa(db).pasar(60)
    otra = Casa(db, empieza=600)
    otra.gateways = {}                      # aún no hubo barrido
    otra.pasar(30)
    assert {m["network"] for m in otra.m.repo.samples(T0, otra.ahora())} == {f"{CIDR}@{MAC}"}
    otra.gateways = {CIDR: "AA:BB:CC:00:00:99"}         # y era otra casa
    otra.pasar(30)
    assert otra.m.current()["network"].endswith(":99")


# -- 3. puertos del router ----------------------------------------------------------------- #
def test_un_router_que_no_contesta_no_es_un_router_sin_puertos():
    class Lento(RouterFalso):
        def _puerto(self, cuerpo):
            raise TimeoutError("timed out")
    r = upnp(Lento([puerto(3389, "192.168.1.20", 3389)])).leer("192.168.1.1")
    assert r["available"] and r["complete"] is False
    textos = " ".join(h["title"] + h["text"] for h in revisar([], {}, now=AHORA, nombre=str, igd=r)["findings"])
    assert "ningún puerto" not in textos and "No se pudo leer entera" in textos


@pytest.mark.parametrize("codigo, completa", [(713, True), (714, True), (402, True), (501, False), (606, False)])
def test_solo_el_fin_de_lista_da_la_lista_por_completa(codigo, completa):
    class Falla(RouterFalso):
        def __call__(self, ip, metodo, url, cuerpo=b"", cabeceras=None, espera=3.0):
            if b"PortMappingIndex" in cuerpo:
                return 500, f"<s:F xmlns:s='x'><UPnPError><errorCode>{codigo}</errorCode></UPnPError></s:F>".encode()
            return super().__call__(ip, metodo, url, cuerpo, cabeceras, espera)
    assert upnp(Falla()).leer("192.168.1.1")["complete"] is completa


# -- 4. arranque con Windows ---------------------------------------------------------------- #
def test_la_tarea_no_se_cierra_a_los_tres_dias_ni_exige_enchufe(monkeypatch):
    monkeypatch.setattr(startup, "ejecutable", lambda: r"C:\App & Co\AdministradorLAN.exe")
    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setenv("USERNAME", "José")
    visto = {}

    def correr(args):
        if args[1] == "/Create":
            visto["args"] = args
            visto["xml"] = open(args[args.index("/XML") + 1], encoding="utf-16").read()
        return 0, visto["xml"]
    assert startup.activar(correr)["stale"] is False
    raiz = ET.fromstring(visto["xml"].split("?>", 1)[1])
    dato = lambda nombre: raiz.findtext(".//{*}" + nombre)  # noqa: E731
    assert dato("ExecutionTimeLimit") == "PT0S"
    assert dato("DisallowStartIfOnBatteries") == dato("StopIfGoingOnBatteries") == "false"
    assert dato("RunLevel") == "HighestAvailable" and dato("Delay") == "PT30S"
    assert dato("Command") == r"C:\App & Co\AdministradorLAN.exe" and dato("UserId") == r"PC\José"
    import os
    assert not os.path.exists(visto["args"][visto["args"].index("/XML") + 1]), "el archivo temporal se borra"


def test_un_usuario_con_tilde_no_parece_otra_copia(monkeypatch):
    texto = "<Command>C:\\Users\\José\\AdministradorLAN.exe</Command>"
    assert startup._texto(texto.encode("cp850"), "cp850") == texto
    assert startup._texto(texto.encode("utf-16"), "cp850") == texto


# -- 5. un fallo de la base no deja la vigilancia muerta ni mintiendo ------------------------ #
def falla(*a, **k):
    raise sqlite3.OperationalError("database is locked")


def test_si_falla_leer_el_ajuste_el_hilo_sigue_vivo(db):
    veces = []

    def activa():
        veces.append(1)
        if len(veces) == 1:
            falla()
        return False
    m = im.InternetMonitor(InternetRepository(db), enabled=activa)
    m.espera = lambda: 0.01
    m.start()
    try:
        fin = time.monotonic() + 5
        while len(veces) < 4 and time.monotonic() < fin:
            time.sleep(0.01)
        assert len(veces) >= 4 and m._hilo.is_alive()
    finally:
        m.stop()


def test_un_hilo_muerto_no_figura_en_marcha_y_se_puede_revivir(db):
    m = im.InternetMonitor(InternetRepository(db), enabled=lambda: True)
    m._bucle = lambda: None                 # muere al nacer
    m.start()
    m._hilo.join(2)
    assert m.running is False
    primero = m._hilo
    m.start()
    assert m._hilo is not primero
    m.stop()


def test_si_no_se_pudo_guardar_el_corte_se_guarda_en_cuanto_se_pueda(casa, monkeypatch):
    casa.pasar(60)
    casa.internet = False
    with monkeypatch.context() as mp:
        mp.setattr(casa.m.repo, "open_outage", falla)
        casa.pasar(60)
        assert casa.cortes == [] and "locked" in casa.m.current()["error"]
    casa.pasar(300)
    corte, = casa.cortes
    assert corte["ended_at"] is None and corte["started_at"] == iso(T0 + timedelta(seconds=75))
    assert len(casa.alertas) == 1


def test_si_no_se_pudo_cerrar_el_corte_no_queda_abierto_para_siempre(casa, monkeypatch):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(120)
    casa.internet = True
    with monkeypatch.context() as mp:
        mp.setattr(casa.m.repo, "close_outage", falla)
        casa.pasar(15)
        assert casa.m.current()["status"] == im.OK, "lo que se ve no depende de la base"
    casa.pasar(3600, 30)
    corte, = casa.cortes
    assert corte["ended_at"] == iso(T0 + timedelta(seconds=195)) and corte["unknown_end"] == 0
    assert [a[0] for a in casa.avisos] == ["Volvió internet"]


# -- 6 y 7. el historial no desaparece ni se queda a medias ---------------------------------- #
def test_sin_red_el_informe_sigue_contando_la_ultima(casa):
    casa.pasar(3600, 30)
    casa.internet = False
    casa.pasar(1200, 30)
    casa.internet = True
    casa.pasar(600, 30)
    casa.con_red = False
    casa.pasar(60, 30)
    r = casa.m.report()
    assert r["network"].endswith(MAC) and len(r["outages"]) == 1 and len(r["daily"]) == 1
    assert "- Cortes: 1;" in informe_texto(r, casa.svc.historial_velocidad(), dias=30, tz=UTC)


def test_el_resumen_del_dia_se_completa_tras_dormir_el_fin_de_semana(casa):
    casa.t = -11 * 3600
    casa.pasar(6 * 3600, 60)
    casa.svc.prune()                        # la purga de cada seis horas
    casa.pasar(3 * 3600, 60)
    casa.internet = False
    casa.pasar(2 * 3600, 60)
    casa.internet = True
    casa.pasar(600, 60)
    casa.t += 2.5 * 86400
    casa.pasar(600, 60)
    casa.svc.prune()
    dia, = casa.m.repo.daily("2026-12-22", "2026-12-22")
    assert dia["outages"] == 1 and dia["down_ms"] == 7_200_000


# -- 8. cómo acaba un corte, sin inventarlo -------------------------------------------------- #
def test_un_corte_a_medias_al_cerrar_la_app_no_sigue_para_siempre_en_la_alerta(db):
    casa = Casa(db)
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    assert "y sigue" in casa.alertas[0]
    otra = Casa(db, empieza=casa.t + 3600)
    otra.m._cerrar_colgados()
    otra.pasar(60)
    assert len(otra.alertas) == 1 and "y sigue" not in otra.alertas[0] and "al menos" in otra.alertas[0]
    assert "22:06 ya había" in otra.alertas[0] and otra.avisos == []


def test_apagar_la_vigilancia_en_un_corte_lo_cierra(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    casa.prefs["internet_monitor"] = False
    casa.pasar(15)
    corte, = casa.cortes
    assert corte["unknown_end"] == 1 and "se apagó la vigilancia" in im.frase_corte(corte, UTC)
    assert "y sigue" not in casa.alertas[0]


def test_reiniciar_el_router_como_aconseja_la_app_avisa_de_que_volvio(casa):
    casa.pasar(600)
    casa.internet = False
    casa.pasar(600)
    casa.con_red = False                    # se apaga el router: la PC pierde la red
    casa.pasar(60)
    casa.con_red = casa.internet = True
    casa.pasar(120)
    corte, = casa.cortes
    frase = im.frase_corte(corte, UTC)
    assert "se detuvo" not in frase and "se quedó sin red" in frase and "A las 21:21 ya había internet" in frase
    assert [a[0] for a in casa.avisos] == ["Volvió internet"] and casa.alertas == [f"Volvió internet. {frase}"]


def test_corregir_el_reloj_no_da_una_duracion_negativa(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(120)
    casa.salto = timedelta(hours=-1)
    casa.pasar(600)
    casa.internet = True
    casa.pasar(30)
    for c in casa.cortes:
        assert c["ended_at"] >= c["started_at"] and "-" not in im.frase_corte(c, UTC)
    assert not any("y sigue" in a for a in casa.alertas)


# -- 9. vigilados ---------------------------------------------------------------------------- #
def test_si_volvio_con_la_app_cerrada_no_se_inventa_cuanto_estuvo_fuera(red):  # noqa: F811
    red.presentes.discard(CAM)
    red.pasar(10)
    red.presentes.add(CAM)
    red.dormir(13 * 60)
    red.arrancar()
    red.pasar(1)
    mensaje = red.alertas()[0]["message"]
    assert "tras 13 h" not in mensaje and "no se sabe cuánto" in mensaje


@pytest.mark.parametrize("como", ["muerta", "app cerrada"])
def test_no_se_da_por_estable_lo_que_no_se_vio(red, como):  # noqa: F811
    for _ in range(7):
        red.presentes.discard(CAM)
        red.pasar(3.5)
        red.presentes.add(CAM)
        red.pasar(2)
    if como == "muerta":
        red.presentes.discard(CAM)
        red.pasar(6 * 60 + 10)
    else:
        red.dormir(8 * 60)
        red.arrancar()
        red.pasar(1)
    assert "Estable de nuevo" not in red.alertas("device_unstable")[0]["message"]


# -- 10. resumen del día ---------------------------------------------------------------------- #
def dia(db, *, visto_hace: timedelta, mirado: float):
    """El día (de 4:00 a 24:00 = 20 h) con la app mirando las últimas `mirado` horas."""
    with db.connect() as c:
        c.execute("INSERT INTO devices (mac, ip, first_seen, last_seen, is_watched)"
                  " VALUES ('A4:00:00:00:00:01', '192.168.1.9', ?, ?, 1)",
                  (iso(AHORA - timedelta(days=30)), iso(AHORA - visto_hace)))
        if mirado:
            c.execute("INSERT INTO scan_runs (started_at, last_cycle_at) VALUES (?, ?)",
                      (iso(AHORA - timedelta(hours=mirado)), iso(AHORA)))
        return {x["key"]: (x["level"], x["text"]) for x in resumen_del_dia(
            c, desde=AHORA - timedelta(hours=20), hasta=AHORA, nombre=lambda i: "Cámara", internet=None)}


def test_un_dia_sin_mirar_no_es_un_dia_tranquilo(db):
    r = dia(db, visto_hace=timedelta(days=3), mirado=0)
    assert r["vigilados"][0] == r["nuevos"][0] == "none"


def test_un_vigilado_que_no_se_vio_en_todo_el_dia_se_dice(db):
    r = dia(db, visto_hace=timedelta(days=3), mirado=20)
    assert r["vigilados"][0] != "ok" and "Cámara" in r["vigilados"][1]


def test_si_solo_se_miro_un_rato_se_dice_cuanto(db):
    r = dia(db, visto_hace=timedelta(0), mirado=5)
    assert r["vigilados"][0] == r["nuevos"][0] == "ok"
    assert "25 %" in r["vigilados"][1] and "25 %" in r["nuevos"][1]


# -- 11. diagnóstico -------------------------------------------------------------------------- #
NADA = {"reachable": False, "latency_ms": None, "packet_loss_pct": 100.0}


@pytest.mark.parametrize("en_linea, habitual", [(True, True), (True, False), (False, False)])
def test_si_tampoco_contesta_el_router_no_se_culpa_al_equipo(en_linea, habitual):
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=en_linea, habitual=habitual,
                     router_habitual=True, ping=lambda ip, **k: NADA, tcp=lambda *a, **k: {}, medio_pc="wifi")
    assert r["verdict"] == "pc" and "no llega al router" in r["title"]


def test_un_router_que_nunca_contesta_al_ping_no_impide_diagnosticar():
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=False, router_habitual=False,
                     ping=lambda ip, **k: NADA, tcp=lambda *a, **k: {})
    assert r["verdict"] == "ausente"
    r = diagnosticar("192.168.1.9", "192.168.1.1", nombre="Tele", en_linea=False, router_habitual=True,
                     ping=lambda ip, **k: NADA, tcp=lambda ip, *a, **k: {"reachable": ip == "192.168.1.1"})
    assert r["verdict"] == "ausente", "por TCP sí contesta: esta PC está bien"


# -- 12. consumo del router -------------------------------------------------------------------- #
def test_una_busqueda_fallida_no_apaga_el_consumo_para_siempre(db):
    falso, buscas, reloj = RouterFalso(), [], [0.0]

    def buscar(ip):
        buscas.append(ip)
        return [] if len(buscas) == 1 else [DESC]
    u = ru.RouterUpnp(pedir=falso, buscar=buscar, mono=lambda: reloj[0])
    for _ in range(5):
        assert u.contadores("192.168.1.1") is None
    assert len(buscas) == 1, "tampoco se pregunta a toda la red cada minuto"
    reloj[0] += ru.REBUSCAR + 1
    assert u.contadores("192.168.1.1") == (1000, 100)


def test_si_el_router_cambia_de_direccion_interna_se_vuelve_a_buscar():
    falso, buscas, reloj = RouterFalso(), [], [0.0]
    u = ru.RouterUpnp(pedir=falso, buscar=lambda ip: buscas.append(ip) or [DESC], mono=lambda: reloj[0])
    assert u.contadores("192.168.1.1")
    u._servicios["192.168.1.1"] = {k: ru.Servicio(s.tipo, "http://192.168.1.1:1/viejo")
                                   for k, s in u._servicios["192.168.1.1"].items()}
    bueno = falso.__call__
    u._pedir = lambda ip, m, url, *a, **k: (404, b"") if url.endswith("viejo") else bueno(ip, m, url, *a, **k)
    reloj[0] += ru.REBUSCAR + 1
    assert u.contadores("192.168.1.1") is None
    assert u.contadores("192.168.1.1") == (1000, 100) and len(buscas) == 2


def test_dos_routers_con_la_misma_ip_no_se_restan(db):
    falso, reloj, clave = RouterFalso(bytes_=(50 * 10**9, 5 * 10**9)), [AHORA], ["casa"]
    s = RouterService(db, router_ip=lambda: "192.168.1.1", activo=lambda: True, upnp=upnp(falso),
                      now=lambda: reloj[0], clave=lambda: clave[0])
    s.leer()
    s.muestrear()
    reloj[0] += timedelta(hours=1)
    falso.bytes, clave[0] = (900 * 10**9, 40 * 10**9), "oficina"
    s.muestrear()
    assert s.consumo()["down_bytes"] is None and s.ultima is None


# -- 13. velocidad ------------------------------------------------------------------------------ #
@pytest.mark.parametrize("real", [2, 5, 10, 20, 50])
def test_la_subida_no_sale_inflada_por_los_bloques_grandes(real):
    por_bloque = 8.0 * 4 / real             # cuatro conexiones, 1 MB cada una
    marcas, t = [], 0.0
    while t < speedtest.SEGUNDOS_SUBIDA:
        marcas += [(t + por_bloque, 1_000_000, t)] * 4
        t += por_bloque
    assert speedtest.caudal_mbps(marcas, arranque=speedtest.ARRANQUE) == pytest.approx(real, rel=0.02)


@pytest.mark.parametrize("medio, dice, no_dice", [
    ("cable", "reclamar al proveedor con esta cifra", "VPN"), ("vpn", "VPN", "Se midió por cable"),
    (None, "por cable", "Se midió por cable"), ("wifi", "Wi‑Fi", "Se midió por cable")])
def test_solo_se_anima_a_reclamar_si_se_midio_por_cable(medio, dice, no_dice):
    texto = speedtest.frente_al_plan({"download_mbps": 20.0, "medium": medio}, 200.0)["text"]
    assert dice in texto and no_dice not in texto


# -- 14. el informe cuenta todos los cortes ------------------------------------------------------ #
def test_el_informe_no_se_queda_en_doscientos_cortes(casa):
    repo, red_ = casa.m.repo, f"{CIDR}@{MAC}"
    for i in range(320):
        a = T0 - timedelta(hours=2 * i + 2)
        causa = im.PROVEEDOR if i % 2 else im.ROUTER
        repo.close_outage(repo.open_outage(network=red_, cause=causa, started_at=a, last_bad_at=a,
                                           last_ok_at=None), ended_at=a + timedelta(minutes=3))
    casa.pasar(120)
    r = casa.m.report()
    texto = informe_texto(r, casa.svc.historial_velocidad(), dias=30, tz=UTC)
    assert "- Cortes: 320; de ellos 160 " in texto and "y 260 más" in texto


# -- 15. avisos en cola ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("canal, limite", [(TelegramNotifier("t", "1"), 4096), (NtfyNotifier("", "tema"), 4096)])
def test_los_avisos_atrasados_llegan_todos(db, monkeypatch, canal, limite):
    import requests
    enviados, hay = [], [False]

    class Respuesta:
        ok, status_code = True, 200

    def post(url, json=None, data=None, headers=None, timeout=None):
        if not hay[0] or (hay[0] == "una" and len(enviados) >= 2):
            raise OSError("sin internet")
        texto = json["text"] if json else data.decode()
        assert len(texto.encode()) <= limite
        enviados.append(texto)
        return Respuesta()
    monkeypatch.setattr(requests, "post", post)
    m = NotificationManager(SettingsRepository(db), retries=0, sleeper=lambda x: None)
    monkeypatch.setattr(m, "backends", lambda: [canal])
    for i in range(40):
        m.notify("Equipo vigilado caido", f"N{i:02d} El equipo vigilado 'Cámara' (A4:BB:CC:00:00:10) se desconectó "
                                          "de la red: sin respuesta desde hace 4 min.")
    hay[0] = "una"                          # vuelve internet y se corta tras la primera tanda
    m.notify("Volvió", "x")
    hay[0] = True
    m.notify("Volvió otra vez", "y")
    todo = "\n".join(enviados)
    assert [todo.count(f"N{i:02d}") for i in range(40)] == [1] * 40
    assert not m._pendientes.get(canal.name)


def test_si_tras_reiniciar_el_router_sigue_caido_es_el_mismo_corte(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    casa.con_red = False
    casa.pasar(60)
    casa.con_red = True
    casa.pasar(60)
    corte, = casa.cortes
    assert corte["ended_at"] is None and "y sigue" in casa.alertas[0]
    casa.internet = True
    casa.pasar(15)
    corte, = casa.cortes
    assert corte["unknown_end"] == 0 and len(casa.alertas) == 1 and len(casa.avisos) == 1


def test_lo_medido_antes_de_conocer_el_router_no_se_queda_huerfano(casa):
    casa.gateways = {}
    casa.internet = False
    casa.pasar(120)
    casa.gateways = {CIDR: MAC}
    casa.pasar(60)
    casa.internet = True
    casa.pasar(15)
    corte, = casa.cortes
    assert corte["network"] == f"{CIDR}@{MAC}" and corte["unknown_end"] == 0
    assert {m["network"] for m in casa.m.repo.samples(T0, casa.ahora())} == {f"{CIDR}@{MAC}"}


# -- casos que la mutacion dejo al descubierto ------------------------------------------------- #
def test_diez_minutos_sin_red_no_es_lo_mismo_que_un_reinicio(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    casa.con_red = False
    casa.pasar(20 * 60)                     # el cable estuvo suelto: no se sabe que paso
    casa.con_red = True
    casa.pasar(60)
    assert [c["unknown_end"] for c in casa.cortes] == [0, 1] and casa.cortes[0]["ended_at"] is None


def test_volver_en_otra_red_no_dice_que_la_primera_volvio(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    casa.con_red = False
    casa.pasar(60)
    casa.con_red = casa.internet = True
    casa.gateways = {CIDR: "AA:BB:CC:00:00:99"}         # ahora esta en otra casa
    casa.pasar(60)
    corte, = casa.cortes
    assert corte["back_by"] is None and corte["unknown_end"] == 1 and casa.avisos == []


def test_tras_corregir_el_reloj_no_se_dice_a_que_hora_volvio(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(120)
    casa.internet, casa.salto = True, timedelta(hours=-1)
    casa.pasar(4000, 60)
    corte, = casa.cortes
    assert corte["end_reason"] == "reloj" and corte["back_by"] is None


def test_abrir_la_app_con_el_reloj_atrasado_no_acota_el_corte(db):
    casa = Casa(db)
    casa.pasar(60)
    casa.internet = False
    casa.pasar(120)
    otra = Casa(db, empieza=-3600)
    otra.m._cerrar_colgados()
    otra.pasar(30)
    assert otra.cortes[0]["back_by"] is None


def test_un_microcorte_a_medias_no_genera_alerta_al_abrir(db):
    casa = Casa(db)
    casa.pasar(60)
    casa.internet = False
    casa.pasar(45)
    assert casa.alertas == [] and len(casa.cortes) == 1
    otra = Casa(db, empieza=3600)
    otra.m._cerrar_colgados()
    assert otra.cortes[0]["unknown_end"] == 1 and otra.alertas == []


def test_cerrar_la_app_en_un_corte_y_abrirla_sin_internet_son_dos(db):
    casa = Casa(db)
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    otra = Casa(db, empieza=casa.t + 300)
    otra.internet = False
    otra.m._cerrar_colgados()
    otra.pasar(120)
    assert [c["unknown_end"] for c in otra.cortes] == [0, 1], "en medio nadie miró: no se da por seguido"


def test_saber_que_router_es_a_mitad_del_corte_no_pierde_la_vuelta(casa):
    casa.gateways = {}
    casa.internet = False
    casa.pasar(120)
    casa.gateways = {CIDR: MAC}
    casa.pasar(60)
    casa.con_red = False
    casa.pasar(60)
    casa.con_red = casa.internet = True
    casa.pasar(30)
    corte, = casa.cortes
    assert corte["back_by"] and [a[0] for a in casa.avisos] == ["Volvió internet"]


def test_al_dia_siguiente_la_hora_suelta_no_se_dice():
    base = {"cause": im.PROVEEDOR, "started_at": iso(T0), "last_bad_at": iso(T0), "ended_at": iso(T0), "unknown_end": 1}
    assert "ya había" in im.frase_corte({**base, "back_by": iso(T0 + timedelta(hours=2))}, UTC)
    assert "ya había" not in im.frase_corte({**base, "back_by": iso(T0 + timedelta(hours=14))}, UTC)


def test_otro_rango_no_hereda_el_router_del_anterior(casa):
    casa.pasar(30)
    casa.gateways = {}
    assert casa.svc.red("10.0.0.0/24") == "10.0.0.0/24"


def test_el_consumo_se_cuenta_aunque_la_clave_no_sea_la_ip(db):
    falso, reloj = RouterFalso(), [AHORA]
    s = RouterService(db, router_ip=lambda: "192.168.1.1", activo=lambda: True, upnp=upnp(falso),
                      now=lambda: reloj[0], clave=lambda: f"{CIDR}@{MAC}")
    s.muestrear()
    reloj[0] += timedelta(minutes=5)
    falso.bytes = (6000, 600)
    s.muestrear()
    assert s.consumo()["down_bytes"] == 5000


async def test_el_diagnostico_sabe_si_el_router_suele_contestar(client, app, seed, monkeypatch):
    import api.routers.home as home
    visto = []
    monkeypatch.setattr(home, "diagnosticar", lambda *a, **k: visto.append(k["router_habitual"]) or {"verdict": "x"})
    ident, monitor = seed(app).device_id, app.state.connectivity.monitor
    await client.post(f"/api/devices/{ident}/diagnose")
    for contesta in (False, True):
        m = im.Muestra(ts=datetime.now(UTC), mono=0.0, network=f"{CIDR}@{MAC}", gateway="192.168.1.1",
                       medium="cable", router_ok=contesta, internet_ok=True, dns_ok=True, status=im.OK)
        monitor.repo.add_sample(m.ts, m.como_fila())
        await client.post(f"/api/devices/{ident}/diagnose")
    assert visto == [False, False, True]
