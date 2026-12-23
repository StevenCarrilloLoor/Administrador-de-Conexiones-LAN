"""«Cerrar y abrir ahora»: primero la nueva lista, luego se devuelve la red, y nunca sin aplicación.

Con dobles: aquí no se abre ni se cierra la aplicación de verdad. Los avisos y la espera
de Windows sí son los reales, con un Python diminuto que termina solo.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import types
from types import SimpleNamespace

import httpx
import pytest

import api.config as config
import launcher
from agent import relaunch, startup
from api.config import Config

solo_windows = pytest.mark.skipif(sys.platform != "win32", reason="avisos y procesos de Windows")


# -- el relevo en Windows --------------------------------------------------------------------- #
@solo_windows
def test_el_aviso_solo_existe_mientras_alguien_lo_espera():
    turno = f"{os.getpid()}-prueba"
    with relaunch.crear_aviso(turno) as mio:
        assert mio.esperar(0) is False
        with relaunch.abrir_aviso(turno) as suyo:
            assert suyo.dar()
        assert mio.esperar(5) is True
    assert relaunch.abrir_aviso(turno) is None, "una nueva que llega tarde tiene que irse"


@solo_windows
def test_la_nueva_no_sigue_hasta_que_la_vieja_termina_de_verdad():
    vieja = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    turno, resultado, listo = f"{vieja.pid}-prueba", [], threading.Event()

    def nueva():
        resultado.append(relaunch.esperar_turno(turno, espera=60))
        listo.set()
    with relaunch.crear_aviso(turno) as aviso:
        hilo = threading.Thread(target=nueva, daemon=True)
        hilo.start()
        assert aviso.esperar(30), "avisa de que está lista"
        assert not listo.wait(0.3), "la vieja sigue viva: no puede seguir"
        vieja.stdin.close()         # la vieja termina sola
        assert listo.wait(30) and resultado == [True]
    vieja.wait(30)


@solo_windows
def test_si_la_vieja_no_termina_a_tiempo_la_nueva_sigue_y_no_dice_que_termino(caplog):
    """Mejor intentarlo (si el puerto está cogido, se verá al arrancar) que quedarse sin ninguna."""
    vieja = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    turno = f"{vieja.pid}-prueba"
    try:
        with caplog.at_level("INFO"), relaunch.crear_aviso(turno):
            assert relaunch.esperar_turno(turno, espera=0.1) is True
        assert "sigue abierta" in caplog.text and "ha terminado" not in caplog.text
    finally:
        vieja.stdin.close()
        vieja.wait(30)


@solo_windows
@pytest.mark.parametrize("turno", ["", "abc", "0-x", "999999999-x", "12"])
def test_sin_nadie_esperando_no_hay_relevo(turno):
    assert relaunch.esperar_turno(turno) is False


@pytest.fixture
def exe(monkeypatch, tmp_path):
    """Un «AdministradorLAN.exe» de mentira; lo que haga la nueva se decide en cada prueba."""
    datos = SimpleNamespace(llamadas=[], nueva=lambda turno: SimpleNamespace(poll=lambda: None),
                            ruta=str(tmp_path / "AdministradorLAN.exe"))

    def popen(args, **kw):
        datos.llamadas.append((args, kw))
        return datos.nueva(args[1].removeprefix(relaunch.ARGUMENTO))
    monkeypatch.setattr(relaunch.subprocess, "Popen", popen)
    return datos


def _contesta(turno):
    with relaunch.abrir_aviso(turno) as aviso:
        aviso.dar()
    return SimpleNamespace(poll=lambda: None)


@solo_windows
def test_se_lanza_como_aplicacion_independiente(exe, monkeypatch, tmp_path):
    propia = tmp_path / "_MEI123"
    monkeypatch.setattr(sys, "_MEIPASS", str(propia), raising=False)
    monkeypatch.setenv("PATH", f"{propia}\\numpy.libs;C:\\Windows;{propia};{propia}45")
    exe.nueva = _contesta
    relaunch.lanzar(exe.ruta)
    (args, kw), = exe.llamadas
    assert args[0] == exe.ruta and relaunch.turno_de(["x", *args[1:]]).split("-")[0].isdigit()
    assert kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1", "sin esto usaría la carpeta temporal que se va a borrar"
    assert kw["env"]["PATH"] == f"C:\\Windows;{propia}45", "de la carpeta temporal de esta, nada"
    assert kw["cwd"] == str(tmp_path)
    assert kw.get("close_fds", True), "heredar los sockets dejaría el puerto ocupado"


@solo_windows
def test_la_nueva_solo_abre_el_navegador_si_se_le_pide(exe):
    exe.nueva = _contesta
    relaunch.lanzar(exe.ruta)
    relaunch.lanzar(exe.ruta, abrir_panel=True)
    sin, con = (args for args, _ in exe.llamadas)
    assert relaunch.ABRIR_PANEL not in sin and relaunch.ABRIR_PANEL in con


@solo_windows
def test_la_carpeta_de_dll_no_la_hereda_la_nueva_y_esta_la_conserva(exe, monkeypatch, tmp_path):
    """PyInstaller la pone en su carpeta temporal: heredada, esa carpeta no se podría borrar."""
    k, durante = relaunch._kernel32(), []

    def carpeta():
        import ctypes
        n = k.GetDllDirectoryW(0, None)
        texto = ctypes.create_unicode_buffer(n + 1)
        k.GetDllDirectoryW(n + 1, texto)
        return texto.value
    antes = carpeta()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    def nueva(turno):
        durante.append(carpeta())
        return _contesta(turno)
    exe.nueva = nueva
    k.SetDllDirectoryW(str(tmp_path))
    try:
        relaunch.lanzar(exe.ruta)
        assert (durante, carpeta()) == ([""], str(tmp_path))
    finally:
        k.SetDllDirectoryW(antes or None)


@solo_windows
@pytest.mark.parametrize("como, dice", [
    ("windows_no_deja", "no dejó abrir"), ("se_cierra_sola", "código 1"), ("no_contesta", "no contestó")])
def test_si_la_nueva_no_esta_lista_se_dice_y_ya_no_hay_relevo(exe, como, dice):
    turnos = []

    def nueva(turno):
        turnos.append(turno)
        if como == "windows_no_deja":
            raise OSError(740, "La operación solicitada requiere elevación")
        return SimpleNamespace(poll=lambda: 1 if como == "se_cierra_sola" else None)
    exe.nueva = nueva
    with pytest.raises(relaunch.NoSePudoAbrir, match=dice):
        relaunch.lanzar(exe.ruta, espera=0)
    assert relaunch.abrir_aviso(turnos[0]) is None


# -- el lado que se cierra ----------------------------------------------------------------------- #
@pytest.fixture
def pasos(monkeypatch):
    lista = []
    monkeypatch.setattr(relaunch, "lanzar", lambda exe, **k: lista.append("lanzar"))

    def apagar(server, thread, *plazo, **kw):
        lista.append(("apagar", plazo, kw))
        return True
    monkeypatch.setattr(launcher, "shutdown_server", apagar)
    return lista


class _Bandeja:
    """pystray de mentira: run() se queda hasta stop(), y stop() antes de run() no hace nada."""

    def __init__(self, pasos, arrancar=None):
        self.pasos, self.fin, self.en_marcha = pasos, threading.Event(), False
        self.arrancar = arrancar or (lambda: None)

    def run(self):
        self.arrancar()
        self.en_marcha = True
        assert self.fin.wait(20), "el icono no se cerró"

    def stop(self):
        if self.en_marcha:
            self.pasos.append("icono")
            self.fin.set()


def _con_bandeja(monkeypatch, icono):
    falso = types.ModuleType("pystray")
    falso.Menu, falso.MenuItem = (lambda *a: a), (lambda *a, **k: a)
    falso.Icon = lambda *a: icono
    monkeypatch.setitem(sys.modules, "pystray", falso)
    monkeypatch.setattr(launcher, "make_tray_image", lambda: None)


def _servidor():
    return SimpleNamespace(config=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())), should_exit=False)


def test_primero_se_devuelve_la_red_y_luego_se_quita_el_icono(monkeypatch, pasos):
    server = _servidor()
    relevo = server.config.app.state.relevo = launcher.Relevo(server, None, "x.exe")
    # Se pide nada más abrir, cuando la bandeja aún no está en marcha: tampoco se queda colgada.
    icono = _Bandeja(pasos, arrancar=lambda: (relevo.abrir(), relevo.cerrar(), relevo.cerrar()))
    _con_bandeja(monkeypatch, icono)
    launcher.run_tray(SimpleNamespace(), server, None)
    assert [p if isinstance(p, str) else p[0] for p in pasos] == ["lanzar", "apagar", "icono", "apagar"]
    assert pasos[1] == ("apagar", (), {}), "el plazo del apagado no se acorta"


def test_si_el_apagado_falla_el_proceso_termina_igual(monkeypatch, pasos):
    """main() restaura la red al salir (emergency_restore); con el icono puesto no llegaría a salir."""
    server = _servidor()
    relevo = server.config.app.state.relevo = launcher.Relevo(server, None, "x.exe")
    icono = _Bandeja(pasos, arrancar=relevo.cerrar)
    _con_bandeja(monkeypatch, icono)
    veces = []

    def falla(*a, **k):
        veces.append(1)
        if len(veces) == 1:
            raise RuntimeError("no se pudo")
    monkeypatch.setattr(launcher, "shutdown_server", falla)
    launcher.run_tray(SimpleNamespace(), server, None)
    assert pasos == ["icono"] and len(veces) == 2


def test_se_insiste_en_quitar_el_icono_hasta_que_la_bandeja_arranca(monkeypatch, pasos):
    """pystray ignora stop() si todavía no está en marcha: con un solo intento, el proceso no terminaría."""
    server = _servidor()
    relevo = server.config.app.state.relevo = launcher.Relevo(server, None, "x.exe")
    ignorados = threading.Semaphore(0)

    class Tardona(_Bandeja):
        def stop(self):
            if not self.en_marcha:
                ignorados.release()
            super().stop()

    def tarda():
        relevo.cerrar()
        assert all(ignorados.acquire(timeout=20) for _ in range(2)), "solo lo intentó una vez"
    _con_bandeja(monkeypatch, Tardona(pasos, arrancar=tarda))
    launcher.run_tray(SimpleNamespace(), server, None)
    assert "icono" in pasos


def test_dos_pulsaciones_abren_una_sola_y_un_fallo_se_puede_repetir(monkeypatch):
    intentos = []

    def lanzar(exe, **k):
        intentos.append(exe)
        if len(intentos) == 1:
            raise relaunch.NoSePudoAbrir("no")
    monkeypatch.setattr(relaunch, "lanzar", lanzar)
    relevo = launcher.Relevo(None, None, "x.exe")
    with pytest.raises(relaunch.NoSePudoAbrir):
        relevo.abrir()
    relevo.abrir()
    relevo.abrir()
    assert intentos == ["x.exe", "x.exe"]


# -- el lado que se abre --------------------------------------------------------------------------- #
@pytest.fixture
def arranque(monkeypatch, tmp_path):
    """main() con todo lo de fuera cambiado por dobles que apuntan el orden."""
    ini = tmp_path / "config.ini"
    ini.write_text("[server]\nport = 18765\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ini)
    monkeypatch.setenv("LANMGR_DB_PATH", str(tmp_path / "datos.db"))
    monkeypatch.setenv("LANMGR_LOG_DIR", str(tmp_path / "logs"))
    a = SimpleNamespace(orden=[], server=_servidor(), ini=ini, turno=True, otra=False)

    def apunta(nombre, valor=None):
        def doble(*args, **k):
            a.orden.append(nombre)
            return valor() if callable(valor) else valor
        return doble
    for nombre, valor in (("ensure_std_streams", None), ("setup_launcher_logging", None), ("ensure_npcap", None),
                          ("emergency_restore", None), ("loopback_port_in_use", False), ("wait_until_ready", True),
                          ("run_tray", None), ("message_box", launcher.IDOK),
                          ("existing_instance", lambda: a.otra), ("start_server", lambda: (a.server, None))):
        monkeypatch.setattr(launcher, nombre, apunta(nombre, valor))
    monkeypatch.setattr(launcher, "install_console_close_handler", lambda f: None)
    monkeypatch.setattr(launcher.webbrowser, "open", apunta("navegador"))
    monkeypatch.setattr(relaunch, "esperar_turno", lambda turno: a.orden.append(f"turno {turno}") or a.turno)
    monkeypatch.setattr(startup, "ejecutable", lambda: r"C:\App\AdministradorLAN.exe")

    def con(*args):
        monkeypatch.setattr(launcher.sys, "argv", ["AdministradorLAN.exe", *args])
        return launcher.main()
    a.main = con
    return a


def test_la_nueva_espera_su_turno_antes_de_mirar_nada_y_no_abre_otra_pestana(arranque):
    assert arranque.main("--relevo=77-abc") == 0
    o = arranque.orden
    assert o.index("turno 77-abc") < o.index("loopback_port_in_use") < o.index("existing_instance") \
        < o.index("start_server") < o.index("run_tray")
    assert "navegador" not in o


def test_si_cambio_la_direccion_la_nueva_si_abre_el_navegador(arranque):
    """La pestaña vieja mira otra dirección y no puede saber que ya volvió."""
    assert arranque.main("--relevo=77-abc", relaunch.ABRIR_PANEL) == 0
    o = arranque.orden
    assert o.index("turno 77-abc") < o.index("wait_until_ready") < o.index("navegador")


def test_un_arranque_normal_sigue_abriendo_el_navegador(arranque):
    assert arranque.main() == 0
    assert "navegador" in arranque.orden and not any(p.startswith("turno") for p in arranque.orden)
    relevo = arranque.server.config.app.state.relevo
    assert isinstance(relevo, launcher.Relevo) and relevo._exe == r"C:\App\AdministradorLAN.exe"


def test_sin_exe_no_se_ofrece_cerrar_y_abrir(arranque, monkeypatch):
    monkeypatch.setattr(startup, "ejecutable", lambda: None)
    assert arranque.main() == 0
    assert not hasattr(arranque.server.config.app.state, "relevo")


def test_si_la_otra_ya_no_espera_la_nueva_se_va_sin_molestar(arranque):
    arranque.turno = False
    assert arranque.main("--relevo=77-abc") == 1
    assert "start_server" not in arranque.orden and "message_box" not in arranque.orden


def test_con_la_configuracion_rota_la_nueva_no_toma_el_relevo(arranque):
    """Si avisara de que está lista, la otra se cerraría y esta no podría abrirse."""
    arranque.ini.write_text("[server]\nport = muchos\n", encoding="utf-8")
    assert arranque.main("--relevo=77-abc") == 1
    assert not any(p.startswith("turno") for p in arranque.orden) and "message_box" not in arranque.orden


def test_si_la_anterior_no_llego_a_cerrarse_no_hay_dos(arranque):
    arranque.otra = True
    assert arranque.main("--relevo=77-abc") == 0
    assert "start_server" not in arranque.orden and "navegador" not in arranque.orden


# -- POST /api/restart -------------------------------------------------------------------------------- #
class _Relevo:
    def __init__(self, falla=None):
        self.pasos, self.falla, self.abrir_panel = [], falla, None

    def abrir(self, abrir_panel=False):
        self.pasos.append("abrir")
        self.abrir_panel = abrir_panel
        if self.falla:
            raise relaunch.NoSePudoAbrir(self.falla)

    def cerrar(self):
        self.pasos.append("cerrar")


@pytest.fixture
def ini(tmp_path, monkeypatch):
    ruta = tmp_path / "config.ini"
    ruta.write_text("[server]\nport = 18765\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", ruta)
    return ruta


def _desde(app, ip="127.0.0.1", base="http://127.0.0.1:18765"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 5000)), base_url=base)


async def test_sin_lanzador_se_dice_que_se_haga_a_mano(app, ini):
    async with _desde(app) as pc:
        r = await pc.post("/api/restart")
        assert r.status_code == 409 and "Cierra y abre la aplicación a mano" in r.json()["detail"]
        assert (await pc.get("/api/status")).json()["can_restart"] is False


async def test_desde_el_movil_no_se_puede(app, ini):
    app.state.relevo = _Relevo()
    async with _desde(app, "192.168.1.50", "http://192.168.1.10:18765") as movil:
        assert (await movil.post("/api/restart")).status_code == 403
        s = (await movil.get("/api/status")).json()
        assert (s["can_restart"], s["from_this_pc"]) == (False, False)
    assert app.state.relevo.pasos == []


async def test_contesta_primero_y_despues_se_cierra(app, ini, monkeypatch):
    import api.routers.settings as rutas
    enviado, auditado = [], []
    monkeypatch.setattr(rutas, "audit", lambda que, **k: auditado.append(que))
    relevo = app.state.relevo = _Relevo()
    relevo.cerrar = lambda: relevo.pasos.append(("cerrar", [m["type"] for m in enviado],
                                                 enviado[-1].get("more_body", False)))

    async def recibir():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def enviar(mensaje):
        enviado.append(mensaje)
    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
               "scheme": "http", "path": "/api/restart", "raw_path": b"/api/restart", "query_string": b"",
               "root_path": "", "headers": [(b"host", b"localhost:18765")], "client": ("127.0.0.1", 5000),
               "server": ("127.0.0.1", 18765), "state": {}}, recibir, enviar)
    assert enviado[0]["status"] == 200
    assert relevo.pasos[0] == "abrir" and auditado == ["app_restart"]
    _, tipos, falta = relevo.pasos[1]
    assert "http.response.body" in tipos and falta is False, "se cerraba antes de contestar"


async def test_dice_donde_volvera_y_como_saber_que_volvio(app, ini, monkeypatch):
    from api import settings_spec
    monkeypatch.setattr(settings_spec, "comprobar_puerto_libre", lambda host, puerto: None)
    app.state.config.port = 18765
    app.state.relevo = _Relevo()
    async with _desde(app) as pc:
        s = (await pc.get("/api/status")).json()
        assert s["can_restart"] is True and s["from_this_pc"] is True and s["started_at"].endswith("+00:00")
        assert (await pc.post("/api/restart")).json() == {
            "restarting": True, "run_id": s["run_id"], "url": "http://127.0.0.1:18765/", "same_address": True,
            "opens_tab": False, "wait_seconds": 180}
        assert app.state.relevo.abrir_panel is False
        Config.save_values({("server", "port"): "18900"})
        r = (await pc.post("/api/restart")).json()
        assert (r["url"], r["same_address"], r["opens_tab"]) == ("http://127.0.0.1:18900/", False, True)
        assert app.state.relevo.abrir_panel is True, "desde la pestaña vieja no se puede saber si ya volvió"


async def test_no_se_cierra_si_esta_pc_ya_no_tiene_la_direccion_guardada(app, ini):
    """Escrita a mano en config.ini, o la de una red que cambió: la nueva no podría ni escuchar."""
    app.state.config.port = 18765
    app.state.relevo = _Relevo()
    Config.save_values({("server", "host"): "203.0.113.7", ("server", "auth_required"): "true"})
    async with _desde(app) as pc:
        r = await pc.post("/api/restart")
    assert (r.status_code, r.json()["field"]) == (409, "host") and "203.0.113.7" in r.json()["detail"]
    assert app.state.relevo.pasos == []


async def test_en_esta_pc_pero_por_la_direccion_de_red_se_dice_por_donde_entrar(app, ini):
    """Es la dirección que enseña «Ver desde el móvil»: abierta aquí mismo tampoco deja cambiar esto."""
    app.state.config.port = 18765
    app.state.relevo = _Relevo()
    async with _desde(app, "192.168.1.10", "http://192.168.1.10:18765") as pc:
        s = (await pc.get("/api/status")).json()
        assert (s["from_this_pc"], s["can_restart"], s["local_url"]) == (False, False, "http://localhost:18765")
        d = (await pc.post("/api/restart")).json()["detail"]
        assert "http://localhost:18765" in d and (await pc.get("/api/settings")).json()["local_only_reason"] == d
    async with _desde(app, "192.168.1.50", "http://192.168.1.10:18765") as movil:
        assert (await movil.get("/api/status")).json()["local_url"] is None
    async with _desde(app) as pc:
        assert (await pc.get("/api/status")).json()["local_url"] is None


async def test_cada_arranque_tiene_su_identificador(app, tmp_path):
    from dataclasses import replace

    from api.app import create_app
    otra = create_app(replace(app.state.config, db_path=str(tmp_path / "otra.db")))
    assert app.state.run_id != otra.state.run_id
    otra.state.db.close()


async def test_si_la_nueva_no_se_puede_abrir_esta_no_se_cierra(app, ini):
    app.state.relevo = _Relevo("Windows no dejó abrir x.exe")
    async with _desde(app) as pc:
        r = await pc.post("/api/restart")
    assert r.status_code == 500 and "sigue abierta" in r.json()["detail"]
    assert r.json()["technical"] == "Windows no dejó abrir x.exe" and "x.exe" not in r.json()["detail"]
    assert app.state.relevo.pasos == ["abrir"]


async def test_no_se_cierra_si_con_lo_guardado_no_podria_volver(app, ini, monkeypatch):
    from api import settings_spec

    def ocupado(self, *a):
        raise OSError("en uso")
    app.state.config.port = 18765
    app.state.relevo = _Relevo()
    async with _desde(app) as pc:
        Config.save_values({("server", "port"): "18900"})
        monkeypatch.setattr(settings_spec.socket.socket, "bind", ocupado)
        r = await pc.post("/api/restart")
        assert (r.status_code, r.json()["field"]) == (409, "port") and "18900" in r.json()["detail"]
        ini.write_text("[server]\nport = muchos\n", encoding="utf-8")
        assert (await pc.post("/api/restart")).status_code == 409
    assert app.state.relevo.pasos == []


async def test_el_puerto_que_ya_tiene_esta_misma_no_cuenta_como_ocupado(app, ini):
    """En marcha lo tiene ella: si se comprobara, «Cerrar y abrir ahora» no funcionaría nunca."""
    import socket
    app.state.relevo = _Relevo()
    with socket.socket() as mio:
        mio.bind(("127.0.0.1", 0))
        mio.listen()
        app.state.config.port = puerto = mio.getsockname()[1]
        Config.save_values({("server", "port"): str(puerto)})
        async with _desde(app) as pc:
            assert (await pc.post("/api/restart")).status_code == 200
    assert app.state.relevo.pasos == ["abrir", "cerrar"]
