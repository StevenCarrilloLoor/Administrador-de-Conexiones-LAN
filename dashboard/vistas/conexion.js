/* conexion.js: el bloque de internet. Lo usan la portada y la vista Internet, así que dicen siempre lo mismo.
   vistaInternet(net)       de lo que manda el servidor (`current`) a lo que se lee y se dibuja. Sin tocar la página.
   crearConexion(sel, op)   el bloque puesto en una sección: .pintar(net) y .medir() («¿Qué falla?»).
   Se animan los cuatro estados del hilo vivo (hilo.js); los demás se dibujan quietos (dibujo.js). */
"use strict";

const horaDe = (iso) => { const t = cuando(iso); return /^\d/.test(t) && !t.includes(",") ? `hoy a las ${t}` : t.replace(", ", " a las "); };
/** «las 21:03» si fue hoy; «ayer a las 21:03» si no. Va detrás de «desde». */
const desdeLas = (iso) => { const t = cuando(iso); return t.includes(",") ? t.replace(", ", " a las ") : `las ${t}`; };
/** «hace 9 minutos», con la unidad entera: aquí es la cifra que se dice al proveedor. */
function haceCuanto(iso) {
  const m = Math.floor((Date.now() - toDate(iso).getTime()) / 60000);
  return m < 1 ? "hace menos de un minuto" : m < 60 ? `hace ${plural(m, "minuto", "minutos")}` : `hace ${durationText(m * 60)}`;
}
const NO_SE_SABE = ["No se sabe", "No se sabe"];
function piePc(net) {
  const medio = { wifi: "por Wi‑Fi", cable: "por cable", vpn: "por VPN" }[net.medium];
  const corto = { wifi: "Wi‑Fi", cable: "Por cable", vpn: "Por VPN" }[net.medium];
  const senal = net.medium === "wifi" && net.signal_pct != null ? net.signal_pct : null;
  return [`Conectada${medio ? ` ${medio}` : ""}${senal != null ? `, señal ${senal} %` : ""}`, `${corto || "Conectada"}${senal != null ? `, ${senal} %` : ""}`];
}
const responde = (ms, verbo = "Responde") => (ms == null ? [verbo, verbo] : [`${verbo} en ${fmtMs(ms)}`, fmtMs(ms)]);
function pieRouter(net) {
  const r = net.router || {};
  if (r.ok) return responde(r.ms);
  return net.internet && net.internet.ok ? ["No contesta, pero deja pasar internet", "Deja pasar"] : ["No contesta", "No contesta"];
}

/* Las cuatro capas llegan escritas del servidor, con la frase y su forma corta. Lo de arriba queda para cuando no vienen. */
const capaDe = (net, k) => (net.layers || []).find((c) => c.layer === k) || null;
function pieCapa(net, k, si) {
  const c = capaDe(net, k);
  return c && c.detail ? [segunQuienMira(c.detail), segunQuienMira(c.short || c.detail)] : si;
}

/* Lo que se lee y se dibuja en cada estado. `vivo` es el nombre del estado en hilo.js; sin él, `quieto` es el dibujo. */
function vistaInternet(net) {
  const base = { titulo: "", desde: "", frase: "", hacer: "", boton: "¿Qué falla?", azul: true, hora: "", voz: "",
    vivo: null, quieto: null, pies: { pc: NO_SE_SABE, router: NO_SE_SABE, internet: NO_SE_SABE, paginas: NO_SE_SABE }, cifra: ["No se sabe", ""] };
  const nd = (n) => ({ nombre: n, detalle: "No se sabe", estado: "nd" });
  if (net === undefined) {   // recién abierta la página: aún no ha llegado la primera respuesta
    return { ...base, clave: "leyendo", vivo: "nosesabe", titulo: "Leyendo tu red…", azul: false, ocupado: true, voz: "Leyendo el estado de internet." };
  }
  if (!net) {
    return { ...base, clave: "sin-leer", vivo: "nosesabe", titulo: "No se sabe cómo está internet", boton: "Medir ahora",
      frase: "La aplicación todavía no lo ha dicho.", voz: "No se sabe: no hay ninguna medición." };
  }
  if (net.enabled === false && !net.a_mano) {
    return { ...base, clave: "apagada", vivo: "nosesabe", titulo: "Internet no se está comprobando", boton: "Medir ahora", encender: true,
      frase: "La vigilancia está apagada, así que no se sabe cómo va. Puedes medirlo ahora o encenderla.", voz: "No se sabe: la vigilancia de internet está apagada.", cifra: null };
  }
  if (!net.status) {
    if (net.checking) {
      return { ...base, clave: "comprobando", titulo: net.title, frase: segunQuienMira(net.explanation), boton: "Midiendo…", ocupado: true,
        voz: "Comprobando la conexión.", cifra: ["Midiendo…", ""],
        quieto: { pc: { nombre: ["Esta PC", "La PC"], detalle: pieCapa(net, "pc", ""), estado: capaDe(net, "pc") ? "ok" : "nd" }, router: { nombre: "Router", detalle: "Midiendo…", estado: "nd" }, calle: { nombre: "Internet", detalle: "En espera", estado: "nd" }, pagina: { nombre: "Las páginas", detalle: "En espera", estado: "nd" }, a: "nd", b: "nd", c: "nd", punto: "abierto" } };
    }
    return { ...base, clave: "nosesabe", vivo: "nosesabe", titulo: net.title || "Sin una medición reciente", boton: "Medir ahora",
      frase: segunQuienMira(net.explanation) || net.error || "En cuanto se mida, sale aquí.", voz: "No se sabe: no hay una medición reciente." };
  }
  const i = net.internet || {}, d = net.dns || {}, pc = pieCapa(net, "pc", piePc(net)), router = pieCapa(net, "router", pieRouter(net));
  const inicio = net.outage && net.outage.started_at;
  const v = { ...base, clave: net.status, titulo: net.title, frase: segunQuienMira(net.explanation), hacer: segunQuienMira(net.action),
    hora: net.measured_at ? `Medido ${horaDe(net.measured_at)}` : "", desde: inicio ? `Desde ${desdeLas(inicio)}, y sigue.` : "",
    cifra: ["No hay", inicio ? `desde ${desdeLas(inicio)}` : ""], mal: true };
  const PC = { nombre: ["Esta PC", "La PC"], detalle: pc, estado: "ok" }, RO = { nombre: "Router", detalle: router, estado: "ok" };
  const no = ["Nadie de fuera contesta", "No contesta"], pag = nd("Las páginas");
  switch (net.status) {
    case "ok": {
      const pies = { pc, router, internet: pieCapa(net, "internet", responde(i.ms)),
        paginas: pieCapa(net, "dns", d.ok ? responde(d.ms, "Se encuentran") : d.ok === false ? ["No se encuentran", "No"] : ["Sin comprobar", "Sin comprobar"]) };
      if (net.slow === true) {   // lo dice el servidor, con sus últimas mediciones: una suelta no cambia el estado
        const [cuanto, perdida] = pies.internet[0].split(", ");
        return { ...v, clave: "lento", mal: false, desde: "", voz: "La línea llega a internet, pero a ratos.", aviso: true,
          cifra: ["A ratos", perdida || cuanto.charAt(0).toLowerCase() + cuanto.slice(1)],
          quieto: { pc: PC, router: RO, calle: { nombre: "Internet", detalle: pies.internet, estado: "aviso" }, pagina: { nombre: "Las páginas", detalle: pies.paginas, estado: d.ok ? "ok" : "nd" }, b: "onda" } };
      }
      return { ...v, vivo: "funciona", mal: false, azul: false, desde: "", hacer: "", pies, voz: segunQuienMira("Esta PC, el router e internet responden: la línea está entera."),
        cifra: ["Funciona", ""] };
    }
    case "proveedor":
      return { ...v, vivo: "corte", pies: { pc, router, internet: no, paginas: ["Sin comprobar", "Sin comprobar"] }, voz: segunQuienMira("Esta PC y el router responden. La línea se corta del router hacia fuera.") };
    case "router":
      return { ...v, vivo: "sinrouter", pies: { ...base.pies, pc, router: ["No contesta", "No contesta"] }, voz: segunQuienMira("La línea se corta entre esta PC y el router. Lo de fuera no se sabe."), cifra: ["No se sabe", "sin router no se ve"] };
    case "sin_red":
      return { ...v, voz: segunQuienMira("Esta PC no está enchufada a ninguna red."), cifra: ["No se sabe", segunQuienMira("esta PC no tiene red")],
        quieto: { pc: { nombre: ["Esta PC", "La PC"], detalle: "Sin red", estado: "mal" }, router: nd("Router"), calle: nd("Internet"), pagina: pag, a: "suelto", b: "nd", c: "nd", punto: "abierto" } };
    case "dns":
      return { ...v, voz: "Internet responde, pero no se encuentran las páginas.", cifra: ["Falla", "no se encuentran las páginas"],
        quieto: { pc: PC, router: RO, calle: { nombre: "Internet", detalle: responde(i.ms), estado: "ok" }, pagina: { nombre: "Las páginas", detalle: ["No se encuentran", "No"], estado: "mal" }, punto: "cerrado" } };
    case "vpn":
      return { ...v, voz: "La línea se corta dentro de la VPN.", quieto: { pc: { ...PC, detalle: "Por VPN" }, router: RO, calle: { nombre: "Internet", detalle: no, estado: "mal" }, pagina: pag, b: "vpn", c: "nd", punto: "vacio" } };
    case "portal":
      return { ...v, voz: "La red pide iniciar sesión antes de dejar salir.", cifra: ["Falta entrar", "la red pide iniciar sesión"],
        quieto: { pc: PC, router: RO, calle: { nombre: "Internet", detalle: "Falta entrar", estado: "nd" }, pagina: pag, b: "puerta", c: "nd", punto: "abierto" } };
    default:   // sin_distinguir, y cualquiera que el servidor añada
      return { ...v, voz: "No hay internet. No se sabe si falla el router o lo de fuera.",
        quieto: { pc: PC, router: nd("Router"), calle: { nombre: "Internet", detalle: no, estado: "mal" }, pagina: pag, a: "nd", b: "nd", c: "nd", punto: "vacio", duda: "En uno de los dos" } };
  }
}

/* La respuesta de POST /api/internet/check con la forma de `current`, para que «¿Qué falla?» y la vigilancia se lean igual. */
function comoActual(r, pasos, previa) {
  const paso = (k) => pasos[k] || {}, capa = (k) => (r.layers || []).find((c) => c.layer === k) || {};
  const de = (k) => ({ ok: paso(k).ok !== undefined ? paso(k).ok : capa(k).ok, ms: paso(k).ms ?? null });
  const sigue = previa && previa.outage && !previa.outage.ended_at && r.status !== "ok" && previa.status === r.status;
  return { enabled: !(previa && previa.enabled === false), a_mano: true, status: r.status, title: r.title, explanation: r.explanation, action: r.action,
    measured_at: r.measured_at, checking: false, medium: paso("pc").medium || (previa && previa.medium) || null,
    signal_pct: paso("pc").signal_pct ?? null, router: de("router"), internet: { ...de("internet"), loss_pct: paso("internet").loss_pct ?? null },
    dns: de("dns"), outage: sigue ? previa.outage : null, quality: r.quality || null, slow: r.slow ?? null, layers: r.layers || [] };
}

const PASO_FRASE = { pc: "Primero se pregunta al router.", router: "El router ya contestó. Ahora se pregunta fuera de casa.", internet: "Internet contesta. Falta ver si se encuentran las páginas." };
const RITMO = 420;        // una respuesta detrás de otra: con 3 y 21 ms llegarían a la vez y no se vería por dónde va
const CADA_CUANTO = 55000; // estando todo igual, la onda pasa como mucho una vez por minuto

/** El bloque de internet dentro de `sel`. paginas: añade «Las páginas» como cuarto punto.
    pie(v, net): lo llama en cada cambio; quien lo pasa pinta debajo del dibujo el «Qué hacer» y lo demás. */
function crearConexion(sel, { paginas = false, pie = null } = {}) {
  const raiz = $(sel), q = (k) => raiz.querySelector(`[data-i="${k}"]`), pieDe = (k) => raiz.querySelector(`[data-pie="${k}"]`);
  let motor = null, montado = false, ultima, midiendo = false, pasos = {}, cola = [], turno = null, pasada = 0, animada = 0, acabar = null;
  const angosto = typeof matchMedia === "function" ? matchMedia("(max-width: 860px)") : null, cuatro = () => paginas && !(angosto && angosto.matches);

  function montar() {
    if (montado) return;
    montado = true;
    raiz.innerHTML = `${HILO_CALLE}<div class="inet-txt"><div class="inet-que"><h2 data-i="titulo"></h2><p class="desde" data-i="desde" hidden></p><p class="inet-frase"><span data-i="frase"></span>${pie ? ' <span class="solo-movil" data-i="hora-m"></span>' : ""}</p></div>
      <div class="inet-hacer"><h3 data-i="hacer-t" hidden>Qué hacer</h3><p data-i="hacer" hidden></p><div class="btn-row"><button type="button" class="btn" data-i="medir" data-hacer="medir-internet">¿Qué falla?</button><button type="button" class="btn" data-i="encender" data-go="settings:aj-general" hidden>Encenderla</button><span class="inet-hora" data-i="hora"></span></div></div></div>
      ${htmlHiloVivo({ paginas })}<div data-i="quieto" hidden></div>`;
    raiz.classList.add("viva");
    raiz.classList.toggle("con-paginas", paginas);
    if (paginas && angosto && angosto.addEventListener) angosto.addEventListener("change", () => { if (ultima !== undefined && !midiendo) dibujo(vistaInternet(ultima)); });
    const puede = typeof ResizeObserver === "function" && typeof matchMedia === "function" && typeof requestAnimationFrame === "function" && document.createElementNS;
    if (!puede) return;
    motor = crearHilo(raiz);
    const hacer = raiz.querySelector(".inet-hacer");
    // En el teléfono la acera del dibujo se alarga hasta debajo del botón.
    new ResizeObserver(() => raiz.style.setProperty("--pie", angosto.matches ? `${hacer.getBoundingClientRect().height}px` : "0px")).observe(hacer);
  }
  const cajas = () => [raiz.querySelector(".inet-que"), raiz.querySelector(".inet-hacer")];
  const visible = () => !!motor && seVe(raiz);

  function textos(v) {
    ponerFijo("titulo", v.titulo);
    ponerFijo("frase", v.frase);
    const hacer = pie ? "" : v.hacer;
    const inicio = pie && v.desde && ultima && ultima.outage && ultima.outage.started_at;
    q("desde").hidden = !v.desde; if (v.desde) ponerTexto(q("desde"), inicio ? `Desde ${desdeLas(inicio)}, ${haceCuanto(inicio)}` : v.desde);
    q("hacer").hidden = q("hacer-t").hidden = !hacer; if (hacer) ponerTexto(q("hacer"), hacer);
    if (v.hora) ponerTexto(q("hora"), v.hora); else { q("hora").textContent = ""; delete q("hora").dataset.t; }
    const b = q("medir");
    b.textContent = v.boton;
    b.hidden = v.clave === "leyendo";
    raiz.setAttribute("aria-busy", String(!!v.ocupado));
    b.setAttribute("aria-disabled", String(!!v.ocupado));
    if (!v.ocupado || !midiendo) b.classList.toggle("btn-primary", v.azul && !v.ocupado);
    q("encender").hidden = !v.encender;
    q("hilo").setAttribute("aria-label", v.voz);
    if (pie) { ponerFijo("hora-m", v.hora ? `${v.hora}.` : ""); pie(v, ultima); }
  }
  function ponerFijo(k, t) { if (q(k).textContent !== t) q(k).textContent = t; }
  /** El rótulo de un punto; el largo de Internet se acorta en ventanas medianas. */
  function rotular(k, t) {
    const n = pieDe(k);
    ponerDos(n, t);
    if (n) n.classList.toggle("pie-largo", hiloLargo(t));
  }
  function pies(v, quien) {
    for (const k of ["pc", "router", "internet", "paginas"]) {
      if ((!quien || quien === k) && (paginas || k !== "paginas")) rotular(k, v.pies[k]);
    }
  }
  function dibujo(v) {   // hilo vivo o dibujo quieto
    const quieto = !v.vivo;
    raiz.classList.toggle("viva", !quieto);
    q("hilo").hidden = quieto;
    q("quieto").hidden = !quieto;
    if (quieto) paint(q("quieto"), htmlHilo({ ...v.quieto, pagina: cuatro() ? v.quieto.pagina : null, ...(cuatro() ? {} : sinPagina(v)), alt: v.voz }));
  }
  /* Sin el punto de las páginas, un fallo de nombres se cuenta en el último: «Las páginas, no se encuentran». */
  const sinPagina = (v) => (v.clave === "dns" ? { calle: v.quieto.pagina, punto: "vacio" } : {});

  function pintar(net) {
    montar();
    const antes = ultima;
    ultima = net;
    if (midiendo) return;                 // la medición en marcha manda; al acabar se pinta lo último
    const v = vistaInternet(net), va = antes == null ? null : vistaInternet(antes);
    const cambia = !va || va.clave !== v.clave || va.titulo !== v.titulo;
    const nueva = !!net && !!antes && net.measured_at !== antes.measured_at;
    const mueve = visible() && !sinMovimiento() && va && v.vivo && va.vivo && v.vivo !== "nosesabe";
    if (cambia && va && visible()) crecer(cajas(), () => textos(v)); else textos(v);
    dibujo(v);
    if (!v.vivo) return;
    if (mueve && (cambia || (nueva && Date.now() - animada > CADA_CUANTO))) {
      animada = Date.now();
      if (va.vivo === "nosesabe") pies(v, "pc");
      if (cambia) for (const k of ["router", "internet"]) ponerDos(pieDe(k), "Preguntando…");
      if (paginas) pies(v, "paginas");
      const ms = (x) => (x && x.ms != null ? x.ms : 0);
      motor.medicion(v.vivo, { cambia, fuera: (ms(net.internet) - ms(net.router)) * motor.T.porMs, alLlegar: (k) => pies(v, k) });
      if (cambia) decir(`${v.titulo}. ${v.voz}`);
      return;
    }
    pies(v);
    if (motor && (cambia || motor.estado !== v.vivo)) motor.fijar(v.vivo);
    else if (!motor) marcarSinMotor(v.vivo);
  }
  /* Sin el motor (navegador muy antiguo), el dibujo se pone de golpe con las mismas clases. */
  function marcarSinMotor(estado) {
    const finales = { funciona: "r0 r1 r2 r3", corte: "r0 r1 corte rotulo", sinrouter: "r0 sinrouter rotulo", nosesabe: "duda" };
    ["r0", "r1", "r2", "r3", "corte", "sinrouter", "duda", "rotulo"].forEach((c) => raiz.classList.toggle(c, finales[estado].split(" ").includes(c)));
  }

  /* ---- «¿Qué falla?»: cada respuesta del servidor es un paso del dibujo ---- */
  function enCola(paso) {
    cola.push(paso);
    if (turno == null) siguiente();
  }
  function siguiente() {
    const paso = cola.shift();
    if (!paso) { turno = null; if (acabar) { const f = acabar; acabar = null; f(); } return; }
    paso();
    if (sinMovimiento() || !visible()) { turno = null; siguiente(); return; }
    turno = setTimeout(() => { turno = null; siguiente(); }, RITMO);
  }
  const contestaron = new Set();
  function contesta(quien) {
    if (contestaron.has(quien)) return;
    contestaron.add(quien);
    if (motor) motor.contesta(quien, { alLlegar: () => { } });
  }
  function medirTextos(frase) {
    textos({ titulo: "Comprobando la conexión…", desde: "", frase: segunQuienMira(frase), hacer: "", boton: "Midiendo…", ocupado: true, azul: false, hora: "", voz: "Comprobando la conexión." });
  }
  const dePaso = (d, si) => (d.detail ? [segunQuienMira(d.detail), segunQuienMira(d.short || d.detail)] : si);
  function paso(d) {        // {"type":"internet_check"}: pc, router, internet y dns, en ese orden
    if (!midiendo || !d) return;
    const v = { pies: { pc: NO_SE_SABE, router: ["Midiendo…", "Midiendo…"], internet: ["En espera", "En espera"], paginas: ["En espera", "En espera"] } };
    if (d.layer === "pc") {
      pasada += 1;
      pasos = { pc: d };
      if (pasada > 1) {      // salió mal: el servidor repite la medida antes de decir que falla
        enCola(() => {
          contestaron.clear();
          medirTextos("Falló la primera vez. Se mide otra vez para estar seguros.");
          if (motor) motor.preguntar();
        });
      }
      enCola(() => pies({ pies: { ...v.pies, pc: dePaso(d, d.ok ? piePc(d) : ["Sin red", "Sin red"]) } }));
      return;
    }
    pasos[d.layer] = d;
    if (d.layer === "router" && d.ok) {
      enCola(() => { contesta("router"); if (pasada === 1) ponerFijo("frase", PASO_FRASE.router); ponerDos(pieDe("router"), dePaso(d, responde(d.ms))); ponerDos(pieDe("internet"), "Midiendo…"); });
    } else if (d.layer === "internet" && d.ok) {
      enCola(() => {
        if (!contestaron.has("router")) { contesta("router"); ponerDos(pieDe("router"), ["No contesta, pero deja pasar internet", "Deja pasar"]); }
        contesta("internet");
        ponerFijo("frase", PASO_FRASE.internet);
        rotular("internet", dePaso(d, responde(d.ms)));
        if (paginas) ponerDos(pieDe("paginas"), "Midiendo…");
      });
    }
  }
  async function medir() {
    montar();
    if (midiendo) return;
    midiendo = true; pasos = {}; pasada = 0; cola = []; contestaron.clear();
    if (turno != null) { clearTimeout(turno); turno = null; }
    const previa = ultima;
    cajas().forEach((c) => { if (visible()) c.style.minHeight = `${c.getBoundingClientRect().height}px`; });  // mientras se mide, nada cambia de sitio
    dibujo({ vivo: "funciona" });
    medirTextos(PASO_FRASE.pc);
    pies({ pies: { pc: previa && previa.medium ? piePc(previa) : ["Conectando…", "…"], router: ["Midiendo…", "Midiendo…"], internet: ["En espera", "En espera"], paginas: ["En espera", "En espera"] } });
    if (motor) { if (previa && !vistaInternet(previa).vivo) motor.fijar("nosesabe"); motor.preguntar(); }
    decir("Comprobando la conexión.");
    let r = null, error = "";
    try { r = await api("/api/internet/check", { method: "POST" }); } catch (e) { error = e.message; }
    await new Promise((listo) => { if (turno == null && !cola.length) listo(); else acabar = listo; });
    midiendo = false;
    const soltar = () => cajas().forEach((c) => { if (c.style.minHeight) c.style.minHeight = ""; });
    if (!r) {
      toast(`No se pudo medir: ${error}`, "bad");
      soltar();
      const v = vistaInternet(ultima);
      textos(v); dibujo(v);
      if (v.vivo) { pies(v); if (motor) motor.fijar(v.vivo); else marcarSinMotor(v.vivo); }
      return;
    }
    const net = comoActual(r, pasos, ultima || previa), v = vistaInternet(net);
    ultima = net;
    crecer(cajas(), () => { soltar(); textos(v); });
    q("hora").textContent = "Medido ahora mismo";
    q("hora").dataset.t = "Medido ahora mismo";
    if (pie) ponerFijo("hora-m", "Medido ahora mismo.");
    dibujo(v);
    if (v.vivo) {
      if (motor && v.vivo === "funciona") { contesta("router"); contesta("internet"); contesta("nombres"); }
      else if (motor && v.vivo === "corte") { contesta("router"); contesta("corte"); }
      else if (motor && v.vivo === "sinrouter") contesta("sinrouter");
      else if (motor) motor.fijar(v.vivo); else marcarSinMotor(v.vivo);
      pies(v);
    }
    animada = Date.now();
    decir(`${v.titulo}. ${v.voz}`);
    return net;
  }
  /* Con esta pantalla cerrada también se está al día: al volver a ella no se cuenta como nuevo lo que ya pasó. */
  alLlegar("internet", (net) => { if (montado && !visible()) pintar(net); });
  return { pintar, medir, paso, geometria: () => (visible() ? motor.geometria() : null), get midiendo() { return midiendo; }, get raiz() { return raiz; } };
}
