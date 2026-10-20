"""Tests de resolucion de fabricante por OUI."""
from agent.oui import (
    OUILookup, is_locally_administered, normalize_mac, oui_prefix, shared_lookup,
)


def test_normalize_mac_variants():
    assert normalize_mac("b8-27-eb-11-22-33") == "B8:27:EB:11:22:33"
    assert normalize_mac("b827eb112233") == "B8:27:EB:11:22:33"
    assert normalize_mac("B8:27:EB:11:22:33") == "B8:27:EB:11:22:33"


def test_oui_prefix():
    assert oui_prefix("b8:27:eb:11:22:33") == "B827EB"


def test_locally_administered_bit():
    # bit U/L (2do bit menos significativo del primer octeto)
    assert is_locally_administered("02:00:00:00:00:00") is True
    assert is_locally_administered("FA:11:22:33:44:55") is True
    assert is_locally_administered("B8:27:EB:00:00:00") is False


def test_shared_lookup_real_vendor():
    oui = shared_lookup()
    assert oui.size > 30000  # base IEEE real cargada
    assert "Raspberry Pi" in (oui.lookup("B8:27:EB:11:22:33") or "")
    assert "Cisco" in (oui.lookup("FC:FB:FB:00:00:00") or "")


def test_lookup_random_mac_message():
    oui = shared_lookup()
    # MAC localmente administrada no está en el registro -> mensaje de aleatoria
    assert "aleatoria" in (oui.lookup("FA:11:22:33:44:55") or "").lower()


def test_lookup_unknown_returns_none(tmp_path):
    # Con un CSV vacío, un OUI global desconocido devuelve None
    p = tmp_path / "oui.csv"
    p.write_text("oui,vendor\n", encoding="utf-8")
    empty = OUILookup(p).load()
    assert empty.lookup("B8:27:EB:00:00:00") is None


# --------------------------------------------------------------------------- #
# Prefijo de longitud variable (MA-M /28 y MA-S /36) con la base que ya trae
# scapy, sin descargar nada. Antes el OUI solo miraba 24 bits, asi que los
# bloques cedidos a sub-fabricantes salian como "IEEE Registration Authority".
# --------------------------------------------------------------------------- #
def test_prefijo_de_36_bits_gana_a_la_autoridad_ieee():
    """00:1B:C5:00:00/36 es de Converging Systems, pero 001BC5 (24 bits) figura
    como 'IEEE Registration Authority' en el CSV. Debe ganar el prefijo largo."""
    oui = shared_lookup()
    assert "IEEE Registration" in (oui.lookup("00:1B:C5:FF:FF:FF") or ""), (
        "sin sub-bloque asignado, 001BC5 sigue siendo de la autoridad... (control)")
    v = oui.lookup("00:1B:C5:00:0F:FF")
    assert v and "Converging" in v, v


def test_prefijo_de_28_bits_gana_a_la_autoridad_ieee():
    oui = shared_lookup()
    v = oui.lookup("00:55:DA:00:AB:CD")
    assert v and "Shinko" in v, v
    # Un MAC bajo 0055DA pero sin sub-bloque /28 asignado: se queda en 24 bits.
    assert "IEEE Registration" in (oui.lookup("00:55:DA:F0:12:34") or "")


def test_la_marca_corta_de_un_fabricante_de_prefijo_largo():
    from agent.oui import short_vendor
    assert short_vendor(shared_lookup().lookup("00:1B:C5:00:0F:FF")) == "Converging"


def test_un_oui_de_24_bits_normal_sigue_resolviendo():
    oui = shared_lookup()
    assert "Raspberry Pi" in (oui.lookup("B8:27:EB:11:22:33") or "")
    assert "Cisco" in (oui.lookup("FC:FB:FB:00:00:00") or "")


def test_size_sigue_contando_los_24_bits():
    assert shared_lookup().size > 30000


def test_mac_aleatoria_no_consulta_el_prefijo_largo():
    oui = shared_lookup()
    assert "aleatoria" in (oui.lookup("FA:11:22:33:44:55") or "").lower()
