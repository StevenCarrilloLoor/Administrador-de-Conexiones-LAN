/* ficha.js: los dos bloques nuevos de la ficha de un equipo.
   «¿Qué le pasa?»  lo primero de Resumen (#dw-que-pasa). Mide el equipo y el router; el dibujo se completa según contestan.
   «Qué cambió»     lo primero de Actividad (#dw-cambios).
   Todo se guarda por equipo: lo que llega tarde se queda en el suyo y nunca se pinta en la ficha de otro. */
"use strict";

const FIC_CADUCA = 10 * 60e3;     // al volver a abrir la ficha, una prueba más vieja ya no dice cómo va ahora
const FIC_A_LA_VISTA = 8;         // cambios antes de «Ver los anteriores»
const ficPruebas = new Map();     // id → {midiendo, foto (último aviso), r (última respuesta), error}
const ficCambios = new Map();     // id → {datos (lo que contestó el servidor), leyendo, error, todos}
let ficFallo = null;              // {id, texto}: no se pudo leer el detalle del equipo abierto

const ficAbierto = (id) => state.drawerId === id;
/* «hoy, 19:34»: en una lista de fechas, la hora sola no dice que fue hoy. */
const ficCuando = (iso) => { const t = cuando(iso); return /^\d{1,2}:\d\d$/.test(t) ? `hoy, ${t}` : t; };
/* «19 dic, 10:00 a 23:59» · «21 dic, 07:30 a hoy, 00:40» */
function ficRango(desde, hasta) {
  const a = toDate(desde), b = toDate(hasta);
  return ficMayus(a && b && a.toDateString() === b.toDateString() ? `${ficCuando(desde)} a ${FMT_HORA.format(b)}` : `${ficCuando(desde)} a ${ficCuando(hasta)}`);
}
const ficCorto = (n) => { const t = String(n || ""); return t.length > 16 ? `${t.slice(0, 14).trimEnd()}…` : t; };
/* Desde cuándo está en línea: la hora si fue hoy, el día si fue antes. */
function ficDesde(iso) {
  const t = cuando(iso);
  return t === "—" ? "" : !t.includes(",") ? `desde las ${t}` : t.startsWith("ayer") ? `desde ayer a las ${t.slice(6)}` : `desde el ${t.split(",")[0]}`;
}

/* =============================== el hilo hasta el equipo =============================== */
const FIC_CABO = '<svg class="cabo" viewBox="0 0 54 132" aria-hidden="true"><path d="M0 72c18 0 30 5 34 26"/><path class="fibra" d="M34 97l-6 13 M34 97l1 15 M34 97l8 11"/></svg>';
/* El corte cabe entero en un tramo de 50 px: dos cabos en un solo dibujo que se estira. */
const FIC_CORTE = '<svg class="tira" viewBox="0 0 100 132" preserveAspectRatio="none" aria-hidden="true"><path d="M0 72C22 72 32 77 36 97"/><path class="fibra" d="M36 96l-8 13 M36 96l1 15 M36 96l9 11"/><path d="M100 72C80 72 70 76 65 92"/><path class="fibra" d="M65 91l-9 11 M65 91l-1 15 M65 91l7 13"/></svg>';
function ficTramo(t) {
  const dentro = { mal: () => hiloTramo("onda").replace(/<\/div>$/, `${hiloRotulo("Va mal")}</div>`),
    roto: () => `<div class="h-tramo roto">${FIC_CORTE}${hiloRotulo("Corte")}</div>`,
    suelto: () => `<div class="h-tramo roto">${HILO_RECTA}${FIC_CABO}<span class="h-resto"></span></div>`,
    mide: () => `<div class="h-tramo nd">${HILO_RECTA}<i class="fic-bola"></i></div>`, ok: () => hiloTramo("ok") }[t] || (() => hiloTramo("nd"));
  return dentro().replace('class="h-tramo', `data-tramo="${esc(t)}" class="h-tramo`);
}
const FIC_CLASE = { ausente: "fic-hueco", callado: "fic-callado" };
/* Lo que se ve, en palabras: el dibujo entero para quien no lo ve. */
const FIC_TRAMO_VOZ = { ok: "bien", mal: "va mal", roto: "cortado", suelto: "sin nadie al otro lado", mide: "midiendo", nd: "no se sabe" };
function ficHilo(capas, tramos, d) {
  const conRouter = capas.some((c) => c.layer === "router");
  const nodos = capas.map((c) => {
    const suyo = c.layer === "equipo", obj = suyo && !conRouter ? "router" : HILO_OBJ[c.layer] ? c.layer : "equipo";
    return { obj, icono: obj === "equipo" ? visualOf(d).icon : "", nombre: suyo ? ficCorto(c.label) : segunQuienMira(c.label), detalle: segunQuienMira(c.short),
      estado: HILO_MARCA[c.state] ? c.state : "", clase: FIC_CLASE[c.state] || "" };
  });
  const voz = capas.map((c, i) => `${segunQuienMira(c.label)}: ${segunQuienMira(c.short || "sin datos")}.${i < tramos.length ? ` De ahí a ${capas[i + 1] ? capas[i + 1].label : "fuera"}, ${FIC_TRAMO_VOZ[tramos[i]] || "no se sabe"}.` : ""}`).join(" ");
  return `<div class="hilo fic-hilo" role="img" aria-label="${esc(voz)}">${nodos.map((n, i) =>
    `<div class="h-obj${i ? "" : " izq"}${hiloNd(n)}${n.obj === "router" && tramos[i - 1] === "roto" ? " nd fic-apagado" : ""}${n.clase ? ` ${n.clase}` : ""}" data-nodo="${esc(capas[i].state)}">${HILO_OBJ[n.obj]}${n.icono ? `<span class="h-ico">${icon(n.icono)}</span>` : ""}${
      n.clase === "fic-callado" ? `<span class="fic-esq">${icon("unknown")}</span>` : ""}${hiloPie(n)}</div>${i < tramos.length ? ficTramo(tramos[i]) : ""}`).join("")}</div>`;
}

/* =============================== ¿Qué le pasa? =============================== */
const FIC_PASO = { ok: ["check", "n-ok", "Bien"], mal: ["x", "n-bad", "Mal"], no: ["x", "n-none", "No"], nd: ["unknown", "n-none", "No se sabe"] };
const FIC_SPIN = '<span class="fic-spin" aria-hidden="true"></span>';
function ficPaso(p) {
  const e = FIC_PASO[p.state] || FIC_PASO.nd;
  const marca = p.state === "va" ? `<span class="fic-p-i">${FIC_SPIN}</span>` : p.state === "falta" ? '<span class="fic-p-i"><i class="fic-falta"></i></span>'
    : `<span class="fic-p-i ${e[1]}">${icon(e[0])}<span class="sr-only">${e[2]}</span></span>`;
  return `<li>${marca}<span>${esc(segunQuienMira(p.name))}</span><b>${esc(p.detail)}</b></li>`;
}
const ficBoton = (texto, clase = "") => `<div class="btn-row"><button type="button" class="btn${clase}" data-hacer="fic-probar">${texto}</button></div>`;
function ficBloque(d, v, { hora = "", ocupado = false, aviso = "" } = {}) {
  const titulo = segunQuienMira(v.title), hacer = segunQuienMira(v.action), pasos = v.steps || [];
  return `<div class="fic-banda${v.other_network ? " fic-muro" : ""}"><div class="fic-cab"><h3>¿Qué le pasa?</h3>${hora ? `<span>${esc(hora)}</span>` : ""}</div>
      <h4${titulo.length > 70 ? ' class="largo-t"' : ""}>${esc(titulo)}</h4><p>${esc(segunQuienMira(v.text))}</p>${ficHilo(v.layers || [], v.links || [], d)}</div>
    <div class="fic-sig">${aviso}${hacer ? `<div class="fic-hacer">${v.verdict === "ok" ? "" : "<h5>Qué hacer</h5>"}<p>${esc(hacer)}</p></div>` : ""}${
      pasos.length ? `<ul class="fic-pasos" aria-label="Lo que contestó cada uno">${pasos.map(ficPaso).join("")}</ul>` : ""}${ocupado
      ? `<div class="btn-row"><button type="button" class="btn" data-hacer="fic-probar" aria-disabled="true" aria-busy="true">${FIC_SPIN}Midiendo…</button></div>` : ficBoton("Volver a probar")}</div>`;
}
/* Hasta que llega el primer aviso: lo mismo que mandará el servidor, sin dar nada por contestado. */
function ficEmpieza(d) {
  const nombre = d.display_name, capa = (layer, label, short, st) => ({ layer, label, short, state: st }), paso = (name) => ({ name, state: "va", detail: "midiendo" });
  return { title: `Midiendo ${nombre}…`, text: "Tarda unos 10 segundos.", steps: [paso("De esta PC al router"), paso(`De esta PC a ${nombre}`)],
    layers: [capa("pc", "Esta PC", "", "neutro"), capa("router", "Router", "Midiendo…", "nd"), capa("equipo", nombre, "Midiendo…", "nd")], links: ["mide", "nd"] };
}
function ficPruebaHtml(d) {
  if (isSelf(d)) {
    return `<p class="dw-note">Desde ${desdeEstaPC() ? "esta" : "esa"} PC se miden los demás equipos. Si es ella la que va lenta, <a class="inline-link" href="#internet">mira cómo está internet</a>.</p>`;
  }
  const p = ficPruebas.get(d.id) || {};
  if (p.midiendo) return `<div class="fic-q">${ficBloque(d, p.foto || ficEmpieza(d), { ocupado: true })}</div>`;
  if (p.r) {
    const verbo = p.r.verdict === "no_se_sabe" ? "Probado" : "Medido";
    const aviso = p.error ? `<p class="fic-aviso">${icon("alert", "ico-sm")}<span>No se pudo repetir la prueba: ${esc(p.error)} Lo de arriba es de la anterior.</span></p>` : "";
    return `<div class="fic-q">${ficBloque(d, p.r, { hora: p.r.measured_at ? `${verbo} ${horaDe(p.r.measured_at)}` : "", aviso })}</div>`;
  }
  const antes = (t, texto, boton) => `<div class="fic-q"><div class="fic-banda fic-antes"><h4>${t}</h4><p>${esc(texto)}</p>${boton}</div></div>`;
  if (p.error) return antes("No se pudo medir", `${p.error} No se sabe cómo va.`, ficBoton("Volver a probar"));
  if (!d.ip) return antes("¿Va lento o se desconecta?", "Ahora no se puede medir: no se sabe qué dirección tiene. En cuanto se conecte, se podrá.", "");
  return antes("¿Va lento o se desconecta?", "Se mide junto con el router para saber de qué lado está el problema. Tarda unos 10 segundos.", ficBoton("¿Qué le pasa?", " btn-primary"));
}
function ficPintarPrueba() {
  const caja = $("#dw-que-pasa"), d = state.byId.get(state.drawerId);
  if (!caja || !d) return;
  const suya = caja.dataset.de === String(d.id), antes = suya ? ficTrozos(caja) : null;
  caja.dataset.de = String(d.id);
  const html = ficPruebaHtml(d);
  if (antes) crecer([caja], () => { if (paint(caja, html)) ficMover(caja, antes); }); else paint(caja, html);
}
/* ---- Movimiento: solo lo que acaba de contestar. El hilo avanza desde el router; la pieza que falla encaja después. ---- */
const ficTrozos = (caja) => ({ tramos: $$("[data-tramo]", caja).map((n) => [n.dataset.tramo, n.cloneNode(true)]), nodos: $$("[data-nodo]", caja).map((n) => n.dataset.nodo) });
function ficMover(caja, antes) {
  if (!antes.tramos.length || sinMovimiento()) return;
  $$("[data-tramo]", caja).forEach((n, i) => {
    const [era, copia] = antes.tramos[i] || [];
    if (!era || era === n.dataset.tramo) return;
    const trozos = [...n.children].filter((x) => x.matches("svg"));
    trozos.forEach((s) => animar(s, [{ clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0 0 0)" }], MOV.tramo, MOV.llega));
    animar(n.querySelector(".h-rot"), [{ opacity: 0, transform: "translate(-50%,-8px)" }, { opacity: 1, transform: "translate(-50%,0)" }], MOV.pieza, MOV.encaja, { delay: MOV.tramo * .7 });
    animar(n.querySelector(".fic-bola"), [{ left: "0%" }, { left: "54%" }], MOV.tramo, MOV.llega);
    copia.querySelectorAll(".h-rot,.fic-bola").forEach((x) => x.remove());     // lo de antes se retira por donde llega lo nuevo
    copia.classList.add("fic-era");
    n.append(copia);
    const va = animar(copia, [{ clipPath: "inset(0 0 0 0)" }, { clipPath: "inset(0 0 0 100%)" }], MOV.tramo, MOV.llega, { fill: "both" });
    if (va) va.finished.then(() => copia.remove(), () => copia.remove()); else copia.remove();
  });
  $$("[data-nodo]", caja).forEach((n, i) => {
    if (antes.nodos[i] === n.dataset.nodo) return;
    animar(n.querySelector(".h-pie b>span"), [{ transform: "scale(0)" }, { transform: "scale(1)" }], MOV.pieza, MOV.encaja, { delay: MOV.tramo * .7 });
  });
}
async function ficProbar(id) {
  const d = state.byId.get(id), antes = ficPruebas.get(id) || {};
  if (!d || antes.midiendo) return;
  const p = { midiendo: true, foto: null, r: antes.r || null, error: "" };
  ficPruebas.set(id, p);
  if (ficAbierto(id)) { ficPintarPrueba(); decir(`Midiendo ${d.display_name}. Tarda unos 10 segundos.`); }
  try { p.r = await api(`/api/devices/${id}/diagnose`, { method: "POST" }); } catch (e) { p.error = /[.!?…]$/.test(e.message) ? e.message : `${e.message}.`; }
  p.midiendo = false; p.foto = null; p.fin = Date.now();
  if (!ficAbierto(id)) return;
  ficPintarPrueba();
  decir(p.error ? `No se pudo medir. ${p.error}` : segunQuienMira(`${p.r.title}. ${p.r.text}`));
}
acciones["fic-probar"] = () => ficProbar(state.drawerId);
/* Cada aviso trae la foto entera. Solo cuenta mientras se mide desde aquí: uno que llega después de la respuesta no la pisa. */
alLlegar("device_diagnose", (m) => {
  const p = m && ficPruebas.get(m.device_id);
  if (!p || !p.midiendo) return;
  p.foto = m;
  if (!ficAbierto(m.device_id)) return;
  ficPintarPrueba();
  const paso = m.layer !== "pc" && (m.steps || []).find((s) => s.key === m.layer);
  if (paso) decir(segunQuienMira(`${paso.name}: ${paso.detail}.`));
});

/* =============================== Qué cambió =============================== */
const FIC_PUERTA = {
  cerrado: '<svg viewBox="0 0 88 132" aria-hidden="true"><path class="cuerpo" d="M18 16h52v114H18z"/><path class="raya tenue" d="M30 30h28v32H30z M30 84h28v32H30z"/><path class="lleno" d="M60 68a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/></svg>',
  abierto: '<svg viewBox="0 0 88 132" aria-hidden="true"><path class="cuerpo fic-vano" d="M30 16h52v114H30z"/><path class="cuerpo" d="M30 16L5 5v124l25 1z"/><path class="lleno" d="M12 66a4 4 0 1 1 0 8a4 4 0 1 1 0-8z"/></svg>',
};
const FIC_RIESGO = { alta: ["fic-tag-alta", "Riesgo alto"], media: ["warn", "Riesgo medio"], baja: ["", "Riesgo bajo"] };
const ficEsPuerto = (c) => c.kind === "port_open" || c.kind === "port_closed";
const ficEstado = (c, cual) => (ficEsPuerto(c) ? ((c.kind === "port_open") === (cual === "after") ? "abierto" : "cerrado") : c[cual] || "No se sabe");
const ficMayus = (t) => String(t).charAt(0).toUpperCase() + String(t).slice(1);
/* «Ahora» solo si sigue siendo así: un puerto pudo cerrarse después y un modelo volver a cambiar. */
const ficSigue = (c, mas) => (ficEsPuerto(c) ? c.open_now === (c.kind === "port_open") : true) && !mas.some((x) => (ficEsPuerto(c) ? ficEsPuerto(x) && x.port === c.port : x.kind === c.kind));
function ficDespues(c) {
  if (!ficEsPuerto(c) || c.open_now === (c.kind === "port_open")) return "";
  return c.open_now == null ? "No se sabe si sigue así: sus puertos no se han vuelto a revisar." : c.open_now ? "Después se volvió a abrir." : "Ahora está cerrado.";
}
function ficUltimo(c) {
  const puerto = ficEsPuerto(c), a = ficEstado(c, "before"), b = ficEstado(c, "after"), ahora = ficSigue(c, []) ? "Ahora" : "Después";
  const riesgo = !c.accepted && c.severity ? FIC_RIESGO[c.severity] : null;
  const lado = (v, k, cl) => `<div class="h-obj ${cl}">${puerto ? FIC_PUERTA[v] : `<span class="fic-caja"><span class="fic-placa">${esc(v)}</span></span>`}<div class="h-pie"><b>${k}</b>${puerto ? `<span>${ficMayus(v)}</span>` : ""}</div></div>`;
  const etiqueta = riesgo ? `<div class="fic-riesgo"><span class="tag ${riesgo[0]}">${icon("alert")}${riesgo[1]}</span><button type="button" class="inline-link" data-hacer="fic-cerrar">Ver cómo se cierra</button></div>`
    : c.accepted ? `<div class="fic-riesgo"><span class="tag ok">${icon("check")}Dado por bueno</span></div>` : "";
  return `<div class="fic-banda fic-cambio${puerto ? "" : " texto"}${riesgo ? ` fic-r-${esc(c.severity)}` : ""}"><div class="fic-cab"><h3>Qué cambió</h3><span>${esc(ficCuando(c.timestamp))}</span></div>
    <h4${String(c.title).length > 70 ? ' class="largo-t"' : ""}>${esc(segunQuienMira(c.title))}</h4>${c.technical ? `<p>${esc(c.technical)}</p>` : ""}${ficDespues(c) ? `<p>${esc(ficDespues(c))}</p>` : ""}${etiqueta}
    <div class="hilo fic-hilo" role="img" aria-label="Antes: ${esc(a)}. ${ahora}: ${esc(b)}.">${lado(a, "Antes", "fic-antes-o")}${hiloTramo("ok")}${lado(b, ahora, "")}</div></div>`;
}
function ficLineaCambio(c, masNuevos) {
  const cuerpo = c.before_text ? `<p>${esc(c.before_text)}</p>`
    : `<dl><div><dt>Antes</dt><dd>${esc(ficMayus(ficEstado(c, "before")))}</dd></div><div><dt>${ficSigue(c, masNuevos) ? "Ahora" : "Después"}</dt><dd>${esc(ficMayus(ficEstado(c, "after")))}</dd></div></dl>`;
  return `<li><div class="fic-l-cab"><b>${esc(segunQuienMira(c.title))}</b><time datetime="${esc(c.timestamp)}">${esc(ficCuando(c.timestamp))}</time></div>${c.technical ? `<p>${esc(c.technical)}</p>` : ""}${cuerpo}</li>`;
}
function ficCambiosHtml(id) {
  const x = ficCambios.get(id) || {}, datos = x.datos, vacio = (ico, t, texto, boton = "") => `<div class="vacio">${icon(ico, "ico-lg")}<div><b>${t}</b><p>${esc(texto)}</p>${boton}</div></div>`;
  if (!datos) {
    return x.error ? vacio("unknown", "No se pudo leer qué cambió", x.error, '<button type="button" class="btn btn-sm" data-hacer="fic-releer-cambios">Volver a probar</button>') : '<p class="loading">Leyendo qué cambió…</p>';
  }
  const lista = datos.changes || [], dias = historialRecortado(datos), primera = datos.first_seen ? ficCuando(datos.first_seen) : "";
  if (!lista.length) {
    return dias ? vacio("check", dias === 1 ? "Sin cambios en el último día" : `Sin cambios en los últimos ${dias} días`, `Los de antes ya se borraron. Se vio por primera vez el ${primera}.`)
      : vacio("check", "No ha cambiado nada", primera ? `Sigue igual desde que se vio por primera vez, ${/^(hoy|ayer)/.test(primera) ? "" : "el "}${primera}.` : "Sigue igual que cuando se vio por primera vez.");
  }
  const resto = lista.slice(1), van = x.todos ? resto : resto.slice(0, FIC_A_LA_VISTA), faltan = resto.length - van.length;
  return `<div class="fic-q">${ficUltimo(lista[0])}<ol class="fic-linea">${van.map((c, i) => ficLineaCambio(c, lista.slice(0, i + 1))).join("")}${
    faltan ? `<li><button type="button" class="inline-link" data-hacer="fic-ver-todos">${faltan === 1 ? "Ver 1 cambio anterior" : `Ver ${faltan} cambios anteriores`}</button></li>`
      : dias ? `<li><p>Los cambios de marca, modelo y tipo de hace más de ${plural(dias, "día", "días")} ya se borraron.</p></li>` : ""}
    <li class="fin"><div class="fic-l-cab"><b>Se vio por primera vez</b><time>${esc(primera || "No se sabe")}</time></div></li></ol></div>`;
}
function ficPintarCambios() {
  const caja = $("#dw-cambios");
  if (caja && state.drawerId != null) paint(caja, ficCambiosHtml(state.drawerId));
}
async function ficLeerCambios(id) {
  const x = ficCambios.get(id) || {};
  if (x.leyendo) return;
  ficCambios.set(id, x);
  x.leyendo = true;
  try { x.datos = await api(`/api/devices/${id}/changes`); x.error = ""; } catch (e) { x.error = e.message; }   // lo que ya se sabía se queda
  x.leyendo = false;
  if (ficAbierto(id)) ficPintarCambios();
}
acciones["fic-releer-cambios"] = () => ficLeerCambios(state.drawerId);
acciones["fic-ver-todos"] = () => { ficCambios.get(state.drawerId).todos = true; ficPintarCambios(); };
acciones["fic-cerrar"] = () => {   // cómo se cierra está en sus puertos, en Resumen
  selectDrawerTab("resumen");
  const s = $("#dw-puertos");
  if (!s) return;
  s.setAttribute("tabindex", "-1");
  s.scrollIntoView({ block: "start" });
  s.focus({ preventScroll: true });
};

/* =============================== la ficha =============================== */
/* Al abrir la de otro equipo. Lo que estuviera midiéndose sigue: al volver a su ficha se ve cómo va o cómo acabó. */
function ficAbrir(id) {
  const p = ficPruebas.get(id);
  if (p && !p.midiendo && !(Date.now() - p.fin < FIC_CADUCA)) ficPruebas.delete(id);
  ficFallo = null;
  const x = ficCambios.get(id);
  if (x) x.todos = false;
  void ficLeerCambios(id);
}
/* Los contenedores nacen vacíos cada vez que se repinta su pestaña: se llenan aquí, y el foco vuelve al botón que lo tenía. */
function ficRellenar(cajaId, pintar, foco) {
  state.rendered[cajaId] = null;
  pintar();
  if (foco) devolverFoco($(`#${cajaId}`), foco);
}
const ficFoco = (cajaId) => { const c = $(`#${cajaId}`); return c && document.activeElement !== c ? focoDentro(c) : null; };
acciones["fic-releer"] = () => { ficFallo = null; renderDrawerPanels(); return fetchDrawerDetail(state.drawerId); };
const ficNoLeido = (que) => `<div class="vacio fic-nolei">${icon("unknown", "ico-lg")}<div><b>No se pudo leer ${que}</b><p>${esc(ficFallo ? ficFallo.texto : "")}</p><button type="button" class="btn btn-sm" data-hacer="fic-releer">Volver a probar</button></div></div>`;
const ficSinLeer = () => !!ficFallo && ficFallo.id === state.drawerId && !state.drawerDetail;
