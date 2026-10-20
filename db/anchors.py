"""Anclas de identidad por equipo (tabla device_anchors, v7).

Lo que un equipo anuncia de si mismo y no cambia aunque cambie su IP: el nombre
que da por DHCP, su sistema (vendor class), su lista de parametros DHCP... Las
escribe la escucha pasiva (agent/passive_listener.py) por lotes y las lee la
identificacion. Solo para MAC que ya estan en el inventario: aqui no se crean
equipos. Tope de anclas por equipo: se conservan las mas recientes.
"""
from __future__ import annotations

from .database import Database

ANCLAS_MAX_POR_EQUIPO = 50

_UPSERT = """
    INSERT INTO device_anchors (device_id, kind, value, source, first_seen, last_seen, count)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(device_id, kind, value) DO UPDATE SET
        last_seen = MAX(device_anchors.last_seen, excluded.last_seen),
        count = device_anchors.count + excluded.count
"""

_RECORTAR = """
    DELETE FROM device_anchors
     WHERE device_id = ?
       AND (kind, value) NOT IN (
           SELECT kind, value FROM device_anchors WHERE device_id = ?
            ORDER BY last_seen DESC LIMIT ?)
"""


class DeviceAnchorRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_by_mac(self, lote: dict[str, list[dict]], source: str = "DHCP") -> int:
        """Guarda {MAC: [{kind, value, first_seen, last_seen, count}]}. Devuelve
        cuantas anclas se escribieron (las de MAC desconocidas se ignoran)."""
        if not lote:
            return 0
        macs = [str(mac).upper() for mac in lote]
        escritas = 0
        with self.db.connect() as c:
            marcas = ",".join("?" * len(macs))
            ids = {str(row["mac"]).upper(): int(row["id"]) for row in c.execute(
                f"SELECT id, mac FROM devices WHERE mac IN ({marcas})", macs)}
            for mac, items in lote.items():
                device_id = ids.get(str(mac).upper())
                if device_id is None:
                    continue
                for item in items:
                    kind, value = str(item.get("kind") or ""), str(item.get("value") or "")
                    if not kind or not value:
                        continue
                    c.execute(_UPSERT, (device_id, kind, value[:200], source,
                                        item.get("first_seen"), item.get("last_seen"),
                                        int(item.get("count") or 1)))
                    escritas += 1
                c.execute(_RECORTAR, (device_id, device_id, ANCLAS_MAX_POR_EQUIPO))
        return escritas

    def by_device(self) -> dict[int, list[dict]]:
        """{device_id: [{kind, value, source, first_seen, last_seen, count}]}."""
        out: dict[int, list[dict]] = {}
        with self.db.connect() as c:
            for row in c.execute(
                    "SELECT device_id, kind, value, source, first_seen, last_seen, count "
                    "FROM device_anchors ORDER BY last_seen DESC"):
                out.setdefault(int(row["device_id"]), []).append({
                    "kind": row["kind"], "value": row["value"], "source": row["source"],
                    "first_seen": row["first_seen"], "last_seen": row["last_seen"],
                    "count": int(row["count"]),
                })
        return out
