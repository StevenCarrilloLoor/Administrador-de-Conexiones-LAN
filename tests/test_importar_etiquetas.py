"""Exportacion para Excel e importacion de nombres, grupos y notas desde CSV."""
import base64
import csv
import io
from pathlib import Path

import pytest


def _b64(texto: str, encoding: str = "utf-8") -> str:
    return base64.b64encode(texto.encode(encoding)).decode("ascii")


def _equipo(app, mac, ip, **meta):
    dev = app.state.device_repo.upsert_seen(mac, ip, None, None, None, False).device_id
    if meta:
        app.state.device_repo.update_meta(dev, **meta)
    return dev


async def _importar(client, texto, *, apply=False, encoding="utf-8"):
    return await client.post("/api/import/labels",
                             json={"content_b64": _b64(texto, encoding), "apply": apply})


# --------------------------------------------------------------------------- #
# Exportacion para Excel
# --------------------------------------------------------------------------- #
async def test_la_exportacion_para_excel_usa_punto_y_coma_bom_y_coma_decimal(client, app):
    dev = _equipo(app, "AA:00:00:00:01:01", "10.0.1.1", custom_name="Tele del salón")
    app.state.metric_repo.add(dev, reachable=True, latency_ms=12.5, packet_loss_pct=0.0)
    r = await client.get("/api/export/devices.csv?excel=1")
    assert r.status_code == 200
    assert 'filename="dispositivos_excel.csv"' in r.headers["content-disposition"]
    crudo = r.content
    assert crudo.startswith(b"\xef\xbb\xbf"), "sin BOM, Excel lee las tildes como Windows-1252"
    filas = list(csv.DictReader(io.StringIO(crudo.decode("utf-8-sig")), delimiter=";"))
    fila = next(f for f in filas if f["id"] == str(dev))
    assert fila["custom_name"] == "Tele del salón"
    assert fila["latency_ms"] == "12,5", "Excel en espanol leeria 12.5 como 125 o como fecha"


async def test_la_exportacion_estandar_sigue_con_comas_y_sin_bom(client, app):
    _equipo(app, "AA:00:00:00:01:02", "10.0.1.2", custom_name="Impresora")
    r = await client.get("/api/export/devices.csv")
    assert 'filename="dispositivos.csv"' in r.headers["content-disposition"]
    assert not r.content.startswith(b"\xef\xbb\xbf")
    cabecera = r.text.splitlines()[0]
    assert cabecera.startswith("id,mac,ip,")


async def test_un_nombre_con_forma_de_formula_no_se_ejecuta_en_la_hoja(client, app):
    # Los nombres los publica cada equipo: uno ajeno puede llamarse "=HYPERLINK(...)".
    dev = _equipo(app, "AA:00:00:00:01:03", "10.0.1.3")
    app.state.device_repo.update_meta(dev, custom_name='=HYPERLINK("http://x","clic")')
    for url, sep in (("/api/export/devices.csv?excel=1", ";"), ("/api/export/devices.csv", ",")):
        texto = (await client.get(url)).content.decode("utf-8-sig")
        fila = next(f for f in csv.DictReader(io.StringIO(texto), delimiter=sep)
                    if f["id"] == str(dev))
        assert fila["custom_name"].startswith("'="), url


async def test_eventos_y_presencia_tambien_tienen_variante_excel(client, app):
    dev = _equipo(app, "AA:00:00:00:01:04", "10.0.1.4")
    app.state.event_repo.add(dev, "connected", detail="IP 10.0.1.4")
    ev = await client.get("/api/export/events.csv?excel=1")
    assert ev.content.startswith(b"\xef\xbb\xbf") and "eventos_excel.csv" in ev.headers["content-disposition"]
    assert ev.content.decode("utf-8-sig").splitlines()[0] == "id;device_id;event_type;detail;timestamp"
    pr = await client.get("/api/export/presence.csv?days=7&excel=1")
    assert pr.status_code == 200 and "presencia_7d_excel.csv" in pr.headers["content-disposition"]
    assert pr.content.decode("utf-8-sig").splitlines()[0].startswith("device_id;name;mac;")


# --------------------------------------------------------------------------- #
# Importacion: el caso de uso completo
# --------------------------------------------------------------------------- #
async def test_ida_y_vuelta_por_excel_cambia_solo_lo_editado(client, app, monkeypatch):
    import api.routers.tools as tools
    auditado = []
    monkeypatch.setattr(tools, "audit", lambda accion, **campos: auditado.append((accion, campos)))
    tele = _equipo(app, "AA:00:00:00:02:01", "10.0.2.1", custom_name="Tele")
    nas = _equipo(app, "AA:00:00:00:02:02", "10.0.2.2", device_group="Servidores")
    movil = _equipo(app, "AA:00:00:00:02:03", "10.0.2.3", custom_name="Móvil de Ana")

    # 1) Se descarga la variante Excel y 2) se edita y guarda como lo hace Excel
    #    en espanol con "CSV (delimitado por comas)": punto y coma y Windows-1252.
    texto = (await client.get("/api/export/devices.csv?excel=1")).content.decode("utf-8-sig")
    filas = list(csv.DictReader(io.StringIO(texto), delimiter=";"))
    for fila in filas:
        if fila["id"] == str(tele):
            fila["custom_name"] = "Televisión del salón"
            fila["notes"] = "Debajo de la tele\nSerie: 4K-77"
        if fila["id"] == str(nas):
            fila["device_group"] = ""                     # se quita el grupo
    salida = io.StringIO()
    w = csv.DictWriter(salida, fieldnames=list(filas[0]), delimiter=";")
    w.writeheader()
    w.writerows(filas)

    previa = await _importar(client, salida.getvalue(), encoding="cp1252")
    assert previa.status_code == 200, previa.text
    p = previa.json()
    assert p["applied"] is False and p["updated"] == 0
    assert p["encoding"] == "windows-1252" and p["delimiter"] == ";" and p["key"] == "mac"
    # v7: la exportacion/importacion reconoce ademas el tipo, el dueno y la
    # confianza que elige el usuario (vacios en el export; su ida y vuelta no
    # cambia nada, ver `updated` mas abajo).
    assert p["columns"] == ["custom_name", "device_group", "notes",
                            "custom_type", "owner", "trust"]
    cambios = {c["device_id"]: c["fields"] for c in p["changes"]}
    assert cambios[tele] == {
        "custom_name": {"before": "Tele", "after": "Televisión del salón"},
        "notes": {"before": "", "after": "Debajo de la tele\nSerie: 4K-77"},
    }
    assert cambios[nas] == {"device_group": {"before": "Servidores", "after": ""}}
    assert movil not in cambios and p["unchanged"] == p["rows"] - 2
    assert app.state.device_repo.get(tele)["custom_name"] == "Tele", "la vista previa no guarda"
    assert auditado == []

    hecho = (await _importar(client, salida.getvalue(), apply=True, encoding="cp1252")).json()
    assert hecho["applied"] is True and hecho["updated"] == 2
    assert hecho["message"] == "2 equipo(s) actualizado(s)."
    fila_tele = app.state.device_repo.get(tele)
    assert fila_tele["custom_name"] == "Televisión del salón"
    assert fila_tele["notes"] == "Debajo de la tele\nSerie: 4K-77"
    assert app.state.device_repo.get(nas)["device_group"] is None
    assert app.state.device_repo.get(movil)["custom_name"] == "Móvil de Ana"
    accion, campos = auditado[-1]
    assert accion == "labels_import" and campos["changed"] == 2
    assert "4K-77" not in repr(campos), "el texto de las notas no va a la auditoria"

    # Repetir la importacion ya no cambia nada.
    otra = (await _importar(client, salida.getvalue(), encoding="cp1252")).json()
    assert otra["changes"] == [] and otra["message"].startswith("El archivo coincide")


async def test_solo_se_tocan_las_columnas_que_trae_el_archivo(client, app):
    dev = _equipo(app, "AA:00:00:00:03:01", "10.0.3.1", custom_name="PC", device_group="Casa")
    r = (await _importar(client, "mac,notes\naa-00-00-00-03-01,En el estudio\n", apply=True)).json()
    assert r["columns"] == ["notes"] and r["updated"] == 1
    fila = app.state.device_repo.get(dev)
    assert (fila["custom_name"], fila["device_group"], fila["notes"]) == ("PC", "Casa", "En el estudio")


async def test_cabeceras_en_espanol_y_cruce_por_id(client, app):
    dev = _equipo(app, "AA:00:00:00:03:02", "10.0.3.2")
    r = (await _importar(client, "id;Nombre;Grupo;Notas\n%d;Router;Red;Junto al módem\n" % dev,
                         apply=True)).json()
    assert r["key"] == "id" and r["updated"] == 1
    fila = app.state.device_repo.get(dev)
    assert (fila["custom_name"], fila["device_group"], fila["notes"]) == ("Router", "Red", "Junto al módem")


async def test_la_mac_manda_sobre_el_id_de_otra_instalacion(client, app):
    a = _equipo(app, "AA:00:00:00:03:03", "10.0.3.3")
    b = _equipo(app, "AA:00:00:00:03:04", "10.0.3.4")
    # El id es el de "a" pero la MAC es la de "b": va a "b".
    r = (await _importar(client, f"id,mac,custom_name\n{a},AA:00:00:00:03:04,Cámara\n",
                         apply=True)).json()
    assert [c["device_id"] for c in r["changes"]] == [b]
    assert app.state.device_repo.get(a)["custom_name"] is None
    assert app.state.device_repo.get(b)["custom_name"] == "Cámara"


async def test_filas_problematicas_se_explican_y_no_frenan_al_resto(client, app):
    ok = _equipo(app, "AA:00:00:00:04:01", "10.0.4.1")
    largo = _equipo(app, "AA:00:00:00:04:02", "10.0.4.2", custom_name="Original")
    texto = (
        "mac,custom_name\n"
        "AA:00:00:00:04:01,Bueno\n"            # fila 2
        "no-es-una-mac,X\n"                     # fila 3
        "AA:00:00:00:99:99,Desconocido\n"      # fila 4
        "AA:00:00:00:04:01,Repetido\n"          # fila 5
        f"AA:00:00:00:04:02,{'n' * 121}\n"      # fila 6
        ",Sin clave\n"                          # fila 7
        ",\n"                                   # fila vacia (Excel las deja): se ignora
    )
    r = (await _importar(client, texto, apply=True)).json()
    assert [c["device_id"] for c in r["changes"]] == [ok]
    assert r["not_found"] == [{"row": 4, "key": "AA:00:00:00:99:99"}]
    motivos = {e["row"]: e["reason"] for e in r["errors"]}
    assert motivos[3].startswith("MAC no válida")
    assert motivos[5] == "El equipo ya aparece en la fila 2; se usa esa."
    assert motivos[6] == "El campo nombre supera 120 caracteres."
    assert motivos[7] == "Sin MAC ni id."
    assert app.state.device_repo.get(ok)["custom_name"] == "Bueno"
    assert app.state.device_repo.get(largo)["custom_name"] == "Original"


async def test_deshace_la_proteccion_de_formulas_de_la_exportacion(client, app):
    dev = _equipo(app, "AA:00:00:00:04:03", "10.0.4.3")
    r = (await _importar(client, "mac,custom_name\nAA:00:00:00:04:03,'=Raro\n", apply=True)).json()
    assert r["updated"] == 1 and app.state.device_repo.get(dev)["custom_name"] == "=Raro"


async def test_acepta_utf16_y_utf8_con_bom(client, app):
    dev = _equipo(app, "AA:00:00:00:04:04", "10.0.4.4")
    r = (await _importar(client, "mac\tnotas\nAA:00:00:00:04:04\tñandú\n", encoding="utf-16")).json()
    assert r["encoding"] == "utf-16" and r["delimiter"] == "\t"
    assert r["changes"][0]["fields"]["notes"]["after"] == "ñandú"
    r = (await _importar(client, "﻿mac;notas\nAA:00:00:00:04:04;camión\n")).json()
    assert r["encoding"] == "utf-8" and r["changes"][0]["device_id"] == dev


@pytest.mark.parametrize("contenido, fragmento", [
    (b"PK\x03\x04resto-de-un-zip", "libro de Excel (.xlsx)"),
    (b"ip,hostname\n10.0.0.1,pc\n", "Falta la columna «mac»"),
    (b"mac,ip\nAA:00:00:00:00:01,10.0.0.1\n", "No hay nada que importar"),
    (b"\n\n", "vacío"),
    (b"\x00\x81\x00\x9d", "no parece un CSV"),
])
async def test_archivos_que_no_sirven_se_rechazan_con_un_motivo(client, app, contenido, fragmento):
    r = await client.post("/api/import/labels",
                          json={"content_b64": base64.b64encode(contenido).decode()})
    assert r.status_code == 422 and fragmento in r.json()["detail"]


async def test_base64_invalido_y_archivo_demasiado_grande(client, app):
    r = await client.post("/api/import/labels", json={"content_b64": "esto no es base64!!"})
    assert r.status_code == 422 and "base64" in r.json()["detail"]
    import api.routers.tools as tools
    grande = base64.b64encode(b"mac,notes\n" + b"x" * tools._IMPORT_MAX_BYTES).decode()
    r = await client.post("/api/import/labels", json={"content_b64": grande})
    assert r.status_code in (413, 422)


async def test_un_formulario_de_otra_web_no_puede_importar(client, app):
    # Un POST text/plain es una peticion "simple" que cualquier web podria lanzar
    # contra la app; la importacion exige JSON, que el navegador no envia a otro
    # origen sin permiso CORS (y la app no lo concede).
    dev = _equipo(app, "AA:00:00:00:05:01", "10.0.5.1")
    cuerpo = '{"content_b64": "%s", "apply": true}' % _b64("mac,custom_name\nAA:00:00:00:05:01,Hackeado\n")
    r = await client.post("/api/import/labels", content=cuerpo,
                          headers={"Content-Type": "text/plain"})
    assert r.status_code == 422
    assert app.state.device_repo.get(dev)["custom_name"] is None


def test_la_importacion_se_guarda_entera_o_no_se_guarda(app, monkeypatch):
    repo = app.state.device_repo
    a = _equipo(app, "AA:00:00:00:05:02", "10.0.5.2")
    b = _equipo(app, "AA:00:00:00:05:03", "10.0.5.3")
    original = type(repo)._meta_sets
    llamadas = []

    def falla_en_la_segunda(*args):
        llamadas.append(args)
        if len(llamadas) == 2:
            raise RuntimeError("corte a mitad")
        return original(*args)

    monkeypatch.setattr(type(repo), "_meta_sets", staticmethod(falla_en_la_segunda))
    with pytest.raises(RuntimeError):
        repo.update_meta_many([(a, {"custom_name": "A"}), (b, {"custom_name": "B"})])
    monkeypatch.setattr(type(repo), "_meta_sets", staticmethod(original))
    assert repo.get(a)["custom_name"] is None, "la primera edicion se deshizo"
    assert repo.update_meta_many([(a, {"custom_name": "A"}), (b, {"notes": "nota"})]) == 2
    assert repo.get(a)["custom_name"] == "A" and repo.get(b)["notes"] == "nota"


def test_el_panel_ofrece_excel_e_importa_por_json():
    raiz = Path(__file__).resolve().parents[1] / "dashboard"
    html = (raiz / "index.html").read_text(encoding="utf-8")
    js = (raiz / "app.js").read_text(encoding="utf-8")
    assert 'href="/api/export/devices.csv?excel=1"' in html
    assert 'href="/api/export/devices.csv"' in html, "el CSV estandar sigue a mano"
    assert 'id="import-file"' in html and 'symbol id="i-upload"' in html
    assert 'api("/api/import/labels"' in js and "content_b64" in js
    assert "apply: false" in js and "apply: true" in js, "primero vista previa, luego aplicar"
