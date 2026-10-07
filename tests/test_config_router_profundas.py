"""Frente de configuracion, lanzador e integracion del router (pruebas profundas).

1. Un alias del router con un emoji escapado en JavaScript como par de
   sustitutos UTF-16 ya no tumba la ronda de identificacion.
2. save_routed_interface reconoce lo mismo que configparser ("clave: valor",
   "[scan] ; comentario") y no escribe un config.ini que no se pueda cargar.
3. Con host IPv6 (::1) el lanzador y main.py componen URL con corchetes.
4. validate_router_url rechaza las IPv6 con un mensaje claro.

Nada sale a la red: los descubrimientos y sondeos se sustituyen, el cliente del
router no llega a crearse o tiene fetch_once sustituido, y config.ini es siempre
un archivo temporal.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

import agent.identity_service as identity
import api.config as cfgmod
import apppaths
import launcher
from agent.identity_service import IdentityService
from agent.router_integration import (
    RouterIdentityService,
    _decode_js_string,
    parse_huawei_user_devices,
    validate_router_url,
)
from api.config import Config, ConfigError
from db.repositories import DeviceProfileRepository, DeviceRepository, SettingsRepository

EMOJI_MOVIL = "\U0001f4f1"
REEMPLAZO = "\N{REPLACEMENT CHARACTER}"


def _js(codigo: str) -> str:
    """Escape de JavaScript tal como llega en el texto del router: barra, 'u'
    y cuatro cifras. Se compone por partes para que ningun editor ni
    herramienta lo convierta en el caracter antes de llegar al parser."""
    return "\\" + "u" + codigo


ALTO = _js("d83d")                  # primera mitad del emoji del movil
BAJO = _js("dcf1")                  # segunda mitad
PAR = ALTO + BAJO                   # el emoji completo, como lo escapa JavaScript


def _sin_sustitutos(texto: str) -> bool:
    """True si el texto se puede codificar en UTF-8 (lo que exige SQLite)."""
    try:
        texto.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


# --------------------------------------------------------------------------- #
# 1. Alias del router con pares de sustitutos
# --------------------------------------------------------------------------- #
def _huawei(*filas: tuple[str, str, str]) -> str:
    """GetUserDevInfoList con un USERDevice por (ip, mac, alias) y los 15 campos.

    El alias se escribe tal cual en el texto JavaScript, con sus barras.
    """
    partes = []
    for ip, mac, alias in filas:
        partes.append(
            f'new USERDevice("br0","{ip}","{mac}","SSID1","1","Online","DHCP",'
            f'"100","{alias}","1","0","Phone","{alias}","Smartphone","3600");'
        )
    return "function GetUserDevInfoList(){ " + " ".join(partes) + " }"


def test_el_par_de_sustitutos_escapado_se_lee_como_un_solo_emoji():
    payload = _huawei(("192.168.1.10", "aa:bb:cc:00:11:22", f"{PAR} Movil de Ana"))
    assert EMOJI_MOVIL not in payload, "el texto del router lleva el escape, no el emoji"
    fila = parse_huawei_user_devices(payload)[0]
    assert fila["user_alias"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert fila["hostname"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert _sin_sustitutos(fila["user_alias"])
    # Lo mismo que ya daba la rama JSON con el mismo texto.
    json_payload = ('[{"mac": "aa:bb:cc:00:11:22", "ip": "192.168.1.10", '
                    f'"hostname": "{PAR} Movil de Ana"}}]')
    assert parse_huawei_user_devices(json_payload)[0]["hostname"] == fila["hostname"]


def test_un_sustituto_suelto_se_cambia_por_el_caracter_de_reemplazo():
    """Caso limite: medio emoji (solo el sustituto alto, o solo el bajo)."""
    payload = _huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{ALTO} Movil"),
        ("192.168.1.11", "aa:bb:cc:00:11:23", f"Tablet {BAJO}"),
    )
    filas = parse_huawei_user_devices(payload)
    assert [f["user_alias"] for f in filas] == [f"{REEMPLAZO} Movil", f"Tablet {REEMPLAZO}"]
    # Rama JSON: json.loads junta los pares, pero deja un sustituto suelto.
    json_payload = f'[{{"mac": "aa:bb:cc:00:11:22", "hostname": "{ALTO} solo"}}]'
    assert parse_huawei_user_devices(json_payload)[0]["hostname"] == f"{REEMPLAZO} solo"


def test_la_lectura_de_respaldo_tambien_junta_los_sustitutos():
    """Una barra con 'x' y una sola cifra no es un escape valido en Python:
    ast.literal_eval falla y se usa la decodificacion propia, que tambien
    debe juntar el par."""
    roto = "\\" + "x4"
    assert _decode_js_string(f'"{PAR} Ana {roto}"') == f"{EMOJI_MOVIL} Ana x4"
    # Un escape del plano basico (la eñe) se sigue leyendo igual.
    assert _decode_js_string(f'"Ana {_js("00f1")}"') == "Ana \N{LATIN SMALL LETTER N WITH TILDE}"


def test_recortar_a_200_no_parte_el_emoji():
    alias = "a" * 199 + PAR
    fila = parse_huawei_user_devices(_huawei(("192.168.1.10", "aa:bb:cc:00:11:22", alias)))[0]
    assert fila["user_alias"] == "a" * 199 + EMOJI_MOVIL
    assert _sin_sustitutos(fila["user_alias"])


@pytest.fixture
def identificacion_sin_red(monkeypatch):
    """Ningun descubrimiento ni sondeo sale a la red."""
    monkeypatch.setattr(identity, "mdns_discover", lambda: {})
    monkeypatch.setattr(identity, "ssdp_discover", lambda: {})
    monkeypatch.setattr(identity, "wsd_discover", lambda: {})
    monkeypatch.setattr(IdentityService, "_probe_one", staticmethod(lambda ip: (None, [], {}, {})))


def _tres_equipos(db) -> list[int]:
    repo = DeviceRepository(db)
    return [
        repo.upsert_seen(mac, ip, None, None, None, False).device_id
        for mac, ip in (
            ("AA:BB:CC:00:11:22", "192.168.1.10"),
            ("AA:BB:CC:00:11:23", "192.168.1.11"),
            ("AA:BB:CC:00:11:24", "192.168.1.12"),
        )
    ]


def test_un_alias_con_emoji_no_impide_guardar_los_perfiles_de_todos(db, identificacion_sin_red):
    ids = _tres_equipos(db)
    clientes = parse_huawei_user_devices(_huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{PAR} Movil de Ana"),
        ("192.168.1.11", "aa:bb:cc:00:11:23", "Portatil-Oficina"),
    ))
    cache = {c["mac"]: c for c in clientes}
    resultado = IdentityService(db, router_clients_provider=lambda: cache).refresh()

    assert resultado["status"] == "ok", resultado
    assert resultado["scanned"] == 3
    perfiles = DeviceProfileRepository(db)
    assert all(perfiles.get(i) is not None for i in ids), "se guarda el perfil de TODOS"
    assert perfiles.get(ids[0])["detected_name"] == f"{EMOJI_MOVIL} Movil de Ana"
    assert perfiles.get(ids[1])["detected_name"] == "Portatil-Oficina"


def test_un_alias_con_medio_emoji_tampoco_impide_guardar(db, identificacion_sin_red):
    """Caso limite: el sustituto suelto se guarda como U+FFFD, sin error."""
    ids = _tres_equipos(db)
    clientes = parse_huawei_user_devices(_huawei(
        ("192.168.1.10", "aa:bb:cc:00:11:22", f"{ALTO} Movil roto"),
    ))
    cache = {c["mac"]: c for c in clientes}
    resultado = IdentityService(db, router_clients_provider=lambda: cache).refresh()

    assert resultado["status"] == "ok", resultado
    perfiles = DeviceProfileRepository(db)
    assert all(perfiles.get(i) is not None for i in ids)
    assert _sin_sustitutos(perfiles.get(ids[0])["detected_name"] or "")
