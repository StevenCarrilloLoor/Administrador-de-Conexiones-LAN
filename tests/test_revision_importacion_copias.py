"""Correcciones de la revision independiente de la importacion CSV y las copias.

Cada prueba reproduce un defecto confirmado por un verificador (o, en el caso
de Excel, comprobado con el Excel real de la PC del usuario, es-EC).
"""
import base64
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from db.backup import BackupService
from db.database import Database
from db.repositories import DeviceRepository

MEDIODIA = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


def _equipo(app, mac, ip, **meta):
    dev = app.state.device_repo.upsert_seen(mac, ip, None, None, None, False).device_id
    if meta:
        app.state.device_repo.update_meta(dev, **meta)
    return dev


async def _importar(client, texto, **extra):
    cuerpo = {"content_b64": base64.b64encode(texto.encode("utf-8")).decode("ascii"), **extra}
    return await client.post("/api/import/labels", json=cuerpo)


# --------------------------------------------------------------------------- #
# Importacion
# --------------------------------------------------------------------------- #
async def test_aplicar_no_guarda_cambios_que_la_vista_previa_no_enseno(client, app):
    x = _equipo(app, "AA:00:00:00:20:01", "10.0.20.1")
    y = _equipo(app, "AA:00:00:00:20:02", "10.0.20.2")
    texto = "mac;custom_name;notes\nAA:00:00:00:20:01;;\nAA:00:00:00:20:02;Impresora;\n"
    previa = (await _importar(client, texto)).json()
    assert [c["device_id"] for c in previa["changes"]] == [y]

    # Entre la vista previa y "Aplicar", alguien anota algo en X desde otra pestana.
    await client.patch(f"/api/devices/{x}", json={"notes": "n.º de serie 123"})
    r = await _importar(client, texto, apply=True, expected=previa["preview_id"])
    assert r.status_code == 409
    detalle = r.json()["detail"]
    assert "cambió desde la vista previa" in detalle["message"]
    assert {c["device_id"] for c in detalle["report"]["changes"]} == {x, y}
    assert app.state.device_repo.get(x)["notes"] == "n.º de serie 123", "no se borro"
    assert app.state.device_repo.get(y)["custom_name"] is None, "no se aplico nada"

    # Con la huella nueva (lo que el usuario ya ha visto) si se aplica.
    nueva = detalle["report"]["preview_id"]
    hecho = await _importar(client, texto, apply=True, expected=nueva)
    assert hecho.status_code == 200 and hecho.json()["updated"] == 2


async def test_la_huella_no_depende_del_orden_y_sin_expected_se_aplica_como_antes(client, app):
    _equipo(app, "AA:00:00:00:20:03", "10.0.20.3")
    _equipo(app, "AA:00:00:00:20:04", "10.0.20.4")
    a = (await _importar(client, "mac,custom_name\nAA:00:00:00:20:03,A\nAA:00:00:00:20:04,B\n")).json()
    b = (await _importar(client, "mac,custom_name\nAA:00:00:00:20:04,B\nAA:00:00:00:20:03,A\n")).json()
    assert a["preview_id"] == b["preview_id"]
    r = await _importar(client, "mac,custom_name\nAA:00:00:00:20:03,A\n", apply=True)
    assert r.status_code == 200 and r.json()["updated"] == 1


async def test_una_fila_mas_corta_que_la_cabecera_no_borra_lo_que_no_trae(client, app):
    dev = _equipo(app, "AA:00:00:00:21:01", "10.0.21.1", device_group="Salon", notes="Debajo")
    r = (await _importar(client, "mac;nombre;grupo;notas\nAA:00:00:00:21:01;Tele 2\n",
                         apply=True)).json()
    assert r["changes"][0]["fields"] == {"custom_name": {"before": "", "after": "Tele 2"}}
    fila = app.state.device_repo.get(dev)
    assert (fila["custom_name"], fila["device_group"], fila["notes"]) == ("Tele 2", "Salon", "Debajo")
    # Una celda vacia que SI esta en la fila sigue quitando el valor.
    r = (await _importar(client, "mac;grupo\nAA:00:00:00:21:01;\n", apply=True)).json()
    assert r["updated"] == 1 and app.state.device_repo.get(dev)["device_group"] is None


async def test_una_comilla_sin_cerrar_da_un_motivo_y_no_un_500(client, app):
    _equipo(app, "AA:00:00:00:21:02", "10.0.21.2")
    filas = "".join(f"AA:00:00:00:21:02;fila {i}\n" for i in range(7000))
    texto = 'mac;notes\nAA:00:00:00:21:02;"Pulgadas 55\n' + filas
    r = await _importar(client, texto)
    assert r.status_code == 422
    assert "comilla sin cerrar" in r.json()["detail"]


async def test_una_fila_rechazada_no_tapa_a_la_repetida_que_la_corrige(client, app):
    dev = _equipo(app, "AA:00:00:00:21:03", "10.0.21.3")
    texto = f"mac;notes\nAA:00:00:00:21:03;{'y' * 2001}\nAA:00:00:00:21:03;Nueva\n"
    r = (await _importar(client, texto, apply=True)).json()
    assert r["errors"] == [{"row": 2, "reason": "El campo notas supera 2000 caracteres."}]
    assert r["updated"] == 1 and app.state.device_repo.get(dev)["notes"] == "Nueva"


@pytest.mark.parametrize("antes, despues_excel", [
    # Lo que hizo el Excel real de la PC (es-EC) al abrir el CSV y guardarlo.
    ("0991234567", "991234567"),           # un celular de Ecuador pierde el 0
    ("0012345", "12345"),
    ("000", "0"),
    ("123456789012", "1,23457E+11"),
    ("1234567890123456", "1,23457E+15"),
    ("1e5", "1,00E+05"),
    ("12/05", "12-may"),
    ("12-5", "12-may"),
    ("12/05/2026", "12/5/2026"),
    ("2026-10-06", "6/10/2026"),
])
async def test_lo_que_excel_altera_al_guardar_no_se_importa(client, app, antes, despues_excel):
    dev = _equipo(app, "AA:00:00:00:22:01", "10.0.22.1", notes=antes)
    r = (await _importar(client, f"mac;notes\nAA:00:00:00:22:01;{despues_excel}\n",
                         apply=True)).json()
    assert r["changes"] == [] and r["updated"] == 0
    assert r["excel_altered"] == [{"row": 2, "device_id": dev, "field": "notes",
                                   "before": antes, "after": despues_excel}]
    assert app.state.device_repo.get(dev)["notes"] == antes


@pytest.mark.parametrize("antes, despues", [
    # Lo que Excel conserva, y cambios de verdad que se parecen pero no lo son.
    ("12345678901", "12345678902"),
    ("0991234567", "0991234568"),
    ("1.5", "1,5"),
    ("S/N 1234567890123456", "S/N 1,23457E+15"),
    ("", "0991234567"),
    ("Piso 2", "12-may"),
])
async def test_un_cambio_que_no_es_cosa_de_excel_si_se_importa(client, app, antes, despues):
    dev = _equipo(app, "AA:00:00:00:22:02", "10.0.22.2", notes=antes)
    r = (await _importar(client, f"mac;notes\nAA:00:00:00:22:02;{despues}\n", apply=True)).json()
    assert r["excel_altered"] == [] and r["updated"] == 1
    assert app.state.device_repo.get(dev)["notes"] == despues


def test_el_panel_aplica_con_la_huella_y_repinta_el_detalle():
    raiz = Path(__file__).resolve().parents[1] / "dashboard"
    html = (raiz / "index.html").read_text(encoding="utf-8")
    js = (raiz / "app.js").read_text(encoding="utf-8")
    assert '<div id="import-preview" aria-live="polite"></div>' in html, \
        "la region viva no se oculta: si no, el lector de pantalla no la anuncia"
    assert "expected: importHuella" in js
    assert "e.status === 409 && e.detail && e.detail.report" in js
    assert "if (state.drawerId === id) renderDrawerResumen();" in js, "las notas se ven al guardar"
    assert '$("#import-btn").focus();' in js
    assert "excel_altered" in js


# --------------------------------------------------------------------------- #
# Copias de seguridad
# --------------------------------------------------------------------------- #
def _base(carpeta: Path, nombre: str, equipos: int) -> Database:
    db = Database(str(carpeta / nombre))
    db.init()
    for i in range(equipos):
        DeviceRepository(db).upsert_seen(f"AA:00:00:00:30:{i:02X}", f"10.0.30.{i + 1}",
                                         None, None, None, False)
    return db


def _equipos_en(ruta: Path) -> int:
    con = sqlite3.connect(str(ruta))
    try:
        return con.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    finally:
        con.close()


def test_dos_bases_en_la_misma_carpeta_tienen_copias_separadas(tmp_path):
    buena = BackupService(_base(tmp_path, "lanmanager.db", 2), keep=2)
    prueba = BackupService(_base(tmp_path, "verify_tmp.db", 5), keep=1)
    assert prueba.run_if_due(MEDIODIA) is not None
    assert buena.run_if_due(MEDIODIA) is not None, "la de pruebas no ocupa la copia de hoy"
    carpeta = tmp_path / "backups"
    assert _equipos_en(carpeta / "lanmanager-2026-10-06.db") == 2
    assert _equipos_en(carpeta / "verify_tmp-2026-10-06.db") == 5
    assert buena.status()["count"] == 1 and prueba.status()["count"] == 1


def test_con_el_reloj_mal_puesto_no_se_borra_la_copia_recien_hecha(tmp_path):
    svc = BackupService(_base(tmp_path, "lanmanager.db", 1), keep=1)
    carpeta = tmp_path / "backups"
    carpeta.mkdir()
    futura = carpeta / "lanmanager-2027-03-01.db"
    futura.write_bytes(b"de cuando el reloj iba adelantado")
    os.utime(futura, (1_600_000_000, 1_600_000_000))
    estado = svc.run_if_due(MEDIODIA)
    assert (carpeta / "lanmanager-2026-10-06.db").exists()
    assert estado["last"]["file"] == "lanmanager-2026-10-06.db", "la ultima HECHA"
    assert estado["count"] == 1 and not futura.exists()


def test_se_limpian_los_temporales_de_una_copia_cortada_otro_dia(tmp_path):
    svc = BackupService(_base(tmp_path, "lanmanager.db", 1), keep=7)
    carpeta = tmp_path / "backups"
    carpeta.mkdir()
    for nombre in ("lanmanager-2026-10-05.db.tmp", "lanmanager-v5-previa-20261001-101010.db.tmp"):
        (carpeta / nombre).write_bytes(b"a medias")
    ajeno = carpeta / "otra-2026-10-05.db.tmp"
    ajeno.write_bytes(b"de otra base")
    svc.run_if_due(MEDIODIA)
    assert sorted(p.name for p in carpeta.glob("lanmanager-*.tmp")) == []
    assert ajeno.exists(), "los de otra base no se tocan"


def test_la_copia_previa_lleva_el_nombre_de_su_base(tmp_path):
    ruta = tmp_path / "verify_tmp.db"
    vieja = _base(tmp_path, "verify_tmp.db", 1)
    with vieja.connect() as c:
        c.execute("ALTER TABLE devices DROP COLUMN notes")
        c.execute("PRAGMA user_version = 5")
    vieja.close()
    Database(str(ruta)).init()
    assert len(list((tmp_path / "backups").glob("verify_tmp-v5-previa-*.db"))) == 1


def test_el_readme_no_lleva_caracteres_de_control():
    texto = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    raros = [c for c in texto if ord(c) < 32 and c not in "\n\r\t"]
    assert raros == [], "una barra invertida se convirtio en un caracter de control"
    assert "data\\backups\\" in texto
