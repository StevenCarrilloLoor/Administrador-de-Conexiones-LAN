# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde está el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** VIVO, 23-dic-2026. Las pantallas del lienzo aprobado («El hilo») están en `main` y en la versión **2.2.0** de
Releases, publicada con el sí del dueño.

## Lo siguiente

| Qué | Quién | Con qué |
|---|---|---|
| Cambiar el `.exe` de `dist\` por el de la 2.2.0 | IA, con la app cerrada | `build.bat`. Solo cambia el número de versión: el que hay lleva ya las pantallas |
| «Cerrar y abrir ahora» con permisos de administrador | Dueño | Ajustes, General: el aviso de Windows solo lo acepta la persona. Sin permisos ya está medido (§6.sexdecies) |
| Probar en un móvil de verdad: el código QR de los avisos, la portada y «Ver desde el móvil» | Dueño | Avisos en el móvil, y la dirección que da Ajustes |
| Mirar los registros tras los primeros días de uso real | IA | `dist\logs\app.log`: cortes de internet, avisos de vigilados y repaso de puertos |
| Wi‑Fi de casa y «¿Qué le pasa?» contra una red de verdad | IA, con permiso | Todo se midió con respuestas simuladas |
| Preguntar el modelo a los aparatos Dahua por su propio descubrimiento | IA | UDP 37810, `DHDiscover.search`: contesta modelo, clase y versión sin contraseña. Hoy no se usa, y a un monitor de videoportero (`DeviceClass` VTH) que no da el modelo por otra vía se le llama «Cámara IP» |
| Lector de pantalla de verdad | IA | Hoy solo se comprueba el texto que recibe la zona de voz |

**Hecho sin dibujo previo** (el lienzo no lo traía; se usaron sus piezas y falta que el dueño lo vea): ninguna copia guardada y
copias apagadas, copia de una versión más nueva, vuelta con la base dañada, error junto a un campo de Ajustes, formularios de
Telegram y correo, borrar un sitio del Wi‑Fi, «Esta PC no llega al router» en la ficha, los demás puertos con riesgo, Telnet
sin página web y «el router todavía tiene la regla».

**Apuntado y sin hacer:** el aviso de una Wi‑Fi gemela solo habla de la primera (`_gemelas`); dar por bueno el aviso de «equipos
sin revisar» lo oculta también para los que lleguen después; el historial de velocidad mezcla pruebas hechas en otras redes;
en el móvil, los botones en línea de la ficha miden menos de 24 px de alto y, con la ficha abierta a 768 px o menos, el
tabulador entra en la página tapada; la página de entrar no usa el tema elegido en la app; quedan palabras de dentro
(«tópico», «token») en mensajes del servidor sobre avisos.

**Visto una vez, sin explicar (22-dic-2026, 21:43):** `tools/servir_muestra.py` se cerró al arrancar con `0xC0000005`. El volcado
sitúa la lectura inválida en el hilo principal, dentro de `python313.dll`, mientras se importaban módulos (aún sin SQLite ni
`wlanapi`). No se repitió en 103 arranques, 65 de ellos matando y abriendo sobre los mismos archivos con WebSocket. Si la
aplicación se cierra sola al abrir, mirar el evento 1000 de Windows y `%LOCALAPPDATA%\CrashDumps`.

**Rehacer o tocar el lienzo:** su fuente está en `_local\lienzo\` (solo en este PC). `node fuente\construir.mjs` lo monta en
`project\` y `node fuente\ver.mjs <salida>` lo mide (tiene que terminar en «sin fallos»); nombres y textos, en
`revision\DECISIONES.md`. Antes de subirlo, comprobar que nadie lo cambió en línea.

## Casa con varios routers (diagnóstico del 23-dic-2026, sin arreglar)

El barrido ve entera la red a la que está conectada esta PC. No busca en cascada: lo que está detrás o delante de otro router no
sale, y ninguna pantalla lo dice en Equipos. Orden de arreglo, porque el segundo sin el tercero mete equipos falsos:

1. **Un dato viejo con más puntos gana para siempre** (`merge_profiles`, `agent/identity_service.py`): compara solo `confidence`
   y no mira `observed_at`. Un router que un día contestó por NetBIOS con el nombre de un PC sigue saliendo como «PC / Servidor
   Windows» 144 días después. Reproducido: 2.000 rondas viendo el router no lo cambian. Tiene que caducar sin borrar el nombre
   por un anuncio que falta un rato.
2. **La tarjeta de la red enrutada se guarda por su número de Windows** (`routed_interface`), y ese número cambia. Si ya no existe,
   `_select_interface` devuelve `None` y no prueba la automática. Solo lo dice Ajustes, y el desplegable enseña «Automático».
3. **La sonda enrutada da por presente lo que no existe** (`_tcp_flags_prove_host`, puertos 62078, 443 y 80): hay routers (medido en
   un Cudy) que aceptan el 443 para cualquier dirección. Hace falta un control: si una dirección inventada también acepta, ese
   puerto no prueba nada.
4. **Decir que hay más routers:** cuál va delante (la dirección de salida por UPnP ya se lee y es privada), cuál reparte su propia
   red y que lo de dentro no se ve. Desde fuera de un router con NAT no se puede listar lo de dentro: o el router pasa a modo punto de
   acceso, o se lee su lista de clientes, o la PC se conecta a él. No prometer una cascada que inventa equipos.

## Decide el dueño

- **Avisar cuando un modelo sale en un aviso oficial de seguridad:** hoy la aplicación dice qué puertos tiene un equipo, no si
  su versión tiene un fallo publicado. Con modelo y versión se puede cotejar (NVD y los avisos del fabricante). La versión sola
  engaña: Dahua corta por fecha de compilación, así que tendría que decir «puede que sí: mira esta fecha».

- **Encender lo que nace apagado:** resumen diario, velocidad programada, consumo del router, escucha DHCP y revisión
  semanal de puertos. Cada una se enciende en su pantalla: En casa, Internet y Análisis.

## Al retomar

1. `git status --short` (vacío) y `git log --oneline -3`.
2. Esquema de la base real, SIN abrirla para escribir:
   `.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.connect('file:dist/data/lanmanager.db?mode=ro', uri=True).execute('PRAGMA user_version').fetchone())"`.
   La v9 salió publicada en la 2.1.0: **no se edita**. Un cambio de esquema va en una v10.
3. Lo que está medido y lo que no: §6.quindecies y §6.sexdecies de `docs/CHANGELOG_Auditoria_Integral.md`.

`_local\` se queda en este PC: está fuera del repositorio y no se sube.
