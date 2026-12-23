/* dibujo.js: el hilo de internet como HTML. Una sola línea que se corta en el tramo que falla.
   htmlHiloVivo()   el que se mueve (lo anima hilo.js): PC, router, internet y, si se pide, las páginas.
   htmlHilo({...})  el mismo, quieto, para los estados que no se animan.
   htmlHiloLibre()  con cualquier objeto: «¿Qué le pasa?» de un equipo.
   Sin style= ni on…=: la CSP del panel no los admite. Todo texto que venga de fuera entra ya escapado aquí. */
"use strict";

const HILO_Y = 72;   // altura a la que va la línea, de 132
const HILO_OBJ = {
  pc: `<svg viewBox="0 0 116 132" aria-hidden="true"><path class="cuerpo" d="M8 22h88a6 6 0 0 1 6 6v58a6 6 0 0 1-6 6H8a6 6 0 0 1-6-6V28a6 6 0 0 1 6-6z"/><path class="raya" d="M2 80h100 M52 92v22 M30 116h44"/><g class="tenue"><path class="raya renglon" pathLength="1" d="M16 38h34"/><path class="raya renglon" pathLength="1" d="M16 50h52"/><path class="raya renglon" pathLength="1" d="M16 62h24"/></g><path class="lleno" d="M102 64h9a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3h-9z"/></svg>`,
  router: `<svg viewBox="0 0 140 132" aria-hidden="true"><g class="ant ant-i"><path class="raya" d="M34 54L26 14"/><path class="lleno" d="M26 9a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/></g><g class="ant ant-d"><path class="raya" d="M106 54l8-40"/><path class="lleno" d="M114 9a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/></g><path class="cuerpo" d="M20 54h100a7 7 0 0 1 7 7v24a7 7 0 0 1-7 7H20a7 7 0 0 1-7-7V61a7 7 0 0 1 7-7z"/><path class="lleno led" d="M36 69a4 4 0 1 1 0 8a4 4 0 1 1 0-8z"/><path class="lleno led" d="M52 69a4 4 0 1 1 0 8a4 4 0 1 1 0-8z"/><path class="lleno led" d="M68 69a4 4 0 1 1 0 8a4 4 0 1 1 0-8z"/><path class="raya tenue" d="M86 73h24"/><path class="raya" d="M4 104h132 M24 104v12 M116 104v12"/><path class="lleno" d="M13 64h-9a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z M127 64h9a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3h-9z"/></svg>`,
  equipo: `<svg viewBox="0 0 116 132" aria-hidden="true"><path class="lleno" d="M14 64H5a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z"/><path class="cuerpo" d="M22 36h72a8 8 0 0 1 8 8v56a8 8 0 0 1-8 8H22a8 8 0 0 1-8-8V44a8 8 0 0 1 8-8z"/></svg>`,
};
const HILO_POSTE = `<path class="cuerpo" d="M43 2h10v128H43z"/><path class="cuerpo" d="M8 20h80v8H8z M20 42h56v8H20z"/><path class="raya" d="M14 20v-8 M31 20v-8 M65 20v-8 M82 20v-8 M26 42v-7 M70 42v-7"/><path class="cuerpo" d="M60 84h18a3 3 0 0 1 3 3v22a3 3 0 0 1-3 3H60z M53 90h7 M53 106h7"/>`;
/** El poste de la calle. punto: cerrado (contesta) · vacio (no contesta) · abierto (no se sabe). */
function hiloPoste(punto, izq, der) {
  return `<svg viewBox="0 0 96 132" aria-hidden="true"><path class="hebra${izq === "nd" ? " nd" : ""}" d="M0 72H48"/><path class="hebra${der === "nd" ? " nd" : ""}" d="M48 72H96"/>${HILO_POSTE}<path class="cuerpo${punto === "abierto" ? " a-trozos" : ""}" d="M48 63a9 9 0 1 1 0 18a9 9 0 1 1 0-18z"/>${punto === "cerrado" ? '<path class="lleno" d="M48 67a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/>' : ""}</svg>`;
}
/** Una página web. e: ok · mal · nd · viva (lleva los renglones y la duda: hilo.css enseña una de las dos). */
function hiloPagina(e) {
  const dentro = e === "viva" ? '<path class="raya tenue p-lee" d="M20 62h42 M20 76h64 M20 90h30"/><path class="raya duda p-nose" d="M46 70a10 10 0 1 1 15 9c-4 2-5 4-5 8 M56 97h.01"/>'
    : e === "nd" ? '<path class="raya duda" d="M46 70a10 10 0 1 1 15 9c-4 2-5 4-5 8 M56 97h.01"/>'
    : e === "mal" ? '<path class="raya" d="M44 66l24 24 M68 66l-24 24"/>' : '<path class="raya tenue" d="M20 62h42 M20 76h64 M20 90h30"/>';
  return `<svg viewBox="0 0 116 132" aria-hidden="true"><path class="cuerpo" d="M12 28h88a6 6 0 0 1 6 6v70a6 6 0 0 1-6 6H12a6 6 0 0 1-6-6V34a6 6 0 0 1 6-6z"/><path class="raya" d="M6 46h100"/><path class="lleno" d="M18 34a3.4 3.4 0 1 1 0 6.8a3.4 3.4 0 1 1 0-6.8z M30 34a3.4 3.4 0 1 1 0 6.8a3.4 3.4 0 1 1 0-6.8z"/>${dentro}</svg>`;
}

const HILO_CALLE = `<div class="inet-calle" aria-hidden="true"><svg viewBox="0 0 372 84" preserveAspectRatio="xMidYMax slice"><path class="casas" d="M14 84V44L58 14L102 44V84z M120 84V56L148 36L176 56V84z M300 84V50L342 22L384 50V84z"/><path class="ventanas" d="M34 52h14v14H34z M64 52h14v14H64z M140 62h14v14h-14z M322 56h14v14h-14z"/></svg><i></i></div>`;

const hiloTira = (d) => `<svg class="tira" viewBox="0 0 100 132" preserveAspectRatio="none" aria-hidden="true"><path d="${d}"/></svg>`;
const HILO_RECTA = hiloTira("M0 72H100");
const HILO_CABO_I = '<svg class="cabo" viewBox="0 0 54 132" aria-hidden="true"><path d="M0 72c18 0 30 5 34 26"/><path class="fibra" d="M34 97l-6 13 M34 97l1 15 M34 97l8 11"/></svg>';
const HILO_CABO_D = '<svg class="cabo" viewBox="0 0 54 132" aria-hidden="true"><path d="M54 72c-18 0-30 4-35 21"/><path class="fibra" d="M19 92l-8 11 M19 92l-1 15 M19 92l6 13"/></svg>';
/* [largo, corto]: en el teléfono caben menos letras. */
function hiloDos(t) {
  if (!Array.isArray(t)) return esc(t);
  return `<span class="largo">${esc(t[0])}</span><span class="corto">${esc(t[1])}</span>`;
}
const hiloRotulo = (t, duda) => (t ? `<span class="h-rot${duda ? " h-rot-duda" : ""}">${duda ? "" : icon("x")}${hiloDos(t)}</span>` : "");
const HILO_CORTE = ["Se corta aquí", "Corte"];
/** Un tramo: ok · onda (a ratos) · roto (cortado) · suelto (sin enchufar) · vpn · puerta (falta entrar) · nd (no se sabe). */
function hiloTramo(t, rotulo = HILO_CORTE, duda) {
  if (t === "onda") return `<div class="h-tramo">${hiloTira("M0 72 C4 72 6 59 12 59 S20 85 28 85 S38 59 46 59 S56 85 64 85 S74 59 82 59 S94 72 100 72")}</div>`;
  if (t === "roto" || t === "vpn") {
    return `<div class="h-tramo roto${t === "vpn" ? " tubo" : ""}">${HILO_RECTA}${HILO_CABO_I}<span class="h-hueco"></span>${HILO_CABO_D}${HILO_RECTA}${hiloRotulo(t === "vpn" ? "VPN cortada" : rotulo)}</div>`;
  }
  if (t === "suelto") {
    return `<div class="h-tramo roto"><span class="h-hueco"></span><svg class="cabo" viewBox="0 0 54 132" aria-hidden="true"><path d="M54 72c-18 0-30 4-35 21"/><path class="clavija" d="M13 92h12v16H13z M16 108v6 M22 108v6"/></svg>${HILO_RECTA}${hiloRotulo("Suelto")}</div>`;
  }
  if (t === "puerta") return `<div class="h-tramo">${HILO_RECTA}<svg viewBox="0 0 64 132" aria-hidden="true"><path class="hoja" d="M8 22h48v96H8z"/><path class="hoja" d="M18 34h28v26H18z"/><path class="pomo" d="M44 78h.01"/></svg><span class="h-resto"></span></div>`;
  return `<div class="h-tramo${t === "nd" ? " nd" : ""}">${HILO_RECTA}${duda ? hiloRotulo(duda, true) : ""}</div>`;
}
/** «Responde en 230 ms, se pierde el 15 %»: en una ventana mediana se queda en su forma corta (.pie-largo). */
const hiloLargo = (t) => Array.isArray(t) && t[0].length > 26;
const HILO_MARCA = { ok: "check", mal: "x", nd: "unknown", aviso: "alert" };
const HILO_CLASE = { ok: "bien", mal: "mal", nd: "nose", aviso: "avi" };
function hiloPie(n, der) {
  if (!n.nombre) return "";
  const marca = n.estado ? `<span class="${HILO_CLASE[n.estado]}">${icon(HILO_MARCA[n.estado])}</span>` : "";
  return `<div class="h-pie${der ? " der" : ""}"><b>${marca}${hiloDos(n.nombre)}</b>${n.detalle ? `<span${hiloLargo(n.detalle) ? ' class="pie-largo"' : ""}>${hiloDos(n.detalle)}</span>` : ""}</div>`;
}
const hiloNd = (n) => (n.estado === "nd" ? " nd" : "");
/** El hilo quieto. pc, router, calle y pagina (opcional): {nombre, detalle, estado}. a, b y c: los tramos, de la PC hacia fuera. */
function htmlHilo({ pc, router, calle, pagina, a = "ok", b = "ok", c = "ok", punto = "cerrado", duda, alt }) {
  // Con «Las páginas» al lado, fuera queda sitio para la línea y poco más: el rótulo largo va antes de la pared.
  const dentro = !!pagina && (b === "vpn" || !!duda), fuera = !dentro && ["roto", "vpn", "puerta", "onda"].includes(b);
  return `<div class="hilo" role="img" aria-label="${esc(alt)}">
    <div class="h-obj izq${hiloNd(pc)}">${HILO_OBJ.pc}${hiloPie(pc)}</div>${hiloTramo(a)}
    <div class="h-obj${hiloNd(router)}">${HILO_OBJ.router}${hiloPie(router)}</div>${hiloTramo(fuera ? "ok" : b, HILO_CORTE, dentro ? duda : "")}
    <div class="h-fuera">${dentro ? hiloTramo("nd") : hiloTramo(b, HILO_CORTE, duda)}
      <div class="h-obj${hiloNd(calle)}">${hiloPoste(punto, b === "nd" ? "nd" : "ok", c)}${hiloPie(calle)}</div>
      ${pagina ? `${hiloTramo(c)}<div class="h-obj${hiloNd(pagina)}">${hiloPagina(pagina.estado)}${hiloPie(pagina, true)}</div><span class="h-fin"></span>`
        : `<div class="h-tramo h-cola${c === "nd" ? " nd" : ""}">${HILO_RECTA}</div>`}</div></div>`;
}
/** Hilo con cualquier objeto. nodos: [{obj:'pc'|'router'|'equipo', icono?, nombre, detalle, estado}]; tramos: uno menos. */
function htmlHiloLibre({ nodos, tramos, alt }) {
  return `<div class="hilo hilo-libre" role="img" aria-label="${esc(alt)}">${nodos.map((n, i) =>
    `<div class="h-obj${i ? "" : " izq"}${hiloNd(n)}">${HILO_OBJ[n.obj]}${n.icono ? `<span class="h-ico">${icon(n.icono)}</span>` : ""}${hiloPie(n)}</div>${i < tramos.length ? hiloTramo(tramos[i]) : ""}`).join("")}</div>`;
}

/* ---- El que se mueve: el mismo dibujo, con cada tramo dos veces (puntos debajo, hilo encima) y sus cortes ---- */
const HILO_TIRA_V = (k) => `<svg class="tira ${k}" data-tramo="100" viewBox="0 0 100 132" preserveAspectRatio="none" aria-hidden="true"><path class="hb" data-de="0" data-a="100" d="M0 72H100"/></svg>`;
const HILO_TRAMO_V = (k) => `<div class="h-tramo dt ${k}">${HILO_TIRA_V("base")}${HILO_TIRA_V("lleg")}</div>`;
const HILO_CORTE_V = (k) => `<div class="ct ${k}"><svg class="rt" aria-hidden="true"><path class="ri"/><path class="fibra fi"/><path class="rd"/><path class="fibra fd"/></svg>${hiloRotulo(HILO_CORTE)}</div>`;
const HILO_MARCAS_V = `<span class="v-nd">${icon("unknown")}</span><span class="v-ok">${icon("check")}</span><span class="v-mal">${icon("x")}</span>`;
const hiloPieV = (quien, nombre, der) => `<div class="h-pie${der ? " der" : ""}"><b>${HILO_MARCAS_V}${nombre}</b><span data-pie="${quien}"></span></div>`;
function htmlHiloVivo({ paginas = false } = {}) {
  const aqui = desdeEstaPC() ? '<span class="largo">Esta PC</span><span class="corto">La PC</span>' : "La PC";
  return `<div class="hilo" data-i="hilo" role="img" aria-label="">
    <div class="h-obj izq n0">${HILO_OBJ.pc}${hiloPieV("pc", aqui)}</div>
    <div class="t1b">${HILO_TRAMO_V("t1")}${HILO_CORTE_V("ct1")}</div>
    <div class="h-obj n1">${HILO_OBJ.router}${hiloPieV("router", "Router")}</div>${HILO_TRAMO_V("t2")}
    <div class="h-fuera"><div class="t2b">${HILO_TRAMO_V("t2")}${HILO_CORTE_V("ct2")}</div>
      <div class="h-obj n2"><svg viewBox="0 0 96 132" data-tramo="96" aria-hidden="true"><path class="hebra hb" data-de="0" data-a="48" d="M0 72H48"/><path class="hebra hb" data-de="48" data-a="96" d="M48 72H96"/>${HILO_POSTE}<path class="cuerpo nudo" d="M48 63a9 9 0 1 1 0 18a9 9 0 1 1 0-18z"/><path class="lleno nucleo" d="M48 67a5 5 0 1 1 0 10a5 5 0 1 1 0-10z"/></svg>${hiloPieV("internet", "Internet")}</div>
      ${paginas ? `${HILO_TRAMO_V("t3")}<div class="h-obj n3">${hiloPagina("viva")}${hiloPieV("paginas", "Las páginas", true)}</div><span class="h-fin"></span>` : HILO_TRAMO_V("t3 h-cola")}
    </div></div>`;
}
/** ¿Se mira desde la propia PC donde corre la app? Desde un móvil, «esta PC» no es lo que se tiene en la mano. */
function desdeEstaPC() { return ["localhost", "127.0.0.1", "[::1]", "::1", ""].includes(location.hostname || String(location.host || "").split(":")[0]); }
/** Los textos del servidor dicen «esta PC»: leídos desde otro aparato, es «la PC». */
function segunQuienMira(t) { return desdeEstaPC() ? String(t || "") : String(t || "").replace(/\bEsta PC\b/g, "La PC").replace(/\besta PC\b/g, "la PC"); }
