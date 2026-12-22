# AdministradorLAN.exe — Guía rápida (una página)

**Qué es:** un único archivo `.exe` que levanta el **Administrador de Conexiones LAN** (un panel web para ver los dispositivos de tu red) **sin necesidad de instalar Python ni nada**. Doble clic y listo.

---

## Qué te va a pedir al abrirlo (y por qué)

1. **Permiso de administrador (ventana azul de Windows / UAC).**
   Escanear la red en Windows requiere privilegios elevados y un driver de captura. Por eso el programa pide elevación automáticamente al abrir. Es normal y esperable: hacé clic en **“Sí”**.

2. **Instalar Npcap, solo si falta (una vez).**
   Npcap es el **driver oficial de captura de red** de Windows — el mismo que usa Wireshark. Si no está instalado, el programa lo **descarga del sitio oficial `npcap.com`** y abre su instalador. Seguí los **2–3 pasos** del instalador de Npcap y **dejá marcada la opción “Install Npcap in WinPcap API-compatible Mode”**. El programa continúa solo cuando termina.
   *No hay “instalación silenciosa” para la versión gratuita de Npcap: esos 2–3 clics los tenés que dar vos, por diseño del propio Npcap.*

---

## Qué hace, en orden, al abrirlo

1. Verifica si Npcap está instalado. Si falta, te guía para instalarlo (punto 2 de arriba).
2. Levanta el servidor local.
3. **Abre el navegador automáticamente** en `http://localhost:18765`.
4. Deja un **ícono en la bandeja del sistema** (junto al reloj) con tres opciones: **“Abrir el panel”**, **“Olvidé la contraseña…”** (quita la contraseña y te deja crear otra; no toca tus equipos) y **“Salir”**. Así no dependés de ninguna ventana de consola.

Para **cerrar** el programa: ícono de la bandeja → **Salir**.

---

## Cosas que conviene saber

- **El antivirus puede advertir** sobre un ejecutable nuevo. Es un **falso positivo común** de los `.exe` creados con PyInstaller (no está firmado con un certificado comercial). El archivo es seguro; si Windows SmartScreen lo bloquea, elegí **“Más información” → “Ejecutar de todas formas”**.
- **Datos y registros** quedan en dos carpetas **junto al `.exe`**: `data\` (base de
  datos, nombres, usuario y reglas) y `logs\` (diagnóstico y auditoría). Se recrean
  si faltan, pero borrar `data\` elimina la configuración guardada; haz una copia si
  necesitas reiniciarla o moverla.
- **Si la base de datos se estropea** (un corte de luz, un disco lleno), el programa lo dice al
  abrir y te ofrece volver a la última copia buena. La dañada se guarda aparte, sin borrarla.
- **Acceso desde el celular u otra PC**: crea con el Bloc de notas un archivo llamado
  `config.ini` **junto al `.exe`** (el programa no trae ninguno: sin él usa los valores por
  defecto y solo se puede entrar desde esta PC) con este contenido:

  ```ini
  [server]
  host = 0.0.0.0
  auth_required = true
  ```

  Después cierra el programa desde la bandeja y vuelve a abrirlo, permite el puerto 18765 en
  el firewall para redes privadas y abre `http://IP-DE-LA-PC:18765/login`. La cuenta de
  administrador hay que crearla antes desde esta misma PC. El resto de ajustes está explicado
  en `config.example.ini`, que viene con el código fuente del proyecto, no con el `.exe`.
- **Si `config.ini` tiene algo mal escrito, el programa no arranca**: muestra una ventana con
  la clave y el valor que hay que corregir. Los comentarios van en su propia línea (no detrás
  de un valor) y sí/no se escribe `true`/`false` (también vale `sí`/`no`); lo que no se
  entiende no se toma por "no", para que un despiste no deje el panel sin contraseña.
- **Bloqueo de Internet**: afecta IPv4 dentro de la misma LAN, requiere ejecutar como
  administrador y permanece mientras la aplicación esté abierta. Eliminar la regla o
  usar **Salir** restaura la conexión.
- **Identificación y análisis**: la pestaña **Análisis** consulta nombres anunciados,
  modelo, servicios, huellas HTTP/TLS y salud de cada equipo. Toda conclusión incluye
  confianza y fuente. En el panel del router puedes sincronizar opcionalmente su lista
  DHCP: solo relaciona MAC exactas y la contraseña se conserva únicamente en memoria.
- **Puertos abiertos**: en el panel de detalle de un equipo, **Revisar puertos** dice qué
  puertas tiene abiertas, cuáles son un riesgo y cómo cerrarlas. Cuando arregles una, pulsa
  **Ya lo cerré, compruébalo**. El equipo tiene que estar encendido y en tu red. Nada se revisa
  solo en una red que no hayas revisado tú antes, así que en una cafetería no mira a nadie.
- **Internet**: la aplicación comprueba cada 30 segundos si internet funciona (dos conexiones
  mínimas) y te avisa si se cae, diciendo si es el router o el proveedor.
- **Hora e historial de conexión**: haz clic en un equipo de la lista para abrir su panel de
  detalle. La pestaña **Actividad** muestra la sesión actual, la primera detección, la última
  desconexión, cuántas veces se conectó (24 h, 7 días y total) y la lista de sesiones; el
  detalle incluye además la presencia de las últimas 24 h y la de 30 o 90 días. En la lista
  hay vistas rápidas (**En línea**, **Nuevos**, **Vigilados**…) y un filtro
  **Conexión: Recién conectados**.
- **Arrancar con Windows**: el programa no se instala como servicio ni se añade solo al
  inicio. Si lo quieres, crea una tarea en el Programador de tareas que lo abra *al iniciar
  sesión* y *con los privilegios más altos* (pasos en la sección 12 del `README.md` del
  proyecto).
- **Ancho de banda por dispositivo**: solo aparece si el router proporciona contadores
  reales por cliente. Estar conectado por cable no permite que Windows vea por sí solo
  el tráfico que intercambian los demás equipos.
- **Uso responsable:** esta herramienta es para **tu propia red** (o una que administres con autorización).

---

*Si algo no arranca, mirá `logs\app.log` en la carpeta del `.exe` y avisá.*
