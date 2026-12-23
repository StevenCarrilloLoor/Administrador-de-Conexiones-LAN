# Frases y datos que cambian con el lienzo, por archivo

**Qué es:** cada frase que hoy escribe la aplicación y que las pantallas nuevas dicen de otra manera, con su sitio en el código, y los datos que falta enviar.
**Cuándo leerlo:** al cambiar una frase de las pantallas del lienzo (`docs/ENCARGO_DISENO_pantallas_nuevas.md`). **Estado:** CERRADO el 22-dic-2026: lienzo aprobado y pantallas programadas (§6.sexdecies del CHANGELOG). Queda como referencia de por qué una frase es así. La columna «Hoy» es lo que había en `33e0e85`.
**Fuente:** las dos revisiones del lienzo del 22-dic-2026; las frases nuevas son las del lienzo ya corregido. Cada línea citada se comprobó en el código ese día sobre `33e0e85`; si el código se movió, buscar la frase, no la línea.

## Reglas comunes

- Un nombre por cosa: «En línea» / «Sin conexión» para equipos; «En casa» / «Fuera» para personas; «por revisar» solo para decir de quién es un equipo; «puertos» siempre con la palabra; «dueño», no «asignado»; «dirección cambiante», no «MAC privada»; «cerrar y abrir», no «reiniciar» (el router sí se reinicia).
- «Esta PC» solo en la propia PC. Mirando desde un móvil, «La PC».
- Primero lo que pasa, detrás el nombre técnico en pequeño. Lo que suelta el aparato y las variables, dentro de «Detalles técnicos», plegado.
- Las pruebas que comparan la frase antigua se cambian en el mismo commit que la frase, con el porqué: aquí cambia el requisito, no se arregla una prueba para que pase.

## Internet

| Dónde | Hoy | Nuevo |
|---|---|---|
| `agent/internet_monitor.py:127` | «Esta PC llega al router, a internet y a los nombres de las páginas.» | «Esta PC llega al router y a internet, y encuentra las páginas.» |
| `agent/internet_monitor.py:130` | «No hay cable ni Wi‑Fi con un router detrás, así que no se puede saber…» | «Ni por cable ni por Wi‑Fi, así que no se puede saber si internet funciona en casa.» |
| `agent/internet_monitor.py:148` | «Prueba a abrir la página del router: si abre, el fallo es del proveedor.» | «Escribe {IP del router} en el navegador. Si se abre la página del router, el fallo es del módem, de la línea o del proveedor; si no se abre, reinicia el router.» La IP hay que pasarla a `explicar()`: hoy no la recibe |
| `agent/internet_monitor.py:151-152` | «…falla el servicio que traduce los nombres de las páginas (DNS). Se nota como «no se puede acceder a este sitio» en todo.» | «…El navegador dirá «No se puede acceder a este sitio» con cualquier página.» |
| `agent/internet_monitor.py:153` | «Reinicia el router. Si se repite, cambia el DNS de esta PC a 1.1.1.1 u 8.8.8.8.» | «Reinicia el router. Si se repite, llama a tu proveedor y dile que hay conexión, pero no se encuentran las páginas.» |
| `agent/internet_monitor.py:157` | «…si no, de tu proveedor.» | «…si no, del módem, de la línea o del proveedor.» |
| `agent/internet_monitor.py:175` | «…Si los nombres de las páginas funcionan no se pudo comprobar.» | «Esta PC llega al router y a internet. Falta comprobar si se encuentran las páginas.» |
| `agent/internet_monitor.py:488-494`, `CAUSA_CORTA` | «el router funcionaba: falló el módem, la línea o el proveedor» para cortes acabados y en marcha | Acabado: «De 21:03 a 21:17 (14 min). El router funcionaba; falló el módem, la línea o el proveedor.» En marcha, en presente: «Desde las 21:03, y sigue. El router funciona; el fallo está en el módem, la línea o el proveedor.» La usan la pantalla, el aviso «Volvió internet» y el informe |
| `agent/internet_monitor.py:922-923` | «Nombres de páginas» · «Se traducen en 12 ms» | «Las páginas» · «Se encuentran en 12 ms» |
| `agent/internet_monitor.py`, `report()` | «outages» trae los cortes de 30 días | La pestaña «24 horas» enseña solo los de ese periodo; el informe, todos |
| `agent/internet_report.py:42` | «0.09 %» | «0,09 %» |

## Resumen del día y En casa (`agent/household.py`)

| Línea | Hoy | Nuevo |
|---|---|---|
| 91 | «No tiene ningún móvil ni reloj asignado.» | «Ningún móvil ni reloj está a su nombre.» |
| 99 | «la app lleva menos de 15 minutos mirando la red» | «la app se abrió hace menos de 15 minutos»; si no se cerró, «la app volvió a mirar la red hace menos de 15 minutos» |
| Al pie de la pantalla | No existe | «Un móvil dormido se desconecta a ratos: por eso esperamos 15 minutos sin verlo antes de decir que alguien se fue.» |
| 130 | «Su móvil está en la red. Pudo llegar antes: la app no miraba.» | «Su móvil está en línea. Pudo llegar antes: la app no miraba.» |
| 193 | «Internet se cortó 2 veces, 15 min en total.» | Con un corte en marcha: «…, 15 min hasta ahora.» |
| 233 | «Seguridad: 1 punto de gravedad alta por revisar.» | «Seguridad: 1 riesgo alto por arreglar.» |
| 234-238 | «Última velocidad: 212 Mbps…» | «Última velocidad, hoy a las 18:05: 212 Mbps de bajada y 38 de subida.» El `SELECT` tiene que traer también `timestamp` |
| `resumen_del_dia` | No explica el rato sin mirar | Línea de nivel `none`: «La app estuvo cerrada de 17:57 a 19:24: de ese rato no se sabe nada.» Sale del hueco entre los dos últimos tramos de `scan_runs` |

Falta enviar: la hora desde la que no se mira la red («No se sabe: la red no se mira desde las 14:20») y la hora a la que se abrió la app («La app se abrió a las 19:24. En unos minutos se sabrá.»). `mirando_desde()` ya la calcula; por confirmar si llega al panel.

## «¿Qué le pasa?» (`agent/device_diagnosis.py`)

| Línea | Hoy | Nuevo |
|---|---|---|
| 21-25 | «no contesta al ping» · «pierde el 20 %» | «no contesta» · «pierde 2 de cada 10» (se envían 10 pruebas) |
| 40 | «No se sabe si está encendido: …» | «No se sabe si está en línea: …» |
| 61 | «Sus servicios» | «Sus funciones de red» |
| 68 | «El router contesta con 180 ms, pierde el 30 %: a todos los equipos los verás lentos desde aquí.» | «El router tarda en responder (180 ms) y pierde 3 de cada 10 mensajes. Desde aquí verás lentos todos los equipos.» |
| 79-80 | «… no está en la red» · «No contesta y el último barrido tampoco lo vio.» | «… está sin conexión» · «No contesta, y la última vez que se miró la red tampoco estaba.» |
| 84 | «Está en la red, pero suele contestar siempre y ahora no.» | «Está en línea, pero suele contestar siempre y ahora no.» |
| 86-87 | «… está en la red y no contesta a las pruebas» · «…ignoran el ping…» | «… está en línea, pero no contesta a las pruebas» · «Muchos móviles y teles no contestan a estas pruebas: no significa que falle.» |
| 90-92 | «Contesta con 92 ms, pierde el 20 %, y el router va bien: el problema está en su lado.» · «…el router no contesta al ping…» | «Tarda en responder (92 ms; el router, 3 ms) y pierde 2 de cada 10 mensajes: el problema está en su lado.» · «…el router no contesta, así que no se pudo comparar». Decir solo lo que falla: puede ser una cosa sin la otra |
| 93-94 | «Casi siempre es poca señal Wi‑Fi… usa la banda de 5 GHz…» | «Acércalo al router o ponlo por cable. Si está lejos y usa la red de 5 GHz, prueba la de 2,4 GHz, que llega más lejos.» |
| 96-97 | «Contesta con 4 ms, sin pérdidas.» · «No contesta al ping, pero sus servicios sí.» | «Responde rápido (4 ms) y sin pérdidas.» · «No contesta a la prueba, pero sus funciones de red sí.» |
| 98 | «Si aun así va lento, el problema está en internet o en el propio equipo, no en tu red.» | «Ahora mismo la red va bien hasta {equipo}. Si va lento, mira internet o el propio equipo; si falla a ratos, repite la prueba cuando pase.» |

## Identificación y avisos

| Dónde | Hoy | Nuevo |
|---|---|---|
| `agent/identity_explain.py:16, 18, 37, 153-165` | «Creemos que es «Móvil (Android)» por el sistema que dice al conectarse y el prefijo de su MAC…» | «Creemos que es un móvil Android: lo dice al conectarse, y su fabricante es Samsung.» |
| `agent/identity_explain.py:44-48` | «Este equipo oculta su fabricante a propósito (MAC privada)… apaga su Wi-Fi un momento…» | «Tiene dirección cambiante: no dice su marca ni qué es. ¿Será de casa? Apaga el Wi‑Fi de los móviles de uno en uno, espera dos minutos y mira en Dispositivos si «{equipo}» queda «Sin conexión».» |
| `api/routers/tools.py:951` | Aviso de prueba: «Administrador de Conexiones LAN» | Título «Administrador LAN» y texto «Aviso de prueba: los avisos funcionan.» |
| `dashboard/login.html:85` | «Tras varios intentos fallidos el acceso se frena unos minutos.» | «Si fallas varias veces, tendrás que esperar unos minutos para volver a probar.» |
| `dashboard/login.js:54` | «…solo se crea desde esta misma PC, en localhost.» | «La cuenta de administrador solo se crea en la PC donde está instalada la aplicación. Desde otros equipos solo se puede iniciar sesión.» |
| `dashboard/index.html:541-542` | «Los teléfonos nuevos que ocultan su marca salen en Alertas, no aquí.» | «Los nuevos con dirección cambiante, como muchos teléfonos, no avisan: salen en Alertas. En la pantalla «En casa» puedes pedir también quién llega o se va y el resumen de cada noche.» |
| `dashboard/index.html:812-815` | «Bloquear», «Desbloquear» y «Dejar de vigilar» siempre | «Bloquear internet»; las otras dos, solo si alguno de los marcados está bloqueado o vigilado |
| `dashboard/index.html:498, 588` | «Defensa ARP» | «Defensa de esta PC» |
| `dashboard/app.js:2421` | «desde hace 27 min» | «desde las 19:05» si fue hoy; «desde el 16 dic» si fue otro día |
| `dashboard/app.js:3167` | «17,5 % del tiempo con registro en la red · 3 h de 17 h 10 min» | «En línea el 17,5 % del tiempo que se miró: 3 h de 17 h 10 min.» |
| `dashboard/app.js:3177` (y 3005-3010) | «En la red · Ausente · Sin datos» | «En línea · Sin conexión · No se sabe» («Estimado» se queda) |

## Puertos y seguridad

**Forma nueva de cada riesgo.** Hoy `agent/port_review.py` guarda un solo texto por puerto y `agent/security_review.py:65` compone «{equipo}: {servicio}». Cada riesgo pasa a llevar por separado: título para uno y para varios, nombre técnico, porqué, qué hacer (pasos si los hay) y si **se cierra** o **se protege**.

| Puerto | Título, uno | Título, varios | Nombre técnico | Botones |
|---|---|---|---|---|
| 23 | «{equipo} se puede manejar desde tu red» | «{n} cámaras se pueden manejar desde tu red» | «Telnet, puerto 23» | «Abrir su página», «Ya lo cerré, compruébalo» |
| 37777 | «{equipo} deja entrar a su control» | «{n} cámaras Dahua dejan entrar a su control» | «Control de cámaras Dahua, puerto 37777» | «Ya lo hice»; con varios, «Ya lo hice en todas» y uno por equipo |
| 3389 | «{equipo} deja entrar a su escritorio» | «{n} PC dejan entrar a su escritorio» | «Escritorio remoto de Windows, puerto 3389» | «Ya lo cerré, compruébalo», «Está bien así» |
| 554 | «Comprueba que el vídeo de {equipo} pida contraseña» | «Comprueba que el vídeo de {n} cámaras pida contraseña» | «Vídeo en directo (RTSP), puerto 554» | «Ya lo hice» |

- **Porqué y qué hacer.**
  - 23: «Cuando alguien entra por ahí, su contraseña queda a la vista de cualquiera en tu red. Además, es por donde entran los virus de cámaras y routers.» Pasos: «1. Abre su página (botón de abajo). 2. Busca «Telnet» en Red o en Seguridad y apágalo. 3. Si no aparece, actualiza su programa interno o quítale internet.» Con varios equipos, el paso 1 es «Abre la página de cada una (botón junto a su nombre).» y el botón, «Ya lo cerré en todas, compruébalo».
  - 37777: «Las versiones antiguas tienen fallos conocidos.» · «Actualiza su programa interno y usa una contraseña larga.»
  - 3389: «Es normal si lo usas.» · «Si no lo usas, apágalo en {equipo}: Configuración → Sistema → Escritorio remoto.»
  - 554, sin porqué: «En el programa VLC, abre Medio → Abrir ubicación de red y escribe rtsp://{ip}. Si el vídeo sale sin pedir contraseña, ponle una en su página.»
- **«Ya lo hice»** usa lo que ya existe, `POST /api/security/accept`: pasa a «Dado por bueno», con su fecha y «Recuperar».
- **Si el equipo del 23 no tiene página web** (el servidor da `open_url` solo en los puertos web), el paso 1 dice «Entra en su configuración.» y no hay botón. No está dibujado.
- **Los demás puertos con riesgo no están dibujados.** Propuesta de título: 2323, 5555, 9530, 512-514 y 2375 como el 23 · 34567 como el 37777 · 5900 y 5901, «{equipo} deja entrar a su pantalla» · 22, 5985, 5986 y 10000, «{equipo} se puede administrar desde tu red» · bases de datos, «{equipo} tiene una base de datos abierta a tu red» · 21, 873, 2049, 135, 139 y 445, «{equipo} puede estar compartiendo carpetas» · 1080 y 3128, «Otros pueden navegar con la conexión de {equipo}» · 1723, «{equipo} usa una VPN antigua» · 1883, «Las órdenes de tu domótica viajan a la vista» · 7547, «Tu proveedor puede configurar {equipo}». El consejo de cada uno se queda; se separa el porqué del qué hacer.

| Dónde | Hoy | Nuevo |
|---|---|---|
| `agent/security_review.py:90, 92` | «El router lleva el puerto 23 (TCP) al puerto 23 de …» · «Si no lo abriste tú, bórralo en la sección de puertos…» | «Si no lo abriste tú, bórralo en el router, en su sección de puertos (NAT o UPnP). Es la regla que lleva el puerto 23 a 192.168.1.31.» |
| `agent/security_review.py:92`, botones | No hay | «Abrir la página del router» (`router.admin_url`, ya lo envía `agent/network_insights.py:502`) y «Ya lo borré, pregunta al router», que vuelve a pedir la lista de puertos del router |
| `agent/security_review.py:104` | «El router tiene UPnP encendido. Ahora mismo no hay ningún puerto abierto así.» | «El router tiene UPnP encendido. Hoy a las 19:20 no había ningún puerto abierto así.» |
| `agent/security_review.py:110-113` | «Tu proveedor te comparte la dirección con otros clientes» · «Desde internet no se puede llegar a tu casa directamente: protege, pero abrir puertos o jugar como anfitrión no funcionará.» | «Sales a internet con la misma dirección que otros clientes» · «Eso te protege: desde fuera no se puede entrar directo. A cambio, no podrás abrir puertos ni crear partidas en línea desde tu casa.» |
| `agent/security_review.py:115` | «…pide al proveedor una IP pública.» | «…pide a tu proveedor una dirección solo para ti (él la llama «IP pública»).» |
| `agent/security_review.py:128-130` | El aviso del Wi‑Fi va sin acción | Pasarle el «Qué hacer» nuevo; el botón «Es mía» acepta la clave `wifi:red_gemela:<bssid>` |
| `agent/security_review.py:136` | «… de esta semana sin revisar» | «… de esta semana por revisar» |
| `agent/port_review.py:61` | «VNC: pantalla compartida» | «Pantalla compartida (VNC)» |
| `agent/port_review.py:579, 634` | «falló a la mitad; el detalle está en el registro de la aplicación» | «La revisión se cortó a la mitad. Prueba otra vez.» y, en «Detalles técnicos», «El fallo de hoy a las 19:37 está apuntado en el archivo app.log, en la carpeta logs de la aplicación.» |
| `api/routers/ports.py:119` | «está apagado o fuera de casa» | «Está sin conexión: puede estar apagado, dormido o fuera de casa.» y debajo «Enciéndelo, mira que tenga Wi‑Fi y vuelve a probar.» |
| `api/routers/ports.py:152-153` | «otro equipo está usando a la vez su misma dirección» | «Otro equipo usa su misma dirección y no se sabe cuál contesta. Reinicia el router para que reparta direcciones nuevas y revisa puertos otra vez.» |
| `agent/wifi_info.py:315-317` | «…puede ser un punto de acceso puesto para que te conectes por error… borra las redes guardadas con ese nombre…» | Texto: «Tu red pide contraseña y esta no: puede que la hayan puesto para que te conectes por error.» Qué hacer: «Si no es tuya, no entres. En los equipos que la hayan usado, borra «{red}» de las redes guardadas. También se borrará la tuya: ten a mano la contraseña de tu Wi‑Fi.» |
| `agent/wifi_info.py:494` | «No se encontró ninguna tarjeta inalámbrica.» | «Aquí no se puede medir la señal. Todo lo demás funciona igual. Para medirla, abre la aplicación en un portátil.» |
| `agent/wifi_info.py:495-497` | «Esta PC va por cable o no está conectada a ninguna red inalámbrica.» | «Puede que vaya por cable o que no tenga ninguna conexión.» |
| `dashboard/app.js:2847` | «Al conectarse dice: …» a la vista | Dentro de «Detalles técnicos» |
| Resultado de «Ya lo borré, pregunta al router» | No existe | Si ya no está: «El router ya no tiene esa regla» y «En tu red, el puerto 23 de {equipo} sigue abierto. Para cerrarlo del todo, apaga «Telnet» en su página.» Si sigue o el router no contesta: SIN DIBUJAR |
| Análisis › Puertos, automática | Ver `api/routers/ports.py:122`, `registrado` | «Solo cubre los equipos que ya conoces: los que tienen nombre o dueño, los que marcaste al revisarlos y los vigilados.» |
| Análisis › Puertos, router sin reglas | No existe | «El router no anuncia ningún puerto abierto hacia estos equipos (hoy a las 19:20). Si alguien abrió uno a mano en el router, puede no salir aquí.» |
| `dashboard/app.js:2849, 2853` | «Ya lo cerré, compruébalo» en todos · «Lo diste por bueno» | El botón de la tabla de arriba · «Dado por bueno» |
| `dashboard/app.js:2867-2870` | «Revisando… 46 de 78 puertos.» · «Hay una revisión de la red en marcha: 3 de 12 equipos.» · «No se pudo revisar: …» · «Todavía no se ha revisado este equipo.» | «Revisando puertos: 46 de 78» · «Revisando puertos: 3 de 12 equipos» y «Ver la revisión» · «No se pudieron revisar sus puertos», con el motivo debajo · «Todavía no se han revisado sus puertos.» |
| `dashboard/app.js:2877-2887` | «Revisado: 19:34» / «Sin revisar» · «Revisar otra vez» · «Revisar los 65 535 (unos minutos)» · «Ahora no se puede revisar: …» | «Puertos revisados: 19:34» / «Puertos sin revisar» · «Revisar puertos otra vez» · «Revisar todos los puertos (tarda unos minutos)» · «Ahora no se pueden revisar sus puertos», con el motivo debajo |

Datos que falta enviar:

- `/api/security`: la hora a la que se le preguntó al router (`agent/router_service.py:53` ya guarda `read_at`); cuántos equipos se revisaron, cuántos hay en línea y a qué hora, para «Puertos revisados hoy a las 19:39 en 12 de los 14 equipos en línea.» (hoy, `ports_reviewed` cuenta solo los que contestaron).
- `api/routers/ports.py:242, 291`: la regla del router (puerto de fuera, puerto e IP de dentro) y la hora de la consulta.
- `agent/wifi_info.py:558-561`: la hora de la búsqueda de redes. Sin `scan=true`, Windows devuelve lo que ya había visto: la hora de lectura no es la de búsqueda.
- `GET /api/devices/{id}/changes` (`api/routers/home.py:139`): para un puerto con riesgo, también su título, su nombre técnico y su gravedad.

## Ajustes y copias

| Dónde | Hoy | Nuevo |
|---|---|---|
| `api/settings_spec.py:34` | «…Siempre pide la contraseña.» | ««Toda la red» permite verlo desde el móvil, siempre con contraseña.» |
| `api/settings_spec.py:44` | «Más a menudo detecta antes quién llega; más espaciado gasta menos.» | «Con menos tiempo se ve antes quién llega; con más, la PC trabaja menos.» |
| `api/settings_spec.py:45-46` | «Cuánto se espera para dar a alguien por ido» | «Cuánto se espera para dar un equipo por desconectado»; al final de la ayuda, «Para las personas se esperan al menos 15 minutos. El mínimo son 30 más que el tiempo entre búsquedas.» El límite que se enseña es el de `api/config.py:375 espera_minima` (90 si se busca cada 60), no el 35 fijo de la línea 47 |
| `api/settings_spec.py:49` | «La medición de latencia de cada equipo conectado.» | «Cuánto tarda en responder cada equipo conectado.» |
| `api/settings_spec.py:51` | «Cuánto debe seguir ausente un equipo vigilado… Evita avisos por un parpadeo.» | «Cuánto debe seguir sin conexión un equipo vigilado para avisarte. Así no te avisa por un corte de unos segundos.» |
| `api/settings_spec.py:54` | «Tras un aviso, cuánto debe estar estable para volver a avisar de él.» | «Después de avisarte, cuánto tiene que seguir en línea sin caerse para avisarte otra vez.» |
| `api/settings_spec.py:58` | «Latencia y conexión a internet, medición a medición…» | «Cada medida de internet y de lo que tarda en responder cada equipo. Es lo que más ocupa.» |
| `api/settings_spec.py:61` | «Días del resumen por jornada» · «La barra de 30 y 90 días.» | «Días del resumen diario» · «Lo que se ve en Análisis, Presencia, a 30 y 90 días.» |
| Límites de cada número | Solo al fallar | Siempre a la vista: «De 1 a 365 días.» Con punto de millares desde cinco cifras: «De 1 a 65.535.» |
| `api/settings_spec.py:84` | `locked` solo mira las variables de entorno | Bloquear también `auth_required` cuando el panel se abre a toda la red, y enviar el motivo: «Con «Toda la red» no se puede quitar.» |
| `api/settings_spec.py:105-106` | «…lo fija la variable LANMGR_PORT de Windows…» | «Lo fija un ajuste de Windows: quítalo para poder cambiarlo aquí.» y, plegado, el nombre de la variable |
| `db/backup.py:160-165` | «La copia {archivo} está dañada…» | «Esta copia está dañada y no se puede usar.» El nombre del archivo, solo en el registro |
| `db/backup.py:258` | «La base de datos está en uso. Cierra todas las ventanas…» | «Otro programa, quizá el antivirus, tenía abierto el archivo de tus datos. Espera un minuto e inténtalo de nuevo.» Este texto también sale en el cuadro de Windows de `launcher.py:490` |
| `db/backup.py:629-631` | «Reinicia la aplicación para volver a ella…» | «Cierra y abre la aplicación para volver a ella, o cancela la vuelta y repite la copia.» |
