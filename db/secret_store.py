"""Cifrado en reposo de los secretos guardados en `settings`.

La base de datos vive junto al ejecutable, en una carpeta de usuario normal: un
token de Telegram o una contraseña SMTP en texto plano ahi los puede leer
cualquier programa que corra con ese usuario, o quien copie el archivo.

En Windows se usa **DPAPI** (`CryptProtectData`), la API del propio sistema para
esto: la clave la deriva y custodia Windows a partir de la cuenta de usuario, asi
que no hay ninguna clave maestra que guardar en el repositorio ni que pedirle al
usuario, y el dato solo se descifra en esta maquina y con esta cuenta.

Fuera de Windows (la suite de tests tambien corre en Linux) no hay un equivalente
sin dependencias, asi que el valor se guarda marcado como no protegido: se degrada
de forma explicita y visible, nunca en silencio.

Compatibilidad: los valores guardados por versiones anteriores no tienen prefijo y
se siguen leyendo tal cual, de modo que actualizar no obliga a reconfigurar nada.
"""
from __future__ import annotations

import base64
import sys

_DPAPI_PREFIX = "dpapi:"
_PLAIN_PREFIX = "plain:"
# Descripcion que Windows asocia al blob; util al auditar credenciales del usuario.
_ENTROPY_LABEL = "AdministradorLAN"


def _windows() -> bool:
    return sys.platform == "win32"


def _dpapi_call(data: bytes, protect: bool) -> bytes | None:
    """Llama a CryptProtectData/CryptUnprotectData. None si no se puede."""
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_char))]

        def blob(payload: bytes) -> DATA_BLOB:
            buffer = ctypes.create_string_buffer(payload, len(payload))
            return DATA_BLOB(len(payload), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32

        source = blob(data)
        entropy = blob(_ENTROPY_LABEL.encode("utf-8"))
        result = DATA_BLOB()
        function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        # (in, descripcion, entropia, reservado, prompt, flags, out)
        ok = function(ctypes.byref(source), None, ctypes.byref(entropy),
                      None, None, 0, ctypes.byref(result))
        if not ok:
            return None
        try:
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            kernel32.LocalFree(result.pbData)
    except Exception:
        return None


def protect(value: str) -> str:
    """Devuelve el valor listo para guardar en `settings`."""
    if value is None:
        return ""
    raw = str(value).encode("utf-8")
    if not raw:
        return ""
    if _windows():
        encrypted = _dpapi_call(raw, protect=True)
        if encrypted is not None:
            return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")
    return _PLAIN_PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(stored: str | None) -> str:
    """Recupera el valor original. Acepta el formato antiguo sin prefijo."""
    if not stored:
        return ""
    text = str(stored)
    if text.startswith(_DPAPI_PREFIX):
        try:
            encrypted = base64.b64decode(text[len(_DPAPI_PREFIX):].encode("ascii"))
        except Exception:
            return ""
        decrypted = _dpapi_call(encrypted, protect=False) if _windows() else None
        # Un blob DPAPI de otro usuario o de otra maquina no se puede descifrar:
        # se devuelve vacio para que la aplicacion pida el secreto otra vez en vez
        # de intentar autenticarse con basura.
        return decrypted.decode("utf-8", "replace") if decrypted is not None else ""
    if text.startswith(_PLAIN_PREFIX):
        try:
            return base64.b64decode(text[len(_PLAIN_PREFIX):].encode("ascii")).decode("utf-8", "replace")
        except Exception:
            return ""
    return text  # valor heredado de una version anterior, guardado sin prefijo


def is_legacy(stored: str | None) -> bool:
    """True si el valor se guardo en claro, sin prefijo (versiones antiguas)."""
    return bool(stored) and not str(stored).startswith((_DPAPI_PREFIX, _PLAIN_PREFIX))


def is_protected(stored: str | None) -> bool:
    """True si el valor almacenado esta cifrado con DPAPI."""
    return bool(stored) and str(stored).startswith(_DPAPI_PREFIX)
