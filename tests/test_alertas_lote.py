"""Marcado masivo de alertas y nombres legibles de dispositivo.

Contexto: una red real acumulo 131 alertas sin leer. Marcarlas de una en una
suponia 131 peticiones HTTP y 131 transacciones, y el panel dejaba de servir.
"""
import pytest

from agent.oui import short_vendor
from api.routers.devices import display_name


# --------------------------------------------------------------------------- #
# Marcado masivo
# --------------------------------------------------------------------------- #
async def test_marcar_todas_las_alertas_de_una_vez(client, app):
    for indice in range(30):
        app.state.alert_repo.add("new_device", f"aviso {indice}", severity="info")
    assert app.state.alert_repo.unack_count() == 30

    r = await client.post("/api/alerts/ack", json={})

    assert r.status_code == 200
    assert r.json()["acknowledged"] == 30
    assert app.state.alert_repo.unack_count() == 0


async def test_marcar_solo_un_grupo_de_alertas(client, app, seed):
    """El panel agrupa por equipo: marcar un grupo no puede tocar a los demas."""
    uno = seed(app, mac="AA:BB:CC:00:00:01", ip="192.168.1.10").device_id
    otro = seed(app, mac="AA:BB:CC:00:00:02", ip="192.168.1.11").device_id
    ids_uno = [app.state.alert_repo.add("new_device", f"a{i}", device_id=uno)
               for i in range(4)]
    app.state.alert_repo.add("new_device", "otro equipo", device_id=otro)

    r = await client.post("/api/alerts/ack", json={"alert_ids": ids_uno})

    assert r.json()["acknowledged"] == 4
    assert app.state.alert_repo.unack_count() == 1


async def test_marcar_por_tipo_de_alerta(client, app):
    for indice in range(3):
        app.state.alert_repo.add("new_device", f"nuevo {indice}")
    app.state.alert_repo.add("device_down", "se cayo el vigilado")

    r = await client.post("/api/alerts/ack", json={"alert_type": "new_device"})

    assert r.json()["acknowledged"] == 3
    assert app.state.alert_repo.unack_count() == 1


async def test_marcar_lo_ya_marcado_no_cuenta_dos_veces(client, app):
    app.state.alert_repo.add("new_device", "unica")
    assert (await client.post("/api/alerts/ack", json={})).json()["acknowledged"] == 1
    assert (await client.post("/api/alerts/ack", json={})).json()["acknowledged"] == 0


async def test_marcar_una_lista_vacia_no_marca_nada(client, app):
    """Una seleccion vacia NO puede interpretarse como 'todas'."""
    app.state.alert_repo.add("new_device", "no tocar")
    r = await client.post("/api/alerts/ack", json={"alert_ids": []})
    assert r.json()["acknowledged"] == 0
    assert app.state.alert_repo.unack_count() == 1


# --------------------------------------------------------------------------- #
# Nombres legibles
# --------------------------------------------------------------------------- #
def test_marca_corta_del_fabricante():
    assert short_vendor("HUAWEI TECHNOLOGIES CO.,LTD") == "Huawei"
    assert short_vendor("Hangzhou Hikvision Digital Technology Co.,Ltd") == "Hikvision"
    assert short_vendor("TP-LINK TECHNOLOGIES CO.,LTD") == "TP-Link"
    assert short_vendor("Tuya Smart Inc") == "Tuya"
    assert short_vendor("MAC aleatoria / localmente administrada") == "MAC aleatoria"
    assert short_vendor(None) is None
    assert short_vendor("") is None


def test_marca_desconocida_se_recorta_sin_ruido_corporativo():
    """Sin marca en la lista, al menos se quita la forma juridica."""
    corto = short_vendor("Fabricante Raro Technologies Co., Ltd")
    assert corto and "Ltd" not in corto and "Technologies" not in corto
    assert len(corto) < len("Fabricante Raro Technologies Co., Ltd")


def test_el_titulo_no_es_la_ip_recortada():
    """Regresion: el titulo era '192.168.100.30 · HUAWEI TECHNOLOGIES CO.,LTD',
    que en la tarjeta se veia como '192.168.100.30...' y no identificaba nada."""
    fila = {"ip": "192.168.100.30", "mac": "A4:16:E7:D0:50:70",
            "vendor": "HUAWEI TECHNOLOGIES CO.,LTD", "device_type": "Router / Gateway",
            "custom_name": None, "hostname": None}
    titulo = display_name(fila)
    assert titulo == "Huawei · Router · .30"
    assert not titulo.startswith("192.168")


def test_el_nombre_manual_manda_sobre_todo():
    fila = {"ip": "192.168.100.30", "mac": "A4:16:E7:D0:50:70", "vendor": "Huawei",
            "device_type": "Router", "custom_name": "Mi router", "hostname": "algo"}
    assert display_name(fila) == "Mi router"


def test_titulo_sin_marca_ni_tipo():
    fila = {"ip": "192.168.100.77", "mac": "04:F4:1C:D0:16:6E", "vendor": None,
            "device_type": None, "custom_name": None, "hostname": None}
    assert display_name(fila) == "Sin identificar · .77"


def test_titulo_sin_ip_cae_a_la_mac():
    fila = {"ip": None, "mac": "04:F4:1C:D0:16:6E", "vendor": None,
            "device_type": None, "custom_name": None, "hostname": None}
    assert display_name(fila) == "04:F4:1C:D0:16:6E"


def test_no_se_repite_la_marca_en_marca_y_tipo():
    """'TP-Link' + 'Red (router/AP TP-Link)' no debe decir TP-Link dos veces."""
    fila = {"ip": "192.168.100.39", "mac": "1C:3B:F3:D0:2E:49",
            "vendor": "TP-LINK TECHNOLOGIES CO.,LTD",
            "device_type": "Red (router/AP TP-Link)", "custom_name": None, "hostname": None}
    titulo = display_name(fila)
    assert titulo.count("TP-Link") <= 1


async def test_la_api_expone_la_marca_corta(client, app, seed):
    seed(app, mac="AA:BB:CC:00:00:07", ip="192.168.1.7",
         vendor="HUAWEI TECHNOLOGIES CO.,LTD", hostname=None)
    equipo = (await client.get("/api/devices")).json()[0]
    assert equipo["vendor_short"] == "Huawei"
    assert equipo["vendor"] == "HUAWEI TECHNOLOGIES CO.,LTD", "el original se conserva"


# --------------------------------------------------------------------------- #
# Marca corta: casos REALES tomados de una red domestica
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("razon_social,esperado", [
    # El registro IEEE antepone muy a menudo la ciudad de la sede, que no
    # identifica al fabricante y desplazaba a la marca fuera del titulo.
    ("Shenzhen Cudy Technology Co., Ltd.", "Cudy"),
    ("SHENZHEN ATEKO PHOTOELECTRICITY CO.,LTD", "Ateko Photoelectricity"),
    ("Hui Zhou Gaoshengda Technology Co.,LTD", "Gaoshengda"),
    ("Zhejiang Dahua Technology Co., Ltd.", "Dahua"),
    ("Hangzhou Hikvision Digital Technology Co.,Ltd.", "Hikvision"),
    ("Shenzhen iComm Semiconductor CO.,LTD", "iComm"),
    # Y los que ya funcionaban, para que no se rompan.
    ("HUAWEI TECHNOLOGIES CO.,LTD", "Huawei"),
    ("TP-LINK TECHNOLOGIES CO.,LTD.", "TP-Link"),
    ("TP-Link Corporation Limited", "TP-Link"),
    ("ASUSTek COMPUTER INC.", "ASUS"),
    ("Amazon Technologies Inc.", "Amazon"),
    ("Sony Interactive Entertainment Inc.", "Sony"),
    ("Lumi United Technology Co., Ltd", "Lumi (Aqara)"),
    ("Tuya Smart Inc.", "Tuya"),
    ("MAC aleatoria / localmente administrada", "MAC aleatoria"),
])
def test_marca_corta_sobre_fabricantes_reales(razon_social, esperado):
    assert short_vendor(razon_social) == esperado


def test_una_ciudad_sola_no_se_queda_en_nada():
    """Si el nombre es solo la ciudad, quitarla dejaria la marca vacia."""
    assert short_vendor("Shenzhen") == "Shenzhen"
    assert short_vendor("Shenzhen Co., Ltd") == "Shenzhen"


def test_la_marca_corta_nunca_empieza_por_una_ciudad_conocida():
    ciudades = ("shenzhen", "hangzhou", "zhejiang", "hui zhou", "dongguan", "beijing")
    muestras = [
        "Shenzhen Cudy Technology Co., Ltd.",
        "SHENZHEN ATEKO PHOTOELECTRICITY CO.,LTD",
        "Hui Zhou Gaoshengda Technology Co.,LTD",
        "Zhejiang Dahua Technology Co., Ltd.",
        "Dongguan Wilder Technology Co., Ltd",
        "Beijing Xiaomi Mobile Software Co., Ltd",
    ]
    for razon in muestras:
        corto = short_vendor(razon) or ""
        assert not corto.lower().startswith(ciudades), f"{razon} -> {corto}"
