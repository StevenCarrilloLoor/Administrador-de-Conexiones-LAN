"""Test de velocidad (agent/speedtest.py): sin red y con el reloj en la mano.

Los fallos que fija se midieron el 22-dic-2026: un 429 salia como «0 Mbps de
bajada y 500 de subida», y 20 ms reales como 62.
"""
from __future__ import annotations

import pytest

import agent.speedtest as st


class Reloj:
    def __init__(self, monkeypatch):
        self.t = 100.0
        monkeypatch.setattr(st.time, "monotonic", lambda: self.t)


class Respuesta:
    def __init__(self, linea, codigo=200, partes=(), servidor_ms=0.0):
        self.linea, self.status_code, self.partes = linea, codigo, partes
        self.headers = {"Server-Timing": f"cfRequestDuration;dur={servidor_ms}"} if servidor_ms else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        for tam in self.partes:
            self.linea.reloj.t += tam * 8 / (self.linea.bajada * 1e6)
            yield b"0" * tam


class Linea:
    """Una linea de X ms y X Mbps. El primer viaje de cada conexion paga el saludo."""

    def __init__(self, reloj, *, rtt=20.0, bajada=100.0, subida=20.0, saludo=40.0, servidor_ms=0.0):
        self.reloj, self.rtt, self.bajada, self.subida = reloj, rtt, bajada, subida
        self.saludo, self.servidor_ms = saludo, servidor_ms
        self.codigo_get = self.codigo_post = 200
        self.plazos: list[float] = []
        self.parte = 65536

    def __call__(self):
        linea = self

        class Sesion:
            nueva = True

            def _viaje(self, timeout):
                linea.plazos.append(timeout)
                linea.reloj.t += (linea.rtt + linea.servidor_ms + (linea.saludo if self.nueva else 0)) / 1000
                self.nueva = False

            def get(self, url, timeout=None, stream=False):
                self._viaje(timeout)
                if linea.codigo_get != 200:
                    return Respuesta(linea, linea.codigo_get)
                n = int(url.split("bytes=")[1])
                partes = [linea.parte] * (n // linea.parte) if stream else ()
                return Respuesta(linea, partes=partes, servidor_ms=linea.servidor_ms)

            def post(self, url, data=None, timeout=None):
                self._viaje(timeout)
                if linea.codigo_post == 200:
                    linea.reloj.t += len(data) * 8 / (linea.subida * 1e6)
                return Respuesta(linea, linea.codigo_post)
        return Sesion()


@pytest.fixture
def linea(monkeypatch):
    return Linea(Reloj(monkeypatch))


def medir(linea, **kw):
    return st.run_speedtest(connections=1, sesiones=linea, **kw)


def test_la_latencia_es_la_de_la_linea_y_no_la_de_los_saludos(linea):
    r = medir(linea)
    assert r["ok"] and r["latency_ms"] == pytest.approx(20, abs=0.2)
    assert r["jitter_ms"] == pytest.approx(0, abs=0.1)


def test_se_descuenta_el_tiempo_que_declara_el_servidor(linea):
    linea.servidor_ms = 35.0
    assert medir(linea)["latency_ms"] == pytest.approx(20, abs=0.2)


def test_bajada_y_subida_se_acercan_a_las_reales(linea):
    r = medir(linea)
    assert r["download_mbps"] == pytest.approx(100, rel=0.05)
    # La subida paga un viaje por trozo: con una conexion queda algo por debajo.
    assert r["upload_mbps"] == pytest.approx(20, rel=0.08)


@pytest.mark.parametrize("que", ["codigo_get", "codigo_post"])
def test_un_rechazo_del_servidor_no_es_una_medida(linea, que):
    setattr(linea, que, 429)
    r = medir(linea)
    assert r["ok"] is False and "esperar" in r["error"]
    assert "download_mbps" not in r and "upload_mbps" not in r


def test_una_linea_a_goteo_se_corta_en_el_plazo(linea):
    linea.bajada = 0.4                                   # 65 KB cada 1,3 s
    antes = linea.reloj.t
    r = medir(linea, timeout=30, max_seconds=3)
    assert r["ok"] and r["downloaded_bytes"] > 0 and r["download_mbps"] == pytest.approx(0.4, rel=0.2)
    assert linea.reloj.t - antes < 12                    # latencia + bajada + subida, acotadas
    # El plazo de cada socket nunca supera el presupuesto total.
    assert max(linea.plazos) <= 3


def test_una_fibra_se_corta_por_bytes_y_no_gasta_gigas(linea):
    linea.bajada = 5000.0
    r = medir(linea)
    assert r["downloaded_bytes"] <= st.TOPE_BAJADA + linea.parte
    assert r["uploaded_bytes"] <= st.TOPE_SUBIDA + st.TROZO_SUBIDA


def test_sin_conexion_da_un_error_que_se_entiende(linea):
    class Rota:
        def get(self, *a, **k):
            raise ConnectionError("getaddrinfo failed")
    r = st.run_speedtest(connections=1, sesiones=Rota)
    assert r["ok"] is False and "se perdió la conexión" in r["error"] and "getaddrinfo" not in r["error"]


def test_avisa_al_terminar_cada_fase(linea):
    fases = []
    medir(linea, on_phase=lambda fase, datos: fases.append((fase, sorted(datos))))
    assert [f for f, _ in fases] == ["latencia", "bajada", "subida"]


def test_el_arranque_no_cuenta_salvo_en_una_prueba_minima():
    lento_y_luego_rapido = [(0.5, 10_000), (1.0, 20_000), (1.5, 30_000)] + \
        [(1.5 + 0.5 * n, 6_250_000) for n in range(1, 9)]
    assert st.caudal_mbps(lento_y_luego_rapido, arranque=1.5) == pytest.approx(100)
    assert st.caudal_mbps([(0.4, 1_000_000)], arranque=1.5) == pytest.approx(20)
    assert st.caudal_mbps([], arranque=1.5) is None


@pytest.mark.parametrize("reposo, cargada, nivel", [(20, 35, "bien"), (20, 90, "regular"),
                                                    (20, 400, "mal"), (20, 10, "bien")])
def test_demora_mientras_alguien_descarga(reposo, cargada, nivel):
    assert st.demora_por_carga(reposo, cargada)["level"] == nivel


def test_sin_muestras_con_carga_no_opina():
    assert st.demora_por_carga(20.0, None) is None


def test_frente_al_plan_no_culpa_al_proveedor_si_se_midio_por_wifi():
    lento = {"download_mbps": 40.0, "upload_mbps": 10.0, "medium": "wifi"}
    r = st.frente_al_plan(lento, 100, 50)
    assert r["level"] == "mal" and "40 %" in r["text"] and "por cable antes de reclamar" in r["text"]
    assert r["upload_pct"] == 20
    assert "puedes reclamar" in st.frente_al_plan({**lento, "medium": "cable"}, 100)["text"]
    assert st.frente_al_plan(lento, None) is None
    assert st.frente_al_plan({"download_mbps": 95.0}, 100)["level"] == "bien"
