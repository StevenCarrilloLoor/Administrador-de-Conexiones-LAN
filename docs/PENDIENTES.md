# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde está el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** VIVO, 22-dic-2026. Servidor terminado y publicado en `main` (2.1.1); las pantallas nuevas están dibujadas y
esperan el visto bueno del dueño.

## Lo siguiente

| Qué | Quién | Con qué |
|---|---|---|
| Elegir dirección y aprobar el lienzo | El dueño | https://claude.ai/artifact/A924WMu8m6ofvvYWxmWVqR (11 páginas; recomendada la dirección A, «El hilo») |
| Implementarlas con el lienzo aprobado | IA | Sección 6 del encargo: capturas a cuatro anchos, dos temas, y el subagente `revisor-de-interfaces` |
| Mirar los registros tras los primeros días de uso real | IA | `dist\logs\app.log`: cortes de internet, avisos de vigilados y repaso de puertos |

Todo lo de esas pantallas funciona ya por la API. En el panel actual solo se ven la primera cifra de la portada, el
aviso de corte y «Puertos abiertos» en la ficha de cada equipo.

## Lo que el lienzo pide y el servidor todavía no da

Comprobado en el código el 22-dic-2026. Se hace al implementar las pantallas, no antes.

| Pantalla | Qué falta | Dónde |
|---|---|---|
| Marcar varios a la vez | `POST /api/devices/bulk` solo acepta bloquear, desbloquear, vigilar, dejar de vigilar y grupo: faltan confianza y dueño | `api/models.py`, `BulkActionIn` |
| «¿Qué le pasa?» en marcha | `POST /api/devices/{id}/diagnose` contesta todo al final; el dibujo enseña cada paso según llega, como ya hace la comprobación de internet | `api/routers/home.py` |
| «Cerrar y abrir ahora» (copias y ajustes) | No hay ninguna ruta que reinicie la aplicación | — |
| «Ver desde el móvil» | Ninguna ruta da la dirección completa para abrirlo desde otro equipo; solo se compone la de esta PC | `launcher.py`, `main.py` |
| Responder con 1, 2, 3 y 4 al revisar | Esas teclas ya llevan a cada sección: dentro de «Revisar uno tras otro» mandan las respuestas, y ninguna mientras se escribe | `dashboard/app.js` |
| «Por revisar» | La portada y el filtro cuentan los vistos en 30 días y Seguridad los de 7: el lienzo dice «de esta semana» en los tres, así que tienen que usar la misma cuenta | `REVISAR_DIAS` en `dashboard/app.js`, `agent/security_review.py` |

Todas las frases que cambian y los datos que falta enviar, con su línea: `docs/TEXTOS_DEL_LIENZO_por_archivo.md`.

**Sin dibujar** (no lo pedía el encargo; al implementarlo, seguir las piezas del lienzo y enseñarlo al dueño): ninguna copia
guardada, copia de una versión más nueva, vuelta con la base dañada, error junto a un campo de Ajustes, formularios de
Telegram y correo, borrar un sitio del Wi‑Fi, «Esta PC no llega al router» en la ficha, la pantalla «Más» del móvil, los
demás puertos con riesgo, Telnet en un equipo sin página web y la respuesta «el router todavía tiene la regla».

**Rehacer o tocar el lienzo:** su fuente está en `_local\lienzo\` (solo en este PC). `node fuente\construir.mjs` lo monta en
`project\` y `node fuente\ver.mjs <salida>` lo mide (tiene que terminar en «sin fallos»); nombres y textos, en
`revision\DECISIONES.md`. Antes de subirlo, comprobar que nadie lo cambió en línea.

**Movimiento del hilo:** hay una muestra animada en `~\.claude\skills\creacion-de-interfaces-workspace\muestra-hilo\`
(`index.html` para verla; `fuente\vivo.js` y `vivo.css`, el movimiento con su guion en milisegundos). El dueño aún no ha
dicho si le gusta: no se usa hasta entonces. Con ella o sin ella, al cambiar de estado las marcas del router y de internet
pasan a «Preguntando…» a la vez que cambia el título: si no, dice «no hay internet» junto a un visto en Internet. Falta
probarla con lector de pantalla, en un móvil de verdad y con la letra al 200 %.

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
