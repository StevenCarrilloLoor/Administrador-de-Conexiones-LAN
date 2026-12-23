/* ajustes.js: Ajustes › General, copias de seguridad, «Cerrar y abrir ahora» y «Ver desde el móvil».
   Se ve un apartado cada vez; el índice (en el teléfono, «Otros ajustes») elige cuál. Los demás apartados
   siguen en index.html y en app.js: aquí solo se enseñan y se esconden.
   Cada ajuste se guarda solo al dejar su casilla. Lo que el servidor rechaza se queda escrito, con el porqué
   al lado, y viaja otra vez con el siguiente cambio: hay valores que solo valen juntos. */
"use strict";

const aju = {
  ahora: "aj-general", quiere: null,      // el apartado a la vista; el que se pidió, si todavía estaba oculto
  ajustes: undefined, prefs: undefined, arranque: undefined, acceso: undefined,   // undefined: leyendo · null: no se pudo
  copias: undefined, lista: undefined,
  fallo: {},                              // por qué no se pudo leer cada uno
  borrador: {},                           // {clave: {texto, valor?, error?, ya?}}: lo escrito que no está guardado
  abierto: null,                          // el ajuste pequeño que se está cambiando
  error: {},                              // lo que no se pudo hacer: pc, net, copia, vuelta
  ocupado: "",                            // "copia" o el archivo al que se está preparando la vuelta
  vuelo: {},                              // {clave: borrador}: lo que se está mandando ahora mismo
  turnos: {}, sondeo: null,               // el número de la última lectura de cada cosa; el reloj de «¿ya volvió?»
  cierre: null, avisando: false, turno: Promise.resolve(),
};
const AJU_GRUPOS = ["Acceso", "Vigilancia", "Avisos", "Historial"];
const AJU_SOLO_PC = "Por seguridad, esto solo se cambia desde la PC donde está instalada la aplicación.";
const AJU_A_MANO = "Haz clic con el botón derecho en el icono de la aplicación, junto al reloj de la PC, y elige «Salir». Después ábrela otra vez.";
const AJU_DIB = {
  poste: '<svg viewBox="0 0 96 132" aria-hidden="true"><path class="cuerpo" d="M43 2h10v114H43z"/><path class="cuerpo" d="M8 20h80v8H8z M20 42h56v8H20z"/><path class="raya" d="M14 20v-8 M31 20v-8 M65 20v-8 M82 20v-8 M26 42v-7 M70 42v-7 M30 116h36"/><path class="cuerpo aju-anillo" d="M48 63a9 9 0 1 1 0 18a9 9 0 1 1 0-18z"/><path class="lleno aju-nucleo" d="M48 67a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/></svg>',
  movil: '<svg viewBox="0 0 84 132" aria-hidden="true"><path class="lleno" d="M14 64H5a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z"/><path class="cuerpo" d="M23 14h42a9 9 0 0 1 9 9v84a9 9 0 0 1-9 9H23a9 9 0 0 1-9-9V23a9 9 0 0 1 9-9z"/><path class="raya" d="M38 26h12"/><g class="tenue"><path class="raya renglon" d="M27 44h34 M27 58h24 M27 72h30"/></g></svg>',
};

/* ------------------------------------------------------------------ palabras */
const ajuAncho = typeof matchMedia === "function" ? matchMedia("(max-width: 860px)") : null;
const ajuAngosto = () => !!(ajuAncho && ajuAncho.matches);
/** ¿Se puede cambiar aquí lo que solo se cambia en la PC? Lo decide el servidor; sin respuesta, por la dirección. */
function ajuLocal() {
  const de = aju.ajustes || state.status || {};
  return typeof de.from_this_pc === "boolean" ? de.from_this_pc : desdeEstaPC();
}
const ajuPuedeCerrar = () => !!(state.status && state.status.can_restart);
const ajuMiles = (n) => (Math.abs(n) > 9999 ? String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ".") : String(n));
/** 90 → «1 minuto y medio». "" si no sale redondo. */
function ajuEnPalabras(s) {
  const parte = (tam, uno, varios, medio) => {
    if (s < tam || s % (tam / 2)) return "";
    const n = Math.floor(s / tam);
    return `${n} ${n === 1 ? uno : varios}${s % tam ? medio : ""}`;
  };
  if (s % 86400 === 0 && s) return parte(86400, "día", "días", "");
  return parte(3600, "hora", "horas", " y media") || (s < 7200 ? parte(60, "minuto", "minutos", " y medio") : "");
}
function ajuValor(a, v) {
  if (a.kind === "bool") return v ? "Sí" : "No";
  if (a.kind === "choice") { const c = (a.choices || []).find((x) => x.value === v); return c ? c.label : String(v); }
  return a.unit ? `${ajuMiles(v)} ${a.unit}` : String(v);
}
/** Lo escrito en una casilla, como número entero; null si no lo es. Admite el punto de los miles. */
function ajuNumero(texto) {
  const t = String(texto).replace(/\s/g, "");
  if (/^\d{1,3}(\.\d{3})+$/.test(t)) return Number(t.replace(/\./g, ""));
  return /^\d{1,9}$/.test(t) ? Number(t) : null;
}
const ajuFila = (clave) => ((aju.ajustes && aju.ajustes.settings) || []).find((a) => a.key === clave);
/** «hoy, 09:14» · «ayer, 08:52» · «19 dic, 17:40». */
function ajuFecha(iso) { const t = cuando(iso); return /^\d\d:\d\d$/.test(t) ? `hoy, ${t}` : t; }
/** «de hoy…», «de ayer…», «del 19 dic…». */
const ajuDe = (t) => `${/^(hoy|ayer)/.test(t) ? "de" : "del"} ${t}`;
/** Hasta dónde llega el historial de una copia. */
function ajuHasta(iso) {
  const t = ajuFecha(iso);
  return t.startsWith("hoy") ? `las ${t.slice(5)}` : t.startsWith("ayer") ? "ayer" : `el ${t.split(",")[0]}`;
}
const ajuMayus = (t) => t.charAt(0).toUpperCase() + t.slice(1);
const ajuTecnico = (html) => `<details class="aju-dt"><summary>Detalles técnicos${icon("chev-down", "ico-sm chev")}</summary>${html}</details>`;
const ajuMal = (html, id) => `<p class="aju-error"${id ? ` id="${id}"` : ""}>${icon("alert", "ico-sm")}<span>${html}</span></p>`;
const ajuReleer = (que, texto = "Volver a probar") => `<button type="button" class="aju-enlace" data-hacer="aju-releer" data-que="${que}">${texto}</button>`;

/* ------------------------------------------------------------------ leer y guardar */
/** Como api(), pero conserva `field` y `technical`: dicen en qué casilla está lo que hay que corregir. */
async function ajuApi(ruta, metodo, cuerpo) {
  let r;
  try {
    r = await fetch(ruta, { method: metodo, headers: { "Content-Type": "application/json" }, ...(cuerpo ? { body: JSON.stringify(cuerpo) } : {}) });
  } catch (_) {
    setBackendReachable(false, "No se pudo contactar con el servidor local.");
    throw new Error("No hay conexión con la aplicación.");
  }
  setBackendReachable(true);
  if (r.ok) return r.json();
  if (r.status === 401) location.href = "/login";
  let d = {};
  try { d = (await r.json()) || {}; } catch (_) {}
  throw Object.assign(new Error(detailToText(d.detail, "La aplicación contestó con un error.")), { status: r.status, field: d.field || null, technical: d.technical || "" });
}
/** Lee algo y lo guarda en aju[clave]. Si falla, lo que ya se sabía se queda. */
async function ajuTraer(clave, ruta) {
  const turno = aju.turnos[clave] = (aju.turnos[clave] || 0) + 1;
  let datos, error = "";
  try { datos = await api(ruta); } catch (e) { error = e.message; }
  if (turno !== aju.turnos[clave]) return;         // se preguntó otra vez, o se guardó, mientras contestaba
  if (!error) aju[clave] = datos;
  else if (aju[clave] === undefined) aju[clave] = null;
  aju.fallo[clave] = error;
}
const AJU_LEER = {
  ajustes: () => ajuTraer("ajustes", "/api/settings").then(ajuPintarGeneral),
  prefs: () => ajuTraer("prefs", "/api/preferences").then(ajuPintarMomento),
  arranque: () => ajuTraer("arranque", "/api/startup").then(ajuPintarMomento),
  acceso: () => ajuTraer("acceso", "/api/access").then(ajuPintarMomento),
  copias: () => loadBackup(),
};
async function loadBackup() {
  await Promise.all([ajuTraer("copias", "/api/backup"), ajuTraer("lista", "/api/backup/copies")]);
  ajuPintarCopias();
  ajuPintarCabecera();
}
acciones["aju-releer"] = (el) => {
  const que = el.dataset.que;
  if (aju[que] === null) aju[que] = undefined;
  if (que === "copias" && aju.lista === null) aju.lista = undefined;
  ajuPintar();
  void AJU_LEER[que]();
};

/** Un cambio detrás de otro: dos a la vez leerían y escribirían config.ini cruzados. Si tarda, `sel` dice «Guardando…». */
function ajuPorTurno(sel, hacer) {
  aju.turno = aju.turno.then(async () => {
    const caja = $(sel), tarda = setTimeout(() => caja.classList.add("guardando"), 500);
    caja.setAttribute("aria-busy", "true");
    try { await hacer(); } catch (_) {} finally {
      clearTimeout(tarda);
      caja.classList.remove("guardando");
      caja.removeAttribute("aria-busy");
    }
  });
  return aju.turno;
}
const ajuGuardar = (clave) => ajuPorTurno(`#aju-f-${clave}`, () => ajuMandar(clave));
async function ajuMandar(clave) {
  const listas = () => Object.keys(aju.borrador).filter((k) => "valor" in aju.borrador[k]);
  if (!listas().includes(clave)) return;
  // Mientras va de camino se puede cambiar otra vez: eso ni se da por guardado ni carga con este error.
  const esElMismo = (k) => aju.borrador[k] === aju.vuelo[k];
  const marcar = (e) => {
    // Al lado de lo que se acaba de escribir, salvo que lo que falla sea otra casilla también sin guardar.
    const donde = e.status === 422 && e.field && aju.borrador[e.field] ? e.field : clave;
    if (esElMismo(donde)) Object.assign(aju.borrador[donde], { error: e.message, tecnico: e.technical || "" });
    return donde;
  };
  let mandadas = listas(), r = null;
  const mandar = () => {
    aju.vuelo = Object.fromEntries(mandadas.map((k) => [k, aju.borrador[k]]));
    return ajuApi("/api/settings", "PUT", { changes: Object.fromEntries(mandadas.map((k) => [k, aju.vuelo[k].valor])) });
  };
  try { r = await mandar(); }
  catch (e) {
    const donde = marcar(e);
    // Lo que falla es otro cambio de antes, que sigue mal: el de ahora no tiene por qué esperarlo.
    if (donde !== clave && mandadas.length > 1) {
      mandadas = [clave];
      try { r = await mandar(); } catch (e2) { marcar(e2); }
    }
  }
  if (r) {
    aju.ajustes = r;
    aju.fallo.ajustes = "";
    aju.turnos.ajustes = (aju.turnos.ajustes || 0) + 1;        // una lectura de antes de guardar ya no vale
    mandadas.filter(esElMismo).forEach((k) => { delete aju.borrador[k]; if (aju.abierto === k) aju.abierto = null; });
    const f = ajuFila(clave);
    decir(f && f.pending ? "Guardado. Se aplica al cerrar y abrir la aplicación." : "Guardado.");
  } else decir(`No se ha guardado. ${(aju.borrador[clave] || {}).error || ""}`);
  aju.vuelo = {};
  ajuPintarGeneral(mandadas);
  if (r && ["host", "port"].some((k) => mandadas.includes(k))) void AJU_LEER.acceso();
  if (!r && (state.view !== "ajustes" || aju.ahora !== "aj-general")) void ajuAvisarAlSalir();
}
/** Se dejó una casilla de número (o se pulsó Intro). */
function ajuConfirmar(clave, texto, aPosta) {
  const a = ajuFila(clave), b = aju.borrador[clave];
  if (!a) return null;
  const n = ajuNumero(texto), va = aju.vuelo[clave];
  if (va && va.valor === n) { aju.borrador[clave] = va; return null; }      // es lo que se está guardando
  if (!va && n === a.value) {
    delete aju.borrador[clave];
    if (aju.abierto === clave) aju.abierto = null;
    ajuPintarGeneral([clave]);
    return null;
  }
  if (b && b.error && b.texto === texto && !aPosta) return null;      // ya se sabe que no vale: no se repite al pasar por encima
  if (n === null) {
    aju.borrador[clave] = { texto, error: "Escribe un número entero, sin letras ni decimales." };
    decir(`No se ha guardado. ${aju.borrador[clave].error}`);
    ajuPintarGeneral([clave]);
    return null;
  }
  aju.borrador[clave] = { texto, valor: n };
  return ajuGuardar(clave);
}
function ajuElegir(clave, valor) {
  const a = ajuFila(clave);
  if (!a || a.locked) return null;
  const va = aju.vuelo[clave];
  if (va && va.valor === valor) { aju.borrador[clave] = va; ajuPintarGeneral([clave]); return null; }
  if (!va && valor === a.value) { delete aju.borrador[clave]; ajuPintarGeneral([clave]); return null; }
  aju.borrador[clave] = { texto: ajuValor(a, valor), valor };
  return ajuGuardar(clave);
}
acciones["aju-elegir"] = (el) => ajuElegir(el.dataset.clave, el.dataset.valor);
acciones["aju-editar"] = (el) => {
  const clave = el.dataset.clave;
  aju.abierto = clave;
  ajuPintarGeneral();
  const i = $(`#aju-i-${clave}`);
  if (i) { i.focus(); i.select(); }
};
acciones["aju-listo"] = (el) => { const c = el.dataset.clave, i = $(`#aju-i-${c}`); void ajuConfirmar(c, i.value, true); };

/* Lo que se escribe, se deja o se enciende dentro de General. */
function ajuSoltar(ev) {
  const i = ev.target, clave = i && i.dataset && i.dataset.ajuNum;
  if (!clave || aju.pintando) return;
  const junto = ev.relatedTarget;                 // al botón de su misma fila: ya lo hace él
  if (junto && junto.dataset && junto.dataset.clave === clave) return;
  void ajuConfirmar(clave, i.value);
}
function ajuTecla(ev) {
  const i = ev.target, clave = i && i.dataset && i.dataset.ajuNum;
  if (!clave) return;
  if (ev.key === "Enter") { ev.preventDefault(); void ajuConfirmar(clave, i.value, true); }
  if (ev.key === "Escape") {
    ev.stopPropagation();
    delete aju.borrador[clave];
    i.value = String((ajuFila(clave) || {}).value);
    if (aju.abierto === clave) aju.abierto = null;
    ajuPintarGeneral([clave]);
  }
}
function ajuCambio(ev) {
  const i = ev.target, d = (i && i.dataset) || {};
  if (d.ajuSi) void ajuElegir(d.ajuSi, i.checked);
  if (d.ajuYa) void ajuAlMomento(d.ajuYa, i.checked, i);
}
$("#aj-general").addEventListener("focusout", ajuSoltar);
$("#aj-general").addEventListener("keydown", ajuTecla);
$("#aj-general").addEventListener("change", ajuCambio);

const ajuAlMomento = (que, valor, casilla) => ajuPorTurno(`#aju-m-${que}`, () => ajuPonerYa(que, valor, casilla));
async function ajuPonerYa(que, valor, casilla) {
  aju.error[que] = "";
  try {
    if (que === "net") aju.prefs = await ajuApi("/api/preferences", "PUT", { changes: { internet_monitor: valor } });
    else aju.arranque = await ajuApi("/api/startup", "PUT", { enabled: valor });
    decir(que === "net" ? (valor ? "Internet se vigila." : "Internet ya no se vigila.") : (valor ? "Se abrirá con Windows." : "Ya no se abrirá con Windows."));
    if (que === "net") void loadInternet();
  } catch (e) {
    aju.error[que] = e.message;
    if (casilla) casilla.checked = !valor;        // el interruptor no se queda diciendo lo que no pasó
    decir(`No se pudo cambiar. ${e.message}`);
  }
  ajuPintarMomento();
}
acciones["aju-corregir-arranque"] = () => ajuAlMomento("pc", true);

/* Lo que queda sin guardar al irse. */
const ajuSinGuardar = () => Object.keys(aju.borrador).filter((k) => aju.borrador[k].error && !aju.borrador[k].ya);
async function ajuAvisarAlSalir() {
  const claves = ajuSinGuardar();
  if (!claves.length || aju.avisando) return;
  aju.avisando = true;
  const cada = claves.map((k) => { const a = ajuFila(k); return `«${a.label}»: escribiste ${aju.borrador[k].texto || "nada"} y no vale. Sigue en ${ajuValor(a, a.value)}.`; });
  const volver = await dialogo({ titulo: claves.length === 1 ? "Hay un cambio sin guardar" : `Hay ${claves.length} cambios sin guardar`,
    texto: `${cada.join("\n")}\n\nSi cancelas, se queda como estaba.`, confirmar: "Volver a corregirlo" });
  aju.avisando = false;
  if (volver) { goToSetting(`aju-f-${claves[0]}`); return; }
  claves.forEach((k) => { delete aju.borrador[k]; });
  ajuPintarGeneral();
}
function ajuEscribiendo() {
  const i = document.activeElement, clave = i && i.dataset && i.dataset.ajuNum, a = clave && ajuFila(clave);
  return !!a && ajuNumero(i.value) !== a.value;
}
window.addEventListener("beforeunload", (ev) => {
  if (aju.cierre || !(ajuSinGuardar().length || ajuEscribiendo())) return;
  ev.preventDefault();
  ev.returnValue = "";
});

/* ------------------------------------------------------------------ General: al momento */
const ajuInterruptor = (nombre, on, dato, fijo) => `<label class="switch-row aju-sw${fijo ? " fijo" : ""}"><input type="checkbox" role="switch" ${dato} aria-label="${esc(nombre)}"${on ? " checked" : ""}${fijo ? " disabled" : ""}><span class="switch" aria-hidden="true"></span><span>${on ? "Sí" : "No"}</span></label>`;
const ajuCab = (titulo, control = "", h = "h3") => `<div class="aju-cab"><${h}>${titulo}</${h}>${control}</div>`;
function ajuHtmlArranque() {
  const a = aju.arranque, t = "Abrir con Windows", mal = aju.error.pc ? ajuMal(`<b>No se pudo cambiar.</b> ${esc(aju.error.pc)}`) : "";
  if (a === undefined) return `${ajuCab(t)}<p>Mirando…</p>`;
  if (a === null) return `${ajuCab(t)}<p>No se sabe: no se pudo mirar. ${ajuReleer("arranque")}</p>`;
  if (!a.supported) return `${ajuCab(t)}<p>${esc(a.detail || "No se puede en esta PC.")}</p>`;
  const i = ajuCab(t, ajuInterruptor(t, a.enabled, 'data-aju-ya="pc"'));
  if (a.enabled && a.stale) return `${i}<p class="aju-ojo">${icon("alert", "ico-sm")}<span>Al iniciar Windows se abriría otra copia de la aplicación, no esta. <button type="button" class="aju-enlace" data-hacer="aju-corregir-arranque">Que se abra esta</button></span></p>${mal}`;
  return `${i}<p>${a.enabled ? "Se abre sola al iniciar sesión en Windows." : "Ahora la abres tú. Mientras está cerrada no se vigila nada."}</p>${mal}`;
}
function ajuHtmlVigilar(suelto) {
  const p = aju.prefs, t = "Vigilar internet", h = suelto ? "h2" : "h3", mal = aju.error.net ? ajuMal(`<b>No se pudo cambiar.</b> ${esc(aju.error.net)}`) : "";
  if (p === undefined) return `${ajuCab(t, "", h)}<p>Mirando…</p>`;
  if (p === null) return `${ajuCab(t, "", h)}<p>No se sabe: no se pudo mirar. ${ajuReleer("prefs")}</p>`;
  return `${ajuCab(t, ajuInterruptor(t, p.internet_monitor, 'data-aju-ya="net"'), h)}<p>${p.internet_monitor ? "Mira la conexión cada 30 segundos y apunta cada corte con su hora." : "No se mira la conexión: si se corta, no quedará apuntado."}${suelto ? " Se aplica al momento." : ""}</p>${mal}`;
}
function ajuHtmlMovil() {
  const a = aju.acceso, cab = ajuCab("Ver desde el móvil"), dir = (u) => `<span class="aju-url">${esc(u)}</span>`;
  if (a === undefined) return `${cab}<p>Mirando la dirección…</p>`;
  if (a === null) return `${cab}<p>No se sabe qué dirección tiene. ${ajuReleer("acceso")}</p>`;
  const luego = a.pending ? `<p class="aju-espera">${icon("clock", "ico-sm")}<span>${esc(a.pending_text || "Cambiará al cerrar y abrir la aplicación.")}${a.next_url ? ` Será ${dir(a.next_url)}` : ""}</span></p>` : "";
  if (a.state === "abierto" && a.url) {
    const otras = (a.other_urls || []).length ? `<p>Si no se abre, prueba con ${a.other_urls.map(dir).join(" o ")}.</p>` : "";
    return `${cab}<p class="aju-dir">${esc(a.url)}</p><p>Escríbela en el navegador del móvil, conectado al Wi‑Fi de casa. ${a.asks_password ? "Te pedirá la contraseña." : "Ahora no pide contraseña."}</p>${otras}${luego}`;
  }
  if (a.state === "falta_abrir") return `${cab}<p>Ya elegiste «Toda la red». Podrás verlo en cuanto cierres y abras la aplicación.</p>${a.next_url ? `<p class="aju-espera">${icon("clock", "ico-sm")}<span>La dirección será ${dir(a.next_url)}</span></p>` : ""}`;
  return `${cab}<p>${esc([a.reason, a.fix].filter(Boolean).join(" "))}${a.state === "sin_direccion" ? ` ${ajuReleer("acceso", "Volver a mirar")}` : ""}</p>${a.technical ? ajuTecnico(`<p>${esc(a.technical)}</p>`) : ""}`;
}
function ajuPintarMomento() {
  const local = ajuLocal();
  if (local) {
    paint($("#aju-m-pc"), ajuHtmlArranque());
    paint($("#aju-m-movil"), ajuHtmlMovil());
    $("#aju-c-pc").classList.toggle("on", !!(aju.arranque && aju.arranque.enabled && !aju.arranque.stale));
    $("#aju-c-movil").classList.toggle("on", !!(aju.acceso && aju.acceso.state === "abierto"));
  } else ajuPintarSolo();
  paint($("#aju-m-net"), ajuHtmlVigilar(!local));
  $("#aju-c-net").classList.toggle("on", !!(aju.prefs && aju.prefs.internet_monitor));
}

/* ------------------------------------------------------------------ General: al cerrar y abrir */
function ajuHtmlControl(a) {
  const b = aju.borrador[a.key], v = b && "valor" in b ? b.valor : a.value;
  if (a.kind === "bool") return ajuInterruptor(a.label, v, `data-aju-si="${esc(a.key)}"`, a.locked);
  if (a.kind === "choice") {
    return `<div class="seg" role="group" aria-label="${esc(a.label)}">${a.choices.map((c) => `<button type="button" data-hacer="aju-elegir" data-clave="${esc(a.key)}" data-valor="${esc(c.value)}" aria-pressed="${c.value === v}"${a.locked ? ' aria-disabled="true"' : ""}>${esc(c.label)}</button>`).join("")}</div>`;
  }
  const eq = a.unit === "segundos" && !(b && b.error) ? ajuEnPalabras(v) : "";
  return `<label class="aju-num"><input type="text" inputmode="numeric" autocomplete="off" maxlength="12" id="aju-i-${esc(a.key)}" data-aju-num="${esc(a.key)}" value="${esc(b ? b.texto : a.value)}" aria-label="${esc(a.label)}${a.unit ? `, en ${esc(a.unit)}` : ""}" aria-describedby="aju-l-${esc(a.key)}${b && b.error ? ` aju-e-${esc(a.key)}` : ""}"${b && b.error ? ' aria-invalid="true"' : ""}${a.locked ? " disabled" : ""}>${a.unit ? `<span>${esc(a.unit)}</span>` : ""}</label>${eq ? `<span class="aju-eq">${eq}</span>` : ""}`;
}
/** Un ajuste. Con `minor`, en pequeño: su valor y un lápiz. */
function ajuHtmlFila(a) {
  const b = aju.borrador[a.key], k = esc(a.key), chico = a.minor && a.kind === "int";
  const editando = chico && !a.locked && (aju.abierto === a.key || !!(b && b.error));
  const ayuda = `<p id="aju-l-${k}">${esc(segunQuienMira(a.help))}${a.limits ? ` <span class="aju-lim">${esc(a.limits)}</span>` : ""}</p>`;
  const espera = a.pending ? `<p class="aju-espera">${icon("clock", "ico-sm")}<span><b>Se aplica al cerrar y abrir.</b> Hasta entonces sigue en ${esc(ajuValor(a, a.running))}.</span></p>` : "";
  const motivo = a.locked ? `<p class="aju-motivo">${icon("lock", "ico-sm")}<span>${esc(a.locked_reason || "No se puede cambiar aquí.")}</span></p>${a.locked_detail ? ajuTecnico(`<p>${esc(a.locked_detail)}</p>`) : ""}` : "";
  const mal = b && b.error ? ajuMal(`${b.ya ? "" : "<b>No se ha guardado.</b> "}${esc(b.error)}${b.ya ? "" : ` Sigue en ${esc(ajuValor(a, a.value))}.`}`, `aju-e-${k}`) + (b.tecnico ? ajuTecnico(`<p>${esc(b.tecnico)}</p>`) : "") : "";
  const texto = `<div class="aju-t"><b>${esc(a.label)}</b>${ayuda}`;
  if (chico && !editando) {
    return `${texto}${espera}${motivo}</div><span class="aju-val">${esc(ajuValor(a, a.value))}</span>${a.locked ? "" : `<button type="button" class="btn-icon" data-hacer="aju-editar" data-clave="${k}" aria-label="Cambiar: ${esc(ajuMinus(a.label))}">${icon("edit", "ico-sm")}</button>`}${mal}`;
  }
  if (chico) return `${texto}${espera}${motivo}</div><div class="aju-ctl">${ajuHtmlControl(a)}</div><button type="button" class="btn-icon" data-hacer="aju-listo" data-clave="${k}" aria-label="Guardar: ${esc(ajuMinus(a.label))}">${icon("check", "ico-sm")}</button>${mal}`;
  return `${texto}${motivo}</div><div class="aju-ctl">${ajuHtmlControl(a)}</div>${espera}${mal}`;
}
const ajuMinus = (t) => String(t).charAt(0).toLowerCase() + String(t).slice(1);
function ajuVecino(grupo) {
  const conCuenta = !!(state.status && state.status.config && state.status.config.auth_enabled);
  const a = { Acceso: conCuenta && ["aj-cuenta", "Cambiar la contraseña"], Avisos: ["aj-avisos", "Elegir dónde llegan, en Notificaciones"],
    Historial: ["aj-copias", ajuLocal() ? "Volver a una copia" : "Ver las copias"] }[grupo];
  return a ? `<button type="button" class="aju-enlace" data-go="settings:${a[0]}">${a[1]}</button>` : "";
}
const ajuIdGrupo = (g) => `aju-g-${esc(g.toLowerCase())}`;
function ajuHtmlGrupo(nombre, ajustes) {
  const li = (a) => `<li id="aju-f-${esc(a.key)}"></li>`, g = ajustes.filter((a) => a.group === nombre), may = g.filter((a) => !a.minor), men = g.filter((a) => a.minor);
  if (!g.length) return "";
  return `<section class="aju-grupo" id="${ajuIdGrupo(nombre)}" aria-label="${esc(nombre)}"><header><h3>${esc(nombre)}</h3>${ajuVecino(nombre)}</header><div>${may.length ? `<ul class="aju-lista">${may.map(li).join("")}</ul>` : ""}${men.length ? `<div class="aju-menores"><ul aria-label="${esc(nombre)}: lo menos habitual">${men.map(li).join("")}</ul></div>` : ""}</div></section>`;
}
/** Se está en la propia PC, pero se entró por su IP: la dirección por la que sí se puede. */
const ajuPorLocal = () => (aju.ajustes || {}).local_url || (state.status || {}).local_url || "";
/** Lo que solo se cambia en la PC, visto desde otro aparato: el valor, sin control, y el motivo una sola vez. */
function ajuHtmlSolo(titulo, detras = "") {
  const d = aju.ajustes || {}, por = ajuPorLocal();
  return `<header><span class="aju-cand">${icon("lock")}</span><div><h2>${esc(titulo)}</h2><p>${esc(d.local_only_reason || AJU_SOLO_PC)}${detras ? ` ${esc(detras)}` : ""}</p>${por ? `<p><a href="${esc(por)}">Entrar por ${esc(por.replace(/^https?:\/\//, ""))}</a></p>` : ""}</div></header>`;
}
function ajuPintarSolo() {
  const a = aju.arranque, si = a === undefined ? "Mirando…" : a === null ? "No se sabe" : !a.supported ? "No disponible" : a.enabled ? "Sí" : "No";
  const filas = [["Abrir con Windows", si], ...((aju.ajustes && aju.ajustes.settings) || []).filter((x) => x.local_only).sort((x, y) => x.minor - y.minor).map((x) => [x.label, `${ajuValor(x, x.value)}${x.pending ? `, al cerrar y abrir. Ahora, ${ajuMinus(ajuValor(x, x.running))}` : ""}`])];
  paint($("#aju-g-acceso"), `${ajuHtmlSolo("Solo desde la PC")}<dl>${filas.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>`);
}
/** El botón de cerrar y abrir o, si desde aquí no se puede, cómo se hace. */
function ajuHtmlCerrar(azul = true) {
  if (ajuPuedeCerrar()) return `<button type="button" class="btn${azul ? " btn-primary" : ""}" data-hacer="aju-cerrar">Cerrar y abrir ahora</button>`;
  return ajuLocal() ? `<p class="aju-mano">${esc(AJU_A_MANO)}</p>` : "";
}
const ajuVuelta = () => (aju.copias && aju.copias.restore) || null;
function ajuPintarCabecera() {
  const n = ((aju.ajustes && aju.ajustes.settings) || []).filter((a) => a.pending).length, v = ajuVuelta(), vuelve = v && v.state === "pendiente";
  const que = [n ? (n === 1 ? "1 cambio guardado espera" : `${n} cambios guardados esperan`) : "", vuelve ? `${n ? "y se volverá" : "Se volverá"} a la copia ${ajuDe(ajuFecha(v.copy_at))}` : ""].filter(Boolean).join(" ");
  const enLaPc = !ajuLocal() ? ". Cierra y abre la aplicación en la PC." : "";
  paint($("#aju-ph"), `<div><h2>Se aplica al cerrar y abrir la aplicación</h2><p>Los cambios se guardan solos.</p></div>${que ? `<div class="aju-pend"><span>${icon("clock", "ico-sm")}<span>${esc(que)}${enLaPc}</span></span>${ajuHtmlCerrar()}</div>` : ""}`);
}
/** General entero. `tocadas`: las filas que acaban de cambiar, que crecen en vez de saltar. */
function ajuPintarGeneral(tocadas) {
  const local = ajuLocal(), d = aju.ajustes, lista = (d && d.settings) || [];
  const dib = (svg) => `<div class="aju-dib h-obj">${svg}</div>`;
  const momento = local
    ? `<section class="aju-ya" aria-labelledby="aju-ya-t"><h2 id="aju-ya-t">Se aplica al momento</h2><div class="aju-tres"><div class="aju-col" id="aju-c-pc">${dib(HILO_OBJ.pc)}<div class="aju-col-t" id="aju-m-pc"></div></div><div class="aju-col" id="aju-c-net">${dib(AJU_DIB.poste)}<div class="aju-col-t" id="aju-m-net"></div></div><div class="aju-col" id="aju-c-movil">${dib(AJU_DIB.movil)}<div class="aju-col-t" id="aju-m-movil"></div></div></div></section>`
    : `<section class="aju-ya" aria-label="Se aplica al momento"><div class="aju-col aju-uno" id="aju-c-net">${dib(AJU_DIB.poste)}<div class="aju-col-t" id="aju-m-net"></div></div></section><section class="panel aju-solo" id="aju-g-acceso" aria-label="Solo desde la PC"></section>`;
  const cuerpo = d ? AJU_GRUPOS.filter((g) => local || g !== "Acceso").map((g) => ajuHtmlGrupo(g, lista)).join("") + AJU_GRUPOS_NUEVOS(lista)
    : d === null ? `<div class="vacio">${icon("alert")}<div><b>No se pudieron leer los ajustes</b><p>${esc(aju.fallo.ajustes || "")}</p><button type="button" class="btn" data-hacer="aju-releer" data-que="ajustes">Volver a probar</button></div></div>`
      : '<div class="vn-skel" role="status" aria-label="Leyendo los ajustes"><i></i><i></i><i></i></div>';
  aju.pintando = true;
  if (paint($("#aj-general"), `${momento}<section class="panel aju-panel"><header class="aju-ph" id="aju-ph"></header>${cuerpo}</section>`)) {
    // Lo de dentro es nuevo: lo que paint() recuerda de esas cajas ya no está puesto.
    Object.keys(state.rendered).forEach((k) => { if (/^aju-(f|m|g|ph)/.test(k)) delete state.rendered[k]; });
  }
  aju.pintando = false;
  ajuPintarMomento();
  ajuPintarCabecera();
  lista.filter((a) => local || a.group !== "Acceso").forEach((a) => {
    const li = $(`#aju-f-${a.key}`), b = aju.borrador[a.key];
    const pon = () => {
      aju.pintando = true;
      li.className = `${a.minor ? "aju-men" : "aju-fila"}${a.pending ? " pend" : ""}${b && b.error ? " mal" : ""}`;
      paint(li, ajuHtmlFila(a));
      aju.pintando = false;
      const lapiz = document.activeElement === li && li.querySelector("[data-hacer='aju-editar']");
      if (lapiz) lapiz.focus({ preventScroll: true });       // la casilla se cerró al guardar: el foco, a su lápiz
    };
    if (tocadas && tocadas.includes(a.key)) crecer([li], pon); else pon();
  });
}
/** Un grupo que el servidor añada y aquí no se conozca se enseña igual, al final. */
const AJU_GRUPOS_NUEVOS = (lista) => [...new Set(lista.map((a) => a.group))].filter((g) => !AJU_GRUPOS.includes(g)).map((g) => ajuHtmlGrupo(g, lista)).join("");

/* ------------------------------------------------------------------ copias de seguridad */
const AJU_TIPO = { diaria: ["Diaria", ""], olvido: ["Antes de olvidar equipos", "trash"], actualizacion: ["Antes de actualizar la aplicación", "download"], antes_de_volver: ["Antes de volver a otra copia", "undo"] };
const AJU_PROBLEMA = { danada: ["Esta copia está dañada y no se puede usar.", "x", "mal"], mas_nueva: ["Esta copia es de una versión más nueva de la aplicación. Actualízala para poder usarla.", "info", "gr"], ocupada: ["Otro programa la tiene abierta y ahora no se puede mirar.", "clock", "gr"] };
const ajuTipo = (c) => AJU_TIPO[c.kind] || ["Copia", ""];
const ajuCuenta = (n) => (n == null ? "No se sabe" : ajuMiles(n));
const ajuMb = (c) => (c.size == null ? "" : mb(c.size));
function ajuNudo(c) {
  const p = c.usable === false && AJU_PROBLEMA[c.state];
  if (p) return `<span class="aju-nudo ${p[2]}">${icon(p[1], "ico-sm")}</span>`;
  return ajuTipo(c)[1] ? `<span class="aju-nudo gr">${icon(ajuTipo(c)[1], "ico-sm")}</span>` : '<span class="aju-nudo"></span>';
}
const ajuProblema = (c) => (c.usable === false ? c.problem || (AJU_PROBLEMA[c.state] || ["No se puede usar."])[0] : "");
const ajuPc = () => `<div class="aju-origen h-obj">${HILO_OBJ.pc}</div>`;
/** Un fallo con su letra pequeña: lo que escribe Windows no ayuda a quien no sabe de esto. */
const ajuFalloCopia = (que, tecnico) => `${ajuMal(`<b>${que}</b> Mira si queda sitio en el disco y prueba otra vez.`)}${ajuTecnico(`<p>${esc(tecnico)}</p>`)}`;

function ajuHtmlCabCopias() {
  const b = aju.copias, v = ajuVuelta(), local = ajuLocal(), azul = !(v && ["hecha", "fallo"].includes(v.state));
  if (v && v.state === "pendiente") return ajuHtmlPendiente(v, local);
  const ultima = b.last ? `La última copia es ${ajuDe(horaDe(b.last.at))}` : "Todavía no hay ninguna copia diaria";
  const ocupada = aju.ocupado === "copia";
  const boton = b.enabled ? `<div class="btn-row"><button type="button" class="btn${azul ? " btn-primary" : ""}${ocupada ? " is-busy" : ""}" data-hacer="aju-copia"${ocupada ? ' aria-disabled="true"' : ""}>${ocupada ? `${icon("spin", "ico-sm")}<span>Haciendo la copia…</span>` : "<span>Hacer una copia ahora</span>"}</button>${b.today ? `<span>Sustituye a la de hoy, <span data-cifra="hoy">${esc(cuando(b.today.at))}</span></span>` : ""}</div>`
    : '<div class="btn-row"><button type="button" class="btn" data-go="settings:aju-f-backup_keep">Volver a encenderlas, en General</button></div>';
  const cuantas = b.keep === 1 ? "se guarda la última" : `se guardan las ${b.keep} últimas`;
  const cada = b.enabled ? `Se hace una al día y ${cuantas}. También hay una antes de cada actualización y antes de olvidar equipos.` : "Las copias están apagadas: no se hace ninguna, tampoco antes de olvidar equipos. Las que ya había siguen aquí.";
  const mal = aju.error.copia ? ajuFalloCopia("No se pudo hacer la copia.", aju.error.copia) : b.last_error ? ajuFalloCopia("La última copia que se intentó no salió bien.", b.last_error) : "";
  const viejo = aju.fallo.copias ? ajuMal(`No se pudo volver a mirar: puede haber cambiado. ${ajuReleer("copias")}`) : "";
  const si = local ? `<div class="aju-si"><h3>Si vuelves a una copia</h3><ul><li>${icon("power", "ico-sm")}<span>Se aplica al cerrar y abrir la aplicación.</span></li><li>${icon("storage", "ico-sm")}<span>Antes se guarda lo que tienes ahora, por si quieres deshacerlo.</span></li><li>${icon("lock", "ico-sm")}<span>La contraseña no cambia: sigue la de ahora.</span></li></ul></div>` : "";
  return `<header class="aju-cc${local ? "" : " sola"}">${ajuPc()}<div class="aju-que"><h2 id="aju-cop-t" tabindex="-1">${esc(ultima)}</h2><p${b.enabled ? ' class="aju-cada"' : ""}>${esc(cada)}</p>${boton}${mal}${viejo}</div>${si}</header>`;
}
function ajuHtmlPendiente(v, local) {
  const n = (aju.lista && aju.lista.now) || {}, h = v.copy_at ? ajuHasta(v.copy_at) : null;
  const filas = [["Equipos", "devices"], ["Con nombre", "named"], ["Reglas", "rules"]].map(([t, k]) =>
    `<tr><th scope="row">${t}</th><td>${ajuCuenta(n[k])}</td><td${n[k] === v[k] || v[k] == null ? "" : ' class="dif"'}>${ajuCuenta(v[k])}</td></tr>`).join("");
  const mal = aju.error.vuelta ? ajuMal(esc(aju.error.vuelta)) : "";
  const botones = local ? `<div class="btn-row">${ajuHtmlCerrar()}<button type="button" class="btn" data-hacer="aju-cancelar">Cancelar</button></div>` : "";
  return `<header class="aju-cc pend">${ajuPc()}<div class="aju-que"><h2 id="aju-cop-t" tabindex="-1">${local ? "Vas a volver" : "Se va a volver"} a la copia ${esc(ajuDe(ajuFecha(v.copy_at)))}</h2><p>Se hará al cerrar y abrir la aplicación${local ? "" : " en la PC"}. Hasta entonces todo sigue como está. La contraseña no cambia.</p>${botones}${mal}</div>
  <div class="aju-cambia"><table><thead><tr><td></td><th scope="col">Ahora</th><th scope="col">Al volver</th></tr></thead><tbody>${filas}<tr><th scope="row">Historial</th><td>hasta ahora</td><td class="dif txt">${h ? `hasta ${esc(h)}` : "No se sabe"}</td></tr></tbody></table><p>Antes se guarda lo que tienes ahora, por si quieres deshacerlo.</p></div></header>`;
}
function ajuHtmlTabla(copias, elegida, local) {
  const fila = (c) => {
    const [tipo, esp] = ajuTipo(c), p = ajuProblema(c), el = c.file === elegida, f = esc(c.file);
    const cl = [el ? "eleg" : "", esp ? "esp" : "", p ? "mala" : ""].filter(Boolean).join(" ");
    const accion = el ? '<span class="tag accent">Al cerrar y abrir</span>'
      : !local ? "" : p ? (c.state === "ocupada" ? ajuReleer("copias", "Volver a mirar") : "")
        : `<button type="button" class="aju-enlace aju-volver" data-hacer="aju-volver" data-copia="${f}" aria-label="Volver a esta: ${esc(ajuFecha(c.at))}"${aju.ocupado ? ' aria-disabled="true"' : ""}>${aju.ocupado === c.file ? "Preparando…" : "Volver a esta"}</button>`;
    const cuentas = p ? "" : `<td>${ajuCuenta(c.devices)}</td><td class="aju-nom">${ajuCuenta(c.named)}</td><td>${ajuCuenta(c.rules)}</td>`;
    return `<tr${cl ? ` class="${cl}"` : ""} data-sitio="${f}"><td class="aju-h">${ajuNudo(c)}</td><th scope="row"${p ? ' colspan="4"' : ""}><b>${esc(ajuMayus(ajuFecha(c.at)))}</b><span>${tipo}</span>${p ? `<p${c.state === "danada" ? ' class="mal"' : ""}>${esc(p)}</p>` : ""}</th>${cuentas}<td class="aju-mb">${esc(ajuMb(c))}</td><td class="aju-ac">${accion}</td></tr>`;
  };
  return `<table class="aju-copias${local ? "" : " sin"}"><colgroup><col class="k-hilo"><col><col class="k-eq"><col class="k-nom"><col class="k-reg"><col class="k-mb"><col class="k-ac"></colgroup><thead><tr><td></td><th scope="col">Copia</th><th scope="col">Equipos</th><th scope="col">Con nombre</th><th scope="col">Reglas</th><th scope="col">Tamaño</th><td></td></tr></thead><tbody>${copias.map(fila).join("")}</tbody></table>`;
}
function ajuHtmlColgadas(copias, elegida, local) {
  return `<ol class="aju-cm">${copias.map((c) => {
    const [tipo, esp] = ajuTipo(c), p = ajuProblema(c), el = c.file === elegida, f = esc(c.file);
    const accion = el ? '<span class="tag accent">Al cerrar y abrir</span>' : !local ? "" : p ? (c.state === "ocupada" ? ajuReleer("copias", "Volver a mirar") : "")
      : `<button type="button" class="aju-enlace" data-hacer="aju-volver" data-copia="${f}" aria-label="Volver a esta: ${esc(ajuFecha(c.at))}">${aju.ocupado === c.file ? "Preparando…" : "Volver a esta"}</button>`;
    return `<li class="${esp ? "esp" : ""}${el ? " eleg" : ""}" data-sitio="${f}">${ajuNudo(c)}<div><b>${esc(ajuMayus(ajuFecha(c.at)))}</b><span class="aju-tp">${tipo}</span><p${c.state === "danada" ? ' class="mal"' : ""}>${p ? esc(p) : `${plural(c.devices, "equipo", "equipos")}, ${ajuCuenta(c.named)} con nombre, ${plural(c.rules, "regla", "reglas")}`}</p>${accion}</div><span class="aju-mb">${esc(ajuMb(c))}</span></li>`;
  }).join("")}</ol>`;
}
function ajuHtmlTecnico() {
  const b = aju.copias || {};
  return `<details class="aju-tec"><summary>Detalles técnicos${icon("chev-down", "ico-sm chev")}</summary><p>Las copias están en la carpeta <b>backups</b>, junto a la base${b.directory ? `: <span class="aju-url">${esc(b.directory)}</span>` : ""}. Para poner una a mano: cierra la aplicación, pon la copia en lugar de <b>lanmanager.db</b> (borrando sus archivos <b>-wal</b> y <b>-shm</b>) y vuelve a abrirla.</p></details>`;
}
/* ---- Estados sueltos: ninguna, hecha y no se pudo. Un dibujo, lo que pasó y qué se puede hacer. ---- */
const ajuHiloEst = (pc, copia, tramo, alt) => `<div class="hilo hilo-libre" role="img" aria-label="${esc(alt)}"><div class="h-obj izq">${HILO_OBJ.pc}${hiloPie(pc)}</div>${tramo}${copia}</div>`;
const ajuNodoCopia = (n) => `<div class="h-obj">${HILO_OBJ.equipo}<span class="h-ico">${icon("storage")}</span>${hiloPie(n)}</div>`;
function ajuHtmlEstado(h, dibujo, texto, botones) {
  return `<section class="aju-est" aria-labelledby="aju-est-t">${dibujo}<div class="aju-est-t"><h2 id="aju-est-t" tabindex="-1">${esc(h)}</h2>${texto}${aju.error.vuelta ? ajuMal(esc(aju.error.vuelta)) : ""}${botones ? `<div class="btn-row">${botones}</div>` : ""}</div></section>`;
}
function ajuHtmlNinguna(b) {
  const pc = { nombre: ajuLocal() ? "Esta PC" : "La PC", detalle: "Lo que tienes hoy" }, ocupada = aju.ocupado === "copia";
  const hueco = `<div class="h-obj aju-hueco"><svg viewBox="0 0 116 132" aria-hidden="true"><path d="M22 36h72a8 8 0 0 1 8 8v56a8 8 0 0 1-8 8H22a8 8 0 0 1-8-8V44a8 8 0 0 1 8-8z"/></svg>${hiloPie({ nombre: "Tu primera copia", detalle: "Aún no está hecha" })}</div>`;
  const dibujo = ajuHiloEst(pc, hueco, hiloTramo("ok"), "La PC y el sitio, aún vacío, de la primera copia.");
  if (!b.enabled) {
    return ajuHtmlEstado("Las copias están apagadas", dibujo, "<p>No hay ninguna guardada y no se hará ninguna. Si algo sale mal, los nombres, las reglas y el historial se pierden.</p>",
      '<button type="button" class="btn btn-primary" data-go="settings:aju-f-backup_keep">Encenderlas, en General</button>');
  }
  const mal = aju.error.copia || b.last_error;
  return ajuHtmlEstado("Todavía no hay ninguna copia", dibujo, `<p>La primera se hace a los pocos minutos de abrir la aplicación. Guarda los nombres que pusiste, las reglas y el historial.</p>${mal ? ajuFalloCopia("La copia que se intentó no salió bien.", mal) : ""}`,
    `<button type="button" class="btn btn-primary${ocupada ? " is-busy" : ""}" data-hacer="aju-copia"${ocupada ? ' aria-disabled="true"' : ""}>${ocupada ? `${icon("spin", "ico-sm")}<span>Haciendo la copia…</span>` : "<span>Hacer una copia ahora</span>"}</button>`);
}
function ajuHtmlHecha(v) {
  const cual = ajuFecha(v.copy_at), local = ajuLocal(), pc = local ? "Esta PC" : "La PC";
  const antes = v.previous_damaged ? "Lo que había estaba dañado: quedó guardado aparte, pero no sirve para deshacer esto."
    : v.undo_file ? "Lo que tenías hasta entonces quedó guardado como «Antes de volver a otra copia»."
      : v.previous ? "Lo que tenías hasta entonces ya no está guardado, así que no se puede deshacer." : "No había nada antes, así que no hay nada que deshacer.";
  const cuenta = v.account_lost ? `<p class="aju-ojo">${icon("alert", "ico-sm")}<span><b>La cuenta que tenías no se pudo recuperar.</b> Estaba en la parte dañada: vale la que crees ahora desde ${local ? "esta" : "la"} PC.</span></p>` : "";
  const dibujo = ajuHiloEst({ nombre: pc, detalle: "Como estaba ese día", estado: "ok" }, ajuNodoCopia({ nombre: `Copia ${ajuDe(cual)}`, detalle: v.devices == null ? "" : `${plural(v.devices, "equipo", "equipos")}, ${ajuCuenta(v.named)} con nombre` }), hiloTramo("ok"), `La PC está como en la copia ${ajuDe(cual)}.`);
  const cu = v.applied_at ? `Se hizo ${horaDe(v.applied_at)}. ` : "";
  return ajuHtmlEstado(`Has vuelto a la copia ${ajuDe(cual)}`, dibujo, `<p>${esc(cu)}${v.account_lost ? "" : "La contraseña es la misma de antes. "}${esc(antes)}</p>${cuenta}`,
    local ? `${v.undo_file ? '<button type="button" class="btn" data-hacer="aju-deshacer">Deshacer y volver a lo que tenías</button>' : ""}<button type="button" class="btn" data-hacer="aju-quitar-aviso">Entendido</button>` : "");
}
function ajuHtmlFallida(v) {
  const cual = ajuFecha(v.copy_at), local = ajuLocal(), pc = local ? "Esta PC" : "La PC";
  const dibujo = ajuHiloEst({ nombre: pc, detalle: "Sigue como hoy: no cambió nada" }, ajuNodoCopia({ nombre: `Copia ${ajuDe(cual)}`, detalle: v.copy_exists ? "Sigue guardada" : "Ya no está" }), hiloTramo("roto", "No se hizo"), "La copia no llegó a la PC: no ha cambiado nada.");
  const de = v.copy_exists ? (ajuPuedeCerrar() ? "La aplicación se cerrará y se abrirá sola." : "") : "Esa copia ya no está: elige otra de la lista.";
  return ajuHtmlEstado(`No se pudo volver a la copia ${ajuDe(cual)}`, dibujo, `<p>${esc(segunQuienMira(v.error || "No se sabe por qué. No ha cambiado nada."))} ${esc(local ? de : "")}</p>`,
    local ? `${v.copy_exists ? `<button type="button" class="btn btn-primary" data-hacer="aju-reintentar">Intentarlo de nuevo</button>` : ""}<button type="button" class="btn" data-hacer="aju-quitar-aviso">Elegir otra copia</button>` : "");
}
function ajuHtmlCopias() {
  const b = aju.copias, l = aju.lista, local = ajuLocal(), angosto = ajuAngosto();
  if (b === undefined || (b && l === undefined)) return `<section class="aju-cop"><header class="aju-cc sola">${ajuPc()}<div class="aju-que"><h2 id="aju-cop-t" tabindex="-1">Leyendo las copias…</h2></div></header><div class="vn-skel" aria-hidden="true"><i></i><i></i><i></i></div></section>`;
  if (b === null) return `<section class="panel"><div class="vacio">${icon("alert")}<div><b>No se pudo leer el estado de las copias</b><p>Las que ya estén hechas siguen en su sitio.</p><button type="button" class="btn" data-hacer="aju-releer" data-que="copias">Volver a probar</button>${ajuTecnico(`<p>${esc(aju.fallo.copias || "")}</p>`)}</div></div></section>`;
  const v = ajuVuelta(), copias = (l && l.copies) || [], elegida = v && v.state === "pendiente" ? v.file : null;
  const suelto = v && v.state === "hecha" ? ajuHtmlHecha(v) : v && v.state === "fallo" ? ajuHtmlFallida(v) : "";
  if (l && !copias.length && !v) return `${ajuHtmlNinguna(b)}${ajuHtmlTecnicoSuelto()}`;
  const sinLista = l ? "" : `<div class="vacio">${icon("alert")}<div><b>No se pudo leer la lista de copias</b><p>Las que ya estén hechas siguen en su sitio.</p><button type="button" class="btn" data-hacer="aju-releer" data-que="copias">Volver a probar</button>${ajuTecnico(`<p>${esc(aju.fallo.lista || "")}</p>`)}</div></div>`;
  const solo = local ? "" : `<section class="panel aju-solo sin" aria-label="Solo desde la PC">${ajuPorLocal() ? ajuHtmlSolo("Para volver a una copia, entra por la dirección de esta PC") : ajuHtmlSolo("Para volver a una copia, ve a la PC", "Así nadie que sepa la contraseña puede volver atrás desde un móvil.")}</section>`;
  if (angosto) {
    return `${suelto}<section class="aju-cop movil">${ajuHtmlCabCopias()}</section>${solo}${sinLista ? `<section class="panel">${sinLista}</section>` : ajuHtmlColgadas(copias, elegida, local)}${ajuHtmlTecnicoSuelto()}`;
  }
  return `${suelto}${solo}<section class="aju-cop" aria-labelledby="aju-cop-t">${ajuHtmlCabCopias()}${sinLista || ajuHtmlTabla(copias, elegida, local)}${ajuHtmlTecnico()}</section>`;
}
const ajuHtmlTecnicoSuelto = () => `<div class="aju-tec-solo">${ajuHtmlTecnico()}</div>`;
function ajuPintarCopias() {
  const caja = $("#aj-copias"), abierto = caja.querySelector(".aju-tec[open]");
  if (pintarVivo(caja, ajuHtmlCopias()) && abierto) { const d = caja.querySelector(".aju-tec"); if (d) d.open = true; }
}
/** Lleva la vista y el foco a lo que acaba de cambiar arriba, que con la lista larga no se ve. */
function ajuLlevar(sel) {
  const h = $(sel);
  if (!h) return;
  h.scrollIntoView({ block: "center", behavior: sinMovimiento() ? "auto" : "smooth" });
  h.focus({ preventScroll: true });
}
acciones["aju-copia"] = async () => {
  if (aju.ocupado) return;
  aju.ocupado = "copia"; aju.error.copia = "";
  ajuPintarCopias();
  try {
    aju.copias = await api("/api/backup", { method: "POST" });
    aju.fallo.copias = "";
    toast("Copia de seguridad hecha", "good");
  } catch (e) {
    aju.error.copia = e.message;
    decir(`No se pudo hacer la copia. ${e.message}`);
  }
  await ajuTraer("lista", "/api/backup/copies");
  aju.ocupado = "";
  ajuPintarCopias();
};
/** Pide la vuelta a `file`. true si quedó preparada. */
async function ajuPrepararVuelta(file) {
  aju.ocupado = file; aju.error.vuelta = "";
  ajuPintarCopias();
  let bien = false;
  try { aju.copias = await ajuApi("/api/backup/restore", "POST", { file }); bien = true; }
  catch (e) { aju.error.vuelta = e.message; }
  await ajuTraer("lista", "/api/backup/copies");
  aju.ocupado = "";
  ajuPintarCopias();
  ajuPintarCabecera();
  if (!bien) { toast(`No se puede volver a esa copia: ${aju.error.vuelta}`, "bad"); aju.error.vuelta = ""; }
  return bien;
}
acciones["aju-volver"] = async (el) => {
  if (aju.ocupado || !(await ajuPrepararVuelta(el.dataset.copia))) return;
  ajuLlevar("#aju-cop-t");
  decir("Elegida. Se hará al cerrar y abrir la aplicación.");
};
async function ajuQuitarVuelta() {
  aju.error.vuelta = "";
  try { aju.copias = await ajuApi("/api/backup/restore", "DELETE"); }
  catch (e) { aju.error.vuelta = `No se pudo cancelar. ${e.message}`; decir(aju.error.vuelta); }
  ajuPintarCopias();
  ajuPintarCabecera();
  ajuLlevar(aju.error.vuelta ? "#aju-est-t" : "#aju-cop-t");
}
acciones["aju-cancelar"] = async () => { await ajuQuitarVuelta(); if (!aju.error.vuelta) decir("Cancelado: no se vuelve a ninguna copia."); };
acciones["aju-quitar-aviso"] = ajuQuitarVuelta;
/** Deshacer, o probar otra vez: elegir la copia y cerrar y abrir, con una sola pregunta. */
async function ajuVolverYa(file, titulo, texto, boton) {
  if (!ajuPuedeCerrar()) { if (await ajuPrepararVuelta(file)) ajuLlevar("#aju-cop-t"); return; }
  if (!(await dialogo({ titulo, texto, confirmar: boton }))) return;
  if (await ajuPrepararVuelta(file)) await ajuCerrarYAbrir(true);
}
acciones["aju-deshacer"] = () => { const v = ajuVuelta(); return ajuVolverYa(v.undo_file, "¿Deshacer y volver a lo que tenías?", `Lo que hayas cambiado desde entonces se guarda aparte. ${AJU_QUE_PASA}`, "Deshacer"); };
acciones["aju-reintentar"] = () => { const v = ajuVuelta(); return ajuVolverYa(v.file, `¿Volver a la copia ${ajuDe(ajuFecha(v.copy_at))}?`, `Antes se guarda lo que tienes ahora. ${AJU_QUE_PASA}`, "Intentarlo de nuevo"); };

/* ------------------------------------------------------------------ cerrar y abrir */
const AJU_QUE_PASA = "La aplicación se cierra y se abre sola. Tarda entre unos segundos y tres minutos, según la PC, y mientras tanto no se vigila nada. Esta página espera y se vuelve a cargar sola.";
const AJU_PASOS = [["prepara", "Se prepara la aplicación nueva"], ["cierra", "Se cierra la de ahora"], ["abre", "Se abre la nueva"], ["carga", "Se vuelve a cargar esta página"]];
const AJU_CADA = 1500;
const AJU_CADA_OTRA = 5000;
/* Un solo reloj, aunque se pulse «Ya la abrí» varias veces. */
const ajuLuego = (ms) => { clearTimeout(aju.sondeo); aju.sondeo = setTimeout(ajuSondear, ms); };
acciones["aju-cerrar"] = () => ajuCerrarYAbrir(false);
async function ajuCerrarYAbrir(confirmado) {
  if (aju.cierre) return;
  await aju.turno;                                  // lo último que se cambió, guardado antes de cerrar
  if (!confirmado) {
    const f = ["host", "port"].map(ajuFila).filter((a) => a && a.pending), v = ajuVuelta(), sin = ajuSinGuardar();
    const texto = [v && v.state === "pendiente" ? `Se vuelve a la copia ${ajuDe(ajuFecha(v.copy_at))}. Antes se guarda lo que tienes ahora.` : "", AJU_QUE_PASA,
      f.length ? "Como cambia la dirección del panel, puede que se abra en otra pestaña." : "",
      sin.length ? `No se aplicará lo que no se pudo guardar: ${sin.map((k) => `«${ajuFila(k).label}»`).join(", ")}.` : ""].filter(Boolean).join("\n\n");
    if (!(await dialogo({ titulo: "¿Cerrar y abrir la aplicación ahora?", texto, confirmar: "Cerrar y abrir ahora" }))) return;
  }
  aju.cierre = { fase: "prepara", desde: Date.now() };
  ajuPintarCierre();
  ajuFoco("#aju-cierre-t");
  decir("Cerrando y abriendo la aplicación. Esta página espera.");
  let r;
  try { r = await ajuApi("/api/restart", "POST"); }
  catch (e) {
    if (!e.status && state.status && state.status.run_id) {      // no contestó nadie: no se sabe si llegó a cerrarse, así que se mira
      Object.assign(aju.cierre, { fase: "cierra", run: state.status.run_id, limite: 30000 });
      ajuPintarCierre();
      ajuLuego(AJU_CADA);
      return;
    }
    Object.assign(aju.cierre, { fase: "fallo", texto: e.message, tecnico: e.technical, mano: e.status === 500 || !ajuPuedeCerrar(), campo: ajuFila(e.field) ? e.field : null });
    if (aju.cierre.campo) { const a = ajuFila(e.field); aju.borrador[e.field] = { texto: ajuValor(a, a.value), valor: a.value, error: e.message, ya: true }; }
    decir(`No se pudo cerrar y abrir. ${e.message}`);
    ajuPintarCierre();
    ajuFoco("#aju-cierre-t");
    return;
  }
  Object.assign(aju.cierre, { run: r.run_id, url: r.url, misma: r.same_address, limite: (r.wait_seconds || 180) * 1000 });
  if (!r.same_address) {                            // otra dirección: desde aquí solo se puede ver si la de siempre no se cierra
    aju.cierre.fase = "otra";
    decir("La aplicación cambia de dirección y se abre en otra pestaña.");
    ajuPintarCierre();
    ajuFoco("#aju-cierre-t");
    ajuLuego(AJU_CADA_OTRA);
    return;
  }
  aju.cierre.fase = "cierra";
  ajuPintarCierre();
  ajuLuego(AJU_CADA);
}
const ajuFoco = (sel) => { const n = $(sel); if (n) n.focus({ preventScroll: true }); };
/** ¿Ya contesta la aplicación nueva? Lo dice su identificador, no que conteste algo. */
async function ajuSondear() {
  const c = aju.cierre;
  if (!c || !c.run) return;
  let st = null, codigo = 0;
  try {
    const r = await fetch("/api/status", { cache: "no-store", ...(typeof AbortSignal !== "undefined" && AbortSignal.timeout ? { signal: AbortSignal.timeout(5000) } : {}) });
    codigo = r.status;
    if (r.ok) st = await r.json();
  } catch (_) { /* cerrada: es lo que se espera */ }
  if (aju.cierre !== c) return;
  if (codigo === 401 || (st && st.run_id && st.run_id !== c.run)) {      // 401: es la nueva, y pide entrar
    c.fase = "carga";
    decir("La aplicación ya está abierta. Se vuelve a cargar esta página.");
    ajuPintarCierre();
    setTimeout(() => location.reload(), sinMovimiento() ? 0 : 700);
    return;
  }
  const pasado = Date.now() - c.desde;
  if (c.fase === "otra" && (!st || pasado <= c.limite)) {
    if (pasado <= c.limite) ajuLuego(AJU_CADA_OTRA);
    return;
  }
  if (pasado > c.limite) {
    const nueva = st ? "sigue" : "tarda";            // contesta la de siempre: no llegó a cerrarse
    if (c.fase !== nueva) {
      c.fase = nueva;
      decir(st ? "La aplicación no se ha cerrado." : "La aplicación no ha vuelto a abrirse.");
      ajuPintarCierre();
      ajuFoco("#aju-cierre-t");
    }
  } else {
    if (!st && c.fase === "cierra") { c.fase = "abre"; decir("La aplicación se ha cerrado. Se está abriendo la nueva."); }
    ajuPintarCierre();
  }
  if (c.fase !== "sigue") ajuLuego(pasado > c.limite ? 5000 : AJU_CADA);
}
acciones["aju-probar-ya"] = () => { decir("Mirando si ya está abierta."); return ajuSondear(); };
acciones["aju-dejar-cierre"] = () => {
  const campo = aju.cierre && aju.cierre.campo;
  aju.cierre = null;
  ajuPintarCierre();
  ajuPintar();
  void ajuCargar();
  void loadBackup();
  ajuIr(campo ? `aju-f-${campo}` : aju.ahora);
};
/** La espera ocupa todo Ajustes: detrás no hay aplicación a la que cambiarle nada. */
function ajuPintarCierre() {
  const c = aju.cierre, caja = $("#aju-cierre");
  caja.hidden = !c;
  $("#view-ajustes .settings").classList.toggle("aju-fuera", !!c);
  document.body.classList.toggle("aju-cerrando", !!c && state.view === "ajustes" && !["fallo", "sigue"].includes(c.fase));
  if (!c) { paint(caja, ""); return; }
  const i = AJU_PASOS.findIndex(([k]) => k === c.fase), espera = i >= 0;
  const h = (t) => `<h2 id="aju-cierre-t" tabindex="-1">${t}</h2>`;
  const dejar = (t = "Volver a Ajustes", azul = "") => `<button type="button" class="btn${azul}" data-hacer="aju-dejar-cierre">${t}</button>`;
  const cuerpo = espera ? `${h("Cerrando y abriendo la aplicación")}<p>Mientras tanto no se vigila nada. Esta página espera y se vuelve a cargar sola.</p><ol class="aju-pasos" id="aju-pasos"></ol><p class="aju-van" id="aju-van"></p>`
    : c.fase === "otra" ? `${h("El panel se abre en otra pestaña")}<p>Has cambiado la dirección del panel. En cuanto la aplicación se abra, sale sola en una pestaña nueva; esta ya puedes cerrarla.</p><p>Si en un minuto no aparece, ábrela tú:</p><div class="btn-row"><a class="btn btn-primary" href="${esc(c.url)}" target="_blank" rel="noopener">Abrir ${esc(String(c.url).replace(/^https?:\/\/|\/$/g, ""))}</a></div>`
      : c.fase === "tarda" ? `${h("La aplicación no ha vuelto a abrirse")}<p>${c.limite < 60000 ? "No contesta." : `Han pasado más de ${plural(Math.round(c.limite / 60000), "minuto", "minutos")}.`} Ábrela tú, como siempre. Lo que cambiaste está guardado y esta página se vuelve a cargar en cuanto conteste.</p><div class="btn-row"><button type="button" class="btn btn-primary" data-hacer="aju-probar-ya">Ya la abrí</button></div>`
        : c.fase === "sigue" ? `${h("La aplicación no se ha cerrado")}<p>Sigue abierta como estaba y tus cambios siguen guardados. ${esc(AJU_A_MANO)}</p><div class="btn-row">${dejar()}</div>`
          : `${h("No se pudo cerrar y abrir")}<p>${esc(c.texto || "")}</p><p>${c.mano ? `Tus cambios siguen guardados. ${esc(AJU_A_MANO)}` : "La aplicación sigue abierta y tus cambios siguen guardados."}</p>${c.tecnico ? ajuTecnico(`<p>${esc(c.tecnico)}</p>`) : ""}<div class="btn-row">${dejar(c.campo ? "Corregirlo" : undefined, c.campo ? " btn-primary" : "")}</div>`;
  const dibujo = `<div class="hilo hilo-libre" aria-hidden="true"><div class="h-obj izq">${HILO_OBJ.pc}${hiloPie({ nombre: "La aplicación", detalle: "Abierta" })}</div><div class="aju-tr">${hiloTramo("nd")}<div class="aju-tr-ok">${hiloTramo("ok")}</div></div><div class="h-obj">${hiloPagina("ok")}${hiloPie({ nombre: "Esta página", detalle: "Esperando" })}</div></div>`;
  // El dibujo se queda puesto mientras se espera: así la línea se recoge y vuelve en vez de saltar.
  if (paint(caja, `${dibujo}<div class="aju-est-t">${cuerpo}</div>`)) ["aju-pasos", "aju-van"].forEach((k) => delete state.rendered[k]);
  ["prepara", "cierra", "abre", "carga"].forEach((k) => caja.classList.toggle(`f-${k}`, k === c.fase));
  caja.classList.toggle("sin-linea", ["abre", "otra", "tarda"].includes(c.fase));
  const pie = caja.querySelectorAll(".h-pie > span");
  if (pie.length === 2) {
    pie[0].textContent = { abre: "Cerrada", tarda: "No contesta", carga: "Abierta otra vez", otra: "En otra dirección" }[c.fase] || "Abierta";
    pie[1].textContent = espera || c.fase === "tarda" ? "Esperando" : c.fase === "otra" ? "Ya puedes cerrarla" : "Abierta";
  }
  if (!espera) return;
  paint($("#aju-pasos"), AJU_PASOS.map(([, t], n) => {
    const [ico, clase, voz] = n < i ? ["check", "ya", "hecho"] : n === i ? ["spin", "en", "en marcha"] : ["", "", "después"];
    return `<li class="${clase}"${n === i ? ' aria-current="step"' : ""}>${ico ? icon(ico, "ico-sm") : '<i class="aju-punto" aria-hidden="true"></i>'}<span>${t}<span class="sr-only">, ${voz}</span></span></li>`;
  }).join(""));
  const s = Math.round((Date.now() - c.desde) / 1000);
  paint($("#aju-van"), s < 3 ? "" : `Van ${s} segundos.${s > 60 ? " Está tardando más de lo normal; se sigue esperando." : ""}`);
}

/* ------------------------------------------------------------------ apartados: uno cada vez */
const AJU_PANELES = "#view-ajustes .settings-body > section";
const ajuNombre = (id) => { const a = $(`#settings-nav > a[href="#${id}"]`); return a ? segunQuienMira(a.textContent.trim()) : ""; };
/** Los que se pueden abrir ahora mismo: «Cuenta» no sale si no hay contraseña. */
const ajuApartados = () => $$("#settings-nav > a").filter((a) => !a.hidden).map((a) => [a.getAttribute("href").slice(1), segunQuienMira(a.textContent.trim())]);
/** En el teléfono no cabe el índice: los demás apartados van en una fila que se despliega y nombra tres. */
function ajuHtmlOtros(apartados, actual) {
  const otros = apartados.filter(([id]) => id !== actual);
  if (!otros.length) return "";
  const antes = ["aj-general", "aj-avisos", "aj-cuenta", "aj-copias"], nombra = antes.map((id) => otros.find(([x]) => x === id)).filter(Boolean).slice(0, 3).map(([, t]) => t), resto = otros.length - nombra.length;
  return `<details class="panel aju-otros"><summary><span><b>Otros ajustes</b><span>${esc(nombra.join(", "))}${resto > 0 ? ` y ${resto} más` : ""}</span></span>${icon("chev-down", "chev")}</summary><nav aria-label="Otros apartados de Ajustes">${otros.map(([id, t]) => `<button type="button" data-go="settings:${esc(id)}">${esc(t)}</button>`).join("")}</nav></details>`;
}
function ajuMostrar(id) {
  const caja = $(`#${id}`);
  aju.quiere = null;
  if (!caja || caja.hidden) { aju.quiere = id; id = "aj-general"; }     // «Cuenta» nace oculta hasta saber si hay contraseña
  const deja = aju.ahora;
  aju.ahora = id;
  try { sessionStorage.setItem("aju-apartado", aju.quiere || id); } catch (_) {}
  $$(AJU_PANELES).forEach((s) => s.classList.toggle("aju-fuera", s.id !== id));
  $$("#settings-nav > a").forEach((a) => {
    const es = a.getAttribute("href") === `#${id}`;
    a.classList.toggle("is-current", es);
    if (es) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
  });
  $("#settings-nav .aju-sub").classList.toggle("aju-fuera", id !== "aj-general");
  const plegado = $(`#${id} > details.limits`);
  if (plegado) plegado.open = true;                 // solo en su pantalla, plegado sería una pantalla vacía
  paint($("#aju-otros"), ajuHtmlOtros(ajuApartados(), id));
  ajuTitulo();
  if (deja === "aj-general" && id !== deja) void ajuAvisarAlSalir();
}
/** En el teléfono el título es el del apartado: el índice no se ve. */
function ajuTitulo() { if (state.view === "ajustes") $("#page-title").textContent = (ajuAngosto() && ajuNombre(aju.ahora)) || "Ajustes"; }
/** Abre el apartado de `id` (él mismo, uno de sus grupos o una de sus filas) y deja ahí el foco. */
function ajuIr(id) {
  const el = document.getElementById(id), suyo = el && el.closest(AJU_PANELES);
  ajuMostrar(id.startsWith("aj-") ? id : (suyo && suyo.id) || "aj-general");
  const dentro = !id.startsWith("aj-") && el;
  if (!dentro) { window.scrollTo(0, 0); ajuFocoEn($(`#${aju.ahora}`)); return; }
  el.scrollIntoView({ behavior: sinMovimiento() ? "auto" : "smooth", block: id.startsWith("aju-f-") ? "center" : "start" });
  ajuFocoEn(el.querySelector("input:not([disabled]), .seg button") || el);
}
function ajuFocoEn(n) { if (!n) return; if (!/^(INPUT|BUTTON|A)$/.test(n.tagName || "")) n.setAttribute("tabindex", "-1"); n.focus({ preventScroll: true }); }

function ajuCargar() { return Promise.all([AJU_LEER.ajustes(), AJU_LEER.prefs(), AJU_LEER.arranque(), AJU_LEER.acceso()]); }
function ajuPintar() {
  if (aju.cierre) return;
  if (aju.quiere && !$(`#${aju.quiere}`).hidden) ajuMostrar(aju.quiere);
  paint($("#aju-otros"), ajuHtmlOtros(ajuApartados(), aju.ahora));
  ajuPintarGeneral();
  ajuPintarCopias();
}
if (ajuAncho && ajuAncho.addEventListener) ajuAncho.addEventListener("change", () => { ajuTitulo(); if (state.view === "ajustes") ajuPintar(); });
registrarVista("ajustes", {
  sub: () => "",
  pintar: ajuPintar,
  entrar: () => {
    try { aju.ahora = sessionStorage.getItem("aju-apartado") || aju.ahora; } catch (_) {}
    ajuMostrar(aju.ahora);
    if (!aju.cierre) void ajuCargar(); else ajuPintarCierre();
  },
  // En las demás pantallas «sin conexión» sí es un aviso: lo que enseñan puede ser viejo.
  salir: () => { document.body.classList.remove("aju-cerrando"); return ajuAvisarAlSalir(); },
});
