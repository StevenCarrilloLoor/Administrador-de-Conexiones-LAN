"""API de identidad (v7): corregir tipo/dueno/confianza, explicar y adoptar.

Del informe de utilidad (02): el tipo solo se podia "corregir" poniendolo en el
nombre, y al rotar la MAC privada el dueno tenia que volver a etiquetar el mismo
movil ("IPHONE MARINA" x4 en la base real).
"""
from __future__ import annotations

import api.routers.devices as devices_router


async def test_patch_fija_tipo_dueno_y_confianza(client, app, seed):
    dev = seed(app, mac="AA:00:00:00:07:01", ip="10.0.7.1").device_id
    r = await client.patch(f"/api/devices/{dev}",
                           json={"custom_type": "Impresora", "owner": "Ana", "trust": "casa"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["custom_type"] == "Impresora" and body["owner"] == "Ana"
    assert body["trust"] == "casa"
    # El tipo elegido manda sobre el detectado.
    assert body["effective_type"] == "Impresora"
    # Elegir el tipo NO cambia el nombre.
    assert body["custom_name"] is None


async def test_trust_fuera_de_la_lista_queda_sin_revisar(client, app, seed):
    dev = seed(app, mac="AA:00:00:00:07:02", ip="10.0.7.2").device_id
    r = await client.patch(f"/api/devices/{dev}", json={"trust": "jefe"})
    assert r.status_code == 200 and r.json()["trust"] is None


async def test_vaciar_quita_el_tipo(client, app, seed):
    dev = seed(app, mac="AA:00:00:00:07:03", ip="10.0.7.3").device_id
    await client.patch(f"/api/devices/{dev}", json={"custom_type": "TV"})
    r = await client.patch(f"/api/devices/{dev}", json={"custom_type": ""})
    assert r.json()["custom_type"] is None


async def test_la_salida_explica_el_origen_del_nombre(client, app, seed):
    dev = seed(app, mac="AA:00:00:00:07:04", ip="10.0.7.4", hostname=None).device_id
    lista = (await client.get("/api/devices")).json()
    fila = next(d for d in lista if d["id"] == dev)
    assert fila["name_source"] == "deducido"
    await client.patch(f"/api/devices/{dev}", json={"custom_name": "Tele del salon"})
    fila = (await client.get(f"/api/devices/{dev}")).json()
    assert fila["name_source"] == "tuyo"


async def test_mac_privada_sin_senales_dice_por_que_y_que_hacer(client, app, seed):
    dev = seed(app, mac="DA:00:00:00:07:05", ip="10.0.7.5", hostname=None,
               vendor="MAC aleatoria / localmente administrada", dtype=None,
               random_mac=True).device_id
    fila = (await client.get(f"/api/devices/{dev}")).json()
    assert fila["unknown_reason"] == "mac_privada_sin_senales"
    assert fila["next_step"].startswith("Tiene dirección cambiante: no dice su marca ni qué es.")
    # Elegir el tipo en el editor (sin nombre) ya lo identifica: sale de
    # «Sin identificar» y deja de pedir que se le ponga nombre.
    r = await client.patch(f"/api/devices/{dev}", json={"custom_type": "Cámara"})
    assert r.json()["unknown_reason"] is None and r.json()["next_step"] is None


async def test_adoptar_con_vinculo_fuerte_copia_la_etiqueta(client, app, seed, monkeypatch):
    viejo = seed(app, mac="DA:00:00:00:07:10", ip="10.0.7.10", random_mac=True).device_id
    nuevo = seed(app, mac="DA:00:00:00:07:11", ip="10.0.7.11", random_mac=True).device_id
    await client.patch(f"/api/devices/{viejo}",
                       json={"custom_name": "IPHONE MARINA", "device_group": "Telefonos",
                             "owner": "Steven", "trust": "mio"})
    monkeypatch.setattr(devices_router, "_related_confidence", lambda rows, p, a, b: 90)
    r = await client.post(f"/api/devices/{nuevo}/adopt?from_id={viejo}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["custom_name"] == "IPHONE MARINA" and body["device_group"] == "Telefonos"
    assert body["owner"] == "Steven" and body["trust"] == "mio"


async def test_adoptar_no_borra_lo_que_el_origen_no_tiene(client, app, seed, monkeypatch):
    # Revisor en contexto limpio (MEDIDO): el registro viejo solo tenia «Es mio»;
    # el nuevo se llamaba «Movil de Ana» con la nota «salon». Adoptar copiaba los
    # vacios del origen y borraba el nombre y la nota del destino.
    viejo = seed(app, mac="DA:00:00:00:07:12", ip="10.0.7.12", random_mac=True).device_id
    nuevo = seed(app, mac="DA:00:00:00:07:13", ip="10.0.7.13", random_mac=True).device_id
    await client.patch(f"/api/devices/{viejo}", json={"trust": "mio"})
    await client.patch(f"/api/devices/{nuevo}",
                       json={"custom_name": "Movil de Ana", "notes": "salon", "owner": "Ana"})
    monkeypatch.setattr(devices_router, "_related_confidence", lambda rows, p, a, b: 92)
    r = await client.post(f"/api/devices/{nuevo}/adopt?from_id={viejo}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["trust"] == "mio"                       # lo que el origen SI tiene se copia
    assert body["custom_name"] == "Movil de Ana"        # lo que no tiene, no se borra
    assert body["notes"] == "salon" and body["owner"] == "Ana"


async def test_adoptar_con_vinculo_debil_da_409(client, app, seed, monkeypatch):
    a = seed(app, mac="DA:00:00:00:07:20", ip="10.0.7.20", random_mac=True).device_id
    b = seed(app, mac="DA:00:00:00:07:21", ip="10.0.7.21", random_mac=True).device_id
    await client.patch(f"/api/devices/{a}", json={"custom_name": "Telefono X"})
    monkeypatch.setattr(devices_router, "_related_confidence", lambda rows, p, x, y: 66)
    r = await client.post(f"/api/devices/{b}/adopt?from_id={a}")
    assert r.status_code == 409
    assert (await client.get(f"/api/devices/{b}")).json()["custom_name"] is None


async def test_adoptar_sin_vinculo_real_da_409(client, app, seed):
    """Sin parchear: dos equipos sin nada en comun no se unen."""
    a = seed(app, mac="AA:00:00:00:07:30", ip="10.0.7.30").device_id
    b = seed(app, mac="BB:00:00:00:07:31", ip="10.0.7.31").device_id
    r = await client.post(f"/api/devices/{b}/adopt?from_id={a}")
    assert r.status_code == 409


async def test_adoptarse_a_si_mismo_da_400(client, app, seed):
    a = seed(app, mac="AA:00:00:00:07:40", ip="10.0.7.40").device_id
    assert (await client.post(f"/api/devices/{a}/adopt?from_id={a}")).status_code == 400


# --------------------------------------------------------------------------- #
# Titulo deducido de una MAC privada (lienzo «Identidad de cada equipo»)
# --------------------------------------------------------------------------- #
from api.routers.devices import display_name as _display_name

_MAC_PRIVADA = "MAC aleatoria / localmente administrada"


def test_mac_privada_con_tipo_usa_la_categoria_no_la_jerga():
    fila = {"mac": "9E:8B:FB:00:00:35", "ip": "192.168.12.35", "vendor": _MAC_PRIVADA,
            "is_random_mac": 1, "custom_name": None, "hostname": None}
    perfil = {"detected_type": "Apple (iPhone/iPad probable)"}
    assert _display_name(fila, perfil) == "Teléfono · .35"


def test_mac_privada_sin_nada_es_sin_identificar():
    fila = {"mac": "B2:4D:48:00:00:26", "ip": "192.168.12.26", "vendor": _MAC_PRIVADA,
            "is_random_mac": 1, "custom_name": None, "hostname": None}
    assert _display_name(fila, {}) == "Sin identificar · .26"


def test_los_titulos_con_marca_real_no_cambian():
    camara = {"mac": "24:48:45:00:00:10", "ip": "192.168.12.10", "vendor": "Hangzhou Hikvision",
              "custom_name": None, "hostname": None}
    assert _display_name(camara, {"detected_type": "Camara IP"}) == "Hikvision · Cámara IP · .10"
    huawei = {"mac": "4C:D6:29:00:00:03", "ip": "192.168.12.3", "vendor": "HUAWEI TECHNOLOGIES",
              "custom_name": None, "hostname": None}
    assert _display_name(huawei, {"detected_type": "Huawei (movil/red)"}) == "Huawei · .3"


async def test_status_dice_si_la_escucha_pasiva_esta_activa(client):
    cuerpo = (await client.get("/api/status")).json()
    assert cuerpo["config"]["passive_dhcp"] is False


async def test_la_api_traduce_la_fuente_de_cada_evidencia(client, app, seed):
    dev = seed(app, mac="AA:00:00:00:07:50", ip="10.0.7.50").device_id
    app.state.profile_repo.upsert(
        dev, manufacturer="Huawei", confidence=94,
        evidence=[{"kind": "manufacturer", "source": "HTTP 80", "value": "Huawei", "confidence": 94}])
    ev = (await client.get(f"/api/devices/{dev}")).json()["identity_evidence"][0]
    assert ev["source"] == "HTTP 80"                     # el dato original no cambia
    assert ev["source_llana"] == "su página web" and ev["grupo"] == "vio"
