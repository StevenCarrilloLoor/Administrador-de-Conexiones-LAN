# Pendientes: Administrador de Conexiones LAN

**Qué es:** dónde se paró el trabajo y qué sigue. **Cuándo leerlo:** al retomar el proyecto, antes de tocar código.
**Estado:** EN PAUSA desde el 22-dic-2026, 13:45, a petición del dueño. Rama `auditoria-integral`, nada subido.

## Para retomar (en este orden)

1. `git status --short` (tiene que salir vacío) y `git log --oneline -3`.
2. Mirar el esquema de la base real SIN abrirla para escribir:
   `.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.connect('file:dist/data/lanmanager.db?mode=ro', uri=True).execute('PRAGMA user_version').fetchone())"`.
   **Si dice 6**, las columnas nuevas de los arreglos se añaden en el bloque `-- v8:` de `db/schema.sql`. **Si dice 8**,
   el dueño ya abrió la versión nueva: van en una migración v9, porque la v8 no se vuelve a ejecutar.
3. Arreglar los 15 fallos de abajo, cada uno con su prueba primero.
4. Suite entera, mutación dirigida, otra revisión en contexto limpio y recompilar (`build.bat`).
5. Entregar al dueño el prompt de `/design` completo (`docs/ENCARGO_DISENO_pantallas_nuevas.md`, ya al día).

Guiones de apoyo, fuera del repositorio: `_local\retomar-20261222\` (reproducciones del revisor en `audit_puertos\`,
suite en paralelo, mutación y prueba del `.exe` sobre una copia en `obra\`).

## El `.exe` actual (22-dic-2026, 13:37, commit `be59258`) lleva estos fallos

Los encontró un revisor en contexto limpio en la revisión de puertos y en volver a una copia. Los reprodujo todos con
dobles, sin red. **Ninguno está arreglado.** La columna «Arreglo» es lo decidido, sin escribir todavía.

| N.º | Dónde | Qué pasa | Arreglo |
|---|---|---|---|
| 1 | `db/backup.py` `aplicar_vuelta` | Con la base de hoy dañada no se puede volver a ninguna copia, y dice «está en uso» | Distinguir ocupada de dañada por el código de SQLite. Dañada: apartarla byte a byte con su `-wal`, quitar `-wal` y `-shm` ANTES de cambiar (un `-wal` viejo se aplicaría a la base nueva) y seguir. Si la cuenta no se lee, dejarla vacía: se crea desde esta PC |
| 2 | `db/backup.py` `_prune`, `backup_before_forget`, `backup_now` | La rotación borra la copia elegida, o «Hacer copia ahora» la pisa si es la de hoy | No rotar la de una nota pendiente; 409 al pisarla; «ya no existe» distinto de «dañada» |
| 3 | `agent/port_review.py` `repasar` | Cada 10 min llama a equipos sin registrar y en cualquier red, con la automática apagada | Solo registrados o revisados a mano, en red conocida, y solo puertos de `COMMON_PORTS` que la última identificación dejó de ver. Con quien calla, esperar 1 h |
| 4 | `cubiertos` | «Red ya revisada» se deduce de dónde está hoy el equipo: entra en redes ajenas | Tabla propia con las redes revisadas A MANO (`rango@MAC del router`) |
| 5 | `_trabajar`, `_uno` | Si la PC cambia de red a mitad, sigue llamando a las mismas IP | Comprobar IP, MAC y red antes de cada equipo, durante la completa y antes de guardar; una pausa de más de 30 s es que la PC se durmió: parar |
| 6 | `_uno` | «Ya lo cerré» durante una completa acaba en «abierto» y con alerta falsa | Guardar con la hora de INICIO de la revisión |
| 7 | `revisar_equipo` | Si el equipo se duerme a mitad, se afirma que no tiene nada abierto | Volver a llamar al final a un puerto que contestó; si calla, descartar los mudos, `complete=False` y decirlo en la ficha |
| 8 | `semanal` | Con quien acepta todo, o tras «Parar», se repite cada 30 min | Guardar cuándo toca la próxima: 7 días si terminó o falló, 1 día si se paró o no contestó |
| 9 | `aplicar_vuelta` | Si no se puede escribir la nota, la app no abre | Capturarlo y dejar en la base nueva qué vuelta se aplicó, para no repetirla |
| 10 | `dashboard/app.js` `comprobarPuerto` | El resultado sale en la ficha de otro equipo | Guardar equipo y puerto, y nombrar el equipo en el aviso |
| 11 | `api/routers/ports.py` `_por_que_no` | Dice «está apagado» cuando no se sabe | Usar antes `presence_unknown` |
| 12 | `_anotar` | Si el aviso falla una vez, no se avisa nunca | Dejarlo pendiente en la base y reintentarlo |
| 13 | `iniciar` | Si el hilo no arranca, queda «en marcha» | Ponerlo en falso en el `finally` |
| 14 | `cargarPuertos` | Un error de carga corta el seguimiento | Conservar lo último y reintentar |
| 15 | `repasar`, `guardar` | El repaso bloquea el botón sin que se vea; una fecha futura impide cerrar; el saludo viejo se queda | Cerrojo propio que cede ante el botón; ignorar fechas futuras; borrar el saludo al cerrar |

**Consecuencia mientras tanto:** los fallos 3, 4 y 5 incumplen la decisión del dueño de no tocar equipos sin registrar ni
redes ajenas. Hasta arreglarlos, no conviene abrir este `.exe` en una red que no sea la de casa.

Una prueba de esa tanda, `test_el_repaso_confirma_solo_lo_que_la_identificacion_dejo_de_ver`, repasa sin que la red se
haya revisado a mano: contradice el arreglo 3 y habrá que darle antes una revisión, diciéndolo en el commit.

**Mejora añadida al arreglo 1, sin empezar:** si la base no se puede leer al abrir, que el lanzador ofrezca volver a la
última copia buena en vez de cerrarse con un error.

## Espera el sí del dueño

- Subir el repositorio a GitHub y publicar una versión con el `.exe`.
- Descargar la base de fabricantes del IEEE.
- Una comprobación única en su red real, incluida una revisión de puertos.
- Lanzar `/design` con el encargo de las pantallas nuevas.
