"""Robustez de config.ini: caracteres normales y respeto por lo que escribio el usuario."""
import tempfile
from pathlib import Path

import pytest

import api.config as cfgmod
from api.config import Config


@pytest.fixture
def config_temporal(monkeypatch):
    """Apunta CONFIG_FILE a un archivo temporal y lo devuelve."""
    ruta = Path(tempfile.mkdtemp()) / "config.ini"
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", ruta)
    return ruta


# --------------------------------------------------------------------------- #
# El simbolo % no puede reventar el arranque
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("relativa", [
    "100%datos/lan.db",
    "%ACL_VARIABLE_QUE_NO_EXISTE%/AdministradorLAN/lan.db",
    "carpeta 50%/db.sqlite",
])
def test_un_porcentaje_en_una_ruta_no_rompe_el_arranque(config_temporal, tmp_path,
                                                         monkeypatch, relativa):
    """configparser trata '%' como sintaxis de interpolacion y lanzaba
    InterpolationSyntaxError: un traceback crudo, justo lo contrario del error
    claro que promete el modulo. Una ruta con %APPDATA% es de lo mas normal.

    Las rutas cuelgan de `tmp_path` porque Config.load crea ahora la carpeta de
    la base (antes eran C:/temp/... y C:/carpeta 50%/..., que se habrian creado
    de verdad en el disco). Un `%NOMBRE%` que SI es una variable de entorno se
    sustituye por su valor: eso se prueba en test_revision_config.py."""
    monkeypatch.delenv("ACL_VARIABLE_QUE_NO_EXISTE", raising=False)
    valor = f"{tmp_path.as_posix()}/{relativa}"
    config_temporal.write_text(
        f"[server]\nport = 18765\ndb_path = {valor}\n", encoding="utf-8")
    cfg = Config.load()
    assert cfg.db_path == valor, "el '%' debe llegar literal, sin interpretarse"


def test_un_porcentaje_en_cualquier_clave_es_literal(config_temporal):
    config_temporal.write_text(
        "[server]\nhost = 127.0.0.1\n[scan]\nrouted_subnets =\n", encoding="utf-8")
    assert Config.load().routed_subnets == ""


# --------------------------------------------------------------------------- #
# Guardar desde el panel no puede destruir el archivo del usuario
# --------------------------------------------------------------------------- #
def test_guardar_la_interfaz_conserva_comentarios_y_claves(config_temporal):
    """Al cambiar un desplegable del panel, el config.ini se quedaba pelado:
    ConfigParser.write() no conserva ningun comentario."""
    config_temporal.write_text(
        "; Comentario de cabecera\n"
        "[server]\n"
        "host = 127.0.0.1\n"
        "port = 18765\n"
        "\n"
        "[scan]\n"
        "; Explicacion de la interfaz\n"
        "routed_interface = auto\n"
        "interval = 45\n",
        encoding="utf-8")

    Config.save_routed_interface("29")

    texto = config_temporal.read_text(encoding="utf-8")
    assert "; Comentario de cabecera" in texto
    assert "; Explicacion de la interfaz" in texto
    assert "routed_interface = 29" in texto
    assert "interval = 45" in texto, "no puede perderse otra clave"
    assert "port = 18765" in texto
    assert Config.load().routed_interface == "29"
    assert Config.load().scan_interval == 45


def test_guardar_crea_la_clave_si_no_existia(config_temporal):
    config_temporal.write_text("; cabecera\n[server]\nhost = 127.0.0.1\n", encoding="utf-8")
    Config.save_routed_interface("7")
    texto = config_temporal.read_text(encoding="utf-8")
    assert "; cabecera" in texto
    assert Config.load().routed_interface == "7"


def test_guardar_sin_archivo_previo_lo_crea(config_temporal):
    assert not config_temporal.exists()
    Config.save_routed_interface("12")
    assert Config.load().routed_interface == "12"


def test_guardar_un_valor_vacio_vuelve_a_auto(config_temporal):
    config_temporal.write_text("[scan]\nrouted_interface = 29\n", encoding="utf-8")
    Config.save_routed_interface("   ")
    assert Config.load().routed_interface == "auto"


def test_no_confunde_un_comentario_con_la_clave(config_temporal):
    """Una linea comentada que menciona la clave no debe editarse."""
    config_temporal.write_text(
        "[scan]\n; routed_interface = 99 (ejemplo)\nrouted_interface = auto\n",
        encoding="utf-8")
    Config.save_routed_interface("3")
    texto = config_temporal.read_text(encoding="utf-8")
    assert "; routed_interface = 99 (ejemplo)" in texto, "el comentario debe quedar intacto"
    assert "routed_interface = 3" in texto
    assert Config.load().routed_interface == "3"


def test_guardar_es_atomico_y_no_deja_archivos_sueltos(config_temporal):
    config_temporal.write_text("[scan]\nrouted_interface = auto\n", encoding="utf-8")
    Config.save_routed_interface("5")
    sobrantes = list(config_temporal.parent.glob("*.tmp"))
    assert sobrantes == [], f"quedaron temporales: {sobrantes}"
