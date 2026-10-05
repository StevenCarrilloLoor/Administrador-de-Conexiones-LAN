"""Caches de los adaptadores locales y lista de dispositivos unica.

Enumerar los adaptadores de Windows costaba 23-35 ms y se hacia en cada
peticion de la lista, del detalle y del saludo del WebSocket.
"""
import pytest

import api.routers.devices as devices_mod
from agent.interfaces import ActiveSubnet
from api.routers.devices import TtlCache, network_context


def test_cache_reutiliza_dentro_del_ttl_y_cambia_con_la_fuente():
    cache = TtlCache(60)
    llamadas = []

    def fuente_a():
        llamadas.append("a")
        return ["a"]

    def fuente_b():
        llamadas.append("b")
        return ["b"]

    assert cache.get(fuente_a) == ["a"]
    assert cache.get(fuente_a) == ["a"]
    assert llamadas == ["a"], "dentro del TTL no se vuelve a calcular"
    assert cache.get(fuente_b) == ["b"], "otra fuente nunca recibe el dato de la anterior"
    assert llamadas == ["a", "b"]


def test_cache_caduca_y_no_guarda_los_fallos():
    cache = TtlCache(0)
    llamadas = []

    def fuente():
        llamadas.append(1)
        if len(llamadas) == 2:
            raise RuntimeError("fallo puntual")
        return ["ok"]

    cache.get(fuente)
    with pytest.raises(RuntimeError):
        cache.get(fuente)           # TTL 0: recalcula y falla
    assert cache.get(fuente) == ["ok"], "el fallo no quedo cacheado"
    assert len(llamadas) == 3


def test_las_redes_no_se_enumeran_en_cada_peticion(monkeypatch):
    llamadas = []

    def falsa():
        llamadas.append(1)
        return [ActiveSubnet("eth0", "10.1.1.114", "10.1.1.0/24", "10.1.1.1", 254,
                             "Intel(R) Wi-Fi 7")]

    monkeypatch.setattr(devices_mod, "list_active_subnets", falsa)
    primera = devices_mod.current_networks()
    segunda = devices_mod.current_networks()
    assert len(llamadas) == 1
    assert [s.cidr for s in primera] == [s.cidr for s in segunda] == ["10.1.1.0/24"]
    # La lista devuelta es una copia: añadir redes enrutadas no ensucia la cache.
    primera.append("basura")
    assert len(devices_mod.current_networks()) == 1


def test_si_enumerar_falla_la_lista_sigue_sin_redes(monkeypatch):
    def rota():
        raise OSError("sin permisos")
    monkeypatch.setattr(devices_mod, "list_active_subnets", rota)
    assert devices_mod.current_networks() == []


def test_clasificar_muchas_ips_da_lo_mismo_con_la_cache():
    """La interpretacion cacheada de IPs y redes no cambia ninguna etiqueta."""
    redes = [ActiveSubnet("wifi", "10.1.1.114", "10.1.1.0/24", "10.1.1.1", 254, "Wi-Fi"),
             ActiveSubnet("eth", "192.168.0.10", "192.168.0.0/24", "192.168.0.1", 254,
                          "Ethernet")]
    for _ in range(3):
        assert network_context("10.1.1.7", redes)["network_label"] == "Wi-Fi · 10.1.1.x"
        assert network_context("192.168.0.9", redes)["network_kind"] == "ethernet"
        assert network_context("172.16.5.4", redes)["network_label"] == "Red anterior · 172.16.5.x"
        assert network_context("fe80::1", redes)["network_kind"] == "historical"
        assert network_context("no-ip", redes)["network_label"] == "Red anterior"
        assert network_context(None, redes)["network_key"] == "historical:unknown"


async def test_exportar_eventos_rechaza_limites_absurdos(client):
    assert (await client.get("/api/export/events.json?limit=-1")).status_code == 422
    assert (await client.get("/api/export/events.csv?limit=0")).status_code == 422
    assert (await client.get("/api/export/events.json?limit=10")).status_code == 200


async def test_exportar_dispositivos_usa_la_misma_lista_que_la_api(client, app, seed):
    seed(app, mac="AA:BB:CC:00:00:31", ip="192.168.0.31", hostname="pc")
    exportado = (await client.get("/api/export/devices.json")).json()
    listado = (await client.get("/api/devices")).json()
    campos = ("display_name", "network_label", "network_kind", "connected_since", "online")
    assert [{k: d[k] for k in campos} for d in exportado] == \
        [{k: d[k] for k in campos} for d in listado]
