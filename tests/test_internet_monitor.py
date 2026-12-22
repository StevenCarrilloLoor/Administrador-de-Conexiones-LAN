"""Vigilancia de internet (agent/internet_monitor.py): sin red ni reloj reales.

Las sondas son dobles y el tiempo lo mueve la prueba. Lo que se fija aqui es la
honestidad: que falla, cuanto duro y, sobre todo, cuando NO se sabe.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import agent.internet_monitor as im
from db.connectivity import InternetRepository

T0 = datetime(2026, 12, 20, 15, 0, 0, tzinfo=timezone.utc)
UTC = timezone.utc


class Mundo:
    """Una casa simulada: se cambia lo que falla y se avanza el reloj."""

    def __init__(self, db):
        self.t = T0
        self.mono = 1000.0
        self.gateway = "192.168.1.1"
        self.cidr = "192.168.1.0/24"
        self.medium = "cable"
        self.router = (True, 2.0)
        self.internet = (True, 18.0)
        self.perdida = 0.0
        self.dns = (True, 9.0)
        self.portal = False
        self.avisos: list[tuple[str, dict]] = []
        self.repo = InternetRepository(db)
        self.m = self.nuevo()

    def nuevo(self) -> im.InternetMonitor:
        self.m = im.InternetMonitor(
            self.repo, sondas=im.Sondas(
                entorno=lambda: {"gateway": self.gateway, "cidr": self.cidr,
                                 "medium": self.medium, "dns": ["192.168.1.1"]},
                router=lambda ip: self.router, internet=lambda: self.internet,
                perdida=lambda: self.perdida, dns=lambda s: self.dns,
                portal=lambda: self.portal, senal=lambda: 25),
            on_outage=lambda evento, corte: self.avisos.append((evento, corte)) or 77,
            now=lambda: self.t, mono=lambda: self.mono, local_tz=UTC)
        return self.m

    def pasar(self, segundos: float) -> None:
        self.t += timedelta(seconds=segundos)
        self.mono += segundos

    def medir(self, veces: int = 1, cada: float = 30.0):
        for _ in range(veces):
            self.m.tick()
            self.pasar(cada)

    def cae_el_proveedor(self):
        self.internet, self.perdida, self.dns = (False, None), None, (False, None)

    def vuelve(self):
        self.internet, self.perdida, self.dns = (True, 18.0), 0.0, (True, 9.0)
        self.router = (True, 2.0)


@pytest.fixture
def casa(db):
    return Mundo(db)


# --------------------------------------------------------------------------- #
# De quien es la culpa
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("caso, esperado", [
    (dict(gateway=None, router_ok=None, internet_ok=None, dns_ok=None), im.SIN_RED),
    (dict(gateway="g", router_ok=True, internet_ok=True, dns_ok=True), im.OK),
    # Internet responde: el router funciona aunque filtre el ping.
    (dict(gateway="g", router_ok=False, internet_ok=True, dns_ok=True), im.OK),
    (dict(gateway="g", router_ok=True, internet_ok=False, dns_ok=None), im.PROVEEDOR),
    (dict(gateway="g", router_ok=False, internet_ok=False, dns_ok=None, router_conocido=True), im.ROUTER),
    # Un router que nunca contesto no se declara culpable.
    (dict(gateway="g", router_ok=False, internet_ok=False, dns_ok=None), im.SIN_DISTINGUIR),
    (dict(gateway="g", router_ok=True, internet_ok=True, dns_ok=False), im.DNS),
    # Sin servidores DNS conocidos no se sabe: no se inventa un fallo.
    (dict(gateway="g", router_ok=True, internet_ok=True, dns_ok=None), im.OK),
    (dict(gateway="g", router_ok=True, internet_ok=True, dns_ok=True, portal=True), im.PORTAL),
    # Con una VPN no se puede culpar al proveedor.
    (dict(gateway="g", router_ok=True, internet_ok=False, dns_ok=None, via_vpn=True), im.VPN),
])
def test_veredicto_culpa_a_la_primera_capa_que_falla(caso, esperado):
    assert im.veredicto(**caso) == esperado


def test_cada_estado_se_explica_y_dice_que_hacer():
    for estado in (im.SIN_RED, im.PORTAL, *im.MALOS):
        texto = im.explicar(estado)
        assert texto["title"] and texto["explanation"] and texto["action"], estado
        assert "_" not in "".join(texto.values())          # nada de codigos internos
    for estado in im.MALOS:
        assert estado in im.CAUSA_CORTA
    lejos = im.explicar(im.ROUTER, medium="wifi", signal_pct=22)
    assert "22 %" in lejos["explanation"] and "Acércate" in lejos["action"]


# --------------------------------------------------------------------------- #
# Cortes
# --------------------------------------------------------------------------- #
def test_un_fallo_suelto_no_es_un_corte_y_se_confirma_pronto(casa):
    casa.medir(3)
    casa.cae_el_proveedor()
    casa.medir(1, cada=5)
    assert casa.m.espera() == im.INTERVALO_FALLO
    actual = casa.m.current()
    assert actual["status"] == im.OK and actual["checking"] is True
    casa.vuelve()
    casa.medir(1)
    assert casa.repo.outages() == [] and casa.m.current()["checking"] is False


def test_corte_del_proveedor_con_inicio_final_y_causa(casa):
    casa.medir(4)
    ultimo_bueno = casa.t - timedelta(seconds=30)
    casa.cae_el_proveedor()
    inicio = casa.t
    casa.medir(2, cada=5)
    casa.medir(8, cada=15)
    assert casa.m.current()["status"] == im.PROVEEDOR
    casa.vuelve()
    fin = casa.t
    casa.medir(1)
    corte, = casa.repo.outages()
    assert corte["cause"] == im.PROVEEDOR and corte["unknown_end"] == 0
    assert datetime.fromisoformat(corte["started_at"]) == inicio
    assert datetime.fromisoformat(corte["ended_at"]) == fin
    assert datetime.fromisoformat(corte["last_ok_at"]) == ultimo_bueno
    frase = im.frase_corte(corte, UTC)
    assert "De 15:02 a 15:04 (2 min 10 s)" in frase and "proveedor" in frase


def test_la_causa_es_la_mas_repetida_y_no_la_primera(casa):
    casa.medir(2)                                        # el router ya contesto: es conocido
    casa.cae_el_proveedor()
    casa.router = (False, None)
    casa.medir(1, cada=5)
    casa.router = (True, 2.0)
    casa.medir(6, cada=15)
    assert casa.repo.outages()[0]["cause"] == im.PROVEEDOR


def test_router_conocido_se_recuerda_entre_arranques(casa):
    casa.medir(1)
    casa.nuevo()
    casa.cae_el_proveedor()
    casa.router = (False, None)
    casa.medir(2, cada=5)
    assert casa.repo.outages()[0]["cause"] == im.ROUTER


def test_suspender_la_pc_en_un_corte_no_inventa_cuando_volvio(casa):
    casa.medir(2)
    casa.cae_el_proveedor()
    casa.medir(3, cada=15)
    ultima_mala = casa.t - timedelta(seconds=15)
    casa.pasar(3 * 3600)                                 # tapa cerrada tres horas
    casa.vuelve()
    casa.medir(1)
    corte, = casa.repo.outages()
    assert corte["unknown_end"] == 1
    assert datetime.fromisoformat(corte["ended_at"]) == ultima_mala
    assert "No se sabe cuándo volvió" in im.frase_corte(corte, UTC)


def test_cerrar_la_app_en_un_corte_lo_deja_con_final_desconocido(casa):
    casa.medir(2)
    casa.cae_el_proveedor()
    casa.medir(3, cada=15)
    assert casa.repo.outages()[0]["ended_at"] is None
    assert casa.repo.close_dangling() == 1
    assert casa.repo.outages()[0]["unknown_end"] == 1


def test_la_pc_sin_red_no_es_un_corte_de_internet(casa):
    casa.medir(2)
    casa.gateway = None
    casa.medir(5)
    assert casa.repo.outages() == []
    assert casa.m.current()["status"] == im.SIN_RED


def test_cambiar_de_red_en_un_corte_no_lo_cuenta_como_recuperado(casa):
    casa.medir(2)
    casa.cae_el_proveedor()
    casa.medir(3, cada=15)
    casa.vuelve()
    casa.cidr = "10.0.0.0/24"                            # se paso al punto de acceso del movil
    casa.medir(1)
    corte, = casa.repo.outages()
    assert corte["unknown_end"] == 1 and corte["network"] == "192.168.1.0/24"


def test_arrancar_en_pleno_corte_no_dice_que_internet_funciona(casa):
    casa.cae_el_proveedor()
    casa.medir(1, cada=5)
    actual = casa.m.current()
    assert actual["status"] is None and actual["checking"] is True
    casa.medir(1, cada=5)
    assert casa.m.current()["status"] == im.PROVEEDOR


def test_una_medicion_vieja_no_se_presenta_como_actual(casa):
    casa.medir(1)
    casa.pasar(600)
    actual = casa.m.current()
    assert actual["status"] is None and actual["title"] == "Sin una medición reciente"


# --------------------------------------------------------------------------- #
# Avisos
# --------------------------------------------------------------------------- #
def test_un_microcorte_queda_en_el_historial_y_no_avisa(casa):
    casa.medir(2)
    casa.cae_el_proveedor()
    casa.medir(3, cada=10)
    casa.vuelve()
    casa.medir(1)
    assert len(casa.repo.outages()) == 1 and casa.avisos == []


def test_un_corte_largo_avisa_y_guarda_su_alerta(casa):
    casa.medir(2)
    casa.cae_el_proveedor()
    casa.medir(8, cada=15)
    casa.vuelve()
    casa.medir(1)
    assert [e for e, _ in casa.avisos][-1] == "cerrado"
    assert casa.avisos[0][1]["alert_id"] is None         # la primera vez la crea
    assert all(c["alert_id"] == 77 for _, c in casa.avisos[1:])
    assert casa.repo.outages()[0]["alert_id"] == 77


# --------------------------------------------------------------------------- #
# Cifras: solo cuenta lo medido
# --------------------------------------------------------------------------- #
def test_disponibilidad_sobre_el_tiempo_medido(casa):
    casa.medir(20)                                       # 10 min bien
    casa.cae_el_proveedor()
    casa.medir(20)                                       # 10 min mal
    casa.pasar(5 * 3600)                                 # 5 h sin medir
    casa.vuelve()
    casa.medir(20)                                       # 10 min bien
    casa.t -= timedelta(seconds=30)
    casa.mono -= 30
    r = casa.m.report(hours=24)["summary"]
    # El tramo previo a las 5 h no se puede atribuir: la ultima mala no cubre nada.
    assert r["observed_seconds"] == pytest.approx(29 * 60, abs=60)
    assert r["down_seconds"] == pytest.approx(9.5 * 60, abs=31)
    assert r["availability_pct"] == pytest.approx(67, abs=2)
    assert r["outages"] == 1


def test_sin_mediciones_no_hay_porcentaje_ni_casillas_en_verde(casa):
    r = casa.m.report(hours=24)
    assert r["summary"]["availability_pct"] is None
    assert {c["state"] for c in r["timeline"]} == {"sin_datos"}


def test_la_linea_de_tiempo_separa_corte_inestable_y_sin_datos(casa):
    casa.medir(60)                                       # 30 min bien
    casa.perdida = 25.0
    casa.medir(60)                                       # 30 min perdiendo paquetes
    casa.cae_el_proveedor()
    casa.medir(60)                                       # 30 min sin internet
    estados = [c["state"] for c in casa.m.report(hours=3, buckets=12)["timeline"]]
    assert estados[:5] == ["sin_datos"] * 5
    assert "ok" in estados and "inestable" in estados and estados[-1] == "corte"
    assert estados.index("ok") < estados.index("inestable") < estados.index("corte")


def test_el_resumen_por_dia_sobrevive_a_la_purga_sin_encogerse(casa):
    casa.t = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    casa.medir(2880)                                     # un dia entero
    casa.m.rollup()
    antes = casa.repo.daily("2026-12-20", "2026-12-20")[0]
    assert antes["observed_ms"] == pytest.approx(86400_000, abs=60_000)
    # Siete dias despues, a mitad de la jornada y con la app recien abierta.
    casa.t = datetime(2026, 12, 27, 13, 0, tzinfo=UTC)
    casa.mono += 7 * 86400
    casa.nuevo()
    casa.medir(2)
    casa.m.prune()
    casa.nuevo().prune()
    assert casa.repo.daily("2026-12-20", "2026-12-20")[0] == antes
    casa.t = datetime(2026, 12, 28, 13, 0, tzinfo=UTC)
    casa.m.prune()
    assert casa.repo.samples(T0 - timedelta(days=2), datetime(2026, 12, 21, tzinfo=UTC)) == []
    assert casa.repo.daily("2026-12-20", "2026-12-20")[0] == antes


def test_dos_casas_con_el_mismo_rango_no_mezclan_historial(casa):
    claves = iter(["casa@AA", "casa@AA", "oficina@BB", "oficina@BB"])
    casa.m._red = lambda cidr: next(claves)
    casa.medir(4)
    assert {m["network"] for m in casa.repo.samples(T0, casa.t)} == {"casa@AA", "oficina@BB"}
    assert casa.m.report(network="casa@AA")["summary"]["samples"] == 2


# --------------------------------------------------------------------------- #
# Portal cautivo, calidad y sondas (sin red)
# --------------------------------------------------------------------------- #
def test_el_portal_no_se_comprueba_en_cada_medicion(casa):
    llamadas = []
    casa.m.sondas.portal = lambda: llamadas.append(1) or False
    casa.medir(10)
    assert len(llamadas) == 1
    casa.pasar(im.PORTAL_CADA)
    casa.medir(1)
    assert len(llamadas) == 2


def test_un_ping_contestado_tambien_es_internet(casa):
    casa.internet = (False, None)                        # el 443 filtrado, el ping no
    casa.medir(2)
    assert casa.m.current()["status"] == im.OK


@pytest.mark.parametrize("ms, perdida, nivel", [
    (20, 0.0, "buena"), (90, 0.0, "correcta"), (200, 0.0, "floja"), (30, 2.0, "floja"),
    (30, 10.0, "mala"), (30, None, "buena"),
])
def test_calidad_por_usos(ms, perdida, nivel):
    r = im.calidad(ms, perdida)
    assert r["level"] == nivel and r["loss_known"] is (perdida is not None)


def test_calidad_sin_latencia_no_opina():
    assert im.calidad(None, 0.0) is None


def test_respuesta_dns_valida_exige_la_misma_pregunta():
    ident = 0x1234
    buena = ident.to_bytes(2, "big") + b"\x81\x80" + b"\x00" * 8
    assert im.respuesta_dns_valida(buena, ident)
    assert not im.respuesta_dns_valida(buena, 0x9999)                      # otra pregunta
    assert not im.respuesta_dns_valida(b"\x12\x34\x01\x00" + b"\x00" * 8, ident)   # es una pregunta
    assert not im.respuesta_dns_valida(b"\x12\x34\x81\x82" + b"\x00" * 8, ident)   # SERVFAIL
    assert im.respuesta_dns_valida(b"\x12\x34\x81\x83" + b"\x00" * 8, ident)       # NXDOMAIN: vive
    assert not im.respuesta_dns_valida(b"\x12\x34", ident)
    q = im.consulta_dns("a.example", ident)
    assert q[:2] == b"\x12\x34" and b"\x01a\x07example\x00" in q


def test_sin_servidores_dns_no_se_sabe():
    assert im.sondear_dns([]) == (None, None)


def test_medio_por_la_descripcion_del_adaptador():
    assert im.medio_de("Intel(R) Wi-Fi 6E AX211 160MHz") == "wifi"
    assert im.medio_de("Realtek PCIe GbE Family Controller", "Ethernet") == "cable"
    assert im.medio_de("Conexión de red inalámbrica") == "wifi"
