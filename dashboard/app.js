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

async function loadDevices() {
  try {
    state.devices = await api("/api/devices");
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

function typeBucket(d) {
  const value = `${effectiveType(d)} ${d.vendor || ""} ${d.detected_manufacturer || ""}`.toLowerCase();
  if (/c[aá]mara|hikvision|dahua|timbre/.test(value)) return "camera";
  if (/pc|comput|windows|laptop|desktop|servidor|nas|raspberry|mac\b/.test(value)) return "computer";
  if (/m[oó]vil|iphone|ipad|android|apple/.test(value)) return "mobile";
  if (/iot|tv|stream|echo|fire|cast|impresora|audio|consola|hogar/.test(value)) return "iot";
  if (/router|gateway|red \(|access point|tp-link|huawei \(m[oó]vil\/red/.test(value)) return "network";
  return "unknown";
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
    d.device_type, d.display_name, d.detected_name, d.detected_model, d.detected_type,
    ...(d.services || []).map((item) => item.name)]
    .filter(Boolean).some((v) => String(v).toLowerCase().includes(q));
}

function ipSortKey(ip) {
  const p = String(ip || "").split(".").map(Number);
  return p.length === 4 && p.every((n) => !isNaN(n)) ? p[0] * 2 ** 24 + p[1] * 2 ** 16 + p[2] * 256 + p[3] : 2 ** 32;
}

function renderDevices() {
  const list = $("#device-list");
  const sort = $("#sort-devices").value;
  const shown = state.devices.filter(deviceMatchesFilters).sort((a, b) => {
    if (a.online !== b.online) return a.online ? -1 : 1;
    if (sort === "name") return String(a.display_name).localeCompare(String(b.display_name), "es");
    if (sort === "recent") return Number(new Date(b.connected_since || 0)) - Number(new Date(a.connected_since || 0));
    if (sort === "duration") return Number(b.current_session_seconds || 0) - Number(a.current_session_seconds || 0);
    if (sort === "confidence") return Number(b.identity_confidence || 0) - Number(a.identity_confidence || 0);
    if (sort === "latency") return Number(a.latency_ms ?? 1e9) - Number(b.latency_ms ?? 1e9);
    return ipSortKey(a.ip) - ipSortKey(b.ip);
  });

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
  list.innerHTML = shown.map(renderDeviceCard).join("");
  $$(".edit-btn").forEach((b) => b.addEventListener("click", () => openEdit(Number(b.dataset.id))));
  $$(".watch-btn").forEach((b) => b.addEventListener("click", () => toggleWatch(Number(b.dataset.id))));
  $$(".wake-btn").forEach((b) => b.addEventListener("click", () => wakeDevice(Number(b.dataset.id))));
  $$(".identity-btn,.identity-badge").forEach((b) => b.addEventListener("click", () => openIdentity(Number(b.dataset.id))));
  $$(".presence-btn,.presence-badge").forEach((b) => b.addEventListener("click", () => openPresence(Number(b.dataset.id))));
}

function renderDeviceCard(d) {
  const badges = [];
  // El estado no puede depender SOLO del color (WCAG 1.4.1): se acompaña de un
  // símbolo distinto y de la palabra, para daltonismo y lectores de pantalla.
  badges.push(d.online
    ? '<span class="badge state-on">● En línea</span>'
    : '<span class="badge state-off">○ Fuera de línea</span>');
  const dtype = effectiveType(d);
  if (dtype) badges.push(`<span class="badge type">${esc(dtype)}</span>`);
  if (d.device_group) badges.push(`<span class="badge group">${esc(d.device_group)}</span>`);
  if (d.is_watched) badges.push(`<span class="badge watched" title="Equipo vigilado">👁️ vigilado</span>`);
  if (d.is_random_mac) badges.push(`<span class="badge random" title="MAC localmente administrada/aleatoria">MAC aleatoria</span>`);
  if (d.is_blocked) badges.push(`<span class="badge blocked" title="Bloqueo IPv4 activo">⛔ Internet bloqueado</span>`);
  if (d.is_new_device) badges.push(`<button class="badge presence-new presence-badge" data-id="${d.id}" title="Primera detección durante las últimas 24 horas">Nuevo</button>`);
  else if (d.online && d.recently_connected) badges.push(`<button class="badge presence-recent presence-badge" data-id="${d.id}" title="Sesión iniciada durante los últimos 15 minutos">Recién conectado</button>`);
  if (d.identity_confidence) badges.push(`<button class="badge identity identity-badge" data-id="${d.id}"
    title="Abrir evidencias de identificación">Identidad ${confidenceLabel(d.identity_confidence)} · ${d.identity_confidence}%</button>`);
  if (d.latency_ms != null) badges.push(`<span class="badge health-good" title="Última medición ICMP">${esc(d.latency_ms)} ms</span>`);
  else if (d.reachable === false) badges.push(`<span class="badge health-warn" title="Puede tener ICMP desactivado">Sin respuesta ping</span>`);
  const detectedBits = [];
  if (d.detected_name && d.detected_name !== d.display_name) detectedBits.push(`Nombre anunciado: <strong>${esc(d.detected_name)}</strong>`);
  if (d.detected_model) detectedBits.push(`Modelo: <strong>${esc(d.detected_model)}</strong>`);
  const cls = ["device"]; if (d.online) cls.push("online"); if (d.is_blocked) cls.push("blocked");
  const who = esc(d.display_name);
  const watchLabel = d.is_watched ? "Dejar de vigilar" : "Vigilar (avisar si se cae)";
  return `
  <div class="${cls.join(" ")}">
    <div class="device-head">
      <div class="device-name">
        <span class="status-dot ${d.online ? "online" : ""}" aria-hidden="true"></span>
        <span class="txt" title="${who}">${who}</span>
      </div>
      <div class="device-actions">
        <button class="icon-btn watch-btn ${d.is_watched ? "on" : ""}" data-id="${d.id}"
          aria-pressed="${d.is_watched ? "true" : "false"}"
          title="${watchLabel}" aria-label="${watchLabel}: ${who}">👁️</button>
        <button class="icon-btn presence-btn" data-id="${d.id}"
          title="Hora de conexión e historial" aria-label="Historial de conexión de ${who}">◷</button>
        <button class="icon-btn identity-btn" data-id="${d.id}"
          title="Identidad, servicios y evidencias" aria-label="Identidad de ${who}">⌕</button>
        <button class="icon-btn wake-btn" data-id="${d.id}"
          title="Encender (Wake-on-LAN)" aria-label="Encender ${who} por Wake-on-LAN">⏻</button>
        <button class="icon-btn edit-btn" data-id="${d.id}"
          title="Editar nombre y grupo" aria-label="Editar ${who}">✎</button>
      </div>
    </div>
    <div class="device-meta">
      <span class="k">IP</span><span class="v">${esc(d.ip || "—")}</span>
      <span class="k">MAC</span><span class="v">${esc(d.mac)}</span>
      <span class="k">Fabricante</span><span class="v">${esc(d.detected_manufacturer || d.vendor || "Desconocido")}</span>
      <span class="k">Hostname</span><span class="v">${esc(d.hostname || "—")}</span>
      <span class="k">Conexión</span><span class="v">${d.online
        ? `desde ${absTime(d.connected_since)} · lleva ${elapsedFrom(d.connected_since)}`
        : `fuera de línea · última baja ${relTime(d.last_disconnected || d.last_seen)}`}</span>
      <span class="k">Registro</span><span class="v">primera vez ${relTime(d.first_seen)} · visto ${relTime(d.last_seen)}</span>
    </div>
    ${detectedBits.length ? `<div class="device-detected">${detectedBits.join(" · ")}</div>` : ""}
    <div class="badges">${badges.join("")}</div>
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

function renderAlerts() {
  const box = $("#alert-list");
  const unack = state.alerts.filter((a) => !a.acknowledged).length;
  $("#alert-count").textContent = unack;
  if (!state.alerts.length) { box.innerHTML = '<p class="muted small">Sin alertas.</p>'; return; }
  const ico = { new_device: "🆕", device_down: "📴", arp_spoof_detected: "🛡️" };
  box.innerHTML = state.alerts.slice(0, 30).map((a) => `
    <div class="alert ${esc(a.severity)}">
      <span class="a-ico">${ico[a.alert_type] || "🔔"}</span>
      <div class="a-body">
        <div class="a-msg">${esc(a.message)}</div>
        <div class="a-time">${absTime(a.timestamp)}</div>
      </div>
      ${a.acknowledged ? "" : `<button class="a-ack" data-id="${a.id}">Visto</button>`}
    </div>`).join("");
  $$(".a-ack").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/alerts/${b.dataset.id}/ack`, { method: "POST" }); loadAlerts(); loadStatus(); }
    catch (e) { toast("No se pudo marcar la alerta: " + e.message, "bad"); }
  }));
}

const CHART_COLORS = ["#3d8bff","#37d67a","#ffb020","#ff5964","#a07aff","#22c3d6","#f078c8","#8bd450","#ff8a5b","#6f7f99"];

function renderVendorChart(data) {
  const canvas = $("#vendor-chart");
  if (!state.chartReady || !window.Chart) { $("#chart-fallback").classList.remove("hidden"); return; }
  if (!data || !data.length) { return; }
  const top = data.slice(0, 8);
  const rest = data.slice(8).reduce((s, x) => s + x.n, 0);
  const labels = top.map((x) => x.vendor.length > 22 ? x.vendor.slice(0, 21) + "…" : x.vendor);
  const values = top.map((x) => x.n);
  if (rest) { labels.push("Otros"); values.push(rest); }

  if (state.vendorChart) {
    state.vendorChart.data.labels = labels;
    state.vendorChart.data.datasets[0].data = values;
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
      plugins: { legend: { position: "bottom", labels: { color: legendColor, boxWidth: 12, font: { size: 11 } } } },
    },
  });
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

  const summaries = [...((state.health && state.health.summaries) || [])]
    .sort((a, b) => Number(b.avg_loss_pct || 0) - Number(a.avg_loss_pct || 0)
      || Number(b.avg_latency_ms || 0) - Number(a.avg_latency_ms || 0));
  $("#health-ranking").innerHTML = summaries.length ? summaries.slice(0, 10).map((item) => {
    const d = state.devices.find((dev) => dev.id === item.device_id);
    return `<div class="ranking-row">
      <span class="ranking-name" title="${esc(d ? d.display_name : `#${item.device_id}`)}">${esc(d ? d.display_name : `Dispositivo #${item.device_id}`)}</span>
      <span><span class="ranking-value">${item.avg_latency_ms == null ? "–" : esc(item.avg_latency_ms) + " ms"}</span><br><span class="ranking-sub">latencia media</span></span>
      <span><span class="ranking-value">${esc(item.availability_pct)}%</span><br><span class="ranking-sub">respuestas ping</span></span>
    </div>`;
  }).join("") : '<p class="muted small">Pulsa “Medir salud ahora” para crear la primera muestra.</p>';

  const labels = { camera: "Cámaras", computer: "Computadoras/servidores", mobile: "Móviles/Apple", iot: "IoT/multimedia", network: "Infraestructura de red", unknown: "Sin identificar" };
  const icons = { camera: "📷", computer: "💻", mobile: "📱", iot: "💡", network: "🌐", unknown: "❓" };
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
  $("#identity-title").textContent = d.display_name;
  $("#identity-meta").textContent = `${d.ip || "sin IP"} · ${d.mac}`;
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
  $("#presence-title").textContent = d.display_name;
  $("#presence-meta").textContent = `${d.ip || "sin IP"} · ${d.mac}`;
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

async function openPresence(id) {
  const known = state.devices.find((item) => item.id === id);
  if (!known) return;
  state.presenceId = id;
  $("#presence-title").textContent = known.display_name;
  $("#presence-meta").textContent = `${known.ip || "sin IP"} · ${known.mac}`;
  $("#presence-content").innerHTML = '<p class="muted">Cargando historial…</p>';
  openModal("#presence-modal", "#presence-close-x");
  try {
    const detail = await api(`/api/devices/${id}`);
    if (state.presenceId === id) renderPresenceDetail(detail);
  } catch (e) {
    if (state.presenceId === id) {
      $("#presence-content").innerHTML = `<p class="muted">No se pudo cargar el historial: ${esc(e.message)}</p>`;
    }
  }
}

function closePresence() {
  closeModal("#presence-modal");
  state.presenceId = null;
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
      renderDevices(); renderStats(); populateGroups(); populateRuleTargets(); renderInsights();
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

/* ------------------------------- navegación ------------------------------ */
function switchView(name) {
  state.view = name;
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "reglas") loadRules();
  if (name === "analisis") loadInsights(false);
  if (name === "herramientas") { loadDefense(); loadNotif(); }
}

/* ------------------------------- init ------------------------------------ */
function bindUI() {
  $("#scan-btn").addEventListener("click", doScan);
  $("#logout-btn").addEventListener("click", logout);
  $("#theme-btn").addEventListener("click", cycleTheme);
  // Con muchos equipos, redibujar la lista en cada pulsación se notaba a tirones.
  $("#search").addEventListener("input", debounce(renderDevices, 150));
  $("#filter-online").addEventListener("change", renderDevices);
  $("#filter-watched").addEventListener("change", renderDevices);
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

  $$(".tab").forEach((t) => t.addEventListener("click", () => switchView(t.dataset.view)));
  $("#rule-form").addEventListener("submit", createRule);
  $("#rule-type").addEventListener("change", onRuleTypeChange);
  $("#speed-btn").addEventListener("click", runSpeedtest);
  $("#def-refresh").addEventListener("click", loadDefense);
  $("#def-baseline").addEventListener("click", defenseBaseline);
  $("#def-pin").addEventListener("click", defensePin);
  $("#notif-form").addEventListener("submit", saveNotif);
  $("#notif-test").addEventListener("click", testNotif);

  document.addEventListener("keydown", (e) => {
    trapFocus(e);
    if (e.key === "Escape") { closeEdit(); closeIdentity(); closePresence(); return; }
    if (e.key === "Enter" && state.editingId != null) { saveEdit(); return; }
    // Atajos globales: solo cuando no se está escribiendo en un campo.
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(tag);
    if (typing || e.ctrlKey || e.altKey || e.metaKey || openModalElement()) return;
    if (e.key === "/" || e.key === "f") { e.preventDefault(); $("#search").focus(); $("#search").select(); }
    else if (e.key === "r") { e.preventDefault(); doScan(); }
    else if (e.key === "t") { e.preventDefault(); cycleTheme(); }
    else if (e.key >= "1" && e.key <= "4") {
      const views = ["inventario", "analisis", "reglas", "herramientas"];
      switchView(views[Number(e.key) - 1]);
    }
  });
  onRuleTypeChange();
}

function init() {
  applyTheme(readTheme());
  bindUI();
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
