"""Bootstrap de Npcap: nombres de version raros, comillas en la ruta y espera
del instalador. Nada sale a la red ni ejecuta PowerShell ni el instalador."""
import os
import types

import pytest

from agent import npcap_bootstrap as nb


def _pagina(monkeypatch, html):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return html.encode("utf-8")

    monkeypatch.setattr(nb.urllib.request, "urlopen", lambda *a, **k: Resp())


@pytest.mark.parametrize("html, esperado", [
    # El nombre se usa tal cual: antes "1.9" se rehacia como "1.09" (no existe).
    ("<a href='npcap-1.88.exe'></a><a href='npcap-1.9.exe'></a>", "npcap-1.88.exe"),
    ("<a href='npcap-1.9.exe'></a><a href='npcap-1.10.exe'></a>", "npcap-1.10.exe"),
    ("<a href='npcap-1.9.exe'></a>", "npcap-1.9.exe"),
    # Una version de tres cifras gana a una de dos.
    ("<a href='npcap-1.99.exe'></a><a href='npcap-1.100.exe'></a>", "npcap-1.100.exe"),
    # Las de depuracion, OEM o betas con sufijo no casan.
    ("<a href='npcap-1.90-debug.exe'></a><a href='npcap-1.88.exe'></a>", "npcap-1.88.exe"),
])
def test_elige_la_mayor_y_conserva_su_nombre(monkeypatch, html, esperado):
    _pagina(monkeypatch, html)
    assert nb.latest_installer_url() == f"https://npcap.com/dist/{esperado}"


def test_una_pagina_sin_versiones_usa_el_respaldo(monkeypatch):
    _pagina(monkeypatch, "<html>mantenimiento</html>")
    assert nb.latest_installer_url() == nb.FALLBACK_INSTALLER_URL


def _powershell(monkeypatch, salida):
    ordenes = []

    def falso(args, **kwargs):
        ordenes.append(args)
        return types.SimpleNamespace(stdout=salida, returncode=0)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(nb.subprocess, "run", falso)
    return ordenes


def test_una_comilla_en_la_ruta_no_rompe_la_verificacion(monkeypatch):
    ordenes = _powershell(monkeypatch, "Valid\nCN=Insecure.Com LLC, O=Insecure.Com LLC\n")
    ok, detalle = nb.verify_installer_signature(r"C:\Users\O'Neil\AppData\Local\Temp\npcap-1.88.exe")
    assert ok is True and "Valid" in detalle
    comando = ordenes[0][-1]
    assert "-LiteralPath 'C:\\Users\\O''Neil\\AppData\\Local\\Temp\\npcap-1.88.exe'" in comando


@pytest.mark.parametrize("salida, valido", [
    ("Valid\nCN=Insecure.Com LLC\n", True),
    ("Valid\nCN=Otra Empresa\n", False),          # firmada, pero por otro
    ("NotSigned\n", False),
    ("HashMismatch\nCN=Insecure.Com LLC\n", False),
    ("", False),
])
def test_solo_vale_la_firma_valida_del_proyecto(monkeypatch, salida, valido):
    _powershell(monkeypatch, salida)
    ok, _ = nb.verify_installer_signature(r"C:\Temp\npcap-1.88.exe")
    assert ok is valido


def test_si_powershell_falla_no_se_da_por_buena(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")

    def roto(*a, **k):
        raise OSError("powershell no existe")
    monkeypatch.setattr(nb.subprocess, "run", roto)
    ok, detalle = nb.verify_installer_signature(r"C:\Temp\x.exe")
    assert ok is False and "no se pudo verificar" in detalle


def _instalador(monkeypatch, *, termina_en, instalado_en):
    """Proceso del instalador que termina en la vuelta `termina_en` y Npcap que
    aparece instalado en la consulta `instalado_en` (None = nunca)."""
    vueltas = {"poll": 0, "consulta": 0}

    class Proc:
        def poll(self):
            vueltas["poll"] += 1
            return 0 if vueltas["poll"] >= termina_en else None

    def instalado():
        vueltas["consulta"] += 1
        return instalado_en is not None and vueltas["consulta"] >= instalado_en

    import agent.platform_checks as pc
    monkeypatch.setattr(nb.subprocess, "Popen", lambda args: Proc())
    monkeypatch.setattr(pc, "npcap_installed", instalado)
    monkeypatch.setattr(nb.time, "sleep", lambda s: None)
    return vueltas


def test_espera_hasta_que_npcap_queda_instalado(monkeypatch):
    _instalador(monkeypatch, termina_en=99, instalado_en=4)
    assert nb.launch_installer_and_wait("npcap.exe", wait_timeout=60, poll=1) is True


def test_si_el_usuario_cancela_no_espera_el_plazo_entero(monkeypatch):
    vueltas = _instalador(monkeypatch, termina_en=2, instalado_en=None)
    assert nb.launch_installer_and_wait("npcap.exe", wait_timeout=900, poll=2,
                                        grace_after_exit=3) is False
    assert vueltas["consulta"] <= 6, "no recorre los 900 s"


def test_el_servicio_que_tarda_un_poco_tras_cerrar_el_instalador_cuenta(monkeypatch):
    _instalador(monkeypatch, termina_en=1, instalado_en=3)
    assert nb.launch_installer_and_wait("npcap.exe", grace_after_exit=8) is True
