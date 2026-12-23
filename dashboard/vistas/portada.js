/* portada.js: el Resumen. Se lee en este orden: internet, lo que requiere atención, quién está en casa.
   Nada se anima al abrir. Con los datos ya puestos, solo se mueve lo que cambió (pintarVivo). */
"use strict";

const inetResumen = crearConexion("#inet-resumen");
/* Con algo ya leído, un fallo no lo borra: `genteFallo` y `hoyFallo` dicen que lo que hay es de `…Leida`. */
const portada = { gente: undefined, hoy: undefined, genteEn: 0, hoyEn: 0, genteLeida: 0, hoyLeida: 0, genteFallo: false, hoyFallo: false, donde: new Map(), redesTodas: false };

/* La hora sin «hoy»: «desde las 18:42», «desde ayer a las 21:13», «desde el 14 dic a las 9:05». */
const desdeCuando = (iso) => { const t = desdeLas(iso); return /^\d/.test(t) ? `desde el ${t}` : `desde ${t}`; };
const enteros = (n) => new Intl.NumberFormat("es").format(n);

/* ---- Datos propios de la portada ---- */
async function cargarGente() {
  const turno = portada.genteTurno = (portada.genteTurno || 0) + 1;
  portada.genteEn = Date.now();
  let datos = null;
  try { datos = await api("/api/people"); } catch (_) { /* se dice abajo */ }
  if (turno !== portada.genteTurno) return;        // una respuesta vieja no pisa a la nueva
  portada.genteFallo = !datos;
  if (datos) { portada.gente = datos; portada.genteLeida = Date.now(); } else if (portada.gente === undefined) portada.gente = null;
  emitir("gente", portada.gente);
  if (state.view === "resumen") renderGente();
}
async function cargarHoy() {
  const turno = portada.hoyTurno = (portada.hoyTurno || 0) + 1;
  portada.hoyEn = Date.now();
  let datos = null;
  try { datos = await api("/api/digest"); } catch (_) { /* se dice abajo */ }
  if (turno !== portada.hoyTurno) return;
  portada.hoyFallo = !datos;
  if (datos) { portada.hoy = datos; portada.hoyLeida = Date.now(); } else if (portada.hoy === undefined) portada.hoy = null;
  emitir("resumen_dia", portada.hoy);
  if (state.view === "resumen") renderHoy();
}
/* Quién está en casa cambia con los equipos; el resumen del día, despacio. */
function refrescarPortada() {
  const van = [cargarGente()];
  if (Date.now() - portada.hoyEn > 60000) van.push(cargarHoy());
  return Promise.all(van);
}

/* ---- Todo el Resumen ---- */
function renderOverview() {
  const online = state.devices.filter((d) => d.online);
  const vigilados = state.devices.filter((d) => d.is_watched);
  inetResumen.pintar(state.internet);
  renderAttention({ vigiladosCaidos: vigilados.filter(ausente), vigiladosSinVer: vigilados.filter(sinSaber), unread: state.alerts.filter((a) => !a.acknowledged) });
  renderGente();
  renderOnlineNow(online);
  renderHoy();
  renderCifras(online, vigilados);
  renderActivity();
  renderNetworks();
  emitir("portada", null);
}

/* ---- Las seis cifras: cada una con su nota, y todas llevan a su lista ---- */
/* [valor, nota, clase] de la primera, o null con la vigilancia de internet apagada. Es la misma
   lectura que el bloque de arriba (vistaInternet): no pueden decir cosas distintas. */
function cifraInternet() {
  const v = vistaInternet(state.internet);
  // En rojo solo lo que se sabe que falla: sin router, de internet no se sabe nada.
  return v.cifra && [...v.cifra, v.cifra[0] === "No se sabe" ? "nose" : v.mal ? "mal" : v.aviso ? "avisa" : v.vivo === "funciona" ? "bien" : "nose"];
}
function cifraRespuesta(online) {
  const net = state.internet, ov = state.overview || {};
  if (ov.latency && ov.latency.median_ms != null) {
    const min = Number(ov.latency.window_minutes || 0);
    return [fmtMs(ov.latency.median_ms), `lo normal en tu red${!min ? "" : min % 60 === 0 ? `, últimas ${min / 60} h` : `, últimos ${min} min`}`];
  }
  if (net && net.router && net.router.ok && net.router.ms != null) return [fmtMs(net.router.ms), "el router, ahora"];
  // «Actual» es de los últimos minutos: al abrir la app tras dos meses, aquí salían las mediciones de entonces.
  const cada = ((state.status && state.status.config) || {}).health_interval || 60;
  const reciente = (d) => !d.metric_at || Date.now() - toDate(d.metric_at) < Math.max(15 * 60, 3 * cada) * 1e3;
  const medidos = online.filter((d) => reciente(d) && (d.metric_at || d.latency_ms != null));
  const ms = median(medidos.map((d) => d.latency_ms).filter((v) => v != null));
  if (ms == null) return ["—", medidos.length ? "ningún equipo contesta ahora" : "sin mediciones recientes"];
  const n = medidos.filter((d) => d.latency_ms != null).length;
  return [fmtMs(ms), `lo normal en ${plural(n, "equipo", "equipos")}, ahora`];
}
function renderCifras(online, vigilados) {
  const nuevos = state.devices.filter((d) => d.is_new_device), cambian = nuevos.filter((d) => d.is_random_mac).length;
  const mirado = (state.overview || {}).looked_24h_pct;
  const caidos = vigilados.filter(ausente).length, sinVer = vigilados.filter(sinSaber).length;
  const sinLeer = unreadCounts(), net = cifraInternet(), [ms, msNota] = cifraRespuesta(online), ciegos = !online.length && nadieSeSabe();
  const cifra = (go, id, k, v, nota, cls) => `<button type="button" class="cifra" data-go="${go}"><span>${esc(k)}</span>` +
    `<b><span class="cifra-v${cls ? ` ${cls}` : ""}" data-cifra="${id}">${esc(v)}</span>${nota ? ` <small>${esc(nota)}</small>` : ""}</b></button>`;
  pintarVivo($("#kpis"), [
    net ? cifra("view:internet", "internet", "Internet", net[0], net[1], net[2]) : "",
    ciegos ? cifra("seg:online", "enlinea", "En línea", "—", "sin mirar") : cifra("seg:online", "enlinea", "En línea", online.length, `de ${enteros(state.devices.length)} registrados`),
    cifra("seg:new", "nuevos", "Nuevos en 24 h", nuevos.length, !nuevos.length ? (mirado == null || mirado >= 90 ? "" : mirado < 1 ? "sin mirar la red" : `solo se miró el ${mirado} % del tiempo`) : !cambian ? "con dirección de fábrica"
      : cambian === nuevos.length ? "con dirección cambiante" : `${cambian} con dirección cambiante`),
    cifra("seg:watched", "vigilados", "Vigilados", vigilados.length, !vigilados.length ? "ninguno" : caidos ? `${caidos} sin conexión`
      : sinVer === vigilados.length ? "no se sabe cómo están" : sinVer ? `${sinVer} no se ${sinVer === 1 ? "puede" : "pueden"} ver ahora` : "todos en línea", caidos ? "avisa" : ""),
    cifra("view:alertas", "alertas", "Alertas sin leer", sinLeer.total, sinLeer.critical ? plural(sinLeer.critical, "crítica", "críticas") : sinLeer.total ? "ninguna crítica" : "al día", sinLeer.critical ? "mal" : ""),
    cifra("analisis:salud", "tarda", "Tarda en responder", ms, msNota),
  ].join(""));
}

/* ---- Requiere atención: lo primero en grande, el resto debajo en una línea cada uno ---- */
const PARECEN = { mobile: ["teléfono", "teléfonos"], camera: ["cámara", "cámaras"], tv: ["tele", "teles"], computer: ["computadora", "computadoras"],
  printer: ["impresora", "impresoras"], console: ["consola", "consolas"], speaker: ["altavoz", "altavoces"], network: ["aparato de red", "aparatos de red"],
  storage: ["disco de red", "discos de red"], iot: ["aparato del hogar", "aparatos del hogar"], unknown: ["sin identificar", "sin identificar"] };
const FICHAS_MAX = 20;
/* Qué parecen los que faltan por revisar: un vistazo dice más que el número. */
function fichasDe(lista) {
  const orden = [...lista].sort((a, b) => Number(b.online) - Number(a.online) || String(b.last_seen || "").localeCompare(String(a.last_seen || "")));
  const van = orden.length > FICHAS_MAX ? orden.slice(0, FICHAS_MAX - 1) : orden, resto = orden.length - van.length;
  const cuenta = new Map();
  lista.forEach((d) => { const k = PARECEN[d._kind] ? d._kind : "unknown"; cuenta.set(k, (cuenta.get(k) || 0) + 1); });
  const dicho = [...cuenta].sort((a, b) => b[1] - a[1]).map(([k, n]) => plural(n, ...PARECEN[k]));
  return `<ul class="fichas solo-ancho" role="img" aria-label="Qué parecen: ${esc(dicho.join(", "))}">${van.map((d) =>
    `<li${d._kind === "unknown" ? ' class="q"' : ""}>${icon(visualOf(d).icon)}</li>`).join("")}${resto ? `<li class="mas">+${resto}</li>` : ""}</ul>`;
}
function asuntosPendientes({ vigiladosCaidos, vigiladosSinVer, unread }) {
  const items = [];
  // El corte de internet no se repite aquí: el bloque de arriba ya lo dice, en grande y con qué hacer.
  // 1) Alertas críticas sin leer, agrupadas.
  groupAlerts(unread).filter((g) => g.severity === "critical").forEach((g) => {
    const info = describeAlertGroup(g);
    items.push({ sev: "crit", ico: "shield", title: info.title, badge: "Crítica", text: info.lead,
      meta: `${plural(g.ids.length, "aviso", "avisos")}, ${rango(g.primera, g.ultima)}`, actions: [{ label: "Ver qué pasó", go: `alert:${g.key}` }] });
  });
  // Las que el servidor enumera y la bandeja todavía no tiene cargadas se enseñan con su texto, no se callan.
  const sinCargar = missingCriticalAttention();
  sinCargar.slice(0, 5).forEach((x) => items.push({ sev: "crit", ico: "shield", title: x.title || "Alerta crítica", badge: "Crítica",
    text: x.detail || "", meta: x.at ? cuando(x.at) : "", actions: [{ label: "Ver alertas", go: "view:alertas" }] }));
  if (sinCargar.length > 5) {
    items.push({ sev: "crit", ico: "shield", title: `${plural(sinCargar.length - 5, "alerta crítica", "alertas críticas")} más sin leer`, actions: [{ label: "Ver alertas", go: "view:alertas" }] });
  }
  // 2) Un equipo que el dueño dijo no conocer y está dentro ahora mismo.
  const intrusos = state.devices.filter((d) => d.trust === "desconocido" && d.online && !d.is_blocked);
  intrusos.slice(0, 3).forEach((d) => items.push({ sev: "crit", ico: "alert", title: `${d.display_name} está conectado y lo marcaste como «No lo conozco»`,
    text: "Si no es de nadie de casa, cambia la contraseña del Wi‑Fi: es lo único que lo deja fuera de verdad.", meta: `${d.ip || "sin IP"}, ${d.network_label || "red actual"}`,
    actions: [{ label: "Ver equipo", go: `dev:${d.id}` }] }));
  if (intrusos.length > 3) items.push({ sev: "crit", ico: "alert", title: `${intrusos.length - 3} equipos más que no conoces están conectados`, actions: [{ label: "Ver en línea", go: "seg:online" }] });
  // 3) Vigilados que no están: para eso se vigilan.
  vigiladosCaidos.slice(0, 4).forEach((d) => {
    const otro = relatedOnline(d);
    items.push({ sev: "warn", ico: "eye", title: `${d.display_name} está vigilado y sin conexión`, text: `Se vio por última vez ${cuando(d.last_seen)}.`,
      meta: otro ? `Un registro relacionado está en línea como ${otro.ip}${otro.mac !== d.mac ? ", con otra dirección" : ""}` : `${d.ip || "sin IP"}, ${d.network_label || "red anterior"}`,
      actions: [{ label: "Ver equipo", go: `dev:${d.id}` }] });
  });
  if (vigiladosCaidos.length > 4) items.push({ sev: "warn", ico: "eye", title: `${vigiladosCaidos.length - 4} vigilados más sin conexión`, actions: [{ label: "Ver vigilados", go: "seg:watched" }] });
  // 4) Bloqueos en marcha: que nadie olvide que un equipo está sin internet.
  const bloqueados = state.devices.filter((d) => d.is_blocked);
  if (bloqueados.length) {
    items.push({ sev: "warn", ico: "ban", title: `${plural(bloqueados.length, "equipo", "equipos")} con internet bloqueado`,
      text: bloqueados.slice(0, 3).map((d) => d.display_name).join(", ") + (bloqueados.length > 3 ? "…" : ""), actions: [{ label: "Ver", go: "seg:blocked" }] });
  }
  // 5) Por revisar: de quién es cada equipo solo lo sabe el dueño.
  const revisar = state.devices.filter(porRevisar);
  if (revisar.length) {
    items.push({ sev: "info", ico: "user", fichas: revisar, title: `${plural(revisar.length, "equipo", "equipos")} de esta semana por revisar`,
      text: `Todavía no dijiste si ${revisar.length === 1 ? "es tuyo" : "son tuyos"}, de casa o de visita. Un intruso se escondería ahí.`,
      actions: [vistas.revisar ? { label: "Revisar uno tras otro", go: "view:revisar" } : null, { label: "Ver la lista", go: "seg:revisar" }].filter(Boolean) });
  }
  // 6) Vigilados que desde aquí no se pueden ver: no consta que falten, así que no van antes.
  if (vigiladosSinVer.length) {
    items.push({ sev: "info", ico: "eye", title: `No se ${vigiladosSinVer.length === 1 ? "puede" : "pueden"} comprobar ${plural(vigiladosSinVer.length, "equipo vigilado", "equipos vigilados")}`,
      text: `${vigiladosSinVer.slice(0, 3).map((d) => d.display_name).join(", ")}${vigiladosSinVer.length > 3 ? "…" : ""}. Motivo: ${vigiladosSinVer[0].presence_unknown}.`,
      actions: [{ label: "Ver vigilados", go: "seg:watched" }] });
  }
  // 7) Sin identificar: el mismo criterio que la pestaña, o portada y lista darían cifras distintas.
  const desconocidos = state.devices.filter(SEGMENTS.unknown).length;
  if (desconocidos) {
    items.push({ sev: "info", ico: "unknown", title: `${plural(desconocidos, "equipo", "equipos")} sin identificar`, text: "No dicen su nombre y su fabricante no basta para saber qué son.",
      actions: [{ label: "Identificar ahora", run: "identify" }, { label: "Ver", go: "seg:unknown" }] });
  }
  return items;
}
function renderAttention(datos) {
  const items = asuntosPendientes(datos), caja = $("#attention");
  caja.setAttribute("aria-busy", String(!state.carga && !items.length));
  $("#att-count").textContent = items.length > 1 ? items.length : "";
  const vacio = (ico, cls, titulo, texto, boton) => `<div class="vacio">${icon(ico, `ico-lg ${cls}`)}<div><b>${esc(titulo)}</b>${texto ? `<p>${esc(texto)}</p>` : ""}${boton || ""}</div></div>`;
  if (!items.length) {
    const falta = sinDatosAun(), semana = state.devices.filter((d) => d.trust && !isSelf(d) && reciente7(d)).length;
    paint(caja, !falta ? vacio("check", "n-ok", "Nada que atender", `${semana ? `${semana === 1 ? "El equipo" : `Los ${semana} equipos`} de esta semana ya ${semana === 1 ? "está revisado" : "están revisados"} y no` : "No"} hay alertas críticas.`)
      : state.carga === "fallo" ? vacio("alert", "n-warn", "No se pudo leer la lista", "La aplicación no contestó. Se vuelve a intentar sola en unos segundos.", `<button type="button" class="btn" data-hacer="releer">${icon("scan", "ico-sm")}Volver a intentarlo</button>`)
        : !state.carga ? vacio("scan", "", falta) : vacio("scan", "", "Todavía no hay datos", "La aplicación no ha terminado ningún escaneo de la red."));
    return;
  }
  // Un solo botón azul por pantalla: si internet pide algo, el azul es suyo.
  const azul = !vistaInternet(state.internet).azul;
  const boton = (a, i, grande) => `<button type="button" class="btn${grande ? (i === 0 && azul ? " btn-primary" : "") : " btn-sm"}"${a.go ? ` data-go="${esc(a.go)}"` : ""}${a.run ? ` data-run="${esc(a.run)}"` : ""}>${esc(a.label)}</button>`;
  const [uno, ...resto] = items;
  pintarVivo(caja, `<div class="aviso${uno.fichas ? "" : " con-ico"}">${uno.fichas ? fichasDe(uno.fichas) : `<span class="aviso-ico ${uno.sev}">${icon(uno.ico)}</span>`}
      <div class="aviso-t">${uno.badge ? `<span class="att-sev crit">${esc(uno.badge)}</span>` : ""}<h3>${uno.fichas ? conCifra(uno.title, "revisar") : esc(uno.title)}</h3>${uno.text ? `<p>${esc(uno.text)}</p>` : ""}${uno.meta ? `<p class="aviso-meta">${esc(uno.meta)}</p>` : ""}
        <div class="btn-row">${uno.actions.map((a, i) => boton(a, i, true)).join("")}</div></div></div>
    ${resto.length ? `<ul class="att-list">${resto.map((it) => `<li class="att"><span class="att-ico ${it.sev}">${icon(it.ico)}</span>
      <div class="att-body"><span class="att-title">${esc(it.title)}${it.badge ? `<span class="att-sev crit">${esc(it.badge)}</span>` : ""}</span>${it.text ? `<span class="att-text">${esc(it.text)}</span>` : ""}${it.meta ? `<span class="att-meta">${esc(it.meta)}</span>` : ""}</div>
      <div class="att-act">${it.actions.map((a, i) => boton(a, i, false)).join("")}</div></li>`).join("")}</ul>` : ""}`);
}
const conCifra = (t, id) => esc(t).replace(/^\d+/, (n) => `<span data-cifra="${id}">${n}</span>`);
const reciente7 = (d) => d.online || (!!toDate(d.last_seen) && Date.now() - toDate(d.last_seen).getTime() <= 7 * 86400e3);
acciones.releer = () => Promise.all([loadStatus(), loadDevices(), loadAlerts()]).then(() => loadOverview());
acciones.escanear = () => doScan();
acciones["medir-internet"] = async () => {
  const quien = state.view === "internet" && typeof inetVista !== "undefined" ? inetVista : inetResumen;
  const net = await quien.medir();
  if (net && !(state.internet && state.internet.enabled === false)) ponerInternet(net);
};
alLlegar("internet_check", (d) => { inetResumen.paso(d); });

/* ---- En casa: de quién es cada color y si su móvil está ---- */
const inicial = (n) => [...String(n || "?").trim()][0].toUpperCase();
/** «En casa desde las 18:42», «Fuera desde las 07:55», «No se sabe: …». */
function dondeEsta(p) {
  if (p.state === "en_casa") return p.exact && p.since ? `En casa ${desdeCuando(p.since)}` : "En casa";
  if (p.state === "fuera") return p.since || p.last_seen ? `Fuera ${desdeCuando(p.since || p.last_seen)}` : "Fuera";
  return p.reason || "No se sabe: su móvil no se pudo mirar.";
}
/* El color va con el nombre, no con el puesto: que alguien nuevo entre en la lista no cambia el de los demás. */
function colorDe(nombre) { let n = 0; for (const c of String(nombre)) n = (n * 31 + c.codePointAt(0)) >>> 0; return `c${(n % 5) + 1}`; }
function coloresDe(gente) {
  const libres = new Set(["c1", "c2", "c3", "c4", "c5"]), out = new Map();
  [...gente].sort((a, b) => a.name.localeCompare(b.name, "es")).forEach((p) => {
    const suyo = colorDe(p.name), c = libres.has(suyo) || !libres.size ? suyo : [...libres][0];
    libres.delete(c); out.set(p.name, c);
  });
  return out;
}
const CARA = { en_casa: "casa", fuera: "fuera" };
function caraHtml(p, color) {
  const i = esc(inicial(p.name));
  return `<span class="cara ${color} ${CARA[p.state] || "nose"}" aria-hidden="true"><i>${i}</i><span class="dentro">${i}</span></span>`;
}
function renderGente() {
  const caja = $("#casa-ahora"), datos = portada.gente, gente = (datos && datos.people) || [];
  $("#casa-todos").hidden = !gente.length;
  $("#casa-pie").hidden = !gente.length;
  if (!gente.length) {
    paint(caja, datos === undefined ? `<li class="vacio">${icon("home", "ico-lg")}<div><b>Leyendo quién está…</b></div></li>`
      : datos === null ? `<li class="vacio">${icon("unknown", "ico-lg")}<div><b>No se sabe quién está</b><p>La aplicación no contestó. Se vuelve a intentar sola.</p></div></li>`
        : `<li class="vac-casa"><span class="huecos" aria-hidden="true"><i class="cara"></i><i class="cara"></i><i class="cara"></i></span><b>Aquí verás quién está en casa</b><p>Aparece en cuanto digas de quién es un móvil: si está en línea, está en casa.</p><button type="button" class="btn" data-hacer="poner-dueno">Poner dueño a un móvil</button></li>`);
    portada.donde.clear();
    return;
  }
  const colores = coloresDe(gente), antes = new Map(portada.donde), ve = !sinMovimiento() && seVe(caja);
  paint(caja, gente.slice(0, 6).map((p) => `<li class="pers" data-persona="${esc(p.name)}">${caraHtml(p, colores.get(p.name))}<span class="pers-t"><b>${esc(p.name)}</b><span>${esc(dondeEsta(p))}</span></span></li>`).join("")
    + (gente.length > 6 ? `<li class="more-row"><a href="#casa">y ${gente.length - 6} más</a></li>` : ""));
  portada.donde = new Map(gente.map((p) => [p.name, p.state]));
  if (!ve || !antes.size) return;
  gente.forEach((p) => {
    const de = antes.get(p.name);
    if (!de || !p.state || de === p.state) return;
    decir(`${p.name} ${p.state === "en_casa" ? "llegó a casa" : "salió de casa"}.`);
    const cara = $$("[data-persona]", caja).find((n) => n.dataset.persona === p.name);
    if (cara) mudar(cara.querySelector(".cara"), CARA[de], CARA[p.state]);
    cruzarPared(p, colores.get(p.name), p.state === "en_casa");
  });
}
/* La cara recién pintada empieza como estaba y pasa a como está: así se ve el cambio. */
function mudar(cara, de, a) {
  if (!cara || !de) return;
  cara.classList.add("quieto"); cara.classList.replace(a, de);
  void cara.offsetWidth;
  cara.classList.remove("quieto"); cara.classList.replace(de, a);
}
/* Quien llega entra por la pared del dibujo de internet; quien se va, sale por ella. */
function cruzarPared(p, color, llega) {
  const g = inetResumen.geometria(), inet = inetResumen.raiz, fuera = inet.querySelector(".h-fuera");
  if (!g || !seVe(fuera)) return;
  const c = nodo("span", { className: `cruza ${color}`, textContent: inicial(p.name) });
  c.setAttribute("aria-hidden", "true");
  inet.append(c);
  const pared = fuera.getBoundingClientRect().left - inet.getBoundingClientRect().left, s = g.s || 1;
  const adentro = pared - 14 * s - c.offsetWidth - 26 * s, afuera = pared + 34 * s, [a, b] = llega ? [afuera, adentro] : [adentro, afuera];
  const ms = MOV.color + MOV.tramo + MOV.pieza + MOV.color, x = (v) => `translateX(${v}px)`, fin = () => c.remove();
  c.animate([{ transform: x(a), opacity: 0 }, { transform: x(a), opacity: 1, offset: MOV.color / ms, easing: MOV.viaja }, { transform: x(b), opacity: 1, offset: (MOV.color + MOV.tramo) / ms },
    { transform: x(b), opacity: 1, offset: (ms - MOV.color) / ms }, { transform: x(b), opacity: 0 }], { duration: ms, fill: "both" }).finished.then(fin, fin);
}
acciones["poner-dueno"] = () => {
  const movil = state.devices.filter((d) => d._kind === "mobile" && !d.owner && !isSelf(d)).sort((a, b) => Number(b.online) - Number(a.online) || String(b.last_seen || "").localeCompare(String(a.last_seen || "")))[0];
  if (!movil) { toast("Todavía no se reconoció ningún móvil sin dueño. Abre el equipo que sea y ponle dueño en «Editar».", "warn"); navigate("dispositivos"); return; }
  navigate("dispositivos");
  openDrawer(movil.id);
  openEdit(movil.id);
  setTimeout(() => $("#edit-owner").focus(), 60);
};

/* ---- En línea ahora ---- */
const DE_QUIEN = { mio: "Mío", casa: "De casa", visita: "Visita", desconocido: "No lo conoces" };
function deQuien(d) {
  const quien = d.owner || DE_QUIEN[d.trust] || (d.is_random_mac ? "Dirección cambiante" : "Por revisar");
  return d.connected_since ? `${quien}, ${desdeCuando(d.connected_since)}` : quien;
}
function renderOnlineNow(online) {
  const lista = [...online].sort((a, b) => Number(isSelf(b)) - Number(isSelf(a)) || Number(!!b.owner) - Number(!!a.owner) || ipSortKey(a.ip) - ipSortKey(b.ip));
  const caja = $("#online-now"), s = (state.status && state.status.scanner) || {};
  $("#online-count").textContent = lista.length ? `${lista.length} de ${enteros(state.devices.length)} registrados` : "";
  if (!lista.length) {
    const motivo = nadieSeSabe(), escanear = `<button type="button" class="btn" data-hacer="escanear">${icon("scan", "ico-sm")}Escanear ahora</button>`;
    paint(caja, motivo || !state.carga || sinDatosAun()
      ? `<li class="vacio">${icon("unknown", "ico-lg")}<div><b>No se sabe quién está en línea</b><p>${motivo ? esc(`${motivo.charAt(0).toUpperCase()}${motivo.slice(1)}.`) : esc(sinDatosAun() || "")}${motivo && s.last_scan_at ? ` La red no se mira ${esc(desdeCuando(s.last_scan_at))}.${s.online_count ? ` Entonces había ${plural(s.online_count, "equipo", "equipos")}.` : ""}` : ""}</p>${escanear}</div></li>`
      : `<li class="vacio">${icon("devices", "ico-lg")}<div><b>Ningún equipo en línea</b><p>Se miró ${s.last_scan_at ? esc(cuando(s.last_scan_at)) : "hace un momento"} y nadie contestó.</p>${escanear}</div></li>`);
    return;
  }
  pintarVivo(caja, lista.slice(0, 6).map((d) => `<li data-sitio="dev-${d.id}"><button type="button" class="mini" data-dev="${d.id}">${devIcon(d)}
      <span class="mini-id"><span class="mini-name"><span>${esc(d.display_name)}</span>${isSelf(d) ? '<span class="tag accent">Esta PC</span>' : ""}</span><span class="mini-sub">${esc(deQuien(d))}</span></span>
      <span class="mini-val"><span class="mono">${esc(d.ip || "sin IP")}</span></span></button></li>`).join(""));
}

/* ---- Resumen de hoy ---- */
const HOY_ICO = { bad: "x", warn: "alert", info: "info", ok: "check", none: "unknown" };
const HOY_NIVEL = { bad: "Grave", warn: "Aviso", info: "Para saber", ok: "Bien", none: "No se sabe" };
function renderHoy() {
  const h = portada.hoy, caja = $("#hoy");
  $("#hoy-title").textContent = h && h.label === "ayer" ? "Resumen de ayer" : "Resumen de hoy";
  // Encendido, el enlace dice a qué hora llega; se enciende y se cambia en «En casa».
  $("#hoy-noche").textContent = h && h.send && h.send.enabled ? `Cada noche, a las ${h.send.time}` : "Recibirlo cada noche";
  if (!h || !(h.lines || []).length) {
    paint(caja, `<li class="vacio">${icon(h === undefined ? "scan" : h === null ? "alert" : "calendar", "ico-lg")}<div><b>${h === undefined ? "Leyendo el día…" : h === null ? "No se pudo leer el resumen" : "Aquí irá lo que pasó en el día"}</b>${h ? "<p>Cortes de internet, equipos nuevos y vigilados que se cayeron.</p>" : h === null ? `<p>La aplicación no contestó.</p>${casaReleer("hoy")}` : ""}</div></li>`);
    return;
  }
  // Solo el icono lleva color: una línea entera en azul parece un enlace. Qué tan serio es, también con palabras.
  paint(caja, h.lines.map((l) => {
    const n = HOY_ICO[l.level] ? l.level : "none";
    return `<li><span class="n-${n}">${icon(HOY_ICO[n])}</span><span><span class="sr-only">${HOY_NIVEL[n]}: </span>${esc(l.text)}</span></li>`;
  }).join(""));
}

/* ---- Actividad reciente ---- */
/* Cuánto estuvo o faltó, solo si las dos horas se vieron de verdad: entre una baja deducida (la app estaba
   cerrada) y la siguiente alta no hay duración que decir. */
function conDuracion(lista) {
  return lista.map((e, i) => {
    const previo = lista.slice(i + 1).find((x) => x.device_id === e.device_id && ["connected", "disconnected"].includes(x.event_type));
    const s = previo && !previo.inferred && !e.inferred && previo.event_type !== e.event_type ? (toDate(e.timestamp || e.at) - toDate(previo.timestamp || previo.at)) / 1000 : null;
    return { ...e, dura: s != null && s > 0 ? s : null };
  });
}
function renderActivity() {
  let items = [];
  const ov = state.overview;
  if (ov && Array.isArray(ov.activity) && ov.activity.length) {
    items = conDuracion(ov.activity).slice(0, 5).map((e) => {
      const tipo = e.event_type || e.type, dev = state.byId.get(e.device_id), fuera = tipo === "disconnected", ip = tipo === "ip_changed";
      const antes = ip && (/^\s*(\S+)\s*->/.exec(e.detail || "") || [])[1];
      return { at: e.timestamp || e.at, id: e.device_id, name: e.name || e.display_name || (dev && dev.display_name) || `#${e.device_id}`, off: fuera, info: ip,
        verb: fuera ? (e.inferred ? "ya no estaba" : "se desconectó") : ip ? "cambió de dirección" : e.dura != null && e.dura < 3600 ? "volvió a conectarse" : "se conectó",
        note: ip ? (antes ? `De ${antes} a ${e.ip || (dev && dev.ip) || "otra"}` : e.detail || "") : e.inferred ? "Se fue con la aplicación cerrada: esa es la última vez que se vio"
          : e.dura == null ? "" : fuera ? `Estuvo ${durationText(e.dura)}` : e.dura < 3600 ? `Estuvo ${durationText(e.dura)} sin conexión` : `Llevaba ${durationText(e.dura)} sin conexión` };
    });
  } else {
    // Sin el endpoint de actividad se deduce de los propios equipos: sus altas y bajas de las últimas 24 h.
    const desde = Date.now() - 86400e3;
    state.devices.forEach((d) => {
      if (d.online && d.connected_since && toDate(d.connected_since) > desde) items.push({ at: d.connected_since, id: d.id, name: d.display_name, verb: "se conectó" });
      if (!d.online && d.last_disconnected && toDate(d.last_disconnected) > desde) items.push({ at: d.last_disconnected, id: d.id, name: d.display_name, verb: "se desconectó", off: true });
    });
    items = items.sort((a, b) => (toDate(b.at) || 0) - (toDate(a.at) || 0)).slice(0, 5);
  }
  if (!items.length) {
    paint($("#activity"), `<li class="vacio">${icon("clock", "ico-lg")}<div><b>Aquí saldrá quién se conecta y quién se va</b><p>Nadie entró ni salió en las últimas 24 h.</p></div></li>`);
    return;
  }
  pintarVivo($("#activity"), items.map((e) => `<li class="act" data-sitio="act-${esc(e.id)}-${esc(e.at)}"><span class="act-time">${esc(cuando(e.at))}</span><span class="act-dot${e.off ? " off" : e.info ? " info" : ""}" aria-hidden="true"></span>
      <div class="act-body"><button type="button" class="act-link" data-dev="${esc(e.id)}"><b>${esc(e.name)}</b> <span class="act-verb">${esc(e.verb)}</span></button>${e.note ? `<span class="act-note">${esc(e.note)}</span>` : ""}</div></li>`).join(""));
}

/* ---- Redes ---- */
function renderNetworks() {
  const redes = networkGroups(), mas = $("#net-mas"), corta = redes.length > 3 && !portada.redesTodas, van = corta ? redes.slice(0, 2) : redes;
  $("#net-count").textContent = redes.length ? plural(redes.length, "red", "redes") : "";
  if (!redes.length) paint($("#networks"), `<li class="vacio">${icon("wifi", "ico-lg")}<div><b>Todavía no hay equipos registrados</b><p>La primera red sale aquí en cuanto termine el primer escaneo.</p></div></li>`);
  else paint($("#networks"), van.map((n) => `<li class="net"><div class="net-top">${icon(n.kind === "routed" ? "route" : "wifi", "ico-sm")}<b>${esc(n.label)}</b>${n.cidr && !n.label.includes(n.cidr.split(".").slice(0, 3).join(".")) ? `<span class="mono muted">${esc(n.cidr)}</span>` : ""}${n.active ? '<span class="tag ok">Actual</span>' : ""}
      <span class="net-n">${n.online ? `${n.online} de ${n.total} en línea` : plural(n.total, "equipo guardado", "equipos guardados")}</span></div>${n.active ? `<div class="meter" aria-hidden="true"><i data-v="${n.total ? Math.round((n.online / n.total) * 100) : 0}"></i></div>` : ""}</li>`).join(""));
  mas.hidden = redes.length <= 3;
  const otras = redes.slice(2);
  paint(mas, `<span>${corta ? `Otras ${otras.length} redes, ${plural(otras.reduce((t, n) => t + n.total, 0), "equipo guardado", "equipos guardados")}` : ""}</span><button type="button" class="link-btn" data-hacer="ver-redes" aria-expanded="${!corta}">${corta ? `Ver las ${redes.length}` : "Ver menos"}</button>`);
}
acciones["ver-redes"] = () => { portada.redesTodas = !portada.redesTodas; renderNetworks(); };

registrarVista("resumen", {
  pintar: renderOverview,
  entrar: () => Promise.all([cargarGente(), cargarHoy()]),
  refrescar: refrescarPortada,
  sub() {
    const redes = networkGroups(), actual = redes.find((n) => n.active);
    return [actual ? actual.label : "", redes.length ? plural(redes.length, "red conocida", "redes conocidas") : ""].filter(Boolean).join(", ");
  },
});
/* El corte cambia también las cifras y de quién es el botón azul. */
alLlegar("internet", () => { if (state.view === "resumen") renderOverview(); });
