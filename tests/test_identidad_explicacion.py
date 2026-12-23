"""Explicacion de la identidad en lenguaje llano (agent/identity_explain.py)."""
from agent.identity_explain import name_source, summary, unknown_reason, next_step


def _perfil(**kw):
    base = {"detected_name": None, "manufacturer": None, "model": None,
            "detected_type": None, "evidence": [], "services": [], "open_ports": []}
    base.update(kw)
    return base


def _ev(kind, source, value, conf):
    return {"kind": kind, "source": source, "value": value, "confidence": conf}


def test_name_source_distingue_tuyo_de_deducido():
    assert name_source({"custom_name": "PC de Ana"}, _perfil()) == "tuyo"
    assert name_source({"hostname": "pc-ana"}, _perfil()) == "dns"
    assert name_source({}, _perfil(detected_name="iPhone",
                                   evidence=[_ev("name", "mDNS/Bonjour", "iPhone", 84)])) == "anunciado"
    assert name_source({}, _perfil()) == "deducido"


def test_summary_traduce_las_fuentes():
    perfil = _perfil(detected_type="Apple (iPhone/iPad probable)",
                     evidence=[_ev("type", "Servicios de red", "Apple (iPhone/iPad probable)", 76),
                               _ev("manufacturer", "OUI MAC", "Apple", 52)])
    frase = summary({}, perfil)
    assert "iPhone" in frase and "servicios" in frase and "su fabricante es Apple" in frase
    assert "Servicios de red" not in frase  # fuente tecnica traducida


def test_summary_none_sin_evidencia():
    assert summary({}, _perfil()) is None


def test_unknown_reason_mac_privada_sin_senales():
    r = unknown_reason({"is_random_mac": 1}, _perfil(), online=True)
    assert r == "mac_privada_sin_senales"
    assert next_step(r).startswith("Tiene dirección cambiante: no dice su marca ni qué es.")


def test_unknown_reason_solo_fabricante():
    perfil = _perfil(manufacturer="TP-Link")
    assert unknown_reason({"is_random_mac": 0}, perfil, online=True) == "solo_fabricante"


def test_unknown_reason_fuera_de_linea():
    assert unknown_reason({"is_random_mac": 1}, _perfil(), online=False) == "fuera_de_linea"


def test_un_equipo_identificado_no_tiene_motivo():
    perfil = _perfil(detected_type="Camara IP",
                     evidence=[_ev("type", "Servicios de red", "Camara IP", 86)])
    assert unknown_reason({}, perfil, online=True) is None
    assert unknown_reason({"custom_name": "Timbre"}, _perfil(), online=True) is None


def test_un_tipo_elegido_por_el_dueno_ya_identifica():
    # Elegir «Cámara» en el editor sin ponerle nombre: el equipo deja de estar
    # «Sin identificar» (su tipo manda sobre el detectado).
    fila = {"is_random_mac": 1, "custom_type": "Cámara"}
    assert unknown_reason(fila, _perfil(), online=True) is None
    assert unknown_reason(fila, _perfil(), online=False) is None
    # Un tipo vacío o con espacios no cuenta.
    assert unknown_reason({"is_random_mac": 1, "custom_type": "  "}, _perfil(),
                          online=True) == "mac_privada_sin_senales"


def test_esta_pc_no_cuenta_como_desconocido_pero_tampoco_pide_accion():
    # "Esta PC" se explica sola: no es un tipo que pida identificar, pero su
    # unknown_reason depende de si tiene nombre; sin nombre, no es util tampoco.
    perfil = _perfil(detected_type="Esta PC",
                     evidence=[_ev("type", "Adaptador de esta PC", "Esta PC", 99)])
    assert unknown_reason({"hostname": "MARINA-LEGION"}, perfil, online=True) is None


def test_tipo_solo_por_fabricante_se_dice_como_conjetura():
    perfil = _perfil(detected_type="Huawei (movil/red)",
                     evidence=[_ev("type", "Heuristica OUI", "Huawei (movil/red)", 50),
                               _ev("manufacturer", "OUI MAC", "Huawei", 52)])
    frase = summary({}, perfil)
    assert frase.startswith("Podría ser"), frase
    # Prefijo y heuristica OUI son la misma senal: no se cuenta dos veces.
    assert frase.count("fabricante") == 1, frase


def test_esta_pc_se_explica_bien_construido():
    perfil = _perfil(detected_type="Esta PC",
                     evidence=[_ev("type", "Adaptador de esta PC", "Esta PC", 99)])
    assert summary({}, perfil) == "Creemos que es esta PC: es un adaptador de esta computadora."


def test_fuente_llana_y_grupo_de_cada_evidencia():
    from agent.identity_explain import fuente_llana, grupo_evidencia
    assert fuente_llana("HTTP 80") == "su página web"
    assert fuente_llana("DNS-SD TXT (_hap._tcp.local)") == "lo que anuncia en la red (Bonjour)"
    assert fuente_llana("Algo raro") == "Algo raro"          # lo desconocido, tal cual
    assert grupo_evidencia("OUI MAC") == "deduce"
    assert grupo_evidencia("Heuristica OUI") == "deduce"
    assert grupo_evidencia("Nombre asignado por el usuario") == "tuyo"
    assert grupo_evidencia("HTTP 80") == "vio"
    assert grupo_evidencia("Puerta de enlace de la red") == "vio"
