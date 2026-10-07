"""Frente de configuracion, lanzador e integracion del router (pruebas profundas).

1. Un alias del router con un emoji escapado en JavaScript como par de
   sustitutos UTF-16 ya no tumba la ronda de identificacion.
2. save_routed_interface reconoce lo mismo que configparser ("clave: valor",
   "[scan] ; comentario") y no escribe un config.ini que no se pueda cargar.
3. Con host IPv6 (::1) el lanzador y main.py componen URL con corchetes.
4. validate_router_url rechaza las IPv6 con un mensaje claro.

Nada sale a la red: los descubrimientos y sondeos se sustituyen, el cliente del
router no llega a crearse o tiene fetch_once sustituido, y config.ini es siempre
un archivo temporal.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

import agent.identity_service as identity
import api.config as cfgmod
import apppaths
import launcher
from agent.identity_service import IdentityService
from agent.router_integration import (
    RouterIdentityService,
    _decode_js_string,
    parse_huawei_user_devices,
    validate_router_url,
)
from api.config import Config, ConfigError
from db.repositories import DeviceProfileRepository, DeviceRepository, SettingsRepository

EMOJI_MOVIL = "\U0001f4f1"
REEMPLAZO = "\N{REPLACEMENT CHARACTER}"


def _js(codigo: str) -> str:
    """Escape de JavaScript tal como llega en el texto del router: barra, 'u'
    y cuatro cifras. Se compone por partes para que ningun editor ni
    herramienta lo convierta en el caracter antes de llegar al parser."""
    return "\\" + "u" + codigo


ALTO = _js("d83d")                  # primera mitad del emoji del movil
BAJO = _js("dcf1")                  # segunda mitad
PAR = ALTO + BAJO                   # el emoji completo, como lo escapa JavaScript


def _sin_sustitutos(texto: str) -> bool:
    """True si el texto se puede codificar en UTF-8 (lo que exige SQLite)."""
    try:
        texto.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


# --------------------------------------------------------------------------- #
# 1. Alias del router con pares de sustitutos
# --------------------------------------------------------------------------- #
def _huawei(*filas: tuple[str, str, str]) -> str:
    """GetUserDevInfoList con un USERDevice por (ip, mac, alias) y los 15 campos.

    El alias se escribe tal cual en el texto JavaScript, con sus barras.
    """
    partes = []
    for ip, mac, alias in filas:
        partes.append(
            f'new USERDevice("br0","{ip}","{mac}","SSID1","1","Online","DHCP",'
            f'"100","{alias}","1","0","Phone","{alias}","Smartphone","3600");'
        )
    return "function GetUserDevInfoList(){ " + " ".join(partes) + " }"


def test_el_par_de_sustitutos_escapado_se_lee_como_un_solo_emoji():
    payload = _huawei(("192.168.1.10", "aa:bb:cc:00:11:22", f"{PAR} Movil de Ana"))
    assert EMOJI_MOVIL not in payload, "el texto del router lleva el escape, no el emoji"
    fila = parse_huawei_user_devices(payload)[0]
    assert fila["user_alias"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert fila["hostname"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert _sin_sustitutos(fila["user_alias"])
    # Lo mismo que ya daba la rama JSON con el mismo texto.
    json_payload = ('[{"mac": "aa:bb:cc:00:11:22", "ip": "192.168.1.10", '
                    f'"hostname": "{PAR} Movil de Ana"}}]')
    assert parse_huawei_user_devices(json_payload)[0]["hostname"] == fila["hostname"]


def test_un_sustituto_suelto_se_cambia_por_el_caracter_de_reemplazo():
    """Caso limite: medio emoji (solo el sustituto alto, o solo el bajo)."""
    payload = _huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{ALTO} Movil"),
        ("192.168.1.11", "aa:bb:cc:00:11:23", f"Tablet {BAJO}"),
    )
    filas = parse_huawei_user_devices(payload)
    assert [f["user_alias"] for f in filas] == [f"{REEMPLAZO} Movil", f"Tablet {REEMPLAZO}"]
    # Rama JSON: json.loads junta los pares, pero deja un sustituto suelto.
    json_payload = f'[{{"mac": "aa:bb:cc:00:11:22", "hostname": "{ALTO} solo"}}]'
    assert parse_huawei_user_devices(json_payload)[0]["hostname"] == f"{REEMPLAZO} solo"


def test_la_lectura_de_respaldo_tambien_junta_los_sustitutos():
    """Una barra con 'x' y una sola cifra no es un escape valido en Python:
    ast.literal_eval falla y se usa la decodificacion propia, que tambien
    debe juntar el par."""
    roto = "\\" + "x4"
    assert _decode_js_string(f'"{PAR} Ana {roto}"') == f"{EMOJI_MOVIL} Ana x4"
    # Un escape del plano basico (la eñe) se sigue leyendo igual.
    assert _decode_js_string(f'"Ana {_js("00f1")}"') == "Ana \N{LATIN SMALL LETTER N WITH TILDE}"


def test_recortar_a_200_no_parte_el_emoji():
    alias = "a" * 199 + PAR
    fila = parse_huawei_user_devices(_huawei(("192.168.1.10", "aa:bb:cc:00:11:22", alias)))[0]
    assert fila["user_alias"] == "a" * 199 + EMOJI_MOVIL
    assert _sin_sustitutos(fila["user_alias"])


@pytest.fixture
def identificacion_sin_red(monkeypatch):
    """Ningun descubrimiento ni sondeo sale a la red."""
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(identity, "wsd_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [], {}, {})))


def _tres_equipos(db) -> list[int]:
    repo = DeviceRepository(db)
    return [
        repo.upsert_seen(mac, ip, None, None, None, False).device_id
        for mac, ip in (
            ("AA:BB:CC:00:11:22", "192.168.1.10"),
            ("AA:BB:CC:00:11:23", "192.168.1.11"),
            ("AA:BB:CC:00:11:24", "192.168.1.12"),
        )
    ]


def test_un_alias_con_emoji_no_impide_guardar_los_perfiles_de_todos(db, identificacion_sin_red):
    ids = _tres_equipos(db)
    clientes = parse_huawei_user_devices(_huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{PAR} Movil de Ana"),
        ("192.168.1.11", "aa:bb:cc:00:11:23", "Portatil-Oficina"),
    ))
    cache = {c["mac"]: c for c in clientes}
    resultado = IdentityService(db, router_clients_provider=lambda: cache).refresh()

    assert resultado["status"] == "ok", resultado
    assert resultado["scanned"] == 3
    perfiles = DeviceProfileRepository(db)
    assert all(perfiles.get(i) is not None for i in ids), "se guarda el perfil de TODOS"
    assert perfiles.get(ids[0])["detected_name"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert perfiles.get(ids[1])["detected_name"] == "Portatil-Oficina"


def test_un_alias_con_medio_emoji_tampoco_impide_guardar(db, identificacion_sin_red):
    """Caso limite: el sustituto suelto se guarda como U+FFFD, sin error."""
    ids = _tres_equipos(db)
    clientes = parse_huawei_user_devices(_huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{ALTO} Movil roto"),
    ))
    cache = {c["mac"]: c for c in clientes}
    resultado = IdentityService(db, router_clients_provider=lambda: cache).refresh()

    assert resultado["status"] == "ok", resultado
    perfiles = DeviceProfileRepository(db)
    assert all(perfiles.get(i) is not None for i in ids)
    assert _sin_sustitutos(perfiles.get(ids[0])["detected_name"] or "")


# --------------------------------------------------------------------------- #
# 2. save_routed_interface: misma lectura que configparser y comprobacion previa
# --------------------------------------------------------------------------- #
@pytest.fixture
def ini(tmp_path, monkeypatch):
    """config.ini temporal, rutas por defecto en tmp y sin variables LANMGR_*."""
    for clave in [k for k in os.environ if k.upper().startswith("LANMGR_")]:
        monkeypatch.delenv(clave, raising=False)
    carpeta = tmp_path / "app"
    carpeta.mkdir()
    monkeypatch.setattr(apppaths, "app_dir", lambda: carpeta)
    ruta = carpeta / "config.ini"
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", ruta)
    return ruta


def _sin_temporales(ruta) -> bool:
    return list(ruta.parent.glob("*.tmp")) == []


def test_clave_con_dos_puntos_se_sustituye_en_su_sitio(ini):
    """Caso A: 'routed_interface: 12' es valido para configparser; antes se
    añadia una segunda clave y el siguiente arranque fallaba."""
    ini.write_text("[scan]\nrouted_interface: 12\ninterval = 30\n", encoding="utf-8")
    assert Config.load().routed_interface == "12"

    Config.save_routed_interface("auto")

    texto = ini.read_text(encoding="utf-8")
    assert texto.count("routed_interface") == 1
    assert texto == "[scan]\nrouted_interface = auto\ninterval = 30\n"
    cfg = Config.load()
    assert (cfg.routed_interface, cfg.scan_interval) == ("auto", 30)


def test_cabecera_con_comentario_no_duplica_la_seccion(ini):
    """Caso B: '[scan] ; ajustes del escaner' es la seccion [scan] para
    configparser; antes se añadia otra cabecera [scan] al final."""
    ini.write_text("[scan] ; ajustes del escaner\ninterval = 30\nrouted_interface = 12\n",
                   encoding="utf-8")
    assert Config.load().routed_interface == "12"

    Config.save_routed_interface("auto")

    texto = ini.read_text(encoding="utf-8")
    assert texto.count("[scan]") == 1
    assert "[scan] ; ajustes del escaner" in texto, "el comentario de la cabecera se conserva"
    assert Config.load().routed_interface == "auto"


def test_cabecera_con_comentario_sin_la_clave_la_crea_dentro(ini):
    """Variante: la clave no existe y [scan] (con comentario) no es la ultima seccion."""
    ini.write_text("[scan] ; ajustes\ninterval = 30\n\n[server]\nport = 9000\n",
                   encoding="utf-8")
    Config.save_routed_interface("7")
    texto = ini.read_text(encoding="utf-8")
    assert texto.count("[scan]") == 1
    assert texto.index("routed_interface = 7") < texto.index("[server]")
    cfg = Config.load()
    assert (cfg.routed_interface, cfg.scan_interval, cfg.port) == ("7", 30, 9000)


def test_control_con_igual_y_cabecera_limpia_sigue_igual(ini):
    ini.write_text("[scan]\ninterval = 30\nrouted_interface = 12\n", encoding="utf-8")
    Config.save_routed_interface("auto")
    assert ini.read_text(encoding="utf-8") == "[scan]\ninterval = 30\nrouted_interface = auto\n"


def test_si_el_resultado_no_carga_no_se_escribe_nada(ini):
    """Caso limite: config.ini ya tiene una clave repetida (editado a mano con
    la app abierta). Antes se reescribia igual; ahora ConfigError y el archivo
    queda byte a byte como estaba."""
    original = "[server]\nport = 9000\nport = 9001\n[scan]\nrouted_interface = 12\n".encode("utf-8")
    ini.write_bytes(original)

    with pytest.raises(ConfigError) as exc:
        Config.save_routed_interface("auto")

    mensaje = str(exc.value)
    assert "No se guardo la interfaz" in mensaje
    assert "'port' esta repetida" in mensaje, "dice que linea corregir"
    assert ini.read_bytes() == original
    assert _sin_temporales(ini)


def test_si_el_resultado_no_deja_la_interfaz_en_scan_no_se_escribe(ini):
    """Caso limite: '  [scan]' con sangria es, para configparser, continuacion
    del valor anterior; la clave escrita caeria en [server] y no se leeria."""
    original = "[server]\nhost = 1\n  [scan]\nrouted_interface = 12\n"
    ini.write_text(original, encoding="utf-8")

    with pytest.raises(ConfigError) as exc:
        Config.save_routed_interface("auto")

    assert "routed_interface = auto" in str(exc.value)
    assert ini.read_text(encoding="utf-8") == original
    assert _sin_temporales(ini)


def test_un_valor_con_comentario_no_se_escribe(ini):
    """load() rechaza 'routed_interface = 12 ; nota'; guardarlo dejaria la app
    sin arrancar."""
    ini.write_text("[scan]\nrouted_interface = auto\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        Config.save_routed_interface("12 ; nota")
    assert ini.read_text(encoding="utf-8") == "[scan]\nrouted_interface = auto\n"


async def test_la_ruta_responde_400_si_config_ini_no_se_puede_actualizar(app, client, ini):
    """PUT /api/network/routed-interface explica el fallo en vez de dejar un
    config.ini que impide el siguiente arranque. La preferencia del servicio se
    sustituye para no tocar las rutas de Windows."""
    original = b"[scan]\nrouted_interface = 12\nrouted_interface = 13\n"
    ini.write_bytes(original)
    app.state.routed_presence.set_interface_preference = lambda value: {
        "interface_preference": "auto", "installed_count": 0,
    }
    r = await client.put("/api/network/routed-interface", json={"interface": "auto"})
    assert r.status_code == 400
    assert "No se guardo la interfaz" in r.json()["detail"]
    assert ini.read_bytes() == original


# --------------------------------------------------------------------------- #
# 3. URL con host IPv6 en el lanzador y en main.py
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("host, esperado", [
    ("::1", "http://[::1]:18765/"),
    ("fe80::1%12", "http://[fe80::1%12]:18765/"),
    ("fd00::15", "http://[fd00::15]:18765/"),
    ("192.168.0.15", "http://192.168.0.15:18765/"),
    ("mi-pc.local", "http://mi-pc.local:18765/"),
    ("0.0.0.0", "http://localhost:18765/"),
    ("::", "http://localhost:18765/"),
])
def test_dashboard_url_pone_corchetes_solo_a_ipv6(host, esperado):
    url = launcher.dashboard_url(SimpleNamespace(host=host, port=18765))
    assert url == esperado
    # urlsplit sabe sacar el puerto: antes, con '::1', lanzaba ValueError.
    assert urllib.parse.urlsplit(url).port == 18765


def test_el_sondeo_del_lanzador_usa_corchetes_y_el_socket_no():
    cfg = SimpleNamespace(host="::1", port=18765)
    assert launcher._probe_host(cfg) == "[::1]"
    # loopback_port_in_use quita los corchetes para socket.create_connection.
    assert launcher._probe_host(cfg).strip("[]") == "::1"
    assert launcher._probe_host(SimpleNamespace(host="::", port=1)) == "[::1]"
    assert launcher._probe_host(SimpleNamespace(host="192.168.0.15", port=1)) == "192.168.0.15"


def test_url_host_no_duplica_corchetes():
    assert cfgmod.url_host("[::1]") == "[::1]"
    assert cfgmod.url_host(" ::1 ") == "[::1]"
    assert cfgmod.url_host("127.0.0.1") == "127.0.0.1"


@pytest.mark.parametrize("host, mostrado", [
    ("::1", "http://[::1]:9000/"),
    ("127.0.0.1", "http://127.0.0.1:9000/"),
])
def test_main_muestra_la_url_con_corchetes(ini, tmp_path, monkeypatch, capsys, host, mostrado):
    import uvicorn
    import main as main_module

    llamadas: list[dict] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: llamadas.append({"app": app, **kw}))
    monkeypatch.setattr(main_module, "_install_console_close_handler", lambda: None)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    ini.write_text(
        "[server]\n"
        f"host = {host}\nport = 9000\n"
        f"db_path = {(tmp_path / 'datos' / 'lan.db').as_posix()}\n"
        f"log_dir = {(tmp_path / 'registros').as_posix()}\n"
        "[scan]\nauto_scan = false\n",
        encoding="utf-8",
    )
    try:
        assert main_module.main() == 0
        salida = capsys.readouterr().out
        assert f"Dashboard:  {mostrado}" in salida
        assert f"API:        {mostrado}api/status" in salida
        # Uvicorn sigue recibiendo la direccion sin corchetes.
        assert llamadas[0]["host"] == host
    finally:
        for llamada in llamadas:
            llamada["app"].state.db.close()


# --------------------------------------------------------------------------- #
# 4. validate_router_url y las IPv6
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("url", [
    "http://[fd00::1]",
    "http://[fd00::1]:80/",
    "https://[::1]",
    "http://[fe80::1%25eth0]",
    "http://fd00::1",            # sin corchetes: urlparse leia el host "fd00"
    "http://admin@fd00::1",
])
def test_una_ipv6_se_rechaza_con_un_mensaje_claro(url):
    with pytest.raises(ValueError, match="solo admite IPv4"):
        validate_router_url(url)


def test_la_ipv4_sigue_valiendo_y_es_idempotente():
    for url in ("http://192.168.100.1/", "https://10.0.0.1:443", "http://172.16.0.1:80"):
        normalizada = validate_router_url(url)
        assert validate_router_url(normalizada) == normalizada
    # Caso limite: un dominio sigue con su propio mensaje, no con el de IPv6.
    with pytest.raises(ValueError, match="no un dominio"):
        validate_router_url("http://router.lan/")
    # Corchete sin cerrar: mensaje propio en vez del "Invalid IPv6 URL" de urlparse.
    with pytest.raises(ValueError, match="URL HTTP/HTTPS"):
        validate_router_url("http://[fd00::1")


def test_configurar_una_ipv6_no_la_guarda(db):
    """Sin gateway detectado se guardaba 'http://fd00::1' y el panel la daba
    por configurada."""
    settings = SettingsRepository(db)
    servicio = RouterIdentityService(db, settings, gateway_provider=None)
    with pytest.raises(ValueError, match="solo admite IPv4"):
        servicio.configure("http://[fd00::1]", "admin")
    assert settings.get("router_identity_url", "") == ""
    assert servicio.status["configured"] is False


def test_una_ipv6_guardada_antes_falla_al_sincronizar_con_el_mensaje_correcto(db, monkeypatch):
    """La URL rota ya guardada ('http://fd00::1') decia 'no un dominio'."""
    def no_debe_conectar(self):
        raise AssertionError("no debe intentar hablar con el router")

    monkeypatch.setattr(
        "agent.router_integration.HuaweiEG8145V5Client.fetch_once", no_debe_conectar,
    )
    settings = SettingsRepository(db)
    settings.set("router_identity_url", "http://fd00::1")
    settings.set("router_identity_username", "admin")
    servicio = RouterIdentityService(db, settings, gateway_provider=None)
    with pytest.raises(ValueError, match="solo admite IPv4"):
        servicio.sync(password="x")
    assert "solo admite IPv4" in servicio.status["last_error"]


async def test_la_ruta_de_configuracion_rechaza_la_ipv6_con_400(client):
    r = await client.put("/api/network/router/integration",
                         json={"base_url": "http://[fd00::1]", "username": "admin"})
    assert r.status_code == 400
    assert "solo admite IPv4" in r.json()["detail"]
