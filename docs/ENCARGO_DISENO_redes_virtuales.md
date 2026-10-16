# Encargo de diseño: redes virtuales y visibilidad de la red

**Qué es:** el material para `/design` del panel que falta tras la entrega del 2026-10-16.
**Cuándo leerlo:** antes de tocar el panel «Redes virtuales de esta PC», «Qué vio el último
barrido» o el aviso de la tarjeta «Red actual». **Estado:** diseñado con `/design` (lienzo
«Redes virtuales y visibilidad», 9 tableros, 2026-10-16) e implementado el mismo día en
`dashboard/app.js` (bloque «redes virtuales y visibilidad de la red»), `dashboard/index.html`
(vista Análisis y `#nc-notice`) y `dashboard/styles.css` (sección del mismo nombre). Pruebas:
`tests/test_panel_redes_virtuales.py`. El servidor: `GET /api/network/virtual` y `GET
/api/network/visibility`.
**Guía que se sigue:** `C:\Users\steve\.claude\prompts\diseno-de-interfaces.md` entera.

**Diferencias con el lienzo, a propósito:**

| En el lienzo | En la app | Por qué |
|---|---|---|
| «No se sabe» con punto hueco | Punto medio lleno (`.st.unk`) | La app ya usaba el hueco para «fuera de línea» (`styles.css`, `.st.off`) |
| Conexión de Tailscale en su columna | En la línea de la IP si el panel es estrecho; en columna desde 720 px de panel | Con el panel junto a «Qué vio el último barrido», las cuatro columnas no caben (container query) |
| Punto hueco con `--off` | Con `--muted-2` en estos paneles | `--off` sobre blanco mide 2,99:1 y un icono pide 3:1 |
| Aviso de la tarjeta visible en el móvil | Solo en Análisis | La tarjeta «Red actual» ya se ocultaba por debajo de 860 px |

## 0. El encargo

- **Pantallas:**
  1. *Análisis* (`#view-analisis`, `dashboard/index.html:392`): panel nuevo **«Redes virtuales de esta
     PC»**, junto a «Salud de la conexión», «Tipos de equipo», «Fabricantes» y «Presencia».
  2. *Tarjeta «Red actual»* de la barra lateral (`renderNetCard`, `dashboard/app.js:829`): **un aviso
     breve** cuando el último barrido lo justifica, con enlace a una explicación. Opcional: en
     Análisis, un bloque «Qué vio el último barrido» con lo que encontró cada método.
- **Quién la usa:** Steven, el dueño. Sabe de redes, pero quiere palabras claras y cifras reales.
  Usa el panel en su PC (Windows, 1440 px, y portátil a 1024 px) y a veces desde el móvil por la
  LAN (375 px). Lo abre a ratos, no ocho horas seguidas.
- **Tarea principal:** saber **si su amigo está conectado ahora** en la red virtual donde juegan
  (Tailscale, ZeroTier, Radmin VPN o Hamachi) y con quién habla esta PC por esas redes. Además,
  entender por qué la red física enseña pocos equipos cuando eso pasa.
- **Lo más importante de la vista:** quién está **en línea ahora** en cada red virtual.
- **Datos reales:** los de abajo (§2), capturados de las rutas nuevas en la PC del usuario. El
  ejemplo con equipos de §2.3 es de las pruebas automáticas y está marcado como tal.
- **Sistema visual:** el del panel, en `dashboard/styles.css` (ver §3). No se inventa otro.

## 1. Restricciones técnicas

- JavaScript sin frameworks en `dashboard/app.js`. CSP `script-src 'self'`: nada en línea ni de
  CDN. Todo dato externo pasa por `esc()` y se pinta con `paint()`. Iconos del sprite SVG de
  `index.html` (`#i-*`). Textos en español con tildes.
- Temas oscuro (por defecto) y claro desde los tokens de `:root` (`styles.css:14` y `:50`).
- Accesibilidad AA medida en los dos temas. Teclado completo. 375, 768, 1280 y 2560 px sin
  desplazamiento horizontal.
- Lectura: `GET /api/network/virtual`, con caché de 15 s en el servidor y sin tráfico de red.
  `?refresh=true` relee. `?check=true` pregunta con SendARP solo a los equipos ya conocidos de
  ZeroTier, Radmin y Hamachi: tarda hasta ~6 s, así que necesita un botón propio («Comprobar
  ahora») con estado ocupado.
- Diagnóstico: `GET /api/network/visibility`. Se rellena tras cada barrido del escáner.

## 2. Datos reales

### 2.1 `GET /api/network/virtual` en la PC del usuario (2026-10-16)

Tailscale está instalado pero no conecta. ZeroTier, Hamachi y Radmin están activos y sin equipos
con los que la PC haya hablado. Los textos de `state` y `note` son los que da el servidor.

```json
{"networks": [
  {"kind": "tailscale", "name": "Tailscale", "local_ip": null, "cidr": "100.64.0.0/10",
   "source": "tailscale", "state": "Tailscale no está conectado ahora mismo", "connected": false,
   "peers": [], "checked": false,
   "note": "Mientras Tailscale no esté conectado en esta PC no se puede saber quién está en línea."},
  {"kind": "zerotier", "name": "ZeroTier", "adapter": "ZeroTier Virtual Port",
   "local_ip": "10.144.147.210", "cidr": "10.144.0.0/16", "source": "vecinos", "state": "Conectada",
   "peers": [], "checked": false,
   "note": "Esta PC no ha hablado todavía con ningún otro equipo de esta red. Cuando juguéis o compartáis algo, aparecerá aquí."},
  {"kind": "hamachi", "name": "Hamachi", "local_ip": "25.33.159.168", "cidr": "25.0.0.0/8", "...": "igual, sin equipos"},
  {"kind": "radmin", "name": "Radmin VPN", "local_ip": "26.227.22.43", "cidr": "26.0.0.0/8", "...": "igual, sin equipos"}
], "checked": false}
```

La tabla de vecinos de Tailscale recordaba tres IP con las que la PC había hablado. Una era
100.104.178.38, el portátil del amigo, pero sin estado actual porque Tailscale no estaba conectado.

### 2.2 Último barrido de la red física (medido el 2026-10-16, por cable)

`192.168.0.0/24`: captura directa 55 respuestas, tabla de Windows 54, SendARP no hizo falta;
48 equipos distintos. Con Npcap anulado a propósito: SendARP 54, router incluido, 47 equipos.
El caso real que motivó todo, del registro del 2026-10-15: «directo=0, Windows=2». El panel mostró
2 equipos en línea, que eran las dos impresoras en caché.

Forma de cada red en `/api/network/visibility` (siempre la del último barrido TERMINADO: mientras
se barre se sigue viendo el anterior):
`{cidr, description, local_ip, gateway, direct, windows, doubtful, sendarp, total, gateway_seen,
others, npcap_blind, complete, not_asked, unanswered, failed, incomplete_reason,
incomplete_detail, at, notices:[{kind, text}]}`.
`doubtful` son las MAC que Windows recordaba sin confirmar. `complete` es `false` cuando no se
llegó a preguntar a todas las direcciones: `not_asked` sin preguntar, `unanswered` sin respuesta a
tiempo y `failed` preguntas que fallaron. `incomplete_reason` dice por qué (`plazo`, `limite` si la
red pasa de 1024 direcciones, `parada` al cerrar la app, `fallo`), con `incomplete_detail` para el
error; los dos son `null` si se completó. Los `kind` posibles son `nadie`, `solo_router`,
`npcap_ciego`, `npcap_sin_router` e `incompleto` (este último puede ir junto a otro, y su texto
cambia según el motivo); sus textos están en `api/routers/network.py`.

### 2.3 Estado CON equipos: ejemplo de las pruebas (no son datos reales)

En `tests/test_redes_virtuales.py`:
- **Tailscale conectado:** «knee-socks», Windows, en línea, conexión directa; «servidor», Linux,
  en línea, por relé «mia»; «movil-viejo», Android, desconectado, visto el 1-oct.
- **Radmin:** 26.10.20.30 «activo ahora»; 26.40.50.60 «visto antes».
- **Tras «Comprobar ahora»:** «en línea» / «no contesta» / «sin respuesta a tiempo» / «no se
  pudo comprobar» (falló la pregunta) / «sin comprobar: no dio tiempo» (más de 32 equipos y el
  plazo de 6 s se acabó antes de llegar a ellos). Cada red trae `checked_count`: a cuántos se
  llegó a preguntar (sin contar aquellos cuya pregunta falló).
- **Tailscale:** además de «en línea» y «desconectado», «en línea, sin tráfico ahora» (sin
  directa ni relé, porque no hay conexión abierta), y la red entera con `connected: null` y
  `state` «No se pudo leer el estado de Tailscale» cuando el programa no contesta.

Campos de cada equipo:
- **Tailscale:** `{name, ip, os, online, active, state, last_seen, direct, relay}`. `last_seen`
  puede ser `null` (nunca visto).
- **Las demás redes:** `{ip, mac, online (true | false | null), state}`. `null` significa «no se
  sabe» y se pinta distinto de «no».

Si la lectura entera falla, la respuesta es `{"networks": [], "error": "<frase>", ...}`: hay que
enseñar la frase, no «no hay redes». Si solo falla leer los adaptadores, `error` viene junto a las
redes que sí se pudieron leer (Tailscale tiene su propia lista).

## 3. Sistema visual existente

- **Tipografía:** `--font` es Segoe UI Variable o el sistema; `--mono` solo para IP y MAC (`.ip`,
  `.mac`). Escala `--fs-xs` 12 a `--fs-2xl` 28.
- **Espaciado:** `--s1` 4 … `--s8` 36. **Radios:** `--r-xs` 4 … `--r-xl` 12.
- **Color:** `--accent` para la acción principal; `--ok`, `--warn` y `--crit` para estados, con
  sus `*-soft`; `--muted` y `--muted-2` para lo secundario; superficies `--surface` … `--surface-3`.
- **Componentes:** `.panel`/`.panel-head`/`.panel-body`, `.htable` (tabla de trabajo),
  `.status-line` (`.good`/`.bad`), `.btn`/`.btn-primary`, `.is-busy` (icono girando), `.sub`
  (texto secundario) y el diálogo `dialogo()`.
- **Iconos útiles:** `i-wifi`, `i-wifi-off`, `i-route`, `i-link`, `i-gamepad`, `i-laptop`,
  `i-phone`, `i-check`, `i-alert`, `i-info`, `i-clock`, `i-scan`.

## 4. Estados que el diseño debe cubrir

1. Tailscale no instalado: la tarjeta no aparece.
2. Tailscale desconectado: lo dice y no enseña equipos.
3. Tailscale conectado sin otros equipos.
4. Tailscale con equipos en línea (directo o por relé) y desconectados (con «visto hace…»).
5. Red de nivel 2 sin equipos: estado vacío con su explicación.
6. Red de nivel 2 con «activo ahora» y «visto antes».
7. «Comprobar ahora» en curso: botón ocupado, sin que salte el diseño.
8. Comprobación terminada: «en línea», «no contesta», «sin respuesta a tiempo», «no se pudo
   comprobar» y «sin comprobar: no dio tiempo», con cuántos se comprobaron.
9. Error de lectura: el `error` de la respuesta (lectura entera) o el `state`/`note` de una red
   (Tailscale que no contesta).
10. Ninguna red virtual en la PC: estado vacío con el porqué.
11. Caso denso: 30 equipos, nombres de 40 caracteres, IPv4 largas.
12. Avisos de visibilidad en la tarjeta de red: `nadie`, `solo_router`, `npcap_ciego`,
    `npcap_sin_router` e `incompleto` (que puede sumarse a otro). Breves, con enlace a la
    explicación larga, y sin alarmar cuando todo va bien.

## 5. Para lanzar (ya hecho)

Se lanzó el 2026-10-16 con:
`/design Lee docs/ENCARGO_DISENO_redes_virtuales.md y C:\Users\steve\.claude\prompts\diseno-de-interfaces.md y diseña el panel «Redes virtuales de esta PC» de Análisis y los avisos de visibilidad de la tarjeta de red del Administrador LAN`
