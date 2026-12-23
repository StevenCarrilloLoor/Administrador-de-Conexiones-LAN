/* wifi.js: Wi‑Fi de casa: qué tal llega a cada sitio. Cuelga de Internet.
   La señal de ahora se lee cada 2 s, y solo con esta vista abierta. Medir un sitio son unos 3 s, con principio y fin.
   En el dibujo cada sitio está tan lejos del router como «suena», no como mide la casa.
   Lo que ya se sabía se queda en pantalla aunque falle la lectura siguiente. */
"use strict";

const WIFI_TIC = 2000;            // señal en vivo
const WIFI_TIC_MIDE = 450;        // mientras se mide, una lectura por barra
const WIFI_LECTURAS = 6;          // las mismas que hace el servidor
const WIFI_BUSCA = 4500;          // lo que tarda Windows en buscar redes
const WIFI_ETIQUETAS = 5;         // con más sitios, tarjetas de una línea y la lista debajo
const WIFI_VUELVE = ["desconectado", "apagado"];   // se arreglan fuera de la app: se mira solo si ya está
const wifiEst = {
  todo: null,         // última respuesta buena de /api/wifi (o la que dice por qué no se puede)
  con: null,          // la conexión, al día con cada lectura de la señal
  visto: null,        // cuándo se leyó la señal por última vez
  corte: false,       // la última lectura falló: lo que se ve es de antes
  error: "", leyendo: false,
  sitios: null, historia: [], sitiosError: "",
  midiendo: null,     // {sitio, lecturas: [%]}
  fin: null,          // {bien, texto} de la última medida
  buscando: false, busca: null, turno: 0, ancho: 0,
};

/* Los mismos cortes que senal_en_palabras() del servidor: son también las zonas del dibujo. */
function wifiCalidad(p) {
  return p == null ? ["no se sabe", "none", "unknown"] : p >= 80 ? ["excelente", "ok", "check"] : p >= 60 ? ["buena", "ok", "check"] : p >= 40 ? ["justa", "warn", "alert"] : ["mala", "bad", "x"];
}
function wifiPalabras(p, corto) {
  const [q, c, i] = wifiCalidad(p);
  return `<b class="wifi-cal n-${c}">${icon(i, "ico-sm")}${p == null ? "No se sabe" : corto ? `${p} %` : `${p} %, ${q}`}</b>`;
}
const wifiCuando = (iso) => { const t = ficCuando(iso); return t === "—" ? "" : t; };
const wifiElDia = (iso) => { const t = wifiCuando(iso); return /^(hoy|ayer)/.test(t) ? t : `el ${t}`; };
const wifiPunto = (t) => (/[.!?…]$/.test(t) ? t : `${t}.`);
/* El mismo sitio medido en dos redes de la casa son dos sitios: ahí se dice cuál. */
function wifiNombre(s) {
  const igual = (wifiEst.sitios || []).filter((x) => x.place.toLowerCase() === s.place.toLowerCase());
  return igual.length > 1 && s.ssid ? `${s.place}, en «${s.ssid}»` : s.place;
}
const wifiTarda = (s) => (s.router_ms == null ? "No se sabe cuánto tarda" : `Tarda ${enteros(Math.max(1, Math.round(s.router_ms)))} ms en responder`);
const wifiPierde = (s) => (s.loss_pct > 0 ? `Pierde ${enteros(Math.round(s.loss_pct))} de cada 100 mensajes` : "");

/* =============================== el dibujo: cada sitio, tan lejos como suena =============================== */
const WIFI_M = { alto: 432, cx: 82, cy: 338, suelo: 384, minimo: 692 };
const wifiRadio = (p, w) => 60 + (100 - p) * (w - 152) / 100;
function wifiPunta(r, g) { return [WIFI_M.cx + r * Math.cos(g * Math.PI / 180), WIFI_M.cy - r * Math.sin(g * Math.PI / 180)].map(Math.round); }
const wifiPisa = (c, l, aire = 6) => c[0] < l[2] + aire && c[2] > l[0] - aire && c[1] < l[3] + aire && c[3] > l[1] - aire;
/** Busca a cada sitio un ángulo donde su tarjeta no pise a otra ni se salga. La distancia al router no se toca.
    sitios: [{p, nombre, lineas}] · ahora: % de esta PC o null. Si no caben las tarjetas enteras, todas van de una línea (y
    la lista, debajo); un sitio que ni así tiene hueco queda en un punto: nunca se calla. */
function wifiColocar(sitios, ahora, w) {
  for (let giro = 0; giro < 5 && sitios.length <= WIFI_ETIQUETAS; giro += 1) {
    const r = wifiReparto(sitios, ahora, w, false, giro);
    if (!r.puestos.some((s) => s.solo)) return r;
  }
  return wifiReparto(sitios, ahora, w, true, 0);
}
function wifiReparto(sitios, ahora, w, mini, giro) {
  const { cx, cy, suelo } = WIFI_M, router = [cx - 56, suelo - 104, cx + 56, suelo];
  const ocupado = [router], puestos = [], tope = (r, y0) => Math.asin(Math.min(1, (cy - y0) / r)) * 180 / Math.PI;
  sitios.forEach((s, i) => {
    const r = Math.max(74, wifiRadio(s.p, w)), pref = [2, 50, 14, 32, 64][(i + giro) % 5];
    const largo = Math.min(232, Math.max(176, 58 + 9 * s.nombre.length)), renglones = Math.ceil(s.nombre.length * 9 / (largo - 56));
    const cw = mini ? Math.min(204, 76 + 8 * s.nombre.length) : largo, ch = mini ? 34 : 62 + 21 * renglones + 17 * s.lineas;
    const angulos = Array.from({ length: 62 }, (_, k) => k * 2 - 6).sort((a, b) => Math.abs(a - pref) - Math.abs(b - pref));
    for (const g of angulos) for (const izq of [false, true]) {
      const [x, y] = wifiPunta(r, g), c = izq ? [x - 16 - cw, y - ch / 2, x + 10, y + ch / 2] : [x - 10, y - ch / 2, x + 16 + cw, y + ch / 2];
      if (c[0] < 6 || c[1] < 8 || c[2] > w - 6 || c[3] > suelo - 4 || ocupado.some((l) => wifiPisa(c, l))) continue;
      ocupado.push(c);
      puestos.push({ ...s, x, y, izq, cw, caja: c });
      return;
    }
    const alto = tope(r, 20), punto = (g) => { const [x, y] = wifiPunta(r, g); return [x - 8, y - 8, x + 8, y + 8, x, y]; };
    const libre = Array.from({ length: 120 }, (_, k) => punto(alto - k)).find((c) => c[2] < w - 6 && c[3] < suelo - 2 && !ocupado.some((l) => wifiPisa(c, l, 2))) || punto(Math.min(pref, alto));
    ocupado.push(libre.slice(0, 4));
    puestos.push({ ...s, x: libre[4], y: libre[5], solo: true });
  });
  // La PC va la última y busca hueco entre las tarjetas: así, al caminar, se mueve ella y no los sitios.
  let yo = null;
  if (ahora != null) {
    const r = Math.max(100, wifiRadio(ahora, w)), alto = Math.min(74, tope(r, 46));
    // Con su rótulo; si no cabe, sola; y si tampoco, un punto.
    const formas = { entera: [[-26, -30, 26, 30], [26, -14, 142, 14]], corta: [[-26, -30, 26, 30]], punto: [[-8, -8, 8, 8]] };
    const angulos = Array.from({ length: 180 }, (_, k) => alto - k / 2);
    for (const [forma, partes] of Object.entries(formas)) {
      const g = angulos.find((a) => { const [x, y] = wifiPunta(r, a); return partes.every((c) => y + c[1] > 8 && x + c[2] < w - 6 && y + c[3] < suelo - 2 && !ocupado.some((l) => wifiPisa([x + c[0], y + c[1], x + c[2], y + c[3]], l, 3))); });
      if (g == null && forma !== "punto") continue;
      const [x, y] = wifiPunta(r, g == null ? alto : g);
      yo = { x, y, forma, cajas: partes.map((c) => [x + c[0], y + c[1], x + c[2], y + c[3]]) };
      break;
    }
  }
  return { mini, puestos, yo };
}
function wifiFondo(w) {
  const { alto, cx, cy, suelo } = WIFI_M, r = (p) => wifiRadio(p, w), z = [[80, 5], [60, 3.5], [40, 2]];
  const circ = (x) => `M${cx - x} ${cy}a${x} ${x} 0 1 1 ${2 * x} 0a${x} ${x} 0 1 1 ${-2 * x} 0z`;
  const enSuelo = (p) => Math.round(cx + Math.sqrt(r(p) ** 2 - (suelo - cy) ** 2)), lin = [0, ...z.map(([p]) => enSuelo(p)), w];
  return `<svg viewBox="0 0 ${w} ${alto}" width="${w}" height="${alto}" aria-hidden="true"><defs><clipPath id="wifi-aire"><path d="M0 0h${w}v${suelo}H0z"/></clipPath></defs><g clip-path="url(#wifi-aire)"><path class="z4" d="M0 0h${w}v${alto}H0z"/><path class="z3" d="${circ(r(40))}"/><path class="z2" d="${circ(r(60))}"/><path class="z1" d="${circ(r(80))}"/>${
    z.map(([p, g]) => `<path class="onda" stroke-width="${g}" d="${circ(r(p))}"/>`).join("")}</g><path class="suelo" d="M0 ${suelo}h${w}v${alto - suelo}H0z"/>${
    z.map(([p, g]) => `<path class="onda" stroke-width="${g}" d="M${enSuelo(p)} ${suelo}v${alto - suelo}"/>`).join("")}</svg><div class="wifi-aparato h-obj" aria-hidden="true">${HILO_OBJ.router}</div>${
    ["Excelente", "Buena", "Justa", "Mala"].map((t, i) => `<span class="wifi-zona" data-x="${lin[i]}" data-w="${lin[i + 1] - lin[i]}">${t}</span>`).join("")}`;
}
const wifiBorrarBoton = (s) => `<button type="button" class="btn-icon wifi-x" data-hacer="wifi-borrar" data-sitio-id="${esc(s.id)}" aria-label="Borrar ${esc(wifiNombre(s))}" title="Borrar este sitio">${icon("trash", "ico-sm")}</button>`;
function wifiTarjeta(s, mini) {
  const clave = `data-sitio="s${esc(String(s.dato.place).toLowerCase())}|${esc(s.dato.ssid)}" data-x="${s.x}" data-y="${s.y}"`;
  if (s.solo) return `<li class="solo" ${clave}><span class="sr-only">${esc(s.nombre)}: ${s.p} %, ${wifiCalidad(s.p)[0]}</span></li>`;
  const nombre = `<b class="wifi-n">${esc(s.nombre)}</b>`;
  return mini ? `<li class="mini1${s.izq ? " izq" : ""}" ${clave}>${nombre}${wifiPalabras(s.p, true)}</li>`
    : `<li class="${s.izq ? "izq" : ""}" ${clave} data-w="${s.cw}">${nombre}${wifiPalabras(s.p)}<span>${esc(wifiTarda(s.dato))}</span>${wifiPierde(s.dato) ? `<span>${esc(wifiPierde(s.dato))}</span>` : ""}<span>Medido ${esc(wifiElDia(s.dato.timestamp))}</span>${wifiBorrarBoton(s.dato)}</li>`;
}
const wifiParaDibujar = () => (wifiEst.sitios || []).filter((s) => s.signal_pct != null).map((s) => ({ p: s.signal_pct, nombre: wifiNombre(s), lineas: wifiPierde(s) ? 3 : 2, dato: s }));
function wifiPintarMapa() {
  const caja = $("#wifi-mapa");
  if (!caja) return;
  const w = Math.max(WIFI_M.minimo, Math.round(wifiEst.ancho || WIFI_M.minimo));
  const ahora = wifiEst.con ? wifiEst.con.signal_pct : null, { mini, puestos, yo } = wifiColocar(wifiParaDibujar(), ahora, w);
  const html = `${wifiFondo(w)}${yo ? `<div class="wifi-yo ${yo.forma}" data-sitio="yo" data-x="${yo.x}" data-y="${yo.y}"><span class="h-obj" aria-hidden="true">${HILO_OBJ.pc}</span><b>${segunQuienMira("Esta PC, ahora")}</b></div>` : ""}<ol aria-label="Sitios medidos, de mejor a peor">${
    puestos.map((s) => wifiTarjeta(s, mini)).join("")}</ol>${wifiEst.sitios && !wifiEst.sitios.length ? '<p class="wifi-pista-m">Cada sitio que midas aparecerá aquí: cuanto mejor llega el Wi‑Fi, más cerca del router.</p>' : ""}`;
  const antes = new Map($$("[data-sitio]", caja).map((n) => [n.dataset.sitio, [Number(n.dataset.x), Number(n.dataset.y)]])), anchoIgual = caja.dataset.ancho === String(w);
  // Con todas las tarjetas a la vista, la lista de debajo sobra: la hoja la esconde (.pocos).
  $("#wifi-sitios").classList.toggle("pocos", !mini && !wifiEst.sitiosError && wifiSePuede() && puestos.length === (wifiEst.sitios || []).length);
  if (!paint(caja, html)) return;
  caja.dataset.ancho = w;
  // Dos números por nodo, y la CSP no admite style= en el HTML: van por CSSOM.
  $$("[data-x]", caja).forEach((n) => { n.style.left = `${n.dataset.x}px`; if (n.dataset.y) n.style.top = `${n.dataset.y}px`; if (n.dataset.w) n.style.width = `${n.dataset.w}px`; });
  if (!antes.size || !anchoIgual || !seVe(caja)) return;
  $$("[data-sitio]", caja).forEach((n) => {   // lo nuevo sale de donde está la PC; lo que cambió va a su sitio
    const de = antes.get(n.dataset.sitio) || antes.get("yo"), x = Number(n.dataset.x), y = Number(n.dataset.y);
    if (de && (de[0] !== x || de[1] !== y)) animar(n, [{ left: `${de[0]}px`, top: `${de[1]}px` }, { left: `${x}px`, top: `${y}px` }], MOV.tramo * 1.5, MOV.viaja);
  });
}

/* =============================== la señal de ahora y medir un sitio =============================== */
const WIFI_VIVO = `<h2 data-i="titulo"></h2><p data-i="donde"></p><div class="wifi-vivo"><span class="wifi-barra" role="img" data-i="barra"><i></i></span><b data-i="pct"></b></div><p class="wifi-pista" data-i="pista"></p>`;
function wifiMidiendoHtml(sitio) {
  return `<div class="wifi-midiendo"><h2 id="wifi-midiendo-t" tabindex="-1">Midiendo ${esc(sitio)}…</h2><p>Tarda unos 3 segundos. Deja la PC quieta.</p><div class="wifi-lect"><div class="wifi-l-n"><b data-i="pct"></b><span data-i="cal"></span></div><ol aria-label="Lecturas">${
    Array.from({ length: WIFI_LECTURAS }, (_, k) => `<li class="falta" data-l="${k}"><i></i></li>`).join("")}</ol></div>${
    desdeEstaPC() ? "" : `<p class="wifi-cual">${icon("laptop")}<span>Se mide la PC, no este móvil: llévala contigo a cada sitio.</span></p>`}</div>`;
}
function wifiPintarVivo() {
  const caja = $("#wifi-vivo"), m = wifiEst.midiendo, p = wifiEst.con ? wifiEst.con.signal_pct : null;
  if (!caja) return;
  paint(caja, m ? wifiMidiendoHtml(m.sitio) : WIFI_VIVO);
  const i = (n) => $(`[data-i="${n}"]`, caja);
  if (m) {
    const orden = [...m.lecturas].sort((a, b) => a - b), v = orden.length ? orden[Math.floor((orden.length - 1) / 2)] : null, [q, c, ico] = wifiCalidad(v);
    ponerTexto(i("pct"), v == null ? "…" : `${v} %`);
    const cal = v == null ? "" : `<span class="wifi-cal n-${c}">${icon(ico, "ico-sm")}Señal ${q}</span>`;
    if (i("cal").innerHTML !== cal) i("cal").innerHTML = cal;
    $$("[data-l]", caja).forEach((li, k) => {
      if (m.lecturas[k] == null || !li.classList.contains("falta")) return;
      li.classList.remove("falta");
      li.firstElementChild.style.height = `${Math.max(6, m.lecturas[k])}%`;
      animar(li.firstElementChild, [{ transform: "scaleY(0)" }, { transform: "scaleY(1)" }], MOV.pieza, MOV.llega);
    });
    return;
  }
  ponerTexto(i("titulo"), p == null ? "Señal sin leer" : `Señal ${wifiCalidad(p)[0]}`);
  ponerTexto(i("donde"), segunQuienMira("donde está esta PC ahora"));
  ponerTexto(i("pct"), p == null ? "No se sabe" : `${p} %`);
  i("barra").setAttribute("aria-label", p == null ? "Señal: no se sabe" : `Señal: ${p} %`);
  i("barra").classList.toggle("nd", p == null);
  i("barra").style.setProperty("--v", `${p || 0}%`);
  ponerTexto(i("pista"), wifiEst.corte ? `Sin lectura desde las ${FMT_HORA.format(wifiEst.visto || new Date())}. Se sigue intentando.` : "Camina con la PC y verás cómo cambia.");
}
function wifiPintarForma() {
  const f = $("#wifi-medir"), ocupado = !!wifiEst.midiendo;
  if (!f) return;
  f.hidden = ocupado;
  const fin = wifiEst.fin;
  paint($("#wifi-fin"), fin ? `<span class="${fin.bien ? "n-ok" : "n-bad"}">${icon(fin.bien ? "check" : "alert", "ico-sm")}</span><span>${esc(fin.texto)}</span>` : "");
  paint($("#wifi-nombres"), (wifiEst.sitios || []).map((s) => `<option value="${esc(s.place)}"></option>`).join(""));
  $("#wifi-cual").hidden = desdeEstaPC();
}
function wifiLlega(con) { wifiEst.con = con; wifiEst.visto = new Date(); wifiEst.corte = false; }
async function wifiMedir() {
  const campo = $("#wifi-sitio"), sitio = String(campo.value || "").split(/\s+/).filter(Boolean).join(" ");
  if (wifiEst.midiendo) return;
  campo.setAttribute("aria-invalid", sitio ? "false" : "true");
  if (!sitio) {
    wifiEst.fin = { bien: false, texto: "Escribe el nombre del sitio, por ejemplo «Cocina»." };
    wifiPintarForma(); campo.focus(); decir(wifiEst.fin.texto);
    return;
  }
  wifiEst.midiendo = { sitio, lecturas: [] };
  wifiEst.fin = null;
  wifiPintar();
  $("#wifi-midiendo-t").focus({ preventScroll: true });
  decir(`Midiendo ${sitio}. Tarda unos 3 segundos.`);
  void wifiSenal();
  let r = null, error = null;
  if (wifiEst.buscando) await wifiEst.busca;      // buscar redes saca un momento a la tarjeta de su canal: falsearía la medida
  try { r = await api("/api/wifi/spots", { method: "POST", body: JSON.stringify({ place: sitio }) }); } catch (e) { error = e; }
  wifiEst.midiendo = null;
  if (r) {
    const otro = (s) => !(s.place.toLowerCase() === r.place.toLowerCase() && s.ssid === r.ssid);
    wifiEst.sitios = [...(wifiEst.sitios || []).filter(otro), { ...r, timestamp: r.timestamp || new Date().toISOString() }].sort((a, b) => (b.signal_pct || 0) - (a.signal_pct || 0));
    wifiEst.fin = { bien: true, texto: `${r.place}: ${r.signal_pct == null ? "no se sabe la señal" : `${r.signal_pct} %, ${wifiCalidad(r.signal_pct)[0]}`}. ${wifiTarda(r)}.` };
    campo.value = "";
  } else {
    wifiEst.fin = { bien: false, texto: `No se pudo medir ${sitio}. ${wifiPunto(error.message)}` };
  }
  if (state.view !== "wifi") return;
  wifiPintar();
  $("#wifi-mide").focus({ preventScroll: true });
  decir(wifiEst.fin.texto);
  if (r) void wifiLeerSitios(); else if (error.status === 409) void wifiLeer();   // se quedó sin Wi‑Fi: que se vea por qué
  wifiProgramar(WIFI_TIC);
}

/* =============================== los sitios =============================== */
function wifiFila(s) {
  const m = wifiEst.midiendo, va = m && m.sitio.toLowerCase() === s.place.toLowerCase(), t = wifiCuando(s.timestamp);
  const clave = `data-sitio="f${esc(s.place.toLowerCase())}|${esc(s.ssid)}"`;
  if (va) return `<li class="va" ${clave}><div><b class="wifi-n">${esc(wifiNombre(s))}</b><span class="wifi-cal"><span class="fic-spin" aria-hidden="true"></span>Midiendo</span></div><span class="wifi-barra nd"></span><p>${s.id == null ? "Todavía sin medir" : `Antes: ${s.signal_pct == null ? "no se supo" : `${s.signal_pct} %, ${wifiCalidad(s.signal_pct)[0]}`}. ${esc(ficMayus(t))}`}</p></li>`;
  return `<li ${clave}><div><b class="wifi-n">${esc(wifiNombre(s))}</b>${wifiPalabras(s.signal_pct)}</div><span class="wifi-barra${s.signal_pct == null ? " nd" : ""}"${s.signal_pct == null ? "" : ` data-v="${s.signal_pct}"`} aria-hidden="true"><i></i></span><div class="wifi-f-pie"><p>${esc([wifiTarda(s), wifiPierde(s), ficMayus(t)].filter(Boolean).join(". "))}</p>${wifiBorrarBoton(s)}</div></li>`;
}
function wifiPintarSitios() {
  const caja = $("#wifi-sitios"), m = wifiEst.midiendo;
  if (!caja) return;
  let lista = wifiEst.sitios || [];
  if (m && !lista.some((s) => s.place.toLowerCase() === m.sitio.toLowerCase())) lista = [...lista, { place: m.sitio, id: null }];
  const n = lista.length, cabeza = (t, extra) => `<div class="panel-head"><h2>${t}</h2>${extra}</div>`;
  if (!wifiSePuede()) caja.classList.remove("pocos");
  const aviso = wifiEst.sitiosError ? `<div class="vacio">${icon("unknown", "ico-lg")}<div><b>No se pudieron leer los sitios medidos</b><p>${esc(wifiPunto(wifiEst.sitiosError))}${n ? " Los de abajo son los de la última lectura." : ""}</p><button type="button" class="btn btn-sm" data-hacer="wifi-releer-sitios">Volver a probar</button></div></div>` : "";
  const cuerpo = n ? `<ol class="wifi-lista">${lista.map(wifiFila).join("")}</ol>`
    : wifiEst.sitios ? `<div class="vacio">${icon("home", "ico-lg")}<div><b>Todavía no has medido ningún sitio</b><p>${wifiSePuede() ? "Lleva la PC a un sitio de la casa, escribe su nombre y pulsa «Mide aquí»." : "Cuando esta PC tenga Wi‑Fi podrás medir cómo llega a cada sitio."}</p></div></div>` : aviso ? "" : '<p class="loading wifi-carga">Leyendo los sitios medidos…</p>';
  pintarVivo(caja, cabeza(n > WIFI_ETIQUETAS ? "Todos los sitios" : "Sitios medidos", n > 1 ? `${n > WIFI_ETIQUETAS ? `<span class="count">${n} medidos</span>` : ""}<span class="panel-note">De mejor a peor</span>` : "") + aviso + cuerpo);
}
async function wifiLeerSitios() {
  try {
    const r = await api("/api/wifi/spots");
    wifiEst.sitios = r.places || []; wifiEst.historia = r.history || []; wifiEst.sitiosError = "";
  } catch (e) { wifiEst.sitiosError = e.message; }
  if (state.view === "wifi") { wifiPintarSitios(); wifiPintarForma(); wifiPintarMapa(); }
}
acciones["wifi-releer-sitios"] = () => wifiLeerSitios();
acciones["wifi-borrar"] = async (el) => {
  const id = Number(el.dataset.sitioId), s = (wifiEst.sitios || []).find((x) => x.id === id);
  if (!s) return;
  const mias = (lista) => lista.filter((x) => x.place.toLowerCase() === s.place.toLowerCase() && x.ssid === s.ssid);
  // Borrar la última dejaría a la vista la medida anterior del mismo sitio: se borran todas las suyas.
  let ids = mias(wifiEst.historia).map((x) => x.id);
  if (!ids.includes(id)) ids = [id, ...ids];
  const ok = await dialogo({ titulo: `¿Borrar «${s.place}»?`, texto: `${ids.length === 1 ? "Se borra su medida" : `Se borran sus ${ids.length} medidas`}. No se puede deshacer, pero puedes volver a medirlo.`, confirmar: "Borrar", peligro: true });
  if (!ok) return;
  let fallo = "";
  for (const x of ids) {
    try { await api(`/api/wifi/spots/${x}`, { method: "DELETE" }); } catch (e) { if (e.status !== 404) fallo = e.message; }   // 404: ya no estaba
  }
  if (fallo) toast(`No se pudo borrar «${s.place}» del todo. ${wifiPunto(fallo)}`, "bad"); else toast(`Se borró «${s.place}».`, "good");
  if (!fallo) wifiEst.sitios = wifiEst.sitios.filter((x) => x.id !== id);
  await wifiLeerSitios();
  const campo = $("#wifi-sitio");
  if (campo && !wifiEst.midiendo && state.view === "wifi" && seVe(campo)) $("#wifi-mide").focus({ preventScroll: true });
};

/* =============================== el canal y las redes de los vecinos =============================== */
const wifiCasita = (cl) => `<svg class="wifi-casa${cl}" viewBox="0 0 28 26" aria-hidden="true"><path d="M3 24V11L14 3l11 8v13z"/><path class="v" d="M11 15h6v9h-6z"/></svg>`;
/* «Vecina (2), FIBRA-1 y 3 que no dicen su nombre». */
function wifiQuienes(nombres) {
  const veces = new Map();
  (nombres || []).forEach((n) => { if (n) veces.set(n, (veces.get(n) || 0) + 1); });
  const ocultas = (nombres || []).filter((n) => !n).length, dicen = [...veces].map(([n, k]) => (k > 1 ? `${n} (${k})` : n));
  if (!dicen.length) return !ocultas ? "" : ocultas === 1 ? "No dice su nombre" : "No dicen su nombre";
  const van = dicen.slice(0, 6), resto = dicen.length - van.length;
  const fin = [resto ? `${resto} más` : "", ocultas ? `${ocultas} que no ${ocultas === 1 ? "dice" : "dicen"} su nombre` : ""].filter(Boolean);
  return fin.length ? `${[...van, ...fin.slice(0, -1)].join(", ")} y ${fin[fin.length - 1]}` : van.join(", ");
}
/* Con canales anchos, 36 y 40 son el mismo hueco: el tuyo ya lo cuenta. */
function wifiMismoHueco(a, b, y) {
  const salto = { 40: 2, 80: 4 }[y.width_mhz];
  if (y.band !== "5" || !salto) return a === b;
  const h = (c) => (c < 100 ? `a${Math.floor((c - 36) / 4 / salto)}` : c < 149 ? `m${c}` : `b${Math.floor((c - 149) / 4 / salto)}`);
  return h(a) === h(b);
}
function wifiCanalHtml() {
  const t = wifiEst.todo, a = t.analysis || {}, yo = a.current_channel, rec = a.recommendation;
  const quienes = (c) => { const q = wifiQuienes(c.names); return q ? `<small>${esc(q)}</small>` : ""; };
  const hora = t.searched_at ? `Redes buscadas ${horaDe(t.searched_at)}` : wifiEst.buscando ? "" : "No se sabe a qué hora se buscaron las redes";
  const ocupado = wifiEst.buscando ? ' aria-disabled="true" aria-busy="true"' : "", texto = wifiEst.buscando ? '<span class="fic-spin" aria-hidden="true"></span>Buscando redes…' : "Buscar redes otra vez";
  const cabeza = `<div class="panel-head"><h2>Canal</h2><span class="panel-note">${esc(hora)}</span><button type="button" class="inline-link wifi-otra" data-hacer="wifi-buscar"${ocupado}>${texto}</button></div>`;
  let titulo, consejo, filas = "";
  if (!yo) {
    titulo = "No se sabe si te conviene otro canal";
    consejo = "En la última búsqueda, Windows no vio tu propia red. Búscalas otra vez.";
  } else {
    const n = yo.networks || 0;
    titulo = rec ? `El canal ${rec.channel} está más libre que el tuyo` : `Tu canal, el ${yo.channel}, está bien`;
    consejo = rec ? rec.text : "Ningún otro mejora lo bastante como para entrar en el router a cambiarlo.";
    if (!(a.channels || []).length) {
      titulo = `Tu Wi‑Fi usa el canal ${yo.channel}`;
      consejo = `${n ? `También ${n === 1 ? "emite 1 red" : `emiten ${n} redes`} de tus vecinos. ` : ""}${yo.band === "6" ? "En 6 GHz la aplicación no compara unos canales con otros." : "Emite tan ancho que no queda otro hueco igual con el que compararlo."}`;
    }
    const otros = (a.channels || []).filter((c) => !wifiMismoHueco(c.channel, yo.channel, yo));
    filas = [...otros, { ...yo, mio: true }].sort((x, y) => x.channel - y.channel).map((c) => {
      const k = c.networks || 0, mejor = rec && c.channel === rec.channel && !c.mio, casas = Math.min(27, k);
      const que = k ? plural(k, "red vecina", "redes vecinas") : c.mio ? "nadie más" : "Libre";
      return `<li class="${c.mio ? "mio" : mejor ? "mejor" : ""}" data-sitio="c${esc(c.channel)}"><b>${esc(c.channel)}</b><span class="wifi-casas${casas + (c.mio ? 1 : 0) > 5 ? " muchas" : ""}">${c.mio ? wifiCasita(" mia") : ""}${wifiCasita("").repeat(casas)}</span><span class="wifi-q-red"><span>${c.mio ? "Tu Wi‑Fi y " : ""}${que}</span>${quienes(c)}</span>${mejor ? '<span class="tag accent">El más libre</span>' : ""}</li>`;
    }).join("");
  }
  return `${cabeza}<div class="wifi-can"><div class="wifi-can-t"><h3>${esc(titulo)}</h3><p>${esc(consejo).replace(/(canal|hay|emiten) (\d+)/g, "$1&nbsp;$2")}</p></div>${filas ? `<ul class="wifi-canales">${filas}</ul>` : ""}<button type="button" class="btn wifi-otra-m" data-hacer="wifi-buscar"${ocupado}>${texto}</button></div>`;
}
/* Windows contesta enseguida y la lista nueva sale en la lectura siguiente, unos 4 s después. */
async function wifiBuscar(pedida) {
  if (wifiEst.buscando || wifiEst.midiendo) return;
  let acaba;
  wifiEst.buscando = true;
  wifiEst.busca = new Promise((r) => { acaba = r; });
  wifiPintarMas();
  if (pedida) decir("Buscando redes. Tarda unos 4 segundos.");
  let fallo = "";
  try {
    await wifiTraer("?scan=true");
    for (let vez = 0; vez < 3; vez += 1) {
      await new Promise((r) => { setTimeout(r, WIFI_BUSCA); });
      await wifiTraer("");
      if (!wifiEst.todo.searching) break;
    }
  } catch (e) { fallo = e.message; }   // se queda la lista de antes, con su hora
  wifiEst.buscando = false;
  acaba();
  if (state.view !== "wifi") return;
  wifiPintar();
  if (fallo && pedida) toast(`No se pudieron buscar las redes. ${wifiPunto(fallo)}`, "bad");
  else if (pedida) decir("Redes buscadas.");
}
acciones["wifi-buscar"] = () => wifiBuscar(true);

/* =============================== tu conexión =============================== */
function wifiConexionHtml() {
  const c = wifiEst.con, yo = ((wifiEst.todo || {}).analysis || {}).current_channel, no = '<span class="unk">No se sabe</span>';
  const banda = yo && yo.channel === c.channel && yo.band ? `, en ${String(yo.band).replace(".", ",")} GHz` : "", mb = (v) => (v == null ? no : `${esc(v >= 10 ? enteros(Math.round(v)) : FMT_NUM1.format(v))} Mbps`);
  const fila = (k, v, sub = "") => `<dt>${k}</dt><dd>${v}${sub ? `<span class="sub">${sub}</span>` : ""}</dd>`;
  return `<div class="panel-head"><h2>Tu conexión</h2><span class="panel-note">${wifiEst.corte ? `Leída a las ${FMT_HORA.format(wifiEst.visto || new Date())}` : "Ahora mismo"}</span></div><div class="panel-body"><dl class="kv">${
    fila("Red", c.ssid ? esc(c.ssid) : no, c.secured == null ? "" : c.secured ? "Pide contraseña" : "No pide contraseña")}${fila("Tipo", c.standard ? esc(c.standard) : no)}${fila("Canal", c.channel == null ? no : `${esc(c.channel)}${esc(banda)}`)}${
    fila("Señal", c.signal_pct == null ? no : `<span data-cifra="pct">${esc(c.signal_pct)}</span> %, ${wifiCalidad(c.signal_pct)[0]}`)}${fila("Recibe a", mb(c.rx_mbps))}${fila("Envía a", mb(c.tx_mbps), segunQuienMira("Entre esta PC y el router. No es la velocidad de internet."))}</dl></div>`;
}

/* =============================== cuando no se puede medir, y avisos =============================== */
const wifiPon = (obj, x, cl) => { const [, w, h] = HILO_OBJ[obj].match(/viewBox="0 0 (\d+) (\d+)"/); return HILO_OBJ[obj].replace("<svg ", `<svg class="${cl || ""}" x="${x}" y="28" width="${Math.round(108 * w / h)}" height="108" `); };
const wifiCandado = (x, y, abierto, cl) => `<g class="wifi-cand ${cl}" transform="translate(${x} ${y})"><path class="asa" d="${abierto ? "M9 24V13a9 9 0 0 1 17-4" : "M9 24V14a9 9 0 0 1 18 0v10"}"/><path class="caja" d="M4 22h28a3 3 0 0 1 3 3v19a3 3 0 0 1-3 3H4a3 3 0 0 1-3-3V25a3 3 0 0 1 3-3z"/><path class="ojo" d="M18 31v7"/></g>`;
const wifiArcos = (cl) => [66, 92, 118].map((r, i) => `<path class="arco${cl}" stroke-width="${[5, 4, 3][i]}" d="M${(104 + r * .73).toFixed(1)} ${Math.max(4, 82 - r * .68).toFixed(1)}A${r} ${r} 0 0 1 ${(104 + r * .73).toFixed(1)} ${Math.min(128, 82 + r * .68).toFixed(1)}"/>`).join("");
/* clave: [dibujo, rótulo izquierdo, rótulo derecho, en palabras, clase de los rótulos] */
const WIFI_ESCENAS = {
  cable: () => [`${wifiPon("pc", 44)}${wifiPon("router", 286)}<path class="cable nd" d="M150 87H280"/>`, "Esta PC, sin Wi‑Fi", "Router", "El Wi‑Fi de esta PC no está conectado. No se sabe si llega al router por cable.", ""],
  permiso: () => [`${wifiPon("router", 28)}${wifiArcos(" nd")}${wifiPon("pc", 292, "nd")}${wifiCandado(316, 46, false, "")}`, "Router", "Esta PC, sin permiso", "La señal del router no se puede leer: la PC tiene la lectura cerrada.", ""],
  tarjeta: () => [`${wifiPon("router", 28)}${wifiArcos("")}${wifiPon("pc", 292)}<path class="hueco" d="M246 62h24v40h-24z"/>`, "Router", "Sin tarjeta Wi‑Fi", "El router emite y esta PC no tiene con qué recibirlo.", ""],
  nose: () => [`${wifiPon("router", 28)}${wifiArcos(" nd")}${wifiPon("pc", 292)}`, "Router", "Esta PC, sin lectura", "No se sabe cómo llega el Wi‑Fi a esta PC.", ""],
  gemela: (red) => [`${wifiPon("router", 42)}${wifiPon("router", 284, "falsa")}${wifiCandado(168, 62, false, "bien")}${wifiCandado(236, 62, true, "mal")}`, `«${red}», la tuya`, `«${red}», sin contraseña`, "Dos redes con el mismo nombre: la tuya tiene candado y la otra no.", " mitad"],
  debil: (red) => [`${wifiPon("router", 74)}${wifiPon("pc", 268)}<path class="cable" d="M190 87H268"/>${wifiCandado(196, 40, true, "mal")}`, `«${red}»`, "Esta PC", "Tu red está mal protegida: el candado está abierto.", " mitad"],
};
const WIFI_MOTIVO = { sin_permiso: "permiso", sin_adaptador: "tarjeta", desconectado: "cable", apagado: "cable" };
/** Una pieza con dibujo: por qué no se puede medir, o un aviso. escena: clave de WIFI_ESCENAS. */
function wifiPieza({ escena, red = "", titulo, texto = "", hacer = "", boton = "", cab = "", grave = false }) {
  const [dibujo, a, b, voz, clase] = WIFI_ESCENAS[escena](red), t = (x) => esc(segunQuienMira(x));
  return `<section class="panel wifi-no${grave ? " grave" : ""}"><div class="wifi-escena h-obj" role="img" aria-label="${t(voz)}"><svg viewBox="0 0 440 168" aria-hidden="true"><path class="suelo" d="M0 132h440v36H0z"/>${dibujo}</svg><div class="wifi-rots e-${escena}${clase}" aria-hidden="true"><span>${t(a)}</span><span>${t(b)}</span></div></div><div class="wifi-no-t">${cab}<h2>${t(titulo)}</h2>${texto ? `<p>${t(texto)}</p>` : ""}${hacer ? `<h3>Qué hacer</h3><p class="h">${t(hacer)}</p>` : ""}${boton}</div></section>`;
}
const wifiMirar = () => `<div class="btn-row"><button type="button" class="btn" data-hacer="wifi-mirar"${wifiEst.leyendo ? ' aria-disabled="true" aria-busy="true"' : ""}>${wifiEst.leyendo ? "Mirando…" : "Volver a mirar"}</button></div>`;
const wifiSePuede = () => !!(wifiEst.todo && wifiEst.con);
function wifiNoHtml() {
  const t = wifiEst.todo;
  if (!t) {
    return wifiEst.error ? wifiPieza({ escena: "nose", titulo: "No se pudo leer el Wi‑Fi", texto: wifiPunto(wifiEst.error), boton: wifiMirar() }) : '<p class="loading">Leyendo el Wi‑Fi…</p>';
  }
  const fijo = ["sin_adaptador", "no_windows"].includes(t.reason);
  return wifiPieza({ escena: WIFI_MOTIVO[t.reason] || "nose", titulo: t.title || "No se pudo leer el Wi‑Fi", texto: t.explanation, hacer: t.action, boton: fijo ? "" : wifiMirar() });
}
function wifiAvisosHtml() {
  const t = wifiEst.todo, red = (wifiEst.con && wifiEst.con.ssid) || "";
  return ((t && t.analysis && t.analysis.warnings) || []).filter((a) => !a.accepted).map((a) => wifiPieza({
    escena: a.key === "red_gemela" ? "gemela" : "debil", red, grave: true, titulo: a.title, texto: a.text, hacer: a.action,
    cab: `<div class="wifi-no-cab"><span class="tag wifi-tag-alta">${icon("alert")}Riesgo ${esc({ alta: "alto", media: "medio", baja: "bajo" }[a.severity] || "alto")}</span>${a.seen_at ? `<span>Vista ${esc(horaDe(a.seen_at))}</span>` : ""}</div>`,
    boton: a.key === "red_gemela" && a.security_key ? `<div class="btn-row"><button type="button" class="btn" data-hacer="wifi-es-mia" data-clave="${esc(a.security_key)}">Es mía</button></div>` : "",
  })).join("");
}
acciones["wifi-mirar"] = () => wifiLeer(true);
acciones["wifi-es-mia"] = async (el) => {
  const clave = el.dataset.clave, marcar = (v) => { (((wifiEst.todo || {}).analysis || {}).warnings || []).forEach((a) => { if (a.security_key === clave) a.accepted = v; }); if (state.view === "wifi") wifiPintarAviso(); };
  el.setAttribute("aria-disabled", "true");
  try { await api("/api/security/accept", { method: "POST", body: JSON.stringify({ key: clave }) }); } catch (e) {
    el.removeAttribute("aria-disabled");
    toast(`No se pudo guardar. ${wifiPunto(e.message)}`, "bad");
    return;
  }
  marcar(true);
  if (seVe($("#wifi-mide"))) $("#wifi-mide").focus({ preventScroll: true });
  ofrecerDeshacer("Esa red queda como tuya: ya no se avisará de ella.", async () => { await api("/api/security/reopen", { method: "POST", body: JSON.stringify({ key: clave }) }); marcar(false); });
};

/* =============================== pintar y leer =============================== */
function wifiPintarAviso() { const c = $("#wifi-aviso"), h = wifiAvisosHtml(); if (c) { pintarVivo(c, h); c.hidden = !h; } }
function wifiPintarMas() {
  const c = $("#wifi-canal"), x = $("#wifi-conexion");
  if (!wifiSePuede() || !c || !x) return;
  pintarVivo(c, wifiCanalHtml());
  pintarVivo(x, wifiConexionHtml());
}
function wifiPintar() {
  if (!$("#wifi-senal")) return;
  const puede = wifiSePuede(), no = $("#wifi-no");
  $("#wifi-senal").hidden = !puede;
  $("#wifi-mas").hidden = !puede;
  no.hidden = puede;
  if (!puede) paint(no, wifiNoHtml());
  wifiPintarAviso();
  if (puede) { wifiMedirCaja(); wifiPintarVivo(); wifiPintarForma(); wifiPintarMapa(); wifiPintarMas(); }
  // Sin Wi‑Fi, los sitios medidos otro día siguen valiendo; pero una lista vacía ahí no dice nada.
  const lista = $("#wifi-sitios");
  lista.hidden = !puede && !(wifiEst.sitios || []).length && !(wifiEst.todo && wifiEst.sitiosError);
  wifiPintarSitios();
}
/* El dibujo ocupa lo que haya: se vuelve a repartir al cambiar el ancho. */
let wifiMirador = null;
function wifiMedirCaja() {
  const c = $("#wifi-mapa");
  if (!wifiMirador && typeof ResizeObserver === "function") {
    wifiMirador = new ResizeObserver(() => { const w = c.clientWidth; if (w && w !== wifiEst.ancho) { wifiEst.ancho = w; wifiPintarMapa(); } });
    wifiMirador.observe(c);
  }
  if (c.clientWidth) wifiEst.ancho = c.clientWidth;
}
async function wifiTraer(cola) {
  const t = await api(`/api/wifi${cola}`);
  wifiEst.todo = t; wifiEst.error = "";
  if (t.connection) wifiLlega(t.connection); else wifiEst.con = null;
}
async function wifiLeer(pedido) {
  if (wifiEst.leyendo) return;
  wifiEst.leyendo = true;
  if (pedido) wifiPintar();
  const habia = wifiSePuede();
  try { await wifiTraer(""); } catch (e) { if (wifiEst.todo) wifiEst.corte = true; wifiEst.error = e.message; }
  wifiEst.leyendo = false;
  if (state.view !== "wifi") return;
  wifiPintar();
  // Al llegar, si no se sabe de cuándo es la lista de redes, se busca: sin hora no diría nada.
  if (wifiSePuede() && !wifiEst.todo.searched_at) void wifiBuscar(false);
  if (wifiSePuede() !== habia || pedido) decir(wifiSePuede() ? `Señal ${wifiCalidad(wifiEst.con.signal_pct)[0]}.` : segunQuienMira((wifiEst.todo || {}).title || "No se pudo leer el Wi‑Fi."));
}
function wifiProgramar(ms) {
  const turno = ++wifiEst.turno;
  setTimeout(() => { if (turno === wifiEst.turno) void wifiSenal(); }, ms);
}
/* Una lectura de la señal, y se apunta la siguiente. */
async function wifiSenal() {
  const turno = ++wifiEst.turno, m = wifiEst.midiendo;
  if (state.view !== "wifi") return;
  if (!document.hidden && (wifiEst.con || WIFI_VUELVE.includes((wifiEst.todo || {}).reason))) {
    let r = null;
    try { r = await api("/api/wifi/signal"); } catch (_) { r = null; }
    if (state.view !== "wifi" || turno !== wifiEst.turno) return;
    const con = r && r.available ? r.connection : null;
    if (!r) wifiEst.corte = true;
    else if (!!con !== !!wifiEst.con || (con && wifiEst.con.bssid !== con.bssid)) { if (!m) await wifiLeer(); }   // cambió de red o de punto: se lee todo
    else if (con) {
      wifiLlega(con);
      if (m && wifiEst.midiendo === m && m.lecturas.length < WIFI_LECTURAS) m.lecturas.push(con.signal_pct);
    }
    if (wifiSePuede() && turno === wifiEst.turno) { wifiPintarVivo(); if (!wifiEst.midiendo) { wifiPintarMapa(); paint($("#wifi-conexion"), wifiConexionHtml()); } }
  }
  if (turno === wifiEst.turno) wifiProgramar(wifiEst.midiendo ? WIFI_TIC_MIDE : wifiEst.con ? WIFI_TIC : WIFI_TIC * 3);
}

const wifiForma = $("#wifi-medir");
if (wifiForma) wifiForma.addEventListener("submit", (e) => { e.preventDefault(); void wifiMedir(); });
registrarVista("wifi", {
  sub: () => "Qué tal llega a cada sitio de la casa",
  pintar: () => wifiPintar(),
  entrar: () => { wifiEst.fin = null; wifiProgramar(WIFI_TIC); return Promise.all([wifiLeer(), wifiLeerSitios()]); },
  salir: () => { wifiEst.turno += 1; },
});
