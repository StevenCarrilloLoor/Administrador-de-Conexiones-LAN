"""La lista de fabricantes se rehace con las tres de la IEEE, y una descarga mala no la estropea."""
import importlib.util
from pathlib import Path

import pytest

from agent.oui import OUILookup, shared_lookup

RUTA = Path(__file__).resolve().parents[1] / "tools" / "actualizar_fabricantes.py"
_spec = importlib.util.spec_from_file_location("actualizar_fabricantes", RUTA)
af = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(af)

CABECERA = "Registry,Assignment,Organization Name,Organization Address\n"


@pytest.fixture
def carpeta(tmp_path):
    (tmp_path / "mal.csv").write_text(
        CABECERA + 'MA-L,A4C138,"Telink Semiconductor CO.，LTD","No.1, Calle Falsa"\n'
        "MA-L,080030,CERN,x\nMA-L,080030,NETWORK RESEARCH CORPORATION,x\nMA-L,00006C,Private,\n", encoding="utf-8")
    (tmp_path / "mam.csv").write_text(CABECERA + "MA-M,C85CE27,SYNERGY  SYSTEMS,x\n", encoding="utf-8")
    (tmp_path / "mas.csv").write_text(CABECERA + "MA-S,8C1F64AFA,DATA DEVICES,x\n", encoding="utf-8")
    destino = tmp_path / "oui.csv"
    destino.write_text("oui,vendor\n080030,NETWORK RESEARCH CORPORATION\n", encoding="utf-8")
    return tmp_path, destino


def test_se_juntan_las_tres_y_se_usan(carpeta, capsys):
    origen, destino = carpeta
    assert af.main([str(origen)], destino) == 0 and "4 prefijos (3 nuevos" in capsys.readouterr().out
    tabla = af.leer_actual(destino)
    assert tabla == {"080030": "NETWORK RESEARCH CORPORATION", "A4C138": "Telink Semiconductor CO.,LTD",
                     "C85CE27": "SYNERGY SYSTEMS", "8C1F64AFA": "DATA DEVICES"}
    fab = OUILookup(destino).load()
    assert fab.lookup("C8:5C:E2:70:00:01") == "SYNERGY SYSTEMS"
    assert fab.lookup("8C:1F:64:AF:A0:01") == "DATA DEVICES"
    assert fab.lookup("A4:C1:38:00:00:01") == "Telink Semiconductor CO.,LTD"


@pytest.mark.parametrize("archivo,texto", [
    ("mal.csv", "<html><title>Request Rejected</title></html>"), ("mam.csv", CABECERA),
    ("mas.csv", CABECERA + "MA-S,8C1F64,Corto,x\n"), ("mas.csv", CABECERA + "MA-L,8C1F64AFA,Otra lista,x\n"),
    ("mas.csv", None)])
def test_una_descarga_mala_no_toca_la_que_hay(carpeta, archivo, texto):
    """La IEEE contesta a veces con una página de rechazo y código 418."""
    origen, destino = carpeta
    antes = destino.read_bytes()
    if texto is None:
        (origen / archivo).unlink()
    else:
        (origen / archivo).write_text(texto, encoding="utf-8")
    assert af.main([str(origen)], destino) == 1
    assert destino.read_bytes() == antes and not list(origen.glob("*.tmp"))


def test_una_lista_cortada_no_sustituye_a_la_entera(carpeta):
    origen, destino = carpeta
    destino.write_text("oui,vendor\n" + "".join(f"{n:06X},Marca {n}\n" for n in range(100)), encoding="utf-8")
    antes = destino.read_bytes()
    assert af.main([str(origen)], destino) == 1 and destino.read_bytes() == antes


def test_private_no_es_un_fabricante(repos):
    from agent.oui import _cargar_manuf
    assert not [v for t in _cargar_manuf() for v in t.values() if v.casefold() == "private"]
    # A quien ya se guardó así se le cambia en cuanto se sabe quién es.
    ver = lambda v: repos["dev"].upsert_seen("00:00:6C:00:00:01", "192.168.1.9", None, v, None, False)  # noqa: E731
    i = ver("Private").device_id
    ver(None)
    assert repos["dev"].get(i)["vendor"] is None
    ver("Schneider Electric")
    ver("Otro")
    assert repos["dev"].get(i)["vendor"] == "Schneider Electric"


def test_la_lista_de_la_app_es_la_oficial_de_diciembre():
    tabla = af.leer_actual(af.DESTINO)
    largos = {n: sum(len(p) == n for p in tabla) for n in (6, 7, 9)}
    assert largos[6] > 40_000 and largos[7] > 6_500 and largos[9] > 7_000
    assert not [v for v in tabla.values() if v.casefold() == "private" or not v]
    assert shared_lookup().size > 55_000
