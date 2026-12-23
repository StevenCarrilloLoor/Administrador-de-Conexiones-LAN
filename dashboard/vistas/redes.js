/* redes.js: «Los routers de tu casa» (Análisis › Redes) y la línea que dice qué parte de la casa no sale en la lista.
   Datos: GET /api/topology (leer no pregunta nada a la red) y scope_line del resumen. Las frases las escribe el servidor.
   Dibujo: el hilo del panel. Entero, lo suyo se ve; a trazos, no se sabe; suelto, no se ve desde aquí. */
"use strict";

const casaRed = { datos: null, fallo: "", ocupado: "", vuelta: 0 };
const RED_PAPEL = {   // [tramo del hilo, etiqueta, color de la etiqueta]
  main: ["ok", "El principal", "ok"], watched: ["ok", "Se mira también", "ok"], extends: ["ok", "Lo suyo sale en la lista", "ok"],
  own: ["suelto", "Lo suyo no se ve desde aquí", "warn"], was_own: ["nd", "Puede que no se vea lo suyo", "warn"], unknown: ["nd", "No se sabe", ""],
};
const RED_DELANTE = { yes: ["nd", "Lo suyo no se ve desde aquí", "warn"], nobody: ["ok", "Sin nada más conectado", "ok"], provider: ["ok", "Del proveedor", ""], none: ["ok", "Ninguno a la vista", "ok"], unknown: ["nd", "No se sabe", ""] };
const redEtiqueta = (texto, color) => `<span class="tag${color ? ` ${color}` : ""}">${esc(texto)}</span>`;
const redBoton = (texto, equipo, papel, puesto) => segBoton(texto, { "data-hacer": "red-papel", "data-equipo": equipo, "data-papel": papel, "aria-pressed": String(puesto) },
  { clase: `btn-sm${puesto ? " red-puesto" : ""}`, ocupado: !!casaRed.ocupado });

function redFila(r) {
  const [tramo, etiqueta, color] = RED_PAPEL[r.role] || RED_PAPEL.unknown, hoy = r.set_by_user ? r.role : "";
  const botones = r.can_set ? `<div class="red-dice" role="group" aria-label="${esc(`Qué hace ${r.name}`)}">${redBoton("Solo amplía el Wi‑Fi", r.device_id, hoy === "extends" ? "" : "extends", hoy === "extends")}${redBoton("Reparte su propia red", r.device_id, hoy === "own" ? "" : "own", hoy === "own")}</div>` : "";
  return `<li class="red-r red-${esc(r.role)}" data-sitio="r:${esc(r.device_id)}"><span class="red-dib${tramo === "ok" ? "" : " nd"}" aria-hidden="true">${hiloTramo(tramo)}<span class="h-obj${tramo === "ok" ? "" : " nd"}">${HILO_OBJ.router}</span></span>
    <div class="red-t"><div class="red-n"><button type="button" class="act-link" data-dev="${esc(r.device_id)}"><b>${esc(r.name)}</b></button><span class="mono muted">${esc(r.ip)}</span>${r.online ? "" : '<span class="muted">fuera de línea</span>'}${redEtiqueta(etiqueta, color)}</div>
      <p>${esc(segunQuienMira(r.text))}</p>${botones}</div></li>`;
}
function redDelante(d) {
  const [tramo, etiqueta, color] = RED_DELANTE[d.state] || RED_DELANTE.unknown, puesto = d.state === "nobody";
  const boton = d.state === "yes" || puesto ? `<div class="red-dice">${redBoton("No tiene nada más conectado", "", puesto ? "" : "nobody", puesto)}</div>` : "";
  const hay = d.state === "yes" || puesto;
  return `<li class="red-r red-delante" data-sitio="r:delante"><span class="red-dib${tramo === "ok" ? "" : " nd"}" aria-hidden="true">${hiloTramo(tramo)}${hay
    ? `<span class="h-obj${tramo === "ok" ? "" : " nd"}">${HILO_OBJ.router}</span>` : `<span class="h-obj${tramo === "ok" ? "" : " nd"}">${hiloPoste(tramo === "ok" ? "cerrado" : "abierto", tramo, tramo)}</span>`}</span>
    <div class="red-t"><div class="red-n"><b>${esc(d.title)}</b>${redEtiqueta(etiqueta, color)}</div>
      <p>${esc(segunQuienMira(d.text))}${d.checked_at ? ` <span class="red-hora">Lo contó el router ${esc(segHora(d.checked_at))}.</span>` : ""}</p>${boton}</div></li>`;
}
function pintarRouters() {
  const caja = $("#red-routers"), d = casaRed.datos;
  if (!caja) return;
  if (!d) {
    paint(caja, casaRed.fallo ? `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>No se pudo leer</b><p>${esc(casaRed.fallo)}</p>${segBoton("Volver a leer", { "data-hacer": "red-leer" })}</div></div>`
      : '<div class="vn-skel" aria-hidden="true"><i></i><i></i></div>');
    return;
  }
  if (!d.network) {
    paint(caja, `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>${esc(segunQuienMira("Esta PC no está conectada a ningún router"))}</b><p>Cuando lo esté, aquí saldrá qué routers hay en la casa.</p></div></div>`);
    return;
  }
  const dicho = d.line || (d.routers.length > 1 ? "Lo que se conecte a cualquiera de estos routers sale en la lista." : `Solo se ve un router en tu red (${d.network}).`);
  paint(caja, `<p class="red-dicho">${icon(d.line ? "unknown" : "check")}<span>${esc(segunQuienMira(dicho))}</span></p>
    <ul class="red-lista">${redDelante(d.upstream)}${d.routers.map(redFila).join("")}</ul>
    ${d.how.length ? `<div class="red-como"><h3>Cómo ver lo que falta</h3><ul>${d.how.map((x) => `<li><b>${esc(segunQuienMira(x.title))}</b><p>${esc(segunQuienMira(x.text))}</p></li>`).join("")}</ul></div>` : ""}`);
}
async function cargarRouters() {
  const vuelta = casaRed.vuelta;
  try {
    const d = await api("/api/topology");
    if (vuelta !== casaRed.vuelta) return;      // mientras llegaba se apuntó algo: esta respuesta ya es vieja
    casaRed.datos = d; casaRed.fallo = "";
  } catch (e) { casaRed.fallo = e.message; }
  pintarRouters();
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
acciones["red-leer"] = cargarRouters;
acciones["red-papel"] = async (b) => {
  const { equipo, papel } = b.dataset;
  casaRed.ocupado = equipo || "delante";
  casaRed.vuelta += 1;
  pintarRouters();
  try {
    casaRed.datos = await api("/api/topology/role", { method: "PUT", body: JSON.stringify({ device_id: equipo ? Number(equipo) : null, role: papel || null }) });
    if (state.overview) state.overview.scope_line = casaRed.datos.line;
    decir(papel ? "Apuntado." : "Quitado: vuelve a «no se sabe».");
  } catch (e) { toast(`No se pudo apuntar: ${e.message}`, "bad"); }
  casaRed.ocupado = "";
  casaRed.vuelta += 1;
  pintarRouters();
  pintarAlcance();
};
