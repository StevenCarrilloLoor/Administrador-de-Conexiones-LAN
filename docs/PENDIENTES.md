# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde está el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** VIVO, 22-dic-2026. Servidor terminado y revisado dos veces en contexto limpio; faltan las pantallas nuevas.

## Lo siguiente

| Qué | Quién | Con qué |
|---|---|---|
| Fusionar el PR a `main` | El dueño da el sí | `StevenCarrilloLoor/Administrador-de-Conexiones-LAN#1`: hasta entonces la portada del proyecto es la de julio |
| Lienzo de las pantallas nuevas: portada, Internet, Wi‑Fi, Seguridad y puertos, En casa, Ajustes y copias | El dueño lanza `/design` | `docs/ENCARGO_DISENO_pantallas_nuevas.md` (el prompt completo se escribe en el chat) |
| Implementarlas con el lienzo aprobado | IA | Sección 6 del encargo: capturas a cuatro anchos, dos temas, y el subagente `revisor-de-interfaces` |
| Mirar los registros tras los primeros días de uso real | IA | `dist\logs\app.log`: cortes de internet, avisos de vigilados y repaso de puertos |

Todo lo de esas pantallas funciona ya por la API. En el panel actual solo se ven la primera cifra de la portada, el
aviso de corte y «Puertos abiertos» en la ficha de cada equipo.

## SonarCloud marca el PR en rojo: qué hay detrás (22-dic-2026)

Revisados los 91 avisos contra el código: **ninguno es un fallo que note quien usa la app ni un agujero.**

| Avisos | Qué son | Qué hacer |
|---|---|---|
| 72 `S9383` (promesa sin `await`) | Todas esas funciones capturan sus errores, o solo esperan a otras que los capturan | Nada |
| SQL desde archivo, SSRF, bucle por parámetro, ruta por HTTP | El SQL es el `schema.sql` del propio programa; el «SSRF» es un socket UDP que no envía nada; `hours` va de 1 a 168; el nombre de la copia tiene que cumplir el patrón | Nada |
| TLS sin verificar (`http_fingerprint.py`, `identity_service.py`) | A propósito: los aparatos de casa usan certificados propios, y no se les manda ninguna clave | Nada |
| `http://` sin cifrar, «password» en el código y ruta por argumento | Son la propia PC y el router; el texto es el rótulo `password_storage: memory_only`; `actualizar_fabricantes.py` solo lo usa quien desarrolla | Nada |
| 4 restos inofensivos y un `sort()` de días de una cifra | `a.ghost ? "" : ""` y `renderTable(page, shown)` en `app.js`, `import-file` sin etiqueta en `index.html`, alternativa repetida en `watch_guard.py` `viaja` | Limpiarlos al implementar las pantallas nuevas |

Para que el PR salga en verde hay que marcarlos como «no es un problema» en la web de SonarCloud, con la cuenta del dueño.

## Decide el dueño

- **Encender lo que nace apagado:** resumen diario, velocidad programada, consumo del router, escucha DHCP y revisión
  semanal de puertos. Hoy solo se enciende por la API (`PUT /api/preferences`); con las pantallas, desde Ajustes.

## Al retomar

1. `git status --short` (vacío) y `git log --oneline -3`.
2. Esquema de la base real, SIN abrirla para escribir:
   `.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.connect('file:dist/data/lanmanager.db?mode=ro', uri=True).execute('PRAGMA user_version').fetchone())"`.
   La v9 salió publicada en la 2.1.0: **no se edita**. Un cambio de esquema va en una v10.
3. Lo que está medido y lo que no: §6.quindecies de `docs/CHANGELOG_Auditoria_Integral.md`.

`_local\` se queda en este PC: está fuera del repositorio y no se sube.
