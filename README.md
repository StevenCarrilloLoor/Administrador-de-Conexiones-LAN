# Administrador de Conexiones LAN

[![tests](https://github.com/StevenCarrilloLoor/Administrador-de-Conexiones-LAN/actions/workflows/tests.yml/badge.svg)](https://github.com/StevenCarrilloLoor/Administrador-de-Conexiones-LAN/actions/workflows/tests.yml)

**Aplicación de administración de conexiones para una red local (Windows).**
Arquitectura de *agente + dashboard web*: un proceso nativo descubre y controla
los dispositivos de tu red, y sirve un panel web accesible
desde la propia PC o desde cualquier dispositivo de la LAN.

> **Entrega actual: análisis avanzado + control activo IPv4.**
> Incluye inventario, autenticación, alertas, reglas de bloqueo inmediato y por
> horario, identificación con evidencias, salud histórica, notificaciones y herramientas.
> El consumo por dispositivo solo se muestra cuando el router entrega contadores reales:
> no se simula una función que no pueda cumplirse.

---

## 1. Qué hace la aplicación

- **Escaneo ARP periódico** de todas las interfaces/subredes IPv4 activas, combinado con
  la tabla de vecinos de Windows (solo entradas confirmadas en ese momento, nunca las
  antiguas de la caché). Si Npcap no oye ni al router (pasa con algunos adaptadores
  Wi-Fi), cada IP se confirma con `SendARP` de Windows: el router primero, con plazo
  total, y por el adaptador por el que Windows enruta de verdad.
- **Inventario de dispositivos**: IP, MAC, hostname (DNS inverso), **fabricante por
  MAC** (listas oficiales de la IEEE del 22-dic-2026, sin conexión, 54.677 prefijos) y **tipo inferido** (heurística).
- **Identificación avanzada por capas** mediante DNS-SD/mDNS (incluidos metadatos TXT),
  SSDP/UPnP, WS-Discovery/ONVIF, SNMP de solo lectura, NetBIOS, servicios TCP y
  huellas HTTP/TLS acotadas. Muestra modelo, nombre anunciado, fuente, antigüedad
  y confianza por dato sin ejecutar páginas ni seguir redirecciones.
- **Lista DHCP opcional del Huawei EG8145V5**: una sesión de solo lectura puede
  recuperar hostname, alias, tipo e interfaz declarados por el router. Solo vincula
  por MAC exacta, hace un intento por acción y mantiene la contraseña únicamente
  en memoria.
- **Salud por equipo**: latencia, pérdida de respuestas y disponibilidad histórica,
  con mediciones paralelas y retención acotada. Cada muestra dice **cómo** se supo que el
  equipo estaba: respondió al ping, se confirmó por TCP en un puerto que ya tenía abierto, o
  el escáner lo veía en la red aunque ignorase ambos. Una cámara que no responde al ping ya
  no aparece como "caída al 40 %".
- **Detección del router** y de la fuente de telemetría. Si no existen contadores por
  cliente, el dashboard lo explica y no presenta estimaciones engañosas.
- **Historial de sesiones**: primera detección, conexión actual, duración en línea,
  última desconexión, reconexiones de 24 h/7 días y línea de tiempo. Las bajas usan
  el TTL configurado para no registrar falsos cortes por una sola respuesta perdida, y una
  sesión nunca se estira sobre el tiempo en que la aplicación estuvo cerrada.
- **"Probablemente el mismo equipo"**: agrupa registros distintos del mismo aparato (un
  iPhone con una MAC privada por red, el portátil por cable y por Wi‑Fi) con el motivo y la
  confianza del vínculo, y marca **la propia PC** en el inventario por todas sus MAC.
- **Etiquetado manual**: nombre personalizado y grupo por dispositivo (p. ej.
  "Notebook de Juan", grupo "familia").
- **Panel web en tiempo real** (WebSocket, sin refrescar) organizado en siete secciones con
  navegación lateral, que en el celular pasa a una barra inferior (ver §5.6): **Resumen**,
  **Internet**, **Dispositivos**, **Alertas**, **Reglas y horarios**, **Análisis** y **Ajustes**.
- **Resumen** de un vistazo: indicadores, lo que **requiere atención** (alertas críticas,
  vigilados caídos, bloqueos activos, equipos sin identificar o nuevos), quién está en línea,
  la actividad reciente con cambios de IP y las redes donde se vieron equipos.
- **Panel de detalle** junto a la lista (sin tapar la pantalla): presencia de 24 h, latencia
  p50/p95, sesiones, identidad con sus evidencias, reglas del equipo y registros relacionados.
  Con el panel abierto, `J`/`K` pasan al equipo siguiente o anterior.
- **Dos formas de ver el inventario**: tarjetas o **tabla densa** con columnas ordenables,
  cabecera fija, densidad configurable, **selección múltiple** (Mayús+clic para rangos) y
  **acciones en lote** (bloquear, desbloquear, vigilar, agrupar) con **deshacer** durante
  20 segundos que restaura el estado previo de cada equipo.
- **Gráfica de latencia y barra de presencia de 24 h** por dispositivo, con los tramos sin
  datos marcados como tales (nunca rellenos con ceros) y percentiles p50/p95.
- **Paleta de comandos** (`Ctrl`+`K`) para saltar a un equipo o lanzar cualquier acción, y
  estado de la vista en la URL para recargar o compartir el enlace sin perder los filtros.
- **Alertas agrupadas por asunto** (todas las MAC privadas nuevas juntas, cada gateway por
  separado, cada equipo vigilado aparte) con una explicación en lenguaje llano. Un equipo
  vigilado que parpadea ya no genera decenas de avisos: la baja solo se avisa si sigue ausente
  tras un periodo de gracia, y el primer escaneo de cada red se resume en una sola alerta.
- **API REST + WebSocket** documentada, con compresión para la LAN y difusión de solo los
  equipos que cambiaron.
- **Autenticación** del dashboard con sesiones firmadas, freno contra fuerza bruta, revocación
  de sesiones al cambiar la contraseña y alta del administrador **solo desde esta computadora**.
- **Interfaz accesible** (WCAG 2.2 AA): tema claro/oscuro, estado indicado con forma y texto
  además de color, foco visible, diálogos con foco atrapado y atajos de teclado.
- **Bloqueo IPv4 real** inmediato, por grupo o por horario, con restauración al
  eliminar la regla o cerrar la aplicación. Las reglas se escriben como una frase ("bloquear
  internet al grupo Teléfonos de 22:00 a 07:00, de lunes a viernes"), se previsualizan en la
  semana antes de guardarlas y muestran su estado en vivo y su próximo cambio.
- **Notificaciones, Wake-on-LAN, test de velocidad y exportación** CSV/JSON (con variante que
  Excel en español abre con doble clic) e **importación de nombres, grupos y notas** desde CSV.
- **Dice qué parte de la casa no se ve**: con varios routers, lo conectado a uno que reparte su propia
  red no sale en la lista. La aplicación lo avisa y explica cómo verlo, en vez de callárselo.
- **Equipos detrás de un segundo router** (opcional): comprueba la presencia de equipos ya
  conocidos en una LAN enrutada mediante una ruta IPv4 temporal que se retira al salir. No
  descubre equipos nuevos ni extiende el bloqueo fuera del propio segmento (ver §5.5).
- **Puertos abiertos por equipo**: en la ficha de cada equipo, «Revisar puertos» mira los 78 que
  importan en una casa (o los 65 535, si se pide) y dice qué es cada uno, qué riesgo tiene y
  cómo se cierra; «Ya lo cerré, compruébalo» vuelve a mirarlo. Avisa si un equipo conocido abre
  una puerta peligrosa. Solo comprueba si el puerto acepta la conexión: no prueba contraseñas.
- **Vigilancia de internet por capas**: esta PC, el router, el proveedor y los nombres de
  páginas. La portada dice si internet funciona y, si falla, qué parte y qué hacer.
- **«No se sabe» no es «no está»**: lo que la aplicación no puede mirar (otra red, escáner
  parado) se muestra aparte, con su motivo.
- **Contraseña olvidada**: se quita desde el icono junto al reloj, sin tocar archivos ni perder
  los equipos.
- **Disponible por la API y todavía sin pantalla**: cortes e informe para el proveedor, historial
  de velocidad, Wi‑Fi, quién está en casa, revisión de seguridad de toda la red, resumen del día,
  diagnóstico de un equipo, consumo que cuenta el router, ajustes, y volver a una copia (§8).
- **Manejo explícito de errores**: si falta Npcap o privilegios de administrador,
  la app lo detecta y lo explica; no falla en silencio.

---

## 2. Arquitectura

![Arquitectura](docs/architecture.svg)

```
   Navegador (PC o celular en la LAN)
            │  HTTP + WebSocket
            ▼
   ┌─────────────────────────────────────────┐
   │  Proceso agente (Python, con privilegios)│
   │                                           │
   │   FastAPI + Uvicorn ── sirve ──► Dashboard│  (HTML/JS/CSS)
   │        │                                  │
   │        ├── ScannerService (APScheduler)   │
   │        │        │                         │
   │        │        ▼                         │
   │        │   Descubrimiento (scapy/ARP) ◄──── Npcap (driver)
   │        │                                  │
   │        └── Repositorios ──► SQLite (data) │
   └─────────────────────────────────────────┘
```

El **mismo proceso** expone la API, el WebSocket y el dashboard. El escaneo corre en
segundo plano (APScheduler) y difunde novedades por WebSocket. Todo el estado vive en
una base **SQLite** local. El diagrama editable está en
[`docs/architecture.drawio`](docs/architecture.drawio) (diagrams.net).

---

## 3. Requisitos previos

| Requisito | Detalle |
|---|---|
| **Windows** | 10 u 11 (x64). |
| **Python 3.11+** | https://www.python.org/downloads/ — marca *"Add Python to PATH"* al instalar. |
| **Npcap** | Driver de captura. Necesario para el escaneo ARP en Windows. Ver §4.2. |
| **Administrador** | El escaneo ARP requiere ejecutar el servidor como administrador. |

---

## 4. Instalación

### La forma corta: el programa ya compilado
No necesita Python. No reemplaza ningún archivo tuyo.

1. En la página del proyecto, entra en **Releases** y descarga `AdministradorLAN.exe`.
2. Ponlo en una carpeta propia, por ejemplo `C:\AdministradorLAN\`. Ahí mismo creará dos carpetas:

   ```
   C:\AdministradorLAN\
   ├── AdministradorLAN.exe
   ├── data\    tus equipos, nombres, reglas y copias de seguridad
   └── logs\    registros
   ```
3. Doble clic. Windows pide permiso de administrador (hace falta para ver la red) y, si falta Npcap, el programa te
   lleva a su instalador.
4. **Para comprobar que funciona:** se abre el navegador en `http://localhost:18765`, te deja crear la contraseña y en
   menos de un minuto aparecen los equipos de tu red.

- **Si Windows avisa de «editor desconocido»:** el programa no está firmado. «Más información» → «Ejecutar de todas formas».
- **Actualizar:** «Salir» desde el icono junto al reloj, cambiar el `.exe` por el nuevo y abrirlo. La base se guarda y se
  adapta sola.
- **Quitarlo:** «Salir» y borrar la carpeta. No deja nada más, salvo Npcap (se quita desde «Aplicaciones» de Windows) y, si
  lo activaste, el arranque con Windows (desactívalo antes).

El resto de esta sección es para usarlo desde el código fuente.

### 4.1 Obtener el proyecto
Copia la carpeta del proyecto a tu disco. Puede estar en cualquier ruta: los guiones `.bat`
trabajan siempre desde la carpeta en la que están, y la base de datos y los registros se
guardan dentro de ella (`data\` y `logs\`).

### 4.2 Instalar Npcap (driver de captura)
1. Descarga el instalador desde **https://npcap.com/#download**.
2. Ejecútalo **como administrador**.
3. **Importante**: en las opciones del instalador, deja marcado
   **"Install Npcap in WinPcap API-compatible Mode"**. (La opción
   *"Support raw 802.11 traffic"* no es necesaria.)
4. Termina la instalación. No hace falta reiniciar en la mayoría de los casos.

> Sin Npcap, la API y el dashboard **igual arrancan**, pero el escaneo no
> encontrará dispositivos y la interfaz te avisará que falta el driver.

### 4.3 Instalar las dependencias
Haz **doble clic en `setup.bat`** (o ejecútalo desde una terminal). Crea el
entorno virtual `.venv` e instala todo. El resultado queda en `logs\setup.log`.

```
setup.bat
```

---

## 5. Uso

### 5.1 Iniciar el servidor y el dashboard
Para **escanear la red** necesitas privilegios de administrador:

- **Clic derecho en `run_server.bat` → "Ejecutar como administrador".**

Luego abre en el navegador: **http://localhost:18765/**

La API queda en `http://localhost:18765/api/status` y su descripción completa (OpenAPI, en
JSON) en `http://localhost:18765/openapi.json`; la tabla de §8 resume todas las rutas. Las
páginas interactivas `/docs` y `/redoc` están **desactivadas**: cargaban su interfaz desde un
CDN externo y la política de seguridad del panel (`script-src 'self'`) las dejaba en blanco.

### 5.2 Inventario por consola (script de descubrimiento)
Para ver el inventario directamente en la consola (Entregable Fase 1 #2):

```
run_discovery.bat
```

Escanea una vez, imprime la tabla de dispositivos y guarda el resultado en la misma BD que
usa la aplicación (la de `db_path` en `config.ini` o `LANMGR_DB_PATH`) y en
`logs\discovery.log`: da de alta los equipos nuevos con su alerta y refresca los conocidos. Las
sesiones y la presencia diaria las lleva la aplicación mientras está abierta. (También como
administrador para resultados reales.)

### 5.3 Verificación end-to-end
Para comprobar que todo el stack funciona en tu equipo:

```
run_verify.bat
```

Ejercita la API, el dashboard y un escaneo real, y escribe `logs\verify.log`.

### 5.4 Acceder desde el celular / otra PC de la LAN
1. Ejecuta **`run_server_lan.bat`** (escucha en `0.0.0.0`).
2. Mira en Ajustes, General, «Ver desde el móvil»: da la dirección completa (p. ej. `http://192.168.0.15:18765/`).
3. Ábrela en el otro dispositivo, conectado a la misma red.
4. Si no carga, permite el puerto 18765 en el Firewall de Windows para redes privadas.

> **Seguridad**: el dashboard **exige inicio de sesión** (`server.auth_required = true`
> por defecto), y la cuenta de administrador solo puede crearse desde esta misma PC. Desde
> el resto de la red únicamente se puede iniciar sesión, con freno contra fuerza bruta.
> El `host` por defecto sigue siendo `127.0.0.1` para que exponerlo sea una decisión
> consciente. **No pongas `auth_required = false` con `host = 0.0.0.0`**: eso sí deja el
> panel abierto a cualquiera en la red.

---

### 5.5 Equipos detrás de un segundo router (redes enrutadas)

ARP **no cruza routers**: solo llega hasta el final de tu propio segmento Ethernet. Si tienes
un segundo router (por ejemplo, un repetidor o un Cudy cuya WAN está en `192.168.0.x` y cuya
LAN se autoajustó a `10.1.1.x`), sus clientes internos **no pueden responder** al barrido ARP
y el inventario los daría por desconectados aunque estén funcionando.

Si ese router permite enrutar hacia su LAN, la aplicación puede comprobar su presencia:

```ini
[scan]
routed_subnets = 10.1.1.0/24@192.168.0.100
routed_interface = auto
```

Mientras la aplicación está abierta crea una **ruta IPv4 temporal** hacia esa red y comprueba
por TCP los equipos que ya tienen una MAC real guardada. La ruta **se retira al salir**.

**Lo que esta función NO hace, dicho claramente:**

- **No descubre equipos nuevos.** Solo refresca la presencia de filas que ya existen con una
  MAC real. Nunca crea un dispositivo a partir de una IP suelta, porque al otro lado de un
  router la MAC que se ve es la del router, no la del cliente: inventarla sería mentir.
- **No convierte el bloqueo ARP en control remoto.** El corte de internet sigue funcionando
  solo dentro de tu propio segmento.
- **Requiere privilegios de administrador**, porque modifica la tabla de rutas de Windows.
- **Solo cuenta como presente lo que responde `SYN+ACK`.** Un `RST` no basta: muchos routers
  responden con rechazo usando la IP de destino como origen incluso para direcciones que no
  existen en su LAN, y eso produciría equipos "vivos" que no están.
- Depende de que el segundo router **permita el enrutamiento** hacia su LAN. Muchos routers
  domésticos en modo NAT lo bloquean, y entonces esta opción simplemente no encuentra nada.

Si dejas `routed_subnets` vacío (el valor por defecto), **no se toca la tabla de rutas del
sistema en ningún momento**.

### 5.6 Recorrido por el panel

| Sección | Para qué sirve |
|---|---|
| **Resumen** | Si internet va, dibujado: esta PC, el router y la calle unidos por un hilo que se corta donde falla, con qué hacer al lado. Debajo, lo que requiere atención con el botón que lo resuelve, quién está en línea, la actividad y el resumen de hoy. El primer día guía con tres pasos («Para empezar»). |
| **En casa** (desde el Resumen) | Qué personas están en casa y desde cuándo, según sus móviles; quién salió y de quién no se sabe. Avisos por persona y resumen de cada noche. |
| **Internet** | Para qué da ahora la conexión; cortes de 24 horas y 7 días, con lo que no se midió a puntos; velocidad frente a lo contratado; consumo de la casa si el router lo da; informe para el proveedor. Desde aquí, **Wi‑Fi de casa**: la señal en vivo y en qué sitio llega mal. |
| **Dispositivos** | Inventario completo. Vistas rápidas (Todos, En línea, Nuevos, Vigilados, Sin identificar, Bloqueados), buscador por palabras, filtros por red, tipo, grupo y conexión, tabla ordenable o tarjetas. **Revisar uno tras otro** pregunta por los equipos nuevos, uno por pantalla, y marcar varios los contesta de una vez. Clic en una fila abre el detalle: **¿Qué le pasa?** mide el equipo junto con el router y dice de qué lado está el problema; **Qué cambió** guarda sus cambios; sus puertos abiertos salen como puertas, con cómo cerrar cada una; y la presencia de las últimas 24 h y la de **30 o 90 días, día a día**. |
| **Alertas** | Bandeja agrupada por asunto, con filtros por estado y gravedad, detalle con explicación y "marcar como leídas" por asunto o todo. |
| **Reglas y horarios** | Constructor de reglas en frase, vista previa en la semana y lista de reglas con su estado en vivo. |
| **Análisis** | Primero **Seguridad**: qué hay que arreglar, de lo más grave a lo menos, cómo se hace y un botón para comprobar que quedó cerrado; y los puertos de cada equipo. En las demás pestañas: identificación; **los routers de tu casa** (cuál es el principal, si hay otro por delante y de cuáles puede faltar gente en la lista, con cómo verla; lo que sepas tú se apunta con un botón); **redes virtuales de esta PC** (quién está en línea ahora en Tailscale, ZeroTier, Radmin VPN y Hamachi, por su nombre, con «Comprobar ahora» para preguntar a los ya conocidos); **qué vio el último barrido** de cada red física (cuántos equipos encontró cada método y los avisos en palabras); salud de 24 h desglosada por fuente, presencia de 30 días por equipo (vigilados o todos, ordenados por horas de ausencia), tipos y fabricantes (clic para filtrar), ancho de banda y router. La tarjeta «Red actual» de la barra lateral avisa en una línea cuando el último barrido lo justifica (no contestó nadie, barrido a medias, solo contesta el router, Npcap no oye) y lleva a la explicación. |
| **Ajustes** | General: lo que antes se cambiaba en `config.ini`, con sus límites y cuándo se aplica, **Cerrar y abrir ahora**, «Ver desde el móvil» y abrir con Windows. Copias de seguridad: hacer una y **volver a una**, comparando antes lo que se gana y se pierde. Avisos en el móvil paso a paso. Además, ruta a redes secundarias, lista DHCP del router, notificaciones, defensa ARP, exportación (Excel, CSV y JSON) e importación de nombres, grupos y notas con vista previa, limpieza de equipos que ya no se ven, estado e integridad de la base, prueba de velocidad, atajos y límites. |

Atajos de teclado (se pueden desactivar en Ajustes, salvo `Ctrl`+`K`): `Ctrl`+`K` paleta de
comandos (equipos, filtros y acciones; empieza con `>` para ver solo acciones), `/` filtrar la
lista, `R` escanear, `V` tabla o tarjetas, `T` tema, `1`…`7` secciones, `J`/`K` siguiente o
anterior equipo con el detalle abierto, `?` ayuda y `Esc` cerrar.

El tema sigue al sistema por defecto y puede fijarse en claro u oscuro desde la barra lateral.
Ambos se comprobaron midiendo el contraste de todos los textos visibles (WCAG 2.2 AA).

#### Presencia por día (30 / 90 días)

En el detalle de cada equipo, una tira con una columna por día muestra cuánto tiempo estuvo
en la red. Cada columna reparte el día en tres partes que nunca se mezclan:

- **En la red**: el escáner lo tenía en línea.
- **Ausente**: la app estaba mirando su red **y no estaba**. Solo se afirma en una red local
  barrida con fiabilidad en ese ciclo y que sea **la misma red física** en la que se vio al
  equipo: la red se identifica por la MAC de su gateway, no solo por el rango (192.168.0.0/24
  se repite en medio mundo). En una red enrutada (§5.5) el silencio no prueba nada y no se
  cuenta.
- **Sin datos**: la app estaba cerrada, la PC suspendida, conectada a otra red, o esa red no se
  pudo observar. **No es una ausencia** y no entra en el porcentaje.

El porcentaje de presencia es *tiempo en la red ÷ tiempo registrado*, y solo se muestra con
registro suficiente (10 minutos en un día, una hora en el periodo, un día entero para comparar
equipos). Los días anteriores a la versión que estrena este registro se **estiman** a partir
del historial de conexiones y se dibujan con trazos: se sabe cuánto se vio al equipo, no
cuánto se miró. Con el teclado, las flechas recorren los días y "Ver como tabla" da las
mismas cifras en texto. La barra de 24 h sigue el mismo criterio: marca como "sin datos" las
horas en que la app no estaba observando la red de ese equipo, que antes se pintaban igual que
una ausencia, y su porcentaje se calcula solo sobre lo observado.

---

## 6. Configuración

Copia `config.example.ini` a `config.ini` (en la carpeta del proyecto o, con el ejecutable,
junto al `.exe`) y ajústalo. Sin `config.ini` valen los valores por defecto.

| Sección | Clave | Por defecto | Descripción |
|---|---|---|---|
| server | `host` | `127.0.0.1` | `0.0.0.0` para exponer en la LAN (mantén `auth_required=true`). |
| server | `port` | `18765` | Puerto del dashboard/API. |
| server | `auth_required` | `true` | Exige inicio de sesión para todo el panel y la API. |
| server | `db_path` | `data\lanmanager.db` | Archivo de la base de datos. Una ruta relativa cuelga de la carpeta de la aplicación (no del directorio desde el que se lance), `%VARIABLE%` se sustituye (p. ej. `%APPDATA%\AdministradorLAN\lan.db`) y la carpeta se crea si falta. |
| server | `log_dir` | `logs` | Carpeta de `app.log` y `audit.log`. Mismas reglas que `db_path`. |
| server | `backup_keep` | `7` | Copias de seguridad **diarias** de la base que se conservan en `backups\` junto a ella (0 = no hacer copias; entre 0 y 365). Aparte, antes de cada cambio de versión del esquema se guarda la base tal cual estaba (`lanmanager-vN-previa-….db`, no se rotan), y antes de olvidar equipos, una copia propia (`lanmanager-olvido-….db`, se conservan las 5 últimas). Ver §9. |
| scan | `interval` | `30` | Segundos entre escaneos automáticos. |
| scan | `online_ttl` | `90` | Segundos para considerar a un equipo "en línea". |
| scan | `timeout` | `3.0` | Timeout del escaneo ARP por subred. |
| scan | `auto_scan` | `true` | Escanear automáticamente. Con `false` la app tampoco mide la salud ni identifica por su cuenta (a demanda sí); los horarios de bloqueo siguen funcionando. |
| scan | `passive_dhcp` | `false` | Escucha PASIVA de DHCP: oye lo que cada equipo dice de sí mismo al pedir IP (nombre de Windows, versión de Android, Xbox) sin enviar ningún paquete, y lo guarda como anclas por MAC para identificarlo. Ayuda con los móviles de MAC privada. Viene apagada porque escucha la red de forma continua. Necesita Npcap. |
| scan | `retention_days` | `30` | Días de historial de eventos y alertas ya vistas. |
| scan | `metrics_retention_days` | `7` | Días de mediciones de salud (crecen mucho más rápido). |
| scan | `daily_retention_days` | `400` | Días de **presencia diaria** (la tira de 30/90 días): una fila por equipo y día, unos 3 MB con 96 equipos y 400 días. Entre 30 y 3650. |
| scan | `health_interval` | `60` | Segundos entre mediciones de latencia/pérdida. |
| scan | `down_grace` | `180` | Segundos que un equipo vigilado debe **seguir** ausente tras confirmarse la baja antes de avisar. `0` = avisar al confirmarse. |
| scan | `down_rearm` | `600` | Tras un aviso de caída, segundos seguidos que el equipo debe estar presente antes de poder volver a avisar. |
| scan | `routed_subnets` | *(vacío)* | Redes detrás de otro router, como `10.1.1.0/24@192.168.0.100`. Separa varias con comas. Ver §5.5. |
| scan | `routed_interface` | `auto` | Interfaz por la que crear la ruta temporal. `auto` evita VPN y prefiere la LAN física; también admite el índice de Windows. |

**Variables de entorno.** Cada clave se puede fijar también con una variable `LANMGR_<CLAVE>`,
que tiene prioridad sobre el archivo. El nombre se forma **solo con la clave, sin la sección**:

`LANMGR_HOST`, `LANMGR_PORT`, `LANMGR_AUTH_REQUIRED`, `LANMGR_DB_PATH`, `LANMGR_LOG_DIR`,
`LANMGR_BACKUP_KEEP`, `LANMGR_INTERVAL`, `LANMGR_ONLINE_TTL`, `LANMGR_TIMEOUT`, `LANMGR_AUTO_SCAN`,
`LANMGR_PASSIVE_DHCP`, `LANMGR_RETENTION_DAYS`, `LANMGR_METRICS_RETENTION_DAYS`, `LANMGR_DAILY_RETENTION_DAYS`,
`LANMGR_HEALTH_INTERVAL`, `LANMGR_DOWN_GRACE`, `LANMGR_DOWN_REARM`, `LANMGR_ROUTED_SUBNETS`,
`LANMGR_ROUTED_INTERFACE`.

Cualquier otro nombre **se ignora sin aviso**: es `LANMGR_INTERVAL`, no `LANMGR_SCAN_INTERVAL`.
`python main.py --host 0.0.0.0 --port 9000` equivale a fijar `LANMGR_HOST` y `LANMGR_PORT` para
esa ejecución.

**Cómo se escribe `config.ini`.**

- Guárdalo en **UTF-8** (con o sin BOM). Da igual `[server]` que `[Server]`.
- Los **comentarios van en su propia línea** (empezando por `;` o `#`). Detrás de un valor no se
  admiten: `auth_required = true ; nota` detiene el arranque.
- **Sí/no** se escribe `true`/`false`, `yes`/`no`, `on`/`off`, `sí`/`no` o `1`/`0`, sin
  distinguir mayúsculas ni tildes. Cualquier otro texto, o dejar la clave vacía, es un error:
  **nunca se interpreta como `false`**, para que un despiste no deje el panel sin contraseña.
- Un **número** mal escrito es un error; uno fuera de rango se ajusta al límite más cercano
  (por ejemplo, `interval` nunca baja de 5 s).
- Una **clave o sección repetida**, una línea suelta sin `clave = valor` o un `routed_subnets`
  mal formado también son errores.

Ante cualquiera de esos errores la aplicación **no arranca** y dice qué corregir:
`python main.py` imprime `ERROR de configuracion` con la clave, el valor recibido y de dónde
salió (el archivo o una variable `LANMGR_*`) y termina con código 2; el `.exe` muestra el mismo
detalle en una ventana.

---

## 7. Estructura del proyecto

```
Administrador de Conexiones LAN/
├── agent/                 # Agente: descubrimiento, identificación y control
│   ├── discovery.py       # escaneo ARP + enriquecimiento
│   ├── interfaces.py      # enumeración de subredes activas
│   ├── oui.py             # fabricante por OUI (IEEE, offline)
│   ├── device_type.py     # inferencia heurística de tipo
│   ├── identity_service.py, http_fingerprint.py  # identificación por capas
│   ├── identity_links.py  # "probablemente el mismo equipo" (función pura)
│   ├── network_insights.py # salud: ping, confirmación TCP y presencia
│   ├── presence_history.py # sesiones de conexión normalizadas
│   ├── routed_presence.py # presencia en redes enrutadas (ruta temporal)
│   ├── arp_cutter.py, rule_enforcer.py, arp_defense.py  # bloqueo y defensa
│   ├── notifier.py, wol.py, speedtest.py, router_integration.py
│   ├── internet_monitor.py, connectivity_service.py, internet_report.py  # vigilancia de internet
│   ├── wifi_info.py       # Wi-Fi de esta PC (wlanapi)
│   ├── port_review.py, security_review.py  # puertos abiertos y revisión de seguridad
│   ├── watch_guard.py, household.py, device_diagnosis.py  # vigilados, quién está en casa, diagnóstico
│   ├── platform_checks.py # detección de Npcap / administrador
│   ├── scanner_service.py # escaneo periódico + eventos/alertas
│   └── cli.py             # inventario por consola
├── api/                   # Backend FastAPI
│   ├── app.py             # app: rutas, WebSocket, panel estático
│   ├── middleware.py      # GZip para la LAN, ETag, HEAD, tope del cuerpo y origen
│   ├── config.py, auth.py, logging_setup.py, models.py, ws.py
│   └── routers/           # devices, overview, alerts, rules, network, tools, auth, home,
│                          # internet, wifi, ports, settings
├── dashboard/             # Panel (HTML + CSS + JS vanilla, sin compilación)
│   ├── index.html         # estructura: navegación, secciones, detalle, diálogos
│   ├── styles.css         # sistema visual: tokens, temas claro/oscuro, responsive
│   ├── app.js             # lógica común, dispositivos, alertas y reglas
│   ├── vistas/            # una pareja .js y .css por pantalla (Internet, En casa, Seguridad…)
│   ├── login.html, login.js
│   └── vendor/chart.umd.min.js
├── db/                    # SQLite: esquema + repositorios
│   ├── schema.sql
│   ├── database.py
│   └── repositories.py
├── data/                  # oui.csv (IEEE) y la BD en runtime
├── docs/                  # diagrama de arquitectura
├── tests/                 # suite de pytest (sin Npcap ni red real)
├── tools/verify_windows.py
├── main.py                # punto de entrada del servidor (consola)
├── launcher.py            # punto de entrada del .exe: Npcap, servidor, navegador y bandeja
├── apppaths.py            # rutas de datos y recursos, en fuente y empaquetado
├── requirements.txt       # + requirements-dev.txt (pruebas) y requirements-build.txt (.exe)
├── setup.bat / run_server.bat / run_server_lan.bat
├── run_discovery.bat / run_verify.bat / run_tests.bat
├── build.bat / AdministradorLAN.spec   # compilan el .exe y lo prueban (§12.ter)
├── README_EJECUTABLE.md   # guía de una página para quien solo usa el .exe
└── config.example.ini     # plantilla de config.ini (§6)
```

---

## 8. API

Con `auth_required = true` todo exige sesión iniciada, salvo las rutas de `/api/auth/` (son las
de entrar; `/api/auth/password` comprueba la sesión por su cuenta). Cada fila es una ruta
exacta; si admite varios métodos, van separados por `/`. Una prueba
(`tests/test_revision_config.py`) cruza esta tabla con las rutas reales de la aplicación y
falla si aparece una sin documentar o se documenta una que no existe.

| Método | Ruta | Estado |
|---|---|---|
| GET | `/api/status` | ✅ capacidades, contadores, límites; `run_id` cambia en cada arranque (para saber que ya volvió), y `from_this_pc` / `local_url` dicen si se mira desde la PC donde está instalada |
| GET | `/api/overview` | ✅ portada en un solo viaje: conteos, red actual, escáner, alertas por gravedad, "requiere atención", actividad reciente, latencia y equipos de esta PC |
| GET | `/api/topology` | ✅ routers de la casa, si hay otro por delante del principal y qué parte no sale en la lista (no pregunta nada a la red) |
| PUT | `/api/topology/role` | ✅ decir qué hace un router: `{device_id, role}` con `own` (reparte su red), `extends` (solo amplía) o `null`; sin `device_id`, `nobody` = el de delante no tiene nada más conectado |
| GET | `/api/stats/vendors` | ✅ número de equipos por fabricante |
| GET | `/api/devices` | ✅ lista con estado actual (incluye `is_self` para la propia PC) |
| GET | `/api/devices/related` | ✅ grupos de "probablemente el mismo equipo" con motivo y confianza |
| GET | `/api/devices/presence?days=N` | ✅ resumen de presencia por equipo en una sola consulta, para comparar |
| POST | `/api/devices/bulk` | ✅ acción sobre varios equipos (bloquear, desbloquear, vigilar, dejar de vigilar, agrupar, confianza, dueño) con una sola reconciliación; grupo, confianza y dueño se guardan como en `PATCH` (vacío = quitarlo) y `previous` devuelve lo que tenía cada equipo, para deshacer |
| GET | `/api/devices/stale?days=N` | ✅ equipos sin verse desde hace N días (1–3650, 30 por defecto); por defecto solo los de MAC privada y sin nombre, grupo ni notas (`random_only`, `unlabeled`). Cada uno dice si se puede olvidar, por qué no, y cuánto historial tiene |
| POST | `/api/devices/forget` | ✅ olvida equipos (`{device_ids, apply}`): con `apply=false` describe qué se borraría; con `true` guarda antes una copia propia de la base, `lanmanager-olvido-AAAAMMDD-HHMMSS.db` (se conservan las 5 últimas; la diaria no se toca; `backup` dice su nombre; si falla, no borra nada) y borra el equipo con su historial (conexiones, presencia diaria, mediciones); sus alertas se conservan sin equipo. Con `backup_keep = 0` no hay copia (`backup: null`) y `message` lo dice. No se puede con esta PC, equipos conectados, vigilados o con reglas propias o de su grupo |
| GET | `/api/devices/{id}` | ✅ detalle, eventos y sesiones de conexión normalizadas. Las sesiones salen de todo el historial retenido, así que `connection_count` es el mismo total que da la exportación (también en lo que devuelven `PATCH` y `/watch`); `history` lleva los 200 eventos más recientes y `sessions` las 100 últimas |
| PATCH | `/api/devices/{id}` | ✅ renombrar, agrupar, notas libres (`notes`, hasta 2000 caracteres; se buscan y se exportan) y, desde v7, corregir la identidad: `custom_type` (tipo elegido, manda sobre el detectado en `effective_type`; no cambia el nombre), `owner` (de quién es) y `trust` (`mio`, `casa`, `visita`, `desconocido`; otro valor = sin revisar). `""` quita el valor. Se normaliza como en la importación: nombre y grupo sin espacios a los lados (solo espacios = quitarlo) y notas recortadas y con saltos de línea `\n`. 404 también si el equipo se olvida mientras se edita |
| GET | `/api/devices/{id}/metrics` | ✅ serie de latencia agregada (huecos como `null`, p50/p95) |
| GET | `/api/devices/{id}/timeline` | ✅ franjas de presencia; distingue "ausente" de "sin datos" (`unobserved`: horas en que no se pudo saber de ese equipo) y da el porcentaje sobre lo observado |
| GET | `/api/devices/{id}/absences` | ✅ cada vez que el equipo no estuvo (hasta 30 días), con cuánto duró y qué parte no se pudo comprobar |
| GET | `/api/devices/{id}/presence?days=N` | ✅ presencia día a día (1–366): siempre N días, cada uno con su estado (`datos`, `sin_datos`, `estimado`, `antes_de_conocerse`), segundos en la red / ausente / registrados, salud del día y resúmenes de 30, 90 y N días |
| POST | `/api/devices/{id}/block` | ✅ bloqueo IPv4 activo y persistente |
| POST | `/api/devices/{id}/unblock` | ✅ restaura la conexión |
| POST | `/api/devices/{id}/adopt?from_id=N` | ✅ copia nombre, grupo, notas, tipo, dueño y confianza del registro N, para cuando un móvil rota su MAC privada y aparece como fila nueva. Solo si la detección de «mismo equipo» (`/api/devices/related`) une ambos con confianza ≥ 85; si no, 409 con el motivo. 400 si `from_id` es el mismo equipo; 404 si alguno no existe |
| POST | `/api/devices/{id}/watch` | ✅ marca o desmarca el equipo como vigilado (`{"watched": true}`): si se cae, genera una alerta y dispara las notificaciones. 404 también si el equipo se olvida mientras tanto |
| POST | `/api/devices/{id}/wake` | ✅ Wake-on-LAN: envía el paquete mágico a la MAC del equipo |
| POST / DELETE | `/api/devices/{id}/limit` | ⏳ 501, no implementado |
| GET / POST | `/api/rules` | ✅ lista y crea reglas de bloqueo (inmediato o por horario), con aplicación activa |
| PATCH | `/api/rules/{id}` | ✅ pausa o reanuda una regla (`{"active": false}`) o cambia las horas y los días de un horario; si estaba cortando y se pausa, la conexión vuelve al momento |
| DELETE | `/api/rules/{id}` | ✅ borra la regla y reconcilia el bloqueo: los equipos que ya no cubre ninguna regla recuperan la conexión |
| GET | `/api/alerts` | ✅ lista reciente, con tope; filtros `severity`, `state`, `alert_type`, `device_id` y agrupación `group=1\|device\|type` |
| POST | `/api/alerts/ack` | ✅ marca muchas de una vez (`alert_ids`, `alert_type`, `device_id`, o `{}` para todas); un campo desconocido es un 422 y no marca nada |
| POST | `/api/alerts/{id}/ack` | ✅ marca una alerta como vista |
| POST | `/api/network/scan` | ✅ fuerza un escaneo |
| GET | `/api/network/subnets` | ✅ subredes físicas activas y redes enrutadas configuradas (solo lectura) |
| POST | `/api/network/speedtest` | ✅ mide latencia, descarga y subida (lo mismo que `POST /api/internet/speedtest`; se conserva por compatibilidad) |
| GET | `/api/internet` | ✅ estado de internet ahora por capas (esta PC, router, internet, DNS, portal de acceso), cortes con su causa, disponibilidad por día y latencia. Lo que no se midió va como «sin datos», nunca como corte |
| POST | `/api/internet/check` | ✅ comprueba ahora cada capa y dice cuál falla y qué hacer; cada resultado llega también por `/ws/live` (`internet_check`). `slow: true` es «va lento o a ratos» aunque haya internet |
| GET | `/api/internet/speedtests` | ✅ pruebas de velocidad guardadas |
| POST | `/api/internet/speedtest` | ✅ mide descarga, subida, latencia y cuánto sube la latencia con la línea ocupada; se guarda y se compara con el plan contratado. 409 si ya hay una en curso |
| GET | `/api/internet/report.txt` | ✅ informe en texto con los cortes y las velocidades, para mandarlo al proveedor |
| GET | `/api/wifi` | ✅ el Wi-Fi de esta PC (señal, banda, canal, seguridad), las redes vecinas y el canal menos ocupado; `?scan=true` pide a Windows un barrido nuevo. Si Windows no deja leerlo, dice por qué |
| GET | `/api/wifi/signal` | ✅ solo la señal de ahora, para medir caminando por la casa |
| GET / POST | `/api/wifi/spots` | ✅ sitios medidos (`{"place": "Cocina"}`): señal y latencia al router en cada uno |
| DELETE | `/api/wifi/spots/{id}` | ✅ borra un sitio medido |
| GET | `/api/people` | ✅ quién está en casa según el móvil o reloj de cada dueño; `state` null = no se sabe, con su motivo. `candidates`: móviles sin dueño |
| GET | `/api/digest` | ✅ el resumen del día línea a línea (el que se envía a la hora elegida si se activa) |
| GET | `/api/security` | ✅ lo expuesto en la red con lo que ya se sabe, por gravedad y con qué hacer; no pregunta nada a nadie |
| POST | `/api/security/check` | ✅ pregunta además al router por UPnP, solo lectura: puertos abiertos a internet, IP pública y doble router. Con `{"key": …}` de una regla del router contesta en `rule_check` si esa ya no está (`fixed: null` = no se sabe) |
| POST | `/api/security/accept` | ✅ da por bueno un punto (`{"key": …}`): deja de contar, sin borrarse |
| POST | `/api/security/reopen` | ✅ vuelve a contar un punto que se dio por bueno |
| GET | `/api/ports` | ✅ puertos abiertos conocidos por equipo, el peor primero: qué es, qué riesgo tiene, cómo cerrarlo y si se llega desde internet; no pregunta nada a nadie. `network_reviewed` dice si esta red ya se revisó a mano (sin eso, lo automático no actúa en ella) |
| POST | `/api/ports/review` | ✅ revisa los puertos de toda la red, o de un equipo (`device_id`); `level: completa` mira los 65535 de uno. 409 si ya hay una en marcha o no se le puede mirar |
| DELETE | `/api/ports/review` | ✅ para la revisión en marcha; lo ya revisado se queda |
| GET | `/api/devices/{device_id}/ports` | ✅ los puertos de un equipo: abiertos, cerrados desde entonces y si se puede revisar ahora |
| POST | `/api/devices/{device_id}/ports/{port}/check` | ✅ «ya lo cerré»: pregunta otra vez por ese puerto (`fixed: null` = el equipo no contestó, no se sabe) |
| GET | `/api/router/traffic` | ✅ consumo total de internet de la casa, si el router lo cuenta por UPnP y se activó en ajustes. Por equipo no se puede saber desde una PC |
| GET | `/api/devices/{id}/changes` | ✅ qué cambió en un equipo: marca, modelo, tipo y puertos que abrió o cerró, con sus palabras y el riesgo de ahora |
| POST | `/api/devices/{id}/diagnose` | ✅ «¿qué le pasa?»: mide el equipo y el router a la vez y dice de quién es la culpa; cada paso llega también por `/ws/live` (`device_diagnose`) |
| GET / PUT | `/api/preferences` | ✅ preferencias de la app (vigilancia de internet, plan contratado, pruebas de velocidad programadas, resumen diario…) |
| GET / PUT | `/api/settings` | ✅ los ajustes de `config.ini` que se pueden cambiar desde el panel, con su ayuda y sus límites. Lo que abre la app a la red solo se cambia desde la propia PC y nunca sin contraseña |
| GET | `/api/access` | ✅ la dirección para abrir el panel desde el móvil, o por qué no la hay y qué cambiar |
| POST | `/api/restart` | ✅ «Cerrar y abrir ahora»: deja la aplicación nueva en espera, contesta, devuelve la red a su sitio y se cierra (solo desde la propia PC; 409 si no es la versión `.exe` o si con lo guardado no podría volver a abrirse). Si cambia la dirección, el navegador lo abre la nueva (`opens_tab`) |
| GET / PUT | `/api/startup` | ✅ si la app se abre al iniciar Windows (solo en la versión `.exe` y desde la propia PC) |
| POST | `/api/network/identify` | ✅ identifica uno o todos los equipos con evidencias |
| GET | `/api/network/health` | ✅ resumen e historial de salud, con el desglose `icmp_response_pct` / `tcp_confirmed_pct` / `silent_present_pct` y una nota por equipo. Un equipo que casi siempre contesta al ping (`habitual_icmp`) y deja de hacerlo cuenta como fallo (`failed_pct`), no como «presente sin responder» |
| POST | `/api/network/health/refresh` | ✅ mide salud LAN ahora |
| GET | `/api/network/router` | ✅ modelo y capacidades reales del gateway |
| GET | `/api/network/visibility` | ✅ lo que vio el último barrido terminado de cada red física (mientras se barre, el anterior): cuántos equipos encontró cada método (captura directa, tabla de Windows, dudosos, SendARP), si contestó el router (`null` si queda en la parte que no se mira), si dio tiempo a preguntar a todas las direcciones y avisos en palabras: la red es enorme y solo se mira un trozo, el cable y el Wi-Fi van a routers distintos con las mismas direcciones, un equipo contesta en varias (puede ser un repetidor que tapa a otros), Npcap ciego o sin el router en ese adaptador, solo contesta el router (la red aísla a los clientes), no contesta nadie o barrido incompleto, con su motivo (no dio tiempo, red de más de 1024 direcciones, cierre de la aplicación o fallo de Windows, con el error) y sus cifras: esa red no da bajas en ese barrido |
| GET | `/api/network/virtual` | ✅ redes virtuales de esta PC: Tailscale (su lista de equipos, con sistema, en línea y conexión directa o por relé) y ZeroTier, Radmin VPN y Hamachi (equipos con los que esta PC habló hace poco, según la tabla de vecinos de Windows; sin las puertas virtuales). Leer no envía nada a la red; `?check=true` pregunta con SendARP solo a esos equipos ya conocidos (como mucho 64 por red, 6 s en total) y queda en `logs\audit.log`. Si la lectura falla, la respuesta trae `error` con el motivo. No se guarda ni genera alertas |
| GET / PUT / DELETE | `/api/network/router/integration` | ✅ configuración no secreta del conector. La URL lleva la IPv4 privada del router; una IPv6 se rechaza con 400 ("solo admite IPv4 por ahora") |
| POST | `/api/network/router/integration/sync` | ✅ clientes DHCP por MAC exacta, un intento |
| GET / PUT | `/api/network/routed-interface` | ✅ interfaz elegida para las redes enrutadas (§5.5). `PUT` la guarda en `config.ini` cambiando solo su línea; si con el cambio el archivo ya no se pudiera leer, no lo toca y responde 400 diciendo qué corregir |
| GET | `/api/export/devices.csv` | ✅ descarga el inventario (la misma lista que `GET /api/devices`) en CSV. Con `?excel=1` (vale en los tres CSV), la variante para Excel en español: punto y coma, coma decimal y BOM UTF-8; con comas y sin BOM, Excel lo abre en una sola columna y con las tildes rotas. En esa variante la columna `ip` (aquí y en la presencia) va como `="192.168.1.10"`, que Excel trata como texto (si no, la lee como un número con puntos de miles), y `open_ports` va separado por ` / ` (con comas, «22,80» se abría como el decimal 22,8). En las dos variantes, una celda de texto que empieza por `=`, `+`, `-`, `@`, tabulador, retorno de carro o un apóstrofo sale con un apóstrofo delante para que la hoja no la ejecute como fórmula (los nombres los publica cada equipo); la importación quita exactamente ese apóstrofo, así que exportar y reimportar sin tocar nada no propone cambios |
| GET | `/api/export/devices.json` | ✅ lo mismo en JSON |
| GET | `/api/export/events.csv` | ✅ descarga el historial de eventos en CSV; `limit` de 1 a 100000 (5000 por defecto); `?excel=1` para Excel; `?legible=1` con nombre, hora local y el suceso en palabras |
| GET | `/api/export/events.json` | ✅ lo mismo en JSON |
| GET | `/api/export/presence.csv?days=N` | ✅ presencia por día de todos los equipos (1–366 días, 30 por defecto): una fila por equipo y día conocido, con los mismos números que la tira del panel; `?excel=1` para Excel. Se envía en streaming, equipo a equipo, así que un inventario grande no se monta entero en memoria ni deja la API sin responder mientras se descarga |
| GET | `/api/export/presence.json?days=N` | ✅ lo mismo en JSON (compacto, sin sangría, y también en streaming), con el resumen de la ventana de cada equipo |
| POST | `/api/import/labels` | ✅ importa nombres (`custom_name`), grupos (`device_group`) y notas (`notes`) desde un CSV —el de la exportación editado, o uno a mano con `mac`/`id` y `nombre`/`grupo`/`notas`—. Cuerpo JSON `{content_b64, apply}`: con `apply=false` solo describe los cambios fila a fila; con `true` los guarda todos en una transacción. Cruza por MAC (el id solo si no hay MAC), toca solo las columnas que trae el archivo (celda vacía = quitar), acepta `;`, `,` o tabuladores en UTF-8, Windows-1252 o UTF-16, y explica cada fila que no usa. Lo que Excel cambió al guardar (ceros a la izquierda, números largos, fechas y, en un CSV guardado en Windows-1252, los caracteres que no caben y quedan como `?`) va aparte en `excel_altered` y no se aplica. Las filas en blanco antes de la cabecera se saltan; dos columnas para el mismo campo (p. ej. `custom_name` y `nombre`) o una comilla sin cerrar dan 422 con el motivo, y `message` resume los recuentos. Máx. 1 MB (413 por encima, sea cual sea el tamaño) y 5000 filas |
| GET | `/api/maintenance/database` | ✅ estado de la base: ruta, tamaño (y del `-wal`), versión del esquema, filas por tabla y copias de seguridad |
| POST | `/api/maintenance/database/check` | ✅ comprueba la integridad (`PRAGMA quick_check`) y dice cuánto tardó |
| GET | `/api/backup` | ✅ estado de las copias de seguridad: activadas, cuántas se conservan, carpeta, la última (archivo, hora y tamaño) y el último fallo |
| POST | `/api/backup` | ✅ rehace ahora la copia de hoy (409 si `backup_keep = 0`) |
| GET | `/api/backup/copies` | ✅ todas las copias, con cuántos equipos, nombres y reglas lleva cada una, si se puede usar y por qué no; y lo que hay ahora, para comparar |
| POST | `/api/backup/restore` | ✅ vuelve a una copia al cerrar y abrir la aplicación: guarda antes la base de hoy y conserva la contraseña actual (solo desde esta PC) |
| DELETE | `/api/backup/restore` | ✅ cancela la vuelta pendiente (solo desde esta PC) |
| GET / PUT | `/api/notifications` | ✅ lee y guarda la configuración de Telegram, ntfy y correo. El token y la contraseña se guardan cifrados y nunca se devuelven |
| POST | `/api/notifications/test` | ✅ envía una notificación de prueba por los canales activos (400 si no hay ninguno) |
| GET | `/api/defense` | ✅ defensa ARP de esta PC: MAC de referencia y actual del gateway, si hay suplantación (`spoofed`) y si la entrada está fijada (`pinned`, `pinned_mac`) |
| POST | `/api/defense/baseline` | ✅ toma la MAC actual del gateway como referencia |
| POST | `/api/defense/pin` | ✅ fija en Windows una entrada ARP estática para el gateway (requiere administrador) |
| POST | `/api/defense/unpin` | ✅ retira esa entrada estática; responde `{ok, gateway, message}` |
| GET | `/api/auth/status` | ✅ **pública**: si hay cuenta creada, si la sesión es válida, si se exige autenticación y si el cliente es la propia PC |
| POST | `/api/auth/setup` | ✅ **pública**: crea el administrador (**solo desde localhost**); el usuario se guarda sin los espacios de alrededor y la cookie es para ese usuario |
| POST | `/api/auth/login` | ✅ **pública**, con freno contra fuerza bruta (429 + `Retry-After`): cada intento se anota antes de comprobar la contraseña, así que lanzarlos en paralelo no prueba más de los permitidos |
| POST | `/api/auth/logout` | ✅ cierra la sesión en el servidor (esa cookie deja de valer aunque se haya copiado; las demás sesiones siguen) y sus conexiones en vivo |
| POST | `/api/auth/password` | ✅ cambia la contraseña (`old_password`, `new_password`), revoca todas las sesiones y cierra sus conexiones en vivo; 422 si la actual no coincide o la nueva es débil (proponer una débil no cuenta como intento fallido) |
| WS | `/ws/live` | ✅ altas/bajas y métricas en vivo, `devices_delta` con solo los equipos que cambiaron (incluidos los retirados), latido `ping`/`pong`. Se cierra con 1008 cuando su sesión deja de valer (logout, cambio de contraseña, caducidad) |
| GET | `/openapi.json` | ✅ descripción OpenAPI de todas las rutas anteriores, en JSON. Las páginas `/docs` y `/redoc` están desactivadas (ver §5.1) |

Las respuestas grandes se comprimen con GZip para los clientes de la LAN (no para la propia
PC, donde solo costaría CPU). `GET /api/*` lleva `ETag`: quien reenvíe la etiqueta en
`If-None-Match` (un guion, un monitor) recibe un `304` sin cuerpo si la respuesta no cambió.
El panel no la envía, y en `GET /api/devices` la etiqueta cambia cada segundo en cuanto hay un
equipo en línea (`current_session_seconds` avanza con el reloj), así que ahí el `304` casi
nunca llega.

Reglas comunes a todas las rutas:

- `HEAD` sobre una ruta `GET /api/*` responde como el `GET`, sin cuerpo.
- Un cuerpo de más de 2 MB recibe `413` (la importación de etiquetas, el mayor que envía el
  panel, ocupa como mucho ~1,4 MB).
- `POST`, `PUT`, `PATCH`, `DELETE` y el WebSocket responden `403` si los lanza otra web desde el
  navegador: `Origin` con otro host:puerto que la propia aplicación (también `Origin: null`) o
  `Sec-Fetch-Site: cross-site`. Vale igual con y sin autenticación. Sin `Origin` (curl, guiones)
  se aceptan.
- Un `422` de validación lista los errores (`loc`, `msg`, `type`) sin repetir el valor recibido.

---

## 9. Modelo de datos (SQLite)

Tablas principales: `devices`, `device_profiles`, `device_metrics`, `device_daily`
(presencia y salud agregadas por equipo y día local), `scan_runs` (tramos en que la app
estuvo escaneando y qué redes observó), `device_networks` (red física de cada equipo, por la
MAC de su gateway), `router_traffic_samples`, `connection_events`, `rules`, `alerts`,
`settings` — fiel al
modelo especificado, con extensiones documentadas en `devices`
(`device_type` para el tipo inferido, `is_random_mac` para MAC aleatoria) e índices
para rendimiento. El esquema completo está en [`db/schema.sql`](db/schema.sql).

El esquema está **versionado** (`PRAGMA user_version`, actualmente 9: la v8 añade las tablas de
internet, velocidad, Wi‑Fi, vigilados, cambios y puertos de cada equipo; la v9, las redes
y los equipos revisados a mano y los avisos de puertos por dar) y se migra solo al iniciar, así que actualizar la aplicación no obliga a borrar la base ni pierde el historial.

**Copias de seguridad.** Con la aplicación abierta se hace una copia al día de la base en
`backups\` (junto a `lanmanager.db`): `lanmanager-AAAA-MM-DD.db`, con fecha local, y se
conservan las `backup_keep` más recientes (7 por defecto; solo se borran archivos con ese
nombre). Antes de migrar el esquema se guarda además la base tal cual estaba, y antes de
olvidar equipos, una copia propia de cada borrado (`lanmanager-olvido-AAAAMMDD-HHMMSS.db`,
hora local; se conservan las 5 últimas de ese nombre, así que olvidar otro equipo el mismo día
no pisa la copia que tenía al anterior). Cada copia se
hace con la API de copia de SQLite (es consistente aunque el escáner esté escribiendo), queda
en un solo archivo, se comprueba con `quick_check` y solo entonces sustituye a la anterior.
Ajustes, Copias de seguridad, las enseña todas y permite hacer una al momento. Para
**restaurar**: «Volver a esta» desde esta PC y «Cerrar y abrir ahora»; guarda
antes la base de hoy y conserva la contraseña actual. Si la base se estropea y no se puede leer,
al abrir la aplicación se ofrece volver a la última copia buena, y la dañada se guarda aparte. A
mano: cierra la aplicación, pon la copia en lugar de `lanmanager.db` (borrando
`lanmanager.db-wal` y `lanmanager.db-shm` si existen) y vuelve a abrirla. Las copias llevan
los mismos datos que la base, incluidos los secretos cifrados con DPAPI, que solo se pueden
descifrar con tu usuario de Windows.
Los secretos (token de Telegram, contraseña SMTP, clave de firma de sesiones) se guardan
**cifrados en reposo** con la protección de datos de Windows (DPAPI).

---

## 10. Limitaciones técnicas (documentadas, no ocultas)

- Solo funciona contra dispositivos del **mismo segmento de red** (misma LAN/Wi-Fi);
  no cruza VLANs.
- No funciona si el router tiene **aislamiento de clientes** (AP client isolation).
- No funciona si el router usa **ARP estático** o **Dynamic ARP Inspection** (común
  en redes de oficina gestionadas).
- El bloqueo IPv4 **deja de aplicarse** si esta PC se apaga o suspende; al cerrar
  normalmente, la aplicación restaura las entradas ARP.
- El bloqueo ARP no cubre IPv6. Algunos routers con aislamiento de clientes, ARP
  estático o Dynamic ARP Inspection requieren usar el control parental del router.
- El **antivirus/firewall** del dispositivo objetivo puede detectar el spoofing (es la
  misma técnica base que un ataque MITM).
- Una PC conectada por cable no recibe automáticamente el tráfico que el router
  conmuta entre otros clientes. El ranking de ancho de banda requiere contadores por
  cliente del router, SNMP/API compatible o convertir esta PC en gateway.
- Algunos dispositivos bloquean ping o no publican mDNS, SSDP, WSD ni SNMP. En esos
  casos la aplicación conserva la última evidencia válida, muestra su antigüedad y no
  inventa un nombre/modelo. SNMP solo aporta datos cuando el propio equipo expone el
  grupo `system` con la comunidad pública de lectura.
- La **revisión de puertos** solo mira TCP (un servicio UDP no sale), no se mira a sí misma (desde
  dentro, el cortafuegos de esta PC no actúa) ni a equipos detrás de otro router. Dice qué puerta
  está abierta, no si se puede forzar. Un equipo que no contesta a nada queda en «no se sabe».
- La **presencia por día** solo registra mientras la aplicación está abierta y escaneando:
  el resto del tiempo es "sin datos", no ausencia. Los días anteriores a la versión que la
  estrena son una estimación del historial, y en redes enrutadas solo se cuentan los
  avistamientos. Un equipo que no se haya visto desde que se instaló esa versión no figura
  "ausente" hasta su primera detección (aún no se sabe en qué red física está), y una red sin
  gateway identificable se distingue solo por su rango.
- La **red de un equipo** se identifica por la MAC de su gateway, no solo por el rango
  (192.168.0.0/24 y 192.168.100.0/24 son rangos de fábrica que se repiten). Las bajas, los
  avisos de "equipo caído" y el inventario inicial lo tienen en cuenta: conectarse a otra red
  física con el mismo rango ya no marca como caídos a los equipos de casa. Un equipo aún sin
  red anotada (o una red sin gateway identificable) se trata por su rango hasta su primera
  detección. La etiqueta de "red actual" que muestra el panel junto a cada equipo sí sigue
  siendo por rango.
- El Huawei EG8145V5/NETLIFE2 administra por HTTP sin TLS: su contraseña viaja en
  Base64, que no es cifrado. La integración exige una acción explícita desde
  `localhost`, no reintenta un fallo y nunca guarda esa contraseña en disco.

Estas limitaciones también se muestran dentro del propio dashboard.

---

## 11. Solución de problemas

| Síntoma | Causa probable / solución |
|---|---|
| "Npcap NO detectado" | Instala Npcap (§4.2) en modo compatible con WinPcap. |
| "NO tiene privilegios de administrador" | Ejecuta `run_server.bat` con clic derecho → *Ejecutar como administrador*. |
| El escaneo no encuentra nada, o solo unos pocos equipos | Confirma que estás conectado a la LAN correcta. Si Npcap no oye al router (algunos adaptadores Wi-Fi), la aplicación confirma cada IP con `SendARP` de Windows; en `logs\app.log` la línea "Descubrimiento combinado" dice cuántos vio cada método (directo, Windows, SendARP). Si ni así aparece nadie más que el router, la red aísla a los clientes entre sí (habitual en Wi-Fi de invitados u hoteles): desde ese equipo no se pueden ver. |
| La regla queda pendiente con "No se pudo resolver la MAC" | La aplicación consulta también la tabla de vecinos de Windows cuando Npcap no recibe respuestas ARP en Wi-Fi. Confirma que el dispositivo siga conectado y ejecuta el `.exe` como administrador. |
| No entro desde el celular | Usa `run_server_lan.bat` y abre el puerto 18765 en el Firewall (redes privadas). |
| "La cuenta debe crearse desde la propia computadora" | Es intencional: sin cuenta creada, cualquiera en la red podría quedarse con el panel. Abre `http://localhost:18765/` en esta PC, crea el administrador y luego entra desde el resto de la red. |
| "Demasiados intentos fallidos" | Protección contra fuerza bruta. Espera los segundos que indica el mensaje; un acierto reinicia el contador. |
| Cambié la contraseña y se cerró la sesión en otros dispositivos | Es intencional: cambiarla revoca todas las sesiones abiertas. |
| La gráfica de latencia del detalle dice "Gráfica no disponible" | Chart.js va incluido en la aplicación (`dashboard/vendor/chart.umd.min.js`), sin CDN ni internet: la política de seguridad del panel no permite cargarlo de fuera. Si falta el archivo solo se pierde esa gráfica; el resto funciona igual. |
| Al arrancar sale "ERROR de configuracion" (o una ventana con el mismo detalle en el `.exe`) | `config.ini` o una variable `LANMGR_*` tiene un valor que no se entiende. El mensaje dice la clave, el valor recibido y dónde está; corrígelo y vuelve a arrancar (reglas en §6). No se arranca "a medias" para no dejar, por ejemplo, el panel sin contraseña. |
| Abro `/docs` y no hay nada | Las páginas interactivas de la API están desactivadas (dependían de un CDN externo). Usa `/openapi.json` y la tabla de §8. |
| Se estropeó la base o quiero volver a como estaba ayer | Cierra la aplicación y restaura una copia de `data\backups\` (pasos en §9). La de antes de una actualización se llama `lanmanager-vN-previa-….db`, y la de antes de olvidar equipos, `lanmanager-olvido-….db`. |
| `python` no se reconoce | Reinstala Python marcando *"Add Python to PATH"*, o usa el lanzador `py`. |

Los registros quedan en `logs\app.log` (aplicación) y `logs\audit.log` (acciones
auditables, con marca de tiempo).

---

## 12. Autoarranque con Windows (opcional)

La aplicación **no se instala como servicio de Windows ni se registra para arrancar sola**:
ni el código ni el `.exe` crean servicios, tareas programadas o entradas de inicio.
`AdministradorLAN.exe` es una aplicación de **bandeja del sistema** (un icono junto al reloj
con "Abrir el panel", "Olvidé la contraseña…" y "Salir") que funciona mientras tu sesión de Windows está abierta. Si
quieres que arranque al iniciar sesión, crea la tarea a mano:

1. Abre el **Programador de tareas** → *Crear tarea…* (no "Crear tarea básica").
2. **General**: marca *Ejecutar solo cuando el usuario haya iniciado sesión* y *Ejecutar con
   los privilegios más altos*. Lo primero hace falta para que el icono de bandeja y el
   navegador aparezcan en tu escritorio; lo segundo, para escanear y bloquear sin que Windows
   pida confirmación (UAC) en cada arranque.
3. **Desencadenadores**: *Al iniciar sesión*.
4. **Acciones**: *Iniciar un programa* → `AdministradorLAN.exe`. Si usas el código fuente, pon
   `run_server.bat`: no hay bandeja y queda abierta una ventana de consola (ciérrala o pulsa
   `Ctrl`+`C` para detenerlo).

A tener en cuenta: el `.exe` **abre el panel en el navegador cada vez que arranca**; los datos
siguen junto al ejecutable (`data\` y `logs\`), sea cual sea la carpeta "Iniciar en" de la
tarea; y se cierra desde la bandeja con **Salir**, que además restaura los bloqueos activos.

---

## 12.bis Tests y CI

La suite de tests (pytest) cubre la API, los repositorios/BD, el versionado de
esquema, la resolución de fabricante por OUI, la inferencia de tipo, el servicio de
escaneo (con la red mockeada) y el bootstrap de Npcap. No requiere Npcap ni una LAN
real. Se pasa en Windows, como la aplicación: las pruebas de las copias de seguridad usan
bloqueos de archivo de Windows. Las del panel necesitan Node (sin él, se saltan).

```
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

En Windows, `run_tests.bat` hace lo mismo dentro de `.venv` y deja la salida en
`logs\tests.log`.

Cada `push` y cada `pull request` disparan el workflow de **GitHub Actions**
(`.github/workflows/tests.yml`), que corre la suite en Windows con Python 3.11, 3.12 y 3.13.

---

## 12.ter Compilar el ejecutable

`build.bat` (después de `setup.bat`) genera con PyInstaller dos ejecutables de un solo archivo
en `dist\`:

- `AdministradorLAN.exe`: el de entrega. Pide permisos de administrador al abrirse.
- `AdministradorLAN-test.exe`: el mismo programa sin elevación, para poder probarlo sin
  intervención.

Que existan los dos archivos no demuestra que arranquen, así que al terminar `build.bat`
**ejecuta el de prueba** con `--selftest`: levanta el servidor en `127.0.0.1` en un puerto
libre, con el escaneo automático apagado, comprueba que responde y sale. Lo hace sobre una
**copia en una carpeta temporal nueva**, con su propia base de datos vacía, para no leer el
`config.ini` ni tocar los datos que pueda haber en `dist\`. Si el autotest no devuelve 0,
`build.bat` termina con `RESULTADO: ERROR` aunque los dos `.exe` existan, y conserva esa
carpeta para revisarla. El detalle queda en `logs\build.log`.

`config.ini`, `data\` y `logs\` no van dentro del `.exe`: viven junto a él (ver
[`README_EJECUTABLE.md`](README_EJECUTABLE.md)).

---

## 13. Uso responsable

Esta herramienta es **exclusivamente para redes propias o administradas con
autorización**. La identificación pasiva usa anuncios estándar y conexiones TCP
breves a puertos confirmados. La integración del router solo inicia sesión cuando
el usuario entrega explícitamente sus credenciales locales y se limita a leer la
lista de clientes; no cambia configuración ni intercepta contenido.

---

## 14. Roadmap

- **Control desde el router** para cubrir IPv4/IPv6 sin depender de ARP.
- **Contadores autenticados del Huawei EG8145V5/Netlife**, solo si el firmware
  expone bytes reales por cliente (el conector de nombres/clientes ya está disponible).
- **Gráficas de consumo** por dispositivo únicamente con una fuente real compatible.

---

*Construido con Python, FastAPI, scapy y SQLite.*
