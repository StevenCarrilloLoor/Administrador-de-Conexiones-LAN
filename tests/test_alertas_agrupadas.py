"""Alertas con menos ruido: filtros y agrupacion.

En la red real habia 193 alertas: 96 de "equipo nuevo" (49 de MAC privadas que
rotan), 89 caidas de solo 3 equipos vigilados y 8 de suplantacion. Una lista
plana de 193 filas esconde lo importante.
"""
from datetime import datetime, timedelta, timezone


def _sembrar(app, seed):
    ahora = datetime.now(timezone.utc)
    repo = app.state.alert_repo
    movil = seed(app, mac="AA:BB:CC:00:00:22", ip="10.1.1.22", hostname="IPHONE").device_id
    privadas = [seed(app, mac=f"F2:1B:9C:AA:BB:{i:02X}", ip=f"10.1.1.{100 + i}",
                     hostname=None, vendor="MAC aleatoria / localmente administrada",
                     random_mac=True).device_id for i in range(5)]
    fijo = seed(app, mac="AC:84:C6:11:22:33", ip="10.1.1.30", hostname="tv").device_id
    ids = {"caidas": [], "privadas": [], "spoof": []}
    for minutos in range(10):        # 10 caidas del mismo vigilado
        ids["caidas"].append(repo.add("device_down", f"caida {minutos}", device_id=movil,
                                      severity="warning",
                                      ts=ahora - timedelta(minutes=minutos)))
    for indice, device_id in enumerate(privadas):
        ids["privadas"].append(repo.add("new_device", f"MAC privada {indice}",
                                        device_id=device_id, severity="info",
                                        ts=ahora - timedelta(hours=indice)))
    ids["fijo"] = repo.add("new_device", "tv nueva", device_id=fijo, severity="warning",
                           ts=ahora - timedelta(days=1))
    ids["spoof"].append(repo.add("arp_spoof_detected", "spoof", severity="critical",
                                 ts=ahora - timedelta(days=2)))
    repo.acknowledge(ids["spoof"][0])
    return movil, privadas, fijo, ids


async def test_la_lista_plana_no_cambia_de_forma(client, app, seed):
    _, _, fijo, ids = _sembrar(app, seed)
    r = await client.get("/api/alerts?limit=40")
    assert r.status_code == 200
    filas = r.json()
    assert isinstance(filas, list) and len(filas) == 17
    claves = {"id", "alert_type", "device_id", "message", "severity", "timestamp",
              "acknowledged"}
    assert all(claves <= set(f) for f in filas)
    tv = next(f for f in filas if f["id"] == ids["fijo"])
    assert tv["device_name"] == "tv" and tv["is_random_mac"] is False
    spoof = next(f for f in filas if f["alert_type"] == "arp_spoof_detected")
    assert spoof["device_name"] is None and spoof["acknowledged"] is True


async def test_agrupar_por_equipo_resume_caidas_y_mac_privadas(client, app, seed):
    movil, privadas, fijo, ids = _sembrar(app, seed)
    grupos = (await client.get("/api/alerts?group=1")).json()
    por_clave = {g["key"]: g for g in grupos}

    caidas = por_clave[f"device_down:{movil}"]
    assert caidas["count"] == 10 and caidas["unread"] == 10
    assert caidas["device_id"] == movil and caidas["device_name"] == "IPHONE"
    assert caidas["first_at"] < caidas["last_at"]
    assert caidas["last_message"] == "caida 0"
    assert sorted(caidas["alert_ids"]) == sorted(ids["caidas"])

    rotaciones = por_clave["new_device:random_mac"]
    assert rotaciones["count"] == 5 and rotaciones["random_mac"] is True
    assert sorted(rotaciones["device_ids"]) == sorted(privadas)
    assert rotaciones["device_id"] is None
    assert "5" in rotaciones["device_name"]

    assert por_clave[f"new_device:{fijo}"]["count"] == 1, "un equipo normal NO se mezcla"
    spoof = por_clave["arp_spoof_detected:none"]
    assert spoof["unread"] == 0 and spoof["severity"] == "critical"
    # Pendientes primero; lo ya visto al final.
    assert grupos[-1]["key"] == "arp_spoof_detected:none"
    assert len(grupos) == 4


async def test_agrupar_sin_juntar_mac_privadas(client, app, seed):
    _, privadas, _, _ = _sembrar(app, seed)
    grupos = (await client.get("/api/alerts?group=device&group_random=false")).json()
    assert sum(1 for g in grupos if g["alert_type"] == "new_device") == len(privadas) + 1


async def test_agrupar_por_tipo(client, app, seed):
    _sembrar(app, seed)
    grupos = (await client.get("/api/alerts?group=type")).json()
    assert {g["key"]: g["count"] for g in grupos} == {
        "device_down": 10, "new_device": 6, "arp_spoof_detected": 1}
    nuevos = next(g for g in grupos if g["key"] == "new_device")
    assert nuevos["severity"] == "warning", "la severidad del grupo es la mas alta"


async def test_filtros_por_severidad_y_estado(client, app, seed):
    _sembrar(app, seed)
    criticas = (await client.get("/api/alerts?severity=critical")).json()
    assert [a["alert_type"] for a in criticas] == ["arp_spoof_detected"]
    assert (await client.get("/api/alerts?severity=critical&state=unread")).json() == []
    leidas = (await client.get("/api/alerts?state=read")).json()
    assert len(leidas) == 1
    # state tiene prioridad sobre include_ack
    assert len((await client.get("/api/alerts?state=all&include_ack=false")).json()) == 17
    assert len((await client.get("/api/alerts?include_ack=false")).json()) == 16
    varios = (await client.get("/api/alerts?severity=info,warning&alert_type=new_device")).json()
    assert len(varios) == 6


async def test_filtro_por_equipo_y_limite_de_grupos(client, app, seed):
    movil, _, _, _ = _sembrar(app, seed)
    assert len((await client.get(f"/api/alerts?device_id={movil}")).json()) == 10
    assert len((await client.get("/api/alerts?group=1&limit=2")).json()) == 2


async def test_parametros_invalidos_dan_422(client):
    for consulta in ("severity=urgente", "state=pendiente", "group=mes", "severity=info,mala"):
        assert (await client.get(f"/api/alerts?{consulta}")).status_code == 422, consulta


async def test_group_cero_equivale_a_no_agrupar(client, app, seed):
    _sembrar(app, seed)
    filas = (await client.get("/api/alerts?group=0")).json()
    assert len(filas) == 17 and "message" in filas[0]


async def test_sin_alertas(client):
    assert (await client.get("/api/alerts?group=1")).json() == []
    assert (await client.get("/api/alerts")).json() == []


async def test_marcar_un_grupo_entero_con_sus_ids(client, app, seed):
    movil, _, _, _ = _sembrar(app, seed)
    grupos = (await client.get("/api/alerts?group=1")).json()
    caidas = next(g for g in grupos if g["key"] == f"device_down:{movil}")
    r = await client.post("/api/alerts/ack", json={"alert_ids": caidas["alert_ids"]})
    assert r.json()["acknowledged"] == 10
    despues = {g["key"]: g for g in (await client.get("/api/alerts?group=1")).json()}
    assert despues[f"device_down:{movil}"]["unread"] == 0
