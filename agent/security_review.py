"""Revision de seguridad de la casa: que esta expuesto, por que importa y que hacer.

Solo usa lo que la app ya sabe (puertos vistos: agent/port_review.py, Wi-Fi, lo que el
router cuenta por UPnP). No prueba contrasenas ni busca fallos: un hallazgo es un hecho observado.
Cada uno tiene una clave estable para que su dueño pueda darlo por bueno.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable, Optional

from db.repositories import iso, parse_iso

from .port_review import PUERTOS, RIESGOS, abiertos, evaluar  # noqa: F401  (PUERTOS se importa desde aqui)
from .router_upnp import tipo_de_ip

ORDEN = {"alta": 0, "media": 1, "baja": 2, "info": 3}
RECIENTE = timedelta(days=30)

# Expuestos a internet, estos son graves siempre: se atacan a diario y de forma automática.
SENSIBLES = {80, 443, 5000, 5001, 8000, 8080, 8443} | RIESGOS.keys()


def _hallazgo(key: str, severity: str, title: str, text: str, action: str, *,
              device_id: Optional[int] = None, seen_at: Optional[str] = None) -> dict:
    return {"key": key, "severity": severity, "title": title, "text": text, "action": action,
            "device_id": device_id, "seen_at": seen_at}


def _regla(m: dict) -> dict:
    """{key, severity} de un puerto que el router deja entrar desde internet."""
    serio = m["internal_port"] in SENSIBLES or m["external_port"] in SENSIBLES
    return {"key": f"abierto:{m['protocol']}:{m['external_port']}:{m['internal_ip']}:{m['internal_port']}",
            "severity": "alta" if serio else "media"}


def desde_fuera(igd: Optional[dict]) -> Optional[dict[tuple[str, int], list[dict]]]:
    """{(ip, puerto): reglas del router que llevan a el por TCP}. None = no se le ha podido preguntar."""
    if not igd or not igd.get("available"):
        return None
    salida: dict[tuple[str, int], list[dict]] = {}
    for m in igd["mappings"]:
        if m["enabled"] and str(m["protocol"]).upper() == "TCP":
            salida.setdefault((m["internal_ip"], int(m["internal_port"])), []).append(_regla(m))
    return salida


def _de_equipos(filas: list[dict], perfiles: dict, nombre: Callable, now: datetime, puertos: dict,
                fuera: dict, por_ip: dict) -> list[dict]:
    salida = []
    for fila in filas:
        visto = parse_iso(fila.get("last_seen"))
        if visto is None or now - visto > RECIENTE:
            continue
        perfil = perfiles.get(int(fila["id"])) or {}
        tipo = fila.get("custom_type") or perfil.get("detected_type") or fila.get("device_type")
        for puerto, abierto_el in abiertos(perfil, puertos.get(int(fila["id"]))).items():
            r = evaluar(puerto, tipo)
            suya = (por_ip.get(fila.get("ip")) or {}).get("id") == fila["id"]
            # Si se entra desde internet ya sale con la regla del router: dos veces lo mismo confunde.
            if r["severity"] is None or suya and (fila["ip"], puerto) in fuera:
                continue
            # La clave lleva la MAC: aceptar el Telnet de un equipo no acepta el de otro.
            salida.append({**_hallazgo(f"puerto:{fila['mac']}:{puerto}", r["severity"],
                                       f"{nombre(fila)}: {r['service']}", f"Tiene abierto el puerto {puerto} en tu red.",
                                       r["action"], device_id=int(fila["id"]), seen_at=abierto_el), "port": puerto})
        if fila.get("trust") == "desconocido":
            salida.append(_hallazgo(f"desconocido:{fila['mac']}", "media",
                                    f"{nombre(fila)}: marcado como desconocido y sigue entrando",
                                    "Tú lo marcaste como desconocido y se le ha visto en el último mes.",
                                    "Cambia la contraseña del Wi‑Fi: es la única forma de que no vuelva.",
                                    device_id=int(fila["id"]), seen_at=fila.get("last_seen")))
    return salida


def _del_router(igd: Optional[dict], por_ip: dict, nombre: Callable) -> list[dict]:
    if not igd or not igd.get("available"):
        return []
    salida = []
    for m in igd["mappings"]:
        if not m["enabled"]:
            continue
        fila = por_ip.get(m["internal_ip"])
        quien = nombre(fila) if fila else m["internal_ip"]
        regla = _regla(m)
        pista = f" La abrió «{m['description']}»." if m["description"] else ""
        salida.append(_hallazgo(
            regla["key"], regla["severity"],
            f"Desde internet se puede entrar a {quien} por el puerto {m['external_port']}",
            f"El router lleva el puerto {m['external_port']} ({m['protocol']}) al puerto {m['internal_port']} de "
            f"{m['internal_ip']}.{pista}",
            "Si no lo abriste tú, bórralo en la sección de puertos (NAT o UPnP) del router y revisa ese equipo."
            if regla["severity"] == "alta" else "Los juegos y las videollamadas abren puertos así. Si no reconoces el programa, "
            "bórralo en el router.",
            device_id=int(fila["id"]) if fila else None))
    if not igd.get("complete", True):
        salida.append(_hallazgo(
            "puertos_sin_leer", "info", "No se pudo leer entera la lista de puertos abiertos",
            "El router dejó de contestar a mitad: puede haber puertos abiertos que no salen aquí.",
            "Vuelve a comprobarlo dentro de un momento, o míralo en la sección de puertos (NAT o UPnP) del router."))
    elif not salida:
        salida.append(_hallazgo(
            "upnp", "baja", "Los programas de tu red pueden abrir puertos del router",
            "El router tiene UPnP encendido. Ahora mismo no hay ningún puerto abierto así.",
            "Si nadie juega en línea con consola o PC, puedes apagar UPnP en el router."))
    tipo = tipo_de_ip(igd.get("external_ip"))
    if tipo in ("cgnat", "privada"):
        salida.append(_hallazgo(
            f"ip:{tipo}", "info",
            "Tu proveedor te comparte la dirección con otros clientes" if tipo == "cgnat"
            else "Tienes un router detrás de otro",
            "Desde internet no se puede llegar a tu casa directamente: protege, pero abrir puertos o jugar como "
            "anfitrión no funcionará." if tipo == "cgnat" else
            "El router recibe una dirección privada: hay otro aparato (normalmente el del proveedor) delante.",
            "Si necesitas entrar desde fuera, pide al proveedor una IP pública." if tipo == "cgnat" else
            "Pon el primero en modo puente si tienes problemas con juegos o al abrir puertos."))
    return salida


def revisar(filas: list[dict], perfiles: dict, *, now: datetime, nombre: Callable[[dict], str],
            igd: Optional[dict] = None, avisos_wifi: Optional[list[dict]] = None,
            aceptados: Optional[dict[str, str]] = None, por_ip: Optional[dict] = None,
            puertos: Optional[dict] = None, revisados: Optional[dict] = None) -> dict:
    """{findings, accepted, counts, checked, ports_reviewed}. `igd` None = no se le pregunto al router.
    `puertos` y `revisados`: PortRepository.registro() y .revisiones()."""
    hallazgos = _de_equipos(filas, perfiles, nombre, now, puertos or {}, desde_fuera(igd) or {}, por_ip or {})
    hallazgos += _del_router(igd, por_ip or {}, nombre)
    for a in avisos_wifi or []:
        hallazgos.append(_hallazgo(f"wifi:{a['key']}:{a.get('bssid') or ''}", a["severity"], a["title"],
                                   a["text"], ""))
    sin_revisar = [f for f in filas if not f.get("trust") and not f.get("custom_name")
                   and (v := parse_iso(f.get("last_seen"))) and now - v <= timedelta(days=7)]
    if sin_revisar:
        hallazgos.append(_hallazgo(
            "sin_revisar", "baja",
            f"{len(sin_revisar)} equipo{'s' if len(sin_revisar) > 1 else ''} de esta semana sin revisar",
            "Todavía no dijiste si son tuyos, de casa o de visita. Un intruso se escondería ahí.",
            "Repásalos en Dispositivos y marca de quién es cada uno."))
    aceptados = aceptados or {}
    hallazgos.sort(key=lambda h: (ORDEN[h["severity"]], h["title"]))
    pendientes = [h for h in hallazgos if h["key"] not in aceptados]
    return {
        "findings": pendientes,
        "accepted": [{**h, "accepted_at": aceptados[h["key"]]} for h in hallazgos if h["key"] in aceptados],
        "counts": {g: sum(h["severity"] == g for h in pendientes) for g in ORDEN},
        "checked": {"devices": sum(1 for f in filas if (perfiles.get(int(f["id"])) or {}).get("last_identified")),
                    "router": None if igd is None else bool(igd.get("available")),
                    "wifi": avisos_wifi is not None},
        # Los que contestaron a una revision de puertos; del resto solo se conoce la lista corta.
        "ports_reviewed": sum(1 for f in filas if ((revisados or {}).get(int(f["id"])) or {}).get("answered"))}


class AceptadosRepository:
    """Hallazgos que el dueño ya vio y da por buenos."""

    def __init__(self, db):
        self.db = db

    def todos(self) -> dict[str, str]:
        with self.db.connect() as c:
            return {r["key"]: r["accepted_at"] for r in c.execute("SELECT key, accepted_at FROM security_accepted")}

    def aceptar(self, key: str, now: datetime) -> None:
        with self.db.connect() as c:
            c.execute("INSERT INTO security_accepted (key, accepted_at) VALUES (?, ?)"
                      " ON CONFLICT(key) DO UPDATE SET accepted_at = excluded.accepted_at", (key, iso(now)))

    def quitar(self, key: str) -> bool:
        with self.db.connect() as c:
            return c.execute("DELETE FROM security_accepted WHERE key = ?", (key,)).rowcount > 0
