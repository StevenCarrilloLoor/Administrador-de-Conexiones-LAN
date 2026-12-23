/* internet.js: la vista Internet. Arriba, el mismo bloque de la portada con «Las páginas» como cuarto punto y «¿Para qué
   da ahora?» debajo; después los cortes, la velocidad, el Wi‑Fi, el consumo de la casa y el informe para el proveedor.
   Cada trozo se lee por su cuenta (inetLeer): si uno falla lo dice en su sitio, no borra lo que ya se sabía y los demás
   siguen. La línea de tiempo es el mismo hilo estirado sobre el día: lo que no se midió va a puntos, nunca entero. */
"use strict";

const INET_RUTAS = {
  "cortes-24": "/api/internet?hours=24&days=30&buckets=12",
  "cortes-168": "/api/internet?hours=168&days=30&buckets=12",
  vel: "/api/internet/speedtests?limit=30",
  sitios: "/api/wifi/spots",
  gasto: "/api/router/traffic?hours=24&buckets=24",
  informe: "/api/internet/report.txt?days=30",
  prefs: "/api/preferences",
};
const INET_DIA = 86400000, INET_CADA = 60000, INET_CORTES_A_LA_VISTA = 6;
const inetLeido = {};   // trozo -> { datos, error, turno, cuando }
const inet = { horas: 24, todos: false, tramos: false, hoja: false, fase: null, mia: false, fallo: "", guardado: false, ancho: { linea: 956, gasto: 454 } };

/* ================================ leer ================================ */
async function inetTexto(ruta) {
  let r;
  try { r = await fetch(ruta); } catch (_) { throw new Error("Sin conexión con el servidor de la aplicación."); }
  if (r.status === 401) { location.href = "/login"; throw new Error("No autenticado"); }
  if (!r.ok) throw new Error(`El servidor contestó con el error ${r.status}.`);
  return r.text();
}
async function inetLeer(...trozos) {
  await Promise.all(trozos.map(async (k) => {
    const t = (inetLeido[k] = inetLeido[k] || { datos: undefined, error: "", turno: 0, cuando: 0 }), turno = ++t.turno;
    let datos, error = "";
    try { datos = await (k === "informe" ? inetTexto : api)(INET_RUTAS[k]); } catch (e) { error = e.message || "No contestó."; }
    if (turno !== t.turno) return;          // una respuesta vieja no pisa a una nueva
    if (error) t.error = error; else Object.assign(t, { datos, error: "", cuando: Date.now() });
    if (k === "vel" && !error && !inet.mia) inet.fase = datos.running ? datos.phase || inet.fase || INET_SIN_FASE : null;
    inetPintar[k.split("-")[0]]();
  }));
}
const inetDe = (k) => (inetLeido[k] || {}).datos;
const inetBoton = (hacer, texto, ico = "", mas = "") => `<button type="button" class="btn" data-hacer="${hacer}"${mas}>${ico ? icon(ico, "ico-sm") : ""}${texto}</button>`;
const inetVacio = (ico, cls, titulo, texto, pie = "") => `<div class="vacio">${icon(ico, `ico-lg ${cls}`)}<div><b>${esc(titulo)}</b>${texto ? `<p>${esc(texto)}</p>` : ""}${pie}</div></div>`;
/** Lo que se pinta mientras no hay datos: leyendo, o por qué no se pudo leer. */
function inetSinDatos(k, que) {
  const error = (inetLeido[k] || {}).error;
  return error ? inetVacio("alert", "n-warn", `No se ${/^l[oa]s /.test(que) ? "pudieron" : "pudo"} leer ${que}`, error, inetBoton("inet-releer", "Volver a probar", "", ` data-trozo="${k}"`))
    : `<div class="vacio inet-leyendo">${icon("clock", "ico-lg")}<div><b>Leyendo ${que}…</b></div></div>`;
}
/** Falló la última lectura pero hay una anterior: se queda, con su hora. */
function inetViejo(k) {
  const t = inetLeido[k];
  return t && t.error ? `<p class="inet-viejo">${icon("alert", "ico-sm")}<span>No se pudo actualizar: ${esc(t.error)} Esto se leyó ${esc(horaDe(new Date(t.cuando).toISOString()))}.</span>${inetBoton("inet-releer", "Volver a probar", "", ` data-trozo="${k}"`)}</p>` : "";
}

/* ================================ ahora: ¿para qué da? y qué hacer ================================ */
const INET_USOS = [["videollamadas", "camera", "Videollamadas"], ["juegos", "gamepad", "Juegos"], ["video", "tv", "Vídeo"]];
function inetUsos(net, v) {
  const u = !v.ocupado && net && net.status === "ok" && net.quality ? net.quality.uses || {} : {};
  const uso = ([k, ico, nombre]) => {
    const [cls, i, t] = u[k] === true ? ["ok", "check", "Sí"] : u[k] === false ? ["bad", "x", "No"] : ["none", "unknown", "No se sabe"];
    return `<li>${icon(ico)}<span>${nombre}</span><b class="n-${cls}">${icon(i, "ico-sm")}${t}</b></li>`;
  };
  return `<div class="usos"><h3>¿Para qué da ahora?</h3><ul>${INET_USOS.map(uso).join("")}</ul></div>`;
}
function inetPie(v, net) {
  const caja = $("#inet-pie"), hacer = !v.ocupado && v.hacer;
  // En el teléfono la explicación no cabe encima del dibujo: va aquí, con su hora.
  const html = `${hacer ? `<div class="que-hacer${v.clave === "lento" ? " con-usos" : ""}"><p class="solo-movil">${esc(v.frase)}</p><h3>Qué hacer</h3><p>${esc(v.hacer)}</p>${v.hora ? `<p class="nota-s solo-movil">${esc(v.hora)}</p>` : ""}</div>` : ""}${hacer && v.clave !== "lento" ? "" : inetUsos(net, v)}`;
  $("#inet-ahora").classList.toggle("con-hacer", !!hacer);
  if (paint(caja, html) && caja.dataset.puesto) animar(caja.firstElementChild, [{ opacity: 0 }, { opacity: 1 }], MOV.color, "linear");
  caja.dataset.puesto = "1";
}
const inetVista = crearConexion("#inet-vista", { paginas: true, pie: inetPie });

/* ================================ la línea de tiempo ================================ */
const INET_ESTADO = { ok: "Con internet", inestable: "A ratos", corte: "Corte", sin_datos: "No se midió" };
const inetMs = (iso) => toDate(iso).getTime();
const inetHora = (t) => FMT_HORA.format(new Date(t));
/** Tramos en píxeles, con un ancho mínimo para que se vean; los que se tocan se juntan (el rótulo dice cuántos son). */
function inetCajas(tramos, x, minimo, ancho) {
  const cajas = [];
  for (const s of tramos) {
    const a = x(inetMs(s.from)), b = x(inetMs(s.to)), w = Math.max(minimo, b - a);
    const de = Math.max(0, Math.min((a + b - w) / 2, ancho - w)), ult = cajas[cajas.length - 1];
    if (ult && de <= ult.b + 1) { ult.b = Math.max(ult.b, de + w); ult.hasta = s.to; } else cajas.push({ a: de, b: de + w, desde: s.from, hasta: s.to });
  }
  return cajas;
}
function inetDibujo(tramos, { desde, largo, ancho, alto, y, grosor }) {
  const x = (t) => (t - desde) / largo * ancho, n1 = (v) => v.toFixed(1), de = (e) => tramos.filter((s) => s.state === e);
  const recta = de("ok").map((s) => `M${n1(x(inetMs(s.from)))} ${y}H${n1(x(inetMs(s.to)))}`).join("");
  let tapa = "", onda = "", puntos = "", huecos = "", cabos = "";
  for (const c of inetCajas(de("sin_datos"), x, 12, ancho)) {
    tapa += `M${n1(c.a)} ${y}H${n1(c.b)}`;
    const n = Math.max(1, Math.floor((c.b - c.a) / 12)), paso = (c.b - c.a) / n;
    for (let i = 0; i < n; i += 1) puntos += `M${n1(c.a + paso * (i + .5))} ${y}h.1`;
  }
  const marcas = inetCajas(de("corte"), x, 12, ancho - 4);
  for (const c of inetCajas(de("inestable"), x, 24, ancho)) {
    for (const m of marcas) if (m.a < c.b && m.b > c.a) { if (m.a > c.a) c.b = m.a; else c.a = m.b + 4; }   // la onda no se mete debajo de un corte
    if (c.b - c.a < 14) continue;
    const w = c.b - c.a, n = Math.max(1, Math.round(w / 16)), s = w / n;
    tapa += `M${n1(c.a)} ${y}H${n1(c.b)}`;
    onda += `M${n1(c.a)} ${y}` + `q${(s / 4).toFixed(2)} -9 ${(s / 2).toFixed(2)} 0t${(s / 2).toFixed(2)} 0`.repeat(n);
  }
  for (const c of marcas) {
    const a = c.a + 2, b = c.b + 2;
    huecos += `M${n1(a)} ${y - 13}H${n1(b)}v26H${n1(a)}z`;
    cabos += `<path class="inl-cabo" d="M${n1(a)} ${y - 11}v22M${n1(b)} ${y - 11}v22"></path>`;
  }
  return `<svg viewBox="0 0 ${Math.round(ancho)} ${alto}" preserveAspectRatio="none" aria-hidden="true" class="inl" stroke-width="${grosor}"><path class="inl-ok" d="${recta}"></path>` +
    `<path class="inl-tapa" d="${tapa}" stroke-width="${grosor + 4}"></path><path class="inl-onda" d="${onda}"></path><path class="inl-nd" d="${puntos}"></path><path class="inl-hueco" d="${huecos}"></path>${cabos}</svg>`;
}
/** Los rótulos de encima: primero los cortes, del más largo al más corto; el que no cabe sin pisar a otro no se pone. */
function inetRotulos(d, desde, largo, ancho) {
  const x = (t) => (t - desde) / largo * ancho, puestos = [];
  const pide = [];
  inetCajas(d.segments.filter((s) => s.state === "corte"), x, 12, ancho - 4).forEach((m) => {
    const t0 = inetMs(m.desde), t1 = inetMs(m.hasta), suyos = (d.period_outages || []).filter((c) => inetMs(c.started_at) <= t1 && (c.ended_at ? inetMs(c.ended_at) : Infinity) >= t0);
    if (!suyos.length) return;
    const c = suyos.find((o) => !o.ended_at) || suyos[0], a = inetMs(c.started_at), dura = durationText(((c.ended_at ? inetMs(c.ended_at) : t1) - a) / 1000);
    const dice = !c.ended_at ? [`${inetHora(a)}, sigue`] : suyos.length > 1 ? [`${suyos.length} cortes desde las ${inetHora(t0)}`, `${suyos.length} cortes`] : [`${inetHora(a)}, ${dura}${c.unknown_end ? " o más" : ""}`, inetHora(a)];
    pide.push({ c: (m.a + m.b) / 2 + 2, dice, cls: "tc", peso: c.ended_at ? 1e6 + t1 - t0 : 9e9 });
  });
  d.segments.filter((s) => s.state === "sin_datos" && s.seconds > 1800).forEach((s) => {
    const c = x((inetMs(s.from) + inetMs(s.to)) / 2), w = x(inetMs(s.to)) - x(inetMs(s.from));
    pide.push({ c, dice: [`No se midió de ${inetHora(inetMs(s.from))} a ${inetHora(inetMs(s.to))}`, "No se midió"], cabe: w, cls: "", peso: 5e5 + s.seconds });
  });
  inetCajas(d.segments.filter((s) => s.state === "inestable"), x, 24, ancho).forEach((o) => pide.push({ c: (o.a + o.b) / 2, dice: [`A ratos, ${inetHora(inetMs(o.desde))}`, "A ratos"], cls: "", peso: o.b - o.a }));
  return pide.sort((a, b) => b.peso - a.peso).map((r) => {
    for (const t of r.dice) {
      const w = t.length * 6.4 + (r.cls ? 16 : 0), a = Math.max(0, Math.min(r.c - w / 2, ancho - w));
      if (r.cabe != null && ancho < 600 && w > r.cabe) continue;       // en el teléfono, solo si cabe en su propio tramo
      if (puestos.some((p) => a < p.b + 10 && a + w > p.a - 10)) continue;
      puestos.push({ a, b: a + w });
      const lado = a <= 0 ? ' class="izq' : a + w >= ancho ? ' class="der' : ' class="';
      return `<span${lado}${r.cls ? ` ${r.cls}` : ""}" data-v="${(r.c / ancho * 100).toFixed(2)}">${r.cls ? icon("x", "ico-sm") : ""}${esc(t)}</span>`;
    }
    return "";
  }).join("");
}
const inetHoras = (marcas) => `<div class="horas" aria-hidden="true">${marcas.map(([t, v]) => `<span class="${v <= 0 ? "izq" : v >= 100 ? "der" : ""}" data-v="${v.toFixed(2)}">${t}</span>`).join("")}</div>`;
const inetMuestra = (e) => `<svg viewBox="0 0 34 16" width="34" height="16" aria-hidden="true" class="inl" stroke-width="4">${{ ok: '<path class="inl-ok" d="M2 8h30"></path>', inestable: '<path class="inl-onda" d="M2 8q4-9 8 0t8 0t7 0t7 0"></path>',
  corte: '<path class="inl-ok" d="M2 8h7M25 8h7"></path><path class="inl-cabo" stroke-width="3" d="M12 2v12M22 2v12"></path>', sin_datos: '<path class="inl-nd" d="M4 8h.1M13 8h.1M22 8h.1M31 8h.1"></path>' }[e]}</svg>`;
const inetLeyenda = () => `<ul class="ley">${[["ok", "Con internet"], ["inestable", "A ratos"], ["corte", "Corte"], ["sin_datos", "No se sabe"]].map(([e, t]) => `<li>${inetMuestra(e)}${t}</li>`).join("")}</ul>`;

/* ================================ cortes ================================ */
const INET_SEMANA = new Intl.DateTimeFormat("es", { weekday: "short", day: "numeric" });
const inetMayus = (t) => t.charAt(0).toUpperCase() + t.slice(1);
/** «Hoy», «Ayer» o «Lun 21»; con mes si hace más de seis días. */
function inetQueDia(iso) {
  const d = toDate(iso);
  if (esHoy(d)) return "Hoy";
  if (esAyer(d)) return "Ayer";
  return Date.now() - d < 6 * INET_DIA ? inetMayus(INET_SEMANA.format(d).replace(/[.,]/g, "")) : diaCorto(iso);
}
/** Horas y minutos, sin pasar a días: «24 h» y no «1 d». */
const inetRato = (s) => { const m = Math.floor(s / 60), h = Math.floor(m / 60); return h < 24 ? durationText(s) : `${h} h${m % 60 && h < 48 ? ` ${m % 60} min` : ""}`; };
/** Un corte no puede quedar en «100 %»: si lo hubo, como mucho 99,9. */
const inetPct = (p, hubo) => FMT_NUM1.format(hubo && p > 99.9 ? 99.9 : p);
function inetFrase(s, periodo, semana) {
  const apagada = state.internet && state.internet.enabled === false;
  if (s.availability_pct == null || !s.observed_seconds) {
    const nunca = !(state.internet && state.internet.measured_at);
    return `<b>${nunca ? "Todavía no hay mediciones" : "No hay mediciones"}</b> ${semana ? "de estos 7 días" : "de estas 24 horas"}. ${apagada ? "La vigilancia está apagada: mientras siga así, un corte no queda apuntado." : "Se mide cada 30 segundos mientras la app está abierta."}`;
  }
  const n = s.outages, titulo = n ? `${plural(n, "corte", "cortes")}, ${inetRato(s.down_seconds)}` : "Sin cortes";
  const medido = inetRato(s.observed_seconds), pct = `${inetPct(s.availability_pct, n > 0)} %`;
  if (s.ongoing) return `<b>${titulo}</b> ${periodo}, y el último sigue. Se midieron ${medido}.`;
  const de = semana ? "del tiempo que se pudo medir" : s.observed_seconds >= 7200 ? `de las ${medido} que se pudieron medir`
    : s.observed_seconds < 3600 ? `de los ${medido} que se pudieron medir` : `del rato que se pudo medir (${medido})`;
  return `<b>${titulo}</b> ${periodo}. Funcionó el ${pct} ${de}.`;
}
/** Los cortes, del más reciente al más antiguo y agrupados por día. */
function inetLista(cortes) {
  const dias = [];
  cortes.slice().sort((a, b) => inetMs(b.started_at) - inetMs(a.started_at)).forEach((c) => {
    const dia = c.ended_at ? inetQueDia(c.started_at) : esHoy(c.started_at) ? "Ahora" : `Ahora, desde ${inetQueDia(c.started_at).toLowerCase()}`;
    if (!dias.length || dias[dias.length - 1][0] !== dia) dias.push([dia, []]);
    dias[dias.length - 1][1].push(c);
  });
  return dias.length ? `<ul class="cortes">${dias.map(([dia, suyos]) => `<li><span class="cuando">${esc(dia)}</span><ul>${suyos.map((c) => `<li>${esc(segunQuienMira(c.text || ""))}</li>`).join("")}</ul></li>`).join("")}</ul>` : "";
}
/** Lo mismo que la línea, en una tabla: para leerla con el teclado o con un lector de pantalla. */
function inetTabla(tramos, conDia) {
  const filas = [];
  for (const s of tramos) {
    const ult = filas[filas.length - 1];
    if (ult && ult.state === s.state && ult.to === s.from) { ult.to = s.to; ult.seconds += s.seconds; } else filas.push({ ...s });
  }
  const t = (iso) => (conDia ? `${inetQueDia(iso)}, ${hhmm(iso)}` : inetQueDia(iso) === "Hoy" ? hhmm(iso) : `ayer, ${hhmm(iso)}`);
  return `<div class="inet-tabla" id="inet-tabla" tabindex="0" role="region" aria-label="Tramos de la línea, uno por uno"><table><thead><tr><th scope="col">Desde</th><th scope="col">Hasta</th><th scope="col">Cómo estuvo</th><th scope="col">Cuánto</th></tr></thead><tbody>${filas.reverse().map((s) =>
    `<tr><td>${esc(t(s.from))}</td><td>${s === filas[0] && Date.now() - inetMs(s.to) < 120000 ? "ahora" : esc(t(s.to))}</td><td class="n-${{ ok: "", inestable: "warn", corte: "bad", sin_datos: "none" }[s.state]}">${INET_ESTADO[s.state] || "No se sabe"}</td><td>${esc(inetRato(s.seconds))}</td></tr>`).join("")}</tbody></table></div>`;
}
const inetVerTramos = () => `<button type="button" class="inet-enlace" data-hacer="inet-tramos" aria-expanded="${inet.tramos}">${inet.tramos ? "Cerrar la lista de tramos" : "Leer la línea por tramos"}</button>`;
function inetDiaHtml(d) {
  const hasta = inetMs(d.generated_at), largo = d.hours * 3600000, desde = hasta - largo, ancho = inet.ancho.linea, movil = ancho < 600;
  const n = movil ? 4 : 8, marcas = Array.from({ length: n + 1 }, (_, i) => [i === n ? "Ahora" : inetHora(desde + largo * i / n), i * 100 / n]);
  const segs = d.segments.length ? d.segments : [{ state: "sin_datos", from: new Date(desde).toISOString(), to: d.generated_at, seconds: largo / 1000 }];
  const hay = !!d.summary.observed_seconds, suyos = d.period_outages || [], total = d.outages_total || 0;
  const lista = inet.todos ? d.outages : suyos.slice(0, INET_CORTES_A_LA_VISTA), otros = total - lista.length;
  const leyenda = hay ? inetLeyenda() : "";
  return `<div class="hist"><div class="hist-cab"><p class="frase">${inetFrase(d.summary, `desde ${desdeLas(new Date(desde).toISOString())}`)}</p>${movil ? "" : leyenda}</div>` +
    `<div class="tiempo">${hay ? inetRotulos({ ...d, segments: segs }, desde, largo, ancho) : ""}${inetDibujo(segs, { desde, largo, ancho, alto: 64, y: 40, grosor: 6 })}</div>${inetHoras(marcas)}${movil ? leyenda : ""}</div>` +
    inetLista(lista) +
    (otros > 0 || inet.todos ? `<div class="panel-acc">${inetBoton("inet-todos", inet.todos ? "Ver solo las últimas 24 horas" : otros === 1 ? "Ver el otro" : `Ver los otros ${enteros(otros)}`, "", ` aria-expanded="${inet.todos}"`)}<span>${plural(enteros(total), "corte", "cortes")} en 30 días. ${total === 1 ? "Sale" : "Todos salen"} en el informe para el proveedor.</span></div>` : "") +
    `<div class="panel-foot inet-notas"><p>${esc((d.criteria || {}).outage || "")} Con la PC apagada o suspendida no se mide.</p>${hay ? inetVerTramos() : ""}</div>${hay && inet.tramos ? inetTabla(segs) : ""}`;
}
function inetSemanaHtml(d) {
  const w = d.week, ancho = inet.ancho.linea, movil = ancho < 600, linea = movil ? ancho : ancho - 224;
  const dias = w.days.map((x) => {
    const nombre = esHoy(x.from) ? "Hoy" : inetMayus(INET_SEMANA.format(toDate(x.from)).replace(/[.,]/g, ""));
    return `<li><b>${esc(nombre)}</b><div class="tiempo">${inetDibujo(x.segments, { desde: inetMs(x.from), largo: INET_DIA, ancho: linea, alto: 30, y: 15, grosor: 5 })}</div><span class="n-${{ warn: "warn", bad: "bad", none: "none" }[x.level] || "ok-gris"}">${esc(segunQuienMira(x.text))}</span>${x.note ? `<small>${esc(segunQuienMira(x.note))}</small>` : ""}</li>`;
  }).join("");
  const hay = !!w.summary.observed_seconds;
  return `<div class="hist"><div class="hist-cab"><p class="frase">${inetFrase(w.summary, "en 7 días", true)}</p>${movil || !hay ? "" : inetLeyenda()}</div><ul class="sem">${dias}</ul><div class="sem-h">${inetHoras([0, 6, 12, 18, 24].map((h) => [`${String(h).padStart(2, "0")}:00`, h / 24 * 100]))}</div>${movil && hay ? inetLeyenda() : ""}</div>` +
    `<div class="panel-foot inet-notas"><p>${esc((d.criteria || {}).outage || "")} Con la PC apagada o suspendida no se mide.</p>${hay ? inetVerTramos() : ""}</div>${hay && inet.tramos ? inetTabla(w.days.flatMap((x) => x.segments), true) : ""}`;
}
function inetPintarCortes() {
  const k = `cortes-${inet.horas}`, d = inetDe(k);
  $$("#inet-periodo button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.horas) === inet.horas)));
  return paint($("#inet-cortes-c"), !d ? inetSinDatos(k, "los cortes") : inetViejo(k) + (inet.horas === 24 ? inetDiaHtml(d) : inetSemanaHtml(d)));
}

/* ================================ velocidad ================================ */
const INET_SIN_FASE = { phase: "empezando", steps: [["latencia", "Respuesta", "ms"], ["bajada", "Bajada", "Mbps"], ["subida", "Subida", "Mbps"]].map(([key, name, unit], i) => ({ key, name, unit, state: i ? "falta" : "va", value: null })) };
const inetMbps = (v) => (v == null ? "—" : v >= 10 ? FMT_NUM1.format(Math.round(v)) : FMT_NUM1.format(v));
const inetMedir = () => (inet.fase ? '<button type="button" class="btn" data-hacer="inet-medir-vel" aria-disabled="true"><span class="spin-s"></span>Midiendo…</button>' : inetBoton("inet-medir-vel", "Medir la velocidad", "signal"));
function inetFases(fase) {
  const pasos = fase.steps || INET_SIN_FASE.steps, va = pasos.find((p) => p.state === "va"), con = va && va.value != null ? va : null;
  const cifra = con ? `<b data-cifra="vel-va">${inetMbps(con.value)}</b> ${con.key === "latencia" ? "ms de respuesta" : `Mbps de ${esc(con.name.toLowerCase())} hasta ahora`}` : `<b>…</b> ${va ? esc({ latencia: "preguntando al servidor de la prueba", bajada: "empezando a bajar", subida: "empezando a subir" }[va.key] || "midiendo") : "guardando el resultado"}`;
  const paso = (p) => `<li class="${p.state}" data-paso="${p.key}"><span>${p.state === "hecho" ? icon("check", "ico-sm") : p.state === "va" ? '<span class="spin-s"></span>' : "<i></i>"}</span><b>${esc(p.name)}</b><span>${p.state === "falta" ? "después" : p.state === "va" ? "midiendo" : p.value == null ? "sin dato" : `${p.unit === "ms" ? fmtMs(p.value) : `${inetMbps(p.value)} ${esc(p.unit)}`}`}</span></li>`;
  return `<div class="vel-m"><p class="cifrota">${cifra}</p><ul class="fases">${pasos.map(paso).join("")}</ul></div>`;
}
/** Las barras. Todas las fechas del mismo mes: solo el día, y el mes debajo. */
function inetBarras(d) {
  const p = d.tests.filter((t) => t.download_mbps != null).slice(0, 7).reverse(), plan = d.plan && d.plan.down_mbps;
  if (p.length < 2) return "";
  const alto = Math.max(plan || 0, ...p.map((t) => t.download_mbps)) || 1, fechas = p.map((t) => toDate(t.timestamp));
  const unMes = new Set(fechas.map((f) => `${f.getFullYear()}-${f.getMonth()}`)).size === 1, repite = new Set(fechas.map((f) => f.toDateString())).size < p.length;
  const dia = (f, iso) => (esHoy(f) ? "Hoy" : unMes ? String(f.getDate()) : diaCorto(iso));
  const barra = (t, i) => `<span class="${i === p.length - 1 ? "hoy-b" : ""}"><span class="col"><i data-v="${(t.download_mbps / alto * 100).toFixed(1)}"><b>${inetMbps(t.download_mbps)}</b></i></span><small>${esc(dia(fechas[i], t.timestamp))}${repite ? `<br>${hhmm(t.timestamp)}` : ""}</small></span>`;
  // El rótulo va sobre la raya por el lado en que ninguna cifra lo pisa; si no hay lado libre, encima de todo.
  const choca = (tres) => tres.some((t) => Math.abs(t.download_mbps - plan) / alto * 128 < 18);
  const tope = () => { const v = ` data-v="${(plan / alto * 100).toFixed(1)}"`; return `<span class="tope"><i${v}></i><span class="${!choca(p.slice(0, 3)) ? "" : !choca(p.slice(-3)) ? "der" : "alto"}"${v}>${inetMbps(plan)} contratados</span></span>`; };
  const oido = `Bajada en las últimas ${p.length} pruebas, en Mbps: ${p.map((t) => `${horaDe(t.timestamp)}, ${inetMbps(t.download_mbps)}`).join("; ")}.${plan ? ` Contratados: ${inetMbps(plan)}.` : ""}`;
  const notas = [unMes ? `En ${new Intl.DateTimeFormat("es", { month: "long" }).format(fechas[0])}.` : "", d.typical_download_mbps != null ? `Lo habitual aquí: ${inetMbps(d.typical_download_mbps)} Mbps.` : ""].filter(Boolean).join(" ");
  return `<div class="vel-g"><h3>Bajada en las últimas ${p.length} pruebas</h3><div class="vbar${repite ? " con-hora" : ""}" role="img" aria-label="${esc(oido)}">${plan ? tope() : ""}${p.map(barra).join("")}</div>${notas ? `<p class="nota-s">${esc(notas)}</p>` : ""}</div>`;
}
const inetCampoPlan = () => `<form class="inet-plan" data-inet-plan="down_mbps"><label for="inet-plan-v">¿Cuánto tienes contratado?</label><span class="con-uni field"><input type="text" inputmode="decimal" id="inet-plan-v" data-campo="plan" autocomplete="off" placeholder="300" aria-describedby="inet-plan-n"><span>Mbps</span><button type="submit" class="btn" data-guardar="plan">Guardar</button></span><p class="nota-s" id="inet-plan-n">Está en tu factura. Con ese dato la app te dice si llega lo que pagas.</p></form>`;
function inetVelHtml() {
  const d = inetDe("vel"), acc = (t) => `<div class="panel-acc">${inetMedir()}<span>${t}</span></div>`;
  if (inet.fase) return inetFases(inet.fase) + acc("Puedes seguir usando la app.");
  const bien = d && d.tests.find((t) => t.download_mbps != null);
  if (inet.fallo) {
    return inetVacio("alert", "n-warn", "La prueba no se pudo hacer", inet.fallo, `${bien ? `<p class="nota-s">La última que salió bien es de ${esc(horaDe(bien.timestamp))}: ${inetMbps(bien.download_mbps)} Mbps de bajada.</p>` : ""}${inetMedir()}`);
  }
  if (!d) return inetSinDatos("vel", "las pruebas de velocidad");
  const u = d.tests[0];
  const otras = d.elsewhere_text ? `<p class="nota-s">${esc(segunQuienMira(d.elsewhere_text))}</p>` : "";
  if (!u) return inetViejo("vel") + inetVacio("signal", "", d.elsewhere ? "En esta red todavía no se ha medido" : "Todavía no se ha medido", "La prueba baja y sube datos durante menos de un minuto y te dice cuánto llega de verdad.", otras + inetMedir());
  const plan = d.plan && d.plan.down_mbps, p = u.plan, g = inetBarras(d), demora = u.bufferbloat && u.bufferbloat.level !== "bien" ? u.bufferbloat.text : "";
  return `${inetViejo("vel")}<div class="vel${g ? "" : " sola"}"><div class="vel-n"><p class="cifrota"><b data-cifra="vel-baja">${inetMbps(u.download_mbps)}</b> Mbps de bajada</p>` +
    `<p class="cifri"><b data-cifra="vel-sube">${inetMbps(u.upload_mbps)}</b> Mbps de subida${p && p.upload_pct != null ? `, el ${p.upload_pct} % de lo contratado` : ""}</p><p class="nota-s">Medido ${esc(horaDe(u.timestamp))}.</p>` +
    (p ? `<div class="plan" role="img" aria-label="${inetMbps(u.download_mbps)} de ${inetMbps(plan)} Mbps"><i data-v="${Math.min(100, p.download_pct)}"></i></div><div class="plan-t"><span>${p.download_pct} % de lo contratado</span><span>${inetMbps(plan)}</span></div><p>${esc(segunQuienMira(p.text)).replace(/(\d) %/g, "$1\u00a0%")}</p>` : plan ? "" : inetCampoPlan()) +
    `${demora ? `<p>${esc(segunQuienMira(demora))}</p>` : ""}${otras}</div>${g}</div>${acc("Dura menos de un minuto y gasta datos: no la hagas con datos del móvil.")}`;
}
/** Mientras se escribe lo contratado no se repinta: se perdería lo escrito. */
const inetEscribiendo = (campo) => { const c = !inet.guardado && document.activeElement; return !!c && !!c.dataset && !!c.dataset[campo] && (campo === "plan" || !!c.value); };
function inetPintarVel() {
  const caja = $("#inet-vel");
  if (!inetEscribiendo("campo") || inet.fase) pintarVivo(caja, inetVelHtml());
  $("#inet-contratado").hidden = !(inetDe("vel") && inetDe("vel").plan && inetDe("vel").plan.down_mbps) || !!inet.fase;
  inetPintarAjuste();
}
/** Al terminar una prueba, lo que se compara con lo contratado y la barra nueva crecen hasta su sitio. */
function inetLlega() {
  if (!seVe($("#inet-vel"))) return;
  animar($("#inet-vel .plan > i"), [{ clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0 0 0)" }], MOV.tramo, MOV.llega);
  animar($("#inet-vel .hoy-b .col > i"), [{ clipPath: "inset(100% 0 0 0)" }, { clipPath: "inset(-24px 0 0 0)" }], MOV.tramo, MOV.llega);
}
async function inetMedirVel() {
  if (inet.fase) return;
  Object.assign(inet, { fase: INET_SIN_FASE, mia: true, fallo: "" });
  inetPintarVel();
  decir("Midiendo la velocidad.");
  let r = null, error = "";
  try { r = await api("/api/internet/speedtest", { method: "POST" }); } catch (e) { if (e.status !== 409) error = e.message; }
  inet.mia = false;
  if (error) { inet.fase = null; inet.fallo = error; inetPintarVel(); decir(`La prueba no se pudo hacer. ${error}`); return; }
  await inetLeer("vel");     // con un 409 la prueba es de otro: se sigue la suya
  if (!r && inetLeido.vel.error) {      // …si se puede ver; si no, no se deja «Midiendo» para siempre
    inet.fase = null; inet.fallo = "Hay otra prueba en marcha y no se pudo ver cómo va. Vuelve a probar en un minuto.";
    inetPintarVel(); decir(inet.fallo);
  }
  if (r) {
    inet.fase = null;
    inetPintarVel();
    inetLlega();
    decir(`${inetMbps(r.download_mbps)} Mbps de bajada y ${inetMbps(r.upload_mbps)} de subida.`);
    if (inetLeido.informe) void inetLeer("informe");
  }
}
acciones["inet-medir-vel"] = inetMedirVel;
alLlegar("speedtest", (d) => {
  if (!d) return;
  if (d.phase === "fin") { if (!inet.mia) { inet.fase = null; void inetLeer("vel").then(inetLlega); } return; }
  if (d.phase === "error") { if (!inet.mia) { inet.fase = null; inet.fallo = d.error || "La prueba no llegó a terminar."; inetPintarVel(); } return; }
  const va = (f) => (((f && f.steps) || []).find((p) => p.state === "va") || {}).key, antes = va(inet.fase), ahora = va(d);
  inet.fallo = "";
  inet.fase = d;
  inetPintarVel();
  if (antes && ahora && antes !== ahora) animar($(`#inet-vel [data-paso="${ahora}"]`), [{ clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0 0 0)" }], MOV.tramo, MOV.llega);
});
/** Guarda en las preferencias y vuelve a leer lo que depende de ellas. Devuelve la frase del error, o "". */
async function inetGuardar(cambios) {
  try { await api("/api/preferences", { method: "PUT", body: JSON.stringify({ changes: cambios }) }); return ""; } catch (e) { return e.message; }
}
/** «300», «300,5» o vacío (null = no se sabe). Lo que no es un número se dice sin preguntar al servidor. */
function inetNumero(t) {
  const s = String(t || "").trim().replace(/\s*mbps$/i, "").replace(",", ".");
  if (!s) return { v: null };
  return /^\d+(\.\d+)?$/.test(s) && Number(s) > 0 ? { v: Number(s) } : { error: "Escribe solo el número, por ejemplo 300." };
}
async function inetGuardarPlan(form) {
  const campos = [...form.querySelectorAll("input[data-plan]")], uno = form.querySelector("#inet-plan-v"), nota = form.querySelector("[data-nota]") || form.querySelector(".nota-s");
  const cambios = {}, mal = (c, t) => { if (nota) { nota.textContent = t; nota.classList.add("n-bad"); } c.setAttribute("aria-invalid", "true"); c.focus(); };
  for (const c of campos.length ? campos : [uno]) {
    const { v, error } = inetNumero(c.value);
    if (error || (!campos.length && v == null)) { mal(c, error || "Escribe cuántos Mbps pagas, por ejemplo 300."); return; }
    c.removeAttribute("aria-invalid");
    cambios[c.dataset.plan || "plan_down_mbps"] = v;
  }
  const error = await inetGuardar(cambios);
  if (error) { mal(campos[0] || uno, error); return; }
  if (nota) { nota.textContent = "Guardado."; nota.classList.remove("n-bad"); }
  toast("Guardado lo que tienes contratado", "good");
  inet.guardado = true;       // lo escrito ya está a salvo: ahora sí se puede repintar encima
  await inetLeer("vel", "prefs");
  inet.guardado = false;
}

/* ---- Ajustes › Prueba de velocidad: lo contratado, cada cuánto se mide sola y el botón de siempre ---- */
const INET_SOLA = [["off", "No, solo cuando lo pido"], ["daily", "Una vez al día"], ["6h", "Cada 6 horas"]];
function inetPintarAjuste() {
  const d = inetDe("vel"), u = d && d.tests[0], pr = inetDe("prefs"), caja = $("#aj-vel-c");
  const dato = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
  paint($("#speed-result"), inet.fase ? inetFases(inet.fase) : inet.fallo ? `<p class="status-line bad">La prueba no se pudo hacer. ${esc(inet.fallo)}</p>`
    : u ? `<div class="stat-trio">${dato("Respuesta", fmtMs(u.latency_ms))}${dato("Bajada", `${inetMbps(u.download_mbps)} Mbps`)}${dato("Subida", `${inetMbps(u.upload_mbps)} Mbps`)}</div><p class="nota-s">Medido ${esc(horaDe(u.timestamp))}. <a href="#internet" data-go="view:internet">Ver las últimas pruebas</a></p>`
      : d ? '<p class="nota-s">Todavía no se ha medido.</p>' : "");
  paint($("#speed-acc"), inetMedir());
  if (inetEscribiendo("plan")) return;
  const campo = (k, t) => `<label class="field" for="aj-${k}">${t}<span class="con-uni"><input type="text" inputmode="decimal" autocomplete="off" id="aj-${k}" data-plan="${k}" value="${pr[k] == null ? "" : esc(String(pr[k]).replace(".", ","))}"><span>Mbps</span></span></label>`;
  paint(caja, !pr ? inetSinDatos("prefs", "lo que tienes contratado") : `<form class="inet-plan" data-inet-plan="las-dos"><div class="inet-dos">${campo("plan_down_mbps", "Bajada contratada")}${campo("plan_up_mbps", "Subida contratada")}<button type="submit" class="btn" data-guardar="las-dos">Guardar</button></div><p class="nota-s" data-nota role="status">Está en tu factura. Vacío, no se compara.</p></form>` +
    `<fieldset class="field inet-sola"><legend>Medir sola</legend><div class="seg" role="group" aria-label="Medir sola">${INET_SOLA.map(([v, t]) => `<button type="button" data-hacer="inet-sola" data-cada="${v}" aria-pressed="${pr.speedtest_auto === v}">${t}</button>`).join("")}</div><p class="nota-s">Cada prueba gasta datos. Durante un corte no se hace.</p></fieldset>`);
}
acciones["inet-sola"] = async (el) => {
  const error = await inetGuardar({ speedtest_auto: el.dataset.cada });
  if (error) { toast(`No se pudo guardar: ${error}`, "bad"); return; }
  const pr = inetDe("prefs");
  if (pr) pr.speedtest_auto = el.dataset.cada;
  inetPintarAjuste();
  decir(`Medir sola: ${INET_SOLA.find(([v]) => v === el.dataset.cada)[1].toLowerCase()}.`);
};

/* ================================ Wi‑Fi ================================ */
/* Los mismos cortes que agent/wifi_info.senal_en_palabras; tests/test_vista_internet.py comprueba que no se separen. */
const inetSenal = (p) => (p == null ? null : p >= 80 ? "excelente" : p >= 60 ? "buena" : p >= 40 ? "justa" : "mala");
const INET_CALIDAD = { excelente: ["ok", "check"], buena: ["ok", "check"], justa: ["warn", "alert"], mala: ["bad", "x"] };
const INET_FECHA = new Intl.DateTimeFormat("es", { day: "numeric", month: "long" });
function inetWifiHtml() {
  const net = state.internet || {}, d = inetDe("sitios"), pct = net.status && net.medium === "wifi" ? net.signal_pct : null;
  const frase = pct != null ? `<b>Señal ${inetSenal(pct)}</b> en ${desdeEstaPC() ? "esta" : "la"} PC: ${pct} %.`
    : net.status && net.medium === "cable" ? `<b>Por cable</b> ${segunQuienMira("Esta PC no usa el Wi‑Fi ahora mismo, así que no hay señal que medir en ella.")}`
      : `<b>No se sabe la señal</b> ${segunQuienMira("de esta PC ahora mismo.")}`;
  if (!d) return `<div class="wf"><p class="frase">${frase}</p></div>${inetSinDatos("sitios", "los sitios de la casa")}`;
  const p = d.places || [], ver = p.slice(0, 5), dias = [...new Set(p.map((s) => toDate(s.timestamp)).filter(Boolean).sort((a, b) => a - b).map((f) => INET_FECHA.format(f)))];
  const fila = (s) => {
    const [cls, ico] = INET_CALIDAD[s.quality] || ["none", "unknown"];
    return `<li><span title="${esc(s.place)}">${esc(s.place)}</span><b class="n-${cls}">${icon(ico, "ico-sm")}${s.signal_pct == null ? "No se sabe" : `${s.signal_pct} %, ${esc(s.quality)}`}</b><span class="plan${s.signal_pct == null ? " nd" : ""}" aria-hidden="true"><i data-v="${s.signal_pct || 0}"></i></span></li>`;
  };
  return `${inetViejo("sitios")}<div class="wf"><p class="frase">${frase}</p>${p.length ? `<ul class="wf-s">${ver.map(fila).join("")}</ul><p class="nota-s">${p.length > ver.length ? `Y ${plural(p.length - ver.length, "sitio más", "sitios más")}. ` : ""}Medidos ${dias.length === 1 ? `el ${dias[0]}` : `entre el ${dias[0]} y el ${dias[dias.length - 1]}`}.</p>` : '<p class="nota-s inet-aparte">Todavía no se ha medido ningún sitio de la casa. Llevando el portátil a cada uno se ve dónde llega mal.</p>'}</div>`;
}
function inetPintarWifi() {
  const enlace = $("#inet-wifi-ir"), d = inetDe("sitios");
  enlace.hidden = !vistas.wifi;
  enlace.textContent = d && (d.places || []).length ? "Medir otro sitio" : "Medir un sitio";
  paint($("#inet-wifi"), inetWifiHtml());
}

/* ================================ consumo ================================ */
/** 3,8 GB · 850 MB. Como los cuenta un proveedor: de mil en mil. */
const inetBytes = (b) => (b == null ? "No se sabe" : b >= 1e9 ? `${FMT_NUM1.format(b / 1e9)} GB` : b >= 1e6 ? `${Math.round(b / 1e6)} MB` : b > 0 ? "menos de 1 MB" : "0 MB");
function inetGrafica(d) {
  const w = Math.round(inet.ancho.gasto), h = w < 360 ? 124 : 216, n = d.points.length, b = w / n, hueco = Math.min(6, b * .28), v = (p, k) => (p[k] == null ? null : p[k]);
  const sabe = d.points.filter((p) => v(p, "down_bytes") != null), max = Math.max(1, ...sabe.map((p) => p.down_bytes)), abajo = Math.max(0, ...sabe.map((p) => p.up_bytes || 0));
  const e = (h - 34) / (max + abajo), cero = h - 9 - abajo * e, k = d.points.findIndex((p) => p.down_bytes === max), fin = (p) => inetMs(p.t) + d.bucket_seconds * 1000;
  let barras = "", trama = "", huecos = [];
  d.points.forEach((p, i) => {
    const x = i * b + hueco / 2, a = b - hueco;
    if (p.down_bytes == null) {
      const u = huecos[huecos.length - 1];
      if (u && u.i === i - 1) { u.i = i; u.hasta = fin(p); } else huecos.push({ de: i, i, desde: inetMs(p.t), hasta: fin(p) });
      return;
    }
    const alto = Math.max(p.down_bytes > 0 ? 1 : 0, p.down_bytes * e), bajo = Math.max(p.up_bytes > 0 ? 1 : 0, (p.up_bytes || 0) * e);
    barras += `<path class="gb" d="M${x.toFixed(1)} ${cero.toFixed(1)}v-${alto.toFixed(1)}h${a.toFixed(1)}v${alto.toFixed(1)}z"></path><path class="gs" d="M${x.toFixed(1)} ${(cero + 3).toFixed(1)}v${bajo.toFixed(1)}h${a.toFixed(1)}v-${bajo.toFixed(1)}z"></path>`;
  });
  trama = huecos.map((g) => `<rect x="${(g.de * b + 2).toFixed(1)}" y="6" width="${((g.i - g.de + 1) * b - 4).toFixed(1)}" height="${h - 12}" fill="url(#inet-tr)"></rect>`).join("");
  const alta = k >= 0 && max > 1 ? `${inetBytes(max)} en una hora` : "", xk = (k + .5) * b, mitad = alta.length * 3.2, lado = xk + mitad > w ? ["end", w] : xk - mitad < 0 ? ["start", 0] : ["middle", xk];
  const oido = `Consumo por hora de las últimas 24. ${alta ? `Lo más alto, ${inetBytes(max)} de bajada entre las ${inetHora(inetMs(d.points[k].t))} y las ${inetHora(fin(d.points[k]))}.` : ""}${huecos.map((g) => ` De ${inetHora(g.desde)} a ${inetHora(g.hasta)} no se sabe.`).join("")}`;
  const t0 = inetMs(d.points[0].t), t1 = fin(d.points[n - 1]);
  return `<div class="con-g"><svg class="gv" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(oido)}"><defs><pattern id="inet-tr" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><path d="M0 0v8"></path></pattern></defs>${trama}${barras}${alta ? `<text x="${lado[1].toFixed(1)}" y="${(cero - max * e - 6).toFixed(1)}" text-anchor="${lado[0]}">${alta}</text>` : ""}</svg>` +
    `${inetHoras([0, 1, 2, 3, 4].map((i) => [i === 4 ? "Ahora" : inetHora(t0 + (t1 - t0) * i / 4), i * 25]))}<ul class="ley"><li><i class="cq baja"></i>Bajada</li><li><i class="cq sube"></i>Subida</li><li><i class="cq nd"></i>No se sabe</li></ul></div>`;
}
function inetGastoHtml() {
  const d = inetDe("gasto"), net = state.internet || {};
  if (!d) return inetSinDatos("gasto", "el consumo de la casa");
  if (!d.enabled) return inetViejo("gasto") + inetVacio("router", "", "Está apagado", "Si tu router lo permite, la app le pregunta cada minuto cuánto ha bajado y subido la casa. Solo lee; no cambia nada en el router.", inetBoton("inet-contar", "Empezar a contar", "", ' data-si="1"'));
  const dejar = inetBoton("inet-contar", "Dejar de contar", "", ' data-si=""').replace('class="btn"', 'class="inet-enlace"');
  if (d.available === false) return inetViejo("gasto") + inetVacio("unknown", "", "Tu router no da este dato", "Se le preguntó y no contesta. No se puede saber cuánto gasta la casa desde esta app; muchos proveedores lo enseñan en su página.", dejar);
  if (d.down_bytes == null) return inetViejo("gasto") + inetVacio("router", "", "Empezando a contar", "Se le pregunta al router cada minuto. En cuanto conteste un par de veces, aquí sale cuánto baja y sube la casa.", dejar);
  const n = d.now, sale = (v) => `${FMT_NUM1.format(v)} Mbps`, corte = net.outage && !net.outage.ended_at;
  const ya = corte ? `<p class="ya"><span>Ahora</span><b>Sin internet</b><span>desde ${esc(desdeLas(net.outage.started_at))}</span></p>`
    : n ? `<p class="ya"><span>Ahora baja</span><b data-cifra="gasto-baja">${sale(n.down_mbps)}</b></p><p class="ya"><span>Ahora sube</span><b data-cifra="gasto-sube">${sale(n.up_mbps)}</b></p>`
      : '<p class="ya"><span>Ahora</span><b>No se sabe</b><span>el router no contestó</span></p>';
  return `${inetViejo("gasto")}<div class="cons"><div class="con-n">${ya}<p><span>Bajado en 24 h</span><b>${inetBytes(d.down_bytes)}</b></p><p><span>Subido en 24 h</span><b>${inetBytes(d.up_bytes)}</b></p></div>${inetGrafica(d)}</div>` +
    `<div class="panel-foot inet-notas"><p>Lo cuenta el router y suma toda la casa: no dice qué equipo gasta más.</p>${dejar}</div>`;
}
const inetPintarGasto = () => pintarVivo($("#inet-gasto"), inetGastoHtml());
acciones["inet-contar"] = async (el) => {
  const si = !!el.dataset.si;
  if (el.getAttribute("aria-busy") === "true") return;
  el.setAttribute("aria-busy", "true");
  const error = await inetGuardar({ router_traffic: si });
  el.removeAttribute("aria-busy");
  if (error) { toast(`No se pudo ${si ? "empezar a contar" : "dejar de contar"}: ${error}`, "bad"); return; }
  decir(si ? "Se empieza a contar lo que gasta la casa." : "Ya no se cuenta lo que gasta la casa.");
  await inetLeer("gasto");
};

/* ================================ informe ================================ */
const inetFecha = () => { const d = new Date(), dos = (n) => String(n).padStart(2, "0"); return `${d.getFullYear()}-${dos(d.getMonth() + 1)}-${dos(d.getDate())}`; };
function inetPintarInforme() {
  const t = inetDe("informe"), caja = $("#inet-informe"), leer = $("#inet-leer");
  leer.hidden = !t;
  leer.textContent = inet.hoja ? "Ver menos" : "Leerlo entero";
  leer.setAttribute("aria-expanded", String(inet.hoja));
  if (!t) { paint(caja, inetSinDatos("informe", "el informe")); return; }
  const lineas = t.trim().split("\n"), fin = lineas.indexOf("", 3), ver = inet.hoja || fin < 0 ? lineas : lineas.slice(0, fin);
  paint(caja, `${inetViejo("informe")}<div class="inf"><p>Los cortes y las pruebas de los últimos 30 días, escritos para enviarlos al reclamar.</p><div class="hoja${inet.hoja ? " entera" : ""}" id="inet-hoja" data-hoja="1"${inet.hoja ? ' tabindex="0" role="region" aria-label="Informe entero"' : ""}><b>${esc(ver[0])}</b>\n${esc(ver.slice(1).join("\n"))}</div>` +
    `<div class="btn-row">${inetBoton("inet-copiar", "Copiar", "copy")}<a class="btn" href="${INET_RUTAS.informe}" download="informe-de-internet-${inetFecha()}.txt" data-bajar="1">${icon("download", "ico-sm")}Descargar</a></div></div>`);
}
acciones["inet-hoja"] = () => { inet.hoja = !inet.hoja; inetPintarInforme(); };
/** El portapapeles moderno solo existe en localhost o con https; desde el móvil se copia a la antigua. */
async function inetAlPortapapeles(texto) {
  try { await navigator.clipboard.writeText(texto); return true; } catch (_) { /* se intenta con una caja de texto */ }
  const a = document.createElement("textarea"), antes = document.activeElement;
  a.value = texto; a.className = "sr-only"; a.setAttribute("readonly", "");
  document.body.append(a);
  a.select();
  let bien = false;
  try { bien = document.execCommand("copy"); } catch (_) { bien = false; }
  a.remove();
  if (antes && antes.focus) antes.focus();
  return bien;
}
acciones["inet-copiar"] = async () => {
  const bien = await inetAlPortapapeles(inetDe("informe") || "");
  toast(bien ? "Informe copiado: pégalo en el mensaje a tu proveedor" : "El navegador no dejó copiar. Usa «Descargar».", bien ? "good" : "warn");
};

/* ================================ la vista ================================ */
const inetPintar = { cortes: inetPintarCortes, vel: inetPintarVel, sitios: inetPintarWifi, gasto: inetPintarGasto, informe: inetPintarInforme, prefs: inetPintarAjuste };
const INET_TODO = () => [`cortes-${inet.horas}`, "vel", "sitios", "gasto", "informe"];
/** Lo que ha cambiado de estado se lee ya; lo demás, como mucho una vez por minuto. */
function inetAlDia(ya) {
  const k = `cortes-${inet.horas}`, t = inetLeido[k];
  if (ya || !t || Date.now() - t.cuando > INET_CADA) void inetLeer(k);
  if (ya || !inetLeido.gasto || Date.now() - inetLeido.gasto.cuando > INET_CADA) void inetLeer("gasto");
  if (ya) void inetLeer("informe");
}
let inetAntes = "";
alLlegar("internet_check", (d) => { inetVista.paso(d); });
alLlegar("internet", (net) => {
  if (state.view !== "internet") return;
  inetVista.pintar(net);
  const clave = net ? `${net.status}|${net.outage ? net.outage.started_at : ""}` : "";
  if (net && net.status) { inetAlDia(clave !== inetAntes && inetAntes !== ""); inetAntes = clave; }
  inetPintarWifi();
});
acciones["inet-releer"] = (el) => inetLeer(el.dataset.trozo);
acciones["inet-periodo"] = (el) => {
  const horas = Number(el.dataset.horas);
  if (horas === inet.horas) return;
  inet.horas = horas;
  inetPintarCortes();
  inetTender();
  void inetLeer(`cortes-${horas}`);
};
acciones["inet-tramos"] = () => { inet.tramos = !inet.tramos; inetPintarCortes(); };
acciones["inet-todos"] = () => { inet.todos = !inet.todos; inetPintarCortes(); };
/** Al cambiar de periodo la línea se tiende de izquierda a derecha, como el hilo cuando contesta. */
function inetTender() {
  $$("#inet-cortes-c .tiempo > svg").forEach((n, i) => animar(n, [{ clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 -8px 0 0)" }], MOV.tramo, MOV.llega, { delay: i * 40 }));
}
registrarVista("internet", {
  sub: () => (state.internet && state.internet.enabled === false ? "La vigilancia está apagada: solo se mide cuando lo pides" : "Se comprueba cada 30 segundos mientras la app está abierta"),
  entrar: () => { inetAntes = ""; return inetLeer(...INET_TODO()); },
  refrescar: () => inetLeer("sitios"),
  pintar: () => { inetVista.pintar(state.internet); INET_TODO().forEach((k) => inetPintar[k.split("-")[0]]()); },
});
/* El dibujo se hace a la medida de su caja: con otra anchura, otra línea y otros rótulos. */
const inetAngosto = () => typeof matchMedia === "function" && matchMedia("(max-width: 860px)").matches;
const INET_CAJAS = { linea: ["#inet-cortes-c", () => (inetAngosto() ? 32 : 36), () => inetPintarCortes()], gasto: ["#inet-gasto", () => (inetAngosto() ? 32 : 192), () => inetPintarGasto()] };
function inetMedida(k) {
  const [sel, resta] = INET_CAJAS[k], w = Math.round(($(sel).clientWidth || 0) - resta());
  const otra = w > 120 && Math.abs(w - inet.ancho[k]) > 2;
  if (otra) inet.ancho[k] = w;
  return otra;
}
if (typeof ResizeObserver === "function") {
  for (const k of Object.keys(INET_CAJAS)) new ResizeObserver(() => { if (inetMedida(k)) INET_CAJAS[k][2](); }).observe($(INET_CAJAS[k][0]));
}
if (typeof IntersectionObserver === "function") {   // Ajustes es de otra vista: esto se lee cuando su panel asoma
  new IntersectionObserver(([e]) => { if (e.isIntersecting) void inetLeer("prefs", "vel"); }).observe($("#aj-velocidad"));
}
document.addEventListener("submit", (ev) => {
  const f = ev.target.closest && ev.target.closest("[data-inet-plan]");
  if (f) { ev.preventDefault(); void inetGuardarPlan(f); }
});
