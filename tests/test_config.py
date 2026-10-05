"""Tests de configuracion (env override, defaults, exposed_on_lan)."""
import pytest

import api.config as config_module
from api.config import DEFAULT_PORT, Config


@pytest.fixture(autouse=True)
def _sin_config_ini_local(tmp_path, monkeypatch):
    """Estas pruebas hablan de valores por defecto y de variables de entorno: no
    pueden depender del config.ini que el README pide crear en la raiz (con
    `host = 0.0.0.0` o un puerto propio ahi, fallaban sin que nada estuviera mal)."""
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "no-existe.ini")


def test_defaults(monkeypatch):
    for k in (
        "LANMGR_HOST", "LANMGR_PORT", "LANMGR_AUTO_SCAN",
        "LANMGR_RETENTION_DAYS", "LANMGR_ROUTED_SUBNETS",
        "LANMGR_ROUTED_INTERFACE",
    ):
        monkeypatch.delenv(k, raising=False)
    cfg = Config.load()
    assert cfg.host == "127.0.0.1"
    assert cfg.port == DEFAULT_PORT == 18765
    assert cfg.retention_days == 30
    assert cfg.routed_subnets == ""
    assert cfg.routed_interface == "auto"
    assert cfg.exposed_on_lan is False


def test_env_override(monkeypatch):
    monkeypatch.setenv("LANMGR_HOST", "0.0.0.0")
    monkeypatch.setenv("LANMGR_PORT", "9000")
    monkeypatch.setenv("LANMGR_RETENTION_DAYS", "7")
    monkeypatch.setenv("LANMGR_ROUTED_SUBNETS", "10.1.1.0/24@192.168.0.100")
    monkeypatch.setenv("LANMGR_ROUTED_INTERFACE", "29")
    cfg = Config.load()
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 9000
    assert cfg.retention_days == 7
    assert cfg.routed_subnets == "10.1.1.0/24@192.168.0.100"
    assert cfg.routed_interface == "29"
    assert cfg.exposed_on_lan is True


def test_auto_scan_parsing(monkeypatch):
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "false")
    assert Config.load().auto_scan is False
    monkeypatch.setenv("LANMGR_AUTO_SCAN", "si")
    assert Config.load().auto_scan is True


def test_save_routed_interface_is_persistent(tmp_path, monkeypatch):
    import api.config as config_module

    path = tmp_path / "config.ini"
    path.write_text("[server]\nport = 18765\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_FILE", path)
    Config.save_routed_interface("29")
    text = path.read_text(encoding="utf-8")
    assert "port = 18765" in text
    assert "routed_interface = 29" in text
