"""Tests del launcher: guarda de streams None (el crash del .exe windowed)."""
import sys

import apppaths
import launcher


class _Response:
    def __init__(self, payload=b"{}", status=200):
        self.payload = payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


def test_ensure_std_streams_replaces_none(monkeypatch, tmp_path):
    # Simula el .exe windowed: sys.stdout/stderr = None
    monkeypatch.setattr(apppaths, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    launcher.ensure_std_streams()

    assert sys.stdout is not None
    assert sys.stderr is not None
    # Deben tener isatty() (lo que consulta uvicorn) y ser escribibles
    assert sys.stdout.isatty() is False
    sys.stdout.write("prueba\n")
    sys.stdout.flush()


def test_ensure_std_streams_noop_when_present(monkeypatch):
    # Si ya hay streams, no los toca
    before_out, before_err = sys.stdout, sys.stderr
    launcher.ensure_std_streams()
    assert sys.stdout is before_out
    assert sys.stderr is before_err


def test_wait_until_ready_uses_public_auth_endpoint(monkeypatch):
    requested = []

    def fake_open(url, timeout=0):
        requested.append(url)
        return _Response()

    monkeypatch.setattr(launcher.urllib.request, "urlopen", fake_open)
    cfg = type("Cfg", (), {"port": 8080})()
    assert launcher.wait_until_ready(cfg, timeout=0.1) is True
    assert requested == ["http://127.0.0.1:8080/api/auth/status"]


def test_existing_instance_requires_administratorlan_payload(monkeypatch):
    cfg = type("Cfg", (), {"port": 8080})()
    payload = b'{"configured":true,"auth_required":true}'
    monkeypatch.setattr(launcher.urllib.request, "urlopen",
                        lambda *a, **k: _Response(payload))
    assert launcher.existing_instance(cfg) is True

    monkeypatch.setattr(launcher.urllib.request, "urlopen",
                        lambda *a, **k: _Response(b'{"other":true}'))
    assert launcher.existing_instance(cfg) is False


def test_loopback_port_conflict_is_detected(monkeypatch):
    # loopback_port_in_use ahora recibe cfg (no solo el puerto) para sondear la
    # misma direccion que Uvicorn enlazara. [EM5]
    cfg = type("Cfg", (), {"host": "127.0.0.1", "port": 8080})()

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(launcher.socket, "create_connection", lambda *a, **k: Connection())
    assert launcher.loopback_port_in_use(cfg) is True

    def refused(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr(launcher.socket, "create_connection", refused)
    assert launcher.loopback_port_in_use(cfg) is False
