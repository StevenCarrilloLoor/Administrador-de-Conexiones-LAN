"""La escucha pasiva en la app: nace apagada, guarda anclas y llega al perfil."""
from __future__ import annotations

from datetime import datetime, timezone

from agent.identity_service import IdentityService
from db.anchors import DeviceAnchorRepository
from db.repositories import DeviceRepository


def test_la_escucha_pasiva_nace_apagada(app):
    assert app.state.passive_listener.status["running"] is False
    from api.config import Config
    assert Config().passive_dhcp is False


def test_las_anclas_solo_se_guardan_de_equipos_conocidos(db):
    dev = DeviceRepository(db).upsert_seen("3C:22:FB:00:00:01", "10.0.0.1", None, None,
                                           None, False).device_id
    repo = DeviceAnchorRepository(db)
    t = "2026-10-20T12:00:00+00:00"
    n = repo.upsert_by_mac({
        "3C:22:FB:00:00:01": [{"kind": "dhcp_hostname", "value": "DESKTOP-ANA",
                               "first_seen": t, "last_seen": t, "count": 1}],
        "AA:AA:AA:00:00:09": [{"kind": "dhcp_hostname", "value": "DESCONOCIDO",
                               "first_seen": t, "last_seen": t, "count": 1}],
    })
    assert n == 1
    repo.upsert_by_mac({"3C:22:FB:00:00:01": [{"kind": "dhcp_hostname", "value": "DESKTOP-ANA",
                                               "first_seen": t, "last_seen": t, "count": 2}]})
    anclas = repo.by_device()
    assert list(anclas) == [dev]
    assert anclas[dev][0]["count"] == 3


def test_el_tope_de_anclas_por_equipo(db):
    dev = DeviceRepository(db).upsert_seen("3C:22:FB:00:00:02", "10.0.0.2", None, None,
                                           None, False).device_id
    repo = DeviceAnchorRepository(db)
    lote = [{"kind": "dhcp_param_list", "value": f"1,3,{i}",
             "first_seen": f"2026-10-20T12:{i:02d}:00+00:00",
             "last_seen": f"2026-10-20T12:{i:02d}:00+00:00", "count": 1} for i in range(55)]
    repo.upsert_by_mac({"3C:22:FB:00:00:02": lote})
    assert len(repo.by_device()[dev]) == 50
    # Se conservan las mas recientes.
    assert "1,3,54" in {a["value"] for a in repo.by_device()[dev]}


def _dev(**kw):
    base = {"id": 7, "mac": "3C:22:FB:00:00:07", "ip": "10.0.0.7", "hostname": None,
            "vendor": None, "custom_name": None, "device_type": None}
    base.update(kw)
    return base


def test_el_nombre_dhcp_llega_al_perfil(db):
    perfil = IdentityService(db)._profile(
        _dev(), {}, [], [], None, [], {},
        passive=[{"kind": "dhcp_hostname", "value": "DESKTOP-ANA"},
                 {"kind": "dhcp_vendor_class", "value": "MSFT 5.0"}])
    assert perfil["detected_name"] == "DESKTOP-ANA"
    sistemas = [e["value"] for e in perfil["evidence"] if e["kind"] == "system"]
    assert "Windows" in sistemas


def test_android_por_dhcp_da_tipo_movil(db):
    perfil = IdentityService(db)._profile(
        _dev(mac="DA:00:00:00:00:07"), {}, [], [], None, [], {},
        passive=[{"kind": "dhcp_vendor_class", "value": "android-dhcp-15"}])
    assert perfil["detected_type"] == "Movil (Android)"
    assert "Android 15" in [e["value"] for e in perfil["evidence"] if e["kind"] == "system"]


def test_un_nombre_dhcp_generico_no_es_nombre(db):
    perfil = IdentityService(db)._profile(
        _dev(), {}, [], [], None, [], {},
        passive=[{"kind": "dhcp_hostname", "value": "iPhone"}])
    assert perfil["detected_name"] is None
