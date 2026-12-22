# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde está el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** VIVO, 22-dic-2026. Servidor terminado y revisado dos veces en contexto limpio; faltan las pantallas nuevas.

## Lo siguiente

| Qué | Quién | Con qué |
|---|---|---|
| Lienzo de las pantallas nuevas: portada, Internet, Wi‑Fi, Seguridad y puertos, En casa, Ajustes y copias | El dueño lanza `/design` | `docs/ENCARGO_DISENO_pantallas_nuevas.md` (el prompt completo se escribe en el chat) |
| Implementarlas con el lienzo aprobado | IA | Sección 6 del encargo: capturas a cuatro anchos, dos temas, y el subagente `revisor-de-interfaces` |
| Mirar los registros tras los primeros días de uso real | IA | `dist\logs\app.log`: cortes de internet, avisos de vigilados y repaso de puertos |

Todo lo de esas pantallas funciona ya por la API. En el panel actual solo se ven la primera cifra de la portada, el
aviso de corte y «Puertos abiertos» en la ficha de cada equipo.

## Decide el dueño

- **Datos de su casa ya públicos:** en GitHub, desde julio, hay 4 direcciones MAC y un nombre de equipo en el historial.
  Quitarlos obliga a reescribir el historial publicado (`push --force`). Lo no publicado se limpió antes de subirlo.
- **Encender lo que nace apagado:** resumen diario, velocidad programada, consumo del router, escucha DHCP y revisión
  semanal de puertos. Hoy solo se enciende por la API (`PUT /api/preferences`); con las pantallas, desde Ajustes.

## Al retomar

1. `git status --short` (vacío) y `git log --oneline -3`.
2. Esquema de la base real, SIN abrirla para escribir:
   `.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.connect('file:dist/data/lanmanager.db?mode=ro', uri=True).execute('PRAGMA user_version').fetchone())"`.
   La v9 salió publicada en la 2.1.0: **no se edita**. Un cambio de esquema va en una v10.
3. Lo que está medido y lo que no: §6.quindecies de `docs/CHANGELOG_Auditoria_Integral.md`.

Copia del historial anterior a la limpieza de datos: `_local\historial\` (fuera del repositorio; contiene datos reales de
la casa, no subirla).
