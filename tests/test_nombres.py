"""Un equipo se llama igual en la lista y en los avisos (agent/nombres.py). Todo inventado y sin red."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import nombres
from agent.device_events import BlockedReturns, avisar_conflicto
from agent.discovery import DiscoveredDevice
from agent.scanner_service import ScannerService, _etiqueta_legible
from agent.watch_guard import WatchGuard
from api.routers import devices
from db.repositories import AlertRepository, DeviceProfileRepository, DeviceRepository, iso

AHORA = datetime(2026, 5, 20, 15, 0, tzinfo=timezone.utc)
MAC = "A4:00:00:00:00:30"
XIAOMI, TPLINK = "Xiaomi Communications Co Ltd", "TP-LINK TECHNOLOGIES CO.,LTD."
CAJA_DE_TELE = {"detected_type": "TV / Streaming (Android/Google TV)", "confidence": 90}


@pytest.fixture
def con_equipo(db):
    def pon(mac=MAC, ip="192.168.1.35", hostname="android-3", vendor=XIAOMI, tipo="Telefono (Android)", perfil=None, visto=AHORA):
        repo = DeviceRepository(db)
        i = repo.upsert_seen(mac=mac, ip=ip, hostname=hostname, vendor=vendor, device_type=tipo,
                             is_random_mac=vendor.startswith("MAC aleatoria"), seen_at=visto).device_id
        if perfil:
            DeviceProfileRepository(db).upsert(i, identified_at=AHORA, **perfil)
        return repo.get(i)
    return pon


@pytest.mark.parametrize("fila, perfil, nombre", [
    ({"hostname": "android-3", "vendor": XIAOMI, "device_type": "Telefono (Android)"}, {}, "Xiaomi · Teléfono · .35"),
    ({"hostname": "android-1f2e3d4c5b6a", "vendor": "MAC aleatoria (privada)", "device_type": "Movil (MAC aleatoria/privada)"}, {},
     "Teléfono · .35"),
    ({"hostname": "cmcc.wifi", "vendor": TPLINK, "device_type": "Red (router/AP TP-Link)"}, {}, "TP-Link · Router · .35"),
    ({"hostname": "android-3", "vendor": XIAOMI, "device_type": "Telefono (Android)"}, CAJA_DE_TELE, "Xiaomi · TV · .35"),
    ({"hostname": None, "vendor": None, "device_type": None}, {}, "Sin identificar · .35"),
    ({"hostname": "Movil-de-Ana", "vendor": XIAOMI}, {}, "Movil-de-Ana"),
    ({"hostname": "Movil-de-Ana", "vendor": XIAOMI, "custom_name": "El de Ana"}, {}, "El de Ana"),
])
def test_como_se_llama(fila, perfil, nombre):
    assert nombres.visible_name({"mac": MAC, "ip": "192.168.1.35", **fila}, perfil) == nombre


def test_de_quien_no_consta_ni_la_direccion_se_da_la_mac(db):
    assert nombres.nombre_de(db, {"mac": MAC}) == MAC


def test_la_lista_y_los_avisos_usan_la_misma_funcion():
    assert devices.visible_name is nombres.visible_name and devices.display_name is nombres.display_name


@pytest.mark.parametrize("nombre", ["android-3", "localhost"])
def test_el_aviso_de_equipo_nuevo_tampoco_dice_android_3(nombre):
    def etiqueta(**kw):
        return _etiqueta_legible(DiscoveredDevice(**{"ip": "192.168.1.50", "mac": MAC, "vendor": XIAOMI, "hostname": nombre,
                                                     "iface": "x", **kw}))
    assert etiqueta() == "Xiaomi" and etiqueta(hostname="Movil-de-Ana") == "Movil-de-Ana"


def test_el_bloqueado_que_vuelve_se_llama_como_en_la_lista(db, con_equipo):
    vendor = "MAC aleatoria (privada)"
    antiguo = con_equipo(mac="DA:11:22:33:44:55", vendor=vendor, visto=AHORA - timedelta(days=9))
    nuevo = con_equipo(mac="DA:11:22:33:44:99", ip="192.168.1.36", vendor=vendor)
    with db.connect() as c:
        c.execute("UPDATE devices SET is_blocked = 1 WHERE id = ?", (antiguo["id"],))
    avisos = []
    BlockedReturns(db, notify=lambda _t, m: avisos.append(m), now=lambda: AHORA,
                   related=lambda _f, _p: [{"confidence": 95, "device_ids": [antiguo["id"], nuevo["id"]]}]).revisar()
    assert len(avisos) == 1 and avisos[0].startswith("'Teléfono · .35', que tienes bloqueado")


def test_un_vigilado_se_llama_igual_al_irse_y_al_volver(db, con_equipo):
    """El de caída usaba el tipo de la fila y el de vuelta, el del perfil: «Xiaomi · Móvil» y luego «Xiaomi · TV»."""
    f = con_equipo(perfil=CAJA_DE_TELE, visto=AHORA - timedelta(minutes=9))
    with db.connect() as c:
        c.execute("UPDATE devices SET is_watched = 1")
    repo, alertas = DeviceRepository(db), AlertRepository(db)
    ciclo = SimpleNamespace(now=AHORA, down_alerted={}, suppressed_flaps=0, notifications=[], pending_down={
        MAC: {"device_id": f["id"], "mac": MAC, "confirmed_at": AHORA - timedelta(minutes=5), "last_seen": None}})
    yo = SimpleNamespace(down_grace=60, down_rearm=600, _device_observable=lambda *_: True)
    ScannerService._process_down_alerts(yo, SimpleNamespace(alerts=alertas, devices=repo), ciclo, set(), {MAC: repo.get(f["id"])})
    with db.connect() as c:
        _, vuelta = WatchGuard(local_tz=timezone.utc).evaluar(
            c, alertas, now=AHORA + timedelta(minutes=4), vistos={MAC}, en_linea=set(), pendientes=(), avisados=(),
            tras_hueco=False, demostrable=lambda _f: True)
    assert "'Xiaomi · TV · .35'" in ciclo.notifications[0][1] and vuelta[0][1].startswith("'Xiaomi · TV · .35'")


def test_dos_con_la_misma_direccion_se_llaman_como_en_la_lista(db, con_equipo):
    a = con_equipo(perfil=CAJA_DE_TELE)
    with db.connect() as c:
        texto = avisar_conflicto(AlertRepository(db), c, a["ip"], a, {"mac": "A4:00:00:00:00:31"}, AHORA)
    assert f"'Xiaomi · TV · .35' ({MAC}) y 'A4:00:00:00:00:31'" in texto and iso(AHORA)


def test_nadie_usa_el_nombre_de_red_a_secas():
    """Seis sitios lo hacían, y el aviso decía «android-3» de un equipo que la lista llamaba «Xiaomi»."""
    raiz = Path(nombres.__file__).parent.parent
    mirados = [p for d in ("agent", "api") for p in (raiz / d).rglob("*.py") if p.name not in ("identity_service.py", "nombres.py")]
    a_secas = re.compile(r"""custom_name["'\])]+\s+or\s+(?!\w*(?:nombre_de_red|usable_hostname)\()[^\n]{0,60}?["']hostname""")
    for ejemplo in ('d.get("custom_name") or d.get("hostname") or mac', 'f[a].get("custom_name") or f[a].get("hostname")',
                    'f["custom_name"] or f["hostname"]'):
        assert a_secas.search(ejemplo)
    assert len(mirados) > 60 and [p.name for p in mirados if a_secas.search(p.read_text(encoding="utf-8"))] == []
