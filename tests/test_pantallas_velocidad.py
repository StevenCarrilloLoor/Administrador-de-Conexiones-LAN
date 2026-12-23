"""La prueba de velocidad mientras se mide: por donde va y lo que lleva. Sin red."""
from __future__ import annotations

import pytest

from agent.speedtest import frente_al_plan
from test_conectividad_app import Casa as Conectada
from test_velocidad import Linea, Reloj, medir


def test_la_velocidad_cuenta_por_donde_va(db):
    c = Conectada(db)

    def prueba(avisar):
        avisar("latencia", {"latency_ms": 21.0, "jitter_ms": 1.0})
        c.svc._avance("bajada", 187.35)
        c.svc._avance("latencia", 5.0)              # un hilo rezagado no pisa lo que ya acabo
        avisar("bajada", {"download_mbps": 212.0, "loaded_latency_ms": None})
        avisar("subida", {"upload_mbps": 38.0})
        return {"ok": True, "download_mbps": 212.0, "upload_mbps": 38.0, "latency_ms": 21.0}
    c.svc.probar_velocidad(medir=prueba)
    vistos = [m["data"] for m in c.difusion if m["type"] == "speedtest"]
    assert [v["phase"] for v in vistos] == ["empezando", "latencia", "latencia", "bajada", "subida", "fin"]
    pasos = [[(p["name"], p["state"], p["value"]) for p in v["steps"]] for v in vistos[:-1]]
    assert pasos[0] == [("Respuesta", "va", None), ("Bajada", "falta", None), ("Subida", "falta", None)]
    assert pasos[1] == [("Respuesta", "hecho", 21.0), ("Bajada", "va", None), ("Subida", "falta", None)]
    assert pasos[2] == [("Respuesta", "hecho", 21.0), ("Bajada", "va", 187.35), ("Subida", "falta", None)]
    assert pasos[-1] == [("Respuesta", "hecho", 21.0), ("Bajada", "hecho", 212.0), ("Subida", "hecho", 38.0)]
    assert c.svc.historial_velocidad()["phase"] is None


def test_la_prueba_real_avisa_de_lo_que_va_saliendo(monkeypatch):
    linea, va = Linea(Reloj(monkeypatch)), []
    r = medir(linea, on_progress=lambda fase, mbps: va.append((fase, mbps)))
    bajadas = [v for f, v in va if f == "bajada"]
    assert r["ok"] and 10 <= len(bajadas) <= 17, "unas dos veces por segundo durante ocho"
    assert bajadas[-1] == pytest.approx(r["download_mbps"], rel=0.05) and {f for f, _ in va} == {"bajada", "subida"}

    def falla(fase, mbps):
        raise RuntimeError("se cerro el panel")
    assert medir(linea, on_progress=falla)["ok"], "contar el avance no puede estropear la medida"


def test_frente_al_plan_sin_punto_decimal():
    assert frente_al_plan({"download_mbps": 212.34, "medium": "wifi"}, 300)["text"].startswith(
        "Llegan 212 de los 300 Mbps contratados (71 %).")
    assert "Llegan 4,6 de los 50" in frente_al_plan({"download_mbps": 4.62}, 50)["text"]
