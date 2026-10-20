# Encargo de diseño: cómo enseña y deja corregir la identidad de cada equipo

**Qué es:** el material para `/design` de la interfaz de identificación (frente U del plan de
identificación, 20-oct-2026). **Cuándo leerlo:** antes de tocar la lista de equipos, la pestaña
«Identidad» del detalle, el editor, la caja «parece el mismo equipo» o las alertas de equipo nuevo.
**Estado:** LIENZO HECHO con `/design` el 20-oct-2026 («Identidad de cada equipo», 11 tableros:
lista en oscuro y claro, detalle «lo sabe / lo supone / no se sabe», los cuatro motivos, «parece el
mismo equipo» en sus cinco estados, editor, alertas, móvil y caso denso). APROBADO por el dueño el
20-oct-2026 e IMPLEMENTADO en el panel (CHANGELOG §6.quaterdecies; dónde vive cada pieza, en el
`AGENTS.md`). Lienzo: https://claude.ai/artifact/A3WWZZGBdwJ9MqtpsgvNcr
**Decisiones del lienzo que piden un cambio pequeño en el servidor:** el título deducido de un equipo
con MAC privada no lleva «MAC aleatoria» como marca (hoy «MAC aleatoria · Apple · .35»; propuesto
«Teléfono · .35» y, sin nada, «Sin identificar · .26»); y «Por revisar» = confianza vacía y visto en
30 días (41 en la base real), no los 136 del inventario.
**Guía que se sigue:** `C:\Users\steve\.claude\prompts\diseno-de-interfaces.md` entera.

## 0. El encargo

- **Quién la usa:** Steven, el dueño. Sabe de redes, pero quiere palabras claras y cifras reales.
  PC (1440 y 1024 px) y a veces el móvil por la LAN (375 px).
- **Tarea principal:** saber **qué es cada equipo** y **corregirlo en un paso**.
- **Lo más importante:** distinguir lo que la app **SABE** (lo observó en la red), lo que
  **SUPONE** (lo deduce del fabricante) y lo que **ESCRIBIÓ el usuario**.
- **Dolor medido que hay que resolver:**
  - Al rotar la MAC privada de un móvil aparece una fila nueva sin etiqueta. En la base real el
    dueño escribió el mismo nombre a mano 4 veces («IPHONE \<PERSONA\>») y «Telefono X» 17 veces.
  - El tipo solo se podía «corregir» metiéndolo en el nombre (23 tipos salían de ahí).
  - 29 de los 41 equipos recientes tienen un nombre **deducido** («Marca · Tipo · .82») que se ve
    igual que uno puesto por el usuario.
  - No se explica por qué no se sabe qué es un equipo ni qué hacer.
- **Sistema visual:** el del panel (`dashboard/styles.css`, tokens y temas existentes, formas de
  estado `.st`). No se inventa otro.

### Pantallas y qué debe enseñar cada una

1. **Lista y tarjetas** (`nameTags` `app.js:1675`, `subLine` `app.js:411`): una marca pequeña del
   **origen del nombre** (`name_source`: tuyo / anunciado / DNS / deducido), sin ruido. «MAC
   privada» explicado al pasar el ratón o al enfocar.
2. **Detalle, pestaña Identidad** (`app.js` ~2631-2665): arriba la **frase resumen**
   (`identity_summary`); las evidencias en lenguaje llano; si no se sabe, el **motivo y el
   siguiente paso** (`unknown_reason`, `next_step`) en lugar de «No anunciado».
3. **Editor** (`index.html:808-825`, `openEdit` `app.js:2805`): selector de **tipo**
   (`custom_type`), **dueño** (`owner`) y **«es mío / de casa / una visita / no lo conozco»**
   (`trust`); sugerencias de nombre (nombre detectado, modelo, nombres ya usados en el grupo para
   no repetir «Telefono X»).
4. **Caja «parece el mismo equipo»** (`relatedBox` `app.js:2206`): botón **«Usar el nombre y grupo
   de \<registro\>»** que llama a `POST /api/devices/{id}/adopt?from_id=`. Con la razón del vínculo
   y su fuerza. Si el servidor responde 409, decir por qué con su texto.
5. **Alertas de equipo nuevo** (`alertGroupKey` `app.js:2865` en adelante): una línea por equipo
   con nombre entendible y tipo probable, y los botones «Es mío / Es una visita / No lo conozco»
   (fijan `trust` con `PATCH`).
6. **Segmentos** (`SEGMENTS` `app.js:1586`): segmento **«Por revisar»** (`trust` vacío) y filtro
   «De quién» (`owner`).
7. **«Esta PC»**: cómo se ven los registros de la propia computadora (uno por adaptador) para que
   no parezcan intrusos.

## 1. Restricciones técnicas (lo que ya da el servidor)

`GET /api/devices` y `GET /api/devices/{id}` traen, además de lo de siempre:

| Campo | Qué es | Valores |
|---|---|---|
| `custom_type` | tipo elegido por el usuario | texto ≤ 60, o `null` |
| `owner` | de quién es | texto ≤ 60, o `null` |
| `trust` | confianza | `mio`, `casa`, `visita`, `desconocido`, o `null` = sin revisar |
| `effective_type` | el tipo que se usa: `custom_type` si lo hay, si no el detectado | texto o `null` |
| `name_source` | de dónde sale el nombre visible | `tuyo`, `anunciado`, `dns`, `deducido` |
| `identity_summary` | frase llana: «Creemos que es X por …» o «Podría ser X por …» | texto o `null` |
| `unknown_reason` | por qué no se sabe | `mac_privada_sin_senales`, `no_responde`, `solo_fabricante`, `fuera_de_linea`, o `null` |
| `next_step` | qué hacer (texto ya redactado) | texto o `null` |

- `PATCH /api/devices/{id}` acepta `custom_type`, `owner` y `trust` (`""` = quitar). Fijar el tipo
  **no** cambia el nombre.
- `POST /api/devices/{id}/adopt?from_id=N` copia nombre, grupo, notas, tipo, dueño y confianza de
  N **solo** si la detección de «mismo equipo» los une con confianza ≥ 85; si no, **409** con el
  motivo en `detail`. Nada se copia solo.
- El panel actual sigue funcionando si faltan los campos nuevos (todos opcionales).
- CSP `script-src 'self'`: nada de scripts en línea. `esc()` para todo texto del servidor.

## 2. Datos reales (copia de la base del 20-oct-2026, 41 equipos vistos en 30 días)

- **Origen del nombre:** deducido 29, anunciado 8, DNS 3, tuyo 1.
- **Motivo de «no se sabe»** (como si estuvieran en línea): identificados 32, MAC privada sin
  señales 5, solo fabricante 3, no responde 1.
- **Frases reales que da el servidor** (`identity_summary`):
  - «Creemos que es «Esta PC» por ser un adaptador de esta computadora.»
  - «Creemos que es «Router / Gateway» por su página web, ser la puerta de enlace de la red y el
    DNS de la red.»
  - «Creemos que es «Impresora» por los servicios que ofrece, su configuración (SNMP) y el prefijo
    de su MAC (su fabricante).»
  - «Creemos que es «Camara IP» por los servicios que ofrece y el prefijo de su MAC (su fabricante).»
  - «Podría ser «Huawei (movil/red)» por el prefijo de su MAC (su fabricante).» ← conjetura
- **Siguiente paso real** (MAC privada sin señales): «Este equipo oculta su fabricante a propósito
  (MAC privada) y no anuncia nada. Ponle un nombre tú; o apaga su Wi-Fi un momento y mira cuál
  desaparece de la lista.»

## 3. Estados que el diseño debe cubrir

- Nombre tuyo / anunciado / DNS / deducido (los cuatro, en lista y en detalle).
- Equipo identificado con frase «Creemos…» y con frase «Podría ser…» (conjetura).
- Cada uno de los 4 motivos de «no se sabe», con su siguiente paso.
- `trust` vacío («Por revisar») y con cada uno de los cuatro valores.
- Adoptar etiqueta: posible (vínculo fuerte), rechazado (409 con su motivo), en curso.
- «Esta PC» con varios adaptadores.
- Textos largos (nombre de 120, dueño de 60), móvil a 375 px, letra al 200 %.

## 4. Verificación (no negociable)

Capturas en 4 anchos (375, 768, 1280, 2560), tema claro y oscuro y letra grande, comparadas con el
lienzo aprobado; contraste de cada marca ≥ 3:1 y de cada texto ≥ 4,5:1; teclado de principio a
fin; consola sin errores; pruebas del panel con el arnés de node (`tests/test_panel_*`); revisor en
contexto limpio.

## 5. Para lanzar

Pegar en el chat:
`/design Lee docs/ENCARGO_DISENO_identificacion.md y C:\Users\steve\.claude\prompts\diseno-de-interfaces.md y diseña cómo el Administrador LAN enseña y deja corregir la identidad de cada equipo`
