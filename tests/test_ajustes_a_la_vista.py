"""Ajustes: límites siempre a la vista, por qué algo no se puede cambiar y en qué campo está el error."""
from __future__ import annotations

import httpx
import pytest

import api.config as config
from api import settings_spec as spec
from api.config import Config


@pytest.fixture
def ini(tmp_path, monkeypatch):
    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nport = 18765\n[scan]\ninterval = 30\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    return ruta


def _filas(d=None) -> dict:
    return {f["key"]: f for f in (d or spec.describir(Config.load()))["settings"]}


def _desde(app, ip: str):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 5000)),
                             base_url="http://testserver")


# -- textos y límites ----------------------------------------------------------------------- #
def test_cada_numero_dice_sus_limites(ini):
    limites = {k: f["limits"] for k, f in _filas().items()}
    assert limites == {
        "host": None, "auth_required": None, "auto_scan": None,
        "port": "De 1 a 65.535.",
        "interval": "De 5 a 86.400 segundos (1 día).",
        "online_ttl": "De 60 a 86.400 segundos (1 día).",
        "health_interval": "De 15 a 86.400 segundos (1 día).",
        "down_grace": "De 0 a 3600 segundos (1 hora).",
        "down_rearm": "De 0 a 86.400 segundos (1 día).",
        "retention_days": "De 1 a 3650 días.",
        "metrics_retention_days": "De 1 a 365 días.",
        "daily_retention_days": "De 30 a 3650 días.",
        "backup_keep": "De 0 a 365 copias.",
    }


def test_el_minimo_de_la_espera_sale_de_cada_cuanto_se_busca(ini):
    Config.save_values({("scan", "interval"): "60", ("scan", "online_ttl"): "90"})
    fila = _filas()["online_ttl"]
    assert (fila["minimum"], fila["maximum"]) == (90, 86400)
    assert fila["limits"] == "De 90 a 86.400 segundos (1 día)."
    # Y ese mínimo es de verdad el que se aplica: uno menos no entra, el justo sí.
    with pytest.raises(spec.AjusteInvalido):
        spec.guardar({"online_ttl": 89})
    spec.guardar({"online_ttl": 90})


def test_buscando_muy_de_tarde_en_tarde_el_minimo_no_pasa_del_maximo(ini):
    Config.save_values({("scan", "interval"): "86400"})
    fila = _filas()["online_ttl"]
    assert fila["minimum"] == fila["maximum"] == 86400
    spec.guardar({"online_ttl": 86400})


def test_los_textos_son_los_del_lienzo(ini):
    f = _filas()
    assert f["host"]["help"] == "«Toda la red» permite verlo desde el móvil, siempre con contraseña."
    assert f["interval"]["help"] == ("Con menos tiempo se ve antes quién llega; con más, la PC trabaja menos.")
    assert f["online_ttl"]["label"] == "Cuánto se espera para dar un equipo por desconectado"
    assert f["online_ttl"]["help"].endswith("Para las personas se esperan al menos 15 minutos. "
                                            "El mínimo son 30 más que el tiempo entre búsquedas.")
    assert f["daily_retention_days"]["label"] == "Días del resumen diario"
    todo = " ".join(x["label"] + x["help"] for x in f.values())
    for jerga in ("atencia", "parpadeo", "ausente", "jornada", "por ido"):
        assert jerga not in todo, jerga


def test_lo_que_casi_nadie_toca_va_marcado(ini):
    assert {k for k, f in _filas().items() if f["minor"]} == {
        "port", "online_ttl", "health_interval", "down_rearm", "metrics_retention_days", "daily_retention_days"}
    assert {k for k, f in _filas().items() if f["local_only"]} == {"host", "port", "auth_required"}


# -- lo que no se puede cambiar, con su motivo ------------------------------------------------ #
def test_con_toda_la_red_la_contrasena_no_se_puede_quitar_y_se_dice(ini):
    fila = _filas()["auth_required"]
    assert (fila["locked"], fila["locked_reason"], fila["locked_detail"]) == (False, None, None)
    spec.guardar({"host": "0.0.0.0"})
    fila = _filas()["auth_required"]
    assert fila["locked"] is True and fila["locked_reason"] == "Con «Toda la red» no se puede quitar."
    assert fila["locked_detail"] is None, "no hay letra pequeña que enseñar"
    with pytest.raises(spec.AjusteInvalido) as e:
        spec.guardar({"auth_required": False})
    assert e.value.campo == "auth_required"


def test_sin_contrasena_y_abierto_a_mano_se_puede_volver_a_poner(ini):
    """Bloquear el interruptor apagado dejaría el panel sin contraseña para siempre."""
    Config.save_values({("server", "host"): "0.0.0.0", ("server", "auth_required"): "false"})
    assert _filas()["auth_required"]["locked"] is False
    spec.guardar({"auth_required": True})
    assert _filas()["auth_required"]["locked"] is True


def test_un_ajuste_fijado_por_windows_lo_dice_sin_jerga(ini, monkeypatch):
    monkeypatch.setenv("LANMGR_PORT", "18800")
    fila = _filas()["port"]
    assert fila["locked"] and fila["locked_reason"] == \
        "Lo fija un ajuste de Windows: quítalo para poder cambiarlo aquí."
    assert fila["locked_detail"] == "El ajuste es la variable de entorno LANMGR_PORT."
    with pytest.raises(spec.AjusteInvalido) as e:
        spec.guardar({"port": 18801})
    assert str(e.value) == fila["locked_reason"] and "LANMGR" not in str(e.value)
    assert (e.value.campo, e.value.tecnico) == ("port", fila["locked_detail"])


# -- a qué campo pertenece el error -------------------------------------------------------------- #
@pytest.mark.parametrize("cambios, campo", [
    ({"backup_keep": 999}, "backup_keep"),
    ({"backup_keep": 3, "retention_days": 0}, "retention_days"),
    ({"auto_scan": "si"}, "auto_scan"),
    ({"interval": 3600}, "interval"),
    ({"online_ttl": 40}, "online_ttl"),
    ({"interval": 3600, "online_ttl": 90}, "online_ttl"),
    ({"host": "1.2.3.4"}, "host"),
    ({"host": "0.0.0.0", "auth_required": False}, "auth_required"),
    ({"no_existe": 1}, None),
])
async def test_el_422_dice_a_que_campo_pertenece(app, ini, cambios, campo):
    async with _desde(app, "127.0.0.1") as pc:
        r = await pc.put("/api/settings", json={"changes": cambios})
    assert r.status_code == 422, r.text
    cuerpo = r.json()
    assert cuerpo["field"] == campo
    assert isinstance(cuerpo["detail"], str) and cuerpo["detail"], "el texto de siempre sigue en detail"


async def test_abrir_a_la_red_sin_contrasena_senala_a_quien_puede_abrir(app, ini):
    Config.save_values({("server", "auth_required"): "false"})
    async with _desde(app, "127.0.0.1") as pc:
        r = await pc.put("/api/settings", json={"changes": {"host": "0.0.0.0"}})
    assert (r.status_code, r.json()["field"]) == (422, "host")


async def test_el_puerto_ocupado_senala_el_puerto(app, ini, monkeypatch):
    def ocupado(self, *a):
        raise OSError("en uso")
    monkeypatch.setattr(spec.socket.socket, "bind", ocupado)
    async with _desde(app, "127.0.0.1") as pc:
        r = await pc.put("/api/settings", json={"changes": {"port": 18900}})
    assert (r.status_code, r.json()["field"]) == (422, "port")
    assert "18900" in r.json()["detail"], "un puerto se escribe tal cual, sin punto de millares"


def test_un_numero_grande_se_escribe_con_punto(ini):
    with pytest.raises(spec.AjusteInvalido, match=r"entre 1 y 65\.535"):
        spec.validar({"port": 70000})


async def test_el_error_de_una_preferencia_tambien_dice_su_campo(client):
    r = await client.put("/api/preferences", json={"changes": {"daily_digest": True, "daily_digest_time": "8pm"}})
    assert r.status_code == 422 and r.json()["field"] == "daily_digest_time"
    assert r.json()["detail"] == "«Hora del resumen» tiene que ser una hora como 20:30."
    r = await client.put("/api/preferences", json={"changes": {"plan_down_mbps": 0}})
    assert r.json() == {"detail": "«Bajada contratada» tiene que estar entre 0,1 y 100.000 Mbps.",
                        "field": "plan_down_mbps"}
    assert (await client.get("/api/preferences")).json()["daily_digest"] is False, "no se guardó nada a medias"


# -- desde dónde se mira --------------------------------------------------------------------------- #
async def test_dice_si_se_mira_desde_esta_pc(app, ini):
    for ip, propia in (("127.0.0.1", True), ("192.168.1.50", False)):
        async with _desde(app, ip) as c:
            d = (await c.get("/api/settings")).json()
            assert d["from_this_pc"] is propia
            assert d["local_only_reason"] == ("Por seguridad, esto solo se cambia desde la PC donde está "
                                              "instalada la aplicación.")
            r = await c.put("/api/settings", json={"changes": {"backup_keep": 5}})
            assert r.json()["from_this_pc"] is propia, "guardar devuelve la misma forma"
