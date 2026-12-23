/* seguridad.js: Análisis › Seguridad y Puertos, y los puertos de la ficha.
   Un puerto abierto es una puerta, y su dibujo es el estado: abierta, cerrada, entornada (abierta y dada por
   buena), sin mirar, o la que da a la calle. Los textos, los pasos y los botones los redacta el servidor
   (GET /api/security y GET /api/ports): aquí solo se colocan. Revisar es siempre a petición. */
"use strict";

/* ================================ la puerta ================================ */
const SEG_MARCO = "M10 100V8a4 4 0 0 1 4-4h44a4 4 0 0 1 4 4v92";
const SEG_DIBUJO = {
  cerrada: `<path class="hueco" d="${SEG_MARCO}z"/><g class="hoja"><path class="cuerpo" d="${SEG_MARCO}z"/><path class="raya tenue" d="M22 18h28v22H22z M22 54h16v32H22z"/><path class="lleno" d="M51 58a4 4 0 1 1 0 8a4 4 0 1 1 0-8z"/></g><path class="raya" d="M2 100h68"/>`,
  abierta: `<path class="luz" d="M38 100h24l10 14H42z"/><path class="hueco" d="${SEG_MARCO}z"/><path class="cuerpo" d="M10 5L38 16V113L10 100z"/><path class="lleno" d="M31 62a3.6 3.6 0 1 1 0 7.2a3.6 3.6 0 1 1 0-7.2z"/><path class="raya" d="M38 100h32 M2 100h8"/>`,
  entornada: `<path class="hueco" d="${SEG_MARCO}z"/><path class="cuerpo" d="M10 5L50 11V108L10 100z"/><path class="lleno" d="M42 60a3.8 3.8 0 1 1 0 7.6a3.8 3.8 0 1 1 0-7.6z"/><path class="raya" d="M50 100h20 M2 100h8"/>`,
  nose: `<path class="rayado" d="M12 26L32 6 M12 46L52 6 M12 66L60 18 M12 86L60 38 M18 100L60 58 M38 100L60 78"/><path class="disco" d="M36 35a17 17 0 1 1 0 34a17 17 0 1 1 0-34z"/><path class="raya" d="M31 48c0-3 2-5 5-5s5 2 5 5c0 3.5-5 4-5 7.5 M36 61v.2"/><path class="linde" d="${SEG_MARCO}"/><path class="raya" d="M2 100h68"/>`,
  vacia: `<path class="linde" d="${SEG_MARCO}"/><path class="raya" d="M2 100h68"/>`,
};
const SEG_FORMA = { alta: "abierta", media: "abierta", baja: "abierta", info: "abierta", libre: "abierta" };
/* La que da a la calle lleva el globo en la esquina: se distingue sin leer. */
const SEG_CALLE = '<g class="globo"><circle cx="59" cy="13" r="13"/><path d="M59 5a8 8 0 1 1 0 16a8 8 0 1 1 0-16z M51.5 13h15 M59 5c-5 5-5 11 0 16 M59 5c5 5 5 11 0 16"/></g>';
/** estado: alta | media | baja | libre (abierta sin riesgo) | entornada | cerrada | nose | vacia. n: el número, encima. */
function segPuerta(estado, alto, n, { calle = false, id = "" } = {}) {
  return `<span class="sg-p sg-${estado}${alto < 45 ? " sg-chica" : ""}"${id ? ` data-puerta="${esc(id)}" data-estado="${estado}"` : ""}>${n == null ? "" : `<b class="mono">${esc(n)}</b>`}` +
    `<svg viewBox="0 0 72 116" width="${Math.round(alto * 72 / 116)}" height="${alto}" aria-hidden="true">${SEG_DIBUJO[SEG_FORMA[estado] || estado]}${calle ? SEG_CALLE : ""}</svg></span>`;
}
/** Seis puertas en fila, para cuando no hay nada que listar. avance: 0-100 pinta el hilo de la revisión; roto: se paró ahí. */
function segPared(estado, dicho, { avance = null, roto = false } = {}) {
  return `<div class="sg-pared${avance == null ? "" : " con-hilo"}" role="img" aria-label="${esc(dicho)}"><div class="sg-pared-f">${segPuerta(estado, 76).repeat(6)}</div>` +
    `${avance == null ? "" : `<div class="sg-hilo"><i data-v="${avance}" data-barra="pared"></i>${roto ? `<span class="sg-roto">${icon("x")}</span>` : "<u></u>"}<s></s></div>`}</div>`;
}

/* ================================ piezas ================================ */
const SEG_NIVEL = { alta: ["Riesgo alto", "sg-tag-alta", "bad"], media: ["Riesgo medio", "warn", "warn"], baja: ["Riesgo bajo", "", "none"], info: ["Para saber", "accent", "info"] };
const SEG_TOPE = 12;            // de los iguales, cuántos se enseñan antes de «Ver los otros»
const segNivel = (s) => `<span class="tag ${SEG_NIVEL[s][1]}">${icon(s === "info" ? "info" : "alert")}${SEG_NIVEL[s][0]}</span>`;
const segCalleTag = `<span class="tag sg-tag-alta">${icon("globo")}Se llega desde internet</span>`;
const segMayus = (t) => String(t || "").replace(/^./, (c) => c.toUpperCase());
const segHora = (iso) => { const t = horaDe(iso); return /^\d/.test(t) ? `el ${t}` : t; };      // «hoy a las 19:34», «el 19 dic a las 18:05»
const segWeb = (u) => (/^https?:\/\//i.test(String(u || "")) ? String(u) : "");
const segIcono = (tipo) => visualOf({ _kind: tipo ? classify({ detected_type: tipo }) : "unknown" }).icon;
const segEquipoIco = (tipo) => `<span class="dev-ico${segIcono(tipo) === "unknown" ? " unk" : ""}">${icon(segIcono(tipo))}</span>`;
function segPanel(titulo, cuerpo, { n = "", extra = "", clase = "", ico = "" } = {}) {
  return `<section class="panel${clase ? ` ${clase}` : ""}"><header class="panel-head">${ico}<h2>${esc(titulo)}</h2>${n ? `<span class="count">${esc(n)}</span>` : ""}${extra}</header>${cuerpo}</section>`;
}
/** datos: {"data-hacer":…, …}. ocupado: se ve apagado, pero conserva el foco. */
function segBoton(texto, datos, { clase = "btn-sm", ico = "", ocupado = false } = {}) {
  const at = Object.entries(datos).map(([k, v]) => ` ${k}="${esc(v)}"`).join("");
  return `<button type="button" class="btn ${clase}"${at}${ocupado ? ' aria-disabled="true"' : ""}>${ico ? icon(ico, "ico-sm") : ""}${esc(texto)}</button>`;
}
const segEnlace = (texto, url, clase = "btn btn-sm") => (segWeb(url) ? `<a class="${clase}" href="${esc(segWeb(url))}" target="_blank" rel="noopener noreferrer">${esc(texto)}</a>` : "");
/* Lo que suelta el propio aparato: a mano, pero plegado. Abierto sigue abierto aunque se repinte. */
function segDetalles(clave, html) {
  if (!html) return "";
  return `<details class="sg-mas"${segEstado.abiertos.has(clave) ? " open" : ""}><summary data-hacer="seg-detalles" data-detalle="${esc(clave)}">Detalles técnicos${icon("chev-down", "ico-sm")}</summary><p>${html}</p></details>`;
}
const segSaludo = (clave, banner) => segDetalles(clave, banner ? `Al conectarse dice: «<span class="mono">${esc(banner)}</span>».` : "");
const segTecnico = (t) => (t ? `<p class="sg-tec">${esc(t)}</p>` : "");
/** Por qué importa y qué hacer. donde: dónde está el botón de su página, si lo hay. */
function segConsejo(x, donde) {
  // En la pantalla ancha el botón está al lado; en el teléfono, debajo.
  const sitio = donde === "al lado" ? '<span class="solo-ancho">al lado</span><span class="solo-movil">de abajo</span>' : donde;
  const paso = (s) => (donde && s === "Abre su página." ? `Abre su página (botón ${sitio}).` : esc(s)), pasos = x.steps || [];
  return (x.text ? `<p class="sg-que">${esc(x.text)}</p>` : "") +
    (pasos.length ? `<p><b>Qué hacer:</b></p><ol class="sg-pasos">${pasos.map((s) => `<li>${paso(s)}</li>`).join("")}</ol>`
      : x.action ? `<p><b>Qué hacer:</b> ${esc(x.action)}</p>` : "");
}
/* Las tres respuestas a «compruébalo»: cerrado, sigue abierto y no se sabe. */
const segTono = (r) => (r.fixed ? ["check", "ok", "Cerrado"] : r.fixed === false ? ["x", "bad", "Sigue abierto"] : ["unknown", "none", "No se sabe"]);
function segContesta(r) {
  const [i, c, palabra] = segTono(r);
  return `<div class="sg-cont"><p class="sg-pal n-${c}">${icon(i)}<b>${esc(r.title || palabra)}</b></p>${r.text ? `<p>${esc(r.text)}</p>` : ""}${!r.note ? "" : r.fixed === false ? `<p><b>Qué hacer:</b> ${esc(r.note)}</p>` : `<p class="sg-que">${esc(r.note)}</p>`}` +
    `${r.checked_at ? `<p class="sg-hora">Comprobado ${esc(segHora(r.checked_at))}</p>` : ""}</div>`;
}
const segDice = (ico, clase, titulo, texto, mas = "") => `<div class="sg-dice"><span class="n-${clase}">${icon(ico)}</span><div><h4>${esc(titulo)}</h4>${texto ? `<p>${esc(texto)}</p>` : ""}${mas}</div></div>`;
/* Es esta PC: mirado desde el teléfono, «esta» es otra. */
function segMotivo(x) {
  return x.code === "esta_pc" && !desdeEstaPC() ? "Es la PC donde está instalada la aplicación: desde ella misma no se ve lo que ven los demás." : segunQuienMira(x.reason);
}

/* ================================ datos ================================ */
const segEstado = {
  apartado: "seguridad", modo: "arreglar",
  red: undefined, redFallo: "",            // GET /api/security. undefined = todavía no se ha leído
  puertos: undefined, puertosFallo: "",    // GET /api/ports
  turno: 0, puesto: 0, leido: 0,           // la respuesta de una petición vieja no pisa a la nueva
  respuestas: new Map(),                   // clave del hallazgo -> lo que contestó al comprobarlo, con su sitio en la lista
  ocupado: new Set(),                      // claves que se están comprobando o guardando
  abiertos: new Set(), enteras: new Set(), // «Detalles técnicos» y listas largas desplegadas
  ficha: new Map(),                        // puerto o regla -> respuesta, en la ficha abierta
  latido: null, avisado: 0,
};
async function segCargar() {
  const turno = ++segEstado.turno, leer = (ruta) => api(ruta).then((d) => [d, ""], (e) => [undefined, e.message || "no contestó"]);
  const [[red, redFallo], [puertos, puertosFallo]] = await Promise.all([leer("/api/security"), leer("/api/ports")]);
  if (turno < segEstado.puesto) return;
  Object.assign(segEstado, { puesto: turno, leido: Date.now(), redFallo, puertosFallo });
  // Un fallo no borra lo que ya se sabía.
  if (red) segEstado.red = red;
  if (puertos) segEstado.puertos = puertos;
  segOlvidarViejas();
  segPintarTodo();
  segLatir();
}
/* Lo que contestó al comprobar vale hasta que se sepa algo más nuevo: si después se le volvió a ver abierto, manda eso. */
const segMasNuevo = (visto, r) => !!r && !!r.fixed && !!visto && !!r.checked_at && toDate(visto) > toDate(r.checked_at);
function segOlvidarViejas() {
  [segEstado.red, segEstado.puertos].forEach((x) => ((x && x.groups) || []).forEach((g) => g.keys.forEach((clave) => {
    const d = g.devices.find((y) => y.key === clave), r = segEstado.respuestas.get(clave);
    if (r && segMasNuevo((d && d.seen_at) || g.seen_at, r.r)) segEstado.respuestas.delete(clave);
  })));
}
/* El avance llega por WebSocket; si se calla con una revisión en marcha, se pregunta. */
function segLatir() {
  clearTimeout(segEstado.latido);
  const p = segEstado.puertos;
  if (state.view !== "analisis" || !(p && p.review && p.review.running)) return;
  segEstado.latido = setTimeout(() => { if (Date.now() - segEstado.avisado > 4500) void segCargar(); else segLatir(); }, 5000);
}
let segPronto = null;
function segCargarPronto() {
  if (!segPronto) segPronto = setTimeout(() => { segPronto = null; void segCargar(); }, 700);
}
function segAvance(d) {
  const p = segEstado.puertos, antes = (p && p.review) || null;
  segEstado.avisado = Date.now();
  if (p) segEstado.puertos = { ...p, review: d };
  if (state.view !== "analisis") return;
  if (!antes || d.done > antes.done || antes.running !== d.running) segCargarPronto();
  if (antes && antes.running && !d.running) segAcabo(d);
  segPintarTodo();
  segLatir();
}
function segAcabo(d) {
  // De un solo equipo ya habla su ficha, si está abierta.
  if (d.total === 1 && d.devices[0] && d.devices[0].device_id === state.drawerId) return;
  const hechos = d.devices.filter((x) => x.status === "hecho"), graves = hechos.filter((x) => x.worst).length;
  if (d.cancelled) toast("Revisión parada. Lo ya revisado se queda", "");
  else if (d.interrupted) toast(`La revisión se paró. ${segunQuienMira(d.interrupted)}`, "warn");
  else if (!hechos.length) toast(d.failed.length ? "No se pudieron revisar los puertos" : "No había ningún equipo que revisar", "warn");
  else toast(`Puertos revisados en ${plural(hechos.length, "equipo", "equipos")}: ${graves ? `${graves} con algún riesgo` : "ninguno con riesgo"}${d.failed.length ? `. ${plural(d.failed.length, "no se pudo revisar", "no se pudieron revisar")}` : ""}`, graves || d.failed.length ? "warn" : "good");
}
alLlegar("port_review", segAvance);

/* ================================ pestañas y dirección ================================ */
const SEG_APARTADOS = ["seguridad", "identificacion", "redes", "barrido", "salud", "presencia"];
const SEG_SUB = {
  identificacion: "Quién es quién en tu red, por tipo y por fabricante", redes: "Los routers de tu casa y las redes donde juegas o compartes archivos con otros",
  barrido: "Qué encontró cada forma de buscar equipos", salud: "Cómo respondió cada equipo en las últimas 24 horas", presencia: "Quién ha faltado más en los últimos 30 días",
};
/* La dirección guarda lo que está abierto: #analisis es Seguridad; #analisis?ver=puertos, Puertos; #analisis?ver=salud, Salud… */
const segDonde = () => (segEstado.apartado !== "seguridad" ? segEstado.apartado : segEstado.modo === "puertos" ? "puertos" : "");
const segHash = (ver) => (ver && ver !== "seguridad" ? `?ver=${ver}` : "");
function segPoner(ver) {
  segEstado.modo = ver === "puertos" ? "puertos" : "arreglar";
  segEstado.apartado = SEG_APARTADOS.includes(ver) ? ver : "seguridad";
}
function segLeerDireccion() { segPoner(new URLSearchParams(location.hash.split("?")[1] || "").get("ver") || ""); }
/** Abre un apartado de Análisis desde cualquier sitio: "", "puertos", "salud", "barrido"… */
function segIr(ver) {
  if (state.view !== "analisis") { location.hash = `analisis${segHash(ver)}`; return; }
  segPoner(ver);
  segMostrar();
}
function segMostrar() {
  const e = segEstado;
  SEG_APARTADOS.forEach((k) => {
    const suya = k === e.apartado, t = $(`#segt-${k}`);
    t.setAttribute("aria-selected", String(suya));
    if (suya) t.removeAttribute("tabindex"); else t.setAttribute("tabindex", "-1");
    $(`#segp-${k}`).hidden = !suya;
  });
  const abierta = $(`#segt-${e.apartado}`), lista = $("#seg-pestanas");
  if (lista.scrollWidth > lista.clientWidth) lista.scrollLeft = abierta.offsetLeft - lista.offsetLeft - 24;
  $("#seg-modo").hidden = e.apartado !== "seguridad";
  $$("#seg-modo button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.modo === e.modo)));
  $("#seg-arreglar").hidden = e.modo !== "arreglar";
  $("#seg-puertos").hidden = e.modo !== "puertos";
  // Cada botón de la cabecera, solo con lo suyo: así nunca hay dos azules.
  $("#identify-all-btn").hidden = e.apartado !== "identificacion";
  $("#health-all-btn").hidden = e.apartado !== "salud";
  if (e.apartado === "seguridad" && Date.now() - e.leido > 5000) void segCargar();
  if (e.apartado === "redes") void entrarEnRouters();
  renderSubtitle();                 // al cambiar de pestaña seguía el texto de la anterior
  segPintarTodo();
  syncUrl();
}
acciones["seg-pestana"] = (b) => { segPoner(b.dataset.apartado); segMostrar(); };
acciones["seg-modo"] = (b) => { segPoner(b.dataset.modo === "puertos" ? "puertos" : ""); segMostrar(); };
$("#seg-pestanas").addEventListener("keydown", (ev) => {
  const n = SEG_APARTADOS.length, i = SEG_APARTADOS.indexOf(segEstado.apartado);
  const va = { ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 }[ev.key];
  if (va === undefined) return;
  ev.preventDefault();
  segPoner(SEG_APARTADOS[va]);
  segMostrar();
  $(`#segt-${SEG_APARTADOS[va]}`).focus();
});
window.addEventListener("hashchange", () => {
  if (state.view !== "analisis" || viewFromHash() !== "analisis") return;
  const antes = segDonde();
  segLeerDireccion();
  if (segDonde() !== antes) segMostrar();
});

/* ================================ pintar ================================ */
/* Solo se mueve lo que cambió: la barra que avanza, la puerta que se cierra y el sello de lo recién revisado. */
function segPintar(sel, html) {
  const caja = $(sel), de = (atributo, valor) => new Map($$(`[data-${atributo}]`, caja).map((n) => [n.dataset[atributo], n.dataset[valor]]));
  const barras = de("barra", "v"), puertas = de("puerta", "estado"), sellos = de("sello", "sello"), habia = !!caja.innerHTML;
  if (!pintarVivo(caja, html) || !habia || !panelAbierto || sinMovimiento() || !seVe(caja)) return;
  $$("[data-barra]", caja).forEach((n) => {
    const v = barras.get(n.dataset.barra);
    if (v != null && v !== n.dataset.v) animar(n, [{ width: `${v}%` }, { width: `${n.dataset.v}%` }], MOV.tramo, MOV.llega);
  });
  $$('[data-estado="cerrada"]', caja).forEach((n) => {
    const era = puertas.get(n.dataset.puerta), hoja = $(".hoja", n);
    if (!era || era === "cerrada" || !hoja) return;
    n.classList.add(`sg-${era}`);
    const fin = () => n.classList.remove(`sg-${era}`);
    animar(hoja, [{ transform: "scaleX(.5)" }, { transform: "none" }], MOV.tramo, MOV.viaja).finished.then(fin, fin);
  });
  $$("[data-sello]", caja).forEach((n) => { if (!sellos.has(n.dataset.sello)) animar(n, [{ transform: "scale(.4)", opacity: 0 }, { transform: "none", opacity: 1 }], MOV.pieza, MOV.encaja); });
}
function segPintarTodo() {
  if (state.view !== "analisis" || segEstado.apartado !== "seguridad") return;
  if (segEstado.modo === "puertos") segPintarPuertos(); else segPintarArreglar();
  renderSubtitle();
}
const segCargando = (t) => `<section class="sg-marcha" aria-busy="true"><h2>${esc(t)}</h2>${segPared("vacia", "Todavía no se sabe")}</section>`;
const segSinLeer = (t, motivo) => segPanel(t, `<div class="vacio">${icon("alert", "ico-lg")}<div><b>No se pudo leer</b><p>${esc(motivo)}</p>${segBoton("Volver a probar", { "data-hacer": "seg-otra-vez" }, { clase: "" })}</div></div>`);
/* Con un fallo suelto se sigue viendo lo de antes, y se dice de cuándo es. */
const segAviso = (fallo) => (fallo ? `<p class="sg-nota sg-ojo" role="status">${icon("alert", "ico-sm")}<span>No se pudo actualizar: ${esc(fallo)} Esto es lo que se sabía antes.</span>${segBoton("Volver a probar", { "data-hacer": "seg-otra-vez" })}</p>` : "");
acciones["seg-otra-vez"] = () => segCargar();
acciones["seg-ficha-otra-vez"] = () => (state.drawerId != null ? cargarPuertos(state.drawerId) : null);
acciones["seg-detalles"] = (b) => {
  const d = b.closest("details"), k = b.dataset.detalle;
  d.open = !d.open;
  if (d.open) segEstado.abiertos.add(k); else segEstado.abiertos.delete(k);
};
acciones["seg-mas"] = (b) => { segEstado.enteras.add(b.dataset.lista); segPintarTodo(); };

/* ================================ Qué arreglar ================================ */
/* Lo comprobado se queda en su sitio con la respuesta, aunque el servidor ya no lo cuente como riesgo. */
function segConRespuestas(grupos) {
  const lista = (grupos || []).map((g) => ({ ...g, devices: [...g.devices] }));
  segEstado.respuestas.forEach((r, clave) => {
    let g = lista.find((x) => x.id === r.grupo.id);
    if (!g) {
      g = { ...r.grupo, devices: [], resuelto: true };
      const mismas = lista.map((x, i) => i).filter((i) => lista[i].severity === g.severity), detras = lista.findIndex((x) => "alta media baja info".indexOf(x.severity) > "alta media baja info".indexOf(g.severity));
      const base = mismas.length ? mismas[0] : detras < 0 ? lista.length : detras;
      lista.splice(Math.min(base + r.puesto, base + mismas.length), 0, g);
    }
    if (r.equipo && !g.devices.some((d) => d.key === clave)) g.devices.splice(Math.min(r.fila, g.devices.length), 0, r.equipo);
  });
  return lista;
}
const segClave = (g, d) => (d ? d.key : g.keys[0]);
const segVarios = (g) => g.devices.length > 1;
/* El número de la puerta: el puerto del equipo o, en una regla del router, el de fuera. */
function segDibujo(g, alto, id) {
  const una = !segVarios(g) && segEstado.respuestas.get(segClave(g, g.devices[0]));
  const cerrada = una ? una.r.fixed === true : g.resuelto;
  const n = g.port != null ? g.port : g.rule ? g.rule.external_port : null;
  // Una regla que el router no volvió a contar: no se sabe si sigue abierta, y no se dibuja como si se supiera.
  if (n != null) return segPuerta(cerrada ? "cerrada" : una ? (una.r.fixed == null ? "nose" : g.severity) : g.failed_at ? "nose" : g.severity, alto, n, { calle: g.internet === true && !cerrada, id });
  const clave = g.keys[0], i = clave === "sin_revisar" ? "unknown" : clave === "upnp" || clave === "puertos_sin_leer" ? "router" : clave.startsWith("wifi:") ? "wifi" : clave.startsWith("ip:") ? "globo" : clave.startsWith("desconocido:") ? "alert" : "info";
  return `<span class="sg-ico${g.severity === "info" ? " info" : clave === "sin_revisar" ? " q" : ""}${alto > 120 ? " enorme" : ""}">${icon(i)}</span>`;
}
/** Los botones de un hallazgo (o de uno de los iguales). azul: es lo primero que hay que hacer en la pantalla. */
function segBotones(g, d, { clase = "btn-sm", azul = false } = {}) {
  const clave = segClave(g, d), b = (d && d.buttons) || g.buttons || {}, va = segEstado.ocupado.has(clave), respuesta = segEstado.respuestas.get(clave), principal = `btn ${azul ? "btn-primary" : clase}`;
  if (respuesta && respuesta.r.fixed) return "";
  const router = (segEstado.red && segEstado.red.router) || (segEstado.puertos && segEstado.puertos.router) || {};
  const datos = { "data-clave": clave }, esta = `${clave}:${d && d.device_id}`;
  return [
    g.mode === "cerrar" && d ? segEnlace("Abrir su página", d.page_url, principal) : g.mode === "router" ? segEnlace("Abrir la página del router", router.admin_url, principal) : "",
    clave === "sin_revisar" ? segBoton(vistas.revisar ? "Revisar uno tras otro" : "Ver la lista", { "data-go": vistas.revisar ? "view:revisar" : "seg:revisar" }, { clase }) : "",
    clave.startsWith("desconocido:") && d && d.device_id != null ? segBoton("Ver equipo", { "data-go": `dev:${d.device_id}`, "data-de": esta }, { clase }) : "",
    b.check ? segBoton(va ? (g.mode === "router" ? "Preguntando…" : "Comprobando…") : respuesta && respuesta.r.fixed == null ? "Probar otra vez" : b.check, { "data-hacer": "seg-comprobar", ...datos }, { clase, ico: va ? "scan" : "", ocupado: va }) : "",
    b.accept ? segBoton(b.accept, { "data-hacer": "seg-aceptar", ...datos }, { clase, ocupado: va }) : "",
  ].join("");
}
/* Lo que vale para todos los iguales de una vez. */
function segParaTodos(g) {
  const b = g.buttons || {}, van = g.keys.filter((k) => segEstado.ocupado.has(k)).length, datos = { "data-grupo": g.id };
  if (g.resuelto) return "";
  return `<span class="bs">${b.check ? segBoton(van ? `Comprobando… quedan ${van}` : b.check, { "data-hacer": "seg-comprobar-todos", ...datos }, { ico: van ? "scan" : "", ocupado: !!van }) : ""}${b.accept ? segBoton(b.accept, { "data-hacer": "seg-aceptar-todos", ...datos }, { ocupado: !!van }) : ""}</span>`;
}
function segIgual(g, d) {
  const resp = segEstado.respuestas.get(d.key), [i, c, palabra] = resp ? segTono(resp.r) : [];
  return `<li data-sitio="${esc(`${g.id}|${d.key}`)}">${segEquipoIco(d.type)}<span class="sg-nom" title="${esc(d.name)}"><b>${esc(d.name)}</b><span class="mono">${esc(d.ip || "")}</span>${d.other_network && !g.devices.every((x) => x.other_network) ? "<span>En otra red</span>" : ""}</span>` +
    `<span class="bs">${resp ? `<span class="sg-corta n-${c}">${icon(i, "ico-sm")}${palabra}</span>` : ""}${segBotones(g, d)}</span></li>`;
}
function segIguales(g, clase = "dos") {
  if (!segVarios(g)) return "";
  const todas = segEstado.enteras.has(g.id) || g.devices.length <= SEG_TOPE + 1, van = todas ? g.devices : g.devices.slice(0, SEG_TOPE);
  return `<ul class="sg-iguales ${clase}">${van.map((d) => segIgual(g, d)).join("")}</ul>${todas ? "" : `<div class="sg-otros">${segBoton(`Ver los otros ${g.devices.length - van.length}`, { "data-hacer": "seg-mas", "data-lista": g.id })}</div>`}`;
}
/* Título, porqué y pasos. Con respuesta, lo primero es la respuesta; si ya está cerrado, solo ella. */
function segCuenta(g, donde, { h = "h3", todos = true } = {}) {
  const d = g.devices[0], varios = segVarios(g), una = !varios && segEstado.respuestas.get(segClave(g, d)), web = d && segWeb(d.page_url);
  if (una && una.r.fixed) return segContesta(una.r);
  if (varios && g.resuelto) return `<${h}>${esc(g.port != null ? `El puerto ${g.port} ya está cerrado en los ${g.devices.length}` : "Ya está")}</${h}>${segTecnico(g.technical)}`;
  const cab = `<div><${h}>${esc(g.title)}</${h}>${segTecnico(g.technical)}</div>`;
  return `${varios && todos ? `<div class="sg-cab">${cab}${segParaTodos(g)}</div>` : cab}${una ? segContesta(una.r) : ""}${segQueHacer(g, una, web && !varios ? donde : "")}` +
    (varios ? "" : segSaludo(segClave(g, d), d && d.banner));
}
function segHeroe(g) {
  const d = g.devices[0], resp = segEstado.respuestas.get(segClave(g, d)), hecho = resp && resp.r.fixed;
  return `<section class="sg-heroe${g.internet === true ? " sg-a-la-calle" : ""}" aria-label="Lo más grave" data-sitio="g:${esc(g.id)}"><div class="sg-fachada">${segDibujo(g, 208, `h:${g.id}`)}</div>
    <div class="sg-heroe-t">${hecho ? "" : `<div class="sg-c-n">${segNivel(g.severity)}${g.internet === true ? segCalleTag : ""}</div><h2>${esc(g.title)}</h2>${segTecnico(g.technical)}`}
    <div class="sg-heroe-d"><div>${resp ? segContesta(resp.r) : ""}${hecho ? "" : segQueHacer(g, resp, d && segWeb(d.page_url) ? "al lado" : "") + segSaludo(segClave(g, d), d && d.banner)}</div><div class="sg-h-a">${segBotones(g, d, { clase: "", azul: true })}</div></div></div></section>`;
}
/* Lo que contesta el router ya dice qué hacer y a qué hora se le preguntó: no se repite. */
/* Si sigue abierto, los pasos ya se probaron: la respuesta trae el que falta. */
const segQueHacer = (g, resp, donde) => segLejos(g) + (resp && (g.mode === "router" || (resp.r.fixed === false && resp.r.note)) ? "" : segConsejo(g, donde) + segPreguntado(g));
/* Desde aquí no se llega a un equipo de otra red: se dice antes de los pasos, o parecerá que no abre porque está protegido. */
function segLejos(g) {
  const n = g.devices.filter((d) => d.other_network).length, de = g.devices.length;
  if (!n) return "";
  const quien = de === 1 ? "Es de otra red" : n === de ? "Están en otra red" : `${n} de los ${de} ${n === 1 ? "está" : "están"} en otra red`;
  return `<p class="sg-lejos">${icon("unknown", "ico-sm")}<span>${segunQuienMira(`${quien}: conecta esta PC a esa red para poder hacerlo y comprobarlo.`)}</span></p>`;
}
/* Con `failed_at`, el propio texto ya dice las dos horas. */
const segPreguntado = (g) => (g.mode === "router" && g.seen_at && !g.failed_at ? `<p class="sg-hora">Se le preguntó al router ${esc(segHora(g.seen_at))}.</p>` : "");
function segHallazgo(g, alto) {
  const varios = segVarios(g), faltan = g.keys[0] === "sin_revisar" && g.to_review;
  return `<li class="sg-h sg-h-${g.severity}" data-sitio="g:${esc(g.id)}">${segDibujo(g, alto, `g:${g.id}`)}<div class="sg-h-t">${g.internet === true ? `<div class="sg-c-n">${segCalleTag}</div>` : ""}${segCuenta(g, "al lado")}` +
    `${segIguales(g)}${faltan ? segFaltan(faltan) : ""}</div>${varios ? "" : `<div class="sg-h-a">${segBotones(g, g.devices[0])}</div>`}</li>`;
}
/* Qué parecen los que faltan por revisar: un vistazo dice más que el número. */
function segFaltan(lista) {
  const van = lista.slice(0, 20), resto = lista.length - van.length;
  return `<ul class="sg-fichas" aria-hidden="true">${van.map((x) => `<li${segIcono(x.type) === "unknown" ? ' class="q"' : ""}>${icon(segIcono(x.type), "ico-sm")}</li>`).join("")}${resto ? `<li class="mas">+${resto}</li>` : ""}</ul>`;
}
function segGrupo(gravedad, grupos, alto, titulo = SEG_NIVEL[gravedad][0]) {
  const suyos = grupos.filter((g) => g.severity === gravedad), n = suyos.reduce((t, g) => t + (g.resuelto ? 0 : g.count), 0);
  if (!suyos.length) return "";
  return segPanel(titulo, `<ul class="sg-lista">${suyos.map((g) => segHallazgo(g, alto)).join("")}</ul>`, {
    clase: `sg-g sg-g-${gravedad}`, n: n ? plural(n, ...(gravedad === "info" ? ["cosa", "cosas"] : ["riesgo", "riesgos"])) : "", ico: `<span class="n-${SEG_NIVEL[gravedad][2]}">${icon(gravedad === "info" ? "info" : "alert")}</span>` });
}
const segFilaMiro = (ok, titulo, texto, boton = "") => `<li><span class="n-${ok ? "ok" : "none"}">${icon(ok ? "check" : "unknown")}</span><span><b>${esc(titulo)}</b><span>${esc(texto)}</span>${boton}</span></li>`;
const segPreguntar = (clase = "btn-sm") => { const va = segEstado.ocupado.has("router"); return segBoton(va ? "Preguntando al router…" : "Comprobar", { "data-hacer": "seg-router" }, { clase, ico: va ? "scan" : "", ocupado: va }); };
const segEnMarcha = () => !!(segEstado.puertos && segEstado.puertos.review && segEstado.puertos.review.running);
const segRevisarBoton = (texto, clase, id) => segBoton(texto, { "data-hacer": "seg-revisar", "data-equipo": id == null ? "" : id }, { clase, ico: "search", ocupado: segEnMarcha() || segEstado.ocupado.has("revisar") });
function segMiro(r, azul) {
  return segPanel("Qué se miró", `<ul class="sg-miro">${r.looked.map((x) => segFilaMiro(x.ok, x.title, segunQuienMira(x.text),
    x.key === "router" ? segPreguntar() : x.key === "ports" && !r.ports.reviewed && r.ports.online ? segRevisarBoton("Revisar puertos", azul ? "btn-sm btn-primary" : "btn-sm") : "")).join("")}</ul>`);
}
function segAceptados(r) {
  if (!r.accepted.length) return "";
  return segPanel("Dado por bueno", `<ul class="sg-acs">${r.accepted.map((h) => {
    const n = h.port != null ? h.port : h.rule ? h.rule.external_port : null;
    return `<li class="sg-ac" data-sitio="a:${esc(h.key)}">${n != null ? segPuerta(h.severity, 44, null, { calle: h.internet === true }) : `<span class="sg-ico">${icon("check")}</span>`}<span class="sg-nom"><b>${esc(h.title)}</b>${h.technical ? `<span>${esc(h.technical)}</span>` : ""}` +
      `<span>${SEG_NIVEL[h.severity][0]}. ${h.mode === "proteger" ? "Ya lo hiciste" : "Dado por bueno"} ${esc(segHora(h.accepted_at))}</span></span>${segBoton("Recuperar", { "data-hacer": "seg-recuperar", "data-clave": h.key }, { ico: "undo", ocupado: segEstado.ocupado.has(h.key) })}</li>`;
  }).join("")}</ul><p class="panel-foot">Siguen como estaban. Aquí se guardan por si cambias de idea.</p>`, { n: String(r.accepted.length) });
}
function segSinMirar(r) {
  const filas = r.ports.unknown.map((x) => segFilaMiro(false, `Puertos de ${x.name}`, segMotivo(x), x.can_review ? segRevisarBoton(x.code === "sin_revisar" ? "Revisar puertos" : "Revisar puertos otra vez", "btn-sm", x.device_id) : ""));
  if (!r.wifi.looked) filas.push(segFilaMiro(false, "Tu Wi‑Fi", segunQuienMira(r.wifi.text)));
  if (state.devices.some((d) => !d.online)) filas.push(segFilaMiro(false, "Puertos de los equipos sin conexión", "Solo se pueden revisar cuando están en línea."));
  return filas.length ? segPanel("Lo que quedó sin mirar", `<ul class="sg-miro">${filas.join("")}</ul>`) : "";
}
/* Lo primero que falta por mirar, para no decir «todo bien» de lo que no se sabe. */
function segFalta(r) {
  const p = r.ports, igd = r.router;
  if (p.online && !p.reviewed) return { clave: "puertos", titulo: "Falta revisar los puertos", texto: "La revisión mira los puertos más conocidos de cada equipo en línea y dice cuáles son un riesgo.", corto: "faltan los puertos" };
  if (!igd) return { clave: "router", titulo: "Falta preguntar al router", texto: "Solo se le consulta al pulsar «Comprobar». Hasta entonces no se sabe si deja entrar desde internet.", corto: "falta preguntar al router" };
  if (!igd.available || igd.failed_at || !igd.complete) return { clave: "router", titulo: igd.available && !igd.failed_at ? "El router contestó a medias" : "El router no contestó", texto: igd.text, corto: "el router no contestó" };
  return null;
}
function segLimpia(r) {
  const falta = segFalta(r), id = r.identified, p = r.ports, igd = r.router, puertosBien = r.accepted.filter((h) => h.port != null || h.rule).length, avisosWifi = r.wifi.warnings || 0;
  const puerta = (e, nombre, dicho) => `<li>${segPuerta(e, 104)}<b>${icon({ cerrada: "check", entornada: "info" }[e] || "unknown", "ico-sm")}${esc(nombre)}</b><span>${esc(dicho)}</span></li>`;
  const sinId = id.total - id.known, nadie = p.online && !p.reviewed, reglasBien = r.accepted.filter((h) => h.rule).length;
  const dentro = [
    puerta(id.total && !sinId ? "cerrada" : "nose", "Equipos", !id.total ? "Ninguno visto todavía" : sinId ? `${enteros(sinId)} de ${enteros(id.total)} sin identificar` : "Todos identificados"),
    puerta(!p.reviewed ? "nose" : puertosBien ? "entornada" : "cerrada", "Puertos", !p.reviewed ? "Sin revisar" : puertosBien ? `${puertosBien} con riesgo, ${puertosBien === 1 ? "dado por bueno" : "dados por buenos"}` : "Ninguno con riesgo"),
    puerta(!r.wifi.looked ? "nose" : avisosWifi ? "entornada" : "cerrada", "Tu Wi‑Fi", !r.wifi.looked ? "Sin mirar" : avisosWifi ? `${plural(avisosWifi, "aviso dado por bueno", "avisos dados por buenos")}` : "Sin avisos")];
  const fuera = [
    puerta(falta && falta.clave === "router" || !igd ? "nose" : reglasBien ? "entornada" : "cerrada", "Router", !igd ? "Sin preguntar" : falta && falta.clave === "router" ? (igd.available && !igd.failed_at ? "Contestó a medias" : "No contestó") : reglasBien ? `${plural(reglasBien, "entrada dada por buena", "entradas dadas por buenas")}` : "No anuncia entradas"),
    p.reviewed && p.unknown.length ? puerta("nose", plural(p.unknown.length, "equipo", "equipos"), "De sus puertos no se sabe") : ""];
  const abajo = [segAceptados(r), segSinMirar(r)].filter(Boolean);
  return `<section class="inet sg-limpia" aria-label="Seguridad"><div class="inet-calle" aria-hidden="true"><i></i></div><div class="inet-txt"><div class="inet-que"><h2>${nadie ? "Todavía no se sabe si hay algo que arreglar" : falta || p.unknown.length || sinId ? "Nada que arreglar en lo que se pudo mirar" : "Nada que arreglar"}</h2><p>${esc(p.text || "Ahora no hay ningún equipo en línea.")}</p></div>
    <div class="inet-hacer"><h3>${esc(falta ? falta.titulo : "Hacia internet, sin entradas")}</h3><p>${esc(falta ? falta.texto : igd.text || `Lo que el router deja pasar está dado por bueno. Se le preguntó ${segHora(igd.read_at)}.`)}</p><div class="btn-row">${falta && falta.clave === "puertos" ? segRevisarBoton("Revisar puertos", "btn-primary") : segPreguntar(falta ? "btn-primary" : "")}</div></div></div>
    <div class="sg-corredor"><ul class="dentro" aria-label="Lo que se miró">${dentro.join("")}</ul><ul class="fuera" aria-label="Lo que llega de fuera y lo que no se sabe">${fuera.join("")}</ul></div></section>
    ${abajo.length > 1 ? `<div class="fila f11 sg-arriba">${abajo.join("")}</div>` : abajo.join("")}`;
}
function segLista(r, grupos) {
  const g = [...grupos], heroe = g[0].severity === "alta" && !segVarios(g[0]) ? g.shift() : null;
  const nota = g.length || heroe ? `<p class="sg-nota">${icon("info", "ico-sm")}<span>«Ya lo hice» y «Está bien así» no borran nada: el riesgo pasa a «Dado por bueno» y se puede recuperar.</span></p>` : "";
  const baja = segGrupo("baja", g, 52), info = segGrupo("info", g, 52), miro = segMiro(r, !heroe), buenos = segAceptados(r);
  const izquierda = [baja, baja ? "" : info, baja || info ? "" : buenos, nota], derecha = [baja ? info : "", miro, baja || info ? buenos : ""];
  return `<div class="stack">${heroe ? segHeroe(heroe) : ""}${segGrupo("alta", g, 76, heroe ? "También de riesgo alto" : undefined)}${segGrupo("media", g, 76)}<div class="fila f21 sg-arriba"><div class="stack">${izquierda.join("")}</div><div class="stack">${derecha.join("")}</div></div></div>`;
}
/* Una revisión en marcha se ve también desde aquí, en una línea. */
function segLineaMarcha() {
  if (!segEnMarcha()) return "";
  const v = segEstado.puertos.review;
  return `<p class="sg-nota sg-ojo">${icon("clock", "ico-sm")}<span>${esc(segTituloMarcha(v))}</span><button type="button" class="inline-link" data-hacer="seg-ver-revision">Ver la revisión</button></p>`;
}
function segPintarArreglar() {
  const r = segEstado.red;
  if (!r) { segPintar("#seg-arreglar", segEstado.redFallo ? segSinLeer("Seguridad", segEstado.redFallo) : segCargando("Mirando qué hay que arreglar…")); return; }
  const grupos = segConRespuestas(r.groups);
  segPintar("#seg-arreglar", `<div class="stack">${segAviso(segEstado.redFallo)}${segLineaMarcha()}${grupos.length ? segLista(r, grupos) : segLimpia(r)}</div>`);
}

/* ================================ Puertos de toda la red ================================ */
function segTituloMarcha(v) {
  if (v.cancelled) return "Parando la revisión…";
  const uno = v.total === 1 && v.devices[0];
  return uno ? `Revisando puertos de ${uno.name}` : `Revisando puertos: ${v.done} de ${v.total} equipos`;
}
function segEquipoMarcha(e) {
  const hecho = e.status === "hecho", mal = e.status === "fallo", v = hecho ? 100 : e.total ? Math.round(e.checked / e.total * 100) : 0;
  const pie = hecho ? (e.worst ? SEG_NIVEL[e.worst][0] : e.answered === false ? "No contestó" : "Sin riesgo") : e.status === "mirando" ? (e.total ? `${enteros(e.checked)} de ${enteros(e.total)}` : "Mirando…") : mal ? "No se pudo" : e.status === "sin_mirar" ? "Sin mirar" : "En espera";
  const [sello, tono] = hecho ? (e.worst ? ["alert", { alta: "grave", media: "n-warn" }[e.worst] || "n-none"] : e.answered === false ? ["unknown", "n-none"] : ["check", "n-ok"]) : mal ? ["x", "n-bad"] : [];
  return `<li class="${hecho ? "hecho" : e.status === "mirando" ? "mirando" : "espera"}"><span class="caja">${icon(segIcono(e.type))}${sello ? `<i class="${tono}" data-sello="${esc(e.device_id)}">${icon(sello)}</i>` : ""}</span>` +
    `<span class="sg-prog"><i data-v="${v}" data-barra="e${esc(e.device_id)}"></i></span><b>${esc(e.name)}</b><span>${pie}</span></li>`;
}
function segRevision(v) {
  const n = (s) => v.devices.filter((e) => e.status === s).length, mirando = v.devices.filter((e) => e.status === "mirando"), espera = n("espera");
  const uno = v.total === 1 && v.devices[0];
  return `<section class="sg-marcha" aria-label="Revisión en marcha"><div class="sg-marcha-t"><div><h2>${v.cancelled || uno ? esc(segTituloMarcha(v)) : `Revisando puertos: <span data-cifra="revisados">${v.done}</span> de ${v.total} equipos`}</h2>
    <p>${uno ? `${enteros(uno.checked)} de ${uno.total ? enteros(uno.total) : "sus"} puertos mirados.` : `${mirando.length} a la vez y ${espera} en espera.`} Si paras, lo ya revisado se queda.</p></div>${segBoton("Parar", { "data-hacer": "seg-parar" }, { clase: "", ico: "x", ocupado: v.cancelled })}</div>
    <ol class="sg-tira">${v.devices.map(segEquipoMarcha).join("")}</ol>${mirando.length ? `<p class="sg-ahora"><b>Ahora:</b> ${esc(mirando.map((e) => e.name).join(", "))}.</p>` : ""}</section>`;
}
/* Sin revisión en marcha: de cuándo es lo que se ve, qué falló y el botón de empezar. */
function segArranque(p) {
  const s = p.summary, v = p.review, azul = !s.reviewed && s.online, fallos = v.failed || [];
  const titulo = !s.online ? "Ahora no hay ningún equipo en línea" : !s.reviewed ? "Todavía no se han revisado los puertos" : `Puertos revisados en ${s.reviewed === s.online ? (s.online === 1 ? "el único equipo" : `los ${s.online} equipos`) : `${s.reviewed} de los ${s.online} equipos`} en línea`;
  const cuandoFue = s.reviewed_at && (s.since && horaDe(s.since).split(" a las ")[0] !== horaDe(s.reviewed_at).split(" a las ")[0] ? `El último, ${segHora(s.reviewed_at)}; el primero, ${segHora(s.since)}.` : `${segMayus(segHora(s.reviewed_at))}.`);
  return `<section class="sg-marcha" aria-label="Revisión de puertos"><div class="sg-marcha-t"><div><h2>${esc(titulo)}</h2><p>${esc(s.online ? cuandoFue || `La revisión mira los ${p.known_ports} puertos más conocidos de cada equipo en línea y dice cuáles son un riesgo.` : "Los puertos solo se pueden revisar en los equipos que están en línea.")}</p></div>
    ${s.online ? segRevisarBoton(s.reviewed ? "Revisar puertos otra vez" : "Revisar puertos", azul ? "btn-primary" : "") : ""}</div>
    ${v.interrupted ? `<div class="sg-fallos">${segDice("alert", "warn", "La última revisión se paró antes de acabar", segunQuienMira(v.interrupted), segDetalles("revision", esc(v.interrupted_detail || "")))}</div>` : ""}
    ${fallos.length ? `<div class="sg-fallos">${segDice("alert", "warn", fallos.length === 1 ? `No se pudieron revisar los puertos de ${fallos[0].name}` : `No se pudieron revisar los puertos de ${fallos.length} equipos`, fallos.length === 1 ? fallos[0].reason : "",
      fallos.length === 1 ? segDetalles("fallo", esc(fallos[0].detail || "")) : `<ul>${fallos.slice(0, 6).map((f) => `<li><b>${esc(f.name)}</b>: ${esc(f.reason)}</li>`).join("")}${fallos.length > 6 ? `<li>Y ${fallos.length - 6} más.</li>` : ""}</ul>`)}</div>` : ""}</section>`;
}
function segDelRouter(igd) {
  if (!igd || !igd.text) return igd && igd.read_at ? `<div class="sg-dato"><span class="n-info">${icon("info")}</span><p>Se le preguntó al router ${esc(segHora(igd.read_at))}. ${segPreguntar()}</p></div>` : "";
  const corte = igd.text.indexOf(" ("), [fuerte, resto] = !igd.asked ? ["Falta preguntar al router.", ` ${igd.text}`] : corte > 0 ? [igd.text.slice(0, corte), igd.text.slice(corte)] : ["", igd.text];
  return `<div class="sg-dato"><span class="n-${igd.asked && igd.available && !igd.failed_at ? "info" : "none"}">${icon(igd.asked && igd.available && !igd.failed_at ? "info" : "unknown")}</span><p><b>${esc(fuerte)}</b>${esc(resto)}</p>${segPreguntar()}</div>`;
}
function segQueCerrar(p) {
  const grupos = segConRespuestas(p.groups).filter((g) => g.port != null || g.rule), primera = grupos.findIndex((g) => !g.resuelto);
  const filas = grupos.map((g, i) => {
    const varios = segVarios(g), alto = g.severity === "alta" ? 112 : g.severity === "media" ? 72 : 52, una = !varios && segEstado.respuestas.get(segClave(g, g.devices[0])), hecho = una && una.r.fixed;
    return `<li class="sg-c sg-c-${hecho ? "hecho" : g.severity}" data-sitio="g:${esc(g.id)}">${segDibujo(g, alto, `c:${g.id}`)}<div class="sg-h-t">${hecho ? "" : `<div class="sg-c-n">${segNivel(g.severity)}${g.internet === true ? segCalleTag : ""}</div>`}` +
      `${segCuenta(g, "al lado")}${segIguales(g, "dos sg-cond")}</div>${varios ? "" : `<div class="sg-c-b">${segBotones(g, g.devices[0], { azul: i === primera && g.severity === "alta" })}</div>`}</li>`;
  });
  const nada = !p.summary.reviewed && !p.devices.some((d) => d.ports.length);
  return segPanel("Qué cerrar o proteger", (filas.length ? `<ul class="sg-lista">${filas.join("")}</ul>` : nada
    ? `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>Todavía no se sabe</b><p>Sale aquí en cuanto se revisen los puertos.</p></div></div>`
    : `<div class="vacio">${icon("check", "ico-lg")}<div><b>Nada que cerrar ni proteger</b><p>Lo que hay abierto no es un riesgo${p.devices.some((d) => d.ports.some((x) => x.accepted)) ? ", o lo diste por bueno" : ""}.</p></div></div>`) + segDelRouter(p.router), { extra: grupos.length > 1 ? '<span class="panel-note">Lo peor, primero</span>' : "" });
}
const segEstadoPuerto = (x) => (x.severity ? (x.accepted ? "entornada" : x.severity) : "libre");
const segChapa = (estado, n, texto, calle) => `<li class="sg-v">${segPuerta(estado, 36, null, { calle })}<span><b class="mono">${esc(n)}</b><span>${esc(texto)}</span></span></li>`;
const segChapaSola = (estado, titulo, texto) => `<li class="sg-v">${segPuerta(estado, 36)}<span><b>${esc(titulo)}</b><span>${esc(texto)}</span></span></li>`;
function segPuertas(d) {
  const cerrados = segCerrados(d);
  if (!d.ports.length && !d.reviewed_at) return segChapaSola("vacia", "Puertos sin revisar", "Todavía no se han mirado");
  if (d.answered === false && !d.ports.length) return segChapaSola("nose", "No se sabe", "No contestó a nada");
  if (!d.ports.length && !cerrados.length) return d.complete === false ? segChapaSola("nose", "No se sabe todo", `Dejó de contestar tras ${enteros(d.checked)} puertos`) : segChapaSola("cerrada", "Nada abierto", `De ${enteros(d.checked)} puertos que se miraron`);
  const van = d.ports.slice(0, SEG_TOPE), resto = d.ports.length - van.length;
  return van.map((x) => segChapa(segEstadoPuerto(x), x.port, x.severity ? (x.accepted ? "Dado por bueno" : SEG_NIVEL[x.severity][0]) : x.service || "Servicio desconocido", x.internet === true)).join("") +
    (resto ? `<li class="sg-v"><span><b>Y ${resto} más</b><span>Todos, en su ficha</span></span></li>` : "") + cerrados.map((c) => segChapa("cerrada", c.port, "Cerrado")).join("");
}
function segEstadoEquipo(d, v) {
  const e = v.running && v.devices.find((x) => x.device_id === d.device_id), datos = d.reviewed_at ? `Datos ${esAntesDeHoy(d.reviewed_at) ? "del" : "de"} ${segDia(d.reviewed_at)}` : "";
  if (e && e.status === "mirando") return `<b>Puertos: ${enteros(e.checked)} de ${e.total ? enteros(e.total) : "…"}</b><span class="sg-prog"><i data-v="${e.total ? Math.round(e.checked / e.total * 100) : 0}" data-barra="q${esc(d.device_id)}"></i></span><span>${esc(datos)}</span>`;
  if (e && e.status === "espera") return `<b>En espera</b><span>${esc(datos)}</span>`;
  if (!d.reviewed_at) return d.can_review ? segRevisarBoton("Revisar puertos", "btn-sm", d.device_id) : `<span>${esc(segNoSePuede(d))}</span>`;
  return `<b>Puertos revisados</b><span>${esc(segMayus(segHora(d.reviewed_at)))}</span>${d.online ? "" : `<span>${esc(d.why_not_code === "sin_conexion" ? "Ahora sin conexión" : segNoSePuede(d))}</span>`}`;
}
/* «Sin conexión» solo de quien se sabe: de uno de otra red, o que no se pudo mirar, no se sabe. */
const segNoSePuede = (d) => (d.why_not_code === "sin_conexion" || !d.why_not ? "Sin conexión" : segMotivo({ code: d.why_not_code, reason: d.why_not }));
const esAntesDeHoy = (iso) => { const d = toDate(iso); return !!d && !esHoy(d) && !esAyer(d); };
const segDia = (iso) => { const d = toDate(iso); return !d ? "" : esHoy(d) ? `hoy a las ${hhmm(iso)}` : esAyer(d) ? "ayer" : diaCorto(iso); };
function segEquipos(p) {
  const s = p.summary, v = p.review;
  if (!p.devices.length) return "";
  return segPanel("Los puertos de cada equipo", `<ul class="sg-equipos">${p.devices.map((d) => `<li><span class="sg-eq">${segEquipoIco(d.type)}<button type="button" class="name-btn sg-nom" data-dev="${esc(d.device_id)}" title="Abrir la ficha de ${esc(d.name)}"><b>${esc(d.name)}</b><span class="mono">${esc(d.ip || "")}</span></button></span>
    <ul class="sg-puertas">${segPuertas(d)}</ul><span class="sg-est">${segEstadoEquipo(d, v)}</span></li>`).join("")}</ul>`, { n: s.online ? `${s.reviewed || "ninguno"} de los ${s.online} en línea` : "" });
}
function segAutomatica(p) {
  const falta = !p.known_devices || !p.network_reviewed, va = segEstado.ocupado.has("auto");
  const paso = (n, hecho, texto, boton) => `<li><span class="n-${hecho ? "ok" : "none"}">${hecho ? icon("check", "ico-sm") : n}</span><span>${texto}${hecho ? '<span class="sr-only">: hecho</span>' : ""}</span>${hecho ? "" : boton}</li>`;
  return segPanel("Revisión automática de puertos", `<div class="sg-auto"><label class="switch-row"><input type="checkbox" role="switch" data-hacer="seg-auto"${p.automatic ? " checked" : ""}${va ? ' aria-disabled="true"' : ""}><span class="switch"></span><span><b>Revisar puertos cada semana</b><span>${p.automatic ? "Encendida" : "Apagada"}</span></span></label>
    <p>Solo cubre los equipos que ya conoces: los que tienen nombre o dueño, los que marcaste al revisarlos y los vigilados.${p.automatic_note ? ` ${esc(p.automatic_note)}` : ""}</p>${falta ? `<div class="sg-falta"><b>Ahora no cubriría ninguno. Te falta:</b><ol>${
    paso(1, p.known_devices > 0, "Dar nombre a los tuyos", segBoton("Ir a Dispositivos", { "data-go": "view:dispositivos" }))}${
    paso(2, p.network_reviewed, "Revisar los puertos a mano una vez", segRevisarBoton("Revisar puertos", "btn-sm"))}</ol></div>` : ""}</div>`);
}
function segSaltados(p) {
  const n = p.not_reviewable;
  if (!n.length) return "";
  return segPanel("Puertos que ahora no se revisan", `<ul class="sg-miro">${n.map((x) => `<li><span class="n-none">${icon(segIcono(x.type))}</span><span><b>${esc(x.name)}</b><span>${esc([segMotivo(x), segunQuienMira(x.action)].filter(Boolean).join(" "))}</span></span></li>`).join("")}</ul>`, { n: String(n.length) });
}
function segPintarPuertos() {
  const p = segEstado.puertos, cajas = ["#seg-cerrar", "#seg-equipos", "#seg-auto", "#seg-saltados"];
  $("#seg-abajo").classList.toggle("sg-una", !(p && p.not_reviewable.length));
  if (!p) {
    segPintar("#seg-marcha", segEstado.puertosFallo ? segSinLeer("Puertos", segEstado.puertosFallo) : segCargando("Leyendo los puertos de tu red…"));
    cajas.forEach((c) => segPintar(c, ""));
    return;
  }
  segPintar("#seg-marcha", segAviso(segEstado.puertosFallo) + (p.review.running ? segRevision(p.review) : segArranque(p)));
  [segQueCerrar(p), segEquipos(p), segAutomatica(p), segSaltados(p)].forEach((html, i) => segPintar(cajas[i], html));
}

/* ================================ lo que se pulsa ================================ */
const segPost = (ruta, cuerpo, metodo = "POST") => api(ruta, { method: metodo, ...(cuerpo ? { body: JSON.stringify(cuerpo) } : {}) });
/* Dónde está un hallazgo: su grupo, su equipo y su puesto, para dejar la respuesta en el mismo sitio. */
function segBuscar(clave) {
  for (const lista of [(segEstado.red || {}).groups, (segEstado.puertos || {}).groups]) {
    const grupo = (lista || []).find((g) => g.keys.includes(clave));
    if (grupo) return { grupo, puesto: lista.filter((g) => g.severity === grupo.severity).indexOf(grupo), fila: Math.max(0, grupo.keys.indexOf(clave)), equipo: grupo.devices.find((d) => d.key === clave) || null };
  }
  const viejo = segEstado.respuestas.get(clave);
  return viejo ? { grupo: viejo.grupo, puesto: viejo.puesto, fila: viejo.fila, equipo: viejo.equipo } : null;
}
/** Pregunta por uno y guarda lo que contestó. Devuelve la respuesta, o null si la petición falló. */
async function segPreguntarPor(clave) {
  const h = segBuscar(clave);
  if (!h) return null;
  try {
    let r;
    if (h.grupo.mode === "router") {
      const todo = await segPost("/api/security/check", { key: clave });
      segEstado.red = todo;
      r = todo.rule_check;
    } else r = await segPost(`/api/devices/${h.equipo.device_id}/ports/${h.grupo.port}/check`);
    segEstado.respuestas.set(clave, { ...h, r });
    return r;
  } catch (e) { toast(e.message, "bad"); return null; }
}
acciones["seg-comprobar"] = async (b) => {
  const clave = b.dataset.clave;
  segEstado.ocupado.add(clave);
  segPintarTodo();
  const r = await segPreguntarPor(clave);
  segEstado.ocupado.delete(clave);
  await segCargar();
  if (r) decir([r.title, r.text].filter(Boolean).join(". "));
};
const SEG_A_LA_VEZ = 4;
acciones["seg-comprobar-todos"] = async (b) => {
  const g = [(segEstado.red || {}).groups, (segEstado.puertos || {}).groups].flatMap((l) => l || []).find((x) => x.id === b.dataset.grupo);
  if (!g) return;
  const cola = [...g.keys], cuenta = { si: 0, no: 0, nose: 0 };
  cola.forEach((k) => segEstado.ocupado.add(k));
  segPintarTodo();
  await Promise.all(Array.from({ length: SEG_A_LA_VEZ }, async () => {
    for (let k = cola.shift(); k; k = cola.shift()) {
      const r = await segPreguntarPor(k);
      cuenta[r && r.fixed ? "si" : r && r.fixed === false ? "no" : "nose"] += 1;
      segEstado.ocupado.delete(k);
      segPintarTodo();
    }
  }));
  await segCargar();
  toast([cuenta.si ? `${cuenta.si} ya ${cuenta.si === 1 ? "cerrado" : "cerrados"}` : "", cuenta.no ? `${cuenta.no} ${cuenta.no === 1 ? "sigue abierto" : "siguen abiertos"}` : "", cuenta.nose ? `de ${cuenta.nose} no se sabe` : ""].filter(Boolean).join(", "), cuenta.no || cuenta.nose ? "warn" : "good");
};
async function segAceptar(claves, proteger) {
  claves.forEach((k) => segEstado.ocupado.add(k));
  segPintarTodo();
  let hechos = 0, olvidadas = 0, mal = "";
  for (const k of claves) {
    try {
      const r = await segPost("/api/security/accept", { key: k });
      hechos += 1; olvidadas += r && r.forgotten ? 1 : 0; segEstado.respuestas.delete(k); segEstado.ficha.delete(k);
    }
    catch (e) { mal = e.message; break; }
  }
  claves.forEach((k) => segEstado.ocupado.delete(k));
  await segTras();
  if (mal) toast(`${hechos ? `Guardado en ${hechos} de ${claves.length}` : "No se pudo guardar"}: ${mal}`, "bad");
  // La regla que el dueño miró y ya no está se olvida: no queda en «Dado por bueno» ni se puede recuperar.
  else if (olvidadas === claves.length) toast("Quitado de la lista. Si el router vuelve a contarlo, saldrá otra vez", "good");
  else toast(`${proteger ? "Apuntado" : "Dado por bueno"}${claves.length > 1 ? ` en ${claves.length} equipos` : ""}. Se puede recuperar en Análisis, Seguridad`, "good");
}
/* Lo aceptado o recuperado cambia aquí y en la ficha que esté abierta. */
function segTras() {
  return Promise.all([state.view === "analisis" ? segCargar() : null, state.drawerId != null ? cargarPuertos(state.drawerId) : null]);
}
acciones["seg-aceptar"] = (b) => { const h = segBuscar(b.dataset.clave); return segAceptar([b.dataset.clave], b.dataset.modo === "proteger" || !!(h && h.grupo.mode === "proteger")); };
acciones["seg-aceptar-todos"] = (b) => {
  const g = [(segEstado.red || {}).groups, (segEstado.puertos || {}).groups].flatMap((l) => l || []).find((x) => x.id === b.dataset.grupo);
  return g ? segAceptar(g.keys, g.mode === "proteger") : null;
};
acciones["seg-recuperar"] = async (b) => {
  const clave = b.dataset.clave;
  segEstado.ocupado.add(clave);
  segPintarTodo();
  let mal = "";
  try { await segPost("/api/security/reopen", { key: clave }); } catch (e) { mal = e.message; }
  segEstado.ocupado.delete(clave);
  await segTras();
  toast(mal ? `No se pudo recuperar: ${mal}` : "Vuelve a contar como riesgo", mal ? "bad" : "good");
};
acciones["seg-router"] = async () => {
  segEstado.ocupado.add("router");
  segPintarTodo();
  try {
    segEstado.red = await segPost("/api/security/check");
    decir((segEstado.red.router && segEstado.red.router.text) || "El router contestó.");
  } catch (e) { toast(`No se pudo preguntar al router: ${e.message}`, "bad"); }
  segEstado.ocupado.delete("router");
  await segCargar();
};
acciones["seg-revisar"] = async (b) => {
  const id = b.dataset.equipo ? Number(b.dataset.equipo) : null;
  segEstado.ocupado.add("revisar");
  segEstado.respuestas.clear();
  segPintarTodo();
  try {
    const v = await segPost("/api/ports/review", { device_id: id, level: "rapida" });
    if (segEstado.puertos) segEstado.puertos = { ...segEstado.puertos, review: v };
    decir(id == null ? "Revisión de puertos empezada." : "Revisando los puertos de ese equipo.");
  } catch (e) { toast(e.message, "bad"); }
  segEstado.ocupado.delete("revisar");
  await segCargar();
};
acciones["seg-parar"] = async () => {
  try {
    const v = await segPost("/api/ports/review", null, "DELETE");
    if (v && segEstado.puertos) segEstado.puertos = { ...segEstado.puertos, review: v };
  } catch (e) { toast(`No se pudo parar: ${e.message}`, "bad"); }
  await segCargar();
};
acciones["seg-auto"] = async () => {
  const p = segEstado.puertos, va = !(p && p.automatic);
  segEstado.ocupado.add("auto");
  try {
    await segPost("/api/preferences", { changes: { port_review_auto: va } }, "PUT");
    if (p) segEstado.puertos = { ...segEstado.puertos, automatic: va };
    decir(va ? "Revisión automática encendida." : "Revisión automática apagada.");
  } catch (e) { toast(`No se pudo guardar: ${e.message}`, "bad"); }
  segEstado.ocupado.delete("auto");
  segPintarTodo();
};
acciones["seg-ver-revision"] = () => {
  // En el teléfono la ficha tapa la pantalla entera: sin cerrarla no se vería.
  if (state.drawerId != null) closeDrawer();
  segIr("puertos");
};

/* ================================ Los puertos de la ficha ================================ */
/* La lista de un equipo: cada puerto con su puerta al lado. Lo comprobado se queda en su sitio con la respuesta. */
function segPiso(p, x, azul) {
  const r = x.severity && !x.accepted ? x.severity : null, regla = x.mode === "router", va = state.portChecking.has(`${p.id}:${x.port}`), resp = segEstado.ficha.get(x.port), b = x.buttons || {};
  const nombre = x.service || "Servicio desconocido", web = segWeb(x.open_url), pagina = segWeb(p.page_url), alto = r === "alta" ? 96 : r ? 68 : 48;
  if (!r) {
    return `<li class="r-libre">${`<span class="sg-piso">${segPuerta(segEstadoPuerto(x), alto, x.port, { id: `p${x.port}` })}</span>`}<div class="sg-piso-t"><h4>${esc(nombre)}</h4><p class="sg-que">${x.accepted ? `Abierto. ${x.mode === "proteger" ? "Ya lo hiciste" : "Lo diste por bueno"}${x.accepted_at ? ` ${esc(segHora(x.accepted_at))}` : ""}.` : "Abierto, sin riesgo conocido."}</p>` +
      `${x.service || !x.action ? "" : `<p>${esc(x.action)}</p>`}${segSaludo(`p${x.port}`, x.banner)}${web ? segEnlace("Abrir su página", web, "inline-link") : ""}${x.accepted && x.security_key ? `<button type="button" class="inline-link" data-hacer="seg-recuperar" data-clave="${esc(x.security_key)}">Recuperar</button>` : ""}</div></li>`;
  }
  const botones = [
    x.mode === "cerrar" || !x.mode ? segEnlace("Abrir su página", pagina, `btn ${azul && !resp ? "btn-primary" : "btn-sm"}`) : "",
    !regla && p.can_review && b.check !== null ? segBoton(va ? "Comprobando…" : resp && resp.fixed == null ? "Probar otra vez" : b.check || "Ya lo cerré, compruébalo", { "data-port-check": x.port }, { ico: va ? "scan" : "", ocupado: va }) : "",
    !regla && b.accept ? segBoton(b.accept, { "data-hacer": "seg-aceptar", "data-clave": x.security_key, "data-modo": x.mode || "" }) : ""].join("");
  // Con respuesta, manda la respuesta: los pasos ya se leyeron y lo que falta por probar viene en ella.
  if (resp) return `<li class="sg-r-${r} sg-recien"><span class="sg-piso">${segPuerta(resp.fixed ? "cerrada" : resp.fixed === false ? r : "nose", 84, x.port, { calle: x.internet === true && !resp.fixed, id: `p${x.port}` })}</span><div class="sg-piso-t">${segContesta(resp)}${resp.fixed ? "" : `<div class="sg-bs">${botones}</div>`}</div></li>`;
  return `<li class="sg-r-${r}"><span class="sg-piso">${segPuerta(r, alto, x.port, { calle: x.internet === true, id: `p${x.port}` })}</span><div class="sg-piso-t"><div class="sg-c-n">${segNivel(r)}${x.internet === true ? segCalleTag : ""}</div>` +
    `<h4>${esc(regla ? nombre : x.title || nombre)}</h4>${segTecnico(regla ? `Puerto ${x.port}` : x.technical)}${regla ? '<p class="sg-que">Se arregla en el router: mira el aviso de arriba.</p>' : segConsejo(x, pagina ? "de abajo" : "")}` +
    `${segSaludo(`p${x.port}`, x.banner)}${botones ? `<div class="sg-bs">${botones}</div>` : ""}${web && x.mode !== "cerrar" ? segEnlace("Abrir su página", web, "inline-link") : ""}</div></li>`;
}
const segPisoCerrado = (n, nombre, html) => `<li class="r-cerrada"><span class="sg-piso">${segPuerta("cerrada", 48, n, { id: `p${n}` })}</span><div class="sg-piso-t"><h4>${esc(nombre || "Servicio desconocido")}</h4>${html}</div></li>`;
const segCerrados = (p) => (p.closed || []).filter((c) => c.closed_at).sort((a, b) => String(b.closed_at).localeCompare(String(a.closed_at))).slice(0, 3);
function segPisos(p, azul) {
  let primero = azul;
  const cerrados = segCerrados(p), recien = [...segEstado.ficha].filter(([k, r]) => typeof k === "number" && r.fixed && !p.ports.some((x) => x.port === k));
  const abiertos = p.ports.map((x) => { const suyo = primero && x.severity === "alta" && !x.accepted; if (suyo) primero = false; return segPiso(p, x, suyo); });
  const html = recien.map(([k, r]) => `<li class="sg-recien"><span class="sg-piso">${segPuerta("cerrada", 84, k, { id: `p${k}` })}</span><div class="sg-piso-t">${segContesta(r)}</div></li>`).join("") + abiertos.join("") +
    cerrados.filter((c) => !recien.some(([k]) => k === c.port)).map((c) => segPisoCerrado(c.port, c.service, `<p class="sg-que si"><span class="n-ok">${icon("check", "ico-sm")}</span>Ya cerrado: ${esc(cuando(c.closed_at))}</p>`)).join("");
  return html ? `<ul class="sg-pisos">${html}</ul>` : "";
}
/* «Se llega desde internet» manda sobre todo lo demás: va arriba y en rojo. */
function segALaCalle(p) {
  const reglas = p.ports.flatMap((x) => (x.rules || []).filter((r) => !r.accepted).map((r) => ({ ...r, puerto: x }))), igd = p.router || {};
  const quitadas = [...segEstado.ficha].filter(([k, r]) => typeof k === "string" && r.fixed && !reglas.some((x) => x.key === k)).map(([k, r]) => {
    const dentro = Number(k.split(":").pop()), sigue = p.ports.find((x) => x.port === dentro && x.severity && !x.accepted);
    return `<div class="sg-resp"><span class="sg-piso">${segPuerta(sigue ? sigue.severity : "cerrada", 84, dentro || null, { id: `r${k}` })}</span><div class="sg-piso-t">${segContesta(r)}${sigue && segWeb(p.page_url) ? segEnlace("Abrir su página", p.page_url) : ""}</div></div>`;
  }).join("");
  if (!reglas.length) return quitadas;
  const una = (r, primera) => {
    const va = segEstado.ocupado.has(r.key), resp = segEstado.ficha.get(r.key);
    return `<div class="sg-regla"><h4>${esc(r.title)}</h4>${resp && !resp.fixed ? `<div class="sg-cont"><p class="sg-pal">${icon(resp.fixed === false ? "x" : "unknown")}<b>${esc(resp.title)}</b></p>${resp.text ? `<p>${esc(resp.text)}</p>` : ""}${resp.note ? `<p>${esc(resp.note)}</p>` : ""}</div>` : ""}${r.text ? `<p>${esc(r.text)}</p>` : ""}${resp ? "" : `<p>${esc(r.action)}</p>`}` +
      `<div class="btn-row">${primera ? segEnlace("Abrir la página del router", igd.admin_url, "btn") : ""}${segBoton(va ? "Preguntando…" : (r.buttons || {}).check || "Ya lo borré, pregunta al router", { "data-hacer": "seg-regla", "data-clave": r.key }, { clase: "sg-calado", ico: va ? "scan" : "", ocupado: va })}${(r.buttons || {}).accept ? segBoton(r.buttons.accept, { "data-hacer": "seg-aceptar", "data-clave": r.key }, { clase: "sg-calado" }) : ""}</div></div>`;
  };
  // En rojo, solo lo que se sabe: si el router no volvió a contar ninguna, el aviso va en calma y dice que no se sabe.
  const quiza = reglas.every((r) => r.failed_at);
  return `${quitadas}<div class="${quiza ? "sg-quiza" : "sg-calle"}">${icon(quiza ? "unknown" : "globo")}<div>${reglas.map((r, i) => una(r, !i)).join("")}<p class="sg-hora">${quiza ? "" : igd.failed_at || igd.complete === false ? esc(igd.text || "") : igd.read_at ? `Se le preguntó al router ${esc(segHora(igd.read_at))}.` : ""}</p></div></div>`;
}
acciones["seg-regla"] = async (b) => {
  const clave = b.dataset.clave, id = state.drawerId;
  segEstado.ocupado.add(clave);
  renderDrawerPorts();
  try {
    const todo = await segPost("/api/security/check", { key: clave });
    segEstado.red = todo;
    if (state.drawerId === id) segEstado.ficha.set(clave, todo.rule_check);
    decir([todo.rule_check.title, todo.rule_check.text].filter(Boolean).join(". "));
  } catch (e) { toast(`No se pudo preguntar al router: ${e.message}`, "bad"); }
  segEstado.ocupado.delete(clave);
  if (state.drawerId === id) await cargarPuertos(id);
};
const SEG_POR_QUE_NO = { esta_pc: "home", sin_conexion: "power", no_se_sabe: "unknown", otra_red: "route", otro_router: "route", direccion_repetida: "alert", direccion_de_otro: "alert", sin_direccion: "unknown" };
const segVisto = (p) => (p.reviewed_at && p.ports.length ? `<p class="sg-antes">Lo que se vio ${esAntesDeHoy(p.reviewed_at) ? "el " : ""}${esc(segDia(p.reviewed_at))}</p>` : "");
/** El apartado «Puertos abiertos» de la ficha. p: GET /api/devices/{id}/ports, con lo que añade cargarPuertos(). */
function segFicha(p) {
  const v = p.review || {}, curso = puertosEnCurso(p), marcha = v.running, fallo = !marcha && (v.failed || []).find((f) => f.device_id === p.id);
  const vieja = curso || marcha || fallo || !p.can_review, riesgos = p.ports.filter((x) => x.severity && !x.accepted).length, hay = p.ports.length || segEstado.ficha.size;
  const calle = segALaCalle(p), va = curso || (v.devices || []).find((d) => d.device_id === p.id) || {}, tanto = va.total ? Math.round(va.checked / va.total * 100) : 0;
  let dicho, boton = p.reviewed_at ? "Revisar puertos otra vez" : "Revisar puertos", azul = false;
  if (curso) {
    dicho = `${segPared("vacia", `Revisión en marcha: ${va.checked} de ${va.total || "sus"} puertos`, { avance: tanto })}<h4 class="sg-h4">${v.cancelled ? "Parando…" : va.total ? `Revisando puertos: <span data-cifra="puertos">${enteros(va.checked)}</span> de ${enteros(va.total)}` : "Revisando puertos…"}</h4>` +
      (v.cancelled ? "" : `<div class="btn-row">${segBoton("Parar", { "data-act": "ports-stop" }, { clase: "", ico: "x" })}</div>`);
  } else if (marcha) {
    const ya = p.reviewed_at && p.reviewed_at >= (v.started_at || "9");
    dicho = segDice("clock", "info", v.total > 1 ? `Revisando puertos: ${v.done} de ${v.total} equipos` : "Hay otra revisión en marcha", ya ? "Los de este equipo ya se revisaron. Cuando termine, se podrá repetir." : "Cuando termine, se podrán revisar los de este equipo.",
      '<button type="button" class="inline-link sg-ver" data-hacer="seg-ver-revision">Ver la revisión</button>');
  } else if (!p.can_review) {
    dicho = `<div class="sg-dice no"><span class="n-none">${icon(SEG_POR_QUE_NO[p.why_not_code] || "unknown")}</span><div><h4>Ahora no se pueden revisar sus puertos</h4><p>${esc(segMotivo({ code: p.why_not_code, reason: p.why_not || "" }))}</p>${p.why_not_action ? `<p class="sg-que">${esc(segunQuienMira(p.why_not_action))}</p>` : ""}</div></div>`;
  } else if (fallo) {
    dicho = segPared("vacia", "La revisión se paró a medias", { avance: tanto || 50, roto: true }) + segDice("alert", "warn", "No se pudieron revisar sus puertos", segunQuienMira(fallo.reason), segDetalles("fallo", esc(fallo.detail || "")));
    azul = true;
  } else if (!p.reviewed_at) {
    dicho = `${p.ports.length ? "" : segPared("vacia", "Seis puertas sin mirar")}<h4 class="sg-h4">Todavía no se han revisado sus puertos.</h4><p>${p.ports.length ? "Esto es lo que se vio al identificarlo." : ""} La revisión mira ${p.known_ports ? `los ${p.known_ports}` : "los"} puertos más conocidos y dice cuáles son un riesgo.</p>`;
    azul = true;
  } else if (!p.answered) {
    dicho = segPared("nose", "Seis puertas de las que no se sabe nada") + segDice("unknown", "none", "No se sabe", `La última vez no contestó a nada, así que no se sabe qué tiene abierto.${p.ports.length ? " Esto es lo último que se vio." : ""}`) +
      '<p class="sg-ojo">No quiere decir que esté todo cerrado. Los móviles callan con la pantalla apagada: enciéndela y prueba otra vez.</p>';
    azul = true;
  } else if (!p.complete) {
    dicho = segDice("alert", "warn", "Dejó de contestar a la mitad", p.ports.length ? "Puede haber más puertos abiertos que estos." : `De los ${enteros(p.checked)} puertos que dio tiempo a mirar ninguno está abierto, pero del resto no se sabe.`);
    azul = true;
  } else if (!p.ports.length) dicho = `${hay ? "" : segPared("cerrada", "Seis puertas cerradas")}${segDice("check", "ok", "Nada abierto", `Ninguno de los ${enteros(p.checked)} puertos que se miraron está abierto.`)}`;
  else dicho = `<h4 class="sg-h4">${plural(p.ports.length, "puerto abierto", "puertos abiertos")}, ${riesgos ? `${riesgos} con riesgo` : "sin riesgo pendiente"}</h4>`;
  // Con un riesgo alto a la vista, lo primero es cerrarlo; revisar otra vez no compite por el azul.
  const grave = p.ports.some((x) => x.severity === "alta" && !x.accepted && x.mode === "cerrar" && segWeb(p.page_url)), apagado = !p.can_review || marcha;
  const pie = `<div class="btn-row sg-fin"><button type="button" class="btn${azul && !apagado && !grave && !calle ? " btn-primary" : ""}" data-act="ports-review"${apagado ? " disabled" : ""}>${icon("search", "ico-sm")}${boton}</button>${apagado ? "" : '<button type="button" class="inline-link" data-act="ports-full">Revisar todos los puertos (tarda unos minutos)</button>'}</div>`;
  const lista = segPisos(p, grave && !calle && !vieja), nota = p.sinActualizar ? `<p class="dw-note" role="status">No se pudo actualizar (${esc(p.sinActualizar)}). Se intenta otra vez.</p>` : "";
  // Con pasos pendientes (sin revisar, falló, no contestó), el botón va antes de lo viejo; con lista fresca, al final.
  return `${calle}${dicho}${nota}${azul || vieja && !curso ? pie : ""}${vieja ? segVisto(p) : ""}${lista}${azul || vieja && !curso ? "" : curso ? "" : pie}`;
}

registrarVista("analisis", {
  sub: () => {
    const r = segEstado.red;
    if (segEstado.apartado !== "seguridad") return SEG_SUB[segEstado.apartado];
    if (segEstado.modo === "puertos") return "Seguridad: qué puertos tiene abiertos cada equipo de tu red";
    if (!r) return segEstado.redFallo ? "Seguridad: no se pudo leer" : "Seguridad: mirando qué hay que arreglar";
    const van = [["alta", "alto", "altos"], ["media", "medio", "medios"], ["baja", "bajo", "bajos"]].filter(([k]) => r.counts[k])
      .map(([k, uno, varios], i) => `${r.counts[k]}${i ? "" : r.counts[k] === 1 ? " riesgo" : " riesgos"} ${r.counts[k] === 1 ? uno : varios}`);
    if (r.counts.info) van.push(plural(r.counts.info, "cosa para saber", "cosas para saber"));
    const falta = segFalta(r);
    if (!van.length) return `Seguridad: nada que arreglar${falta ? `, ${falta.corto}` : ""}`;
    return `Seguridad: ${van.length > 1 ? `${van.slice(0, -1).join(", ")} y ${van[van.length - 1]}` : van[0]}`;
  },
  direccion: () => segHash(segDonde()),
  entrar: () => { segLeerDireccion(); segMostrar(); },
  salir: () => { segEstado.respuestas.clear(); clearTimeout(segEstado.latido); },
  pintar: segPintarTodo,
  refrescar: () => (segEstado.apartado === "seguridad" ? segCargar() : segEstado.apartado === "redes" ? cargarRouters() : null),
});
