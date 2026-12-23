"""Internet, Wi-Fi y ajustes conectados a la app: avisos, API y preferencias."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import agent.internet_monitor as im
from agent.connectivity_service import ConnectivityService, Ocupado
from api.preferences import DEFINICION, Preferencias
from db.repositories import SettingsRepository

T0 = datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)
RED = {"gateway": "192.168.1.1", "cidr": "192.168.1.0/24", "medium": "cable", "iface": "eth", "dns": []}


class Casa:
    """Una red a la que se le puede cortar internet y mover el reloj."""

    def __init__(self, db, **prefs):
        self.t, self.internet, self.router = 0.0, True, True
        self.avisos, self.difusion = [], []
        valores = {**{k: v[0] for k, v in DEFINICION.items()}, **prefs}
        self.svc = ConnectivityService(
            db, preferencias=valores.__getitem__, notify=lambda *a: self.avisos.append(a),
            broadcast=self.difusion.append, now=lambda: T0 + timedelta(seconds=self.t),
            gateways=lambda: {"192.168.1.0/24": "aa:bb:cc:00:00:01"}, local_tz=timezone.utc,
            sondas=im.Sondas(entorno=lambda: dict(RED), router=lambda ip: (self.router, 2.0),
                             internet=lambda: (self.internet, 20.0 if self.internet else None),
                             perdida=lambda: 0.0 if self.internet else None,
                             dns=lambda s: (self.internet or None, 9.0), portal=lambda: False))
        self.svc.monitor._mono = lambda: self.t

    def pasar(self, segundos, paso=15):
        for _ in range(int(segundos // paso)):
            self.t += paso
            self.svc.monitor.tick()


@pytest.fixture
def casa(db):
    return Casa(db)


def test_un_corte_deja_una_sola_alerta_y_avisa_al_volver(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(600)
    alertas = casa.svc.alerts.query()
    assert [a["alert_type"] for a in alertas] == ["internet_down"]
    assert alertas[0]["message"].startswith("Sin internet. Desde las 21:01, y sigue. El router funciona")
    assert casa.avisos == []                 # sin internet no hay por donde avisar
    casa.internet = True
    casa.pasar(30)
    alertas = casa.svc.alerts.query()
    assert len(alertas) == 1 and alertas[0]["message"].startswith("Volvió internet. De 21:01 a 21:11 (10 min)")
    assert casa.avisos == [("Volvió internet", alertas[0]["message"].removeprefix("Volvió internet. "))]


def test_un_microcorte_no_despierta_a_nadie_pero_queda_en_el_historial(casa):
    casa.pasar(60)
    casa.internet = False
    casa.pasar(30)
    casa.internet = True
    casa.pasar(60)
    assert casa.svc.alerts.query() == [] and casa.avisos == []
    assert len(casa.svc.monitor.report()["outages"]) == 1


def test_el_historial_distingue_dos_casas_con_el_mismo_rango(casa):
    casa.pasar(15)
    assert casa.svc.monitor.repo.last_sample()["network"] == "192.168.1.0/24@AA:BB:CC:00:00:01"


def test_la_velocidad_se_guarda_con_su_medio_y_se_compara_con_el_plan(db):
    casa = Casa(db, plan_down_mbps=200.0)
    medida = {"ok": True, "download_mbps": 50.0, "upload_mbps": 20.0, "latency_ms": 11.0,
              "loaded_latency_ms": 180.0, "jitter_ms": 1.0, "truncated": False, "server": "x"}
    r = casa.svc.probar_velocidad(medir=lambda avisar: dict(medida))
    assert r["plan"]["download_pct"] == 25 and r["medium"] == "cable"
    h = casa.svc.historial_velocidad()
    assert h["tests"][0]["bufferbloat"]["level"] == "mal" and h["tests"][0]["plan"]["level"] == "mal"
    assert h["running"] is False


def test_las_pruebas_de_otra_casa_no_se_mezclan_con_las_de_esta(casa):
    """Con 900 Mbps medidos en otro sitio, «lo habitual aquí» y las barras decían algo que aquí nunca pasó."""
    otra, sin_mac = "192.168.1.0/24@AA:BB:CC:00:00:99", "192.168.1.0/24"
    aqui = "192.168.1.0/24@AA:BB:CC:00:00:01"
    for red, bajada in ((otra, 900.0), (otra, 910.0), (aqui, 50.0), (sin_mac, 55.0), ("", 60.0), ("10.0.0.0/24", 5.0)):
        casa.svc.speeds.add({"network": red, "download_mbps": bajada}, T0)
    casa.pasar(15)
    h = casa.svc.historial_velocidad()
    assert sorted(t["download_mbps"] for t in h["tests"]) == [50.0, 55.0, 60.0], "sin saber de dónde es, no se descarta"
    assert h["typical_download_mbps"] == 55.0 and h["elsewhere"] == 3
    assert h["elsewhere_text"] == "Hay 3 pruebas hechas en otras redes: no se comparan con las de esta."
    assert len(casa.svc.historial_velocidad(1)["tests"]) == 1 and casa.svc.historial_velocidad(1)["elsewhere"] == 3


def test_sin_pruebas_de_fuera_no_se_dice_nada_de_ellas(casa):
    casa.pasar(15)
    casa.svc.speeds.add({"network": "192.168.1.0/24@AA:BB:CC:00:00:01", "download_mbps": 50.0}, T0)
    h = casa.svc.historial_velocidad()
    assert h["elsewhere"] == 0 and h["elsewhere_text"] is None and len(h["tests"]) == 1


def test_una_prueba_fallida_no_entra_en_el_historial(casa):
    r = casa.svc.probar_velocidad(medir=lambda avisar: {"ok": False, "error": "HTTP 429"})
    assert r["ok"] is False and casa.svc.historial_velocidad()["tests"] == []


def test_no_hay_dos_pruebas_a_la_vez(casa):
    def dentro(avisar):
        with pytest.raises(Ocupado):
            casa.svc.probar_velocidad(medir=lambda a: {"ok": False})
        return {"ok": False, "error": "x"}
    casa.svc.probar_velocidad(medir=dentro)
    casa.svc.probar_velocidad(medir=lambda a: {"ok": False, "error": "x"})      # quedo libre


def test_la_prueba_programada_respeta_el_periodo_y_no_mide_en_un_corte(db, monkeypatch):
    veces = []
    monkeypatch.setattr("agent.speedtest.run_speedtest",
                        lambda **k: veces.append(1) or {"ok": True, "download_mbps": 10.0})
    casa = Casa(db, speedtest_auto="daily")
    casa.pasar(60)
    casa.svc.prueba_programada()
    casa.t += 3600
    casa.svc.prueba_programada()
    assert len(veces) == 1
    casa.t += 24 * 3600
    casa.internet = False
    casa.pasar(60)
    casa.svc.prueba_programada()
    assert len(veces) == 1
    casa.internet = True
    casa.pasar(60)
    casa.svc.prueba_programada()
    assert len(veces) == 2


def test_apagada_por_defecto_no_gasta_datos(casa, monkeypatch):
    monkeypatch.setattr("agent.speedtest.run_speedtest", lambda **k: pytest.fail("no debia medir"))
    assert casa.svc.prueba_programada() is None


@pytest.mark.parametrize("cae, status, capa_mala", [("internet", "proveedor", "internet"),
                                                    ("router", "router", "router")])
def test_que_falla_dice_la_primera_capa(casa, cae, status, capa_mala):
    casa.pasar(30)
    casa.internet = False
    if cae == "router":
        casa.router = False
    capas_vistas = []
    r = casa.svc.monitor.diagnosticar(lambda capa, d: capas_vistas.append(capa))
    assert r["status"] == status and r["action"]
    assert next(c["layer"] for c in r["layers"] if c["ok"] is False) == capa_mala
    assert capas_vistas[:4] == ["pc", "router", "internet", "dns"]


def test_que_falla_reconoce_un_parpadeo(casa):
    respuestas = iter([(False, None), (True, 20.0)])
    casa.svc.monitor.sondas.internet = lambda: next(respuestas)
    casa.svc.monitor.sondas.perdida = lambda: None
    casa.svc.monitor.sondas.dns = lambda s: (True, 5.0)
    r = casa.svc.monitor.diagnosticar()
    assert r["status"] == "ok" and r["blip"] and "parpadeo" in r["explanation"]


# -- preferencias -------------------------------------------------------------------------
def test_preferencias_validan_todo_antes_de_guardar_nada(db):
    p = Preferencias(SettingsRepository(db))
    with pytest.raises(ValueError, match="Bajada contratada") as e:
        p.actualizar({"daily_digest": True, "plan_down_mbps": "mucho"})
    assert e.value.campo == "plan_down_mbps"
    assert p.get("daily_digest") is False
    assert p.actualizar({"plan_down_mbps": 300, "notify_people": [" Ana ", "Ana", ""]})["notify_people"] == ["Ana"]
    with pytest.raises(ValueError):
        p.actualizar({"daily_digest_time": "25:00"})
    with pytest.raises(ValueError):
        p.actualizar({"no_existe": 1})


def test_una_preferencia_estropeada_en_la_base_no_rompe_la_app(db):
    s = SettingsRepository(db)
    s.set("pref_internet_monitor", "{{{")
    assert Preferencias(s).get("internet_monitor") is True


# -- API ----------------------------------------------------------------------------------
@pytest.fixture
def app(tmp_path):
    from api.app import create_app
    from api.config import Config
    return create_app(Config(db_path=str(tmp_path / "app.db"), log_dir=str(tmp_path / "logs"),
                             auto_scan=False, auth_required=False))


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://testserver") as c:
        yield c


async def test_api_internet_sin_datos_dice_que_no_sabe(client):
    r = (await client.get("/api/internet")).json()
    assert r["current"]["status"] is None and r["summary"]["availability_pct"] is None
    assert {c["state"] for c in r["timeline"]} == {"sin_datos"}
    texto = (await client.get("/api/internet/report.txt")).text
    assert "Todavía no hay mediciones" in texto


async def test_api_check_sin_red(client):
    r = (await client.post("/api/internet/check")).json()
    assert r["status"] == "sin_red" and r["layers"][0]["ok"] is False
    assert [c["ok"] for c in r["layers"][1:]] == [None, None, None]


async def test_informe_para_el_proveedor(app, client):
    casa = Casa(app.state.db)
    casa.t = (datetime.now(timezone.utc) - T0).total_seconds() - 3600
    casa.pasar(60)
    casa.internet = False
    casa.pasar(300)
    casa.internet = True
    casa.pasar(60)
    app.state.connectivity.speeds.add({"download_mbps": 40.0, "medium": "cable", "latency_ms": 12.0})
    texto = (await client.get("/api/internet/report.txt")).text
    assert "- Cortes: 1; de ellos 1 con el fallo fuera de casa" in texto
    assert "5 min. El router funcionaba" in texto and "bajada 40 Mbps, subida sin dato" in texto


async def test_api_preferencias_y_motivo_del_error(app, client):
    r = await client.put("/api/preferences", json={"changes": {"plan_down_mbps": 150}})
    assert r.status_code == 200 and r.json()["plan_down_mbps"] == 150
    r = await client.put("/api/preferences", json={"changes": {"daily_digest_time": "8pm"}})
    assert r.status_code == 422 and "20:30" in r.json()["detail"]


async def test_activar_la_escucha_sin_captura_lo_dice(app, client):
    from dataclasses import replace
    app.state.capabilities = replace(app.state.capabilities, can_scan=False)
    r = await client.put("/api/preferences", json={"changes": {"passive_dhcp": True}})
    assert r.json()["passive_dhcp"] is True and "administrador" in r.json()["warning"]


async def test_wifi_sin_adaptador_se_explica(client):
    r = (await client.get("/api/wifi")).json()
    assert r["available"] is False and r["title"]
    assert (await client.post("/api/wifi/spots", json={"place": "Cocina"})).status_code == 409


def test_un_sitio_se_mide_varias_veces_y_guarda_la_mediana(db):
    from api.routers.wifi import medir_sitio
    from db.connectivity import WifiSpotRepository
    lecturas = iter([60, 20, 62, 61, 63, 60])
    fila = medir_sitio("Cocina", "192.168.1.1", dormir=lambda s: None,
                       leer=lambda: {"available": True, "connection": {
                           "ssid": "Casa", "signal_pct": next(lecturas), "rssi_dbm": -60}},
                       ping=lambda ip, count: {"reachable": False, "packet_loss_pct": 100.0})
    assert fila["signal_pct"] == 60 and fila["loss_pct"] is None
    repo = WifiSpotRepository(db)
    assert repo.delete(repo.add(fila)) and repo.all() == []


# -- ajustes de config.ini -----------------------------------------------------------------
@pytest.fixture
def ini(tmp_path, monkeypatch):
    import api.config as config
    ruta = tmp_path / "config.ini"
    ruta.write_text("; mi nota\n[server]\nport = 18765\n[scan]\n; no tocar\ninterval = 30\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    return ruta


def test_los_limites_del_formulario_son_los_de_la_carga(ini):
    """El arranque corrige al limite lo que se sale; el formulario lo rechaza y lo dice."""
    from api import settings_spec as spec
    from api.config import Config
    for a in spec.AJUSTES:
        if a.kind != "int":
            continue
        # La espera minima depende de cada cuanto se busca: aqui, lo mas seguido posible.
        Config.save_values({("scan", "interval"): "5" if a.key == "online_ttl" else "30"})
        for escrito, leido in ((a.minimum, a.minimum), (a.maximum, a.maximum),
                               (a.minimum - 1, a.minimum), (a.maximum + 1, a.maximum)):
            Config.save_values({(a.section, a.key): str(escrito)})
            assert getattr(Config.load(), a.attr) == leido, a.key
            if escrito != leido:
                with pytest.raises(ValueError, match=re.escape(spec.con_puntos(leido))):
                    spec.validar({a.key: escrito})
        Config.save_values({(a.section, a.key): str(getattr(Config, a.attr))})


def test_guardar_conserva_las_notas_y_avisa_de_reiniciar(ini):
    from api import settings_spec as spec
    from api.config import Config
    en_marcha = Config.load()
    spec.guardar({"interval": 60, "auto_scan": False})
    texto = ini.read_text(encoding="utf-8")
    assert "; mi nota" in texto and "; no tocar" in texto and "interval = 60" in texto
    d = spec.describir(en_marcha)
    fila = next(f for f in d["settings"] if f["key"] == "interval")
    assert d["restart_required"] and fila["pending"] and (fila["value"], fila["running"]) == (60, 30)


@pytest.mark.parametrize("cambio", [{"interval": 1}, {"interval": "60"}, {"auto_scan": 1}, {"nada": 1},
                                    {"host": "1.2.3.4"}, {"host": "0.0.0.0", "auth_required": False}])
def test_un_ajuste_invalido_no_toca_el_archivo(ini, cambio):
    from api import settings_spec as spec
    antes = ini.read_bytes()
    with pytest.raises(ValueError):
        spec.guardar(cambio)
    assert ini.read_bytes() == antes


def test_un_ajuste_fijado_por_variable_se_dice(ini, monkeypatch):
    from api import settings_spec as spec
    from api.config import Config
    monkeypatch.setenv("LANMGR_INTERVAL", "45")
    assert next(f for f in spec.describir(Config.load())["settings"] if f["key"] == "interval")["locked"]
    with pytest.raises(ValueError, match="Lo fija un ajuste de Windows") as e:
        spec.guardar({"interval": 60})
    assert "LANMGR_INTERVAL" in e.value.tecnico


async def test_la_contrasena_del_panel_solo_se_cambia_en_esta_pc(app, ini):
    transporte = httpx.ASGITransport(app=app, client=("192.168.1.50", 5000))
    async with httpx.AsyncClient(transport=transporte, base_url="http://testserver") as movil:
        r = await movil.put("/api/settings", json={"changes": {"auth_required": False}})
        assert r.status_code == 403
        assert (await movil.put("/api/settings", json={"changes": {"interval": 40}})).status_code == 200


# -- arranque con Windows ------------------------------------------------------------------
def test_arranque_automatico(monkeypatch):
    from agent import startup
    monkeypatch.setattr(startup, "ejecutable", lambda: r"C:\App & Co\AdministradorLAN.exe")
    ordenes = []

    def correr(args):
        ordenes.append(args[1])
        return (0, "<Command>C:\\App &amp; Co\\AdministradorLAN.exe</Command>") if args[1] != "/Create" else (0, "")
    assert startup.activar(correr) == {"supported": True, "enabled": True, "stale": False, "detail": ""}
    assert ordenes == ["/Create", "/Query"]
    monkeypatch.setattr(startup, "ejecutable", lambda: r"D:\otra\AdministradorLAN.exe")
    assert startup.estado(correr)["stale"] is True
    with pytest.raises(OSError, match="administrador"):
        startup.activar(lambda args: (1, "Acceso denegado"))


def test_desde_el_codigo_no_se_programa_nada():
    from agent import startup
    nunca = lambda args: pytest.fail("no debia ejecutar nada")  # noqa: E731
    assert startup.estado(nunca)["supported"] is False
    with pytest.raises(ValueError):
        startup.activar(nunca)
