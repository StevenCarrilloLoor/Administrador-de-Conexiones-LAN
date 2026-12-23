/* movimiento.js: lo que se mueve fuera del hilo. Solo cuando cambia un dato: nada se anima al abrir ni por reloj.
   pintarVivo(el, html)   como paint(), y además: los números con data-cifra que cambiaron giran, y lo que lleva
                          data-sitio y cambió de lugar va hasta el nuevo en vez de saltar.
   Con «reducir movimiento», la pestaña oculta o la vista cerrada, es paint() y nada más. */
"use strict";

/* Los primeros datos no son un cambio: hasta que está todo leído no se mueve nada. */
let panelAbierto = false;
alLlegar("abierto", () => { panelAbierto = true; });

const MOV = { tramo: 320, color: 160, pieza: 260, llega: "cubic-bezier(.2,.8,.2,1)", encaja: "cubic-bezier(.3,1.5,.5,1)", viaja: "cubic-bezier(.45,0,.2,1)" };
let movQuieto = null;
function sinMovimiento() {
  if (typeof matchMedia !== "function" || typeof Element === "undefined" || !Element.prototype.animate) return true;
  if (!movQuieto) movQuieto = matchMedia("(prefers-reduced-motion: reduce)");
  return movQuieto.matches || document.hidden;
}
const seVe = (el) => !!(el && el.isConnected && el.getClientRects && el.getClientRects().length);
function animar(n, marcos, ms, curva, mas) {
  return !n || sinMovimiento() ? null : n.animate(marcos, { duration: ms, easing: curva, fill: "backwards", ...mas });
}
function nodo(etiqueta, props, ...hijos) {
  const n = Object.assign(document.createElement(etiqueta), props || {});
  n.append(...hijos.filter((h) => h != null));
  return n;
}
/** Pone un texto; si lo único que cambió es un número, gira ese número. */
function girar(n, antes, ahora) {
  const A = String(antes).split(/(\d+)/), B = String(ahora).split(/(\d+)/);
  if (sinMovimiento() || !seVe(n) || A.length !== B.length || A.some((x, i) => i % 2 === 0 && x !== B[i])) { n.textContent = ahora; return; }
  n.replaceChildren(...B.map((x, i) => {
    if (i % 2 === 0 || x === A[i]) return x;
    const sube = Number(x) > Number(A[i]) ? 1 : -1;
    const va = nodo("span", { className: "va", textContent: A[i] }), viene = nodo("span", { className: "viene", textContent: x });
    va.setAttribute("aria-hidden", "true");
    const r = nodo("span", { className: "rueda" }, va, viene);
    va.animate([{ transform: "none" }, { transform: `translateY(${-105 * sube}%)` }], { duration: MOV.pieza, easing: MOV.llega, fill: "forwards" });
    const fin = () => { if (r.isConnected) r.replaceWith(x); };
    viene.animate([{ transform: `translateY(${105 * sube}%)` }, { transform: "none" }], { duration: MOV.pieza, easing: MOV.llega }).finished.then(fin, fin);
    return r;
  }));
}
/** El texto de un nodo que se queda: recuerda lo último que se le puso. */
function ponerTexto(n, t) {
  if (!n) return;
  const nuevo = String(t == null ? "" : t), antes = n.dataset.t;
  if (antes === nuevo) return;
  n.dataset.t = nuevo;
  if (antes == null) n.textContent = nuevo; else girar(n, antes, nuevo);
}
/** [largo, corto] en un nodo que se queda. */
function ponerDos(n, v) {
  if (!n) return;
  const [largo, corto] = Array.isArray(v) ? v : [v, v];
  if (sinMovimiento() && typeof n.replaceChildren !== "function") { n.textContent = largo; return; }
  if (!n.firstElementChild || !n.firstElementChild.classList.contains("largo")) {
    n.replaceChildren(nodo("span", { className: "largo" }), nodo("span", { className: "corto" }));
  }
  ponerTexto(n.firstElementChild, largo);
  ponerTexto(n.lastElementChild, corto);
}
function pintarVivo(el, html) {
  if (!el) return false;
  if (!panelAbierto || sinMovimiento() || !seVe(el)) return paint(el, html);
  const cifras = new Map($$("[data-cifra]", el).map((n) => [n.dataset.cifra, n.textContent]));
  const sitios = new Map($$("[data-sitio]", el).map((n) => [n.dataset.sitio, n.getBoundingClientRect()]));
  if (!paint(el, html)) return false;
  $$("[data-cifra]", el).forEach((n) => {
    const antes = cifras.get(n.dataset.cifra);
    if (antes != null && antes !== n.textContent) girar(n, antes, n.textContent);
  });
  if (!sitios.size) return true;
  $$("[data-sitio]", el).forEach((n) => {
    const a = sitios.get(n.dataset.sitio), b = n.getBoundingClientRect();
    if (!a) { animar(n, [{ opacity: 0, transform: "translateY(-8px)" }, { opacity: 1, transform: "none" }], MOV.pieza, MOV.llega); return; }
    const x = a.left - b.left, y = a.top - b.top;
    if (Math.abs(x) + Math.abs(y) > .5) animar(n, [{ transform: `translate(${x}px,${y}px)` }, { transform: "none" }], MOV.tramo, MOV.viaja);
  });
  return true;
}
/** Una caja que crece o encoge con lo que se le pone dentro, en vez de dar un salto. */
function crecer(cajas, cambia) {
  const c = cajas.filter(seVe);
  if (!c.length || sinMovimiento()) { cambia(); return; }
  const de = c.map((n) => n.getBoundingClientRect().height);
  c.forEach((n) => n.getAnimations().forEach((a) => { if (a.id === "alto") a.cancel(); }));
  cambia();
  const a = c.map((n) => n.getBoundingClientRect().height);
  if (a.every((h, i) => Math.abs(h - de[i]) < 1)) return;
  c.forEach((n, i) => {
    const m = animar(n, [{ height: `${de[i]}px` }, { height: `${a[i]}px` }], MOV.tramo, MOV.llega, { id: "alto" });
    if (!m) return;
    n.classList.add("cambiando");
    const fin = () => n.classList.remove("cambiando");
    m.finished.then(fin, fin);
  });
}
/** Lo que acaba de pasar, para quien usa un lector de pantalla. */
function decir(t) { const v = $("#voz"); if (v) v.textContent = t; }
