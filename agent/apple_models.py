"""Que aparato de Apple es, por el identificador que el mismo publica.

Los equipos de Apple anuncian por mDNS su identificador interno («iPhone15,2»,
«AudioAccessory5,1»). La FAMILIA sale del prefijo, sin ambiguedad. El nombre
comercial solo se pone si esta en la tabla; si no, queda el identificador.
"""
from __future__ import annotations

import re
from typing import Optional

_ID = re.compile(r"^(iPhone|iPad|iPod|Watch|AppleTV|AudioAccessory|MacBookPro|MacBookAir|MacBook|Macmini|MacPro"
                 r"|iMacPro|iMac|Mac|RealityDevice)(\d{1,2}),(\d{1,2})$")
_FAMILIA = {"iPhone": "Apple (iPhone)", "iPad": "Apple (iPad)", "iPod": "Apple (iPhone/iPod)",
            "Watch": "Reloj (Apple Watch)", "AppleTV": "TV / Streaming (Apple TV)",
            "AudioAccessory": "Altavoz / Audio (HomePod)"}
_NOMBRES = {
    "AppleTV5,3": "Apple TV HD", "AppleTV6,2": "Apple TV 4K (1.ª gen.)", "AppleTV11,1": "Apple TV 4K (2.ª gen.)",
    "AppleTV14,1": "Apple TV 4K (3.ª gen.)", "AudioAccessory1,1": "HomePod", "AudioAccessory1,2": "HomePod",
    "AudioAccessory5,1": "HomePod mini", "AudioAccessory6,1": "HomePod (2.ª gen.)",
    "iPhone10,3": "iPhone X", "iPhone10,6": "iPhone X", "iPhone11,2": "iPhone XS", "iPhone11,8": "iPhone XR",
    "iPhone12,1": "iPhone 11", "iPhone12,3": "iPhone 11 Pro", "iPhone12,5": "iPhone 11 Pro Max",
    "iPhone12,8": "iPhone SE (2.ª gen.)", "iPhone13,1": "iPhone 12 mini", "iPhone13,2": "iPhone 12",
    "iPhone13,3": "iPhone 12 Pro", "iPhone13,4": "iPhone 12 Pro Max", "iPhone14,2": "iPhone 13 Pro",
    "iPhone14,3": "iPhone 13 Pro Max", "iPhone14,4": "iPhone 13 mini", "iPhone14,5": "iPhone 13",
    "iPhone14,6": "iPhone SE (3.ª gen.)", "iPhone14,7": "iPhone 14", "iPhone14,8": "iPhone 14 Plus",
    "iPhone15,2": "iPhone 14 Pro", "iPhone15,3": "iPhone 14 Pro Max", "iPhone15,4": "iPhone 15",
    "iPhone15,5": "iPhone 15 Plus", "iPhone16,1": "iPhone 15 Pro", "iPhone16,2": "iPhone 15 Pro Max",
    "iPhone17,1": "iPhone 16 Pro", "iPhone17,2": "iPhone 16 Pro Max", "iPhone17,3": "iPhone 16",
    "iPhone17,4": "iPhone 16 Plus",
}


def familia(modelo: object) -> Optional[str]:
    m = _ID.match(str(modelo or "").strip())
    return None if m is None else _FAMILIA.get(m.group(1), "Apple (Mac)" if "Mac" in m.group(1) else None)


def comercial(modelo: object) -> Optional[str]:
    """«iPhone15,2» → «iPhone 14 Pro»; None si no esta en la tabla."""
    return _NOMBRES.get(str(modelo or "").strip())


def nombrar(modelo: Optional[str]) -> Optional[str]:
    """Para mostrar: «iPhone 14 Pro (iPhone15,2)». En la base se guarda lo que el equipo dijo."""
    nombre = comercial(modelo)
    return f"{nombre} ({modelo})" if nombre else modelo
