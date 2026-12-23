"""Identificar mejor los equipos de casa: lo que un aparato dice de sí mismo, bien leído.

Todo con datos inventados y sin red: los perfiles salen de IdentityService._profile, que es lo que da una ronda, y
de merge_profiles y reclassify_profile, que son los dos caminos por los que pasa lo ya guardado.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import agent.identity_service as identity
from agent.identity_service import IdentityService, merge_profiles, reclassify_profile

AHORA = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)
AYER = AHORA - timedelta(days=1)


def _fila(**mas):
    return {"id": 1, "mac": "3C:EF:8C:00:00:01", "ip": "192.168.50.20", "hostname": None, "vendor": None,
            "device_type": None, "custom_name": None, **mas}


def _ronda(db, fila=None, *, mdns=(), nombres=(), ssdp=(), wsd=(), nb=None, puertos=(), snmp=None, web=None, pasivo=()):
    """El perfil que da una ronda con estas respuestas."""
    return IdentityService(db)._profile(
        fila or _fila(), {"services": [dict(s) for s in mdns], "names": list(nombres)}, [dict(s) for s in ssdp],
        [dict(s) for s in wsd], nb, list(puertos), snmp or {}, web or {}, {}, passive=[dict(p) for p in pasivo])


def _dato(perfil, clase):
    return next((e for e in perfil["evidence"] if e["kind"] == clase), None)


def _guardado(*evidencia, servicios=(), puertos=(), **mas):
    """Un perfil como lo devuelve la base: (clase, valor, fuente, confianza)."""
    evidence = [{"kind": k, "value": v, "source": s, "confidence": c, "observed_at": AYER.isoformat()}
                for k, v, s, c in evidencia]
    campos = {"name": "detected_name", "manufacturer": "manufacturer", "model": "model", "type": "detected_type"}
    perfil = {campo: next((e["value"] for e in evidence if e["kind"] == k), None) for k, campo in campos.items()}
    return {**perfil, "confidence": max((e["confidence"] for e in evidence), default=0), "evidence": evidence,
            "services": [dict(s) for s in servicios], "open_ports": list(puertos),
            "last_identified": AYER.isoformat(), **mas}


def _por_los_dos_caminos(db, fila, guardado, **ronda):
    """Lo guardado tras una ronda más, y tras reevaluarlo sin red (el equipo está apagado)."""
    return (merge_profiles(guardado, _ronda(db, fila, **ronda), device=fila, now=AHORA),
            reclassify_profile(fila, guardado))


# --------------------------------------------------------------------------- #
# Lo que trae escrito de fábrica no es un dato
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("escopos, ubicacion", [
    (["location/country/china"], None),
    (["location/country/peru"], None),                     # ningún país es un sitio de la casa
    (["location/city/hangzhou"], None),
    (["location/country/china", "location/city/Lima"], "Lima"),
    (["location/room/Sala%20principal"], "Sala principal"),
    (["location/floor/2"], "piso 2"),
    (["location/building/B"], "edificio B"),
    (["location/Entrada"], "Entrada"),
    (["location/City%20Mall"], "City Mall"),
    (["location/country"], None),
    (["location/unknown", "location/Patio"], "Patio"),
])
def test_la_ubicacion_de_fabrica_de_una_camara_no_es_donde_esta(db, escopos, ubicacion):
    """«country china» se leía como que la cámara está conectada a China."""
    sobre = ('<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:d="http://d"><e:Body><d:ProbeMatches>'
             "<d:ProbeMatch><d:Scopes>" + " ".join(f"onvif://www.onvif.org/{e}" for e in escopos)
             + "</d:Scopes></d:ProbeMatch></d:ProbeMatches></e:Body></e:Envelope>")
    items = identity.parse_wsd_response(sobre)
    assert items[0].get("location") == ubicacion
    dato = _dato(_ronda(db, wsd=items), "location")
    assert (dato or {}).get("value") == ubicacion


@pytest.mark.parametrize("guardada, queda", [
    ("country china", None), ("country China", None), ("city hangzhou", None), ("city Lima", "Lima"),
    ("floor 2", "piso 2"), ("piso 2", "piso 2"), ("Entrada", "Entrada"),
])
def test_la_ubicacion_de_fabrica_ya_guardada_tambien_se_quita(db, guardada, queda):
    """El caso que importa es el del equipo encendido que hoy no la repite: la fusión la conservaba para siempre."""
    guardado = _guardado(("location", guardada, "WS-Discovery/ONVIF", 72), ("connection", "LAN2", "Router", 78))
    for perfil in _por_los_dos_caminos(db, _fila(), guardado, puertos=[80, 554]):
        assert (_dato(perfil, "location") or {}).get("value") == queda
        assert _dato(perfil, "connection")["value"] == "LAN2"
    assert guardado["evidence"][0]["value"] == guardada, "lo que se recibe no se toca"


@pytest.mark.parametrize("modelo", ["Windows Media Player", "Windows Media Connect", "MediaRenderer",
                                    "Media Renderer", "DLNA Media Renderer", "UPnP/AV 1.0", "Digital Media Server"])
def test_el_programa_con_el_que_reproduce_no_es_el_modelo(db, modelo):
    tele = [{"friendly_name": "Sala", "manufacturer": "Zetavision", "model": modelo}]
    perfil = _ronda(db, ssdp=tele)
    assert perfil["model"] is None and _dato(perfil, "model") is None
    assert perfil["detected_name"] == "Sala"
    assert "Windows" not in (perfil["detected_type"] or ""), "el nombre del programa la volvía una PC"


def test_un_pc_que_comparte_su_musica_sigue_siendo_un_pc(db):
    """Control: ahí «Windows Media Player» sí lo dice Windows."""
    pc = [{"friendly_name": "OFICINA: ana:", "manufacturer": "Microsoft Corporation",
           "model": "Windows Media Player Sharing"}]
    perfil = _ronda(db, ssdp=pc)
    assert perfil["model"] is None and perfil["detected_type"] == "PC (Windows)"


def test_un_modelo_de_verdad_no_se_pierde(db):
    for modelo in ("QX55", "55P635", "WMP-54G", "Media Player 4K Plus"):
        assert _ronda(db, ssdp=[{"model": modelo}])["model"] == modelo


def test_el_modelo_de_fabrica_ya_guardado_se_va_con_el_tipo_que_trajo(db):
    guardado = _guardado(
        ("name", "Sala", "SSDP/UPnP", 95), ("manufacturer", "Zetavision", "SSDP/UPnP", 92),
        ("model", "Windows Media Player", "SSDP/UPnP", 96), ("type", "PC (Windows)", "SSDP/UPnP", 82))
    fila = _fila(vendor="Zetavision King Electrical")
    for perfil in _por_los_dos_caminos(db, fila, guardado, puertos=[7000]):
        assert perfil["model"] is None and _dato(perfil, "model") is None
        assert "Windows" not in (perfil["detected_type"] or "")
        assert (perfil["detected_name"], perfil["manufacturer"]) == ("Sala", "Zetavision")


def test_un_pc_guardado_no_pierde_su_tipo_por_perder_el_modelo(db):
    guardado = _guardado(
        ("manufacturer", "Microsoft Corporation", "SSDP/UPnP", 92),
        ("model", "Windows Media Player Sharing", "SSDP/UPnP", 96), ("type", "PC (Windows)", "SSDP/UPnP", 82))
    for perfil in _por_los_dos_caminos(db, _fila(), guardado):
        assert perfil["model"] is None and perfil["detected_type"] == "PC (Windows)"


@pytest.mark.parametrize("nombre", ["Smart TV(192.168.50.20)", "Smart TV (192.168.50.20)", "Smart TV", "SMART-TV", "TV",
                                    "Android TV", "MediaRenderer", "cmcc.wifi"])
def test_un_nombre_de_fabrica_no_es_un_nombre(db, nombre):
    assert not identity.informative_name(nombre)
    assert _ronda(db, ssdp=[{"friendly_name": nombre}])["detected_name"] is None


@pytest.mark.parametrize("nombre, queda", [
    ("TV del desván", "TV del desván"), ("Sala", "Sala"), ("Tele de Ana (192.168.50.20)", "Tele de Ana"),
    ("Smart TV Cocina", "Smart TV Cocina"), ("Sala (2)", "Sala (2)"), ("casa.wifi", "casa.wifi"),
])
def test_un_nombre_que_puso_alguien_sigue_valiendo(db, nombre, queda):
    assert _ronda(db, ssdp=[{"friendly_name": nombre}])["detected_name"] == queda


@pytest.mark.parametrize("fuente", ["SSDP/UPnP", "mDNS/Bonjour"])
def test_una_tele_que_solo_se_llama_smart_tv_pierde_el_nombre_pero_sigue_siendo_tele(db, fuente):
    """El nombre no la distingue de otra, pero dice qué es: quitarlo sin más la dejaba sin tipo."""
    fresco = (_ronda(db, ssdp=[{"friendly_name": "Smart TV"}]) if fuente == "SSDP/UPnP" else
              _ronda(db, nombres=["Smart TV"]))
    assert fresco["detected_name"] is None
    assert (_dato(fresco, "type")["value"], _dato(fresco, "type")["source"]) == ("TV / Streaming", fuente)
    guardado = _guardado(("name", "Smart TV(192.168.50.20)", fuente, 84),
                         ("type", "TV / Streaming", "Nombre/modelo", 90))
    for perfil in _por_los_dos_caminos(db, _fila(), guardado):
        assert perfil["detected_name"] is None and _dato(perfil, "name") is None
        assert perfil["detected_type"] == "TV / Streaming"


# --------------------------------------------------------------------------- #
# Google Cast, AirPlay y NetBIOS: pistas que ya se recogían y no decían el tipo
# --------------------------------------------------------------------------- #
def _anuncio(nombre, **propiedades):
    return {"name": f"{nombre}._tcp.local", "instance": "x", **({"properties": propiedades} if propiedades else {})}


def _puerto(numero):
    return {"name": identity.COMMON_PORTS[numero], "port": numero, "protocol": "tcp"}


APPLE = _fila(mac="00:03:93:00:00:01", vendor="Apple, Inc.")
GATEWAY = {"device_type": "Router / Gateway"}

TELE_CAST = ("TV / Streaming (Google Cast)", 84)
TELE_AIRPLAY = ("TV / Streaming (AirPlay)", 82)
SONIDO_AIRPLAY = ("Altavoz o TV (AirPlay)", 82)
APPLE_VAGO = ("Apple / AirPlay", 82)
RECEPTOR = "Apple (receptor AirPlay)"


@pytest.mark.parametrize("servicios, puertos, esperado", [
    # Los dos puertos de Google Cast a la vez no los abre un equipo de Apple: van antes que AirPlay.
    ([], [8008, 8009], TELE_CAST),
    ([_anuncio("_airplay"), _anuncio("_hap")], [53, 7000, 8008, 8009, 8443], TELE_CAST),
    ([_anuncio("_airplay", manufacturer="Zetavision")], [7000, 8008, 8009], TELE_CAST),
    # Uno solo no basta: el 8009 es también de servidores web.
    ([], [8009], (None, 0)),
    ([], [8008], (None, 0)),
    # Quien anuncia AirPlay y dice ser de otra marca no es de Apple.
    ([_anuncio("_airplay", manufacturer="Zetavision"), _anuncio("_hap")], [7000], TELE_AIRPLAY),
    ([_anuncio("_airplay", manufacturer="Zetavision")], [7000, 8009], TELE_AIRPLAY),
    ([_anuncio("_airplay", manufacturer="Denon")], [7000], SONIDO_AIRPLAY),
    ([_anuncio("_raop", manufacturer="Denon")], [], SONIDO_AIRPLAY),
    ([_anuncio("_airplay", manufacturer="Apple Inc.")], [7000], APPLE_VAGO),
    ([_anuncio("_airplay")], [7000], APPLE_VAGO),
    # La marca que cuenta es la del anuncio de AirPlay, no la de otro servicio.
    ([_anuncio("_airplay"), _anuncio("_http", manufacturer="Zetavision")], [7000], APPLE_VAGO),
    # Un altavoz de Google no es una tele; su pantalla con altavoz (Hub) sí la tiene.
    ([_anuncio("_googlecast", md="Nest Mini")], [8008, 8009], ("Altavoz / Audio (Google)", 90)),
    ([_anuncio("_googlecast", md="Google Nest Mini")], [], ("Altavoz / Audio (Google)", 90)),
    ([_anuncio("_googlecast", md="Google Home Mini")], [], ("Altavoz / Audio (Google)", 90)),
    ([_anuncio("_googlecast", md="Google Home")], [], ("Altavoz / Audio (Google)", 90)),
    ([_anuncio("_googlecast", md="Nest Audio")], [], ("Altavoz / Audio (Google)", 90)),
    ([_anuncio("_googlecast", md="Google Home Hub")], [], ("TV / Streaming (Google Cast)", 90)),
    ([_anuncio("_googlecast", md="Chromecast")], [], ("TV / Streaming (Google Cast)", 90)),
    ([_anuncio("_googlecast")], [], ("TV / Streaming (Google Cast)", 90)),
])
def test_tipo_por_google_cast_y_airplay(servicios, puertos, esperado):
    assert identity._type_from_services(servicios, puertos) == esperado


@pytest.mark.parametrize("servicios, puertos, esperado", [
    ([], [5000, 7000], (RECEPTOR, 78)),
    ([{"name": "HTTP (huella web)", "port": 5000, "details": {"server": "AirTunes/900.1"}}], [5000], (RECEPTOR, 78)),
    ([_anuncio("_airplay")], [7000], (RECEPTOR, 82)),
    ([_anuncio("_hap")], [7000], (RECEPTOR, 78)),
    # Con el 62078 puede ser un iPhone: se queda como estaba.
    ([], [7000, 62078], ("Apple (iPhone/iPad probable)", 76)),
    ([_anuncio("_airplay")], [7000, 62078], APPLE_VAGO),
    ([_anuncio("_companion-link")], [7000], ("Apple (iPhone/iPad/Mac)", 84)),
    # El 5000 a secas lo abre cualquiera.
    ([], [5000], (None, 0)),
])
def test_un_receptor_airplay_de_apple(servicios, puertos, esperado):
    assert identity._type_from_services(servicios, puertos, "Apple, Inc.") == esperado


def test_el_mismo_puerto_en_otra_marca_no_dice_apple():
    for marca in (None, "Samsung Electronics Co.,Ltd", "Pineapple Labs"):
        assert identity._type_from_services([], [5000, 7000], marca) == (None, 0)


def test_el_receptor_de_apple_se_dice_sin_afirmar_cual_es(db):
    """El fabricante solo daba «iPhone, iPad o Mac», y el iPhone no abre ese puerto. Un Mac no es un Apple TV."""
    from agent.identity_explain import categoria, summary, tipo_llano
    perfil = _ronda(db, APPLE, puertos=[5000, 7000])
    assert perfil["detected_type"] == RECEPTOR
    assert summary(APPLE, perfil) == ("Creemos que es un Apple TV, un HomePod o un Mac: lo indican los servicios que "
                                      "ofrece, y su fabricante es Apple.")
    assert categoria(RECEPTOR) == "TV"                    # «TV / multimedia»: es lo que hace, recibir vídeo y sonido
    assert tipo_llano("Altavoz o TV (AirPlay)") == "una tele o un altavoz"
    assert tipo_llano("Altavoz / Audio (Google)") == "un altavoz Google"


def test_una_tele_de_otra_marca_con_airplay_no_es_un_equipo_de_apple(db):
    from agent.identity_explain import summary
    airplay = [_anuncio("_airplay", manufacturer="Zetavision", model="QX55")]
    perfil = _ronda(db, mdns=airplay, puertos=[7000, 8008, 8009])
    assert summary(_fila(), perfil) == ("Creemos que es una tele o un aparato para verla (Google Cast): lo indican los "
                                        "servicios que ofrece, su fabricante es Zetavision, y su modelo es QX55.")
    # Aunque cree su propia red y el barrido la viera como puerta de enlace: por eso las dos ramas valen 82.
    for extra in ([], [_anuncio("_hap")]):
        perfil = _ronda(db, _fila(**GATEWAY), mdns=airplay + extra, puertos=[7000])
        assert "AirPlay" in perfil["detected_type"]


def test_las_reglas_nuevas_alcanzan_a_lo_guardado(db):
    tele = _guardado(("manufacturer", "Zetavision", "DNS-SD TXT (_airplay._tcp.local)", 88),
                     ("type", "Apple / AirPlay", "Servicios de red", 82),
                     servicios=[_anuncio("_airplay", manufacturer="Zetavision"), _puerto(8008), _puerto(8009)],
                     puertos=[8008, 8009])
    mac = _guardado(("manufacturer", "Apple, Inc.", "OUI MAC", 52),
                    ("type", "Apple (iPhone/Mac/iPad)", "Heuristica OUI", 50),
                    servicios=[_puerto(7000)], puertos=[7000])
    assert reclassify_profile(_fila(), tele)["detected_type"] == "TV / Streaming (Google Cast)"
    assert reclassify_profile(APPLE, mac)["detected_type"] == RECEPTOR


def test_el_receptor_que_calla_una_ronda_no_pierde_su_tipo_ni_lo_rejuvenece(db):
    primero = _ronda(db, APPLE, puertos=[7000])
    for item in primero["evidence"]:
        item["observed_at"] = AYER.isoformat()
    callado = merge_profiles(primero, _ronda(db, APPLE, puertos=[5000]), device=APPLE, now=AHORA)
    assert callado["detected_type"] == RECEPTOR
    assert _dato(callado, "type")["observed_at"] == AYER.isoformat()
    otra_vez = merge_profiles(primero, _ronda(db, APPLE, puertos=[7000]), device=APPLE, now=AHORA)
    assert _dato(otra_vez, "type").get("observed_at") != AYER.isoformat()


def test_y_se_recuerda_cuando_caduca_el_puerto_que_lo_dijo(db):
    """El puerto se va de la ficha a los 30 días; el tipo que dio, no de golpe."""
    perfil = _ronda(db, APPLE, puertos=[7000])
    for item in [*perfil["evidence"], *perfil["services"]]:
        item["observed_at"] = AYER.isoformat()
    for dia in range(1, 32):
        perfil = merge_profiles(perfil, _ronda(db, APPLE, puertos=[5000]), device=APPLE, now=AYER + timedelta(days=dia))
    assert 7000 not in {s.get("port") for s in perfil["services"]}
    assert perfil["detected_type"] == RECEPTOR


def test_el_tipo_lleva_la_fecha_de_los_servicios_que_lo_dicen():
    guardado = _guardado(("type", RECEPTOR, "Servicios de red", 78), ("manufacturer", "Apple, Inc.", "OUI MAC", 52),
                         servicios=[_puerto(7000)], puertos=[7000])
    guardado["evidence"][0]["observed_at"] = (AYER - timedelta(days=10)).isoformat()
    assert _dato(reclassify_profile(APPLE, guardado), "type")["observed_at"] == AYER.isoformat()


PC = "Computadora / Servidor"


@pytest.mark.parametrize("vendor", ["Intel Corporate", None, "MAC aleatoria / localmente administrada", "Dell Inc.",
                                    "ASUSTek COMPUTER INC.", "Apple, Inc."])
def test_quien_contesta_por_netbios_es_una_computadora(db, vendor):
    from agent.identity_explain import summary
    fila = _fila(vendor=vendor)
    perfil = _ronda(db, fila, nb="OFICINA")
    tipo = _dato(perfil, "type")
    assert (tipo["value"], tipo["confidence"], tipo["source"]) == (PC, 72, "NetBIOS")
    assert "una PC: lo dice su nombre de Windows" in summary(fila, perfil)


@pytest.mark.parametrize("caso", [
    dict(vendor="Intel Corporate", puertos=[515]), dict(vendor="Intel Corporate", puertos=[631]),
    dict(vendor="Intel Corporate", puertos=[9100]),
    dict(vendor="Brother Industries, LTD."),                       # una impresora dormida: solo contesta por NetBIOS
    dict(vendor="Hewlett Packard", nb="NPI1A2B3C"),                # el nombre de fábrica de las impresoras HP
    dict(vendor="Synology Incorporated"), dict(vendor="QNAP Systems, Inc."), dict(vendor=None, nb="NAS-CASA"),
    dict(vendor="Intel Corporate", puertos=[5000]), dict(vendor="Intel Corporate", puertos=[5001]),
    dict(vendor="Intel Corporate", web={"services": [{"name": "HTTP (huella web)", "port": 80, "protocol": "tcp",
                                                      "details": {"title": "TrueNAS"}}]}),
    dict(vendor="TP-Link Systems Inc"),                            # un router que comparte un disco
    dict(vendor="Samsung Electronics Co.,Ltd"),                    # la marca es de móviles y teles
])
def test_y_no_lo_son_la_impresora_ni_el_disco_de_red_que_hablan_como_una(db, caso):
    caso = dict(caso)
    vendor, nb = caso.pop("vendor"), caso.pop("nb", "OFICINA")
    perfil = _ronda(db, _fila(vendor=vendor), nb=nb, **caso)
    assert perfil["detected_type"] != PC


def test_un_nombre_netbios_ya_guardado_tambien_dice_que_es_una_computadora(db):
    """El portátil está apagado: nadie le va a preguntar otra vez."""
    fila = _fila(vendor="Intel Corporate")
    guardado = _guardado(("name", "OFICINA", "NetBIOS", 88), ("manufacturer", "Intel Corporate", "OUI MAC", 52),
                         ("type", "Equipo con tarjeta de red Intel", "Heuristica OUI", 50))
    nuevo = reclassify_profile(fila, guardado)
    tipo = _dato(nuevo, "type")
    assert (tipo["value"], tipo["source"], tipo["observed_at"]) == (PC, "NetBIOS", AYER.isoformat())
    assert reclassify_profile(fila, nuevo)["evidence"] == nuevo["evidence"], "repetirlo no cambia nada"
    impresora = _guardado(("name", "OFICINA", "NetBIOS", 88), puertos=[9100])
    assert reclassify_profile(fila, impresora)["detected_type"] == "Impresora (probable)"


def test_si_luego_ensena_el_puerto_de_las_impresoras_deja_de_ser_una_computadora(db):
    fila = _fila(vendor="Intel Corporate")
    primero = _ronda(db, fila, nb="OFICINA")
    assert primero["detected_type"] == PC
    despues = merge_profiles(primero, _ronda(db, fila, nb="OFICINA", puertos=[9100]), device=fila, now=AHORA)
    assert despues["detected_type"] == "Impresora (probable)"


def test_un_nombre_netbios_de_hace_meses_no_vuelve_pc_a_un_router(db):
    """El de siempre: un día contestó por él lo que tenía detrás."""
    cudy = _fila(mac="80:AF:CA:00:00:01", vendor="Shenzhen Cudy Technology Co., Ltd.",
                 device_type="Red (router/AP Cudy)")
    guardado = _guardado(("name", "OFICINA", "NetBIOS", 88), ("type", "PC / Servidor Windows", "Servicios de red", 78))
    assert reclassify_profile(cudy, guardado)["detected_type"] != PC


# --------------------------------------------------------------------------- #
# El mismo aparato en dos filas: su dirección de fábrica y su tarjeta
# --------------------------------------------------------------------------- #
DE_FABRICA = "00:03:93:0A:0B:0C"               # inventada, con el prefijo de Apple
CON_SITIO = {"first_seen": AYER.isoformat(), "last_seen": AHORA.isoformat()}


def _movil(id_, mac, ip, **mas):
    return _fila(id=id_, mac=mac, ip=ip, **{**CON_SITIO, "vendor": "MAC aleatoria / localmente administrada", **mas})


def _anuncia_direccion(direccion, enlace="fe80::203:93ff:fe0a:b0c"):
    return {"name": "_apple-mobdev2._tcp.local", "instance": f"{direccion}@{enlace}", "port": 32498, "protocol": "tcp"}


ORIGINAL = _fila(id=1, mac=DE_FABRICA, ip="192.168.50.20", vendor="Apple, Inc.", **CON_SITIO)
CAMBIADO = _movil(2, "DA:11:22:33:44:55", "192.168.51.20")


def _grupos(filas, **servicios):
    """Los grupos con el perfil guardado de cada fila: f1=[…] son los servicios de la fila 1."""
    from agent.identity_links import find_related
    return find_related(filas, {int(clave[1:]): _guardado(servicios=lista) for clave, lista in servicios.items()})


def test_un_telefono_que_dice_su_direccion_de_fabrica_es_la_fila_que_la_tiene():
    grupos = _grupos([ORIGINAL, CAMBIADO], f2=[_anuncia_direccion(DE_FABRICA.lower())])
    assert [(g["device_ids"], g["confidence"]) for g in grupos] == [([1, 2], 97)]
    assert grupos[0]["links"][0]["kind"] == "direccion-real"
    # Es un dato de la persona: ni en la frase, ni en la clave, ni en el motivo.
    todo = json.dumps(grupos).lower()
    for trozo in ("00:03:93", "000393", "0a:0b:0c", "0a0b0c", "fe80"):
        assert trozo not in todo


def test_dos_filas_que_dicen_la_misma_direccion_son_el_mismo_telefono():
    otro = _movil(3, "DE:11:22:33:44:66", "192.168.50.31")
    anuncio = [_anuncia_direccion(DE_FABRICA)]
    assert [g["device_ids"] for g in _grupos([CAMBIADO, otro], f2=anuncio, f3=anuncio)] == [[2, 3]]
    assert [g["device_ids"] for g in _grupos([ORIGINAL, CAMBIADO, otro], f2=anuncio, f3=anuncio)] == [[1, 2, 3]]


def test_verlos_a_la_vez_en_la_misma_red_no_le_resta():
    a_la_vez = {**CAMBIADO, "ip": "192.168.50.21"}
    assert _grupos([ORIGINAL, a_la_vez], f2=[_anuncia_direccion(DE_FABRICA)])[0]["confidence"] == 97


@pytest.mark.parametrize("instancia", [
    "DA:03:93:0A:0B:0C@fe80::1",                            # local: también cambia
    "01:03:93:0A:0B:0C@fe80::1", "00:00:00:00:00:00@fe80::1", "FF:FF:FF:FF:FF:FF@fe80::1",
    "x@00:03:93:0A:0B:0C",                                  # lo de detrás de la @ no es suyo
    "00:03:93:0A:0B:0C", "", "@", "00:03:93:0A:0B@fe80::1", "00:03:93:0A:0B:0C:0D@fe80::1", None,
])
def test_lo_que_no_es_una_direccion_de_fabrica_no_une(instancia):
    anuncio = {"name": "_apple-mobdev2._tcp.local", "instance": instancia}
    otro = _movil(3, "DE:11:22:33:44:66", "192.168.50.31")
    grupos = _grupos([ORIGINAL, CAMBIADO, otro], f2=[anuncio], f3=[anuncio])
    assert "direccion-real" not in {v["kind"] for g in grupos for v in g["links"]}
    assert not any(1 in g["device_ids"] for g in grupos)


def test_solo_cuenta_en_el_anuncio_de_apple():
    for nombre in ("_googlecast._tcp.local", "_http._tcp.local"):
        assert _grupos([ORIGINAL, CAMBIADO], f2=[{**_anuncia_direccion(DE_FABRICA), "name": nombre}]) == []


@pytest.mark.parametrize("fila", [
    {"vendor": "TP-Link Systems Inc", "mac": "50:C7:BF:00:00:01"}, {"device_type": "Router / Gateway"},
])
def test_un_router_que_repite_el_anuncio_de_un_telefono_no_es_ese_telefono(fila):
    assert _grupos([ORIGINAL, {**CAMBIADO, **fila}], f2=[_anuncia_direccion(DE_FABRICA)]) == []


def test_ni_lo_es_un_equipo_de_otra_marca_con_esa_direccion():
    ajeno = {**ORIGINAL, "vendor": "Dell Inc."}
    assert _grupos([ajeno, CAMBIADO], f2=[_anuncia_direccion(DE_FABRICA)]) == []


def test_un_telefono_bloqueado_que_vuelve_con_otra_direccion_se_avisa(db):
    """97 pasa del 80 que pide ese aviso, y es lo que se quiere: es el mismo teléfono."""
    from agent.device_events import BlockedReturns
    from db.repositories import DeviceProfileRepository, DeviceRepository
    equipos, perfiles = DeviceRepository(db), DeviceProfileRepository(db)
    ahora = datetime.now(timezone.utc)
    viejo = equipos.upsert_seen(mac=DE_FABRICA, ip="192.168.50.20", hostname=None, vendor="Apple, Inc.",
                                device_type=None, is_random_mac=False, seen_at=ahora - timedelta(days=90)).device_id
    nuevo = equipos.upsert_seen(mac=CAMBIADO["mac"], ip="192.168.50.33", hostname=None, vendor=None,
                                device_type=None, is_random_mac=True, seen_at=ahora).device_id
    equipos.set_blocked(viejo, True)
    perfiles.upsert(nuevo, detected_name=None, manufacturer=None, model=None, detected_type=None, confidence=0,
                    services=[_anuncia_direccion(DE_FABRICA)])
    assert BlockedReturns(db).revisar() == [{"device_id": nuevo, "blocked_id": viejo}]


TELE = _fila(id=1, mac="48:9E:BD:10:20:30", ip="192.168.50.40", **CON_SITIO)
SU_RED = _fila(id=2, mac="42:9E:BD:10:20:30", ip="192.168.49.1", device_type="Router / Gateway",
               vendor="MAC aleatoria / localmente administrada", **CON_SITIO)


def _de_modelo(modelo):
    return _guardado(("model", modelo, "SSDP/UPnP", 96), ("manufacturer", "Zetavision", "SSDP/UPnP", 92))


@pytest.mark.parametrize("primero, segundo", [("Windows Media Player", "QX55"), ("Modelo Uno", "QX55")])
def test_una_tele_que_crea_su_propia_red_es_la_misma_tele(primero, segundo):
    """Los dos modelos distintos son a propósito: el suyo y el del programa de vídeo, que vetaban la unión."""
    from agent.identity_links import find_related
    grupos = find_related([TELE, SU_RED], {1: _de_modelo(primero), 2: _de_modelo(segundo)})
    assert [(g["device_ids"], g["links"][0]["kind"]) for g in grupos] == [([1, 2], "misma-tarjeta")]
    assert grupos[0]["confidence"] >= 85, "con menos no se ofrece usar su nombre"
    assert "9e:bd" not in json.dumps(grupos).lower()


def test_misma_tarjeta_dentro_de_un_grupo_mayor_tampoco_la_veta_el_modelo():
    from agent.identity_links import find_related
    tercero = _fila(id=3, mac="B8:F7:75:00:00:02", ip="192.168.52.9", hostname="tele-salon.lan", **CON_SITIO)
    grupos = find_related([{**TELE, "hostname": "tele-salon.lan"}, SU_RED, tercero],
                          {1: _de_modelo("Modelo Uno"), 2: _de_modelo("QX55")})
    assert [g["device_ids"] for g in grupos] == [[1, 2, 3]]


@pytest.mark.parametrize("a, b", [
    ("48:9E:BD:10:20:30", "4C:9E:BD:10:20:30"),              # las dos de fábrica: dos fabricantes
    ("48:9E:BD:10:20:30", "42:9E:BD:10:20:31"),
    ("02:00:00:00:00:01", "06:00:00:00:00:01"),              # inventadas por un programa, no de una tarjeta
])
def test_direcciones_que_no_son_la_misma_tarjeta(a, b):
    assert _grupos([{**TELE, "mac": a}, {**SU_RED, "mac": b, "device_type": None}]) == []


def test_series_distintas_mandan_sobre_la_tarjeta():
    def serie(valor):
        return [{"name": "_http._tcp.local", "instance": valor}]
    assert _grupos([TELE, SU_RED], f1=serie("1A00BC1DEF2GH3J"), f2=serie("2C00XY9ZKL8MN7Q")) == []


# --------------------------------------------------------------------------- #
# Un router visto por fuera y por dentro
# --------------------------------------------------------------------------- #
POR_DENTRO = _fila(id=1, mac="80:AF:CA:10:20:3C", ip="192.168.51.1", vendor="Shenzhen Cudy Technology Co., Ltd.",
                   device_type="Router / Gateway", first_seen="2026-07-20T12:00:00+00:00",
                   last_seen="2026-08-01T17:00:00+00:00")
POR_FUERA = _fila(id=2, mac="80:AF:CA:10:20:3E", ip="192.168.50.30", vendor="Shenzhen Cudy Technology Co., Ltd.",
                  **CON_SITIO)
CUDY = _guardado(("manufacturer", "Cudy", "SSDP/UPnP", 92), ("model", "WR1300", "SSDP/UPnP", 96))


def _vinculo(dentro=POR_DENTRO, fuera=POR_FUERA, perfiles=None):
    from agent.identity_links import find_related
    grupos = find_related([dentro, fuera], {1: CUDY} if perfiles is None else perfiles)
    return grupos[0] if grupos else None


def test_el_otro_lado_de_un_router_lo_dice_con_su_modelo_su_red_y_la_fecha():
    grupo = _vinculo()
    assert (grupo["device_ids"], grupo["confidence"], grupo["links"][0]["kind"]) == ([1, 2], 80, "mac-contigua")
    assert ("parece el router Cudy WR1300 que repartía la red 192.168.51.x, visto por fuera; lo repartía la última "
            "vez que se vio ahí, el 1 ago de 2026") in grupo["reason"]
    assert "reparte " not in grupo["reason"], "hoy no se sabe si lo sigue haciendo"
    # Cuál de las dos filas es la de dentro no depende de su número.
    al_reves = _vinculo({**POR_DENTRO, "id": 2}, {**POR_FUERA, "id": 1}, {2: CUDY})
    assert al_reves["reason"] == grupo["reason"] and al_reves["confidence"] == 80


def test_sin_modelo_se_dice_solo_lo_que_se_sabe():
    assert "parece el router Cudy que repartía la red 192.168.51.x" in _vinculo(perfiles={})["reason"]


def test_sin_puerta_de_enlace_o_con_dos_se_queda_como_estaba():
    for cual in ("Red (router/AP Cudy)", None):
        grupo = _vinculo({**POR_DENTRO, "device_type": cual})
        assert grupo["confidence"] == 68 and "repartía" not in grupo["reason"]
    grupo = _vinculo(fuera={**POR_FUERA, "device_type": "Router / Gateway"})
    assert grupo["confidence"] == 68 and "repartía" not in grupo["reason"]


def test_no_basta_para_copiarle_la_etiqueta():
    from api.routers.devices import ADOPT_MIN_CONFIDENCE
    assert _vinculo()["confidence"] < ADOPT_MIN_CONFIDENCE


# --------------------------------------------------------------------------- #
# La confianza de la ficha es la de qué es el equipo
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("evidencia, esperada", [
    ([("name", 91), ("type", 50)], 50),
    ([("name", 60), ("type", 96), ("model", 70)], 96),
    ([("name", 88), ("manufacturer", 92)], 64),
    ([("manufacturer", 52)], 52),
    ([("location", 72)], 64),
    ([], 0),
])
def test_confianza_global(evidencia, esperada):
    assert identity.confianza_global([{"kind": k, "confidence": c} for k, c in evidencia]) == esperada


def test_los_tres_caminos_dan_la_misma_confianza(db):
    """La ficha decía «Confianza alta · 91» y, al lado, «Podría ser un router»."""
    fila = _fila(mac="80:AF:CA:00:00:01", vendor="Shenzhen Cudy Technology Co., Ltd.")
    ronda = _ronda(db, fila, mdns=[{"name": "_http._tcp.local", "instance": "Nodo del patio"}],
                   nombres=[{"value": "nodo-del-patio", "source": "mDNS", "confidence": 91}])
    fundido = merge_profiles(ronda, ronda, device=fila, now=AHORA)
    guardado = reclassify_profile(fila, ronda)
    for perfil in (ronda, fundido, guardado):
        assert perfil["confidence"] == _dato(perfil, "type")["confidence"] < 65 < _dato(perfil, "name")["confidence"]


def test_con_nombre_y_sin_tipo_la_confianza_no_es_alta(db):
    ronda = _ronda(db, nombres=[{"value": "aparato-del-patio", "source": "mDNS", "confidence": 91}])
    assert ronda["detected_type"] is None and _dato(ronda, "name")["confidence"] > 64
    for perfil in (ronda, merge_profiles(ronda, ronda, device=_fila(), now=AHORA), reclassify_profile(_fila(), ronda)):
        assert perfil["confidence"] == 64


def test_esta_pc_sigue_en_99():
    assert identity.self_profile(_fila())["confidence"] == 99


# --------------------------------------------------------------------------- #
# El nombre genérico que da al conectarse (escucha pasiva, apagada de fábrica)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("clase, dicho, tipo, puntos", [
    ("dhcp_hostname", "iPhone", "Apple (iPhone)", 84),
    ("dhcp_hostname", "iPad", "Apple (iPad)", 84),
    ("dhcp_hostname", "MacBookPro", "Apple (Mac)", 84),
    ("dhcp_fqdn", "iPad.local", "Apple (iPad)", 84),
    ("dhcp_hostname", "Galaxy-S23", "Samsung (movil)", 84),
    # Una caja de tele con Android da el mismo nombre que un móvil: vale lo que ya vale su «android-dhcp».
    ("dhcp_hostname", "android-3f2a9b", "Movil (Android)", 72),
    ("dhcp_hostname", "localhost", None, 0),
    ("dhcp_hostname", "ESP32", None, 0),
    ("dhcp_hostname", "", None, 0),
    ("dhcp_fqdn", None, None, 0),
    ("dhcp_param_list", "iPad", None, 0),
])
def test_un_nombre_generico_no_es_nombre_pero_dice_que_es(db, clase, dicho, tipo, puntos):
    fila = _fila(mac="DA:00:00:00:00:07", vendor="MAC aleatoria / localmente administrada")
    perfil = _ronda(db, fila, pasivo=[{"kind": clase, "value": dicho}])
    assert perfil["detected_name"] is None and perfil["detected_type"] == tipo
    if tipo:
        dato = _dato(perfil, "type")
        assert (dato["confidence"], dato["source"]) == (puntos, "DHCP (nombre que da el equipo)")


def test_y_se_dice_de_donde_sale(db):
    from agent.identity_explain import summary
    fila = _fila(mac="DA:00:00:00:00:07")
    perfil = _ronda(db, fila, pasivo=[{"kind": "dhcp_hostname", "value": "iPad"}])
    assert summary(fila, perfil) == "Creemos que es un iPad: lo dice el nombre que da al conectarse."
