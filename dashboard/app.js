/* Administrador de Conexiones LAN — lógica del dashboard */
"use strict";

const DOW = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];

const state = {
  devices: [],
  alerts: [],
  rules: [],
  status: null,
  vendorChart: null,
  chartReady: false,
  editingId: null,
  identityId: null,
  presenceId: null,
  health: { summaries: [], samples: [] },
  router: null,
  view: "inventario",
  layout: "cards",          // "cards" | "table"
  density: "comfortable",   // "comfortable" | "compact"
  selection: new Set(),     // ids marcados para las acciones en lote
  sortColumn: "ip",         // columna activa en la vista de tabla
  sortDir: "asc",
  detailChart: null,        // grafica de latencia del detalle
  shortcutsEnabled: true,   // atajos de una tecla (desactivables: WCAG 2.1.4)
  networkFromUrl: null,
};

/* ------------------------------- utilidades ------------------------------ */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* Convierte el `detail` de FastAPI en un texto legible.
   Varios endpoints devuelven un objeto ({message, enforcement}) en vez de una
   cadena; al interpolarlo tal cual el usuario veía "[object Object]". */
function detailToText(detail, fallback) {
  if (detail == null) return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map((d) => detailToText(d, "")).filter(Boolean);
    return parts.length ? parts.join(" · ") : fallback;
  }
  if (typeof detail === "object") {
    if (detail.message) return String(detail.message);
    if (detail.msg) return String(detail.msg);        // errores de validación de FastAPI
    try { return JSON.stringify(detail); } catch (_) { return fallback; }
  }
  return String(detail);
}

async function api(path, opts) {
  let res;
  try {
    res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts));
  } catch (netErr) {
    // El servidor no respondió: avisar en la interfaz en vez de fallar en silencio.
    setBackendReachable(false, "No se pudo contactar con el servidor local.");
    throw new Error("Sin conexión con el servidor de la aplicación.");
  }
  setBackendReachable(true);
  // Sesión expirada o ausente: el middleware responde 401 -> volver al login.
  if (res.status === 401) {
    location.href = "/login";
    throw new Error("No autenticado");
  }
  if (!res.ok && res.status !== 501) {
    let msg = res.statusText;
    try { msg = detailToText((await res.json()).detail, msg); } catch (_) {}
    if (res.status === 429) {
      const wait = res.headers.get("Retry-After");
      if (wait) msg = `${msg} (reintenta en ${wait} s)`;
    }
    throw new Error(msg);
  }
  if (res.status === 204) return null;
  return res.json();
}

function relTime(iso) {
  if (!iso) return "nunca";
  const then = new Date(iso).getTime();
  if (isNaN(then)) return "—";
  const s = Math.round((Date.now() - then) / 1000);
  if (s < 5) return "ahora";
  if (s < 60) return `hace ${s}s`;
  const m = Math.round(s / 60);
  if (m < 60) return `hace ${m} min`;
  const h = Math.round(m / 60);
  if (h < 24) return `hace ${h} h`;
  const d = Math.round(h / 24);
  return `hace ${d} d`;
}

function absTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return isNaN(d) ? "—" : d.toLocaleString();
}

function durationText(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds || 0)));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const remMinutes = minutes % 60;
  if (hours < 24) return `${hours} h${remMinutes ? ` ${remMinutes} min` : ""}`;
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  return `${days} d${remHours ? ` ${remHours} h` : ""}`;
}

function elapsedFrom(iso, endIso) {
  if (!iso) return "—";
  const start = new Date(iso).getTime();
  const end = endIso ? new Date(endIso).getTime() : Date.now();
  if (isNaN(start) || isNaN(end)) return "—";
  return durationText(Math.max(0, (end - start) / 1000));
}

function toast(msg, kind) {
  const box = $("#toast-container");
  // Un mismo aviso repetido (p. ej. 5 equipos nuevos a la vez) se agrupa en vez de
  // apilar tarjetas idénticas que tapan la pantalla.
  const previous = box.lastElementChild;
  if (previous && previous.dataset.msg === msg) {
    const n = Number(previous.dataset.count || "1") + 1;
    previous.dataset.count = String(n);
    previous.querySelector(".toast-text").textContent = `${msg} (×${n})`;
    return;
  }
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
  close.textContent = "✕";
  close.addEventListener("click", () => el.remove());
  el.append(text, close);
  box.appendChild(el);
  // Los errores permanecen más tiempo: son los que el usuario necesita leer.
  const life = kind === "bad" ? 8000 : 4000;
  setTimeout(() => { el.classList.add("toast-out"); }, life);
  setTimeout(() => el.remove(), life + 500);
}

/* Aviso persistente cuando el backend deja de responder. Sin esto la interfaz
   seguía mostrando datos viejos como si estuvieran vigentes. */
let backendReachable = true;
function setBackendReachable(ok, detail) {
  if (ok === backendReachable) return;
  backendReachable = ok;
  const banner = $("#offline-banner");
  if (!banner) return;
  if (ok) {
    banner.hidden = true;
  } else {
    banner.textContent = (detail || "Sin conexión con el servidor.") +
      " Los datos que ves pueden estar desactualizados. Reintentando…";
    banner.hidden = false;
  }
}

/* ------------------------------- tema ----------------------------------- */
const THEME_KEY = "acl-theme";       // "auto" | "light" | "dark"
const THEME_ORDER = ["auto", "light", "dark"];
const THEME_LABEL = { auto: "Tema: automático", light: "Tema: claro", dark: "Tema: oscuro" };
const THEME_ICON = { auto: "◐", light: "☀", dark: "☾" };

function readTheme() {
  try { return localStorage.getItem(THEME_KEY) || "auto"; } catch (_) { return "auto"; }
}

function applyTheme(mode) {
  const value = THEME_ORDER.includes(mode) ? mode : "auto";
  // "auto" quita el atributo y deja mandar a prefers-color-scheme del sistema.
  if (value === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", value);
  try { localStorage.setItem(THEME_KEY, value); } catch (_) {}
  const btn = $("#theme-btn");
  if (btn) {
    btn.textContent = THEME_ICON[value];
    btn.title = THEME_LABEL[value] + " (clic para cambiar)";
    btn.setAttribute("aria-label", THEME_LABEL[value]);
  }
  // Chart.js no reacciona solo al cambio de tema: se vuelve a pintar.
  if (state.vendorChart) { state.vendorChart.destroy(); state.vendorChart = null; loadVendors(); }
}

function cycleTheme() {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(readTheme()) + 1) % THEME_ORDER.length];
  applyTheme(next);
}

/* --------------------------- modales accesibles -------------------------- */
/* Un diálogo debe recibir el foco al abrirse, no dejar escapar el tabulador
   mientras está abierto y devolver el foco al botón de origen al cerrarse.
   Sin esto, quien navega con teclado o lector de pantalla seguía "dentro" de la
   página de fondo mientras el modal tapaba la pantalla. (WCAG 2.4.3 / 4.1.2) */
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
  'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

let lastFocused = null;

function focusableIn(root) {
  return Array.from(root.querySelectorAll(FOCUSABLE))
    .filter((el) => !el.hidden && el.offsetParent !== null);
}

function openModal(sel, focusSel) {
  const el = $(sel);
  if (!el) return;
  lastFocused = document.activeElement;
  el.classList.remove("hidden");
  el.setAttribute("aria-hidden", "false");
  const preferred = focusSel ? el.querySelector(focusSel) : null;
  const target = preferred || focusableIn(el)[0];
  if (target) target.focus();
}

function closeModal(sel) {
  const el = $(sel);
  if (!el) return;
  el.classList.add("hidden");
  el.setAttribute("aria-hidden", "true");
  if (lastFocused && document.contains(lastFocused)) {
    try { lastFocused.focus(); } catch (_) {}
  }
  lastFocused = null;
}

function openModalElement() {
  return Array.from($$(".modal")).find((m) => !m.classList.contains("hidden")) || null;
}

function trapFocus(ev) {
  if (ev.key !== "Tab") return;
  const modal = openModalElement();
  if (!modal) return;
  const items = focusableIn(modal);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
  else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
}

function debounce(fn, wait) {
  let timer = null;
  return function debounced(...args) {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), wait);
  };
}

/* ------------------------------- carga de datos -------------------------- */
async function loadStatus() {
  try {
    state.status = await api("/api/status");
    renderStatus();
  } catch (e) { console.error("status", e); }
}

const UMBRAL_TABLA = 25;   // a partir de aquí, la tabla rinde más que las tarjetas

async function loadDevices() {
  try {
    state.devices = await api("/api/devices");
    populateNetworks();
    if (state.autoLayoutPendiente) {
      state.autoLayoutPendiente = false;
      if (state.devices.length >= UMBRAL_TABLA) { setLayout("table"); return; }
    }
    renderDevices();
    renderStats();
    populateGroups();
    populateRuleTargets();
    renderInsights();
  } catch (e) { console.error("devices", e); }
}

async function loadAlerts() {
  try {
    state.alerts = await api("/api/alerts?limit=40");
    renderAlerts();
  } catch (e) { console.error("alerts", e); }
}

async function loadVendors() {
  try {
    const data = await api("/api/stats/vendors");
    renderVendorChart(data);
  } catch (e) { console.error("vendors", e); }
}

async function loadRules() {
  try {
    state.rules = await api("/api/rules");
    renderRules();
    renderCalendar();
  } catch (e) { console.error("rules", e); }
}

async function loadInsights(refreshRouter) {
  try {
    const [health, router] = await Promise.all([
      api("/api/network/health?hours=24"),
      api(`/api/network/router${refreshRouter ? "?refresh=true" : ""}`),
    ]);
    state.health = health;
    state.router = router;
    renderInsights();
  } catch (e) { console.error("insights", e); }
}

/* ------------------------------- render ---------------------------------- */
function renderStatus() {
  const st = state.status;
  if (!st) return;
  const caps = st.capabilities;

  // Botón de salir: solo si la autenticación está activa.
  $("#logout-btn").classList.toggle("hidden", !(st.config && st.config.auth_enabled));

  const banner = $("#cap-banner");
  if (!caps.can_scan) {
    banner.className = "banner banner-error";
    banner.innerHTML = "<b>⚠ Requisitos incompletos para escanear.</b><ul>" +
      caps.messages.map((m) => `<li>${esc(m)}</li>`).join("") + "</ul>";
    banner.classList.remove("hidden");
  } else if (caps.is_admin === false) {
    banner.className = "banner banner-warn";
    banner.innerHTML = "<b>Escaneo activo.</b> Estás sin privilegios de administrador: " +
      "el inventario y las alertas funcionan; fijar la ARP de defensa requiere administrador.";
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }

  // Banner de exposición/autenticación
  const ab = $("#auth-banner");
  if (st.config.exposed_on_lan && !st.config.auth_enabled) {
    ab.innerHTML = "<b>El dashboard está expuesto en la LAN sin autenticación.</b> " +
      "Activá la autenticación (server.auth_required) o serví en 127.0.0.1.";
    ab.classList.remove("hidden");
  } else { ab.classList.add("hidden"); }

  const ul = $("#limitations");
  ul.innerHTML = (st.limitations || []).map((l) => `<li>${esc(l)}</li>`).join("");

  $("#stat-lastscan").textContent = relTime(st.scanner.last_scan_at);
  $("#stat-alerts").textContent = st.counts.alerts_unack;
}

function renderStats() {
  const online = state.devices.filter((d) => d.online).length;
  $("#stat-online").textContent = online;
  $("#stat-total").textContent = state.devices.length;
  const dayAgo = Date.now() - 86400e3;
  const recent = state.devices.filter((d) => d.first_seen && new Date(d.first_seen).getTime() >= dayAgo).length;
  $("#stat-new").textContent = recent;
  $("#stat-watched").textContent = state.devices.filter((d) => d.is_watched).length;
}

function effectiveType(d) { return d.detected_type || d.device_type || ""; }

/* Iconografía semántica calculada con toda la evidencia disponible. Así una
   cámara Dahua no termina como "equipo de red" y consola, TV, impresora o NAS
   no se pierden dentro de un IoT genérico. */
function deviceVisual(d) {
  const services = (d.services || []).map((item) =>
    `${item.name || ""} ${item.instance || ""}`).join(" ");
  const identity = [
    effectiveType(d), d.detected_model, d.display_name, d.detected_name,
    d.hostname, d.vendor, d.detected_manufacturer,
  ].filter(Boolean).join(" ").toLowerCase();
  const value = `${identity} ${services.toLowerCase()}`;

  if (/c[aá]mara|camera|hikvision|dahua|rtsp|onvif|nvr|dvr|timbre|doorbell/.test(value)) {
    return { key: "camera", bucket: "camera", icon: "📷", label: "Cámara" };
  }
  if (/playstation|\bps[345]\b|xbox|nintendo|switch|steam deck|consola|game console/.test(value)) {
    return { key: "console", bucket: "console", icon: "🎮", label: "Consola" };
  }
  if (/impresora|printer|laserjet|deskjet|officejet|epson|brother/.test(value)) {
    return { key: "printer", bucket: "printer", icon: "🖨️", label: "Impresora" };
  }
  // La identidad declarada pesa más que un puerto aislado. Muchos routers
  // exponen el 5000 y antes acababan etiquetados erróneamente como NAS.
  if (/router|gateway|access point|\bap\b|switch|mesh|repetidor|extender|red \(|tp-link|cudy/.test(identity)) {
    return { key: "network", bucket: "network", icon: "📡", label: "Router / red" };
  }
  if (/smart tv|\btv\b|televisor|roku|chromecast|fire ?tv|apple ?tv|streaming|airplay|airtunes/.test(value)) {
    return { key: "tv", bucket: "tv", icon: "📺", label: "TV / multimedia" };
  }
  if (/altavoz|speaker|homepod|echo|audio|sonos/.test(value)) {
    return { key: "speaker", bucket: "iot", icon: "🔊", label: "Audio inteligente" };
  }
  if (/iphone|ipad|android|tel[eé]fono|m[oó]vil|smartphone|tablet/.test(value)) {
    return { key: "mobile", bucket: "mobile", icon: "📱", label: "Teléfono / tablet" };
  }
  if (/laptop|notebook|desktop|comput|windows|\bpc\b|macbook|imac|servidor|raspberry/.test(value)) {
    return { key: "computer", bucket: "computer", icon: "💻", label: "Computadora" };
  }
  if (/\bnas\b|synology|qnap|storage|almacenamiento|servidor de archivos/.test(identity) ||
      /\bsmb\b|\bnfs\b|synology|qnap/.test(services.toLowerCase())) {
    return { key: "storage", bucket: "storage", icon: "🗄️", label: "NAS / almacenamiento" };
  }
  if (/router|gateway|access point|\bap\b|switch|mesh|repetidor|extender|red \(|tp-link|cudy/.test(value)) {
    return { key: "network", bucket: "network", icon: "📡", label: "Router / red" };
  }
  if (/iot|smart home|tuya|enchufe|sensor|bombilla|termostato|hogar/.test(value)) {
    return { key: "iot", bucket: "iot", icon: "💡", label: "IoT / hogar" };
  }
  return { key: "unknown", bucket: "unknown", icon: "❔", label: "Sin identificar" };
}

function typeBucket(d) { return deviceVisual(d).bucket; }

function deviceManufacturer(d) {
  return d.vendor_short || d.detected_manufacturer || d.vendor || "";
}

function networkIcon(d) {
  if (d.network_kind === "wifi") return "📶";
  if (d.network_kind === "ethernet") return "🔌";
  if (d.network_kind === "routed") return "🛣️";
  if (d.network_kind === "lan") return "↔";
  return "◷";
}

function confidenceLabel(value) {
  const n = Number(value || 0);
  if (n >= 85) return "alta";
  if (n >= 65) return "media";
  if (n > 0) return "baja";
  return "sin datos";
}

function fieldConfidence(d, field) {
  return Number((d.identity_confidence_by_field || {})[field] || 0);
}

function confidenceHint(d, field) {
  const value = fieldConfidence(d, field);
  return value ? `<small class="field-confidence">${esc(value)}% · ${esc(confidenceLabel(value))}</small>` : "";
}

function deviceMatchesFilters(d) {
  const q = $("#search").value.trim().toLowerCase();
  if ($("#filter-online").checked && !d.online) return false;
  if ($("#filter-watched").checked && !d.is_watched) return false;
  const tf = $("#type-filter").value;
  if (tf && typeBucket(d) !== tf) return false;
  const nf = $("#network-filter").value;
  if (nf && d.network_key !== nf) return false;
  const pf = $("#presence-filter").value;
  if (pf === "recent" && !(d.online && d.recently_connected)) return false;
  if (pf === "new" && !d.is_new_device) return false;
  if (pf === "long" && !(d.online && d.long_connection)) return false;
  if (pf === "online" && !d.online) return false;
  if (pf === "offline" && d.online) return false;
  if (pf === "offline_recent") {
    const lastDown = d.last_disconnected && new Date(d.last_disconnected).getTime();
    if (d.online || !lastDown || Date.now() - lastDown > 86400e3) return false;
  }
  const gf = $("#group-filter").value;
  if (gf && (d.device_group || "") !== gf) return false;
  if (!q) return true;
  return [d.ip, d.mac, d.custom_name, d.hostname, d.vendor, d.device_group,
    d.network_label, d.network_cidr,
    d.device_type, d.display_name, d.detected_name, d.detected_model, d.detected_type,
    ...(d.services || []).map((item) => item.name)]
    .filter(Boolean).some((v) => String(v).toLowerCase().includes(q));
}

function ipSortKey(ip) {
  const p = String(ip || "").split(".").map(Number);
  return p.length === 4 && p.every((n) => !isNaN(n)) ? p[0] * 2 ** 24 + p[1] * 2 ** 16 + p[2] * 256 + p[3] : 2 ** 32;
}

/* Comparadores por columna. Se comparten entre el desplegable de orden de las
   tarjetas y las cabeceras ordenables de la tabla. */
const SORTERS = {
  ip: (a, b) => ipSortKey(a.ip) - ipSortKey(b.ip),
  name: (a, b) => String(a.display_name).localeCompare(String(b.display_name), "es"),
  mac: (a, b) => String(a.mac || "").localeCompare(String(b.mac || "")),
  vendor: (a, b) => String(a.detected_manufacturer || a.vendor || "")
    .localeCompare(String(b.detected_manufacturer || b.vendor || ""), "es"),
  type: (a, b) => String(effectiveType(a)).localeCompare(String(effectiveType(b)), "es"),
  group: (a, b) => String(a.device_group || "").localeCompare(String(b.device_group || ""), "es"),
  network: (a, b) => String(a.network_label || "").localeCompare(String(b.network_label || ""), "es"),
  estado: (a, b) => (a.online === b.online ? 0 : a.online ? -1 : 1),
  recent: (a, b) => Number(new Date(b.connected_since || 0)) - Number(new Date(a.connected_since || 0)),
  duration: (a, b) => Number(b.current_session_seconds || 0) - Number(a.current_session_seconds || 0),
  confidence: (a, b) => Number(b.identity_confidence || 0) - Number(a.identity_confidence || 0),
  // Un equipo sin medición va al final, no delante de los que sí respondieron.
  latency: (a, b) => Number(a.latency_ms ?? Infinity) - Number(b.latency_ms ?? Infinity),
};

/* Lista filtrada y ordenada. Es la fuente única de las dos vistas y de las
   acciones en lote, para que "seleccionar todo" nunca abarque algo invisible. */
function visibleDevices() {
  const filtered = state.devices.filter(deviceMatchesFilters);
  if (state.layout === "table" && state.sortColumn) {
    const cmp = SORTERS[state.sortColumn] || SORTERS.ip;
    const dir = state.sortDir === "desc" ? -1 : 1;
    // Desempate estable por IP: sin él, dos filas iguales bailan en cada refresco.
    return filtered.sort((a, b) => (cmp(a, b) * dir) || SORTERS.ip(a, b));
  }
  const sort = $("#sort-devices").value;
  const cmp = SORTERS[sort] || SORTERS.ip;
  return filtered.sort((a, b) =>
    (a.online === b.online ? 0 : a.online ? -1 : 1) || cmp(a, b) || SORTERS.ip(a, b));
}

function renderDevices() {
  const shown = visibleDevices();
  const es = $("#empty-state");
  if (state.devices.length === 0) {
    es.innerHTML = '<p>No hay dispositivos en el inventario todavía.</p>' +
      '<p class="muted">Ejecutá un escaneo. Si no encuentra nada, revisá Npcap y tu conexión a la LAN.</p>';
    es.classList.remove("hidden");
  } else if (shown.length === 0) {
    es.innerHTML = '<p>Sin resultados para el filtro actual.</p>' +
      '<p class="muted">Probá con otro texto de búsqueda, grupo, o quitá los filtros.</p>';
    es.classList.remove("hidden");
  } else {
    es.classList.add("hidden");
  }

  // Contador anunciado: quien usa lector de pantalla no ve cuántas filas quedaron.
  const total = state.devices.length;
  const shownOnline = shown.filter((d) => d.online).length;
  const shownOffline = shown.length - shownOnline;
  $("#result-count").innerHTML = total ? `
    <span><strong>${shown.length}</strong>${shown.length === total ? "" : ` de ${total}`}
      dispositivo${shown.length === 1 ? "" : "s"}</span>
    <span class="result-online"><i></i>${shownOnline} en línea</span>
    ${shownOffline ? `<span class="result-offline">${shownOffline} fuera de línea</span>` : ""}
  ` : "";

  const esTabla = state.layout === "table";
  $("#device-list").classList.toggle("hidden", esTabla);
  $("#device-table-wrap").classList.toggle("hidden", !esTabla);
  if (esTabla) renderTable(shown); else renderCards(shown);
  updateBulkBar();
  renderActiveFilters();
  syncUrl();
}

function renderCards(shown) {
  const list = $("#device-list");
  list.innerHTML = shown.map(renderDeviceCard).join("");
  bindRowActions(list);
  list.querySelectorAll(".copyable").forEach((b) => {
    b.addEventListener("click", () => copyToClipboard(b.dataset.copy));
  });
}

/* La tabla existe porque comparar 30 equipos entre tarjetas obliga a barrer la
   pantalla en zigzag: con columnas alineadas el ojo baja en línea recta. Es lo
   que hacen los escáneres de red de escritorio, y además habilita seleccionar
   varios a la vez, imposible en la rejilla de tarjetas. */
function renderTable(shown) {
  const tbody = $("#device-tbody");
  tbody.innerHTML = shown.map((d) => {
    const nombre = esc(d.display_name);
    const marcado = state.selection.has(d.id);
    const visual = deviceVisual(d);
    const manufacturer = deviceManufacturer(d);
    return `<tr class="${d.is_blocked ? "row-blocked" : ""}${marcado ? " row-selected" : ""}" data-id="${d.id}">
      <td class="col-sel"><input type="checkbox" class="row-sel" data-id="${d.id}"
        ${marcado ? "checked" : ""} aria-label="Seleccionar ${nombre}" /></td>
      <td><span class="badge ${d.online ? "state-on" : "state-off"}">${d.online ? "● En línea" : "○ Fuera"}</span>
        ${d.is_blocked ? '<span class="badge blocked" title="Internet bloqueado">⛔</span>' : ""}
        ${d.is_watched ? '<span class="badge watched" title="Vigilado">👁️</span>' : ""}</td>
      <td class="cell-name" title="${nombre}">
        <span class="table-device-icon type-${visual.key}" aria-hidden="true">${visual.icon}</span>
        <span class="table-device-identity"><strong>${nombre}</strong>
          <small>${esc(manufacturer || visual.label)}</small></span></td>
      <td class="mono"><button class="copy-btn" data-copy="${esc(d.ip || "")}"
        title="Copiar IP">${esc(d.ip || "—")}</button></td>
      <td><span class="badge network ${esc(d.network_kind || "historical")}"
        title="${esc(d.network_cidr || "")}">${networkIcon(d)} ${esc(d.network_label || "Red anterior")}</span></td>
      <td class="mono"><button class="copy-btn" data-copy="${esc(d.mac)}"
        title="Copiar MAC">${esc(d.mac)}</button></td>
      <td title="${esc(d.detected_manufacturer || d.vendor || "")}">${esc(d.detected_manufacturer || d.vendor || "—")}</td>
      <td><span class="table-type">${visual.icon} ${esc(visual.label)}</span></td>
      <td>${d.device_group ? `<span class="badge group">${esc(d.device_group)}</span>` : "—"}</td>
      <td class="num">${d.latency_ms != null ? esc(d.latency_ms) + " ms"
        : (d.reachable === false ? '<span class="muted" title="Puede tener ICMP desactivado">sin ping</span>' : "—")}</td>
      <td>${d.online ? esc(elapsedFrom(d.connected_since)) : `<span class="muted">${esc(relTime(d.last_disconnected || d.last_seen))}</span>`}</td>
      <td class="col-actions">
        <button class="icon-btn presence-btn" data-id="${d.id}" title="Historial" aria-label="Historial de ${nombre}">◷</button>
        <button class="icon-btn identity-btn" data-id="${d.id}" title="Identidad" aria-label="Identidad de ${nombre}">⌕</button>
        <button class="icon-btn edit-btn" data-id="${d.id}" title="Editar" aria-label="Editar ${nombre}">✎</button>
      </td>
    </tr>`;
  }).join("");

  bindRowActions(tbody);
  tbody.querySelectorAll(".row-sel").forEach((box) => {
    box.addEventListener("click", (ev) => onRowSelect(ev, Number(box.dataset.id), shown));
  });
  tbody.querySelectorAll(".copy-btn").forEach((b) => {
    b.addEventListener("click", () => copyToClipboard(b.dataset.copy));
  });

  // Indicador de orden en la cabecera (aria-sort para lectores de pantalla).
  $$("#device-table thead th[data-sort]").forEach((th) => {
    const activa = th.dataset.sort === state.sortColumn;
    th.setAttribute("aria-sort", activa ? (state.sortDir === "desc" ? "descending" : "ascending") : "none");
    th.classList.toggle("sorted", activa);
    th.dataset.dir = activa ? state.sortDir : "";
  });
  const todos = shown.length > 0 && shown.every((d) => state.selection.has(d.id));
  const alguno = shown.some((d) => state.selection.has(d.id));
  const cabecera = $("#select-all");
  cabecera.checked = todos;
  cabecera.indeterminate = !todos && alguno;
}

function bindRowActions(root) {
  root.querySelectorAll(".edit-btn").forEach((b) => b.addEventListener("click", () => openEdit(Number(b.dataset.id))));
  root.querySelectorAll(".watch-btn").forEach((b) => b.addEventListener("click", () => toggleWatch(Number(b.dataset.id))));
  root.querySelectorAll(".wake-btn").forEach((b) => b.addEventListener("click", () => wakeDevice(Number(b.dataset.id))));
  root.querySelectorAll(".identity-btn,.identity-badge").forEach((b) => b.addEventListener("click", () => openIdentity(Number(b.dataset.id))));
  root.querySelectorAll(".presence-btn,.presence-badge").forEach((b) => b.addEventListener("click", () => openPresence(Number(b.dataset.id))));
}

/* --------------------------- filtros activos ----------------------------- */
/* Con los filtros plegados hace falta decir, sin abrirlos, qué está recortando
   la lista: si no, el usuario ve "8 de 44" y no entiende por qué faltan equipos. */
const FILTROS = [
  { id: "filter-online", etiqueta: () => "Solo en línea", activo: (el) => el.checked,
    limpiar: (el) => { el.checked = false; } },
  { id: "filter-watched", etiqueta: () => "Solo vigilados", activo: (el) => el.checked,
    limpiar: (el) => { el.checked = false; } },
  { id: "network-filter", etiqueta: (el) => `Red: ${el.options[el.selectedIndex].text}`,
    activo: (el) => !!el.value, limpiar: (el) => { el.value = ""; } },
  { id: "type-filter", etiqueta: (el) => `Tipo: ${el.options[el.selectedIndex].text}`,
    activo: (el) => !!el.value, limpiar: (el) => { el.value = ""; } },
  { id: "presence-filter", etiqueta: (el) => `Conexión: ${el.options[el.selectedIndex].text}`,
    activo: (el) => !!el.value, limpiar: (el) => { el.value = ""; } },
  { id: "group-filter", etiqueta: (el) => `Grupo: ${el.value}`,
    activo: (el) => !!el.value, limpiar: (el) => { el.value = ""; } },
  { id: "search", etiqueta: (el) => `Busca: “${el.value.trim()}”`,
    activo: (el) => !!el.value.trim(), limpiar: (el) => { el.value = ""; } },
];

function filtrosActivos() {
  return FILTROS.filter((f) => { const el = $(`#${f.id}`); return el && f.activo(el); });
}

function renderActiveFilters() {
  const activos = filtrosActivos();
  const cuenta = $("#filters-count");
  cuenta.hidden = activos.length === 0;
  cuenta.textContent = activos.length;
  const caja = $("#active-filters");
  caja.hidden = activos.length === 0;
  if (!activos.length) { caja.innerHTML = ""; return; }
  caja.innerHTML = activos.map((f) => {
    const el = $(`#${f.id}`);
    return `<button class="filter-chip" data-filtro="${f.id}"
      title="Quitar este filtro">${esc(f.etiqueta(el))}<span aria-hidden="true">✕</span></button>`;
  }).join("") +
    `<button class="filter-chip chip-clear" data-filtro="__todos">Quitar todos</button>`;
  caja.querySelectorAll(".filter-chip").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.dataset.filtro === "__todos") limpiarFiltros();
      else {
        const f = FILTROS.find((x) => x.id === b.dataset.filtro);
        if (f) f.limpiar($(`#${f.id}`));
        renderDevices();
      }
    });
  });
}

function limpiarFiltros() {
  FILTROS.forEach((f) => { const el = $(`#${f.id}`); if (el) f.limpiar(el); });
  renderDevices();
}

function toggleFilters(forzar) {
  const panel = $("#filters");
  const abierto = forzar != null ? forzar : panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !abierto);
  $("#filters-toggle").setAttribute("aria-expanded", String(abierto));
}

/* ------------------------- selección y lote ------------------------------ */
let lastSelectedId = null;

function onRowSelect(ev, id, shown) {
  // Shift+clic selecciona el rango desde la última marcada, como en cualquier
  // gestor de archivos: sin esto, marcar 20 equipos son 20 clics.
  if (ev.shiftKey && lastSelectedId != null) {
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
  const bar = $("#bulk-bar");
  const n = state.selection.size;
  bar.hidden = n === 0 || state.layout !== "table";
  $("#bulk-count").textContent = `${n} seleccionado${n === 1 ? "" : "s"}`;
}

function clearSelection() {
  state.selection.clear();
  lastSelectedId = null;
  renderDevices();
}

const BULK_LABEL = {
  block: "bloquear el internet de", unblock: "desbloquear",
  watch: "vigilar", unwatch: "dejar de vigilar", group: "reagrupar",
};

/* Accion inversa de cada accion en lote. `null` = no se puede deshacer sola
   (reagrupar necesita ademas el grupo anterior de CADA equipo, que se captura
   antes de tocar nada). */
const BULK_INVERSA = { block: "unblock", unblock: "block", watch: "unwatch", unwatch: "watch" };

/* Una accion en lote puede tocar decenas de equipos de golpe. Si te equivocas de
   selección, revertirlo a mano es tan costoso como el error: por eso se guarda
   lo justo para deshacerlo con un clic durante unos segundos.
   Solo se ofrece deshacer lo que DE VERDAD se aplico, nunca los que fallaron. */
let deshacer = null;
let deshacerTimer = null;

function ofrecerDeshacer(descripcion, revertir) {
  clearTimeout(deshacerTimer);
  deshacer = revertir;
  const barra = $("#undo-bar");
  $("#undo-text").textContent = descripcion;
  barra.hidden = false;
  // 20 s: suficiente para reaccionar, corto para no dejar una accion fantasma
  // colgando cuando el usuario ya siguió a otra cosa.
  deshacerTimer = setTimeout(cerrarDeshacer, 20000);
}

function cerrarDeshacer() {
  clearTimeout(deshacerTimer);
  deshacer = null;
  const barra = $("#undo-bar");
  if (barra) barra.hidden = true;
}

async function ejecutarDeshacer() {
  if (!deshacer) return;
  const accion = deshacer;
  cerrarDeshacer();
  const btn = $("#undo-btn");
  btn.disabled = true;
  try {
    await accion();
    toast("Acción deshecha", "good");
    await Promise.all([loadDevices(), loadRules(), loadAlerts()]);
  } catch (e) {
    toast("No se pudo deshacer: " + e.message, "bad");
  } finally { btn.disabled = false; }
}

async function runBulk(action) {
  const ids = [...state.selection];
  if (!ids.length) return;

  let grupo;
  // Grupo ANTERIOR de cada equipo, capturado antes de cambiar nada: sin esto,
  // deshacer un reagrupado dejaría a todos en el mismo grupo previo, que es otro
  // estado equivocado distinto del original.
  const gruposPrevios = new Map(
    ids.map((id) => [id, (state.devices.find((d) => d.id === id) || {}).device_group || ""]));
  // Estado completo antes de tocar nada, para poder restaurarlo tal cual.
  const estadoPrevio = new Map(ids.map((id) => {
    const d = state.devices.find((x) => x.id === id) || {};
    return [id, { is_watched: !!d.is_watched, is_blocked: !!d.is_blocked }];
  }));

  if (action === "group") {
    grupo = prompt(`Nombre del grupo para ${ids.length} dispositivo(s) (vacío para quitarlo):`);
    if (grupo === null) return;
  } else if (action === "block") {
    // Cortar el internet de varios equipos a la vez es difícil de deshacer a
    // ciegas: se confirma con el número exacto antes de tocar la red.
    const nombres = ids.slice(0, 5)
      .map((id) => (state.devices.find((d) => d.id === id) || {}).display_name)
      .filter(Boolean).join(", ");
    const resto = ids.length > 5 ? ` y ${ids.length - 5} más` : "";
    if (!confirm(`¿Bloquear el acceso a internet de ${ids.length} dispositivo(s)?

${nombres}${resto}`)) return;
  }

  try {
    const r = await api("/api/devices/bulk", {
      method: "POST",
      body: JSON.stringify({ action, device_ids: ids, device_group: grupo ?? null }),
    });
    const fallos = (r.failed || []).length;
    toast(r.message + (fallos ? ` · ${fallos} sin aplicar` : ""), fallos ? "warn" : "good");
    if (fallos) {
      // No basta con decir "algunos fallaron": hay que decir cuál y por qué.
      const motivo = r.failed[0].reason;
      toast(`Motivo del primer fallo: ${motivo}`, "warn");
    }

    const aplicados = r.succeeded || [];
    // Solo se deshace lo que REALMENTE cambió. Un equipo que ya estaba vigilado
    // antes del lote no debe quedar sin vigilar al deshacer: eso no es restaurar
    // el estado anterior, es dejar un tercer estado distinto y equivocado.
    const cambiaron = aplicados.filter((id) => {
      const previo = estadoPrevio.get(id);
      if (!previo) return false;
      if (action === "watch") return previo.is_watched !== true;
      if (action === "unwatch") return previo.is_watched === true;
      if (action === "block") return previo.is_blocked !== true;
      if (action === "unblock") return previo.is_blocked === true;
      return true;
    });

    if (aplicados.length && action === "group") {
      // Se revierte equipo por equipo a SU grupo anterior.
      const porGrupo = new Map();
      aplicados.forEach((id) => {
        const previo = gruposPrevios.get(id) ?? "";
        if (previo === (grupo || "")) return;   // ya estaba en ese grupo: nada que deshacer
        if (!porGrupo.has(previo)) porGrupo.set(previo, []);
        porGrupo.get(previo).push(id);
      });
      if (!porGrupo.size) { cerrarDeshacer(); }
      const movidos = [...porGrupo.values()].reduce((n, l) => n + l.length, 0);
      if (movidos) ofrecerDeshacer(
        `${movidos} equipo(s) movidos a “${grupo || "sin grupo"}”`,
        async () => {
          for (const [previo, lista] of porGrupo) {
            await api("/api/devices/bulk", { method: "POST", body: JSON.stringify(
              { action: "group", device_ids: lista, device_group: previo }) });
          }
        });
    } else if (cambiaron.length && BULK_INVERSA[action]) {
      const inversa = BULK_INVERSA[action];
      ofrecerDeshacer(
        `${cambiaron.length} equipo(s): ${BULK_LABEL[action] || action}`,
        () => api("/api/devices/bulk", { method: "POST", body: JSON.stringify(
          { action: inversa, device_ids: cambiaron }) }));
    }

    state.selection = new Set(r.failed.map((f) => f.device_id));
    await Promise.all([loadDevices(), loadRules(), loadAlerts()]);
  } catch (e) {
    toast(`No se pudo ${BULK_LABEL[action] || action} la selección: ${e.message}`, "bad");
  }
}

/* --------------------- vista, densidad y portapapeles -------------------- */
function setLayout(mode) {
  state.layout = mode === "table" ? "table" : "cards";
  try { localStorage.setItem("acl-layout", state.layout); } catch (_) {}
  $("#view-cards").classList.toggle("active", state.layout === "cards");
  $("#view-table").classList.toggle("active", state.layout === "table");
  $("#view-cards").setAttribute("aria-pressed", String(state.layout === "cards"));
  $("#view-table").setAttribute("aria-pressed", String(state.layout === "table"));
  $("#density-btn").hidden = state.layout !== "table";
  if (state.layout !== "table") state.selection.clear();
  renderDevices();
}

function setDensity(value) {
  state.density = value === "compact" ? "compact" : "comfortable";
  try { localStorage.setItem("acl-density", state.density); } catch (_) {}
  $("#device-table").classList.toggle("compact", state.density === "compact");
  $("#density-btn").title = state.density === "compact"
    ? "Densidad compacta (clic para cómoda)" : "Densidad cómoda (clic para compacta)";
}

async function copyToClipboard(text) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copiado: ${text}`, "good");
  } catch (_) {
    // El portapapeles puede estar bloqueado (contexto no seguro): no mentir.
    toast("El navegador no permitió copiar. Selecciónalo a mano.", "warn");
  }
}

/* Estado de la vista en la URL: permite recargar sin perder el filtro y pegarle
   el enlace a alguien con exactamente lo que estás mirando. */
function syncUrl() {
  const p = new URLSearchParams();
  const q = $("#search").value.trim();
  if (q) p.set("q", q);
  if (state.layout === "table") p.set("vista", "tabla");
  if ($("#group-filter").value) p.set("grupo", $("#group-filter").value);
  if ($("#network-filter").value) p.set("red", $("#network-filter").value);
  if ($("#type-filter").value) p.set("tipo", $("#type-filter").value);
  if ($("#presence-filter").value) p.set("presencia", $("#presence-filter").value);
  if ($("#filter-online").checked) p.set("online", "1");
  if ($("#filter-watched").checked) p.set("vigilados", "1");
  if (state.layout === "table" && state.sortColumn) p.set("orden", `${state.sortColumn}:${state.sortDir}`);
  const url = p.toString() ? `?${p}` : location.pathname;
  history.replaceState(null, "", url);
}

function restoreFromUrl() {
  const p = new URLSearchParams(location.search);
  if (p.get("q")) $("#search").value = p.get("q");
  if (p.get("grupo")) $("#group-filter").value = p.get("grupo");
  state.networkFromUrl = p.get("red");
  if (p.get("tipo")) $("#type-filter").value = p.get("tipo");
  if (p.get("presencia")) $("#presence-filter").value = p.get("presencia");
  $("#filter-online").checked = p.get("online") === "1";
  $("#filter-watched").checked = p.get("vigilados") === "1";
  const orden = p.get("orden");
  if (orden && orden.includes(":")) {
    const [col, dir] = orden.split(":");
    if (SORTERS[col]) { state.sortColumn = col; state.sortDir = dir === "desc" ? "desc" : "asc"; }
  }
  // Si se llega con filtros puestos (enlace compartido), el panel se abre solo
  // para que no parezca que faltan equipos sin motivo.
  if (filtrosActivos().length) toggleFilters(true);
  let layout = p.get("vista") === "tabla" ? "table" : null;
  if (!layout) { try { layout = localStorage.getItem("acl-layout"); } catch (_) {} }
  // Sin preferencia guardada la vista se elige por volumen: una rejilla de
  // tarjetas es agradable con diez equipos y agotadora con cuarenta, donde lo que
  // se quiere es comparar y actuar sobre varios. La decisión se toma una sola vez,
  // cuando llega el primer inventario, y a partir de ahí manda el usuario.
  if (!layout) state.autoLayoutPendiente = true;
  setLayout(layout || "cards");
  try { setDensity(localStorage.getItem("acl-density") || "comfortable"); } catch (_) { setDensity("comfortable"); }
}

/* La red se muestra en un lugar fijo. Estos distintivos quedan únicamente para
   estados excepcionales que requieren atención o una decisión. */
const MAX_BADGES = 4;

function deviceBadges(d) {
  const badges = [];
  if (d.is_blocked) badges.push(`<span class="badge blocked" title="Bloqueo IPv4 activo">⛔ Bloqueado</span>`);
  if (d.is_new_device) badges.push(`<button class="badge presence-new presence-badge" data-id="${d.id}" title="Primera detección en las últimas 24 h">Nuevo</button>`);
  if (d.is_watched) badges.push(`<span class="badge watched" title="Se avisa si este equipo se cae">👁 Vigilado</span>`);
  if (d.device_group) badges.push(`<span class="badge group">${esc(d.device_group)}</span>`);
  if (d.is_random_mac) badges.push(`<span class="badge random" title="MAC localmente administrada: suele ser un móvil rotando su dirección">MAC privada</span>`);
  // Presupuesto duro: más de tres etiquetas ya no se leen, se ven como manchas y
  // además descuadran la altura de las tarjetas, que es lo que da sensación de
  // desorden en una rejilla. El resto se resume en un "+N" con el detalle al pasar.
  if (badges.length > MAX_BADGES) {
    const ocultos = badges.length - MAX_BADGES;
    const resumen = [
      d.device_group ? `Grupo: ${d.device_group}` : null,
      d.is_random_mac ? "MAC privada" : null,
      d.is_watched ? "Vigilado" : null,
    ].filter(Boolean).slice(-ocultos).join(" · ");
    return badges.slice(0, MAX_BADGES)
      .concat(`<span class="badge more" title="${esc(resumen)}">+${ocultos}</span>`);
  }
  return badges;
}

function deviceDetails(d) {
  const details = [];
  if (d.detected_model) {
    details.push(`<span><small>Modelo</small><strong title="${esc(d.detected_model)}">${esc(d.detected_model)}</strong></span>`);
  }
  if (d.hostname && d.hostname !== d.display_name && d.hostname !== d.detected_name) {
    details.push(`<span><small>Hostname</small><strong title="${esc(d.hostname)}">${esc(d.hostname)}</strong></span>`);
  }
  if (!details.length && d.detected_name && d.detected_name !== d.display_name) {
    details.push(`<span><small>Nombre anunciado</small><strong title="${esc(d.detected_name)}">${esc(d.detected_name)}</strong></span>`);
  }
  return details.length
    ? details.join("")
    : '<span class="device-no-detail">No publicó modelo ni hostname</span>';
}

function renderDeviceCard(d) {
  const cls = ["device"]; if (d.online) cls.push("online"); if (d.is_blocked) cls.push("blocked");
  const who = esc(d.display_name);
  const watchLabel = d.is_watched ? "Dejar de vigilar" : "Vigilar (avisar si se cae)";
  const badges = deviceBadges(d);
  const visual = deviceVisual(d);
  const marca = deviceManufacturer(d);
  const connectionValue = d.online
    ? elapsedFrom(d.connected_since)
    : relTime(d.last_disconnected || d.last_seen);
  const latencyValue = d.latency_ms != null
    ? `${d.latency_ms} ms`
    : (d.reachable === false ? "Sin ping" : "Sin muestra");
  const identityValue = d.identity_confidence
    ? `${d.identity_confidence}%`
    : "Pendiente";
  return `
  <div class="${cls.join(" ")}">
    <div class="device-primary">
      <button class="device-type-icon type-${visual.key} identity-btn" data-id="${d.id}"
        title="Ver identidad de ${who}" aria-label="${visual.label}: ${who}">${visual.icon}</button>
      <div class="device-title-block">
        <button class="device-name-full identity-btn" data-id="${d.id}"
          title="Ver identidad y evidencias de ${who}">${who}</button>
        <div class="device-kind-line">
          <span>${esc(visual.label)}</span>
          ${marca ? `<span class="device-maker" title="${esc(d.detected_manufacturer || d.vendor || marca)}">${esc(marca)}</span>` : ""}
        </div>
      </div>
      <span class="device-state ${d.online ? "is-online" : "is-offline"}">
        <i aria-hidden="true"></i>${d.online ? "En línea" : "Fuera"}
      </span>
    </div>

    <div class="device-facts">
      <button class="device-fact copyable" data-copy="${esc(d.ip || "")}" title="Copiar IP">
        <span>Dirección IP</span><strong>${esc(d.ip || "Sin IP")}</strong>
      </button>
      <button class="device-fact copyable" data-copy="${esc(d.mac)}" title="Copiar MAC">
        <span>Dirección MAC</span><strong>${esc(d.mac)}</strong>
      </button>
    </div>

    <div class="device-details">${deviceDetails(d)}</div>

    <div class="device-metrics">
      <button class="device-metric presence-btn" data-id="${d.id}" title="Abrir historial de conexión">
        <span>${d.online ? "Conectado" : "Última vez"}</span><strong>${esc(connectionValue)}</strong>
      </button>
      <div class="device-metric">
        <span>Latencia</span><strong>${esc(latencyValue)}</strong>
      </div>
      <button class="device-metric identity-btn" data-id="${d.id}" title="Ver confianza y evidencias">
        <span>Identidad</span><strong>${esc(identityValue)}</strong>
      </button>
    </div>

    <div class="device-card-footer">
      <div class="device-tags">
        <span class="badge network ${esc(d.network_kind || "historical")}"
          title="${esc(d.network_cidr || "")}">${networkIcon(d)} ${esc(d.network_label || "Red anterior")}</span>
        ${badges.join("")}
      </div>
      <div class="device-actions" aria-label="Acciones de ${who}">
        <button class="icon-btn watch-btn ${d.is_watched ? "on" : ""}" data-id="${d.id}"
          aria-pressed="${d.is_watched ? "true" : "false"}"
          title="${watchLabel}" aria-label="${watchLabel}: ${who}">👁</button>
        <button class="icon-btn presence-btn" data-id="${d.id}"
          title="Historial y salud" aria-label="Historial de conexión de ${who}">◷</button>
        <button class="icon-btn identity-btn" data-id="${d.id}"
          title="Identidad, servicios y evidencias" aria-label="Identidad de ${who}">⌕</button>
        <button class="icon-btn wake-btn" data-id="${d.id}"
          title="Encender (Wake-on-LAN)" aria-label="Encender ${who} por Wake-on-LAN">⏻</button>
        <button class="icon-btn edit-btn" data-id="${d.id}"
          title="Editar nombre y grupo" aria-label="Editar ${who}">✎</button>
      </div>
    </div>
  </div>`;
}

function populateGroups() {
  const groups = [...new Set(state.devices.map((d) => d.device_group).filter(Boolean))].sort();
  const sel = $("#group-filter");
  const cur = sel.value;
  sel.innerHTML = '<option value="">Todos los grupos</option>' +
    groups.map((g) => `<option value="${esc(g)}">${esc(g)}</option>`).join("");
  if (groups.includes(cur)) sel.value = cur;
  $("#group-suggestions").innerHTML = groups.map((g) => `<option value="${esc(g)}">`).join("");
}

function populateNetworks() {
  const networks = new Map();
  state.devices.forEach((d) => {
    if (!d.network_key) return;
    const current = networks.get(d.network_key) || {
      label: d.network_label || d.network_key, online: 0, total: 0,
    };
    current.total += 1;
    if (d.online) current.online += 1;
    networks.set(d.network_key, current);
  });
  const sel = $("#network-filter");
  const cur = state.networkFromUrl || sel.value;
  const sorted = [...networks.entries()].sort((a, b) => {
    const ah = a[0].startsWith("historical:");
    const bh = b[0].startsWith("historical:");
    return Number(ah) - Number(bh) || a[1].label.localeCompare(b[1].label, "es");
  });
  sel.innerHTML = '<option value="">Todas las redes</option>' +
    sorted.map(([key, item]) => `<option value="${esc(key)}">${esc(item.label)} · ${item.online} en línea / ${item.total}</option>`).join("");
  if (networks.has(cur)) sel.value = cur;
  state.networkFromUrl = null;
}

/* Las alertas llegaban como una lista plana de eventos sueltos. Con un móvil que
   rota su MAC o un equipo que entra y sale, se acumulan cientos de avisos casi
   idénticos: al pasar de ~20 sin leer, el panel deja de informar y se ignora
   entero — justo las alertas que importaban quedan enterradas.
   Se agrupan por (equipo + tipo), con contador de repeticiones y la hora de la
   más reciente. Marcar el grupo como visto marca todas las de dentro. */
function groupAlerts(alerts) {
  const grupos = new Map();
  for (const a of alerts) {
    const clave = `${a.alert_type}|${a.device_id ?? "-"}`;
    let g = grupos.get(clave);
    if (!g) {
      g = { tipo: a.alert_type, device_id: a.device_id, severity: a.severity,
            message: a.message, ultima: a.timestamp, ids: [], sin_leer: 0 };
      grupos.set(clave, g);
    }
    g.ids.push(a.id);
    if (!a.acknowledged) g.sin_leer += 1;
    if (a.timestamp > g.ultima) { g.ultima = a.timestamp; g.message = a.message; }
    // Se conserva la severidad más alta del grupo.
    if (a.severity === "critical" || (a.severity === "warning" && g.severity === "info")) {
      g.severity = a.severity;
    }
  }
  return [...grupos.values()].sort((a, b) => {
    const peso = { critical: 0, warning: 1, info: 2 };
    return (peso[a.severity] ?? 3) - (peso[b.severity] ?? 3) || (a.ultima < b.ultima ? 1 : -1);
  });
}

function renderAlerts() {
  const box = $("#alert-list");
  const unack = state.alerts.filter((a) => !a.acknowledged).length;
  $("#alert-count").textContent = unack;
  const botonTodas = $("#alert-ack-all");
  if (botonTodas) botonTodas.hidden = unack === 0;
  if (!state.alerts.length) {
    box.innerHTML = '<p class="muted small">Sin alertas. Todo tranquilo.</p>';
    return;
  }
  const ico = { new_device: "🆕", device_down: "📴", arp_spoof_detected: "🛡" };
  const grupos = groupAlerts(state.alerts);
  box.innerHTML = grupos.slice(0, 25).map((g) => {
    const equipo = state.devices.find((d) => d.id === g.device_id);
    const titulo = equipo ? equipo.display_name : null;
    return `
    <div class="alert ${esc(g.severity)}${g.sin_leer ? "" : " seen"}">
      <span class="a-ico" aria-hidden="true">${ico[g.tipo] || "🔔"}</span>
      <div class="a-body">
        <div class="a-msg">${titulo ? `<strong>${esc(titulo)}</strong> — ` : ""}${esc(g.message)}</div>
        <div class="a-time">${esc(relTime(g.ultima))}${g.ids.length > 1
          ? ` · <span class="a-count" title="${g.ids.length} avisos iguales agrupados">×${g.ids.length}</span>` : ""}</div>
      </div>
      ${g.sin_leer ? `<button class="a-ack" data-ids="${g.ids.join(",")}"
        title="Marcar ${g.sin_leer} aviso(s) como vistos">Visto</button>` : ""}
    </div>`;
  }).join("");
  box.querySelectorAll(".a-ack").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      // Una sola petición para todo el grupo, no una por alerta.
      await api("/api/alerts/ack", {
        method: "POST",
        body: JSON.stringify({ alert_ids: b.dataset.ids.split(",").map(Number) }),
      });
      await Promise.all([loadAlerts(), loadStatus()]);
    } catch (e) {
      b.disabled = false;
      toast("No se pudo marcar la alerta: " + e.message, "bad");
    }
  }));
}

async function ackAllAlerts() {
  const pendientes = state.alerts.filter((a) => !a.acknowledged).length;
  if (!confirm("¿Marcar como vistas todas las alertas sin leer?")) return;
  const btn = $("#alert-ack-all");
  btn.disabled = true;
  try {
    // Sin cuerpo: el servidor marca todas las no leídas de una vez. El panel solo
    // tiene cargadas las 40 más recientes, así que enviar ids dejaría fuera al resto.
    const r = await api("/api/alerts/ack", { method: "POST", body: JSON.stringify({}) });
    toast(`${r.acknowledged} alerta(s) marcadas como vistas`, "good");
    await Promise.all([loadAlerts(), loadStatus()]);
  } catch (e) {
    toast("No se pudieron marcar: " + e.message, "bad");
  } finally { btn.disabled = false; }
}

const CHART_COLORS = ["#3d8bff","#37d67a","#ffb020","#ff5964","#a07aff","#22c3d6","#f078c8","#8bd450","#ff8a5b","#6f7f99"];

function vendorChartLabel(value) {
  const raw = String(value || "Desconocido");
  const known = [
    [/mac aleatoria|localmente administrada/i, "MAC privada / aleatoria"],
    [/dahua/i, "Dahua"],
    [/hikvision/i, "Hikvision"],
    [/huawei/i, "Huawei"],
    [/shenzhen cudy/i, "Cudy"],
    [/tuya/i, "Tuya"],
    [/tp-?link/i, "TP-Link"],
    [/apple/i, "Apple"],
  ];
  const matched = known.find(([pattern]) => pattern.test(raw));
  if (matched) return matched[1];
  const clean = raw
    .replace(/technolog(?:y|ies)/ig, "")
    .replace(/\b(co\.?|company|inc\.?|ltd\.?|limited|corp\.?|corporation)\b/ig, "")
    .replace(/[,\s]+$/g, "").replace(/\s{2,}/g, " ").trim();
  const label = clean || raw;
  return label.length > 24 ? label.slice(0, 23) + "…" : label;
}

function renderVendorChart(data) {
  const canvas = $("#vendor-chart");
  if (!state.chartReady || !window.Chart) { $("#chart-fallback").classList.remove("hidden"); return; }
  if (!data || !data.length) { return; }
  const top = data.slice(0, 8);
  const rest = data.slice(8).reduce((s, x) => s + x.n, 0);
  const fullLabels = top.map((x) => x.vendor);
  const labels = fullLabels.map(vendorChartLabel);
  const values = top.map((x) => x.n);
  if (rest) { labels.push("Otros"); fullLabels.push("Otros fabricantes"); values.push(rest); }

  if (state.vendorChart) {
    state.vendorChart.data.labels = labels;
    state.vendorChart.data.datasets[0].data = values;
    state.vendorChart.$fullVendorLabels = fullLabels;
    state.vendorChart.update();
    return;
  }
  // Los colores del gráfico salen del tema activo: con el tema claro, un borde y
  // una leyenda fijos en tonos oscuros quedaban ilegibles.
  const css = getComputedStyle(document.documentElement);
  const legendColor = css.getPropertyValue("--muted").trim() || "#93a3bd";
  const borderColor = css.getPropertyValue("--chart-border").trim() || "#182234";
  state.vendorChart = new window.Chart(canvas, {
    type: "doughnut",
    data: { labels, datasets: [{ data: values, backgroundColor: CHART_COLORS, borderColor, borderWidth: 2 }] },
    options: {
      responsive: true, maintainAspectRatio: false, cutout: "58%",
      plugins: {
        legend: { position: "bottom", labels: { color: legendColor, boxWidth: 12, font: { size: 11 } } },
        tooltip: { callbacks: {
          label: (context) => `${(state.vendorChart && state.vendorChart.$fullVendorLabels || fullLabels)[context.dataIndex]}: ${context.formattedValue}`,
        } },
      },
    },
  });
  state.vendorChart.$fullVendorLabels = fullLabels;
}

/* ----------------------- identidad y análisis ---------------------------- */
function renderInsights() {
  const useful = state.devices.filter((d) => d.detected_name || d.detected_type || d.detected_model);
  const high = state.devices.filter((d) => Number(d.identity_confidence || 0) >= 85);
  const latencies = state.devices.map((d) => Number(d.latency_ms)).filter((n) => Number.isFinite(n) && n >= 0);
  $("#ins-identified").textContent = useful.length;
  $("#ins-high").textContent = high.length;
  $("#ins-unknown").textContent = state.devices.filter((d) => typeBucket(d) === "unknown").length;
  $("#ins-latency").textContent = latencies.length
    ? `${(latencies.reduce((a, b) => a + b, 0) / latencies.length).toFixed(1)} ms` : "–";

  const router = state.router || {};
  const details = [];
  if (router.router_ip) details.push(["Gateway", router.router_ip]);
  if (router.manufacturer || router.model) details.push(["Equipo", [router.manufacturer, router.model].filter(Boolean).join(" ")]);
  if (router.provider_profile) details.push(["Perfil del operador", router.provider_profile]);
  if (router.firmware_ui) details.push(["Interfaz/Firmware", router.firmware_ui]);
  if (router.connection) details.push(["Conexión de esta PC", router.connection]);
  $("#router-details").innerHTML = details.length
    ? details.map(([k, v]) => `<span class="k">${esc(k)}</span><span class="v">${esc(v)}</span>`).join("")
    : `<span class="muted">${esc(router.reason || "Gateway no detectado")}</span>`;
  const routerLink = $("#router-admin-link");
  routerLink.classList.toggle("hidden", !router.admin_url);
  if (router.admin_url) routerLink.href = router.admin_url;
  const integration = router.integration || {};
  if (document.activeElement !== $("#ri-url")) {
    $("#ri-url").value = integration.base_url || router.admin_url || "";
  }
  if (document.activeElement !== $("#ri-user")) {
    $("#ri-user").value = integration.username || "";
  }
  const riStatus = $("#ri-status");
  if (integration.running) {
    riStatus.textContent = "Sincronizando la lista del router…";
    riStatus.className = "integration-status small";
  } else if (integration.last_error) {
    riStatus.textContent = `Último intento: ${integration.last_error}`;
    riStatus.className = "integration-status small bad";
  } else if (integration.last_report) {
    const r = integration.last_report;
    riStatus.textContent = `${r.read || 0} clientes leídos · ${r.matched_by_mac || 0} vinculados por MAC · ${r.with_names || 0} con nombre`;
    riStatus.className = "integration-status small good";
  } else if (integration.configured) {
    riStatus.textContent = integration.password_in_memory
      ? "Configurada; contraseña disponible solo hasta cerrar la aplicación."
      : "Configurada; introduce la contraseña para sincronizar.";
    riStatus.className = "integration-status muted small";
  } else {
    riStatus.textContent = "Sin configurar.";
    riStatus.className = "integration-status muted small";
  }

  const bandwidth = $("#bandwidth-ranking");
  if (router.per_device_bandwidth && (router.top_consumers || []).length) {
    bandwidth.innerHTML = router.top_consumers.map((item) => `<div class="ranking-row">
      <span class="ranking-name">${esc(item.name || item.ip)}</span>
      <span class="ranking-value">↓ ${esc(item.download_mbps)} Mbps</span>
      <span class="ranking-value">↑ ${esc(item.upload_mbps)} Mbps</span></div>`).join("");
  } else {
    bandwidth.innerHTML = `<div class="truth-box"><strong>Datos por dispositivo no disponibles todavía.</strong><br>
      ${esc(router.reason || "El router debe entregar contadores por cliente mediante una API autenticada.")}
      La conexión por cable mejora las mediciones de salud, pero Windows no ve el tráfico que el router conmuta entre otros equipos.</div>`;
  }

  /* Un equipo que NUNCA responde al ping casi siempre tiene el cortafuegos
     bloqueándolo (en Windows, la regla de eco ICMP viene desactivada de fábrica),
     no un problema de red. Mezclarlo con los que sí responden lo dejaba
     encabezando el ranking de "peor salud" para siempre y enterraba al equipo que
     de verdad va mal. Se separan en dos listas y se dice cuál es cuál. */
  const todas = [...((state.health && state.health.summaries) || [])];
  const nombreDe = (item) => {
    const d = state.devices.find((dev) => dev.id === item.device_id);
    return d ? d.display_name : `Dispositivo #${item.device_id}`;
  };
  const sigueEnRed = (item) => {
    const d = state.devices.find((dev) => dev.id === item.device_id);
    return !!(d && d.online);
  };
  const mudos = todas.filter((x) => Number(x.availability_pct || 0) === 0 && sigueEnRed(x));
  const medibles = todas.filter((x) => !mudos.includes(x))
    .sort((a, b) => Number(b.avg_loss_pct || 0) - Number(a.avg_loss_pct || 0)
      || Number(b.avg_latency_ms || 0) - Number(a.avg_latency_ms || 0));

  let html = "";
  if (medibles.length) {
    html += medibles.slice(0, 10).map((item) => `<div class="ranking-row">
      <span class="ranking-name" title="${esc(nombreDe(item))}">${esc(nombreDe(item))}</span>
      <span><span class="ranking-value">${item.avg_latency_ms == null ? "–" : esc(item.avg_latency_ms) + " ms"}</span><br><span class="ranking-sub">latencia media</span></span>
      <span><span class="ranking-value">${esc(item.availability_pct)}%</span><br><span class="ranking-sub">respuestas ping</span></span>
    </div>`).join("");
  }
  if (mudos.length) {
    html += `<details class="muted small" style="margin-top:10px">
      <summary>${mudos.length} equipo${mudos.length === 1 ? "" : "s"} en la red que no responde${mudos.length === 1 ? "" : "n"} al ping</summary>
      <p>Están conectados (responden al descubrimiento ARP), pero tienen el ping bloqueado
      por su cortafuegos. No es una avería y por eso no se puntúan como “mala salud”.</p>
      ${mudos.map((item) => `<div class="ranking-row">
        <span class="ranking-name" title="${esc(nombreDe(item))}">${esc(nombreDe(item))}</span>
        <span><span class="ranking-value">—</span><br><span class="ranking-sub">sin latencia medible</span></span>
        <span><span class="ranking-value">ARP</span><br><span class="ranking-sub">visto en la red</span></span>
      </div>`).join("")}
    </details>`;
  }
  $("#health-ranking").innerHTML = html ||
    '<p class="muted small">Pulsa “Medir salud ahora” para crear la primera muestra.</p>';

  const labels = {
    camera: "Cámaras", computer: "Computadoras", mobile: "Teléfonos/tablets",
    console: "Consolas", tv: "TV/multimedia", printer: "Impresoras",
    storage: "NAS/almacenamiento", iot: "IoT/hogar",
    network: "Infraestructura de red", unknown: "Sin identificar",
  };
  const icons = {
    camera: "📷", computer: "💻", mobile: "📱", console: "🎮", tv: "📺",
    printer: "🖨️", storage: "🗄️", iot: "💡", network: "📡", unknown: "❔",
  };
  const counts = Object.fromEntries(Object.keys(labels).map((key) => [key, 0]));
  state.devices.forEach((d) => { counts[typeBucket(d)] += 1; });
  $("#type-breakdown").innerHTML = Object.entries(labels).map(([key, label]) =>
    `<div class="type-chip"><span>${icons[key]} ${label}</span><strong>${counts[key]}</strong></div>`).join("");
}

async function identifyAll() {
  const button = $("#identify-all-btn");
  button.disabled = true; button.textContent = "Identificando…";
  try {
    const result = await api("/api/network/identify", { method: "POST" });
    toast(result.message || "Identificación completada", "good");
    await loadDevices(); renderInsights();
  } catch (e) { toast("No se pudo identificar la red: " + e.message, "bad"); }
  finally { button.disabled = false; button.textContent = "⌕ Identificar toda la red"; }
}

async function refreshHealth() {
  const button = $("#health-all-btn");
  button.disabled = true; button.textContent = "Midiendo…";
  try {
    const result = await api("/api/network/health/refresh", { method: "POST" });
    toast(`Salud medida en ${result.measured || 0} equipos`, "good");
    await Promise.all([loadDevices(), loadInsights(false)]);
  } catch (e) { toast("No se pudo medir la salud: " + e.message, "bad"); }
  finally { button.disabled = false; button.textContent = "◉ Medir salud ahora"; }
}

async function syncRouterIdentity(ev) {
  ev.preventDefault();
  const button = $("#ri-sync");
  const body = {
    base_url: $("#ri-url").value.trim(),
    username: $("#ri-user").value.trim(),
    password: $("#ri-password").value,
  };
  if (!body.base_url || !body.username || !body.password) {
    toast("Completa URL, usuario y contraseña del router.", "warn");
    return;
  }
  button.disabled = true;
  button.textContent = "Sincronizando…";
  try {
    const result = await api("/api/network/router/integration/sync", {
      method: "POST", body: JSON.stringify(body),
    });
    $("#ri-password").value = "";
    toast(
      `Router: ${result.matched_by_mac || 0}/${result.read || 0} clientes vinculados por MAC`,
      "good",
    );
    await Promise.all([loadDevices(), loadInsights(true)]);
  } catch (e) {
    $("#ri-password").value = "";
    toast("No se pudo sincronizar: " + e.message, "bad");
    await loadInsights(false);
  } finally {
    button.disabled = false;
    button.textContent = "Conectar y sincronizar";
  }
}

async function forgetRouterIdentity() {
  try {
    await api("/api/network/router/integration", { method: "DELETE" });
    $("#ri-password").value = "";
    $("#ri-user").value = "";
    toast("Integración del router olvidada.", "good");
    await loadInsights(false);
  } catch (e) {
    toast("No se pudo olvidar la integración: " + e.message, "bad");
  }
}

function openIdentity(id) {
  const d = state.devices.find((item) => item.id === id);
  if (!d) return;
  state.identityId = id;
  const visual = deviceVisual(d);
  $("#identity-title").textContent = `${visual.icon} ${d.display_name}`;
  $("#identity-meta").textContent = `${visual.label} · ${d.network_label || "Red anterior"}`;
  const evidence = d.identity_evidence || [];
  const services = d.services || [];
  const serviceDetail = (item) => {
    const detail = item.details || {};
    const bits = [];
    if (detail.title) bits.push(`título: ${detail.title}`);
    if (detail.server) bits.push(`servidor: ${detail.server}`);
    if (detail.auth_realm) bits.push(`acceso: ${detail.auth_realm}`);
    if (detail.tls && detail.tls.version) bits.push(detail.tls.version);
    return bits.join(" · ");
  };
  $("#identity-content").innerHTML = `
    <div class="detail-grid">
      <span class="k">Dirección IP</span><span class="v mono">${esc(d.ip || "Sin IP")}</span>
      <span class="k">Dirección MAC</span><span class="v mono">${esc(d.mac)}</span>
      <span class="k">Red</span><span class="v">${networkIcon(d)} ${esc(d.network_label || "Red anterior")}</span>
      <span class="k">Hostname</span><span class="v">${esc(d.hostname || "No anunciado")}</span>
      <span class="k">Nombre anunciado</span><span class="v">${esc(d.detected_name || "No anunciado")}${confidenceHint(d, "name")}</span>
      <span class="k">Tipo más probable</span><span class="v">${esc(effectiveType(d) || "Sin identificar")}${confidenceHint(d, "type")}</span>
      <span class="k">Fabricante</span><span class="v">${esc(d.detected_manufacturer || d.vendor || "Desconocido")}${confidenceHint(d, "manufacturer")}</span>
      <span class="k">Modelo</span><span class="v">${esc(d.detected_model || "No publicado")}${confidenceHint(d, "model")}</span>
      <span class="k">Mejor evidencia</span><span class="v">${esc(d.identity_confidence || 0)}% · ${confidenceLabel(d.identity_confidence)}</span>
      <span class="k">Salud</span><span class="v">${d.latency_ms == null ? "Sin muestra" : esc(d.latency_ms) + " ms"}${d.packet_loss_pct == null ? "" : ` · ${esc(d.packet_loss_pct)}% pérdida`}</span>
    </div>
    <div class="confidence-meter"><span style="width:${Math.max(0, Math.min(100, Number(d.identity_confidence || 0)))}%"></span></div>
    <h4>Evidencias</h4>
    <div class="evidence-list">${evidence.length ? evidence.map((item) => `<div class="evidence-item">
      <span class="evidence-source">${esc(item.source)}${item.observed_at ? `<small>vista ${relTime(item.observed_at)}</small>` : ""}</span><span>${esc(item.value)}</span><strong>${esc(item.confidence)}%</strong>
    </div>`).join("") : '<p class="muted small">Todavía no hay evidencias avanzadas. Ejecuta la identificación.</p>'}</div>
    <h4>Servicios observados</h4>
    <div class="service-list">${services.length ? services.map((item) => `<div class="service-item">
      <span>${esc(item.name)}${item.instance ? `<small>${esc(item.instance)}</small>` : ""}${serviceDetail(item) ? `<small>${esc(serviceDetail(item))}</small>` : ""}</span><span class="muted">${item.port ? `${esc(String(item.protocol || "tcp").toUpperCase())} ${esc(item.port)}` : "Anuncio de red"}</span><span></span>
    </div>`).join("") : '<p class="muted small">No publicó servicios conocidos.</p>'}</div>`;
  openModal("#identity-modal", "#identity-close-x");
}

function closeIdentity() { closeModal("#identity-modal"); state.identityId = null; }

async function identifyCurrent() {
  if (state.identityId == null) return;
  const id = state.identityId;
  const button = $("#identity-refresh-btn");
  button.disabled = true; button.textContent = "Identificando…";
  try {
    const result = await api(`/api/network/identify?device_id=${id}`, { method: "POST" });
    toast(result.message || "Identificación actualizada", "good");
    await loadDevices(); openIdentity(id);
  } catch (e) { toast("No se pudo identificar: " + e.message, "bad"); }
  finally { button.disabled = false; button.textContent = "Identificar nuevamente"; }
}

/* ------------------------ presencia e historial ------------------------- */
function sessionLabel(session) {
  if (session.active) {
    return `En línea desde ${absTime(session.connected_at)} · ${elapsedFrom(session.connected_at)}`;
  }
  return `${absTime(session.connected_at)} → ${absTime(session.disconnected_at)}`;
}

function renderPresenceDetail(d) {
  const sessions = d.sessions || [];
  const currentText = d.online
    ? `${absTime(d.connected_since)} · lleva ${elapsedFrom(d.connected_since)}`
    : "Actualmente fuera de línea";
  const sourceNote = d.session_source && d.session_source.startsWith("estimated")
    ? "El inicio de la sesión actual fue estimado porque el historial anterior estaba incompleto."
    : "El inicio de la sesión proviene de un evento registrado por el escáner.";
  const visual = deviceVisual(d);
  $("#presence-title").textContent = `${visual.icon} ${d.display_name}`;
  $("#presence-meta").textContent = `${d.ip || "sin IP"} · ${d.mac} · ${d.network_label || "Red anterior"}`;
  $("#presence-content").innerHTML = `
    <div class="presence-summary">
      <div><span class="k">Sesión actual</span><strong>${esc(currentText)}</strong></div>
      <div><span class="k">Primera detección</span><strong>${esc(absTime(d.first_seen))}</strong></div>
      <div><span class="k">Última desconexión</span><strong>${esc(absTime(d.last_disconnected))}</strong></div>
      <div><span class="k">Conexiones registradas</span><strong>${esc(d.connection_count || 0)}</strong></div>
      <div><span class="k">Inicios de sesión (24 h)</span><strong>${esc(d.connections_24h || 0)}</strong></div>
      <div><span class="k">Inicios de sesión (7 días)</span><strong>${esc(d.connections_7d || 0)}</strong></div>
    </div>
    <div class="presence-note">
      <strong>Precisión local aproximada.</strong> Altas: ±${esc(d.presence_accuracy_seconds)} s.
      Bajas: pueden tardar hasta ${esc(d.disconnection_delay_seconds)} s en confirmarse para evitar falsos cortes.
      ${esc(sourceNote)}
    </div>
    <h4>Línea de tiempo</h4>
    <div class="session-timeline">${sessions.length ? sessions.map((session) => `
      <div class="session-item ${session.active ? "active" : ""}">
        <span class="session-dot"></span>
        <div>
          <strong>${esc(sessionLabel(session))}</strong>
          <span>${session.active ? "Sesión actual" : `Duración: ${esc(durationText(session.duration_seconds))}`}${session.inferred ? " · estimada" : ""}</span>
        </div>
      </div>`).join("") : '<p class="muted small">Aún no existen sesiones registradas para este dispositivo.</p>'}</div>`;
}

/* Barra de presencia de 24 h: de un vistazo se ve cuándo estuvo conectado el
   equipo. Los tramos sin información se dibujan distintos de los de ausencia,
   porque "no estaba" y "no lo sabemos" no son lo mismo. */
function renderTimelineBar(data) {
  const inicio = new Date(data.window_start).getTime();
  const fin = new Date(data.window_end).getTime();
  const total = Math.max(1, fin - inicio);
  const conocido = new Date(data.known_from).getTime();
  const sinDatos = Math.max(0, Math.min(100, ((conocido - inicio) / total) * 100));

  const franjas = (data.segments || []).map((s) => {
    const desde = ((new Date(s.from).getTime() - inicio) / total) * 100;
    const ancho = ((new Date(s.to).getTime() - new Date(s.from).getTime()) / total) * 100;
    const titulo = `${absTime(s.from)} → ${s.active ? "ahora" : absTime(s.to)} · ${durationText(s.seconds)}` +
      (s.inferred ? " (estimado)" : "");
    return `<span class="tl-seg${s.inferred ? " inferred" : ""}" style="left:${desde.toFixed(3)}%;width:${Math.max(ancho, 0.4).toFixed(3)}%" title="${esc(titulo)}"></span>`;
  }).join("");

  const horas = [];
  for (let h = 0; h <= 24; h += 6) {
    horas.push(`<span class="tl-tick" style="left:${(h / 24) * 100}%">${String(new Date(inicio + (h / 24) * total).getHours()).padStart(2, "0")}h</span>`);
  }

  return `
    <div class="timeline-head">
      <strong>Presencia (${esc(data.hours)} h)</strong>
      <span class="muted small">${esc(data.uptime_pct)}% del tiempo conocido en línea · ${esc(durationText(data.online_seconds))}</span>
    </div>
    <div class="timeline-bar" role="img"
         aria-label="Presencia de las últimas ${esc(data.hours)} horas: ${esc(data.uptime_pct)} por ciento en línea">
      ${sinDatos > 0.5 ? `<span class="tl-unknown" style="left:0;width:${sinDatos.toFixed(3)}%" title="Sin datos: la aplicación no estaba registrando"></span>` : ""}
      ${franjas}
    </div>
    <div class="timeline-axis">${horas.join("")}</div>
    <div class="timeline-legend muted small">
      <span><i class="sw on"></i> en línea</span>
      <span><i class="sw off"></i> ausente</span>
      <span><i class="sw unk"></i> sin datos</span>
    </div>`;
}

/* Evolución de la latencia. La aplicación ya medía cada minuto y solo enseñaba
   el último valor: aquí se ve si un equipo va mal siempre o fue un pico. */
function renderLatencyChart(serie) {
  const canvas = $("#presence-chart");
  if (!canvas) return;
  if (state.detailChart) { state.detailChart.destroy(); state.detailChart = null; }
  const puntos = serie.points || [];
  const conDatos = puntos.filter((p) => p.latency_ms != null).length;
  const aviso = $("#presence-chart-note");
  if (!window.Chart || conDatos < 2) {
    canvas.classList.add("hidden");
    aviso.textContent = conDatos < 2
      ? "Aún no hay suficientes mediciones para dibujar la evolución. Pulsa “Medir salud ahora”."
      : "Gráfica no disponible.";
    aviso.classList.remove("hidden");
    return;
  }
  canvas.classList.remove("hidden");
  aviso.classList.add("hidden");

  const css = getComputedStyle(document.documentElement);
  const linea = css.getPropertyValue("--accent").trim() || "#3d8bff";
  const texto = css.getPropertyValue("--muted").trim() || "#93a3bd";
  const reja = css.getPropertyValue("--border").trim() || "#26344b";

  state.detailChart = new window.Chart(canvas, {
    type: "line",
    data: {
      labels: puntos.map((p) => new Date(p.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })),
      datasets: [{
        label: "Latencia (ms)",
        data: puntos.map((p) => p.latency_ms),   // null => hueco real, no cero
        borderColor: linea,
        backgroundColor: linea + "22",
        borderWidth: 2, pointRadius: 0, tension: 0.25, fill: true,
        spanGaps: false,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { ticks: { color: texto, maxTicksLimit: 8, font: { size: 10 } }, grid: { color: reja } },
        y: { beginAtZero: true, ticks: { color: texto, font: { size: 10 } }, grid: { color: reja },
             title: { display: true, text: "ms", color: texto, font: { size: 10 } } },
      },
      plugins: { legend: { display: false } },
    },
  });
}

async function openPresence(id) {
  const known = state.devices.find((item) => item.id === id);
  if (!known) return;
  state.presenceId = id;
  $("#presence-title").textContent = known.display_name;
  $("#presence-meta").textContent = `${known.ip || "sin IP"} · ${known.mac}`;
  $("#presence-content").innerHTML = '<p class="muted">Cargando historial…</p>';
  $("#presence-visual").innerHTML = "";
  openModal("#presence-modal", "#presence-close-x");
  try {
    const [detail, timeline, serie] = await Promise.all([
      api(`/api/devices/${id}`),
      api(`/api/devices/${id}/timeline?hours=24`).catch(() => null),
      api(`/api/devices/${id}/metrics?hours=24&buckets=96`).catch(() => null),
    ]);
    if (state.presenceId !== id) return;
    renderPresenceDetail(detail);
    if (timeline) $("#presence-visual").innerHTML = renderTimelineBar(timeline);
    if (serie) {
      const resumen = serie.summary || {};
      $("#presence-visual").insertAdjacentHTML("beforeend", `
        <div class="timeline-head" style="margin-top:14px">
          <strong>Latencia (24 h)</strong>
          <span class="muted small">${resumen.p50_latency_ms != null
            ? `habitual ${esc(resumen.p50_latency_ms)} ms · en lo peor (p95) ${esc(resumen.p95_latency_ms)} ms · máx ${esc(resumen.max_latency_ms)} ms`
            : "sin mediciones"}${resumen.availability_pct != null
            ? ` · respondió al ${esc(resumen.availability_pct)}%` : ""}</span>
        </div>
        <div class="detail-chart"><canvas id="presence-chart"></canvas></div>
        <p id="presence-chart-note" class="muted small hidden"></p>`);
      renderLatencyChart(serie);
    }
  } catch (e) {
    if (state.presenceId === id) {
      $("#presence-content").innerHTML = `<p class="muted">No se pudo cargar el historial: ${esc(e.message)}</p>`;
    }
  }
}

function closePresence() {
  closeModal("#presence-modal");
  state.presenceId = null;
  // Chart.js deja el canvas registrado: sin destruirlo, abrir el detalle de
  // varios equipos seguidos va acumulando gráficas vivas en memoria.
  if (state.detailChart) { state.detailChart.destroy(); state.detailChart = null; }
}

/* ------------------------------- edición --------------------------------- */
function openEdit(id) {
  const d = state.devices.find((x) => x.id === id);
  if (!d) return;
  state.editingId = id;
  $("#edit-meta").innerHTML = `${esc(d.ip || "—")} · ${esc(d.mac)} · ${esc(d.vendor || "fabricante desconocido")}`;
  $("#edit-name").value = d.custom_name || "";
  $("#edit-group").value = d.device_group || "";
  $("#edit-watched").checked = !!d.is_watched;
  openModal("#edit-modal", "#edit-name");
}
function closeEdit() { closeModal("#edit-modal"); state.editingId = null; }

async function saveEdit() {
  if (state.editingId == null) return;
  const id = state.editingId;
  const d = state.devices.find((x) => x.id === id);
  const body = { custom_name: $("#edit-name").value.trim(), device_group: $("#edit-group").value.trim() };
  const wantWatch = $("#edit-watched").checked;
  try {
    await api(`/api/devices/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    if (d && !!d.is_watched !== wantWatch) {
      await api(`/api/devices/${id}/watch`, { method: "POST", body: JSON.stringify({ watched: wantWatch }) });
    }
    closeEdit();
    toast("Dispositivo actualizado", "good");
    loadDevices();
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}

async function toggleWatch(id) {
  const d = state.devices.find((x) => x.id === id);
  if (!d) return;
  try {
    const r = await api(`/api/devices/${id}/watch`, {
      method: "POST", body: JSON.stringify({ watched: !d.is_watched }),
    });
    d.is_watched = r.is_watched;
    toast(r.is_watched ? "Equipo marcado como vigilado" : "Se dejó de vigilar el equipo", "good");
    renderDevices(); renderStats();
  } catch (e) { toast("No se pudo cambiar la vigilancia: " + e.message, "bad"); }
}

async function wakeDevice(id) {
  const d = state.devices.find((x) => x.id === id);
  if (!d) return;
  try {
    await api(`/api/devices/${id}/wake`, { method: "POST" });
    toast(`Magic packet enviado a ${d.display_name}`, "good");
  } catch (e) { toast("No se pudo enviar Wake-on-LAN: " + e.message, "bad"); }
}

/* ------------------------------- reglas y horarios ----------------------- */
function populateRuleTargets() {
  const sel = $("#rule-target");
  if (!sel) return;
  const cur = sel.value;
  const groups = [...new Set(state.devices.map((d) => d.device_group).filter(Boolean))].sort();
  const devs = [...state.devices].sort((a, b) => ipSortKey(a.ip) - ipSortKey(b.ip));
  let html = '<optgroup label="Grupos">';
  html += groups.map((g) => `<option value="group:${esc(g)}">Grupo · ${esc(g)}</option>`).join("") ||
    '<option disabled>(sin grupos)</option>';
  html += '</optgroup><optgroup label="Dispositivos">';
  html += devs.map((d) => `<option value="dev:${d.id}">${esc(d.display_name)} · ${esc(d.mac)}</option>`).join("");
  html += '</optgroup>';
  sel.innerHTML = html;
  if (cur) sel.value = cur;
}

function parseDays(s) {
  if (!s) return [];
  return String(s).split(",").map((x) => parseInt(x, 10)).filter((n) => n >= 0 && n <= 6);
}

function ruleTargetLabel(r) {
  if (r.device_group) return `Grupo · ${r.device_group}`;
  if (r.device_id != null) {
    const d = state.devices.find((x) => x.id === r.device_id);
    return d ? d.display_name : `Dispositivo #${r.device_id}`;
  }
  return "—";
}

function ruleTypeLabel(t) {
  return { schedule: "Horario", block: "Bloqueo activo", bandwidth_limit: "Límite no disponible" }[t] || t;
}

function ruleEnforcementText(r) {
  let targets = [];
  if (r.device_id != null) targets = state.devices.filter((d) => d.id === r.device_id);
  else if (r.device_group) targets = state.devices.filter((d) => d.device_group === r.device_group);
  const active = targets.filter((d) => d.is_blocked).length;
  if (r.rule_type === "schedule") {
    return active ? `Aplicado ahora a ${active} equipo${active === 1 ? "" : "s"}` : "Fuera del horario o pendiente";
  }
  if (!targets.length) return "Sin dispositivos disponibles";
  if (active === targets.length) return `Aplicado a ${active} equipo${active === 1 ? "" : "s"}`;
  if (active) return `Aplicación parcial (${active}/${targets.length})`;
  return "Pendiente de aplicación";
}

function renderRules() {
  const box = $("#rule-list");
  $("#rule-count").textContent = state.rules.length;
  if (!state.rules.length) { box.innerHTML = '<p class="muted small">Sin reglas configuradas.</p>'; return; }
  box.innerHTML = state.rules.map((r) => {
    const bits = [];
    if (r.rule_type === "schedule") {
      const days = parseDays(r.days_of_week).map((i) => DOW[i]).join(", ") || "todos los días";
      bits.push(`${esc(r.schedule_start || "?")}–${esc(r.schedule_end || "?")} · ${esc(days)}`);
    }
    if (r.rule_type === "bandwidth_limit") bits.push(`${esc(r.limit_kbps)} kbps`);
    bits.push(ruleEnforcementText(r));
    return `
    <div class="rule-item">
      <span class="badge type">${esc(ruleTypeLabel(r.rule_type))}</span>
      <div class="rule-body">
        <div class="rule-target">${esc(ruleTargetLabel(r))}</div>
        <div class="rule-detail muted small">${bits.join(" · ") || "—"}</div>
      </div>
      <button class="btn btn-sm rule-del" data-id="${r.id}">Eliminar</button>
    </div>`;
  }).join("");
  $$(".rule-del").forEach((b) => b.addEventListener("click", () => deleteRule(Number(b.dataset.id))));
}

/* Vista semanal: 7 columnas (días) con franjas por regla de horario. */
function renderCalendar() {
  const cal = $("#calendar");
  if (!cal) return;
  // Sin reglas de horario, una rejilla vacía de 500 px no comunica nada: se
  // sustituye por un estado vacío que dice qué falta y cómo se hace.
  const hayHorarios = state.rules.some((r) => r.rule_type === "schedule");
  $("#calendar-empty").classList.toggle("hidden", hayHorarios);
  $("#calendar-hint").classList.toggle("hidden", !hayHorarios);
  cal.classList.toggle("hidden", !hayHorarios);
  if (!hayHorarios) { cal.innerHTML = ""; return; }
  const HOURS = 24, PXH = 26; // alto por hora
  let html = '<div class="cal-axis">';
  for (let h = 0; h <= 24; h += 3) html += `<div class="cal-hr" style="top:${h * PXH}px">${String(h).padStart(2, "0")}:00</div>`;
  html += '</div>';
  const schedules = state.rules.filter((r) => r.rule_type === "schedule");
  for (let day = 0; day < 7; day++) {
    html += `<div class="cal-col"><div class="cal-col-h">${DOW[day]}</div><div class="cal-track" style="height:${HOURS * PXH}px">`;
    schedules.forEach((r, idx) => {
      const days = parseDays(r.days_of_week);
      if (days.length && !days.includes(day)) return;
      const bands = timeBands(r.schedule_start, r.schedule_end);
      const color = CHART_COLORS[idx % CHART_COLORS.length];
      bands.forEach(([a, b]) => {
        const top = (a / 60) * PXH, hgt = ((b - a) / 60) * PXH;
        html += `<div class="cal-band" style="top:${top}px;height:${Math.max(hgt, 3)}px;background:${color}33;border-color:${color}"
          title="${esc(ruleTargetLabel(r))}: ${esc(r.schedule_start)}–${esc(r.schedule_end)}">
          <span>${esc(r.schedule_start)}</span></div>`;
      });
    });
    html += '</div></div>';
  }
  cal.innerHTML = html;
}

function toMin(hhmm) {
  const m = /^(\d{2}):(\d{2})$/.exec(hhmm || "");
  return m ? (+m[1]) * 60 + (+m[2]) : null;
}
// Devuelve tramos [inicioMin, finMin] dentro de un día; parte los que cruzan medianoche.
function timeBands(start, end) {
  const a = toMin(start), b = toMin(end);
  if (a == null || b == null) return [];
  if (a === b) return [[0, 1440]];
  if (a < b) return [[a, b]];
  return [[a, 1440], [0, b]]; // overnight
}

async function createRule(ev) {
  ev.preventDefault();
  const type = $("#rule-type").value;
  const target = $("#rule-target").value;
  if (!target) { toast("Elegí un dispositivo o grupo", "warn"); return; }
  const body = { rule_type: type };
  if (target.startsWith("group:")) body.device_group = target.slice(6);
  else if (target.startsWith("dev:")) body.device_id = Number(target.slice(4));
  if (type === "schedule") {
    body.schedule_start = $("#rule-start").value;
    body.schedule_end = $("#rule-end").value;
    const days = [...$$(".dow:checked")].map((c) => c.value);
    if (!days.length) { toast("Seleccioná al menos un día", "warn"); return; }
    body.days_of_week = days.join(",");
  }
  try {
    const created = await api("/api/rules", { method: "POST", body: JSON.stringify(body) });
    const enforcement = created.enforcement || {};
    const kind = ["applied", "inactive"].includes(enforcement.status) ? "good" : "warn";
    toast(enforcement.message || "Regla agregada", kind);
    await loadDevices();
    await loadRules();
  } catch (e) { toast("No se pudo crear la regla: " + e.message, "bad"); }
}

async function deleteRule(id) {
  try {
    await api(`/api/rules/${id}`, { method: "DELETE" });
    toast("Regla eliminada; conexión restaurada si ya no hay otro bloqueo", "good");
    await loadDevices();
    await loadRules();
  } catch (e) { toast("No se pudo eliminar: " + e.message, "bad"); }
}

function onRuleTypeChange() {
  const t = $("#rule-type").value;
  $("#rule-sched-wrap").classList.toggle("hidden", t !== "schedule");
}

/* ------------------------------- herramientas ---------------------------- */
async function loadRoutedInterface() {
  const select = $("#routed-interface-select");
  const statusBox = $("#routed-interface-status");
  try {
    const r = await api("/api/network/routed-interface");
    const current = String(r.interface_preference || "auto");
    const recommended = (r.interfaces || []).find((item) => item.recommended);
    const autoLabel = recommended
      ? `Automático (recomendado) — ${recommended.name} · ${recommended.local_ip}`
      : "Automático (recomendado)";
    select.innerHTML = `<option value="auto">${esc(autoLabel)}</option>` +
      (r.interfaces || []).map((item) => {
        const kind = item.is_virtual ? "VPN/virtual" : "física";
        const mark = item.recommended ? " · recomendada" : "";
        return `<option value="${item.index}">${esc(item.name)} (IF ${item.index}) · ` +
          `${esc(item.local_ip)} · ${kind}${mark}</option>`;
      }).join("");
    select.value = [...select.options].some((option) => option.value === current)
      ? current : "auto";

    const route = (r.routes || [])[0];
    if (!r.enabled) {
      statusBox.textContent = "No hay una red secundaria configurada.";
      statusBox.className = "integration-status muted small";
    } else if (route && route.installed) {
      statusBox.textContent = `Activa: ${route.cidr} vía ${route.gateway} · ` +
        `${route.interface_name || "interfaz"} (IF ${route.interface_index}) · ${route.interface_ip}`;
      statusBox.className = "integration-status good small";
    } else {
      statusBox.textContent = `Ruta no disponible: ${(route && route.error) || "sin interfaz compatible"}`;
      statusBox.className = "integration-status bad small";
    }
  } catch (e) {
    statusBox.textContent = "No se pudo leer la ruta: " + e.message;
    statusBox.className = "integration-status bad small";
  }
}

async function saveRoutedInterface(ev) {
  ev.preventDefault();
  const button = $("#routed-interface-apply");
  button.disabled = true;
  button.textContent = "Aplicando…";
  try {
    const value = $("#routed-interface-select").value || "auto";
    const r = await api("/api/network/routed-interface", {
      method: "PUT",
      body: JSON.stringify({ interface: value }),
    });
    const route = (r.routes || [])[0];
    if (!route || !route.installed) {
      throw new Error((route && route.error) || "la ruta no pudo instalarse");
    }
    toast(`Ruta aplicada por ${route.interface_name} (IF ${route.interface_index})`, "good");
    await Promise.all([loadRoutedInterface(), loadDevices(), loadStatus()]);
  } catch (e) {
    toast("No se pudo cambiar la ruta: " + e.message, "bad");
    await loadRoutedInterface();
  } finally {
    button.disabled = false;
    button.textContent = "Aplicar y probar";
  }
}

async function runSpeedtest() {
  const btn = $("#speed-btn");
  btn.disabled = true; btn.textContent = "Midiendo…";
  try {
    const r = await api("/api/network/speedtest", { method: "POST" });
    $("#speed-result").classList.remove("hidden");
    $("#speed-lat").textContent = `${r.latency_ms} ms`;
    $("#speed-down").textContent = `${r.download_mbps} Mbps`;
    $("#speed-up").textContent = `${r.upload_mbps} Mbps`;
    toast("Test de velocidad completo", "good");
  } catch (e) {
    toast("No se pudo medir la velocidad: " + e.message, "bad");
  } finally {
    btn.disabled = false; btn.textContent = "Medir ahora";
  }
}

async function loadDefense() {
  try {
    const r = await api("/api/defense");
    $("#def-gw").textContent = r.gateway || "—";
    $("#def-base").textContent = r.baseline || "—";
    $("#def-cur").textContent = r.current || "—";
    const st = $("#def-state");
    if (r.gateway == null) { st.textContent = "sin gateway detectado"; st.className = "v"; }
    else if (r.spoofed) { st.textContent = "⚠ posible spoofing"; st.className = "v bad"; }
    else if (r.first_run) { st.textContent = "referencia fijada"; st.className = "v good"; }
    else { st.textContent = "✓ sin anomalías"; st.className = "v good"; }
  } catch (e) { toast("No se pudo leer la defensa: " + e.message, "bad"); }
}

async function defenseBaseline() {
  try { await api("/api/defense/baseline", { method: "POST" }); toast("Referencia ARP actualizada", "good"); loadDefense(); }
  catch (e) { toast("No se pudo fijar la referencia: " + e.message, "bad"); }
}

async function defensePin() {
  try {
    const r = await api("/api/defense/pin", { method: "POST" });
    toast("ARP fijada: " + (r.detail || "ok"), "good");
  } catch (e) { toast("No se pudo fijar la ARP (¿admin?): " + e.message, "bad"); }
}

async function loadNotif() {
  try {
    const r = await api("/api/notifications");
    const c = r.config || {};
    $("#n-tg-en").checked = !!(c.telegram && c.telegram.enabled);
    $("#n-tg-chat").value = (c.telegram && c.telegram.chat_id) || "";
    $("#n-ntfy-en").checked = !!(c.ntfy && c.ntfy.enabled);
    $("#n-ntfy-server").value = (c.ntfy && c.ntfy.server) || "https://ntfy.sh";
    $("#n-ntfy-topic").value = (c.ntfy && c.ntfy.topic) || "";
    $("#n-smtp-en").checked = !!(c.email && c.email.enabled);
    $("#n-smtp-host").value = (c.email && c.email.host) || "";
    $("#n-smtp-to").value = (c.email && c.email.to) || "";
    // Nota: los secretos (tokens/contraseñas) nunca vuelven del backend.
  } catch (e) { console.error("notif", e); }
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
    smtp_tls: $("#n-smtp-tls").checked,
  };
  // Solo mandamos secretos/campos sensibles si el usuario los completó (no pisar con vacío).
  const tok = $("#n-tg-token").value.trim(); if (tok) body.telegram_token = tok;
  const chat = $("#n-tg-chat").value.trim(); if (chat) body.telegram_chat_id = chat;
  const port = $("#n-smtp-port").value.trim(); if (port) body.smtp_port = port;
  const user = $("#n-smtp-user").value.trim(); if (user) body.smtp_user = user;
  const pass = $("#n-smtp-pass").value.trim(); if (pass) body.smtp_password = pass;
  const from = $("#n-smtp-from").value.trim(); if (from) body.smtp_from = from;
  return body;
}

async function saveNotif(ev) {
  ev.preventDefault();
  try {
    await api("/api/notifications", { method: "PUT", body: JSON.stringify(notifPayload()) });
    toast("Notificaciones guardadas", "good");
    $("#n-tg-token").value = ""; $("#n-smtp-pass").value = "";
    loadNotif();
  } catch (e) { toast("No se pudo guardar: " + e.message, "bad"); }
}

async function testNotif() {
  try {
    // Guardar primero para que la prueba use la configuración actual.
    await api("/api/notifications", { method: "PUT", body: JSON.stringify(notifPayload()) });
    const r = await api("/api/notifications/test", { method: "POST" });
    const ok = (r.results || []).filter((x) => x.ok).length;
    toast(`Prueba enviada: ${ok}/${(r.results || []).length} backend(s) OK`, ok ? "good" : "warn");
  } catch (e) { toast("No se pudo enviar la prueba: " + e.message, "bad"); }
}

/* ------------------------------- escaneo --------------------------------- */
async function doScan() {
  const btn = $("#scan-btn");
  btn.disabled = true; btn.classList.add("scanning");
  try {
    const r = await api("/api/network/scan", { method: "POST" });
    if (r && r.error) toast("Escaneo con error: " + r.error, "bad");
    else if (r && r.skipped) toast("Ya hay un escaneo en curso…", "warn");
    else {
      const n = (r.new || []).length, rc = (r.reconnected || []).length, dn = (r.disconnected || []).length;
      toast(`Escaneo: ${r.online_count} en línea · ${n} nuevo(s) · ${rc} reconexión(es) · ${dn} baja(s)`, "good");
    }
    await Promise.all([loadDevices(), loadStatus(), loadAlerts(), loadVendors()]);
  } catch (e) {
    toast("No se pudo escanear: " + e.message, "bad");
  } finally {
    btn.disabled = false; btn.classList.remove("scanning");
  }
}

async function logout() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch (_) {}
  location.href = "/login";
}

/* ------------------------------- WebSocket ------------------------------- */
/* Reconexión con retroceso exponencial + "jitter" y latido de vigilancia.
   Antes se reintentaba cada 4 s exactos: con el servidor caído eso son 15
   intentos por minuto por cada pestaña abierta, todos a la vez. Además, si la
   conexión moría en silencio (Wi-Fi que se va), `onclose` podía tardar minutos
   en dispararse y el panel se quedaba congelado diciendo "en vivo". */
const WS_PING_MS = 25000;      // el cliente saluda cada 25 s
const WS_SILENCE_MS = 70000;   // sin noticias en 70 s -> la damos por muerta
const WS_BASE_DELAY = 1000;
const WS_MAX_DELAY = 30000;

const ws = {
  socket: null,
  attempts: 0,
  pingTimer: null,
  watchdog: null,
  reconnectTimer: null,
  lastMessageAt: 0,
  closedByUs: false,
};

function wsClearTimers() {
  clearInterval(ws.pingTimer); ws.pingTimer = null;
  clearInterval(ws.watchdog); ws.watchdog = null;
}

function wsScheduleReconnect() {
  if (ws.reconnectTimer) return;
  ws.attempts += 1;
  // Retroceso exponencial acotado con jitter completo: reparte los reintentos de
  // varias pestañas en el tiempo en vez de sincronizarlos en la misma ráfaga.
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
  catch (_) { return wsScheduleReconnect(); }
  ws.socket = socket;
  ws.closedByUs = false;
  setConn(ws.attempts ? "down" : "connecting");

  socket.onopen = () => {
    ws.attempts = 0;
    ws.lastMessageAt = Date.now();
    setConn("live");
    ws.pingTimer = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) {
        try { socket.send("ping"); } catch (_) { /* se detecta por el vigía */ }
      }
    }, WS_PING_MS);
    // Vigía: si el servidor deja de contestar, forzamos el cierre para reconectar.
    ws.watchdog = setInterval(() => {
      if (Date.now() - ws.lastMessageAt > WS_SILENCE_MS) {
        ws.closedByUs = true;
        try { socket.close(); } catch (_) {}
      }
    }, 5000);
  };

  socket.onclose = () => { wsClearTimers(); wsScheduleReconnect(); };
  socket.onerror = () => { /* onclose siempre llega después; se gestiona allí */ };

  socket.onmessage = (ev) => {
    ws.lastMessageAt = Date.now();
    if (ev.data === "pong") return;
    let msg; try { msg = JSON.parse(ev.data); } catch (_) { return; }
    if (msg.type === "hello" && msg.data && msg.data.devices) {
      state.devices = msg.data.devices;
      populateNetworks(); renderDevices(); renderStats(); populateGroups(); populateRuleTargets(); renderInsights();
    } else if (msg.type === "scan") {
      const s = msg.data || {};
      (s.new || []).forEach((x) => toast(
        x.random_mac
          ? `Nueva MAC privada: ${x.label} (${x.ip})`
          : `Nuevo dispositivo: ${x.label} (${x.ip})`,
        x.random_mac ? "" : "warn"));
      (s.disconnected || []).forEach((x) => toast(`Se desconectó: ${x.label}`, ""));
      scheduleRefresh();
    }
  };
}

/* Varias novedades seguidas (escaneo + reglas + alertas) provocaban una ráfaga de
   peticiones repetidas. Se agrupan en una sola recarga. */
let refreshTimer = null;
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    Promise.all([loadDevices(), loadStatus(), loadAlerts(), loadVendors()]).catch(() => {});
  }, 400);
}

function setConn(kind, retryInSeconds) {
  const el = $("#conn-indicator");
  el.className = "conn-indicator " + (kind === "live" ? "live" : kind === "down" ? "down" : "");
  const label = kind === "live"
    ? "en vivo"
    : kind === "down"
      ? (retryInSeconds ? `reconectando en ${retryInSeconds} s…` : "reconectando…")
      : "conectando…";
  el.querySelector(".conn-label").textContent = label;
  el.title = kind === "live"
    ? "Actualizaciones en vivo activas"
    : "Sin stream en vivo: los datos se refrescan al recargar o al escanear";
}

/* ------------------------- paleta de comandos ---------------------------- */
/* Con 40 equipos, llegar a uno concreto son varios clics de filtro. La paleta
   permite escribir dos letras del nombre o un trozo de la IP y saltar directo,
   y de paso reúne las acciones globales en un solo sitio memorizable. */
const paleta = { items: [], indice: 0 };

function comandosGlobales() {
  return [
    { icono: "⟳", texto: "Escanear la red ahora", pista: "R", run: doScan },
    { icono: "⌕", texto: "Identificar toda la red", pista: "Análisis", run: identifyAll },
    { icono: "◉", texto: "Medir la salud de la red", pista: "Análisis", run: refreshHealth },
    { icono: "☰", texto: "Ver como tabla", pista: "V", run: () => setLayout("table") },
    { icono: "▦", texto: "Ver como tarjetas", pista: "V", run: () => setLayout("cards") },
    { icono: "◐", texto: "Cambiar el tema", pista: "T", run: cycleTheme },
    { icono: "📋", texto: "Ir al Inventario", pista: "1", run: () => switchView("inventario") },
    { icono: "📊", texto: "Ir a Análisis", pista: "2", run: () => switchView("analisis") },
    { icono: "🗓️", texto: "Ir a Reglas y horarios", pista: "3", run: () => switchView("reglas") },
    { icono: "🧰", texto: "Ir a Herramientas", pista: "4", run: () => switchView("herramientas") },
    { icono: "📤", texto: "Exportar dispositivos (CSV)", pista: "Descarga",
      run: () => { location.href = "/api/export/devices.csv"; } },
    { icono: "?", texto: "Ver los atajos de teclado", pista: "?", run: openHelp },
  ];
}

function construirPaleta(consulta) {
  const q = consulta.trim().toLowerCase();
  const acciones = comandosGlobales().filter((c) => !q || c.texto.toLowerCase().includes(q));
  const equipos = (!q ? [] : state.devices.filter((d) =>
    [d.display_name, d.ip, d.mac, d.hostname, d.vendor, d.device_group]
      .filter(Boolean).some((v) => String(v).toLowerCase().includes(q))
  )).slice(0, 8).map((d) => ({
    icono: d.online ? "●" : "○",
    texto: d.display_name,
    pista: `${d.ip || "sin IP"} · ${d.mac}`,
    run: () => openPresence(d.id),
  }));
  // Los dispositivos van primero cuando el usuario escribió algo: es lo que busca.
  return [...equipos, ...acciones].slice(0, 14);
}

function pintarPaleta() {
  const lista = $("#palette-list");
  if (!paleta.items.length) {
    lista.innerHTML = '<li class="palette-empty muted">Sin coincidencias.</li>';
    $("#palette-input").removeAttribute("aria-activedescendant");
    return;
  }
  lista.innerHTML = paleta.items.map((item, i) => `
    <li id="palette-op-${i}" role="option" class="palette-item${i === paleta.indice ? " active" : ""}"
        aria-selected="${i === paleta.indice}">
      <span class="palette-ico" aria-hidden="true">${esc(item.icono)}</span>
      <span class="palette-text">${esc(item.texto)}</span>
      <span class="palette-hint">${esc(item.pista || "")}</span>
    </li>`).join("");
  $("#palette-input").setAttribute("aria-activedescendant", `palette-op-${paleta.indice}`);
  const activo = lista.children[paleta.indice];
  if (activo && activo.scrollIntoView) activo.scrollIntoView({ block: "nearest" });
  Array.from(lista.children).forEach((li, i) => {
    li.addEventListener("click", () => { paleta.indice = i; ejecutarPaleta(); });
  });
}

function refrescarPaleta() {
  paleta.items = construirPaleta($("#palette-input").value);
  paleta.indice = 0;
  pintarPaleta();
}

function openPalette() {
  $("#palette-input").value = "";
  refrescarPaleta();
  openModal("#palette-modal", "#palette-input");
}

function closePalette() { closeModal("#palette-modal"); }

function ejecutarPaleta() {
  const item = paleta.items[paleta.indice];
  if (!item) return;
  closePalette();
  try { item.run(); } catch (e) { toast("No se pudo ejecutar: " + e.message, "bad"); }
}

function onPaletteKey(ev) {
  if (ev.key === "ArrowDown") {
    ev.preventDefault();
    paleta.indice = (paleta.indice + 1) % Math.max(1, paleta.items.length);
    pintarPaleta();
  } else if (ev.key === "ArrowUp") {
    ev.preventDefault();
    paleta.indice = (paleta.indice - 1 + paleta.items.length) % Math.max(1, paleta.items.length);
    pintarPaleta();
  } else if (ev.key === "Enter") {
    ev.preventDefault();
    ejecutarPaleta();
  }
}

function openHelp() {
  $("#shortcuts-enabled").checked = state.shortcutsEnabled;
  openModal("#help-modal", "#help-close");
}
function closeHelp() { closeModal("#help-modal"); }

function setShortcutsEnabled(activos) {
  state.shortcutsEnabled = !!activos;
  try { localStorage.setItem("acl-shortcuts", state.shortcutsEnabled ? "1" : "0"); } catch (_) {}
  toast(state.shortcutsEnabled
    ? "Atajos de una tecla activados"
    : "Atajos de una tecla desactivados (Ctrl+K sigue disponible)", "good");
}

/* ------------------------------- navegación ------------------------------ */
function switchView(name) {
  state.view = name;
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "reglas") loadRules();
  if (name === "analisis") loadInsights(false);
  if (name === "herramientas") { loadDefense(); loadNotif(); loadRoutedInterface(); }
}

/* ------------------------------- init ------------------------------------ */
function bindUI() {
  $("#scan-btn").addEventListener("click", doScan);
  $("#logout-btn").addEventListener("click", logout);
  $("#theme-btn").addEventListener("click", cycleTheme);
  $("#alert-ack-all").addEventListener("click", ackAllAlerts);
  $("#filters-toggle").addEventListener("click", () => toggleFilters());
  $("#filters-clear").addEventListener("click", limpiarFiltros);
  // Con muchos equipos, redibujar la lista en cada pulsación se notaba a tirones.
  $("#search").addEventListener("input", debounce(renderDevices, 150));
  $("#filter-online").addEventListener("change", renderDevices);
  $("#filter-watched").addEventListener("change", renderDevices);
  $("#network-filter").addEventListener("change", renderDevices);
  $("#type-filter").addEventListener("change", renderDevices);
  $("#presence-filter").addEventListener("change", renderDevices);
  $("#group-filter").addEventListener("change", renderDevices);
  $("#sort-devices").addEventListener("change", renderDevices);
  $("#edit-cancel").addEventListener("click", closeEdit);
  $("#edit-save").addEventListener("click", saveEdit);
  $("#edit-modal").addEventListener("click", (e) => { if (e.target.id === "edit-modal") closeEdit(); });
  $("#identity-modal").addEventListener("click", (e) => { if (e.target.id === "identity-modal") closeIdentity(); });
  $("#identity-close").addEventListener("click", closeIdentity);
  $("#identity-close-x").addEventListener("click", closeIdentity);
  $("#identity-refresh-btn").addEventListener("click", identifyCurrent);
  $("#presence-modal").addEventListener("click", (e) => { if (e.target.id === "presence-modal") closePresence(); });
  $("#presence-close").addEventListener("click", closePresence);
  $("#presence-close-x").addEventListener("click", closePresence);
  $("#identify-all-btn").addEventListener("click", identifyAll);
  $("#health-all-btn").addEventListener("click", refreshHealth);
  $("#router-refresh-btn").addEventListener("click", () => loadInsights(true));
  $("#router-integration-form").addEventListener("submit", syncRouterIdentity);
  $("#ri-forget").addEventListener("click", forgetRouterIdentity);

  $("#view-cards").addEventListener("click", () => setLayout("cards"));
  $("#view-table").addEventListener("click", () => setLayout("table"));
  $("#density-btn").addEventListener("click", () =>
    setDensity(state.density === "compact" ? "comfortable" : "compact"));
  $("#bulk-clear").addEventListener("click", clearSelection);
  $("#undo-btn").addEventListener("click", ejecutarDeshacer);
  $("#undo-close").addEventListener("click", cerrarDeshacer);
  $$("[data-bulk]").forEach((b) => b.addEventListener("click", () => runBulk(b.dataset.bulk)));
  $("#select-all").addEventListener("change", (ev) => {
    const shown = visibleDevices();
    if (ev.target.checked) shown.forEach((d) => state.selection.add(d.id));
    else shown.forEach((d) => state.selection.delete(d.id));
    renderDevices();
  });
  $$("#device-table thead th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.sort;
      if (state.sortColumn === col) state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
      else { state.sortColumn = col; state.sortDir = "asc"; }
      renderDevices();
    });
    // La cabecera es interactiva: debe poder accionarse con el teclado.
    th.tabIndex = 0;
    th.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); th.click(); }
    });
  });

  $$(".tab").forEach((t) => t.addEventListener("click", () => switchView(t.dataset.view)));
  $("#rule-form").addEventListener("submit", createRule);
  $("#rule-type").addEventListener("change", onRuleTypeChange);
  $("#speed-btn").addEventListener("click", runSpeedtest);
  $("#routed-interface-form").addEventListener("submit", saveRoutedInterface);
  $("#def-refresh").addEventListener("click", loadDefense);
  $("#def-baseline").addEventListener("click", defenseBaseline);
  $("#def-pin").addEventListener("click", defensePin);
  $("#notif-form").addEventListener("submit", saveNotif);
  $("#notif-test").addEventListener("click", testNotif);

  $("#palette-input").addEventListener("input", refrescarPaleta);
  $("#palette-input").addEventListener("keydown", onPaletteKey);
  $("#palette-modal").addEventListener("click", (e) => { if (e.target.id === "palette-modal") closePalette(); });
  $("#shortcuts-enabled").addEventListener("change", (e) => setShortcutsEnabled(e.target.checked));
  $("#help-close").addEventListener("click", closeHelp);
  $("#help-close-x").addEventListener("click", closeHelp);
  $("#help-modal").addEventListener("click", (e) => { if (e.target.id === "help-modal") closeHelp(); });

  document.addEventListener("keydown", (e) => {
    trapFocus(e);
    // Ctrl+K funciona siempre, incluso escribiendo: es la convención establecida.
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (openModalElement()) closeModal("#" + openModalElement().id);
      openPalette();
      return;
    }
    if (e.key === "Escape") {
      closeEdit(); closeIdentity(); closePresence(); closePalette(); closeHelp();
      return;
    }
    if (e.key === "Enter" && state.editingId != null) { saveEdit(); return; }
    // Atajos de una tecla: solo cuando no se está escribiendo en un campo y solo
    // si el usuario los tiene activados. WCAG 2.1.4 (nivel A) exige poder
    // desactivar los atajos de un solo carácter: con dictado por voz o un teclado
    // adaptado se disparan sin querer. Ctrl+K lleva modificador y queda exento.
    if (!state.shortcutsEnabled) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(tag);
    if (typing || e.ctrlKey || e.altKey || e.metaKey || openModalElement()) return;
    if (e.key === "/" || e.key === "f") { e.preventDefault(); $("#search").focus(); $("#search").select(); }
    else if (e.key === "r") { e.preventDefault(); doScan(); }
    else if (e.key === "t") { e.preventDefault(); cycleTheme(); }
    else if (e.key === "v") { e.preventDefault(); setLayout(state.layout === "table" ? "cards" : "table"); }
    else if (e.key === "?") { e.preventDefault(); openHelp(); }
    else if (e.key >= "1" && e.key <= "4") {
      const views = ["inventario", "analisis", "reglas", "herramientas"];
      switchView(views[Number(e.key) - 1]);
    }
  });
  onRuleTypeChange();
}

function init() {
  applyTheme(readTheme());
  try { state.shortcutsEnabled = localStorage.getItem("acl-shortcuts") !== "0"; } catch (_) {}
  bindUI();
  // Restaura filtros, vista y orden desde la URL o desde la última sesión.
  restoreFromUrl();
  // Chart.js va vendorizado y se carga con `defer` antes que este script.
  state.chartReady = typeof window.Chart !== "undefined";
  if (!state.chartReady) $("#chart-fallback").classList.remove("hidden");
  loadVendors();
  loadStatus();
  loadDevices();
  loadAlerts();
  loadRules();
  connectWS();
  setInterval(() => { loadStatus(); }, 15000);
  setInterval(() => {
    // Refresca los tiempos relativos ("hace 3 min"), pero no mientras el usuario
    // está usando la interfaz: redibujar le borraría la selección o el foco.
    if (state.view !== "inventario") return;
    if (openModalElement()) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(tag)) return;
    const selection = window.getSelection();
    if (selection && String(selection).length) return;
    renderDevices();
  }, 30000);
}

document.addEventListener("DOMContentLoaded", init);
