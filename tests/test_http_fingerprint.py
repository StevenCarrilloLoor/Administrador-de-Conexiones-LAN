"""Huellas web: parsers conservadores y limites sin tocar la LAN."""
import agent.http_fingerprint as web


def test_parse_http_metadata_sanitizes_and_extracts():
    parsed = web.parse_http_metadata(
        b"<html><head><title> Camara &amp; Patio </title>"
        b'<meta name="generator" content="Hikvision UI"></head></html>',
        {
            "server": "Webs",
            "content-type": "text/html; charset=utf-8",
            "www-authenticate": 'Basic realm="IPC Login"',
            "location": "http://169.254.169.254/secret?token=x",
        },
        401,
    )
    assert parsed["title"] == "Camara & Patio"
    assert parsed["generator"] == "Hikvision UI"
    assert parsed["auth_realm"] == "IPC Login"
    assert "location_path" not in parsed


def test_huawei_and_tplink_signatures_are_conservative():
    huawei_body = (
        b"<script>var ProductName = 'EG8145V5';</script><title>Login</title>"
    )
    huawei = web.classify_http_fingerprint(
        {"title": "Login", "server": "Webs"}, huawei_body, "HTTP 80",
    )
    values = {(item["kind"], item["value"]) for item in huawei}
    assert ("manufacturer", "Huawei") in values
    assert ("model", "EG8145V5") in values
    assert ("type", "Router / Gateway") in values

    tp_link = web.classify_http_fingerprint(
        {"title": "Opening...", "server": "TP-LINK HTTPD/1.0"}, b"", "HTTP 80",
    )
    assert {(item["kind"], item["value"]) for item in tp_link} == {
        ("manufacturer", "TP-Link"),
    }
    assert web.classify_http_fingerprint(
        {"title": "Login", "server": "nginx"}, b"", "HTTP 80",
    ) == []


def test_fingerprint_only_probes_confirmed_private_web_ports(monkeypatch):
    calls = []

    def fake(ip, port, timeout):
        calls.append((ip, port))
        return {
            "metadata": {"status": 200, "title": "Login", "server": "nginx"},
            "body": b"", "tls": {},
        }

    monkeypatch.setattr(web, "_probe_http", fake)
    result = web.fingerprint_web_services("192.168.1.50", [22, 80, 443, 8080])
    # Los dos extremos se sondean en paralelo: el orden de llegada no importa,
    # el resultado se devuelve siempre en el orden de WEB_PORTS.
    assert sorted(calls) == [("192.168.1.50", 80), ("192.168.1.50", 443)]
    assert [item["port"] for item in result["services"]] == [80, 443]
    assert web.fingerprint_web_services("127.0.0.1", [80]) == {
        "observations": [], "services": [],
    }
