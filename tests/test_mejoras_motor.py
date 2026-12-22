"""Correcciones del motor de red y estadisticas mas honestas."""
import socket
import threading
from datetime import datetime, timedelta, timezone

import agent.discovery as discovery
from db.repositories import DeviceMetricRepository, DeviceRepository


# --------------------------------------------------------------------------- #
# resolve_hostname: no puede tocar el estado global del proceso
# --------------------------------------------------------------------------- #
def test_resolver_nombres_no_altera_el_timeout_global(monkeypatch):
    """`socket.setdefaulttimeout()` es GLOBAL a todo el proceso.

    Se llamaba desde decenas de hilos a la vez, asi que unos pisaban el valor de
    otros y el ajuste se filtraba a los sockets de mDNS, SSDP, SNMP y las huellas
    HTTP que corren en paralelo. Ademas `gethostbyaddr` ni siquiera lo respeta.
    """
    previo = socket.getdefaulttimeout()
    socket.setdefaulttimeout(12.5)          # valor propio de la aplicacion
    try:
        monkeypatch.setattr(discovery.socket, "gethostbyaddr",
                            lambda ip: ("equipo.local", [], [ip]))
        assert discovery.resolve_hostname("192.168.1.5") == "equipo.local"
        assert socket.getdefaulttimeout() == 12.5, "no debe tocarse el ajuste global"
    finally:
        socket.setdefaulttimeout(previo)


def test_resolver_nombres_descarta_los_genericos(monkeypatch):
    for generico in ("localhost", "LOCALHOST.", "host.docker.internal"):
        monkeypatch.setattr(discovery.socket, "gethostbyaddr",
                            lambda ip, n=generico: (n, [], [ip]))
        assert discovery.resolve_hostname("192.168.1.5") is None


def test_resolver_nombres_devuelve_none_si_falla(monkeypatch):
    def revienta(ip):
        raise socket.herror(1, "sin PTR")
    monkeypatch.setattr(discovery.socket, "gethostbyaddr", revienta)
    assert discovery.resolve_hostname("192.168.1.5") is None


def test_un_dns_lento_no_bloquea_el_escaneo(monkeypatch):
    """Si el DNS de la red no contesta, el inventario debe salir igual.

    El hostname es un dato opcional: esperar por el retrasaba TODO el ciclo.
    """
    liberar = threading.Event()

    def lento(ip):
        if ip.endswith(".9"):
            liberar.wait(30)                 # nunca contesta dentro del plazo
            return ("tarde.local", [], [ip])
        return ("rapido.local", [], [ip])

    monkeypatch.setattr(discovery.socket, "gethostbyaddr", lento)
    monkeypatch.setattr(discovery, "list_active_subnets", lambda: [])
    monkeypatch.setattr(discovery, "_local_macs", lambda: set())
    monkeypatch.setattr(discovery, "arp_scan_subnet",
                        lambda cidr, iface=None, timeout=3.0, retry=1: [
                            {"ip": "192.168.1.5", "mac": "AA:BB:CC:00:00:05"},
                            {"ip": "192.168.1.9", "mac": "AA:BB:CC:00:00:09"},
                        ])
    sub = discovery.ActiveSubnet(iface="eth0", local_ip="192.168.1.2",
                                 cidr="192.168.1.0/24", gateway="192.168.1.1",
                                 host_count=254)

    inicio = datetime.now(timezone.utc)
    try:
        devices = discovery.discover(subnets=[sub], hostname_deadline=1.0)
        transcurrido = (datetime.now(timezone.utc) - inicio).total_seconds()

        assert transcurrido < 8, "el plazo debe cortar la espera del DNS lento"
        por_ip = {d.ip: d for d in devices}
        assert por_ip["192.168.1.5"].hostname == "rapido.local"
        assert por_ip["192.168.1.9"].hostname is None, "sin respuesta = sin hostname"
    finally:
        liberar.set()


# --------------------------------------------------------------------------- #
# Sondeo de puertos concurrente
# --------------------------------------------------------------------------- #
def test_el_sondeo_de_puertos_es_concurrente(monkeypatch):
    """En serie, 20 puertos cerrados costaban mas de 3 s POR EQUIPO."""
    from agent import identity_service

    activos = []
    pico = {"maximo": 0}
    cerrojo = threading.Lock()

    def conexion_falsa(direccion, timeout=None):
        with cerrojo:
            activos.append(1)
            pico["maximo"] = max(pico["maximo"], len(activos))
        threading.Event().wait(0.05)
        with cerrojo:
            activos.pop()
        if direccion[1] in (80, 443):
            class Falso:
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return Falso()
        raise OSError("cerrado")

    monkeypatch.setattr(identity_service.socket, "create_connection", conexion_falsa)
    abiertos = identity_service.probe_open_ports("192.168.1.5", ports=[22, 80, 443, 8080, 9100])

    assert abiertos == [80, 443]
    assert pico["maximo"] > 1, "los puertos deben probarse en paralelo"


def test_el_sondeo_sin_puertos_no_falla():
    from agent import identity_service
    assert identity_service.probe_open_ports("192.168.1.5", ports=[]) == []


# --------------------------------------------------------------------------- #
# Percentiles en vez de media
# --------------------------------------------------------------------------- #
def test_percentiles_revelan_los_picos_que_la_media_esconde(db):
    """Una red con picos ocasionales tiene buena media y mala experiencia."""
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:01", ip="192.168.1.5",
                                    hostname=None, vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)
    # 90 muestras buenas de 10 ms y 10 picos de 400 ms.
    for indice in range(90):
        metrics.add(device_id, reachable=True, latency_ms=10.0, packet_loss_pct=0.0,
                    ts=ahora - timedelta(minutes=indice))
    for indice in range(10):
        metrics.add(device_id, reachable=True, latency_ms=400.0, packet_loss_pct=0.0,
                    ts=ahora - timedelta(minutes=90 + indice))

    resumen = metrics.series(device_id, hours=6, buckets=24)["summary"]

    assert resumen["samples"] == 100
    assert resumen["p50_latency_ms"] == 10.0, "el dia a dia es de 10 ms"
    assert resumen["p95_latency_ms"] == 400.0, "el p95 debe delatar los picos"
    assert resumen["max_latency_ms"] == 400.0
    # La media (49 ms) no describe ninguna de las dos realidades: ni el uso normal
    # ni los picos. Por eso el panel muestra p50 y p95 en su lugar.
    assert 45 < resumen["avg_latency_ms"] < 55


def test_el_percentil_usa_el_rango_mas_cercano(db):
    """Convencion fijada: con el 5% justo de muestras lentas, el p95 es el limite.

    Se deja escrito porque el resultado sorprende: 95 muestras buenas y 5 malas
    dan p95 = valor bueno. Es correcto (el 95% esta en o por debajo de ese valor)
    y conviene que un cambio futuro de metodo no pase inadvertido.
    """
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:0F", ip="192.168.1.15",
                                    hostname=None, vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)
    for indice in range(95):
        metrics.add(device_id, reachable=True, latency_ms=10.0, packet_loss_pct=0.0,
                    ts=ahora - timedelta(minutes=indice))
    for indice in range(5):
        metrics.add(device_id, reachable=True, latency_ms=400.0, packet_loss_pct=0.0,
                    ts=ahora - timedelta(minutes=95 + indice))

    resumen = metrics.series(device_id, hours=6, buckets=24)["summary"]
    assert resumen["p95_latency_ms"] == 10.0
    assert resumen["max_latency_ms"] == 400.0, "el maximo si delata el pico"


def test_percentiles_sin_muestras_son_nulos(db):
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:02", ip="192.168.1.6",
                                    hostname=None, vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    resumen = metrics.series(device_id)["summary"]
    assert resumen["p50_latency_ms"] is None
    assert resumen["p95_latency_ms"] is None


def test_los_no_alcanzables_no_cuentan_como_latencia(db):
    """Un equipo que no responde no tiene latencia: no puede bajar el percentil."""
    devices, metrics = DeviceRepository(db), DeviceMetricRepository(db)
    device_id = devices.upsert_seen(mac="AA:BB:CC:00:00:03", ip="192.168.1.7",
                                    hostname=None, vendor=None, device_type=None,
                                    is_random_mac=False).device_id
    ahora = datetime.now(timezone.utc)
    metrics.add(device_id, reachable=True, latency_ms=20.0, packet_loss_pct=0.0, ts=ahora)
    for indice in range(9):
        metrics.add(device_id, reachable=False, latency_ms=None, packet_loss_pct=100.0,
                    ts=ahora - timedelta(minutes=indice + 1))

    resumen = metrics.series(device_id, hours=2, buckets=12)["summary"]
    assert resumen["p50_latency_ms"] == 20.0
    assert resumen["availability_pct"] == 10.0
