"""Cache de DNS inverso: un callback que llega tarde no alarga ni resucita entradas.

La prueba test_la_cache_caduca_y_esta_acotada fallaba a veces con la maquina
cargada: wait() vuelve en cuanto la consulta termina, pero el callback que la
guarda puede correr despues; la caducidad se contaba desde el callback.
"""
from concurrent.futures import Future

import agent.discovery as discovery


def _hecha(nombre, cuando):
    f = Future()
    f.set_result((nombre, cuando))
    return f


def test_la_caducidad_se_cuenta_desde_que_termino_la_consulta(monkeypatch):
    reloj = {"t": 1000.0}
    monkeypatch.setattr(discovery.time, "monotonic", lambda: reloj["t"])
    cache = discovery._HostnameCache()
    futuro = _hecha("tv-salon", 1000.0)                 # termino a las 1000
    cache._inflight["10.0.0.5"] = ("AA:00:00:00:00:05", futuro)
    reloj["t"] = 1000.0 + cache.POSITIVE_TTL - 1        # el callback corre tarde
    cache._store("10.0.0.5", "AA:00:00:00:00:05", futuro)
    mac, nombre, caduca = cache._entries["10.0.0.5"]
    assert (mac, nombre) == ("AA:00:00:00:00:05", "tv-salon")
    assert caduca == 1000.0 + cache.POSITIVE_TTL, "no desde la hora del callback"
    assert "10.0.0.5" not in cache._inflight


def test_un_resultado_que_ya_nadie_espera_no_se_guarda(monkeypatch):
    cache = discovery._HostnameCache()
    viejo = _hecha("viejo", 1.0)
    cache._inflight["10.0.0.6"] = ("AA:00:00:00:00:06", viejo)
    cache.clear()                                       # p. ej. cambio de red
    cache._store("10.0.0.6", "AA:00:00:00:00:06", viejo)
    assert cache._entries == {}, "tras clear() no resucita"

    nuevo = Future()
    cache._inflight["10.0.0.7"] = ("BB:00:00:00:00:07", nuevo)   # ya se pregunta para otra MAC
    otro = _hecha("de-la-mac-anterior", 1.0)
    cache._store("10.0.0.7", "AA:00:00:00:00:07", otro)
    assert "10.0.0.7" not in cache._entries
    assert cache._inflight["10.0.0.7"][1] is nuevo, "la consulta vigente sigue esperada"


def test_una_consulta_que_falla_se_guarda_como_sin_nombre(monkeypatch):
    reloj = {"t": 50.0}
    monkeypatch.setattr(discovery.time, "monotonic", lambda: reloj["t"])
    cache = discovery._HostnameCache()
    f = Future()
    f.set_exception(OSError("sin PTR"))
    cache._inflight["10.0.0.8"] = ("AA:00:00:00:00:08", f)
    cache._store("10.0.0.8", "AA:00:00:00:00:08", f)
    assert cache._entries["10.0.0.8"] == ("AA:00:00:00:00:08", None, 50.0 + cache.NEGATIVE_TTL)


def test_resolve_de_punta_a_punta_sigue_rellenando_nombres(monkeypatch):
    monkeypatch.setattr(discovery.socket, "gethostbyaddr",
                        lambda ip: ("impresora.local", [], [ip]))
    cache = discovery._HostnameCache()
    equipo = discovery.DiscoveredDevice(mac="AA:00:00:00:00:09", ip="10.0.0.9", iface="eth0")
    assert cache.resolve([equipo], deadline=5.0) == 0
    assert equipo.hostname == "impresora.local"
