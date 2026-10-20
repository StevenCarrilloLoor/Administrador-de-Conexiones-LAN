# Encargo de diseño: el color «fuera de línea» no llega a 3:1

**Qué es:** el material para `/design` del retoque de `--off`, el color de «fuera de línea» y de
lo apagado del panel. **Cuándo leerlo:** antes de cambiar `--off` o cualquier marca que lo use.
**Estado:** APLICADO el 20-oct-2026 con el valor recomendado que eligió `/design` (`#6b7788`
oscuro, `#7b8594` claro); el parche local de redes virtuales, quitado. Ver «Resultado» al final.
**Fuente de verdad:**
`dashboard/styles.css` (tokens de `:root`) y `tests/test_contraste_fuera_de_linea.py`.
**Sirve para:** elegir el valor nuevo de `--off` en los dos temas sin romper la jerarquía.

## Lo esencial
- `--off` pinta marcas con significado: el punto hueco de «fuera de línea» y las barras
  atenuadas. WCAG 2.2 (1.4.11) les pide **3:1** frente a lo que tienen al lado.
- **MEDIDO:** en claro no llega en ningún fondo (2,59 a 2,99:1). En oscuro falla sobre
  `--surface-2` y `--surface-3` (2,83 y 2,56:1).
- **Requisito, ya escrito como prueba:** `tests/test_contraste_fuera_de_linea.py`, marcada
  `xfail` estricta hasta que se arregle; al arreglarlo hay que quitar la marca.
- **Límite:** «fuera de línea» debe seguir más apagado que el texto secundario (`--muted-2`).
  Esa parte ya está cubierta por una prueba que pasa.

## Dónde se usa `--off` (`dashboard/styles.css`, 16-oct-2026)

| Regla | Qué pinta | Fondo al lado |
|---|---|---|
| `.st.off i` | punto hueco de «fuera de línea» en la lista de equipos y el detalle | `--surface` (y la fila con `--hover`) |
| `.dot` | punto neutro (tarjeta «Red actual» con el escaneo automático apagado) | `--surface` |
| `.conn .dot` | indicador «Conectando…» de la barra superior | `--bg` |
| `.act-dot.off` | punto hueco en la actividad del detalle | `--surface` |
| `.sess i` | punto de cada sesión en el detalle | `--surface` |
| `.bar>div>i.dim` | barras atenuadas de Análisis («Sin identificar», «MAC privada», «Sin dato») | su carril, `--surface-3` |
| `.h-fail` | tramo «Sin respuesta» de la salud | la barra de salud (`.hstack`, `--surface-3`) |

Además, el panel de redes virtuales lleva hoy un parche local: la regla
`.vn-st .st.off i, .vn-online .st.off i, .qv-gw .st.off i, .vn-more .st.off i` usa `--muted-2`.
Con un `--off` que pase, ese parche sobra y se quita.

## Medidas

**MEDIDO, tokens (fórmula WCAG, la misma que la prueba):**

| `--off` sobre | Oscuro (`#5d6776`) | Claro (`#8d96a3`) |
|---|---|---|
| `--bg` | 3,30 | **2,74** |
| `--sidebar` | 3,20 | **2,59** |
| `--surface` | 3,02 | **2,99** |
| `--surface-2` | **2,83** | **2,81** |
| `--surface-3` | **2,56** | **2,64** |

**MEDIDO, pintado en el navegador real** (copia de la base, 16-oct-2026, interruptor de tema de
la app):

| Marca | Oscuro | Claro |
|---|---|---|
| Punto hueco de la lista (102 equipos fuera de línea) | 3,02 | **2,99** |
| Punto neutro de la tarjeta «Red actual» | 3,02 | **2,99** |
| Punto de sesión en el detalle | 3,02 | (igual que la lista) |
| Barra atenuada sobre su carril (3 en Análisis) | **2,56** | **2,64** |

No salieron en pantalla con los datos de ese día: `.conn .dot`, `.act-dot.off` y `.h-fail`.
Sus fondos se deducen del CSS (tabla de arriba).

## Candidatos calculados (mismo tono, solo cambia la luminosidad)

| Tema | Actual | Pasa por poco | Con margen (recomendado) | Peor fondo con el recomendado |
|---|---|---|---|---|
| Oscuro | `#5d6776` | `#677283` (3,00) | `#6b7788` | 3,22:1 sobre `--surface-3` |
| Claro | `#8d96a3` | `#808a99` (3,03) | `#7b8594` | 3,24:1 sobre `--sidebar` |

Con los recomendados, «fuera de línea» sigue más apagado que `--muted-2` (diferencia 1,52:1 en
oscuro y 1,43:1 en claro). Así no compite con el texto secundario, y el punto medio lleno de «no
se sabe» (que usa `--muted-2`) sigue distinto, además de por su forma.

## Qué tiene que decidir `/design`
- El valor de `--off` en los dos temas: los recomendados, u otro que pase la prueba.
- Si a las barras atenuadas de Análisis les basta con eso, o necesitan otra marca (por ejemplo,
  el borde del carril). Cuentan «sin dato», no un fallo.
- Cómo se ve cada marca de la tabla en los dos temas, comparando antes y después.

## Qué NO se toca y por qué
- **Las formas:** lleno = en línea, hueco = fuera de línea, medio lleno = no se sabe, rayado =
  bloqueado (`styles.css`, comentario de `.st`). El color nunca es la única señal.
- **`--pd-abs` y `--pd-on`** (presencia por día): son tokens propios, fuera de este encargo.
- **`forced-colors`:** las reglas de `@media (forced-colors:active)` siguen igual.

## Cómo verificar
- `./.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_contraste_fuera_de_linea.py`
  → con el valor nuevo, la prueba `xfail` pasa y pytest la marca XPASS (estricta = fallo): hay
  que quitar la marca. Después, 7 pruebas en verde.
- En el navegador real: medir las marcas de la tabla en los dos temas, con el interruptor de la
  app, y comparar con el lienzo aprobado.

## Para lanzar
Pegar en el chat:
`/design Lee docs/ENCARGO_DISENO_contraste_fuera_de_linea.md y C:\Users\steve\.claude\prompts\diseno-de-interfaces.md y elige el color «fuera de línea» (--off) del Administrador LAN para que cada marca llegue a 3:1 en los dos temas`

## Resultado (20-oct-2026)
- `/design` eligió los recomendados (lienzo «Contraste de "fuera de línea"», las cuatro formas
  de estado en los dos temas). `--off` cambia en los tres bloques de tema de `styles.css`, y la
  regla `.vn-st .st.off i, …{border-color:var(--muted-2)}` se quita.
- `tests/test_contraste_fuera_de_linea.py`: sin la marca `xfail`; 7 pruebas en verde.
- **MEDIDO, pintado en el navegador real** (copia de la base, interruptor de tema de la app):

| Marca | Oscuro | Claro |
|---|---|---|
| Punto hueco de la lista, punto neutro, sesiones, redes virtuales | 3,81 | 3,73 |
| Barra atenuada sobre su carril | 3,22 | 3,30 |

- Las barras atenuadas pasan con el color solo: no hizo falta otra marca.
