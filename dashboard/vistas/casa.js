/* casa.js: En casa: quién está y desde cuándo. Cuelga de Resumen.
   La casa partida por su pared: dentro, fuera y, en la propia pared, de quien no se sabe. Los datos son los de la
   portada (portada.gente y portada.hoy): las dos pantallas dicen siempre lo mismo.
   Nada se anima al abrir; quien llega o se va cruza la pared (pintarVivo, por su data-sitio). */
"use strict";

const casa = {
  ancho: 992,            // lo que mide la escena; el del lienzo mientras no se pueda medir
  turno: null,           // id del móvil sin dueño por el que se pregunta
  texto: "", error: "",  // lo escrito en «De quién es» y por qué no se guardó
  elige: null,           // a quién se le está eligiendo el móvil
  guardando: false, horaError: "", donde: new Map(), probando: false,
};
const CASA_E = { en_casa: "casa", fuera: "fuera" };
const casaEstado = (p) => CASA_E[p.state] || "nose";

/* ---- Los dibujos: todos de la altura de los objetos del hilo (132) ---- */
/* Rellena, en casa; en contorno, fuera; a rayas, no se sabe. */
function casaFigura(e, nombre) {
  return `<svg class="casa-fg ${e}${nombre ? "" : " falta"}" viewBox="0 0 96 132" aria-hidden="true"><path class="f" d="M4 132V100a34 34 0 0 1 34-34h20a34 34 0 0 1 34 34v32z"/><path class="f" d="M48 6a24 24 0 1 1 0 48a24 24 0 1 1 0-48z"/><text x="48" y="114" text-anchor="middle" font-size="34">${nombre ? esc(inicial(nombre)) : "?"}</text></svg>`;
}
function casaMovil(e) {
  return `<svg class="casa-tf ${e}" viewBox="0 0 48 132" aria-hidden="true">${e === "casa" ? '<path class="l" d="M12 64H3a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z"/>' : ""}<path class="c" d="M18 40h20a6 6 0 0 1 6 6v52a6 6 0 0 1-6 6H18a6 6 0 0 1-6-6V46a6 6 0 0 1 6-6z"/><path class="r" d="M24 94h8"/></svg>`;
}
const CASA_TEJADOS = '<svg class="casa-tejados" viewBox="0 0 150 90" aria-hidden="true"><path class="t2" d="M4 90V60L32 38L60 60V90z M66 90V48L110 14L154 48V90z"/><path class="t1" d="M26 64h12v12H26z M88 56h14v14H88z M116 56h14v14h-14z"/></svg>';
const casaRouter = () => `<li class="casa-router" aria-hidden="true">${HILO_OBJ.router}<div class="casa-t"><strong>Router</strong></div></li>`;

/* ---- Qué se dice de cada uno ---- */
/** La hora sola y, si no fue hoy, su día aparte: [«22:48», «ayer»]. */
function casaHora(iso) {
  const d = toDate(iso);
  return d ? [hhmm(iso), esHoy(d) ? "" : esAyer(d) ? "ayer" : diaCorto(iso)] : null;
}
/* Que alguien esté desde antes de que la app mirara es «al menos desde»; que se fuera con la app cerrada, al revés:
   pudo irse más tarde, y solo se sabe cuándo se le vio. */
function casaFrase(p) {
  if (p.state === "en_casa") return p.exact === false ? "En casa, al menos desde las" : "En casa desde las";
  return p.exact === false ? "Fuera. Se le vio a las" : "Fuera desde las";
}
function casaDatos(p) {
  const e = casaEstado(p), h = casaHora(p.since || (e === "fuera" ? p.last_seen : null));
  if (e === "nose") return `<span class="casa-mot">${esc(p.reason || "No se sabe: su móvil no se pudo mirar.")}</span>`;
  if (!h) return `<span class="casa-est">${e === "casa" ? "En casa" : "Fuera"}</span><span class="casa-mot">No se sabe desde cuándo.</span>`;
  return `<span class="casa-est">${casaFrase(p)}</span><span class="casa-h">${esc(h[0])}${h[1] ? ` <small>${esc(h[1])}</small>` : ""}</span>`;
}
function casaDePie(p, color) {
  const e = casaEstado(p);
  return `<li class="casa-p ${color} ${e}" data-sitio="casa-${esc(p.name)}">${e === "casa" ? '<i class="casa-hilo"></i>' : ""}${(p.phones || []).length ? casaMovil(e) : ""}${casaFigura(e, p.name)}<div class="casa-t"><b title="${esc(p.name)}">${esc(p.name)}</b>${casaDatos(p)}</div></li>`;
}
function casaCorto(p, color) {
  const e = casaEstado(p), h = casaHora(p.since || (e === "fuera" ? p.last_seen : null));
  const desde = { "En casa, al menos desde las": "Al menos desde las", "En casa desde las": "Desde las", "Fuera. Se le vio a las": "Se le vio a las", "Fuera desde las": "Desde las" };
  const que = e === "nose" ? esc(p.reason || "No se sabe.") : h ? `${desde[casaFrase(p)]} ${esc(h[0])}${h[1] ? ` <span class="casa-ent">${esc(h[1])}</span>` : ""}` : "No se sabe desde cuándo.";
  return `<li class="casa-c ${color}" data-sitio="casa-${esc(p.name)}">${casaFigura(e, p.name)}<span><b title="${esc(p.name)}">${esc(p.name)}</b><span>${que}</span></span></li>`;
}
/** Una frase que se contesta sola: quién está. */
function casaTitulo(gente) {
  const d = gente.filter((p) => p.state === "en_casa").map((p) => p.name);
  if (d.length > 3) return `${d.length} personas en casa`;
  if (d.length) return `${unirFrases(d)} ${d.length > 1 ? "están" : "está"} en casa`;
  if (!gente.some((p) => casaEstado(p) === "nose")) return "No hay nadie en casa";
  return gente.some((p) => p.state === "fuera") ? "Nadie en casa, que se sepa" : "No se sabe quién está en casa";
}

/* ---- La escena ---- */
/** Cuánto pide cada zona y si cabe la gente de pie; si no, la lista apretada. Las medidas son las del lienzo. */
function casaMedir(gente, ancho) {
  const cuantos = (e) => gente.filter((p) => casaEstado(p) === e).length, d = cuantos("casa"), m = cuantos("nose"), f = cuantos("fuera");
  const an = (n, uno, mas, cero) => (n ? uno + (n - 1) * mas : cero), mov = ancho <= 760;
  const pide = (d ? 196 + 172 * d : 240) + an(m, 228, 164, 14), denso = mov ? gente.length > 5 : pide + an(f, 212, 156, 196) > ancho;
  const am = denso ? Math.min(an(m, 232, 32, 14), 264) : an(m, 228, 164, 14);
  const af = denso ? Math.min(an(f, 232, 32, 196), 264) : Math.min(an(f, 312, 156, 196), ancho - pide);
  return { mov, denso, justo: !mov && ancho - am - af < 330, am, af };
}
function casaZonas(gente, colores, m, espera, aviso) {
  const de = (e) => gente.filter((p) => casaEstado(p) === e), d = de("casa"), n = de("nose"), f = de("fuera");
  const uno = m.denso ? casaCorto : casaDePie, ul = (a, antes = "") => (a.length || antes ? `<ul class="${m.denso ? "casa-lista" : "casa-fila"}">${antes}${a.map((p) => uno(p, colores.get(p.name))).join("")}</ul>` : "");
  const sub = d.length ? `${d.length > 1 ? "Sus móviles están" : "Su móvil está"} en línea.` : "Ningún móvil con dueño está en línea ahora.";
  const suyo = f.length ? `${f.length > 1 ? "Sus móviles están" : "Su móvil está"} sin conexión.` : n.length ? "Nadie, que se sepa." : "Nadie.";
  return `<div class="casa-z casa-in"><div class="casa-cab"><h2>${esc(casaTitulo(gente))}</h2><p>${sub}</p>${aviso}</div>${ul(d, m.denso || m.mov ? "" : casaRouter())}</div>
    <div class="casa-z casa-mu${n.length ? "" : " fina"}">${n.length ? `<div class="casa-cab"><h3>${icon("unknown", "ico-lg")}No se sabe</h3>${espera ? `<p>${esc(espera)}</p>` : ""}</div>${ul(n)}` : ""}</div>
    <div class="casa-z casa-fu">${CASA_TEJADOS}<div class="casa-cab"><h3>Fuera</h3><p>${suyo}</p></div>${ul(f)}</div>`;
}
/* Los móviles por los que se puede preguntar, primero los que están en línea. */
function casaSinDueno() {
  const ids = (portada.gente && portada.gente.candidates) || [];
  return ids.map((id) => state.byId.get(id)).filter((d) => d && !d.owner && !isSelf(d));
}
/** «En línea desde las 18:55», «Sin conexión desde ayer a las 22:48» o por qué no se sabe. */
function casaConexion(d) {
  if (d.online) return d.connected_since ? `En línea ${desdeCuando(d.connected_since)}` : "En línea";
  if (d.presence_unknown) return `No se sabe si está en línea: ${d.presence_unknown}`;
  if (d.maybe_asleep) return `No contesta ${desdeCuando(d.last_seen)}; ${d.maybe_asleep}`;
  return d.last_seen ? `Sin conexión ${desdeCuando(d.last_seen)}` : "Sin conexión";
}
const casaMinuscula = (t) => t.charAt(0).toLowerCase() + t.slice(1);
/* Nadie tiene dueño puesto: el mismo dibujo, con un móvil de verdad enchufado y la persona por poner. */
function casaVacia(lista) {
  const d = lista.find((x) => x.id === casa.turno) || lista[0];
  if (!d) {
    return casaMarco("Di de quién es un móvil y sabrás quién está en casa", "Todavía no se ha visto ningún móvil sin dueño.", casaRouter(),
      `<div class="casa-cab"><h3>Aún no hay móviles</h3><p>Cuando uno se conecte al Wi‑Fi de casa, aquí podrás decir de quién es.</p></div>
       <p class="casa-nota">¿Ves el tuyo entre los equipos, pero no como móvil? Ponle dueño desde su ficha.</p><div class="btn-row"><button type="button" class="btn" data-go="seg:all">Ver los equipos</button></div>`);
  }
  casa.turno = d.id;
  return casaMarco("Di de quién es un móvil y sabrás quién está en casa", "Todavía ningún equipo tiene dueño.",
    `${casaRouter()}<li class="casa-p nose vacia">${d.online ? '<i class="casa-hilo"></i>' : ""}${casaMovil(d.online ? "casa" : "fuera")}${casaFigura("nose", "")}<div class="casa-t"><b title="${esc(d.display_name)}">${esc(d.display_name)}</b><span class="casa-mot">${esc(casaConexion(d))}</span></div></li>`,
    `<div class="casa-cab"><h3 id="casa-pregunta">¿De quién es este móvil?</h3><p>${esc(d.display_name)}, ${esc(casaMinuscula(casaConexion(d)))}.</p></div>
     <label class="field">De quién es<input type="text" maxlength="60" autocomplete="off" placeholder="p. ej. Ana" data-campo="casa-dueno"${casa.error ? ' aria-invalid="true" aria-describedby="casa-error"' : ""}></label>
     ${casa.error ? `<p class="casa-error" id="casa-error" role="alert">${icon("alert", "ico-sm")}<span>${esc(casa.error)}</span></p>` : ""}
     <div class="btn-row"><button type="submit" class="btn btn-primary"${casa.guardando ? ' aria-disabled="true"' : ""}>${casa.guardando ? "Guardando…" : "Guardar"}</button>${lista.length > 1 ? '<button type="button" class="btn" data-hacer="casa-otro">No lo sé, otro móvil</button>' : ""}</div>
     <p class="casa-nota">Al guardarlo, esa persona aparece aquí: en casa si su móvil está en línea, fuera si no.</p>`, true);
}
/** La casa sin gente que repartir: dentro, un título y lo que cuelgue del router; a la derecha, lo que se pide. */
function casaMarco(titulo, sub, fila, lado, form) {
  const caja = form ? "form" : "div";
  return `<div class="casa-z casa-in"><div class="casa-cab"><h2>${esc(titulo)}</h2>${sub ? `<p>${esc(sub)}</p>` : ""}</div><ul class="casa-fila">${fila}</ul></div><div class="casa-z casa-mu fina"></div>
    <${caja} class="casa-z casa-fu casa-form"${form ? ' id="casa-form" aria-labelledby="casa-pregunta" novalidate' : ""}>${lado}</${caja}>`;
}
const casaReleer = (que) => `<button type="button" class="btn" data-hacer="casa-releer" data-que="${que}"${casa.probando ? ' aria-disabled="true"' : ""}>${icon("scan", "ico-sm")}${casa.probando ? "Leyendo…" : "Volver a probar"}</button>`;
/* Con algo ya leído, un fallo no lo borra: se dice de cuándo es. */
const casaViejo = (en, que) => `<p class="casa-viejo" role="status">${icon("alert", "ico-sm")}<span>No se pudo actualizar. Esto es de ${esc(casaHoraCorta(en))}.</span><button type="button" class="inline-link" data-hacer="casa-releer" data-que="${que}">Volver a probar</button></p>`;
const casaHoraCorta = (ms) => (ms ? `las ${hhmm(new Date(ms).toISOString())}` : "antes");

function casaPintarEscena() {
  const caja = $("#casa-escena"), datos = portada.gente, gente = (datos && datos.people) || [], medido = caja.clientWidth;
  if (medido) casa.ancho = medido;
  let html, m = { mov: casa.ancho <= 760, denso: false, justo: false, am: 14, af: 364 }, vacia = true;
  const sinEquipos = datos && !gente.length && !state.devices.length;      // sin la lista no se sabe qué móvil proponer
  if (datos === undefined || (sinEquipos && !state.carga)) {
    html = casaMarco("Leyendo quién está en casa…", "", casaRouter(), CASA_TEJADOS);
  } else if (datos === null || (sinEquipos && state.carga === "fallo")) {
    html = casaMarco("No se sabe quién está en casa", "La aplicación no contestó.", casaRouter(), `<div class="casa-cab"><h3>No se pudo leer</h3><p>Se vuelve a intentar sola en unos segundos.</p></div><div class="btn-row">${casaReleer("gente")}</div>`);
  } else if (!gente.length) {
    html = casaVacia(casaSinDueno());
  } else {
    m = casaMedir(gente, casa.ancho); vacia = false;
    html = casaZonas(gente, coloresDe(gente), m, (datos.watching || {}).text, portada.genteFallo ? casaViejo(portada.genteLeida, "gente") : "");
  }
  // Un nombre en dos líneas pide más suelo; sin dueños, el del móvil por el que se pregunta.
  const nombres = gente.length ? gente.map((p) => p.name) : [(state.byId.get(casa.turno) || {}).display_name || ""];
  const largo = nombres.some((n) => n.length > 14);
  caja.className = ["casa-escena", m.mov ? "mov" : "", m.denso ? "denso" : "", m.justo ? "justo" : "", vacia ? "vacia" : "", largo ? "nombres-largos" : ""].filter(Boolean).join(" ");
  if (caja.style.setProperty) { caja.style.setProperty("--am", `${m.am}px`); caja.style.setProperty("--af", `${m.af}px`); }
  caja.setAttribute("aria-busy", String(datos === undefined));
  casaConCampos(caja, () => pintarVivo(caja, html), { "casa-dueno": casa.texto });
  casaDecirCambios(gente);
}
/** Repinta sin perder lo que se está escribiendo ni el sitio del cursor. */
function casaConCampos(caja, pinta, valores) {
  const a = document.activeElement, campo = a && a.dataset && a.dataset.campo, sel = campo && a.selectionStart != null ? [a.selectionStart, a.selectionEnd] : null;
  pinta();
  $$("[data-campo]", caja).forEach((n) => { if (n.dataset.campo in valores && n.value !== valores[n.dataset.campo]) n.value = valores[n.dataset.campo]; });
  const n = sel && $$("[data-campo]", caja).find((x) => x.dataset.campo === campo);
  if (n && n === document.activeElement) n.setSelectionRange(...sel);
}
/* Quien llega: se enchufa su móvil. Y se dice, que un dibujo no se oye. */
function casaDecirCambios(gente) {
  const antes = casa.donde, mira = $("#casa-escena");
  casa.donde = new Map(gente.map((p) => [p.name, p.state]));
  gente.forEach((p) => {
    const de = antes.get(p.name);
    if (!de || !p.state || de === p.state) return;
    decir(`${p.name} ${p.state === "en_casa" ? "llegó a casa" : "salió de casa"}.`);
    const li = $$("[data-sitio]", mira).find((n) => n.dataset.sitio === `casa-${p.name}`);
    if (!li || p.state !== "en_casa") return;
    const hilo = li.querySelector(".casa-hilo");
    if (hilo) animar(hilo, [{ transform: "scaleX(0)" }, { transform: "none" }], MOV.tramo, MOV.viaja, { delay: MOV.tramo });
  });
}

/* ---- Avísame cuando llegue o se vaya ---- */
const casaInterruptor = (on, etiqueta, palabra, datos) => `<button type="button" class="casa-sw" role="switch" aria-checked="${!!on}" aria-label="${esc(etiqueta)}" ${datos}><span aria-hidden="true">${esc(palabra)}</span><i class="switch"></i></button>`;
/* Encendido y sin ningún canal, no llegaría nada: se dice y se lleva a donde se arregla. */
const casaSinCanal = (texto) => (state.hayAvisos === false ? `<p class="casa-canal">${icon("alert", "ico-sm")}<span>${esc(texto)} <button type="button" class="inline-link" data-go="${vistas.avisos ? "view:avisos" : "settings:aj-avisos"}">Encender los avisos en el móvil</button></span></p>` : "");
function casaPorSuMovil(p) {
  const n = (p.phones || []).map((x) => x.name).filter(Boolean);
  if (!(p.phones || []).length) return "Ningún móvil ni reloj a su nombre";
  return n.length > 1 ? `Por sus móviles: ${unirFrases(n)}` : `Por su móvil: ${n[0] || "sin nombre"}`;
}
function casaElegirHtml(nombre) {
  const lista = casaSinDueno();
  const cab = `<p>${lista.length ? `¿Cuál es el móvil de ${esc(nombre)}?` : "No hay ningún móvil sin dueño. Si el suyo está a nombre de otra persona, cámbialo en su ficha."}</p>`;
  return `<div class="casa-elige">${cab}${lista.length ? `<ul>${lista.slice(0, 4).map((d) => `<li>${casaMovilMini(d)}<button type="button" class="btn btn-sm" data-hacer="casa-dar" data-id="${d.id}" data-de="${esc(nombre)}">Es este</button></li>`).join("")}</ul>` : ""}
    ${casa.error ? `<p class="casa-error" role="alert">${icon("alert", "ico-sm")}<span>${esc(casa.error)}</span></p>` : ""}
    <div class="btn-row"><button type="button" class="btn btn-sm" data-hacer="casa-elegir" data-de="${esc(nombre)}">Cancelar</button><button type="button" class="inline-link" data-type="mobile">Ver todos los móviles</button></div></div>`;
}
const casaMovilMini = (d) => `${devIcon(d)}<span class="mini-id"><span class="mini-name"><span title="${esc(d.display_name)}">${esc(d.display_name)}</span></span><span class="mini-sub">${esc(casaConexion(d))}${d.is_random_mac ? ", dirección cambiante" : ""}</span></span>`;
function casaPintarAvisos() {
  const datos = portada.gente, gente = (datos && datos.people) || [], caja = $("#casa-avisos"), fila = $("#casa-fila");
  fila.classList.toggle("f11", gente.length <= 5);
  if (!gente.length) {
    const lista = casaSinDueno().filter((d) => d.id !== casa.turno), hay = datos && state.carga && lista.length;
    caja.hidden = !hay;
    fila.classList.toggle("f11", !!hay);
    if (!hay) return;
    paint(caja, `<header class="panel-head"><h2 id="casa-av-t">Otros móviles que se han visto</h2><button type="button" class="panel-link inline-link" data-type="mobile">Ver todos los móviles</button></header>
      <ul class="mini-list casa-otros">${lista.slice(0, 4).map((d) => `<li class="mini">${casaMovilMini(d)}<button type="button" class="btn" data-hacer="casa-preguntar" data-id="${d.id}">Poner dueño</button></li>`).join("")}</ul>
      <p class="panel-foot casa-pf">Basta con el móvil o el reloj que cada uno lleva encima. Una tableta o un portátil se quedan en casa y no sirven.</p>`);
    return;
  }
  caja.hidden = false;
  const colores = coloresDe(gente), avisa = new Set(datos.notify || []);
  paint(caja, `<header class="panel-head"><h2 id="casa-av-t">Avísame cuando llegue o se vaya</h2></header>
    <ul class="casa-avs${gente.length > 5 ? " dos" : ""}">${gente.map((p) => {
      const tiene = (p.phones || []).length, on = avisa.has(p.name), abierto = casa.elige === p.name;
      return `<li class="${abierto ? "abierto" : ""}">${caraHtml(p, colores.get(p.name))}<span class="casa-av-t"><b title="${esc(p.name)}">${esc(p.name)}</b><span title="${esc(casaPorSuMovil(p))}">${esc(casaPorSuMovil(p))}</span></span>${tiene
        ? casaInterruptor(on, `Avísame cuando ${p.name} llegue o se vaya`, on ? "Avisa" : "No avisa", `data-hacer="casa-avisar" data-de="${esc(p.name)}"`)
        : `<button type="button" class="btn" data-hacer="casa-elegir" data-de="${esc(p.name)}" aria-expanded="${abierto}" aria-label="Elegir el móvil de ${esc(p.name)}">Elegir su móvil</button>`}${abierto ? casaElegirHtml(p.name) : ""}</li>`;
    }).join("")}</ul>
    ${avisa.size ? casaSinCanal("Todavía no hay por dónde avisarte.") : ""}
    <p class="panel-foot casa-pf">Se deduce de su móvil: si está en línea, está en casa. ${esc(datos.note || "")}</p>`);
}

/* ---- Resumen de hoy ---- */
/** De qué rato es: «Hasta las 19:32», «De 10:20 a 19:32» el primer día o «El día entero» si ya acabó. */
function casaPeriodo(h) {
  if (h.first_look) return h.label === "ayer" ? `Desde las ${hhmm(h.first_look)}` : `De ${hhmm(h.first_look)} a ${hhmm(h.until)}`;
  return h.label === "ayer" ? "El día entero" : `Hasta las ${hhmm(h.until)}`;
}
/** «hoy a las 21:00», «mañana a las 21:00». */
function casaLlega(iso) {
  const d = toDate(iso), m = new Date();
  if (!d) return "";
  m.setDate(m.getDate() + 1);
  return `${esHoy(d) ? "hoy" : d.toDateString() === m.toDateString() ? "mañana" : `el ${diaCorto(iso)}`} a las ${hhmm(iso)}`;
}
/** Solo el icono lleva color: un texto azul parece un enlace. Lo grave y los avisos van en grande. */
function casaLineas(h) {
  return `<ul class="casa-dia">${h.lines.map((l) => {
    const n = HOY_ICO[l.level] ? l.level : "none";
    return `<li class="${n}"><span class="n-${n}">${icon(HOY_ICO[n], n === "bad" || n === "warn" ? "ico-lg" : "")}</span><span><span class="sr-only">${HOY_NIVEL[n]}: </span>${esc(l.text)}</span></li>`;
  }).join("")}</ul>`;
}
function casaPintarHoy() {
  const h = portada.hoy, caja = $("#casa-hoy"), cab = (t, nota) => `<header class="panel-head"><h2 id="casa-hoy-t">${t}</h2>${nota ? `<span class="panel-note">${esc(nota)}</span>` : ""}</header>`;
  if (!h || !(h.lines || []).length) {
    paint(caja, cab("Resumen de hoy") + `<div class="vacio">${icon(h === undefined ? "scan" : h === null ? "alert" : "calendar", "ico-lg")}<div><b>${h === undefined ? "Leyendo el día…" : h === null ? "No se pudo leer el resumen" : "Aquí irá lo que pasó en el día"}</b>${h ? "<p>Cortes de internet, equipos nuevos y vigilados que se cayeron.</p>" : h === null ? `<p>La aplicación no contestó.</p>${casaReleer("hoy")}` : ""}</div></div>`);
    return;
  }
  const s = h.send || {}, on = !!s.enabled;
  const nota = casa.horaError ? `<p class="casa-error" id="casa-hora-nota" role="alert">${icon("alert", "ico-sm")}<span>${esc(casa.horaError)}</span></p>`
    : `<p id="casa-hora-nota">${on && s.next ? `El próximo llega ${esc(casaLlega(s.next))}.` : "Llega como un aviso, con estas mismas líneas."}</p>`;
  const valor = casa.hora != null ? casa.hora : s.time || "20:30";
  casaConCampos(caja, () => paint(caja, `${cab(`Resumen de ${h.label === "ayer" ? "ayer" : "hoy"}`, casaPeriodo(h))}${portada.hoyFallo ? casaViejo(portada.hoyLeida, "hoy") : ""}${casaLineas(h)}
    <div class="casa-noche${on ? " on" : ""}"><div class="casa-noche-l">${casaInterruptor(on, "Recibirlo cada noche", "Recibirlo cada noche", 'data-hacer="casa-noche"')}<label class="casa-hora">a las<input type="time" required value="${esc(valor)}" data-campo="casa-hora" aria-label="Hora a la que llega el resumen" aria-describedby="casa-hora-nota"${casa.horaError ? ' aria-invalid="true"' : ""}></label></div>${nota}${on ? casaSinCanal("Todavía no hay por dónde mandártelo.") : ""}</div>`), { "casa-hora": valor });
}

/* ---- Lo que se puede hacer ---- */
function casaPintar() {
  casaPintarEscena();
  casaPintarAvisos();
  casaPintarHoy();
}
async function casaDarDueno(id, nombre) {
  aplicarFila(id, await api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify({ owner: nombre }) }));
  populateFilters(); renderChrome();
  await cargarGente();
}
/* Lo escrito no se pierde si falla: sigue en el campo, con el motivo debajo. */
acciones["casa-guardar"] = async () => {
  const nombre = casa.texto.trim(), id = casa.turno;
  if (casa.guardando || id == null) return;
  if (!nombre) { casa.error = "Escribe el nombre de quien lo lleva."; casaPintarEscena(); casaAlCampo(); return; }
  casa.guardando = true; casa.error = "";
  casaPintarEscena();
  try {
    await casaDarDueno(id, nombre);
    casa.texto = ""; casa.turno = null;
    decir(`Guardado: es de ${nombre}.`);
  } catch (e) { casa.error = `No se guardó: ${e.message}`; }
  casa.guardando = false;
  casaPintar();
  if (casa.error) casaAlCampo();
};
function casaAlCampo() { const c = $$("#casa-escena [data-campo]")[0]; if (c) c.focus(); }
acciones["casa-otro"] = () => {
  const lista = casaSinDueno(), i = lista.findIndex((d) => d.id === casa.turno);
  if (!lista.length) return;
  casa.turno = lista[(i + 1) % lista.length].id; casa.error = "";
  casaPintar();
  decir(`¿De quién es ${state.byId.get(casa.turno).display_name}?`);
};
acciones["casa-preguntar"] = (el) => { casa.turno = Number(el.dataset.id); casa.error = ""; casaPintar(); casaAlCampo(); $("#casa-escena").scrollIntoView({ block: "nearest" }); };
acciones["casa-elegir"] = (el) => {
  casa.elige = casa.elige === el.dataset.de ? null : el.dataset.de; casa.error = "";
  casaPintarAvisos();
};
acciones["casa-dar"] = async (el) => {
  if (casa.guardando) return;
  casa.guardando = true;
  const nombre = el.dataset.de;
  try {
    await casaDarDueno(Number(el.dataset.id), nombre);
    casa.elige = null; casa.error = "";
    decir(`Guardado: ese es el móvil de ${nombre}.`);
  } catch (e) { casa.error = `No se guardó: ${e.message}`; }
  casa.guardando = false;
  casaPintarAvisos();
};
const casaPreferencia = (cambios) => api("/api/preferences", { method: "PUT", body: JSON.stringify({ changes: cambios }) });
/* El interruptor responde al momento; si no se pudo guardar, vuelve a como estaba y se dice. */
let casaEnvio = Promise.resolve();
acciones["casa-avisar"] = (el) => {
  const quien = el.dataset.de, on = !(portada.gente.notify || []).includes(quien);
  const poner = (si) => {
    const antes = portada.gente.notify || [];
    if (antes.includes(quien) !== si) portada.gente.notify = si ? [...antes, quien] : antes.filter((n) => n !== quien);
    casaPintarAvisos();
  };
  poner(on);
  // Se manda la lista entera: de una en una, para que un fallo no se lleve por delante a la persona siguiente.
  casaEnvio = casaEnvio.then(async () => {
    poner(on);                                     // si mientras esperaba llegó una lista de antes
    try { await casaPreferencia({ notify_people: portada.gente.notify }); }
    catch (e) { poner(!on); toast(`No se guardó el aviso de ${quien}: ${e.message}`, "bad"); }
  });
  return casaEnvio;
};
acciones["casa-noche"] = async () => {
  const s = portada.hoy.send = portada.hoy.send || {}, on = !s.enabled;
  s.enabled = on; s.next = null;
  casaPintarHoy();
  try { await casaPreferencia({ daily_digest: on }); await cargarHoy(); }
  catch (e) { (portada.hoy.send || s).enabled = !on; toast(`No se guardó: ${e.message}`, "bad"); }
  casaPintarHoy();
};
async function casaCambiarHora(valor) {
  casa.hora = valor;
  if (!valor) { casa.horaError = "Escribe una hora, como 20:30."; casaPintarHoy(); return; }
  try {
    await casaPreferencia({ daily_digest_time: valor });
    casa.horaError = "";
    await cargarHoy();
    casa.hora = null;
    decir(`Guardado: el resumen llega a las ${valor}.`);
  } catch (e) { casa.horaError = `No se guardó: ${e.message}`; }
  casaPintarHoy();
}
acciones["casa-releer"] = async (el) => {
  const pinta = () => (state.view === "resumen" ? renderHoy() : casaPintar());     // el botón también sale en la portada
  casa.probando = true;
  pinta();
  await (el.dataset.que === "hoy" ? cargarHoy() : cargarGente());
  casa.probando = false;
  pinta();
};

{
  const vista = $("#view-casa");
  vista.addEventListener("input", (ev) => { if (ev.target.dataset.campo === "casa-dueno") casa.texto = ev.target.value; });
  vista.addEventListener("change", (ev) => { if (ev.target.dataset.campo === "casa-hora") void casaCambiarHora(ev.target.value); });
  vista.addEventListener("submit", (ev) => { ev.preventDefault(); void acciones["casa-guardar"](); });
  // Girar el teléfono o cerrar el detalle cambia lo que cabe de pie.
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => {
      const a = $("#casa-escena").clientWidth;
      if (a && Math.abs(a - casa.ancho) > 1 && state.view === "casa") casaPintarEscena();
    }).observe(vista);
  }
}
registrarVista("casa", {
  sub: () => "Se deduce del móvil de cada persona",
  pintar: casaPintar,
  entrar: () => Promise.all([cargarGente(), cargarHoy()]),
  salir: () => { casa.elige = null; casa.error = ""; casa.horaError = ""; casa.hora = null; },
  refrescar: refrescarPortada,
});
alLlegar("gente", () => { if (state.view === "casa") { casaPintarEscena(); casaPintarAvisos(); } });
alLlegar("resumen_dia", () => { if (state.view === "casa") casaPintarHoy(); });
