/* revisar.js: Revisar uno tras otro los equipos de esta semana. Cuelga de Dispositivos.
   Un equipo por pantalla: sus pistas a un lado y la pregunta al otro. Al elegir se guarda en el momento y pasa al
   siguiente; si no se pudo guardar, se queda donde estaba, con lo escrito y el motivo.
   La cola se arma al entrar y no se reordena sola: lo que cambie por otro lado se quita o se añade al final. */
"use strict";

const REV_RESP = {
  mio: { ico: "user", texto: "Es mío", ultimo: "marcado como tuyo", uno: "tuyo", varios: "tuyos" },
  casa: { ico: "home", texto: "De casa", ultimo: "marcado de casa", uno: "de casa", varios: "de casa" },
  visita: { ico: "user-plus", texto: "Visita", ultimo: "marcado de visita", uno: "de visita", varios: "de visita" },
  desconocido: { ico: "alert", texto: "No lo conozco", ultimo: "marcado como que no lo conoces", uno: "que no conoces", varios: "que no conoces" },
};
const REV_ORDEN = Object.keys(REV_RESP);
const REV_SALTO = "salto", REV_DIAS = 7, REV_ICONOS = 24, REV_PUNTOS = 80, REV_PUNTOS_MOVIL = 30;
const REV_NOMBRE = { camera: "Cámara", console: "Consola", printer: "Impresora", network: "Equipo de red", tv: "Tele", speaker: "Altavoz",
  mobile: "Móvil", computer: "PC", storage: "Disco de red", iot: "Aparato de casa", unknown: "Equipo" };

const rev = {
  cola: [], pos: 0, dicho: new Map(), pila: [], lineas: new Map(),
  nombre: "", dueno: "", de: null,      // lo escrito y de qué equipo es
  borrador: new Map(),                  // lo escrito en los que se dejaron sin contestar
  guardando: "", error: null,           // error: {texto, hacer, id}: id es el equipo que estaba delante
  paso: null, vuelta: false,            // equipo al que se dijo «No lo conozco»; vuelta: se abrió desde el final
  leyendo: false,
};
const revPendientes = () => state.devices.filter(porRevisar)
  .sort((a, b) => Number(!!b.online) - Number(!!a.online) || (toDate(b.last_seen) || 0) - (toDate(a.last_seen) || 0) || a.id - b.id).map((d) => d.id);
const revActual = () => state.byId.get(rev.paso != null ? rev.paso : rev.cola[rev.pos]) || null;
const revAcabada = () => rev.pos >= rev.cola.length;

function revEmpezar(ids) {
  Object.assign(rev, { cola: ids, pos: 0, dicho: new Map(), pila: [], guardando: "", error: null, paso: null, vuelta: false, de: null });
  rev.lineas.clear(); rev.borrador.clear();
}
/* Lo que pasó por otro lado: un equipo olvidado o ya contestado se quita de lo que falta; uno nuevo, al final. */
function revPonerAlDia() {
  if (rev.guardando) return;
  const antes = revActual(), acabada = revAcabada(), faltan = new Set(revPendientes());
  const queda = (id, k) => state.byId.has(id) && (rev.dicho.has(id) || faltan.has(id) || (k < rev.pos));
  const quitados = rev.cola.slice(0, rev.pos).filter((id, k) => !queda(id, k)).length;
  rev.cola = rev.cola.filter(queda);
  rev.pos -= quitados;
  if (!acabada) { const puestos = new Set(rev.cola); faltan.forEach((id) => { if (!puestos.has(id)) rev.cola.push(id); }); }
  if (rev.paso != null && !state.byId.has(rev.paso)) { rev.paso = null; revSiguiente(); }
  const ahora = revActual();
  // El fallo es del equipo que estaba delante: «Volver a probar» no puede contestar por otro.
  if (rev.error && rev.error.id !== (ahora ? ahora.id : null)) rev.error = null;
  if (antes && (!ahora || ahora.id !== antes.id) && rev.paso == null) decir(`${antes.display_name} ya ${state.byId.has(antes.id) ? "está revisado" : "no está en la lista"}. ${revVoz()}`);
}
function revSiguiente() {
  let k = rev.pos + 1;
  while (k < rev.cola.length && rev.dicho.has(rev.cola[k])) k += 1;
  rev.pos = k; rev.paso = null; rev.vuelta = false; rev.error = null; rev.de = null;
}
/* Los campos son del equipo que está delante: al cambiar de equipo, los suyos. */
function revCampos(d) {
  if (rev.de === d.id) return;
  const escrito = rev.borrador.get(d.id) || {};
  rev.de = d.id; rev.nombre = escrito.nombre ?? (d.custom_name || ""); rev.dueno = escrito.dueno ?? (d.owner || "");
}
/* Antes de pasar a otro sin contestar: lo escrito y no guardado espera en su equipo. */
function revApartar() {
  const d = state.byId.get(rev.de);
  if (!d) return;
  if (rev.nombre.trim() !== (d.custom_name || "") || rev.dueno.trim() !== (d.owner || "")) rev.borrador.set(d.id, { nombre: rev.nombre, dueno: rev.dueno });
  else rev.borrador.delete(d.id);
}
const revVoz = () => { const d = revActual(); return d ? `Equipo ${rev.pos + 1} de ${rev.cola.length}: ${revTitulo(d)}.` : "Revisión terminada."; };

/* ---- Qué es ---- */
/** «Móvil Samsung», «Cámara», «Equipo de Espressif» o «Sin identificar». Nunca el nombre de la dirección cambiante. */
function revTitulo(d) {
  if (d.custom_name) return d.custom_name;
  // Una conjetura se dice como conjetura, con las palabras del servidor: «Podría ser un móvil o una tele».
  const quiza = /^(Podría ser [^:]+):/.exec(d.identity_summary || "");
  if (quiza) return quiza[1];
  const marca = (makerOf(d) === DIR_CAMBIANTE ? "" : makerOf(d)), tipo = String(effectiveType(d));
  if (d._kind === "unknown") return marca ? `Equipo de ${marca}` : "Sin identificar";
  const que = d._kind === "mobile" ? (/tablet|ipad/i.test(tipo) ? "Tableta" : /reloj|watch/i.test(tipo) ? "Reloj" : "Móvil") : REV_NOMBRE[d._kind] || "Equipo";
  return marca ? `${que} ${marca}` : que;
}
/* Por qué se cree y qué hacer para saberlo, con las frases del servidor. Lo que ya dice el título no se repite. */
function revRazon(d) {
  const porque = revTitulo(d).startsWith("Podría ser") ? revMayuscula(d.identity_summary.split(/:\s*/).slice(1).join(": ")) : d.identity_summary || "";
  const paso = /solo se sabe que su fabricante/i.test(porque) ? (d.next_step || "").replace(/^Solo se conoce su fabricante\.\s*/, "") : d.next_step || "";
  const boton = d.online && paso.includes("«Identificar de nuevo»") ? ` <button type="button" class="inline-link" data-hacer="rev-identificar" data-id="${d.id}">Identificar de nuevo</button>` : "";
  return esc([porque, paso].filter(Boolean).join(" ") || "No dice su marca ni qué es: solo se sabe cuándo se conecta.") + boton;
}
/* A quién se parece, si el servidor lo encontró; con poca certeza se dice, pero no se ofrece copiar nada. */
function revParecido(d) {
  const c = state.related.get(d.id), otros = c ? (c.device_ids || []).filter((x) => x !== d.id).map((x) => state.byId.get(x)).filter(Boolean) : [];
  if (!otros.length) return "";
  const alta = Number(c.confidence || 0) >= ADOPT_MIN, fuente = otros.find((x) => x.custom_name || x.owner), otro = fuente || otros[0];
  const m = motivoRelacion(c.reason), por = [m.cabeza, m.resto].filter(Boolean).join(": ");
  const usar = alta && fuente ? `<button type="button" class="inline-link" data-hacer="rev-usar" data-id="${fuente.id}">Usar ${fuente.custom_name && fuente.owner ? "su nombre y su dueño" : fuente.owner ? "su dueño" : "su nombre"}</button>` : "";
  return `<p class="rev-parece">${icon("link", "ico-sm")}<span>${alta ? "Parece el mismo equipo que" : "Podría ser el mismo que"} <b>${esc(otro.display_name)}</b>${otro.owner ? `, de ${esc(otro.owner)}` : ""}${por ? `: ${esc(por)}` : ""}. ${usar}</span></p>`;
}

/* ---- Cuándo se le ve: una barra por día, de 0 a 24 h ---- */
const revMedianoche = (dias) => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - dias); return d; };
async function revLeerLinea(id) {
  if (id == null || rev.lineas.has(id)) return;
  rev.lineas.set(id, undefined);
  let linea = null;
  try { linea = await api(`/api/devices/${id}/timeline?hours=${Math.min(168, Math.ceil((Date.now() - revMedianoche(REV_DIAS - 1)) / 3600e3))}`); }
  catch (e) { console.error("timeline", e); }
  rev.lineas.set(id, linea);
  if (state.view === "revisar" && revActual() && revActual().id === id) revPintar(true);
}
/** Los días desde que se le conoce, cada uno partido en trozos seguidos: nada (aún no se le conocía), en, sin o base.
    Una sesión puede abarcar horas con la PC apagada: `sin` manda sobre `en`, como en la barra de la ficha. */
function revDias(l) {
  const ms = (x) => toDate(x).getTime(), fin = ms(l.window_end), desde = Math.max(ms(l.known_from || l.window_start), ms(l.window_start));
  const tramos = (a) => (a || []).map((s) => [ms(s.from), ms(s.to)]), en = tramos(l.segments), sin = tramos(l.unobserved), dias = [];
  const dentro = (a, t) => a.some(([x, y]) => t >= x && t < y);
  for (let k = REV_DIAS - 1; k >= 0; k -= 1) {
    const d0 = revMedianoche(k).getTime(), d1 = revMedianoche(k - 1).getTime(), hasta = Math.min(d1, fin);
    if (hasta <= desde || hasta <= d0) continue;
    const cortes = [...new Set([d0, hasta, desde, ...en.flat(), ...sin.flat()].filter((t) => t >= d0 && t <= hasta))].sort((a, b) => a - b), trozos = [];
    for (let i = 1; i < cortes.length; i += 1) {
      const medio = (cortes[i - 1] + cortes[i]) / 2, que = medio < desde ? "nada" : dentro(sin, medio) ? "sin" : dentro(en, medio) ? "en" : "base";
      const u = trozos[trozos.length - 1];
      if (u && u.que === que) u.b = cortes[i]; else trozos.push({ que, a: cortes[i - 1], b: cortes[i] });
    }
    dias.push({ d0, largo: d1 - d0, trozos, hoy: k === 0 });
  }
  return dias;
}
const REV_DIA = new Intl.DateTimeFormat("es", { weekday: "short", day: "numeric" }), REV_DIA_LARGO = new Intl.DateTimeFormat("es", { weekday: "long", day: "numeric" });
const revMayuscula = (t) => t.charAt(0).toUpperCase() + t.slice(1);
const revHora = (t) => hhmm(new Date(t).toISOString());
/* Medianoche es «las 24:00» del día que acaba y «las 0:00» del que empieza. */
const revDeA = (t, dia) => `de ${revHora(t.a)} a ${t.b >= dia.d0 + dia.largo ? "24:00" : revHora(t.b)}`;
function revVistos(dias) {
  const mirados = dias.filter((x) => x.trozos.some((t) => t.que === "en" || t.que === "base")), vistos = mirados.filter((x) => x.trozos.some((t) => t.que === "en"));
  return { mirados: mirados.length, vistos };
}
function revCuando(d) {
  const l = rev.lineas.get(d.id), f = toDate(d.first_seen);
  const primera = f ? `Primera vez: ${esHoy(f) ? "hoy" : esAyer(f) ? "ayer" : Date.now() - f < 6 * 864e5 ? REV_DIA_LARGO.format(f).replace(",", "") : diaCorto(d.first_seen)}, a las ${hhmm(d.first_seen)}` : "No se sabe desde cuándo se le conoce";
  const cab = `<p class="rev-pri"><b>Cuándo se le ve</b><span>${esc(primera)}</span></p>`;
  if (l === undefined) return `<div class="rev-cuando" aria-busy="true">${cab}<p class="rev-hueco">Leyendo cuándo se conectó…</p></div>`;
  if (l === null) return `<div class="rev-cuando">${cab}<p class="rev-hueco">${icon("alert", "ico-sm")}<span>No se pudo leer cuándo se conectó.</span><button type="button" class="inline-link" data-hacer="rev-linea">Volver a probar</button></p></div>`;
  const dias = revDias(l), { mirados, vistos } = revVistos(dias);
  if (!dias.length) return `<div class="rev-cuando">${cab}<p class="rev-hueco">Aún no hay ningún día medido.</p></div>`;
  const alt = `${vistos.length ? `Se le vio ${vistos.length} de ${mirados === 1 ? "1 día medido" : `${mirados} días medidos`}: ${unirFrases(vistos.map((x) => `${x.hoy ? "hoy" : REV_DIA_LARGO.format(x.d0).replace(",", "")} ${unirFrases(x.trozos.filter((t) => t.que === "en").slice(0, 4).map((t) => revDeA(t, x)))}`))}` : "No se le vio ningún día de los medidos"}.`;
  const filas = dias.map((x) => `<span class="rev-dn">${x.hoy ? "Hoy" : esc(revMayuscula(REV_DIA.format(x.d0).replace(",", "").replace(".", "")))}</span><span class="rev-dt">${x.trozos.map((t) => `<i class="${t.que}" data-v="${(100 * (t.b - t.a) / x.largo).toFixed(2)}"${t.que === "en" ? ` title="En línea ${revDeA(t, x)}"` : t.que === "sin" ? ` title="No se sabe ${revDeA(t, x)}: la PC estaba apagada o la aplicación cerrada"` : ""}></i>`).join("")}</span>`).join("");
  return `<div class="rev-cuando">${cab}<div class="rev-sem" role="img" aria-label="${esc(alt)}">${filas}<span></span><span class="rev-ejes"><span>0 h</span><span>6 h</span><span>12 h</span><span>18 h</span><span>24 h</span></span></div>
    <p class="rev-ley" aria-hidden="true"><span><i class="en"></i>En línea</span><span><i class="base"></i>Sin conexión</span><span><i class="sin"></i>No se sabe, PC apagada</span></p></div>`;
}
function revSeLeVio(d) {
  const l = rev.lineas.get(d.id);
  if (!l) return l === null ? "No se sabe" : "Leyendo…";
  const dias = revDias(l), { mirados, vistos } = revVistos(dias);
  if (dias.length === 1 && dias[0].hoy) return "Solo hoy";
  return `${vistos.length} de ${mirados === 1 ? "1 día medido" : `${mirados} días medidos`}`;
}
const REV_APARATO = '<svg class="rev-ap" viewBox="0 0 116 100" aria-hidden="true"><path class="l" d="M14 42H5a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z"/><path class="c" d="M24 6h72a10 10 0 0 1 10 10v68a10 10 0 0 1-10 10H24a10 10 0 0 1-10-10V16a10 10 0 0 1 10-10z"/></svg>';
function revFicha(d) {
  const t = revTitulo(d), marca = makerOf(d);
  return `<div class="rev-quien"><div class="rev-id"><div class="rev-dib${d._kind === "unknown" || (!d.custom_name && /^Podría ser/.test(t)) ? " nd" : ""}">${REV_APARATO}<span>${icon(visualOf(d).icon)}</span></div>
      <div class="rev-tit"><h2${t.length > 18 ? ` class="medio${t.length > 60 ? " chico" : ""}"` : ""} title="${esc(t)}">${esc(t)}</h2><p class="rev-nom">${t === d.display_name ? "" : `${esc(d.display_name)}. `}${esc(casaConexion(d))}.</p></div></div>
    <p class="rev-raz">${revRazon(d)}</p>${revParecido(d)}${revCuando(d)}
    <dl class="rev-datos"><div><dt>Fabricante</dt><dd>${esc(marca && marca !== DIR_CAMBIANTE ? marca : "No se sabe")}</dd></div><div><dt>Dirección</dt><dd>${d.ip ? `<span class="mono">${esc(d.ip)}</span>` : "No se sabe"}</dd></div><div><dt>Se le vio</dt><dd>${esc(revSeLeVio(d))}</dd></div></dl></div>`;
}

/* ---- El avance: cada equipo cuelga del hilo ---- */
function revHilo() {
  const n = rev.cola.length, hechos = rev.cola.slice(0, rev.pos).map((id) => rev.dicho.get(id)), saltados = hechos.filter((v) => v === REV_SALTO).length, si = hechos.length - saltados;
  const voz = `Equipo ${rev.pos + 1} de ${n}: ${plural(si, "revisado", "revisados")} y ${plural(saltados, "saltado", "saltados")}`;
  const barra = (c) => `<div class="rev-barra ${c}"><i data-v="${(100 * rev.pos / n).toFixed(1)}"></i></div>`;
  const cosa = (id, k) => {
    const d = state.byId.get(id) || {}, v = rev.dicho.get(id), ya = k === rev.pos, r = REV_RESP[v];
    const c = ya ? `ya${v === "desconocido" ? " desconocido" : ""}` : !v ? "falta" : v === REV_SALTO ? "salto" : `hecho ${v}`;
    return `<li class="${c}" title="${esc(d.display_name || "")}">${icon(r ? r.ico : visualOf(d).icon)}</li>`;
  };
  const lista = n > REV_PUNTOS ? "" : `<ol class="rev-av${n > REV_ICONOS ? " puntos" : ""}${n > REV_PUNTOS_MOVIL ? " solo-ancho" : ""}">${rev.cola.map(cosa).join("")}</ol>`;
  return `<div class="rev-hilo" role="img" aria-label="${voz}">${lista}${n > REV_PUNTOS ? barra("") : n > REV_PUNTOS_MOVIL ? barra("solo-movil") : ""}</div>`;
}
function revCabecera() {
  if (rev.vuelta) return '<div class="rev-top"><div class="rev-cabr"><p class="rev-cont">Un equipo que no conoces</p></div></div>';
  const sig = rev.cola.slice(rev.pos + 1).find((id) => !rev.dicho.has(id)), d = state.byId.get(sig);
  return `<div class="rev-top"><div class="rev-cabr"><button type="button" class="btn-icon solo-movil" data-go="seg:revisar" aria-label="Salir de la revisión">${icon("x")}</button>
    <p class="rev-cont"><b data-cifra="rev-n">${rev.pos + 1}</b> de ${rev.cola.length}</p><p class="rev-sig solo-ancho">${d ? `Después: <b>${esc(d.display_name)}</b>` : "Es el último"}</p>
    <button type="button" class="btn solo-movil" data-hacer="rev-deshacer" data-en="cabecera"${rev.pila.length ? "" : ' aria-disabled="true"'}>${icon("undo", "ico-sm")}Deshacer</button></div>${revHilo()}</div>`;
}

/* ---- ¿Lo conoces? ---- */
const revTecla = (k) => (state.shortcutsEnabled === false ? "" : `<kbd class="solo-ancho" aria-hidden="true">${k}</kbd>`);
/** Los dueños que ya se pusieron, del que más equipos tiene al que menos. */
function revDuenos() {
  const n = new Map();
  state.devices.forEach((d) => { if (d.owner) n.set(d.owner, (n.get(d.owner) || 0) + 1); });
  return [...n].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "es")).slice(0, 5).map(([x]) => x);
}
function revUltimo() {
  const u = rev.pila[rev.pila.length - 1], d = u && state.byId.get(u.id);
  return d ? `Lo último, ${u.v === REV_SALTO ? "saltado" : REV_RESP[u.v].ultimo}: ${d.display_name}.` : "";
}
const revFallo = () => (rev.error ? `<div class="rev-error" role="alert">${icon("alert")}<span><b>No se guardó.</b> ${esc(rev.error.texto)} Lo que escribiste sigue aquí.</span><button type="button" class="btn btn-sm" data-hacer="${rev.error.hacer}" data-es="${rev.error.es || ""}">Volver a probar</button></div>` : "");
function revPregunta(d) {
  const dicho = rev.dicho.get(d.id), gente = revDuenos(), colores = coloresDe(gente.map((name) => ({ name }))), ultimo = revUltimo();
  const chips = gente.length ? `<div class="rev-chips"><span><span class="solo-ancho">Dueños que ya pusiste:</span><span class="solo-movil">Dueños:</span></span>${gente.map((n) => `<button type="button" class="sug-chip ${colores.get(n)}" data-hacer="rev-dueno" data-de="${esc(n)}" aria-pressed="${rev.dueno.trim() === n}" title="${esc(n)}"><i aria-hidden="true">${esc(inicial(n))}</i><span>${esc(n)}</span></button>`).join("")}</div>` : "";
  const boton = (v, k) => `<button type="button" class="rev-r ${v}" data-hacer="rev-responder" data-es="${v}"${dicho === v ? ' aria-pressed="true"' : ""}${rev.guardando ? ' aria-disabled="true"' : ""}><span class="rev-ri">${icon(REV_RESP[v].ico, "ico-lg")}</span><b>${rev.guardando === v ? "Guardando…" : REV_RESP[v].texto}</b>${revTecla(k + 1)}</button>`;
  return `<div class="rev-resp"><div class="rev-bl rev-campos-bl"><h3>¿Lo conoces?</h3>
      <div class="rev-campos"><label class="field">Nombre (opcional)<input type="text" maxlength="120" autocomplete="off" placeholder="p. ej. Portátil del salón" data-campo="rev-nombre"></label><label class="field">De quién es (opcional)<input type="text" maxlength="60" autocomplete="off" list="owner-suggestions" placeholder="p. ej. Ana" data-campo="rev-dueno"></label></div>${chips}</div>
    <div class="rev-bl rev-elige">${revFallo()}<p class="rev-gua">Al elegir se guarda lo que escribiste y pasa al siguiente.</p><div class="rev-cuatro" role="group" aria-label="¿Lo conoces?">${REV_ORDEN.map(boton).join("")}</div>
      <div class="rev-pie">${rev.pos ? `<button type="button" class="btn" data-hacer="rev-atras">Anterior ${revTecla("A")}</button>` : ""}<button type="button" class="btn" data-hacer="rev-saltar">${dicho && dicho !== REV_SALTO ? "Dejarlo así" : '<span>Saltar<span class="solo-movil"> este equipo</span></span>'} ${revTecla("S")}</button>${ultimo ? `<button type="button" class="btn solo-ancho" data-hacer="rev-deshacer" data-en="pie">${icon("undo", "ico-sm")}Deshacer ${revTecla("Z")}</button><span class="rev-ult solo-ancho" title="${esc(ultimo)}">${esc(ultimo)}</span>` : ""}</div></div></div>`;
}
/* «No lo conozco» ya está guardado: aquí, qué se puede hacer, de lo que sirve a lo que ayuda. */
function revQueHacer(d) {
  const queda = rev.vuelta || rev.cola.slice(rev.pos + 1).some((id) => !rev.dicho.has(id)), sin = porQueNoCorta();
  const corta = d.is_blocked ? (sin ? `Quedó guardado, pero ahora no corta nada: ${sin}` : "Está sin internet hasta que lo desbloquees o cierres la aplicación.")
    : `Se quedará sin internet hasta que lo desbloquees o cierres la aplicación.${d.is_random_mac ? " Si cambia de dirección, volverá a entrar como equipo nuevo y sin bloquear." : ""}`;
  return `<div class="rev-resp rev-no"><p class="trust-line no">${icon("alert", "ico-sm")}<span>Lo marcaste como <b>un equipo que no conoces</b></span><button type="button" class="inline-link" data-hacer="rev-cambiar">Cambiar</button></p>
    <div class="rev-bl"><h3>Cambia la contraseña del Wi‑Fi: es la única forma de que no vuelva.</h3><p>Se cambia en el router. Después tendrás que volver a conectar los equipos de casa.</p></div>
    <div class="rev-bl"><h4>Mientras tanto</h4><ul class="rev-mt"><li><button type="button" class="btn${d.is_blocked ? "" : " btn-danger-ghost"}" data-hacer="rev-bloquear" data-id="${d.id}">${icon(d.is_blocked ? "check" : "ban", "ico-sm")}${d.is_blocked ? "Desbloquear" : "Bloquear internet"}</button><span>${esc(corta)}</span></li>
      <li><button type="button" class="btn" data-hacer="rev-vigilar" data-id="${d.id}">${icon("eye", "ico-sm")}${d.is_watched ? "Dejar de vigilar" : "Vigilarlo"}</button><span>${d.is_watched ? "Vigilado: te avisa cuando se desconecte." : "Te avisa cuando se desconecte."}</span></li></ul></div>
    <p class="rev-seg">Mientras siga entrando, saldrá en <button type="button" class="inline-link" data-go="view:analisis">Análisis</button>, en Seguridad.</p>
    <div class="rev-pie"><button type="button" class="btn btn-primary" data-hacer="rev-seguir">${rev.vuelta ? "Volver al final de la revisión" : queda ? "Seguir con el siguiente" : "Terminar"}</button>${state.shortcutsEnabled === false ? "" : '<kbd class="solo-ancho" aria-hidden="true">Intro</kbd>'}</div></div>`;
}

/* ---- Terminado: los mismos equipos, agrupados por lo que se dijo de ellos ---- */
function revFin() {
  const de = (v) => rev.cola.filter((id) => rev.dicho.get(id) === v && state.byId.has(id)), n = rev.cola.length, saltados = de(REV_SALTO), hechos = n - saltados.length, no = de("desconocido");
  const grupos = [["casa", de("casa")], ["mio", de("mio")], ["visita", de("visita")], ["desconocido", no], [REV_SALTO, saltados]].filter(([, a]) => a.length);
  const titulo = saltados.length ? `${hechos} de ${n === 1 ? "1 equipo revisado" : `${n} equipos revisados`}` : n === 1 ? "El equipo, revisado" : `Los ${n} equipos, revisados`;
  const sub = saltados.length ? (saltados.length === 1 ? "El que saltaste sigue en «Por revisar»." : `Los ${saltados.length} que saltaste siguen en «Por revisar».`) : revPendientes().length ? `Han llegado otros ${revPendientes().length} por revisar.` : "No queda ninguno por revisar.";
  const nombre = (v, k) => (v === REV_SALTO ? (k === 1 ? "saltado" : "saltados") : REV_RESP[v][k === 1 ? "uno" : "varios"]);
  const fila = (id, b) => { const d = state.byId.get(id); return `<li class="mini">${devIcon(d)}<span class="mini-id"><span class="mini-name"><span title="${esc(d.display_name)}">${esc(d.display_name)}</span></span><span class="mini-sub">${esc(casaConexion(d))}</span></span>${b}</li>`; };
  const ultimo = revUltimo(), ver = revVerTodos;
  const volver = (azul) => `<button type="button" class="btn${azul ? " btn-primary" : ""}" data-go="view:resumen">Volver al Resumen</button>`;
  const deshacer = ultimo ? `<p class="rev-des"><button type="button" class="btn" data-hacer="rev-deshacer" data-en="fin">${icon("undo", "ico-sm")}Deshacer ${revTecla("Z")}</button><span title="${esc(ultimo)}">${esc(ultimo)}</span></p>` : "";
  return `<section class="rev rev-fin" aria-label="Revisión terminada"><div class="rev-cab"><h2>${titulo}</h2><p>${sub}</p></div>
      <ul class="rev-gr">${grupos.map(([v, a]) => `<li class="${v}" data-v="${(100 * a.length / n).toFixed(1)}"><p><b>${a.length}</b> ${nombre(v, a.length)}</p>${n > REV_ICONOS ? '<i class="rev-prop"></i>' : `<ol class="rev-av" aria-hidden="true">${a.map((id) => `<li class="${v === REV_SALTO ? "salto" : `hecho ${v}`}" title="${esc(state.byId.get(id).display_name)}">${icon(visualOf(state.byId.get(id)).icon)}</li>`).join("")}</ol>`}</li>`).join("")}</ul>${revFallo()}${deshacer}</section>
    ${no.length || saltados.length ? `<div class="fila${no.length && saltados.length ? " f11" : ""}">
      ${no.length ? `<section class="panel" aria-labelledby="rev-no-t"><header class="panel-head"><h2 id="rev-no-t">${no.length === 1 ? "1 equipo" : `${no.length} equipos`} que no conoces</h2></header><p class="rev-ptx">Cambia la contraseña del Wi‑Fi: es la única forma de que no ${no.length === 1 ? "vuelva" : "vuelvan"}.</p>
        <ul class="mini-list rev-lista">${no.slice(0, ver.no ? undefined : 6).map((id) => fila(id, `<button type="button" class="btn" data-hacer="rev-que" data-id="${id}">Qué hacer</button>`)).join("")}</ul>${revMas(no.length, "no")}${saltados.length ? "" : `<div class="btn-row rev-pb">${volver(true)}</div>`}</section>` : ""}
      ${saltados.length ? `<section class="panel" aria-labelledby="rev-sa-t"><header class="panel-head"><h2 id="rev-sa-t">${saltados.length === 1 ? "1 equipo" : `${saltados.length} equipos`} que saltaste</h2></header><ul class="mini-list rev-lista">${saltados.slice(0, ver.salto ? undefined : 6).map((id) => fila(id, "")).join("")}</ul>${revMas(saltados.length, "salto")}
        <div class="btn-row rev-pb"><button type="button" class="btn btn-primary" data-hacer="rev-saltados">${saltados.length === 1 ? "Revisar el que saltaste" : `Revisar los ${saltados.length} que saltaste`}</button>${volver(false)}</div></section>` : ""}</div>` : `<div class="btn-row rev-solo">${volver(true)}<button type="button" class="btn" data-go="view:dispositivos">Ver los equipos</button></div>`}`;
}
const revVerTodos = { no: false, salto: false };
const revMas = (n, cual) => (n > 6 && !revVerTodos[cual] ? `<button type="button" class="inline-link rev-mas" data-hacer="rev-ver" data-cual="${cual}">Ver los ${n}</button>` : "");

/* ---- Pintar ---- */
const revAviso = (ico, titulo, texto, botones) => `<section class="rev rev-vacio"><div class="vacio">${icon(ico, "ico-lg")}<div><b>${titulo}</b>${texto ? `<p>${texto}</p>` : ""}${botones ? `<div class="btn-row">${botones}</div>` : ""}</div></div></section>`;
function revHtml() {
  if (!state.carga) return revAviso("scan", "Leyendo los equipos…");
  if (state.carga === "fallo") return revAviso("alert", "No se pudo leer la lista de equipos", "La aplicación no contestó. Se vuelve a intentar sola en unos segundos.", `<button type="button" class="btn" data-hacer="rev-releer"${rev.leyendo ? ' aria-disabled="true"' : ""}>${icon("scan", "ico-sm")}${rev.leyendo ? "Leyendo…" : "Volver a probar"}</button>`);
  if (!rev.cola.length) return revAviso("check", "No queda ninguno por revisar", "Aquí salen los equipos vistos esta semana de los que aún no has dicho si los conoces.", '<button type="button" class="btn btn-primary" data-go="view:resumen">Volver al Resumen</button><button type="button" class="btn" data-go="view:dispositivos">Ver los equipos</button>');
  const d = revActual();
  if (!d) return revFin();
  return `<section class="rev rev-uno${rev.paso != null ? " rev-paso" : ""}" aria-label="Revisar uno tras otro">${revCabecera()}<div class="rev-dos">${revFicha(d)}${rev.paso != null ? revQueHacer(d) : revPregunta(d)}</div></section>`;
}
function revPintar(llegaLinea) {
  const caja = $("#rev"), d = state.carga ? revActual() : null;
  if (d) revCampos(d);
  document.body.classList.toggle("en-revision", !!d);
  casaConCampos(caja, () => pintarVivo(caja, revHtml()), { "rev-nombre": rev.nombre, "rev-dueno": rev.dueno });
  if (!d) return;
  // La línea del que viene se pide ya: al pasar, está leída.
  void revLeerLinea(d.id);
  void revLeerLinea(rev.cola.slice(rev.pos + 1).find((id) => !rev.dicho.has(id)));
  if (llegaLinea) $$(".rev-dt .en", caja).forEach((n) => animar(n, [{ transform: "scaleX(0)" }, { transform: "none" }], MOV.tramo, MOV.llega));
}
/* Al pasar de equipo el hilo llega hasta el siguiente y su aparato se enchufa. */
function revPasar() {
  revPintar();
  const caja = $("#rev");
  if (typeof scrollTo === "function" && caja.getBoundingClientRect && caja.getBoundingClientRect().top < 0) scrollTo({ top: 0 });
  $$(".rev-av .ya", caja).forEach((n) => {
    animar(n, [{ transform: "scaleX(0)" }, { transform: "none" }], MOV.tramo, MOV.viaja, { pseudoElement: "::before" });
    animar(n.querySelector(".ico"), [{ transform: "scale(.57)" }, { transform: "none" }], MOV.pieza, MOV.encaja, { delay: MOV.tramo / 2 });
  });
  $$(".rev-dib", caja).forEach((n) => animar(n, [{ transform: "translateX(-100%)" }, { transform: "none" }], MOV.tramo, MOV.llega));
  decir(revAcabada() && rev.paso == null ? `${$(".rev-cab h2", caja) ? $(".rev-cab h2", caja).textContent : "Revisión terminada"}.` : revVoz());
}

/* ---- Lo que se puede hacer ---- */
/* Se manda solo lo que cambia: el nombre que ya tenía no se vuelve a escribir. */
async function revGuardar(id, cambios) {
  aplicarFila(id, await api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify(cambios) }));
  populateFilters(); renderChrome();
  if ("owner" in cambios) void cargarGente();
}
const revSiSeVe = (fn) => { if (state.view === "revisar") fn(); };
acciones["rev-responder"] = async (el) => {
  const v = el.dataset.es, d = revActual();
  if (!d || rev.guardando || rev.paso != null || !REV_RESP[v]) return;
  const cambios = { trust: v }, antes = { trust: d.trust || "" };
  [["custom_name", rev.nombre], ["owner", rev.dueno]].forEach(([k, escrito]) => {
    if (escrito.trim() !== (d[k] || "")) { cambios[k] = escrito.trim(); antes[k] = d[k] || ""; }
  });
  rev.guardando = v; rev.error = null;
  revPintar();
  try { await revGuardar(d.id, cambios); }
  catch (e) {
    rev.guardando = ""; rev.error = { texto: revFrase(e.message), hacer: "rev-responder", es: v, id: d.id };
    revSiSeVe(revPintar);
    return;
  }
  rev.guardando = ""; rev.borrador.delete(d.id);
  rev.pila.push({ id: d.id, v, antes, dichoAntes: rev.dicho.get(d.id), nombre: rev.nombre, dueno: rev.dueno });
  rev.dicho.set(d.id, v);
  if (v === "desconocido") {
    rev.paso = d.id;
    revSiSeVe(() => { revPintar(); revFoco('[data-hacer="rev-seguir"]'); decir("Guardado: no lo conoces. Lo que sirve es cambiar la contraseña del Wi‑Fi."); });
  } else { revSiguiente(); revSiSeVe(revPasar); }
};
const revFrase = (t) => { const s = String(t || "La aplicación no contestó").trim(); return /[.!?]$/.test(s) ? s : `${s}.`; };
function revFoco(sel) { const n = $(`#rev ${sel}`); if (n) n.focus({ preventScroll: true }); }
acciones["rev-saltar"] = () => {
  const d = revActual();
  if (!d || rev.guardando || rev.paso != null) return;
  if (!rev.dicho.has(d.id)) { rev.pila.push({ id: d.id, v: REV_SALTO, nombre: rev.nombre, dueno: rev.dueno }); rev.dicho.set(d.id, REV_SALTO); }
  revApartar();
  revSiguiente();
  revPasar();
};
/* Volver a mirar el anterior sin borrar lo que se dijo de él: su respuesta sale marcada y se puede cambiar. */
acciones["rev-atras"] = () => {
  if (!rev.pos || rev.guardando || rev.paso != null) return;
  revApartar();
  rev.pos -= 1; rev.error = null; rev.de = null;
  revPasar();
};
acciones["rev-deshacer"] = async () => {
  const u = rev.pila[rev.pila.length - 1];
  if (!u || rev.guardando) return;
  if (u.v !== REV_SALTO && state.byId.has(u.id)) {
    rev.guardando = "deshacer"; rev.error = null;
    revPintar();
    try { await revGuardar(u.id, u.antes); }
    catch (e) {
      rev.guardando = ""; rev.error = { texto: revFrase(e.message), hacer: "rev-deshacer", id: (revActual() || { id: null }).id };
      revSiSeVe(revPintar);
      return;
    }
    rev.guardando = "";
  }
  if (rev.de !== u.id) revApartar();
  rev.borrador.delete(u.id);
  rev.pila.pop();
  if (u.dichoAntes) rev.dicho.set(u.id, u.dichoAntes); else rev.dicho.delete(u.id);
  if (rev.cola.includes(u.id)) rev.pos = rev.cola.indexOf(u.id);
  Object.assign(rev, { paso: null, vuelta: false, error: null, de: u.id, nombre: u.nombre, dueno: u.dueno });
  revSiSeVe(() => { revPasar(); decir(`Deshecho. ${revVoz()}`); });
};
acciones["rev-cambiar"] = () => { rev.pos = Math.max(0, rev.cola.indexOf(rev.paso)); rev.paso = null; rev.vuelta = false; rev.de = null; revPintar(); revFoco('[data-es="desconocido"]'); };
acciones["rev-seguir"] = () => {
  if (rev.vuelta) { rev.paso = null; rev.vuelta = false; revPintar(); revFoco("[data-hacer]"); return; }
  revSiguiente();
  revPasar();
};
acciones["rev-que"] = (el) => { rev.paso = Number(el.dataset.id); rev.vuelta = true; revPintar(); revFoco('[data-hacer="rev-seguir"]'); };
acciones["rev-saltados"] = () => {
  if (rev.guardando) return;                       // «Deshacer» en marcha: cuando acabe ya no será la misma lista
  revEmpezar(rev.cola.filter((id) => rev.dicho.get(id) === REV_SALTO && state.byId.has(id)));
  revPasar();
};
acciones["rev-ver"] = (el) => { revVerTodos[el.dataset.cual] = true; revPintar(); };
acciones["rev-dueno"] = (el) => { rev.dueno = rev.dueno.trim() === el.dataset.de ? "" : el.dataset.de; revPintar(); };
acciones["rev-usar"] = (el) => {
  const f = state.byId.get(Number(el.dataset.id));
  if (!f) return;
  rev.nombre = f.custom_name || rev.nombre; rev.dueno = f.owner || rev.dueno;
  revPintar();
  decir("Copiado. Se guarda al elegir.");
};
["rev-responder", "rev-saltar", "rev-deshacer", "rev-seguir"].forEach((x) => unaVez.add(x));
acciones["rev-identificar"] = (el) => identifyDevice(Number(el.dataset.id));
acciones["rev-vigilar"] = (el) => toggleWatch(Number(el.dataset.id));
acciones["rev-bloquear"] = (el) => toggleBlock(Number(el.dataset.id));
acciones["rev-linea"] = () => { const d = revActual(); if (d) { rev.lineas.delete(d.id); revPintar(); } };
acciones["rev-releer"] = async () => {
  rev.leyendo = true; revPintar();
  await loadDevices();
  rev.leyendo = false; revSiSeVe(revLlega);
};

/** Llegan datos: se empieza la primera vez y después se pone al día lo que falta. */
function revLlega() {
  if (state.carga === "lista") { if (rev.cola.length) revPonerAlDia(); else revEmpezar(revPendientes()); }
  revPintar();
}
{
  const vista = $("#view-revisar");
  vista.addEventListener("input", (ev) => {
    const c = ev.target.dataset.campo;
    if (c === "rev-nombre") rev.nombre = ev.target.value;
    if (c === "rev-dueno") { rev.dueno = ev.target.value; $$(".rev-chips [data-de]", vista).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.de === rev.dueno.trim()))); }
  });
  // Intro pasa al campo siguiente y de ahí a las respuestas; Esc deja de escribir. Así 1 a 4 vuelven a contestar.
  vista.addEventListener("keydown", (ev) => {
    const c = ev.target.dataset && ev.target.dataset.campo;
    if (!c || (ev.key !== "Enter" && ev.key !== "Escape")) return;
    ev.preventDefault();
    revFoco(ev.key === "Enter" && c === "rev-nombre" ? '[data-campo="rev-dueno"]' : '[data-es="mio"]');
  });
}
registrarVista("revisar", {
  sub: () => "Equipos de esta semana por revisar",
  pintar: revLlega,
  // Terminada la anterior, entrar de nuevo empieza con los que queden; a medias, sigue por donde iba.
  entrar: () => { if (state.carga === "lista" && revAcabada() && rev.paso == null) revEmpezar(revPendientes()); if (portada.gente === undefined) void cargarGente(); },
  salir: () => { document.body.classList.remove("en-revision"); rev.error = null; if (rev.vuelta) { rev.paso = null; rev.vuelta = false; } },
  /** 1 a 4 contestan, S salta, A vuelve al anterior y Z deshace. Solo se llama si no se está escribiendo. */
  tecla: (ev) => {
    const k = ev.key.toLowerCase(), v = rev.paso == null && !revAcabada() && REV_ORDEN[Number(k) - 1];
    const hacer = v ? "rev-responder" : { s: "rev-saltar", a: "rev-atras", z: "rev-deshacer" }[k];
    if (!hacer || state.carga !== "lista") return /^[1-4]$/.test(k) && !!revActual();
    if (!ev.repeat) void acciones[hacer]({ dataset: { es: v } });       // tecla mantenida: contestaría también a los siguientes
    return true;
  },
});
