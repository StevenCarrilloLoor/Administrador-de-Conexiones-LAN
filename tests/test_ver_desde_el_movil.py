"""«Ver desde el móvil»: la dirección completa que se escribe allí, o por qué no la hay y qué cambiar."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import api.config as config
import api.routers.settings as rutas
from agent.interfaces import ActiveSubnet
from api.config import Config


def _red(ip, *, gateway="192.168.1.1", iface="eth"):
    return ActiveSubnet(iface=iface, local_ip=ip, cidr="192.168.1.0/24", gateway=gateway, host_count=254)


@pytest.fixture
def casa(app, tmp_path, monkeypatch):
    """Lo guardado en config.ini y las redes de la PC, que cada prueba cambia."""
    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nport = 18765\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    redes, edades = [_red("192.168.1.10")], []

    def leer(**k):
        edades.append(k.get("max_age"))
        return list(redes)
    monkeypatch.setattr(rutas, "current_networks", leer)

    def poner(guardado: dict, en_marcha: dict | None = None):
        Config.save_values({("server", k): str(v).lower() for k, v in guardado.items()})
        for k, v in (guardado if en_marcha is None else en_marcha).items():
            setattr(app.state.config, k, v)
    app.state.config.port = 18765
    poner.redes, poner.edades = redes, edades
    return poner


async def _acceso(client) -> dict:
    r = await client.get("/api/access")
    assert r.status_code == 200, r.text
    return r.json()


async def test_abierto_a_la_red_da_la_direccion_completa(client, casa):
    casa({"host": "0.0.0.0"})
    assert await _acceso(client) == {
        "state": "abierto", "url": "http://192.168.1.10:18765", "other_urls": [], "asks_password": False,
        "reason": None, "fix": None, "technical": None, "pending": False, "pending_text": None, "next_url": None}
    assert casa.edades == [0], "la dirección de ahora, no la de hace un rato"


async def test_solo_en_esta_pc_dice_que_cambiar(client, casa):
    casa({"host": "127.0.0.1"})
    a = await _acceso(client)
    assert (a["state"], a["url"], a["next_url"], a["pending"]) == ("solo_esta_pc", None, None, False)
    assert a["reason"] == "Ahora el panel solo se abre en esta PC."
    assert a["fix"] == "Para verlo en el móvil, elige «Toda la red» en Acceso."


async def test_cambiar_solo_el_puerto_sin_abrirlo_a_la_red_no_deja_nada_pendiente_aqui(client, casa):
    casa({"host": "127.0.0.1", "port": 18900}, {"host": "127.0.0.1", "port": 18765})
    a = await _acceso(client)
    assert (a["state"], a["pending"], a["next_url"]) == ("solo_esta_pc", False, None)


async def test_guardado_pero_sin_cerrar_y_abrir_se_dice(client, casa):
    casa({"host": "0.0.0.0", "port": 18900}, {"host": "127.0.0.1", "port": 18765})
    a = await _acceso(client)
    assert (a["state"], a["url"], a["pending"]) == ("falta_abrir", None, True), "esa dirección aún no contesta"
    assert a["next_url"] == "http://192.168.1.10:18900"
    assert "Toda la red" in a["reason"] and a["fix"].startswith("Cierra y abre la aplicación")


@pytest.mark.parametrize("guardado, siguiente, dice", [
    ({"host": "127.0.0.1"}, None, "dejará de abrirse"),
    ({"host": "0.0.0.0", "port": 18900}, "http://192.168.1.10:18900", "cambiará")])
async def test_abierto_ahora_pero_cambiara_al_cerrar_y_abrir(client, casa, guardado, siguiente, dice):
    casa(guardado, {"host": "0.0.0.0", "port": 18765})
    a = await _acceso(client)
    assert (a["state"], a["url"]) == ("abierto", "http://192.168.1.10:18765"), "la que vale es la de ahora"
    assert a["pending"] is True and a["next_url"] == siguiente and dice in a["pending_text"]


@pytest.mark.parametrize("redes", [
    [], [_red("")], [_red("169.254.7.7")], [_red("", iface="routed:192.168.1.1")]])
async def test_sin_direccion_fiable_no_se_inventa(client, casa, redes):
    casa({"host": "0.0.0.0"})
    casa.redes[:] = redes
    a = await _acceso(client)
    assert (a["state"], a["url"]) == ("sin_direccion", None)
    assert a["reason"] and a["fix"]


async def test_en_dos_redes_primero_la_que_tiene_router(client, casa):
    casa({"host": "0.0.0.0"})
    casa.redes[:] = [_red("192.168.1.77", gateway=None), _red("192.168.1.10")]
    a = await _acceso(client)
    assert a["url"] == "http://192.168.1.10:18765" and a["other_urls"] == ["http://192.168.1.77:18765"]


async def test_escuchando_en_una_direccion_concreta_se_da_esa(client, casa):
    casa({"host": "192.168.1.44"})
    assert (await _acceso(client))["url"] == "http://192.168.1.44:18765"


async def test_si_la_direccion_va_a_ser_la_misma_no_se_dice_que_cambiara(client, casa):
    casa({"host": "0.0.0.0"}, {"host": "192.168.1.10"})
    a = await _acceso(client)
    assert (a["url"], a["pending"], a["pending_text"], a["next_url"]) == ("http://192.168.1.10:18765", False, None, None)


async def test_si_lo_fija_windows_no_se_manda_a_un_boton_bloqueado(client, casa, monkeypatch):
    casa({"host": "127.0.0.1"})
    monkeypatch.setenv("LANMGR_HOST", "127.0.0.1")
    a = await _acceso(client)
    assert "Toda la red" not in a["fix"] and "ajuste de Windows" in a["fix"]
    assert "LANMGR_HOST" in a["technical"] and "LANMGR" not in a["fix"] + a["reason"]


@pytest.mark.parametrize("pide", [True, False])
def test_dice_si_pedira_la_contrasena(app, casa, pide):
    casa({"host": "0.0.0.0", "auth_required": pide})
    assert rutas.get_access(SimpleNamespace(app=app))["asks_password"] is pide
