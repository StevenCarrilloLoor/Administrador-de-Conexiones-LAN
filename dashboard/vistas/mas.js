/* mas.js: «Más», el quinto botón del móvil. Aquí está todo lo que en la PC va en el menú lateral. */
"use strict";

const MAS = [
  ["En casa", "home", "view:casa", "Quién está y desde cuándo", "casa"],
  ["Reglas y horarios", "calendar", "view:reglas", "Quitar internet a un equipo, ahora o por horas"],
  ["Seguridad y análisis", "shield", "view:analisis", "Qué arreglar, puertos abiertos y cómo responde la red"],
  ["Avisos en el móvil", "bell", "view:avisos", "Que te llegue al teléfono cuando pase algo", "avisos"],
  ["Wi‑Fi de casa", "wifi", "view:wifi", "Qué tal llega a cada sitio", "wifi"],
  ["Ajustes", "sliders", "view:ajustes", "Red, router, copias y cuenta"],
];
registrarVista("mas", {
  pintar() {
    paint($("#mas-lista"), MAS.filter(([, , , , falta]) => !falta || vistas[falta]).map(([t, ico, go, nota]) =>
      `<li><button type="button" class="mas-fila" data-go="${go}">${icon(ico)}<span><b>${esc(t)}</b><span>${esc(nota)}</span></span>${icon("chev-right", "ico-sm")}</button></li>`).join(""));
    const st = state.status || {}, conCuenta = !!(st.config && st.config.auth_enabled);
    $("#mas-salir").hidden = !conCuenta;
    $("#mas-pie").textContent = [$("#nc-name").textContent ? `Red actual: ${$("#nc-name").textContent}` : "", $("#nc-scan-text").textContent, st.version ? `Versión ${st.version}` : ""].filter(Boolean).join(". ");
  },
});
acciones.salir = () => $("#logout-btn").click();
