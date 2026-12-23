# Guía para IAs — Administrador de Conexiones LAN

**Qué es:** la app que descubre, identifica y vigila los equipos de la red local del dueño
(Steven), con bloqueo por ARP, reglas/horarios, salud y un panel web. Windows 11, Python 3.13,
FastAPI + SQLite, panel JS puro, empaquetada como `.exe` con PyInstaller.
**Cuándo leer esto:** antes de tocar el proyecto. **Estado:** vivo; se actualiza al trabajar.
**Fuente de verdad:** el código; el porqué de cada cambio está en `docs/CHANGELOG_Auditoria_Integral.md`
por entregas (no hay `CAMBIOS.md`).

**Dónde se paró y qué falta:** `docs/PENDIENTES.md`. Leerlo antes de empezar.

## Operar (comandos exactos)

| Para | Comando |
|---|---|
| Python del proyecto | `.venv\Scripts\python.exe` (crear el entorno: doble clic en `setup.bat`) |
| Pruebas (todo, 70 s) | `.venv\Scripts\python.exe tools\pruebas.py`: reparte la suite en 8 procesos sobre una foto del árbol, así que se puede seguir editando. `--solo palabra…` corre los archivos de pruebas que la nombran (sin barra inicial: Git Bash la convierte en ruta); `--zona UTC0`, con otra hora. En un solo proceso: `-m pytest -q -p no:cacheprovider` |
| Romper a propósito | `.venv\Scripts\python.exe tools\mutar.py lista.py`: cada rotura en su copia; la que sobrevive pide una prueba. Antes corre las mismas pruebas sin romper nada. Con más de seis roturas, en segundo plano |
| Contar pruebas | `.venv\Scripts\python.exe -m pytest --co -q -p no:cacheprovider` |
| Compilar el `.exe` | `build.bat` (tras `setup.bat`); genera `dist\AdministradorLAN.exe` (entrega) y `…-test.exe` (sin elevación) y PRUEBA el de test con `--selftest`. Resultado en `logs\build.log`. Desde PowerShell, con ruta completa: `& "<raíz>\build.bat"` (`cmd /c build.bat` arranca en otra carpeta y no lo encuentra) |
| Comprobar qué lleva el `.exe` | `.venv\Scripts\python.exe tools\verify_bundle.py dist\AdministradorLAN.exe agent.identity_explain …`: el panel byte a byte igual al repo y los módulos pedidos en el PYZ; sale con 0 si cuadra |
| Ver una pantalla sin tocar la red | `.venv\Scripts\python.exe tools\ver_panel.py --db <copia.db> --ver "#internet" --internet proveedor --salida <carpeta>`: enciende el panel real sobre una copia, lo captura y mide en 375, 768, 1280 y 2560 px, claro y oscuro, y lo apaga. `--respuestas` enseña un estado que la copia no tiene; `--recorte` amplía un trozo |
| Tenerlo encendido para probarlo | `tools\servir_muestra.py --db <copia.db> --puerto 8791`; provoca cortes con `POST /muestra/internet/<estado>` (lista en su cabecera). No acepta la base en uso |
| Probar «Cerrar y abrir ahora» con el `.exe` | `.venv\Scripts\python.exe tools\probar_cerrar_y_abrir.py --db <copia.db>`: dos vueltas seguidas sobre una copia, sin red ni navegador; sale con 0. Usa `dist\AdministradorLAN-test.exe`: con permisos de administrador no se puede probar sin el dueño delante |
| Arrancar en local | `run_server.bat` (o `.venv\Scripts\python.exe main.py --host 127.0.0.1 --port 8777`) |

**El `.exe` va al día:** cada cambio que llegue al usuario se recompila con `build.bat` y se
comprueba que el acceso directo de la raíz apunta a `dist\AdministradorLAN.exe`.

## Reglas que no se rompen (con su porqué)

- **La base real `dist\data\lanmanager.db` NO se abre para escribir ni se toca en pruebas.** Para
  medir sobre datos reales se trabaja sobre una COPIA de archivo en modo solo lectura
  (`sqlite3.connect("file:...?mode=ro", uri=True)`), copiando también `-wal` y `-shm`. Se comprueba
  el hash SHA-256 de la real antes y después.
- **Nada de red real en pruebas ni en agentes:** sin escaneos, ARP, bloqueos, ping ni
  notificaciones. Las pruebas construyen los paquetes con scapy en memoria. La red es la de casa y
  puede tener bloqueos activos.
- **No se reproducen técnicas de ARP spoofing/bloqueo**: sobre `agent/arp_cutter.py` solo se
  reportan hechos y errores, no se explica el mecanismo.
- **Secretos jamás al repo ni a un log.** No se leen ni imprimen `auth_password_hash`,
  `auth_secret`, tokens ni la clave del router. La clave de la API de Anthropic va en el
  Administrador de credenciales de Windows (ver `Aplicaciones propias\Claves API\AGENTS.md`).
- **`git add` por ruta** (nunca `git add -A`); un commit por frente, mensaje en español con el
  porqué y la línea `Co-Authored-By`. No tocar lo que el dueño no pidió.
- **La lista de redes puede tener 15 s (`current_networks`):** vale para pintar. Para decidir a quién se llama se pide
  con `max_age` (0 = ahora), y la tabla de Windows se lee POR ADAPTADOR (`ports.leer_arp(ip_local)`,
  `arp_defense.read_arp_tables`): con cable y VPN puede haber dos `192.168.1.1` distintos.
- **De quién es una IP lo decide `ports.de_quien_es`,** y puede contestar «no se sabe» (None). No ordenar por
  `last_seen` a mano: dos equipos vistos en el mismo barrido empatan.
- **Lo que vio la identificación se apunta ANTES que lo nuevo** (`PortReviewService._identificado`), y todo se guarda con
  la hora en que se EMPEZÓ a mirar: si no, un puerto recién cerrado sigue en rojo y luego avisa de que «se abrió».
- **La revisión de puertos es defensiva y solo de la red propia:** abre y cierra la conexión y lee el saludo que
  llega solo. No se le añade probar contraseñas, enviar datos a un servicio ni mirar direcciones de fuera.
- **Toda interfaz pasa por `/design`** (la lanza el dueño, no la IA). El material y la orden exacta
  para pegar quedan en un `docs/ENCARGO_DISENO_*.md`. El lienzo de la portada y las pantallas nuevas está **aprobado
  desde el 22-dic-2026: dirección A, «El hilo», con el movimiento de la muestra**. Lo que no está dibujado se hace con
  las piezas del lienzo y se le enseña.

## Mapa del código

- `agent/` — motor. `discovery.py` (barrido ARP + Npcap + tabla de Windows + SendARP; la tabla de vecinos se lee siempre con
  `leer_vecinos`, nunca con el texto de `netsh`, que cambia con el idioma),
  `scanner_service.py` (ciclo de escaneo, presencia por día, avisos), `arp_cutter.py` /
  `arp_defense.py` (bloqueo y defensa), `identity_service.py` (identificación rica: mDNS, SSDP,
  ONVIF, NetBIOS, SNMP, HTTP; lo que depende de la marca, en `_sondear`), `dahua_discovery.py` (una pregunta fija de solo lectura: por ese
  mismo puerto también se cambia la configuración, así que la sonda no se toca), `identity_rules`→`device_type.py` (tipo por fabricante/hostname),
  `identity_explain.py` (explicar en lenguaje llano), `identity_links.py` (mismo equipo),
  `passive_listener.py` (escucha pasiva de DHCP, apagada por defecto), `oui.py` (fabricante por MAC,
  prefijo 36→28→24 bits; ver «Lista de fabricantes»), `routed_presence.py`, `virtual_networks.py`, `router_integration.py`.
  Desde el 22-dic-2026: `internet_monitor.py` + `connectivity_service.py` (vigilancia por capas, cortes,
  velocidad en `speedtest.py`), `wifi_info.py` (wlanapi), `watch_guard.py` (vigilados por estado),
  `household.py` (quién está en casa y resumen del día), `security_review.py`, `port_review.py`,
  `router_upnp.py` + `router_service.py` (solo lectura), `topology.py` (qué routers hay y qué parte de la casa no sale en la
  lista; no pregunta nada nuevo salvo la dirección de salida), `evidence_memory.py` (cuánto vale un dato con el tiempo), `device_diagnosis.py`, `device_events.py`, `startup.py`,
  `relaunch.py` («Cerrar y abrir ahora»), `en_palabras.py` (la hora dicha con palabras, para todos) y `nombres.py` (cómo se llama a un
  equipo, en la lista y en los avisos: `visible_name`, o `nombre_de(db, fila)` si no se tiene el perfil).
- `api/` — FastAPI. `app.py` (arranque, lifespan), `routers/` (devices, network, overview, rules,
  tools, alerts, auth, home, internet, wifi, ports, settings), `models.py`, `config.py`, `auth.py`,
  `preferences.py` (lo que se cambia al momento) y `settings_spec.py` (lo de `config.ini`).
- `db/` — `database.py` (esquema y migraciones versionadas, v9), `schema.sql` (lo de v8 y v9 va tras sus
  marcas `-- v8:` y `-- v9:` y es lo que ejecuta cada migración; una versión ya entregada no se edita: se añade otra), `repositories.py`, `anchors.py` (anclas por MAC), `backup.py`
  (copias y volver a una: se aplica al arrancar, antes de abrir la base).
- `dashboard/` — panel (JS puro, CSP estricta; `app.js`, `index.html`, `styles.css` y una pareja `vistas/<pantalla>.js|css` por pantalla nueva; ver «El panel por dentro»).
- `tests/` — pytest, sin Npcap ni red real.

## El panel por dentro (dónde va cada cosa)

- **Cada pantalla nueva es su archivo en `dashboard/vistas/`**, no más `app.js`. Son guiones clásicos con `defer`: comparten
  ámbito con `app.js` (`state`, `api`, `esc`, `icon`, `paint`…), así que un nombre repetido entre dos vistas rompe el panel.
- **Se conectan por registro** (cabecera «vistas aparte» de `app.js`): `registrarVista(nombre, {sub, pintar, entrar, salir,
  refrescar})`, `acciones["algo"] = (elemento) => …` para un botón `data-hacer="algo"`, y `alLlegar(tipo, fn)` para un
  mensaje del WebSocket. `CUELGA` dice de qué pantalla cuelga cada una; hasta que se registra, no hay enlace que lleve a ella.
- **Nada de `on…=` ni `style=` en el HTML que se pinta:** lo primero lo bloquea la CSP sin avisar; lo segundo hoy lo admite,
  pero el encargo lo prohíbe y una prueba lo vigila. Un ancho que sale de un dato va como `data-v="20"` y la hoja lo lee en
  `var(--v)`. `paint()` no repinta si el HTML no cambió.
- **El hilo:** `conexion.js` traduce el estado del servidor (`vistaInternet`: clave, frase, qué hacer, voz) y es la única
  lectura; portada, cifra e Internet salen de ahí. `dibujo.js` da el SVG (vivo o quieto) y `hilo.js` lo mueve.
- **Movimiento:** solo al llegar un dato o al pulsar, con `pintarVivo` (`data-cifra` gira un número, `data-sitio` desliza una
  fila) y `crecer`. Nada al abrir ni con «reducir movimiento», y lo que pasó con la pantalla cerrada no se anima al volver.
- **Un solo botón azul por pantalla.** Lo que cambia sin que se pulse se dice con `decir()` (lector de pantalla).
- **`tests/panel.py`** da `APP_JS`, `CSS` e `INDEX` con las vistas incluidas: una prueba que lee solo `app.js` deja de
  vigilar lo que se muda a una vista.

## Identificación de equipos (dónde mirar)

- El tipo/nombre que ve el usuario sale del PERFIL (`device_profiles.detected_type`, no de
  `devices.device_type`): la UI ya prefiere el perfil (`dashboard/app.js` `effectiveType`).
- La señal rica corre en una ronda aparte cada 15 min (`IdentityService.refresh`), no en el ciclo
  de 30 s. «Esta PC» y el router se resuelven sin red (`reclassify_profile`).
- Mejoras nuevas y su porqué: §6.terdecies del CHANGELOG. Las 17 mejoras del plan están hechas.
- **Panel de identidad** (lienzo aprobado el 2026-10-20, §6.quaterdecies; encargo en
  `docs/ENCARGO_DISENO_identificacion.md`): pestaña Identidad `renderDrawerIdentidad`, «parece el
  mismo equipo» y adoptar etiqueta `relatedBox`/`adoptarEtiqueta` (umbral `ADOPT_MIN` = 85, el mismo
  que `ADOPT_MIN_CONFIDENCE` del servidor), confianza `renderDrawerTrust`/`setTrust`, editor
  `openEdit`/`saveEdit`, filas de alertas `filaEquipoNuevo`. Las frases y la fuente en llano las
  manda el servidor (`identity_explain.py`): el panel no las inventa. Pruebas:
  `tests/test_panel_identidad.py` (arnés de Node con el `app.js` real).

## Puertos abiertos (dónde mirar y qué no romper)

- `agent/port_review.py`: tabla única `RIESGOS`/`NOMBRES` (gravedad, qué es, cómo se cierra, dónde es normal),
  sondas, memoria (`device_ports`, `port_reviews`) y servicio. A quién se puede mirar lo decide
  `api/routers/ports.py` (`objetivos`). Panel: `renderDrawerPorts`.
- **`mudo` no es `cerrado`:** si el equipo no contesta a nada no se cierra ni se da por arreglado nada. Romperlo
  haría decir «ya está cerrado» de un equipo apagado.
- **La automática nace apagada y solo cubre lo registrado a mano** (nombre, dueño, confianza o vigilado) en una red
  que alguien revisó a mano (`port_networks`: rango y MAC del router). El repaso de cada 10 min cumple lo mismo, y
  además sigue a los que alguien revisó con el botón (`port_by_hand`). Lo decidió el dueño: mirar a todo el que se
  conecte pesa, y el portátil entra en redes ajenas.
- Un puerto nuevo solo avisa si la última revisión que contestó también lo miró (`answered_at`).
- En Windows un puerto cerrado tarda 2,03 s en saberse si no se quitan los reintentos (`_sin_reintentos`: 0,3 ms).
- **Lo que el router deja entrar desde internet se gradúa en un solo sitio** (`security_review.desde_fuera`), con una
  sola clave para aceptarlo. Puertos y Seguridad la usan las dos: si se separan, aceptar en una no vale en la otra.
- En las pruebas nadie contesta (`tests/conftest.py`, `_sin_llamar_a_puertos`).

## Lo que mandan las pantallas nuevas (22-dic-2026)

- **Las frases las escribe el servidor** y el panel las pinta: `internet_monitor.py`, `household.py`, `security_review.py`,
  `port_review.py` (tabla `FICHAS`), `device_diagnosis.py`, `identity_explain.py`. La hora en palabras sale solo de
  `en_palabras.py`: con dos funciones, dos pantallas dirían la misma hora de dos maneras.
- **«Por revisar» es una sola cuenta:** `security_review.por_revisar` (visto en 7 días, sin confianza marcada, no es esta
  PC). Llega en cada equipo como `needs_review`; no se vuelve a contar en el panel.
- **Un `null` es «no se sabe»,** nunca «no» ni 0, y trae su motivo al lado.
- **Lo que se mide paso a paso llega por WebSocket** (`internet_check`, `speedtest`, `port_review`, `device_diagnose`) con
  la foto entera en cada aviso; la respuesta de la petición es la que manda.
- **«Cerrar y abrir ahora» (`agent/relaunch.py`):** la nueva se lanza ANTES de cerrar la vieja y espera su turno. Si no
  puede abrirse, la vieja no se cierra. Si la dirección cambia, el navegador lo abre la nueva: la CSP no deja que la
  pestaña vieja pregunte a otro puerto.
- **Desde esta PC por su dirección de red** (`http://192.168…`) cuenta como «de fuera»: no se puede cambiar el acceso, y
  `local_url` dice por dónde entrar.

## Varios routers (qué se puede decir y qué no)

- **Se dice en pasado lo que se vio en pasado:** «repartía», con su fecha. Solo el dueño (`topology_roles`) o una red que se mira
  ahora permiten «reparte». Una prueba vigila que una deducción no pase a presente.
- **Dos MAC a 8 o menos son el mismo aparato por sus dos caras** (`topology.distancia`), aunque la identificación lo llame otra cosa.
- **La dirección pública no se guarda:** basta con saber si es pública, privada o del proveedor.
- **La primera de `list_active_subnets` es la red por la que se sale a internet.** «El principal» sale de ahí.
- **El mismo rango no prueba que sean la misma red:** dos routers repiten 192.168.0.x de fábrica. Lo prueba la MAC de su otra cara;
  la dirección que contó el router, solo si la tiene un router o uno de su marca. Si queda en duda, `maybe`: «puede no salir».
- **Una red puesta como ruta no está vista entera:** solo se sigue a los equipos ya conocidos (`partial`). No decir de ella «sale en la
  lista» a secas.
- **`blind` del escáner no es «no se ve nada»:** es «no se pueden confirmar bajas», y basta un silencio del router para ponerlo.
- **Lo que se da por bueno en Seguridad caduca si cambian sus condiciones:** la tabla se lee con `security_review.vigentes`.
- **`presence_unknown` y `maybe_asleep` son para pintar.** Reglas, vigilados, historial y a quién se llama siguen con `online`.

## Lista de fabricantes (`data/oui.csv`)

Sale de las tres listas oficiales de la IEEE (22-dic-2026). Para renovarla (`_local\` no se sube):

```powershell
mkdir _local\ieee
curl.exe -sS -o _local\ieee\mal.csv https://standards-oui.ieee.org/oui/oui.csv
curl.exe -sS -o _local\ieee\mam.csv https://standards-oui.ieee.org/oui28/mam.csv
curl.exe -sS -o _local\ieee\mas.csv https://standards-oui.ieee.org/oui36/oui36.csv
.venv\Scripts\python.exe tools\actualizar_fabricantes.py
```

Sale con 0 y dice cuántos prefijos quedan; si una lista llegó mal, con 1 y sin tocar la que hay. La IEEE contesta
**418** («Request Rejected») a quien se hace pasar por un navegador: curl se identifica como curl y de una en una.

## Análisis automáticos de GitHub

Tras cada `push`, mirarlos y dejarlos en verde. Son dos: las pruebas en Windows con Python 3.11, 3.12 y 3.13
(`.github/workflows/tests.yml`) y el «Quality Gate» de SonarCloud, que pide 0 fallos y 0 vulnerabilidades en lo nuevo.

- **Pruebas:** `gh run list --limit 3` y `gh run view <id> --log-failed`. Mientras quede otra versión en marcha ese registro
  sale vacío: `gh api repos/<dueño>/<repo>/actions/jobs/<id del trabajo>/logs`.
- **Python 3.11 lee menos que el de esta PC:** repetir la misma comilla dentro de las llaves de una f-string aquí funciona y
  allí no deja abrir la aplicación. Lo busca `tests/test_python_311.py`.
- **GitHub va con la hora UTC y sin router:** una prueba que lee la hora de verdad o la red de la PC pasa aquí y falla allí.
  Para verlo en esta PC, desde Git Bash: `TZ=UTC0 .venv/Scripts/python.exe -m pytest -q -p no:cacheprovider`; con
  `TZ=XXX3` (UTC−3) u otro huso de América se prueba otra hora. Con +12 o más fallan las de copias, que fijan las 12:00 UTC.
- **El resumen del día tiene tres relojes** (`people._now`, `digest._now` y el `datetime` de `api/routers/home.py`): una prueba
  que cambie la hora fija los tres.
- **SonarCloud**, sin clave: `https://sonarcloud.io/api/issues/search?componentKeys=StevenCarrilloLoor_Administrador-de-Conexiones-LAN&pullRequest=<n>&types=BUG,VULNERABILITY&ps=200`.
- En `app.js`, una función asíncrona que no se espera lleva `void` delante, y captura sus propios errores.
- Lo que llega en una petición (dirección, archivo, cantidad) no se usa tal cual: se elige de una lista propia o tiene tope.
- `# NOSONAR(S5332) motivo` solo donde la regla no aplica: certificados propios de los aparatos, `http://` de esta PC o
  del router, y el `schema.sql` del programa. Sin dos puntos tras el paréntesis: con ellos no hace nada.
  Va en la línea exacta que señala el aviso (`textRange` en la respuesta de la API), que no siempre es la que se espera.

## Compilar con la aplicación abierta

`build.bat` borra `dist\AdministradorLAN.exe`, y no puede si está en uso. Para publicar sin cerrarla se compila aparte, desde
Git Bash: `ACL_BUILD_TEST=1 .venv/Scripts/python.exe -m PyInstaller --noconfirm AdministradorLAN.spec --distpath <carpeta> --workpath <otra>`
y otra vez sin la variable; después, el autotest de la copia de prueba con `LANMGR_DB_PATH` y `LANMGR_LOG_DIR` en una carpeta
nueva, `tools\verify_bundle.py` y Defender (`MpCmdRun -Scan -ScanType 3 -File`) fuera de la carpeta excluida.

## Números de commit

El 22-dic-2026 cambiaron los números de casi todos los commits y de las etiquetas `v2.1.0` y `v2.1.1`; los archivos de `main`,
las fechas y los mensajes son los mismos, y los documentos ya citan los nuevos. Una copia clonada antes no se mezcla ni se
sube: se clona de nuevo. Las referencias `refs/respaldo/` de esta PC son locales: nunca `git push --all`, `--mirror` ni de esas.

## Trampas ya pisadas

- **Hasta Python 3.12 el reloj de Windows avanza a saltos de 15 ms, y aquí se programa con 3.13.** Dos marcas seguidas
  pueden ser iguales: nada de `<` donde vale `<=`, ni plazos de 0 s, ni la hora guardada al importar la prueba.

- **`current_networks` captura cualquier excepción y devuelve una lista vacía.** Un doble con la firma antigua no da
  error: la prueba pasa sin comprobar nada. Al cambiar una firma, buscar todos sus dobles.

- **El repositorio es público y `revisar_secretos.py` no ve los datos de la casa.** El 22-dic-2026 había 25 MAC, nombres
  de equipos y un número de serie reales en pruebas y bitácora. Los ejemplos se inventan (mismo fabricante, resto
  cualquiera); lo copiado de la base real no se pega en una prueba, un comentario ni un commit. Antes de un `push` se mira lo que
  añade **cada** commit sin publicar, y su mensaje, no solo la versión final.

- **Mutación: el control se corre con las MISMAS pruebas que se van a mutar.** Una prueba que ya fallaba «mató» dos
  mutantes que en realidad seguían vivos.

- **Heredoc de Git Bash se come las barras** (`\n`, rutas de Windows): los parches con escapes van
  en un fichero hecho con la herramienta Write, no incrustados en la línea de órdenes.
- **Pruebas con reloj real son frágiles bajo la suite entera.** El paralelismo se comprueba por
  concurrencia observada, no por `time.monotonic() < X`.
- **El exe debe llevar los módulos nuevos:** tras añadir uno, `tools\verify_bundle.py` comprueba
  que está en el PYZ y que el panel es byte a byte el del repo (antes vivía en un scratchpad y se
  perdió).
- **El navegador corría un `app.js` viejo con el `index.html` nuevo** (caché heurística: los
  estáticos salían sin `Cache-Control`). Ahora el panel sale con `no-cache` y `_panel_html`
  (`api/app.py`) sirve `index.html`/`login.html` pidiendo `app.js?v=<huella del contenido>`; la
  portada ignora `If-None-Match`/`If-Modified-Since` porque su HTML no es el del disco. No quitarlo:
  sin la huella, tras actualizar el exe el usuario ve la versión anterior. Al verificar en el
  navegador, comprobar `document.scripts` (debe llevar `?v=`).
- **Verificar el panel sin tocar la red:** `tools\ver_panel.py` o `servir_muestra.py` (tabla de arriba), siempre sobre una
  copia con sus `-wal` y `-shm`. Arrancar `main.py` sobre la copia no basta: el planificador de reglas y la vigilancia de
  internet salen a la red aunque no se escanee.
