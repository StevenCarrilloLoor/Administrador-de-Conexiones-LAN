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
4. Deja un **ícono en la bandeja del sistema** (junto al reloj) con dos opciones: **“Abrir dashboard”** y **“Salir”**. Así no dependés de ninguna ventana de consola.

Para **cerrar** el programa: ícono de la bandeja → **Salir**.

---

## Cosas que conviene saber

- **El antivirus puede advertir** sobre un ejecutable nuevo. Es un **falso positivo común** de los `.exe` creados con PyInstaller (no está firmado con un certificado comercial). El archivo es seguro; si Windows SmartScreen lo bloquea, elegí **“Más información” → “Ejecutar de todas formas”**.
- **Datos y registros** quedan en dos carpetas **junto al `.exe`**: `data\` (base de
  datos, nombres, usuario y reglas) y `logs\` (diagnóstico y auditoría). Se recrean
  si faltan, pero borrar `data\` elimina la configuración guardada; haz una copia si
  necesitas reiniciarla o moverla.
- **Acceso desde el celular u otra PC**: copia `config.example.ini` como `config.ini`
  junto al `.exe`, usa `host = 0.0.0.0`, conserva `auth_required = true`, permite el
  puerto 18765 en el firewall privado y abre `http://IP-DE-LA-PC:18765/login`.
- **Bloqueo de Internet**: afecta IPv4 dentro de la misma LAN, requiere ejecutar como
  administrador y permanece mientras la aplicación esté abierta. Eliminar la regla o
  usar **Salir** restaura la conexión.
- **Identificación y análisis**: la pestaña **Análisis** consulta nombres anunciados,
  modelo, servicios, huellas HTTP/TLS y salud de cada equipo. Toda conclusión incluye
  confianza y fuente. En el panel del router puedes sincronizar opcionalmente su lista
  DHCP: solo relaciona MAC exactas y la contraseña se conserva únicamente en memoria.
- **Hora e historial de conexión**: cada tarjeta diferencia la primera detección, la
  sesión actual y la última vez visto. El botón `◷` abre la duración, última baja,
  reconexiones y línea de tiempo; también hay filtros para nuevos y recién conectados.
- **Ancho de banda por dispositivo**: solo aparece si el router proporciona contadores
  reales por cliente. Estar conectado por cable no permite que Windows vea por sí solo
  el tráfico que intercambian los demás equipos.
- **Uso responsable:** esta herramienta es para **tu propia red** (o una que administres con autorización).

---

*Si algo no arranca, mirá `logs\app.log` en la carpeta del `.exe` y avisá.*
