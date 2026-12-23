/* empezar.js: «Para empezar»: la primera vez, en la portada, y lo que el primer día aún está vacío.
   Los tres pasos se tachan mirando lo que hay (equipos revisados, vigilados, avisos puestos), no un «visto» guardado.
   Lo único que se recuerda, y solo en este navegador, es que se quitó o que ya se terminó: un equipo nuevo dentro
   de un mes no lo vuelve a sacar, para eso está «Requiere atención». */
"use strict";

const EMP_CLAVE = "acl-empezar", EMP_CUENTAS = 14;
const emp = { antes: null, fin: false, deshacer: false };
function empGuardado() { try { return localStorage.getItem(EMP_CLAVE) || ""; } catch (_) { return ""; } }
function empGuardar(v) { try { if (v) localStorage.setItem(EMP_CLAVE, v); else localStorage.removeItem(EMP_CLAVE); } catch (_) {} }

/* ---- Qué está hecho ---- */
/** null mientras no se sepa: con la lista o los avisos sin leer, un paso sin tachar sería un «no» inventado. */
function empDatos() {
  if (state.carga !== "lista" || sinDatosAun() || (state.notif === undefined && !state.notifError)) return null;
  const otros = state.devices.filter((d) => !isSelf(d)), lista = otros.filter((d) => porRevisar(d) || reciente7(d));
  const pendientes = lista.filter(porRevisar), total = lista.length, faltan = pendientes.length;
  const vigilados = state.devices.filter((d) => d.is_watched).length;
  // Encendidos no basta si la última prueba no llegó: eso solo lo sabe quien miró el móvil.
  const fallo = ["no", "nosale", "rechazada"].includes(avi.fase), avisos = state.notif ? !!state.hayAvisos && !fallo : null;
  const hechos = [total > 0 && !faltan, vigilados > 0, avisos === true];
  return { total, faltan, n: total - faltan, todos: total === otros.length, sola: otros.length < state.devices.length,
    lista: [...lista.filter((d) => !porRevisar(d)), ...pendientes], vigilados, avisos, fallo, hechos,
    // Sin otros equipos a la vista no hay nada que revisar: toca el siguiente.
    toca: hechos.findIndex((h, i) => !h && (i > 0 || total > 0)) };
}
/** ¿Hay que volver a la portada al dejar «Avisos en el móvil»? Sí mientras salga, o para verlo tachado si era lo último. */
const empPendiente = () => { const d = empDatos(); return !!d && !empGuardado() && (d.toca >= 0 || !!emp.antes); };

/* ---- Lo que se pinta ---- */
const empVia = () => { const c = (state.notif && state.notif.config) || {}; return Object.keys(AVI_VIA).filter((v) => c[v] && c[v].enabled && !(state.avisosFalta || {})[v]).map((v) => AVI_VIA[v].en); };
function empTextos(d) {
  const quedan = d.faltan === 1 ? "Falta 1 por decir si es tuyo" : `Faltan ${d.faltan} por decir si son tuyos`, unos = plural(d.total, "equipo", "equipos");
  const uno = !d.total ? ["Por ahora solo se ve esta PC. En cuanto aparezca otro equipo, sale aquí."]
    : !d.faltan ? [d.total === 1 ? "Ya revisaste el equipo que encontró la app." : `Ya revisaste los ${d.total} equipos que encontró la app.`]
      : [`${d.todos ? `La app encontró ${unos} en tu casa${d.sola ? ", además de esta PC" : ""}` : `Esta semana se ${d.total === 1 ? "vio" : "vieron"} ${unos}`}. ${quedan}, de casa o de visita.`,
        d.faltan === 1 ? "Falta 1: di si es tuyo, de casa o de visita." : `Faltan ${d.faltan}: di si son tuyos, de casa o de visita.`];
  const via = empVia();
  return [uno, [d.vigilados ? `Vigilas ${plural(d.vigilados, "equipo", "equipos")}.` : "La cámara, la consola, el router: si uno se cae, te avisa."],
    [d.hechos[2] ? `Salen por ${via.length > 1 ? `${via.slice(0, -1).join(", ")} y ${via[via.length - 1]}` : via[0] || "el canal que elegiste"}.`
      : d.fallo ? "La última prueba no llegó al móvil." : d.avisos === null ? "No se pudo leer si ya los tienes puestos." : "Te enteras aunque no tengas esta página abierta."]];
}
/* Una cuenta por equipo, con su dibujo; con más de catorce, en proporción (y lo dice la cifra de al lado). */
function empCuentas(d) {
  const cu = Math.min(d.total, EMP_CUENTAS), van = d.n && Math.max(1, Math.floor(d.n * cu / d.total));
  const quienes = [...d.lista.slice(0, van), ...d.lista.slice(d.n, d.n + cu - van)];
  return cu ? `<div class="emp-cuentas" role="img" aria-label="${d.n} de ${plural(d.total, "equipo revisado", "equipos revisados")}"><i class="emp-hilo" data-v="${(van / cu * 100).toFixed(1)}"></i>${quienes.map((x, i) =>
    `<span class="${i < van ? "ya" : ""}${x._kind === "unknown" ? " q" : ""}">${icon(visualOf(x).icon, "ico-sm")}</span>`).join("")}</div>` : "";
}
function empezarHtml(d, azul) {
  const textos = empTextos(d), revisar = vistas.revisar ? "view:revisar" : "seg:revisar", p = (t) => `<p>${t.length > 1 ? `<span class="largo">${esc(t[0])}</span><span class="corto">${esc(t[1])}</span>` : esc(t[0])}</p>`;
  const boton = (i, t, que) => d.hechos[i] || !que ? "" : `<button type="button" class="btn${i === d.toca && azul ? " btn-primary" : ""}" ${que}>${t}</button>`;
  const paso = (i, titulo, cuentas, b) => `<li class="${d.hechos[i] ? "hecho" : i === d.toca ? "actual" : "falta"}" data-paso="${i + 1}"${i === d.toca ? ' aria-current="step"' : ""}>${i < 2 && d.hechos[i] ? '<i class="emp-tramo"></i>' : ""}<div class="emp-h"><span class="emp-nodo">${d.hechos[i]
    ? `${icon("check")}<span class="sr-only">Hecho: </span>` : i + 1}</span>${cuentas}</div><div class="emp-t">${titulo}${p(textos[i])}</div>${b}</li>`;
  const cierre = d.toca < 0;
  return `<header class="panel-head"><h2 id="emp-titulo">Para empezar</h2><span class="panel-note">${cierre ? "Los tres pasos están hechos: esto ya no vuelve a salir" : '<span class="largo">Cada paso se marca solo al terminarlo</span><span class="corto">Se marcan solos</span>'}</span>
      <button type="button" class="emp-quitar" data-hacer="emp-quitar" aria-label="${cierre ? "Cerrar" : "Quitar"} «Para empezar»">${cierre ? "Cerrar" : "Quitar"}</button></header>
    <ol class="emp-pasos">${paso(0, `<div class="emp-tit"><h3>Di cuáles son tuyos</h3>${d.total ? `<b><span data-cifra="emp-n">${d.n}</span> de ${d.total}</b>` : ""}</div>`, empCuentas(d), boton(0, d.n ? "Seguir revisando" : "Empezar a revisar", d.total ? `data-go="${revisar}"` : ""))}${
    paso(1, "<h3>Elige qué vigilar</h3>", "", boton(1, "Elegir equipos", 'data-hacer="emp-vigilar"'))}${
    paso(2, "<h3>Pon avisos en el móvil</h3>", "", boton(2, d.fallo ? "Revisar los avisos" : "Poner avisos", 'data-go="view:avisos"'))}</ol>`;
}
function empezarPintar() {
  const caja = $("#empezar"), vista = $("#view-resumen"), d = empDatos();
  if (!d) {   // Sin datos no se saca; si ya estaba, un fallo de lectura no lo borra.
    if (!emp.antes) { caja.hidden = true; vista.classList.remove("emp-solo", "emp-urge"); }
    return;
  }
  if (d.toca < 0 && !empGuardado()) {
    emp.fin = !!emp.antes;   // terminado delante de quien mira: se ve tachado una vez, y se va
    empGuardar("hecho");
  }
  const sale = emp.fin || !empGuardado();
  caja.hidden = !sale && !emp.deshacer;
  const urge = sale && asuntosPendientes({ vigiladosCaidos: state.devices.filter((x) => x.is_watched && ausente(x)), vigiladosSinVer: [], unread: state.alerts.filter((a) => !a.acknowledged) }).some((x) => x.sev !== "info");
  // «Requiere atención» diría lo mismo que el primer paso: mientras esto sale, solo se queda si hay algo que urge.
  vista.classList.toggle("emp-solo", sale && d.toca >= 0 && !urge);
  vista.classList.toggle("emp-urge", urge);
  if (emp.deshacer && !sale) {
    paint(caja, `<p class="emp-fuera"><span>«Para empezar» se quitó de aquí. Los equipos se revisan y se vigilan en Dispositivos; los avisos se ponen en Ajustes, Notificaciones.</span><button type="button" class="btn btn-sm" data-hacer="emp-volver">Volver a ponerlo</button></p>`);
    return;
  }
  if (!sale) { emp.antes = null; return; }
  const antes = emp.antes;
  emp.antes = d;
  pintarVivo(caja, empezarHtml(d, !urge && !vistaInternet(state.internet).azul));
  if (antes) empMovimiento(caja, antes, d);
}

/* ---- Un paso que se termina: el hilo avanza hasta el siguiente ---- */
function empMovimiento(caja, antes, d) {
  const nuevos = d.hechos.map((h, i) => h && !antes.hechos[i]);
  if (nuevos.some(Boolean)) decir(d.toca < 0 ? "Los tres pasos para empezar están hechos." : `Paso ${nuevos.indexOf(true) + 1} de 3 hecho.`);
  if (sinMovimiento() || !seVe(caja)) return;
  const acostado = getComputedStyle($(".emp-pasos", caja)).display === "grid";
  $$("[data-paso]", caja).forEach((li, i) => {
    if (!nuevos[i]) return;
    animar($(".emp-nodo", li), [{ transform: "scale(.7)" }, { transform: "none" }], MOV.pieza, MOV.encaja);
    animar($(".emp-tramo", li), [{ transform: acostado ? "scaleX(0)" : "scaleY(0)" }, { transform: "none" }], MOV.tramo, MOV.viaja);
  });
  const hilo = $(".emp-hilo", caja), ya = $$(".emp-cuentas .ya", caja), pasa = (x) => (x.total ? Math.min(100, x.n / x.total * 100) : 0);
  if (!hilo || d.n <= antes.n) return;
  animar(hilo, [{ width: `${pasa(antes).toFixed(1)}%` }, { width: `${hilo.dataset.v}%` }], MOV.tramo, MOV.viaja);
  animar(ya[ya.length - 1], [{ transform: "scale(.7)" }, { transform: "none" }], MOV.pieza, MOV.encaja, { delay: MOV.color });
}

/* ---- Lo que el primer día aún está vacío: desde cuándo se mira ---- */
function empPrimerDia() {
  const h = portada.hoy, desde = h && h.first_look, vacia = !!desde && !($("#activity").innerHTML || "").includes("data-dev=");
  const hora = desde ? FMT_HORA.format(toDate(desde)) : "";
  $("#emp-hoy").hidden = !desde;
  if (desde) $("#emp-hoy").textContent = `${h.label === "ayer" ? "Ayer" : "Hoy"} se empezó a mirar a las ${hora}; el primer día entero será ${h.label === "ayer" ? "hoy" : "mañana"}.`;
  $("#activity").hidden = vacia;
  $("#emp-act").hidden = !vacia;
  if (vacia) paint($("#emp-act"), `<li class="act emp-futuro"><span class="act-time">Pronto</span><span class="act-dot off" aria-hidden="true"></span><div class="act-body"><b>Aquí saldrá quién se conecta y quién se va</b><span class="act-note">En cuanto haya el primer cambio</span></div></li>
    <li class="act"><span class="act-time">${esc(hora)}</span><span class="act-dot info" aria-hidden="true"></span><div class="act-body"><b>La app empezó a mirar la red</b><span class="act-note">Desde entonces nadie entró ni salió</span></div></li>`);
}

acciones["emp-quitar"] = () => {
  if (!emp.fin) { empGuardar("quitado"); emp.deshacer = true; }
  emp.fin = false;
  empezarPintar();
  const vuelta = $('#empezar [data-hacer="emp-volver"]');
  if (vuelta && vuelta.focus) vuelta.focus();
};
acciones["emp-volver"] = () => {
  empGuardar("");
  emp.deshacer = false;
  emp.antes = null;
  empezarPintar();
  const b = $("#empezar .emp-quitar");
  if (b && b.focus) b.focus();
};
acciones["emp-vigilar"] = () => {
  navigate("dispositivos");
  toast("Abre un equipo y pulsa «Vigilar», o marca varios de la lista y pulsa «Vigilar» abajo.");
};
alLlegar("portada", () => { empezarPintar(); empPrimerDia(); });
alLlegar("notificaciones", () => { if (state.view === "resumen") empezarPintar(); });
alLlegar("gente", () => { if (state.view === "resumen") empPrimerDia(); });
// Quien se va a otra pantalla ya no necesita ni el «Volver a ponerlo» ni los tres pasos tachados.
window.addEventListener("hashchange", () => { if (viewFromHash() !== "resumen") { emp.deshacer = false; emp.fin = false; } });
