# Changelog — Auditoría integral y perfeccionamiento

**Fecha:** 2026-07-24
**Alcance:** revisión completa del proyecto (agente de red, API, base de datos, dashboard,
empaquetado y suite de pruebas), investigación de buenas prácticas actuales y aplicación de
las correcciones y mejoras derivadas.

**Estado de la entrega:** todo lo listado aquí está **aplicado y verificado**.
Suite de pruebas: **1551 pruebas en verde** (la línea base antes de esta auditoría eran 155).
Verificación funcional ejecutada en la máquina de destino (Windows 11, Python 3.13).

El documento crece por entregas: §1–§6 son la auditoría inicial, y §6.bis, §6.ter, §6.quater,
§6.quinquies, §6.sexies, §6.septies, §6.octies, §6.nonies, §6.decies, §6.undecies, §6.duodecies y §6.terdecies son las entregas posteriores
(capacidades, rediseño de interfaz, redes enrutadas, interfaz rehecha con perfeccionamiento función
por función, presencia por día, verificación integral del sistema con su corrección, afinado con
notas, Excel, importación y copias de seguridad, pruebas profundas de código y de funcionamiento, y
ver la red entera aunque Npcap no oiga, con las redes virtuales de la PC, y su panel, y el
contraste de «fuera de línea» con los hallazgos del uso real, y la corrección de esos hallazgos
con la identificación de equipos rehecha a fondo).

> Los hallazgos de la auditoría anterior (`AUDITORIA_Fase1.md`, B1–B6 y M1–M11) ya estaban
> aplicados y se comprobó que sus correcciones siguen siendo correctas. Este documento cubre
> únicamente lo encontrado y resuelto en esta revisión.

---

## 1. Defectos corregidos

### C1 · Al cerrar la aplicación, un dispositivo bloqueado podía quedarse sin internet · **CRÍTICO**
- **Archivos:** `launcher.py`, `main.py`, `agent/arp_cutter.py`
- **Problema:** el bloqueo de internet funciona envenenando la tabla ARP: mientras la
  aplicación vive, el equipo bloqueado cree que esta PC es el router. La restauración de esas
  entradas ocurre en el `lifespan` de FastAPI, que corre en un **hilo daemon**. Al pulsar
  "Salir" en la bandeja, `main()` retornaba inmediatamente después de `icon.stop()` **sin
  esperar** a que Uvicorn terminara su apagado; el intérprete terminaba y mataba ese hilo a
  mitad. Lo mismo ocurría al cerrar la ventana de consola de `run_server.bat` con la X
  (`CTRL_CLOSE_EVENT`, que no ejecuta `atexit`).
- **Consecuencia real:** el dispositivo bloqueado se quedaba **sin conexión aunque la
  aplicación ya no estuviera corriendo**, hasta que su caché ARP expirara. Exactamente lo que
  el README promete que no pasa.
- **Corrección:** `shutdown_server()` señala el apagado y **espera** al hilo del servidor;
  se registra un manejador de cierre de consola de Windows; `ArpCutController` se apunta en un
  registro global y `restore_all_sessions()` queda enganchada a `atexit` y a un `finally` del
  launcher, como triple red de seguridad.
- **Pruebas:** `tests/test_cierre_seguro.py` (7 pruebas).

### C2 · Horarios nocturnos se liberaban a medianoche · **ALTO**
- **Archivo:** `agent/rule_enforcer.py`
- **Problema:** una regla "sábado de 22:00 a 07:00" comparaba el tramo de madrugada contra el
  día en curso (domingo), que no estaba seleccionado.
- **Consecuencia real:** el bloqueo **se levantaba justo a las 00:00**, cuando más se quiere.
  Además se aplicaba indebidamente en la madrugada del propio sábado.
- **Corrección:** una franja nocturna pertenece al día en que **empieza**: el tramo posterior a
  medianoche se valida contra el día anterior.
- **Pruebas:** `tests/test_horarios_nocturnos.py` (6 pruebas, incluida una de punta a punta
  sobre el reconciliador real).

### C3 · Cualquiera en la red podía apropiarse del panel · **ALTO (seguridad)**
- **Archivos:** `api/routers/auth.py`, `api/app.py`, `dashboard/login.js`
- **Problema:** `POST /api/auth/setup` era público y creaba la cuenta de administrador **sin
  credencial previa**. Con el panel expuesto en la LAN (`run_server_lan.bat`) y todavía sin
  cuenta, el primero en abrir la página se quedaba con el control.
- **Corrección:** el alta solo se acepta desde el propio equipo (loopback). La página de acceso
  lo explica cuando se abre desde otro dispositivo.
- **Extra:** las rutas públicas pasaron de coincidencia por **prefijo** (`/login`, que también
  dejaba pasar `/logincualquiercosa`) a una lista **exacta**.

### C4 · Sin defensa contra fuerza bruta en el inicio de sesión · **ALTO (seguridad)**
- **Archivos:** `api/auth.py` (`LoginThrottle`), `api/routers/auth.py`
- **Problema:** intentos ilimitados desde la LAN contra una contraseña de mínimo 6 caracteres.
- **Corrección:** freno por origen con retroceso exponencial (5 fallos tolerados, luego
  30 s que se duplican hasta 15 min) y cabecera `Retry-After`. Mínimo de contraseña subido a
  8 caracteres, con rechazo de las triviales.

### C5 · Cerrar sesión no invalidaba nada · **MEDIO (seguridad)**
- **Archivo:** `api/auth.py`
- **Problema:** la cookie es un token HMAC autofirmado. `logout` solo la borraba del navegador:
  el token robado seguía siendo válido **7 días**, y cambiar la contraseña no lo invalidaba.
- **Corrección:** las sesiones llevan una generación (`token_version`). Cambiar la contraseña
  la incrementa y **expulsa todas las sesiones abiertas**. Nuevo `POST /api/auth/password`.
  Un token cuyo usuario ya no existe también se rechaza.

### C6 · Contraseñas largas se truncaban en 72 bytes · **MEDIO (seguridad)**
- **Archivo:** `api/auth.py`
- **Problema:** bcrypt ignora lo que excede 72 bytes. Dos contraseñas largas con el mismo
  prefijo abrían la misma cuenta (y las versiones nuevas de bcrypt directamente lanzan error).
  Se alcanza con ~24 caracteres acentuados.
- **Corrección:** las claves de más de 72 bytes se pre-condensan con SHA-256. Compatible con
  los hashes ya guardados.

### C7 · Secretos guardados en claro en la base de datos · **MEDIO (seguridad)**
- **Archivos:** `db/secret_store.py` (nuevo), `db/repositories.py`, `agent/notifier.py`,
  `api/routers/tools.py`, `api/auth.py`
- **Problema:** el token del bot de Telegram y la contraseña SMTP se guardaban legibles en
  `data/lanmanager.db`, que vive junto al ejecutable.
- **Corrección:** cifrado en reposo con **DPAPI de Windows** (`CryptProtectData`), sin
  dependencias nuevas: la clave la custodia el sistema y el dato solo se descifra en esa
  máquina y con esa cuenta. También protege la clave de firma de las cookies. Los valores
  antiguos en texto plano se siguen leyendo, así que actualizar no obliga a reconfigurar nada.

### C8 · La interfaz mostraba "[object Object]" en errores · **MEDIO**
- **Archivo:** `dashboard/app.js`
- **Problema:** varios endpoints devuelven un `detail` estructurado (`{message, enforcement}`).
  El cliente lo interpolaba como texto.
- **Consecuencia real:** justo cuando un bloqueo fallaba —el momento en que el usuario más
  necesita saber por qué— el aviso era ilegible.
- **Corrección:** `detailToText()` maneja cadenas, objetos y listas de errores de validación.

### C9 · Sin ninguna cabecera de seguridad · **MEDIO (seguridad)**
- **Archivo:** `api/app.py`
- **Corrección:** `Content-Security-Policy` estricta (`script-src 'self'`, sin CDN, sin scripts
  en línea), `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
  `Permissions-Policy`, `Cross-Origin-*` y `Cache-Control: no-store` en la API. Es la barrera
  que impide que un dato publicado por un dispositivo (nombre mDNS, título HTTP, alias del
  router) llegue a ejecutarse en el navegador.

### C10 · La promesa de "funciona sin internet" no se cumplía · **BAJO**
- **Archivos:** `dashboard/index.html`, `dashboard/app.js`
- **Problema:** Chart.js se cargaba con un *fallback* a un CDN. El archivo vendorizado ya
  estaba en el repositorio, así que ese camino era código muerto que además filtraba una
  petición externa y bloqueaba una CSP estricta.
- **Corrección:** carga local exclusiva. Si faltara, el panel degrada con su aviso.

### C11 · Un `config.ini` inválido reventaba el arranque · **BAJO**
- **Archivos:** `api/config.py`, `main.py`
- **Corrección:** valores no numéricos dan un error claro y accionable; los fuera de rango se
  acotan (`interval=0` ya no puede saturar la red).

---

## 2. Rendimiento

### R1 · Consultas que recorrían tablas enteras en cada refresco
- **`DeviceMetricRepository.latest_map()`** agrupaba **toda** la tabla `device_metrics` para
  obtener la última medición de cada equipo. Esa tabla crece a razón de una fila por equipo y
  por minuto: con 40 dispositivos son ~57.600 filas/día, ~400.000 por semana, y la consulta
  corría en **cada** `GET /api/devices` (que a su vez se dispara con cada escaneo). Ahora hace
  una búsqueda indexada por dispositivo. Además acepta un `device_id` para el detalle, que
  antes cargaba el mapa completo para leer una sola fila.
- **`ConnectionEventRepository.map_by_device()`** materializaba **todo** el historial de la red
  en memoria en cada refresco. Ahora admite una ventana temporal y arrastra el último evento
  anterior a ella, de modo que la hora de inicio de una sesión abierta hace semanas **sigue
  siendo exacta**. El detalle de un dispositivo conserva su historial completo.
- **Índices nuevos** (migración v4): `connection_events(device_id, timestamp DESC, id DESC)`,
  `device_metrics(timestamp)` y `alerts(acknowledged, timestamp DESC)`.

### R2 · Configuración de SQLite
- `journal_mode = WAL` se reaplicaba **en cada conexión** (una por operación de repositorio),
  pidiendo un bloqueo exclusivo breve que competía con el escaneo de fondo. Ahora se fija una
  sola vez al inicializar.
- Añadidos `synchronous = NORMAL` (evita un `fsync` por commit; estaba en FULL),
  `busy_timeout`, `cache_size` y `temp_store`, y `journal_size_limit` para que el archivo
  `-wal` no crezca sin techo.

### R3 · Retención
- La purga pasa de cada 24 h a cada **6 h**, y `VACUUM` —que bloquea la base entera— solo se
  ejecuta cuando hay espacio real que recuperar (`maybe_vacuum`).
- Retención de métricas y frecuencia de medición ahora configurables
  (`metrics_retention_days`, `health_interval`).
- Las alertas **sin leer** tenían crecimiento ilimitado (se conservaban sin importar su edad).
  Ahora hay un techo que conserva las más recientes.

### R4 · Ráfagas de peticiones desde el navegador
- Cada mensaje del WebSocket disparaba 4 recargas completas de la API. Ahora se agrupan.
- La búsqueda redibujaba la lista entera en **cada pulsación de tecla**; ahora tiene retardo.

---

## 3. Interfaz y accesibilidad

Aplicando buenas prácticas de paneles de monitoreo y **WCAG 2.2 AA**:

- **Tema claro y oscuro**, siguiendo la preferencia del sistema y con selector manual que se
  recuerda. Los colores pasaron a variables agrupadas por significado. Contraste verificado en
  el navegador: texto principal **17,5:1**, texto atenuado **5,4:1**, distintivos **7,2–8,1:1**,
  botón primario **6,6:1** — todos por encima del 4,5:1 exigido.
- **El estado ya no depende solo del color** (WCAG 1.4.1): "● En línea" / "○ Fuera de línea"
  con símbolo y palabra, para daltonismo y lectores de pantalla.
- **Diálogos accesibles**: `role="dialog"`, `aria-modal`, foco al abrir, **foco atrapado**
  mientras están abiertos y **foco devuelto** al cerrar.
- **Foco siempre visible** con contraste propio (antes varios controles lo suprimían).
- **Nombres accesibles** en los botones de icono (`aria-label` con el nombre del dispositivo).
- **Avisos anunciados** (`role="status"`, `aria-live`), agrupables y descartables; los errores
  permanecen más tiempo en pantalla.
- **Respeto por `prefers-reduced-motion`**.
- **Aviso persistente cuando el servidor no responde**: antes la interfaz seguía mostrando
  datos viejos como si estuvieran vigentes.
- **Atajos de teclado**: `/` o `f` buscar, `r` escanear, `t` cambiar tema, `1`–`4` cambiar vista.
- El redibujado periódico ya no interrumpe al usuario (no se ejecuta si hay un diálogo abierto,
  un campo enfocado o texto seleccionado).
- `transition:.15s` equivalía a `transition: all` y animaba también propiedades de layout;
  ahora se limita a los colores.

### WebSocket
- Reconexión con **retroceso exponencial y *jitter*** (antes: cada 4 s fijos, lo que con el
  servidor caído son 15 intentos por minuto **por pestaña**, todos sincronizados).
- **Latido ping/pong** con vigía: si la conexión muere en silencio (Wi-Fi que se va,
  suspensión), se detecta en ~70 s y se reconecta. Antes el panel podía quedarse congelado
  mostrando "en vivo" sobre datos detenidos.

---

## 4. Ruido y honestidad de los datos

- Los móviles modernos **rotan su MAC** por privacidad: cada rotación se registraba como
  "dispositivo nuevo" con severidad de aviso **y notificación push**, sepultando las alertas de
  verdad. Ahora se registran igual (es información real) pero con severidad informativa,
  sin notificación y con un texto que explica qué son.

---

## 5. Limpieza

- Retirada la dependencia **`python-nmap`**: no se importaba en ninguna parte y exigía tener el
  binario `nmap` instalado.
- El script de acceso salió de `login.html` a `dashboard/login.js` (requisito de la CSP).

---

## 6. Pruebas nuevas (+57)

| Archivo | Cubre |
|---|---|
| `tests/test_cierre_seguro.py` | restauración ARP al salir, espera del apagado, idempotencia |
| `tests/test_horarios_nocturnos.py` | franjas que cruzan medianoche, límites, días inválidos |
| `tests/test_seguridad_sesion.py` | revocación de sesiones, contraseñas largas y débiles, freno de fuerza bruta, alta solo local, secretos cifrados, cabeceras |
| `tests/test_datos_retencion.py` | migración desde una base v3, ventana con evento de arrastre, `latest_map`, techo de alertas, validación de configuración |

---

## 6.bis Segunda entrega: capacidades nuevas

La primera entrega corrigió defectos y endureció la aplicación. Esta segunda añade las
**mejoras** que salen de estudiar cómo resuelven esto las herramientas mejor valoradas del
dominio (Fing Desktop, Advanced IP Scanner, Angry IP Scanner, GlassWire, UniFi, Uptime Kuma,
Netdata, páginas de estado).

### Vista de tabla, selección múltiple y acciones en lote
El inventario solo se podía ver como tarjetas en rejilla. Comparar 30 equipos así obliga a
barrer la pantalla en zigzag; con columnas alineadas la mirada baja recta. Es lo que hacen
todos los escáneres de red de escritorio, y además habilita algo imposible en una rejilla:
**seleccionar varios**.

- Conmutador **Tarjetas / Tabla**, recordado entre sesiones.
- Tabla densa con **cabecera fija**, columnas **ordenables** (indicador de flecha y `aria-sort`,
  accionable con teclado) y orden estable por IP como desempate.
- **Densidad configurable** (cómoda / compacta).
- **Selección múltiple** con casilla por fila, "seleccionar todo lo visible" y
  **Mayús+clic para rangos** (marcar 20 equipos deja de ser 20 clics).
- **Barra de acciones en lote**: bloquear, desbloquear, vigilar, dejar de vigilar, asignar grupo.
- **Copiar IP o MAC** al portapapeles con un clic.

### Endpoint de lote (`POST /api/devices/bulk`)
Repetir la llamada individual N veces funcionaría, pero **cada bloqueo dispara una
reconciliación completa de todas las reglas**: con 20 equipos serían 20 barridos. El endpoint
prepara todos los cambios y reconcilia **una sola vez**. Nunca falla en bloque: devuelve qué
dispositivos salieron bien, cuáles no y **el motivo de cada fallo**. Si la regla se guarda pero
el bloqueo no llega a aplicarse (sin privilegios de administrador), **no se cuenta como éxito**.

### Datos que ya se guardaban y no se veían
La aplicación llevaba tiempo midiendo latencia y disponibilidad de cada equipo **cada 60
segundos, con días de historial**, y solo enseñaba el último número suelto.

- **Gráfica de evolución de la latencia** en el detalle del dispositivo
  (`GET /api/devices/{id}/metrics`), con agregación en tramos para no mandar miles de puntos.
- **Los huecos son huecos**: un tramo sin muestras viaja como `null` y la línea se corta.
  Rellenarlo con ceros dibujaría que un equipo apagado tenía 0 ms de latencia.
- **p50 y p95 en lugar de la media.** Con 90 muestras de 10 ms y 10 picos de 400 ms, la media
  (49 ms) no describe ni el uso normal ni los picos; "habitual 10 ms, en lo peor 400 ms" sí.
- **Barra de presencia de 24 h** (`GET /api/devices/{id}/timeline`), que distingue tres estados:
  en línea, ausente y **sin datos** — porque "no estaba" y "no lo sabemos" no son lo mismo.
  Las sesiones estimadas se dibujan rayadas para no presentarlas como medición firme.

### Productividad
- **Paleta de comandos (`Ctrl`+`K`)**: busca dispositivos por nombre, IP, MAC o fabricante y
  lanza cualquier acción global. Con navegación por flechas y semántica `combobox`/`listbox`.
- **Estado de la vista en la URL**: filtros, búsqueda, orden y vista viajan en la dirección, así
  que recargar no pierde nada y el enlace se puede compartir.
- **Diálogo de ayuda de atajos** (`?`) y contador de resultados anunciado.

### Correcciones encontradas en esta fase
- **`resolve_hostname()` corrompía el estado global del proceso.** Llamaba a
  `socket.setdefaulttimeout()`, que es **global a todo el proceso**, desde hasta 32 hilos
  simultáneos: unos pisaban el valor de otros, el `finally` podía restaurar un valor ajeno y
  el ajuste **se filtraba a los sockets de mDNS, SSDP, SNMP y las huellas HTTP**, cambiándoles
  su espera sin que nadie lo pidiera. Encima era inútil: `gethostbyaddr()` delega en el
  resolvedor del sistema, que no consulta ese valor. Ahora no se toca nada global y el límite
  se aplica donde sí se puede: como **plazo del conjunto** en `discover()`.
- **Los atajos de una sola tecla incumplían WCAG 2.1.4 (nivel A).** Se añadió el interruptor
  para desactivarlos, obligatorio para quien usa dictado por voz o un teclado adaptado.
  `Ctrl`+`K` lleva modificador y queda exento.
- **`audit()` recibía `action` dos veces** en el endpoint de lote y devolvía 500. Detectado al
  ejercitarlo en el navegador, no por los tests: hay test de regresión.

### Rendimiento del motor de red
- **Sondeo de puertos concurrente**: eran 20 puertos **en serie** con 0,16 s cada uno, más de
  3 segundos por equipo que no respondiera. Ahora salen en paralelo con concurrencia acotada a
  8 (abrir decenas de conexiones contra un IoT modesto provoca descartes y falsos "cerrado") y
  con más margen de espera por puerto, que es lo que de verdad reduce los falsos negativos.
- **Barrido de subredes en paralelo**: en serie, un equipo con Ethernet y Wi-Fi activos sumaba
  el timeout completo de cada interfaz en cada ciclo.

---

## 6.ter Tercera entrega: rediseño de la interfaz

Partida de un problema concreto del usuario con **44 dispositivos reales**: la interfaz era
*"funcional pero muy caótica, poco profesional, difícil de entender, con funcionalidades
regadas por todos lados"*.

### La causa raíz
No era falta de funciones: era **falta de sistema**. Los tokens de diseño existían en `:root`
pero casi nadie los usaba. Medido sobre el CSS: **56 tamaños de fuente literales con 22 valores
distintos** (`.6rem`…`1.12rem`), **35 radios con 12 valores**, **29 pesos con 4 valores** y
espaciados fuera de toda rejilla. Ese desorden de 1–3 px repetido cien veces es lo que el ojo
lee como caos sin poder nombrarlo.

**Después de la purga, medido en el navegador sobre la página real: 4 tamaños de fuente y
2 radios en pantalla.**

### El título del dispositivo (el defecto más visible)
El nombre se componía en el backend como `"192.168.100.30 · HUAWEI TECHNOLOGIES CO.,LTD"` y la
tarjeta lo recortaba a `"192.168.100.30..."`: el título repetía el único dato que ya estaba en
su propia línea y no identificaba nada.

| Antes | Ahora |
|---|---|
| `192.168.100.30 · HUAWEI TECHNOLOGIES CO.,LTD` | `Huawei · Router · .30` |
| `192.168.100.84 · Hangzhou Hikvision Digital Techno…` | `Hikvision · Camara IP · .84` |
| `192.168.100.77 · 04:F4:1C:D0:16:6E` | `Sin identificar · .77` |

Se añadió `short_vendor()` en `agent/oui.py`, que reduce la razón social del registro IEEE a la
marca reconocible (el valor legal completo se conserva en la base y en el detalle).

### La tarjeta
Antes: título + rejilla de **seis** pares etiqueta-valor + dos o tres filas de distintivos, todo
con el mismo peso. Casi todo se repetía idéntico en las 44 fichas — y un dato que vale lo mismo
en todas las filas no informa, solo ocupa sitio. Se eliminó la línea *"Registro: primera vez
hace 2 d · visto hace 21s"*, idéntica en todas porque todas se ven en el mismo escaneo.

Ahora: nombre real, identificadores en gris monoespaciado, **una** línea de contexto con lo que
varía, y distintivos solo para lo excepcional, con tope de 3 y desbordamiento en `+N`.

| Medido con los 44 equipos reales | Antes | Ahora |
|---|---|---|
| Alto de tarjeta | ~230 px | **139 px** |
| Dispositivos visibles sin desplazar | ~6 | **20** |
| Tarjetas con distintivos de color | 44 de 44 | 26 de 44 |
| Cromo antes del primer dispositivo | ~336 px | **198 px** |

### Lo demás
- **Barra de estadísticas**: seis tarjetas de ~90 px → una franja de **58 px**.
- **Barra de herramientas**: nueve controles en fila → **cuatro**; los filtros se pliegan tras un
  botón con contador, y los activos se muestran como chips que se quitan con un clic.
- **Vista de tabla por defecto a partir de 25 equipos**: una rejilla de tarjetas es agradable con
  diez y agotadora con cuarenta.
- **Alertas**: de 131 sueltas a **7 grupos** por equipo y tipo, con contador de repeticiones
  (`×34`) y "marcar todas". Se añadió `POST /api/alerts/ack` porque marcarlas una a una eran
  **131 peticiones HTTP**; ahora es **una**, medida en 64 ms.
- **Huecos vacíos**: el panel del router quedaba estirado a 760 px con el vacío dentro; la causa
  era que la rejilla estira todos los paneles de una fila al más alto (`align-items:start`).
  El calendario semanal sin reglas pasó de ~500 px de rejilla en blanco a **166 px** con un
  estado vacío que explica y guía.
- **"Limitaciones técnicas"** salió de la barra lateral (donde ocupaba media columna a todas
  horas) a Herramientas, que tenía medio pantallazo vacío.
- **Cabecera** de 81 → 56 px; pestañas con subrayado en vez de cajas; sombras retiradas de las
  superficies planas (la separación la da el borde).
- **Tipografía**: Segoe UI Variable Text y Cascadia Mono, ambas ya presentes en Windows, sin
  descargar nada. Cifras con `tabular-nums` para poder compararlas en vertical.
- **Contraste**: barrido automático de **778 elementos de texto** en las cuatro vistas.
  Se detectaron y corrigieron tres incumplimientos de WCAG 1.4.3 introducidos por el propio
  rediseño (el nivel de texto terciario daba 3,77:1). **Resultado final: 0 incumplimientos.**

---

## 6.quater Cuarta entrega: redes enrutadas, puerto propio y cierre seguro de rutas

### Presencia de equipos detrás de un segundo router
ARP no cruza routers. Con un segundo router en la instalación (WAN en `192.168.0.x`, LAN
autoajustada a `10.1.1.x`), sus clientes no podían responder al barrido y el inventario los
daba por desconectados aunque estuvieran funcionando.

`agent/routed_presence.py` crea una **ruta IPv4 temporal** hacia esa red mientras la aplicación
está abierta y comprueba por TCP los equipos que ya tienen MAC conocida. Se configura con
`scan.routed_subnets` (formato `CIDR@gateway`) y `scan.routed_interface`.

Tres decisiones de honestidad que van en el propio diseño:

- **No descubre equipos nuevos.** Detrás de un router la MAC visible es la del router; asignarla
  a un cliente sería inventar el dato que da identidad al inventario entero. Solo refresca filas
  que ya tienen una MAC real.
- **Solo `SYN+ACK` prueba presencia.** Un `RST` no basta: muchos routers responden con rechazo
  usando la IP de destino como origen incluso para direcciones que no existen en su LAN, lo que
  produciría equipos "vivos" que no están.
- **No convierte el bloqueo ARP en control remoto.** El corte sigue limitado al propio segmento.

### Puerto por defecto propio: 8080 → 18765
El 8080 es de los puertos más disputados en una máquina de desarrollo (servidores de prueba,
proxies, paneles de otras aplicaciones). Un choque se manifestaba como "el panel no abre" sin
más pista. 18765 está en el rango efímero alto y no lo reclama ningún servicio conocido.

### Corrección: las rutas temporales podían sobrevivir al proceso
**Defecto encontrado en esta revisión.** `RoutedPresenceService.stop()` solo se invocaba desde el
apagado ordenado del planificador. Si el proceso moría sin pasar por ahí —cierre forzado, error
fatal, cierre de la ventana de consola, corte de energía— la ruta **quedaba instalada en la tabla
del sistema operativo**. El equipo seguiría enviando tráfico hacia un gateway que ya no lo
atiende, sin ninguna pista de dónde salió esa configuración.

Es el mismo riesgo que ya tenían los bloqueos ARP, y se resolvió igual:

- Registro global de servicios vivos (`weakref.WeakSet`) y `remove_all_routes()` enganchada a
  **`atexit`**.
- `launcher.emergency_restore()`, que corre en un `finally`, ahora deshace **los dos** efectos
  que sobreviven al proceso: bloqueos ARP y rutas temporales, cada uno en su propio `try` para
  que el fallo de uno no impida deshacer el otro.
- El manejador de `CTRL_CLOSE_EVENT` de `main.py` hace lo mismo al cerrar la consola.
- **Nunca borra una ruta que no instaló la aplicación**: si la ruta ya existía porque la puso el
  usuario, no se marca como propia y se deja intacta.

Cubierto por `tests/test_rutas_cierre_seguro.py` (9 pruebas), incluidas la idempotencia, el
fallo al borrar durante el apagado y el respeto por la configuración ajena. Las correcciones
de `config.ini` van cubiertas por `tests/test_config_robusta.py` (10 pruebas).

### Cinco defectos más, encontrados por revisión adversarial de esta entrega

Se pasó el trabajo sin commitear por una revisión en cinco dimensiones. De los cinco hallazgos,
**los cinco resultaron reales** al comprobarlos contra el código:

1. **La documentación afirmaba que el panel NO tiene autenticación.** Tanto
   `run_server_lan.bat` como el README §5.4 seguían diciendo *"en la Fase 1 el dashboard no
   tiene autenticación (llega en la Fase 3)"*. Es falso desde hace tres entregas: la
   autenticación existe, está **activada por defecto** y el alta solo se permite desde el
   propio equipo. Decirle al usuario que su panel está desprotegido cuando sí lo está es tan
   dañino como lo contrario: destruye la confianza en lo que la aplicación afirma.

2. **Un `%` en cualquier valor de `config.ini` reventaba el arranque.** `configparser` trata
   `%` como sintaxis de interpolación, así que una ruta tan corriente como
   `%APPDATA%/AdministradorLAN` o una carpeta llamada `100% datos` producía un
   `InterpolationSyntaxError` con traza cruda — exactamente lo contrario del "error claro y
   accionable" que el propio módulo promete. Corregido con `interpolation=None`, ya que la
   aplicación no usa interpolación en ningún sitio.

3. **Guardar la interfaz desde el panel borraba todos los comentarios del `config.ini`.**
   `ConfigParser.write()` reescribe el archivo sin comentarios: bastaba con cambiar un
   desplegable para que el usuario perdiera las explicaciones de la plantilla y sus propias
   notas. Ahora se edita **solo la línea concreta** y se respeta todo lo demás, incluido no
   confundir una línea comentada que mencione la clave con la clave real.

4. **El mensaje de alta de administrador mandaba a un puerto equivocado.** Si la aplicación
   escuchara en 80 o 443, `location.port` viene vacío y el texto añadía `:18765` por defecto,
   enviando al usuario a un puerto donde no hay nada. Ahora la URL se deriva del propio origen.

5. **Las rutas temporales podían sobrevivir al proceso** (descrito arriba, es el defecto de
   mayor gravedad de esta entrega).

### Deshacer las acciones en lote

Faltaba de la entrega anterior. Una acción en lote puede tocar decenas de equipos de golpe; si
la selección estaba mal, revertirlo a mano cuesta tanto como el error. Ahora aparece una barra
con **Deshacer** durante 20 segundos.

**Deshacer restaura el estado previo de CADA equipo, no aplica la inversa a ciegas.** Es una
distinción que parece un detalle y no lo es: se detectó probando la aplicación real. Al vigilar
tres equipos de los que **uno ya estaba vigilado**, el "deshacer" ingenuo lo dejaba *sin*
vigilar — no restauraba el estado anterior, creaba un tercer estado distinto y equivocado. Por
eso se captura el estado de cada equipo antes de tocar nada y solo se revierte lo que de verdad
cambió. Lo mismo con los grupos: cada equipo vuelve **al suyo**, no todos a uno común.

Cubierto por 4 pruebas en `tests/test_acciones_lote.py`, incluida la regresión exacta.

### Marca del fabricante: prefijos geográficos

El registro IEEE antepone muy a menudo la ciudad de la sede a la razón social, y la marca corta
se quedaba en el sitio en vez de en el fabricante. Medido sobre los 17 fabricantes reales de una
red doméstica, **3 salían mal**: `Shenzhen Cudy` en vez de `Cudy`, `Shenzhen Ateko`,
`Hui Zhou Gaoshengda`. Se añadió una lista de ciudades y regiones que se descartan **solo si van
delante y queda algo detrás** (una empresa que se llame solo `Shenzhen` conserva su nombre).
Resultado sobre esos mismos 17: **0 mal resueltos**.

### Documentación puesta al día
- README §5.5 nueva: qué hace la función, cómo se configura y —con detalle— **qué no hace**.
- Tabla de configuración del README: `routed_subnets` y `routed_interface`, que existían en
  `config.example.ini` pero no estaban documentadas.
- Tabla de endpoints: `GET/PUT /api/network/routed-interface` y `POST /api/alerts/ack`.
- `LIMITATIONS_ES` (la lista que se ve **dentro del panel**): tres limitaciones nuevas sobre
  redes enrutadas, la ruta temporal y el alcance real del bloqueo.
- `.gitignore`: `.release_staging/` y `.release_routed/`, dos carpetas de compilación paralela
  de **226 MB cada una** que estaban sin ignorar y habrían entrado al repositorio.

---

## 6.quinquies Quinta entrega: interfaz rehecha y perfeccionamiento función por función

**Fecha:** 2026-10-05. Rama `auditoria-integral`. Suite: **603 pruebas en verde** (319 al empezar
esta entrega).

### Cómo se trabajó
- **Diseño primero.** Lienzo de diseño con 12 pantallas (Resumen, Dispositivos con panel de
  detalle, Alertas, Reglas, Análisis, Ajustes, las dos primeras en tema claro, inicio de sesión,
  móvil con lista y detalle, y paleta de comandos) construidas con los **datos reales** de la red
  (96 equipos en 3 redes, copia de la base, sin cifras inventadas).
- **Backend en paralelo**, en cuatro bloques independientes (escaneo y presencia, identificación,
  control y seguridad, datos y API), cada uno en una copia aislada del repositorio y con medidas
  antes/después. Cada rama se revisó a mano antes de fusionarla; las partes que tocan datos del
  usuario o la red (pool SQLite, restauración ARP, reparación del historial) se leyeron línea a
  línea.

### Defectos reales encontrados en los datos del usuario
| Hallazgo | Causa | Corrección |
|---|---|---|
| 8 alertas **críticas** de "suplantación ARP" del gateway | La MAC "atacante" `18:3D:2D:D0:4B:BC` es el adaptador Ethernet de **esta misma PC** | La defensa compara contra todas las MAC locales y los bloqueos propios; confirma en dos lecturas una MAC ajena; una alerta por incidente |
| El televisor mostraba una sesión de **514 715 s** (casi 6 días) | Altas duplicadas tras cada arranque de la app: la sesión se estiraba sobre el tiempo con la app cerrada (420 duplicadas en la base) | Las sesiones no cruzan periodos sin observación; al arrancar se cierran las sesiones abiertas en su última observación: **514 715 s → 1 889 s**, 48 sesiones de más de 24 h → 0 |
| 63 alertas "dispositivo nuevo", 43 de ellas en el **primer escaneo** de dos redes | El inventario inicial se notificaba equipo por equipo | Una alerta resumen por red en el escaneo de línea base |
| 89 alertas "equipo caído" de solo 3 equipos | Móviles vigilados que duermen el Wi‑Fi | Periodo de gracia (`down_grace`, 180 s) y rearme (`down_rearm`, 600 s): 89 → 9 en la simulación |
| Cámaras y TV "disponibles al 40 %" | La salud solo miraba el ping; muchos equipos lo ignoran estando presentes | Confirmación TCP en un puerto ya conocido y muestra "presente sin responder" en vez de caída; el panel lo desglosa |
| El mismo iPhone aparecía 3 veces y el portátil 2 | MAC privada distinta por red; Ethernet y Wi‑Fi | Vínculos "probablemente el mismo equipo" con motivo y confianza, y `is_self` para la propia PC |
| Un grabador Dahua se llamaba solo "Dahua" | Nombre igual a la marca | Nombre por marca y modelo ("Dahua NVR2108HS-I2") y tipo afinado por el modelo |

### Interfaz rehecha (dashboard/)
- **Navegación lateral** con la red actual y el estado del escáner siempre visibles; en el
  móvil pasa a una barra inferior. Seis secciones con historial del navegador.
- **Resumen** nuevo, **panel de detalle** junto a la lista en lugar de tres modales,
  **bandeja de alertas** agrupada por asunto, **constructor de reglas** en frase con vista
  previa en la semana, **salud desglosada** por fuente y **Ajustes** con subnavegación.
- Sprite de iconos SVG en lugar de emojis; diálogo propio en lugar de `confirm()`/`prompt()`;
  repintado solo cuando el HTML cambia (no roba el foco ni la selección); `devices_delta` por
  WebSocket en vez de recargar la lista entera; paginado de 200 filas.
- **Página de acceso** con el mismo sistema visual, botón para mostrar la contraseña y
  validación propia.

### Rendimiento medido (base real, 96 equipos)
| Operación | Antes | Después |
|---|---|---|
| `GET /api/devices` | 47 ms | 9 ms |
| `GET /api/status` | 11,4 ms | 1,4 ms |
| `GET /api/devices/{id}` | 38 ms | 3,9 ms |
| Resumen de salud (escala de una semana) | 104 ms | 22 ms |
| Escritura de perfiles de identidad (87 equipos) | 1 072 ms | 13–25 ms |
| `GET /api/network/routed-interface` (llamadas siguientes) | 2 741 ms | ~0 ms (caché de 30 s) |
| DNS inverso en los ciclos siguientes | 1 020 ms | 0,5 ms |
| Ciclo de escaneo persistido | 97 transacciones | 1 transacción |
| Lista de dispositivos por la LAN | 155 KB | 11,5 KB (GZip) |

### Endurecimiento añadido tras la revisión de las ramas
- **Reconciliación prudente del historial**: si la retención ya había borrado las muestras de
  un intervalo, la reparación habría insertado una baja en el mismo instante del alta (una
  sesión de 0 s que nunca existió). Ahora sin evidencia no se toca y se informa en
  `startup_reconciliation.skipped_unobserved`; la tolerancia suma `health_interval`.
- **`auto_scan=false` ya no sondea la red**: salud e identificación periódicas solo con el
  escaneo automático activo (a demanda siguen disponibles).
- `GET /api/network/health` expone el desglose por fuente que el panel necesita.

### Verificación de esta entrega
- Suite completa en verde tras cada fusión (339 → 426 → 546 → 601 → **603**).
- Navegador sobre copias de la base real (también con la hora desplazada para ver las ventanas de
  24 h con datos reales): **0 errores de consola**, **contraste WCAG AA medido en 2 018 textos**
  por tema en las seis secciones, y en panel de detalle, barra de lote y diálogo (0 fallos),
  móvil a 375 px sin desbordamiento horizontal.
- Flujos completos ejecutados: lote con deshacer (restaura el estado exacto), regla de horario
  (creada, dibujada en la semana con su "próximo bloqueo" y borrada), edición de nombre y
  marcado de alertas por asunto.

### Lo que queda fuera, dicho claramente
- La barra de disponibilidad de 30/90 días quedó pendiente aquí (requería una tabla de
  agregados diarios, porque las métricas se conservan 7 días). **Hecha en §6.sexies.**
- El consumo de ancho de banda por equipo depende de que el router publique contadores.
- Que el descubrimiento multicast por interfaz recupere la evidencia WS-Discovery de las cámaras
  de 192.168.0.x solo puede confirmarse en la red real.
- `data/oui.csv` no se actualizó: hacerlo exige descargar el registro de la IEEE.

---

## 6.sexies Sexta entrega: presencia por día (30/90 días)

**Fecha:** 2026-10-05. Rama `auditoria-integral`. Suite: **662 pruebas en verde** (603 al empezar
esta entrega).

Era lo único que la quinta entrega dejó pendiente a propósito: las mediciones se conservan 7
días, así que una barra de 30 o 90 días necesitaba su propio registro agregado.

### Cómo se trabajó
- **Diseño criticado antes de escribir código.** Tres críticos independientes revisaron el
  diseño y sus objeciones se incorporaron: se llama *presencia* y no *disponibilidad* (la app
  no puede saber lo que pasa mientras está cerrada), el intervalo que no se puede atribuir se
  **descarta entero** en vez de recortarse, y la ausencia exige una prueba estricta.
- **Backend y panel en paralelo** contra un contrato de API fijado de antemano; el backend, en
  una copia aislada del repositorio. El diff se leyó completo antes de fusionarlo.
- **Prueba contra los endpoints reales** sobre una copia de la base del usuario con cinco días
  de escaneo simulado (el barrido sustituido por un doble y el reloj inyectado: no se emitió
  ni un paquete). La base real no se abrió para escribir: mismo hash antes y después.
- **Revisión adversarial**: cuatro revisores (tiempo, datos, API, panel) y cuatro escépticos
  obligados a reproducir cada hallazgo. **13 hallazgos: 12 confirmados** (2 medios, 10 bajos)
  **y 1 refutado.** Todos los confirmados están corregidos y tienen prueba de regresión.

### Qué se guarda y cómo
- **`device_daily`**: una fila por equipo y **día local de la PC** con milisegundos en línea,
  observados y bloqueados, conexiones y el resumen de salud del día. Se escribe en cada ciclo
  de escaneo confirmado, dentro de la misma transacción del ciclo.
- **`scan_runs`**: tramos en que la app estuvo escaneando de verdad y **qué redes observó**.
- **`device_networks`**: en qué red física se vio a cada equipo, identificada por la MAC de su
  gateway.
- **Tres estados que no se mezclan.** *En la red*; *ausente* (solo si la app miraba la red de
  ese equipo y no estaba); *sin datos* (app cerrada, PC suspendida, PC en otra red, barrido
  ciego o equipo enrutado que calla). El porcentaje es en línea ÷ observado.
- **Intervalos que no se cuentan**: el primero tras arrancar, los que superan `online_ttl + 2 ×
  interval`, los que tienen un salto de reloj y aquellos en que la PC estuvo suspendida.
- **Historial anterior**: se reconstruye una sola vez a partir de las sesiones ya guardadas y
  se marca como *estimado* (se sabe cuánto se vio al equipo, no cuánto se miró).
- **Salud diaria**: resumen idempotente de las muestras por día local, siempre antes de purgar.
- **Retención propia**: `scan.daily_retention_days`, 400 días por defecto.

### Lo que encontró la revisión
| Hallazgo | Gravedad | Corrección |
|---|---|---|
| La barra de 24 h daba por *observado* todo el tiempo que la app escaneaba, aunque no mirase la red de ese equipo: con la PC 1 h en casa y 4 h en otra red decía 20,7 % para la TV mientras la vista diaria decía 100 %, y daba 0,0 % a 57 de los 96 equipos de la copia (los de redes que la PC no estaba mirando) | Media | Cada tramo guarda las redes que observó y la barra calcula lo observado **por equipo** con el mismo criterio que el registro diario |
| Con el ratón se seleccionaba el día de al lado: 69 de 90 columnas fallaban en la vista de 90 días | Media | El día sale de la columna real bajo el puntero: 0 de 90 |
| Otra red física con el mismo rango (192.168.100.0/24 viene de fábrica en muchos routers) hacía figurar *ausentes* a todos los equipos de casa, y esa cifra quedaba guardada | Baja | La red se identifica por la MAC de su gateway, no solo por el rango |
| En Windows el reloj monótono **sigue contando con la PC dormida**, así que compararlo con la hora no delataba ninguna suspensión | Baja | Se compara además con el tiempo despierto del sistema |
| Las "conexiones" del día contaban reconexiones que provocaba la propia PC (volver de una red que dejó de verse, primer barrido tras reanudar): un móvil que nunca se fue sumaba 3 tras tres suspensiones | Baja | Esas reapariciones no se cuentan |
| Con la PC suspendida varios días y la app abierta, las últimas muestras de salud antes de la suspensión no se resumían nunca | Baja | El resumen parte del día del último resumen correcto |
| Un equipo visto las 2 h que se le conoce mostraba "sin datos 14 h de 16 h" | Baja | Lo conocido del primer día empieza en la primera detección |
| La tarjeta "Red actual" se quedaba con la red anterior tras cambiar de red sin recargar | Baja | Las subredes se vuelven a pedir con cada actualización |
| El ranking decía "ningún equipo vigilado tiene registro" mientras cargaba o si fallaba | Baja | Distingue cargando, fallo y vacío, y ya no espera al sondeo del router |
| Concordancia de los textos cuando la cifra sale en minutos; "1 equipos más" | Baja | Redactados sin depender de la unidad |
| Cambiar entre 30 y 90 días cerraba "Ver como tabla" | Baja | Se conserva abierta |
| *(Refutado)* Con una ventana mayor que `retention_days`, la barra marca *sin datos* lo anterior a la retención | — | Es lo correcto: sus tramos y eventos ya se purgaron. Queda documentado |

Además, al probar con la copia de la base aparecieron tres defectos propios, corregidos antes
de la revisión: una sesión que cruza una suspensión se pintaba encima de *sin datos* y el
rótulo llegaba a decir "9 h 14 min de 9 h"; los días anteriores a la primera detección de un
equipo se sumaban como *sin datos*; y en la tira, "en la red" y "ausente" solo se
distinguían por el tono (1,02:1 de contraste en tema claro).

### Medidas
| Qué | Resultado |
|---|---|
| Paso de presencia en cada ciclo, 96 equipos | 0,5–0,7 ms (con el equipo ocupado) |
| Paso de presencia en cada ciclo, 1000 equipos | 5,8–6,3 ms (ídem) |
| Tamaño a 400 días, 96 equipos | 38 400 filas, 2,83 MB |
| Detalle de un equipo (30 / 90 / 366 días) | 0,11 / 0,30 / 1,3 ms |
| Ranking de 96 equipos (30 / 90 / 366 días) | 1,8 / 5 / 21 ms |
| Resumen de salud de un día, peor caso sintético (138 240 muestras) | 131 ms, sin retener el bloqueo de escritura |
| Migración a v5 y reconstrucción sobre la copia real | 6 ms y 14 ms (187 filas estimadas de 95 equipos en 8 días) |
| Contraste entre "en la red", "ausente" y "sin datos" | ≥ 3,1:1 en ambos temas (oscuro 10,05 / 3,14 / 3,20; claro 9,77 / 3,13 / 3,13) |

Las cifras de tamaño, lecturas, salud y migración se midieron antes de las correcciones de la
revisión; esas rutas no cambiaron después. El paso por ciclo sí cambió (anota la red de cada
equipo) y se volvió a medir.

### Verificación de esta entrega
- **Suite completa en verde** tras cada etapa: 603 → 651 (backend) → **662** (correcciones de
  la revisión).
- **Navegador**, sobre la copia con cinco días simulados y contra los endpoints reales: tira de
  30 y 90 días, teclado, tabla, ranking y barra de 24 h; a 375 px sin desbordamiento
  horizontal; selección con el ratón correcta en las 90 columnas.
- **Ejecutables reconstruidos** con `build.bat` (36,3 MB cada uno). En ambos, el panel es
  byte a byte el del repositorio y `agent.presence_daily` va dentro (1857 módulos).
- **Autotest del `.exe`** sobre una copia de la base real: migra de v4 a v5, crea las tres
  tablas y reconstruye **187 filas estimadas de 95 equipos en 8 días** (22 de julio a 1 de
  agosto); `RESULTADO SELFTEST: OK`. La base real conserva el mismo hash y no quedó ninguna
  ruta añadida.

### Lo que queda fuera, dicho claramente
- **Los días "con datos" de las pruebas son simulados.** El registro real empieza cuando se
  abra la versión nueva; hasta entonces la tira mostrará la estimación del historial.
- **No se suspendió la máquina para probarlo de extremo a extremo.** Se leyó el reloj real de
  Windows y la contabilidad se verificó con los relojes inyectados.
- Un equipo que no se haya visto desde que se instaló esta versión no figura *ausente* hasta
  su primera detección, y una red sin gateway identificable se distingue solo por su rango.
- Las **bajas y los avisos de caída** siguen identificando la red por su rango: el caso de
  "otra red con el mismo rango" está corregido para la presencia, no para ellos.
- El tiempo de gracia del TTL cuenta como en línea, y el intervalo de un ciclo se apunta
  entero al día en que termina (como mucho desplaza un ciclo a medianoche).
- Siguen pendientes los tres puntos de la quinta entrega: ancho de banda por equipo, evidencia
  multicast en la red real y actualización de `data/oui.csv`.

---

## 6.septies Séptima entrega: verificación integral del sistema y corrección

**Fecha:** 2026-10-05. Rama `auditoria-integral`. Suite: **977 pruebas en verde** (662 al empezar
esta entrega).

Tras usar la versión anterior en el equipo real, se auditó **todo el sistema** —no un cambio
concreto— para comprobar que las piezas están bien conectadas y funcionan como deben.

### Cómo se trabajó
- **Auditoría por áreas.** Cinco revisores independientes recorrieron el ciclo de vida
  (arranque y cierre, hilos), el contrato entre el panel y la API, el control y la seguridad,
  los datos y la identidad, y el empaquetado con la configuración y la documentación. Cada
  hallazgo pasó por un **escéptico que tuvo que reproducirlo** antes de darlo por real.
- **Evidencia real.** Se usaron los registros de la ejecución del usuario de ese día y una
  copia de solo lectura de su base; la base real nunca se abrió para escribir.
- **Resultado:** **30 defectos reales confirmados y 1 refutado.**
- **Corrección en cuatro frentes aislados** (control, escáner y datos, configuración y
  documentación, panel), cada uno en su copia del repositorio, con un revisor por rama que
  volvió a ejecutar las reproducciones y buscó regresiones. Al fusionar, se cerraron las
  regresiones que los revisores dejaron señaladas.

### Defectos corregidos (los de más peso)
| Hallazgo | Qué pasaba | Corrección |
|---|---|---|
| El bloqueo de internet **parpadeaba cada 5 s** | El cortador volvía a resolver la MAC en cada pasada; una lectura intermitente o la propia MAC de la PC derribaba un bloqueo sano (267 de 473 bloqueos del historial duraron ≤ 10 s) | No se vuelve a resolver una sesión ya activa; una MAC propia nunca cancela el bloqueo; un cambio de dueño de la IP exige varias lecturas seguidas |
| **`auth_required` fallaba abierto** | `sí` con tilde, un comentario en la línea o un valor vacío desactivaban la contraseña sin aviso | Los booleanos no reconocidos abortan el arranque con un mensaje claro, igual que los números |
| Un **escaneo en vuelo re-cortaba tras cerrar** | Un ciclo que terminaba después del cierre volvía a aplicar los bloqueos ya restaurados; en un cierre brusco un equipo podía quedar sin internet con la app cerrada | El control se detiene de forma definitiva (`shutdown`) y un ciclo tardío ya no corta ni escribe |
| **"Fijar entrada ARP estática"** fijaba la MAC del momento | Bajo un ataque, cementaba la MAC del atacante; y la entrada no se retiraba nunca | Fija la MAC de referencia (o se niega si sospecha suplantación) y se retira al cerrar y en la restauración de emergencia; botón "Quitar la entrada fija" |
| El **`.exe` abría una consola cada 2 min** | `arp -a` se lanzaba sin ocultar la ventana | Se oculta la ventana en todas las llamadas a `arp` y al verificar Npcap |
| Sin escaneo automático, **los bloqueos y horarios caducaban** a los 90 s | Nadie refrescaba `last_seen` y el reconciliador los retiraba, contra lo que promete el README | Con el escaneo apagado la presencia del objetivo la decide la propia resolución del cortador |
| Una regla por horario decía **"Bloqueando"** sin estarlo | El panel miraba solo la franja, no si el corte se aplicó | Usa `applied_device_ids`; si está en franja sin aplicar, lo dice con el motivo |
| Tras una **suspensión**, una sesión se estiraba 8 h | La baja se fechaba al reanudar, no en la última observación | La baja de un hueco se fecha en la última observación, como al arrancar |
| La barra de 24 h y la de 30/90 días **se contradecían** | La fusión de microcortes borraba ausencias que la presencia diaria sí contaba | Un silencio breve tras una baja se retiene y cuenta como presencia en ambas vistas |
| Otra red con el **mismo rango** daba avisos falsos | Bajas, "equipo caído" e inventario identificaban la red solo por el rango | Se identifican por la MAC del gateway (la presencia diaria ya lo hacía) |
| **Sin forma de cambiar la contraseña** desde el panel | El endpoint existía pero nada lo llamaba | Sección "Cuenta" en Ajustes (visible solo con autenticación activa) |

Y una veintena más de menor calado: alertas críticas y "Requiere atención" que se calculaban
sobre las 500 últimas, la latencia de equipos desconectados publicada como actual, totales de
la exportación que no eran totales, `/docs` en blanco por la CSP (ahora se usa `/openapi.json`),
ids fuera de rango que daban 500, validación de horarios y del puerto SMTP, un `config.ini`
corriente de Windows (con BOM) que reventaba el arranque, el lanzador que sondeaba siempre
127.0.0.1, `console.log` sin tope, y la documentación puesta al día (tabla de API completa,
nombres reales de las variables `LANMGR_*`). El único hallazgo **refutado**: con una ventana
mayor que la retención, la barra marca "sin datos" lo ya purgado, que es lo correcto.

### Lo que se dio por bueno (verificado, no supuesto)
Autenticación en todas las rutas y en el WebSocket, freno de fuerza bruta, caducidad de sesión,
cifrado de secretos con DPAPI, restauración ARP al cerrar, horarios nocturnos que cruzan la
medianoche, protección del equipo propio y del gateway, y la integridad de la base real tras la
ejecución del usuario de ese día (migración a v5, reconciliación y estreno de la presencia
diaria sin un solo error).

### Verificación de esta entrega
- **Suite completa en verde:** 977 pruebas (662 → 977; cada corrección con su caso bueno y su
  caso límite).
- **Navegador** sobre una copia simulada de la base: las seis secciones sin errores de consola;
  `/docs` y `/redoc` en 404 y `/openapi.json` vivo; notificaciones con puerto, usuario, remitente
  y STARTTLS; defensa con estado de fijación; el nombre largo del gateway en una línea con
  puntos suspensivos; la sección "Cuenta" oculta cuando la autenticación está desactivada.
- **Ejecutables reconstruidos** con `build.bat` (37,2 MB cada uno), que **ahora prueba el
  ejecutable recién compilado** (autotest) antes de dar el resultado por bueno. En ambos el
  panel es byte a byte el del repositorio y los módulos están dentro (1952 en el PYZ).
- **Autotest sobre una copia de la base real:** `RESULTADO SELFTEST: OK`, la base real con el
  mismo hash y sin rutas temporales residuales.

### Lo que queda fuera o es una contrapartida, dicho claramente
- **La etiqueta "red actual"** que el panel muestra junto a cada equipo sigue siendo por rango;
  solo las bajas, los avisos y el inventario usan la MAC del gateway.
- **Un cambio legítimo de la MAC del gateway** de una red ya conocida (router sustituido) hace
  que esa red entre 5 min en inventario y que un vigilado que caiga a la vez no avise; la alerta
  de suplantación de ArpDefense sigue funcionando. Latente: casi ningún equipo tiene red anotada
  todavía (v5 se estrenó ese día).
- **Con barridos muy lentos** (más de ~75 s entre ciclos) la baja se fecha en la última
  observación y las dos vistas difieren hasta ~180 s; el ciclo real mide ~32 s.
- **Con el escaneo automático desactivado**, el reconciliador resuelve por ARP a los equipos
  bloqueados ausentes y `/api/status` puede ir algo más lento; solo en esa configuración.
- Un sondeo de **salud o identidad ya en curso** al cerrar puede escribir su resultado después
  del cierre (sin tocar la red de nadie).
- Siguen pendientes los puntos de entregas anteriores: ancho de banda por equipo, evidencia
  multicast en la red real y actualización de `data/oui.csv`.

---

## 6.octies Octava entrega: afinado, cierre de pendientes y funciones nuevas

**Fecha:** 2026-10-06. Rama `auditoria-integral`. Suite: **1086 pruebas en verde** (977 al
empezar esta entrega).

Dos objetivos: cerrar lo que la séptima entrega dejó escrito como pendiente o contrapartida, y
añadir funciones que se usan a diario con un inventario de un centenar de equipos.

### Pendientes de la séptima entrega que quedan cerrados
| Lo que quedaba | Qué pasa ahora |
|---|---|
| La etiqueta **"red actual"** iba solo por rango | Se decide con la MAC del gateway: con la PC en otra red con el mismo rango, los equipos de casa salen como "Red anterior" |
| Un **router sustituido** parecía otra red (5 min de inventario, vigilados sin aviso) | Si al menos tres equipos ya anotados en esa red (MAC fija, sin contar la PC) contestan bajo el gateway nuevo, es la misma red: las bajas y los avisos siguen y todos los anotados pasan al router nuevo |
| Con **barridos lentos** la baja y la presencia diaria se separaban hasta ~180 s | El umbral usa la cadencia real de los barridos, no solo la configurada; un hueco de verdad (suspensión) se sigue fechando en la última observación |
| Un sondeo de **salud o identidad** en curso podía escribir **tras el cierre** | Ambos servicios tienen `stop()`: lo pendiente se cancela y lo que estaba sondeando termina sin guardar |

### Afinado
- **`config.ini` mal escrito frente a fallo inesperado.** Solo los errores de configuración
  (`ConfigError`) se presentan como "Error de configuración"; un fallo ajeno sale con su traza
  en vez de mandar a revisar `config.ini`. `db_path`, `log_dir` y `routed_interface` rechazan
  un comentario escrito detrás del valor, que antes se colaba en él.
- **La tarjeta de red dice que el escaneo automático está apagado** (antes decía "Escaneo cada
  30 s" aunque estuviera desactivado), con la hora del último escaneo manual.
- **Un solo reloj por respuesta** en el detalle y la línea de tiempo de un equipo (una prueba
  quedaba atada a la fecha en que se escribió).

### Funciones nuevas
- **Exportar la presencia por día** de todos los equipos (CSV y JSON, 1–366 días): los mismos
  números que la tira de 30/90 días.
- **Notas libres por equipo** (esquema v6): dónde está, de quién es, número de serie… Se editan
  junto al nombre y el grupo, se ven en el detalle, cuentan en la búsqueda y se exportan. La
  auditoría anota que cambiaron, no su texto. La migración es idempotente.
- **Exportación que Excel en español abre bien.** En esta PC (es-EC) el separador de listas es
  `;` y la coma es el decimal: el CSV de siempre se abría en una sola columna y con las tildes
  rotas. La variante Excel (`?excel=1`, la que ofrecen ahora los botones) usa punto y coma,
  coma decimal y BOM. En las dos variantes, una celda que empieza por `=`, `+`, `-` o `@` sale
  con un apóstrofo: los nombres los publica cada equipo y uno llamado `=HYPERLINK(...)` no debe
  ejecutarse al abrir la hoja.
- **Importar nombres, grupos y notas desde CSV** con vista previa de cada cambio. Se cruza por
  MAC, solo se tocan las columnas que trae el archivo, se guarda todo o nada, acepta lo que
  guarda Excel en español (`;` y Windows-1252) y explica cada fila que no usa.
- **Copias de seguridad de la base:** una al día en `data\backups\` (se conservan 7,
  `backup_keep`), otra antes de cada migración de esquema, y "Hacer copia ahora" en Ajustes.
  Cada copia es consistente, de un solo archivo y pasa `quick_check` antes de sustituir a la
  anterior. El README explica cómo restaurar.

### Revisión independiente antes de compilar
Tres revisores (importación y exportación, copias de seguridad, panel), cada uno seguido de un
verificador que tuvo que **reproducir** cada hallazgo: **10 defectos confirmados** (2 de gravedad
media) y **3 descartados**. Todos corregidos:

| Hallazgo | Corrección |
|---|---|
| "Aplicar" volvía a cruzar el archivo y podía guardar cambios que la vista previa no enseñó (una nota escrita entretanto en otra pestaña se borraba) | La vista previa lleva una huella de sus cambios; si al aplicar ya no coincide, 409 con la vista previa nueva y sin guardar nada |
| Lo que Excel altera al guardar se proponía como cambio del usuario | Se reconoce y no se aplica (se lista aparte). Patrones medidos con el Excel real de esta PC: `0991234567`→`991234567`, `123456789012`→`1,23457E+11`, `12/05`→`12-may`, `2026-10-06`→`6/10/2026`… |
| Las notas del detalle no se repintaban al guardar ni al importar | Se repinta el resumen del equipo abierto |
| Una comilla sin cerrar daba un error 500 | 422 con la línea y el motivo |
| Una fila rechazada tapaba a la fila repetida que la corregía, con un mensaje falso | La fila rechazada no "usa" el equipo |
| El foco se perdía al descartar; una respuesta tardía borraba la vista previa de otro archivo | El foco vuelve a "Elegir archivo", que se desactiva mientras se aplica |
| Dos bases en la misma carpeta compartían "la copia de hoy" y la rotación | Las copias llevan el nombre de su base |
| Con el reloj mal puesto la rotación borraba la copia recién hecha | Nunca se borra la recién hecha y "última" es la última hecha |
| Los `.tmp` de una copia cortada otro día se quedaban para siempre | Se retiran en la copia siguiente |
| Un carácter de retroceso en las instrucciones para restaurar (`dataackups`) | Corregido, con una prueba que vigila caracteres de control en el README |

Descartados por los verificadores (con motivo): cruzar por id una fila sin MAC (es el diseño:
la MAC manda si está), leer como vacías las celdas de una fila corta (igualmente se cambió para
que no toquen nada) y el anuncio de la región viva (no demostrable sin lector de pantalla;
igualmente se dejó siempre presente).

### Verificación de esta entrega
- **Suite completa en verde:** 1086 pruebas (977 → 1086).
- **Excel real de esta PC** (por COM, invisible): abrió la exportación en 39 columnas; tras
  cambiar un nombre y una nota con salto de línea y guardar como "CSV (delimitado por comas)",
  la importación detectó `;` y Windows-1252, propuso solo esos 2 cambios y dejó iguales los
  otros 96 equipos.
- **Migración y copias sobre una copia de la base real (v5):** la copia previa quedó en v5 sin
  la columna de notas y la diaria en v6, ambas íntegras y con las mismas filas (98 equipos,
  3197 eventos, 194 alertas, 190 días de presencia). El primer ensayo falló porque la ruta de
  la carpeta de pruebas llegaba a 261 caracteres (Windows admite 259): de ahí los nombres más
  cortos y el mensaje que explica una ruta demasiado larga. En la carpeta real son 175.
- **Navegador** sobre una copia de la base: vista previa e importación aplicada, copia manual
  desde Ajustes, sin errores de consola del código nuevo.
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.277.893 bytes,
  `AdministradorLAN-test.exe` 37.279.410) y autotest del recién compilado: OK. En ambos el
  panel es byte a byte el del repositorio y el PYZ lleva 1953 módulos, `db.backup` incluido.
- **Autotest del `.exe` sobre una copia recién tomada de la base real (v5):** `RESULTADO
  SELFTEST: OK`. El ejecutable hizo la copia previa (v5, 98 equipos, 3197 eventos, íntegra) y
  migró la copia a v6; la base real conserva su hash (SHA-256 `b5fe6434025be0e6…`) y en
  `dist\data` no quedó nada más.

### Lo que queda fuera o es una contrapartida, dicho claramente
- **Con el escaneo automático desactivado**, `/api/status` puede seguir yendo algo más lento
  (sin cambios en esta entrega).
- **Las copias de seguridad van en la misma unidad que la base:** protegen de una base dañada
  o de una migración fallida, no de que se estropee el disco. Para eso hay que copiar
  `data\backups\` a otro sitio.
- **En la hoja de Excel** esos valores (teléfonos sin el 0, números largos, fechas) se ven
  alterados aunque la importación no los aplique: lo que se protege es la base, no la vista de
  Excel. Para editarlos, mejor desde el panel.
- Siguen pendientes los puntos de entregas anteriores: ancho de banda por equipo, evidencia
  multicast en la red real y actualización de `data/oui.csv`.

---

## 6.nonies Novena entrega: pruebas profundas de código y de funcionamiento

**Fecha:** 2026-10-07. Rama `auditoria-integral`. Suite: **1289 pruebas en verde** (1086 al
empezar esta entrega).

### Funciones nuevas
- **Olvidar equipos que ya no se ven.** "Olvidar este equipo…" en el detalle y "Equipos que ya
  no se ven" en Ajustes › Datos (7, 30, 90, 180 días o un año; por defecto solo MAC privadas y
  sin nombre, grupo ni notas). Borra el equipo con su historial y conserva sus alertas sin
  equipo. Antes guarda una copia propia (`<base>-olvido-AAAAMMDD-HHMMSS.db`, se conservan 5) y,
  si no puede, no borra nada. No se puede con esta PC, equipos conectados, vigilados o con
  reglas propias o de su grupo, y cada uno dice por qué. El borrado va con el candado del
  guardado del escáner y vuelve a comprobar dentro que el equipo sigue desconectado.
- **Estado de la base** en Ajustes: tamaño, versión del esquema, filas por tabla y "Comprobar
  integridad".

### Cómo se probó
- **Código.** Cobertura de ramas de la suite medida con `coverage`: 83 % al empezar y
  85 % al terminar; los módulos con menos cobertura recibieron pruebas propias
  (`agent/cli.py` del 0 % al 94 %, `agent/npcap_bootstrap.py` del 34 % al
  75 %). Análisis estático con `ruff` (reglas F, E9, B y PLE): ningún fallo real; se
  limpió el código muerto. La suite completa se pasó varias veces con la máquina cargada para
  cazar pruebas intermitentes: apareció una y era una carrera real en la caché de DNS.
- **Funcionamiento.** Cinco probadores independientes, cada uno con su servidor aislado y su
  copia de la base (inventario, datos, acceso y sesión, robustez y rendimiento, código no
  cubierto), y un verificador por área que reprodujo cada hallazgo desde cero: **38 hallazgos,
  37 confirmados**. Se corrigieron en tres frentes aislados (acceso, datos, configuración), cada
  uno con su revisor, que volvió a reproducir los casos y buscó regresiones; las regresiones
  que encontraron también se corrigieron.
- **Navegador.** Las seis secciones a 1440, 1024 y 375 px de ancho sin textos rotos ni
  desbordes; olvidar, limpieza, estado de la base, importación y WebSocket comprobados sobre
  una copia de la base.

### Defectos corregidos (los de más peso)
| Hallazgo | Corrección |
|---|---|
| El freno de contraseñas se saltaba lanzando los intentos en paralelo (28 a 35 contraseñas por tanda en vez de 6) | El intento se reserva antes de comprobar la contraseña |
| El usuario del login se escribía sin escapar en `audit.log`: se podían inventar líneas de auditoría | Una acción por línea; los valores raros van entre comillas |
| Cambiar la contraseña no cortaba los WebSocket abiertos, y cerrar sesión no invalidaba la cookie en el servidor | Sesiones con identificador, lista de revocadas y cierre de sus WebSocket |
| Ninguna comprobación de origen: otra web abierta en el navegador podía lanzar acciones contra la app (sobre todo sin contraseña) | 403 si el `Origin` no es el del propio panel |
| `/api/auth/` seguido de `..` servía el panel sin sesión; rutas NTFS (`::$INDEX_ALLOCATION`) daban 500 | El guardia decide sobre la ruta normalizada; esas rutas dan 404 |
| NaN, Infinity o caracteres sustitutos en un JSON daban 500, y un 422 devolvía el cuerpo entero (uno de 40 MB tardaba 16 s) | 422 sin la entrada y límite de 2 MB por petición |
| Un alias del router con un emoji escapado tumbaba la identificación de todos los equipos | Los pares de sustitutos se juntan |
| Guardar la interfaz enrutada podía dejar `config.ini` sin poder arrancar | Se comprueba el texto antes de escribir, y antes de aplicar la interfaz |
| El detalle contaba solo los últimos 2000 eventos y el timeline perdía sesiones desde 5000 | Todo el historial retenido; el timeline corta por fecha |
| En Excel, `22,80` (puertos) se leía como el decimal 22,8 y las IP como números | Puertos separados por ` / ` e IP como texto |
| Olvidar otro equipo el mismo día sobrescribía la copia previa del anterior | Cada olvido tiene su copia |
| Al marcar alertas, un campo mal escrito las marcaba **todas** como leídas | 422 con campos desconocidos |
| La comprobación de los `?` de Excel en ANSI tenía vuelta atrás exponencial (lo encontró un revisor) | Recorrido lineal: el peor caso tarda 3 ms |
| La caché de DNS alargaba entradas si el callback llegaba tarde (prueba intermitente) | La caducidad se cuenta desde que termina la consulta |
| El inventario por consola escribía en `data\lanmanager.db` aunque `config.ini` dijera otra base | Usa la base de la aplicación |
| El instalador de Npcap no se podía verificar con un apóstrofo en la carpeta temporal | La comilla se escapa como pide PowerShell |
| El índice de Ajustes tapaba el contenido en ventanas de unos 1024 px | Pasa a una fila de enlaces cuando no caben las dos columnas |

Y una veintena más de menor calado en la importación (columnas repetidas, líneas en blanco,
mensajes que decían "coincide" sin coincidir, caracteres que Excel guarda como `?`), en los
nombres de solo espacios, en IPv6 (lanzador y URL del router), en un `HEAD` que daba 404, en
la exportación de presencia (ahora en streaming: 170 MB de memoria en vez de 1,9 GB con 2000
equipos y 366 días) y en el delta del WebSocket tras arrancar.

### Verificación de esta entrega
- **Suite completa en verde:** 1289 pruebas (1086 → 1289).
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.315.899 bytes,
  `AdministradorLAN-test.exe` 37.317.057) y autotest del recién compilado: OK. En ambos el
  panel es byte a byte el del repositorio y el PYZ lleva 1953 módulos.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST:
  OK`, sin errores en el registro; copia previa en v5 íntegra (98 equipos, 3197 eventos) y
  migración a v6. La base real conserva su hash (SHA-256 `b5fe6434025be0e6…`).

### Lo que queda fuera o es una contrapartida, dicho claramente
- **Peticiones al router durante las pruebas.** Al abrir el panel, la aplicación pide en solo
  lectura la página de inicio del router (un GET al puerto 80, guardado 5 minutos) para
  identificarlo; lo hace siempre, también en uso normal. Por eso las pruebas en el navegador
  contra la red real lo provocaron, entre ellas una de un corrector al que se le había pedido
  no tocar el router: sin credenciales y sin cambiar nada.
- **Contrapartidas aceptadas:** la lectura estricta del CSV rechaza archivos escritos a mano con
  un espacio tras una comilla de cierre (con un 422 que dice la línea); la exportación de
  presencia en streaming tarda algo más a cambio de memoria plana, y un fallo de la base a mitad
  deja el archivo cortado; el detalle cuesta en proporción al historial retenido (despreciable
  con 30 días); la marca "(estimado)" del timeline puede faltar en el tramo que cruza el inicio
  de la ventana; cambiar la contraseña también corta un segundo el WebSocket de la propia
  pestaña.
- **Con el escaneo automático desactivado**, `/api/status` puede seguir yendo algo más lento.
- Siguen pendientes los puntos de entregas anteriores: ancho de banda por equipo, evidencia
  multicast en la red real y actualización de `data/oui.csv`.

---

## 6.decies Décima entrega: ver la red entera y las redes virtuales

**Fecha:** 2026-10-16. Rama `auditoria-integral`. Suite: **1401 pruebas en verde** (1289 al
empezar esta entrega).

**El síntoma.** El usuario y un amigo estaban en la misma red, cada uno en su PC, y el panel decía
«2 en línea». El registro del 15-oct lo explica: `directo=0, Windows=2` en 192.168.0.0/24. Npcap
no recibió ni la respuesta del router, y la tabla de vecinos de Windows devolvió dos MAC de su
caché (las dos impresoras a las que la PC había imprimido). Además, «la misma red» puede ser
virtual: en esta PC hay ZeroTier, Radmin VPN, Hamachi y Tailscale, y el escáner las descarta a
propósito.

### Funciones nuevas
- **Plan B cuando Npcap no oye** (`agent/discovery.py`). Si Npcap no oye a nadie, o no oye al
  router de la red, cada IP se pregunta con SendARP de Windows, que pregunta de verdad. Va
  primero el router, luego los equipos ya conocidos y después el resto. Usa 128 hilos daemon,
  15 s de plazo total y como mucho 1024 direcciones. Se descartan las MAC de esta PC.
- **La tabla de vecinos solo cuenta lo confirmado ahora** (Reachable). Stale, Delay y Probe son
  «dudosos»: si Npcap no los oyó, se confirman con SendARP (6 s). La tabla se lee del adaptador
  por el que Windows enruta de verdad (`GetBestInterface`), no del que barre Npcap.
- **Cobertura de cada barrido.** El barrido dice a cuántas direcciones preguntó, cuántas quedaron
  sin preguntar, sin respuesta a tiempo o con la pregunta fallida, y, si quedó a medias, por qué
  (no dio tiempo, red de más de 1024 direcciones, cierre de la app o fallo de Windows, con el
  error). Para el escáner, una red barrida a medias es
  «ciega» (su contrato de siempre): la sesión se cierra como inferida, sin aviso de caída ni
  ausencia contada.
- **`GET /api/network/visibility`.** Dice qué vio el último barrido terminado de cada red física,
  con avisos en palabras: no contestó nadie, solo contesta el router (red que aísla a los
  clientes), Npcap ciego, Npcap sin el router y barrido incompleto.
- **`GET /api/network/virtual`** (`agent/virtual_networks.py`). Tailscale se lee de su propia
  lista: nombre, sistema, en línea, directa o por relé, y última vez visto. Si no está
  conectado, lo dice. ZeroTier, Radmin y Hamachi se leen de la tabla de vecinos de su adaptador,
  sin la puerta virtual ni el nodo 25.0.0.1 de Hamachi (excluido por dirección: supuesto anotado
  en el código). Leer no envía nada a la red. `?check=true` pregunta con SendARP solo a los
  equipos ya conocidos, como mucho 64 por red, con 6 s de plazo total y 15 s de caché. No se
  guarda en la base ni genera alertas.
- **Al cerrar la aplicación** se cortan los barridos en curso (señal de parada). Ya no se espera
  al plazo ni aparece «cannot schedule new futures after interpreter shutdown».

### Cómo se probó
- **Tres revisiones independientes** (Opus, contexto limpio, solo el diff y los criterios). La
  primera demostró 10 fallos con pruebas propias y razonó 3 sospechas. La segunda encontró 1
  fallo medio y 4 leves. La tercera demostró 4 y razonó 1 (una prueba que podía pasar sin probar
  lo que decía). Todos están corregidos y cada uno tiene su prueba. Cada corrección se barrió en
  su familia: el fallo «una pregunta que falla cuenta como comprobada», visto en las redes
  virtuales, estaba también en el SendARP del descubrimiento, y allí acababa en baja.
- **Verificación final del frente entero** (`b0f1bba^..8a54629`) con un Workflow de cuatro
  lentes, cada una con su refutador en contexto limpio:
  - Presencia de extremo a extremo y concurrencia, con Opus.
  - Coherencia de los documentos con el código y solidez de las pruebas, con Sonnet.
  - Resultado: 9 hallazgos y 4 sobreviven a la refutación (1 medio y 3 leves). Los 4 están
    corregidos. La lente de pruebas pasó cinco veces seguidas las siete suites de visión sin
    un fallo.
  - De los refutados queda un endurecimiento: SendARP contaba cualquier código de error como
    «no contesta». Se midió en esta PC antes de cambiarlo: una IP vacía devuelve 67 en 3,2 s,
    con la red o fuera de ella; una sin ruta devuelve 1231 al instante. Ahora 67 y 31 son
    «no contesta» (el 31 no se midió: es lo que documentan las versiones antiguas de Windows),
    y cualquier otro código es una pregunta fallida, que no da bajas.
- **Mutación dirigida.** Se deshizo cada regla o arreglo por separado: 50 mutantes y
  ninguno vivo. En la primera tanda sobrevivieron dos y se les añadió su prueba. Dos eran
  equivalentes: de uno se quitó su código redundante; el otro (la foto que se toma al cortar la
  comprobación virtual) se descartó, porque los hilos nunca tocan lo que se devuelve. Las
  pruebas nuevas de cada revisión se pasaron también contra el código anterior: en la última
  fallan 14 de 19 (las otras 5 guardan conducta que ya era correcta).
- **Red real, por cable** (192.168.0.0/24, sin tocar la configuración): 46 equipos en 7,3 s.
  Con Npcap anulado a propósito, 45 por SendARP en 9,4 s, router incluido (la diferencia es
  esta misma PC). Lectura de las redes virtuales en 0,87 s. Tras la segunda revisión se
  repitió: 51 equipos en 7,2 s, y con Npcap anulado 50 en 9,5 s con la cobertura completa (0
  sin preguntar, 0 sin respuesta). Durante esos 9,5 s el diagnóstico se leyó 19 veces y nunca
  salió vacío: enseñaba el barrido anterior. Con el código final: 53 equipos en 7,4 s (dos
  pasadas, sin dudosos), y con Npcap anulado 51 en 9,5 s con la cobertura completa y 0
  preguntas fallidas. Una pasada intermedia tardó 10,6 s. SUPUESTO, porque su registro no se
  guardó: confirmó dudosos que habían dejado las mediciones anteriores, a 3,2 s cada IP vacía.
- La suite entera neutraliza ahora la tabla de Windows y SendARP (`tests/conftest.py`): un
  barrido falso sin el router activaba el plan B y lanzaba ARP reales desde la máquina.

### Defectos corregidos (los de más peso)
| Hallazgo | Corrección |
|---|---|
| Cualquier MAC de la caché de Windows (Stale) salía «en línea»: así salían las dos impresoras del 15-oct | Solo cuenta Reachable. Los dudosos se confirman preguntando |
| Con Npcap ciego, la app solo veía lo que Windows recordaba | SendARP pregunta IP a IP a toda la subred |
| Con el cable y el Wi-Fi en la misma red, se leía la tabla del adaptador equivocado | `GetBestInterface` |
| Un barrido SendARP sin tiempo para todas las direcciones daba bajas reales, con aviso de vigilado caído, a equipos a los que no se preguntó | La red queda «ciega» para ese barrido |
| Si la tabla o SendARP fallaban con Npcap ciego, la cobertura se daba por completa | Es incompleta hasta que SendARP da su informe |
| Una pregunta de SendARP que lanzaba una excepción, o que devolvía un código de fallo, contaba como «no contesta» y podía dar una baja | Cuenta como fallida y deja la cobertura incompleta |
| Con Npcap ciego, si la tabla de vecinos fallaba (netsh colgado más de 5 s, `arp -a` igual o sin sockets), no se intentaba SendARP, que era lo único que quedaba: el síntoma de partida | Cada paso tiene su propio control de errores: netsh pasa a `arp -a` y, con la tabla rota, SendARP pregunta igual |
| Una respuesta que llegaba justo al vencer el plazo podía dar la cobertura por completa sin ese equipo; si fallaba arrancar un hilo, los ya arrancados seguían preguntando sin plazo y el fallo se explicaba como «cierre de la aplicación» | El corte y las cuentas van en el mismo cerrojo, y el corte se da siempre. «Cierre» solo si la app se está cerrando |
| Los hilos de «Comprobar ahora» no eran daemon: el cierre de la app esperaba unos 3 s por cada IP sin respuesta | Hilos propios daemon, que también cortan al cerrar la app |
| Un barrido incompleto siempre decía «no dio tiempo», aunque fuera un fallo (con «0 sin preguntar y 0 sin respuesta»), el cierre de la app o una red de más de 1024 direcciones. El aviso «Npcap sin el router» decía «se completó» con que SendARP encontrara a uno | Cada barrido guarda su motivo (`plazo`, `limite`, `parada`, `fallo` con su error) y el aviso y el escáner lo dicen con sus cifras. «Se completó» solo si se completó |
| Mientras duraba un barrido (hasta ~25 s), el diagnóstico salía vacío. Con dos redes, la que acababa primero borraba lo que se veía de la otra | Lo que se anota se publica entero al terminar el barrido |
| «Comprobar ahora» sumaba 6 s por red, una tras otra, y bloqueaba las lecturas | Un plazo total para todas. Las lecturas salen de la caché y las comprobaciones simultáneas se unen |
| Quien esperaba una lectura que fallaba recibía «no hay redes», y un fallo al enumerar los adaptadores daba una lista vacía sin explicación | Recibe el error en palabras, también cuando solo fallan los adaptadores |
| La auditoría contaba como comprobados a equipos a los que no dio tiempo a preguntar o cuya pregunta falló | Cuenta solo a los que se preguntó de verdad, y la anota quien comprueba |
| Tailscale: un equipo sin tráfico salía «por relé», la fecha cero de Go llegaba como «año 1» y un Tailscale que no contestaba desaparecía | Corregidos. El tercero se muestra con su error |

### Verificación de esta entrega
- **Suite completa en verde:** 1401 pruebas (1289 → 1401).
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.344.136 bytes,
  `AdministradorLAN-test.exe` 37.342.603) y autotest del recién compilado: OK. En ambos el
  panel es byte a byte el del repositorio, el PYZ lleva 1954 módulos y `agent/discovery.py` y
  `agent/virtual_networks.py` son los de esta entrega.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST:
  OK`. La base real no cambió durante la prueba (SHA-256 `f942f04e567ef90b…` antes y después).
  El único aviso del registro viene del entorno: la interfaz 29 de la red enrutada
  10.1.1.0/24 no estaba disponible, así que no se tocó ninguna ruta.

### Lo que queda fuera o es una contrapartida, dicho claramente
- **El panel de redes virtuales y los avisos de visibilidad no tenían interfaz** al cerrar esta
  entrega. Resuelto en §6.undecies, con el diseño de `/design`.
- **No se midió el caso Wi-Fi del 15-oct:** en esta sesión el Wi-Fi estaba desconectado. El
  plan B se midió anulando Npcap a propósito por cable.
- **Tailscale no estaba conectado** (`NoState`): la lista de sus equipos solo se probó con datos
  de las pruebas. ZeroTier, Radmin y Hamachi no tenían equipos con los que se hubiera hablado.
- **Si la red aísla a los clientes** (Wi-Fi de invitados), ni SendARP ve a los demás. La app lo
  dice, pero no puede evitarlo.
- **Contrapartidas:** con Npcap ciego, el barrido tarda unos 2 s más (9,4 s frente a 7,3 s). Una
  IP que no contesta tiene ocupado su hilo unos 3 s más allá del plazo (3,2 s medido; es un hilo
  daemon).
- **Redes grandes con Npcap ciego.** En 15 s y con 128 hilos caben unas 600 direcciones vacías, a
  3,2 s cada una. Por eso una /23 o mayor con Npcap ciego queda siempre a medias y nunca da bajas
  ni avisos de caída: solo cierres inferidos, y el panel dice «no dio tiempo». Es una decisión
  conservadora (sin cobertura no se prueba ninguna ausencia), no un dato falso. En una /24
  (lo habitual en casa) da tiempo de sobra.
- **No medido: un router con su entrada fijada.** La defensa ARP de la app puede fijar la MAC
  del router con `arp -s`. No se midió si SendARP pregunta de verdad a una IP con entrada fija o
  devuelve la fijada. Si devolviera la fijada, con Npcap ciego el router saldría «en línea» aunque
  no contestara. Medirlo exige un adaptador de laboratorio aislado, porque en la red real del
  usuario no se tocan entradas ARP para probar.

---

## 6.undecies Undécima entrega: el panel de redes virtuales y de visibilidad

**Fecha:** 2026-10-16. Rama `auditoria-integral`, commit `13d8b71`. Suite: **1439 pruebas
en verde** (1401 al empezar esta entrega).

**Qué es.** La interfaz de §6.decies. Se diseñó con `/design` (lienzo «Redes virtuales y
visibilidad», 9 tableros: datos reales en oscuro y claro, con equipos, comprobando, comprobado,
errores y vacíos, caso denso, avisos y móvil) y se implementó en `dashboard/` siguiendo
`diseno-de-interfaces.md`. Encargo y diferencias con el lienzo:
`docs/ENCARGO_DISENO_redes_virtuales.md`.

### Funciones nuevas
- **Análisis › «Redes virtuales de esta PC».** Arriba, la respuesta a la pregunta de la vista:
  «En línea ahora: Omega en Tailscale, …», por su nombre. Debajo, cada red:
  - **Tailscale:** cada equipo con su estado, conexión directa o por relé, y cuándo se le vio.
    Si no está conectado, dice qué hacer según su estado (detenida, sin sesión, en espera del
    administrador, conectando).
  - **ZeroTier, Radmin VPN y Hamachi:** cada equipo que recuerda Windows, con su significado.
  - **«Comprobar ahora»** aparece solo si hay a quién preguntar. Mientras dura, el botón
    conserva su texto y su ancho, y cada fila dice «Preguntando…».
  - **Lo desconocido se distingue de lo negativo:** el punto medio lleno es «no se sabe» y el
    hueco es «fuera de línea».
  - **Las redes sin equipos** se agrupan y explican el porqué una vez.
- **Análisis › «Qué vio el último barrido».** Cuántas direcciones encontró cada método, si
  contestó el router, y los avisos con el texto del servidor.
- **Tarjeta «Red actual».** Un aviso en una línea solo cuando el último barrido de ESA red lo
  justifica: el más grave, con «y N avisos más». «Ver por qué» lleva el foco a la explicación,
  por debajo de la barra fija.
- **Servidor.** La red de Tailscale trae `backend`, su BackendState tal cual, para elegir el
  consejo.

### Cómo se probó
- **Navegador real, sobre una copia recién tomada de la base** (escaneo automático apagado).
  Se lanzó un escaneo manual y una comprobación de verdad. Todo es MEDIDO:
  - **Datos de ese momento:** Tailscale conectado, con Omega en línea y Knee_Socks desconectado
    hace 37 min. «Comprobar ahora» preguntó a los dos equipos ya conocidos y contestaron los
    dos: 10.144.69.40 en ZeroTier y 25.1.90.115 en Hamachi.
  - **Ningún desplazamiento horizontal** a 375, 768, 1280, 2560 y 640 px (zoom al 200 %). A 2560
    px las cuatro columnas cuadran al píxel con su cabecera.
  - **Contraste** de cada texto e icono nuevo, en los dos temas: texto entre 5,01:1 y 17,81:1,
    iconos entre 5,32:1 y 8,67:1.
  - **Teclado de principio a fin:** Tab hasta «Comprobar ahora» y Enter. «Ver por qué» deja el
    foco en el panel, 10 px por debajo de la barra fija.
  - **Consola** sin mensajes y **registro del servidor** sin errores.
- **Fallos que salieron en el navegador y se corrigieron:**
  - Las filas se partían mal con el panel estrecho. Ahora la rejilla depende del ancho del
    panel, con una container query a 720 px.
  - El lector de pantalla se quedaba en «Preguntando…».
  - El foco quedaba bajo la barra fija.
  - El punto hueco con `--off` medía 2,99:1 en claro. En estos paneles usa `--muted-2`; el del
    resto de la app queda como tarea aparte.
- **Revisor en contexto limpio** (Opus), con el diff, las capturas, el lienzo y los criterios:
  7 fallos, 6 demostrados. Todos corregidos:
  - repintar quitaba el foco de un grupo abierto y volvía a anunciar el error;
  - el error de «Qué vio» mandaba a un botón que no lo arregla;
  - tras cambiar de red, la tarjeta enseñaba el aviso de la anterior;
  - se daba el mismo consejo en todos los estados de Tailscale;
  - una lectura podía pisar el resultado de «Comprobar ahora»;
  - con más de 64 equipos, las cuentas no cuadraban;
  - dos redes ZeroTier repetían el `id` y se mezclaban en el resumen.
- **Pruebas:** 38 nuevas en `tests/test_panel_redes_virtuales.py`. Ejecutan el `app.js` real con
  el arnés de node, con las respuestas reales del 16-oct y las de las pruebas del servidor.
  **Mutación dirigida:** 29 mutantes y ninguno vivo; 12 de ellos deshacen uno a uno los arreglos
  del revisor.

### Verificación de esta entrega
- **Suite completa en verde:** 1439 pruebas (1401 → 1439).
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.353.213 bytes,
  `AdministradorLAN-test.exe` 37.354.572) y autotest del recién compilado: OK. En ambos el panel
  (6 archivos) es byte a byte el del repositorio, y `agent/virtual_networks.py` trae `backend`.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST:
  OK`. La base real no cambió (SHA-256 `f942f04e567ef90b…` antes y después). El único aviso,
  del entorno: la interfaz 29 de la red enrutada no estaba, así que no se tocó ninguna ruta.

### Lo que queda fuera, dicho claramente
- **En el móvil no hay aviso en la tarjeta**, porque la tarjeta «Red actual» ya se ocultaba por
  debajo de 860 px. El aviso se ve en Análisis.
- **El punto hueco del resto de la app** (lista de dispositivos) sigue con `--off`, a 2,99:1 en
  claro. Queda como tarea aparte.
- **Los estados de error, el caso denso y Tailscale en espera** se comprobaron en el navegador
  con datos inyectados: no se pueden provocar sin romper algo de verdad.

---

## 6.duodecies Duodécima entrega: contraste de «fuera de línea» y hallazgos del uso real

**Fecha:** 2026-10-20. Rama `auditoria-integral`, commits `0e85169` (medida y encargo) y
`59444b0` (valor aplicado). Suite: **1446 pruebas en verde** (1439 al empezar esta entrega).

### Contraste de «fuera de línea» (`--off`)
- **Problema, MEDIDO el 16-oct en el navegador real:** el punto hueco de «fuera de línea», el
  punto neutro, las sesiones y las barras atenuadas no llegaban a 3:1 (WCAG 1.4.11). En claro,
  2,99:1 sobre blanco; en oscuro, 2,56:1 sobre el carril de las barras.
- **Arreglo:** `/design` eligió los valores recomendados del encargo
  (`docs/ENCARGO_DISENO_contraste_fuera_de_linea.md`): `#6b7788` en oscuro y `#7b8594` en claro,
  en los tres bloques de tema de `dashboard/styles.css`. Sobra el parche local del panel de
  redes virtuales (`--muted-2` en el hueco) y se quita.
- **Pruebas:** `tests/test_contraste_fuera_de_linea.py` (7) deja de ser `xfail`. Exige 3:1 en los
  cinco fondos de cada tema, y que «fuera de línea» siga más apagado que el texto secundario.
- **MEDIDO después, en el navegador real con una copia de la base:** lista, punto neutro, sesiones
  y redes virtuales, 3,81:1 en oscuro y 3,73:1 en claro. Barras atenuadas, 3,22:1 y 3,30:1.

### Verificación de esta entrega
- **Suite completa en verde:** 1446 pruebas (`pytest --co`: 1446 recogidas).
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.354.250 bytes,
  `AdministradorLAN-test.exe` 37.354.259) y autotest del recién compilado: OK. En ambos, el panel
  (6 archivos) es byte a byte el del repositorio, y su `styles.css` lleva el `--off` nuevo.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST:
  OK`. La base real no cambió (SHA-256 `b41ff3968060ef43…` antes y después).
- **Entrega (§11 de las instrucciones globales), comprobada:** el `.exe` lleva su logo
  (`build_assets/app.ico`, de 16 a 256 px, por `icon=` en `AdministradorLAN.spec:80`). El acceso
  directo de la raíz apunta a `dist\AdministradorLAN.exe`, y la carpeta lleva `icono.ico` +
  `desktop.ini`, excluidos en `.git/info/exclude`.

### Hallazgos del uso real del 17-oct (diagnóstico, sin arreglar)
Salen de los registros reales (`dist/logs/app.log*`, de 17:26 a 23:40, Wi-Fi 192.168.12.0/24) y
de una copia de la base, ambos solo leídos.

**H1 · El escáner lee como respuestas los paquetes del propio bloqueo · ALTO**
- **MEDIDO, efecto en el bloqueo:** la regla 23 bloquea el grupo «Telefonos» sin horario. Aun así,
  el bloqueo de sus cuatro móviles en esa red (.31, .38, .39 y .41) se puso 152 a 167 veces y se
  quitó 151 a 166 veces en 6,2 h. Es decir, cada 2–3 minutos, y estuvo puesto entre el 72,6 % y
  el 78,6 % del tiempo. Los 636 avisos «Reglas pendientes de aplicar» del día salen de ahí: la
  lista cambia en cada ciclo (`agent/rule_enforcer.py:366`).
- **MEDIDO, efecto en la vigilancia:** la red entró 98 veces en «no observada (el gateway
  192.168.12.1 no contestó)». En esos ciclos no se confirman bajas ni se avisan caídas. Cada
  entrada coincide al segundo con un `ip_changed 192.168.12.1 -> 192.168.12.45` de **esta PC**
  (equipo 39, MAC `B8:F7:75:D0:6C:DB`, que es su tarjeta Wi-Fi). Ese día hubo 190 cambios así, y
  antes, uno. La app también dio por «cambio de router» a esta PC
  (`1C:E6:39:D0:01:4E -> B8:F7:75:D0:6C:DB`) y anotó su MAC como gateway de la red
  (`device_networks`). El panel la enseñaba como «cmcc.wifi · Este equipo» en 192.168.12.1.
- **Mecanismo en el código:**
  - Mientras hay un bloqueo, esta PC envía paquetes con la IP del router y con la del móvil, y
    los firma con su propia MAC (`agent/arp_cutter.py:460-476`).
  - `arp_scan_subnet` acepta toda respuesta que case con la pregunta y no descarta las de una
    MAC propia (`agent/discovery.py:196-210`). MEDIDO sin red, con scapy en memoria: un paquete
    propio de esos «contesta» a la pregunta por el router y a la pregunta por el móvil.
  - Después, `by_ip` se queda con una entrada por IP (`agent/discovery.py:804`), y la mezcla por
    MAC con la primera de cada MAC (`agent/discovery.py:901`).
  - Así, en un ciclo esta PC aparece en la IP del router. En otro se queda con su IP real, y la
    del router desaparece del barrido: falla el canario (`agent/scanner_service.py:1330-1346`).
    Lo mismo le pasa a la IP de cada móvil bloqueado.
  - Su `last_seen` envejece, y a los 90 s (`online_ttl`) el bloqueo se retira por «no está en
    línea» (`agent/rule_enforcer.py:292`). El móvil vuelve a verse y se vuelve a bloquear.
  - La defensa anti-suplantación ya descarta esas MAC (`claimed_local_macs`,
    `agent/arp_cutter.py:577`, usado en `agent/arp_defense.py:80`); el descubrimiento no.
- **SUPUESTO, sin medir:** que Npcap le entrega a `srp` los paquetes que envía la propia PC. Es lo
  único que explica la MAC propia en la IP del router. Tampoco está medido si los móviles
  recuperan internet en cada hueco: eso se ve en el móvil, no en la PC.
- **Arreglo propuesto, sin aplicar:** que el barrido descarte las respuestas cuya MAC sea de esta
  PC (`_local_macs()` más `all_claimed_local_macs()`), con una prueba que falle antes. Además,
  que una IP con dos MAC no tape a la otra en `by_ip`.

**H2 · Errores esperados registrados como fallos · BAJO**
- **MEDIDO:** a las 20:17:08–09 hubo 4 «No se pudo iniciar el bloqueo ARP» («no pertenece a una
  LAN física activa») y 5 «Fallo al mantener el bloqueo ARP», el último a las 20:52:54. Llegaron
  con traza completa justo cuando la Wi-Fi se iba: «Cambio de red detectado» a las 20:16:58, y la
  PC estuvo suspendida 2145 s. El comportamiento es el correcto (no bloquea fuera de su red),
  pero se registra como `ERROR` con traza (`agent/arp_cutter.py:457` y `:486`).

### Lo que queda fuera, dicho claramente
- H1 y H2 están diagnosticados, no arreglados: esperan la decisión del dueño. (Se arreglaron
  en la §6.terdecies.)
- **Sin medir todavía:** un router con la tabla ARP fija frente a SendARP, Tailscale con
  comprobación real de sus equipos, y redes /23 o mayores con Npcap ciego.

---

## 6.terdecies Decimotercera entrega: H1/H2 corregidos y la identificación a fondo

**Fecha:** 2026-10-20. Rama `auditoria-integral`, commits `b237ce1` (H1/H2) …`aa14f5d`.
Suite: **1551 pruebas en verde** (1446 → 1551). Guía: el plan en
`scratchpad/ident/informes/05-plan.md` (entendimiento, medida e investigación por agentes).

**Qué es.** El dueño pidió «arregla todo lo que debas arreglar y mejora de manera enfermiza la
identificación y su utilidad». Se arreglaron los dos hallazgos del uso real (§6.duodecies) y se
rehízo la identificación de equipos función por función, midiendo sobre una copia de la base real.

### Arreglos
- **H1 (alto) · los ecos del propio bloqueo (`b237ce1`).** Mientras un bloqueo está activo, esta
  PC envía paquetes con la IP del router y la del equipo bloqueado, firmados con su MAC; el barrido
  los leía como respuestas. Uso real del 17-oct: la red quedó 98 veces «sin observar» y el bloqueo
  de los cuatro móviles se quitó y puso ~165 veces en 6,2 h. `discovery.macs_propias()` une las
  MAC de los adaptadores y las de un bloqueo activo; `_sin_ecos_propios()` las descarta del barrido
  (directo y vecinos) salvo en la propia IP; el escáner nunca toma a esta PC como gateway ni como
  canario, y una red anotada con una MAC propia se lee como «sin anotar».
- **H2 (bajo) · ruido de registro (`b237ce1`).** Al irse la Wi-Fi, negarse a bloquear fuera de la
  LAN se registraba como `ERROR` con traza. `_red_presente()` distingue «la red se fue» (INFO sin
  traza) de un fallo real (sigue `ERROR`).

### Identificación (plan de 17 mejoras; aquí lo offline y probado)
- **Fabricante por prefijo de longitud variable (`4610382`).** `oui.py` busca 36→28→24 bits con la
  base que ya trae scapy (sin descargar nada); la etiqueta genérica «IEEE Registration Authority»
  deja de mostrarse como fabricante. MEDIDO: en esta base real gana 0 equipos (los 10 OUI que
  faltan tampoco están en scapy); queda listo para cuando aparezca un bloque MA-M/MA-S.
- **Reglas de tipo honestas y más amplias (`d73f4d4`).** D1: «epson»/«brother» como palabra
  («Brothers-Laptop» ya no es impresora). D6: etiquetas de fabricante que no afirman un tipo
  («Google (móvil/Chromecast/Nest)», «Amazon…», «Microsoft…», Intel/Realtek = «tarjeta de red»).
  Reglas nuevas: móviles por modelo, TV por marca, Mac mini/Studio, Chromebook, Linux, consolas,
  NAS, mesh, impresoras y cámaras. D8: la regla de cámara miraba el puerto 8000 pero nunca se
  sondeaba (rama muerta); ahora 8000 (SDK de cámaras Hikvision) está entre los puertos que se
  sondean, así que RTSP 554 + 8000 ya identifica una cámara. Lo encontró el revisor en contexto
  limpio: la primera versión quitaba el 8000 de la regla, que perdía ese caso.
- **Motor: «Esta PC» y el router (`5f2d027`).** Una MAC propia (o su variante de bit local) se
  reconoce como «Esta PC» (99) y no se sondea; el router aporta «Puerta de enlace de la red» (80),
  que gana al fabricante de su web (60). MEDIDO en la copia: ids 20/39/135 → «Esta PC» (antes «PC /
  Servidor Windows»; id 39 cargaba el Huawei V175 del router por compartir IP), id 101 → «Router /
  Gateway».
- **Esquema v7 (`7c85c18`):** `devices.custom_type/owner/trust` y la tabla `device_anchors`.
  Aditivo, idempotente, con copia previa.
- **API que explica, corrige y adopta (`5fdfde8`).** `PATCH` acepta tipo, dueño y confianza;
  `DeviceOut` trae `effective_type`, `name_source`, `identity_summary`, `unknown_reason` y
  `next_step`; `agent/identity_explain.py` los calcula en lenguaje llano. `POST …/adopt?from_id=`
  copia la etiqueta de otro registro solo si «mismo equipo» los une con confianza ≥ 85 (si no,
  409): resuelve el dolor medido de reescribir «IPHONE \<persona\>» en cada rotación de MAC.
- **Avisos con nombre entendible (`39cd404`).** El aviso de equipo nuevo usa marca corta y tipo, no
  la razón social entera ni «MAC aleatoria / localmente administrada».
- **mDNS ampliado y escucha pasiva de DHCP (`aa14f5d`).** 11 tipos mDNS nuevos y claves TXT en
  minúsculas (misma pregunta multicast). `agent/passive_listener.py`: oye sin enviar nada lo que
  cada equipo dice al pedir IP (nombre de Windows, versión de Android, Xbox); **nace apagada**
  (`scan.passive_dhcp`) y guarda anclas por MAC. Es lo que más puede recuperar en móviles de MAC
  privada.

### Verificación
- **Suite completa:** 1551 pruebas en verde (`pytest --co`: 1551). Primero la prueba que falla,
  después el arreglo; mutación dirigida en cada frente (OUI, reglas, motor, API, escucha pasiva).
  Se hizo **determinista** la prueba de paralelismo SSDP (medía por reloj y fallaba bajo carga;
  ahora comprueba el solapamiento real de las descargas).
- **MEDIDO sobre una copia de la base real** (reclasificación sin red): 6 tipos se corrigen (5 de
  los 41 recientes): ids 20/39/135 = «Esta PC», id 101 = «Router / Gateway», id 114 = etiqueta
  Amazon honesta, id 122 = tarjeta Intel honesta. Las demás ganancias (nombres por texto, mDNS,
  DHCP) aparecen al escanear en vivo.
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.384.761 bytes) y autotest
  del recién compilado: OK. En ambos, el panel es byte a byte el del repositorio y están dentro
  `agent/passive_listener`, `agent/identity_explain` y `db/anchors`.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST: OK`.
  La base real no cambió (SHA-256 `b41ff3968060ef43…` antes y después).

### Lo que queda fuera, dicho claramente
- **Interfaz (frente U):** toda interfaz pasa por `/design`, que solo lanza el dueño. El material
  está en `docs/ENCARGO_DISENO_identificacion.md` con la orden exacta para pegar. El servidor ya
  entrega los campos nuevos; el panel aún no los enseña.
- **Descarga del IEEE (M8), PENDIENTE DE PERMISO:** refrescar `data/oui.csv` desde la IEEE
  (MA-L/MA-M/MA-S) recuperaría hasta 8 de los 10 OUI sin fabricante. Sale a internet, así que no se
  hace sin que el dueño lo autorice.
- **SUPUESTO hasta medir en la red real:** cuántos móviles mandan opción 12/60 de DHCP y cuánto
  gana la identificación con 24 h de escucha pasiva; si los iPhone contestan al PTR inverso mDNS.
  El código de red está probado por parseo, no con tráfico real.

## 6.quaterdecies Decimocuarta entrega: el panel enseña y deja corregir la identidad

**Fecha:** 2026-10-20. Rama `auditoria-integral`, commits `4efd9f2` (servidor de identidad),
`14e54de` (caché del panel), `2ca3fbb` (panel) y el de esta bitácora. El dueño aprobó el lienzo de `/design`
(«Identidad de cada equipo», 11 tableros, https://claude.ai/artifact/A3WWZZGBdwJ9MqtpsgvNcr) y
pidió «dale con lo que falta y compila el exe». Encargo: `docs/ENCARGO_DISENO_identificacion.md`.

### Lo que ve el dueño
- **De dónde sale cada nombre**, en la lista, las tarjetas, el detalle y las alertas: señal (lo vio
  en la red), lápiz (lo escribiste tú) o la etiqueta discontinua «deducido» (solo lo supone por el
  fabricante), con su leyenda. «Sin identificar» lleva un aro en vez de icono relleno, y «MAC
  privada» se explica al pasar el ratón, al enfocar o al tocar.
- **Pestaña Identidad en cuatro estados** (los decide el servidor con `unknown_reason`): lo vio en
  la red, lo eligió el dueño, conjetura («Podría ser…») con «por qué no está claro y qué hacer», o
  «No sabemos qué es» con «Cómo averiguarlo» (apagar el Wi-Fi, buscar la IP en el router, activar
  la escucha de DHCP si está apagada). Cada dato dice de dónde sale («del DNS de la red», «supuesto
  por su fabricante») y las evidencias se agrupan en «Lo vio en la red / Lo deduce / Lo escribiste
  tú». Fuera de línea no se ofrece identificar.
- **«¿Conoces este equipo?»** en el detalle (cuatro respuestas de un clic; «No lo conozco» ofrece
  vigilar o bloquear) y en cada equipo de las alertas de equipo nuevo, con «Deshacer». Segmento
  **«Por revisar»** (vistos en 30 días, sin confianza, nunca esta PC) y filtro **«De quién»**.
- **«Parece el mismo equipo»**: con coincidencia alta (≥ 85, la misma que exige el servidor) copia
  de un clic el nombre, grupo, dueño, confianza, notas y tipo del otro registro; con media solo lo
  enseña; si el servidor lo rechaza (409) enseña su motivo; «Deshacer» devuelve los seis campos.
- **Editor**: tipo propio («Automático: lo detectado» o uno de la lista; manda sobre lo detectado y
  no cambia el nombre), dueño con sugerencias, confianza, aviso de nombre repetido con el número
  real («18 equipos ya se llaman “Telefono X”») y sugerencias de nombre que no se inventan nada
  (registro gemelo, nombre anunciado, DNS, modelo).

### Arreglos que salieron al implementarlo
- **Un tipo elegido por el dueño ya identifica.** Elegir «Cámara» sin poner nombre dejaba el
  equipo en «Sin identificar» pidiendo un nombre: `unknown_reason` no miraba `custom_type`.
  Prueba que fallaba primero en `test_identidad_explicacion.py` y en la API.
- **El navegador ejecutaba un `app.js` viejo con el `index.html` nuevo** (MEDIDO en el navegador
  del panel: 258 KB servidos desde caché, 0 bytes transferidos, faltaban las funciones nuevas). Los
  estáticos salían sin `Cache-Control` y la caché heurística los reutilizaba sin preguntar. Ahora
  salen con `no-cache`, y `index.html`/`login.html` piden cada recurso con la huella de su
  contenido (`app.js?v=…`), así que tras actualizar el exe no puede correr la versión anterior. La
  portada ignora `If-None-Match`/`If-Modified-Since` (su HTML no es el del disco: un 304 dejaba al
  navegador con el HTML viejo; reproducido en una prueba antes de arreglarlo).

### Lo que encontró el revisor en contexto limpio (corregido, cada uno con su prueba primero)
- **Media · adoptar borraba datos del equipo actual** (MEDIDO por el revisor): el servidor copiaba
  también los campos VACÍOS del origen, así que adoptar desde un registro que solo tenía «Es mío»
  borraba el nombre y las notas del destino. Ahora solo se copia lo que el origen tiene; el panel
  solo ofrece copiar desde un registro con nombre puesto, avisa «Sustituye su nombre actual, «X»»,
  nombra el tipo entre lo que se copia y ofrece deshacer también en la barra (sobrevive a cambiar de
  equipo).
- **Bajas:** la sugerencia del registro gemelo avisaba de «nombre repetido» (los gemelos ya no
  cuentan); un equipo identificado pero sin conexión ofrecía «Identificar de nuevo»; «no anuncia
  nada» salía en MAC privadas que sí anuncian servicios (ahora lo decide `unknown_reason`); las filas
  de Alertas habían perdido la etiqueta «Nueva»; un fallo pasajero al adoptar no dejaba reintentar
  (un 409 sigue sin ofrecerlo); una prueba del editor no veía las opciones de confianza (ahora sí).
- **Contrato servidor/panel:** `categoria()` (título de una MAC privada) y `classify()` (icono)
  usaban patrones distintos («Game console», «TP-Link AP», «AirTunes»). Mismos patrones y orden, y
  una prueba que compara ambos sobre las 140 etiquetas de tipo del motor.
- **Mutación dirigida de estos arreglos:** 10 mutantes, los 10 mueren.
- **Segunda ronda (verificador adversarial en contexto limpio sobre los arreglos):** confirmó los
  8 y midió regresiones del nuevo «deshacer» de la adopción: devolvía los seis campos aunque la
  adopción cambiara menos, así que borraba lo que el dueño tocó DESPUÉS (marcar «Es mío», poner
  dueño o notas), y la barra y la caja podían deshacer dos veces. Ahora se revierten solo los
  campos que la adopción cambió y que siguen con el valor copiado, la caja y la barra llaman a la
  misma reversión (actúa una sola vez, también con dos clics simultáneos) y la caja solo cierra la
  barra si es la suya. Además: adoptar sin nada que copiar lo dice («No había nada que copiar») y no
  ofrece deshacer; en el detalle de una alerta de equipos nuevos «y N más» cuenta equipos, no
  avisos. 6 mutantes nuevos, los 6 mueren. MEDIDO en el navegador: adoptar → marcar «Es mío» →
  deshacer devuelve nombre, grupo y dueño y conserva «Es mío».
- **Tercera ronda (otro verificador en contexto limpio):** confirmó R1–R6 medidos (también XSS en
  los textos nuevos) y halló cinco fallos bajos o muy bajos, corregidos: si deshacer desde la barra
  falla con el detalle en otro equipo, la barra vuelve a ofrecerse; si ya no queda nada que revertir
  se dice «No había nada que deshacer» (en la caja y en la barra) en vez de «devuelta»; «antes» se
  lee del servidor justo antes de adoptar (otra pestaña pudo cambiarlo); dos clics a la vez esperan
  la misma respuesta; las alertas deduplican por equipo aunque el inventario no haya llegado.
  6 mutantes, los 6 mueren. Las rondas bajaron de gravedad (media → baja → muy baja): se cerró el
  bucle aquí.

### Verificación de esta entrega
- **Pruebas nuevas:** `tests/test_panel_identidad.py` (arnés de Node con el `app.js` real:
  los cuatro estados, adoptar/deshacer/409, editor, aviso de nombre, sugerencias, «Por revisar»,
  marcas de origen, alertas, estilos que distinguen por forma) y 3 de transporte (no-cache, huella,
  sin 304 a un HTML viejo). **Mutación dirigida:** 7 mutantes en el panel (umbral de adopción,
  deshacer parcial, borrar la confianza sin opción, esta PC «por revisar», escucha siempre
  propuesta, «del» sin contraer, «Lo escribiste tú» siempre visible): los 7 mueren.
- **En el navegador, sobre una copia recién tomada de la base real** (la real sin cambios por
  SHA-256; en la copia, reglas y bloqueos desactivados; servidor sin administrador ni escaneo):
  estados de identidad, adoptar y deshacer de punta a punta, editor, alertas («Es mío», «Deshacer»,
  «No lo conozco» abre el equipo), explicación de «MAC privada», móvil 375 px en claro, y sin
  desbordes a 640 (equivale a 200 % en 1280), 768, 1280 y 2560 con detalle, editor y alertas
  abiertos. Consola sin errores propios.
- **Suite completa:** 1602 pruebas en verde (1551 → 1602): 38 del panel de identidad, 3 de
  transporte, el resto de servidor (explicación, API de adopción, contrato de categorías).
- **Ejecutables reconstruidos** con `build.bat` (`AdministradorLAN.exe` 37.403.905 bytes,
  20-oct 18:42) y autotest del recién compilado: OK. `tools\verify_bundle.py` (nuevo): en ambos el
  panel es byte a byte el del repositorio y están los módulos tocados.
- **Autotest del `.exe` sobre una copia recién tomada de la base real:** `RESULTADO SELFTEST: OK`;
  la base real no cambió (SHA-256 `b41ff3968060ef43…` antes y después).

### Lo que queda fuera, dicho claramente
- **Seguimiento (sin tocar):** «NAS / Servidor» se pinta como computadora en el panel y en el
  título, porque «servidor» se mira antes que «nas» (`dashboard/app.js` `classify`, mismo orden en
  `identity_explain._CATEGORIAS`). Cambiar el orden haría que un PC con SMB pase a NAS; pide su
  propio cambio con pruebas. Igual «Apple / AirPlay» (que `identity_service` pone a todo lo que
  anuncia AirPlay, Macs incluidos) y «AirTunes speaker» se ven como TV: ya pasaba en el panel; al
  alinear el título con el icono, el título lo hereda (medido por el verificador).
- **Verificación visual:** las capturas del panel del navegador se recortan a unos 690 px de
  ancho; a 1280 y 2560 se midió por JS (sin desbordes) y el detalle se capturó desplazándolo.
- **El dueño aún no lo ha visto en su red:** sin escaneo en el servidor de pruebas, los estados
  «en línea» se forzaron en la copia; los motivos reales (`mac_privada_sin_senales`,
  `no_responde`…) se verán con el exe nuevo escaneando.

## 6.quindecies Decimoquinta entrega: si la red sirve, quién está, qué está abierto (22-dic-2026)

**Qué es:** la app sabía quién está en la red, no si la red funciona ni si algo está expuesto. **Pedido del dueño:**
perfeccionar las funciones, añadir las que traen las aplicaciones parecidas, mejorar la lógica y la identificación, y
detectar puertos abiertos para repararlos a mano. **Estado:** terminada en el servidor; de las pantallas nuevas falta el
lienzo (`docs/ENCARGO_DISENO_pantallas_nuevas.md`). El porqué completo de cada punto está en su commit.

| Commit | Qué |
|---|---|
| `9cbc8e8` | Vigilancia de internet por capas (PC, router, internet, nombres) y lectura del Wi‑Fi. Esquema v8 |
| `4691954` | Montadas en la app: cortes con causa, velocidad con historial, ajustes desde la API, abrir con Windows |
| `5b594eb` | Vigilados por estado y no por transición; «no se sabe» frente a «sin conexión»; pausar y editar reglas |
| `fdd2b2e` | Identificación: aparatos de Apple por su identificador, NAS, 475 fabricantes más |
| `38161fb` | Quién está en casa, revisión de seguridad, resumen del día, «¿qué le pasa?», router por UPnP |
| `b67c67d` | Panel: tercer estado, ausencias con duración, reglas que se pausan |
| `bcb38b7` | Pruebas para los 13 mutantes que sobrevivían |
| `c8e12a5` | Reglas imposibles, eventos legibles y textos claros |
| `965ef1f` | Mediciones viejas y huecos antiguos, vistos en el navegador |
| `68b5e2d` | 15 fallos del motor (revisión en contexto limpio) |
| `398dbe1` | 14 fallos del panel y la API (otra revisión en contexto limpio) |
| `a093497` | La clave que firma las sesiones deja de estar en claro |
| `44381b3` | Revisión visual: 21 hallazgos, arreglados los que no piden rediseño |
| `93f53a0` | El resumen del día ya no cuenta como crítica la confusión con esta PC |
| `a022255` | Volver a una copia y salir de una contraseña olvidada |
| `9e8779b` | Revisión de puertos |
| `b579b90`, `81fb533` | Botón para revisar un equipo a mano en su ficha, y lo que salió al verlo en el navegador |
| `c4a7dc9` | El autotest del `.exe` ya no sale a internet |
| `06a18ea`, `181c59a` | Copias: volver con la base dañada, a medias, vacía u ocupada, sin perder la copia elegida |
| `fd9600d`, `ae1e3d8` | Puertos: lo automático no sale de las redes ni de los equipos revisados; cada comprobación en su ficha. Esquema v9 |
| `f5f57f1` | Fabricantes: las tres listas oficiales de la IEEE del 22-dic, con los bloques de 28 y 36 bits |
| `d2ce34d` | Datos inventados donde había equipos reales de la casa, en pruebas y documentos |
| `73d910c` | Los motivos de «no se pudo mirar esa red», sin jerga |
| `3334999` | Puertos: 19 fallos de la segunda revisión en contexto limpio |
| `76fc51f` | El CI pasa a Windows |

### Revisión de puertos: decisiones que no se ven en el código
- **Qué hace y qué no:** abre y cierra la conexión y lee el saludo que llega solo. No prueba contraseñas ni busca
  fallos: dice qué puerta está abierta, no que se pueda forzar. Solo TCP: un servicio UDP no sale.
- **78 puertos por equipo y no 65 535:** los que importan en una casa. Los 65 535 se piden a mano y de uno en uno.
- **Esta PC no se revisa a sí misma:** desde dentro, su cortafuegos no actúa y saldrían abiertos puertos que los demás
  no ven.
- **Automática apagada y solo para lo registrado a mano:** decisión del dueño.

### Se nota al abrir esta versión
- Hay que volver a entrar una vez (la clave de sesiones se cambia sola).
- La vigilancia de internet nace encendida: dos conexiones mínimas cada 30 s. Se apaga en las preferencias.
- Al identificar se miran 5 puertos más por equipo (21, 23, 5555, 5900, 37777).
- Un vigilado que ya faltaba al abrir avisa pasados 10 minutos.
- Nacen apagados: resumen diario, consumo del router, velocidad programada y revisión de puertos semanal.
- La espera para dar a alguien por ido no puede ser menor que el intervalo de búsqueda más 30 s.

### Verificación
- **Suite completa:** 2175 pruebas en verde sobre `c4a7dc9` (1602 → 2175).
- **Suite completa al cerrar:** 2349 pruebas en verde.
- **Navegador, sobre una copia de la base real:** revisar, parar, resultado, «Ya lo cerré», equipo callado y apagado;
  a 1280 px en oscuro y a 375 px en claro, sin desbordes.
- **Ejecutable publicado** (`AdministradorLAN.exe`, 37.909.085 bytes, 22-dic 15:42, código de `3690680`, SHA-256
  `d387d20d7c4c8365…`, Release `v2.1.0`): `tools\verify_bundle.py` (panel idéntico y 15 módulos nuevos), autotest y
  Defender sin avisos, y ningún dato personal dentro. El de prueba abrió una copia recién tomada de la base real:
  esquema 6 → 9, integridad correcta y ninguna medición de internet. Los eventos pasan de 884 a 909: son las 25
  desconexiones que quedaron sin anotar al cerrar en octubre, cada una con la hora en que se vio al equipo por última vez.
- **La base real no cambió** (SHA-256 `b41ff3968060ef43…` antes y después).
- **Revisión en contexto limpio, dos rondas.** La primera dio 15 fallos en puertos y copias. Con ellos arreglados, tres
  revisores nuevos dieron otros 27 (8 en copias, 9 en red, 10 en panel). Arreglados los 42, cada uno con su prueba
  primero; las reproducciones de los revisores dan ahora lo correcto.
- **Mutación dirigida de lo arreglado:** 85 mutantes, ninguno vivo al terminar.
- **En la red real del dueño** (22-dic-2026, con su permiso, sobre una copia de la base y sin poder bloquear a nadie):
  escaneo en 20,5 s con todos los equipos en línea y su fabricante; vigilancia de internet, router y nombres en verde;
  Wi‑Fi leído; y revisión de puertos de 13 equipos conocidos, de 3 a 13 s cada uno, todos contestaron y ninguna falló.
  La base real no cambió. Lo que salió de cada aparato no se escribe aquí: el repositorio es público.

### Lo que queda fuera, dicho claramente
- **Sin probar en la red real:** el UPnP del router del dueño, un corte de internet de verdad ni la revisión completa
  de 65 535 puertos.
- **Pantallas:** Internet, Wi‑Fi, Seguridad, En casa, copias y ajustes tienen API y no pantalla.
- **Mismo rango, misma IP de esta PC y otro router, en menos de un escaneo:** las rutas solo se releen cuando cambian
  las IP de los adaptadores (`interfaces._refresh_if_network_changed`). Lo para igualmente la MAC del router si
  comparte dirección; con otra dirección, tarda hasta que Windows suelta la IP. No visto nunca.

### 2.1.1: los análisis de GitHub en verde (22-dic-2026)
Al subir la 2.1.0 fallaron las pruebas en Windows y el «Quality Gate» de SonarCloud (91 avisos).
- **Volver a una copia no funcionaba con Python 3.11** (`sqlite3.Connection.setconfig` es de 3.12). Ahora ahí se abre en
  solo lectura, que tampoco vuelca el `-wal` al cerrar (`db/backup.py`, `_guardar_la_de_hoy`). El `.exe` lleva 3.13 y
  nunca tuvo el fallo.
- **`DeviceMetricRepository.series` descartaba la medida del mismo instante** en que se pide.
- **Pruebas que dependían del reloj:** cinco. Se encontraron corriendo la suite con un reloj de 50 ms, no por azar.
- **72 llamadas asíncronas** marcadas con `void`: ya capturaban sus errores.
- **La copia a la que se vuelve y el router que se da por bueno** salen de lo que hay en esta PC, no del texto de la
  petición; los tramos del consumo tienen tope. Los valores raros ya se rechazaban antes: es una segunda barrera.
- **Ocho líneas con `NOSONAR(regla) motivo`**: ahí la regla no aplica. Con dos puntos detrás, que es como se escribió
  primero, el analizador no lo respeta.
- Verificación: 2415 pruebas en verde, también con el reloj de 50 ms, y 4 mutantes, ninguno vivo. SonarCloud sobre
  `447fcfe`: puerta en verde, 0 fallos y 0 vulnerabilidades.
- **Ejecutable publicado** (`AdministradorLAN.exe`, 37.910.055 bytes, 22-dic 16:10, SHA-256 `ff258b6a2519b7a1…`, Release
  `v2.1.1`): sus 70 módulos son iguales a los de `447fcfe`, panel idéntico, autotest y Defender sin avisos, y ningún dato
  personal dentro. El de prueba abrió una copia de la base real: esquema 6 → 9 e integridad correcta.

---

## 6.sexdecies Decimosexta entrega: las pantallas del lienzo «El hilo» (22-dic-2026)

**Qué es:** la decimoquinta entrega dejó el servidor sabiendo si internet va, quién está y qué está abierto; el panel
casi no lo enseñaba. **Pedido del dueño:** aprobó el lienzo (dirección A, «El hilo») y que la portada nazca animada.
**Estado:** ver la tabla. El porqué completo de cada punto está en su commit.

### El servidor

| Commit | Qué |
|---|---|
| `d1bfe0b` | Ajustes con sus límites a la vista, «Cerrar y abrir ahora», «Ver desde el móvil», copias que dicen qué les pasa, lote con confianza y dueño (y lo de antes, para deshacer), identidad en llano |
| `25ca0c6` | Internet: «va lento o a ratos», tramos, siete días, velocidad por pasos; En casa con horas y motivos; «¿Qué le pasa?» paso a paso |
| `3394e3c` | Puertos y seguridad en palabras, riesgos iguales juntos, una sola cuenta de «por revisar», «Qué cambió» con su riesgo de ahora |
| `2802482` | Una sola forma de decir la hora con palabras |
| `38fded5` | Copias: una bloqueada por el antivirus ya no sale «dañada»; una rota por dentro ya no sale buena; lo dañado que se apartó no se ofrece para deshacer |
| `41c2f64` | Identidad: una conjetura dice en qué se apoya |
| `e72739d` | «Cerrar y abrir»: si cambia la dirección, el navegador lo abre la nueva; no se cierra si no podría volver |
| `4c77c35` | Seguridad: lo que el router ya no contesta se dice en pasado; lo que da a la calle va aparte, con su regla |
| `7694696` | Internet, En casa y «¿Qué le pasa?»: lo no medido no pasa por medido |

Tres revisores en contexto limpio, uno por parte, encontraron los fallos de los cuatro últimos commits; cada uno se reprodujo
antes de arreglarlo y lleva su prueba. Lo que se aprende de ellos:

- **Un tramo de escaneo nuevo no es una interrupción.** `touch_run` abre otro, pegado al anterior, al encender una VPN. Quien
  pregunte «desde cuándo se mira» o «cuándo no se miró» usa `mirando_desde` y `rato_sin_mirar` (`agent/household.py`).
- **La app aconseja apagar UPnP y después el router no vuelve a contestar.** Por eso una regla puede quedar con `failed_at`: se
  cuenta en pasado y «Lo miré y ya no está» la olvida (`forgotten`), en vez de darla por buena para siempre.
- **Las mediciones se borran antes que su resumen del día.** Un día sin muestras no es un día sin medir: `_dias_resumidos`.
- **Una prueba que sustituye el servicio entero no ve sus fallos:** las del router usan ahora el servicio de verdad.

### Las pantallas

Cada una se programó en su rama y se juntó por separado; el porqué de cada decisión está en sus commits.

| Archivo de `dashboard/vistas/` | Qué enseña |
|---|---|
| `portada.js`, `empezar.js` | El hilo, lo que requiere atención, el resumen de hoy y los tres pasos del primer día |
| `internet.js`, `conexion.js`, `dibujo.js`, `hilo.js` | Para qué da ahora, cortes, velocidad, consumo e informe |
| `casa.js` | Quién está en casa, fuera o no se sabe, con su hora, y los avisos por persona |
| `revisar.js` | Un equipo por pantalla, con sus pistas y la respuesta en una tecla |
| `seguridad.js` | Qué arreglar, los puertos de cada equipo y los puertos de la ficha |
| `ficha.js` | «¿Qué le pasa?» y «Qué cambió» |
| `wifi.js` | Señal en vivo y mapa de la casa por sitios |
| `ajustes.js` | General, copias (volver a una), «Cerrar y abrir ahora» y «Ver desde el móvil» |
| `avisos.js`, `login.html` | Avisos en tres pasos, con su código QR hecho en la app, y la página de entrar |

Lo que se aprende al juntarlas:

- **Una sola palabra para cada cosa.** Unas decían «MAC privada» y otras «dirección cambiante»; «En la red» y «En línea».
  Mandan «Dirección cambiante», «En línea», «Sin conexión» y «No se sabe». Los avisos guardados con la frase vieja se
  siguen entendiendo (`INVENTARIO_RE`).
- **Los recuentos van con `varios(n, uno, muchos)`** (`agent/en_palabras.py`): nada de «2 equipo(s)».
- **El servidor puede cambiar mientras se dibuja.** Lo que se añadió después (`failed_at`, `forgotten`, `note` de un día)
  se aplicó al juntar, con su prueba.
- **Un dato que no se pudo confirmar no se dibuja como sabido:** la puerta con interrogante, no abierta en rojo.
- **Los nombres ajenos se prueban con mala intención.** Se metió HTML en 69 campos de las 46 rutas que usa el panel y se
  recorrieron todas las vistas y la ficha: nada se coló desde un equipo; cuatro títulos fijos de Ajustes iban sin `esc()`.

**«Cerrar y abrir ahora», probado con el `.exe`** (`tools/probar_cerrar_y_abrir.py`, dos vueltas seguidas): contesta en 3-5 s,
vuelve en 9-16 s en la misma dirección, el proceso viejo termina, no queda su carpeta temporal y no se abre otra pestaña.
Sin probar: con permisos de administrador, que es como se usa (el aviso de Windows solo lo acepta el dueño).

### Los dos revisores del final (`18cfe0d`)

Uno leyó el código del panel y otro miró las pantallas, los dos en contexto limpio. Ningún fallo impedía usar la app; estos
sí engañaban. Cada uno se reprodujo antes de arreglarlo y tiene su prueba (`tests/test_panel_a_destiempo.py` y
`tests/test_otra_red_en_pantalla.py`):

| Qué pasaba | Qué hace ahora |
|---|---|
| Doble clic o Intro mantenido en «Revisar uno tras otro»: contestaba también por el siguiente | Una pulsación, un equipo (`repetida` y `unaVez` en `app.js`) |
| Un ajuste cambiado mientras se guardaba el anterior se perdía | Se guarda detrás, y el error de uno no se carga al otro (`aju.vuelo`) |
| «Deshacer» un lote decía «hecho» aunque fallara en alguno | Cuenta equipo a equipo y ofrece lo que falta (`deshacerLote`) |
| «Cerrar y abrir» con otra dirección, si no llegaba a cerrarse: pantalla sin salida | Se sigue mirando la de siempre y, pasado el plazo, se dice |
| Un puerto que se volvió a abrir seguía «ya está cerrado» | Manda lo más nuevo (`segMasNuevo`) |
| El resumen daba por ausentes a los vigilados de otra red | «No se sabe de…: no se miró su red», con el criterio de la barra de la ficha (`absence_provable`) |
| Seguridad mandaba comprobar equipos de otra red | Lo dice antes de los pasos (`other_network`) |

- **Una respuesta que llega tarde no pisa a una más nueva.** Quien lea lo mismo dos veces lleva un turno (`aju.turnos`,
  `genteTurno`, `hoyTurno`).
- **Un dato nuevo de `/api/overview` no llega al panel si no está en `OverviewOut`** (`api/models.py`): FastAPI lo quita sin
  avisar. La prueba tiene que leerlo por la API, no llamando a la función.
- **Lo que pasa en esta PC puede no abrir en otra.** Una f-string que Python 3.11 no lee dejó en rojo las pruebas de GitHub;
  con 3.13 no se notaba. El `.exe` lleva su propio Python y no le afectaba.

### 2.2.0 (23-dic-2026)
Las pantallas de «El hilo» y todo §6.sexdecies, publicados. El ejecutable de Releases es la compilación hecha aparte, con la
aplicación abierta: autotest bien, panel idéntico al del código y Defender sin avisos.

## 6.septendecies Decimoséptima entrega: ver bien una casa con varios routers (23-dic-2026)

**Motivo:** el dueño tiene varios routers y preguntó si la aplicación ve e identifica todos sus equipos. No del todo:
un router podía llamarse «PC / Servidor Windows» durante meses y una red de detrás llevar tiempo sin mirarse, sin que ninguna
pantalla lo dijera.

### Un dato viejo ya no gana para siempre (`agent/evidence_memory.py`)

- **Qué pasaba:** al fundir una ronda con lo guardado ganaba lo que tuviera más puntos, sin mirar la fecha, y los servicios se
  acumulaban para siempre. Un router que un día se vio como un Windows Server seguía siéndolo 2.000 rondas después.
- **La regla:** el tiempo solo no borra lo que nadie contradice. Un dato pierde fuerza si lleva 8 rondas sin repetirse **con el
  equipo despierto** (`missed`, seguidas) y más de 14 días desde que se vio o lo confirmó otra fuente (`confirmed_at`: `observed_at`
  sigue siendo cuándo lo dijo la suya; el «DNS inverso» no confirma, porque es la columna guardada); desde ahí, la mitad cada
  30 días, y solo frente a otro que choca con él (`familia_de_tipo`). Los servicios se van a los 30 días y 8 rondas; los guardados sin fecha, a las 8 rondas.
- **Un tipo sacado de puertos ya callados lleva la fecha de esos puertos** (`_fecha_por_servicios`). Con la del tipo guardado no
  bastaba: al ganarle otro dejaba de estar guardado, volvía con fecha de hoy y el equipo iba y venía de PC a router cada 25 días.
  Cuando ese tipo ya ha perdido fuerza compite aparte el que dan los servicios que no la han perdido (`sigue_abierto`): un ordenador
  que cierra el 139 y sigue con el 445 no pasa por router. Mirar solo los de la ronda no vale: con menos señales puede salir un tipo
  con **más** puntos, y una cámara que perdía un anuncio 1 de cada 20 rondas cambiaba de tipo 66 veces por semana.
- **Los días en que nadie preguntó no son silencio** (la PC apagada, el equipo dormido o de viaje): `asked` son los días
  preguntados y cada ronda suma como mucho uno; `asked_at` es la última ronda en que calló despierto. Sin eso, una impresora que ya callaba al
  irse volvía de veinte días de vacaciones como ordenador durante una hora. De lo guardado por una versión anterior no se sabe
  cuándo se le preguntó: ahí cuentan todos los días. El contador solo sube: al principio se guardaban los días sin preguntar para
  restarlos, y una sola ronda con la hora de la PC mal (la pila de la placa agotada) congelaba lo viejo o traía de vuelta lo corregido.
- **Lo que no cambia:** un iPhone que cierra un puerto una tarde o un equipo que vuelve tras meses conservan lo que se sabía.
- **Medido** sobre una copia de la base real (145 equipos): reclasificar no cambia ninguno; 12 rondas simuladas sobre los 27
  recientes corrigen el router y quitan a otros dos equipos servicios que ya no tienen. Tarda 8 rondas, unas 2 h.
- `tests/test_memoria_evidencia.py`.

### Una copia ocupada se sabe al momento (`db/backup.py`)

SQLite insiste 1,5 s antes de decir que otro programa tiene el archivo, y con diez intentos el cuadro de recuperación tardaba
18 s en salir. Ahora se abre a secas primero, que contesta en el acto; en total son los 3 s que se pretendían.

### La red de detrás de otro router (`agent/routed_presence.py`)

- **La tarjeta se guarda por su nombre.** El número que le da Windows cambia; al cambiar, la red dejaba de mirarse y el
  desplegable de Ajustes enseñaba «Automático». Si la elegida no está, se usa la automática y Ajustes lo dice.
- **La ruta sigue a la PC** (`follow_network`): se rehace al pasar del cable al Wi‑Fi y se reintenta cada 5 min si no se pudo
  poner. Antes solo se ponía al arrancar.
- **Señuelos:** hay routers que aceptan el 443 para cualquier dirección, así que cada ronda pregunta también
  a 3 direcciones que nadie usa. El puerto que aceptan 2 no prueba nada en esa red durante una hora (`false_ports`). Sin esto,
  arreglar la tarjeta habría metido equipos falsos.
- **Una red donde nadie ha contestado nunca no se da por mirada** (`answers`): sus equipos salen «No se sabe», no «ausentes».
- `probe_ip`, que usa la medición de salud, aplica el mismo control, y detrás de otro router ya no se cree un rechazo TCP.
- `tests/test_red_de_detras.py`; 19 mutantes, todos cazados.

### Seguridad no afirma que se entra desde internet si no lo sabe (`agent/security_review.py`)

Con otro router por delante, una regla del de casa no basta para entrar: hace falta que el de delante también la reenvíe. La
aplicación lo decía en rojo igualmente. Ahora, si el router sale con una dirección privada o compartida (`_por_delante`), la
frase es «El router deja pasar a X», `internet` es `None` («no se sabe») y la gravedad baja un escalón; con dirección pública o
desconocida, como antes. Puertos y Seguridad siguen saliendo del mismo sitio, y un puerto que ya es más grave por estar abierto
en casa (Telnet) conserva su gravedad (`manda_la_regla`). `tipo_de_ip` mira las tres redes de casa una a una: `is_private`
incluye rangos que no son «otro router».

### Los routers de la casa y lo que no sale en la lista (`agent/topology.py`, `GET /api/topology`)

La lista de equipos parecía ser la casa entera, y con varios routers no lo es. Ahora lo dice una línea sobre la lista de
Dispositivos y bajo las redes de la portada, y Análisis › «Redes y routers» lo explica router por router. No se busca detrás de
ninguno: se junta lo que ya se sabía.

- **Por delante:** cada seis horas como mucho se le pregunta al router su dirección de salida por UPnP, y nada más (no sus
  reglas). Privada = hay otro router; 100.64/10 = es del proveedor; pública = no se ve otro. Se guarda con su hora por red
  (`rango@MAC`); que calle no borra lo que dijo, y la dirección pública no se guarda.
- **Repartía:** si la MAC de un equipo de aquí va pegada (8 o menos) a la de un router de otra red donde esta PC estuvo
  (`arp_baseline_*`, `arp_known_*`), es ese aparato por su otra cara, se identifique como se identifique. Se dice en pasado y
  con su fecha: haberlo visto entonces no prueba que siga. Fuera los rangos que montan los teléfonos y Windows al compartir.
- **No se sabe:** se dice, con la forma de averiguarlo (la dirección que le da al móvil), y el dueño puede apuntarlo
  (`PUT /api/topology/role`). Solo cambia frases: ni la lista ni los avisos. Si todos amplían, la línea se va.
- **Esta PC en los dos routers a la vez** (lo que la propia pantalla aconseja): se reconoce la cara de uno en la red del otro, el de
  delante sale «Se mira también» y no falta nada. Antes seguía diciendo que faltaba lo que ya se veía. El principal es el de la ruta
  de menor métrica (`list_active_subnets` ya viene en ese orden; antes, en el de la tabla de rutas).
- **Dos redes con el mismo rango no son la misma red.** De qué router cuelga el principal lo dice su otra cara (la MAC), y si no,
  quien tenga hoy la dirección que contó, si es un router o de la marca del principal: por su lado de internet, un Huawei o un ASUS
  no dice que lo es (`brand_only`: de él no se sabe más que la marca; una tele de la misma marca no es el router). El rango solo no vale: un proveedor y un segundo router repiten 192.168.0.x, y se
  escondía el aviso del que de verdad está delante.
- **Si no se sabe cuál es, se dice** (`maybe`): la PC está en una red con las direcciones que contó el router, pero ningún equipo de la
  lista tiene esa (la misma MAC por sus dos lados sale una sola vez) o la tiene uno que no parece un router. «Puede no salir», no «no sale».
- **Lo que se mira por una ruta es solo lo ya conocido** (`partial`), sea de detrás o de delante (`10.20.30.0/24@<principal>` en
  Ajustes): al otro lado de un router no se ve la MAC de nadie, y un equipo nuevo no se puede apuntar. La pantalla decía «lo que se
  conecte a cualquiera de estos routers sale en la lista»; ahora la línea lo aclara y se enseña cómo ver los demás.
- **Un repetidor visto en otra casa con el mismo rango** no cuenta como de esta: se compara el router con el que se vio
  (`anotadas`), igual que hace Dispositivos con «Red anterior».
- **Una red que ahora no se puede mirar** no se da por vista aunque la PC esté conectada a ella: se dice por qué, en ella y en sus
  routers. Ojo: el `blind` del escáner significa «no se pueden confirmar bajas», y se pone con que el router calle un escaneo. Aquí
  solo cuenta si nadie de esa red está en línea; si no, la frase de la portada iba y venía con cada escaneo. El router que lleva a una
  red con ruta está en otra, así que se mira aparte: si solo calló él (`silent`) y sigue en línea, tampoco es estar a ciegas.
- **Tras cambiar de router** quedan dos filas con su dirección: el principal es el que se vio el último, no los dos.
- **Un satélite no hereda lo del principal:** en una malla las MAC van casi seguidas, así que el principal también compite por la
  suya. La misma MAC exacta no deja duda.
- **Lo que el router contó hace más de 30 días se dice con su fecha** («El 3 feb había otro router por delante… puede no salir»).
- **La pantalla** (`dashboard/vistas/redes.js`): primero lo que falta por ver, el hilo en ámbar donde consta que no se ve, la pregunta
  junto a los botones («Apúntalo, no cambia nada en el router») y «Quitar». Lo recién apuntado no salta de sitio hasta volver a
  entrar, tampoco cuando llega un barrido (`casaRed.quietos`). Lo que se contó hace meses no se pinta en verde.

### Dos «Sin conexión» que no eran verdad

- **Ruta caída:** con la ruta a la red de otro router sin poner, sus equipos salían en «Red anterior», como si fueran de otra casa.
  Conservan su red y dicen «no se pudo mirar su red: no está puesta la ruta…» (`ActiveSubnet.down`). Donde se decide a quién se
  llama, esa red sigue sin contar.
- **Móvil dormido:** entre los 90 s y los 15 minutos de `household.MARGEN`, un móvil o una MAC privada sale «Quizá dormido»
  (`maybe_asleep`). Medido en una noche: las 67 bajas eran de móviles o de MAC
  privadas; que siguieran en casa se supone por la hora. Solo cambia lo que se pinta: ni `online`, ni reglas, ni
  historial. Un vigilado sale «Sin conexión» al momento, porque para eso se vigila.
- **Los de otras redes, contados:** la línea sobre la lista de Dispositivos dice cuántos de los registrados son de redes donde esta
  PC ya no está (`elsewhere_line`). En una base real eran la mayoría, y en la tabla solo se leía «No se sabe» fila por fila.

### Lo que estaba apuntado y sin hacer

- **Wi‑Fi gemela:** un aviso por emisora. Con uno solo, decir «es mía» de la primera callaba también a la que pusiera otro.
- **Lo dado por bueno guarda en qué condiciones** (`security_accepted`, filas `clave|condición`; `security_review.condiciones` y
  `vigentes`). «Equipos por revisar» apunta cuáles había: vuelve a salir si llega uno nuevo o si regresa uno que faltaba desde hacía
  meses. Una regla del router aceptada con otro router por delante vuelve a salir si pasa a salir con dirección pública: lo que se
  aceptó era un puerto al que no se llegaba. Quien lea la tabla pasa por `vigentes`, o la ficha y Seguridad dirán cosas distintas.
  Volver a aceptar «por revisar» suma los de hoy a los de antes. Lo aceptado antes de este cambio no tiene condición y sigue valiendo.
- **Velocidad:** el historial, «lo habitual aquí» y el informe para el proveedor usan solo las pruebas de esta red (`rango@MAC` del
  router), que se sabe aunque no se vigile internet (`red_de_ahora`); los cortes de esa pantalla, también. Las de otras
  se cuentan aparte (`elsewhere`), y las que no se sabe de dónde son no se descartan.
- **Ficha en el móvil:** con 860 px o menos tapa la página entera, así que lo de debajo queda fuera del tabulador y del lector
  de pantalla (`taparPagina`, atributo `inert`). Los botones en línea de la ficha miden más de 24 px de alto.
- **Página de entrar:** usa el tema elegido en la aplicación (`acl-theme`), no solo el de Windows.
- **Palabras:** «código del bot» y «nombre del canal» donde el servidor decía «token» y «tópico».

### El barrido no se deja equipos sin decirlo

**Motivo.** Con Npcap oyendo al router, la red se daba por mirada entera aunque hubiera oído a cinco equipos de veinticinco y la
tabla de Windows no dijera nada: los otros veinte recibían la baja sin que nadie les hubiera preguntado.

- **Conocidos que faltan:** a los vistos en los últimos 7 días en esa misma red física (se compara la MAC del router, no el rango) se
  les pregunta con SendARP antes de darlos por ausentes. Una tabla de Windows que falla o no confirma a nadie obliga a preguntar a
  toda la red, y si la confirmación no termina no hay bajas.
- **La tabla de vecinos se lee en números** (`leer_vecinos`, GetIpNetTable2). El texto de `netsh` solo se entendía en un Windows en
  inglés; queda de respaldo.
- **Equipos tapados:** aviso si una MAC contesta en varias direcciones de forma repetida (3 barridos y 2 minutos), «puede ser un
  repetidor». Ese equipo sale siempre con la misma dirección y no dispara «dos equipos usan la misma dirección».
- **Cable y Wi‑Fi en routers distintos que reparten lo mismo:** aviso, comparando la MAC del router por cada adaptador. Si no se
  sabe, no se dice.
- **Redes enormes:** se dice qué parte se mira, y si a SendARP no le da tiempo a todas, el barrido siguiente sigue donde se quedó.

**La revisión en limpio encontró seis fallos, ya corregidos.** El único de peso: si Npcap perdía la respuesta de la dirección
conocida de un equipo con varias, se pasaba a otra aunque Windows la confirmara, y cada salto apuntaba un cambio de dirección falso
(16 en 120 barridos con un 10 % de pérdidas). Ahora se le pregunta. Además, en una red recortada ya no se dice que el router «no
contestó» (no se le preguntó) ni que «aísla a sus clientes».

**A quien se anuncia sin estar en la lista se le pregunta.** Lo que contestaba a mDNS, SSDP o WS-Discovery sin estar en línea se
tiraba. Ahora el barrido siguiente pregunta a esas direcciones, una vez cada una y 64 como mucho; solo entra quien conteste con su MAC,
porque un anuncio puede llevar la dirección de otro.

**Medido** en la PC, solo leyendo su tabla: 3,5 ms por adaptador frente a 498 ms con `netsh`, con las mismas filas. **Sin medir:**
que SendARP pregunte por el adaptador indicado (está documentado), y cuánto alarga cada barrido preguntar a los que están apagados.
**Límites:** con menos de tres equipos de MAC fija, un cambio de router no se distingue de otra red; con dos redes del mismo rango y
routers distintos, cada ciclo tarda unos 3 s más.

### Identificar mejor los equipos de la casa

**Motivo.** La aplicación ya recogía pistas que no usaba o que leía mal: cámaras con el país de fábrica como ubicación, una tele que
salía como equipo de Apple, un teléfono que contaba como varios y un router que comparte un disco dado por PC con Windows.

- **Lo de fábrica no es un dato.** País, ciudad del fabricante, «Windows Media Player», «Smart TV» y «cmcc.wifi» dejan de enseñarse,
  también en lo ya guardado; «cmcc.wifi» tampoco sale ya como título.
- **Tipo.** 8008 y 8009 juntos son Google Cast y van antes que AirPlay. AirPlay de otra marca no es Apple. NetBIOS dice
  «computadora», nunca Windows, y calla si algo dice otra cosa: una impresora, un disco de red, una marca que hace PC y routers, o el
  nombre que le puso la persona. Un Apple con AirPlay que comparte archivos, pantalla o consola es un Mac.
- **Router de marca.** Marca de red + 53 + su página, sin escritorio remoto, es un router aunque comparta archivos. El modelo de un
  Cudy (series M, WR, RE, TR, AP y LT) dice qué es; los WU y WE son adaptadores. Ninguna de las dos cosas le quita el nombre a la
  puerta de enlace. En el título pone «Router» o «Equipo de red», no «Red».
- **El mismo equipo.** «Misma dirección de fábrica» (97), la que anuncia el propio iPhone o iPad, y «misma tarjeta de red» (90). Esa
  dirección es un dato personal: no va en frases ni claves. La ficha ofrece poner el nombre que dijo el otro registro.
- **«android-3» no es un nombre:** es el que trae puesto Android, lo diga el aparato o el DNS del router. Dice qué es (72) y el título
  pasa a ser la marca y el modelo. Los avisos llaman a cada equipo como la lista: el nombre sale de una sola función
  (`agent/nombres.py`, `visible_name`; con la base a mano, `nombre_de`) y una prueba vigila que nadie use el nombre de red a secas.
- **Releer un perfil guardado no lo cambia:** la familia que ya salió del modelo cuenta como contexto. Un «SD…» solo se da por cámara
  si algo dice que lo es, y al quedarse con «Cámara PTZ» se perdía el anuncio que lo decía.
- **El motivo de un vínculo se dice en palabras:** «los dos dicen llamarse «X»», sin nombrar el protocolo que lo dijo.
- **Router por sus dos lados** (78): dice qué red «repartía» y hasta cuándo se vio. Nunca «reparte». No llega a 80 a propósito: ahí
  empieza el aviso «un equipo bloqueado ha vuelto», que aconsejaría bloquear el propio router.
- **Confianza.** La de la ficha es la de qué es el equipo; sin tipo, 64 como mucho. Antes decía «alta» si solo se sabía bien el nombre.
- **Dahua** (`agent/dahua_discovery.py`): una pregunta fija de 90 bytes por ronda, directa al equipo, y solo si es de la marca o tiene
  abierto el 37777. **LuCI y Cudy:** una lectura más como mucho, a una ruta constante, sin clave ni redirecciones. Se pregunta también
  por `_cmagent._tcp`, que anuncia quien dirige la malla.

**Medido sobre una copia de la base** (145 equipos, sin tocar la red): 5 cambian de tipo, todos a mejor; desaparece un
modelo falso; en «el mismo equipo» aparece un grupo nuevo (la tele), otro gana un tercer registro y dos ganan pruebas. La confianza baja
en 30 fichas: el contador «Confianza alta» de Análisis bajará al actualizar, y es lo correcto.

**Sin medir** (pide permiso del dueño): que un Dahua conteste, que un Cudy enseñe «HW:» y que anuncie la malla.

**Trampas para no volver a pisar**
- Por el puerto de Dahua (UDP 37810) también se cambia la configuración: la pregunta es una constante y una prueba compara sus bytes.
- El nombre de fábrica de un Dahua puede ser su número de serie o su clase («VTH»): se descarta aunque la serie no venga en su campo.
- «TV» escrito por la persona (en la ficha o como alias en el router) es un nombre; dicho por el aparato, no (`de_persona`).
- Lo que un revisor rompió en la primera versión está en `tests/test_identidad_sin_pasarse.py`: una regla nueva se prueba también con
  lo que ya se sabía bien. Los de los revisores siguientes, en `tests/test_sigue_valiendo.py`,
  `test_topologia.py`, `test_vista_redes.py` y `test_nombres.py`.
- `_probe_one` recibe solo la IP y tiene muchos dobles. Lo que depende de la marca va en `_sondear`, que `tests/conftest.py` dobla.
- La evidencia secundaria no caduca sola: la frase de la malla se quita al caducar su anuncio.
- Un comentario en `agent/` con forma de «Xxx (yyy)» lo recoge la prueba de etiquetas como si fuera un tipo.
- **No hecho:** el ancla en `device_anchors`. `find_related` solo recibe filas y perfiles, así que nadie la leería. Consecuencia: si un
  iPhone deja de anunciar su dirección de fábrica, la unión de sus registros se pierde a los 30 días.

### 2.3.0 (23-dic-2026)
Todo §6.septendecies, publicado con el sí del dueño. La base sigue en la v9: actualizar es cambiar el `.exe`. Como la 2.2.0, se
compiló aparte con la aplicación abierta.

- **Antes de subir se miran también los commits intermedios.** Se compara lo que añade cada uno, y su
  mensaje, contra una copia de la base.

---

## 7. Cómo se verificó

1. **Suite completa**: 1551 pruebas en verde con `pytest` (212 al cerrar la auditoría inicial).
2. **Ejecución real** de la aplicación en la máquina de destino con una base sembrada:
   panel renderizado, gráfico Chart.js cargado desde el archivo local bajo CSP estricta,
   **cero errores de consola**, WebSocket con `pong` en 1 ms y 0 reconexiones.
3. **Cabeceras de seguridad** comprobadas sobre la respuesta HTTP real.
4. **Contraste medido en el navegador** sobre los elementos ya renderizados, en tema claro.
5. **`latest_map()` optimizado contrastado** contra una consulta de referencia independiente
   sobre los mismos datos: resultados idénticos.
6. **Compilación del ejecutable** con `build.bat`.
