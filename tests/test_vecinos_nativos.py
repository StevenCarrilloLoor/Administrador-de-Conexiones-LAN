"""La tabla de vecinos de Windows se lee en números, no en el texto de `netsh`.

El texto de `netsh ... show neighbors` solo se entendía con los estados en inglés: en un
Windows en otro idioma ninguna fila contaba como confirmada y a la lista le faltaban
equipos. `GetIpNetTable2` da lo mismo sin palabras. Aquí se prueba el lector del búfer
(bytes → filas) con búferes construidos a mano, la llamada con una iphlpapi de mentira y
que las dos lecturas del programa (el barrido y las redes virtuales) pasen por él.
"""
from __future__ import annotations

import ctypes
import socket
import struct
import types

import pytest

import agent.discovery as discovery
import agent.virtual_networks as vn
from agent.discovery import _filas_de_vecinos

# Los originales, antes de que el fixture autouse de conftest los sustituya.
_NATIVA_REAL = discovery._tabla_nativa
_NETSH_REAL = discovery._tabla_de_netsh
_TABLA_REAL = discovery.windows_neighbor_scan_subnet

INALCANZABLE, INCOMPLETO, SONDEO, ESPERA, VIEJO, CONFIRMADO, FIJO = range(7)
ADAPTADOR = 12


def _fila(ip: str, mac: str, estado: int, *, indice: int = ADAPTADOR, largo: int = 6) -> bytes:
    """Una MIB_IPNET_ROW2 campo a campo, en los sitios que documenta Microsoft."""
    fila = bytearray(88)
    if ":" in ip:
        struct.pack_into("<H", fila, 0, 23)                          # AF_INET6 en Windows
        fila[8:24] = socket.inet_pton(socket.AF_INET6, ip)
    else:
        struct.pack_into("<H", fila, 0, 2)
        fila[4:8] = socket.inet_aton(ip)
    struct.pack_into("<I", fila, 28, indice)
    struct.pack_into("<Q", fila, 32, 0xAABBCCDD11223344)             # el LUID: no se usa
    fila[40:46] = bytes.fromhex(mac.replace(":", ""))
    struct.pack_into("<I", fila, 72, largo)
    struct.pack_into("<i", fila, 76, estado)
    struct.pack_into("<I", fila, 84, 30000)
    return bytes(fila)


def _tabla(*filas: bytes) -> bytes:
    return struct.pack("<II", len(filas), 0) + b"".join(filas)


ROUTER = _fila("192.168.50.1", "00:11:22:33:44:01", CONFIRMADO)


# --------------------------------------------------------------------------- #
# El lector del búfer
# --------------------------------------------------------------------------- #
def test_cada_estado_es_un_numero():
    bufer = _tabla(*(_fila(f"192.168.50.{20 + e}", "00:11:22:33:44:55", e) for e in range(7)))
    assert [(f["ip"], f["state"]) for f in _filas_de_vecinos(bufer, ADAPTADOR)] == [
        ("192.168.50.20", "unreachable"), ("192.168.50.21", "incomplete"),
        ("192.168.50.22", "probe"), ("192.168.50.23", "delay"), ("192.168.50.24", "stale"),
        ("192.168.50.25", "reachable"), ("192.168.50.26", "permanent")]


def test_solo_salen_los_vecinos_ipv4_con_mac_de_ese_adaptador():
    bufer = _tabla(
        ROUTER,
        _fila("192.168.50.1", "00:11:22:33:55:01", CONFIRMADO, indice=ADAPTADOR + 1),
        _fila("fe80::1", "00:11:22:33:44:01", CONFIRMADO),
        _fila("192.168.50.30", "00:00:00:00:00:00", INCOMPLETO, largo=0),
        _fila("192.168.50.31", "00:11:22:33:44:31", 9))              # un estado que no existe
    assert _filas_de_vecinos(bufer, ADAPTADOR) == [
        {"ip": "192.168.50.1", "mac": "00:11:22:33:44:01", "state": "reachable"}]


def test_una_tabla_vacia_no_es_un_fallo():
    assert _filas_de_vecinos(_tabla(), ADAPTADOR) == []


@pytest.mark.parametrize("bufer", [
    b"", b"\x01\x00", _tabla(ROUTER)[:-1], struct.pack("<II", 3, 0) + ROUTER])
def test_una_tabla_cortada_se_rechaza_en_vez_de_leer_basura(bufer):
    with pytest.raises(ValueError):
        _filas_de_vecinos(bufer, ADAPTADOR)


def test_multidifusion_mac_a_ceros_y_otras_redes_no_son_equipos():
    bufer = _tabla(
        ROUTER,
        _fila("224.0.0.251", "01:00:5e:00:00:fb", FIJO),
        _fila("192.168.50.255", "ff:ff:ff:ff:ff:ff", CONFIRMADO),
        _fila("192.168.50.40", "00:00:00:00:00:00", CONFIRMADO),
        _fila("192.168.50.41", "01:11:22:33:44:41", CONFIRMADO),
        _fila("10.0.0.9", "00:11:22:33:44:09", CONFIRMADO),
        _fila("192.168.50.42", "00:11:22:33:44:42", VIEJO))
    filas = _filas_de_vecinos(bufer, ADAPTADOR)
    assert discovery._vecinos_de(filas, "192.168.50.0/24") == [
        {"ip": "192.168.50.1", "mac": "00:11:22:33:44:01"}]
    assert discovery._vecinos_de(filas, "192.168.50.0/24", discovery._ESTADOS_DUDOSOS) == [
        {"ip": "192.168.50.42", "mac": "00:11:22:33:44:42"}]


def test_el_texto_de_netsh_y_la_tabla_nativa_dan_las_mismas_filas():
    texto = ("Interface 12: Wi-Fi\n\nInternet Address   Physical Address   Type\n"
             "192.168.50.1      00-11-22-33-44-01  Reachable\n"
             "192.168.50.42     00-11-22-33-44-42  Stale\n"
             "192.168.50.43     Unreachable        Unreachable\n")
    bufer = _tabla(ROUTER, _fila("192.168.50.42", "00:11:22:33:44:42", VIEJO),
                   _fila("192.168.50.43", "00:00:00:00:00:00", INALCANZABLE, largo=0))
    assert discovery._filas_de_netsh(texto) == _filas_de_vecinos(bufer, ADAPTADOR)


# --------------------------------------------------------------------------- #
# La llamada a Windows
# --------------------------------------------------------------------------- #
class _Iphlpapi:
    def __init__(self, bufer: bytes = b"", codigo: int = 0):
        self.memoria = ctypes.create_string_buffer(bufer, len(bufer))
        self.codigo, self.familia, self.liberadas = codigo, None, []

    def GetIpNetTable2(self, familia, destino):
        self.familia = familia.value
        if self.codigo == 0:
            destino._obj.value = ctypes.addressof(self.memoria)
        return self.codigo

    def FreeMibTable(self, tabla):
        self.liberadas.append(tabla.value)


@pytest.fixture
def windows(monkeypatch):
    def poner(falsa):
        monkeypatch.setattr(discovery.sys, "platform", "win32")
        monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(iphlpapi=falsa), raising=False)
        return falsa
    return poner


def test_se_pide_ipv4_y_la_memoria_se_devuelve(windows):
    falsa = windows(_Iphlpapi(_tabla(ROUTER)))
    assert _NATIVA_REAL(ADAPTADOR) == [
        {"ip": "192.168.50.1", "mac": "00:11:22:33:44:01", "state": "reachable"}]
    assert falsa.familia == 2
    assert falsa.liberadas == [ctypes.addressof(falsa.memoria)], "una vez, y la misma"


def test_sin_ningun_vecino_windows_dice_que_no_hay(windows):
    windows(_Iphlpapi(codigo=1168))                                  # ERROR_NOT_FOUND
    assert _NATIVA_REAL(ADAPTADOR) == []


def test_si_windows_no_la_da_no_se_sabe(windows):
    windows(_Iphlpapi(codigo=5))
    assert _NATIVA_REAL(ADAPTADOR) is None


def test_una_cuenta_disparatada_no_se_lee_y_la_memoria_se_devuelve(windows):
    falsa = windows(_Iphlpapi(struct.pack("<II", 0xFFFFFFF0, 0)))
    assert _NATIVA_REAL(ADAPTADOR) is None
    assert len(falsa.liberadas) == 1


def test_fuera_de_windows_no_se_llama_a_nada(monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "linux")
    assert _NATIVA_REAL(ADAPTADOR) is None


# --------------------------------------------------------------------------- #
# Un solo lector, con netsh de respaldo
# --------------------------------------------------------------------------- #
def _netsh(monkeypatch, texto="", codigo=0):
    ordenes = []

    def run(args, **kw):
        ordenes.append(args[0])
        return types.SimpleNamespace(returncode=codigo, stdout=texto)
    monkeypatch.setattr(discovery.subprocess, "run", run)
    monkeypatch.setattr(discovery, "_tabla_de_netsh", _NETSH_REAL)
    return ordenes


def test_con_la_tabla_nativa_no_se_lanza_netsh(monkeypatch):
    ordenes = _netsh(monkeypatch)
    filas = [{"ip": "192.168.50.1", "mac": "00:11:22:33:44:01", "state": "reachable"}]
    monkeypatch.setattr(discovery, "_tabla_nativa", lambda indice: list(filas))
    assert discovery.leer_vecinos(ADAPTADOR) == filas and ordenes == []


def test_sin_la_nativa_se_lee_netsh(monkeypatch):
    ordenes = _netsh(monkeypatch, "192.168.50.1  00-11-22-33-44-01  Reachable\n")
    assert discovery.leer_vecinos(ADAPTADOR) == [
        {"ip": "192.168.50.1", "mac": "00:11:22:33:44:01", "state": "reachable"}]
    assert ordenes == ["netsh"]


def test_sin_ninguna_de_las_dos_no_se_sabe(monkeypatch):
    _netsh(monkeypatch, codigo=1)
    assert discovery.leer_vecinos(ADAPTADOR) is None


class _Socket:
    def __init__(self, *a):
        pass

    def settimeout(self, t):
        pass

    def sendto(self, datos, destino):
        pass

    def close(self):
        pass


def test_el_barrido_usa_la_tabla_nativa(monkeypatch):
    """En un Windows en español el texto dice otra palabra; el número es el mismo."""
    monkeypatch.setattr(discovery.sys, "platform", "win32")
    monkeypatch.setattr(discovery.socket, "socket", _Socket)
    monkeypatch.setattr(discovery.time, "sleep", lambda s: None)
    monkeypatch.setattr(discovery, "_best_interface_index", lambda ip: ADAPTADOR)
    ordenes = _netsh(monkeypatch, "192.168.50.1  00-11-22-33-44-01  Accesible\n")
    pedidos = []

    def nativa(indice):
        pedidos.append(indice)
        return _filas_de_vecinos(_tabla(
            ROUTER, _fila("192.168.50.42", "00:11:22:33:44:42", ESPERA)), indice)
    monkeypatch.setattr(discovery, "_tabla_nativa", nativa)
    dudosos = []
    filas = _TABLA_REAL("192.168.50.0/24", "192.168.50.10", gateway="192.168.50.1", dudosos=dudosos)
    assert filas == [{"ip": "192.168.50.1", "mac": "00:11:22:33:44:01"}]
    assert dudosos == [{"ip": "192.168.50.42", "mac": "00:11:22:33:44:42"}]
    assert pedidos == [ADAPTADOR] and ordenes == []


def _zerotier():
    red = types.SimpleNamespace(description="ZeroTier Virtual Port", cidr="10.144.0.0/16",
                                local_ip="10.144.0.10", gateway=None, iface="x")
    return vn.VirtualNetworks(subnets_provider=lambda: [red],
                              ifindex_provider=lambda: {"10.144.0.10": ADAPTADOR},
                              tailscale_runner=lambda: None, sendarp=lambda ip: None)


def test_las_redes_virtuales_usan_el_mismo_lector(monkeypatch):
    monkeypatch.setattr(discovery, "leer_vecinos", lambda indice: _filas_de_vecinos(_tabla(
        _fila("10.144.0.20", "02:11:22:33:44:20", CONFIRMADO),
        _fila("10.144.0.21", "02:11:22:33:44:21", VIEJO),
        _fila("10.144.0.22", "02:11:22:33:44:22", FIJO)), indice))
    red = _zerotier().status()["networks"][0]
    assert [(p["ip"], p["state"]) for p in red["peers"]] == [
        ("10.144.0.20", "activo ahora"), ("10.144.0.21", "visto antes")]


def test_si_no_se_pudo_leer_la_red_virtual_lo_dice(monkeypatch):
    """Antes un fallo de netsh salía como «no ha hablado todavía con ningún equipo»."""
    monkeypatch.setattr(discovery, "leer_vecinos", lambda indice: None)
    red = _zerotier().status()["networks"][0]
    assert red["peers"] == []
    assert red["note"] == "No se pudo leer la tabla de vecinos de este adaptador."
