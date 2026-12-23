"""Afinado posterior a la septima entrega: configuracion y estado del escaneo."""
from __future__ import annotations

import pytest


# --------------------------------------------------------------------------- #
# /api/status publica si el escaneo automatico esta configurado
# --------------------------------------------------------------------------- #
async def test_el_estado_dice_si_el_escaneo_automatico_esta_activo(client, app):
    # La app de pruebas arranca con LANMGR_AUTO_SCAN=false.
    estado = (await client.get("/api/status")).json()
    assert estado["config"]["auto_scan"] is False
    # Y lo demas del bloque sigue ahi.
    for clave in ("host", "port", "scan_interval", "online_ttl", "auth_enabled"):
        assert clave in estado["config"]


async def test_con_el_escaneo_automatico_activo_el_estado_lo_dice(client, app):
    app.state.config.auto_scan = True
    estado = (await client.get("/api/status")).json()
    assert estado["config"]["auto_scan"] is True


def test_el_panel_no_dice_escaneo_cada_n_s_con_el_automatico_apagado():
    """Con el escaneo automatico apagado y un escaneo manual hecho, la tarjeta de
    red decia 'Escaneo cada 30 s', que es falso. La rama del apagado va antes."""
    from pathlib import Path
    from panel import APP_JS as js
    apagado = js.index("Escaneo automático desactivado")
    cada = js.index("Escaneo cada ${scanner.interval_seconds")
    assert apagado < cada, "la comprobacion del escaneo apagado debe ir antes"
    assert "No se puede escanear: revisa Npcap y los permisos" in js


# --------------------------------------------------------------------------- #
# ConfigError: distinguir config.ini mal escrito de un fallo del programa
# --------------------------------------------------------------------------- #
@pytest.fixture
def ini(tmp_path, monkeypatch):
    import api.config as config
    ruta = tmp_path / "config.ini"
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    for nombre in ("LANMGR_DB_PATH", "LANMGR_LOG_DIR", "LANMGR_ROUTED_INTERFACE",
                   "LANMGR_AUTH_REQUIRED", "LANMGR_AUTO_SCAN"):
        monkeypatch.delenv(nombre, raising=False)
    return ruta


def _ini(ruta, tmp_path, **extra):
    db = (tmp_path / "datos" / "lan.db").as_posix()
    logs = (tmp_path / "registros").as_posix()
    lineas = ["[server]", f"db_path = {db}", f"log_dir = {logs}", "[scan]"]
    lineas += [f"{clave} = {valor}" for clave, valor in extra.items()]
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def test_config_error_es_un_value_error():
    from api.config import ConfigError
    assert issubclass(ConfigError, ValueError), "quien capturaba ValueError sigue funcionando"


def test_un_valor_mal_escrito_lanza_config_error(ini, tmp_path):
    from api.config import Config, ConfigError
    _ini(ini, tmp_path, interval="treinta")
    with pytest.raises(ConfigError, match="scan.interval"):
        Config.load()


@pytest.mark.parametrize("clave,valor", [
    ("routed_interface", "29 ; Ethernet"),
    ("routed_interface", "Wi-Fi # la del portatil"),
])
def test_un_comentario_detras_de_la_interfaz_se_rechaza(ini, tmp_path, clave, valor):
    from api.config import Config, ConfigError
    _ini(ini, tmp_path, **{clave: valor})
    with pytest.raises(ConfigError, match="comentario"):
        Config.load()


@pytest.mark.parametrize("clave", ["db_path", "log_dir"])
def test_un_comentario_detras_de_una_ruta_se_rechaza(ini, tmp_path, clave):
    from api.config import Config, ConfigError
    otro = "db_path" if clave == "log_dir" else "log_dir"
    destino = (tmp_path / "x").as_posix()
    ini.write_text(
        f"[server]\n{clave} = {destino} ; mi carpeta\n{otro} = {(tmp_path / 'y').as_posix()}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=f"server.{clave}"):
        Config.load()


def test_los_valores_legitimos_con_espacios_o_almohadilla_se_aceptan(ini, tmp_path):
    """Caso limite: un nombre de interfaz con espacios o una ruta con '#' sin
    espacio delante no son comentarios."""
    from api.config import Config
    carpeta = tmp_path / "datos#1"
    ini.write_text(
        "[server]\n"
        f"db_path = {(carpeta / 'lan.db').as_posix()}\n"
        f"log_dir = {(tmp_path / 'registros').as_posix()}\n"
        "[scan]\nrouted_interface = Wi-Fi 2\n",
        encoding="utf-8",
    )
    cfg = Config.load()
    assert cfg.routed_interface == "Wi-Fi 2"
    assert cfg.db_path.endswith("lan.db") and "datos#1" in cfg.db_path


def test_un_value_error_ajeno_de_create_app_no_se_presenta_como_config(ini, tmp_path, monkeypatch, capsys):
    """Un ValueError que no es de configuracion (p. ej. un archivo de datos danado)
    debe salir con su traza, no como 'revisa config.ini'."""
    import api.app as app_module
    import main as main_module
    _ini(ini, tmp_path)
    monkeypatch.setattr(main_module.sys, "argv", ["main.py"])

    def revienta(cfg):
        raise ValueError("archivo de datos danado")
    monkeypatch.setattr(app_module, "create_app", revienta)
    with pytest.raises(ValueError, match="archivo de datos danado"):
        main_module.main()
    assert "ERROR de configuracion" not in capsys.readouterr().out


def test_un_config_error_de_create_app_si_se_explica_como_configuracion(ini, tmp_path, monkeypatch, capsys):
    import api.app as app_module
    import main as main_module
    from api.config import ConfigError
    _ini(ini, tmp_path)
    monkeypatch.setattr(main_module.sys, "argv", ["main.py"])

    def rechaza(cfg):
        raise ConfigError("'scan.routed_subnets' no es valido")
    monkeypatch.setattr(app_module, "create_app", rechaza)
    assert main_module.main() == 2
    assert "ERROR de configuracion" in capsys.readouterr().out


@pytest.mark.parametrize("es_config,texto", [
    (True, "Error de configuración en config.ini"),
    (False, "Error inesperado al iniciar"),
])
def test_el_lanzador_distingue_config_de_un_fallo_inesperado(monkeypatch, es_config, texto):
    import launcher
    from api.config import ConfigError
    avisos = []
    monkeypatch.setattr(launcher, "message_box", lambda msg, style=None: avisos.append(msg))
    monkeypatch.setattr(launcher, "ensure_std_streams", lambda: None)
    monkeypatch.setattr(launcher, "setup_launcher_logging", lambda: None)
    monkeypatch.setattr(launcher, "emergency_restore", lambda: None)
    monkeypatch.setattr(launcher.sys, "argv", ["AdministradorLAN.exe"])

    def carga():
        raise ConfigError("'server.port' debe ser un numero") if es_config else RuntimeError("defecto")
    import api.config as config
    monkeypatch.setattr(config.Config, "load", classmethod(lambda cls: carga()))

    assert launcher.main() == 1
    assert len(avisos) == 1 and avisos[0].startswith(texto)


# --------------------------------------------------------------------------- #
# Exportacion de la presencia por dia (CSV / JSON)
# --------------------------------------------------------------------------- #
def _hoy_y_equipo(app, dias_atras=3, mac="38:A5:C9:D0:4A:67", ip="192.168.100.80"):
    """Equipo visto por primera vez hace `dias_atras` dias con algo medido hoy."""
    from datetime import datetime, timedelta, timezone
    from agent.presence_daily import local_day
    ahora = datetime.now(timezone.utc)
    hoy = local_day(ahora, app.state.scanner.local_tz)
    dev = app.state.device_repo.upsert_seen(
        mac, ip, None, None, None, False, seen_at=ahora - timedelta(days=dias_atras)).device_id
    # 1 h en linea de 2 h observadas, 1 conexion.
    app.state.daily_repo.add_cycle([(hoy, 3_600_000, 7_200_000, 0, 1, dev)])
    return hoy, dev


async def test_la_presencia_se_exporta_en_csv_con_un_dia_por_fila(client, app):
    import csv
    import io
    from api.routers.tools import _PRESENCE_FIELDS
    hoy, dev = _hoy_y_equipo(app)

    r = await client.get("/api/export/presence.csv?days=30")

    assert r.status_code == 200
    assert 'filename="presencia_30d.csv"' in r.headers["content-disposition"]
    filas = list(csv.DictReader(io.StringIO(r.text)))
    assert list(filas[0].keys()) == _PRESENCE_FIELDS
    suyas = [f for f in filas if f["device_id"] == str(dev)]
    # Solo los dias desde que se le conoce (hace 3 dias -> 4 dias), no los 30.
    assert len(suyas) == 4
    de_hoy = next(f for f in suyas if f["day"] == hoy)
    assert (de_hoy["state"], de_hoy["online_seconds"], de_hoy["absent_seconds"],
            de_hoy["observed_seconds"], de_hoy["connections"]) == ("datos", "3600", "3600", "7200", "1")


async def test_el_resumen_exportado_es_el_mismo_que_ve_el_panel(client, app):
    _, dev = _hoy_y_equipo(app)

    async def panel():
        return (await client.get(f"/api/devices/{dev}/presence?days=30")).json()
    antes = await panel()
    exportado = (await client.get("/api/export/presence.json?days=30")).json()
    del_panel = await panel()

    assert exportado["days"] == 30 and exportado["today"] == del_panel["today"]
    suyo = next(e for e in exportado["devices"] if e["device_id"] == dev)
    # Los totales llegan hasta «ahora»: si el segundo cambia entre dos peticiones,
    # el exportado coincide con la de antes o con la de despues.
    if suyo["summary"] == antes["summaries"]["30"]:
        del_panel = antes
    assert suyo["summary"] == del_panel["summaries"]["30"]
    dias_panel = [d for d in del_panel["series"] if d["state"] != "antes_de_conocerse"]
    assert suyo["series"] == dias_panel
    assert suyo["basis"] == del_panel["basis"] and suyo["name"]


@pytest.mark.parametrize("dias", [0, 367, -5])
async def test_un_numero_de_dias_fuera_de_rango_es_un_422(client, dias):
    for formato in ("csv", "json"):
        r = await client.get(f"/api/export/presence.{formato}?days={dias}")
        assert r.status_code == 422, (formato, dias)


async def test_con_un_dia_solo_sale_hoy_y_sin_equipos_la_exportacion_va_vacia(client, app):
    vacio = (await client.get("/api/export/presence.json?days=7")).json()
    assert vacio["devices"] == [], "sin inventario no hay filas inventadas"

    hoy, dev = _hoy_y_equipo(app)
    uno = (await client.get("/api/export/presence.json?days=1")).json()
    suyo = next(e for e in uno["devices"] if e["device_id"] == dev)
    assert [d["day"] for d in suyo["series"]] == [hoy]


def test_la_ventana_se_lee_de_una_vez_y_agrupada_por_equipo(tmp_path):
    from db.database import Database
    from db.repositories import DailyPresenceRepository, DeviceRepository
    db = Database(str(tmp_path / "v.db"))
    db.init()
    from datetime import datetime, timezone
    ahora = datetime.now(timezone.utc)
    a = DeviceRepository(db).upsert_seen("AA:00:00:00:00:01", "10.0.0.2", None, None, None, False, seen_at=ahora).device_id
    b = DeviceRepository(db).upsert_seen("AA:00:00:00:00:02", "10.0.0.3", None, None, None, False, seen_at=ahora).device_id
    repo = DailyPresenceRepository(db)
    repo.add_cycle([("2026-09-01", 1000, 2000, 0, 0, a), ("2026-09-02", 3000, 3000, 0, 1, a),
                    ("2026-09-02", 500, 500, 0, 0, b), ("2026-08-31", 9, 9, 0, 0, b)])

    ventana = repo.for_window("2026-09-01", "2026-09-02")

    assert set(ventana) == {a, b}
    assert sorted(ventana[a]) == ["2026-09-01", "2026-09-02"]
    assert list(ventana[b]) == ["2026-09-02"], "lo que cae fuera de la ventana no entra"
    assert ventana[a]["2026-09-02"]["online_ms"] == 3000 and "device_id" not in ventana[a]["2026-09-02"]


# --------------------------------------------------------------------------- #
# Salud e identidad: al cerrar, lo que esta en curso no guarda nada mas
# --------------------------------------------------------------------------- #
def _base_con_un_equipo(tmp_path):
    from datetime import datetime, timezone
    from db.database import Database
    from db.repositories import DeviceRepository
    db = Database(str(tmp_path / "s.db"))
    db.init()
    dev = DeviceRepository(db).upsert_seen("AA:00:00:00:00:09", "10.0.0.9", None, None, None,
                                           False, seen_at=datetime.now(timezone.utc)).device_id
    return db, dev


def _contar(db, tabla):
    with db.connect() as c:
        return int(c.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0])


def test_una_medicion_de_salud_en_curso_no_guarda_tras_el_cierre(tmp_path, monkeypatch):
    import threading
    import agent.network_insights as ni
    db, _ = _base_con_un_equipo(tmp_path)
    svc = ni.DeviceHealthService(db)
    sondeando, soltar = threading.Event(), threading.Event()

    def ping_lento(ip, **kw):
        sondeando.set()
        soltar.wait(5)
        return {"reachable": True, "latency_ms": 3.0, "packet_loss_pct": 0.0, "source": "icmp"}
    monkeypatch.setattr(ni, "ping_probe", ping_lento)

    resultado = {}
    hilo = threading.Thread(target=lambda: resultado.update(svc.refresh()))
    hilo.start()
    assert sondeando.wait(5), "la medicion deberia haber empezado"
    svc.stop()                       # el cierre llega con la medicion a medias
    soltar.set()
    hilo.join(10)

    assert resultado["status"] == "stopped"
    assert _contar(db, "device_metrics") == 0, "nada se guarda tras el cierre"


def test_tras_el_cierre_no_empieza_otra_medicion_de_salud(tmp_path, monkeypatch):
    import agent.network_insights as ni
    db, _ = _base_con_un_equipo(tmp_path)
    svc = ni.DeviceHealthService(db)
    llamadas = []
    monkeypatch.setattr(ni, "ping_probe", lambda ip, **kw: llamadas.append(ip) or {
        "reachable": True, "latency_ms": 1.0, "packet_loss_pct": 0.0, "source": "icmp"})
    svc.stop()
    assert svc.refresh()["status"] == "stopped"
    assert llamadas == [], "ni siquiera se sondea la red"


def test_sin_cierre_la_salud_se_sigue_guardando(tmp_path, monkeypatch):
    """Caso bueno: la parada no cambia nada mientras la app sigue abierta."""
    import agent.network_insights as ni
    db, _ = _base_con_un_equipo(tmp_path)
    monkeypatch.setattr(ni, "ping_probe", lambda ip, **kw: {
        "reachable": True, "latency_ms": 2.0, "packet_loss_pct": 0.0, "source": "icmp"})
    assert ni.DeviceHealthService(db).refresh()["status"] == "ok"
    assert _contar(db, "device_metrics") == 1


def test_una_identificacion_en_curso_no_guarda_perfiles_tras_el_cierre(tmp_path, monkeypatch):
    import threading
    import agent.identity_service as ids
    db, _ = _base_con_un_equipo(tmp_path)
    for nombre in ("mdns_discover", "ssdp_discover", "wsd_discover"):
        monkeypatch.setattr(ids, nombre, lambda timeout=1.2: {})
    svc = ids.IdentityService(db)
    sondeando, soltar = threading.Event(), threading.Event()

    def sondeo_lento(ip):
        sondeando.set()
        soltar.wait(5)
        return ("TELEVISOR", [80], {}, {})
    monkeypatch.setattr(svc, "_probe_one", sondeo_lento)

    resultado = {}
    hilo = threading.Thread(target=lambda: resultado.update(svc.refresh()))
    hilo.start()
    assert sondeando.wait(5)
    svc.stop()
    soltar.set()
    hilo.join(10)

    assert resultado["status"] == "stopped"
    assert _contar(db, "device_profiles") == 0, "ningun perfil se guarda tras el cierre"
    assert svc.refresh()["status"] == "stopped", "y no empieza otra ronda"


def test_detener_el_escaner_detiene_salud_e_identidad(tmp_path):
    from db.database import Database
    from agent.scanner_service import ScannerService
    db = Database(str(tmp_path / "e.db"))
    db.init()

    class _Servicio:
        def __init__(self):
            self.detenido = False

        def stop(self):
            self.detenido = True

    salud, identidad = _Servicio(), _Servicio()
    svc = ScannerService(db, health_service=salud, identity_service=identidad)
    svc.stop()
    assert salud.detenido and identidad.detenido


# --------------------------------------------------------------------------- #
# Barridos lentos: la baja se fecha al confirmarla, no como tras un hueco
# --------------------------------------------------------------------------- #
def test_con_barridos_lentos_la_baja_se_fecha_al_confirmarla(db, monkeypatch):
    """TTL 90 s e intervalo 30 s, pero los barridos llegan cada 90 s (tardan mas
    que el intervalo y el planificador los agrupa). Sin ningun hueco, la baja se
    confirma a los 180 s de la ultima respuesta: antes se fechaba en esa ultima
    respuesta como si hubiera habido un hueco, y sesiones y presencia diaria se
    separaban 180 s."""
    from test_revision_datos import MOVIL, ROUTER, TV, _casa_en_marcha, _ciclos, _eventos, _red
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, 2, paso=90)                  # el movil deja de contestar

    tipo, marca, detalle = _eventos(db, MOVIL.mac)[-1]
    assert (tipo, marca, detalle) == ("disconnected", tiempo.ahora, None), (
        "baja confirmada y fechada en el ciclo que la confirma, sin 'Inferido'")


def test_un_hueco_de_verdad_se_sigue_fechando_en_la_ultima_observacion(db, monkeypatch):
    """Caso limite: un salto de 20 min sin ningun ciclo SI es un hueco aunque
    antes hubiera barridos lentos; de lo que paso en medio no responde nadie."""
    from test_revision_datos import MOVIL, ROUTER, TV, _casa_en_marcha, _ciclos, _eventos, _red
    svc, tiempo = _casa_en_marcha(db, monkeypatch)
    _ciclos(svc, tiempo, 2, paso=90)                  # cadencia lenta, todos presentes
    ultima = tiempo.ahora
    _red(monkeypatch, [ROUTER, TV])
    _ciclos(svc, tiempo, paso=1200)                   # hueco de 20 min y el movil no esta

    tipo, marca, detalle = _eventos(db, MOVIL.mac)[-1]
    assert tipo == "disconnected" and marca == ultima
    assert detalle and "hueco" in detalle


# --------------------------------------------------------------------------- #
# "Red actual": dos redes fisicas con el mismo rango no se confunden
# --------------------------------------------------------------------------- #
def _subred_casa():
    from agent.interfaces import ActiveSubnet
    return ActiveSubnet(iface="wifi", local_ip="192.168.100.106", cidr="192.168.100.0/24",
                        gateway="192.168.100.1", host_count=254, description="Intel Wi-Fi")


def test_la_etiqueta_de_red_usa_la_identidad_cuando_la_conoce():
    import api.routers.devices as d
    casa = _subred_casa()
    actual = {"192.168.100.0/24": "AA:AA:AA:AA:AA:01"}

    def etiqueta(gw, actuales=actual, subredes=(casa,)):
        c = d.network_context("192.168.100.80", list(subredes),
                              gateway_mac=gw, current_gateways=actuales)
        return c["network_active"], c["network_label"].split(" ")[0]

    assert etiqueta("aa:aa:aa:aa:aa:01") == (True, "Wi-Fi"), "misma red (sin distinguir mayusculas)"
    assert etiqueta("BB:BB:BB:BB:BB:02") == (False, "Red"), "otra red fisica con el mismo rango"
    # Casos limite: sin alguno de los dos datos decide el rango, como siempre.
    assert etiqueta(None) == (True, "Wi-Fi")
    assert etiqueta("BB:BB:BB:BB:BB:02", actuales={}) == (True, "Wi-Fi")
    assert etiqueta("BB:BB:BB:BB:BB:02", actuales=None) == (True, "Wi-Fi")


def test_una_red_enrutada_no_usa_la_identidad_del_gateway_local():
    import api.routers.devices as d
    from agent.interfaces import ActiveSubnet
    enrutada = ActiveSubnet(iface="routed:192.168.0.100", local_ip="", cidr="10.1.1.0/24",
                            gateway="192.168.0.100", host_count=254, description="Red enrutada")
    c = d.network_context("10.1.1.150", [enrutada], gateway_mac="BB:BB:BB:BB:BB:02",
                          current_gateways={"10.1.1.0/24": "AA:AA:AA:AA:AA:01"})
    assert c["network_active"] is True and c["network_kind"] == "routed"


def test_el_escaner_publica_el_gateway_de_cada_red_del_ultimo_ciclo(db, monkeypatch):
    from test_presencia_diaria import CASA, OTRO_ROUTER, ROUTER, TV, VECINO, _Tiempo, _red, _servicio
    tiempo = _Tiempo(monkeypatch)
    svc = _servicio(db)
    assert svc.current_gateways == {}, "antes del primer ciclo no se sabe nada"
    _red(monkeypatch, [ROUTER, TV])
    svc.scan_once()
    assert svc.current_gateways == {"192.168.100.0/24": ROUTER.mac.upper()}

    _red(monkeypatch, [OTRO_ROUTER, VECINO])         # mismo rango, otro router
    tiempo.avanzar(30)
    svc.scan_once()
    assert svc.current_gateways == {"192.168.100.0/24": OTRO_ROUTER.mac.upper()}

    _red(monkeypatch, [])                            # barrido ciego: no se afirma nada
    tiempo.avanzar(30)
    svc.scan_once()
    assert svc.current_gateways == {}


async def test_en_otra_red_con_el_mismo_rango_los_de_casa_no_salen_como_actuales(
        client, app, monkeypatch):
    import api.routers.devices as d
    from test_presencia_diaria import CASA, OTRO_ROUTER, ROUTER, TV, VECINO, _Tiempo, _red, _servicio
    tiempo = _Tiempo(monkeypatch)
    svc = _servicio(app.state.db)
    monkeypatch.setattr(app.state, "scanner", svc)
    monkeypatch.setattr(d, "_physical_subnets", lambda *a: [CASA])

    _red(monkeypatch, [ROUTER, TV])                  # en casa: la TV queda anotada
    svc.scan_once()
    tiempo.avanzar(30)
    svc.scan_once()
    _red(monkeypatch, [OTRO_ROUTER, VECINO])         # la PC en otra red, mismo rango
    tiempo.avanzar(30)
    svc.scan_once()

    equipos = {e["mac"]: e for e in (await client.get("/api/devices")).json()}
    assert equipos[TV.mac]["network_active"] is False
    assert equipos[TV.mac]["network_label"].startswith("Red anterior")
    assert equipos[VECINO.mac]["network_active"] is True, "el de la red de ahora si es actual"
    detalle = (await client.get(f"/api/devices/{equipos[TV.mac]['id']}")).json()
    assert detalle["network_active"] is False, "el detalle dice lo mismo que la lista"


# --------------------------------------------------------------------------- #
# Router sustituido en la misma red: no es "otra red fisica"
# --------------------------------------------------------------------------- #
def _casa_con_camaras(db, monkeypatch, fijos=3):
    """Casa conocida desde hace 20 dias: router, TV vigilada y camaras con MAC fija."""
    from datetime import timedelta
    from db.repositories import DeviceRepository
    from test_revision_datos import (MARCA, ROUTER, TV, _Avisos, _Tiempo, _ciclos, _equipo,
                                     _red, _servicio)
    camaras = [_equipo(f"3C:EF:8C:00:00:0{n}", f"192.168.100.{60 + n}") for n in range(1, fijos + 1)]
    tiempo = _Tiempo(monkeypatch)
    repo = DeviceRepository(db)
    for equipo in (ROUTER, TV, *camaras):
        repo.upsert_seen(equipo.mac, equipo.ip, None, None, None, False,
                         seen_at=MARCA - timedelta(days=20))
    repo.set_watched(repo.get_by_mac(TV.mac)["id"], True)
    avisos = _Avisos()
    svc = _servicio(db, notifier=avisos, down_grace=180, down_rearm=600)
    _red(monkeypatch, [ROUTER, TV, *camaras])
    svc.scan_once()
    _ciclos(svc, tiempo, 4)
    return svc, tiempo, avisos, camaras


ROUTER_NUEVO_MAC = "E8:48:B8:AA:BB:CC"


def test_un_router_sustituido_sigue_siendo_la_misma_red(db, monkeypatch):
    """El router se cambia (misma IP, otra MAC) y la TV vigilada esta apagada.
    Antes se trataba como otra red: 5 min de inventario, la baja de la TV como
    'red no observada' y ningun aviso. Con tres equipos fijos de casa contestando
    bajo el router nuevo es la misma red: baja real y aviso de vigilado caido."""
    from test_revision_datos import (INFERIDO_CIEGA, TV, _alertas, _eventos, _equipo, _red)
    svc, tiempo, avisos, camaras = _casa_con_camaras(db, monkeypatch)
    router_nuevo = _equipo(ROUTER_NUEVO_MAC, "192.168.100.1")
    _red(monkeypatch, [router_nuevo, *camaras])           # la TV no contesta
    for _ in range(14):                                   # TTL, gracia y de sobra
        tiempo.avanzar(30)
        svc.scan_once()

    tipo, _, detalle = _eventos(db, TV.mac)[-1]
    assert tipo == "disconnected" and detalle != INFERIDO_CIEGA, "baja real, en su red"
    assert len(_alertas(db, "device_down")) == 1
    assert [titulo for titulo, _ in avisos.enviadas].count("Equipo vigilado caido") == 1
    resumenes = [a for a in _alertas(db, "new_device") if a["device_id"] is None]
    assert resumenes == [], "no es una red nueva: no hay inventario"
    anotadas = set(svc.daily.gateways().values())
    assert anotadas == {ROUTER_NUEVO_MAC}, "todos pasan al router nuevo, tambien la TV apagada"


@pytest.mark.parametrize("fijos,aleatorios", [(2, 0), (0, 4)])
def test_sin_evidencia_suficiente_se_sigue_tratando_como_otra_red(db, monkeypatch,
                                                                  fijos, aleatorios):
    """Casos limite: solo dos equipos fijos de casa, o solo moviles con MAC privada
    (los que viajan con el usuario), no prueban que sea la misma red."""
    from datetime import timedelta
    from db.repositories import DeviceRepository
    from test_revision_datos import (INFERIDO_CIEGA, MARCA, TV, _alertas, _eventos, _equipo, _red)
    svc, tiempo, avisos, camaras = _casa_con_camaras(db, monkeypatch, fijos=fijos)
    moviles = [_equipo(f"DA:00:00:00:00:0{n}", f"192.168.100.{120 + n}", random_mac=True)
               for n in range(1, aleatorios + 1)]
    if moviles:
        # Los moviles tambien estaban anotados en casa.
        from test_revision_datos import ROUTER, _ciclos
        _red(monkeypatch, [ROUTER, TV, *camaras, *moviles])
        _ciclos(svc, tiempo, 2)
    router_nuevo = _equipo(ROUTER_NUEVO_MAC, "192.168.100.1")
    _red(monkeypatch, [router_nuevo, *camaras, *moviles])
    for _ in range(14):
        tiempo.avanzar(30)
        svc.scan_once()

    assert _eventos(db, TV.mac)[-1][2] == INFERIDO_CIEGA, "sin evidencia: otra red"
    assert _alertas(db, "device_down") == []
    assert avisos.enviadas == [] or all(t != "Equipo vigilado caido" for t, _ in avisos.enviadas)


# --------------------------------------------------------------------------- #
# Notas libres por equipo (esquema v6)
# --------------------------------------------------------------------------- #
def test_una_base_v5_existente_gana_la_columna_de_notas_sin_perder_nada(tmp_path):
    from db.database import BASE_SCHEMA_VERSION, Database
    from db.repositories import DeviceRepository
    ruta = str(tmp_path / "v5.db")
    vieja = Database(ruta)
    vieja.init()
    dev = DeviceRepository(vieja).upsert_seen("AA:00:00:00:00:31", "10.0.0.31", None, None,
                                              None, False).device_id
    with vieja.connect() as c:                 # una instalacion de la version anterior
        c.execute("ALTER TABLE devices DROP COLUMN notes")
        c.execute("PRAGMA user_version = 5")

    nueva = Database(ruta)
    nueva.init()
    nueva.init()                               # idempotente

    assert BASE_SCHEMA_VERSION == 9 and nueva.schema_version() == 9
    fila = DeviceRepository(nueva).get(dev)
    assert fila["notes"] == "" and fila["mac"] == "AA:00:00:00:00:31"


async def test_las_notas_se_guardan_se_ven_y_se_pueden_borrar(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:00:32", "10.0.0.32", None, None,
                                            None, False).device_id
    texto = "Debajo de la tele\nde Ana · S/N 1234"

    r = await client.patch(f"/api/devices/{dev}", json={"notes": f"  {texto}  "})
    assert r.status_code == 200 and r.json()["notes"] == texto, "se guardan sin espacios a los lados"
    lista = {d["id"]: d for d in (await client.get("/api/devices")).json()}
    assert lista[dev]["notes"] == texto
    assert (await client.get(f"/api/devices/{dev}")).json()["notes"] == texto

    # Editar el nombre sin mandar notas no las toca; mandar "" las borra.
    await client.patch(f"/api/devices/{dev}", json={"custom_name": "TV salón"})
    assert (await client.get(f"/api/devices/{dev}")).json()["notes"] == texto
    r = await client.patch(f"/api/devices/{dev}", json={"notes": ""})
    assert r.json()["notes"] == ""


async def test_unas_notas_demasiado_largas_se_rechazan(client, app):
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:00:33", "10.0.0.33", None, None,
                                            None, False).device_id
    r = await client.patch(f"/api/devices/{dev}", json={"notes": "x" * 2001})
    assert r.status_code == 422
    assert (await client.get(f"/api/devices/{dev}")).json()["notes"] == ""


async def test_las_notas_van_en_la_exportacion_y_no_en_la_auditoria(client, app, monkeypatch):
    import csv
    import io
    import api.routers.devices as d
    auditado = []
    monkeypatch.setattr(d, "audit", lambda accion, **campos: auditado.append((accion, campos)))
    dev = app.state.device_repo.upsert_seen("AA:00:00:00:00:34", "10.0.0.34", None, None,
                                            None, False).device_id
    await client.patch(f"/api/devices/{dev}", json={"notes": "Clave del wifi de invitados en la nevera"})

    filas = list(csv.DictReader(io.StringIO((await client.get("/api/export/devices.csv")).text)))
    assert next(f for f in filas if f["id"] == str(dev))["notes"] == "Clave del wifi de invitados en la nevera"
    accion, campos = auditado[-1]
    assert accion == "device_update" and campos["notes_len"] == 40
    assert "nevera" not in repr(campos), "el texto de las notas no va al registro de auditoria"


def test_el_panel_edita_muestra_y_busca_las_notas():
    from pathlib import Path
    raiz = Path(__file__).resolve().parents[1] / "dashboard"
    html = (raiz / "index.html").read_text(encoding="utf-8")
    from panel import APP_JS as js
    assert 'id="edit-notes"' in html and 'maxlength="2000"' in html
    assert "notes: $(\"#edit-notes\").value.trim()" in js, "el guardado envia las notas"
    assert "d.device_group, d.notes," in js, "la busqueda las incluye"
    assert "${esc(d.notes)}" in js, "se muestran escapadas"


def test_la_migracion_de_notas_es_idempotente_si_se_corto_a_medias(tmp_path):
    """Caso limite: la columna ya existe pero la version quedo en 5 (el proceso se
    corto entre las dos cosas). Antes el arranque fallaba con 'duplicate column'."""
    from db.database import Database
    ruta = str(tmp_path / "medias.db")
    db = Database(ruta)
    db.init()                                   # ya tiene la columna notes
    with db.connect() as c:
        c.execute("PRAGMA user_version = 5")
    otra = Database(ruta)
    otra.init()                                 # no debe lanzar
    assert otra.schema_version() == 9
