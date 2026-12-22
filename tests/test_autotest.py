"""El autotest que corre build.bat arranca la app de verdad: no puede salir a la red."""
from __future__ import annotations

import launcher
from agent.connectivity_service import ConnectivityService


def test_el_autotest_no_pone_en_marcha_la_vigilancia_de_internet(monkeypatch, tmp_path):
    """Medía internet con conexiones reales cada vez que se compilaba."""
    monkeypatch.setenv("LANMGR_DB_PATH", str(tmp_path / "data" / "lanmanager.db"))
    monkeypatch.setenv("LANMGR_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(launcher.apppaths, "log_dir", lambda: tmp_path)
    arrancadas = []
    monkeypatch.setattr(ConnectivityService, "start", lambda self: arrancadas.append(1))
    assert launcher.selftest() == 0
    assert "RESULTADO SELFTEST: OK" in (tmp_path / "selftest_result.txt").read_text(encoding="utf-8")
    assert arrancadas == []
