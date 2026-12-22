# Encargo de diseño: portada nueva, Internet, Wi‑Fi, Seguridad y puertos, En casa y ajustes

**Qué es:** el material para `/design` de todo lo que el servidor ya sabe hacer y todavía no tiene pantalla.
**Cuándo leerlo:** antes de tocar la portada, de añadir una vista o de diseñar cualquiera de las piezas de abajo.
**Estado:** LIENZO HECHO, SIN APROBAR (22-dic-2026): https://claude.ai/artifact/A924WMu8m6ofvvYWxmWVqR. No se implementa nada en
`dashboard/` hasta que el dueño lo apruebe. La parte del servidor está hecha y probada. De interfaz solo
hay la primera cifra de la portada («Internet · Funciona»), el aviso de corte y, en la ficha, «Puertos abiertos» con su
botón, hecho con piezas que ya existían (`renderDrawerPorts` en `dashboard/app.js`): funciona, falta su diseño.
**Guía que se sigue:** `C:\Users\steve\.claude\prompts\diseno-de-interfaces.md` entera. No es un escaparate: es una
herramienta de uso diario, pero con color e identidad.

## 0. El encargo

- **Quién la usa:** el dueño de la casa y gente que no sabe de redes. En PC (1280 a 1920 px) y en el móvil por la
  red de casa (375 px).
- **Tarea principal:** en cinco segundos, saber **si hay internet, quién está en casa y si algo pide su atención**;
  y cuando algo falla, saber **dónde está el fallo y qué hacer**.
- **Lo más importante de la portada:** el estado de internet, con palabras. Después, lo que requiere atención.
- **Dolor medido** (revisión visual del 22-dic-2026, en navegador):
  - «Requiere atención» empieza en y=397 a 1280 px y en y=755 a 375 px: en el móvil queda casi fuera de la primera
    pantalla. En la prueba de grises gana el botón azul «Escanear ahora», aunque el escaneo ya se hace solo.
  - Las seis cifras pesan lo mismo: «Nuevos 0» se ve igual que «Internet falla».
  - La portada es gris y sin foco. El dueño ya rechazó por aburridas otras interfaces grises.
  - Marcar de quién son 20 equipos pide abrir 20 fichas.
- **Sistema visual:** el del panel (`dashboard/styles.css:17-79`: tokens, dos temas, Segoe UI Variable, Cascadia Mono
  solo para IP y MAC, rejilla de 4 px, radios 4 a 12 px). Se puede **añadir** un color de identidad y colores de
  gráfico como tokens nuevos en los dos temas; no se cambian los de estado.

### Lo que no se quiere
Pantalla toda gris; rejilla de tarjetas idénticas; degradados decorativos; emojis como iconos; etiquetas en
mayúsculas sobre cada bloque; botones píldora; velocímetros de aguja para la velocidad; mapas de red con líneas que
no dicen nada; cifras sin decir de cuándo son; un «100 %» o un «0» cuando no hay datos.

## 1. Dónde va cada cosa (recomendación; el lienzo puede mejorarla)

| Vista | Qué lleva |
|---|---|
| **Resumen** | Estado de internet en grande → «Requiere atención» → «En casa» → resumen de hoy → el resto |
| **Internet** (nueva) | Ahora y «¿Qué falla?» · línea de tiempo y cortes · velocidad · Wi‑Fi · consumo de la casa · informe |
| **Dispositivos** | Lo de hoy, más el modo «revisar uno tras otro». En la ficha: «¿Qué le pasa?» y «Qué cambió» |
| **Análisis** | Lo de hoy, con **Seguridad** (y dentro, **Puertos**) como primer apartado |
| **Ajustes** | Apartado nuevo **General** arriba; asistente de avisos; copias |

La barra inferior del móvil tiene seis botones y no caben siete con letra de 12 px: decidir qué pasa a «Más».

## 2. Piezas: qué enseña cada una y en qué estados

Las rutas y formas exactas están en la sección 3. «No se sabe» se pinta siempre distinto de «mal» y de cero.

1. **Portada.** Bloque de internet con tres estados: funciona (con «responde en 21 ms» y la hora), falla (qué falla,
   desde cuándo, qué hacer, botón «¿Qué falla?») y no se sabe (última comprobación). «Escanear ahora» pasa a
   secundario. El aviso de «sin administrador» va entero en Reglas y al bloquear; en el resto, una línea corta.
   A 375 px tienen que verse, sin desplazar, internet y el primer aviso completo.
2. **Internet › ahora.** Cadena de tres eslabones: esta PC → router → internet (y nombres de páginas), con el primero
   que falla señalado. «¿Qué falla?» mide en vivo y pinta cada eslabón según llega. Para qué da la conexión:
   videollamadas, juegos, vídeo (sí, no o no se sabe). Ocho estados (sección 3.1).
3. **Internet › línea de tiempo.** 24 h o 7 días, con cuatro estados: bien, inestable, corte y **sin datos** (PC
   apagada: con trama, no un hueco). Debajo, los cortes con su frase. Dos avisos honestos: qué cuenta como corte y
   que con la PC apagada no se mide.
4. **Internet › velocidad.** Botón de medir con progreso por fases (latencia, bajada, subida), resultado grande,
   comparación con el plan contratado, historial y qué pasa cuando alguien descarga. Sin plan escrito: invitar a
   escribirlo. Medida por Wi‑Fi: decir que por cable puede dar más. Aviso de que gasta datos.
5. **Internet › Wi‑Fi.** La red propia con su señal en palabras y un medidor que se mueve en vivo al caminar;
   «mide aquí» para apuntar cada sitio de la casa (Sala, Cocina…) y verlos ordenados; canales con vecinos y el
   consejo de cambio cuando lo hay. Estados: sin adaptador Wi‑Fi, por cable, permiso de ubicación apagado en Windows.
6. **Internet › consumo de la casa.** Solo si el router lo cuenta. Ahora (bajada y subida) y las últimas 24 h.
   Estados: apagado (explicar y encender), el router no lo ofrece, tramo sin dato.
7. **Internet › informe para el proveedor.** Texto listo para copiar o descargar, con lo medido. Vista previa.
8. **Seguridad.** Lista por gravedad (alta, media, baja, para saber), cada punto con qué pasa y qué hacer, y «Está
   bien así» que lo aparta sin borrarlo. Decir qué se miró y qué no: el router solo se consulta al pulsar «Comprobar».
   Estado limpio: «Nada que arreglar en lo que se pudo mirar», con lo que quedó sin mirar.

   **8b. Seguridad › puertos.** Un puerto abierto es una puerta: qué equipo la tiene, si es un riesgo y cómo se cierra.
   - De toda la red: botón «Revisar la red» con avance por equipos («3 de 12») y «Parar»; equipos con el peor primero.
   - De un equipo, en su ficha (lo que más control da: **el dueño pidió este botón expresamente**): revisar, parar,
     los 65 535, y en cada riesgo «Ya lo cerré, compruébalo» con sus tres respuestas: cerrado, sigue abierto, no se sabe.
   - Estados: sin revisar · en marcha · nada abierto · con riesgos · **no contestó a nada (no se sabe, no es «limpio»)** ·
     no se puede ahora y por qué (apagado, otra red, es esta PC) · falló · hay otra revisión en marcha.
   - Lo abierto que no es un riesgo se ve sin alarma. «Se llega desde internet» es lo más grave que puede salir.
   - **El mismo riesgo se repite en equipos iguales** (visto en una red real: varias cámaras de una marca, todas con el
     mismo aviso). Se agrupa por riesgo, «Control de cámaras: 4 equipos», con la solución una vez y la lista dentro.
   - Revisión automática semanal: interruptor apagado de fábrica, que diga que solo cubre los equipos registrados a mano
     (`automatic_covers`) y, si son 0, qué falta (dar nombre a los tuyos y hacer una revisión a mano).
9. **En casa.** Una persona por dueño: en casa desde las…, fuera desde las…, o no se sabe y por qué. «Avísame cuando
   llegue o se vaya» por persona. Si nadie tiene dueño puesto: cómo empezar. Aclarar que se deduce de su móvil.
10. **Resumen de hoy.** De tres a siete líneas con su nivel. Activar que llegue cada noche a una hora.
11. **Revisar uno tras otro.** Tarjeta grande por equipo sin revisar: qué parece, desde cuándo, y en la misma pantalla
    nombre, de quién es y «mío / de casa / visita / no lo conozco». Avanza solo, con contador («7 de 20»), saltar,
    deshacer y teclado (1 a 4). También en lote desde la lista.
12. **Ficha › «¿Qué le pasa?».** Tarda unos 10 s: router, equipo y servicios, cada uno con su resultado, y un veredicto
    con qué hacer. Seis veredictos (sección 3.4).
13. **Ficha › «Qué cambió».** Línea de tiempo: cambió de fabricante, modelo o tipo, o abrió o cerró un puerto.
14. **Ajustes › General.** Los 13 ajustes en sus cuatro grupos, con ayuda, unidad y límites; «se aplica al reiniciar»
    cuando `pending`; abrir con Windows; vigilar internet; ver desde el móvil.
15. **Asistente de avisos.** Paso a paso, ntfy primero: instalar la app, tema secreto generado, código QR, enviar
    prueba y confirmar que llegó. Telegram y correo como alternativas.
16. **Primera vez.** Tres pasos que se marcan solos: di cuáles son tuyos, elige qué vigilar, pon avisos.
17. **Copias.** Lista con fecha, tamaño y qué lleva dentro (equipos, con nombre, reglas), y «Volver a esta». Se aplica al
    cerrar y abrir la app, guarda antes la base de hoy y **no cambia la contraseña**. Estados: ninguna copia, copia que no
    vale (con su motivo), vuelta pendiente (con «Cancelar»), hecha y fallida. Solo se puede desde esta PC: desde el móvil,
    decirlo.
18. **Contraseña olvidada.** En la pantalla de entrar, una línea: se quita desde el icono junto al reloj de la PC donde
    corre la app («Olvidé la contraseña…»). Desde otro equipo no se puede, y hay que decir por qué.

### Pendiente de la revisión anterior, para resolver aquí
- Palabras: «Gateway» → «Router»; «MAC privada» → «Dirección cambiante»; «Latencia en la LAN» → algo que se entienda.
  Lo de `config.ini`, `-wal`, `-shm` y «esquema v9», dentro de «Detalles técnicos». Las dos primeras están fijadas
  por pruebas: se cambian con el lienzo aprobado, a la vez que esas pruebas.
- «En línea» junto a «no responde a ping» parece una contradicción.
- «Conexión» al lado de «Estado» en la tabla de Dispositivos.
- Funciona y no se toca: la vista previa de la regla en palabras, los textos de estado honestos y «Deshacer».

## 3. Lo que da el servidor

Textos ya redactados: `title`, `explanation`/`text` y `action` se enseñan tal cual. `null` = no se sabe.

### 3.1 Internet
- `GET /api/internet?hours=24&days=30&buckets=96` → `current`, `summary`, `timeline`, `outages`, `outage_counts`,
  `daily`, `criteria`.
- `current`: `enabled`, `status`, `checking`, `title`, `explanation`, `action`, `measured_at`, `medium`
  (`wifi`|`cable`), `signal_pct`, `router {ok,ms}`, `internet {ok,ms,loss_pct}`, `dns {ok,ms}`, `outage`,
  `quality {level, uses {videollamadas,juegos,video}, loss_known}`.

| `status` | `title` |
|---|---|
| `ok` | Internet funciona |
| `sin_red` | Esta PC no está conectada a ninguna red |
| `router` | Esta PC no llega al router |
| `proveedor` | El router funciona, pero no hay internet |
| `sin_distinguir` | No hay internet (no se puede saber si es el router o el proveedor) |
| `dns` | Hay conexión, pero no se encuentran las páginas |
| `vpn` | No hay internet a través de la VPN |
| `portal` | La red pide iniciar sesión |
| `null` | Aún no se ha medido la conexión · Sin una medición reciente · Comprobando la conexión… |

- `timeline[]`: `from`, `to`, `state` (`ok`|`inestable`|`corte`|`sin_datos`), `observed_seconds`, `down_seconds`,
  `latency_ms`, `loss_pct`. `outages[].text` es una frase; sin final conocido, lo dice.
- `summary`: `observed_seconds`, `down_seconds`, `availability_pct`, `outages`, `latency_p50_ms`, `latency_p95_ms`,
  `loss_avg_pct`, `router_p50_ms`.
- `POST /api/internet/check` mide ahora; cada capa llega por WebSocket (`{"type":"internet_check"}`).
- `GET /api/internet/speedtests` → `tests[]` (`timestamp`, `medium`, `signal_pct`, `download_mbps`, `upload_mbps`,
  `latency_ms`, `jitter_ms`, `truncated`, `plan {level,download_pct,text}`, `bufferbloat {level,extra_ms,text}`),
  `running`, `phase`, `typical_download_mbps` (con 3 pruebas o más), `plan`. `POST /api/internet/speedtest`: 409 si ya
  hay una en marcha, 502 si falla. Progreso por WebSocket (`speedtest`: `latencia`, `bajada`, `subida`, `fin`).
- `GET /api/internet/report.txt?days=30`: texto llano.

### 3.2 Wi‑Fi y consumo
- `GET /api/wifi?scan=true` → `available` (si es falso: `title`, `explanation`, `action`), `connection {ssid,
  signal_pct, signal_text, rssi_dbm, channel, rx_mbps, tx_mbps, standard, secured}`, `networks[]`, `analysis
  {current_channel, channels[] {channel,load,networks,current}, recommendation {channel,text}, warnings[], nearby}`.
- `GET /api/wifi/signal`: solo la señal, en milisegundos. `GET|POST /api/wifi/spots` (`place`; tarda unos 3 s) →
  `places[]` con `quality` (excelente, buena, justa, mala), `signal_pct`, `router_ms`, `loss_pct`. `DELETE …/{id}`.
- `GET /api/router/traffic?hours=24` → `enabled`, `now {down_mbps,up_mbps,at}`, `points[]` (`down_bytes`, `up_bytes`),
  totales. Nace apagado (`router_traffic`).

### 3.3 Casa, resumen y seguridad
- `GET /api/people` → `people[] {name, devices, state (en_casa|fuera|null), since, exact, last_seen, reason}` y
  `notify[]`. `exact:false` = «al menos desde». Motivos: «No tiene ningún móvil ni reloj asignado.», «No se sabe: la
  app lleva menos de 15 minutos mirando la red.»
- `GET /api/digest` → `label` y `lines[] {key, level (bad|warn|info|ok|none), text}`.
- `GET /api/security` → `findings[] {key, severity (alta|media|baja|info), title, text, action, device_id}`,
  `accepted[]`, `counts`, `checked {devices, router (null = no se le preguntó), wifi}`. `POST …/check`, `…/accept`,
  `…/reopen` (`key`). Además `ports_reviewed`: a cuántos equipos se les han mirado los puertos.
- `GET /api/ports` → `devices[]` (peor primero), `counts {alta,media,baja}`, `never_reviewed`, `automatic`,
  `automatic_covers`, `network_reviewed` (si esta red ya se revisó a mano), `router_read`, `known_ports` (78) y `review
  {running, automatic, level, total, done, current[] {device_id, name, checked, total}, failed[] {name, reason},
  skipped[], cancelled, interrupted (la PC cambió de red o se suspendió)}`.
- Equipo: `can_review`, `why_not`, `reviewed_at`, `level` (`rapida`|`completa`), `answered` (`null` nunca, `false` no
  contestó), `complete` (`false` = dejó de contestar a la mitad: no se sabe todo lo que tiene abierto), `worst`, `ports[] {port, service, severity (alta|media|baja|null), action, internet (true|false|null),
  banner, accepted, security_key, open_url, first_seen, last_open}`, `closed[] {port, service, closed_at}`.
- `POST /api/ports/review` (`device_id`, `level`) → 202, o 409 con el motivo. `DELETE` la para. El avance llega por
  WebSocket (`port_review`). `GET /api/devices/{id}/ports` trae un equipo y `review`.
- `POST /api/devices/{id}/ports/{port}/check` → `fixed` (`true`|`false`|`null` = no contestó). Hasta 7 s.

### 3.4 Equipos
- `POST /api/devices/{id}/diagnose` → `verdict`, `title`, `text`, `action`, `steps[] {name, ok (true|false|null),
  detail}`. Veredictos: `ok` se conecta bien · `equipo` el problema es suyo · `pc` está entre esta PC y el router ·
  `ausente` no está en la red · `mudo` está y no contesta (no significa que falle) · `no_se_sabe` es de otra red.
- `GET /api/devices/{id}/changes` → `changes[] {timestamp, kind (manufacturer|model|type|port_open|port_closed), before, after}`.
- `PATCH /api/devices/{id}`: `custom_name`, `owner`, `trust`, `custom_type`. `GET /api/devices` trae lo demás.

### 3.5 Ajustes
- `GET|PUT /api/settings`: `settings[] {key, group (Acceso|Vigilancia|Avisos|Historial), label, help, kind
  (choice|int|bool), value, running, default, pending, locked, unit, minimum, maximum, choices}`.
- `GET|PUT /api/preferences`: `internet_monitor`, `passive_dhcp`, `plan_down_mbps`, `plan_up_mbps`, `speedtest_auto`,
  `router_traffic`, `port_review_auto`, `daily_digest`, `daily_digest_time`, `notify_people`. Se aplican al momento.
- `GET|PUT /api/startup` → `{supported, enabled, stale, detail}`. `GET|POST /api/backup` → `{enabled, keep, count,
  last, last_error, restore}`. `GET /api/backup/copies` → `copies[] {file, kind
  (diaria|olvido|actualizacion|antes_de_volver), at, size, devices, named, rules, usable, problem}`;
  `POST|DELETE /api/backup/restore` (`file`) prepara la vuelta o la cancela. `GET /api/notifications` → `{enabled, config {telegram, ntfy, email}, missing}`.

**Técnica:** HTML, CSS y JavaScript puros, sin librerías; CSP `script-src 'self'` (nada en línea ni de un CDN);
gráficos en SVG propio; el código QR lo dibuja el propio panel.

## 4. Datos con los que se diseña

**Medidos** en una copia de la base real (22-dic-2026): 136 equipos registrados en 6 redes, 20 sin revisar esta
semana, 52 sin identificar, 4 vigilados, 198 alertas sin leer y ninguna crítica. Internet: responde en 21 ms, router
en 3 ms, 0 % de pérdida, por Wi‑Fi. Señal 94 %, «excelente», canal 116, Wi‑Fi 6. Hallazgo real de seguridad: «20
equipos de esta semana sin revisar» / «Todavía no dijiste si son tuyos, de casa o de visita. Un intruso se escondería
ahí.» Resumen real: «Internet: hoy no hay mediciones.», «Vigilados: no se miró la red, así que no se sabe cómo están.»
Los puertos del lienzo se rotulan como ejemplo.

**De ejemplo, con la forma real** (la vigilancia aún no ha corrido en la casa: no hay cortes ni velocidades medidas;
en el lienzo se rotulan como ejemplo):
- Personas: Ana, en casa desde las 18:42; Luis, fuera desde las 07:55; Marta, no se sabe.
- Cortes: «De 21:03 a 21:17 (14 min): …» y «Desde las 02:10, al menos 6 min: … No se sabe cuándo volvió, porque se
  apagó la vigilancia.»
- Velocidad: «Llegan 212 de los 300 Mbps contratados (71 %). La prueba se hizo por Wi‑Fi: repítela por cable antes de
  reclamar, porque el Wi‑Fi también limita.»
- Puertos: «Cámara patio»: 23 Telnet (alta, dice «BusyBox v1.12.1 telnetd»), 554 vídeo en directo (baja), 80 página web
  (sin riesgo, con enlace); ya cerrado: 5900. «Teléfono · .39»: no contestó a nada. «PC sala»: 445 y 3389 (media).
- Sitios: Sala 88 % excelente, Cocina 61 % buena, Dormitorio 34 % mala.

**Casos densos:** 0 y 12 personas; 0 y 40 cortes en 30 días; nombre de equipo de 120 letras; 25 hallazgos; línea de
tiempo entera sin datos; primer arranque, con todo vacío.

## 5. Tableros que se piden

1. Portada: todo bien, corte de internet y «no se sabe»; 1280 px oscuro y claro, y 375 px.
2. Internet completa a 1280 px (oscuro y claro) y a 375 px; con corte en marcha y con «¿Qué falla?» midiendo.
3. Wi‑Fi con sitios medidos, y sin Wi‑Fi.
4. Seguridad con hallazgos y limpia. Puertos: red a medio revisar, y la ficha de un equipo con riesgos, sin contestar y
   recién arreglado.
5. En casa y resumen de hoy: con gente, vacío y «no se sabe».
6. Revisar uno tras otro, a 1280 y 375 px.
7. Ficha con «¿Qué le pasa?» en curso y terminado, y «Qué cambió».
8. Ajustes › General, asistente de avisos, copias (con una vuelta pendiente), primera vez y contraseña olvidada.
9. Caso denso.

Si hay que elegir, el orden de prioridad es 1, 2, 5, 6, 4, 7, 8, 3.

## 6. Verificación (no negociable)

Capturas a 375, 768, 1280 y 2560 px, en claro y oscuro y con la letra al 200 %, comparadas con el lienzo aprobado;
texto ≥ 4,5:1, bordes de campos, iconos y gráficos ≥ 3:1; todo con teclado; estado nunca solo por color; consola sin
errores; pruebas del panel con el arnés de Node (`tests/test_panel_*`, `tests/test_revision_*`); y el subagente
`revisor-de-interfaces` en contexto limpio antes de darlo por terminado.

## 7. Para lanzar (ya se lanzó el 22-dic-2026; queda por si hay que rehacerlo)

Pegar en el chat el prompt que empieza por `/design` (el completo lo escribe la sesión en la conversación). Versión
corta: `/design Lee docs/ENCARGO_DISENO_pantallas_nuevas.md y C:\Users\steve\.claude\prompts\diseno-de-interfaces.md y
diseña la portada nueva y las pantallas de Internet, Wi‑Fi, Seguridad y puertos, En casa y Ajustes del Administrador LAN`
