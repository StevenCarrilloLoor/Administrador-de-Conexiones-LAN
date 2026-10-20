"""Revision integral, frente de configuracion y documentacion (EM1, EM3, EM8).

EM1: un booleano mal escrito no puede apagar la autenticacion en silencio.
EM3: un config.ini corriente en Windows (BOM, mayusculas, rutas relativas) se lee
     o se rechaza con un mensaje claro, nunca con una traza.
EM8: la tabla de API del README se cruza con las rutas reales de la aplicacion.

Todo usa ficheros temporales: ninguna prueba lee el config.ini de la raiz ni
crea nada fuera de `tmp_path`.
"""
from __future__ import annotations

import codecs
import dataclasses
import io
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

import apppaths
import api.config as cfgmod
from api.config import Config

RAIZ = Path(__file__).resolve().parents[1]
BOM = codecs.BOM_UTF8


@pytest.fixture
def carpeta_app(tmp_path, monkeypatch):
    """Carpeta de la aplicacion simulada: ahi caen las rutas por defecto y las
    relativas, como junto al .exe."""
    carpeta = tmp_path / "app"
    carpeta.mkdir()
    monkeypatch.setattr(apppaths, "app_dir", lambda: carpeta)
    return carpeta


@pytest.fixture
def ini(carpeta_app, monkeypatch):
    """config.ini temporal y entorno sin ninguna variable LANMGR_* heredada."""
    for clave in [k for k in os.environ if k.upper().startswith("LANMGR_")]:
        monkeypatch.delenv(clave, raising=False)
    ruta = carpeta_app / "config.ini"
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", ruta)
    return ruta


def _escribe(ruta, texto: str) -> None:
    ruta.write_text(texto, encoding="utf-8")


def _abre_y_cierra(db_path: str) -> None:
    """Abre la base de verdad: es lo que fallaba con "unable to open database file"."""
    from db.database import Database
    base = Database(db_path)
    base.init()
    base.close()


# --------------------------------------------------------------------------- #
# EM1 - booleanos estrictos: lo que no se reconoce es un error, nunca False
# --------------------------------------------------------------------------- #
VERDADEROS = ["true", "True", "TRUE  ", "1", "yes", "on", "si", "SI", "sí", "Sí", "SÍ"]
FALSOS = ["false", "False", "FALSE", "0", "no", "NO", "off"]
NO_RECONOCIDOS = [
    "",                    # clave presente pero vacia
    "verdadero",
    "activado",
    "y",
    "2",
    '"true"',
    "true ; no tocar",     # configparser no quita comentarios en linea
    "true # no tocar",
    "sí, claro",
]


@pytest.mark.parametrize("valor", VERDADEROS)
def test_auth_required_reconoce_los_verdaderos_incluido_si_con_tilde(ini, valor):
    """`sí` es la grafia correcta en español; antes solo valia `si` y la tilde
    dejaba el panel sin contraseña."""
    _escribe(ini, f"[server]\nhost = 0.0.0.0\nauth_required = {valor}\n")
    cfg = Config.load()
    assert cfg.auth_required is True
    assert cfg.exposed_on_lan is True


@pytest.mark.parametrize("valor", FALSOS)
def test_auth_required_solo_se_apaga_con_un_falso_explicito(ini, valor):
    _escribe(ini, f"[server]\nauth_required = {valor}\n")
    assert Config.load().auth_required is False


@pytest.mark.parametrize("valor", NO_RECONOCIDOS)
def test_auth_required_no_reconocido_aborta_en_vez_de_fallar_abierto(ini, valor):
    """El caso que importa: expuesto en la LAN y con un valor que antes se leia
    como False. Ahora no se llega a arrancar."""
    _escribe(ini, f"[server]\nhost = 0.0.0.0\nauth_required = {valor}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "server.auth_required" in mensaje
    assert "true o false" in mensaje
    assert "config.ini" in mensaje, "debe decir donde corregirlo"


def test_el_error_explica_el_comentario_en_linea(ini):
    _escribe(ini, "[server]\nauth_required = true ; no tocar\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "propia linea" in str(exc.value)
    # Sin signo de comentario no se da una pista que no viene al caso.
    _escribe(ini, "[server]\nauth_required = verdadero\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "propia linea" not in str(exc.value)


def test_variable_de_entorno_vacia_no_apaga_la_autenticacion(ini, monkeypatch):
    """LANMGR_AUTH_REQUIRED vacia (posible desde bash o un servicio) ganaba al
    `true` del archivo y se leia como False."""
    _escribe(ini, "[server]\nhost = 0.0.0.0\nauth_required = true\n")
    monkeypatch.setenv("LANMGR_AUTH_REQUIRED", "")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "LANMGR_AUTH_REQUIRED" in mensaje, "el valor malo no esta en config.ini"
    assert "en config.ini" not in mensaje


def test_variable_de_entorno_valida_sigue_teniendo_prioridad(ini, monkeypatch):
    _escribe(ini, "[server]\nauth_required = false\n[scan]\nauto_scan = false\n")
    monkeypatch.setenv("LANMGR_AUTH_REQUIRED", "sí")
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "on")
    cfg = Config.load()
    assert cfg.auth_required is True
    assert cfg.auto_scan is True


@pytest.mark.parametrize("valor,esperado", [("true", True), ("sí", True), ("no", False), ("0", False)])
def test_auto_scan_usa_el_mismo_analisis(ini, valor, esperado):
    _escribe(ini, f"[scan]\nauto_scan = {valor}\n")
    assert Config.load().auto_scan is esperado


@pytest.mark.parametrize("valor", ["true ; x", "", "activado"])
def test_auto_scan_no_reconocido_tambien_aborta(ini, valor):
    """`auto_scan = true ; x` apagaba el escaneo sin ningun aviso."""
    _escribe(ini, f"[scan]\nauto_scan = {valor}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "scan.auto_scan" in str(exc.value)


def test_sin_archivo_ni_entorno_la_autenticacion_queda_activa(ini):
    assert not ini.exists()
    cfg = Config.load()
    assert cfg.auth_required is True
    assert cfg.auto_scan is True
    assert cfg.host == "127.0.0.1"


def test_todo_booleano_de_la_configuracion_pasa_por_el_analisis_estricto():
    """Guardia: quien añada un booleano nuevo a Config debe leerlo con _as_bool
    y cubrirlo aqui; un `in (...)` suelto volveria a fallar abierto."""
    booleanos = {f.name for f in dataclasses.fields(Config) if f.type in (bool, "bool")}
    assert booleanos == {"auto_scan", "auth_required", "passive_dhcp"}


@pytest.mark.parametrize("valor,esperado", [("true", True), ("sí", True), ("no", False)])
def test_passive_dhcp_usa_el_mismo_analisis(ini, valor, esperado):
    _escribe(ini, f"[scan]\npassive_dhcp = {valor}\n")
    assert Config.load().passive_dhcp is esperado


@pytest.mark.parametrize("valor", ["true ; x", "", "activado"])
def test_passive_dhcp_no_reconocido_aborta(ini, valor):
    _escribe(ini, f"[scan]\npassive_dhcp = {valor}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "scan.passive_dhcp" in str(exc.value)


def test_passive_dhcp_nace_apagada(ini):
    assert not ini.exists()
    assert Config.load().passive_dhcp is False


# --------------------------------------------------------------------------- #
# EM1 - comentario en linea en las claves de texto
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("valor", ["0.0.0.0", "127.0.0.1", "::", "192.168.0.15",
                                    "localhost", "mi-pc.local", "fe80::1%12"])
def test_host_valido_se_acepta_tal_cual(ini, valor):
    _escribe(ini, f"[server]\nhost = {valor}\n")
    assert Config.load().host == valor


@pytest.mark.parametrize("valor", ["0.0.0.0 ; toda la LAN", "0.0.0.0 # LAN",
                                    '"0.0.0.0"', "0.0.0.0, 127.0.0.1"])
def test_host_con_comentario_o_comillas_da_un_error_claro(ini, valor):
    _escribe(ini, f"[server]\nhost = {valor}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "server.host" in str(exc.value)


def test_host_vacio_se_queda_en_solo_esta_pc(ini, monkeypatch):
    """Vacio nunca significa "toda la red": cae al valor mas prudente."""
    _escribe(ini, "[server]\nhost =\n")
    assert Config.load().host == "127.0.0.1"
    _escribe(ini, "[server]\nhost = 0.0.0.0\n")
    monkeypatch.setenv("LANMGR_HOST", "")
    assert Config.load().exposed_on_lan is False


def test_entero_con_comentario_en_linea_explica_el_motivo(ini):
    _escribe(ini, "[scan]\ninterval = 30 ; segundos\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "scan.interval" in mensaje
    assert "propia linea" in mensaje


def test_linea_sangrada_se_explica_como_continuacion(ini):
    """configparser pega una linea que empieza con espacios al valor anterior:
    `port` pasaria a valer "18765\\nauth_required = false"."""
    _escribe(ini, "[server]\nport = 18765\n  auth_required = false\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "server.port" in mensaje
    assert "continuacion" in mensaje


# --------------------------------------------------------------------------- #
# EM3 - el archivo: BOM, codificacion, repeticiones y mayusculas
# --------------------------------------------------------------------------- #
def test_config_con_bom_se_lee_igual_que_sin_el(ini):
    """El Bloc de notas antiguo y PowerShell 5.1 guardan UTF-8 con BOM. Antes:
    configparser.MissingSectionHeaderError, que ni siquiera es ValueError."""
    cuerpo = (b"[server]\r\nhost = 0.0.0.0\r\nport = 9000\r\nauth_required = true\r\n"
              b"[scan]\r\ninterval = 45\r\n")
    ini.write_bytes(cuerpo)
    sin_bom = Config.load()
    ini.write_bytes(BOM + cuerpo)
    con_bom = Config.load()
    assert con_bom == sin_bom
    assert (con_bom.host, con_bom.port, con_bom.scan_interval) == ("0.0.0.0", 9000, 45)


def test_la_plantilla_carga_con_y_sin_bom_y_equivale_a_los_valores_por_defecto(ini):
    plantilla = (RAIZ / "config.example.ini").read_bytes()
    por_defecto = Config.load()          # sin archivo
    ini.write_bytes(plantilla)
    assert Config.load() == por_defecto
    ini.write_bytes(BOM + plantilla)
    assert Config.load() == por_defecto


def test_guardar_la_interfaz_en_un_archivo_con_bom_no_duplica_la_seccion(ini):
    """Con BOM la primera cabecera no se reconocia y se añadia otro [scan]; el
    siguiente arranque fallaba por seccion repetida."""
    ini.write_bytes(BOM + b"[scan]\r\nrouted_interface = auto\r\ninterval = 45\r\n")
    Config.save_routed_interface("29")
    datos = ini.read_bytes()
    assert datos.startswith(BOM), "se conserva el BOM que traia el archivo"
    texto = datos.decode("utf-8-sig")
    assert texto.lower().count("[scan]") == 1
    assert texto.count("routed_interface") == 1
    cfg = Config.load()
    assert cfg.routed_interface == "29"
    assert cfg.scan_interval == 45


def test_guardar_la_interfaz_no_añade_bom_si_no_lo_habia(ini):
    _escribe(ini, "[scan]\nrouted_interface = auto\n")
    Config.save_routed_interface("7")
    assert not ini.read_bytes().startswith(BOM)
    assert Config.load().routed_interface == "7"


@pytest.mark.parametrize("datos", [
    "; configuración\r\n[server]\r\nhost = 127.0.0.1\r\n".encode("cp1252"),
    "[server]\r\nhost = 127.0.0.1\r\n".encode("utf-16"),
    "[server]\r\nhost = 127.0.0.1\r\n".encode("utf-16-le"),     # sin BOM: bytes nulos
], ids=["ansi-con-tilde", "utf-16", "utf-16-sin-bom"])
def test_archivo_que_no_es_utf8_lo_dice_con_claridad(ini, datos):
    ini.write_bytes(datos)
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "UTF-8" in mensaje and "config.ini" in mensaje
    assert "codec" not in mensaje, "no vale el texto crudo de UnicodeDecodeError"


def test_clave_repetida_es_un_error_claro_con_su_linea(ini):
    _escribe(ini, "[scan]\ninterval = 30\ninterval = 60\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "'interval'" in mensaje and "repetida" in mensaje
    assert "[scan]" in mensaje and "linea 3" in mensaje


def test_seccion_repetida_es_un_error_claro(ini):
    _escribe(ini, "[scan]\ninterval = 30\n[scan]\nonline_ttl = 60\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "mas de una vez" in str(exc.value)
    assert "linea 3" in str(exc.value)


def test_seccion_repetida_con_otra_capitalizacion_tambien_se_detecta(ini):
    """[scan] y [Scan] son la misma seccion: no se elige una a escondidas."""
    _escribe(ini, "[scan]\ninterval = 30\n[Scan]\nonline_ttl = 60\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "mas de una vez" in str(exc.value)
    assert "[Scan]" in str(exc.value)


def test_linea_antes_de_la_primera_seccion_dice_cual_es(ini):
    _escribe(ini, "host = 0.0.0.0\n[server]\nport = 9000\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "linea 1" in mensaje and "host = 0.0.0.0" in mensaje
    assert "antes de la primera seccion" in mensaje


def test_linea_que_no_es_clave_igual_valor_dice_cual_es(ini):
    _escribe(ini, "[server]\nesto no es nada\nport = 9000\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    mensaje = str(exc.value)
    assert "linea 2" in mensaje and "esto no es nada" in mensaje


def test_secciones_con_mayuscula_se_leen(ini):
    """[Server] y [Scan] se ignoraban sin aviso: valian los valores por defecto."""
    _escribe(ini, "[Server]\nhost = 0.0.0.0\nport = 9000\n[SCAN]\ninterval = 120\n")
    cfg = Config.load()
    assert (cfg.host, cfg.port, cfg.scan_interval) == ("0.0.0.0", 9000, 120)


def test_la_interfaz_guardada_bajo_una_seccion_con_mayuscula_se_vuelve_a_leer(ini):
    """save_routed_interface ya escribia bajo [Scan], pero load() no leia esa
    seccion: el ajuste del panel se perdia al reiniciar."""
    _escribe(ini, "[Server]\nport = 9000\n\n[Scan]\ninterval = 120\n")
    Config.save_routed_interface("29")
    texto = ini.read_text(encoding="utf-8")
    assert texto.lower().count("[scan]") == 1
    cfg = Config.load()
    assert cfg.routed_interface == "29"
    assert (cfg.port, cfg.scan_interval) == (9000, 120)


def test_la_seccion_default_de_configparser_sigue_valiendo(ini):
    _escribe(ini, "[DEFAULT]\nport = 9100\n")
    assert Config.load().port == 9100


# --------------------------------------------------------------------------- #
# EM3 - db_path y log_dir: relativos, carpeta inexistente, %VARIABLES%
# --------------------------------------------------------------------------- #
def test_db_path_relativo_cuelga_de_la_carpeta_de_la_app_y_no_del_cwd(
        ini, carpeta_app, tmp_path, monkeypatch):
    """`db_path = data/lanmanager.db` es el ejemplo de la plantilla. Lanzado
    con otro directorio de trabajo (tarea programada, acceso directo) SQLite no
    podia abrir el archivo."""
    _escribe(ini, "[server]\ndb_path = data/lanmanager.db\nlog_dir = logs\n")
    otro = tmp_path / "otro_cwd"
    otro.mkdir()
    monkeypatch.chdir(otro)
    cfg = Config.load()
    assert Path(cfg.db_path) == carpeta_app / "data" / "lanmanager.db"
    assert Path(cfg.log_dir) == carpeta_app / "logs"
    assert list(otro.iterdir()) == [], "nada debe caer en el directorio de trabajo"
    _abre_y_cierra(cfg.db_path)
    assert Path(cfg.db_path).is_file()


def test_db_path_absoluto_en_carpeta_inexistente_crea_la_carpeta(ini, tmp_path):
    destino = tmp_path / "no_existe" / "sub" / "lan.db"
    _escribe(ini, f"[server]\ndb_path = {destino.as_posix()}\n")
    cfg = Config.load()
    assert cfg.db_path == destino.as_posix(), "una ruta absoluta se respeta tal cual"
    assert destino.parent.is_dir()
    _abre_y_cierra(cfg.db_path)
    assert destino.is_file()


def test_db_path_por_variable_de_entorno_tambien_se_resuelve(ini, carpeta_app, monkeypatch):
    monkeypatch.setenv("LANMGR_DB_PATH", "otra/base.db")
    monkeypatch.setenv("LANMGR_LOG_DIR", "otros_registros")
    cfg = Config.load()
    assert Path(cfg.db_path) == carpeta_app / "otra" / "base.db"
    assert Path(cfg.log_dir) == carpeta_app / "otros_registros"
    assert (carpeta_app / "otra").is_dir()


def test_variable_de_windows_en_la_ruta_se_sustituye(ini, tmp_path, monkeypatch):
    """`%APPDATA%\\AdministradorLAN\\lan.db` es lo que escribiria cualquiera en
    Windows; sin sustituir, la base acababa en una carpeta llamada %APPDATA%."""
    perfil = tmp_path / "perfil"
    monkeypatch.setenv("ACL_PRUEBA_PERFIL", str(perfil))
    _escribe(ini, "[server]\ndb_path = %ACL_PRUEBA_PERFIL%/AdministradorLAN/lan.db\n"
                  "log_dir = %ACL_PRUEBA_PERFIL%/registros\n")
    cfg = Config.load()
    assert Path(cfg.db_path) == perfil / "AdministradorLAN" / "lan.db"
    assert Path(cfg.log_dir) == perfil / "registros"
    assert (perfil / "AdministradorLAN").is_dir()


def test_un_porcentaje_que_no_es_una_variable_queda_literal(ini, carpeta_app, tmp_path, monkeypatch):
    destino = tmp_path / "100%datos" / "50%" / "lan.db"
    _escribe(ini, f"[server]\ndb_path = {destino.as_posix()}\n")
    assert Path(Config.load().db_path) == destino
    assert destino.parent.is_dir()
    # Una variable que no existe no se toca (y, al ser relativa, cuelga de la app).
    monkeypatch.delenv("ACL_NO_EXISTE", raising=False)
    _escribe(ini, "[server]\ndb_path = %ACL_NO_EXISTE%/lan.db\n")
    assert Path(Config.load().db_path) == carpeta_app / "%ACL_NO_EXISTE%" / "lan.db"


def test_db_path_y_log_dir_vacios_usan_la_ruta_por_defecto(ini, carpeta_app, monkeypatch):
    """Vacio significa "la ruta por defecto" (lo mismo que ya entendia Database
    con una ruta vacia), no una ruta relativa que apunte a la carpeta de la app."""
    _escribe(ini, "[server]\ndb_path =\nlog_dir =\n")
    cfg = Config.load()
    assert Path(cfg.db_path) == carpeta_app / "data" / "lanmanager.db"
    assert Path(cfg.log_dir) == carpeta_app / "logs"
    monkeypatch.setenv("LANMGR_DB_PATH", "")
    assert Path(Config.load().db_path) == carpeta_app / "data" / "lanmanager.db"


def test_con_rutas_propias_no_se_crean_las_carpetas_por_defecto(ini, carpeta_app, tmp_path):
    _escribe(ini, f"[server]\ndb_path = {(tmp_path / 'mia' / 'lan.db').as_posix()}\n"
                  f"log_dir = {(tmp_path / 'registros').as_posix()}\n")
    Config.load()
    assert not (carpeta_app / "data").exists()
    assert not (carpeta_app / "logs").exists()


def _sin_permiso():
    raise PermissionError(13, "Acceso denegado")


def test_carpeta_de_la_app_sin_escritura_es_un_error_de_configuracion(ini, monkeypatch):
    """apppaths crea data\\ y logs\\ junto a la app; si no puede, el OSError
    salia de Config.load como traza (no es ValueError)."""
    monkeypatch.setattr(apppaths, "db_path", _sin_permiso)
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "server.db_path" in str(exc.value)
    assert "Acceso denegado" in str(exc.value)


def test_con_rutas_propias_no_hace_falta_poder_escribir_junto_a_la_app(ini, tmp_path, monkeypatch):
    monkeypatch.setattr(apppaths, "db_path", _sin_permiso)
    monkeypatch.setattr(apppaths, "log_dir", _sin_permiso)
    _escribe(ini, f"[server]\ndb_path = {(tmp_path / 'mia' / 'lan.db').as_posix()}\n"
                  f"log_dir = {(tmp_path / 'registros').as_posix()}\n")
    cfg = Config.load()
    assert Path(cfg.db_path) == tmp_path / "mia" / "lan.db"
    assert Path(cfg.log_dir) == tmp_path / "registros"


def test_db_path_que_es_una_carpeta_se_rechaza(ini, tmp_path):
    carpeta = tmp_path / "soy_una_carpeta"
    carpeta.mkdir()
    _escribe(ini, f"[server]\ndb_path = {carpeta.as_posix()}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "server.db_path" in str(exc.value)
    assert "no una carpeta" in str(exc.value)


def test_carpeta_de_la_base_imposible_de_crear_es_un_error_de_configuracion(ini, tmp_path):
    estorbo = tmp_path / "estorbo"
    estorbo.write_text("soy un archivo", encoding="utf-8")
    _escribe(ini, f"[server]\ndb_path = {(estorbo / 'sub' / 'lan.db').as_posix()}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "server.db_path" in str(exc.value)
    assert "no se pudo crear la carpeta" in str(exc.value)


# --------------------------------------------------------------------------- #
# EM3 - routed_subnets se valida al cargar, no con la app a medio montar
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("valor", [
    "10.1.1.0/24",                              # falta @gateway
    "10.1.1.0/24@",
    "abc",
    "8.8.8.0/24@192.168.0.1",                   # red publica
    "10.0.0.0/8@192.168.0.1",                   # demasiado grande
    "10.1.1.0/24@192.168.0.100 ; mi red",       # comentario en linea
    "10.1.1.0/24@192.168.0.100 # mi red",
])
def test_routed_subnets_mal_escrito_se_rechaza_al_cargar(ini, valor):
    _escribe(ini, f"[scan]\nrouted_subnets = {valor}\n")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "scan.routed_subnets" in str(exc.value)
    assert "config.ini" in str(exc.value)


@pytest.mark.parametrize("valor", [
    "",
    "10.1.1.0/24@192.168.0.100",
    "10.1.1.0/24@192.168.0.100, 10.2.0.0/24@192.168.0.101",
    "10.1.1.0/24@192.168.0.100;10.2.0.0/24@192.168.0.101",   # ';' tambien separa
])
def test_routed_subnets_valido_se_conserva_tal_cual(ini, valor):
    from agent.routed_presence import parse_routed_subnets
    _escribe(ini, f"[scan]\nrouted_subnets = {valor}\n")
    cfg = Config.load()
    assert cfg.routed_subnets == valor
    parse_routed_subnets(cfg.routed_subnets)    # lo mismo que hara create_app


def test_routed_subnets_invalido_por_entorno_nombra_la_variable(ini, monkeypatch):
    monkeypatch.setenv("LANMGR_ROUTED_SUBNETS", "10.1.1.0/24")
    with pytest.raises(ValueError) as exc:
        Config.load()
    assert "LANMGR_ROUTED_SUBNETS" in str(exc.value)


# --------------------------------------------------------------------------- #
# EM3 - main.py: ningun fallo de arranque previsible sale como traza
# --------------------------------------------------------------------------- #
@pytest.fixture
def arranque(ini, monkeypatch):
    """main.main() sin servidor: uvicorn.run se sustituye y solo anota la llamada."""
    import uvicorn
    import main as main_module

    llamadas: list[dict] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: llamadas.append({"app": app, **kw}))
    monkeypatch.setattr(main_module, "_install_console_close_handler", lambda: None)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    return main_module, llamadas


def _ini_de_prueba(tmp_path, extra: str = "") -> str:
    return ("[server]\n"
            f"db_path = {(tmp_path / 'datos' / 'lan.db').as_posix()}\n"
            f"log_dir = {(tmp_path / 'registros').as_posix()}\n"
            f"{extra}"
            "[scan]\nauto_scan = false\n")


def test_main_arranca_con_un_config_valido_guardado_con_bom(ini, arranque, tmp_path, capsys):
    main_module, llamadas = arranque
    ini.write_bytes(BOM + _ini_de_prueba(tmp_path, "port = 9000\n").encode("utf-8"))
    try:
        assert main_module.main() == 0
        assert len(llamadas) == 1
        assert (llamadas[0]["host"], llamadas[0]["port"]) == ("127.0.0.1", 9000)
        assert "ERROR" not in capsys.readouterr().out
    finally:
        for llamada in llamadas:
            llamada["app"].state.db.close()


def test_main_explica_un_booleano_invalido_sin_traza_ni_servidor(ini, arranque, capsys):
    main_module, llamadas = arranque
    _escribe(ini, "[server]\nhost = 0.0.0.0\nauth_required = sí, claro\n")
    assert main_module.main() == 2
    salida = capsys.readouterr().out
    assert "ERROR de configuracion" in salida
    assert "server.auth_required" in salida
    assert "Traceback" not in salida
    assert "Dashboard:" not in salida, "no se anuncia un servidor que no arranca"
    assert llamadas == []


def test_main_explica_una_red_enrutada_invalida_antes_de_montar_nada(ini, arranque, capsys):
    """Antes pasaba Config.load y reventaba en create_app, fuera del try."""
    main_module, llamadas = arranque
    _escribe(ini, "[scan]\nrouted_subnets = 10.1.1.0/24\n")
    assert main_module.main() == 2
    salida = capsys.readouterr().out
    assert "ERROR de configuracion" in salida and "scan.routed_subnets" in salida
    assert "Dashboard:" not in salida
    assert llamadas == []


def test_main_no_muestra_una_traza_si_la_base_no_se_puede_abrir(ini, arranque, tmp_path, capsys):
    """Caso real: db_path apunta a un archivo que no es una base SQLite."""
    main_module, llamadas = arranque
    _escribe(ini, _ini_de_prueba(tmp_path))
    falsa = tmp_path / "datos" / "lan.db"
    falsa.parent.mkdir()
    falsa.write_bytes(b"esto no es una base de datos SQLite " * 64)
    assert main_module.main() == 2
    salida = capsys.readouterr().out
    assert "ERROR al iniciar" in salida
    assert falsa.as_posix() in salida, "debe decir que archivo es"
    assert llamadas == []


@pytest.mark.parametrize("error,cabecera", [
    # Solo ConfigError se explica como configuracion: un ValueError cualquiera
    # sale ahora con su traza (ver tests/test_afinado.py).
    (__import__("api.config", fromlist=["ConfigError"]).ConfigError("valor imposible"),
     "ERROR de configuracion"),
    (sqlite3.OperationalError("unable to open database file"), "ERROR al iniciar"),
    (PermissionError(13, "Permiso denegado"), "ERROR al iniciar"),
])
def test_main_cubre_los_fallos_de_create_app(ini, arranque, tmp_path, monkeypatch, capsys,
                                            error, cabecera):
    import api.app as app_module
    main_module, llamadas = arranque
    _escribe(ini, _ini_de_prueba(tmp_path))

    def revienta(cfg):
        raise error
    monkeypatch.setattr(app_module, "create_app", revienta)
    assert main_module.main() == 2
    salida = capsys.readouterr().out
    assert cabecera in salida
    assert str(error) in salida or type(error).__name__ in salida
    assert llamadas == []


def test_un_error_inesperado_de_create_app_no_se_disfraza(ini, arranque, tmp_path, monkeypatch):
    """Solo se traducen los fallos previsibles: un defecto de programacion debe
    seguir viendose como lo que es."""
    import api.app as app_module
    main_module, _ = arranque
    _escribe(ini, _ini_de_prueba(tmp_path))

    def revienta(cfg):
        raise RuntimeError("defecto")
    monkeypatch.setattr(app_module, "create_app", revienta)
    with pytest.raises(RuntimeError):
        main_module.main()


def test_el_aviso_sobrevive_a_una_consola_que_no_admite_el_caracter(monkeypatch):
    """Con la salida redirigida a un archivo ASCII, imprimir el valor recibido
    ('sí') lanzaria UnicodeEncodeError y el aviso se perderia tras una traza."""
    import main as main_module
    crudo = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(crudo, encoding="ascii", errors="strict"))
    assert main_module._config_error(ValueError("valor recibido: 'sí'")) == 2
    sys.stdout.flush()
    salida = crudo.getvalue().decode("ascii")
    assert "ERROR de configuracion" in salida
    assert "s\\xed" in salida


# --------------------------------------------------------------------------- #
# EM8 - la documentacion se cruza con el codigo
# --------------------------------------------------------------------------- #
def _lee(nombre: str) -> str:
    return (RAIZ / nombre).read_text(encoding="utf-8")


def _seccion(texto: str, titulo: str) -> str:
    """Cuerpo de la seccion `## <titulo>` de un Markdown, hasta la siguiente."""
    assert f"\n## {titulo}" in texto, f"el README ya no tiene la seccion {titulo!r}"
    return texto.split(f"\n## {titulo}", 1)[1].split("\n## ", 1)[0]


def _sin_parametros(ruta: str) -> str:
    """`/api/devices/{device_id}` y `/api/devices/{id}` son la misma ruta."""
    return re.sub(r"\{[^}]+\}", "{}", ruta.split("?", 1)[0])


_FILA_API = re.compile(r"^\|\s*([A-Z]+(?:\s*/\s*[A-Z]+)*)\s*\|\s*`([^`]+)`\s*\|")


def _rutas_documentadas() -> list[tuple[str, str]]:
    """(metodo, ruta) de cada fila de la tabla de API del README."""
    rutas = []
    for linea in _seccion(_lee("README.md"), "8. API").splitlines():
        fila = _FILA_API.match(linea)
        if not fila:
            continue
        for metodo in (m.strip() for m in fila.group(1).split("/")):
            rutas.append((metodo, _sin_parametros(fila.group(2))))
    return rutas


def _rutas_reales(app) -> set[tuple[str, str]]:
    reales = set()
    for ruta, operaciones in app.openapi()["paths"].items():
        for metodo in operaciones:
            reales.add((metodo.upper(), _sin_parametros(ruta)))
    for ruta in app.routes:
        if "WebSocket" in type(ruta).__name__:
            reales.add(("WS", _sin_parametros(ruta.path)))
    if app.openapi_url:
        reales.add(("GET", app.openapi_url))
    return reales


# Rutas acordadas con otro frente de esta revision (contrato 1) que se documentan
# antes de existir. Ya estan todas fusionadas (POST /api/defense/unpin incluida),
# asi que el conjunto esta vacio: la tabla del README y las rutas reales coinciden
# exactamente.
RUTAS_PENDIENTES_DE_FUSION: set = set()


def test_la_tabla_de_api_del_readme_coincide_con_las_rutas_reales(app):
    """Faltaban 15 rutas reales y `DELETE /api/rules` no existia (es
    /api/rules/{id}). Con esta prueba, añadir, quitar o renombrar una ruta sin
    tocar el README hace fallar la suite."""
    documentadas = _rutas_documentadas()
    reales = _rutas_reales(app)
    assert len(reales) >= 50, "no se estan leyendo las rutas de la aplicacion"
    assert ("WS", "/ws/live") in reales

    repetidas = sorted({r for r in documentadas if documentadas.count(r) > 1})
    assert not repetidas, f"filas repetidas en la tabla de API: {repetidas}"

    sin_documentar = sorted(reales - set(documentadas))
    assert not sin_documentar, (
        "rutas reales que faltan en la tabla de API del README (seccion 8): "
        f"{sin_documentar}")

    inexistentes = sorted(set(documentadas) - reales - RUTAS_PENDIENTES_DE_FUSION)
    assert not inexistentes, (
        "el README documenta rutas que la aplicacion no tiene: "
        f"{inexistentes}")


def test_el_cruce_de_rutas_detecta_lo_que_debe():
    """La prueba anterior no vale nada si el analizador de la tabla se traga
    filas: aqui se le da una tabla conocida."""
    assert _FILA_API.match("| GET / PUT / DELETE | `/api/x/{id}?days=N` | ✅ algo |").groups() == (
        "GET / PUT / DELETE", "/api/x/{id}?days=N")
    assert _FILA_API.match("| Método | Ruta | Estado |") is None
    assert _FILA_API.match("|---|---|---|") is None
    assert _sin_parametros("/api/devices/{device_id}/presence?days=N") == "/api/devices/{}/presence"
    documentadas = set(_rutas_documentadas())
    assert ("DELETE", "/api/rules/{}") in documentadas
    assert ("DELETE", "/api/rules") not in documentadas, "esa ruta nunca existio"
    assert ("POST", "/api/defense/unpin") in documentadas, "contrato 1: debe estar documentada"


def _claves_que_lee_la_configuracion(monkeypatch) -> list[tuple[str, str]]:
    vistas: list[tuple[str, str]] = []
    original = cfgmod._get

    def espia(cfg, section, key, fallback):
        vistas.append((section, key))
        return original(cfg, section, key, fallback)

    monkeypatch.setattr(cfgmod, "_get", espia)
    Config.load()
    return vistas


def test_el_readme_y_la_plantilla_documentan_todas_las_claves(ini, monkeypatch):
    """La tabla no listaba db_path ni log_dir, y en ningun sitio se decia que la
    variable se forma solo con la clave (LANMGR_INTERVAL, no LANMGR_SCAN_INTERVAL)."""
    claves = _claves_que_lee_la_configuracion(monkeypatch)
    assert len(claves) == len(set(claves)) >= 17
    configuracion = _seccion(_lee("README.md"), "6. Configuración")
    plantilla = _lee("config.example.ini")

    for seccion, clave in claves:
        assert re.search(rf"^\|\s*{seccion}\s*\|\s*`{clave}`\s*\|", configuracion, re.M), (
            f"falta [{seccion}] {clave} en la tabla de configuracion del README")
        assert re.search(rf"^;?\s*{clave}\s*=", plantilla, re.M), (
            f"falta {clave} en config.example.ini")

    esperadas = {f"LANMGR_{clave.upper()}" for _, clave in claves}
    citadas = set(re.findall(r"`(LANMGR_[A-Z_]+)`", configuracion))
    assert "LANMGR_SCAN_INTERVAL" in citadas, "se cita como ejemplo de nombre que NO vale"
    assert citadas - {"LANMGR_SCAN_INTERVAL"} == esperadas


def test_una_variable_con_el_nombre_de_la_seccion_se_ignora(ini, monkeypatch):
    """Lo que el README advierte: LANMGR_SCAN_INTERVAL no es LANMGR_INTERVAL."""
    monkeypatch.setenv("LANMGR_SCAN_INTERVAL", "999")
    assert Config.load().scan_interval == 30
    monkeypatch.setenv("LANMGR_INTERVAL", "45")
    assert Config.load().scan_interval == 45


def test_la_documentacion_no_conserva_lo_que_ya_no_existe():
    readme = _lee("README.md")
    guia = _lee("README_EJECUTABLE.md")
    panel = _lee("dashboard/index.html")

    # /docs se desactiva (contrato 6): queda /openapi.json.
    assert "18765/docs" not in readme
    assert "/openapi.json" in readme
    # El .exe es una app de bandeja: no hay servicio de Windows ni autoarranque.
    assert "empaquetado como servicio" not in readme
    assert "Programador de tareas" in _seccion(readme, "12. Autoarranque")
    # La carpeta se movio; el README ya no cita ninguna ruta de este equipo.
    assert "TRABAJOS GENERATIVOS" not in readme
    # El boton del reloj desaparecio con el rediseño del panel.
    assert "◷" not in guia and "◷" not in panel
    # La guia del .exe ya no manda copiar un archivo que no se entrega con el.
    assert "copia `config.example.ini`" not in guia
    assert "[server]" in guia and "host = 0.0.0.0" in guia


@pytest.mark.parametrize("control", ["Actividad", "Recién conectados", "En línea",
                                      "Nuevos", "Vigilados"])
def test_los_controles_que_cita_la_guia_del_exe_existen_en_el_panel(control):
    """La guia hablaba de un boton que ya no existia: lo que nombre debe estar."""
    assert control in _lee("README_EJECUTABLE.md")
    assert control in _lee("dashboard/index.html")


def test_el_minimo_config_ini_de_la_guia_del_exe_es_valido(ini):
    """El bloque que la guia manda pegar tiene que cargar tal cual."""
    guia = _lee("README_EJECUTABLE.md")
    bloque = re.search(r"```ini\n(.*?)```", guia, re.S)
    assert bloque, "la guia ya no trae el config.ini de ejemplo"
    _escribe(ini, "\n".join(linea.strip() for linea in bloque.group(1).splitlines()))
    cfg = Config.load()
    assert cfg.host == "0.0.0.0"
    assert cfg.auth_required is True


# --------------------------------------------------------------------------- #
# build.bat: el autotest del ejecutable recien compilado
# --------------------------------------------------------------------------- #
_LANZA_EL_EXE = 'start "" /wait "%ST_DIR%\\AdministradorLAN-test.exe" --selftest'


def _subrutina_de_autotest() -> list[str]:
    lineas = (RAIZ / "build.bat").read_bytes().decode("ascii").replace("\r\n", "\n").split("\n")
    assert ":run_selftest" in lineas, "build.bat ya no tiene la subrutina de autotest"
    return lineas[lineas.index(":run_selftest"):]


def test_build_bat_prueba_el_ejecutable_y_marca_error_si_falla():
    """Lectura del guion (vale en cualquier sistema): que existan los dos .exe
    no puede bastar para escribir RESULTADO: OK."""
    # Solo ASCII: cmd.exe interpreta el guion con la pagina de codigos de la consola.
    lineas = (RAIZ / "build.bat").read_bytes().decode("ascii").replace("\r\n", "\n").split("\n")
    llamada = lineas.index("call :run_selftest")
    assert lineas[llamada + 1] == 'if errorlevel 1 set "BUILD_EXIT=1"'
    assert llamada < lineas.index(":result"), "el autotest va antes de escribir el resultado"
    sub = _subrutina_de_autotest()
    assert sub.count(_LANZA_EL_EXE) == 1, "se prueba una COPIA en la carpeta temporal"
    assert 'set "LANMGR_DB_PATH=%ST_DIR%\\data\\lanmanager.db"' in sub
    assert 'set "LANMGR_LOG_DIR=%ST_DIR%\\logs"' in sub
    assert any(l.startswith('set "ST_DIR=%TEMP%\\') for l in sub)
    # Nunca se lanza el ejecutable de dist\ (junto a los datos reales) ni el elevado.
    assert not [l for l in sub if l.startswith("start ") and "dist\\" in l]
    assert not [l for l in sub if "AdministradorLAN.exe" in l]


_DOBLE = r'''
import json, os, sys
from pathlib import Path
carpeta, modo = Path(sys.argv[1]), sys.argv[2]
visto = {
    "config_ini_al_lado": (carpeta / "config.ini").exists(),
    "exe_copiado": (carpeta / "AdministradorLAN-test.exe").is_file(),
    "lanmgr": {k: v for k, v in os.environ.items() if k.upper().startswith("LANMGR_")},
}
(Path(__file__).parent / "visto.json").write_text(json.dumps(visto), encoding="utf-8")
if modo != "sin_resultado":
    estado = "ERROR" if modo in ("falla", "dice_error") else "OK"
    (carpeta / "logs" / "selftest_result.txt").write_text("RESULTADO SELFTEST: " + estado + "\n")
if modo != "sin_base":
    Path(os.environ["LANMGR_DB_PATH"]).write_bytes(b"doble")
sys.exit({"falla": 1, "codigo7": 7}.get(modo, 0))
'''


@pytest.mark.skipif(sys.platform != "win32", reason="build.bat es un guion de cmd.exe")
@pytest.mark.parametrize("modo,esperado", [
    ("ok", 0),
    ("falla", 1),            # el .exe sale con 1
    ("codigo7", 1),          # cualquier codigo distinto de 0
    ("dice_error", 1),       # sale 0 pero el resultado escrito dice ERROR
    ("sin_resultado", 1),    # sale 0 sin haber escrito el resultado
    ("sin_base", 1),         # no uso la base temporal que se le indico
])
def test_la_subrutina_de_autotest_de_build_bat(tmp_path, modo, esperado):
    """Ejecuta la subrutina REAL de build.bat con cmd.exe, cambiando solo la
    linea que lanza el .exe por un doble inofensivo (pythonw, sin ventana). No
    se compila ni se ejecuta ningun ejecutable de la aplicacion."""
    import json
    import subprocess

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no hay pythonw.exe junto al interprete")

    doble = tmp_path / "doble.py"
    doble.write_text(_DOBLE, encoding="utf-8")
    sub = _subrutina_de_autotest()
    assert sub.count(_LANZA_EL_EXE) == 1
    lanza_el_doble = f'start "" /wait "{pythonw}" "{doble}" "%ST_DIR%" {modo}'
    sub = [lanza_el_doble if linea == _LANZA_EL_EXE else linea for linea in sub]
    assert _LANZA_EL_EXE not in sub

    guion = tmp_path / "replica.bat"
    guion.write_bytes("\r\n".join([
        "@echo off",
        "setlocal",
        'cd /d "%~dp0"',
        'set "LOG=%~dp0replica.log"',
        "call :run_selftest",
        'set "RC=%ERRORLEVEL%"',
        'echo HOST_DEL_LLAMADOR=%LANMGR_HOST%>> "%LOG%"',
        "endlocal & exit /b %RC%",
        "", "",
    ] + sub).encode("ascii"))
    # El paso `copy` necesita un archivo con ese nombre. No es un ejecutable.
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "AdministradorLAN-test.exe").write_bytes(b"no es un ejecutable")
    temporales = tmp_path / "temp"
    temporales.mkdir()

    entorno = {k: v for k, v in os.environ.items() if not k.upper().startswith("LANMGR_")}
    entorno.update({
        "TEMP": str(temporales), "TMP": str(temporales),
        # Lo que el autotest NO debe heredar del entorno de quien compila:
        "LANMGR_ROUTED_SUBNETS": "10.1.1.0/24@192.168.0.100",
        "LANMGR_HOST": "0.0.0.0",
        "LANMGR_AUTH_REQUIRED": "false",
    })
    resultado = subprocess.run(
        ["cmd.exe", "/d", "/c", str(guion)], cwd=str(tmp_path), env=entorno,
        capture_output=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    registro = (tmp_path / "replica.log").read_text(encoding="ascii", errors="replace")
    assert resultado.returncode == esperado, registro

    visto = json.loads((tmp_path / "visto.json").read_text(encoding="utf-8"))
    carpetas = [p for p in temporales.iterdir() if p.name.startswith("AdministradorLAN-selftest-")]
    assert visto["exe_copiado"] is True
    assert visto["config_ini_al_lado"] is False, "la copia no arrastra ningun config.ini"
    assert sorted(k.upper() for k in visto["lanmgr"]) == ["LANMGR_DB_PATH", "LANMGR_LOG_DIR"]
    for valor in visto["lanmgr"].values():
        assert Path(valor).is_relative_to(temporales), "base y registros, en la carpeta temporal"
    assert "HOST_DEL_LLAMADOR=0.0.0.0" in registro, "el entorno de quien compila no se toca"
    if esperado == 0:
        assert carpetas == [], "si todo fue bien, la carpeta temporal se borra"
        assert "AUTOTEST: OK" in registro
    else:
        assert len(carpetas) == 1, "si falla, se conserva para poder revisarla"
        assert "ERROR: el autotest del ejecutable fallo" in registro


# --------------------------------------------------------------------------- #
# Guiones .bat: un parentesis suelto dentro de un bloque lo cierra antes de tiempo
# --------------------------------------------------------------------------- #
def _echo_con_parentesis_suelto(texto: str) -> list[tuple[int, str]]:
    """Lineas `echo` dentro de un bloque ( ... ) con un parentesis sin escapar.

    cmd.exe analiza el bloque entero antes de evaluar su condicion: un `)` sin
    `^` en un `echo` lo cierra ahi, y lo que queda de la linea es un error de
    sintaxis que ABORTA el guion, se cumpla o no la condicion.
    """
    encontradas = []
    profundidad = 0
    for numero, cruda in enumerate(texto.replace("\r\n", "\n").split("\n"), 1):
        linea = cruda.strip()
        if linea.lower().startswith("echo"):
            if profundidad > 0:
                resto = re.sub(r'"[^"]*"', "", linea.replace("^(", "").replace("^)", ""))
                if "(" in resto or ")" in resto:
                    encontradas.append((numero, linea))
            continue
        if linea.lower().startswith(("rem", "::")):
            continue
        if linea.startswith(")"):
            profundidad = max(0, profundidad - 1)
        if linea.endswith("("):
            profundidad += 1
    return encontradas


def test_el_detector_de_parentesis_sueltos_reconoce_el_caso_real():
    """La linea tal como estaba en setup.bat, y sus variantes correctas."""
    mala = 'if not exist "x" (\n  echo Descargando Chart.js (opcional) ... >> "%LOG%"\n)\n'
    assert _echo_con_parentesis_suelto(mala) == [
        (2, 'echo Descargando Chart.js (opcional) ... >> "%LOG%"')]
    assert _echo_con_parentesis_suelto(mala.replace("(opcional)", "^(opcional^)")) == []
    assert _echo_con_parentesis_suelto('echo fuera de bloque (vale)\n') == []
    assert _echo_con_parentesis_suelto('if x (\n  echo "entre comillas (vale)"\n)\n') == []


@pytest.mark.parametrize("guion", sorted(p.name for p in RAIZ.glob("*.bat")))
def test_ningun_bat_cierra_un_bloque_con_un_parentesis_suelto(guion):
    """setup.bat tenia `echo ... (opcional) ...` dentro de un `if ( )`: cmd
    abortaba ahi con "... was unexpected at this time." en CADA ejecucion, justo
    despues de instalar las dependencias, y nunca llegaba a escribir RESULTADO."""
    texto = (RAIZ / guion).read_bytes().decode("latin-1")
    assert _echo_con_parentesis_suelto(texto) == []


def test_setup_bat_ya_no_promete_un_cdn():
    texto = (RAIZ / "setup.bat").read_bytes().decode("ascii")
    assert "se usara CDN" not in texto
    assert "dashboard\\vendor\\chart.umd.min.js" in texto


@pytest.mark.skipif(sys.platform != "win32", reason="setup.bat es un guion de cmd.exe")
def test_el_bloque_de_chart_js_de_setup_bat_no_aborta_el_guion(tmp_path):
    """Ejecuta con cmd.exe el bloque REAL de setup.bat y comprueba que el guion
    sigue despues de el. El archivo ya existe, asi que no se descarga nada."""
    import subprocess

    lineas = (RAIZ / "setup.bat").read_bytes().decode("ascii").replace("\r\n", "\n").split("\n")
    inicio = next(i for i, l in enumerate(lineas) if l.startswith("rem --- Chart.js"))
    fin = next(i for i in range(inicio, len(lineas)) if lineas[i] == ")")
    bloque = lineas[inicio:fin + 1]
    assert any("chart.umd.min.js" in l for l in bloque)

    (tmp_path / "dashboard" / "vendor").mkdir(parents=True)
    (tmp_path / "dashboard" / "vendor" / "chart.umd.min.js").write_bytes(b"// doble")
    guion = tmp_path / "bloque.bat"
    guion.write_bytes("\r\n".join(
        ["@echo off", "setlocal enabledelayedexpansion", 'cd /d "%~dp0"',
         'set "LOG=%~dp0bloque.log"', 'echo antes> "%LOG%"']
        + bloque
        + ['echo despues>> "%LOG%"', "endlocal", "exit /b 0", ""]).encode("ascii"))
    resultado = subprocess.run(
        ["cmd.exe", "/d", "/c", str(guion)], cwd=str(tmp_path), capture_output=True,
        timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    registro = (tmp_path / "bloque.log").read_text(encoding="ascii", errors="replace")
    assert resultado.returncode == 0, resultado.stderr
    assert "despues" in registro, "el guion debe continuar tras el bloque"
    assert (tmp_path / "dashboard" / "vendor" / "chart.umd.min.js").read_bytes() == b"// doble"
