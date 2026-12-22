"""Motor de identidad: 'Esta PC' y el router como puerta de enlace.

Del plan (M1, M3) y de la base real (03, casos ids 20/39/135 propios y 101 router):
esta PC se reconocia a veces como "PC / Servidor Windows" y hasta cargaba datos de
otro equipo por compartir IP; el router salia "Huawei (movil/red)" porque su marca
solo entraba como heuristica OUI (50) y perdia contra el fabricante de su web (60).
"""
from __future__ import annotations

import pytest

import agent.identity_service as isv
from agent.identity_service import IdentityService, reclassify_profile, self_profile

PROPIA = "B8:F7:75:D0:6C:DB"
PROPIA_LOCAL = "BA:F7:75:D0:6C:DB"   # misma tarjeta con el bit 0x02 (adaptador virtual)
OWN = frozenset({PROPIA})


def _svc(db):
    return IdentityService(db, local_macs_provider=lambda: {PROPIA})


def _dev(mac, **kw):
    base = {"id": 1, "mac": mac, "ip": "192.168.1.50", "hostname": None,
            "vendor": None, "custom_name": None, "device_type": None}
    base.update(kw)
    return base


# --------------------------------------------------------------------------- #
# M1: Esta PC
# --------------------------------------------------------------------------- #
def test_la_propia_pc_se_reconoce_por_su_mac(db):
    perfil = _svc(db)._profile(_dev(PROPIA, hostname="MARINA-LEGION"), {}, [], [],
                               None, [139, 445], {})
    assert perfil["detected_type"] == "Esta PC"
    assert perfil["confidence"] == 99


def test_la_variante_con_bit_local_tambien_es_esta_pc(db):
    perfil = _svc(db)._profile(_dev(PROPIA_LOCAL), {}, [], [], None, [], {})
    assert perfil["detected_type"] == "Esta PC"


def test_un_equipo_ajeno_no_es_esta_pc(db):
    perfil = _svc(db)._profile(_dev("AA:BB:CC:11:22:33", device_type="Router / Gateway"),
                               {}, [], [], None, [], {})
    assert perfil["detected_type"] != "Esta PC"


def test_reclassify_limpia_un_registro_propio_contaminado():
    """id 39 real: compartia IP con el router y cargo 'Huawei V175' y tipo
    'PC / Servidor Windows'. Reclasificado como propio queda limpio."""
    device = _dev(PROPIA, hostname="MARINA-LEGION", vendor="Intel Corporate")
    sucio = {"detected_name": "MARINA-LEGION", "manufacturer": "Huawei", "model": "V175",
             "detected_type": "PC / Servidor Windows", "confidence": 78,
             "evidence": [{"kind": "manufacturer", "source": "HTTP 80", "value": "Huawei",
                           "confidence": 60}], "services": [], "open_ports": [80]}
    limpio = reclassify_profile(device, sucio, own_macs=OWN)
    assert limpio["detected_type"] == "Esta PC"
    assert limpio["model"] is None
    assert (limpio["manufacturer"] or "") != "Huawei"


def test_self_profile_conserva_el_nombre_del_equipo():
    p = self_profile(_dev(PROPIA, custom_name="PC de Marina", vendor="Intel Corporate"))
    assert p["detected_name"] == "PC de Marina"
    assert p["detected_type"] == "Esta PC"


# --------------------------------------------------------------------------- #
# M3: el router es la puerta de enlace, no su fabricante
# --------------------------------------------------------------------------- #
def test_el_router_es_puerta_de_enlace(db):
    """device_type 'Router / Gateway' + marca por HTTP: gana la puerta de enlace."""
    device = _dev("1C:E6:39:D0:01:4E", ip="192.168.12.1", device_type="Router / Gateway",
                  vendor="HUAWEI TECHNOLOGIES CO.,LTD")
    web = {"observations": [{"kind": "manufacturer", "value": "Huawei",
                             "confidence": 60, "source": "HTTP 80"}]}
    perfil = _svc(db)._profile(device, {}, [], [], None, [80], {}, web)
    assert perfil["detected_type"] == "Router / Gateway"


def test_un_tv_airplay_que_es_gateway_no_se_vuelve_router(db):
    """id 134 real: un TV TCL que hace de grupo Wi-Fi Direct es gateway de su
    rango, pero su servicio AirPlay (82) manda sobre la puerta de enlace (80)."""
    device = _dev("A0:C9:A0:00:11:22", ip="192.168.49.1", device_type="Router / Gateway")
    perfil = _svc(db)._profile(device, {"services": [{"name": "_airplay._tcp", "port": 7000}]},
                               [], [], None, [7000], {})
    assert perfil["detected_type"] != "Router / Gateway"


def test_sin_gateway_un_equipo_de_red_normal_no_sube_a_85(db):
    """Control: la etiqueta OUI de un equipo de red que NO es gateway sigue en 50."""
    cands = isv._derived_type_candidates(
        _dev("AA:BB:CC:11:22:33", vendor="TP-Link"), None, None, None, None, [], [])
    red = [c for c in cands if "TP-Link" in c[1]]
    assert red and red[0][0] == 50


def test_esta_pc_se_llama_como_la_pc_aunque_su_dns_este_contaminado(monkeypatch):
    """Base real: el registro de esta PC (id 39) guardo como hostname 'cmcc.wifi',
    el DNS del router, cuando el fallo H1 la anoto en la IP del router. Su nombre
    visible debe ser el de esta computadora, no ese DNS ajeno."""
    from api.routers.devices import visible_name
    monkeypatch.setattr(isv, "_nombre_de_esta_pc", lambda: "MARINA_LEGION")
    device = _dev(PROPIA, hostname="cmcc.wifi", vendor="Intel Corporate")
    perfil = self_profile(device)
    assert perfil["detected_name"] == "MARINA_LEGION"
    assert visible_name(device, perfil) == "MARINA_LEGION"


def test_el_nombre_que_le_pusiste_a_tu_pc_manda(monkeypatch):
    from api.routers.devices import visible_name
    monkeypatch.setattr(isv, "_nombre_de_esta_pc", lambda: "MARINA_LEGION")
    device = _dev(PROPIA, hostname="cmcc.wifi", custom_name="Mi portátil")
    assert visible_name(device, self_profile(device)) == "Mi portátil"
