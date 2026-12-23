# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde está el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** VIVO, 23-dic-2026. Las pantallas del lienzo aprobado («El hilo») están en `main` y en la versión **2.2.0** de
Releases, publicada con el sí del dueño.

## Lo siguiente

| Qué | Quién | Con qué |
|---|---|---|
| **Subir lo del 23-dic-2026 y publicar versión** | Dueño dice sí; lo hace la IA | Todo está en commits locales de `auditoria-integral`, sin subir (`git log origin/main..HEAD --oneline`). Antes del push: secretos y datos de la casa por código de salida; después, CI y SonarCloud |
| Cambiar el `.exe` de `dist\` | IA, con la app cerrada | `build.bat`. El que hay lleva las pantallas de la 2.2.0, pero nada de §6.septendecies |
| «Cerrar y abrir ahora» con permisos de administrador | Dueño | Ajustes, General: el aviso de Windows solo lo acepta la persona. Sin permisos ya está medido (§6.sexdecies) |
| Probar en un móvil de verdad: el código QR de los avisos, la portada y «Ver desde el móvil» | Dueño | Avisos en el móvil, y la dirección que da Ajustes |
| Mirar los registros tras los primeros días de uso real | IA | `dist\logs\app.log`: cortes de internet, avisos de vigilados y repaso de puertos |
| Wi‑Fi de casa y «¿Qué le pasa?» contra una red de verdad | IA, con permiso | Todo se midió con respuestas simuladas |
| Ver si un Dahua y un Cudy de verdad contestan a las preguntas nuevas de identidad | IA, con permiso | La de Dahua por UDP 37810, la entrada LuCI («HW:») y el anuncio de malla (`_cmagent._tcp`). Está programado y probado con dobles; ninguna respuesta real vista |
| Lector de pantalla de verdad | IA | Hoy solo se comprueba el texto que recibe la zona de voz |

**Hecho sin dibujo previo** (el lienzo no lo traía; se usaron sus piezas y falta que el dueño lo vea): ninguna copia guardada y
copias apagadas, copia de una versión más nueva, vuelta con la base dañada, error junto a un campo de Ajustes, formularios de
Telegram y correo, borrar un sitio del Wi‑Fi, «Esta PC no llega al router» en la ficha, los demás puertos con riesgo, Telnet
sin página web y «el router todavía tiene la regla».

**Visto una vez, sin explicar (22-dic-2026, 21:43):** `tools/servir_muestra.py` se cerró al arrancar con `0xC0000005`. El volcado
sitúa la lectura inválida en el hilo principal, dentro de `python313.dll`, mientras se importaban módulos (aún sin SQLite ni
`wlanapi`). No se repitió en 103 arranques, 65 de ellos matando y abriendo sobre los mismos archivos con WebSocket. Si la
aplicación se cierra sola al abrir, mirar el evento 1000 de Windows y `%LOCALAPPDATA%\CrashDumps`.

**Rehacer o tocar el lienzo:** su fuente está en `_local\lienzo\` (solo en este PC). `node fuente\construir.mjs` lo monta en
`project\` y `node fuente\ver.mjs <salida>` lo mide (tiene que terminar en «sin fallos»); nombres y textos, en
`revision\DECISIONES.md`. Antes de subirlo, comprobar que nadie lo cambió en línea.

## Casa con varios routers (arreglado el 23-dic-2026; falta lo que pide permiso)

El barrido ve entera la red a la que está conectada esta PC. No busca en cascada: lo que está detrás o delante de otro router no
sale, y ahora se dice (Dispositivos, portada y Análisis › «Redes y routers»).

1. Hecho: un dato viejo ya no gana para siempre (§6.septendecies de la bitácora).
2. Hecho: la tarjeta se guarda por su nombre y la ruta sigue a la PC.
3. Hecho: la sonda enrutada lleva señuelos y ya no da por presente lo que no existe. Por una ruta solo se sigue a los ya conocidos, y
   la pantalla lo dice: para dar de alta a los demás hay que conectar esta PC a ese router una vez.
4. Hecho: se dice cuál va delante, cuál repartía su propia red y de cuáles no se sabe, y el dueño puede apuntarlo
   (`agent/topology.py`). Desde fuera de un router con NAT no se puede listar lo de dentro: o el router pasa a modo punto de acceso, o
   se lee su lista de clientes, o la PC se conecta a él. No prometer una cascada que inventa equipos.
5. **Falta, y solo con permiso del dueño:** mirar la red de delante y leer la lista de
   clientes de los routers secundarios desde su página.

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
