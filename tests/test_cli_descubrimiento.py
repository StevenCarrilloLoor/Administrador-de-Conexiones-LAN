"""Inventario por consola (agent/cli.py, run_discovery.bat), sin tocar la red."""
import types

import pytest

import agent.cli as cli
from agent.discovery import DiscoveredDevice
from agent.interfaces import ActiveSubnet
from db.database import Database
from db.repositories import AlertRepository, DeviceRepository

ROUTER = DiscoveredDevice(mac="28:DE:E5:D0:08:91", ip="192.168.1.1", iface="wifi",
                          vendor="Cudy", hostname=None, device_type="Router", is_gateway=True)
TV = DiscoveredDevice(mac="38:A5:C9:D0:4A:67", ip="192.168.1.80", iface="wifi",
                      vendor="Samsung", hostname="tv-salon", device_type="TV")


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Base configurada fuera de data/, capacidades y red simuladas."""
    import api.config as config_module
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "no-existe.ini")
    ruta = tmp_path / "otra" / "inventario.db"
    monkeypatch.setenv("LANMGR_DB_PATH", str(ruta))
    caps = types.SimpleNamespace(platform="Windows", is_admin=True, npcap=True,
                                 can_scan=True, messages=["Listo para escanear"])
    monkeypatch.setattr(cli, "check_capabilities", lambda: caps)
    monkeypatch.setattr(cli, "list_active_subnets", lambda: [ActiveSubnet(
        iface="wifi", local_ip="192.168.1.10", cidr="192.168.1.0/24",
        gateway="192.168.1.1", host_count=254)])
    monkeypatch.setattr(cli, "shared_lookup", lambda: types.SimpleNamespace(size=35084))
    vistos = {"lista": [ROUTER, TV]}
    monkeypatch.setattr(cli, "discover", lambda timeout=3.0: list(vistos["lista"]))
    return types.SimpleNamespace(ruta=ruta, vistos=vistos, caps=caps)


def test_guarda_en_la_base_configurada_y_no_en_data(entorno, capsys):
    assert cli.main([]) == 0
    salida = capsys.readouterr().out
    assert "Inventario (2 dispositivos)" in salida and "tv-salon" in salida and "[gateway]" in salida
    assert str(entorno.ruta) in salida, "dice donde guardo"
    db = Database(str(entorno.ruta))
    assert DeviceRepository(db).count() == 2
    alertas = AlertRepository(db).list_recent(limit=10)
    assert len(alertas) == 2 and all(a["alert_type"] == "new_device" for a in alertas)


def test_una_segunda_pasada_no_duplica_ni_vuelve_a_avisar(entorno, capsys):
    cli.main([])
    capsys.readouterr()
    cli.main([])
    assert "nuevos en este escaneo: 0" in capsys.readouterr().out
    db = Database(str(entorno.ruta))
    assert DeviceRepository(db).count() == 2
    assert len(AlertRepository(db).list_recent(limit=10)) == 2


def test_sin_guardar_no_crea_la_base(entorno, capsys):
    assert cli.main(["--no-save"]) == 0
    assert "Inventario (2 dispositivos)" in capsys.readouterr().out
    assert not entorno.ruta.exists()


def test_un_config_ini_mal_escrito_se_explica(entorno, monkeypatch, capsys):
    monkeypatch.setenv("LANMGR_INTERVAL", "treinta")
    assert cli.main([]) == 2
    assert "Error de configuracion" in capsys.readouterr().out


@pytest.mark.parametrize("error, texto", [
    (PermissionError("hace falta ser administrador"), "Permiso denegado"),
    (OSError("Npcap no responde"), "Error durante el escaneo"),
])
def test_un_fallo_del_escaneo_devuelve_2_con_su_motivo(entorno, monkeypatch, capsys, error, texto):
    def falla(timeout=3.0):
        raise error
    monkeypatch.setattr(cli, "discover", falla)
    assert cli.main([]) == 2
    assert texto in capsys.readouterr().out


def test_sin_equipos_ni_subredes_lo_dice(entorno, monkeypatch, capsys):
    entorno.vistos["lista"] = []
    monkeypatch.setattr(cli, "list_active_subnets", lambda: [])
    entorno.caps.can_scan = False
    entorno.caps.messages = ["Falta Npcap"]
    assert cli.main(["--no-save"]) == 0
    salida = capsys.readouterr().out
    assert "ninguna subred IPv4 activa" in salida
    assert "No se detectaron dispositivos" in salida
    assert "No se cumplen los requisitos" in salida


def test_el_modo_continuo_se_detiene_con_ctrl_c(entorno, monkeypatch, capsys):
    pasadas = []

    def dormir(segundos):
        pasadas.append(segundos)
        if len(pasadas) == 2:
            raise KeyboardInterrupt
    monkeypatch.setattr(cli.time, "sleep", dormir)
    assert cli.main(["--watch", "--interval", "7"]) == 0
    assert pasadas == [7, 7]
    assert "Detenido por el usuario" in capsys.readouterr().out
