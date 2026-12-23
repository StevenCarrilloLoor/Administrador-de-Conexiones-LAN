/* redes.js: «Los routers de tu casa» (Análisis › Redes) y la línea que dice qué parte de la casa no sale en la lista.
   Datos: GET /api/topology (leer no pregunta nada a la red) y scope_line del resumen. Las frases las escribe el servidor.
   Dibujo: el hilo del panel. Entero, lo suyo se ve; a trazos, no se sabe; suelto, no se ve desde aquí. */
"use strict";

const casaRed = { datos: null, fallo: "", intento: "", leyendo: false, ocupado: "", vuelta: 0, quietos: false };
const RED_PAPEL = {   // [tramo del hilo, etiqueta, color de la etiqueta]
  main: ["ok", "El principal", "ok"], watched: ["ok", "Se mira también", "ok"], extends: ["ok", "Lo suyo sale en la lista", "ok"],
  own: ["suelto", "Lo suyo no se ve desde aquí", "warn"], blind: ["suelto", "Ahora no se puede mirar", "warn"], was_own: ["nd", "Puede que no se vea lo suyo", "warn"], unknown: ["nd", "No se sabe", ""],
  conocidos: ["ok", "Solo los que ya se conocían", ""],     // por una ruta: uno nuevo no se descubre
};
const RED_TAPA = new Set(["own", "was_own", "unknown", "yes"]);      // lo que hay que averiguar o cambiar; «blind» se arregla solo
const RED_DELANTE = { yes: ["suelto", "Lo suyo no se ve desde aquí", "warn"], blind: RED_PAPEL.blind,
  watched: ["ok", "Se mira también", "ok"], nobody: ["ok", "Sin nada más conectado", "ok"], provider: ["ok", "Del proveedor", ""], none: ["ok", "Ninguno a la vista", "ok"], unknown: ["nd", "No se sabe", ""] };
const redEtiqueta = (texto, color) => `<span class="tag${color ? ` ${color}` : ""}">${esc(texto)}</span>`;
const redComo = (tapa, id) => (tapa && casaRed.datos.how.length ? `<button type="button" class="inline-link" data-hacer="red-como" data-de="${esc(id)}">Cómo ver lo suyo</button>` : "");
const redDibujo = (tramo, objeto, clase) => `<span class="red-dib${tramo === "ok" ? "" : " nd"}${clase}" aria-hidden="true">${hiloTramo(tramo)}<span class="h-obj${tramo === "ok" ? "" : " nd"}">${objeto}</span></span>`;
/* Lo que se puede apuntar de un router. Va con su pregunta: sin ella, «Reparte su propia red» parecía cambiar el router. */
function redApuntar(id, opciones) {
  const puesta = opciones.some(([, , si]) => si), equipo = id === "delante" ? "" : id;
  return `<div class="red-dice" role="group" aria-labelledby="red-n-${esc(id)} red-q-${esc(id)}"><span class="red-q" id="red-q-${esc(id)}">${puesta ? "Lo apuntaste tú:" : "¿Lo sabes? Apúntalo, no cambia nada en el router:"}</span>`
    + `${opciones.map(([texto, papel, si]) => redBoton(texto, equipo, papel, si)).join("")}`
    + `${puesta ? `<button type="button" class="inline-link" data-hacer="red-papel" data-equipo="${esc(equipo)}" data-papel=""${casaRed.ocupado ? ' aria-disabled="true"' : ""}>Quitar</button>` : ""}</div>`;
}
const redBoton = (texto, equipo, papel, puesto) => segBoton(texto, { "data-hacer": "red-papel", "data-equipo": equipo, "data-papel": papel, "aria-pressed": String(puesto) },
  { clase: `btn-sm${puesto ? " red-puesto" : ""}`, ocupado: !!casaRed.ocupado });

function redFila(r) {
  const [tramo, etiqueta, color] = RED_PAPEL[r.partial ? "conocidos" : r.role] || RED_PAPEL.unknown, hoy = r.set_by_user ? r.role : "";
  const botones = r.can_set ? redApuntar(r.device_id, [["Solo amplía el Wi‑Fi", "extends", hoy === "extends"], ["Reparte su propia red", "own", hoy === "own"]]) : "";
  return `<li class="red-r red-${esc(r.role)}" data-sitio="r:${esc(r.device_id)}">${redDibujo(tramo, HILO_OBJ.router, `${color === "warn" ? " tapa" : ""}${r.online ? "" : " lejos"}`)}
    <div class="red-t"><div class="red-n"><button type="button" class="act-link" id="red-n-${esc(r.device_id)}" data-dev="${esc(r.device_id)}"><b>${esc(r.name)}</b></button><span class="mono muted">${esc(r.ip)}</span>${r.online ? "" : '<span class="muted">fuera de línea</span>'}${redEtiqueta(etiqueta, color)}</div>
      <p>${esc(segunQuienMira(r.text))} ${redComo(r.partial || RED_TAPA.has(r.role), r.device_id)}</p>${botones}</div></li>`;
}
function redDelante(d) {
  // Lo que contó hace meses, o puede ser una red que ya se mira, no se pinta como cierto: «Ninguno a la vista» en verde encima
  // de «no se sabe si sigue igual».
  const viejo = d.since && d.state !== "nobody", puesto = d.state === "nobody";
  const [tramo, etiqueta, color] = viejo || d.maybe ? (d.state === "yes" ? RED_PAPEL.was_own : RED_DELANTE.unknown) : d.partial ? RED_PAPEL.conocidos : RED_DELANTE[d.state] || RED_DELANTE.unknown;
  const boton = d.state === "yes" || puesto ? redApuntar("delante", [["No tiene nada más conectado", "nobody", puesto]]) : "";
  const hay = ["yes", "blind", "watched", "nobody"].includes(d.state);
  return `<li class="red-r red-delante" data-sitio="r:delante">${redDibujo(tramo, hay ? HILO_OBJ.router : hiloPoste(tramo === "ok" ? "cerrado" : "abierto", tramo, tramo), color === "warn" ? " tapa" : "")}
    <div class="red-t"><div class="red-n"><b id="red-n-delante">${esc(d.title)}</b>${redEtiqueta(etiqueta, color)}</div>
      <p>${esc(segunQuienMira(d.text))}${d.checked_at ? ` <span class="red-hora">Lo contó el router ${esc(segHora(d.checked_at))}.</span>` : ""} ${redComo(d.partial || RED_TAPA.has(d.state), "delante")}</p>${boton}</div></li>`;
}
function pintarRouters() {
  const caja = $("#red-routers"), d = casaRed.datos;
  if (!caja) return;
  if (!d) {
    paint(caja, casaRed.fallo ? `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>No se pudo leer</b><p>${esc(casaRed.fallo)} Último intento: ${esc(segHora(casaRed.intento))}.</p>${segBoton(casaRed.leyendo ? "Leyendo…" : "Volver a leer", { "data-hacer": "red-leer" }, { ocupado: casaRed.leyendo })}</div></div>`
      : '<div class="vn-skel" aria-hidden="true"><i></i><i></i></div>');
    return;
  }
  if (!d.network) {
    paint(caja, `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>${esc(segunQuienMira("Esta PC no está conectada a ningún router"))}</b><p>Cuando lo esté, aquí saldrá qué routers hay en la casa.</p></div></div>`);
    return;
  }
  const nada = d.upstream.state === "unknown" ? " No se sabe si hay otro por delante."
    : d.upstream.since && d.upstream.state !== "nobody" ? ` Desde el ${d.upstream.since} no se sabe si hay otro por delante.` : "";
  const dicho = d.line || (d.routers.length > 1 ? "Lo que se conecte a cualquiera de estos routers sale en la lista." : `Solo se ve un router en tu red (${d.network}).`) + nada;
  paint(caja, `<p class="red-dicho">${icon(d.line || nada ? "unknown" : "check")}<span>${esc(segunQuienMira(dicho))}</span></p>
    <ul class="red-lista">${redDelante(d.upstream)}${d.routers.map(redFila).join("")}</ul>
    ${d.how.length ? `<div class="red-como"><h3 id="red-como" tabindex="-1" data-foco="red-como">Cómo ver lo que falta</h3><ul>${d.how.map((x) => `<li><b>${esc(segunQuienMira(x.title))}</b><p>${esc(segunQuienMira(x.text))}</p></li>`).join("")}</ul></div>` : ""}`);
}
async function cargarRouters() {
  if (casaRed.leyendo) return;
  const vuelta = casaRed.vuelta;
  casaRed.leyendo = true;
  if (casaRed.fallo) pintarRouters();           // el botón dice que está en ello
  try {
    const d = await api("/api/topology");
    if (vuelta !== casaRed.vuelta) return;      // mientras llegaba se apuntó algo: esta respuesta ya es vieja
    casaRed.datos = casaRed.quietos && casaRed.datos ? { ...d, routers: redEnSuSitio(d.routers, casaRed.datos.routers) } : d;
    casaRed.fallo = "";
  } catch (e) { casaRed.fallo = e.message; casaRed.intento = new Date().toISOString(); } finally { casaRed.leyendo = false; }
  pintarRouters();
}
/** Al entrar en la pestaña manda el orden del servidor. */
function entrarEnRouters() { casaRed.quietos = false; return cargarRouters(); }
/** Lo recién apuntado se queda en su sitio hasta volver a entrar, también cuando llega un barrido: el servidor pone primero lo que
    falta por saber, y la fila saltaba bajo el dedo. */
function redEnSuSitio(nuevos, antes) {
  const sitio = new Map((antes || []).map((r, i) => [r.device_id, i]));
  return nuevos.map((r, i) => [sitio.has(r.device_id) ? sitio.get(r.device_id) : sitio.size + i, r]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
}
/** Sobre la lista de equipos y bajo las redes de la portada. Una línea, no una alerta. */
function pintarAlcance() {
  const o = state.overview || {}, routers = o.scope_line
    ? `${esc(segunQuienMira(o.scope_line))} <button type="button" class="inline-link" data-hacer="red-ver">Ver los routers</button>` : "";
  // La portada ya cuenta los equipos de cada red anterior; en la lista solo se veía «No se sabe» en cada fila.
  const otras = o.elsewhere_line ? esc(segunQuienMira(o.elsewhere_line)) : "";
  [["#dev-alcance", [routers, otras]], ["#net-alcance", [routers]]].forEach(([sel, partes]) => {
    const caja = $(sel), lineas = partes.filter(Boolean);
    if (!caja) return;
    caja.hidden = !lineas.length;
    paint(caja, lineas.length ? `${icon("unknown", "ico-sm")}<span>${lineas.map((t) => `<span class="alc-l">${t}</span>`).join("")}</span>` : "");
  });
}
acciones["red-ver"] = () => segIr("redes");
acciones["red-como"] = () => { const t = $("#red-como"); t.scrollIntoView({ block: "center" }); t.focus({ preventScroll: true }); };
acciones["red-leer"] = cargarRouters;
acciones["red-papel"] = async (b) => {
  const { equipo, papel: pulsado } = b.dataset, hay = casaRed.datos, fila = equipo && hay.routers.find((r) => String(r.device_id) === equipo);
  if (casaRed.ocupado) return;
  // El que ya está puesto se quita: el botón es siempre el mismo y lo que cambia es si está pulsado.
  const papel = (fila ? fila.set_by_user && fila.role === pulsado : !equipo && hay.upstream.state === pulsado) ? "" : pulsado;
  casaRed.ocupado = equipo || "delante";
  casaRed.vuelta += 1;
  pintarRouters();
  try {
    const d = await api("/api/topology/role", { method: "PUT", body: JSON.stringify({ device_id: equipo ? Number(equipo) : null, role: papel || null }) });
    casaRed.datos = { ...d, routers: redEnSuSitio(d.routers, hay.routers) };
    casaRed.quietos = true;
    if (state.overview) state.overview.scope_line = casaRed.datos.line;
    decir(papel ? "Apuntado." : "Quitado: vuelve a «no se sabe».");
  } catch (e) { toast(`No se pudo apuntar: ${e.message}`, "bad"); }
  casaRed.ocupado = "";
  casaRed.vuelta += 1;
  pintarRouters();
  pintarAlcance();
  if (!pulsado) {                   // «Quitar» ya no está: el teclado sigue en esa fila, no en la caja entera
    const primero = $("#red-routers").querySelector(`[data-hacer="red-papel"][data-equipo="${equipo}"]`);
    if (primero) primero.focus({ preventScroll: true });
  }
};
