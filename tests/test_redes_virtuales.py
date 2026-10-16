"""Redes virtuales (Tailscale, ZeroTier, Radmin VPN, Hamachi) y diagnostico de
visibilidad de las redes fisicas. Nada de esto sale a la red en las pruebas."""
import json
import time
import types

import pytest

import agent.discovery as discovery
from agent.virtual_networks import (VirtualNetworks, parse_neighbors, parse_tailscale,
                                    tipo_de)

# Salida real de netsh en la PC del usuario (Radmin VPN), con un par anadido.
NETSH_RADMIN = """
Interface 25: Radmin VPN

Internet Address                              Physical Address   Type
--------------------------------------------  -----------------  -----------
26.0.0.1                                      02-00-00-00-51-00  Reachable
26.10.20.30                                   02-50-c3-11-22-33  Reachable
26.40.50.60                                   02-50-c3-44-55-66  Stale
26.70.80.90                                   Unreachable        Unreachable
26.255.255.255                                ff-ff-ff-ff-ff-ff  Permanent
224.0.0.22                                    01-00-5e-00-00-16  Permanent
"""

TAILSCALE_JSON = json.dumps({
    "BackendState": "Running",
    "Self": {"HostName": "MARINA_LEGION", "TailscaleIPs": ["100.111.247.38", "fd7a::1"]},
    "Peer": {
        "a": {"HostName": "knee-socks", "OS": "windows", "TailscaleIPs": ["100.104.178.38"],
              "Online": True, "Active": True, "CurAddr": "190.1.2.3:41641", "Relay": "mia",
              "LastSeen": "0001-01-01T00:00:00Z"},
        "b": {"HostName": "movil-viejo", "OS": "android", "TailscaleIPs": ["100.117.64.14"],
              "Online": False, "CurAddr": "", "Relay": "mia",
              "LastSeen": "2026-10-01T20:00:00Z"},
        "c": {"HostName": "servidor", "OS": "linux", "TailscaleIPs": ["100.110.144.9"],
              "Online": True, "Active": True, "CurAddr": "", "Relay": "mia"},
    },
})


def _sub(desc, cidr, local_ip, gateway=None):
    return types.SimpleNamespace(description=desc, cidr=cidr, local_ip=local_ip,
                                 gateway=gateway, iface="x")


# --------------------------------------------------------------------------- #
# Lectura
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("desc, esperado", [
    ("ZeroTier Virtual Port", "zerotier"),
    ("Famatech Radmin VPN Ethernet Adapter", "radmin"),
    ("LogMeIn Hamachi Virtual Ethernet Adapter", "hamachi"),
    ("Hyper-V Virtual Ethernet Adapter", None),        # WSL: no es una red con amigos
    ("Fortinet Virtual Ethernet Adapter (NDIS 6.30)", None),
    ("Intel(R) Ethernet Controller I226-V", None),
])
def test_solo_las_redes_de_pares(desc, esperado):
    tipo = tipo_de(desc)
    assert (tipo[0] if tipo else None) == esperado


def test_los_vecinos_distinguen_activo_ahora_de_visto_antes():
    filas = parse_neighbors(NETSH_RADMIN, "26.0.0.0/8", excluir={"26.227.22.43", "26.0.0.1"})
    assert filas == [
        {"ip": "26.10.20.30", "mac": "02:50:C3:11:22:33", "online": True, "state": "activo ahora"},
        {"ip": "26.40.50.60", "mac": "02:50:C3:44:55:66", "online": None, "state": "visto antes"},
    ]


def test_un_vecino_inalcanzable_con_mac_no_cuenta():
    # Windows conserva la MAC de algunos ausentes y los marca Unreachable.
    salida = NETSH_RADMIN + "26.11.22.33   02-50-c3-77-88-99  Unreachable\n"
    filas = parse_neighbors(salida, "26.0.0.0/8", excluir={"26.227.22.43", "26.0.0.1"})
    assert "26.11.22.33" not in [f["ip"] for f in filas]


def test_tailscale_detenido_no_ensena_la_lista_vieja():
    # Con Tailscale detenido, `status --json` sigue trayendo los equipos conocidos
    # (con Online=false): ensenarlos haria creer que se sabe quien esta.
    detenido = json.loads(TAILSCALE_JSON)
    detenido["BackendState"] = "Stopped"
    svc, _ = _servicio(tailscale=json.dumps(detenido))
    ts = svc.status()["networks"][0]
    assert ts["connected"] is False and ts["peers"] == []
    assert ts["state"] == "Detenida: Tailscale está desconectado en esta PC"


def test_tailscale_conectado_lista_a_todos_con_su_estado():
    datos = parse_tailscale(TAILSCALE_JSON)
    assert datos["state"] == "Running" and datos["self"] == {"name": "MARINA_LEGION",
                                                             "ip": "100.111.247.38"}
    nombres = [p["name"] for p in datos["peers"]]
    assert nombres == ["knee-socks", "servidor", "movil-viejo"], "en linea primero"
    amigo = datos["peers"][0]
    assert amigo == {"name": "knee-socks", "ip": "100.104.178.38", "os": "windows",
                     "online": True, "active": True, "state": "en línea", "last_seen": None,
                     "direct": True, "relay": None}
    assert datos["peers"][1]["direct"] is False and datos["peers"][1]["relay"] == "mia"
    assert datos["peers"][2]["last_seen"] == "2026-10-01T20:00:00Z"


@pytest.mark.parametrize("texto", ["", "no es json", "[]"])
def test_un_estado_de_tailscale_ilegible_no_rompe(texto):
    datos = parse_tailscale(texto)
    assert datos["peers"] == []


# --------------------------------------------------------------------------- #
# Servicio
# --------------------------------------------------------------------------- #
def _servicio(*, tailscale=TAILSCALE_JSON, sendarp=None, netsh=NETSH_RADMIN):
    subredes = [_sub("Famatech Radmin VPN Ethernet Adapter", "26.0.0.0/8", "26.227.22.43",
                     gateway="26.0.0.1"),
                _sub("LogMeIn Hamachi Virtual Ethernet Adapter", "25.0.0.0/8", "25.33.159.168"),
                _sub("Hyper-V Virtual Ethernet Adapter", "172.22.0.0/20", "172.22.0.1")]
    llamadas = {"netsh": 0, "tailscale": 0}

    def leer_netsh(indice):
        llamadas["netsh"] += 1
        return netsh if indice == 25 else (
            "25.0.0.1   7a-79-19-00-00-01  Stale\n25.1.2.3   7a-79-19-aa-bb-cc  Reachable\n")

    def leer_tailscale():
        llamadas["tailscale"] += 1
        return tailscale
    svc = VirtualNetworks(subnets_provider=lambda: subredes,
                          ifindex_provider=lambda: {"26.227.22.43": 25, "25.33.159.168": 23},
                          neighbors_runner=leer_netsh, tailscale_runner=leer_tailscale,
                          sendarp=sendarp)
    return svc, llamadas


def test_el_estado_junta_tailscale_y_las_redes_de_nivel_2():
    svc, _ = _servicio()
    redes = svc.status()["networks"]
    assert [r["name"] for r in redes] == ["Tailscale", "Radmin VPN", "Hamachi"], "WSL fuera"
    radmin, hamachi = redes[1], redes[2]
    assert [p["ip"] for p in radmin["peers"]] == ["26.10.20.30", "26.40.50.60"], \
        "sin la puerta virtual 26.0.0.1"
    assert [p["ip"] for p in hamachi["peers"]] == ["25.1.2.3"], "sin el nodo 25.0.0.1"
    assert redes[0]["connected"] is True and redes[0]["peers"][0]["name"] == "knee-socks"


def test_tailscale_desconectado_lo_dice_sin_inventar_equipos():
    svc, _ = _servicio(tailscale=json.dumps({"BackendState": "NoState", "Peer": {}}))
    ts = svc.status()["networks"][0]
    assert ts["connected"] is False and ts["peers"] == []
    assert ts["state"] == "Tailscale no está conectado ahora mismo"
    assert "no se puede saber" in ts["note"]


def test_sin_tailscale_instalado_no_aparece():
    svc, _ = _servicio(tailscale=None)
    assert [r["name"] for r in svc.status()["networks"]] == ["Radmin VPN", "Hamachi"]


def test_la_lectura_se_guarda_un_rato_y_refresh_la_rehace():
    svc, llamadas = _servicio()
    svc.status()
    svc.status()
    assert llamadas == {"netsh": 2, "tailscale": 1}, "la segunda sale de la cache"
    svc.status(force=True)
    assert llamadas["tailscale"] == 2


def test_comprobar_ahora_pregunta_solo_a_los_conocidos(monkeypatch):
    preguntadas = []

    def falso(ip):
        preguntadas.append(ip)
        return "02:50:C3:11:22:33" if ip == "26.10.20.30" else None
    svc, _ = _servicio(sendarp=falso)
    redes = svc.status(check=True)["networks"]
    assert sorted(preguntadas) == ["25.1.2.3", "26.10.20.30", "26.40.50.60"], \
        "solo los pares ya conocidos, nunca el rango entero"
    radmin = redes[1]
    assert radmin["checked"] is True
    assert [(p["ip"], p["state"], p["online"]) for p in radmin["peers"]] == [
        ("26.10.20.30", "en línea", True), ("26.40.50.60", "no contesta", False)]


def test_comprobar_ahora_tiene_plazo(monkeypatch):
    import agent.virtual_networks as vn
    monkeypatch.setattr(vn, "CHECK_BUDGET", 0.3)

    def lento(ip):
        time.sleep(1.0)
        return None
    svc, _ = _servicio(sendarp=lento)
    inicio = time.perf_counter()
    redes = svc.status(check=True)["networks"]
    assert time.perf_counter() - inicio < 0.9
    assert {p["state"] for p in redes[1]["peers"]} == {"sin respuesta a tiempo"}


def test_un_adaptador_sin_indice_lo_explica():
    svc = VirtualNetworks(
        subnets_provider=lambda: [_sub("ZeroTier Virtual Port", "10.144.0.0/16", "10.144.147.210")],
        ifindex_provider=lambda: {}, neighbors_runner=lambda i: "", tailscale_runner=lambda: None)
    red = svc.status()["networks"][0]
    assert red["peers"] == [] and "No se pudo leer" in red["note"]


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
async def test_la_api_de_redes_virtuales(client, app, monkeypatch):
    svc, _ = _servicio()
    app.state.virtual_networks = svc
    r = await client.get("/api/network/virtual")
    assert r.status_code == 200
    assert [n["name"] for n in r.json()["networks"]] == ["Tailscale", "Radmin VPN", "Hamachi"]


async def test_la_api_explica_lo_que_vio_el_ultimo_barrido(client, monkeypatch):
    sub = discovery.ActiveSubnet(iface="eth0", local_ip="192.168.0.83", cidr="192.168.0.0/24",
                                 gateway="192.168.0.1", host_count=254)
    otra = discovery.ActiveSubnet(iface="wifi", local_ip="10.0.0.5", cidr="10.0.0.0/24",
                                  gateway="10.0.0.1", host_count=254)
    vacia = discovery.ActiveSubnet(iface="usb", local_ip="172.16.0.5", cidr="172.16.0.0/24",
                                   gateway="172.16.0.1", host_count=254)
    monkeypatch.setattr(discovery, "_ULTIMOS", {})
    discovery._anotar_barrido(sub, [{"ip": "192.168.0.1"}, {"ip": "192.168.0.83"}],
                              direct=0, windows=0, sendarp=2, ciego=True)
    discovery._anotar_barrido(otra, [{"ip": "10.0.0.1"}, {"ip": "10.0.0.9"}],
                              direct=2, windows=2, sendarp=0, ciego=False)
    discovery._anotar_barrido(vacia, [], direct=0, windows=0, sendarp=0, ciego=True)
    redes = {n["cidr"]: n for n in (await client.get("/api/network/visibility")).json()["networks"]}
    assert [a["kind"] for a in redes["192.168.0.0/24"]["notices"]] == ["solo_router", "npcap_ciego"]
    assert redes["192.168.0.0/24"]["others"] == 0 and redes["192.168.0.0/24"]["gateway_seen"]
    assert redes["10.0.0.0/24"]["notices"] == [] and redes["10.0.0.0/24"]["others"] == 1
    assert [a["kind"] for a in redes["172.16.0.0/24"]["notices"]] == ["nadie"]
