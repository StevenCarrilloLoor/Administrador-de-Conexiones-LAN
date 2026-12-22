/* Administrador LAN — lógica del panel
   ---------------------------------------------------------------------------
   Vanilla JS sin dependencias ni compilación (la CSP solo admite scripts del
   propio origen). Organización:
     utilidades · tema · diálogos · datos · navegación · Resumen · Dispositivos ·
     panel de detalle · Alertas · Reglas · Análisis · Ajustes · paleta · WebSocket
   Regla de oro del renderizado: cada vista se pinta solo si está visible y solo
   si su HTML cambió; así el refresco periódico no roba el foco ni la selección. */
"use strict";

const DOW = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];
const DOW_LARGO = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];
const VIEWS = ["resumen", "dispositivos", "alertas", "reglas", "analisis", "ajustes"];
const PAGE_SIZE = 200;   // filas por tanda: con miles de equipos la tabla sigue fluida

const state = {
  devices: [],
  byId: new Map(),
  alerts: [],
  rules: [],
  status: null,
  subnets: [],
  health: { summaries: [], samples: [] },
  router: null,
  overview: null,
  overviewSupported: null,     // null = sin comprobar; false = el servidor no lo ofrece
  related: new Map(),          // id de equipo -> grupo de "probablemente el mismo equipo"
  view: "resumen",
  segment: "all",
  layout: "table",
  density: "comfortable",
  selection: new Set(),
  sortColumn: "seen",
  sortDir: "desc",
  shownLimit: PAGE_SIZE,
  shortcutsEnabled: true,
  networkFromUrl: null,
  ownerFromUrl: null,
  trustEditing: null,          // id del equipo cuya confianza se está cambiando
  trustAqui: new Set(),        // equipos marcados desde Alertas en esta visita (para «Deshacer»)
  adopt: null,                 // {id, from, status: "busy"|"done"|"error", msg, previo}
  drawerId: null,
  drawerTab: "resumen",
  drawerDetail: null,
  portChecking: new Set(),   // "equipo:puerto" que se están comprobando
  presenceWindow: 30,          // 30 o 90 días en la presencia por día
  presenceDay: null,           // columna elegida (índice dentro de la ventana)
  presenceSummary: null,
  presenceScope: "watched",    // ranking de Análisis: "watched" | "all"
  detailChart: null,
  alertState: "unread",
  alertSev: new Set(),
  alertSel: null,
  virtual: null,               // GET /api/network/virtual (null = aún sin leer)
  vnError: null,               // por qué falló la última lectura de las redes virtuales
  vnBusy: false,               // «Comprobar ahora» en curso
  vnTurno: 0,                  // última lectura pedida y última aplicada: una
  vnAplicado: 0,               // respuesta vieja no pisa a una nueva
  vnOpen: new Set(),           // grupos plegables abiertos (sobreviven a los repintados)
  visibility: null,            // GET /api/network/visibility: networks
  qvError: null,
  rendered: {},                // última versión pintada de cada contenedor
};

/* ================================ utilidades ================================ */
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function icon(name, cls) {
  return `<svg class="ico${cls ? " " + cls : ""}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

/* Pinta un contenedor solo si el HTML cambió. Reescribir el mismo DOM cada 30 s
   hacía perder el foco del teclado, la selección de texto y el desplazamiento. */
function paint(el, html) {
  if (!el) return false;
  const key = el.id || el.dataset.paintKey;
  if (key && state.rendered[key] === html) return false;
  const foco = focoDentro(el);
  el.innerHTML = html;
  if (key) state.rendered[key] = html;
  if (foco != null) devolverFoco(el, foco);
  return true;
}
/* Al repintar, el botón con el foco desaparece y el teclado volvía al principio de
   la página. Se devuelve al mismo botón, reconocido por sus data-…; si ya no está
   (se marcó como leída), a la caja: nunca a otro botón, que haría otra cosa. */
function focoDentro(el) {
  const a = document.activeElement;
  if (!a || a === el || !a.attributes || !el.contains || !el.contains(a)) return null;
  return [...a.attributes].filter((x) => x.name.startsWith("data-"))
    .map((x) => `[${x.name}="${String(x.value).replace(/["\\]/g, "\\$&")}"]`).join("");
}
function devolverFoco(el, selector) {
  const mismo = selector ? el.querySelector(selector) : null;
  if (!mismo && el.getAttribute("tabindex") == null) el.setAttribute("tabindex", "-1");
  (mismo || el).focus({ preventScroll: true });
}

/* Convierte el `detail` de FastAPI en texto legible (a veces es un objeto). */
function detailToText(detail, fallback) {
  if (detail == null) return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map((d) => detailToText(d, "")).filter(Boolean);
    return parts.length ? parts.join(" · ") : fallback;
  }
  if (typeof detail === "object") {
    if (detail.message) return String(detail.message);
    if (detail.msg) return String(detail.msg);
    try { return JSON.stringify(detail); } catch (_) { return fallback; }
  }
  return String(detail);
}

async function api(path, opts) {
  let res;
  try {
    res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts));
  } catch (netErr) {
    setBackendReachable(false, "No se pudo contactar con el servidor local.");
    throw new Error("Sin conexión con el servidor de la aplicación.");
  }
  setBackendReachable(true);
  if (res.status === 401) {
    location.href = "/login";
    throw new Error("No autenticado");
  }
  if (!res.ok && res.status !== 501) {
    let msg = res.statusText;
    let detail = null;
    try { detail = (await res.json()).detail; msg = detailToText(detail, msg); } catch (_) {}
    if (res.status === 429) {
      const wait = res.headers.get("Retry-After");
      if (wait) msg = `${msg} (reintenta en ${wait} s)`;
    }
    const err = new Error(msg);
    err.status = res.status;
    // El `detail` tal cual: a veces trae más que el mensaje (p. ej. el informe
    // de aplicación de las reglas, con el motivo de cada equipo).
    err.detail = detail;
    throw err;
  }
  if (res.status === 204) return null;
  return res.json();
}

const FMT_DIA = new Intl.DateTimeFormat("es", { day: "numeric", month: "short" });
const FMT_HORA = new Intl.DateTimeFormat("es", { hour: "2-digit", minute: "2-digit", hour12: false });
const FMT_FECHA_LARGA = new Intl.DateTimeFormat("es", { weekday: "long", day: "numeric", month: "long" });

function toDate(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d) ? null : d;
}
function hhmm(iso) { const d = toDate(iso); return d ? FMT_HORA.format(d) : "—"; }
function diaCorto(iso) { const d = toDate(iso); return d ? FMT_DIA.format(d).replace(".", "") : "—"; }
function esHoy(d) { const n = new Date(); return d.toDateString() === n.toDateString(); }
function esAyer(d) { const n = new Date(); n.setDate(n.getDate() - 1); return d.toDateString() === n.toDateString(); }
/* "17:30", "ayer, 21:13" o "22 jul, 21:13": la hora sola basta para hoy. */
function cuando(iso) {
  const d = toDate(iso);
  if (!d) return "—";
  if (esHoy(d)) return FMT_HORA.format(d);
  if (esAyer(d)) return `ayer, ${FMT_HORA.format(d)}`;
  return `${FMT_DIA.format(d).replace(".", "")}, ${FMT_HORA.format(d)}`;
}
function rango(desde, hasta) {
  const a = toDate(desde), b = toDate(hasta);
  if (!a || !b) return cuando(desde || hasta);
  if (Math.abs(b - a) < 60000) return cuando(desde);
  if (a.toDateString() === b.toDateString()) return `${cuando(desde)} – ${FMT_HORA.format(b)}`;
  return `${cuando(desde)} – ${cuando(hasta)}`;
}
function absTime(iso) {
  const d = toDate(iso);
  return d ? d.toLocaleString("es") : "—";
}
function relTime(iso) {
  const then = toDate(iso);
  if (!then) return "nunca";
  const s = Math.round((Date.now() - then.getTime()) / 1000);
  if (s < 5) return "ahora";
  if (s < 60) return `hace ${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `hace ${m} min`;
  const h = Math.round(m / 60);
  if (h < 24) return `hace ${h} h`;
  const d = Math.round(h / 24);
  return `hace ${d} d`;
}
function durationText(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds || 0)));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rem = minutes % 60;
  if (hours < 24) return `${hours} h${rem ? ` ${rem} min` : ""}`;
  const days = Math.floor(hours / 24);
  const remH = hours % 24;
  return `${days} d${remH ? ` ${remH} h` : ""}`;
}
function elapsedFrom(iso) {
  const d = toDate(iso);
  return d ? durationText((Date.now() - d.getTime()) / 1000) : "—";
}
const FMT_NUM1 = new Intl.NumberFormat("es", { maximumFractionDigits: 1 });
function fmtMs(v) {
  if (v == null || !isFinite(Number(v))) return "—";
  const n = Number(v);
  return `${n >= 10 ? Math.round(n) : FMT_NUM1.format(n)} ms`;
}
function plural(n, uno, varios) { return `${n} ${n === 1 ? uno : varios}`; }
function median(values) {
  const v = values.filter((x) => x != null && isFinite(x)).map(Number).sort((a, b) => a - b);
  if (!v.length) return null;
  const mid = Math.floor(v.length / 2);
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
}
function debounce(fn, wait) {
  let timer = null;
  return function debounced(...args) {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), wait);
  };
}
function ipSortKey(ip) {
  const p = String(ip || "").split(".").map(Number);
  return p.length === 4 && p.every((n) => !isNaN(n)) ? p[0] * 2 ** 24 + p[1] * 2 ** 16 + p[2] * 256 + p[3] : 2 ** 32;
}

/* ---------------------------------- avisos --------------------------------- */
function toast(msg, kind) {
  const box = $("#toast-container");
  const previous = box.lastElementChild;
  // El mismo aviso repetido (5 equipos nuevos a la vez) se agrupa con un contador.
  if (previous && previous.dataset.msg === msg) {
    const n = Number(previous.dataset.count || "1") + 1;
    previous.dataset.count = String(n);
    previous.querySelector(".toast-text").textContent = `${msg} (×${n})`;
    return;
  }
  while (box.children.length >= 4) box.firstElementChild.remove();
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.dataset.msg = msg;
  el.dataset.count = "1";
  const text = document.createElement("span");
  text.className = "toast-text";
  text.textContent = msg;
  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.setAttribute("aria-label", "Descartar aviso");
  close.innerHTML = icon("x", "ico-sm");
  close.addEventListener("click", () => el.remove());
  el.append(text, close);
  box.appendChild(el);
  const life = kind === "bad" ? 8000 : 4500;   // los errores necesitan leerse
  setTimeout(() => el.classList.add("toast-out"), life);
  setTimeout(() => el.remove(), life + 400);
}

let backendReachable = true;
function setBackendReachable(ok, detail) {
  if (ok === backendReachable) return;
  backendReachable = ok;
  const banner = $("#offline-banner");
  if (ok) { banner.hidden = true; return; }
  banner.textContent = (detail || "Sin conexión con el servidor.") +
    " Los datos que ves pueden estar desactualizados. Reintentando…";
  banner.hidden = false;
}

/* ----------------------------------- tema ---------------------------------- */
const THEME_KEY = "acl-theme";
const THEME_ORDER = ["auto", "dark", "light"];

function readTheme() {
  try { return localStorage.getItem(THEME_KEY) || "auto"; } catch (_) { return "auto"; }
}
function applyTheme(mode) {
  const value = THEME_ORDER.includes(mode) ? mode : "auto";
  if (value === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", value);
  try { localStorage.setItem(THEME_KEY, value); } catch (_) {}
  $$("[data-theme-set]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeSet === value)));
  // Chart.js no lee las variables CSS en vivo: se vuelve a dibujar con el tema nuevo.
  if (state.detailChart && state.drawerDetail) drawLatencyChart(state.drawerDetail.metrics);
}
function cycleTheme() {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(readTheme()) + 1) % THEME_ORDER.length];
  applyTheme(next);
  toast({ auto: "Tema: el del sistema", dark: "Tema oscuro", light: "Tema claro" }[next], "good");
}

/* ------------------------------ diálogos accesibles ------------------------------
   Un diálogo recibe el foco al abrirse, no deja escapar el tabulador y devuelve
   el foco al control de origen al cerrarse (WCAG 2.4.3 / 4.1.2). */
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
  'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
const modalStack = [];

function focusableIn(root) {
  return $$(FOCUSABLE, root).filter((el) => !el.closest("[hidden]") && el.offsetParent !== null);
}
function openModal(sel, focusSel) {
  const el = $(sel);
  if (!el || !el.hidden) return;
  modalStack.push({ el, back: document.activeElement });
  el.hidden = false;
  const target = (focusSel && $(focusSel, el)) || focusableIn(el)[0];
  if (target) target.focus();
}
function closeModal(sel) {
  const el = $(sel);
  if (!el || el.hidden) return;
  el.hidden = true;
  const idx = modalStack.findIndex((m) => m.el === el);
  const entry = idx >= 0 ? modalStack.splice(idx, 1)[0] : null;
  if (entry && entry.back && document.contains(entry.back)) {
    try { entry.back.focus(); } catch (_) {}
  }
}
function topModal() { return modalStack.length ? modalStack[modalStack.length - 1].el : null; }
function trapFocus(ev) {
  if (ev.key !== "Tab") return;
  const modal = topModal();
  if (!modal) return;
  const items = focusableIn(modal);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
  else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
}

/* Confirmación o texto con el estilo de la app. Sustituye a confirm()/prompt(),
   que bloquean el navegador, ignoran el tema y no admiten explicación.
   Devuelve una promesa: true / el texto escrito, o null si se cancela. */
let dialogResolver = null;
function dialogo({ titulo, texto, confirmar = "Aceptar", peligro = false, entrada = null }) {
  if (dialogResolver) dialogResolver(null);
  $("#dlg-title").textContent = titulo;
  $("#dlg-text").textContent = texto || "";
  const ok = $("#dlg-ok");
  ok.textContent = confirmar;
  ok.className = "btn " + (peligro ? "btn-danger" : "btn-primary");
  const wrap = $("#dlg-input-wrap");
  wrap.hidden = !entrada;
  if (entrada) {
    $("#dlg-input-label").textContent = entrada.etiqueta || "";
    $("#dlg-input").value = entrada.valor || "";
  }
  openModal("#dialog-modal", entrada ? "#dlg-input" : (peligro ? "#dlg-cancel" : "#dlg-ok"));
  return new Promise((resolve) => {
    dialogResolver = (value) => {
      dialogResolver = null;
      closeModal("#dialog-modal");
      resolve(value);
    };
  });
}

async function copyToClipboard(text) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copiado: ${text}`, "good");
  } catch (_) {
    toast("El navegador no permitió copiar. Selecciónalo a mano.", "warn");
  }
}

/* ============================= modelo de equipos ============================= */
/* El tipo que eligió el usuario manda sobre el detectado. */
function effectiveType(d) { return d.custom_type || d.detected_type || d.device_type || ""; }

/* Categoría e icono a partir de TODA la evidencia, para que una cámara Dahua no
   acabe como "equipo de red" ni una consola dentro de un IoT genérico. */
const VISUAL = {
  camera: { icon: "camera", label: "Cámara" },
  console: { icon: "gamepad", label: "Consola" },
  printer: { icon: "printer", label: "Impresora" },
  network: { icon: "router", label: "Router / red" },
  tv: { icon: "tv", label: "TV / multimedia" },
  speaker: { icon: "speaker", label: "Audio inteligente", bucket: "iot" },
  mobile: { icon: "phone", label: "Teléfono / tablet" },
  computer: { icon: "laptop", label: "Computadora" },
  storage: { icon: "storage", label: "NAS / almacenamiento" },
  iot: { icon: "bulb", label: "IoT / hogar" },
  unknown: { icon: "unknown", label: "Sin identificar" },
};
const BUCKET_LABEL = {
  unknown: "Sin identificar", mobile: "Teléfonos y tablets", camera: "Cámaras", network: "Router y red",
  computer: "Computadoras", tv: "TV y multimedia", iot: "IoT y hogar", console: "Consolas",
  printer: "Impresoras", storage: "NAS y almacenamiento",
};

function classify(d) {
  // Con un tipo elegido por el usuario, el icono sale SOLO de ese tipo: si no,
  // el título deducido ("Hikvision · Camara IP · .10") seguiría mandando.
  if (d.custom_type) return classify({ detected_type: d.custom_type });
  // El tipo detectado ya pesó los servicios: un Mac o un HomePod que anuncian
  // AirPlay no son una TV. Lo demás solo decide si ese tipo no dice nada.
  const vago = !d.detected_type || /probable|\bred\b|airplay|computadora \/ servidor/i.test(d.detected_type);
  if (!vago && Object.keys(d).length > 1) {
    const kind = classify({ detected_type: d.detected_type });
    if (kind !== "unknown") return kind;
  }
  const services = (d.services || []).map((s) => `${s.name || ""} ${s.instance || ""}`).join(" ").toLowerCase();
  const identity = [effectiveType(d), d.detected_model, d.display_name, d.detected_name, d.hostname,
    d.vendor, d.detected_manufacturer].filter(Boolean).join(" ").toLowerCase();
  const v = `${identity} ${services}`;
  if (/c[aá]mara|camera|hikvision|dahua|rtsp|onvif|nvr|dvr|timbre|doorbell/.test(v)) return "camera";
  if (/playstation|\bps[345]\b|xbox|nintendo|steam deck|consola|game console/.test(v)) return "console";
  if (/impresora|printer|laserjet|deskjet|officejet|epson|brother/.test(v)) return "printer";
  // La identidad declarada pesa más que un puerto suelto: muchos routers exponen el 5000.
  if (/router|gateway|access point|\bap\b|switch|mesh|repetidor|extender|red \(|tp-link|cudy/.test(identity)) return "network";
  if (/smart tv|\btv\b|televisor|roku|chromecast|fire ?tv|apple ?tv|streaming|airplay|airtunes|google ?cast/.test(v)) return "tv";
  if (/altavoz|speaker|homepod|echo|sonos/.test(v)) return "speaker";
  if (/iphone|ipad|android|tel[eé]fono|m[oó]vil|smartphone|tablet|\breloj\b|watch/.test(v)) return "mobile";
  if (/\bnas\b|synology|qnap|storage|almacenamiento|servidor de archivos/.test(identity)) return "storage";
  if (/laptop|notebook|desktop|comput|windows|\bpc\b|\bmac\b|macbook|imac|servidor|raspberry/.test(v)) return "computer";
  if (/\bsmb\b|\bnfs\b/.test(services)) return "storage";
  if (/router|gateway|mesh|repetidor|extender/.test(v)) return "network";
  if (/iot|smart home|tuya|enchufe|sensor|bombilla|termostato|hogar/.test(v)) return "iot";
  return "unknown";
}
function visualOf(d) { return VISUAL[d._kind] || VISUAL.unknown; }
function typeBucket(d) { return (VISUAL[d._kind] && VISUAL[d._kind].bucket) || d._kind || "unknown"; }

function makerOf(d) {
  if (d.is_random_mac && (!d.vendor_short || /aleatoria/i.test(d.vendor_short))) return "MAC privada";
  return d.vendor_short || d.detected_manufacturer || "";
}
function subLine(d) {
  if (isSelf(d)) return ["Esta PC", d.network_label ? `adaptador ${d.network_label}` : ""].filter(Boolean).join(" · ");
  const maker = makerOf(d);
  // «No anuncia nada» solo si el servidor lo dice; uno anterior que no manda el
  // motivo cae en la deducción del panel.
  const callado = "unknown_reason" in d ? d.unknown_reason === "mac_privada_sin_senales" : maker === "MAC privada";
  const kind = d._kind === "unknown"
    ? (callado ? "no anuncia nada" : maker ? "sin identificar" : "Sin identificar")
    : visualOf(d).label;
  return [maker, kind, d.owner ? `de ${d.owner}` : ""].filter(Boolean).join(" · ");
}
const MAC_PRIVADA_TIP = "Este equipo oculta su fabricante a propósito y puede cambiar de dirección cada cierto " +
  "tiempo. Por eso no sabemos su marca, y al cambiar puede aparecer como un equipo nuevo.";
/* Subtítulo de la tabla: igual que subLine, con «MAC privada» explicado al pasar
   el ratón o al enfocar (un botón, para que el teclado también llegue). */
function subLineHtml(d) {
  const txt = esc(subLine(d));
  if (isSelf(d) || makerOf(d) !== "MAC privada") return txt;
  return txt.replace("MAC privada", `<button type="button" class="tip-btn" data-tip="${esc(MAC_PRIVADA_TIP)}">MAC privada</button>`);
}

/* ===================== identidad: de dónde sale el nombre ===================== */
const NOMBRE_ORIGEN = {
  tuyo: { icono: "edit", texto: "Nombre que le pusiste tú" },
  anunciado: { icono: "signal", texto: "Nombre que anuncia el propio equipo" },
  dns: { icono: "signal", texto: "Nombre que da el DNS de la red" },
};
/* Marca pequeña tras el nombre: lo que la app vio, lo que escribió el usuario o
   lo que solo supone. Un equipo sin nada que suponer ("Sin identificar") no la
   lleva, ni esta PC, que ya tiene su etiqueta. */
function nameSourceMark(d) {
  if (isSelf(d)) return "";
  const s = d.name_source;
  if (s === "deducido") {
    return d._kind === "unknown" ? ""
      : '<span class="tag sup" title="No anuncia nombre: este título se arma con su fabricante y su tipo">deducido</span>';
  }
  const o = NOMBRE_ORIGEN[s];
  return o ? `<span class="src" title="${esc(o.texto)}">${icon(o.icono, "ico-sm")}<span class="sr-only">${esc(o.texto)}</span></span>` : "";
}
const TRUST_FRASE = { mio: "tuyo", casa: "de casa", visita: "una visita", desconocido: "un equipo que no conoces" };
function trustTag(d) {
  if (d.trust === "visita") return '<span class="tag">Visita</span>';
  if (d.trust === "desconocido") return '<span class="tag crit">No lo conozco</span>';
  return "";
}
function isSelf(d) {
  if (d.is_self === true) return true;
  const ids = state.overview && state.overview.self_device_ids;
  return Array.isArray(ids) && ids.includes(d.id);
}

/* Normaliza cada equipo una vez al llegar: categoría y texto de búsqueda
   precalculados. Antes se recalculaban en cada pulsación del buscador. */
function prepareDevices(list) {
  for (const d of list) {
    d._kind = classify(d);
    d._seen = d.online ? 8.64e15 : (toDate(d.last_seen) || new Date(0)).getTime();
    d._hay = [d.ip, d.mac, d.custom_name, d.hostname, d.vendor, d.vendor_short, d.device_group, d.notes,
      d.owner, d.custom_type,
      d.network_label, d.network_cidr, d.device_type, d.display_name, d.detected_name, d.detected_model,
      d.detected_type, d.detected_manufacturer, visualOf(d).label, makerOf(d),
      ...(d.services || []).map((s) => s.name)]
      .filter(Boolean).join(" ").toLowerCase();
  }
  return list;
}

function setDevices(list) {
  state.carga = "lista";
  // Si el equipo abierto se enciende o cambia de dirección, ya se le puede (o no) revisar.
  const alcance = () => {
    const d = state.byId.get(state.drawerId);
    return d && [d.online, d.presence_unknown, d.ip, d.network_active].join("|");
  };
  const antes = alcance();
  state.devices = prepareDevices(list || []);
  state.byId = new Map(state.devices.map((d) => [d.id, d]));
  // La selección no puede apuntar a equipos que ya no existen.
  for (const id of [...state.selection]) if (!state.byId.has(id)) state.selection.delete(id);
  populateFilters();
  populateRuleTargets();
  renderChrome();
  renderView();
  if (state.drawerId != null) {
    if (state.byId.has(state.drawerId)) {
      renderDrawerHead();
      if (antes !== alcance()) void cargarPuertos(state.drawerId);
    } else closeDrawer();
  }
}

/* ================================ carga de datos ================================ */
/* Cuándo se PIDIÓ por última vez cada cosa: sirve para saber si la bandeja y la
   portada son anteriores a un cambio del contador de alertas. */
const pedido = { alerts: 0, overview: 0 };
let alertRefreshTimer = null;

async function loadStatus() {
  const inicio = Date.now();
  const antes = unackFromStatus();
  try {
    state.status = await api("/api/status");
    renderStatus();
    // Lo mismo que llega por el WebSocket, para cuando no conecta o cuando se apaga
    // la vigilancia de internet, que entonces ya no difunde nada.
    if ("internet" in state.status) ponerInternet(state.status.internet);
    // Un escaneo que falla no difunde cambios: sin volver a pedir la lista, todos
    // seguirían «En línea» para siempre.
    const parado = escaneoParado();
    if (parado || state.escaneoParado) void loadDevices();
    state.escaneoParado = parado;
    // El contador de sin leer cambió (alerta de la defensa ARP, otra pestaña que
    // marcó leídas...) y lo cargado es anterior: bandeja y portada se ponen al día.
    const ahora = unackFromStatus();
    if (antes != null && ahora != null && ahora !== antes && !alertRefreshTimer) {
      alertRefreshTimer = setTimeout(() => {
        alertRefreshTimer = null;
        if (pedido.alerts < inicio - 2000) void loadAlerts();
        if (pedido.overview < inicio - 2000) void loadOverview();
      }, 800);
    }
  } catch (e) { console.error("status", e); }
}
function ponerInternet(actual) {
  const antes = String(cifraInternet());
  state.internet = actual;
  if (state.view === "resumen" && antes !== String(cifraInternet())) renderOverview();
}
/* [valor, nota, clase] de la primera cifra de la portada, o null con la vigilancia
   apagada. «Hay», «falla» y «no se sabe» nunca se ven igual. */
function cifraInternet() {
  const net = state.internet;
  if (net && net.enabled === false) return null;
  if (!net || !net.status) return ["No se sabe", (net && net.title) || "Todavía sin comprobar", ""];
  if (FALLO_INTERNET.includes(net.status)) {
    return ["Falla", net.outage && net.outage.started_at ? `Desde ${cuando(net.outage.started_at)}` : net.title || "", "crit"];
  }
  const ms = net.internet && net.internet.ms;
  const nota = [ms != null ? `Responde en ${fmtMs(ms)}` : "", net.measured_at ? cuando(net.measured_at) : ""].filter(Boolean).join(" · ");
  return ["Funciona", nota || net.title || "", "ok"];
}
/* El mismo margen con el que el servidor deja de fiarse de lo último que vio. */
function escaneoParado() {
  const s = state.status.scanner || {}, c = state.status.config || {};
  if (s.last_error) return true;
  const espera = (c.online_ttl || 90) + 2 * (s.interval_seconds || 30);
  return !!(c.auto_scan && s.last_scan_at) && Date.now() - toDate(s.last_scan_at) > espera * 1000;
}
async function loadDevices() {
  try {
    setDevices(await api("/api/devices"));
  } catch (e) {
    console.error("devices", e);
    if (state.carga !== "lista") { state.carga = "fallo"; renderView(); }
  }
}

const ALERT_PAGE = 500;   // lo máximo que GET /api/alerts entrega por petición

/* Junta listas de alertas sin repetir ninguna, de la más reciente a la más antigua. */
function mergeAlerts(...lists) {
  const byId = new Map();
  lists.forEach((list) => (Array.isArray(list) ? list : []).forEach((a) => {
    if (a && a.id != null && !byId.has(a.id)) byId.set(a.id, a);
  }));
  return [...byId.values()].sort((a, b) =>
    (a.timestamp < b.timestamp ? 1 : a.timestamp > b.timestamp ? -1 : Number(b.id) - Number(a.id)));
}
/* Las NO LEÍDAS primero. Antes se pedían "las 500 más recientes" sin mirar el
   estado: las leídas ocupaban sitio y una crítica sin leer antigua se quedaba
   fuera (el servidor conserva hasta 2000 sin leer). Si la página de no leídas
   sale llena se piden aparte las críticas sin leer, que no pueden faltar; si
   sobra sitio, se completa con leídas para la pestaña "Todas". */
async function fetchAlerts() {
  let unread;
  try {
    unread = await api(`/api/alerts?limit=${ALERT_PAGE}&state=unread`);
  } catch (e) {
    if (e.status !== 422) throw e;
    return api(`/api/alerts?limit=${ALERT_PAGE}`);   // servidor sin filtro por estado
  }
  if (!Array.isArray(unread)) unread = [];
  const resto = unread.length >= ALERT_PAGE
    ? `/api/alerts?limit=${ALERT_PAGE}&state=unread&severity=critical`
    : `/api/alerts?limit=${ALERT_PAGE - unread.length}&state=read`;
  const extra = await api(resto).catch(() => []);
  return mergeAlerts(unread, extra);
}
async function loadAlerts() {
  pedido.alerts = Date.now();
  try {
    state.alerts = await fetchAlerts();
    renderChrome();
    if (state.view === "alertas" || state.view === "resumen") renderView();
  } catch (e) { console.error("alerts", e); }
}

function unackFromStatus() {
  const c = state.status && state.status.counts;
  return c && typeof c.alerts_unack === "number" ? c.alerts_unack : null;
}
/* Alertas sin leer: total y desglose por gravedad. El panel solo tiene cargada
   una parte de las alertas, así que el total sale de /api/status y el desglose
   de /api/overview (alerts_unread), que cuentan TODAS. Lo cargado actúa de
   suelo: si el servidor va por detrás (o no ofrece esos datos), una alerta sin
   leer ya presente en la bandeja nunca desaparece de su gravedad. `truncated`
   avisa de que hay más alertas sin leer que las que la bandeja puede enseñar. */
function unreadCounts() {
  const loaded = { total: 0, critical: 0, warning: 0, info: 0 };
  let falsas = 0;       // falsas alarmas de esta PC: el servidor las cuenta como críticas
  state.alerts.forEach((a) => {
    if (a.acknowledged) return;
    loaded.total += 1;
    const sev = gravedad(a);
    if (sev !== a.severity && a.severity === "critical") falsas += 1;
    if (sev === "critical" || sev === "warning" || sev === "info") loaded[sev] += 1;
  });
  const srv = state.overview && state.overview.alerts_unread;
  const tieneSrv = !!srv && typeof srv.total === "number";
  const unack = unackFromStatus();
  const total = unack != null ? unack : (tieneSrv ? srv.total : loaded.total);
  const de = (k) => Math.min(total, Math.max(tieneSrv && typeof srv[k] === "number" ? srv[k] - (k === "critical" ? falsas : 0) : 0, loaded[k]));
  return {
    total, critical: de("critical"), warning: de("warning"), info: de("info"),
    loaded: loaded.total, loadedCritical: loaded.critical,
    truncated: total > loaded.total && state.alerts.length >= ALERT_PAGE,
  };
}
/* Críticas sin leer que el servidor enumera en la portada (overview.attention)
   y que la bandeja no tiene cargadas. */
function missingCriticalAttention() {
  const att = state.overview && Array.isArray(state.overview.attention) ? state.overview.attention : [];
  if (!att.length) return [];
  const loaded = new Set(state.alerts.map((a) => a.id));
  return att.filter((x) => x && x.kind === "critical_alert" && x.alert_id != null && !loaded.has(x.alert_id));
}
/* Tras marcar alertas como leídas se ajustan los contadores en memoria, para
   que la insignia y la portada no enseñen un instante las cifras de antes; la
   recarga posterior confirma los números del servidor. */
function noteLocalAck(alerts) {
  const srv = state.overview && state.overview.alerts_unread;
  const ids = new Set(alerts.map((a) => a.id));
  if (srv) {
    alerts.forEach((a) => {
      if (typeof srv.total === "number") srv.total = Math.max(0, srv.total - 1);
      if (a.severity !== "total" && typeof srv[a.severity] === "number") srv[a.severity] = Math.max(0, srv[a.severity] - 1);
    });
  }
  if (state.overview && Array.isArray(state.overview.attention)) {
    state.overview.attention = state.overview.attention.filter((x) => !(x.kind === "critical_alert" && ids.has(x.alert_id)));
  }
  if (unackFromStatus() != null) {
    state.status.counts.alerts_unack = Math.max(0, state.status.counts.alerts_unack - alerts.length);
  }
}
async function loadRules() {
  try {
    state.rules = await api("/api/rules");
    if (state.editingRule != null && !state.rules.some((r) => r.id === state.editingRule)) {
      stopEditRule();
      toast("La regla que estabas cambiando ya no existe.", "warn");
    }
    if (state.view === "reglas") renderRulesView();
    if (state.drawerId != null) {
      renderDrawerHead();   // la marca "Bloqueo pendiente" depende de las reglas
      if (state.drawerTab === "reglas") renderDrawerRules();
    }
  } catch (e) { console.error("rules", e); }
}
async function loadInsights(refreshRouter) {
  // Por su cuenta: el sondeo del router puede tardar segundos (o fallar) y la
  // presencia no depende de él.
  void loadPresenceSummary();
  try {
    const [health, router] = await Promise.all([
      api("/api/network/health?hours=24"),
      api(`/api/network/router${refreshRouter ? "?refresh=true" : ""}`),
    ]);
    state.health = health || { summaries: [] };
    state.router = router;
    if (state.view === "analisis" || state.view === "resumen") renderView();
    renderNetCard();
  } catch (e) { console.error("insights", e); }
}
async function loadSubnets() {
  try { state.subnets = await api("/api/network/subnets"); renderNetCard(); } catch (_) {}
}

/* ====================== redes virtuales y visibilidad de la red ======================
   GET /api/network/virtual: lo que esta PC sabe de sus redes virtuales (Tailscale,
   ZeroTier, Radmin VPN, Hamachi). Leer no envía nada a la red; ?check=true pregunta
   con SendARP solo a los equipos ya conocidos (hasta 6 s). GET /api/network/visibility:
   lo que vio el último barrido terminado de cada red física, con sus avisos. */

// La nota que pone el servidor a una red sin equipos (agent/virtual_networks.py,
// _nota_vecinos): si varias redes la comparten, se dice una vez en plural.
const VN_NOTA_SIN_EQUIPOS = "Esta PC no ha hablado todavía con ningún otro equipo de esta red. Cuando juguéis o compartáis algo, aparecerá aquí.";
const VN_NUMEROS = { 2: "dos", 3: "tres", 4: "cuatro" };
// Qué significa cada estado de un equipo de ZeroTier, Radmin o Hamachi.
const VN_EXPLICA = {
  "activo ahora": "Windows lo confirmó hace un momento",
  "visto antes": "Sin confirmar ahora: puede estar o no",
  "en línea": "Contestó a la pregunta",
  "no contesta": "Se le preguntó y nadie contestó: no está conectado ahora",
  "sin respuesta a tiempo": "Se le preguntó y no contestó dentro de los 6 s: no se sabe si está",
  "no se pudo comprobar": "Windows no pudo hacer la pregunta. No significa que esté desconectado",
  "sin comprobar: no dio tiempo": "No dio tiempo a preguntarle: se pregunta a 32 a la vez y el plazo es de 6 s",
};
const VN_SISTEMAS = { windows: "Windows", linux: "Linux", android: "Android", macos: "macOS", ios: "iOS" };
// Por encima de esto, los que no están en línea se pliegan en un resumen.
const VN_PLIEGUE = 8;

function capitalizar(s) { s = String(s || ""); return s ? s[0].toUpperCase() + s.slice(1) : s; }
function medioRed(desc) {
  desc = String(desc || "");
  return /wi-?fi|wireless|wlan|802\.11/i.test(desc) ? "Wi‑Fi · " : /ethernet|gbe|gigabit/i.test(desc) ? "Ethernet · " : "";
}
/* Equipos a los que «Comprobar ahora» preguntaría (el servidor, como mucho 64 por red). */
function vnPreguntables(r) {
  return ((r && r.networks) || []).filter((n) => n.kind !== "tailscale")
    .reduce((s, n) => s + Math.min((n.peers || []).length, 64), 0);
}

async function loadVirtual(modo) {
  const check = modo === "check";
  // Mientras se comprueba no se lee aparte: la comprobación lo trae todo, y una
  // lectura que llegara después la pisaría.
  if (state.vnBusy) return;
  const turno = ++state.vnTurno;
  if (check) {
    state.vnBusy = true;
    $("#vn-live").textContent = `Preguntando a ${plural(vnPreguntables(state.virtual), "equipo", "equipos")}, hasta 6 s…`;
    renderVirtual();
  }
  const errorAntes = state.vnError;
  let r = null, fallo = null;
  try {
    r = await api(`/api/network/virtual${check ? "?check=true" : modo === "refresh" ? "?refresh=true" : ""}`);
  } catch (e) {
    fallo = e.message || "No se pudo leer el estado de las redes virtuales.";
  } finally {
    if (check) state.vnBusy = false;
  }
  // Una respuesta más vieja que la última aplicada no pisa a la nueva.
  if (turno < state.vnAplicado) { renderVirtual(); return; }
  state.vnAplicado = turno;
  if (fallo) state.vnError = fallo;
  else { state.virtual = r && Array.isArray(r.networks) ? r : { networks: [] }; state.vnError = null; }
  // El lector de pantalla oye el resultado de comprobar (ya terminada: si no,
  // oía "Preguntando...") y cada error nuevo, una vez; el recuadro de error no
  // lleva role="alert", que se volvería a anunciar con cada repintado.
  if (check) $("#vn-live").textContent = state.vnError || vnMetaTexto();
  else if (state.vnError && state.vnError !== errorAntes) $("#vn-live").textContent = state.vnError;
  renderVirtual();
}

async function loadVisibility() {
  try {
    const r = await api("/api/network/visibility");
    state.visibility = r && Array.isArray(r.networks) ? r.networks : [];
    state.qvError = null;
  } catch (e) {
    state.qvError = e.message || "No se pudo leer lo que vio el último barrido.";
  }
  renderNetNotice();
  renderQueVio();
}

function vnMetaTexto() {
  const r = state.virtual;
  if (state.vnBusy) return `Preguntando a ${plural(vnPreguntables(r), "equipo", "equipos")}, hasta 6 s…`;
  if (!r || !r.generated_at) return "";
  if (r.checked) {
    const preguntados = r.networks.reduce((s, n) => s + Number(n.checked_count || 0), 0);
    // De TODOS los conocidos (no solo los 64 por red a los que llega): así cuadra
    // con el "comprobados X de N" de cada red.
    const total = r.networks.filter((n) => n.kind !== "tailscale").reduce((s, n) => s + (n.peers || []).length, 0);
    return `Comprobado ${relTime(r.generated_at)}: se preguntó a ${preguntados} de ${plural(total, "equipo", "equipos")}`;
  }
  return `Leído ${relTime(r.generated_at)}`;
}

function renderVirtualHead() {
  const meta = $("#vn-meta");
  if (!meta) return;
  meta.textContent = vnMetaTexto();
  const btn = $("#vn-check-btn");
  // Solo se ofrece cuando hay a quién preguntar (Tailscale ya trae su propia lista).
  btn.hidden = vnPreguntables(state.virtual) === 0 && !state.vnBusy;
  btn.classList.toggle("is-busy", !!state.vnBusy);
  if (state.vnBusy) btn.setAttribute("aria-busy", "true"); else btn.removeAttribute("aria-busy");
  // Mientras se comprueba, leer aparte no serviría (la comprobación lo trae todo).
  $("#vn-refresh-btn").disabled = !!state.vnBusy;
}

function renderVirtual() {
  if (state.view !== "analisis") return;
  renderVirtualHead();
  const body = $("#vn-body");
  // Repintar destruye lo que tenía el foco (el resumen de un grupo plegable): se
  // devuelve al mismo grupo para que el teclado no se pierda.
  const activo = document.activeElement;
  const grupo = activo && activo.closest ? activo.closest("[data-vn-open]") : null;
  const clave = grupo && body.contains(grupo) ? grupo.dataset.vnOpen : null;
  if (paint(body, vnBodyHtml(state.virtual, state.vnError)) && clave) {
    const nuevo = $$("[data-vn-open]", body).find((d) => d.dataset.vnOpen === clave);
    if (nuevo && nuevo.querySelector("summary")) nuevo.querySelector("summary").focus();
  }
}

/* Abrir o cerrar un grupo no debe forzar el siguiente repintado: lo pintado ya
   coincide con lo que se pintaría. */
function vnRecordarAbierto(clave, abierto) {
  if (abierto) state.vnOpen.add(clave); else state.vnOpen.delete(clave);
  state.rendered["vn-body"] = vnBodyHtml(state.virtual, state.vnError);
}

function vnBodyHtml(r, error) {
  if (!r && !error) return `<div class="vn-skel" aria-hidden="true"><i></i><i></i><i></i></div>`;
  const redes = (r && r.networks) || [];
  const fallo = error || (r && r.error) || "";
  const partes = [];
  if (fallo) partes.push(vnErrorHtml(fallo, redes.length > 0));
  if (!redes.length) {
    if (!fallo) {
      partes.push(`<div class="empty vn-empty"><b>Esta PC no tiene redes virtuales</b><p>No se encontró Tailscale ni adaptadores
        de ZeroTier, Radmin VPN o Hamachi. Si juegas por una de ellas, instálala y conéctate en esta PC: aparecerá aquí sola.</p>
        <button type="button" class="btn btn-sm" data-vn-refresh>Volver a leer</button></div>`);
    }
    return partes.join("");
  }
  partes.push(vnOnlineHtml(redes));
  const vacias = redes.filter((n) => n.kind !== "tailscale" && !(n.peers || []).length);
  // El índice da a cada red su propio id: puede haber dos de la misma clase
  // (un adaptador de ZeroTier por cada red unida).
  redes.forEach((n, i) => {
    if (n.kind === "tailscale") partes.push(vnTailscaleHtml(n, i));
    else if ((n.peers || []).length) partes.push(vnVecinosHtml(n, i));
  });
  if (vacias.length) partes.push(vnVaciasHtml(vacias));
  return partes.join("");
}

function vnErrorHtml(texto, hayRedes) {
  const ayuda = hayRedes ? "Lo de abajo es lo que sí se pudo leer."
    : "No se sabe qué redes hay ni quién está en ellas. Pulsa «Volver a leer»; si se repite, el motivo queda en el registro de la aplicación.";
  return `<div class="vn-error">${icon("alert")}<div><p><b>${esc(texto)}</b></p><p>${ayuda}</p></div></div>`;
}

/* Nombre de cada red para el resumen: si hay dos con el mismo nombre, con su rango. */
function vnNombresDeRed(redes) {
  const cuenta = new Map();
  redes.forEach((n) => cuenta.set(n.name, (cuenta.get(n.name) || 0) + 1));
  return new Map(redes.map((n) => [n, cuenta.get(n.name) > 1 && n.cidr ? `${n.name} (${n.cidr})` : n.name]));
}

/* La respuesta a la pregunta de la vista: quién está en línea ahora, por su nombre. */
function vnOnlineHtml(redes) {
  const nombres = vnNombresDeRed(redes);
  const porRed = new Map();
  let desconocidos = 0;
  redes.forEach((n) => (n.peers || []).forEach((p) => {
    if (p.online === true) {
      if (!porRed.has(n)) porRed.set(n, []);
      porRed.get(n).push(p);
    } else if (p.online == null) desconocidos += 1;
  }));
  const total = [...porRed.values()].reduce((s, l) => s + l.length, 0);
  const sabe = redes.some((n) => (n.kind === "tailscale" ? n.connected === true : (n.peers || []).length > 0));
  if (!total) {
    if (!sabe) return "";
    return `<p class="vn-online"><span class="vn-online-k none"><span class="st ${desconocidos ? "unk" : "off"}"><i></i></span>${
      desconocidos ? "Nadie confirmado en línea ahora" : "Nadie en línea ahora"}</span></p>`;
  }
  const MAX = 4;
  let mostrados = 0;
  const trozos = [];
  porRed.forEach((lista, red) => {
    const visibles = lista.slice(0, Math.max(0, MAX - mostrados));
    mostrados += visibles.length;
    if (!visibles.length) return;
    const equipos = visibles.map((p) => (p.name ? `<b>${esc(p.name)}</b>` : `<b class="mono">${esc(p.ip)}</b>`));
    const unidos = equipos.length > 1 ? `${equipos.slice(0, -1).join(", ")} y ${equipos[equipos.length - 1]}` : equipos[0];
    trozos.push(`${unidos} <span class="where">en ${esc(nombres.get(red))}</span>`);
  });
  const resto = total - mostrados;
  return `<p class="vn-online"><span class="vn-online-k"><span class="st on"><i></i></span>En línea ahora:</span><span>${
    trozos.join(", ")}${resto > 0 ? ` y ${resto} más` : ""}</span></p>`;
}

function vnMasHtml(clave, resumen, filas) {
  const abierto = state.vnOpen.has(clave);
  return `<details class="vn-more" data-vn-open="${esc(clave)}"${abierto ? " open" : ""}><summary>${resumen}` +
    `<span class="vn-toggle"><span class="when-closed">Ver los ${filas.length}</span><span class="when-open">Ocultar</span></span>` +
    `</summary><ul class="vn-list">${filas.join("")}</ul></details>`;
}

function vnTailscalePeerHtml(p) {
  const on = p.online === true;
  const nombre = p.name || p.ip || "";
  const estado = capitalizar(p.state || (on ? "en línea" : "desconectado"));
  // Sin conexión abierta no hay "directa" ni "por relé": la celda queda vacía
  // (en columnas pinta "—"; en el móvil no ocupa línea).
  const conexion = on && p.direct === true ? "Directa" : on && p.relay ? `Por relé «${esc(p.relay)}»` : "";
  const visto = on ? "ahora" : p.last_seen ? `${diaCorto(p.last_seen)} · ${relTime(p.last_seen)}` : "—";
  const so = p.os ? (VN_SISTEMAS[String(p.os).toLowerCase()] || capitalizar(p.os)) : "";
  const sub = [p.ip, so].filter(Boolean).join(" · ");
  // La conexión va dos veces: en la línea de la IP (estrecho) y en su columna
  // (ancho); el CSS enseña una sola, y la oculta no se lee.
  return `<li class="vn-peer${on ? "" : " off"}"><b class="vn-name" title="${esc(nombre)}">${esc(nombre)}</b>` +
    `<span class="vn-sub mono">${esc(sub)}${conexion ? `<span class="vn-sub-cx"> · ${conexion}</span>` : ""}</span>` +
    `<span class="vn-st"><span class="st ${on ? "on" : "off"}"><i></i>${esc(estado)}</span></span>` +
    `<span class="vn-cx">${conexion}</span><span class="vn-vi">${esc(visto)}</span></li>`;
}

/* Tailscale sin conectar: etiqueta y qué hacer según su BackendState (`backend`). */
const TS_ABRIR = "Conéctalo desde el icono de Tailscale en la barra de tareas de Windows y pulsa «Volver a leer».";
const TS_SIN_CONECTAR = {
  Stopped: ["Detenida", TS_ABRIR],
  NoState: ["No conectada", TS_ABRIR],
  NeedsLogin: ["Sin sesión", "Inicia sesión desde el icono de Tailscale en la barra de tareas de Windows y pulsa «Volver a leer»."],
  NeedsMachineAuth: ["En espera", "Pide al administrador de tu red de Tailscale que apruebe esta PC; después pulsa «Volver a leer»."],
  Starting: ["Conectando…", "Espera unos segundos y pulsa «Volver a leer»."],
};

function vnTailscaleHtml(n, i) {
  const peers = n.peers || [];
  const on = peers.filter((p) => p.online === true);
  let tag, cuenta, nota = "";
  if (n.connected === true) {
    tag = `<span class="tag">Conectada</span>`;
    cuenta = peers.length ? `<span class="vn-count"><b>${on.length} en línea</b> de ${peers.length}</span>` : "";
    if (!peers.length && n.note) nota = `<p class="vn-note">${esc(n.note)}</p>`;
  } else if (n.connected === false) {
    // Un estado que no conocemos (o un servidor sin `backend`): el consejo general.
    const [etiqueta, consejo] = TS_SIN_CONECTAR[n.backend] || [n.backend ? "Sin datos" : "No conectada", TS_ABRIR];
    tag = `<span class="tag${n.backend === "Starting" ? "" : " warn"}">${esc(etiqueta)}</span>`;
    cuenta = `<span class="vn-count">No se sabe quién está en línea</span>`;
    const estado = capitalizar(n.state);
    nota = `<p class="vn-note">${esc(estado)}${estado && !/[.…]$/.test(estado) ? "." : ""} ${esc(n.note || "")}</p>` +
      `<p class="vn-note">${esc(consejo)}</p>`;
  } else {
    tag = `<span class="tag warn">Sin respuesta</span>`;
    cuenta = `<span class="vn-count"><span class="st unk"><i></i>No se sabe quién está en línea</span></span>`;
    nota = `<p class="vn-note"><b>${esc(n.state || "No se pudo leer el estado de Tailscale")}.</b> ${esc(n.note || "")}</p>`;
  }
  let lista = "";
  if (peers.length) {
    const fuera = peers.filter((p) => p.online !== true);
    const cabecera = `<div class="vn-cols" aria-hidden="true"><span>Equipo</span><span>Estado</span>` +
      `<span>Conexión</span><span class="r">Visto</span></div>`;
    const filasOn = on.map(vnTailscalePeerHtml).join("");
    const filasFuera = fuera.length > VN_PLIEGUE
      ? vnMasHtml("tailscale-fuera", `<span class="st off"><i></i>${plural(fuera.length, "desconectado", "desconectados")}</span>`,
        fuera.map(vnTailscalePeerHtml))
      : `<ul class="vn-list">${fuera.map(vnTailscalePeerHtml).join("")}</ul>`;
    lista = `${cabecera}<ul class="vn-list">${filasOn}</ul>${filasFuera}`;
  }
  return `<section class="vn-net" aria-labelledby="vn-h-${i}"><div class="vn-net-head"><h3 id="vn-h-${i}">Tailscale</h3>${tag}` +
    `${n.local_ip ? `<span class="mono">${esc(n.local_ip)}</span>` : ""}${cuenta}</div>${nota}${lista}</section>`;
}

function vnVecinoHtml(p, preguntando) {
  const estado = String(p.state || "");
  const cls = p.online === true ? "on" : p.online === false ? "off" : "unk";
  const aviso = estado === "no se pudo comprobar"
    ? `<svg class="ico" role="img" aria-label="Aviso"><use href="#i-alert"/></svg>` : "";
  // Mientras se comprueba sigue a la vista el estado anterior, con "Preguntando…".
  const porque = preguntando ? "Preguntando…" : VN_EXPLICA[estado] || "";
  return `<li class="vn-peer${p.online === false ? " off" : ""}"><b class="vn-name mono">${esc(p.ip)}</b>` +
    `<span class="vn-sub mono">${esc(p.mac || "")}</span><span class="vn-st"><span class="st ${cls}"><i></i>${aviso}${
      esc(capitalizar(estado) || "Sin datos de su estado")}</span></span>` +
    `<span class="vn-why">${esc(porque)}</span></li>`;
}

function vnVecinosHtml(n, i) {
  const peers = n.peers || [];
  const on = peers.filter((p) => p.online === true);
  const resto = peers.filter((p) => p.online !== true);
  const desconocidos = resto.some((p) => p.online == null);
  // A cuáles preguntará la comprobación en curso: como mucho 64 por red.
  const preguntados = new Set(state.vnBusy ? peers.slice(0, 64) : []);
  const fila = (p) => vnVecinoHtml(p, preguntados.has(p));
  let cuenta;
  if (state.vnBusy) {
    cuenta = "Comprobando…";
  } else if (n.checked) {
    const comprobados = Number(n.checked_count || 0);
    cuenta = (on.length ? `<b>${on.length} en línea</b> de ${peers.length}` : desconocidos ? "Nadie confirmado" : "Nadie en línea") +
      ` · comprobados ${comprobados === peers.length ? comprobados : `${comprobados} de ${peers.length}`}`;
  } else {
    cuenta = on.length ? `<b>${on.length} ${on.length === 1 ? "activo" : "activos"} ahora</b> de ${peers.length}` : "Nadie activo ahora";
  }
  let filasResto;
  if (resto.length > VN_PLIEGUE) {
    const porEstado = new Map();
    resto.forEach((p) => porEstado.set(p.state, (porEstado.get(p.state) || 0) + 1));
    const resumen = [...porEstado].map(([e, c]) => `${c} ${esc(e)}`).join(" · ");
    filasResto = vnMasHtml(`${n.kind}-${n.cidr}`, `<span class="st ${desconocidos ? "unk" : "off"}"><i></i>${resumen}</span>`,
      resto.map(fila));
  } else {
    filasResto = `<ul class="vn-list">${resto.map(fila).join("")}</ul>`;
  }
  const id = `vn-h-${i}`;
  return `<section class="vn-net" aria-labelledby="${id}"><div class="vn-net-head"><h3 id="${id}">${esc(n.name)}</h3>` +
    `<span class="tag">${esc(n.state || "Conectada")}</span>${n.local_ip ? `<span class="mono">${esc(n.local_ip)}</span>` : ""}` +
    `<span class="vn-count">${cuenta}</span></div>${n.note ? `<p class="vn-note">${esc(n.note)}</p>` : ""}` +
    `<ul class="vn-list">${on.map(fila).join("")}</ul>${filasResto}</section>`;
}

/* Las redes sin equipos van juntas, en una línea cada una, con su explicación una vez. */
function vnVaciasHtml(vacias) {
  const normal = (n) => !n.note || n.note === VN_NOTA_SIN_EQUIPOS;
  const filas = vacias.map((n) => {
    const ips = [n.local_ip, n.cidr].filter(Boolean).join(" · ");
    const derecha = normal(n) ? `<span class="right">Sin equipos todavía</span>` : `<span class="right warn">${esc(n.note)}</span>`;
    return `<li><span class="name">${esc(n.name)}</span><span class="tag">${esc(n.state || "Conectada")}</span>` +
      `<span class="mono">${esc(ips)}</span>${derecha}</li>`;
  }).join("");
  const normales = vacias.filter(normal).length;
  const nota = normales === 0 ? "" : normales === 1 && vacias.length === 1 ? VN_NOTA_SIN_EQUIPOS
    : `En ${normales === 1 ? "esta red" : `estas ${VN_NUMEROS[normales] || normales} redes`}, esta PC no ha hablado todavía con ningún otro equipo. ` +
      "Cuando juguéis o compartáis algo, aparecerán aquí.";
  return `<section class="vn-net" aria-label="Redes sin equipos"><ul class="vn-quiet">${filas}</ul>` +
    `${nota ? `<p class="vn-note">${esc(nota)}</p>` : ""}</section>`;
}

/* ---------------------------- qué vio el último barrido ---------------------------- */
const AVISO_TONO = { nadie: "crit", incompleto: "warn", solo_router: "warn", npcap_sin_router: "info", npcap_ciego: "info" };
const AVISO_ORDEN = ["nadie", "incompleto", "solo_router", "npcap_sin_router", "npcap_ciego"];
function avisoCorto(kind, red) {
  if (kind === "nadie") return "No contestó nadie, ni el router.";
  if (kind === "incompleto") return "Barrido a medias: no se dan bajas.";
  if (kind === "solo_router") return "Solo contesta el router.";
  if (kind === "npcap_sin_router") return red.complete ? "Npcap no oyó al router; se completó preguntando uno a uno." : "Npcap no oyó al router.";
  if (kind === "npcap_ciego") return "Npcap no oye en este adaptador; los equipos se preguntaron uno a uno.";
  return null;
}

/* El barrido de la red de la tarjeta (la de ESTA PC ahora). Si esa red aún no
   tiene barrido (se acaba de cambiar de red), nada: el aviso de la anterior no
   vale para esta. Solo sin datos de subred se usa el único barrido que haya. */
function visibilidadActual() {
  const redes = state.visibility || [];
  const subredes = state.subnets || [];
  if (subredes.length) {
    const subnet = subredes.find((s) => s.installed) || subredes[0];
    return redes.find((b) => b.cidr === subnet.cidr) || null;
  }
  return redes.length === 1 ? redes[0] : null;
}

function renderNetNotice() {
  const el = $("#nc-notice");
  if (!el) return;
  const red = visibilidadActual();
  const avisos = (red && red.notices) || [];
  if (!avisos.length) { el.hidden = true; paint(el, ""); return; }
  const orden = (a) => { const i = AVISO_ORDEN.indexOf(a.kind); return i < 0 ? AVISO_ORDEN.length : i; };
  const principal = [...avisos].sort((a, b) => orden(a) - orden(b))[0];
  const tono = AVISO_TONO[principal.kind] || "info";
  const texto = avisoCorto(principal.kind, red) || principal.text;
  const mas = avisos.length - 1;
  el.className = `nc-notice ${tono}`;
  el.hidden = false;
  paint(el, `${icon(tono === "info" ? "info" : "alert")}<span>${esc(texto)} <a href="#analisis" data-go="que-vio">Ver por qué</a>` +
    `${mas > 0 ? ` <span class="more">y ${plural(mas, "aviso más", "avisos más")}</span>` : ""}</span>`);
}

function qvRedHtml(b) {
  const avisos = b.notices || [];
  let router = "";
  if (b.gateway) {
    router = b.gateway_seen
      ? `<span class="qv-gw"><span class="st on"><i></i></span>Router <span class="mono">${esc(b.gateway)}</span> contestó</span>`
      : `<span class="qv-gw"><span class="st off"><i></i></span>Router <span class="mono">${esc(b.gateway)}</span> no contestó</span>`;
  }
  const notas = avisos.length
    ? `<ul class="qv-notes">${avisos.map((a) => {
        const tono = AVISO_TONO[a.kind] || "info";
        return `<li class="${tono}">${icon(tono === "info" ? "info" : "alert")}<span>${esc(a.text)}</span></li>`;
      }).join("")}</ul>`
    : `<p class="qv-ok">${icon("check")}<span>${b.gateway_seen && !b.npcap_blind && b.complete
      ? "Sin avisos: Npcap oyó al router y se preguntó a todas las direcciones." : "Sin avisos."}</span></p>`;
  const fila = (k, v, total) => `<dt${total ? ' class="total"' : ""}>${k}</dt><dd${total ? ' class="total"' : ""}>${Number(v || 0)}</dd>`;
  return `<section class="qv-net" aria-label="${esc(b.cidr)}"><div class="qv-title"><h3>${esc(medioRed(b.description) + b.cidr)}</h3>${router}</div>` +
    `${notas}<dl class="qv-kv">${fila("Captura directa (Npcap)", b.direct)}${fila("Tabla de Windows, confirmados ahora", b.windows)}` +
    `${fila("Recordados sin confirmar", b.doubtful)}${fila("Preguntados uno a uno (SendARP)", b.sendarp)}` +
    `${fila("Direcciones que contestaron", b.total, true)}</dl></section>`;
}

function renderQueVio() {
  if (state.view !== "analisis") return;
  const body = $("#qv-body");
  const meta = $("#qv-meta");
  if (!body) return;
  const redes = state.visibility;
  if (redes == null) {
    if (state.qvError) paint(body, qvErrorHtml(state.qvError, false));
    return;
  }
  // Si la última lectura falló, se dice, y debajo queda lo último que se leyó.
  const aviso = state.qvError ? qvErrorHtml(state.qvError, redes.length > 0) : "";
  if (!redes.length) {
    meta.textContent = "";
    paint(body, `${aviso}<div class="empty vn-empty"><b>Aún no hay ningún barrido terminado</b><p>Aparecerá aquí en cuanto termine el próximo escaneo.</p></div>`);
    return;
  }
  const ultimo = redes.map((b) => b.at).filter(Boolean).sort().pop();
  meta.textContent = ultimo ? relTime(ultimo) : "";
  paint(body, aviso + redes.map(qvRedHtml).join(""));
}

/* "Volver a leer" es de las redes virtuales: aquí se reintenta solo. */
function qvErrorHtml(texto, hayDatos) {
  const ayuda = hayDatos ? "Lo de abajo es lo último que se pudo leer." : "Se volverá a intentar tras el próximo escaneo.";
  return `<div class="vn-error">${icon("alert")}<div><p><b>${esc(texto)}</b></p><p>${ayuda}</p></div></div>`;
}
/* Portada en un solo viaje cuando el servidor lo ofrece; si no, se calcula aquí
   con lo que ya está cargado (sin inventar nada: solo se omite lo que falta). */
let criticalSyncKey = "";
async function loadOverview() {
  if (state.overviewSupported === false) return;
  pedido.overview = Date.now();
  try {
    state.overview = await api("/api/overview");
    state.overviewSupported = true;
    // El desglose de alertas sin leer sale de aquí: insignia y bandeja incluidas.
    renderChrome();
    if (state.view === "resumen") renderOverview();
    else if (state.view === "alertas") renderView();
    // La portada enumera una crítica que la bandeja no tiene: se recarga la
    // bandeja, una sola vez por conjunto para no entrar en bucle si no aparece.
    const faltan = missingCriticalAttention().map((x) => x.alert_id).join(",");
    if (faltan && faltan !== criticalSyncKey) { criticalSyncKey = faltan; void loadAlerts(); }
    else if (!faltan) criticalSyncKey = "";
  } catch (e) {
    if (e.status === 404 || e.status === 405) state.overviewSupported = false;
  }
}
/* Estado de internet: se pide al abrir y después llega solo por el WebSocket. */
async function loadInternet() {
  try {
    state.internet = (await api("/api/internet?hours=1&days=1&buckets=12")).current;
    if (state.view === "resumen") renderOverview();
  } catch (_) { state.internet = null; }
}
let relatedSupported = null;
async function loadRelated() {
  if (relatedSupported === false) return;
  try {
    const r = await api("/api/devices/related");
    const clusters = Array.isArray(r) ? r : (r && (r.clusters || r.groups)) || [];
    if (r && r.available === false) relatedSupported = false;
    else relatedSupported = true;
    const map = new Map();
    clusters.forEach((c) => (c.device_ids || []).forEach((id) => map.set(id, c)));
    state.related = map;
    renderView();
  } catch (e) {
    // 422: un servidor sin este endpoint interpreta "related" como /api/devices/{id}.
    if (e.status === 404 || e.status === 405 || e.status === 422) relatedSupported = false;
  }
}

let refreshTimer = null;
/* Varias novedades seguidas (escaneo + reglas + alertas) se agrupan en una sola
   recarga. Si el servidor ya difunde los cambios de equipos por WebSocket
   (devices_delta), la lista no se vuelve a pedir entera: solo lo demás. */
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    // Las subredes también: tras un cambio de red la tarjeta "Red actual" se
    // quedaba con la foto del arranque hasta recargar la página.
    const loads = [loadStatus(), loadAlerts(), loadOverview(), loadSubnets(), loadVisibility()];
    if (!state.deltaSeen) loads.push(loadDevices());
    if (state.view === "analisis") loads.push(loadVirtual());
    Promise.all(loads).catch(() => {});
  }, 400);
}

/* Aplica un devices_delta ({rev, changed: [equipo completo], removed: [id]}):
   se sustituyen por id solo los equipos que cambiaron. */
function applyDevicesDelta(delta) {
  const map = new Map(state.devices.map((d) => [d.id, d]));
  (delta.changed || []).forEach((d) => { if (d && d.id != null) map.set(d.id, d); });
  (delta.removed || []).forEach((id) => map.delete(id));
  setDevices([...map.values()]);
}

/* ================================== navegación ================================== */
function viewFromHash() {
  const h = location.hash.replace(/^#/, "").split("?")[0];
  return VIEWS.includes(h) ? h : null;
}
function navigate(view, extra) {
  if (!VIEWS.includes(view)) return;
  if (extra && extra.segment) setSegment(extra.segment, false);
  if (location.hash !== `#${view}`) location.hash = view;   // deja historial: Atrás funciona
  else switchView(view);
}
function switchView(name) {
  if (!VIEWS.includes(name)) return;
  state.view = name;
  $$(".nav-item").forEach((a) => {
    if (a.dataset.view === name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  $$(".view").forEach((v) => { v.hidden = v.id !== `view-${name}`; });
  $$("[data-view-only]").forEach((b) => { b.hidden = b.dataset.viewOnly !== name; });
  $("#page-title").textContent = $(`#view-${name}`).dataset.title;
  document.title = `${$(`#view-${name}`).dataset.title} · Administrador LAN`;
  if (name === "reglas") void loadRules();
  if (name === "analisis") { void loadInsights(false); void loadVirtual(); void loadVisibility(); }
  if (name === "ajustes") { void loadDefense(); void loadNotif(); void loadRoutedInterface(); void loadBackup(); void loadDb(); }
  if (name === "resumen" && state.overviewSupported !== false) void loadOverview();
  renderView();
  syncUrl();
}

function renderView() {
  renderSubtitle();
  switch (state.view) {
    case "resumen": renderOverview(); break;
    case "dispositivos": renderDevices(); break;
    case "alertas": renderAlertsView(); break;
    case "reglas": renderRulesView(); break;
    case "analisis": renderInsights(); break;
    default: break;
  }
}

function renderSubtitle() {
  const sub = $("#page-sub");
  const devs = state.devices;
  const online = devs.filter((d) => d.online).length;
  let text = "";
  if (state.view === "resumen") {
    const last = state.status && state.status.scanner && state.status.scanner.last_scan_at;
    const hoy = FMT_FECHA_LARGA.format(new Date());
    text = `${hoy.charAt(0).toUpperCase()}${hoy.slice(1)}${last ? ` · último escaneo ${cuando(last)}` : ""}`;
  } else if (state.view === "dispositivos") {
    const redes = new Set(devs.map((d) => d.network_key).filter(Boolean)).size;
    text = devs.length ? `${plural(devs.length, "registrado", "registrados")} en ${plural(redes, "red", "redes")} · ${online} en línea` : "";
  } else if (state.view === "alertas") {
    const c = unreadCounts();
    const grupos = groupAlerts(state.alerts.filter((a) => !a.acknowledged)).length;
    if (!c.total) text = "Nada pendiente";
    else if (c.truncated) text = `${c.total} sin leer · se muestran ${c.loaded}, en ${plural(grupos, "asunto", "asuntos")}`;
    else text = `${c.total} sin leer${grupos ? `, agrupadas en ${plural(grupos, "asunto", "asuntos")}` : ""}`;
  } else if (state.view === "reglas") {
    text = "Quita internet a un equipo o a un grupo, al momento o según un horario";
  } else if (state.view === "analisis") {
    text = "Qué hay en la red, quién es quién y cómo responde · las cifras sin datos no se estiman";
  } else if (state.view === "ajustes") {
    text = "Red, router, avisos, defensa y datos · todo se guarda en esta PC";
  }
  sub.textContent = text;
}

/* Contadores de la navegación y de los segmentos: baratos, siempre al día. */
function renderChrome() {
  const devs = state.devices;
  $("#nav-count-devices").textContent = devs.length || "";
  const sinLeer = unreadCounts();
  const unack = sinLeer.total;
  const badge = $("#nav-badge-alerts");
  badge.hidden = !unack;
  badge.textContent = unack > 999 ? "999+" : String(unack || "");
  // Con el recuento del servidor: una crítica sin leer que no entra entre las
  // alertas cargadas sigue marcando la insignia.
  const crit = sinLeer.critical > 0;
  badge.classList.toggle("quiet", !crit);
  badge.title = crit ? "Hay alertas críticas sin leer" : "Alertas sin leer";
  const counts = segmentCounts();
  Object.entries(counts).forEach(([k, n]) => {
    const el = $(`#seg-n-${k}`);
    if (!el) return;
    el.textContent = n;
    el.classList.toggle("is-zero", !n);   // «Por revisar 0» no se pinta como aviso
  });
}

/* ===================================== estado ===================================== */
function renderStatus() {
  const st = state.status;
  if (!st) return;
  const caps = st.capabilities || {};
  // Sin autenticación no hay sesión que cerrar ni contraseña que cambiar.
  const conCuenta = !!(st.config && st.config.auth_enabled);
  $("#logout-btn").hidden = !conCuenta;
  $("#aj-cuenta").hidden = !conCuenta;
  $("#aj-cuenta-link").hidden = !conCuenta;
  if (st.version) {
    $("#app-version").textContent = `Versión ${st.version}`;
    $("#about-version").textContent = `Administrador LAN ${st.version}`;
  }

  const banner = $("#cap-banner");
  if (caps.can_scan === false) {
    banner.className = "banner banner-crit";
    banner.innerHTML = "<b>Faltan requisitos para escanear.</b><ul>" +
      (caps.messages || []).map((m) => `<li>${esc(m)}</li>`).join("") + "</ul>";
    banner.hidden = false;
  } else if (caps.is_admin === false) {
    banner.className = "banner banner-warn";
    banner.innerHTML = "<b>Ahora no se puede cortar internet a nadie.</b> Para poder hacerlo, cierra la aplicación y " +
      "ábrela con clic derecho › Ejecutar como administrador. Lo demás funciona igual.";
    banner.hidden = false;
  } else {
    banner.hidden = true;
  }

  const ab = $("#auth-banner");
  if (st.config && st.config.exposed_on_lan && !st.config.auth_enabled) {
    ab.innerHTML = "<b>El panel está expuesto en la red sin contraseña.</b> Activa la autenticación " +
      "(server.auth_required) o sírvelo solo en 127.0.0.1.";
    ab.hidden = false;
  } else { ab.hidden = true; }

  const lims = st.limitations || [];
  paint($("#limitations"), lims.map((l) => `<li>${esc(l)}</li>`).join(""));
  $("#lim-count").textContent = lims.length ? plural(lims.length, "límite documentado", "límites documentados") : "";

  const rb = $("#rules-banner");
  // Si falta el administrador ya lo dice el aviso general; aquí solo otros motivos.
  if (caps.can_control === false && caps.is_admin !== false) {
    rb.innerHTML = "<b>Las reglas se guardan pero ahora no pueden aplicarse.</b> " +
      "El control de red no está disponible en este equipo.";
    rb.hidden = false;
  } else { rb.hidden = true; }

  renderNetCard();
  renderChrome();
  renderSubtitle();
  if (state.view === "reglas") renderRulesView();
  if (state.view === "resumen") renderOverview();
  // El detalle abierto también enseña el estado de las reglas y su motivo.
  if (state.drawerId != null && state.byId.has(state.drawerId)) {
    renderDrawerHead();
    if (state.drawerTab === "reglas") renderDrawerRules();
  }
}

/* Línea del gateway en la tarjeta de red. El nombre va en UNA línea y se corta
   con puntos suspensivos (el completo queda en el title): un router llamado
   "EC220-G5 AC1300 MU-MIMO Wi-Fi Router" partía la tarjeta en tres renglones.
   La IP va aparte y no se recorta nunca: si no cabe al lado, baja entera. */
function netCardGatewayHtml(gwIp, subnet) {
  if (gwIp) {
    const gwDev = state.devices.find((d) => d.ip === gwIp && d.online) || state.devices.find((d) => d.ip === gwIp);
    // Sin el sufijo " · .1" del nombre: la IP completa va justo al lado.
    const gwName = gwDev ? String(gwDev.display_name || "").replace(/\s·\s\.\d{1,3}$/, "").trim() : "";
    const texto = gwName ? `Gateway ${gwName}` : "Gateway";
    return `<span class="nc-gw-name"${gwName ? ` title="${esc(texto)}"` : ""}>${esc(texto)}</span>` +
      `<span class="mono nc-gw-ip">${esc(gwIp)}</span>`;
  }
  const desc = subnet && subnet.description ? String(subnet.description) : "";
  return desc ? `<span class="nc-gw-name" title="${esc(desc)}">${esc(desc)}</span>` : "";
}

/* Tarjeta de red de la barra lateral: la red actual es el contexto de todo. */
let netCardRefetch = null;
let netCardChecked = "";
function renderNetCard() {
  const st = state.status;
  // La red actual es la de ESTA PC ahora (su subred), no la de cualquier equipo
  // que figure en línea: al cambiar de red, los equipos de la anterior siguen un
  // rato "en línea" y la tarjeta decía "Red actual: Red anterior · ...".
  const subnet = (state.subnets || []).find((s) => s.installed) || (state.subnets || [])[0];
  let active = state.devices.find((d) => d.network_active && d.network_label &&
    (!subnet || !d.network_cidr || d.network_cidr === subnet.cidr));
  if (!active) {
    // Hay equipos en una red activa y ninguno casa con la subred guardada: la
    // foto está caducada. Manda lo que dice el servidor y se pide otra.
    active = state.devices.find((d) => d.network_active && d.network_label);
    // Una sola comprobación por combinación: con dos adaptadores activos el
    // desajuste es legítimo y no debe convertirse en un sondeo continuo.
    const firma = `${(state.subnets || []).map((x) => x.cidr).join(",")}|${active ? active.network_cidr : ""}`;
    if (active && subnet && firma !== netCardChecked && !netCardRefetch) {
      netCardChecked = firma;
      netCardRefetch = setTimeout(() => { netCardRefetch = null; void loadSubnets(); }, 1500);
    }
  }
  let name = "Sin red detectada";
  if (active) name = active.network_label.replace(/\.x$/, ".0/24");
  else if (subnet) name = medioRed(subnet.description) + subnet.cidr;
  $("#nc-name").textContent = name;
  const gwIp = (subnet && subnet.gateway) || (state.router && state.router.router_ip) || null;
  paint($("#nc-gw"), netCardGatewayHtml(gwIp, subnet));
  const scanner = st && st.scanner;
  const dot = $("#nc-dot");
  let text = "Esperando el primer escaneo";
  dot.className = "dot";
  if (scanner) {
    // Con el escaneo automático apagado no se escanea "cada N s": se dice tal cual,
    // con la hora del último escaneo manual si lo hubo.
    const autoOff = !!(st.config && st.config.auto_scan === false);
    const noPuede = !!(st.capabilities && st.capabilities.can_scan === false);
    if (scanner.scanning) { text = "Escaneando ahora…"; dot.className = "dot busy"; }
    else if (scanner.last_error) { text = "El último escaneo falló"; dot.className = "dot crit"; }
    else if (noPuede) { text = "No se puede escanear: revisa Npcap y los permisos"; dot.className = "dot crit"; }
    else if (autoOff) {
      text = "Escaneo automático desactivado" + (scanner.last_scan_at ? ` · último ${cuando(scanner.last_scan_at)}` : "");
    } else if (scanner.last_scan_at) {
      text = `Escaneo cada ${scanner.interval_seconds || "?"} s · último ${cuando(scanner.last_scan_at)}`;
      dot.className = "dot on";
    }
  }
  $("#nc-scan-text").textContent = text;
  renderNetNotice();
}

/* ===================================== RESUMEN ===================================== */
function renderOverview() {
  const devs = state.devices;
  const online = devs.filter((d) => d.online);
  const nuevos = devs.filter((d) => d.is_new_device);
  const nuevosPrivados = nuevos.filter((d) => d.is_random_mac).length;
  const vigilados = devs.filter((d) => d.is_watched);
  const vigiladosCaidos = vigilados.filter(ausente);
  const vigiladosSinVer = vigilados.filter(sinSaber);
  const unread = state.alerts.filter((a) => !a.acknowledged);
  // Total y críticas según el servidor (cuenta todas), no según lo cargado.
  const sinLeer = unreadCounts();
  const unack = sinLeer.total;
  const criticas = sinLeer.critical;
  const redesOnline = new Set(online.map((d) => d.network_label).filter(Boolean));

  // Latencia: la del servidor (24 h) si la ofrece; si no, la mediana actual de
  // los equipos que responden. Nunca un promedio inflado por un único pico.
  const ov = state.overview || {};
  let latV = null, latNote = "";
  if (ov.latency && ov.latency.median_ms != null) {
    latV = ov.latency.median_ms;
    const win = Number(ov.latency.window_minutes || 0);
    const ventana = !win ? "" : win < 60 ? ` · últimos ${win} min` : win % 60 === 0 ? ` · últimas ${win / 60} h` : ` · últimos ${win} min`;
    latNote = `${ov.latency.samples ? `Mediana de ${plural(ov.latency.samples, "medición", "mediciones")}` : "Mediana"}${ventana}`;
  } else {
    // «Actual» es de los últimos minutos: al abrir la app tras dos meses, aquí salían
    // las mediciones de entonces hasta la primera ronda nueva.
    const cada = ((state.status && state.status.config) || {}).health_interval || 60;
    const reciente = (d) => !d.metric_at || Date.now() - toDate(d.metric_at) < Math.max(15 * 60, 3 * cada) * 1e3;
    const medidos = online.filter((d) => reciente(d) && (d.metric_at || d.latency_ms != null));
    const vals = medidos.map((d) => d.latency_ms).filter((v) => v != null);
    latV = median(vals);
    latNote = vals.length ? `Mediana actual de ${plural(vals.length, "equipo que responde", "equipos que responden")}`
      : medidos.length ? "Ningún equipo contesta ahora" : "Todavía sin mediciones recientes";
  }

  const kpi = (go, k, v, small, note, noteCls) => `
    <button type="button" class="kpi" data-go="${go}">
      <span class="kpi-k">${esc(k)}</span>
      <span class="kpi-v"><b>${esc(v)}</b>${small ? `<small>${esc(small)}</small>` : ""}</span>
      <span class="kpi-n ${noteCls || ""}">${esc(note || "")}</span>
    </button>`;
  const net = cifraInternet();
  paint($("#kpis"), [
    net ? kpi("settings:aj-velocidad", "Internet", net[0], "", net[1], net[2]) : "",
    kpi("seg:online", "En línea", online.length, `de ${devs.length} registrados`,
      redesOnline.size === 1 ? `Todos en ${[...redesOnline][0]}` : (redesOnline.size ? `En ${redesOnline.size} redes` : nadieSeSabe() ? "No se sabe ahora" : "Ninguno ahora")),
    kpi("seg:new", "Nuevos · 24 h", nuevos.length, "",
      nuevos.length ? (nuevosPrivados ? (nuevosPrivados === nuevos.length ? `Los ${nuevos.length === 1 ? "" : nuevos.length + " "}con MAC privada`.replace("Los con", "Con") : `${nuevosPrivados} con MAC privada`) : "Con MAC de fábrica") : "Ninguno"),
    kpi("seg:watched", "Vigilados", vigilados.length, "",
      !vigilados.length ? "Ninguno" : vigiladosCaidos.length ? `${vigiladosCaidos.length} sin conexión`
        : vigiladosSinVer.length ? `${vigiladosSinVer.length} no se ${vigiladosSinVer.length === 1 ? "puede" : "pueden"} ver ahora` : "Todos en línea",
      vigiladosCaidos.length ? "warn" : (vigilados.length && !vigiladosSinVer.length ? "ok" : "")),
    kpi("view:alertas", "Alertas sin leer", unack, "",
      criticas ? plural(criticas, "crítica", "críticas") : (unack ? "Ninguna crítica" : "Al día"), criticas ? "crit" : ""),
    kpi("view:analisis", "Latencia en la LAN", latV == null ? "—" : fmtMs(latV).replace(" ms", ""), latV == null ? "" : "ms", latNote),
  ].join(""));

  renderAttention({ online, nuevos, vigiladosCaidos, vigiladosSinVer, unread });
  renderOnlineNow(online);
  renderActivity();
  renderNetworks();
}

/* ¿Se sabe algo de la red? Sin la lista cargada o sin un solo escaneo terminado,
   «nada pendiente» sería un «no lo sé» pintado de verde. Devuelve qué falta, o "".
   Con un servidor que no informa del escaneo, se supone que ya terminó alguno. */
function sinDatosAun() {
  if (state.carga === "fallo") return "No se pudo leer la lista de equipos. Se vuelve a intentar sola en unos segundos.";
  if (!state.carga) return "Cargando los equipos…";
  const esc_ = state.overview && state.overview.scanner;
  return !!esc_ && !esc_.last_scan_at && !state.devices.some((d) => d.online)
    ? "Todavía no hay datos: la aplicación no ha terminado ningún escaneo de la red." : "";
}
const FALLO_INTERNET = ["sin_red", "router", "proveedor", "sin_distinguir", "dns", "portal", "vpn"];
function renderAttention({ nuevos, vigiladosCaidos, vigiladosSinVer = [], unread }) {
  const items = [];
  // 0) Internet caído: es lo que todo el mundo viene a mirar.
  const net = state.internet;
  if (net && FALLO_INTERNET.includes(net.status)) {
    items.push({ sev: "crit", ico: "wifi-off", title: net.title, text: [net.explanation, net.action].filter(Boolean).join(" "),
      meta: net.outage && net.outage.started_at ? `Desde ${cuando(net.outage.started_at)}` : "" });
  }
  // 1) Alertas críticas sin leer, agrupadas: lo primero que hay que mirar.
  groupAlerts(unread).filter((g) => g.severity === "critical").forEach((g) => {
    const info = describeAlertGroup(g);
    items.push({
      sev: "crit", ico: "shield", title: info.title, badge: "Crítica",
      text: info.lead, meta: `${plural(g.ids.length, "aviso", "avisos")} · ${rango(g.primera, g.ultima)}`,
      actions: [{ label: "Revisar", go: `alert:${g.key}` }],
    });
  });
  // Críticas que el servidor enumera y la bandeja todavía no tiene cargadas: se
  // enseñan con su texto en vez de callarlas (antes desaparecían de aquí en
  // cuanto quedaban fuera de las 500 alertas más recientes).
  const sinCargar = missingCriticalAttention();
  sinCargar.slice(0, 5).forEach((x) => {
    items.push({
      sev: "crit", ico: "shield", title: x.title || "Alerta crítica", badge: "Crítica",
      text: x.detail || "", meta: x.at ? cuando(x.at) : "",
      actions: [{ label: "Ver alertas", go: "view:alertas" }],
    });
  });
  if (sinCargar.length > 5) {
    items.push({ sev: "crit", ico: "shield", title: `${plural(sinCargar.length - 5, "alerta crítica", "alertas críticas")} más sin leer`,
      text: "", actions: [{ label: "Ver alertas", go: "view:alertas" }] });
  }
  // 2) Un equipo que el dueño dijo no conocer y está dentro ahora mismo.
  const intrusos = state.devices.filter((d) => d.trust === "desconocido" && d.online && !d.is_blocked);
  intrusos.slice(0, 3).forEach((d) => {
    items.push({ sev: "crit", ico: "alert", title: `${d.display_name} está conectado y lo marcaste como «No lo conozco»`,
      text: `${d.ip || "sin IP"} · ${d.network_label || "red actual"}. Si no es de nadie de casa, cambia la contraseña del Wi‑Fi: es lo único que lo deja fuera de verdad.`,
      actions: [{ label: "Ver equipo", go: `dev:${d.id}` }] });
  });
  if (intrusos.length > 3) {
    items.push({ sev: "crit", ico: "alert", title: `${intrusos.length - 3} equipos más que no conoces están conectados`, text: "",
      actions: [{ label: "Ver en línea", go: "seg:online" }] });
  }
  // 3) Equipos vigilados que no están: para eso se vigilan.
  vigiladosCaidos.slice(0, 4).forEach((d) => {
    const twin = relatedOnline(d);
    items.push({
      sev: "warn", ico: "eye", title: `${d.display_name} está vigilado y sin conexión`,
      text: `${d.ip || "sin IP"} · ${d.network_label || "red anterior"} · visto por última vez ${cuando(d.last_seen)}`,
      meta: twin ? `Un registro relacionado está en línea como ${twin.ip}${twin.mac !== d.mac ? ", con otra MAC" : ""}` : "",
      actions: [{ label: "Ver equipo", go: `dev:${d.id}` }],
    });
  });
  if (vigiladosCaidos.length > 4) {
    items.push({ sev: "warn", ico: "eye", title: `${vigiladosCaidos.length - 4} vigilados más sin conexión`,
      text: "", actions: [{ label: "Ver vigilados", go: "seg:watched" }] });
  }
  if (vigiladosSinVer.length) {
    items.push({ sev: "info", ico: "eye", title: `No se ${vigiladosSinVer.length === 1 ? "puede" : "pueden"} comprobar ${plural(vigiladosSinVer.length, "equipo vigilado", "equipos vigilados")}`,
      text: `${vigiladosSinVer.slice(0, 3).map((d) => d.display_name).join(", ")}${vigiladosSinVer.length > 3 ? "…" : ""}. Motivo: ${vigiladosSinVer[0].presence_unknown}.`,
      actions: [{ label: "Ver vigilados", go: "seg:watched" }] });
  }
  // 4) Bloqueos activos: que nadie olvide que un equipo está sin internet.
  const bloqueados = state.devices.filter((d) => d.is_blocked);
  if (bloqueados.length) {
    items.push({ sev: "crit", ico: "ban", title: `${plural(bloqueados.length, "equipo", "equipos")} con internet bloqueado`,
      text: bloqueados.slice(0, 3).map((d) => d.display_name).join(", ") + (bloqueados.length > 3 ? "…" : ""),
      actions: [{ label: "Ver", go: "seg:blocked" }] });
  }
  // 5) Por revisar: quién es cada equipo solo lo sabe el dueño.
  const revisar = state.devices.filter(porRevisar);
  if (revisar.length) {
    const dentro = revisar.filter((d) => d.online).length;
    items.push({ sev: "info", ico: "user", title: `${plural(revisar.length, "equipo", "equipos")} por revisar`,
      text: `Aún no has dicho si son tuyos, de casa o de una visita. ${dentro ? `${dentro === 1 ? "Uno está conectado" : `${dentro} están conectados`} ahora.` : "Ninguno está conectado ahora."}`,
      actions: [{ label: "Revisar", go: "seg:revisar" }] });
  }
  // 6) Sin identificar: se puede hacer algo al respecto con un clic. Mismo criterio
  //    que la pestaña: con otro, la portada y la lista daban cifras distintas.
  const desconocidos = state.devices.filter(SEGMENTS.unknown).length;
  if (desconocidos) {
    items.push({ sev: "info", ico: "unknown", title: `${plural(desconocidos, "equipo", "equipos")} sin identificar`,
      text: "No anuncian nombre ni servicios y su fabricante no basta para saber qué son.",
      actions: [{ label: "Identificar ahora", run: "identify" }, { label: "Ver", go: "seg:unknown" }] });
  }
  // 7) Nuevos en 24 h.
  if (nuevos.length) {
    const priv = nuevos.filter((d) => d.is_random_mac).length;
    const ejemplos = nuevos.slice(0, 3).map((d) => `${d.display_name} (${d.ip || "sin IP"})`).join(", ");
    items.push({ sev: "info", ico: "plus-circle", title: `${plural(nuevos.length, "equipo nuevo", "equipos nuevos")} en 24 h`,
      text: ejemplos + (nuevos.length > 3 ? "…" : "") +
        (priv ? `. ${priv === nuevos.length ? (priv === 1 ? "Oculta" : "Todos ocultan") : priv === 1 ? "1 oculta" : `${priv} ocultan`} su marca: puede ser un teléfono de casa que cambió de dirección o alguien que no conoces.` : "."),
      actions: [{ label: "Revisar", go: "seg:new" }] });
  }

  $("#att-count").textContent = items.length || "";
  const falta = items.length ? "" : sinDatosAun();
  if (falta) {
    paint($("#attention"), `<li class="all-clear"><span class="att-ico info">${icon("scan")}</span>
      <span>${esc(falta)}</span></li>`);
    return;
  }
  if (!items.length) {
    paint($("#attention"), `<li class="all-clear"><span class="att-ico">${icon("check")}</span>
      <span>Nada pendiente: ninguna alerta crítica, ${state.devices.some((d) => d.is_watched) ? "los vigilados en línea" : "ningún equipo vigilado"} y todos los equipos revisados.</span></li>`);
    return;
  }
  paint($("#attention"), items.map((it) => `
    <li class="att">
      <span class="att-ico ${it.sev}">${icon(it.ico)}</span>
      <div class="att-body">
        <span class="att-title">${esc(it.title)}${it.badge ? `<span class="att-sev crit">${esc(it.badge)}</span>` : ""}</span>
        ${it.text ? `<span class="att-text">${esc(it.text)}</span>` : ""}
        ${it.meta ? `<span class="att-meta">${esc(it.meta)}</span>` : ""}
      </div>
      <div class="att-act">${(it.actions || []).map((a) => `<button type="button" class="btn btn-sm"
        ${a.go ? `data-go="${esc(a.go)}"` : ""} ${a.run ? `data-run="${esc(a.run)}"` : ""}>${esc(a.label)}</button>`).join("")}</div>
    </li>`).join(""));
}

/* Otro registro que parece el mismo equipo y sí está en línea (p. ej. el mismo
   iPhone con otra MAC privada en la red Wi-Fi nueva). */
function relatedOnline(d) {
  const c = state.related.get(d.id);
  if (c) {
    const otro = (c.device_ids || []).map((id) => state.byId.get(id)).find((x) => x && x.id !== d.id && x.online);
    if (otro) return otro;
  }
  // Con el servidor de vínculos activo manda su criterio (sabe que 18 móviles
  // rotulados "Telefono X" NO son el mismo equipo). Sin él, un nombre solo vale
  // como pista si lo comparten exactamente dos registros.
  if (relatedSupported) return null;
  const name = (d.custom_name || d.detected_name || d.hostname || "").trim().toLowerCase();
  if (!name || name.length < 4) return null;
  const mismos = state.devices.filter((x) => x.id !== d.id &&
    [x.custom_name, x.detected_name, x.hostname].some((n) => n && n.trim().toLowerCase() === name));
  return mismos.length === 1 && mismos[0].online ? mismos[0] : null;
}

function devIcon(d) { return `<span class="dev-ico${d._kind === "unknown" ? " unk" : ""}">${icon(visualOf(d).icon)}</span>`; }
/* La latencia es un dato de AHORA. La de un equipo sin conexión es la última
   que tuvo (de hace días o semanas): junto a "Sin conexión" se leía como si
   siguiera respondiendo. Sin conexión no hay latencia actual que enseñar. */
function currentLatency(d) {
  return d.online && d.latency_ms != null && isFinite(Number(d.latency_ms)) ? Number(d.latency_ms) : null;
}
function latencyText(d) {
  const ms = currentLatency(d);
  if (ms != null) return { text: fmtMs(ms), dim: false };
  if (d.online && d.reachable === false) return { text: "no responde a ping", dim: true };
  return { text: "—", dim: true };
}

function renderOnlineNow(online) {
  const list = [...online].sort((a, b) => ipSortKey(a.ip) - ipSortKey(b.ip));
  $("#online-count").textContent = list.length || "";
  if (!list.length) {
    const motivo = nadieSeSabe();
    paint($("#online-now"), `<li class="more-row muted">${motivo ? `No se sabe quién está conectado: ${esc(motivo)}.` : "Ningún equipo en línea en este momento."}</li>`);
    return;
  }
  const max = 10;
  paint($("#online-now"), list.slice(0, max).map((d) => {
    const lat = latencyText(d);
    return `<li><button type="button" class="mini" data-dev="${d.id}">
      ${devIcon(d)}
      <span class="mini-id"><span class="mini-name"><span>${esc(d.display_name)}</span>${isSelf(d) ? '<span class="tag accent">Este equipo</span>' : ""}</span>
        <span class="mini-sub mono">${esc(d.ip || "sin IP")}</span></span>
      <span class="mini-val${lat.dim ? " dim" : ""}">${esc(lat.text)}</span></button></li>`;
  }).join("") + (list.length > max
    ? `<li class="more-row"><a href="#dispositivos" data-seg="online">y ${list.length - max} más</a></li>` : ""));
}

function renderActivity() {
  let items = [];
  const ov = state.overview;
  if (ov && Array.isArray(ov.activity) && ov.activity.length) {
    $("#act-note").textContent = "Conexiones, desconexiones y cambios de IP";
    items = ov.activity.slice(0, 9).map((e) => {
      const type = e.event_type || e.type;
      const verb = type === "disconnected" ? (e.inferred ? "ya no estaba" : "se desconectó") : type === "ip_changed" ? "cambió de IP" : "se conectó";
      const dev = state.byId.get(e.device_id);
      return {
        at: e.timestamp || e.at, id: e.device_id, name: e.name || e.display_name || (dev && dev.display_name) || `#${e.device_id}`,
        ip: e.ip || (dev && dev.ip) || "", verb, off: type === "disconnected", info: type === "ip_changed",
        note: type === "ip_changed" && e.detail
          ? ((/^\s*(\S+)\s*->\s*\S+/.exec(e.detail) || [])[1] ? `Antes: ${/^\s*(\S+)\s*->/.exec(e.detail)[1]}` : e.detail)
          : e.inferred ? "Se fue con la aplicación cerrada: esa es la última vez que se vio" : "",
      };
    });
  } else {
    // Sin el endpoint de actividad, se deriva de lo que dicen los propios equipos:
    // inicio de la sesión actual y última desconexión de las últimas 24 h.
    $("#act-note").textContent = "Conexiones y desconexiones · 24 h";
    const desde = Date.now() - 86400e3;
    state.devices.forEach((d) => {
      if (d.online && d.connected_since && toDate(d.connected_since) > desde) {
        items.push({ at: d.connected_since, id: d.id, name: d.display_name, ip: d.ip, verb: "se conectó" });
      }
      if (!d.online && d.last_disconnected && toDate(d.last_disconnected) > desde) {
        items.push({ at: d.last_disconnected, id: d.id, name: d.display_name, ip: d.ip, verb: "se desconectó", off: true });
      }
    });
    items.sort((a, b) => (toDate(b.at) || 0) - (toDate(a.at) || 0));
    items = items.slice(0, 9);
  }
  if (!items.length) {
    paint($("#activity"), `<li class="more-row muted">Sin conexiones ni desconexiones registradas en las últimas 24 h.</li>`);
    return;
  }
  paint($("#activity"), items.map((e) => `
    <li class="act">
      <span class="act-time">${esc(cuando(e.at))}</span>
      <span class="act-dot${e.off ? " off" : e.info ? " info" : ""}" aria-hidden="true"></span>
      <div class="act-body">
        <button type="button" class="act-link" data-dev="${esc(e.id)}"><b>${esc(e.name)}</b>
          <span class="act-verb">${esc(e.verb)}</span> <span class="mono">${esc(e.ip || "")}</span></button>
        ${e.note ? `<span class="act-note">${esc(e.note)}</span>` : ""}
      </div>
    </li>`).join(""));
}

function networkGroups() {
  const nets = new Map();
  state.devices.forEach((d) => {
    const key = d.network_key || "sin-red";
    const n = nets.get(key) || { key, label: d.network_label || "Red desconocida", total: 0, online: 0, active: false, kind: d.network_kind };
    n.total += 1;
    if (d.online) n.online += 1;
    if (d.network_active) n.active = true;
    nets.set(key, n);
  });
  return [...nets.values()].sort((a, b) => Number(b.active) - Number(a.active) || b.online - a.online || b.total - a.total);
}

function renderNetworks() {
  const nets = networkGroups();
  if (!nets.length) { paint($("#networks"), `<li class="more-row muted">Todavía no hay equipos registrados.</li>`); return; }
  paint($("#networks"), nets.map((n) => {
    const pct = n.total ? Math.round((n.online / n.total) * 100) : 0;
    const ico = n.kind === "wifi" ? "wifi" : n.kind === "routed" ? "route" : n.active ? "wifi" : "";
    return `<li class="net">
      <div class="net-top">${ico && n.active ? icon(ico, "ico-sm") : ""}<b>${esc(n.label)}</b>
        ${n.active ? '<span class="tag ok">Actual</span>' : ""}
        <span class="net-n">${n.online ? `${n.online} de ${n.total} en línea` : plural(n.total, "equipo", "equipos")}</span></div>
      <div class="meter" aria-hidden="true"><i style="width:${pct}%"></i></div>
    </li>`;
  }).join(""));
}

/* =================================== DISPOSITIVOS =================================== */
const REVISAR_DIAS = 30;
/* «Por revisar»: equipos vistos en los últimos 30 días a los que el dueño aún no
   ha dicho si son suyos, de casa o una visita. Los de hace meses no piden nada,
   y esta PC tampoco. */
function porRevisar(d) {
  if (d.trust || isSelf(d)) return false;
  const visto = toDate(d.last_seen);
  return !!d.online || (!!visto && Date.now() - visto.getTime() <= REVISAR_DIAS * 86400e3);
}
const SEGMENTS = {
  all: () => true,
  online: (d) => !!d.online,
  new: (d) => !!d.is_new_device,
  revisar: porRevisar,
  watched: (d) => !!d.is_watched,
  // El servidor dice por qué no se sabe qué es (unknown_reason); con uno anterior
  // que no lo manda, se usa la categoría del panel.
  unknown: (d) => ("unknown_reason" in d ? !!d.unknown_reason : d._kind === "unknown"),
  blocked: (d) => !!d.is_blocked,
};
function segmentCounts() {
  const out = {};
  Object.entries(SEGMENTS).forEach(([k, fn]) => { out[k] = state.devices.filter(fn).length; });
  return out;
}
function setSegment(seg, render = true) {
  state.segment = SEGMENTS[seg] ? seg : "all";
  $$("#segments [data-seg]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.seg === state.segment)));
  state.shownLimit = PAGE_SIZE;
  if (render) { renderDevices(); syncUrl(); }
}

function searchTokens() {
  return $("#search").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
}
function deviceMatches(d, tokens) {
  if (!SEGMENTS[state.segment](d)) return false;
  const tf = $("#type-filter").value;
  if (tf && typeBucket(d) !== tf) return false;
  const nf = $("#network-filter").value;
  if (nf && d.network_key !== nf) return false;
  const gf = $("#group-filter").value;
  if (gf && (gf === "__none" ? !!d.device_group : (d.device_group || "") !== gf)) return false;
  const of = $("#owner-filter").value;
  if (of && (of === "__none" ? !!d.owner : (d.owner || "") !== of)) return false;
  const pf = $("#presence-filter").value;
  if (pf === "recent" && !(d.online && d.recently_connected)) return false;
  if (pf === "long" && !(d.online && d.long_connection)) return false;
  if (pf === "offline_recent") {
    const down = toDate(d.last_disconnected);
    if (d.online || !down || Date.now() - down.getTime() > 86400e3) return false;
  }
  // Cada palabra debe aparecer en algún campo: "dahua 192.168.0" acota de verdad.
  return tokens.every((t) => d._hay.includes(t));
}

const SORTERS = {
  ip: (a, b) => ipSortKey(a.ip) - ipSortKey(b.ip),
  name: (a, b) => String(a.display_name).localeCompare(String(b.display_name), "es", { numeric: true }),
  mac: (a, b) => String(a.mac || "").localeCompare(String(b.mac || "")),
  network: (a, b) => String(a.network_label || "").localeCompare(String(b.network_label || ""), "es"),
  group: (a, b) => String(a.device_group || "~").localeCompare(String(b.device_group || "~"), "es"),
  estado: (a, b) => (Number(!!b.is_blocked) - Number(!!a.is_blocked)) || (Number(!!b.online) - Number(!!a.online)),
  seen: (a, b) => a._seen - b._seen,
  recent: (a, b) => Number(toDate(a.connected_since) || 0) - Number(toDate(b.connected_since) || 0),
  duration: (a, b) => Number(a.current_session_seconds || 0) - Number(b.current_session_seconds || 0),
  confidence: (a, b) => Number(a.identity_confidence || 0) - Number(b.identity_confidence || 0),
  latency: (a, b) => (currentLatency(a) ?? 0) - (currentLatency(b) ?? 0),
};
const SORT_DEFAULT_DIR = { seen: "desc", recent: "desc", duration: "desc", confidence: "desc", estado: "asc" };
/* Columnas donde "sin dato" no es un valor más: esos equipos van al final en
   AMBOS sentidos. Sin esto, al invertir el orden por latencia los equipos sin
   conexión (sin medición actual) quedaban por delante de los que responden. */
const SORT_SIN_DATO = { latency: (d) => currentLatency(d) == null };

function sortDevices(list, column, direction) {
  const cmp = SORTERS[column] || SORTERS.seen;
  const dir = direction === "desc" ? -1 : 1;
  const sinDato = SORT_SIN_DATO[column];
  return list.sort((a, b) => {
    if (sinDato) {
      const fa = sinDato(a), fb = sinDato(b);
      if (fa !== fb) return fa ? 1 : -1;
    }
    return (cmp(a, b) * dir) || SORTERS.ip(a, b);
  });
}

/* Lista filtrada y ordenada: fuente única de la tabla, las tarjetas, la selección
   en lote y la navegación J/K, para que "todos" nunca abarque algo invisible. */
function visibleDevices() {
  const tokens = searchTokens();
  return sortDevices(state.devices.filter((d) => deviceMatches(d, tokens)), state.sortColumn, state.sortDir);
}

/* «No se sabe» no es «no está»: con la app sin escanear o esta PC en otra red, un
   equipo encendido salía igual que uno apagado. El motivo lo da el servidor. */
function sinSaber(d) { return !d.online && !!d.presence_unknown; }
/* Si de NINGÚN equipo se sabe si está, el motivo; "" si de alguno sí. */
function nadieSeSabe() {
  return state.devices.length && state.devices.every(sinSaber) ? state.devices[0].presence_unknown : "";
}
function ausente(d) { return !d.online && !d.presence_unknown; }
function statusCell(d) {
  if (d.is_blocked) return `<span class="st blk"><i></i>Bloqueado</span>`;
  if (sinSaber(d)) return `<span class="st unk" title="No se sabe si está encendido: ${esc(d.presence_unknown)}"><i></i>No se sabe</span>`;
  return d.online ? `<span class="st on"><i></i>En línea</span>` : `<span class="st off"><i></i>Sin conexión</span>`;
}
function connCell(d) {
  if (d.online) return d.connected_since ? `<span title="En línea desde ${esc(absTime(d.connected_since))}">${esc(elapsedFrom(d.connected_since))}</span>` : "—";
  return `<span class="cell-dim" title="${esc(absTime(d.last_seen))}">${esc(relTime(d.last_seen))}</span>`;
}
function nameTags(d) {
  const tags = [nameSourceMark(d)];
  if (isSelf(d)) tags.push('<span class="tag accent">Este equipo</span>');
  tags.push(trustTag(d));
  if (d.is_new_device) tags.push('<span class="tag warn">Nuevo</span>');
  if (d.is_watched) tags.push(`<span class="ico-inline" title="Vigilado">${icon("eye")}<span class="sr-only">Vigilado</span></span>`);
  const c = state.related.get(d.id);
  if (c && (c.device_ids || []).length > 1) {
    tags.push(`<span class="ico-inline" title="Parece el mismo equipo que otros ${c.device_ids.length - 1} registro(s): ${esc(c.reason || "")}">${icon("link")}<span class="tnum small">${c.device_ids.length}</span></span>`);
  }
  return tags.join("");
}

function renderDevices() {
  if (state.view !== "dispositivos") return;
  const shown = visibleDevices();
  const total = state.devices.length;
  const empty = $("#empty-state");
  if (!total) {
    paint(empty, `<b>Todavía no hay equipos en el inventario.</b>
      <p>Pulsa “Escanear ahora”. Si no aparece nada, revisa que Npcap esté instalado, que la aplicación tenga
      permisos de administrador y que esta PC esté conectada a la red local.</p>`);
  } else if (!shown.length) {
    paint(empty, `<b>Ningún equipo cumple estos filtros.</b><p>Prueba otro texto o
      <button type="button" class="inline-link" data-act="clear-filters">quita los filtros</button>.</p>`);
  }
  empty.hidden = !!shown.length;

  const esTabla = state.layout === "table";
  $("#device-table-wrap").hidden = !esTabla || !shown.length;
  $("#device-list").hidden = esTabla || !shown.length;
  $("#sort-wrap").hidden = esTabla;

  const page = shown.slice(0, state.shownLimit);
  if (esTabla) renderTable(page, shown); else renderCards(page);

  const online = shown.filter((d) => d.online).length;
  $("#result-count").innerHTML = total
    ? `<b>${shown.length}</b>${shown.length === total ? "" : ` de ${total}`} · ${online} en línea` +
      (shown.length > page.length ? ` · mostrando ${page.length} <button type="button" class="inline-link" data-act="more">mostrar ${Math.min(PAGE_SIZE, shown.length - page.length)} más</button>` : "")
    : "";
  renderActiveFilters();
  updateBulkBar();
}

function renderTable(page, shown) {
  const html = page.map((d) => {
    const marcado = state.selection.has(d.id);
    const lat = latencyText(d);
    const cls = [marcado ? "is-checked" : "", state.drawerId === d.id ? "is-open" : ""].filter(Boolean).join(" ");
    return `<tr data-id="${d.id}" tabindex="0" class="${cls}" aria-label="${esc(d.display_name)}">
      <td class="c-sel"><input type="checkbox" class="row-sel" data-id="${d.id}" ${marcado ? "checked" : ""}
        aria-label="Seleccionar ${esc(d.display_name)}" /></td>
      <td class="c-name"><div class="cell-dev">${devIcon(d)}<div class="cell-id">
        <div class="cell-name"><b>${esc(d.display_name)}</b>${nameTags(d)}</div>
        <span class="cell-sub"><span class="m-ip mono">${esc(d.ip || "sin IP")} · </span>${subLineHtml(d)}</span></div></div></td>
      <td class="c-state">${statusCell(d)}</td>
      <td class="c-ip"><button type="button" class="copy-btn" data-copy="${esc(d.ip || "")}" title="Copiar IP">${esc(d.ip || "—")}</button></td>
      <td class="c-mac"><button type="button" class="copy-btn" data-copy="${esc(d.mac)}" title="Copiar MAC">${esc(d.mac)}</button></td>
      <td class="c-net"><span class="cell-trunc" title="${esc(d.network_cidr || "")}">${esc(d.network_label || "—")}</span></td>
      <td class="c-group">${d.device_group ? `<span class="cell-trunc">${esc(d.device_group)}</span>` : '<span class="cell-dim">—</span>'}</td>
      <td class="c-num${lat.dim ? " cell-dim" : ""}">${esc(lat.text === "no responde a ping" ? "sin ping" : lat.text)}</td>
      <td class="c-time">${connCell(d)}</td>
      <td class="c-act">${icon("chev-right", "ico-sm row-open")}</td>
    </tr>`;
  }).join("");
  paint($("#device-tbody"), html);

  $$("#device-table thead th[data-sort]").forEach((th) => {
    const activa = th.dataset.sort === state.sortColumn;
    th.setAttribute("aria-sort", activa ? (state.sortDir === "desc" ? "descending" : "ascending") : "none");
  });
  const todos = shown.length > 0 && shown.every((d) => state.selection.has(d.id));
  const alguno = shown.some((d) => state.selection.has(d.id));
  const cab = $("#select-all");
  cab.checked = todos;
  cab.indeterminate = !todos && alguno;
}

function renderCards(page) {
  paint($("#device-list"), page.map((d) => {
    const lat = latencyText(d);
    return `<button type="button" class="card${state.drawerId === d.id ? " is-open" : ""}" data-dev="${d.id}">
      <div class="card-top">${devIcon(d)}
        <div class="cell-id" style="flex:1">
          <div class="cell-name"><b>${esc(d.display_name)}</b>${nameTags(d)}</div>
          <span class="cell-sub">${esc(subLine(d))}</span>
        </div>${statusCell(d)}</div>
      <div class="card-facts">
        <div><span>IP</span><b class="mono">${esc(d.ip || "—")}</b></div>
        <div><span>${d.online ? "Conectado" : "Visto"}</span><b>${esc(d.online ? elapsedFrom(d.connected_since) : relTime(d.last_seen))}</b></div>
        <div><span>Latencia</span><b>${esc(lat.text === "no responde a ping" ? "sin ping" : lat.text)}</b></div>
      </div>
      <div class="card-tags">
        <span class="tag">${esc(d.network_label || "Red anterior")}</span>
        ${d.device_group ? `<span class="tag">${icon("tag")}${esc(d.device_group)}</span>` : ""}
      </div>
    </button>`;
  }).join(""));
}

/* Filtros activos como fichas: se ve qué recorta la lista sin abrir nada. */
const FILTROS = [
  { id: "network-filter", label: (el) => el.options[el.selectedIndex].text.split(" · ")[0] },
  { id: "type-filter", label: (el) => `Tipo: ${el.options[el.selectedIndex].text}` },
  { id: "group-filter", label: (el) => `Grupo: ${el.options[el.selectedIndex].text}` },
  { id: "owner-filter", label: (el) => `De quién: ${el.options[el.selectedIndex].text}` },
  { id: "presence-filter", label: (el) => el.options[el.selectedIndex].text },
];
function activeFilterCount() {
  return FILTROS.filter((f) => $(`#${f.id}`).value).length + (searchTokens().length ? 1 : 0) + (state.segment !== "all" ? 1 : 0);
}
function renderActiveFilters() {
  const puestos = FILTROS.filter((f) => $(`#${f.id}`).value).length;
  const cnt = $("#filters-count");
  cnt.hidden = !puestos;
  cnt.textContent = puestos;
  const chips = [];
  FILTROS.forEach((f) => {
    const el = $(`#${f.id}`);
    el.classList.toggle("is-set", !!el.value);
    if (el.value) chips.push(`<button type="button" class="fchip" data-clear="${f.id}" title="Quitar este filtro">${esc(f.label(el))}${icon("x")}</button>`);
  });
  const q = $("#search").value.trim();
  if (q) chips.push(`<button type="button" class="fchip" data-clear="search" title="Quitar la búsqueda">“${esc(q)}”${icon("x")}</button>`);
  const box = $("#active-filters");
  if (chips.length > 1 || (chips.length && state.segment !== "all")) {
    chips.push(`<button type="button" class="fchip clear" data-clear="__all">Quitar todos</button>`);
  }
  box.hidden = !chips.length;
  paint(box, chips.join(""));
}
function clearFilters() {
  FILTROS.forEach((f) => { $(`#${f.id}`).value = ""; });
  $("#search").value = "";
  setSegment("all", false);
  renderDevices();
  syncUrl();
}

function populateFilters() {
  // Redes
  const nets = networkGroups().filter((n) => n.key !== "sin-red");
  const ns = $("#network-filter");
  const curNet = state.networkFromUrl || ns.value;
  paint(ns, `<option value="">Red: todas</option>` + nets.map((n) =>
    `<option value="${esc(n.key)}">${esc(n.label)} · ${n.online} en línea de ${n.total}</option>`).join(""));
  ns.value = nets.some((n) => n.key === curNet) ? curNet : "";
  state.networkFromUrl = null;
  // Grupos
  const counts = new Map();
  state.devices.forEach((d) => { if (d.device_group) counts.set(d.device_group, (counts.get(d.device_group) || 0) + 1); });
  const groups = [...counts.keys()].sort((a, b) => a.localeCompare(b, "es"));
  const gs = $("#group-filter");
  const curG = gs.value;
  paint(gs, `<option value="">Grupo: todos</option>` + groups.map((g) =>
    `<option value="${esc(g)}">${esc(g)} (${counts.get(g)})</option>`).join("") +
    (groups.length ? `<option value="__none">Sin grupo</option>` : ""));
  gs.value = curG === "__none" || groups.includes(curG) ? curG : "";
  paint($("#group-suggestions"), groups.map((g) => `<option value="${esc(g)}">`).join(""));
  // Dueños
  const duenos = new Map();
  state.devices.forEach((d) => { if (d.owner) duenos.set(d.owner, (duenos.get(d.owner) || 0) + 1); });
  const owners = [...duenos.keys()].sort((a, b) => a.localeCompare(b, "es"));
  const os = $("#owner-filter");
  const curO = state.ownerFromUrl || os.value;
  paint(os, `<option value="">De quién: todos</option>` + owners.map((o) =>
    `<option value="${esc(o)}">${esc(o)} (${duenos.get(o)})</option>`).join("") +
    `<option value="__none">Sin dueño</option>`);
  os.value = curO === "__none" || owners.includes(curO) ? curO : "";
  state.ownerFromUrl = null;
  paint($("#owner-suggestions"), owners.map((o) => `<option value="${esc(o)}">`).join(""));
}

/* ------------------------------ selección y lote ------------------------------ */
let lastSelectedId = null;
function onRowCheck(ev, id) {
  const shown = visibleDevices();
  if (ev.shiftKey && lastSelectedId != null) {
    // Mayús+clic marca el rango, como en cualquier gestor de archivos.
    const ids = shown.map((d) => d.id);
    const desde = ids.indexOf(lastSelectedId);
    const hasta = ids.indexOf(id);
    if (desde >= 0 && hasta >= 0) {
      const [a, b] = desde < hasta ? [desde, hasta] : [hasta, desde];
      const marcar = state.selection.has(lastSelectedId);
      for (let i = a; i <= b; i++) {
        if (marcar) state.selection.add(ids[i]); else state.selection.delete(ids[i]);
      }
      renderDevices();
      return;
    }
  }
  if (state.selection.has(id)) state.selection.delete(id); else state.selection.add(id);
  lastSelectedId = id;
  renderDevices();
}
function updateBulkBar() {
  const n = state.selection.size;
  $("#bulk-bar").hidden = n === 0;
  $("#bulk-count").textContent = plural(n, "seleccionado", "seleccionados");
  syncFloatbars();
}
function syncFloatbars() {
  document.body.classList.toggle("has-floatbar", !$("#bulk-bar").hidden || !$("#undo-bar").hidden);
}
function clearSelection() {
  state.selection.clear();
  lastSelectedId = null;
  renderDevices();
}

const BULK_LABEL = { block: "bloquear el internet de", unblock: "desbloquear", watch: "vigilar", unwatch: "dejar de vigilar", group: "reagrupar" };
const BULK_DONE = { block: "bloqueados", unblock: "desbloqueados", watch: "vigilados", unwatch: "sin vigilar", group: "reagrupados" };
const BULK_INVERSA = { block: "unblock", unblock: "block", watch: "unwatch", unwatch: "watch" };

/* Una acción en lote puede tocar decenas de equipos: durante 20 s se puede
   deshacer con un clic. Solo se revierte lo que DE VERDAD cambió. */
let deshacer = null;
let deshacerTimer = null;
function ofrecerDeshacer(descripcion, revertir) {
  clearTimeout(deshacerTimer);
  deshacer = revertir;
  $("#undo-text").textContent = descripcion;
  $("#undo-bar").hidden = false;
  syncFloatbars();
  deshacerTimer = setTimeout(cerrarDeshacer, 20000);
}
function cerrarDeshacer() {
  clearTimeout(deshacerTimer);
  deshacer = null;
  $("#undo-bar").hidden = true;
  syncFloatbars();
}
async function ejecutarDeshacer() {
  if (!deshacer) return;
  const accion = deshacer;
  cerrarDeshacer();
  try {
    // Una acción puede decir qué pasó de verdad (p. ej. «no había nada que deshacer»).
    const r = await accion();
    toast((r && r.mensaje) || "Acción deshecha", "good");
    await Promise.all([loadDevices(), loadRules(), loadAlerts()]);
  } catch (e) {
    toast("No se pudo deshacer: " + e.message, "bad");
  }
}

async function runBulk(action) {
  const ids = [...state.selection];
  if (!ids.length) return;
  const gruposPrevios = new Map(ids.map((id) => [id, (state.byId.get(id) || {}).device_group || ""]));
  const estadoPrevio = new Map(ids.map((id) => {
    const d = state.byId.get(id) || {};
    return [id, { is_watched: !!d.is_watched, is_blocked: !!d.is_blocked }];
  }));
  let grupo;
  if (action === "group") {
    grupo = await dialogo({
      titulo: `Asignar grupo a ${plural(ids.length, "equipo", "equipos")}`,
      texto: "Escribe un grupo existente o uno nuevo. Déjalo vacío para quitar el grupo.",
      confirmar: "Asignar", entrada: { etiqueta: "Grupo", valor: "" },
    });
    if (grupo === null) return;
    grupo = String(grupo).trim();
  } else if (action === "block") {
    const nombres = ids.slice(0, 6).map((id) => (state.byId.get(id) || {}).display_name).filter(Boolean).join(", ");
    const ok = await dialogo({
      titulo: `¿Bloquear internet a ${plural(ids.length, "equipo", "equipos")}?`,
      texto: `${nombres}${ids.length > 6 ? ` y ${ids.length - 6} más` : ""}\n\nSe quedarán sin acceso hasta que los desbloquees o cierres la aplicación.${avisoNoCorta()}`,
      confirmar: "Bloquear", peligro: true,
    });
    if (!ok) return;
  }
  try {
    const r = await api("/api/devices/bulk", {
      method: "POST",
      body: JSON.stringify({ action, device_ids: ids, device_group: grupo ?? null }),
    });
    const fallos = r.failed || [];
    // Si el mensaje del servidor ya habla de las reglas guardadas sin aplicar, no
    // se le añade " · N sin aplicar": repetiría lo mismo en un aviso corto.
    const yaLoDice = /sin aplicar|guardadas/i.test(String(r.message));
    toast(r.message + (fallos.length && !yaLoDice ? ` · ${fallos.length} sin aplicar` : ""), fallos.length ? "warn" : "good");
    bulkFailureLines(fallos).forEach((linea) => toast(linea, "bad"));
    const aplicados = r.succeeded || [];
    const cambiaron = aplicados.filter((id) => {
      const previo = estadoPrevio.get(id);
      if (!previo) return false;
      if (action === "watch") return !previo.is_watched;
      if (action === "unwatch") return previo.is_watched;
      if (action === "block") return !previo.is_blocked;
      if (action === "unblock") return previo.is_blocked;
      return true;
    });
    if (aplicados.length && action === "group") {
      const porGrupo = new Map();
      aplicados.forEach((id) => {
        const previo = gruposPrevios.get(id) ?? "";
        if (previo === (grupo || "")) return;
        if (!porGrupo.has(previo)) porGrupo.set(previo, []);
        porGrupo.get(previo).push(id);
      });
      const movidos = [...porGrupo.values()].reduce((n, l) => n + l.length, 0);
      if (movidos) {
        ofrecerDeshacer(`${plural(movidos, "equipo movido", "equipos movidos")} a “${grupo || "sin grupo"}”`, async () => {
          for (const [previo, lista] of porGrupo) {
            await api("/api/devices/bulk", { method: "POST", body: JSON.stringify({ action: "group", device_ids: lista, device_group: previo }) });
          }
        });
      }
    } else if (cambiaron.length && BULK_INVERSA[action]) {
      const inversa = BULK_INVERSA[action];
      ofrecerDeshacer(`${plural(cambiaron.length, "equipo", "equipos")} ${BULK_DONE[action]}`,
        () => api("/api/devices/bulk", { method: "POST", body: JSON.stringify({ action: inversa, device_ids: cambiaron }) }));
    }
    state.selection = new Set(fallos.map((f) => f.device_id));
    // El estado también: trae el motivo por equipo que enseñan las reglas pendientes.
    await Promise.all([loadDevices(), loadRules(), loadAlerts(), loadStatus()]);
  } catch (e) {
    toast(`No se pudo ${BULK_LABEL[action] || action} la selección: ${e.message}`, "bad");
  }
}
/* Fallos de una acción en lote, un aviso por MOTIVO distinto con los equipos a
   los que afecta. Cada fallo trae el motivo de ESE equipo (contrato 4): enseñar
   solo "el del primero" escondía, por ejemplo, que uno era el router y otro
   estaba sin conexión. Como mucho tres líneas. */
function bulkFailureLines(fallos) {
  const porMotivo = new Map();
  (fallos || []).forEach((f) => {
    if (!f) return;
    const motivo = String(f.reason || "Sin motivo informado.");
    if (!porMotivo.has(motivo)) porMotivo.set(motivo, []);
    porMotivo.get(motivo).push(f.device_id);
  });
  const lineas = [...porMotivo.entries()].map(([motivo, ids]) => {
    const nombres = ids.slice(0, 3).map((id) => (state.byId.get(id) || {}).display_name || `Equipo #${id}`).join(", ");
    return `${nombres}${ids.length > 3 ? ` y ${ids.length - 3} más` : ""}: ${motivo}`;
  });
  if (lineas.length <= 3) return lineas;
  return [...lineas.slice(0, 2), `Y otros ${lineas.length - 2} motivos distintos en el resto de equipos.`];
}

/* ------------------------------ vista y densidad ------------------------------ */
function setLayout(mode) {
  state.layout = mode === "cards" ? "cards" : "table";
  try { localStorage.setItem("acl-layout", state.layout); } catch (_) {}
  $("#view-table").setAttribute("aria-pressed", String(state.layout === "table"));
  $("#view-cards").setAttribute("aria-pressed", String(state.layout === "cards"));
  $("#density-btn").hidden = state.layout !== "table";
  if (state.layout !== "table") state.selection.clear();
  renderDevices();
  syncUrl();
}
function setDensity(value) {
  state.density = value === "compact" ? "compact" : "comfortable";
  try { localStorage.setItem("acl-density", state.density); } catch (_) {}
  $("#device-table").classList.toggle("compact", state.density === "compact");
  $("#density-btn").setAttribute("aria-pressed", String(state.density === "compact"));
}
function setSort(col, dir) {
  if (!SORTERS[col]) return;
  if (dir) state.sortDir = dir;
  else if (state.sortColumn === col) state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
  else state.sortDir = SORT_DEFAULT_DIR[col] || "asc";
  state.sortColumn = col;
  const sel = $("#sort-devices");
  if ([...sel.options].some((o) => o.value === col)) sel.value = col;
  renderDevices();
  syncUrl();
}

/* Estado de la vista en la URL: recargar o compartir el enlace conserva lo que se ve. */
function syncUrl() {
  const p = new URLSearchParams();
  const q = $("#search").value.trim();
  if (q) p.set("q", q);
  if (state.segment !== "all") p.set("seg", state.segment);
  if (state.layout === "cards") p.set("vista", "tarjetas");
  if ($("#group-filter").value) p.set("grupo", $("#group-filter").value);
  if ($("#owner-filter").value) p.set("dueno", $("#owner-filter").value);
  if ($("#network-filter").value) p.set("red", $("#network-filter").value);
  if ($("#type-filter").value) p.set("tipo", $("#type-filter").value);
  if ($("#presence-filter").value) p.set("presencia", $("#presence-filter").value);
  if (state.sortColumn !== "seen" || state.sortDir !== "desc") p.set("orden", `${state.sortColumn}:${state.sortDir}`);
  const qs = p.toString();
  history.replaceState(null, "", `${location.pathname}${qs ? "?" + qs : ""}#${state.view}`);
}
function restoreFromUrl() {
  const p = new URLSearchParams(location.search);
  if (p.get("q")) $("#search").value = p.get("q");
  state.networkFromUrl = p.get("red");
  state.ownerFromUrl = p.get("dueno");
  if (p.get("tipo")) $("#type-filter").value = p.get("tipo");
  if (p.get("presencia")) $("#presence-filter").value = p.get("presencia");
  if (p.get("grupo")) {
    const g = p.get("grupo");
    const sel = $("#group-filter");
    if (![...sel.options].some((o) => o.value === g)) sel.insertAdjacentHTML("beforeend", `<option value="${esc(g)}">${esc(g)}</option>`);
    sel.value = g;
  }
  if (p.get("seg")) setSegment(p.get("seg"), false);
  const orden = p.get("orden");
  if (orden && orden.includes(":")) {
    const [col, dir] = orden.split(":");
    if (SORTERS[col]) { state.sortColumn = col; state.sortDir = dir === "asc" ? "asc" : "desc"; }
  }
  let layout = p.get("vista") === "tarjetas" ? "cards" : null;
  if (!layout) { try { layout = localStorage.getItem("acl-layout"); } catch (_) {} }
  state.layout = layout === "cards" ? "cards" : "table";
  $("#view-table").setAttribute("aria-pressed", String(state.layout === "table"));
  $("#view-cards").setAttribute("aria-pressed", String(state.layout === "cards"));
  $("#density-btn").hidden = state.layout !== "table";
  try { setDensity(localStorage.getItem("acl-density") || "comfortable"); } catch (_) { setDensity("comfortable"); }
}

/* =============================== PANEL DE DETALLE =============================== */
function openDrawer(id, tab) {
  const d = state.byId.get(id);
  if (!d) return;
  const changed = state.drawerId !== id;
  state.drawerBack = state.drawerBack || document.activeElement;
  state.drawerId = id;
  const pos = visibleDevices().findIndex((x) => x.id === id);
  drawerPos = pos >= 0 ? pos : null;
  if (tab) state.drawerTab = tab;
  else if (changed && state.drawerTab === "reglas") state.drawerTab = "resumen";
  const drawer = $("#drawer");
  drawer.hidden = false;
  $("#app").classList.add("has-drawer");
  markOpenRow();
  renderDrawerHead();
  selectDrawerTab(state.drawerTab, false);
  if (changed) {
    state.drawerDetail = null;
    state.adopt = null;
    state.trustEditing = null;
    state.drawerPorts = null;
    renderDrawerPanels();
    void fetchDrawerDetail(id);
    void cargarPuertos(id);
  }
  $("#dw-title").setAttribute("tabindex", "-1");
  $("#dw-title").focus({ preventScroll: true });
}
function closeDrawer() {
  if (state.drawerId == null) return;
  const id = state.drawerId;
  state.drawerId = null;
  state.drawerDetail = null;
  $("#drawer").hidden = true;
  $("#app").classList.remove("has-drawer");
  closeMenu();
  if (state.detailChart) { state.detailChart.destroy(); state.detailChart = null; }
  markOpenRow();
  // El foco vuelve a la fila del equipo (o a donde estaba), no se pierde en el <body>.
  const row = $(`#device-tbody tr[data-id="${id}"]`) || $(`.card[data-dev="${id}"]`);
  const back = row || state.drawerBack;
  state.drawerBack = null;
  if (back && document.contains(back)) { try { back.focus({ preventScroll: true }); } catch (_) {} }
}
function markOpenRow() {
  $$("#device-tbody tr.is-open, .card.is-open").forEach((el) => el.classList.remove("is-open"));
  if (state.drawerId != null) {
    const row = $(`#device-tbody tr[data-id="${state.drawerId}"]`);
    if (row) row.classList.add("is-open");
    const card = $(`.card[data-dev="${state.drawerId}"]`);
    if (card) card.classList.add("is-open");
  }
  state.rendered["device-tbody"] = null;   // la clase cambió fuera de paint()
  state.rendered["device-list"] = null;
}
/* Al marcar un equipo en «Por revisar» sale de la lista: sin recordar dónde estaba,
   «siguiente» volvía al principio y había que repasar los ya vistos. */
let drawerPos = null;
function stepDrawer(delta) {
  if (state.drawerId == null) return;
  const list = visibleDevices();
  if (!list.length) { toast("No queda ningún equipo en esta lista", "good"); return; }
  const idx = list.findIndex((d) => d.id === state.drawerId);
  if (idx >= 0) drawerPos = idx;
  const base = idx >= 0 ? idx + delta : drawerPos == null ? 0 : drawerPos + (delta > 0 ? delta - 1 : delta);
  const next = list[((base % list.length) + list.length) % list.length];
  if (next) {
    openDrawer(next.id);
    const row = $(`#device-tbody tr[data-id="${next.id}"]`);
    if (row) row.scrollIntoView({ block: "nearest" });
  }
}

async function fetchDrawerDetail(id) {
  try {
    const [detail, timeline, metrics, presence, mes] = await Promise.all([
      api(`/api/devices/${id}`),
      api(`/api/devices/${id}/timeline?hours=24`).catch(() => null),
      api(`/api/devices/${id}/metrics?hours=24&buckets=96`).catch(() => null),
      api(`/api/devices/${id}/presence?days=90`).catch(() => null),
      api(`/api/devices/${id}/absences?days=30`).catch(() => null),
    ]);
    if (state.drawerId !== id) return;   // el usuario ya abrió otro equipo
    state.drawerDetail = { detail, timeline, metrics, presence, absences: (mes && mes.absences) || [] };
    state.presenceDay = null;
    renderDrawerPanels();
  } catch (e) {
    if (state.drawerId === id) {
      paint($("#dwp-resumen"), `<p class="loading">No se pudo cargar el detalle: ${esc(e.message)}</p>`);
    }
  }
}

function renderDrawerHead() {
  const d = state.byId.get(state.drawerId);
  if (!d) return;
  // Con paint(): la cabecera se repasa también en cada sondeo de estado, y
  // reescribir el mismo DOM hacía perder la selección de texto del título.
  paint($("#dw-icon"), icon(visualOf(d).icon));
  const title = $("#dw-title");
  if (title.textContent !== String(d.display_name)) title.textContent = d.display_name;
  paint($("#dw-src"), nameSourceMark(d));   // de dónde sale el nombre, como en la lista
  const model = d.detected_model && !String(d.display_name).includes(d.detected_model) ? d.detected_model : "";
  $("#dw-sub").textContent = [makerOf(d), model || visualOf(d).label].filter(Boolean).join(" · ");
  const parts = [statusCell(d)];
  parts.push(`<span class="small muted">${esc(d.online
    ? (d.connected_since ? `desde hace ${elapsedFrom(d.connected_since)}` : "")
    : `visto ${relTime(d.last_seen)}`)}</span>`);
  if (isSelf(d)) parts.push('<span class="tag accent">Este equipo</span>');
  if (d.is_watched) parts.push(`<span class="tag">${icon("eye")}Vigilado</span>`);
  // Una regla guardada que no se está aplicando: que se vea sin abrir Reglas.
  if (pendingBlockFor(d)) {
    parts.push(`<span class="tag warn" title="${esc(deviceBlockReason(d.id) || "Hay una regla de bloqueo guardada que ahora no se está aplicando.")}">${icon("ban")}Bloqueo pendiente</span>`);
  }
  paint($("#dw-status"), parts.join(""));
  const block = $("#dw-block");
  block.querySelector("span").textContent = d.is_blocked ? "Desbloquear" : "Bloquear internet";
  block.classList.toggle("btn-danger-ghost", !d.is_blocked);
  block.disabled = !d.ip;
  block.title = d.ip ? "" : "Sin IP actual: no se puede bloquear";
  const watch = $("#dw-watch");
  watch.setAttribute("aria-pressed", String(!!d.is_watched));
  watch.querySelector("span").textContent = d.is_watched ? "Vigilado" : "Vigilar";
  renderDrawerTrust(d);
}

/* «¿Conoces este equipo?»: revisar un equipo es UN clic. Con la confianza ya
   puesta queda una línea con «Cambiar». «No lo conozco» ofrece vigilar o
   bloquear con las acciones de siempre. Esta PC no pregunta nada. */
const TRUST_OPCIONES = [
  ["mio", "user", "Es mío"], ["casa", "home", "Es de casa"],
  ["visita", "user-plus", "Es una visita"], ["desconocido", "alert", "No lo conozco"],
];
function trustQuestionHtml(id, conAyuda) {
  return `<section class="trust-q" aria-labelledby="trust-q-${id}">
      <div class="trust-q-head"><h3 id="trust-q-${id}">¿Conoces este equipo?</h3><span class="trust-pend">Por revisar</span></div>
      <div class="trust-grid" role="group" aria-labelledby="trust-q-${id}">
        ${TRUST_OPCIONES.map(([v, ico, txt]) => `<button type="button" class="trust-btn${v === "desconocido" ? " no" : ""}" data-trust="${v}" data-trust-id="${id}">${icon(ico, "ico-sm")}${txt}</button>`).join("")}
      </div>
      ${conAyuda ? '<p class="dw-note">«No lo conozco» te ofrece vigilarlo o bloquearlo. Puedes cambiarlo cuando quieras.</p>' : ""}
    </section>`;
}
function renderDrawerTrust(d) {
  const box = $("#dw-trust");
  if (!box) return;
  if (isSelf(d)) { paint(box, ""); box.hidden = true; return; }
  box.hidden = false;
  if (!d.trust || state.trustEditing === d.id) {
    paint(box, trustQuestionHtml(d.id, true));
    return;
  }
  const ico = { mio: "user", casa: "home", visita: "user-plus", desconocido: "alert" }[d.trust] || "info";
  const extra = d.trust === "desconocido"
    ? `<div class="btn-row">${d.is_watched ? "" : '<button type="button" class="btn btn-sm" data-trust-watch>Vigilarlo</button>'}
        ${d.is_blocked ? "" : '<button type="button" class="btn btn-sm btn-danger-ghost" data-act="block">Bloquear internet</button>'}</div>` : "";
  paint(box, `<div class="trust-line${d.trust === "desconocido" ? " no" : ""}">${icon(ico, "ico-sm")}
      <span>Lo marcaste como <b>${esc(TRUST_FRASE[d.trust] || d.trust)}</b></span>
      <button type="button" class="inline-link" data-trust-change="${d.id}">Cambiar</button></div>${extra}`);
}
async function setTrust(id, value, opciones) {
  const d = state.byId.get(id);
  if (!d) return;
  const antes = d.trust || "";
  try {
    const fila = await api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify({ trust: value }) });
    if (fila && typeof fila === "object") aplicarFila(id, fila);
    else Object.assign(d, { trust: value || null });
    state.trustEditing = null;
    if (state.view === "alertas") { if (value) state.trustAqui.add(id); else state.trustAqui.delete(id); }
    const nombre = d.display_name;
    if (opciones && opciones.abrir) { navigate("dispositivos"); openDrawer(id); }
    if (!(opciones && opciones.silencioso)) {
      ofrecerDeshacer(value ? `${nombre}: marcado como ${TRUST_FRASE[value] || value}` : `${nombre}: sin revisar`,
        () => api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify({ trust: antes }) }));
    }
    renderDevices(); renderChrome();
    if (state.drawerId === id) renderDrawerHead();
    if (state.view === "alertas") renderAlertsView();
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}

function selectDrawerTab(tab, focus) {
  state.drawerTab = ["resumen", "actividad", "identidad", "reglas"].includes(tab) ? tab : "resumen";
  $$("#dw-tabs [role=tab]").forEach((t) => {
    const on = t.id === `dwt-${state.drawerTab}`;
    t.setAttribute("aria-selected", String(on));
    t.tabIndex = on ? 0 : -1;
    if (on && focus) t.focus();
  });
  $$("#dw-body [role=tabpanel]").forEach((p) => { p.hidden = p.id !== `dwp-${state.drawerTab}`; });
  if (state.drawerTab === "reglas") renderDrawerRules();
  if (state.drawerTab === "resumen" && state.drawerDetail) drawLatencyChart(state.drawerDetail.metrics);
}

function renderDrawerPanels() {
  renderDrawerResumen();
  renderDrawerActividad();
  renderDrawerIdentidad();
  renderDrawerRules();
}

/* «Parece el mismo equipo»: un móvil que rota su MAC privada vuelve como una fila
   nueva sin etiqueta. Con coincidencia alta (la misma que exige el servidor) se
   ofrece copiar la etiqueta del otro registro de un clic; con media solo se
   enseña. Copiar es siempre una acción del dueño y se puede deshacer. */
const ADOPT_MIN = 85;
/* Solo se ofrece copiar de un registro con nombre puesto por el dueño: el botón
   dice «Usar su nombre». El servidor copia únicamente lo que el origen tiene. */
function tieneEtiqueta(o) { return !!String(o.custom_name || "").trim(); }
function otroRegistroHtml(o) {
  const sub = [o.ip ? `<span class="mono">${esc(o.ip)}</span>` : "sin IP",
    o.online ? "en línea" : `visto ${esc(relTime(o.last_seen))}`,
    o.device_group ? `grupo ${esc(o.device_group)}` : "", o.owner ? `de ${esc(o.owner)}` : ""].filter(Boolean).join(" · ");
  return `<button type="button" class="otro" data-dev="${o.id}"><span class="dev-ico">${icon(visualOf(o).icon)}</span>
    <span class="otro-txt"><b>${esc(o.display_name)}</b><span class="sub">${sub}</span></span></button>`;
}
/* «Mismo nombre anunciado: …» → «mismo nombre anunciado» en negrita y el resto aparte. */
function motivoRelacion(reason) {
  const txt = String(reason || "");
  const i = txt.indexOf(":");
  const cabeza = (i > 0 ? txt.slice(0, i) : txt).trim();
  return { cabeza: cabeza ? cabeza[0].toLowerCase() + cabeza.slice(1) : "", resto: i > 0 ? txt.slice(i + 1).trim() : "" };
}
function unirFrases(partes) {
  return partes.length < 2 ? partes.join("") : `${partes.slice(0, -1).join(", ")} y ${partes[partes.length - 1]}`;
}
function relatedBox(d) {
  const ad = state.adopt && state.adopt.id === d.id ? state.adopt : null;
  if (ad && ad.status === "done") {
    return `<section class="related rel-ok" aria-labelledby="rel-h-${d.id}">
      <span class="rel-cab" id="rel-h-${d.id}">${icon("check", "ico-sm")}Etiqueta copiada</span>
      <p role="status">${ad.msg}</p>
      <div><button type="button" class="btn btn-sm" data-adopt-undo="${d.id}">${icon("undo", "ico-sm")}Deshacer</button></div></section>`;
  }
  const c = state.related.get(d.id);
  const otros = c ? (c.device_ids || []).filter((x) => x !== d.id).map((x) => state.byId.get(x)).filter(Boolean) : [];
  if (!otros.length) return "";
  const conf = Number(c.confidence || 0);
  const alta = conf >= ADOPT_MIN;
  // De dónde copiar: el registro con nombre puesto por el dueño visto más recientemente.
  const fuente = otros.filter(tieneEtiqueta).sort((a, b) => b._seen - a._seen)[0] || null;
  // Ya tiene todo lo que el origen podría darle: no hay nada que copiar.
  const CAMPOS = ["custom_name", "device_group", "owner", "trust", "custom_type", "notes"];
  const yaIgual = fuente && CAMPOS.every((k) => !fuente[k] || (fuente[k] || "") === (d[k] || ""));
  const m = motivoRelacion(c.reason);
  const fuerza = `<p class="rel-fuerza">${m.cabeza ? `<span>Por qué: <b>${esc(m.cabeza)}</b></span>` : ""}<span>Coincidencia: <b>${esc(confidenceLabel(conf))}</b></span></p>
    ${m.resto ? `<p class="sub">${esc(m.resto)}</p>` : ""}`;
  const lista = otros.slice(0, 4).map(otroRegistroHtml).join("") +
    (otros.length > 4 ? `<p class="sub">y ${plural(otros.length - 4, "registro más", "registros más")}</p>` : "");
  if (!alta) {
    return `<section class="related rel-media" aria-labelledby="rel-h-${d.id}">
      <span class="rel-cab" id="rel-h-${d.id}">${icon("link", "ico-sm")}Podría ser el mismo que</span>
      ${lista}${fuerza}
      <p class="rel-txt">Con una coincidencia ${esc(confidenceLabel(conf))} no se ofrece copiar la etiqueta. Compáralos y, si es el mismo, ponle el nombre tú.</p></section>`;
  }
  const ocupado = ad && ad.status === "busy";
  const boton = fuente ? `<div class="btn-row">
        <button type="button" class="btn btn-sm btn-primary${ocupado ? " is-busy" : ""}" data-adopt="${d.id}" data-adopt-from="${fuente.id}"${ocupado ? ' aria-disabled="true"' : ""}>${ocupado ? icon("spin", "ico-sm") : ""}Usar su nombre y grupo</button>
        ${ocupado ? '<span class="sub" role="status">Copiando la etiqueta…</span>' : ""}
      </div>` : "";
  let pie = "";
  if (ad && ad.status === "nada") {
    pie = `<p class="rel-txt" role="status">${esc(ad.msg)}</p>`;
  } else if (ad && ad.status === "error") {
    // 409 = el servidor dice que no se parecen: reintentar no cambia nada. Un fallo
    // pasajero (sin conexión, servidor ocupado) sí deja volver a intentarlo.
    pie = `<div class="rel-err" role="alert">${icon("alert", "ico-sm")}<span><b>No se copió la etiqueta</b>${esc(ad.msg)}</span></div>
      ${ad.code === 409 ? '<p class="rel-txt">Si sabes que es el mismo, ponle el nombre tú desde «Editar».</p>' : boton}`;
  } else if (fuente && !yaIgual) {
    const copia = isMobileLike(fuente) ? "Parece que este teléfono cambió su MAC privada." : "Parecen el mismo equipo con otra dirección.";
    const propio = String(d.custom_name || "").trim();
    const sustituye = propio && propio !== fuente.custom_name ? ` Sustituye su nombre actual, «${esc(propio)}».` : "";
    pie = `<p class="rel-txt">${copia} Puedes darle la misma etiqueta: se copian el nombre, el grupo, el dueño, la confianza, el tipo y las notas que tenga ${esc(fuente.display_name)}, que no cambia.${sustituye}</p>
      ${boton}`;
  }
  return `<section class="related" aria-labelledby="rel-h-${d.id}"${ad && ad.status === "busy" ? ' aria-busy="true"' : ""}>
    <span class="rel-cab" id="rel-h-${d.id}">${icon("link", "ico-sm")}Parece el mismo equipo que</span>
    ${lista}${fuerza}${pie}</section>`;
}
function isMobileLike(o) { return o._kind === "mobile" || !!o.is_random_mac; }

/* Tras un PATCH o una adopción: el equipo y su detalle abierto se ponen al día
   sin esperar al siguiente sondeo. */
function aplicarFila(id, fila) {
  if (!fila || typeof fila !== "object") return;
  const d = state.byId.get(id);
  if (d) { Object.assign(d, fila); prepareDevices([d]); }
  if (state.drawerId === id && state.drawerDetail && state.drawerDetail.detail) Object.assign(state.drawerDetail.detail, fila);
}
function repintarEquipo(id) {
  renderDevices(); renderChrome();
  if (state.drawerId === id) { renderDrawerHead(); renderDrawerPanels(); }
}
const CAMPOS_ETIQUETA = ["custom_name", "device_group", "notes", "custom_type", "owner", "trust"];
async function adoptarEtiqueta(id, fromId) {
  const d = state.byId.get(id);
  if (!d || (state.adopt && state.adopt.status === "busy")) return;
  state.adopt = { id, from: fromId, status: "busy" };
  repintarEquipo(id);
  try {
    // El estado de AHORA en el servidor, no el de la caché: otra pestaña pudo
    // cambiarlo, y de «antes» sale qué se puede deshacer. Si no se puede leer,
    // la caché.
    const actual = (await api(`/api/devices/${id}`).catch(() => null)) || d;
    const antes = Object.fromEntries(CAMPOS_ETIQUETA.map((k) => [k, actual[k] || ""]));
    const fila = await api(`/api/devices/${id}/adopt?from_id=${encodeURIComponent(fromId)}`, { method: "POST" });
    aplicarFila(id, fila);
    const f = fila || {};
    // Lo que la adopción cambió de verdad: solo eso se puede deshacer.
    const cambios = CAMPOS_ETIQUETA.filter((k) => (f[k] || "") !== antes[k]);
    if (!cambios.length) {
      state.adopt = { id, from: fromId, status: "nada", msg: "No había nada que copiar: ya tenía esa etiqueta." };
    } else {
      const partes = [f.custom_name ? `se llama <b>${esc(f.custom_name)}</b>` : "",
        f.device_group ? `está en el grupo <b>${esc(f.device_group)}</b>` : "",
        f.owner ? `es <b>de ${esc(f.owner)}</b>` : ""].filter(Boolean);
      const adopcion = { id, from: fromId, status: "done", cambios, antes,
        despues: Object.fromEntries(cambios.map((k) => [k, f[k] || ""])),
        msg: partes.length ? `Ahora ${unirFrases(partes)}.` : "Se copió su etiqueta." };
      adopcion.revertir = () => revertirAdopcion(adopcion);
      adopcion.textoBarra = `${f.custom_name || d.display_name}: etiqueta copiada`;
      state.adopt = adopcion;
      // También en la barra de deshacer: sobrevive a cambiar de equipo en el detalle.
      // La caja y la barra llaman a la MISMA función, que solo actúa una vez.
      ofrecerDeshacer(adopcion.textoBarra, adopcion.revertir);
    }
    void loadRelated();
  } catch (e) {
    state.adopt = { id, from: fromId, status: "error", msg: e.message, code: e.status };
  }
  repintarEquipo(id);
}
/* Deshace una adopción una sola vez: devuelve a como estaban solo los campos que
   cambió y que siguen con el valor copiado. Lo que el dueño tocó después (marcar
   «Es mío», poner dueño) se queda: antes se mandaban los seis campos y se borraba. */
/* Devuelve {mensaje} para el aviso: «devuelta» solo si de verdad se devolvió algo.
   Dos llamadas a la vez (caja y barra) esperan la MISMA respuesta del servidor. */
function revertirAdopcion(ad) {
  if (ad.enCurso) return ad.enCurso;
  ad.enCurso = (async () => {
    const d = state.byId.get(ad.id) || {};
    const cuerpo = {};
    ad.cambios.forEach((k) => { if ((d[k] || "") === ad.despues[k]) cuerpo[k] = ad.antes[k]; });
    if (state.adopt === ad) state.adopt = null;
    try {
      if (!Object.keys(cuerpo).length) {
        return { mensaje: "No había nada que deshacer: ya cambiaste esos datos después." };
      }
      const fila = await api(`/api/devices/${ad.id}`, { method: "PATCH", body: JSON.stringify(cuerpo) });
      aplicarFila(ad.id, fila);
      return { mensaje: "Etiqueta devuelta a como estaba" };
    } catch (e) {
      // No se deshizo: se puede volver a intentar desde la caja y desde la barra,
      // aunque el detalle ya muestre otro equipo.
      ad.enCurso = null;
      if (!state.adopt) state.adopt = ad;
      if (deshacer !== ad.revertir) ofrecerDeshacer(ad.textoBarra, ad.revertir);
      throw e;
    } finally {
      repintarEquipo(ad.id);           // la caja deja de decir «copiada» (también desde la barra)
    }
  })();
  return ad.enCurso;
}
async function deshacerAdopcion(id) {
  const ad = state.adopt;
  if (!ad || ad.id !== id || ad.status !== "done") return;
  try {
    const r = await revertirAdopcion(ad);
    if (deshacer === ad.revertir) cerrarDeshacer();   // la barra ofrecía lo mismo: ya está hecho
    toast(r.mensaje, "good");
    void loadRelated();
  } catch (e) { toast("No se pudo deshacer: " + e.message, "bad"); }
  repintarEquipo(id);
}

/* --------------------- explicación breve (MAC privada, etc.) --------------------- */
/* Al pasar el ratón, al enfocar con el teclado o al tocar: el mismo texto. */
let tipAncla = null;
function mostrarTip(btn) {
  const tip = $("#tip");
  if (!tip || !btn || !btn.dataset.tip) return;
  tip.textContent = btn.dataset.tip;
  tip.hidden = false;
  tipAncla = btn;
  btn.setAttribute("aria-describedby", "tip");
  const r = btn.getBoundingClientRect();
  const w = tip.offsetWidth;
  const h = tip.offsetHeight;
  const left = Math.min(Math.max(8, r.left), Math.max(8, window.innerWidth - w - 8));
  let top = r.bottom + 6;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6);
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
}
function ocultarTip() {
  const tip = $("#tip");
  if (tip) tip.hidden = true;
  if (tipAncla) tipAncla.removeAttribute("aria-describedby");
  tipAncla = null;
}

function renderDrawerResumen() {
  const d = state.byId.get(state.drawerId);
  if (!d) return;
  const data = state.drawerDetail;
  const det = (data && data.detail) || d;
  const vendorFull = d.vendor && !/aleatoria/i.test(d.vendor) ? d.vendor : "";
  const rows = [
    ["IP", d.ip ? `<button type="button" class="copy-btn" data-copy="${esc(d.ip)}">${esc(d.ip)}</button>` : "Sin IP actual"],
    ["MAC", `<button type="button" class="copy-btn" data-copy="${esc(d.mac)}">${esc(d.mac)}</button>` +
      `<span class="sub">${d.is_random_mac ? "Dirección privada: el sistema operativo la genera y puede cambiar" : vendorFull ? `Prefijo de ${esc(vendorFull)}` : "Fabricante del prefijo desconocido"}</span>`],
    ["Red", esc(d.network_label || "—") + (d.network_cidr ? `<span class="sub">${esc(d.network_cidr)}</span>` : "")],
    ["Grupo", d.device_group ? esc(d.device_group) : `<button type="button" class="inline-link" data-act="edit">Asignar grupo</button>`],
  ];
  if (d.hostname && d.hostname !== d.display_name) rows.push(["Hostname", esc(d.hostname)]);
  rows.push(["Visto desde", `${esc(diaCorto(d.first_seen))}${det.connections_7d != null ? ` · ${plural(det.connections_7d, "conexión", "conexiones")} en 7 días` : ""}`]);

  let presence = '<p class="loading">Cargando la presencia…</p>';
  let latency = '<p class="loading">Cargando la latencia…</p>';
  if (data) {
    presence = data.timeline ? timelineBar(data.timeline) : '<p class="dw-note">Sin datos de presencia para este equipo.</p>';
    const s = (data.metrics && data.metrics.summary) || {};
    const conDatos = ((data.metrics && data.metrics.points) || []).filter((p) => p.latency_ms != null).length;
    // Con menos de 20 mediciones un percentil 95 es la máxima con otro nombre.
    const pocas = s.latency_samples != null && s.latency_samples < 20 && s.max_latency_ms != null;
    latency = `<div class="stat-trio">
        <div><span>Normalmente</span><b>${esc(fmtMs(s.p50_latency_ms))}</b></div>
        <div><span>${pocas ? "La más alta" : "En los peores momentos"}</span><b>${esc(fmtMs(pocas ? s.max_latency_ms : s.p95_latency_ms))}</b></div>
        <div><span>Contesta</span><b>${s.availability_pct != null ? esc(FMT_NUM1.format(s.availability_pct)) + " %" : "—"}</b></div>
      </div>
      ${conDatos >= 2 && window.Chart ? '<div class="chart-box"><canvas id="dw-chart" aria-label="Evolución de la latencia en las últimas 24 horas" role="img"></canvas></div>'
        : `<p class="dw-note">${conDatos < 2 ? "Aún no hay suficientes mediciones para dibujar la evolución." : "Gráfica no disponible."}</p>`}
      ${s.availability_pct != null && s.availability_pct < 100 && d.online
        ? '<p class="dw-note">Que no responda a todos los ping no significa que se cayera: la presencia la decide el escaneo ARP.</p>' : ""}`;
  }
  const services = uniqueServices(d.services).slice(0, 8);
  // La presencia por día va en su propio contenedor: cambiar de 30 a 90 días o
  // mover el día elegido no repinta el resto del resumen (ni la gráfica).
  const repintado = paint($("#dwp-resumen"), `
    <dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>
    ${d.notes ? `<section class="dw-sec"><div class="dw-sec-head"><h3>Notas</h3>
        <button type="button" class="inline-link aside" data-act="edit">Editar</button></div>
        <p class="dw-notes">${esc(d.notes)}</p></section>`
      : '<p class="dw-note"><button type="button" class="inline-link" data-act="edit">Añadir una nota</button> (ubicación, de quién es, número de serie…)</p>'}
    ${relatedBox(d)}
    <section class="dw-sec" id="dw-puertos"></section>
    <section class="dw-sec"><div class="dw-sec-head"><h3>Presencia · últimas 24 h</h3></div>${presence}</section>
    <section class="dw-sec" id="dw-presencia"></section>
    <section class="dw-sec"><div class="dw-sec-head"><h3>Latencia · últimas 24 h</h3></div>${latency}</section>
    <section class="dw-sec"><div class="dw-sec-head"><h3>Identidad</h3>
      <span class="aside">${d.identity_confidence ? `Confianza ${esc(confidenceLabel(d.identity_confidence))} · ${esc(d.identity_confidence)}` : "Sin evidencias"}</span></div>
      ${services.length ? `<div class="chips">${services.map((s) => `<span class="chip">${esc(serviceLabel(s))}</span>`).join("")}</div>` : '<p class="dw-note">No anunció servicios conocidos.</p>'}
      <button type="button" class="inline-link" data-tab="identidad" style="align-self:flex-start">Ver evidencias</button>
    </section>`);
  if (repintado) state.rendered["dw-presencia"] = state.rendered["dw-puertos"] = null;   // contenedores nuevos
  renderDrawerPorts();
  renderPresenceDaily();
  if (data) drawLatencyChart(data.metrics);
}

/* ===================== puertos del equipo abierto =====================
   Qué tiene abierto, si es un riesgo y cómo se cierra. Revisar es siempre a
   petición: mientras dura se pregunta cada segundo y medio, y solo por la ficha
   que está a la vista. */
const RIESGO_PUERTO = { alta: [" crit", "Riesgo alto"], media: [" warn", "Riesgo medio"], baja: ["", "Riesgo bajo"] };
let puertosEspera = null;
function puertosEnCurso(p) {
  return (p && p.review && p.review.running && p.review.current.find((c) => c.device_id === p.id)) || null;
}
async function cargarPuertos(id) {
  let datos, otraVez = 0;
  try {
    datos = await api(`/api/devices/${id}/ports`);
    if (datos.review && datos.review.running) otraVez = 1500;
  } catch (e) {
    // Un fallo suelto no borra lo que se veía ni deja de preguntar. Que el equipo ya no exista, sí.
    const previos = state.drawerPorts;
    const conserva = e.status !== 404 && previos && previos.id === id && !previos.error;
    datos = conserva ? { ...previos, sinActualizar: e.message } : { error: e.message };
    if (e.status !== 404) otraVez = 4000;
  }
  if (state.drawerId !== id) return;   // ya se abrió otro equipo
  const estaba = puertosEnCurso(state.drawerPorts);
  const p = state.drawerPorts = { ...datos, id };
  renderDrawerPorts();
  clearTimeout(puertosEspera);
  if (otraVez) puertosEspera = setTimeout(() => { if (state.drawerId === id) void cargarPuertos(id); }, otraVez);
  if (!estaba || p.error || puertosEnCurso(p)) return;
  const quien = (state.byId.get(id) || {}).display_name || "Equipo";
  // Guardado antes de que empezara esta revisión = de este equipo no llegó a haber resultado nuevo.
  const terminada = p.reviewed_at && p.reviewed_at >= (p.review.started_at || "");
  if (p.review.failed.some((f) => f.device_id === id)) toast(`${quien}: no se pudieron revisar los puertos`, "bad");
  else if (!terminada && p.review.cancelled) toast("Revisión parada", "");
  else if (!terminada) toast(`${quien}: la revisión no llegó a terminar`, "warn");
  else if (!p.answered) toast(`${quien}: no contestó, así que no se sabe qué tiene abierto`, "warn");
  else if (!p.complete) toast(`${quien}: dejó de contestar a la mitad, así que no se sabe todo lo que tiene abierto`, "warn");
  else {
    const malos = p.ports.filter((x) => x.severity && !x.accepted).length;
    toast(`${quien}: ${p.ports.length ? plural(p.ports.length, "puerto abierto", "puertos abiertos") : `ninguno de los ${p.checked} puertos que se miraron está abierto`}` +
      (malos ? `, ${malos} con riesgo` : ""), malos ? "warn" : "good");
  }
}
async function revisarPuertos(id, nivel) {
  const quien = (state.byId.get(id) || {}).display_name || "Equipo";
  try { await api("/api/ports/review", { method: "POST", body: JSON.stringify({ device_id: id, level: nivel }) }); }
  catch (e) { toast(`${quien}: ${e.message}`, "bad"); }
  await cargarPuertos(id);
}
async function pararPuertos(id) {
  try { await api("/api/ports/review", { method: "DELETE" }); } catch (e) { toast("No se pudo parar: " + e.message, "bad"); }
  await cargarPuertos(id);
}
async function comprobarPuerto(id, puerto) {
  const clave = `${id}:${puerto}`;
  const quien = (state.byId.get(id) || {}).display_name || "Equipo";
  state.portChecking.add(clave);
  renderDrawerPorts();
  try {
    const r = await api(`/api/devices/${id}/ports/${puerto}/check`, { method: "POST" });
    if (r.fixed) toast(`${quien}: el puerto ${puerto} ya está cerrado`, "good");
    else if (r.fixed === false) toast(`${quien}: el puerto ${puerto} sigue abierto`, "warn");
    else toast(`${quien} no contestó: no se sabe si el puerto ${puerto} quedó cerrado. Prueba otra vez con el equipo encendido`, "warn");
  } catch (e) { toast(`${quien}: ${e.message}`, "bad"); }
  state.portChecking.delete(clave);
  if (state.drawerId === id) await cargarPuertos(id);
}
function puertoFila(x) {
  const riesgo = x.severity && !x.accepted ? RIESGO_PUERTO[x.severity] : null;
  const comprobando = state.portChecking.has(`${state.drawerId}:${x.port}`);
  const detalle = [
    x.internet ? "<b>Se llega desde internet.</b>" : "", riesgo || !x.service ? esc(x.action || "") : "",
    x.banner ? `Al conectarse dice: «${esc(x.banner)}».` : ""].filter(Boolean).join(" ");
  const acciones = [
    riesgo ? `<button type="button" class="inline-link" data-port-check="${esc(x.port)}"${comprobando ? " disabled" : ""}>${comprobando ? "Comprobando…" : "Ya lo cerré, compruébalo"}</button>` : "",
    x.open_url ? `<a class="inline-link" href="${esc(x.open_url)}" target="_blank" rel="noopener noreferrer">Abrir su página</a>` : ""].filter(Boolean).join(" · ");
  return `<li><span class="ev-k mono">${esc(x.port)}</span>
    <span class="ev-v">${esc(x.service || "Servicio desconocido")}${detalle ? `<span class="sub small muted">${detalle}</span>` : ""}${acciones ? `<span class="sub small">${acciones}</span>` : ""}</span>
    <span class="ev-s">${riesgo ? `<span class="tag${riesgo[0]}">${riesgo[1]}</span>` : x.accepted ? "Lo diste por bueno" : ""}</span></li>`;
}
function renderDrawerPorts() {
  const box = $("#dw-puertos");
  const p = state.drawerPorts;
  if (!box || state.drawerId == null) return;
  const titulo = (lado) => `<div class="dw-sec-head"><h3>Puertos abiertos</h3>${lado ? `<span class="aside">${esc(lado)}</span>` : ""}</div>`;
  if (!p || p.id !== state.drawerId) { paint(box, `${titulo("")}<p class="loading">Cargando los puertos…</p>`); return; }
  if (p.error) { paint(box, `${titulo("")}<p class="dw-note">No se pudieron cargar los puertos: ${esc(p.error)}</p>`); return; }
  const curso = puertosEnCurso(p);
  const marcha = p.review && p.review.running;
  const fallo = p.review && !marcha && p.review.failed.find((f) => f.device_id === p.id);
  let nota;
  if (curso && p.review.cancelled) nota = "Parando…";
  else if (curso) nota = curso.total ? `Revisando… ${curso.checked} de ${curso.total} puertos.` : "Revisando…";
  else if (marcha) nota = p.review.total > 1 ? `Hay una revisión de la red en marcha: ${p.review.done} de ${p.review.total} equipos.` : "Hay otra revisión en marcha.";
  else if (fallo) nota = `No se pudo revisar: ${fallo.reason}.`;
  else if (!p.reviewed_at) nota = p.ports.length ? "Esto es lo que se vio al identificarlo. La revisión mira muchos más." : "Todavía no se ha revisado este equipo.";
  else if (!p.answered) nota = `La última vez no contestó a nada, así que no se sabe qué tiene abierto.${p.ports.length ? " Esto es lo último que se vio." : ""}`;
  else if (!p.complete) nota = p.ports.length ? "Dejó de contestar a la mitad: puede haber más puertos abiertos que estos."
    : `Dejó de contestar a la mitad: de los ${p.checked} puertos que dio tiempo a mirar ninguno está abierto, pero del resto no se sabe.`;
  else nota = p.ports.length ? "" : `Ninguno de los ${p.checked} puertos que se miraron está abierto.`;
  const apagado = !p.can_review || marcha;
  const cerrados = p.closed.filter((c) => c.closed_at).sort((a, b) => String(b.closed_at).localeCompare(String(a.closed_at))).slice(0, 3);
  paint(box, `${titulo(p.reviewed_at ? `Revisado: ${cuando(p.reviewed_at)}` : "Sin revisar")}
    ${nota ? `<p class="dw-note" role="status">${esc(nota)}</p>` : ""}
    ${p.sinActualizar ? `<p class="dw-note">No se pudo actualizar (${esc(p.sinActualizar)}). Se intenta otra vez.</p>` : ""}
    ${p.ports.length ? `<ul class="evidence puertos">${p.ports.map(puertoFila).join("")}</ul>` : ""}
    ${cerrados.length ? `<p class="dw-note">Ya cerrados: ${cerrados.map((c) => `${esc(c.port)}${c.service ? ` (${esc(c.service)})` : ""}, ${esc(cuando(c.closed_at))}`).join(" · ")}.</p>` : ""}
    <div class="btn-row">
      <button type="button" class="btn btn-sm" data-act="ports-review"${apagado ? " disabled" : ""}>${icon("search", "ico-sm")}${p.reviewed_at ? "Revisar otra vez" : "Revisar puertos"}</button>
      ${curso && !p.review.cancelled ? '<button type="button" class="btn btn-sm" data-act="ports-stop">Parar</button>' : ""}
      ${apagado ? "" : '<button type="button" class="inline-link" data-act="ports-full">Revisar los 65 535 (unos minutos)</button>'}
    </div>
    ${p.can_review ? "" : `<p class="dw-note">Ahora no se puede revisar: ${esc(p.why_not || "")}.</p>`}`);
}

/* ===================== presencia por día (30 / 90 días) =====================
   Cada columna es UN día de 24 h (hoy: lo transcurrido), apilada desde abajo:
   en la red, ausente y, sin tinta, lo que no se pudo observar. Así una hora de
   registro se ve como una hora y no como "todo el día". La palabra es presencia,
   no disponibilidad: un equipo bloqueado por la app sigue estando en la red. */
const FMT_DIA_SEM = new Intl.DateTimeFormat("es", { weekday: "short", day: "numeric", month: "short" });

/* "AAAA-MM-DD" es un día LOCAL. new Date("2026-10-05") lo leería como UTC y en
   esta zona (UTC-5) saldría el día anterior: se construye por componentes. */
function diaLocal(day) {
  const [a, m, d] = String(day || "").split("-").map(Number);
  return a && m && d ? new Date(a, m - 1, d) : null;
}
function diaTxt(day, conSemana) {
  const d = diaLocal(day);
  if (!d) return "—";
  return (conSemana ? FMT_DIA_SEM : FMT_DIA).format(d).replace(/\./g, "");
}
function horasTxt(seconds) {
  const s = Math.max(0, Number(seconds || 0));
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 36000) return `${FMT_NUM1.format(s / 3600)} h`;
  return `${Math.round(s / 3600)} h`;
}

function presenceSerie() {
  const p = state.drawerDetail && state.drawerDetail.presence;
  if (!p || !Array.isArray(p.series) || !p.series.length) return null;
  const win = state.presenceWindow === 90 ? 90 : 30;
  const serie = p.series.slice(-win);
  return { p, win, serie, sum: (p.summaries || {})[String(win)] || (p.summaries || {})[String(p.days)] || {} };
}
function presenceDayText(it) {
  const dia = it.is_today ? `Hoy, ${diaTxt(it.day, false)}` : diaTxt(it.day, true);
  if (it.state === "antes_de_conocerse") return `${dia} · antes de la primera detección`;
  if (it.state === "sin_datos") {
    // Menos de 10 minutos registrados: se dice lo poco que hay, sin porcentaje.
    return it.observed_seconds >= 60
      ? `${dia} · solo ${horasTxt(it.observed_seconds)} con registro (en la red ${horasTxt(it.online_seconds)}): muy poco para valorar el día`
      : `${dia} · sin datos: la app no registró este día`;
  }
  if (it.state === "estimado") {
    return `${dia} · en la red aprox. ${horasTxt(it.online_seconds)} (estimado del historial; el resto no se conoce)`;
  }
  const partes = [`en la red ${horasTxt(it.online_seconds)} de ${horasTxt(it.observed_seconds)} con registro`];
  if (it.absent_seconds >= 60) partes.push(`ausente ${horasTxt(it.absent_seconds)}`);
  if (it.blocked_seconds >= 60) partes.push(`bloqueado ${horasTxt(it.blocked_seconds)}`);
  if (it.connections) partes.push(plural(it.connections, "conexión", "conexiones"));
  return `${dia} · ${partes.join(" · ")}`;
}

function renderPresenceDaily() {
  const box = $("#dw-presencia");
  if (!box) return;
  if (!state.drawerDetail) { box.hidden = false; paint(box, '<p class="loading">Cargando la presencia por día…</p>'); return; }
  const ctx = presenceSerie();
  // Servidor sin este endpoint: la sección no existe, no se inventa nada.
  if (!ctx) { box.hidden = true; return; }
  box.hidden = false;
  const { p, win, serie, sum } = ctx;
  const n = serie.length;
  if (state.presenceDay == null || state.presenceDay >= n || state.presenceDay < 0) state.presenceDay = n - 1;
  const sel = state.presenceDay;

  const cols = serie.map((it, i) => {
    const marca = p.tracking_since && it.day === p.tracking_since && i > 0 ? " pd-since" : "";
    const cls = `pd-col pd-${it.state}${i === sel ? " is-sel" : ""}${marca}`;
    const on = Math.max(0, Math.min(100, Number(it.online_pct_of_day || 0)));
    const ab = Math.max(0, Math.min(100 - on, Number(it.absent_pct_of_day || 0)));
    // Lo que existe se ve aunque sea poco: 1,5 % de alto mínimo para no perder 20 minutos.
    const hOn = on > 0 ? Math.max(on, 1.5) : 0;
    const hAb = ab > 0 ? Math.max(ab, 1.5) : 0;
    return `<span class="${cls}" data-i="${i}">${hOn ? `<i class="pd-on" style="height:${hOn.toFixed(2)}%"></i>` : ""}${hAb ? `<i class="pd-abs" style="height:${hAb.toFixed(2)}%"></i>` : ""}</span>`;
  }).join("");

  const frases = [];
  if (sum.observed_seconds >= 3600) {
    frases.push(`En la red <b>${esc(horasTxt(sum.online_seconds))}</b> de ${esc(horasTxt(sum.observed_seconds))} con registro` +
      (sum.presence_pct != null ? ` (<b>${esc(FMT_NUM1.format(sum.presence_pct))} %</b>)` : "") + ".");
  } else if (sum.estimated_online_seconds > 0) {
    frases.push("Todavía no hay registro diario suficiente en este periodo.");
  } else {
    frases.push("Sin registro en este periodo: la barra se irá llenando con cada día que la app esté abierta.");
  }
  // El total es el tiempo desde que se conoce el equipo: los días anteriores a
  // su primera detección no son "sin datos", simplemente no existía para la app.
  const conocido = sum.known_seconds != null ? sum.known_seconds : sum.window_seconds;
  if (sum.nodata_seconds > 0 && conocido > 0) {
    frases.push(`Sin datos ${esc(horasTxt(sum.nodata_seconds))} de ${esc(horasTxt(conocido))}${
      sum.known_seconds != null && sum.known_seconds < sum.window_seconds ? " desde que se conoce el equipo" : ""}.`);
  }
  if (sum.blocked_seconds >= 60) frases.push(`Bloqueado por la app ${esc(horasTxt(sum.blocked_seconds))}.`);
  if (sum.estimated_online_seconds >= 60) frases.push(`Del historial anterior se estiman aprox. ${esc(horasTxt(sum.estimated_online_seconds))} en la red.`);
  if (p.basis === "tcp") frases.push("Red enrutada: solo cuenta cuando el equipo responde, así que no se registra como ausente.");

  const desde = p.tracking_since && serie.some((it, i) => i > 0 && it.day === p.tracking_since)
    ? `<span class="pd-since-note">Registro diario desde el ${esc(diaTxt(p.tracking_since, false))}</span>` : "";
  const filas = [...serie].reverse().filter((it) => it.state !== "antes_de_conocerse").map((it) => `<tr>
      <td>${esc(it.is_today ? "Hoy" : diaTxt(it.day, true))}</td>
      <td class="num">${it.state === "sin_datos" && !(it.observed_seconds >= 60) ? "—" : esc(horasTxt(it.online_seconds))}${it.state === "estimado" ? " (est.)" : ""}</td>
      <td class="num">${it.state === "datos" || (it.state === "sin_datos" && it.observed_seconds >= 60) ? esc(horasTxt(it.absent_seconds)) : "—"}</td>
      <td class="num">${esc(horasTxt(Math.max(0, it.day_seconds - it.observed_seconds - (it.state === "estimado" ? it.online_seconds : 0))))}</td>
    </tr>`).join("");

  const tablaAbierta = !!box.querySelector("details.pd-table[open]");
  paint(box, `
    <div class="dw-sec-head"><h3>Presencia · ${win} días</h3>
      <div class="seg seg-mini" role="group" aria-label="Periodo de la presencia por día">
        <button type="button" data-pd-win="30" aria-pressed="${win === 30}">30 d</button>
        <button type="button" data-pd-win="90" aria-pressed="${win === 90}">90 d</button>
      </div></div>
    <div class="pd pd-${win}" id="pd-strip" role="slider" tabindex="0" aria-label="Presencia por día. Flechas para cambiar de día."
      aria-valuemin="0" aria-valuemax="${n - 1}" aria-valuenow="${sel}" aria-valuetext="${esc(presenceDayText(serie[sel]))}">${cols}</div>
    <div class="tl-axis"><span>${esc(diaTxt(serie[0].day, false))}</span>${desde}<span>hoy</span></div>
    <p class="pd-read" id="pd-read">${esc(presenceDayText(serie[sel]))}</p>
    <div class="tl-legend"><span><i class="sw-pon"></i>En la red</span><span><i class="sw-abs"></i>Ausente</span>${
      serie.some((d) => d.state === "estimado") ? '<span><i class="sw-pest"></i>Estimado</span>' : ""}<span><i class="sw-none"></i>Sin datos</span></div>
    <p class="dw-note">${frases.join(" ")}</p>
    <details class="pd-table"${tablaAbierta ? " open" : ""}><summary>Ver como tabla</summary>
      <table class="htable"><thead><tr><th scope="col">Día</th><th scope="col" class="num">En la red</th>
        <th scope="col" class="num">Ausente</th><th scope="col" class="num">Sin datos</th></tr></thead><tbody>${filas}</tbody></table>
    </details>`);
}

/* Cambia el día elegido sin repintar la sección: mover el ratón o las flechas
   no debe reconstruir 90 columnas ni soltar el foco. */
function setPresenceDay(i) {
  const ctx = presenceSerie();
  const strip = $("#pd-strip");
  if (!ctx || !strip) return;
  const idx = Math.max(0, Math.min(ctx.serie.length - 1, i));
  if (idx === state.presenceDay) return;
  state.presenceDay = idx;
  const prev = strip.querySelector(".pd-col.is-sel");
  if (prev) prev.classList.remove("is-sel");
  const col = strip.children[idx];
  if (col) col.classList.add("is-sel");
  const txt = presenceDayText(ctx.serie[idx]);
  strip.setAttribute("aria-valuenow", String(idx));
  strip.setAttribute("aria-valuetext", txt);
  $("#pd-read").textContent = txt;
  state.rendered["dw-presencia"] = null;   // el DOM cambió fuera de paint()
}
/* Día bajo el puntero. Sale de la columna real: la marca de "registro diario
   desde…" desplaza unas columnas, así que repartir el ancho en celdas iguales
   seleccionaba el día de al lado. En los huecos entre columnas, la más cercana. */
function presenceIndexAt(strip, clientX, target) {
  const col = target && target.closest ? target.closest(".pd-col") : null;
  if (col && strip.contains(col)) return Number(col.dataset.i);
  let mejor = 0;
  let distancia = Infinity;
  for (const hija of strip.children) {
    const r = hija.getBoundingClientRect();
    const d = clientX < r.left ? r.left - clientX : clientX > r.right ? clientX - r.right : 0;
    if (d < distancia) { distancia = d; mejor = Number(hija.dataset.i); }
  }
  return mejor;
}
function setPresenceWindow(win) {
  state.presenceWindow = win === 90 ? 90 : 30;
  state.presenceDay = null;
  try { localStorage.setItem("acl-presence-window", String(state.presenceWindow)); } catch (_) {}
  renderPresenceDaily();
  const btn = $(`[data-pd-win="${state.presenceWindow}"]`);
  if (btn) btn.focus();
}

/* Ranking de Análisis: quién ha faltado más. Por defecto solo los vigilados
   (los que el usuario marcó como "siempre deberían estar"), ordenados por horas
   de ausencia y no por porcentaje, que con pocas horas no significa nada. */
let presenceSummarySupported = null;
let presenceSummaryFailed = false;
async function loadPresenceSummary() {
  if (presenceSummarySupported === false) return;
  try {
    state.presenceSummary = await api("/api/devices/presence?days=30");
    presenceSummarySupported = true;
    presenceSummaryFailed = false;
    if (state.view === "analisis") renderPresenceRanking();
  } catch (e) {
    if (e.status === 404 || e.status === 405 || e.status === 422) presenceSummarySupported = false;
    else presenceSummaryFailed = true;
    renderPresenceRanking();
  }
}
function renderPresenceRanking() {
  const panel = $("#presence-panel");
  if (!panel) return;
  const data = state.presenceSummary;
  if (presenceSummarySupported === false) { panel.hidden = true; return; }
  if (!data) {
    // Sin respuesta todavía no se afirma "nadie tiene registro": o está
    // cargando (el panel sigue oculto) o falló y se dice.
    panel.hidden = !presenceSummaryFailed;
    if (presenceSummaryFailed) {
      paint($("#presence-ranking"), '<div class="panel-body"><p class="muted">No se pudo cargar la presencia por equipo. Se reintenta con la próxima actualización.</p></div>');
    }
    return;
  }
  panel.hidden = false;
  const todos = state.presenceScope === "all";
  $$("[data-pr-scope]").forEach((b) => b.setAttribute("aria-pressed", String((b.dataset.prScope === "all") === todos)));
  const rows = ((data && data.devices) || [])
    .map((r) => ({ r, d: state.byId.get(r.device_id) }))
    .filter((x) => x.d && (todos || x.d.is_watched))
    .sort((a, b) => b.r.absent_seconds - a.r.absent_seconds || b.r.observed_seconds - a.r.observed_seconds);
  if (!rows.length) {
    paint($("#presence-ranking"), `<div class="panel-body"><p class="muted">${todos
      ? "Todavía no hay registro diario. Se irá llenando con cada día que la app esté abierta."
      : "Ningún equipo vigilado tiene registro diario todavía. Marca como vigilados los que deberían estar siempre."}</p></div>`);
    return;
  }
  paint($("#presence-ranking"), `<div class="table-scroll"><table class="htable"><thead><tr><th scope="col">Equipo</th>
      <th scope="col">En la red</th><th scope="col" class="num">Ausente</th><th scope="col" class="num">Registrado</th>
      <th scope="col" class="num">Último día</th></tr></thead><tbody>${rows.slice(0, 15).map(({ r, d }) => {
    const pct = r.presence_pct;
    return `<tr><td><button type="button" class="name-btn" data-dev="${d.id}"><b>${esc(d.display_name)}</b><span class="mono">${esc(d.ip || "")}</span></button></td>
      <td>${pct == null ? '<span class="dim">pocas horas registradas</span>'
        : `<div class="hbar good"><span><i style="width:${Math.max(0, Math.min(100, pct))}%"></i></span><b>${esc(FMT_NUM1.format(pct))} %</b></div>`}</td>
      <td class="num${r.absent_seconds ? "" : " dim"}">${esc(horasTxt(r.absent_seconds))}</td>
      <td class="num">${esc(horasTxt(r.observed_seconds))}</td>
      <td class="num">${r.last_present_day ? esc(diaTxt(r.last_present_day, false)) : "—"}</td></tr>`;
  }).join("")}</tbody></table></div>${rows.length > 15 ? `<p class="panel-foot">${esc(plural(rows.length - 15, "equipo más", "equipos más"))}.</p>` : ""}`);
}


function serviceLabel(s) {
  const name = String(s.name || "").replace(/^_/, "").replace(/\._(tcp|udp)\.local\.?$/, "");
  return s.port ? `${name} · ${s.port}` : name;
}
/* Un mismo puerto suele llegar dos veces (anuncio mDNS "_googlecast._tcp.local" y
   huella "Google Cast"): se deja uno por puerto, el de nombre más legible. */
function uniqueServices(list) {
  const legible = (s) => !/^_|\.local\.?$/.test(String(s.name || ""));
  const byPort = new Map();
  const sinPuerto = [];
  (list || []).forEach((s) => {
    if (!s.port) { sinPuerto.push(s); return; }
    const prev = byPort.get(s.port);
    if (!prev || (!legible(prev) && legible(s))) byPort.set(s.port, s);
  });
  return [...byPort.values()].sort((a, b) => a.port - b.port).concat(sinPuerto);
}
function confidenceLabel(v) {
  const n = Number(v || 0);
  return n >= 85 ? "alta" : n >= 65 ? "media" : n > 0 ? "baja" : "sin datos";
}

/* Barra de presencia: "no estaba" y "no lo sabemos" se dibujan distinto. */
function timelineBar(data) {
  const inicio = toDate(data.window_start).getTime();
  const fin = toDate(data.window_end).getTime();
  const total = Math.max(1, fin - inicio);
  const conocido = toDate(data.known_from) ? toDate(data.known_from).getTime() : inicio;
  const sinDatos = Math.max(0, Math.min(100, ((conocido - inicio) / total) * 100));
  const segs = (data.segments || []).map((s) => {
    const desde = ((toDate(s.from).getTime() - inicio) / total) * 100;
    const ancho = ((toDate(s.to).getTime() - toDate(s.from).getTime()) / total) * 100;
    const titulo = `${cuando(s.from)} → ${s.active ? "ahora" : cuando(s.to)} · ${durationText(s.seconds)}${s.inferred ? " (estimado)" : ""}`;
    return `<span class="tl-seg${s.inferred ? " inferred" : ""}" style="left:${desde.toFixed(3)}%;width:${Math.max(ancho, 0.35).toFixed(3)}%" title="${esc(titulo)}"></span>`;
  }).join("");
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => `<span>${esc(FMT_HORA.format(new Date(inicio + f * total)))}</span>`).join("");
  // Horas con la app cerrada: "no lo sabemos", no "no estaba". Antes se quedaban
  // en blanco, igual que una ausencia real.
  const huecos = (data.unobserved || []).map((u) => {
    const desde = ((toDate(u.from).getTime() - inicio) / total) * 100;
    const ancho = ((toDate(u.to).getTime() - toDate(u.from).getTime()) / total) * 100;
    return ancho > 0.2 ? `<span class="tl-unknown" style="left:${Math.max(0, desde).toFixed(3)}%;width:${ancho.toFixed(3)}%" title="Sin datos: la aplicación no estaba observando la red de este equipo (${esc(cuando(u.from))} → ${esc(cuando(u.to))})"></span>` : "";
  }).join("");
  // El tiempo en línea se cuenta solo dentro de lo registrado: una sesión que
  // cruza una suspensión de la PC sigue abierta, pero de esas horas no se sabe nada.
  const enRegistrado = data.online_observed_seconds != null ? data.online_observed_seconds
    : Math.round((data.observed_seconds || 0) * (data.presence_pct || 0) / 100);
  // Con registro por tramos (online_observed_seconds no nulo) el porcentaje solo
  // sale de lo que de verdad se pudo observar de este equipo.
  const conRegistro = data.online_observed_seconds != null;
  const resumen = data.presence_pct != null
    ? `${FMT_NUM1.format(data.presence_pct)} % del tiempo con registro en la red · ${durationText(enRegistrado)} de ${durationText(data.observed_seconds)}`
    : conRegistro && !(data.observed_seconds > 0)
      ? "Sin datos en este periodo: la app no estuvo observando la red de este equipo"
      : conRegistro
        ? `Solo ${durationText(data.observed_seconds)} con registro: muy poco para un porcentaje`
        : `${FMT_NUM1.format(data.uptime_pct || 0)} % del tiempo conocido en línea · ${durationText(data.online_seconds)}`;
  return `<div class="tl" role="img" aria-label="Presencia de las últimas ${esc(data.hours)} horas: ${esc(resumen)}">
      ${segs}${sinDatos > 0.5 ? `<span class="tl-unknown" style="left:0;width:${sinDatos.toFixed(3)}%" title="Sin datos: la aplicación no estaba registrando"></span>` : ""}
      ${huecos}</div>
    <div class="tl-axis">${ticks}</div>
    <div class="tl-legend"><span><i class="sw-on"></i>En la red</span><span><i class="sw-off"></i>Ausente</span><span><i class="sw-inf"></i>Estimado</span><span><i class="sw-unk"></i>Sin datos</span>
      <span class="small muted">${esc(resumen)}</span></div>`;
}

function drawLatencyChart(serie) {
  const canvas = $("#dw-chart");
  if (state.detailChart) { state.detailChart.destroy(); state.detailChart = null; }
  if (!canvas || !window.Chart || !serie) return;
  const puntos = serie.points || [];
  const css = getComputedStyle(document.documentElement);
  const linea = css.getPropertyValue("--accent").trim() || "#78aaff";
  const texto = css.getPropertyValue("--muted-2").trim() || "#8c96a5";
  const reja = css.getPropertyValue("--line").trim() || "#242b35";
  state.detailChart = new window.Chart(canvas, {
    type: "line",
    data: {
      labels: puntos.map((p) => FMT_HORA.format(new Date(p.t))),
      datasets: [{
        label: "Latencia (ms)",
        data: puntos.map((p) => p.latency_ms),       // null = hueco real, no cero
        borderColor: linea, backgroundColor: linea + "22",
        borderWidth: 1.6, pointRadius: 0, pointHitRadius: 6, tension: 0.25, fill: true, spanGaps: false,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { ticks: { color: texto, maxTicksLimit: 6, font: { size: 10 } }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: texto, font: { size: 10 }, maxTicksLimit: 4 }, grid: { color: reja } },
      },
      plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => c.raw == null ? "sin dato" : fmtMs(c.raw) } } },
    },
  });
}

function esHoy(v) { const t = toDate(v); return !!t && t.toDateString() === new Date().toDateString(); }
/* El hueco que siguió a una sesión, que es lo que se busca («¿se cayó la cámara y
   cuánto tiempo?»). Lo calcula el servidor, que sabe qué horas miraba de verdad: con
   la app cerrada, un equipo encendido no se puede dar por ausente. */
function ausenciaHtml(s, ausencias, previa) {
  if (s.active || !s.disconnected_at) return "";
  const fin = toDate(s.disconnected_at).getTime();
  // `clipped`: el hueco empezó antes de los días consultados; es el de la última
  // sesión anterior a ellos.
  const a = (ausencias || []).find((x) => Math.abs(toDate(x.from).getTime() - fin) < 1500)
    || (s === previa ? (ausencias || []).find((x) => x.clipped && toDate(x.from).getTime() > fin) : null);
  if (!a) return "";
  const nada = a.unknown_seconds >= a.seconds * 0.9;
  const txt = nada ? "No se sabe: la aplicación no estaba mirando"
    : `Sin conexión ${s === previa ? "al menos " : ""}${durationText(a.seconds)}`;
  const nota = !nada && a.unknown_seconds >= 60 ? ` · ${durationText(a.unknown_seconds)} sin comprobar, con la aplicación cerrada o en otra red` : "";
  return `<li class="sess falta${nada ? " nose" : ""}"><i aria-hidden="true"></i><div>
          <b>${esc(txt)}</b><span>${esc(cuando(s.disconnected_at))} → ${a.ongoing ? "ahora" : esc(`${esHoy(a.to) && !esHoy(s.disconnected_at) ? "hoy, " : ""}${cuando(a.to)}`)}${esc(nota)}</span></div></li>`;
}

/* Días de historial que se guardan, si este equipo se conoce desde antes: entonces lo
   que se cuenta no es «en total», porque lo anterior ya se borró. 0 = está todo. */
function historialRecortado(det) {
  const dias = Number(((state.status && state.status.config) || {}).retention_days || 0);
  return dias && det.first_seen && Date.now() - toDate(det.first_seen) > dias * 864e5 ? dias : 0;
}
function renderDrawerActividad() {
  const d = state.byId.get(state.drawerId);
  const data = state.drawerDetail;
  if (!d) return;
  if (!data) { paint($("#dwp-actividad"), '<p class="loading">Cargando el historial…</p>'); return; }
  const det = data.detail || {};
  const sessions = det.sessions || [];
  const dias = historialRecortado(det);
  const kv = [
    ["Sesión actual", d.online ? (det.connected_since ? `Desde ${cuando(det.connected_since)} · ${elapsedFrom(det.connected_since)}` : "En línea")
      : sinSaber(d) ? `No se sabe: ${d.presence_unknown}` : "Sin conexión"],
    ["Primera detección", absTime(det.first_seen)],
    ["Última desconexión", !det.last_disconnected && dias ? `No consta en los últimos ${dias} días` : absTime(det.last_disconnected)],
    ["Conexiones", `${det.connections_24h ?? 0} en 24 h · ${det.connections_7d ?? 0} en 7 días · ${det.connection_count ?? 0} en ${dias ? `los últimos ${dias} días` : "total"}`],
  ];
  const recorte = (data.absences || []).find((x) => x.clipped);
  const previa = recorte && sessions.find((s) => !s.active && s.disconnected_at && toDate(s.disconnected_at) < toDate(recorte.from));
  const estimada = det.session_source && String(det.session_source).startsWith("estimated");
  paint($("#dwp-actividad"), `
    <dl class="kv">${kv.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    <p class="dw-note">Precisión aproximada: las altas se detectan en ±${esc(det.presence_accuracy_seconds ?? 30)} s y las bajas
      tardan hasta ${esc(det.disconnection_delay_seconds ?? 120)} s en confirmarse para no dar falsos cortes.
      ${estimada ? "El inicio de la sesión actual se estimó porque el historial anterior estaba incompleto." : ""}</p>
    <section class="dw-sec"><div class="dw-sec-head"><h3>Sesiones</h3><span class="aside">${sessions.length ? plural(sessions.length, "sesión", "sesiones") : ""}</span></div>
      ${sessions.length ? `<ol class="sessions">${sessions.slice(0, 60).map((s) => `${ausenciaHtml(s, data.absences, previa)}
        <li class="sess${s.active ? " active" : ""}"><i aria-hidden="true"></i><div>
          <b>${s.active ? `En línea desde ${esc(cuando(s.connected_at))}` : `${esc(cuando(s.connected_at))} → ${esc(cuando(s.disconnected_at))}`}</b>
          <span>${s.active ? `Lleva ${esc(elapsedFrom(s.connected_at))}` : `Duró ${esc(durationText(s.duration_seconds))}`}${s.inferred ? " · estimada" : ""}</span>
        </div></li>`).join("")}</ol>` : `<p class="dw-note">${dias ? `No hay conexiones anotadas en los últimos ${dias} días, y lo anterior ya se borró. En «Presencia» se ven los días en que estuvo.`
    : "Aún no hay sesiones registradas para este equipo."}</p>`}
    </section>`);
}

/* Pestaña Identidad: qué es (lo sabe / lo supone / no se sabe), por qué y qué
   hacer, y cómo lo sabemos en palabras del dueño. Las frases y la traducción de
   cada fuente las manda el servidor (agent/identity_explain.py). */
const EV_CAMPO = { name: "Nombre", manufacturer: "Fabricante", model: "Modelo", type: "Tipo",
  system: "Sistema", location: "Ubicación", connection: "Conexión" };
const EV_GRUPOS = [["vio", "Lo vio en la red"], ["deduce", "Lo deduce"], ["tuyo", "Lo escribiste tú"]];
function mejorEvidencia(evidence, kind) {
  return evidence.filter((e) => e.kind === kind)
    .sort((a, b) => Number(b.confidence || 0) - Number(a.confidence || 0))[0] || null;
}
/* «el DNS de la red» → «del DNS de la red»; «ser la puerta…» → «por ser la puerta…». */
function deFuente(e) {
  if (!e) return "";
  if (e.grupo === "deduce") return "supuesto por su fabricante";
  const t = String(e.source_llana || e.source || "");
  if (!t) return "";
  if (/^ser /.test(t)) return `por ${t}`;
  if (/^el /.test(t)) return `del ${t.slice(3)}`;
  return `de ${t}`;
}
function evFuente(e) {
  return [e.source_llana || e.source, e.observed_at ? relTime(e.observed_at) : ""].filter(Boolean).join(" · ");
}
function campoIdentidad(valor, detalle) {
  return `<b>${esc(valor)}</b>${detalle ? `<span class="sub">${esc(detalle)}</span>` : ""}`;
}
function campoDesconocido(texto) { return `<span class="unk">${esc(texto)}</span>`; }
function esConjetura(resumen) { return /^Podría ser/.test(resumen || ""); }

/* Cuatro estados, decididos por el servidor (unknown_reason): lo eligió el dueño,
   lo vio en la red, solo lo supone, o no se sabe. */
function identidadCabecera(det, evidence) {
  const resumen = det.identity_summary || "";
  const motivo = det.unknown_reason || null;
  if (det.custom_type) {
    const nombre = det.custom_name ? ` y le pusiste el nombre «${esc(det.custom_name)}»` : "";
    return `<section class="id-sum ok" aria-label="Qué es">${icon("edit")}
      <div><span class="id-sum-k">Identificado por ti</span>
      <p>Lo marcaste como «${esc(det.custom_type)}»${nombre}. Tu tipo manda sobre lo detectado.</p>
      ${resumen ? `<span class="sub">Lo que detectó la app: ${esc(resumen)}</span>` : ""}</div></section>`;
  }
  if (motivo && resumen) {
    return `<section class="id-sum conj" aria-label="Qué podría ser">${icon("unknown")}
      <div><span class="id-sum-k">${esConjetura(resumen) ? "Conjetura: solo lo supone" : "Aún no está claro"}</span><p>${esc(resumen)}</p></div></section>`;
  }
  if (motivo) {
    return `<section class="id-sum nada" aria-labelledby="id-nosabe">
      <div class="id-sum-row">${icon("unknown")}<h3 id="id-nosabe">No sabemos qué es</h3></div>
      <p>${esc(det.next_step || "")}</p>${identidadAcciones(motivo)}</section>`;
  }
  const vio = evidence.some((e) => (e.grupo || "vio") === "vio");
  let frase = resumen;
  if (!frase && det.custom_name) frase = `Le pusiste el nombre «${det.custom_name}».`;
  else if (!frase && (det.detected_name || det.hostname)) {
    frase = det.detected_name ? `Se presenta en la red como «${det.detected_name}».` : `El DNS de la red lo llama «${det.hostname}».`;
  }
  if (!frase) return "";
  const porTi = !vio && !!det.custom_name;
  return `<section class="id-sum ok" aria-label="Qué es">${icon(porTi ? "edit" : "shield-check")}
    <div><span class="id-sum-k">${porTi ? "Identificado por ti" : "Identificado: lo vio en la red"}</span>
    <p>${esc(frase)}</p></div></section>`;
}
/* Lo primero que conviene hacer va como botón principal: con solo el fabricante,
   volver a identificar; en el resto, ponerle nombre. Fuera de línea no se
   puede identificar: no se ofrece. */
function identidadAcciones(motivo) {
  const primeroIdentificar = motivo === "solo_fabricante";
  // Fuera de línea no hay nada urgente que hacer: ningún botón principal.
  const nombrarPrincipal = !primeroIdentificar && motivo !== "fuera_de_linea";
  const nombrar = `<button type="button" class="btn btn-sm${nombrarPrincipal ? " btn-primary" : ""}" data-act="edit">${icon("edit", "ico-sm")}Ponerle nombre y tipo</button>`;
  const otra = motivo === "fuera_de_linea" ? ""
    : `<button type="button" class="btn btn-sm${primeroIdentificar ? " btn-primary" : ""}" data-act="identify">${icon("search", "ico-sm")}Identificar de nuevo</button>`;
  return `<div class="btn-row">${primeroIdentificar ? otra + nombrar : nombrar + otra}</div>`;
}
function identidadAveriguar(det) {
  const config = (state.status && state.status.config) || {};
  const vias = [
    [icon("phone", "ico-sm"), "Apaga un momento el Wi-Fi de cada móvil de casa y mira cuál de estos equipos pasa a «Sin conexión»."],
    [icon("router", "ico-sm"), `Busca su IP${det.ip ? ` <span class="mono">${esc(det.ip)}</span>` : ""} en la lista de clientes del router: suele mostrar el nombre con que se conectó.`],
  ];
  // Con la escucha ya en marcha no se propone: solo falta que el equipo se reconecte.
  if (!config.passive_dhcp_running) {
    vias.push([icon("signal", "ico-sm"), "Activa la escucha de DHCP: la app oirá el nombre que da el equipo al conectarse, sin enviar nada. " +
      'Se activa con <span class="mono">passive_dhcp = true</span> en la sección <span class="mono">[scan]</span> de config.ini, reiniciando la aplicación.']);
  }
  return `<section class="dw-sec" aria-labelledby="id-averiguar"><div class="dw-sec-head"><h3 id="id-averiguar">Cómo averiguarlo</h3></div>
    <ul class="vias">${vias.map(([ico, txt]) => `<li>${ico}<span>${txt}</span></li>`).join("")}</ul></section>`;
}
function identidadServicioDetalle(s) {
  const x = s.details || {};
  return [s.instance, x.title && `título: ${x.title}`, x.server && `servidor: ${x.server}`,
    x.auth_realm && `acceso: ${x.auth_realm}`, x.tls && x.tls.version].filter(Boolean).join(" · ");
}
function renderDrawerIdentidad() {
  const d = state.byId.get(state.drawerId);
  if (!d) return;
  const det = (state.drawerDetail && state.drawerDetail.detail) || d;
  const evidence = (det.identity_evidence || []).filter((e) => e && e.value != null && e.value !== "");
  const motivo = det.unknown_reason || null;
  const resumen = det.identity_summary || "";
  const mejor = (k) => mejorEvidencia(evidence, k);
  const services = uniqueServices(det.services || []);

  const ev = { name: mejor("name"), type: mejor("type"), manufacturer: mejor("manufacturer"),
    model: mejor("model"), system: mejor("system") };
  const nombre = det.custom_name ? campoIdentidad(det.custom_name, "lo escribiste tú")
    : ev.name ? campoIdentidad(ev.name.value, deFuente(ev.name))
      : det.detected_name ? campoIdentidad(det.detected_name, "")
        : det.hostname ? campoIdentidad(det.hostname, "del DNS de la red") : campoDesconocido("No anuncia ninguno");
  const tipo = det.custom_type ? campoIdentidad(det.custom_type, "lo elegiste tú")
    : ev.type ? campoIdentidad(ev.type.value, deFuente(ev.type)) : campoDesconocido("No se sabe");
  const marca = det.detected_manufacturer || (d.vendor && !/aleatoria/i.test(d.vendor) ? d.vendor : "");
  const fabricante = ev.manufacturer ? campoIdentidad(ev.manufacturer.value, deFuente(ev.manufacturer))
    : marca ? campoIdentidad(marca, "del prefijo de su MAC")
      : campoDesconocido(det.is_random_mac ? "Oculto (MAC privada)" : "No lo dice");
  const modelo = ev.model ? campoIdentidad(ev.model.value, deFuente(ev.model))
    : det.detected_model ? campoIdentidad(det.detected_model, "") : campoDesconocido("No lo dice");
  const sistema = ev.system ? campoIdentidad(ev.system.value, deFuente(ev.system)) : campoDesconocido("No lo dice");

  // Con conjetura, el «qué hacer» va aparte del resumen; sin nada, ya está dentro.
  const porQue = motivo && resumen
    ? `<section class="dw-sec" aria-labelledby="id-porque"><div class="dw-sec-head"><h3 id="id-porque">Por qué no está claro y qué hacer</h3></div>
        <p class="id-next">${esc(det.next_step || "")}</p>${identidadAcciones(motivo)}</section>` : "";
  const averiguar = motivo === "mac_privada_sin_senales" ? identidadAveriguar(det) : "";

  const grupos = EV_GRUPOS.map(([g, titulo]) => {
    const items = evidence.filter((e) => (e.grupo || "vio") === g && EV_CAMPO[e.kind])
      .sort((a, b) => Number(b.confidence || 0) - Number(a.confidence || 0));
    // Vacíos: «lo deduce» no se enseña; «lo escribiste tú» solo cuando ya está
    // identificado (si no, la llamada a ponerle nombre ya está arriba).
    if (!items.length && (g === "deduce" || (g === "tuyo" && (motivo || det.custom_type || det.custom_name)))) return "";
    let cuerpo;
    if (items.length) {
      cuerpo = `<ul class="evidence">${items.map((e) => `<li>
        <span class="ev-k">${esc(EV_CAMPO[e.kind])}</span>
        <span class="ev-v">${esc(e.value)}<span class="sub small muted">${esc(evFuente(e))}</span></span>
        <span class="ev-s">${esc(confidenceLabel(e.confidence))}</span></li>`).join("")}</ul>`;
    } else if (g === "vio") {
      const puertos = services.filter((s) => s.port).map((s) => s.port).slice(0, 4);
      cuerpo = `<p class="dw-note">${services.length
        ? `Ofrece servicios en la red${puertos.length ? ` (${puertos.length === 1 ? "puerto" : "puertos"} ${esc(puertos.join(", "))})` : ""}, pero no dice qué equipo es.`
        : "Solo contesta cuando se pregunta quién está en la red. No ofrece ningún servicio ni anuncia su nombre."}</p>`;
    } else {
      cuerpo = '<p class="dw-note">Aún no le has puesto nombre ni tipo. Si algo no cuadra, corrígelo y tu dato manda sobre lo detectado.</p>';
    }
    return `<div class="ev-grp">${g === "deduce" ? '<span class="tag sup">deducido</span>' : icon(g === "tuyo" ? "edit" : "signal", "ico-sm")}${esc(titulo)}<span class="n">${items.length}</span></div>${cuerpo}`;
  }).join("");

  paint($("#dwp-identidad"), `
    ${identidadCabecera(det, evidence)}
    ${porQue}
    ${averiguar}
    <dl class="kv">
      <dt>Nombre</dt><dd>${nombre}</dd>
      <dt>Tipo</dt><dd>${tipo}</dd>
      <dt>Fabricante</dt><dd>${fabricante}</dd>
      <dt>Modelo</dt><dd>${modelo}</dd>
      ${ev.system || !motivo ? `<dt>Sistema</dt><dd>${sistema}</dd>` : ""}
    </dl>
    <section class="dw-sec" aria-labelledby="id-como"><div class="dw-sec-head"><h3 id="id-como">Cómo lo sabemos</h3>
      <span class="aside">${evidence.length ? plural(evidence.length, "evidencia", "evidencias") : "sin evidencias"}</span></div>
      ${grupos}</section>
    ${services.length ? `<section class="dw-sec" aria-labelledby="id-ofrece"><div class="dw-sec-head"><h3 id="id-ofrece">Lo que ofrece en la red</h3>
      <span class="aside">${plural(services.length, "servicio", "servicios")}</span></div>
      <ul class="evidence">${services.map((s) => `<li>
        <span class="ev-k mono">${s.port ? `${esc(String(s.protocol || "tcp").toUpperCase())} ${esc(s.port)}` : "Anuncio"}</span>
        <span class="ev-v">${esc(String(s.name || "").replace(/^_/, "").replace(/\._(tcp|udp)\.local\.?$/, ""))}${identidadServicioDetalle(s) ? `<span class="sub small muted">${esc(identidadServicioDetalle(s))}</span>` : ""}</span>
        <span></span></li>`).join("")}</ul></section>` : ""}
    ${motivo ? "" : `<div class="btn-row">
      <button type="button" class="btn btn-sm" data-act="edit">${icon("edit", "ico-sm")}Corregir identidad</button>
      ${d.online ? `<button type="button" class="btn btn-sm" data-act="identify">${icon("search", "ico-sm")}Identificar de nuevo</button>` : ""}
    </div>`}
    ${det.last_identified ? `<p class="dw-note">Última identificación: ${esc(cuando(det.last_identified))}.</p>` : ""}`);
}

function rulesForDevice(d) {
  return state.rules.filter((r) => r.device_id === d.id || (r.device_group && r.device_group === d.device_group));
}
function renderDrawerRules() {
  const d = state.byId.get(state.drawerId);
  if (!d) return;
  const rules = rulesForDevice(d);
  paint($("#dwp-reglas"), `
    ${rules.length ? `<div class="rule-list panel">${rules.map(ruleRow).join("")}</div>`
      : '<p class="dw-note">Ninguna regla afecta a este equipo.</p>'}
    <div class="btn-row">
      <button type="button" class="btn btn-sm" data-act="schedule">${icon("calendar", "ico-sm")}Crear un horario</button>
      <button type="button" class="btn btn-sm ${d.is_blocked ? "" : "btn-danger-ghost"}" data-act="block" ${d.ip ? "" : "disabled"}>
        ${icon("ban", "ico-sm")}${d.is_blocked ? "Desbloquear ahora" : "Bloquear ahora"}</button>
    </div>
    ${d.device_group ? `<p class="dw-note">Las reglas del grupo “${esc(d.device_group)}” también le afectan.</p>` : ""}`);
}

async function toggleWatch(id) {
  const d = state.byId.get(id);
  if (!d) return;
  try {
    const r = await api(`/api/devices/${id}/watch`, { method: "POST", body: JSON.stringify({ watched: !d.is_watched }) });
    d.is_watched = r.is_watched;
    toast(!r.is_watched ? `${d.display_name}: ya no se vigila`
      : state.hayAvisos === false ? `${d.display_name}: vigilado. Aún no tienes avisos en el móvil; se activan en Ajustes → Notificaciones`
        : `${d.display_name}: vigilado`, "good");
    renderDrawerHead(); renderChrome(); renderView();
  } catch (e) { toast("No se pudo cambiar la vigilancia: " + e.message, "bad"); }
}
async function toggleBlock(id) {
  const d = state.byId.get(id);
  if (!d) return;
  if (!d.is_blocked) {
    const ok = await dialogo({
      titulo: `¿Bloquear internet a ${d.display_name}?`,
      texto: `${d.ip} se quedará sin acceso a internet hasta que lo desbloquees o cierres la aplicación.${avisoNoCorta()}`,
      confirmar: "Bloquear", peligro: true,
    });
    if (!ok) return;
  }
  const btn = $("#dw-block");
  btn.classList.add("is-busy");
  const bloqueando = !d.is_blocked;
  try {
    const r = await api(`/api/devices/${id}/${bloqueando ? "block" : "unblock"}`, { method: "POST" });
    toast(r.message || (bloqueando ? "Bloqueado" : "Desbloqueado"), "good");
    await Promise.all([loadDevices(), loadRules(), loadStatus()]);
  } catch (e) {
    // 503 al bloquear: la regla SÍ quedó guardada y el corte no se aplicó. Se
    // dice el motivo de este equipo y se recargan reglas y estado: antes el
    // detalle seguía con "Ninguna regla afecta a este equipo" con la regla ya
    // en el servidor, y no había forma de retirarla desde aquí.
    const guardada = bloqueando && e.status === 503;
    toast(guardada ? blockFailureText(e, id) : e.message, "bad");
    await Promise.all([loadDevices(), loadRules(), loadStatus()]);
    if (guardada && state.drawerId === id) selectDrawerTab("reglas", false);
  } finally { btn.classList.remove("is-busy"); }
}
/* Motivo por el que el corte de UN equipo no se aplicó, según el informe de
   aplicación que se le pase (o el último de /api/status). */
function deviceBlockReason(deviceId, enforcement) {
  const enf = enforcement || (state.status && state.status.rule_enforcement);
  const pend = enf && Array.isArray(enf.pending) ? enf.pending : [];
  const p = pend.find((x) => x && x.device_id === deviceId && x.reason);
  return p ? String(p.reason) : "";
}
/* Texto del 503 de un bloqueo. El motivo concreto del equipo llega en
   detail.message (contrato 4); un servidor anterior solo lo deja en
   detail.enforcement.pending, y de ahí se saca para no perderlo. */
function blockFailureText(err, deviceId) {
  const msg = String((err && err.message) || "La regla se guardó, pero no se pudo aplicar el bloqueo.");
  const enf = err && err.detail && typeof err.detail === "object" ? err.detail.enforcement : null;
  const motivo = enf ? deviceBlockReason(deviceId, enf) : "";
  if (!motivo || msg.includes(motivo)) return msg;
  return `${msg.replace(/[.\s]+$/, "")}: ${motivo}`;
}
/* ¿Hay una regla que ahora mismo debería estar cortando a este equipo y no lo
   hace? (bloqueo guardado sin aplicar, o un horario en su franja) */
function pendingBlockFor(d) {
  if (d.is_blocked) return false;
  return rulesForDevice(d).some((r) => {
    if (r.active === false) return false;
    if (r.rule_type === "block") return true;
    const sch = r.rule_type === "schedule" ? enforcementFor(r) : null;
    if (!(sch && sch.currently_blocking)) return false;
    // Igual que ruleState: si el servidor dice que el corte ya está aplicado a
    // este equipo (applied_device_ids), no está pendiente aunque is_blocked de la
    // lista vaya por detrás. Si el servidor no envía el campo, se degrada a lo anterior.
    if (Array.isArray(sch.applied_device_ids) && sch.applied_device_ids.includes(d.id)) return false;
    return true;
  });
}
async function wakeDevice(id) {
  const d = state.byId.get(id);
  if (!d) return;
  try {
    await api(`/api/devices/${id}/wake`, { method: "POST" });
    toast(`Paquete de encendido enviado a ${d.display_name}`, "good");
  } catch (e) { toast("No se pudo enviar Wake-on-LAN: " + e.message, "bad"); }
}
async function identifyDevice(id) {
  toast("Identificando el equipo…", "");
  try {
    const r = await api(`/api/network/identify?device_id=${id}`, { method: "POST" });
    toast(r.message || "Identificación actualizada", "good");
    await loadDevices();
    if (state.drawerId === id) { state.drawerDetail = null; renderDrawerPanels(); void fetchDrawerDetail(id); void cargarPuertos(id); }
  } catch (e) { toast("No se pudo identificar: " + e.message, "bad"); }
}
function scheduleFor(id) {
  const d = state.byId.get(id);
  stopEditRule();   // con otra regla a medio editar, «Crear» cambiaba la de ese otro equipo
  navigate("reglas");
  const sel = $("#rule-target");
  if (d && [...sel.options].some((o) => o.value === `dev:${id}`)) sel.value = `dev:${id}`;
  const radio = $('input[name="rule-mode"][value="schedule"]');
  radio.checked = true;
  onRuleFormChange();
  setTimeout(() => sel.focus(), 50);
}

/* Menú "más acciones" del panel */
function openMenu() {
  const m = $("#dw-menu");
  m.hidden = false;
  $("#dw-more").setAttribute("aria-expanded", "true");
  const first = $("[role=menuitem]", m);
  if (first) first.focus();
}
function closeMenu() {
  const m = $("#dw-menu");
  if (m.hidden) return false;
  m.hidden = true;
  $("#dw-more").setAttribute("aria-expanded", "false");
  return true;
}

/* ------------------------------------ edición ------------------------------------ */
let editingId = null;
const TIPO_AUTOMATICO = "Automático";
function openEdit(id) {
  const d = state.byId.get(id);
  if (!d) return;
  editingId = id;
  $("#edit-meta").textContent = [d.display_name, d.ip || "sin IP", d.mac, makerOf(d) || "fabricante desconocido"].join(" · ");
  $("#edit-name").value = d.custom_name || "";
  $("#edit-name").placeholder = d.display_name;
  // Tipo: «Automático» dice qué detectó la app; un tipo propio que no esté en la
  // lista (copiado de otro registro) se añade para no perderlo al guardar.
  const sel = $("#edit-type");
  $$("option[data-extra]", sel).forEach((o) => o.remove());
  const auto = d.detected_type || d.device_type || "";
  if (sel.options && sel.options[0]) sel.options[0].textContent = auto ? `${TIPO_AUTOMATICO}: ${auto}` : TIPO_AUTOMATICO;
  if (d.custom_type && ![...sel.options].some((o) => o.value === d.custom_type)) {
    const extra = document.createElement("option");
    extra.value = d.custom_type; extra.textContent = d.custom_type; extra.dataset.extra = "1";
    sel.appendChild(extra);
  }
  sel.value = d.custom_type || "";
  $("#edit-owner").value = d.owner || "";
  // Esta PC no pregunta si la conoces.
  $("#edit-trust-set").hidden = isSelf(d);
  $$('input[name="edit-trust"]').forEach((r) => { r.checked = r.value === (d.trust || ""); });
  $("#edit-group").value = d.device_group || "";
  $("#edit-notes").value = d.notes || "";
  notesCount();
  $("#edit-watched").checked = !!d.is_watched;
  pintarSugerencias(d);
  avisoNombre();
  openModal("#edit-modal", "#edit-name");
}
/* Un nombre que ya llevan otros equipos no distingue nada: se avisa con el número real. */
function nombreRepetido(id, nombre) {
  const n = String(nombre || "").trim().toLowerCase();
  if (!n) return 0;
  // Sus registros gemelos («parece el mismo equipo») son el mismo equipo: no cuentan.
  const c = state.related.get(id);
  const mismos = new Set([id, ...((c && c.device_ids) || [])]);
  return state.devices.filter((o) => !mismos.has(o.id) && String(o.display_name || "").trim().toLowerCase() === n).length;
}
function avisoNombre() {
  const warn = $("#edit-name-warn");
  const nombre = $("#edit-name").value.trim();
  const n = editingId == null ? 0 : nombreRepetido(editingId, nombre);
  warn.hidden = !n;
  paint(warn, n ? `${icon("alert", "ico-sm")}<span>${n === 1 ? "Otro equipo ya se llama" : `${n} equipos ya se llaman`} «${esc(nombre)}». Ponle uno que lo distinga, por ejemplo de quién es.</span>` : "");
}
/* Sugerencias de nombre: el de un registro que parece el mismo equipo, lo que
   anuncia el propio equipo, su nombre en el DNS y su modelo. Nada inventado. */
function sugerenciasNombre(d) {
  const out = [];
  const add = (valor, motivo, ico) => {
    const v = String(valor || "").trim();
    if (!v || v === (d.custom_name || "") || out.some((s) => s.valor.toLowerCase() === v.toLowerCase())) return;
    out.push({ valor: v, motivo, ico });
  };
  const c = state.related.get(d.id);
  if (c && Number(c.confidence || 0) >= 65) {
    (c.device_ids || []).filter((x) => x !== d.id).map((x) => state.byId.get(x))
      .filter((o) => o && o.custom_name).forEach((o) => add(o.custom_name, "parece el mismo equipo", "link"));
  }
  add(d.detected_name, "lo anuncia el equipo", "signal");
  add(d.hostname, "su nombre en el DNS de la red", "signal");
  if (d.detected_model) add(d.owner ? `${d.detected_model} de ${d.owner}` : d.detected_model, "su modelo", "tag");
  return out.slice(0, 4);
}
function pintarSugerencias(d) {
  const box = $("#edit-suggest");
  const sug = sugerenciasNombre(d);
  box.hidden = !sug.length;
  paint(box, sug.length ? `<span class="hint" id="edit-suggest-h">Sugerencias</span>
    <div class="sug-chips" role="group" aria-labelledby="edit-suggest-h">${sug.map((s) => `<button type="button" class="sug-chip" data-suggest="${esc(s.valor)}">${icon(s.ico, "ico-sm")}${esc(s.valor)}<small>${esc(s.motivo)}</small></button>`).join("")}</div>` : "");
}
/* Contador discreto de las notas: solo aparece cerca del límite. */
function notesCount() {
  const n = $("#edit-notes").value.length;
  $("#edit-notes-count").textContent = n > 1800 ? `${n} de 2000 caracteres` : "";
}
function closeEdit() { closeModal("#edit-modal"); editingId = null; }
async function saveEdit(ev) {
  if (ev) ev.preventDefault();
  if (editingId == null) return;
  const id = editingId;
  const d = state.byId.get(id);
  const body = { custom_name: $("#edit-name").value.trim(), device_group: $("#edit-group").value.trim(),
    notes: $("#edit-notes").value.trim(), custom_type: $("#edit-type").value, owner: $("#edit-owner").value.trim() };
  if (!$("#edit-trust-set").hidden) {
    const marcado = $$('input[name="edit-trust"]').find((r) => r.checked);
    if (marcado) body.trust = marcado.value;
  }
  const wantWatch = $("#edit-watched").checked;
  try {
    const fila = await api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    aplicarFila(id, fila);
    if (d && !!d.is_watched !== wantWatch) {
      await api(`/api/devices/${id}/watch`, { method: "POST", body: JSON.stringify({ watched: wantWatch }) });
    }
    if (state.adopt && state.adopt.id === id) state.adopt = null;
    closeEdit();
    toast("Equipo actualizado", "good");
    await loadDevices();
    if (state.drawerId === id) renderDrawerResumen();
    if (state.drawerId === id) renderDrawerIdentidad();   // el tipo y el nombre nuevos
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}

/* ===================================== ALERTAS ===================================== */
/* Cientos de avisos casi idénticos (un móvil que entra y sale, MAC privadas que
   rotan) enterraban los importantes. Se agrupan por asunto: equipo + tipo, todas
   las MAC privadas nuevas juntas, y cada gateway por separado. */
const INVENTARIO_RE = /^Inventario inicial de (\S+): (\d+) equipo\(s\)(?:, (\d+) con MAC privada)?/;

/* El resumen "Inventario inicial de <red>" es un new_device sin equipo: avisa de
   que esta PC entró en una red nueva, no de una MAC privada. */
function isInventoryAlert(a) {
  return a.alert_type === "new_device" && a.device_id == null;
}
/* ¿El equipo nuevo usa una MAC privada? Lo dice el servidor en cada alerta
   (is_random_mac). La gravedad NO sirve para decidirlo: el resumen de inventario
   también es "info". Solo si el equipo ya se borró (el servidor manda null) queda
   la gravedad con la que se emitió el aviso. */
function alertIsPrivateMac(a) {
  if (typeof a.is_random_mac === "boolean") return a.is_random_mac;
  const dev = a.device_id != null ? state.byId.get(a.device_id) : null;
  if (dev && dev.is_random_mac != null) return !!dev.is_random_mac;
  return a.severity === "info";
}
/* Cambio de router que resultó ser la tarjeta de red de ESTA PC: el propio panel lo
   explica como falsa alarma, así que no puede encabezar la portada como «Crítica». */
const CAMBIO_ROUTER_RE = /gateway\s+([\d.]+).*?de\s+([0-9A-F:]{17})\s+a\s+([0-9A-F:]{17})/i;
function alertaPropia(a) {
  if (a.alert_type !== "arp_spoof_detected") return false;
  const m = CAMBIO_ROUTER_RE.exec(a.message || "");
  return !!m && localMacs().has(m[3].toUpperCase());
}
function gravedad(a) { return alertaPropia(a) ? "info" : a.severity; }
function alertGroupKey(a) {
  if (isInventoryAlert(a)) {
    // Un asunto por red: cada inventario es un hecho distinto.
    const m = INVENTARIO_RE.exec(a.message || "");
    return `new_device|inventario${m ? `|${m[1]}` : ""}`;
  }
  if (a.alert_type === "new_device") return `new_device|${alertIsPrivateMac(a) ? "privada" : "fabrica"}`;
  if (a.alert_type === "arp_spoof_detected") {
    const m = /gateway\s+([\d.]+)/i.exec(a.message || "");
    return `arp|${m ? m[1] : "?"}${alertaPropia(a) ? "|propia" : ""}`;
  }
  return `${a.alert_type}|${a.device_id ?? "-"}`;
}
function groupAlerts(alerts) {
  const grupos = new Map();
  for (const a of alerts) {
    const key = alertGroupKey(a);
    let g = grupos.get(key);
    if (!g) {
      g = { key, tipo: a.alert_type, device_id: a.device_id, severity: gravedad(a), message: a.message,
        ultima: a.timestamp, primera: a.timestamp, ids: [], unreadIds: [], items: [], devices: new Set() };
      grupos.set(key, g);
    }
    g.ids.push(a.id);
    g.items.push(a);
    if (a.device_id != null) g.devices.add(a.device_id);
    if (!a.acknowledged) g.unreadIds.push(a.id);
    if (a.timestamp > g.ultima) { g.ultima = a.timestamp; g.message = a.message; }
    if (a.timestamp < g.primera) g.primera = a.timestamp;
    const sev = gravedad(a);
    if (sev === "critical" || (sev === "warning" && g.severity === "info")) g.severity = sev;
  }
  const peso = { critical: 0, warning: 1, info: 2 };
  return [...grupos.values()].sort((a, b) =>
    (b.unreadIds.length ? 1 : 0) - (a.unreadIds.length ? 1 : 0) ||
    (peso[a.severity] ?? 3) - (peso[b.severity] ?? 3) || (a.ultima < b.ultima ? 1 : -1));
}

function localMacs() {
  const out = new Set();
  state.devices.forEach((d) => { if (isSelf(d) && d.mac) out.add(d.mac.toUpperCase()); });
  return out;
}

/* Título, texto y explicación de cada asunto, en lenguaje llano. */
function describeAlertGroup(g) {
  const dev = state.byId.get(g.device_id);
  const name = dev ? dev.display_name : null;
  const n = g.devices.size;
  if (g.tipo === "arp_spoof_detected") {
    const m = CAMBIO_ROUTER_RE.exec(g.message || "");
    const gw = m ? m[1] : "?";
    const nueva = m ? m[3].toUpperCase() : "";
    const propia = nueva && localMacs().has(nueva);
    const propietario = nueva ? state.devices.find((d) => (d.mac || "").toUpperCase() === nueva) : null;
    // El servidor añade tras las dos MAC lo que comprobó. Si es una prueba, no se
    // puede decir «es normal» ni ofrecer dar por bueno a quien suplanta.
    const visto = m ? g.message.slice(m.index + m[0].length).replace(/^[.\s]+/, "") : "";
    const probado = /se hace pasar por|un equipo de tu red/.test(visto);
    return {
      title: propia ? "Esta PC se vio a sí misma como router"
        : probado ? "Otro equipo se hace pasar por tu router" : "Algo podría estar haciéndose pasar por tu router",
      lead: propia ? "No hay peligro ni tienes que hacer nada: esta PC confundió un momento su propia tarjeta de red con el router." : m ? `Cambió la MAC del gateway ${gw}: pasó de ${m[2]} a ${m[3]}${propietario ? `, que es la de ${propietario.display_name}` : ""}.` : g.message,
      explain: propia
        ? `La dirección que apareció (${nueva}) es de esta misma PC. Si alguien se hiciera pasar por tu router, se vería la de otro aparato.`
        : probado ? visto
        : "Esta PC ve ahora otro aparato donde antes estaba tu router. Si acabas de cambiar de router, es normal. Si no, no escribas contraseñas ni entres al banco desde esta red hasta aclararlo.",
      device: propietario,
      gateway: gw,
      suplantacion: !propia,
      probado,
    };
  }
  if (g.tipo === "device_down") {
    const vuelto = !!(dev && dev.online);
    const viejo = /^El equipo vigilado '.*' \([0-9A-F:]+\) se desconect[oó] de la red\.?$/i.test(g.message || "");
    return {
      title: `${name || "Un equipo vigilado"} se desconectó${vuelto ? " y ya volvió" : ""}`,
      // Lo que escribió el servidor lleva la hora y la duración: antes se cambiaba
      // por la IP y no se sabía ni cuándo ni cuánto.
      // El aviso antiguo solo repetía el título con la MAC: se cambia por la IP.
      lead: dev ? [viejo ? `Vigilado · ${dev.ip || "sin IP"}` : "", vuelto && dev.connected_since && !/volvi/i.test(g.message || "") ? `En línea desde ${cuando(dev.connected_since)}` : "", viejo ? "" : g.message,
        g.ids.length > 5 ? "Entra y sale de la red: típico de un móvil que duerme el Wi‑Fi" : ""].filter(Boolean).join(" · ") : g.message,
      explain: g.ids.length > 5
        ? "Muchos avisos seguidos del mismo equipo suelen indicar que su Wi‑Fi entra en reposo, no una avería. Si molesta, deja de vigilarlo o vigila otro registro suyo."
        : "El equipo estaba vigilado y dejó de verse en la red.",
      device: dev,
    };
  }
  if (g.tipo === "new_device" && g.key.startsWith("new_device|inventario")) {
    const m = INVENTARIO_RE.exec(g.message || "");
    const privadas = m && m[3] ? Number(m[3]) : 0;
    return {
      title: m ? `Inventario inicial de ${m[1]}` : "Inventario inicial de una red nueva",
      // Sin el patrón conocido se enseña el texto del servidor entero, sin recortar.
      lead: m ? `${plural(Number(m[2]), "equipo encontrado", "equipos encontrados")} al entrar en esta red` +
        `${privadas ? `, ${privadas} con MAC privada` : ""}.` : g.message,
      explain: "Al entrar en una red nueva no se avisa equipo por equipo: todo lo que había se resume en este aviso. " +
        "Los equipos que aparezcan a partir de ahora sí generan su propia alerta.",
      device: null,
      inventory: true,
    };
  }
  if (g.tipo === "new_device") {
    const privada = g.key === "new_device|privada";
    return {
      title: privada ? "Equipos nuevos con MAC privada" : (n > 1 ? "Equipos nuevos en la red" : `Equipo nuevo: ${name || "desconocido"}`),
      lead: privada
        ? `${plural(n, "dirección privada", "direcciones privadas")}: ${n === 1 ? "oculta" : "ocultan"} su marca. ${n === 1 ? "Puede ser un teléfono" : "Pueden ser teléfonos"} de casa que ${n === 1 ? "cambió" : "cambiaron"} de dirección o alguien que no conoces.`
        : (n > 1 ? `${plural(n, "equipo distinto", "equipos distintos")} detectados por primera vez.` : g.message),
      explain: privada
        ? "iOS y Android usan una MAC distinta por red (y la cambian con el tiempo). Por eso un mismo teléfono puede aparecer varias veces."
        : "Equipos que el escáner no había visto antes. Revisa que los reconozcas; si no, puedes vigilarlos o bloquearlos.",
      device: n === 1 ? dev : null,
    };
  }
  const otra = ALERTA_TEXTO[g.tipo];
  if (otra) return { title: otra.title(name), lead: g.message, explain: otra.explain, device: dev };
  return { title: name ? `Aviso de ${name}` : "Aviso de la red", lead: g.message, explain: "", device: dev };
}
const ALERTA_TEXTO = {
  internet_down: { ico: "wifi-off", title: () => "Se cortó internet",
    explain: "La aplicación comprueba la conexión cada 30 segundos y mira por separado el router y el proveedor, para saber cuál de los dos falló." },
  device_unstable: { ico: "wifi-off", title: (n) => `${n || "Un equipo vigilado"} se cae una y otra vez`,
    explain: "Suele ser poca señal Wi‑Fi donde está, un cable flojo o el propio equipo reiniciándose. Acercarlo al router o ponerlo por cable lo confirma." },
  ip_conflict: { ico: "alert", title: () => "Dos equipos usan la misma dirección",
    explain: "Los dos se cortan la conexión entre sí por turnos. Apaga y enciende el Wi‑Fi de ambos; si uno tiene la dirección puesta a mano, ponla en automático." },
  blocked_returned: { ico: "ban", title: () => "Un equipo bloqueado parece haber vuelto",
    explain: "Cambió de dirección y el bloqueo ya no le afecta. Si es el mismo, bloquéalo otra vez; la forma segura de dejarlo fuera es cambiar la contraseña del Wi‑Fi." },
  risky_port: { ico: "alert", title: (n) => `${n || "Un equipo"} abrió un puerto peligroso`,
    explain: "Un puerto abierto es una puerta: quien esté en tu red puede llamar a ella. Si lo encendiste tú, puedes darlo por bueno; si no, ciérralo como dice el aviso." },
  network_changed: { ico: "wifi", title: () => "Esta PC cambió de red",
    explain: "El router que contesta ahora no es el de antes y los equipos tampoco: es otra red, no una suplantación." },
};

function filteredAlertGroups() {
  const base = state.alertState === "unread" ? state.alerts.filter((a) => !a.acknowledged) : state.alerts;
  const sev = state.alertSev;
  return groupAlerts(sev.size ? base.filter((a) => sev.has(gravedad(a))) : base);
}

function renderAlertsView() {
  if (state.view !== "alertas") return;
  // Los contadores "sin leer" son los del servidor (todas las alertas); a los de
  // "Todas" se les suman las leídas que hay cargadas.
  const sinLeer = unreadCounts();
  const leidas = { total: 0, critical: 0, warning: 0, info: 0 };
  state.alerts.forEach((a) => {
    if (!a.acknowledged) return;
    leidas.total += 1;
    const sev = gravedad(a);
    if (leidas[sev] != null && sev !== "total") leidas[sev] += 1;
  });
  const todas = state.alertState !== "unread";
  $("#al-n-unread").textContent = sinLeer.total;
  $("#al-n-all").textContent = sinLeer.total + leidas.total;
  ["critical", "warning", "info"].forEach((s) => { $(`#al-n-${s}`).textContent = sinLeer[s] + (todas ? leidas[s] : 0); });
  $$("[data-alert-state]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.alertState === state.alertState)));
  $$("[data-sev]").forEach((b) => b.setAttribute("aria-pressed", String(state.alertSev.has(b.dataset.sev))));
  $("#alert-ack-all").disabled = !sinLeer.total;

  // Aviso de recorte: nunca una lista parcial que parezca completa.
  const aviso = $("#alert-trunc");
  aviso.hidden = !sinLeer.truncated;
  if (sinLeer.truncated) {
    const faltanCriticas = Math.max(0, sinLeer.critical - sinLeer.loadedCritical);
    aviso.textContent = `Hay ${sinLeer.total} alertas sin leer y aquí se muestran ${sinLeer.loaded}: las más recientes` +
      (faltanCriticas ? `. ${faltanCriticas === 1 ? "Falta" : "Faltan"} por cargar ${plural(faltanCriticas, "crítica", "críticas")}` : " y todas las críticas") +
      ". Al marcar asuntos como leídos aparecen las anteriores.";
  }

  const groups = filteredAlertGroups();
  if (!groups.some((g) => g.key === state.alertSel)) state.alertSel = groups.length ? groups[0].key : null;
  const SEVTXT = { critical: "Crítica", warning: "Aviso", info: "Información" };
  const SEVICO = { critical: "shield", warning: "wifi-off", info: "plus-circle" };
  const SOFT = { critical: "crit", warning: "warn", info: "info" };
  if (!groups.length) {
    // "No hay alertas sin leer" solo si de verdad no las hay: con un filtro de
    // gravedad puesto, o con alertas que aún no se han cargado, se dice eso.
    const vacio = todas ? "No hay alertas registradas."
      : !sinLeer.total ? "No hay alertas sin leer."
        : state.alertSev.size ? "Ninguna alerta sin leer de esa gravedad." : "Cargando las alertas sin leer…";
    paint($("#alert-groups"), `<li class="all-clear"><span class="att-ico">${icon("check")}</span>
      <span>${vacio}</span></li>`);
  } else {
    paint($("#alert-groups"), groups.map((g) => {
      const info = describeAlertGroup(g);
      const ico = g.tipo === "device_down" ? "wifi-off" : g.tipo === "new_device" ? "plus-circle"
        : (ALERTA_TEXTO[g.tipo] || {}).ico || SEVICO[g.severity] || "bell";
      return `<li class="ag${g.key === state.alertSel ? " is-sel" : ""}${g.unreadIds.length ? "" : " is-read"}" data-ag="${esc(g.key)}">
        <span class="att-ico ${SOFT[g.severity] || "info"}">${icon(ico)}</span>
        <div class="ag-main">
          <button type="button" class="ag-open" data-ag-open="${esc(g.key)}" aria-pressed="${g.key === state.alertSel}">
            <span class="ag-title">${esc(info.title)}</span></button>
          <span class="ag-text">${esc(info.lead)}</span>
          <span class="ag-when">${esc(SEVTXT[g.severity] || "")} · ${esc(rango(g.primera, g.ultima))}</span>
        </div>
        <div class="ag-side"><span class="pill">${g.ids.length}</span>
          ${g.unreadIds.length ? `<button type="button" class="ghost-link" data-ack="${esc(g.key)}">Marcar leídas</button>` : ""}</div>
      </li>`;
    }).join(""));
  }
  renderAlertDetail(groups.find((g) => g.key === state.alertSel));
}

function renderAlertDetail(g) {
  const box = $("#alert-detail");
  if (!g) {
    paint(box, `<div class="ad-body"><p class="muted">Elige un asunto para ver su detalle.</p></div>`);
    return;
  }
  const info = describeAlertGroup(g);
  const SEVTXT = { critical: "Crítica", warning: "Aviso", info: "Información" };
  const items = [...g.items].sort((a, b) => (a.timestamp < b.timestamp ? 1 : -1));
  const multi = g.tipo === "new_device" && !info.inventory;
  // Equipos nuevos: un equipo que avisó varias veces sale una sola vez (su aviso
  // más reciente), y el «y N más» cuenta equipos, no avisos.
  const vistos = new Set();
  // Por el id del aviso, no del equipo cargado: así deduplica aunque el inventario
  // aún no haya llegado.
  const visibles = !multi ? items : items.filter((a) => {
    const clave = a.device_id != null ? a.device_id : `aviso-${a.id}`;
    if (vistos.has(clave)) return false;
    vistos.add(clave);
    return true;
  });
  const occ = visibles.slice(0, 80).map((a) => {
    const dev = state.byId.get(a.device_id);
    if (multi && dev) {
      // «Nueva» si CUALQUIERA de sus avisos de este asunto está sin leer.
      return filaEquipoNuevo(a, dev, g.items.some((x) => x.device_id === dev.id && !x.acknowledged));
    }
    // El resumen de inventario es un único aviso cuyo texto ES el contenido: va entero.
    const label = multi && dev ? `<button type="button" class="inline-link" data-dev="${dev.id}">${esc(dev.display_name)}</button> <span class="mono">${esc(dev.ip || "")}</span>`
      : esc(g.tipo === "arp_spoof_detected" ? "Cambio detectado" : (a.message || ""));
    return `<li><span>${label}${a.acknowledged ? "" : ' <span class="tag accent">Nueva</span>'}</span><span class="t">${esc(cuando(a.timestamp))}</span></li>`;
  }).join("") + (visibles.length > 80
    ? `<li><span class="muted">y ${multi ? plural(visibles.length - 80, "equipo más", "equipos más") : `${visibles.length - 80} más`}</span><span></span></li>` : "");
  const actions = [];
  if (g.unreadIds.length) actions.push(`<button type="button" class="btn btn-primary" data-ack="${esc(g.key)}">Marcar ${plural(g.unreadIds.length, "como leída", "como leídas")}</button>`);
  if (info.device) actions.push(`<button type="button" class="btn" data-dev="${info.device.id}">Ver ${esc(info.device.display_name)}</button>`);
  if (info.suplantacion) {
    actions.push(`${info.probado ? "" : `<button type="button" class="btn" data-router-nuevo="${esc(g.key)}">Cambié de router</button>`}
      <button type="button" class="btn btn-danger-ghost" data-router-no="${esc(g.key)}">${info.probado ? "Qué hago" : "No lo cambié: qué hago"}</button>`);
  }
  if (g.tipo === "arp_spoof_detected") actions.push(`<button type="button" class="inline-link" data-go="settings:aj-defensa">Abrir la vigilancia del router</button>`);
  if (g.tipo === "device_down" && info.device && info.device.is_watched) actions.push(`<button type="button" class="btn" data-unwatch="${info.device.id}">Dejar de vigilar</button>`);
  paint(box, `
    <div class="ad-head">
      <span class="ad-sev ${esc(g.severity)}"><i class="sev sev-${esc(g.severity)}" aria-hidden="true"></i>${esc(SEVTXT[g.severity] || "")} · ${g.unreadIds.length ? `${g.unreadIds.length} sin leer` : "todo leído"}</span>
      <h2>${esc(info.title)}</h2>
      <span class="small muted">${esc(rango(g.primera, g.ultima))} · ${plural(g.ids.length, "aviso", "avisos")}</span>
    </div>
    <div class="ad-body">
      ${info.lead ? `<p>${esc(info.lead)}</p>` : ""}
      ${info.explain ? `<div class="explain">${icon("info")}<p>${esc(info.explain)}</p></div>` : ""}
      <section class="dw-sec"><div class="dw-sec-head"><h3>${multi ? "Equipos" : "Avisos de este asunto"}</h3></div><ol class="occ${multi ? " al-devs" : ""}">${occ}</ol>
        ${multi ? '<p class="dw-note">«No lo conozco» abre el equipo para vigilarlo o bloquearlo. Puedes cambiarlo cuando quieras.</p>' : ""}</section>
      <div class="btn-row">${actions.join("")}</div>
    </div>`);
}

/* Un equipo nuevo en el detalle de la alerta: quién es, si parece otro que ya
   conoces y la pregunta de confianza en un clic (como en el detalle). */
const TRUST_MARCADO = { mio: "es tuyo", casa: "es de casa", visita: "es una visita", desconocido: "no lo conoces" };
function gemeloConocido(dev) {
  const c = state.related.get(dev.id);
  if (!c) return null;
  const otros = (c.device_ids || []).filter((x) => x !== dev.id).map((x) => state.byId.get(x)).filter(Boolean);
  return otros.find((o) => o.custom_name) || otros[0] || null;
}
function filaEquipoNuevo(a, dev, sinLeer) {
  const twin = gemeloConocido(dev);
  let acciones = "";
  if (dev.trust) {
    acciones = `<div class="al-acc"><span class="al-marcado${dev.trust === "desconocido" ? " no" : ""}">${icon(dev.trust === "desconocido" ? "alert" : "check", "ico-sm")}Marcado: ${esc(TRUST_MARCADO[dev.trust] || dev.trust)}</span>
      ${state.trustAqui.has(dev.id) ? `<button type="button" class="inline-link" data-trust="" data-trust-id="${dev.id}">Deshacer</button>` : ""}</div>`;
  } else if (!isSelf(dev)) {
    acciones = `<div class="al-acc" role="group" aria-label="¿Conoces ${esc(dev.display_name)}?">
      <button type="button" class="btn btn-sm" data-trust="mio" data-trust-id="${dev.id}">Es mío</button>
      <button type="button" class="btn btn-sm" data-trust="visita" data-trust-id="${dev.id}">Es una visita</button>
      <button type="button" class="btn btn-sm trust-no" data-trust="desconocido" data-trust-id="${dev.id}" data-trust-open>No lo conozco</button></div>`;
  }
  const recien = state.trustAqui.has(dev.id) && dev.trust && dev.trust !== "desconocido";
  return `<li class="al-dev${recien ? " is-ok" : ""}">
    <div class="al-quien">${devIcon(dev)}<div class="al-txt">
      <div class="al-t"><button type="button" class="inline-link al-nombre" data-dev="${dev.id}">${esc(dev.display_name)}</button>${nameSourceMark(dev)}${sinLeer ? '<span class="tag accent">Nueva</span>' : ""}<span class="sub">· ${esc(subLine(dev))}</span></div>
      <div class="sub">${dev.ip ? `<span class="mono">${esc(dev.ip)}</span>` : "sin IP"}${twin ? ` · parece el mismo que <button type="button" class="inline-link" data-dev="${twin.id}">${esc(twin.display_name)}</button>` : ""}</div>
    </div></div>
    <span class="al-cuando">${esc(cuando(a.timestamp))}</span>
    ${acciones}</li>`;
}

/* Las dos salidas de «algo se hace pasar por tu router». */
async function routerNuevo(key) {
  const ok = await dialogo({ titulo: "¿Cambiaste de router?", confirmar: "Sí, es mi router",
    texto: "A partir de ahora se tomará como bueno el router que contesta en este momento, y se avisará si vuelve a cambiar.\n\nSi no lo cambiaste tú, cancela." });
  if (!ok) return;
  const g = groupAlerts(state.alerts).find((x) => x.key === key);
  const gateway = g && describeAlertGroup(g).gateway;
  try {
    // El router de ESTA alerta: con cable y Wi‑Fi a la vez, el primero puede ser otro.
    await api("/api/defense/baseline", { method: "POST", body: JSON.stringify(gateway && gateway !== "?" ? { gateway } : {}) });
    await ackGroup(key);
    toast("Router nuevo reconocido", "good");
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}
async function routerNoCambie() {
  const ir = await dialogo({ titulo: "Qué hacer si no cambiaste de router", confirmar: "Ver equipos en línea",
    texto: "1. Desconecta esta PC del Wi‑Fi o del cable y usa los datos del móvil para lo importante.\n" +
      "2. Apaga el router 10 segundos y vuelve a encenderlo.\n" +
      "3. Mira en «En línea» si hay algún equipo que no conozcas.\n" +
      "4. Cambia la contraseña del Wi‑Fi: deja fuera a quien no la tenga.\n\n" +
      "Un repetidor Wi‑Fi o un segundo router también pueden causar este aviso." });
  if (ir) navigate("dispositivos", { segment: "online" });
}

async function ackGroup(key) {
  const g = groupAlerts(state.alerts).find((x) => x.key === key);
  if (!g || !g.unreadIds.length) return;
  try {
    await api("/api/alerts/ack", { method: "POST", body: JSON.stringify({ alert_ids: g.unreadIds }) });
    const marcadas = new Set(g.unreadIds);
    const recortada = unreadCounts().truncated;
    const afectadas = state.alerts.filter((a) => marcadas.has(a.id) && !a.acknowledged);
    afectadas.forEach((a) => { a.acknowledged = true; });
    noteLocalAck(afectadas);
    toast(`${plural(g.unreadIds.length, "alerta marcada", "alertas marcadas")} como leída${g.unreadIds.length === 1 ? "" : "s"}`, "good");
    renderView(); renderChrome();
    void loadStatus();
    void loadOverview();
    // Había más sin leer que las cargadas: las que se acaban de marcar dejan
    // sitio a las anteriores.
    if (recortada) void loadAlerts();
  } catch (e) { toast("No se pudo marcar: " + e.message, "bad"); }
}
async function ackAllAlerts() {
  const total = unreadCounts().total;
  const ok = await dialogo({ titulo: "¿Marcar todo como leído?", texto: `Se marcarán ${plural(total, "alerta", "alertas")} sin leer. No se borra nada.`, confirmar: "Marcar todo" });
  if (!ok) return;
  try {
    // Sin cuerpo: el servidor marca todas las pendientes, incluidas las no cargadas.
    const r = await api("/api/alerts/ack", { method: "POST", body: JSON.stringify({}) });
    toast(`${plural(r.acknowledged, "alerta marcada", "alertas marcadas")} como leída${r.acknowledged === 1 ? "" : "s"}`, "good");
    await Promise.all([loadAlerts(), loadStatus(), loadOverview()]);
  } catch (e) { toast("No se pudieron marcar: " + e.message, "bad"); }
}

/* ===================================== REGLAS ===================================== */
function populateRuleTargets() {
  const sel = $("#rule-target");
  const cur = sel.value;
  const counts = new Map();
  state.devices.forEach((d) => { if (d.device_group) counts.set(d.device_group, (counts.get(d.device_group) || 0) + 1); });
  const groups = [...counts.keys()].sort((a, b) => a.localeCompare(b, "es"));
  // El router y esta PC no se pueden bloquear: el servidor lo rechaza.
  const router = (state.subnets || []).map((s) => s.gateway).filter(Boolean);
  const devs = state.devices.filter((d) => !isSelf(d) && !(d.online && router.includes(d.ip)))
    .sort((a, b) => Number(!!b.online) - Number(!!a.online) || ipSortKey(a.ip) - ipSortKey(b.ip));
  // La regla que se edita puede ser de un grupo ya vacío o de un equipo que hoy no
  // se ofrece: sin su opción el destino quedaba en blanco y no se podía guardar.
  const editada = state.editingRule != null && state.rules.find((r) => r.id === state.editingRule);
  const falta = editada && !(editada.device_group ? groups.includes(editada.device_group) : devs.some((d) => d.id === editada.device_id));
  const html = `<option value="">Elige un equipo o un grupo…</option>` +
    (falta ? `<option value="${esc(ruleTargetValue(editada))}">${esc(ruleTargetLabel(editada))}</option>` : "") +
    (groups.length ? `<optgroup label="Grupos">${groups.map((g) => `<option value="group:${esc(g)}">Grupo ${esc(g)} · ${plural(counts.get(g), "equipo", "equipos")}</option>`).join("")}</optgroup>` : "") +
    `<optgroup label="Equipos">${devs.map((d) => `<option value="dev:${d.id}">${esc(d.display_name)} · ${esc(d.ip || "sin IP")}${d.owner ? ` · ${esc(d.owner)}` : ""}${d.online ? "" : sinSaber(d) ? " (no se sabe si está)" : " (sin conexión)"}</option>`).join("")}</optgroup>`;
  paint(sel, html);
  if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
}
function ruleTargetValue(r) { return r.device_group ? `group:${r.device_group}` : `dev:${r.device_id}`; }
function parseDays(s) {
  if (s == null || s === "") return [];
  return String(s).split(",").map((x) => parseInt(x, 10)).filter((n) => n >= 0 && n <= 6);
}
function daysText(days) {
  const set = [...new Set(days)].sort((a, b) => a - b);
  if (!set.length || set.length === 7) return "todos los días";
  const key = set.join(",");
  if (key === "0,1,2,3,4") return "de lunes a viernes";
  if (key === "5,6") return "sábados y domingos";
  return set.map((i) => DOW_LARGO[i]).join(", ").replace(/, ([^,]*)$/, " y $1");
}
function toMin(hhmmv) {
  const m = /^(\d{1,2}):(\d{2})/.exec(hhmmv || "");
  return m ? (+m[1]) * 60 + (+m[2]) : null;
}
// Tramos [inicio, fin] (minutos) dentro de cada día; los que cruzan medianoche se parten.
function timeBands(start, end) {
  const a = toMin(start), b = toMin(end);
  if (a == null || b == null) return [];
  if (a === b) return [[0, 1440, false]];
  if (a < b) return [[a, b, false]];
  return [[a, 1440, false], [0, b, true]];
}
function ruleTargets(r) {
  if (r.device_id != null) return state.devices.filter((d) => d.id === r.device_id);
  if (r.device_group) return state.devices.filter((d) => d.device_group === r.device_group);
  return [];
}
function ruleTargetLabel(r) {
  if (r.device_group) return `Grupo ${r.device_group}`;
  const d = state.byId.get(r.device_id);
  return d ? d.display_name : `Equipo #${r.device_id}`;
}
/* Próxima activación del borrador calculada en el navegador (hora local). */
function nextStart(days, start) {
  const s = toMin(start);
  if (s == null) return null;
  const now = new Date();
  for (let k = 0; k < 8; k++) {
    const d = new Date(now);
    d.setDate(now.getDate() + k);
    const dow = (d.getDay() + 6) % 7;   // lunes = 0
    if (days.length && !days.includes(dow)) continue;
    d.setHours(Math.floor(s / 60), s % 60, 0, 0);
    if (d > now) return d;
  }
  return null;
}
function draftRule() {
  const target = $("#rule-target").value;
  const mode = ($('input[name="rule-mode"]:checked') || {}).value || "schedule";
  const days = $$(".dow:checked").map((c) => Number(c.value));
  return { target, mode, start: $("#rule-start").value, end: $("#rule-end").value, days };
}
function onRuleFormChange() {
  const r = draftRule();
  $("#rule-sched-wrap").hidden = r.mode !== "schedule";
  const editando = state.editingRule != null;
  $("#rf-title").textContent = editando ? "Cambiar el horario" : "Nueva regla";
  $("#rule-target").disabled = editando;
  $$('input[name="rule-mode"]').forEach((x) => { x.disabled = editando; });
  $("#rule-cancel").hidden = !editando;
  $("#rule-submit").textContent = editando ? "Guardar cambios" : r.mode === "block" ? "Bloquear ahora" : "Crear regla";
  $("#rule-submit").classList.toggle("btn-danger", r.mode === "block");
  $("#rule-submit").classList.toggle("btn-primary", r.mode !== "block");
  renderRulePreview();
  renderCalendar();
}
function renderRulePreview() {
  const r = draftRule();
  const box = $("#rule-preview");
  if (!r.target) { box.className = "preview"; paint(box, ""); return; }
  const targets = r.target.startsWith("group:")
    ? state.devices.filter((d) => d.device_group === r.target.slice(6))
    : state.devices.filter((d) => d.id === Number(r.target.slice(4)));
  const online = targets.filter((d) => d.online).length;
  const quien = r.target.startsWith("group:")
    ? `los ${plural(targets.length, "equipo", "equipos")} del grupo <b>${esc(r.target.slice(6))}</b>`
    : `<b>${esc(targets[0] ? targets[0].display_name : "el equipo")}</b>`;
  const enLinea = targets.length > 1 ? ` Ahora mismo ${online === 1 ? "hay 1 en línea" : `hay ${online} en línea`}.` : (!targets[0] || targets[0].online ? ""
    : sinSaber(targets[0]) ? " Ahora mismo no se sabe si está conectado." : " Ahora mismo está sin conexión.");
  if (r.mode === "block") {
    box.className = "preview bad";
    paint(box, `${icon("ban")}<p>${quien.charAt(0).toUpperCase() + quien.slice(1)} se ${targets.length > 1 ? "quedarán" : "quedará"} sin internet
      desde ya y hasta que borres la regla o cierres la aplicación.<span class="dim">${enLinea}</span></p>`);
    return;
  }
  if (!r.days.length) {
    box.className = "preview bad";
    paint(box, `${icon("alert")}<p>Elige al menos un día.</p>`);
    return;
  }
  if (!r.start || !r.end) { box.className = "preview"; paint(box, ""); return; }
  const cruza = toMin(r.start) > toMin(r.end);
  // Con las dos horas iguales la franja es el día entero, de medianoche a medianoche.
  const entero = r.start === r.end;
  const proximo = nextStart(r.days, entero ? "00:00" : r.start);
  const proxTxt = entero && r.days.includes((new Date().getDay() + 6) % 7) ? " Empieza en cuanto la guardes." : proximo ? ` La próxima vez empieza ${esHoy(proximo) ? "hoy" : `el ${DOW_LARGO[(proximo.getDay() + 6) % 7]}`} a las ${FMT_HORA.format(proximo)}.` : "";
  const dias = daysText(r.days);
  box.className = "preview";
  paint(box, `${icon("clock")}<p>${dias.charAt(0).toUpperCase() + dias.slice(1)}, ${entero ? "todo el día (las 24 horas)" : `de ${esc(r.start)} a ${esc(r.end)}${cruza ? " del día siguiente" : ""}`},
    ${quien} se ${targets.length > 1 ? "quedarán" : "quedará"} sin internet.<span class="dim">${proxTxt}${enLinea}
    Solo corta mientras esta PC esté encendida, sin suspender y con la aplicación abierta como administrador. No corta los datos del móvil.${
  targets.some((d) => d.is_random_mac) ? " Este tipo de equipo puede cambiar de dirección y salirse de la regla: desactiva «dirección privada» en su Wi‑Fi para que no pase." : ""}</span></p>`);
}

function enforcementFor(rule) {
  const enf = state.status && state.status.rule_enforcement;
  const sch = enf && Array.isArray(enf.schedules) ? enf.schedules.find((s) => s.rule_id === rule.id) : null;
  return sch;
}
/* Motivos por los que una regla NO se está aplicando, tal como los informa el
   servidor en rule_enforcement.pending: {device_id, rule_ids, reason} por equipo,
   o {rule_id, reason} cuando la regla no tiene equipos. */
function pendingReasons(rule, enforcement) {
  const enf = enforcement || (state.status && state.status.rule_enforcement);
  const pend = enf && Array.isArray(enf.pending) ? enf.pending : [];
  const out = [];
  pend.forEach((p) => {
    if (!p || !p.reason) return;
    const ids = Array.isArray(p.rule_ids) ? p.rule_ids : (p.rule_id != null ? [p.rule_id] : []);
    if (ids.includes(rule.id) && !out.includes(String(p.reason))) out.push(String(p.reason));
  });
  return out;
}
function pendingReasonText(rule, enforcement) {
  const motivos = pendingReasons(rule, enforcement);
  if (!motivos.length) return "";
  return motivos.length === 1 ? motivos[0] : `${motivos[0]} (y ${plural(motivos.length - 1, "motivo más", "motivos más")})`;
}
/* Una regla sin aplicar con algún equipo EN LÍNEA es un fallo a la vista (ese
   equipo sigue con internet): se destaca. Si todos están sin conexión todavía
   no hay nada que cortar y basta con decirlo. */
function stalledClass(targets) {
  return targets.some((d) => d.online) ? "pend" : "idle";
}
/* Por qué esta PC no puede cortar internet ahora mismo, o "" si puede (o no se sabe). */
function porQueNoCorta() {
  const c = (state.status && state.status.capabilities) || {};
  if (c.can_control !== false) return "";
  return c.is_admin === false ? "Falta abrir la aplicación como administrador." : "Esta PC no puede cortar la conexión ahora mismo.";
}
/* Lo mismo, para los diálogos: antes de confirmar un corte que no va a ocurrir. */
function avisoNoCorta() {
  if (!porQueNoCorta()) return "";
  return state.status.capabilities.is_admin === false
    ? "\n\nAhora no cortará nada: la aplicación está abierta sin permisos. Quedará guardado y se aplicará cuando la cierres y la abras con clic derecho › Ejecutar como administrador."
    : "\n\nAhora no cortará nada: esta PC no puede cortar la conexión en este momento. Quedará guardado.";
}
/* Estado en vivo de una regla. "Bloqueando" significa que el corte está
   APLICADO a algún equipo, no que la regla esté dentro de su franja: un horario
   en franja cuyo corte falló (sin administrador, IP en conflicto, gateway sin
   resolver) decía "Bloqueando · se libera 07:00" con el equipo navegando.
   Devuelve {cls, text, note?, blocking, stalled?}. */
function ruleState(r) {
  if (r.active === false) return { cls: "idle", text: "En pausa: no bloquea a nadie", blocking: false };
  const targets = ruleTargets(r);
  const active = targets.filter((d) => d.is_blocked).length;
  if (r.rule_type === "block") {
    if (!targets.length) return { cls: "idle", text: "Sin equipos", blocking: false };
    if (active === targets.length) return { cls: "on", text: "Bloqueando ahora", blocking: true };
    const note = pendingReasonText(r);
    if (active) return { cls: "on", text: `Bloqueando ${active} de ${targets.length}`, note, blocking: true };
    return { cls: stalledClass(targets), text: "Pendiente de aplicar", note, blocking: false, stalled: true };
  }
  const sch = enforcementFor(r);
  if (sch) {
    const next = sch.next_change_at ? toDate(sch.next_change_at) : null;
    const when = next ? `${esHoy(next) ? "" : DOW[(next.getDay() + 6) % 7].toLowerCase() + " "}${FMT_HORA.format(next)}` : "";
    if (!sch.currently_blocking && next && porQueNoCorta()) {
      return { cls: "pend", text: `Guardada, pero no cortará ${esHoy(next) ? "a las " : "el "}${when}`, note: porQueNoCorta(), blocking: false };
    }
    if (!sch.currently_blocking) return { cls: "idle", text: next ? `Próximo bloqueo ${when}` : "En espera", blocking: false };
    // En franja: cuenta a cuántos equipos se les corta DE VERDAD. Lo dice el
    // servidor (applied_device_ids); si aún no lo envía, is_blocked de los objetivos.
    const aplicados = Array.isArray(sch.applied_device_ids) ? sch.applied_device_ids.length : active;
    const total = Math.max(targets.length, aplicados);
    if (aplicados && aplicados >= total) {
      return { cls: "on", text: next ? `Bloqueando · se libera ${when}` : "Bloqueando ahora", blocking: true };
    }
    const note = pendingReasonText(r);
    if (aplicados) {
      return { cls: "on", text: `Bloqueando ${aplicados} de ${total}${next ? ` · se libera ${when}` : ""}`, note, blocking: true };
    }
    return {
      cls: stalledClass(targets), text: `En horario, sin bloquear${next ? ` · termina ${when}` : ""}`,
      note: note || (targets.length ? "" : "La regla no tiene equipos."), blocking: false, stalled: true,
    };
  }
  return active ? { cls: "on", text: `Bloqueando ${active} ahora`, blocking: true }
    : { cls: "idle", text: "Fuera de horario", blocking: false };
}
/* La misma hora de inicio y de fin es el día entero: se dice, no «07:00–07:00». */
function franjaTexto(inicio, fin) { return inicio && inicio === fin ? "todo el día" : `${inicio || "?"}–${fin || "?"}`; }
function ruleRow(r) {
  const st = ruleState(r);
  const detalle = r.rule_type === "schedule"
    ? `${daysText(parseDays(r.days_of_week))} · ${franjaTexto(r.schedule_start, r.schedule_end)}`
    : r.rule_type === "block" ? "Bloqueo permanente hasta borrar la regla" : r.rule_type;
  return `<div class="rule">
    <span class="rule-ico${st.cls === "on" ? " on" : ""}">${icon(r.rule_type === "schedule" ? "clock" : "ban")}</span>
    <div class="rule-main"><b>${esc(ruleTargetLabel(r))}</b><span>${esc(detalle)}</span>
      <span class="rule-state ${st.cls}">${esc(st.text)}</span>${st.note ? `
      <span class="rule-note">${esc(st.note)}</span>` : ""}</div>
    <div class="btn-row">${r.rule_type === "schedule" ? `<button type="button" class="btn btn-sm" data-edit-rule="${r.id}">Editar</button>` : ""}
      <button type="button" class="btn btn-sm" data-pause-rule="${r.id}">${r.active === false ? "Reanudar" : "Pausar"}</button>
      <button type="button" class="btn btn-sm" data-del-rule="${r.id}">Borrar</button></div>
  </div>`;
}
async function patchRule(id, cambios, avisar) {
  try {
    const r = await api(`/api/rules/${id}`, { method: "PATCH", body: JSON.stringify(cambios) });
    const aviso = avisar(r || {});
    toast(aviso.text, aviso.kind);
    await Promise.all([loadDevices(), loadRules(), loadStatus()]);
    return r;
  } catch (e) { toast("No se pudo cambiar la regla: " + e.message, "bad"); return null; }
}
function pauseRule(id) {
  const r = state.rules.find((x) => x.id === id);
  if (!r) return null;
  const parar = r.active !== false;
  return patchRule(id, { active: !parar }, (nueva) => (parar ? rulePausedNotice(r, nueva.enforcement)
    : ruleCreatedNotice(nueva, nueva.enforcement, r.rule_type === "schedule" ? "Horario reanudado" : "Regla reanudada")));
}
/* Pausar ESTA regla no devuelve internet si otra sigue cortando al mismo equipo. */
function rulePausedNotice(rule, enforcement) {
  const activos = (enforcement && enforcement.active_device_ids) || [];
  const targets = ruleTargets(rule);
  const siguen = targets.filter((d) => activos.includes(d.id)).length;
  const quien = ruleTargetLabel(rule);
  // Otro horario suyo que cortará más tarde: decir «tiene internet» lo escondía.
  const otra = state.rules.find((o) => o.id !== rule.id && o.active !== false && o.rule_type === "schedule" &&
    ruleTargets(o).some((d) => targets.includes(d)));
  if (!siguen && otra) {
    return { text: `${quien}: regla en pausa, pero otro horario ${targets.length > 1 ? "corta a alguno" : "lo corta"} ${daysText(parseDays(otra.days_of_week))}, ${franjaTexto(otra.schedule_start, otra.schedule_end)}`, kind: "warn" };
  }
  if (!siguen) return { text: `${quien}: regla en pausa, ${targets.length > 1 ? "tienen" : "tiene"} internet`, kind: "good" };
  return { text: targets.length > 1 ? `${quien}: regla en pausa, pero ${siguen} de ${targets.length} siguen sin internet por otra regla`
    : `${quien}: regla en pausa, pero sigue sin internet por otra regla`, kind: "warn" };
}
/* Editar un horario reutiliza el formulario de crear, con el equipo fijo. */
function editRule(id) {
  const r = state.rules.find((x) => x.id === id);
  if (!r || r.rule_type !== "schedule") return;
  state.editingRule = id;
  populateRuleTargets();
  $("#rule-target").value = ruleTargetValue(r);
  $('input[name="rule-mode"][value="schedule"]').checked = true;
  $("#rule-start").value = r.schedule_start || "";
  $("#rule-end").value = r.schedule_end || "";
  const dias = parseDays(r.days_of_week);
  $$(".dow").forEach((c) => { c.checked = !dias.length || dias.includes(Number(c.value)); });
  onRuleFormChange();
  $("#rf-title").scrollIntoView({ block: "center" });
  $("#rule-start").focus({ preventScroll: true });
}
function stopEditRule() { state.editingRule = null; onRuleFormChange(); }
function renderRulesView() {
  if (state.view !== "reglas") return;
  $("#rule-count").textContent = state.rules.length || "";
  paint($("#rule-list"), state.rules.length ? state.rules.map(ruleRow).join("")
    : `<div class="empty" style="margin:18px;border-style:dashed"><b>Todavía no hay reglas</b>
       <p>Cada regla aparecerá aquí con su estado en vivo: bloqueando ahora, próxima activación o en espera.</p></div>`);
  renderRulePreview();
  renderCalendar();
}
function renderCalendar() {
  const now = new Date();
  const today = (now.getDay() + 6) % 7;
  const bands = Array.from({ length: 7 }, () => []);
  state.rules.filter((r) => r.rule_type === "schedule" && r.active !== false && r.id !== state.editingRule).forEach((r) => {
    const days = parseDays(r.days_of_week);
    // Mismo criterio que la lista: "activa" solo si el corte está aplicado; en
    // franja y sin aplicar se pinta aparte y el motivo va en el title.
    const st = ruleState(r);
    const cls = st.blocking ? "active" : st.stalled ? "pend" : "";
    const estado = st.blocking ? " — bloqueando ahora"
      : st.stalled ? ` — en horario, sin bloquear${st.note ? `: ${st.note}` : ""}` : "";
    for (let day = 0; day < 7; day++) {
      if (days.length && !days.includes(day)) continue;
      timeBands(r.schedule_start, r.schedule_end).forEach(([a, b, spill]) => {
        // La parte de madrugada de una franja nocturna cae en el día SIGUIENTE.
        const col = spill ? (day + 1) % 7 : day;
        const label = `${ruleTargetLabel(r)}${spill ? ` · hasta ${r.schedule_end}` : ` · ${r.schedule_start}`}`;
        bands[col].push({ a, b, label, tip: label + estado, cls });
      });
    }
  });
  const dr = draftRule();
  if (dr.mode === "schedule" && dr.target && dr.start && dr.end && dr.days.length) {
    const label = dr.target.startsWith("group:") ? dr.target.slice(6) : (state.byId.get(Number(dr.target.slice(4))) || {}).display_name || "";
    dr.days.forEach((day) => {
      timeBands(dr.start, dr.end).forEach(([a, b, spill]) => {
        const col = spill ? (day + 1) % 7 : day;
        bands[col].push({ a, b, label: `${label}${spill ? ` · hasta ${dr.end}` : ` · ${dr.start}`}`, cls: "draft" });
      });
    });
  }
  const H = 432;
  const axis = [0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => `<span style="top:${(h / 24) * H}px">${String(h).padStart(2, "0")}:00</span>`).join("");
  const nowTop = ((now.getHours() * 60 + now.getMinutes()) / 1440) * 100;
  paint($("#calendar"), `<span></span>${DOW.map((d, i) => `<span class="wk-h${i === today ? " today" : ""}">${d}</span>`).join("")}
    <div class="wk-axis">${axis}</div>
    ${bands.map((list, i) => `<div class="wk-col">${list.map((b) => `<div class="wk-band ${b.cls}" style="top:${(b.a / 1440) * 100}%;height:${Math.max(((b.b - b.a) / 1440) * 100, 1.2)}%"
      title="${esc(b.tip || b.label)}">${(b.b - b.a) >= 90 ? esc(b.label) : ""}</div>`).join("")}${i === today ? `<div class="wk-now" style="top:${nowTop.toFixed(2)}%"></div>` : ""}</div>`).join("")}`);
  const schedules = state.rules.filter((r) => r.rule_type === "schedule").length;
  $("#calendar").setAttribute("aria-label", schedules ? `Semana con ${plural(schedules, "horario", "horarios")} de bloqueo` : "Semana sin horarios de bloqueo");
}
/* Aviso tras crear una regla: qué pasó con ESA regla. Antes se mostraba el
   resumen global del servidor, y al crear un horario fuera de su franja salía
   "No hay reglas de bloqueo activas." justo después de crearla. */
function ruleCreatedNotice(created, enforcement, hecho) {
  const rule = created || {};
  const enf = enforcement || {};
  const esHorario = rule.rule_type === "schedule";
  hecho = hecho || (esHorario ? "Horario creado" : "Regla creada");
  if (rule.id == null || !enf.status) return { text: `${hecho}.`, kind: "good" };
  const motivo = pendingReasonText(rule, enf);
  const targets = ruleTargets(rule);
  const activos = Array.isArray(enf.active_device_ids) ? enf.active_device_ids : [];
  let aplicados = targets.filter((d) => activos.includes(d.id)).length;
  if (esHorario) {
    const sch = Array.isArray(enf.schedules) ? enf.schedules.find((s) => s.rule_id === rule.id) : null;
    if (!sch) return { text: `${hecho}.`, kind: "good" };
    if (!sch.currently_blocking && porQueNoCorta()) {
      return { text: `${hecho}, pero no cortará nada todavía. ${porQueNoCorta()}`, kind: "warn" };
    }
    if (!sch.currently_blocking) {
      const next = sch.next_change_at && sch.next_change_blocks !== false ? toDate(sch.next_change_at) : null;
      return { text: next ? `${hecho}. Empieza ${esHoy(next) ? "hoy" : `el ${DOW_LARGO[(next.getDay() + 6) % 7]}`} a las ${FMT_HORA.format(next)}.`
        : `${hecho}.`, kind: "good" };
    }
    if (Array.isArray(sch.applied_device_ids)) aplicados = sch.applied_device_ids.length;
    const total = Math.max(targets.length, aplicados);
    if (aplicados && aplicados >= total) return { text: `${hecho}: ya está bloqueando.`, kind: "good" };
    if (aplicados) return { text: `${hecho}: bloqueando ${aplicados} de ${total}.${motivo ? ` ${motivo}` : ""}`, kind: "warn" };
    return { text: `${hecho}, pero ahora no se está bloqueando${motivo ? `: ${motivo}` : "."}`, kind: "warn" };
  }
  if (aplicados && aplicados >= targets.length) {
    return { text: aplicados > 1 ? `Internet bloqueado para ${aplicados} equipos.` : "Internet bloqueado.", kind: "good" };
  }
  if (aplicados) return { text: `Bloqueando ${aplicados} de ${targets.length}.${motivo ? ` ${motivo}` : ""}`, kind: "warn" };
  return { text: `La regla quedó guardada, pero no se aplicó${motivo ? `: ${motivo}` : "."}`, kind: "warn" };
}
async function createRule(ev) {
  ev.preventDefault();
  const r = draftRule();
  if (!r.target) { toast("Elige un equipo o un grupo", "warn"); $("#rule-target").focus(); return; }
  const body = { rule_type: r.mode === "block" ? "block" : "schedule" };
  if (r.target.startsWith("group:")) body.device_group = r.target.slice(6);
  else body.device_id = Number(r.target.slice(4));
  if (r.mode === "schedule") {
    if (!r.days.length) { toast("Elige al menos un día", "warn"); return; }
    if (!r.start || !r.end) { toast("Indica la hora de inicio y de fin", "warn"); return; }
    if (r.start === r.end && !await dialogo({
      titulo: "¿Cortar el día entero?", confirmar: "Cortar todo el día", peligro: true,
      texto: `«Desde» y «Hasta» son la misma hora (${r.start}): ${ruleTargetLabel(body)} se quedará sin internet las 24 horas, ${daysText(r.days)}.\n\nSi no es lo que quieres, cancela y cambia una de las dos horas.`,
    })) return;
    body.schedule_start = r.start;
    body.schedule_end = r.end;
    body.days_of_week = r.days.join(",");
    if (state.editingRule != null) {
      const { schedule_start, schedule_end, days_of_week } = body;
      const hecha = await patchRule(state.editingRule, { schedule_start, schedule_end, days_of_week },
        (nueva) => ruleCreatedNotice(nueva, nueva.enforcement, "Horario cambiado"));
      if (hecha) stopEditRule();
      return;
    }
  } else {
    const ok = await dialogo({ titulo: "¿Bloquear internet ahora?", texto: $("#rule-preview").textContent.trim() + avisoNoCorta(), confirmar: "Bloquear", peligro: true });
    if (!ok) return;
  }
  const btn = $("#rule-submit");
  btn.disabled = true;
  try {
    const created = await api("/api/rules", { method: "POST", body: JSON.stringify(body) });
    const aviso = ruleCreatedNotice(created, created && created.enforcement);
    toast(aviso.text, aviso.kind);
    $("#rule-target").value = "";      // otra pulsación no debe crear la misma regla
    onRuleFormChange();
    await Promise.all([loadDevices(), loadRules(), loadStatus()]);
  } catch (e) {
    if (e.status === 409) toast(e.message, "warn");
    else toast("No se pudo crear la regla: " + e.message, "bad");
  }
  finally { btn.disabled = false; }
}
async function deleteRule(id) {
  const r = state.rules.find((x) => x.id === id);
  const ok = await dialogo({ titulo: "¿Borrar la regla?", texto: r ? `${ruleTargetLabel(r)}. Si estaba bloqueando, la conexión se restaura al momento.` : "", confirmar: "Borrar", peligro: true });
  if (!ok) return;
  try {
    await api(`/api/rules/${id}`, { method: "DELETE" });
    if (state.editingRule === id) stopEditRule();
    toast("Regla borrada; conexión restaurada si no hay otro bloqueo", "good");
    await Promise.all([loadDevices(), loadRules(), loadStatus()]);
  } catch (e) { toast("No se pudo borrar: " + e.message, "bad"); }
}

/* ===================================== ANÁLISIS ===================================== */
function renderInsights() {
  if (state.view !== "analisis") return;
  renderVirtual();
  renderQueVio();
  const devs = state.devices;
  const useful = devs.filter((d) => d.detected_name || d.detected_type || d.detected_model || d.custom_name).length;
  $("#ins-identified").textContent = useful;
  $("#ins-identified-of").textContent = devs.length ? `de ${devs.length}` : "";
  $("#ins-high").textContent = devs.filter((d) => Number(d.identity_confidence || 0) >= 85).length;
  $("#ins-unknown").textContent = devs.filter(SEGMENTS.unknown).length;
  const sums = (state.health && state.health.summaries) || [];
  const lat = median(sums.map((s) => s.avg_latency_ms));
  $("#ins-latency").textContent = lat == null ? "—" : fmtMs(lat);
  $("#ins-latency-note").textContent = lat == null ? "sin mediciones en 24 h" : `${plural(sums.filter((s) => s.avg_latency_ms != null).length, "equipo", "equipos")} · 24 h`;

  // Salud: cada muestra dice CÓMO se supo que el equipo estaba (ping, TCP a un
  // puerto conocido o solo visto por el escáner). "No responde a ping" no es una
  // avería; lo que importa es el tramo en que no hubo ninguna señal.
  const nombre = (id) => (state.byId.get(id) || {}).display_name || `Equipo #${id}`;
  const parts = (s) => {
    const icmp = Number(s.icmp_response_pct ?? s.availability_pct ?? 0);
    const tcp = Number(s.tcp_confirmed_pct ?? 0);
    const silent = Number(s.silent_present_pct ?? 0);
    return { icmp, tcp, silent, fail: Math.max(0, Math.round((100 - icmp - tcp - silent) * 10) / 10) };
  };
  const ordenadas = [...sums].sort((a, b) => parts(b).fail - parts(a).fail ||
    Number(b.avg_latency_ms || 0) - Number(a.avg_latency_ms || 0));
  $("#health-meta").textContent = sums.length ? `${plural(sums.length, "equipo medido", "equipos medidos")} · problemas primero` : "";
  const fila = (s) => {
    const d = state.byId.get(s.device_id);
    const p = parts(s);
    const seg = (w, cls) => (w > 0 ? `<i class="${cls}" style="width:${w}%"></i>` : "");
    const desc = `${s.samples ?? 0} muestras · ping ${FMT_NUM1.format(p.icmp)} % · TCP ${FMT_NUM1.format(p.tcp)} % · en la red sin responder ${FMT_NUM1.format(p.silent)} % · sin respuesta ${FMT_NUM1.format(p.fail)} %`;
    return `<tr title="${esc(s.health_note ? `${s.health_note} (${desc})` : desc)}">
      <td><button type="button" class="name-btn" data-dev="${s.device_id}"><b>${esc(nombre(s.device_id))}</b><span class="mono">${esc(d ? d.ip || "" : "")}</span></button></td>
      <td><div class="hstack" role="img" aria-label="${esc(desc)}">${seg(p.icmp, "h-icmp")}${seg(p.tcp, "h-tcp")}${seg(p.silent, "h-silent")}${seg(p.fail, "h-fail")}</div></td>
      <td class="num${p.fail ? "" : " dim"}">${p.fail ? `${esc(FMT_NUM1.format(p.fail))} %` : "0 %"}</td>
      <td class="num${s.avg_latency_ms == null ? " dim" : ""}" title="${s.max_latency_ms != null ? `Máxima ${esc(fmtMs(s.max_latency_ms))}` : ""}">${esc(fmtMs(s.avg_latency_ms))}</td>
    </tr>`;
  };
  const html = ordenadas.length ? `<div class="table-scroll"><table class="htable"><thead><tr><th scope="col">Equipo</th>
      <th scope="col">Cómo respondió</th><th scope="col" class="num">Sin respuesta</th>
      <th scope="col" class="num">Latencia media</th></tr></thead>
      <tbody>${ordenadas.slice(0, 14).map(fila).join("")}</tbody></table></div>
    <div class="h-legend"><span><i class="h-icmp"></i>Ping</span><span><i class="h-tcp"></i>Confirmado por TCP</span>
      <span><i class="h-silent"></i>En la red, sin responder</span><span><i class="h-fail"></i>Sin respuesta</span>
      ${ordenadas.length > 14 ? `<span class="muted">· y ${ordenadas.length - 14} más${ordenadas.slice(14).some((s) => parts(s).fail) ? ", algunos también con fallos" : ", sin fallos"}</span>` : ""}</div>`
    : `<div class="panel-body"><p class="muted">Sin mediciones en las últimas 24 h. Pulsa “Medir salud ahora”.</p></div>`;
  paint($("#health-ranking"), html);

  renderPresenceRanking();

  // Tipos
  const counts = {};
  devs.forEach((d) => { const b = typeBucket(d); counts[b] = (counts[b] || 0) + 1; });
  const tipos = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const maxT = Math.max(1, ...tipos.map((t) => t[1]));
  paint($("#type-bars"), tipos.map(([k, n]) => `<li><button type="button" class="bar" data-type="${esc(k)}" title="Ver ${esc(BUCKET_LABEL[k] || k)}">
    <span>${esc(BUCKET_LABEL[k] || k)}</span><div><i class="${k === "unknown" ? "dim" : ""}" style="width:${(n / maxT) * 100}%"></i></div><b>${n}</b></button></li>`).join("")
    || `<li class="muted">Sin equipos todavía.</li>`);

  // Fabricantes, a partir del inventario ya cargado (sin otra petición).
  const vend = new Map();
  devs.forEach((d) => { const m = makerOf(d) || "Sin dato"; vend.set(m, (vend.get(m) || 0) + 1); });
  const vs = [...vend.entries()].sort((a, b) => b[1] - a[1]);
  const top = vs.slice(0, 7);
  const resto = vs.slice(7).reduce((s, [, n]) => s + n, 0);
  if (resto) top.push([`Otros ${vs.length - 7}`, resto]);
  const maxV = Math.max(1, ...top.map((t) => t[1]));
  paint($("#vendor-bars"), top.map(([k, n]) => {
    const clickable = !/^Otros \d/.test(k) && k !== "Sin dato";
    const inner = `<span>${esc(k)}</span><div><i class="${k === "MAC privada" || k === "Sin dato" ? "dim" : ""}" style="width:${(n / maxV) * 100}%"></i></div><b>${n}</b>`;
    return clickable ? `<li><button type="button" class="bar" data-vendor="${esc(k)}" title="Ver los equipos de ${esc(k)}">${inner}</button></li>` : `<li class="bar">${inner}</li>`;
  }).join("") || `<li class="muted">Sin equipos todavía.</li>`);

  // Ancho de banda: se dice la verdad cuando el router no da el dato.
  const router = state.router || {};
  if (router.per_device_bandwidth && (router.top_consumers || []).length) {
    paint($("#bandwidth-ranking"), router.top_consumers.map((item) => `<div class="rank">
      <span>${esc(item.name || item.ip)}</span><span class="tnum">↓ ${esc(item.download_mbps)} Mbps</span><span class="tnum">↑ ${esc(item.upload_mbps)} Mbps</span></div>`).join(""));
  } else {
    paint($("#bandwidth-ranking"), `<div class="truth"><span class="t-ico">${icon("chart")}</span><div>
      <b>Sin datos por equipo</b>
      <p>${esc(router.reason || "El router debe entregar contadores por cliente mediante una interfaz autenticada.")}
      Windows no ve el tráfico que el router conmuta entre otros equipos, así que esta cifra solo puede venir del router.</p>
      <a href="#ajustes" data-go="settings:aj-router">Conectar el router en Ajustes</a></div></div>`);
  }
  // Router
  const rows = [];
  if (router.router_ip) rows.push(["IP", `<span class="mono">${esc(router.router_ip)}</span>`]);
  if (router.manufacturer || router.model) rows.push(["Equipo", esc([router.manufacturer, router.model].filter(Boolean).join(" "))]);
  else if (router.router_ip) {
    const gw = devs.find((d) => d.ip === router.router_ip);
    if (gw) rows.push(["Equipo", esc(gw.display_name + (makerOf(gw) ? ` · ${makerOf(gw)}` : ""))]);
  }
  if (router.provider_profile) rows.push(["Perfil del operador", esc(router.provider_profile)]);
  if (router.firmware_ui) rows.push(["Interfaz", esc(router.firmware_ui)]);
  if (router.connection) rows.push(["Conectado por", esc(router.connection)]);
  paint($("#router-details"), rows.length ? rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")
    : `<dt>Estado</dt><dd>${esc(router.reason || "Gateway no detectado")}</dd>`);
  const link = $("#router-admin-link");
  link.hidden = !router.admin_url;
  if (router.admin_url) link.href = router.admin_url;
}

async function identifyAll() {
  const b = $("#identify-all-btn");
  b.classList.add("is-busy"); b.disabled = true;
  toast("Identificando toda la red; puede tardar un poco…", "");
  try {
    const r = await api("/api/network/identify", { method: "POST" });
    toast(r.message || "Identificación completada", "good");
    await loadDevices();
  } catch (e) { toast("No se pudo identificar la red: " + e.message, "bad"); }
  finally { b.classList.remove("is-busy"); b.disabled = false; }
}
async function refreshHealth() {
  const b = $("#health-all-btn");
  b.disabled = true;
  try {
    const r = await api("/api/network/health/refresh", { method: "POST" });
    toast(`Salud medida en ${plural(r.measured || 0, "equipo", "equipos")}`, "good");
    await Promise.all([loadDevices(), loadInsights(false)]);
  } catch (e) { toast("No se pudo medir la salud: " + e.message, "bad"); }
  finally { b.disabled = false; }
}

/* ===================================== AJUSTES ===================================== */
async function loadRoutedInterface() {
  const select = $("#routed-interface-select");
  const box = $("#routed-interface-status");
  try {
    const r = await api("/api/network/routed-interface");
    const current = String(r.interface_preference || "auto");
    const recommended = (r.interfaces || []).find((i) => i.recommended);
    paint(select, `<option value="auto">${esc(recommended ? `Automático (recomendado) — ${recommended.name} · ${recommended.local_ip}` : "Automático (recomendado)")}</option>` +
      (r.interfaces || []).map((i) => `<option value="${i.index}">${esc(i.name)} (IF ${i.index}) · ${esc(i.local_ip)} · ${i.is_virtual ? "VPN/virtual" : "física"}${i.recommended ? " · recomendada" : ""}</option>`).join(""));
    select.value = [...select.options].some((o) => o.value === current) ? current : "auto";
    const route = (r.routes || [])[0];
    if (!r.enabled) { box.textContent = "No hay redes enrutadas configuradas (routed_subnets en config.ini)."; box.className = "status-line"; }
    else if (route && route.installed) {
      box.textContent = `Activa: ${route.cidr} vía ${route.gateway} · ${route.interface_name || "interfaz"} (IF ${route.interface_index}) · ${route.interface_ip}`;
      box.className = "status-line good";
    } else { box.textContent = `Ruta no disponible: ${(route && route.error) || "sin interfaz compatible"}`; box.className = "status-line bad"; }
  } catch (e) { box.textContent = "No se pudo leer la ruta: " + e.message; box.className = "status-line bad"; }
}
async function saveRoutedInterface(ev) {
  ev.preventDefault();
  const b = $("#routed-interface-apply");
  b.disabled = true;
  try {
    const r = await api("/api/network/routed-interface", { method: "PUT", body: JSON.stringify({ interface: $("#routed-interface-select").value || "auto" }) });
    const route = (r.routes || [])[0];
    if (r.enabled && (!route || !route.installed)) throw new Error((route && route.error) || "la ruta no pudo instalarse");
    toast(route ? `Ruta aplicada por ${route.interface_name} (IF ${route.interface_index})` : "Preferencia guardada", "good");
    await Promise.all([loadRoutedInterface(), loadDevices(), loadStatus()]);
  } catch (e) { toast("No se pudo cambiar la ruta: " + e.message, "bad"); await loadRoutedInterface(); }
  finally { b.disabled = false; }
}
function renderRouterIntegration() {
  const router = state.router || {};
  const integ = router.integration || {};
  if (document.activeElement !== $("#ri-url")) $("#ri-url").value = integ.base_url || router.admin_url || "";
  if (document.activeElement !== $("#ri-user")) $("#ri-user").value = integ.username || "";
  const st = $("#ri-status");
  if (integ.running) { st.textContent = "Sincronizando la lista del router…"; st.className = "status-line"; }
  else if (integ.last_error) { st.textContent = `Último intento: ${integ.last_error}`; st.className = "status-line bad"; }
  else if (integ.last_report) {
    const r = integ.last_report;
    st.textContent = `${r.read || 0} clientes leídos · ${r.matched_by_mac || 0} vinculados por MAC · ${r.with_names || 0} con nombre`;
    st.className = "status-line good";
  } else if (integ.configured) {
    st.textContent = integ.password_in_memory ? "Configurada; la contraseña vive solo hasta cerrar la aplicación." : "Configurada; escribe la contraseña para sincronizar.";
    st.className = "status-line";
  } else { st.textContent = "Sin configurar."; st.className = "status-line"; }
}
async function syncRouterIdentity(ev) {
  ev.preventDefault();
  const body = { base_url: $("#ri-url").value.trim(), username: $("#ri-user").value.trim(), password: $("#ri-password").value };
  if (!body.base_url || !body.username || !body.password) { toast("Completa la dirección, el usuario y la contraseña del router.", "warn"); return; }
  const b = $("#ri-sync");
  b.disabled = true;
  try {
    const r = await api("/api/network/router/integration/sync", { method: "POST", body: JSON.stringify(body) });
    toast(`Router: ${r.matched_by_mac || 0} de ${r.read || 0} clientes vinculados por MAC`, "good");
    await Promise.all([loadDevices(), loadInsights(true)]);
  } catch (e) { toast("No se pudo sincronizar: " + e.message, "bad"); await loadInsights(false); }
  finally { $("#ri-password").value = ""; b.disabled = false; renderRouterIntegration(); }
}
async function forgetRouterIdentity() {
  try {
    await api("/api/network/router/integration", { method: "DELETE" });
    $("#ri-password").value = "";
    $("#ri-user").value = "";
    toast("Integración del router olvidada", "good");
    await loadInsights(false);
    renderRouterIntegration();
  } catch (e) { toast("No se pudo olvidar la integración: " + e.message, "bad"); }
}
/* ---------------- importar nombres, grupos y notas desde CSV ---------------- */
const IMPORT_MAX_BYTES = 1000000;   // el mismo límite que el servidor
const IMPORT_CAMPOS = { custom_name: "Nombre", device_group: "Grupo", notes: "Notas", owner: "De quién es",
  trust: "¿Lo conoces?", custom_type: "Tipo" };
let importPendiente = null;          // base64 del archivo en vista previa
let importHuella = null;             // preview_id de esa vista previa
let importArchivo = "";

function leerBase64(file) {
  return new Promise((resolve, reject) => {
    const lector = new FileReader();
    lector.onload = () => {
      const url = String(lector.result || "");
      resolve(url.slice(url.indexOf(",") + 1));
    };
    lector.onerror = () => reject(new Error("No se pudo leer el archivo."));
    lector.readAsDataURL(file);
  });
}
function importMostrar(html) {
  paint($("#import-preview"), html || "");
}
/* Al cerrar la vista previa, el botón que tenía el foco desaparece: el foco
   vuelve a "Elegir archivo" en vez de perderse en el <body>. */
function importCerrar() {
  importPendiente = null; importHuella = null;
  importMostrar("");
  $("#import-btn").focus();
}
function importVista(r) {
  importPendiente = r.changes.length ? importPendiente : null;
  importHuella = r.preview_id || null;
  importMostrar(importInforme(r, importArchivo));
}
function importCorto(texto) {
  const t = String(texto || "");
  return t.length > 160 ? `${t.slice(0, 160)}…` : t;
}
function importInforme(r, archivo) {
  const n = r.changes.length;
  const campos = r.changes.reduce((s, c) => s + Object.keys(c.fields).length, 0);
  const sep = { ";": "punto y coma", ",": "comas", "\t": "tabuladores" }[r.delimiter] || r.delimiter;
  const partes = [
    n ? `<b>${plural(n, "equipo cambia", "equipos cambian")}</b>` : "<b>Sin cambios</b>",
    plural(r.unchanged, "igual", "iguales"),
  ];
  if (r.not_found.length) partes.push(plural(r.not_found.length, "fila sin equipo", "filas sin equipo"));
  if (r.errors.length) partes.push(plural(r.errors.length, "fila con errores", "filas con errores"));
  const alterados = r.excel_altered || [];
  if (alterados.length) partes.push(plural(alterados.length, "valor que Excel alteró", "valores que Excel alteró"));
  const filas = r.changes.flatMap((c) => Object.entries(c.fields).map(([campo, v], i) => `<tr>
      <td>${i ? "" : `${esc(c.name)}<span class="dim mono"> ${esc(c.mac || "")}</span>`}</td>
      <td>${esc(IMPORT_CAMPOS[campo] || campo)}</td>
      <td class="dim imp-txt">${v.before ? esc(importCorto(v.before)) : "<i>vacío</i>"}</td>
      <td class="imp-txt">${v.after ? esc(importCorto(v.after)) : "<i>se quita</i>"}</td></tr>`)).join("");
  const lista = (items, texto) => (items.length ? `<details class="imp-det"><summary>${esc(texto)}</summary><ul>${
    items.slice(0, 200).map((x) => `<li>Fila ${esc(x.row)}: ${esc(x.reason || x.key)}</li>`).join("")}${
    items.length > 200 ? `<li>… y ${items.length - 200} más</li>` : ""}</ul></details>` : "");
  return `<p class="imp-sum">${partes.join(" · ")}</p>
    <p class="status-line">${esc(archivo)} · ${plural(r.rows, "fila", "filas")} · separado por ${esc(sep)} · ${esc(r.encoding)} ·
      cruce por ${r.key === "mac" ? "MAC" : "id"} · columnas: ${esc(r.columns.map((c) => (IMPORT_CAMPOS[c] || c).toLowerCase()).join(", "))}</p>
    ${n ? `<div class="table-scroll"><table class="htable imp-table"><thead><tr><th scope="col">Equipo</th><th scope="col">Campo</th>
      <th scope="col">Ahora</th><th scope="col">Quedará</th></tr></thead><tbody>${filas}</tbody></table></div>` : ""}
    ${lista(r.not_found, plural(r.not_found.length, "fila no coincide con ningún equipo", "filas no coinciden con ningún equipo"))}
    ${lista(r.errors, plural(r.errors.length, "fila no se puede usar", "filas no se pueden usar"))}
    ${lista(alterados.map((x) => ({ row: x.row, reason: `${(IMPORT_CAMPOS[x.field] || x.field).toLowerCase()} «${
      importCorto(x.before)}» quedó como «${importCorto(x.after)}» al guardar en Excel; se deja como estaba` })),
      plural(alterados.length, "valor que Excel cambió al guardar y no se importa", "valores que Excel cambió al guardar y no se importan"))}
    <div class="btn-row">${n ? `<button type="button" class="btn btn-primary" data-import="apply"><span>Aplicar ${
      plural(campos, "cambio", "cambios")}</span></button>` : ""}
      <button type="button" class="btn" data-import="cancel">${n ? "Descartar" : "Cerrar"}</button></div>`;
}
async function importElegir(ev) {
  const input = ev.target;
  const file = input.files && input.files[0];
  input.value = "";                  // así volver a elegir el mismo archivo también avisa
  if (!file) return;
  importPendiente = null;
  if (!file.size) { importMostrar(`<p class="status-line bad">El archivo está vacío.</p>`); return; }
  if (file.size > IMPORT_MAX_BYTES) {
    importMostrar(`<p class="status-line bad">El archivo pesa más de 1 MB; la exportación de dispositivos ocupa mucho menos. ¿Es el archivo correcto?</p>`);
    return;
  }
  const btn = $("#import-btn");
  btn.classList.add("is-busy"); btn.disabled = true;
  try {
    const contenido = await leerBase64(file);
    const r = await api("/api/import/labels", { method: "POST", body: JSON.stringify({ content_b64: contenido, apply: false }) });
    importPendiente = contenido;
    importArchivo = file.name;
    importVista(r);
  } catch (e) {
    importMostrar(`<p class="status-line bad">${esc(e.message)}</p>`);
  } finally { btn.classList.remove("is-busy"); btn.disabled = false; }
}
async function importAplicar(btn) {
  if (!importPendiente) return;
  const contenido = importPendiente;
  const elegir = $("#import-btn");
  btn.classList.add("is-busy"); btn.disabled = true;
  elegir.disabled = true;             // otro archivo a mitad de aplicar se confundiría con este
  try {
    // `expected`: solo se aplica lo que enseñó la vista previa.
    const r = await api("/api/import/labels", { method: "POST",
      body: JSON.stringify({ content_b64: contenido, apply: true, expected: importHuella }) });
    elegir.disabled = false;
    if (importPendiente === contenido) importCerrar();
    toast(r.message, "good");
    await loadDevices();
    if (state.drawerId != null) renderDrawerResumen();
  } catch (e) {
    elegir.disabled = false;
    if (e.status === 409 && e.detail && e.detail.report) {
      // El inventario cambió desde la vista previa: se enseña la nueva.
      importVista(e.detail.report);
      toast(e.message, "warn");
      return;
    }
    toast("No se pudo importar: " + e.message, "bad");
    btn.classList.remove("is-busy"); btn.disabled = false;
  }
}

/* ------------------------- copias de seguridad ------------------------- */
function pintarBackup(r) {
  const t = $("#backup-text");
  $("#backup-btn").hidden = !r.enabled;
  if (!r.enabled) {
    t.textContent = "Desactivadas: backup_keep = 0 en config.ini.";
    t.className = "status-line";
    return;
  }
  const ultima = r.last
    ? `Última: ${cuando(r.last.at)} (${FMT_NUM1.format(r.last.size / 1048576)} MB)`
    : "Todavía no hay ninguna: la primera se hace a los pocos minutos de abrir la aplicación";
  t.textContent = `${ultima} · ${r.count} de ${plural(r.keep, "diaria", "diarias")} · en ${r.directory}${
    r.last_error ? ` · Último fallo: ${r.last_error}` : ""}`;
  t.className = "status-line" + (r.last_error ? " bad" : "");
}
async function loadBackup() {
  try { pintarBackup(await api("/api/backup")); }
  catch (e) { $("#backup-text").textContent = "No se pudo leer el estado de las copias."; }
}
async function backupAhora() {
  const b = $("#backup-btn");
  b.classList.add("is-busy"); b.disabled = true;
  try {
    pintarBackup(await api("/api/backup", { method: "POST" }));
    toast("Copia de seguridad hecha", "good");
  } catch (e) {
    toast("No se pudo hacer la copia: " + e.message, "bad");
    void loadBackup();
  } finally { b.classList.remove("is-busy"); b.disabled = false; }
}

/* ---------------------------- olvidar equipos ---------------------------- */
function huellaTexto(t) {
  const partes = [];
  if (t.events) partes.push(plural(t.events, "evento de conexión", "eventos de conexión"));
  if (t.presence_days) partes.push(plural(t.presence_days, "día de presencia", "días de presencia"));
  if (t.metrics) partes.push(plural(t.metrics, "medición", "mediciones"));
  return partes.length ? partes.join(", ") : "nada de historial";
}
/* Lo que el diálogo de olvidar dice de la copia previa. Se pregunta al servidor
   antes de abrirlo: con backup_keep = 0 no se hace copia y no se puede prometer. */
async function avisoCopiaPrevia() {
  try {
    const b = await api("/api/backup");
    return b.enabled
      ? "Antes se guarda una copia de seguridad de la base."
      : "Las copias de seguridad están desactivadas (backup_keep = 0): no se hará copia previa y no se podrá recuperar.";
  } catch (e) {
    return "No se pudo comprobar si las copias de seguridad están activadas: puede que no haya copia previa.";
  }
}
async function forgetDevice(id) {
  let r;
  try {
    r = await api("/api/devices/forget", { method: "POST", body: JSON.stringify({ device_ids: [id], apply: false }) });
  } catch (e) { toast("No se pudo comprobar: " + e.message, "bad"); return; }
  const it = (r.devices || [])[0];
  if (!it) { toast("Ese equipo ya no existe.", "warn"); await loadDevices(); return; }
  if (!it.forgettable) {
    await dialogo({ titulo: `No se puede olvidar «${it.name}»`, texto: it.reason, confirmar: "Entendido" });
    return;
  }
  const alertas = it.footprint.alerts
    ? ` ${plural(it.footprint.alerts, "alerta suya se conserva", "alertas suyas se conservan")}, sin equipo.` : "";
  const copia = await avisoCopiaPrevia();
  const ok = await dialogo({
    titulo: `¿Olvidar «${it.name}»?`,
    texto: `Se borrará del inventario con su historial: ${huellaTexto(it.footprint)}.${alertas} ` +
      `Si vuelve a conectarse aparecerá como equipo nuevo. ${copia}`,
    confirmar: "Olvidar", peligro: true,
  });
  if (!ok) return;
  try {
    const hecho = await api("/api/devices/forget", { method: "POST", body: JSON.stringify({ device_ids: [id], apply: true }) });
    if ((hecho.forgotten || []).includes(id)) {
      if (state.drawerId === id) closeDrawer();
      toast(`«${it.name}» olvidado`, "good");
    } else {
      toast(((hecho.devices || [])[0] || {}).reason || hecho.message, "warn");
    }
    await loadDevices();
  } catch (e) { toast("No se pudo olvidar: " + e.message, "bad"); }
}

let staleIds = [];
function staleInforme(r) {
  if (!r.devices.length) return `<p class="status-line">Ningún equipo cumple esas condiciones.</p>`;
  const n = r.forgettable;
  const filas = r.devices.map((d) => `<tr>
      <td>${esc(d.name)}<span class="dim mono"> ${esc(d.mac || "")}</span></td>
      <td class="num">${esc(cuando(d.last_seen))}</td>
      <td>${d.forgettable ? esc(huellaTexto(d.footprint)) : `<span class="dim">${esc(d.reason)}</span>`}</td></tr>`).join("");
  return `<p class="imp-sum"><b>${plural(r.devices.length, "equipo", "equipos")}</b> sin verse desde hace más de ${esc(r.days)} días${
    n < r.devices.length ? ` · ${plural(n, "se puede olvidar", "se pueden olvidar")}` : ""}</p>
    <div class="table-scroll"><table class="htable imp-table"><thead><tr><th scope="col">Equipo</th>
      <th scope="col" class="num">Visto por última vez</th><th scope="col">Se borraría</th></tr></thead><tbody>${filas}</tbody></table></div>
    <div class="btn-row">${n ? `<button type="button" class="btn btn-danger" data-stale="forget"><svg class="ico ico-sm" aria-hidden="true"><use href="#i-trash"/></svg><span>Olvidar ${
      plural(Math.min(n, 500), "equipo", "equipos")}</span></button>` : ""}
      <button type="button" class="btn" data-stale="close">Cerrar</button></div>`;
}
async function staleBuscar() {
  const btn = $("#stale-btn");
  btn.classList.add("is-busy"); btn.disabled = true;
  const q = new URLSearchParams({ days: $("#stale-days").value,
    random_only: $("#stale-random").checked, unlabeled: $("#stale-unlabeled").checked });
  try {
    const r = await api(`/api/devices/stale?${q}`);
    staleIds = r.devices.filter((d) => d.forgettable).map((d) => d.id).slice(0, 500);
    paint($("#stale-result"), staleInforme(r));
  } catch (e) {
    staleIds = [];
    paint($("#stale-result"), `<p class="status-line bad">${esc(e.message)}</p>`);
  } finally { btn.classList.remove("is-busy"); btn.disabled = false; }
}
async function staleOlvidar(btn) {
  const ids = staleIds.slice();
  if (!ids.length) return;
  const copia = await avisoCopiaPrevia();
  const ok = await dialogo({
    titulo: `¿Olvidar ${plural(ids.length, "equipo", "equipos")}?`,
    texto: "Se borrarán del inventario con su historial (conexiones, presencia y mediciones); sus alertas " +
      `se conservan sin equipo. ${copia} Si alguno vuelve a conectarse aparecerá como equipo nuevo.`,
    confirmar: "Olvidar", peligro: true,
  });
  if (!ok) return;
  btn.classList.add("is-busy"); btn.disabled = true;
  try {
    const r = await api("/api/devices/forget", { method: "POST", body: JSON.stringify({ device_ids: ids, apply: true }) });
    toast(r.message, (r.forgotten || []).length ? "good" : "warn");
    await loadDevices();
    void loadDb();
    await staleBuscar();
    $("#stale-btn").focus();
  } catch (e) {
    toast("No se pudo olvidar: " + e.message, "bad");
    btn.classList.remove("is-busy"); btn.disabled = false;
  }
}

/* ---------------------------- estado de la base ---------------------------- */
function mb(bytes) { return `${FMT_NUM1.format((Number(bytes) || 0) / 1048576)} MB`; }
async function loadDb() {
  const t = $("#db-text");
  try {
    const r = await api("/api/maintenance/database");
    const n = r.tables || {};
    const partes = [
      `${mb(r.size)}${r.wal_size ? ` (+${mb(r.wal_size)} pendientes de volcar)` : ""}`,
      `esquema v${r.schema_version}`,
      plural(n.devices || 0, "equipo", "equipos"),
      plural(n.connection_events || 0, "evento", "eventos"),
      plural(n.device_daily || 0, "día-equipo de presencia", "días-equipo de presencia"),
      plural(n.device_metrics || 0, "medición", "mediciones"),
      plural(n.alerts || 0, "alerta", "alertas"),
    ];
    t.textContent = `${partes.join(" · ")} · en ${r.path}`;
  } catch (e) { t.textContent = "No se pudo leer el estado de la base."; }
}
async function dbComprobar() {
  const b = $("#db-check-btn");
  const out = $("#db-check");
  b.classList.add("is-busy"); b.disabled = true;
  out.textContent = "Comprobando…"; out.className = "status-line";
  try {
    const r = await api("/api/maintenance/database/check", { method: "POST" });
    const s = r.seconds < 0.1 ? "menos de 0,1 s" : `${FMT_NUM1.format(r.seconds)} s`;
    out.textContent = r.ok ? `Íntegra: sin problemas (${s}).`
      : `Problemas encontrados (${s}): ${(r.messages || []).join(" · ")}. Restaura una copia de seguridad (pasos arriba).`;
    out.className = "status-line " + (r.ok ? "good" : "bad");
  } catch (e) {
    out.textContent = "No se pudo comprobar: " + e.message; out.className = "status-line bad";
  } finally { b.classList.remove("is-busy"); b.disabled = false; }
}

async function runSpeedtest() {
  const b = $("#speed-btn");
  b.classList.add("is-busy"); b.disabled = true;
  b.querySelector("span").textContent = "Midiendo…";
  try {
    const r = await api("/api/network/speedtest", { method: "POST" });
    $("#speed-result").hidden = false;
    $("#speed-lat").textContent = fmtMs(r.latency_ms);
    $("#speed-down").textContent = `${FMT_NUM1.format(r.download_mbps)} Mbps`;
    $("#speed-up").textContent = `${FMT_NUM1.format(r.upload_mbps)} Mbps`;
    toast(r.truncated ? "Prueba completada (se cortó por tiempo)" : "Prueba de velocidad completada", r.truncated ? "warn" : "good");
  } catch (e) { toast("No se pudo medir la velocidad: " + e.message, "bad"); }
  finally { b.classList.remove("is-busy"); b.disabled = false; b.querySelector("span").textContent = "Medir ahora"; }
}
function defenseMessage(texto, cls) {
  const el = $("#def-msg");
  el.hidden = !texto;
  el.textContent = texto || "";
  el.className = "status-line" + (cls ? ` ${cls}` : "");
}
/* ¿Está fijada (estática) la entrada ARP del gateway? Lo dice el servidor con
   `pinned` y `pinned_mac`. Antes no se sabía ni había forma de quitarla desde la
   aplicación: la entrada sobrevivía al cierre y, al cambiar de router, dejaba
   esta PC sin salida a internet sin pista de por qué. Si el servidor no informa,
   la fila no se enseña: no se afirma "sin fijar" sin saberlo. */
function renderDefensePin(r) {
  const sabe = !!r && typeof r.pinned === "boolean";
  const fijada = sabe && r.pinned;
  $("#def-pin-k").hidden = !sabe;
  const dd = $("#def-pin-state");
  dd.hidden = !sabe;
  if (sabe) {
    paint(dd, fijada
      ? `Fijada (estática)${r.pinned_mac ? ` en <span class="mono">${esc(r.pinned_mac)}</span>` : ""}` +
        `<span class="sub">Windows no acepta otra MAC para el gateway mientras siga fijada. Quítala antes de cambiar de router.</span>`
      : "Sin fijar (dinámica)");
  }
  $("#def-unpin").hidden = !fijada;
  $("#def-pin").hidden = fijada;
}
async function loadDefense(keepMessage) {
  if (keepMessage !== true) defenseMessage("");
  try {
    const r = await api("/api/defense");
    renderDefensePin(r);
    $("#def-gw").textContent = r.gateway || "—";
    $("#def-base").textContent = r.baseline || "—";
    $("#def-cur").textContent = r.current || "—";
    const st = $("#def-state");
    if (r.gateway == null) { st.textContent = "Sin gateway detectado"; st.className = ""; }
    else if (r.spoofed) { st.textContent = "Posible suplantación: la MAC del gateway cambió"; st.className = "bad"; }
    else if (r.self_inflicted || r.current_is_local) { st.textContent = "La MAC observada es de este equipo (no es un ataque)"; st.className = ""; }
    else if (r.pending_confirmation) { st.textContent = "Cambio en observación: se confirma en la próxima lectura"; st.className = ""; }
    else if (!r.baseline) { st.textContent = "Sin referencia todavía: no se pudo leer la dirección del router"; st.className = ""; }
    else if (r.first_run) { st.textContent = "Referencia fijada"; st.className = "good"; }
    else { st.textContent = "Sin anomalías"; st.className = "good"; }
  } catch (e) { toast("No se pudo leer la defensa: " + e.message, "bad"); }
}
async function defenseBaseline() {
  const ok = await dialogo({ titulo: "¿Fijar la MAC actual como referencia?", texto: "Hazlo solo si confías en la red ahora mismo: a partir de aquí, cualquier cambio de la MAC del gateway se avisará.", confirmar: "Fijar referencia" });
  if (!ok) return;
  try { await api("/api/defense/baseline", { method: "POST" }); toast("Referencia ARP actualizada", "good"); void loadDefense(); }
  catch (e) { toast("No se pudo fijar la referencia: " + e.message, "bad"); }
}
async function defensePin() {
  const ok = await dialogo({
    titulo: "¿Fijar la entrada ARP del gateway?",
    texto: "Windows dejará de aceptar cambios en la MAC del gateway, que es lo que hace una suplantación ARP.\n\n" +
      "Si cambias de router, quita antes la fijación: con la entrada apuntando al router antiguo esta PC se queda " +
      "sin salida a internet. Requiere ejecutar la aplicación como administrador.",
    confirmar: "Fijar entrada",
  });
  if (!ok) return;
  try {
    const r = await api("/api/defense/pin", { method: "POST" });
    defenseMessage("");
    toast("Entrada ARP fijada: " + (r.detail || "correcto"), "good");
  } catch (e) {
    // 4xx: el servidor se NEGÓ a fijarla y dice por qué (p. ej. la MAC actual no
    // es la de referencia y fijarla grabaría la del posible atacante). Se enseña
    // su mensaje tal cual; antes se achacaba todo a la falta de administrador.
    const negada = e.status >= 400 && e.status < 500;
    const texto = negada ? e.message : `No se pudo fijar la entrada ARP: ${e.message}`;
    defenseMessage(texto, "bad");
    toast(texto, "bad");
  }
  void loadDefense(true);
}
async function defenseUnpin() {
  const b = $("#def-unpin");
  b.disabled = true;
  try {
    const r = await api("/api/defense/unpin", { method: "POST" });
    defenseMessage("");
    toast((r && r.message) || "Entrada ARP fija retirada", "good");
  } catch (e) {
    const texto = e.status === 404 || e.status === 405
      ? "Este servidor todavía no permite quitar la entrada fija desde el panel."
      : `No se pudo quitar la entrada fija: ${e.message}`;
    defenseMessage(texto, "bad");
    toast(texto, "bad");
  } finally { b.disabled = false; }
  void loadDefense(true);
}
/* Con algo escrito y sin guardar no se rellena el formulario: ir a otra vista y
   volver borraba lo escrito sin avisar. */
let notifSucio = false;
function notifTocado() { notifSucio = true; }
function rellenarNotif(c) {
  $("#n-tg-en").checked = !!(c.telegram && c.telegram.enabled);
  $("#n-tg-chat").value = (c.telegram && c.telegram.chat_id) || "";
  $("#n-ntfy-en").checked = !!(c.ntfy && c.ntfy.enabled);
  $("#n-ntfy-server").value = (c.ntfy && c.ntfy.server) || "https://ntfy.sh";
  $("#n-ntfy-topic").value = (c.ntfy && c.ntfy.topic) || "";
  $("#n-smtp-en").checked = !!(c.email && c.email.enabled);
  $("#n-smtp-host").value = (c.email && c.email.host) || "";
  $("#n-smtp-to").value = (c.email && c.email.to) || "";
  fillNotifEmail(c.email);
}
async function loadNotif() {
  try {
    const r = await api("/api/notifications");
    const c = r.config || {};
    if (!notifSucio) rellenarNotif(c);
    // «Activo» solo si puede avisar de verdad: un Telegram sin token no avisa.
    const falta = r.missing || {};
    state.avisosFalta = falta;
    const estado = (on, configurado, texto, canal) => on && falta[canal] ? { t: `No puede avisar: ${falta[canal].toLowerCase()}`, on: false }
      : on ? { t: `Activo · ${texto}`, on: true } : { t: configurado ? "Configurado, desactivado" : "Sin configurar", on: false };
    const sets = [
      ["#ch-st-tg", estado(c.telegram && c.telegram.enabled, c.telegram && c.telegram.chat_id, `chat ${(c.telegram && c.telegram.chat_id) || ""}`, "telegram")],
      ["#ch-st-ntfy", estado(c.ntfy && c.ntfy.enabled, c.ntfy && c.ntfy.topic, `tópico ${(c.ntfy && c.ntfy.topic) || ""}`, "ntfy")],
      ["#ch-st-smtp", estado(c.email && c.email.enabled, c.email && c.email.host, (c.email && c.email.to) || "correo", "email")],
    ];
    state.hayAvisos = sets.some(([, s]) => s.on);
    sets.forEach(([sel, s]) => { const el = $(sel); el.textContent = s.t; el.classList.toggle("on", s.on); });
  } catch (e) { console.error("notif", e); }
}
/* Lo que el servidor dice tener guardado para el correo. `tls` null = no lo
   informa (servidor anterior al contrato de notificaciones). */
const notifSaved = { tls: null, user: "", from: "", port: "" };
let notifTlsTouched = false;

/* Rellena puerto, usuario, remitente y STARTTLS con lo guardado. Antes no se
   rellenaban: la casilla volvía siempre a su "marcada" de fábrica y cualquier
   guardado posterior (o "Enviar prueba") reactivaba STARTTLS sin avisar, con lo
   que un relé SMTP sin STARTTLS dejaba de recibir los correos. Lo que el
   servidor no envía no se toca: no se inventa un valor ni se borra lo escrito. */
function fillNotifEmail(email) {
  const e = email || {};
  const texto = (v) => (v == null ? "" : String(v));
  if (e.port !== undefined) $("#n-smtp-port").value = texto(e.port);
  if (e.user !== undefined) $("#n-smtp-user").value = texto(e.user);
  if (e.from !== undefined) $("#n-smtp-from").value = texto(e.from);
  notifSaved.port = texto(e.port);
  notifSaved.user = texto(e.user);
  notifSaved.from = texto(e.from);
  notifSaved.tls = typeof e.tls === "boolean" ? e.tls : null;
  if (notifSaved.tls != null) $("#n-smtp-tls").checked = notifSaved.tls;
  notifTlsTouched = false;
}
function smtpPortError(port) {
  if (!port) return "";
  return /^\d{1,5}$/.test(port) && Number(port) >= 1 && Number(port) <= 65535
    ? "" : "El puerto SMTP debe ser un número entre 1 y 65535.";
}
function notifPayload() {
  const body = {
    telegram_enabled: $("#n-tg-en").checked,
    ntfy_enabled: $("#n-ntfy-en").checked,
    ntfy_server: $("#n-ntfy-server").value.trim(),
    ntfy_topic: $("#n-ntfy-topic").value.trim(),
    smtp_enabled: $("#n-smtp-en").checked,
    smtp_host: $("#n-smtp-host").value.trim(),
    smtp_to: $("#n-smtp-to").value.trim(),
  };
  // STARTTLS solo viaja si la casilla refleja lo guardado (el servidor lo dijo)
  // o si el usuario la tocó: nunca el valor de fábrica del formulario.
  if (notifSaved.tls != null || notifTlsTouched) body.smtp_tls = $("#n-smtp-tls").checked;
  // Los secretos solo viajan si se escribieron: no se pisan con vacío.
  const tok = $("#n-tg-token").value.trim(); if (tok) body.telegram_token = tok;
  const chat = $("#n-tg-chat").value.trim(); if (chat) body.telegram_chat_id = chat;
  const pass = $("#n-smtp-pass").value.trim(); if (pass) body.smtp_password = pass;
  // Puerto, usuario y remitente ya se ven rellenos: vaciarlos es pedir que se
  // borren, así que el vacío viaja cuando había un valor guardado (sin nada
  // guardado, un puerto vacío no se envía).
  const port = $("#n-smtp-port").value.trim(); if (port || notifSaved.port) body.smtp_port = port;
  const user = $("#n-smtp-user").value.trim(); if (user || notifSaved.user) body.smtp_user = user;
  const from = $("#n-smtp-from").value.trim(); if (from || notifSaved.from) body.smtp_from = from;
  return body;
}
/* El servidor rechaza (422) un puerto que no sea un número de 1 a 65535; se
   dice antes de enviar y con el campo a la vista. */
function notifPortOk() {
  const campo = $("#n-smtp-port");
  const fallo = smtpPortError(campo.value.trim());
  if (!fallo) return true;
  toast(fallo, "warn");
  const canal = campo.closest("details");
  if (canal) canal.open = true;
  campo.focus();
  return false;
}
async function saveNotif(ev) {
  ev.preventDefault();
  if (!notifPortOk()) return;
  try {
    await api("/api/notifications", { method: "PUT", body: JSON.stringify(notifPayload()) });
    notifSucio = false;
    toast("Notificaciones guardadas", "good");
    $("#n-tg-token").value = ""; $("#n-smtp-pass").value = "";
    void loadNotif();
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}
async function testNotif() {
  if (!notifPortOk()) return;
  try {
    await api("/api/notifications", { method: "PUT", body: JSON.stringify(notifPayload()) });
    // El PUT ya guardó: se relee lo guardado (puerto, usuario, remitente, STARTTLS)
    // para que vaciar esos campos después de una prueba siga borrándolos.
    notifSucio = false;
    await loadNotif();
    const r = await api("/api/notifications/test", { method: "POST" });
    const results = r.results || [];
    const ok = results.filter((x) => x.ok).length;
    const malos = results.filter((x) => !x.ok);
    const CANAL = { telegram: "Telegram", ntfy: "ntfy", email: "Correo" };
    // Un canal activado pero a medio configurar ni se intenta: también es un fallo.
    const fallos = [...malos.map((x) => `${CANAL[x.backend || x.channel || x.name] || "Canal"}: ${x.reason || x.detail || "no se pudo enviar"}`),
      ...Object.entries(state.avisosFalta || {}).map(([c, t]) => `${CANAL[c] || c}: ${t.charAt(0).toLowerCase()}${t.slice(1)}`)];
    if (fallos.length) {
      toast(fallos.join(" · ") + (ok ? ` (${ok === 1 ? "el otro canal sí llegó" : `los otros ${ok} sí llegaron`})` : ""), "bad");
    } else toast(results.length ? `Prueba enviada: ${ok} de ${results.length} canales correctos` : "No hay ningún canal activado", ok ? "good" : "warn");
  } catch (e) { toast("No se pudo enviar la prueba: " + e.message, "bad"); }
}
/* ------------------------- cuenta: cambio de contraseña -------------------------
   Único camino para rotar la credencial del panel o expulsar una sesión abierta
   en otro equipo (el servidor revoca todas al cambiarla). Solo se muestra con la
   autenticación activa. */
const PASSWORD_MIN = 8;   // el mismo mínimo que exige el servidor

/* Comprobación previa del formulario (el servidor vuelve a validarlo todo).
   Devuelve {campo, texto} con el primer problema, o null. No se impide repetir
   la contraseña actual: es la forma de cerrar las demás sesiones sin cambiarla. */
function passwordFormError(actual, nueva, repetida) {
  if (!actual) return { campo: "pw-old", texto: "Escribe la contraseña actual." };
  if (!nueva) return { campo: "pw-new", texto: "Escribe la contraseña nueva." };
  if (nueva.length < PASSWORD_MIN) {
    return { campo: "pw-new", texto: `La contraseña nueva debe tener al menos ${PASSWORD_MIN} caracteres.` };
  }
  if (nueva !== repetida) return { campo: "pw-new2", texto: "Las dos contraseñas nuevas no coinciden." };
  return null;
}
function passwordStatus(texto, cls) {
  const el = $("#pw-status");
  el.textContent = texto;
  el.className = "status-line" + (cls ? ` ${cls}` : "");
}
function setPasswordReveal(btn, visible) {
  const input = document.getElementById(btn.dataset.reveal);
  btn.setAttribute("aria-pressed", String(visible));
  btn.setAttribute("aria-label", visible ? "Ocultar la contraseña" : "Mostrar la contraseña");
  if (input) input.type = visible ? "text" : "password";
  return input;
}
async function changePassword(ev) {
  ev.preventDefault();
  const actual = $("#pw-old").value;
  const nueva = $("#pw-new").value;
  const fallo = passwordFormError(actual, nueva, $("#pw-new2").value);
  if (fallo) { passwordStatus(fallo.texto, "bad"); $(`#${fallo.campo}`).focus(); return; }
  const b = $("#pw-submit");
  b.disabled = true;
  passwordStatus("Cambiando la contraseña…", "");
  try {
    await api("/api/auth/password", { method: "POST", body: JSON.stringify({ old_password: actual, new_password: nueva }) });
    ["pw-old", "pw-new", "pw-new2"].forEach((id) => { $(`#${id}`).value = ""; });
    $$("#password-form [data-reveal]").forEach((btn) => setPasswordReveal(btn, false));
    passwordStatus("Contraseña cambiada. Las sesiones abiertas en otros navegadores y equipos se han cerrado; esta sigue abierta.", "good");
    toast("Contraseña cambiada", "good");
  } catch (e) {
    if (e.status === 422) {
      // La actual no coincide o la nueva es débil: el servidor dice cuál.
      passwordStatus(e.message, "bad");
      const campo = $(/actual/i.test(e.message) ? "#pw-old" : "#pw-new");
      campo.focus(); campo.select();
    } else if (e.status === 429) {
      // Demasiados intentos: el texto del servidor ya dice cuánto esperar.
      passwordStatus(typeof e.detail === "string" && e.detail ? e.detail : e.message, "bad");
    } else if (e.status === 404 || e.status === 405) {
      passwordStatus("Este servidor no permite cambiar la contraseña desde el panel.", "bad");
    } else if (e.status !== 401) {          // con 401 ya se está volviendo a /login
      passwordStatus(`No se pudo cambiar la contraseña: ${e.message}`, "bad");
    }
  } finally { b.disabled = false; }
}
function setShortcutsEnabled(activos, avisar) {
  state.shortcutsEnabled = !!activos;
  try { localStorage.setItem("acl-shortcuts", state.shortcutsEnabled ? "1" : "0"); } catch (_) {}
  $("#shortcuts-enabled").checked = state.shortcutsEnabled;
  if (avisar) toast(state.shortcutsEnabled ? "Atajos de una tecla activados" : "Atajos de una tecla desactivados (Ctrl+K sigue disponible)", "good");
}
function goToSetting(id) {
  navigate("ajustes");
  setTimeout(() => {
    const el = document.getElementById(id);
    if (el) { el.scrollIntoView({ behavior: "smooth", block: "start" }); el.setAttribute("tabindex", "-1"); el.focus({ preventScroll: true }); }
  }, 60);
}
function watchSettingsNav() {
  if (!("IntersectionObserver" in window)) return;
  const links = $$("#settings-nav a");
  const io = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      links.forEach((a) => a.classList.toggle("is-current", a.getAttribute("href") === `#${en.target.id}`));
    });
  }, { rootMargin: "-90px 0px -60% 0px" });
  $$(".settings-body > .panel").forEach((p) => io.observe(p));
}

/* ===================================== escaneo ===================================== */
async function doScan() {
  const btn = $("#scan-btn");
  if (btn.classList.contains("is-busy")) return;
  btn.classList.add("is-busy");
  try {
    const r = await api("/api/network/scan", { method: "POST" });
    if (r && r.error) toast("El escaneo falló: " + r.error, "bad");
    else if (r && r.skipped) toast("Ya hay un escaneo en curso", "warn");
    else {
      const n = (r.new || []).length, rc = (r.reconnected || []).length, dn = (r.disconnected || []).length;
      toast(`Escaneo: ${r.online_count} en línea${n ? ` · ${n} nuevo${n === 1 ? "" : "s"}` : ""}${rc ? ` · ${rc} reconectado${rc === 1 ? "" : "s"}` : ""}${dn ? ` · ${dn} desconectado${dn === 1 ? "" : "s"}` : ""}`, "good");
    }
    await Promise.all([loadDevices(), loadStatus(), loadAlerts(), loadOverview()]);
  } catch (e) { toast("No se pudo escanear: " + e.message, "bad"); }
  finally { btn.classList.remove("is-busy"); }
}
async function logout() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch (_) {}
  location.href = "/login";
}

/* ==================================== WebSocket ====================================
   Reconexión con retroceso exponencial + jitter y latido de vigilancia: con el
   servidor caído no se martillea, y una conexión muerta en silencio se detecta. */
const WS_PING_MS = 25000;
const WS_SILENCE_MS = 70000;
const WS_BASE_DELAY = 1000;
const WS_MAX_DELAY = 30000;
const ws = { socket: null, attempts: 0, pingTimer: null, watchdog: null, reconnectTimer: null, lastMessageAt: 0 };

function wsClearTimers() {
  clearInterval(ws.pingTimer); ws.pingTimer = null;
  clearInterval(ws.watchdog); ws.watchdog = null;
}
function wsScheduleReconnect() {
  if (ws.reconnectTimer) return;
  ws.attempts += 1;
  const ceiling = Math.min(WS_MAX_DELAY, WS_BASE_DELAY * Math.pow(2, ws.attempts - 1));
  const delay = Math.round(ceiling * (0.5 + Math.random() * 0.5));
  setConn("down", Math.round(delay / 1000));
  ws.reconnectTimer = setTimeout(() => { ws.reconnectTimer = null; connectWS(); }, delay);
}
function connectWS() {
  wsClearTimers();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  let socket;
  try { socket = new WebSocket(`${proto}://${location.host}/ws/live`); }
  catch (_) { wsScheduleReconnect(); return; }
  ws.socket = socket;
  setConn(ws.attempts ? "down" : "connecting");
  socket.onopen = () => {
    // Tras una reconexión (suspensión, cambio de red) la red puede ser otra.
    if (ws.attempts) { void loadSubnets(); void loadInternet(); }
    ws.attempts = 0;
    ws.lastMessageAt = Date.now();
    setConn("live");
    ws.pingTimer = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) { try { socket.send("ping"); } catch (_) {} }
    }, WS_PING_MS);
    ws.watchdog = setInterval(() => {
      if (Date.now() - ws.lastMessageAt > WS_SILENCE_MS) { try { socket.close(); } catch (_) {} }
    }, 5000);
  };
  // Tras una reconexión pudieron perderse deltas: hasta el siguiente, lista entera.
  socket.onclose = () => { wsClearTimers(); state.deltaSeen = false; wsScheduleReconnect(); };
  socket.onerror = () => {};
  socket.onmessage = (ev) => {
    ws.lastMessageAt = Date.now();
    if (ev.data === "pong") return;
    let msg; try { msg = JSON.parse(ev.data); } catch (_) { return; }
    if (msg.type === "hello" && msg.data && msg.data.devices) {
      setDevices(msg.data.devices);
    } else if (msg.type === "scan") {
      const s = msg.data || {};
      const nuevos = s.new || [];
      // Muchos equipos de golpe (primer escaneo) en un solo aviso, no veinte.
      if (nuevos.length > 3) toast(`${nuevos.length} equipos nuevos en la red`, "warn");
      else nuevos.forEach((x) => toast(x.random_mac ? `Nueva MAC privada: ${x.label} (${x.ip})` : `Equipo nuevo: ${x.label} (${x.ip})`, x.random_mac ? "" : "warn"));
      const bajas = s.disconnected || [];
      if (bajas.length > 3) toast(`${bajas.length} equipos se desconectaron`, "");
      else bajas.forEach((x) => toast(`Se desconectó: ${x.label}`, ""));
      scheduleRefresh();
    } else if (msg.type === "devices_delta" && msg.data) {
      state.deltaSeen = true;
      applyDevicesDelta(msg.data);
    } else if (msg.type === "internet" && msg.data) {
      ponerInternet(msg.data);
    } else if (msg.type === "devices" || msg.type === "alerts" || msg.type === "rules") {
      scheduleRefresh();
    }
  };
}
function setConn(kind, retry) {
  const el = $("#conn-indicator");
  el.className = "conn " + (kind === "live" ? "live" : kind === "down" ? "down" : "");
  el.querySelector(".conn-label").textContent = kind === "live" ? "En vivo"
    : kind === "down" ? (retry ? `Reconectando en ${retry} s…` : "Reconectando…") : "Conectando…";
  el.title = kind === "live" ? "Actualizaciones en vivo activas" : "Sin actualizaciones en vivo: los datos se refrescan al escanear";
}

/* ================================ paleta de comandos ================================
   Escribir dos letras del nombre o un trozo de la IP y saltar directo al equipo;
   las acciones globales viven en el mismo sitio. Con ">" solo acciones. */
const paleta = { items: [], indice: 0 };

function comandosGlobales() {
  const conCuenta = !!(state.status && state.status.config && state.status.config.auth_enabled);
  return [
    { ico: "scan", texto: "Escanear la red ahora", pista: "R", run: doScan },
    { ico: "search", texto: "Identificar toda la red", run: identifyAll },
    { ico: "chart", texto: "Medir la salud de la red", run: refreshHealth },
    { ico: "resumen", texto: "Ir a Resumen", pista: "1", run: () => navigate("resumen") },
    { ico: "devices", texto: "Ir a Dispositivos", pista: "2", run: () => navigate("dispositivos") },
    { ico: "bell", texto: "Ir a Alertas", pista: "3", run: () => navigate("alertas") },
    { ico: "calendar", texto: "Ir a Reglas y horarios", claves: "quitar cortar bloquear internet castigar castigo noche dormir hijos", pista: "4", run: () => navigate("reglas") },
    { ico: "chart", texto: "Ir a Análisis", pista: "5", run: () => navigate("analisis") },
    { ico: "sliders", texto: "Ir a Ajustes", pista: "6", run: () => navigate("ajustes") },
    { ico: "check", texto: "Marcar todas las alertas como leídas", run: ackAllAlerts },
    { ico: "table", texto: "Ver la lista como tabla", pista: "V", run: () => { navigate("dispositivos"); setLayout("table"); } },
    { ico: "cards", texto: "Ver la lista como tarjetas", pista: "V", run: () => { navigate("dispositivos"); setLayout("cards"); } },
    { ico: "eye", texto: "Ver solo los vigilados", run: () => navigate("dispositivos", { segment: "watched" }) },
    { ico: "unknown", texto: "Ver los equipos sin identificar", run: () => navigate("dispositivos", { segment: "unknown" }) },
    { ico: "ban", texto: "Ver los equipos bloqueados", run: () => navigate("dispositivos", { segment: "blocked" }) },
    { ico: "plus", texto: "Crear una regla de horario", claves: "quitar cortar bloquear internet castigar noche", run: () => { navigate("reglas"); setTimeout(() => $("#rule-target").focus(), 60); } },
    { ico: "bell", texto: "Ajustes: avisos en el móvil", claves: "notificaciones telegram ntfy correo email teléfono alertas", run: () => goToSetting("aj-avisos") },
    { ico: "router", texto: "Ajustes: conectar con el router", claves: "gateway nombres dhcp integración contraseña", run: () => goToSetting("aj-router") },
    { ico: "route", texto: "Ajustes: redes que se escanean", claves: "subred rango interfaz red adaptador", run: () => goToSetting("aj-red") },
    { ico: "info", texto: "Ajustes: qué no puede hacer la aplicación", claves: "límites ayuda ipv6 consumo", run: () => goToSetting("aj-limites") },
    { ico: "info", texto: "Ajustes: versión y acerca de", claves: "api actualizar", run: () => goToSetting("aj-acerca") },
    { ico: "shield", texto: "Abrir la defensa ARP", claves: "router suplantación seguridad protección espía", run: () => goToSetting("aj-defensa") },
    { ico: "bolt", texto: "Prueba de velocidad de internet", claves: "lento mbps megas speedtest", run: () => goToSetting("aj-velocidad") },
    { ico: "download", texto: "Exportar dispositivos (Excel)", run: () => { location.href = "/api/export/devices.csv?excel=1"; } },
    { ico: "upload", texto: "Importar nombres, grupos y notas (CSV)", run: () => goToSetting("aj-datos") },
    { ico: "storage", texto: "Copias de seguridad de la base", claves: "backup respaldo restaurar datos", run: () => goToSetting("aj-datos") },
    { ico: "trash", texto: "Olvidar equipos que ya no se ven", run: () => goToSetting("aj-datos") },
    { ico: "logo", texto: "Cambiar el tema", pista: "T", run: cycleTheme },
    { ico: "keyboard", texto: "Ver los atajos de teclado", pista: "?", run: openHelp },
  ].concat(conCuenta ? [{ ico: "lock", texto: "Cambiar la contraseña del panel", run: () => goToSetting("aj-cuenta") }] : []);
}
function filtroPorFabricanteOTipo(q) {
  const out = [];
  if (q.length < 3) return out;
  const makers = new Map();
  state.devices.forEach((d) => { const m = makerOf(d); if (m && m.toLowerCase().includes(q)) makers.set(m, (makers.get(m) || 0) + 1); });
  [...makers.entries()].slice(0, 2).forEach(([m, n]) => out.push({ ico: "filter", texto: `Ver solo los equipos de ${m}`, pista: String(n),
    run: () => { $("#search").value = m; navigate("dispositivos", { segment: "all" }); renderDevices(); syncUrl(); } }));
  Object.entries(BUCKET_LABEL).forEach(([k, label]) => {
    if (label.toLowerCase().includes(q)) {
      const n = state.devices.filter((d) => typeBucket(d) === k).length;
      if (n) out.push({ ico: VISUAL[k] ? VISUAL[k].icon : "filter", texto: `Ver solo: ${label}`, pista: String(n),
        run: () => { $("#type-filter").value = k; navigate("dispositivos"); renderDevices(); syncUrl(); } });
    }
  });
  return out;
}
function construirPaleta(consulta) {
  const raw = consulta.trim();
  const soloAcciones = raw.startsWith(">");
  const q = (soloAcciones ? raw.slice(1) : raw).trim().toLowerCase();
  const tokens = q.split(/\s+/).filter(Boolean);
  const llano = (s) => String(s).toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const acciones = comandosGlobales().filter((c) => !q || tokens.every((t) => llano(`${c.texto} ${c.claves || ""}`).includes(llano(t))));
  const items = [];
  if (!soloAcciones && q) {
    const equipos = state.devices.filter((d) => tokens.every((t) => d._hay.includes(t)))
      .sort((a, b) => Number(!!b.online) - Number(!!a.online) || ipSortKey(a.ip) - ipSortKey(b.ip));
    if (equipos.length) {
      items.push({ group: `Equipos · ${equipos.length}` });
      equipos.slice(0, 7).forEach((d) => items.push({ dev: d, run: () => { navigate("dispositivos"); openDrawer(d.id); } }));
      if (equipos.length > 7) {
        items.push({ ico: "search", texto: `Ver los ${equipos.length} resultados en la lista`, run: () => {
          $("#search").value = raw; navigate("dispositivos", { segment: "all" }); renderDevices(); syncUrl(); } });
      }
    }
    const filtros = filtroPorFabricanteOTipo(q);
    if (filtros.length) { items.push({ group: "Filtros" }); items.push(...filtros); }
  }
  if (acciones.length) { items.push({ group: "Acciones" }); items.push(...acciones.slice(0, q ? 8 : 12)); }
  return items;
}
function pintarPaleta() {
  const lista = $("#palette-list");
  const sel = paleta.items.filter((x) => !x.group);
  if (!sel.length) {
    lista.innerHTML = '<div class="pl-empty">Sin coincidencias. Prueba con parte del nombre, la IP o la MAC.</div>';
    $("#palette-input").removeAttribute("aria-activedescendant");
    return;
  }
  let k = -1;
  lista.innerHTML = paleta.items.map((it) => {
    if (it.group) return `<div class="pl-group" role="presentation">${esc(it.group)}</div>`;
    k += 1;
    const on = k === paleta.indice;
    if (it.dev) {
      const d = it.dev;
      return `<div id="pl-op-${k}" role="option" class="pl-item" aria-selected="${on}" data-i="${k}">
        <span class="pl-ico">${icon(visualOf(d).icon)}</span>
        <span class="pl-text"><b>${esc(d.display_name)}</b><span class="mono">${esc(d.ip || "sin IP")}</span></span>
        <span class="pl-hint">${d.online ? '<span class="st on"><i></i>En línea</span>' : `<span class="st off"><i></i>${esc(relTime(d.last_seen))}</span>`}</span></div>`;
    }
    return `<div id="pl-op-${k}" role="option" class="pl-item" aria-selected="${on}" data-i="${k}">
      <span class="pl-ico">${icon(it.ico || "chev-right")}</span><span class="pl-text">${esc(it.texto)}</span>
      ${it.pista ? `<span class="pl-hint"><kbd>${esc(it.pista)}</kbd></span>` : ""}</div>`;
  }).join("");
  $("#palette-input").setAttribute("aria-activedescendant", `pl-op-${paleta.indice}`);
  const activo = $(`#pl-op-${paleta.indice}`);
  if (activo) activo.scrollIntoView({ block: "nearest" });
}
function refrescarPaleta() {
  paleta.items = construirPaleta($("#palette-input").value);
  paleta.indice = 0;
  pintarPaleta();
}
function openPalette() {
  if (!$("#palette-modal").hidden) return;
  $("#palette-input").value = "";
  refrescarPaleta();
  openModal("#palette-modal", "#palette-input");
}
function closePalette() { closeModal("#palette-modal"); }
function ejecutarPaleta() {
  const sel = paleta.items.filter((x) => !x.group);
  const item = sel[paleta.indice];
  if (!item) return;
  closePalette();
  try { item.run(); } catch (e) { toast("No se pudo ejecutar: " + e.message, "bad"); }
}
function onPaletteKey(ev) {
  const n = paleta.items.filter((x) => !x.group).length;
  if (ev.key === "ArrowDown") { ev.preventDefault(); paleta.indice = (paleta.indice + 1) % Math.max(1, n); pintarPaleta(); }
  else if (ev.key === "ArrowUp") { ev.preventDefault(); paleta.indice = (paleta.indice - 1 + n) % Math.max(1, n); pintarPaleta(); }
  else if (ev.key === "Enter") { ev.preventDefault(); ejecutarPaleta(); }
}
function openHelp() { openModal("#help-modal", "#help-close"); }
function closeHelp() { closeModal("#help-modal"); }

/* ================================ acciones delegadas ================================
   Un único manejador por contenedor en vez de uno por fila tras cada repintado:
   menos memoria, ningún manejador huérfano y nada que volver a enlazar. */
function handleGo(go) {
  if (!go) return;
  const [kind, val] = go.split(":");
  if (kind === "seg") navigate("dispositivos", { segment: val });
  else if (kind === "view") navigate(val);
  else if (kind === "dev") { navigate("dispositivos"); openDrawer(Number(val)); }
  else if (kind === "alert") { state.alertSel = go.slice(6); state.alertState = "unread"; navigate("alertas"); }
  else if (kind === "settings") goToSetting(val);
  else if (kind === "que-vio") {
    // Desde el aviso de la tarjeta: a la explicación larga, con el foco en ella.
    navigate("analisis");
    setTimeout(() => {
      const panel = $("#que-vio");
      if (!panel) return;
      // Por debajo de la barra superior fija (en el móvil es mucho más alta),
      // para que ni el panel ni su anillo de foco queden tapados.
      const barra = $(".topbar");
      const y = panel.getBoundingClientRect().top + window.scrollY - (barra ? barra.offsetHeight : 0) - 12;
      window.scrollTo({ top: Math.max(0, y) });
      panel.focus({ preventScroll: true });
    }, 0);
  }
}
function onGlobalClick(ev) {
  const t = ev.target;
  const go = t.closest("[data-go]");
  if (go) { ev.preventDefault(); handleGo(go.dataset.go); return; }
  const segLink = t.closest("a[data-seg]");
  if (segLink) { ev.preventDefault(); navigate("dispositivos", { segment: segLink.dataset.seg }); return; }
  const run = t.closest("[data-run]");
  if (run) { if (run.dataset.run === "identify") void identifyAll(); return; }
  const copy = t.closest(".copy-btn");
  if (copy) { ev.stopPropagation(); void copyToClipboard(copy.dataset.copy); return; }
  const tipB = t.closest(".tip-btn");
  if (tipB) { ev.preventDefault(); mostrarTip(tipB); return; }
  const trustB = t.closest("[data-trust]");
  if (trustB) {
    const v = trustB.dataset.trust;
    // «Deshacer» de una fila de Alertas (valor vacío) no ofrece otro deshacer.
    void setTrust(Number(trustB.dataset.trustId), v, { silencioso: v === "", abrir: trustB.hasAttribute("data-trust-open") });
    return;
  }
  const trustCh = t.closest("[data-trust-change]");
  if (trustCh) {
    state.trustEditing = Number(trustCh.dataset.trustChange);
    const td = state.byId.get(state.trustEditing);
    if (td) renderDrawerTrust(td);
    const primero = $("#dw-trust [data-trust]");
    if (primero) primero.focus();
    return;
  }
  if (t.closest("[data-trust-watch]")) { if (state.drawerId != null) void toggleWatch(state.drawerId); return; }
  const adoptB = t.closest("[data-adopt]");
  if (adoptB) { void adoptarEtiqueta(Number(adoptB.dataset.adopt), Number(adoptB.dataset.adoptFrom)); return; }
  const adoptU = t.closest("[data-adopt-undo]");
  if (adoptU) { void deshacerAdopcion(Number(adoptU.dataset.adoptUndo)); return; }
  const dev = t.closest("[data-dev]");
  if (dev && !t.closest("#device-list")) { navigate("dispositivos"); openDrawer(Number(dev.dataset.dev)); return; }
  const puertoB = t.closest("[data-port-check]");
  if (puertoB) { if (state.drawerId != null) void comprobarPuerto(state.drawerId, Number(puertoB.dataset.portCheck)); return; }
  const act = t.closest("[data-act]");
  if (act) {
    const id = state.drawerId;
    if (act.dataset.act === "clear-filters") clearFilters();
    else if (act.dataset.act === "more") { state.shownLimit += PAGE_SIZE; renderDevices(); }
    else if (act.dataset.act === "edit" && id != null) openEdit(id);
    else if (act.dataset.act === "identify" && id != null) void identifyDevice(id);
    else if (act.dataset.act === "ports-review" && id != null) void revisarPuertos(id, "rapida");
    else if (act.dataset.act === "ports-full" && id != null) void revisarPuertos(id, "completa");
    else if (act.dataset.act === "ports-stop" && id != null) void pararPuertos(id);
    else if (act.dataset.act === "schedule" && id != null) scheduleFor(id);
    else if (act.dataset.act === "block" && id != null) void toggleBlock(id);
    return;
  }
  const tab = t.closest("[data-tab]");
  if (tab) { selectDrawerTab(tab.dataset.tab, true); return; }
  const nuevoRouter = t.closest("[data-router-nuevo]");
  if (nuevoRouter) { void routerNuevo(nuevoRouter.dataset.routerNuevo); return; }
  if (t.closest("[data-router-no]")) { void routerNoCambie(); return; }
  const pausa = t.closest("[data-pause-rule]");
  if (pausa) { void pauseRule(Number(pausa.dataset.pauseRule)); return; }
  const editar = t.closest("[data-edit-rule]");
  if (editar) { editRule(Number(editar.dataset.editRule)); return; }
  const del = t.closest("[data-del-rule]");
  if (del) { void deleteRule(Number(del.dataset.delRule)); return; }
  const unwatch = t.closest("[data-unwatch]");
  if (unwatch) { void toggleWatch(Number(unwatch.dataset.unwatch)).then(() => renderView()); return; }
  const ack = t.closest("[data-ack]");
  if (ack) { ev.stopPropagation(); void ackGroup(ack.dataset.ack); return; }
  const agOpen = t.closest("[data-ag]");
  if (agOpen) { state.alertSel = agOpen.dataset.ag; renderAlertsView(); return; }
  const type = t.closest("[data-type]");
  if (type) { $("#type-filter").value = type.dataset.type; navigate("dispositivos", { segment: "all" }); renderDevices(); syncUrl(); return; }
  const vendor = t.closest("[data-vendor]");
  if (vendor) { $("#search").value = vendor.dataset.vendor; navigate("dispositivos", { segment: "all" }); renderDevices(); syncUrl(); return; }
  if (!t.closest(".menu-wrap")) closeMenu();
}

function onTableClick(ev) {
  const t = ev.target;
  if (t.classList.contains("row-sel")) { onRowCheck(ev, Number(t.dataset.id)); return; }
  if (t.closest(".copy-btn") || t.closest(".c-sel") || t.closest(".tip-btn")) return;
  const tr = t.closest("tr[data-id]");
  if (!tr) return;
  const id = Number(tr.dataset.id);
  if (state.drawerId === id) closeDrawer(); else openDrawer(id);
}
function onTableKey(ev) {
  const tr = ev.target.closest && ev.target.closest("tr[data-id]");
  if (!tr || ev.target !== tr) return;
  if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openDrawer(Number(tr.dataset.id)); }
  else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
    ev.preventDefault();
    const sib = ev.key === "ArrowDown" ? tr.nextElementSibling : tr.previousElementSibling;
    if (sib) sib.focus();
  }
}

function onKeydown(e) {
  if (e.key === "Escape" && tipAncla) { ocultarTip(); return; }
  trapFocus(e);
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const top = topModal();
    if (top && top.id !== "palette-modal") closeModal("#" + top.id);
    openPalette();
    return;
  }
  if (e.key === "Escape") {
    if (closeMenu()) { $("#dw-more").focus(); return; }
    const top = topModal();
    if (top) {
      if (top.id === "dialog-modal" && dialogResolver) dialogResolver(null);
      else closeModal("#" + top.id);
      return;
    }
    if (state.drawerId != null) { closeDrawer(); return; }
    if (state.selection.size) { clearSelection(); return; }
    return;
  }
  if (!state.shortcutsEnabled) return;
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(tag) || e.ctrlKey || e.altKey || e.metaKey || topModal()) return;
  const k = e.key;
  if (k === "/") { e.preventDefault(); navigate("dispositivos"); setTimeout(() => { $("#search").focus(); $("#search").select(); }, 30); }
  else if (k === "r" || k === "R") { e.preventDefault(); void doScan(); }
  else if (k === "t" || k === "T") { e.preventDefault(); cycleTheme(); }
  else if (k === "v" || k === "V") { e.preventDefault(); navigate("dispositivos"); setLayout(state.layout === "table" ? "cards" : "table"); }
  else if (k === "?") { e.preventDefault(); openHelp(); }
  else if ((k === "j" || k === "J") && state.drawerId != null) { e.preventDefault(); stepDrawer(1); }
  else if ((k === "k" || k === "K") && state.drawerId != null) { e.preventDefault(); stepDrawer(-1); }
  else if (k >= "1" && k <= "6") { e.preventDefault(); navigate(VIEWS[Number(k) - 1]); }
}

/* ===================================== arranque ===================================== */
function bindUI() {
  document.addEventListener("click", onGlobalClick);
  document.addEventListener("keydown", onKeydown);
  window.addEventListener("hashchange", () => { const v = viewFromHash(); if (v && v !== state.view) switchView(v); });

  $("#scan-btn").addEventListener("click", doScan);
  $("#logout-btn").addEventListener("click", logout);
  $("#help-btn").addEventListener("click", openHelp);
  $("#palette-btn").addEventListener("click", openPalette);
  $$("[data-theme-set]").forEach((b) => b.addEventListener("click", () => applyTheme(b.dataset.themeSet)));
  // El enlace de salto y los apartados de Ajustes no deben cambiar de vista.
  $(".skip-link").addEventListener("click", (e) => { e.preventDefault(); $("#main").focus(); });
  $$("#settings-nav a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); goToSetting(a.getAttribute("href").slice(1)); }));

  // Dispositivos
  $$("#segments [data-seg]").forEach((b) => b.addEventListener("click", () => setSegment(b.dataset.seg)));
  $("#segments").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const tabs = $$("#segments [data-seg]");
    const i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    const next = tabs[(i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
    next.focus(); setSegment(next.dataset.seg);
  });
  const onFilter = () => { state.shownLimit = PAGE_SIZE; renderDevices(); syncUrl(); };
  $("#search").addEventListener("input", debounce(onFilter, 120));
  ["network-filter", "type-filter", "group-filter", "owner-filter", "presence-filter"].forEach((id) => $(`#${id}`).addEventListener("change", onFilter));
  $("#sort-devices").addEventListener("change", (e) => setSort(e.target.value, SORT_DEFAULT_DIR[e.target.value] || "asc"));
  $("#active-filters").addEventListener("click", (e) => {
    const b = e.target.closest("[data-clear]");
    if (!b) return;
    if (b.dataset.clear === "__all") clearFilters();
    else if (b.dataset.clear === "search") { $("#search").value = ""; onFilter(); }
    else { $(`#${b.dataset.clear}`).value = ""; onFilter(); }
  });
  $("#filters-toggle").addEventListener("click", () => {
    const tb = $("#device-toolbar");
    const abierto = tb.classList.toggle("show-filters");
    $("#filters-toggle").setAttribute("aria-expanded", String(abierto));
  });
  $("#view-table").addEventListener("click", () => setLayout("table"));
  $("#view-cards").addEventListener("click", () => setLayout("cards"));
  $("#density-btn").addEventListener("click", () => setDensity(state.density === "compact" ? "comfortable" : "compact"));
  $("#device-tbody").addEventListener("click", onTableClick);
  $("#device-tbody").addEventListener("keydown", onTableKey);
  $("#device-list").addEventListener("click", (e) => {
    const c = e.target.closest("[data-dev]");
    if (c) { const id = Number(c.dataset.dev); if (state.drawerId === id) closeDrawer(); else openDrawer(id); }
  });
  $("#select-all").addEventListener("change", (ev) => {
    const shown = visibleDevices();
    if (ev.target.checked) shown.forEach((d) => state.selection.add(d.id));
    else shown.forEach((d) => state.selection.delete(d.id));
    renderDevices();
  });
  $$("#device-table thead th[data-sort] .th-sort").forEach((b) => b.addEventListener("click", () => setSort(b.parentElement.dataset.sort)));
  $("#bulk-clear").addEventListener("click", clearSelection);
  $$("[data-bulk]").forEach((b) => b.addEventListener("click", () => runBulk(b.dataset.bulk)));
  $("#undo-btn").addEventListener("click", ejecutarDeshacer);
  $("#undo-close").addEventListener("click", cerrarDeshacer);

  // Panel de detalle
  $("#dw-close").addEventListener("click", closeDrawer);
  $("#dw-watch").addEventListener("click", () => toggleWatch(state.drawerId));
  $("#dw-block").addEventListener("click", () => toggleBlock(state.drawerId));
  $("#dw-edit").addEventListener("click", () => openEdit(state.drawerId));
  $("#dw-more").addEventListener("click", (e) => { e.stopPropagation(); if ($("#dw-menu").hidden) openMenu(); else closeMenu(); });
  $("#dw-menu").addEventListener("click", (e) => {
    const b = e.target.closest("[data-dw]");
    if (!b) return;
    const d = state.byId.get(state.drawerId);
    closeMenu();
    if (!d) return;
    const a = b.dataset.dw;
    if (a === "wake") void wakeDevice(d.id);
    else if (a === "identify") void identifyDevice(d.id);
    else if (a === "schedule") scheduleFor(d.id);
    else if (a === "copy-ip") void copyToClipboard(d.ip);
    else if (a === "copy-mac") void copyToClipboard(d.mac);
    else if (a === "forget") void forgetDevice(d.id);
  });
  $("#dw-menu").addEventListener("keydown", (e) => {
    const items = $$("[role=menuitem]", $("#dw-menu"));
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
    else if (e.key === "Tab") closeMenu();
  });
  $("#dw-tabs").addEventListener("click", (e) => { const t = e.target.closest("[role=tab]"); if (t) selectDrawerTab(t.id.replace("dwt-", ""), true); });
  // Presencia por día: un solo punto de tabulación; el día sale de la X del
  // puntero sobre toda la tira (las columnas de 3 px no son dianas usables).
  const dwBody = $("#dw-body");
  dwBody.addEventListener("click", (e) => {
    const w = e.target.closest("[data-pd-win]");
    if (w) { setPresenceWindow(Number(w.dataset.pdWin)); return; }
    const strip = e.target.closest("#pd-strip");
    if (strip) setPresenceDay(presenceIndexAt(strip, e.clientX, e.target));
  });
  dwBody.addEventListener("mousemove", (e) => {
    const strip = e.target.closest("#pd-strip");
    if (strip) setPresenceDay(presenceIndexAt(strip, e.clientX, e.target));
  });
  dwBody.addEventListener("keydown", (e) => {
    if (!e.target.closest || e.target.id !== "pd-strip") return;
    const n = e.target.children.length;
    const paso = { ArrowLeft: -1, ArrowRight: 1, ArrowDown: -1, ArrowUp: 1, PageDown: -7, PageUp: 7 }[e.key];
    if (paso != null) { e.preventDefault(); setPresenceDay((state.presenceDay ?? n - 1) + paso); }
    else if (e.key === "Home") { e.preventDefault(); setPresenceDay(0); }
    else if (e.key === "End") { e.preventDefault(); setPresenceDay(n - 1); }
  });
  $$("[data-pr-scope]").forEach((b) => b.addEventListener("click", () => {
    state.presenceScope = b.dataset.prScope === "all" ? "all" : "watched";
    renderPresenceRanking();
  }));
  $("#dw-tabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const tabs = $$("#dw-tabs [role=tab]");
    const i = tabs.findIndex((t) => t.getAttribute("aria-selected") === "true");
    const next = tabs[(i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
    selectDrawerTab(next.id.replace("dwt-", ""), true);
  });

  // Edición y diálogo
  $("#edit-form").addEventListener("submit", saveEdit);
  $("#edit-notes").addEventListener("input", notesCount);
  $("#edit-name").addEventListener("input", avisoNombre);
  $("#edit-suggest").addEventListener("click", (e) => {
    const b = e.target.closest("[data-suggest]");
    if (!b) return;
    $("#edit-name").value = b.dataset.suggest;
    avisoNombre();
    $("#edit-name").focus();
  });
  // Explicaciones breves («MAC privada»): ratón, teclado y toque.
  const tipDe = (el) => (el && el.closest ? el.closest(".tip-btn") : null);
  document.addEventListener("mouseover", (e) => { const b = tipDe(e.target); if (b && b !== tipAncla) mostrarTip(b); });
  document.addEventListener("mouseout", (e) => {
    const b = tipDe(e.target);
    if (b && b === tipAncla && !b.contains(e.relatedTarget) && document.activeElement !== b) ocultarTip();
  });
  document.addEventListener("focusin", (e) => { const b = tipDe(e.target); if (b) mostrarTip(b); else if (tipAncla) ocultarTip(); });
  document.addEventListener("focusout", (e) => { if (tipAncla && e.target === tipAncla) ocultarTip(); });
  window.addEventListener("scroll", () => { if (tipAncla) ocultarTip(); }, true);
  $("#edit-cancel").addEventListener("click", closeEdit);
  $("#edit-close-x").addEventListener("click", closeEdit);
  $("#dlg-form").addEventListener("submit", (e) => {
    e.preventDefault();
    if (dialogResolver) dialogResolver($("#dlg-input-wrap").hidden ? true : $("#dlg-input").value);
  });
  $("#dlg-cancel").addEventListener("click", () => { if (dialogResolver) dialogResolver(null); });
  $$(".modal").forEach((m) => m.addEventListener("mousedown", (e) => {
    if (e.target !== m) return;
    if (m.id === "dialog-modal") { if (dialogResolver) dialogResolver(null); }
    else if (m.id === "edit-modal") closeEdit();
    else closeModal("#" + m.id);
  }));

  // Alertas
  $("#alert-ack-all").addEventListener("click", ackAllAlerts);
  $$("[data-alert-state]").forEach((b) => b.addEventListener("click", () => { state.alertState = b.dataset.alertState; renderAlertsView(); }));
  $$("[data-sev]").forEach((b) => b.addEventListener("click", () => {
    const s = b.dataset.sev;
    if (state.alertSev.has(s)) state.alertSev.delete(s); else state.alertSev.add(s);
    renderAlertsView();
  }));

  // Reglas
  $("#rule-form").addEventListener("submit", createRule);
  $("#rule-cancel").addEventListener("click", stopEditRule);
  $("#rule-form").addEventListener("input", onRuleFormChange);
  $("#rule-form").addEventListener("change", onRuleFormChange);

  // Análisis
  $("#identify-all-btn").addEventListener("click", identifyAll);
  $("#health-all-btn").addEventListener("click", refreshHealth);
  $("#router-refresh-btn").addEventListener("click", () => loadInsights(true));
  $("#vn-refresh-btn").addEventListener("click", () => loadVirtual("refresh"));
  $("#vn-check-btn").addEventListener("click", () => loadVirtual("check"));
  // "toggle" no burbujea: se escucha en captura para recordar qué grupo está abierto.
  $("#vn-body").addEventListener("toggle", (e) => {
    const d = e.target;
    if (d && d.dataset && d.dataset.vnOpen) vnRecordarAbierto(d.dataset.vnOpen, d.open);
  }, true);
  $("#vn-body").addEventListener("click", (e) => {
    if (e.target.closest("[data-vn-refresh]")) void loadVirtual("refresh");
  });

  // Ajustes
  $("#routed-interface-form").addEventListener("submit", saveRoutedInterface);
  $("#router-integration-form").addEventListener("submit", syncRouterIdentity);
  $("#ri-forget").addEventListener("click", forgetRouterIdentity);
  $("#speed-btn").addEventListener("click", runSpeedtest);
  $("#backup-btn").addEventListener("click", backupAhora);
  $("#stale-btn").addEventListener("click", staleBuscar);
  $("#stale-result").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-stale]");
    if (!b) return;
    if (b.dataset.stale === "forget") void staleOlvidar(b);
    else { staleIds = []; paint($("#stale-result"), ""); $("#stale-btn").focus(); }
  });
  $("#db-check-btn").addEventListener("click", dbComprobar);
  $("#import-btn").addEventListener("click", () => $("#import-file").click());
  $("#import-file").addEventListener("change", importElegir);
  $("#import-preview").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-import]");
    if (!b) return;
    if (b.dataset.import === "apply") void importAplicar(b);
    else importCerrar();
  });
  $("#def-refresh").addEventListener("click", loadDefense);
  $("#def-baseline").addEventListener("click", defenseBaseline);
  $("#def-pin").addEventListener("click", defensePin);
  $("#def-unpin").addEventListener("click", defenseUnpin);
  $("#notif-form").addEventListener("submit", saveNotif);
  $("#notif-form").addEventListener("input", notifTocado);
  $("#notif-test").addEventListener("click", testNotif);
  $("#n-smtp-tls").addEventListener("change", () => { notifTlsTouched = true; });
  $("#password-form").addEventListener("submit", changePassword);
  $$("#password-form [data-reveal]").forEach((b) => b.addEventListener("click", () => {
    const input = setPasswordReveal(b, b.getAttribute("aria-pressed") !== "true");
    if (input) input.focus();
  }));
  $("#shortcuts-enabled").addEventListener("change", (e) => setShortcutsEnabled(e.target.checked, true));

  // Paleta y ayuda
  $("#palette-input").addEventListener("input", refrescarPaleta);
  $("#palette-input").addEventListener("keydown", onPaletteKey);
  $("#palette-list").addEventListener("click", (e) => {
    const it = e.target.closest("[data-i]");
    if (it) { paleta.indice = Number(it.dataset.i); ejecutarPaleta(); }
  });
  $("#help-close").addEventListener("click", closeHelp);
  $("#help-close-x").addEventListener("click", closeHelp);
}

/* Alto real de la barra de arriba (cambia si se parte en dos líneas): la cabecera de
   la tabla se queda fija justo debajo. */
function medirBarra() {
  const barra = $(".topbar");
  if (!barra || typeof ResizeObserver === "undefined") return;
  new ResizeObserver(() => document.documentElement.style.setProperty("--topbar-h", `${barra.offsetHeight}px`)).observe(barra);
}
function init() {
  medirBarra();
  applyTheme(readTheme());
  try { state.shortcutsEnabled = localStorage.getItem("acl-shortcuts") !== "0"; } catch (_) {}
  try { state.presenceWindow = localStorage.getItem("acl-presence-window") === "90" ? 90 : 30; } catch (_) {}
  $("#shortcuts-enabled").checked = state.shortcutsEnabled;
  bindUI();
  restoreFromUrl();
  watchSettingsNav();
  switchView(viewFromHash() || "resumen");
  onRuleFormChange();

  void Promise.all([loadStatus(), loadDevices(), loadAlerts()]).then(() => {
    void loadOverview();
    void loadRelated();
    void loadInsights(false).then(renderRouterIntegration);
  });
  void loadRules();
  void loadSubnets();
  void loadInternet();
  void loadNotif();        // para saber si vigilar un equipo avisará a alguien
  void loadVisibility();   // el aviso de la tarjeta "Red actual" se ve en todas las vistas
  connectWS();
  setInterval(loadStatus, 15000);
  // Tiempos relativos ("hace 3 min") al día; paint() evita repintar si nada cambió.
  setInterval(() => { if (!topModal()) { renderView(); renderNetCard(); } }, 30000);
  setInterval(loadRelated, 300000);
}

document.addEventListener("DOMContentLoaded", init);
