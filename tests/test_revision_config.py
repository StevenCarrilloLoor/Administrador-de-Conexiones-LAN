"""Revision integral, frente de configuracion y documentacion (EM1, EM3, EM8).

EM1: un booleano mal escrito no puede apagar la autenticacion en silencio.
EM3: un config.ini corriente en Windows (BOM, mayusculas, rutas relativas) se lee
     o se rechaza con un mensaje claro, nunca con una traza.
EM8: la tabla de API del README se cruza con las rutas reales de la aplicacion.

Todo usa ficheros temporales: ninguna prueba lee el config.ini de la raiz ni
crea nada fuera de `tmp_path`.
"""
from __future__ import annotations

import dataclasses
import os

import pytest

import api.config as cfgmod
from api.config import Config


@pytest.fixture
def ini(tmp_path, monkeypatch):
    """config.ini temporal y entorno sin ninguna variable LANMGR_* heredada."""
    for clave in [k for k in os.environ if k.upper().startswith("LANMGR_")]:
        monkeypatch.delenv(clave, raising=False)
    ruta = tmp_path / "config.ini"
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", ruta)
    return ruta


def _escribe(ruta, texto: str) -> None:
    ruta.write_text(texto, encoding="utf-8")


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
    assert booleanos == {"auto_scan", "auth_required"}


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
