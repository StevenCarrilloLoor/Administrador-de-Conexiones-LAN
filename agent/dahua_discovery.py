"""Lo que un equipo Dahua dice de si mismo por su propio descubrimiento (DHIP, UDP 37810).

Una camara, un grabador o un videoportero Dahua contesta sin clave su modelo, su
clase y su version. Aqui solo esta la pregunta y como se lee la respuesta; quien
pregunta es agent/identity_service.py (dahua_info), a un equipo cada vez.

La pregunta es una constante a proposito: por ese mismo puerto se aceptan ordenes
que cambian la configuracion del aparato, asi que el metodo no es un parametro.

El formato no lo documenta Dahua: sale de varios proyectos que coinciden. Por eso
ante cualquier cosa rara se devuelve {} y el equipo queda como estaba.

La respuesta trae tambien el numero de serie y la MAC. No salen de este modulo.
"""
from __future__ import annotations

import json
import re
import struct

PUERTO = 37810
FUENTE = "Dahua (descubrimiento propio)"      # evidence_memory.da_senales mira que empiece por «Dahua»

_CABECERA = struct.Struct("<I4sIIIIII")
_PREGUNTA = b'{"method":"DHDiscover.search","params":{"mac":"","uni":1}}'
SONDA = _CABECERA.pack(32, b"DHIP", 0, 0, len(_PREGUNTA), 0, len(_PREGUNTA), 0) + _PREGUNTA

_MAX_BYTES = 8192
_RESPUESTA = "client.notifyDevInfo"
_CAMPOS = ("DeviceType", "DeviceClass", "Vendor", "Version", "MachineName")
_PAREJA = re.compile(r'"([A-Za-z]{1,40})"\s*:\s*"([^"\\]{0,120})"')

_POR_CLASE = {
    "VTH": "Videoportero (monitor interior)", "VTO": "Videoportero (exterior)",
    "NVR": "Grabador NVR", "XVR": "Grabador DVR/XVR", "HCVR": "Grabador DVR/XVR", "DVR": "Grabador DVR/XVR",
    "SD": "Camara IP PTZ", "IPC": "Camara IP",
}
_NO_SON_NOMBRES = {clase.lower() for clase in _POR_CLASE} | {
    "ptz", "general", "virtual", "device", "camera", "ip camera", "intercom", "dahua"}
# Un tramo largo con cifras a los dos lados de una letra: la serie, aunque no venga en su
# campo. «Cocina2024» no lo es.
_PARECE_SERIE = re.compile(r"(?<![a-z0-9])(?=[a-z]*\d+[a-z]+\d)[a-z0-9]{10,}(?![a-z0-9])", re.I)


def _limpio(valor: object) -> str:
    """Texto de una linea y corto; "" si no era texto."""
    if not isinstance(valor, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in valor).split())[:80]


def leer(datos: bytes) -> dict:
    """{campo: texto} de una respuesta, solo de los campos permitidos; {} si no lo es."""
    if not _CABECERA.size < len(datos) <= _MAX_BYTES:
        return {}
    largo_cabecera, magia, _, _, largo, _, _, _ = _CABECERA.unpack_from(datos)
    if largo_cabecera != _CABECERA.size or magia != b"DHIP" or largo > len(datos) - _CABECERA.size:
        return {}
    texto = datos[_CABECERA.size:_CABECERA.size + largo].decode("utf-8", "replace").strip("\x00\r\n ")
    try:
        mensaje = json.loads(texto)
    except (ValueError, RecursionError):
        # Hay aparatos que mandan el JSON con una comilla sin cerrar.
        campos = dict(_PAREJA.findall(texto))
        if campos.get("method") != _RESPUESTA:
            return {}
    else:
        parametros = mensaje.get("params") if isinstance(mensaje, dict) else None
        campos = parametros.get("deviceInfo") if isinstance(parametros, dict) else None
        if not isinstance(campos, dict) or mensaje.get("method") != _RESPUESTA:
            return {}
    leido = {campo: valor for campo in _CAMPOS if (valor := _limpio(campos.get(campo)))}
    # De fabrica, el nombre del aparato es muchas veces su numero de serie o su clase.
    serie, nombre = _limpio(campos.get("SerialNo")).lower(), leido.get("MachineName", "").lower()
    de_clase = {leido.get(campo, "").lower() for campo in ("DeviceType", "DeviceClass", "Vendor")} | _NO_SON_NOMBRES
    if nombre and (nombre in de_clase or _PARECE_SERIE.search(nombre) or (
            serie and (serie in nombre or nombre in serie))):
        del leido["MachineName"]
    return leido


def observaciones(leido: dict) -> list[dict]:
    """Las evidencias de una respuesta, con la misma forma que las de la huella web."""
    salida: list[dict] = []

    def anotar(kind: str, value: object, confidence: int) -> None:
        if value:
            salida.append({"kind": kind, "value": value, "confidence": confidence, "source": FUENTE})

    marca, modelo = leido.get("Vendor", "").lower(), leido.get("DeviceType", "")
    # Otras marcas venden aparatos hechos por Dahua: si dice otra, no se le pone esta.
    if leido and (marca in ("", "general") or "dahua" in marca):
        anotar("manufacturer", "Dahua Technology", 92)
    # Sin un numero es la clase repetida («VTH»), no un modelo.
    anotar("model", modelo if re.search(r"\d", modelo) else None, 95)
    anotar("type", _POR_CLASE.get(leido.get("DeviceClass", "").upper()), 92)
    anotar("name", leido.get("MachineName"), 84)
    anotar("system", f"versión {leido['Version']}" if leido.get("Version") else None, 72)
    return salida
