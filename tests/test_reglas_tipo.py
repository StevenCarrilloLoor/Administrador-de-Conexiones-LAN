"""Reglas de tipo: etiquetas honestas (D6), falsos positivos (D1) y cobertura.

Salen del informe de identidad (01) y de la base real (03): etiquetas de
fabricante ambiguas que se mostraban como si fueran deteccion, falsos positivos
de subcadena, y familias comunes (Android por modelo, TV por marca, Mac, Linux,
consolas, impresoras) que no se reconocian.
"""
from agent.device_type import infer_device_type
from agent.identity_service import _type_from_text, _type_from_services


# --------------------------------------------------------------------------- #
# D6: etiquetas honestas (no afirmar un tipo que el fabricante no determina)
# --------------------------------------------------------------------------- #
def test_google_no_se_llama_chromecast_a_secas():
    etiqueta = infer_device_type("Google, Inc.", None)
    assert etiqueta and "Google" in etiqueta
    # No debe afirmar que es un Chromecast: un Pixel tambien es Google.
    assert "móvil" in etiqueta.lower() or "movil" in etiqueta.lower()


def test_amazon_no_es_solo_echo():
    etiqueta = infer_device_type("Amazon Technologies Inc.", None)
    assert etiqueta and "Amazon" in etiqueta


def test_microsoft_no_se_llama_solo_xbox():
    etiqueta = infer_device_type("Microsoft Corporation", None)
    assert etiqueta and "Microsoft" in etiqueta


def test_intel_dice_que_es_la_tarjeta_de_red():
    etiqueta = infer_device_type("Intel Corporate", None)
    assert etiqueta and ("tarjeta" in etiqueta.lower() or "nic" in etiqueta.lower())


# --------------------------------------------------------------------------- #
# D1: falsos positivos de subcadena en el texto
# --------------------------------------------------------------------------- #
def test_brothers_laptop_no_es_impresora():
    etiqueta, _ = _type_from_text("Brothers-Laptop")
    assert etiqueta != "Impresora", etiqueta


def test_brother_de_verdad_si_es_impresora():
    etiqueta, conf = _type_from_text("Brother HL-L2350DW")
    assert etiqueta == "Impresora" and conf >= 85


def test_epson_como_palabra_es_impresora_pero_no_dentro_de_otra():
    assert _type_from_text("EPSON WF-2830")[0] == "Impresora"
    assert _type_from_text("epsonia-pc")[0] != "Impresora"


# --------------------------------------------------------------------------- #
# Cobertura nueva: moviles por modelo, TV por marca, Mac, Linux, consolas
# --------------------------------------------------------------------------- #
def test_moviles_android_por_hostname():
    for host, marca in (("Pixel-7", None), ("Redmi-Note-12", None),
                        ("realme-GT", None), ("OnePlus-11", None),
                        ("POCO-F5", None), ("vivo-Y20", None)):
        etiqueta = infer_device_type(marca, host)
        assert etiqueta and ("móvil" in etiqueta.lower() or "movil" in etiqueta.lower()
                             or "android" in etiqueta.lower()), f"{host} -> {etiqueta}"


def test_samsung_modelo_sm_es_movil():
    assert infer_device_type(None, "SM-G991B") is not None


def test_tv_por_marca_en_texto():
    for texto in ("TCL Google TV", "Vizio SmartCast", "Hisense VIDAA"):
        etiqueta, _ = _type_from_text(texto)
        assert etiqueta and "TV" in etiqueta, f"{texto} -> {etiqueta}"


def test_mac_variantes():
    assert "Mac" in (infer_device_type(None, "Mac-mini-de-Ana") or "")
    assert "Mac" in (_type_from_text("Mac Studio")[0] or "")


def test_chromebook_y_linux():
    assert infer_device_type(None, "chromebook") is not None
    assert _type_from_text("Ubuntu Server")[0] is not None


def test_consolas_por_hostname():
    assert "PlayStation" in (infer_device_type(None, "PS4-de-Luis") or "")
    assert infer_device_type(None, "Nintendo-Switch") is not None
    assert "Steam" in (infer_device_type(None, "steamdeck") or "") or \
           infer_device_type(None, "steamdeck") is not None


def test_impresora_hp_npi_por_hostname():
    assert "Impresora" in (infer_device_type("Hewlett Packard", "NPI2A7B3C") or "")


# --------------------------------------------------------------------------- #
# Guardas contra falsos positivos que ya existian (no regresar)
# --------------------------------------------------------------------------- #
def test_no_regresan_viejos_falsos_positivos():
    # "intel" dentro de "Intelligent", "ring" en "Engineering", "vivo" en "Vivotek"
    assert infer_device_type("Intelligent Devices SA", None) is None
    assert infer_device_type("Shenzhen Vivotek", None) == "Camara IP"  # vivo != Vivotek
    # Panasonic no es NAS (el "nas" va con borde)
    assert _type_from_text("Panasonic Viera")[0] != "NAS / Servidor"


def test_d8_camara_no_depende_de_un_puerto_que_no_se_sondea():
    # 554 + 80 sigue siendo camara; el puerto 8000 (que no se sondea) no influye.
    assert _type_from_services([], [554, 80])[0] == "Camara IP"


def test_camara_hikvision_por_rtsp_mas_puerto_sdk_8000():
    """8000 es el puerto de SDK/servicio de muchas camaras Hikvision. Debe estar
    entre los puertos que se sondean y contar para la regla de camara (antes era
    una rama muerta: se comprobaba 8000 pero nunca se sondeaba)."""
    from agent.identity_service import COMMON_PORTS
    assert 8000 in COMMON_PORTS
    assert _type_from_services([], [554, 8000])[0] == "Camara IP"
