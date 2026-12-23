/* avisos.js: «Avisos en el móvil», paso a paso: elegir por dónde, conectar y comprobar que llega.
   Lo guardado lo lee loadNotif() (app.js) y queda en state.notif; aquí solo está en qué paso se va.
   Una clave guardada no se enseña ni se manda de vuelta: solo viaja la que se escribe. */
"use strict";

/* paso: 0 hasta saber qué hay guardado. fase (solo en el 3): lista · enviando · pregunta · si · no · nosale · rechazada · sinrespuesta */
const avi = { paso: 0, via: "ntfy", fase: "", prueba: null, form: null, borrador: {}, claves: {}, ocupado: false };

const AVI_VIA = {
  ntfy: { nombre: "ntfy", en: "ntfy", activa: "ntfy_enabled", paso2: "Conecta tu móvil", ver: "Ver el código", destino: "Tu móvil", servicio: "ntfy",
    mira: "Mira el móvil. Tiene que salir este aviso:", bien: "Tu móvil ya recibe los avisos", no: "No llegó al móvil", falta: "el móvil", sigue: "El canal y tu móvil siguen conectados aunque vuelvas atrás." },
  telegram: { nombre: "Telegram", en: "Telegram", activa: "telegram_enabled", paso2: "Conecta tu Telegram", ver: "Ver los datos", destino: "Tu Telegram", servicio: "Telegram", ico: "send",
    mira: "Abre en Telegram el chat de tu bot. Tiene que salir este mensaje:", bien: "Tu Telegram ya recibe los avisos", no: "No llegó a tu Telegram", falta: "Telegram", sigue: "Lo guardado no cambia aunque vuelvas atrás." },
  email: { nombre: "Correo", en: "correo", activa: "smtp_enabled", paso2: "Conecta tu correo", ver: "Ver los datos", destino: "Tu buzón", servicio: ["Servidor de correo", "Servidor"], ico: "mail",
    mira: "Mira tu buzón. Tiene que estar este correo:", bien: "Tu correo ya recibe los avisos", no: "No llegó a tu buzón", falta: "el correo", sigue: "Lo guardado no cambia aunque vuelvas atrás." },
};
const AVI_AVISA = "cuando se cae un equipo vigilado, vuelve internet o aparece un equipo nuevo. Los nuevos con dirección cambiante, como muchos teléfonos, no avisan: salen en Alertas.";
const AVI_APARTE = "En la pantalla «En casa» puedes pedir también quién llega o se va y el resumen de cada noche.";
const AVI_NTFY = "https://ntfy.sh";

/* ---- Lo guardado ---- */
const aviCfg = (via) => ((state.notif && state.notif.config) || {})[via] || {};
const aviFalta = (via) => ((state.notif && state.notif.missing) || {})[via] || "";
/** ¿Puede avisar por aquí? Encendida y sin que le falte nada. */
const aviEncendida = (via) => !!aviCfg(via).enabled && !aviFalta(via);
const aviCanal = () => String(aviCfg("ntfy").topic || "");
const aviServidor = () => String(aviCfg("ntfy").server || AVI_NTFY).replace(/\/+$/, "");
const aviServidorNombre = () => aviServidor().replace(/^https?:\/\//i, "");
/** ¿Hay una clave guardada? Lo dice el servidor en `saved`, sin enseñarla. null: no se sabe (un servidor anterior no lo dice). */
function aviClavePuesta(via) {
  const dice = ((state.notif && state.notif.saved) || {})[via];
  if (dice != null) return dice;
  if (avi.claves[via] || (via === "telegram" && aviEncendida("telegram"))) return true;
  return aviCfg(via).chat_id || aviCfg(via).host ? null : false;
}
/* Sin letras que se confundan al copiarlas a mano (i, l, o, 0, 1). */
function aviNombreNuevo() {
  const letras = "abcdefghjkmnpqrstuvwxyz23456789", n = crypto.getRandomValues(new Uint32Array(12));
  const c = Array.from(n, (x) => letras[x % letras.length]).join("");
  return `casa-${c.slice(0, 4)}-${c.slice(4, 8)}-${c.slice(8)}`;
}
/** La dirección que lleva el código: la abre la app de ntfy en Android. "" si ese servidor no cabe en ella. */
function aviEnlace(servidor, canal) {
  const m = /^(https?):\/\/([\w.:[\]-]+)$/i.exec(String(servidor || "").replace(/\/+$/, ""));
  return m && canal ? `ntfy://${m[2]}/${encodeURIComponent(canal)}${m[1].toLowerCase() === "http" ? "?secure=false" : ""}` : "";
}

/* ---- El código QR: bytes, corrección M, versiones 1 a 10. Se dibuja aquí: la app no pide nada a internet ---- */
const AVI_QR = [null, [10, 1, 16], [16, 1, 28], [26, 1, 44], [18, 2, 32], [24, 2, 43], [16, 4, 27], [18, 4, 31], [22, 2, 38, 2, 39], [22, 3, 36, 2, 37], [26, 4, 43, 1, 44]];   // corrección por bloque, y [bloques, datos] de cada tamaño
const AVI_QR_CRUZ = [[], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]];
const AVI_QR_MASCARA = [(x, y) => (x + y) % 2, (x, y) => y % 2, (x) => x % 3, (x, y) => (x + y) % 3, (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2,
  (x, y) => ((x * y) % 2) + ((x * y) % 3), (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2];
/** Los codewords ya entrelazados con su corrección de errores. */
function aviQrCodigos(bytes, v) {
  const [ec, ...grupos] = AVI_QR[v], exp = [], log = [];
  for (let i = 0, x = 1; i < 255; i++) { exp[i] = x; log[x] = i; x = x & 128 ? (x << 1) ^ 0x11d : x << 1; }
  const por = (a, b) => (a && b ? exp[(log[a] + log[b]) % 255] : 0);
  let gen = [1];
  for (let i = 0; i < ec; i++) { const s = [...gen, 0]; gen.forEach((g, j) => { s[j + 1] ^= por(g, exp[i]); }); gen = s; }
  const bits = [], mete = (n, largo) => { for (let i = largo - 1; i >= 0; i--) bits.push((n >>> i) & 1); };
  const cabe = aviQrCabe(v);
  mete(4, 4); mete(bytes.length, v < 10 ? 8 : 16); bytes.forEach((b) => mete(b, 8));
  mete(0, Math.min(4, cabe * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const datos = [];
  for (let i = 0; i < bits.length; i += 8) datos.push(parseInt(bits.slice(i, i + 8).join(""), 2));
  for (let r = 0xec; datos.length < cabe; r ^= 0xec ^ 0x11) datos.push(r);
  const bloques = [];
  for (let g = 0, de = 0; g < grupos.length; g += 2) for (let n = 0; n < grupos[g]; n++) { bloques.push(datos.slice(de, de + grupos[g + 1])); de += grupos[g + 1]; }
  const correccion = bloques.map((d) => {
    const r = [...d, ...Array(ec).fill(0)];
    d.forEach((_, i) => { const f = r[i]; if (f) gen.forEach((g, j) => { r[i + j] ^= por(g, f); }); });
    return r.slice(d.length);
  });
  const salida = [], junta = (lista) => { for (let i = 0; i < Math.max(...lista.map((b) => b.length)); i++) lista.forEach((b) => { if (i < b.length) salida.push(b[i]); }); };
  junta(bloques); junta(correccion);
  return salida;
}
function aviQrCabe(v) { const [, ...g] = AVI_QR[v]; let n = 0; for (let i = 0; i < g.length; i += 2) n += g[i] * g[i + 1]; return n; }
/** Cuánto le costaría leerlo a una cámara: rachas, cuadros, falsos marcos y desequilibrio. Se elige la máscara que menos. */
function aviQrCoste(m) {
  const N = m.length, filas = m.map((f) => f.join("")), columnas = m.map((_, x) => m.map((f) => f[x]).join(""));
  let coste = 0, negros = 0;
  for (const l of [...filas, ...columnas]) {
    for (const r of l.match(/0{5,}|1{5,}/g) || []) coste += r.length - 2;
    for (const marco of ["10111010000", "00001011101"]) for (let i = l.indexOf(marco); i >= 0; i = l.indexOf(marco, i + 1)) coste += 40;
  }
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
    negros += m[y][x];
    if (x && y && m[y][x] === m[y - 1][x] && m[y][x] === m[y][x - 1] && m[y][x] === m[y - 1][x - 1]) coste += 3;
  }
  return coste + Math.floor(Math.abs((negros * 20) / (N * N) - 10)) * 10;
}
/** Filas de 0 y 1, o null si el texto no cabe o lleva letras que no son ASCII. */
function aviQr(texto) {
  const bytes = Array.from(texto, (c) => c.charCodeAt(0));
  if (bytes.some((b) => b > 126)) return null;
  const v = AVI_QR.findIndex((x, i) => i && aviQrCabe(i) * 8 >= 4 + (i < 10 ? 8 : 16) + bytes.length * 8);
  if (v < 1) return null;
  const N = 17 + 4 * v, base = Array.from({ length: N }, () => Array(N).fill(null));
  const pon = (x, y, d) => { if (x >= 0 && y >= 0 && x < N && y < N) base[y][x] = d ? 1 : 0; };
  for (const [cx, cy] of [[3, 3], [N - 4, 3], [3, N - 4]]) for (let y = -4; y <= 4; y++) for (let x = -4; x <= 4; x++) { const r = Math.max(Math.abs(x), Math.abs(y)); pon(cx + x, cy + y, r !== 2 && r !== 4); }
  for (const cy of AVI_QR_CRUZ[v]) for (const cx of AVI_QR_CRUZ[v]) {
    if (base[cy][cx] === null) for (let y = -2; y <= 2; y++) for (let x = -2; x <= 2; x++) pon(cx + x, cy + y, Math.max(Math.abs(x), Math.abs(y)) !== 1);
  }
  for (let i = 8; i < N - 8; i++) { if (base[6][i] === null) pon(i, 6, i % 2 === 0); if (base[i][6] === null) pon(6, i, i % 2 === 0); }
  if (v >= 7) {
    let r = v;
    for (let i = 0; i < 12; i++) r = (r << 1) ^ ((r >>> 11) * 0x1f25);
    for (let i = 0; i < 18; i++) { const d = (((v << 12) | r) >>> i) & 1, a = N - 11 + (i % 3), b = Math.floor(i / 3); pon(a, b, d); pon(b, a, d); }
  }
  const formato = (m, mascara) => {
    let r = mascara;                       // el nivel M son dos ceros delante
    for (let i = 0; i < 10; i++) r = (r << 1) ^ ((r >>> 9) * 0x537);
    const bits = ((mascara << 10) | r) ^ 0x5412, b = (i) => (bits >>> i) & 1;
    for (let i = 0; i < 6; i++) m[i][8] = b(i);
    m[7][8] = b(6); m[8][8] = b(7); m[8][7] = b(8);
    for (let i = 9; i < 15; i++) m[8][14 - i] = b(i);
    for (let i = 0; i < 8; i++) m[8][N - 1 - i] = b(i);
    for (let i = 8; i < 15; i++) m[N - 15 + i][8] = b(i);
    m[N - 8][8] = 1;
    return m;
  };
  formato(base, 0);                        // reserva su sitio antes de poner los datos
  const libre = base.map((f) => f.map((c) => c === null)), codigos = aviQrCodigos(bytes, v);
  let i = 0;
  for (let der = N - 1, sube = true; der >= 1; der -= 2, sube = !sube) {
    if (der === 6) der = 5;
    for (let k = 0; k < N; k++) for (const x of [der, der - 1]) {
      const y = sube ? N - 1 - k : k;
      if (!libre[y][x]) continue;
      base[y][x] = i < codigos.length * 8 ? (codigos[i >> 3] >>> (7 - (i & 7))) & 1 : 0;
      i += 1;
    }
  }
  let mejor = null, menos = Infinity;
  AVI_QR_MASCARA.forEach((cambia, n) => {
    const m = formato(base.map((f, y) => f.map((c, x) => (libre[y][x] && cambia(x, y) === 0 ? 1 - c : c))), n), coste = aviQrCoste(m);
    if (coste < menos) { menos = coste; mejor = m; }
  });
  return mejor;
}
const aviQrHecho = { texto: null, svg: "" };
function aviQrSvg(texto) {
  if (aviQrHecho.texto === texto) return aviQrHecho.svg;
  const m = aviQr(texto), N = m ? m.length : 0;
  let d = "";
  if (m) m.forEach((f, y) => { for (let x = 0; x < N;) { let k = x; while (k < N && f[k]) k++; if (k > x) d += `M${x} ${y}h${k - x}v1h${x - k}z`; x = k + 1; } });
  aviQrHecho.texto = texto;
  aviQrHecho.svg = m ? `<svg viewBox="-4 -4 ${N + 8} ${N + 8}" shape-rendering="crispEdges" role="img" aria-label="Código para conectar el móvil al canal"><path d="${d}"/></svg>` : "";
  return aviQrHecho.svg;
}

/* ---- Los pasos, sobre un hilo que se va llenando ---- */
function aviPasos() {
  const n = avi.paso, v = AVI_VIA[avi.via];
  const alguna = { ntfy: "Al canal de esta casa.", telegram: "Al chat de tu bot.", email: aviCfg("email").to ? `A ${aviCfg("email").to}.` : "" }[avi.via];
  return [
    { t: "Elige por dónde", d: `Por ${v.en}.`, volver: "Cambiar" },
    { t: n > 1 ? v.paso2 : "Conecta tu móvil", d: alguna, volver: v.ver },
    { t: "Comprueba que llega" },
  ].map((p, i) => {
    const estado = !n ? "falta" : i + 1 < n ? "hecho" : i + 1 === n ? (avi.fase === "si" ? "hecho" : "actual") : "falta";
    const pasado = i + 1 < n;
    return `<li class="${estado}"${i + 1 === n ? ' aria-current="step"' : ""}><span class="avi-nodo">${estado === "hecho" ? `${icon("check", "ico-sm")}<span class="sr-only">Hecho</span>` : i + 1}</span><span class="avi-paso-t"><b>${p.t}</b>${pasado
      ? `<span><span class="solo-ancho">${esc(p.d)} </span><button type="button" class="avi-enlace" data-hacer="avi-ir" data-paso="${i + 1}"${avi.fase === "enviando" ? ' aria-disabled="true"' : ""}>${p.volver}</button></span>` : ""}</span></li>`;
  }).join("");
}

/* ---- 1. Por dónde ---- */
const aviNotificacion = ({ titulo, texto, hora = "ahora", via = "ntfy" }) => `<div class="avi-aviso"><span class="avi-aviso-i">${icon(AVI_VIA[via].ico || "bell", "ico-sm")}</span><div><span class="avi-aviso-o">${AVI_VIA[via].nombre}, ${esc(hora)}</span><b>${esc(titulo)}</b><p>${esc(texto)}</p></div></div>`;
const AVI_TELEFONO = '<svg viewBox="0 0 296 380" aria-hidden="true"><path d="M30 2h236a28 28 0 0 1 28 28v400H2V30A28 28 0 0 1 30 2z"/><path d="M124 20h48"/></svg>';
function aviMarca(via) {
  if (aviEncendida(via)) return `<span class="tag ok">${icon("check")}Encendido</span>`;
  return aviCfg(via).enabled ? `<span class="tag warn">${icon("alert")}${esc(aviFalta(via))}</span>` : "";
}
function aviPaso1() {
  const via = (k, ico, pide) => `<li><span class="avi-ico">${icon(ico, "ico-lg")}</span><div><b>${AVI_VIA[k].nombre}</b> ${aviMarca(k)}<p>${pide}</p></div><button type="button" class="btn" data-hacer="avi-usar" data-via="${k}">Usar ${AVI_VIA[k].en}</button></li>`;
  return `<section class="avi-elige" aria-label="ntfy, la vía recomendada"><div class="avi-elige-t"><div class="btn-row avi-marcas"><span class="tag avi-reco">Recomendado</span>${aviMarca("ntfy")}</div><h2>ntfy</h2>
      <p class="avi-gran">Una app gratis que solo sirve para recibir avisos.</p><p>Pide instalarla en el móvil y escanear un código. Sin cuenta ni contraseña.</p>
      <div class="btn-row"><button type="button" class="btn btn-primary avi-g" data-hacer="avi-usar" data-via="ntfy">Usar ntfy</button></div></div>
    <div class="avi-tel" role="img" aria-label="Un ejemplo de cómo se ven los avisos en el móvil">${AVI_TELEFONO}<div class="avi-tel-d"><span class="avi-tel-h">21:17</span>${
  aviNotificacion({ titulo: "Volvió internet", texto: "De 21:03 a 21:17 (14 min). El router funcionaba; falló el módem, la línea o el proveedor." })}${aviNotificacion({ titulo: "Ana llegó a casa", texto: "Su móvil se conectó a las 18:42.", hora: "18:42" })}</div></div></section>
  <section class="panel" aria-labelledby="avi-otras"><header class="panel-head"><h2 id="avi-otras">O por otra vía</h2></header><ul class="avi-vias">${
  via("telegram", "send", "Pide crear un bot con @BotFather y pegar aquí su código y el número de tu chat.")}${via("email", "mail", "Pide el servidor, el usuario y la contraseña de tu correo. Gmail y Outlook piden una contraseña de aplicación.")}</ul>
    <p class="panel-foot">Te avisa ${AVI_AVISA} ${AVI_APARTE}</p></section>`;
}

/* ---- 2. Conectar ---- */
const aviHaz = (ico, t, p) => `<li><span class="avi-ico">${icon(ico, "ico-lg")}</span><div><h3>${t}</h3><p>${p}</p></div></li>`;
const aviNotas = (...n) => `<ul class="avi-notas">${n.map(([ico, b, t]) => `<li>${icon(ico, "ico-sm")}<span><b>${b}</b> ${t}</span></li>`).join("")}</ul>`;
function aviCampo(id, etiqueta, valor, { tipo = "text", ej = "", pista = "", mas = "" } = {}) {
  return `<label class="field">${etiqueta}<input id="${id}" type="${tipo}" value="${esc(valor)}"${ej ? ` placeholder="${esc(ej)}"` : ""} autocomplete="off" autocapitalize="none" spellcheck="false"${pista ? ` aria-describedby="${id}-p"` : ""}${mas} />${pista ? `<span class="hint" id="${id}-p">${pista}</span>` : ""}</label>`;
}
/* La clave: si ya está puesta se dice, y el campo solo sale al pedir cambiarla. */
function aviCampoClave(id, etiqueta, puesta, { ej = "", pista = "" } = {}) {
  const ayuda = puesta === null ? "Si ya se guardó antes, no hace falta escribirlo otra vez: aquí no se enseña." : pista;
  return `${puesta ? `<div class="field avi-puesta" id="${id}-puesta"><span>${etiqueta}</span><div><span>${icon("lock", "ico-sm")}Ya está puesto. No se enseña.</span><button type="button" class="btn btn-sm" data-hacer="avi-cambiar-clave" data-de="${id}" aria-label="Cambiar: ${etiqueta}">Cambiar</button></div></div>` : ""}
    <div class="field" id="${id}-caja"${puesta ? " hidden" : ""}><label for="${id}">${etiqueta}</label><span class="pw-wrap"><input id="${id}" type="password"${ej ? ` placeholder="${esc(ej)}"` : ""} autocomplete="new-password" spellcheck="false"${ayuda ? ` aria-describedby="${id}-p"` : ""} />
      <button type="button" class="pw-reveal" data-hacer="avi-ver-clave" data-de="${id}" aria-pressed="false" aria-label="Mostrar lo escrito">${icon("eye", "eye-open")}${icon("eye-off", "eye-closed")}</button></span>${ayuda ? `<span class="hint" id="${id}-p">${ayuda}</span>` : ""}</div>`;
}
function aviPaso2Ntfy() {
  const canal = aviCanal(), otro = aviServidor() !== AVI_NTFY, enlace = aviEnlace(aviServidor(), canal), qr = enlace ? aviQrSvg(enlace) : "", f = avi.form;
  const amano = `Abre ntfy, toca + y escribe el nombre del canal tal cual, con sus guiones.${otro ? ` Marca «Usar otro servidor» y pon <span class="mono">${esc(aviServidor())}</span>.` : ""}`;
  return `<section class="avi-apunta" aria-label="Conectar el móvil"><div class="avi-apunta-t"><h2>Con el móvil en la mano</h2><ol class="avi-hacer">${
    aviHaz("download", "Instala la app ntfy", "Está en Google Play y en App Store. Búscala por ese nombre, es gratis.")}${
    qr ? aviHaz("phone", "Escanea el código con la cámara", "En Android se abre ntfy y el móvil queda conectado al canal.") : ""}${
    aviHaz("edit", qr ? "¿Es un iPhone, o no se puede escanear?" : "Escribe el canal en ntfy", amano)}</ol></div>
    <div class="avi-canal">${qr ? `<div class="avi-qr">${qr}</div>` : ""}<div class="avi-canal-n"><span>El nombre de tu canal</span><b class="mono">${esc(canal)}</b>
      <button type="button" class="link-btn" data-hacer="avi-copiar">${icon("copy", "ico-sm")}Copiar el nombre</button>${enlace ? `<div class="solo-movil avi-abrir"><span>¿Estás mirando esto en ese mismo móvil?</span><a class="btn" href="${esc(enlace)}">${icon("external", "ico-sm")}Abrir el canal en ntfy</a></div>` : ""}</div></div></section>
  ${aviNotas(["lock", "El nombre es secreto.", "Quien lo sepa puede leer tus avisos: no lo compartas fuera de casa."], ["plus-circle", "¿Otro móvil en casa?", "Repite lo mismo con este código y los avisos llegan a los dos."])}
  <details class="panel avi-mas"><summary>${icon("sliders", "ico-sm")}<span>Usar otro nombre o mi propio servidor de ntfy</span>${icon("chev-down", "ico-sm chev")}</summary>
    <form class="form-grid" id="avi-form" data-que="canal" novalidate>${aviCampo("avi-canal", "Nombre del canal", f.canal, { pista: "Letras, números y guiones. Si lo cambias, vuelve a conectar los móviles." })}${aviCampo("avi-servidor", "Servidor", f.servidor, { ej: AVI_NTFY })}
      <div class="form-actions span-all"><button type="submit" class="btn">Guardar el canal</button></div></form></details>`;
}
const aviFormulario = (titulo, pasos, campos) => `<section class="avi-apunta" aria-label="${titulo}"><div class="avi-apunta-t"><h2>${titulo}</h2><ol class="avi-hacer">${pasos}</ol></div>
    <form class="avi-datos" id="avi-form" data-que="probar" novalidate>${campos}</form></section>`;
function aviPaso2Telegram() {
  const f = avi.form;
  return aviFormulario("Con tu Telegram a mano",
    aviHaz("plus-circle", "Crea tu bot", "En Telegram, abre el chat de @BotFather, escribe <span class=\"mono\">/newbot</span> y contesta lo que te pida. Al final te da un código largo.")
    + aviHaz("send", "Escríbele algo a tu bot", "Un bot no puede hablarte primero: abre su chat y pulsa «Iniciar».")
    + aviHaz("search", "Busca el número de tu chat", "Es el número que Telegram le da a tu cuenta. Un bot como @userinfobot te lo contesta si le escribes."),
    aviCampoClave("avi-token", "Código del bot (token)", f.clave, { ej: "123456789:AAH…", pista: "Lo da @BotFather. Se guarda cifrado en esta PC." })
    + aviCampo("avi-chat", "Número de tu chat", f.chat, { ej: "987654321" }))
    + aviNotas(["lock", "El código es secreto.", "Quien lo tenga maneja tu bot: no lo compartas."], ["user", "¿Para varios?", "Mete a tu bot en un grupo y pon el número del grupo, que lleva un guion delante."]);
}
function aviPaso2Correo() {
  const f = avi.form;
  return aviFormulario("Con los datos de tu correo",
    aviHaz("mail", "Busca tu servidor de salida", "Lo dice la ayuda de tu correo, como «servidor SMTP». El de Gmail es <span class=\"mono\">smtp.gmail.com</span>, con el puerto 587.")
    + aviHaz("lock", "Crea una contraseña de aplicación", "Gmail y Outlook no aceptan aquí la de siempre. Se crea en los ajustes de seguridad de tu cuenta.")
    + aviHaz("phone", "Elige a quién avisar", "Puede ser tu mismo correo u otro que leas en el móvil."),
    aviCampo("avi-host", "Servidor", f.host, { ej: "smtp.gmail.com" }) + aviCampo("avi-user", "Usuario", f.user, { ej: "yo@midominio" })
    + aviCampoClave("avi-pass", "Contraseña", f.clave, { pista: "Se guarda cifrada en esta PC." })
    + aviCampo("avi-to", "Avisar a", f.to, { tipo: "email", ej: "yo@midominio" })
    + `<details class="avi-mas"${f.abierto ? " open" : ""}><summary><span>Puerto, remitente y cifrado</span>${icon("chev-down", "ico-sm chev")}</summary><div>${aviCampo("avi-port", "Puerto", f.port, { ej: "587", mas: ' inputmode="numeric"' })}${aviCampo("avi-from", "Remitente", f.from, { ej: "alertas@midominio", pista: "Vacío: el mismo usuario." })}
      <label class="check"><input type="checkbox" id="avi-tls"${f.tls === false ? "" : " checked"} /> Cifrar la conexión (STARTTLS)</label></div></details>`);
}
/* Lo que sale escrito al abrir el paso: lo guardado y, encima, lo que se dejó a medias. Se fija al entrar:
   si se recalculara en cada repintado, el campo en el que se escribe se borraría solo. */
function aviAbrirForm() {
  const c = aviCfg(avi.via), t = (v) => (v == null ? "" : String(v)), b = avi.borrador;
  avi.form = avi.via === "ntfy" ? { canal: aviCanal(), servidor: aviServidor() }
    : avi.via === "telegram" ? { clave: aviClavePuesta("telegram"), chat: b["avi-chat"] ?? t(c.chat_id) }
      : { clave: aviClavePuesta("email"), host: b["avi-host"] ?? t(c.host), user: b["avi-user"] ?? t(c.user), to: b["avi-to"] ?? t(c.to), port: b["avi-port"] ?? t(c.port), from: b["avi-from"] ?? t(c.from),
        tls: b["avi-tls"] ?? c.tls, abierto: !!(c.port || c.from || c.tls === false) };
}

/* ---- 3. La prueba, viajando por el hilo ---- */
const AVI_GLOBO = '<svg viewBox="0 0 132 132" aria-hidden="true"><path class="lleno" d="M14 64H5a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z M118 64h9a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3h-9z"/><path class="cuerpo" d="M24 34h84a10 10 0 0 1 10 10v54a10 10 0 0 1-10 10H60l-18 16v-16H24a10 10 0 0 1-10-10V44a10 10 0 0 1 10-10z"/><path class="raya" d="M53 68a13 13 0 0 1 26 0c0 12 5 17 5 17H48s5-5 5-17z M62 92a4.500 4.500 0 0 0 8 0"/></svg>';
const aviMovil = (pantalla) => `<svg viewBox="0 0 92 132" aria-hidden="true"><path class="lleno" d="M14 64H5a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h9z"/><path class="cuerpo" d="M26 2h52a12 12 0 0 1 12 12v104a12 12 0 0 1-12 12H26a12 12 0 0 1-12-12V14A12 12 0 0 1 26 2z"/><path class="raya" d="M44 14h16"/>${
  pantalla === "aviso" ? '<g class="avi-llego"><path class="lleno" d="M28 34h48a4 4 0 0 1 4 4v22a4 4 0 0 1-4 4H28a4 4 0 0 1-4-4V38a4 4 0 0 1 4-4z"/><path class="escrito" d="M32 45h26 M32 54h38"/></g>'
    : pantalla === "nose" ? '<path class="raya" d="M42 62a10 10 0 1 1 15 8.500c-3.500 2-5 4-5 8 M52 92v.5"/>' : ""}</svg>`;
const aviTira = (cls, d) => `<svg class="tira" viewBox="0 0 100 132" preserveAspectRatio="none" aria-hidden="true">${cls ? `<path class="fina" d="M0 72H100"/>` : ""}${d ? `<path d="${d}"/>` : ""}</svg>`;
function aviTramo(t, rotulo) {
  if (t === "va") return `<div class="h-tramo avi-va">${aviTira("fina", "M0 72H56")}<span class="avi-paq">${icon("bell", "ico-sm")}</span></div>`;
  if (t === "falta") return `<div class="h-tramo">${aviTira("fina")}</div>`;
  return hiloTramo(t, rotulo);
}
/** pc, servicio y destino: {detalle, estado}. a y b: ok · roto · nd · va (viajando) · falta. pantalla: "" · aviso · nose. */
function aviHilo({ pc, servicio, destino, a = "ok", b = "ok", pantalla = "", rotulo = ["Se pierde aquí", "Se pierde"], alt }) {
  const v = AVI_VIA[avi.via];
  const nudo = (dibujo, nombre, n, cls) => `<div class="h-obj${cls}${n.estado === "nd" ? " nd" : ""}">${dibujo}${hiloPie({ nombre, ...n })}</div>`;
  return `<div class="hilo avi-hilo" role="img" aria-label="${esc(alt)}">${nudo(HILO_OBJ.pc, desdeEstaPC() ? "Esta PC" : "La PC", pc, " izq")}${aviTramo(a, rotulo)}${
    nudo(v.ico ? `${HILO_OBJ.equipo.replace("</svg>", '<path class="lleno" d="M102 64h9a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3h-9z"/></svg>')}<span class="h-ico">${icon(v.ico)}</span>` : AVI_GLOBO, v.servicio, servicio, "")}${aviTramo(b, rotulo)}${nudo(aviMovil(pantalla), v.destino, destino, "")}</div>`;
}
const aviBoton = (t, hacer, azul, mas = "") => `<button type="button" class="btn${azul ? " btn-primary" : ""} avi-g" data-hacer="${hacer}"${mas}>${t}</button>`;
/** Las demás vías encendidas: la prueba sale por todas a la vez. */
function aviDemas() {
  const otras = ((avi.prueba && avi.prueba.demas) || []);
  if (!otras.length) return "";
  return `<p class="avi-demas">${otras.map((r) => `También salió por ${AVI_VIA[r.backend].en}: ${r.ok ? "la recibió." : esc(segunQuienMira(r.reason || "no se pudo enviar."))}`).join(" ")}</p>`;
}
function aviEstado() {
  const v = AVI_VIA[avi.via], p = avi.prueba || {}, s = v.nombre, hora = p.at ? horaDe(p.at) : "", corta = p.at ? `A las ${FMT_HORA.format(toDate(p.at))}` : "";
  const envio = { detalle: [`La envió ${hora}`, corta], estado: "ok" }, recibio = { detalle: "La recibió", estado: "ok" }, otra = aviBoton("Enviar otra vez", "avi-probar", true), datos = aviBoton("Revisar los datos", "avi-ir", true, ' data-paso="2"');
  switch (avi.fase) {
    case "enviando": return { t: "Enviando la prueba…", p: `Ten ${avi.via === "email" ? "el buzón" : "el móvil"} a mano: tarda unos segundos.`,
      hilo: { a: "va", b: "falta", pc: { detalle: "La envía ahora" }, servicio: { detalle: ["Todavía no contestó", "Sin contestar"] }, destino: { detalle: "Esperando" }, alt: `La prueba va de la PC a ${s}.` } };
    case "pregunta": return { t: "¿Te llegó?", p: v.mira, aviso: true, b: aviBoton("Sí, llegó", "avi-llego", true) + aviBoton("No llegó", "avi-no-llego"),
      hilo: { b: "nd", pantalla: "nose", pc: envio, servicio: recibio, destino: { detalle: "Desde aquí no se ve", estado: "nd" }, alt: `La prueba salió de la PC y ${s} la recibió. Si te llegó no se sabe desde aquí.` } };
    case "no": return { t: v.no, p: `Salió de esta PC y ${s === "Correo" ? "el servidor de correo" : s} la recibió, así que lo que falta está en ${v.falta}. Mira lo de abajo y envía otra.`, b: aviBoton("Enviar otra prueba", "avi-probar", true),
      hilo: { b: "roto", pc: envio, servicio: recibio, destino: { detalle: "Dijiste que no llegó", estado: "mal" }, alt: `La prueba salió de la PC, ${s} la recibió y se pierde antes de llegar.` } };
    case "si": return { t: v.bien, p: `Desde ahora te llega un aviso ${AVI_AVISA}`, p2: AVI_APARTE, b: aviBoton("Terminar", "avi-terminar", true) + (avi.via === "ntfy" ? aviBoton("Conectar otro móvil", "avi-ir", false, ' data-paso="2"') : aviBoton("Añadir otra vía", "avi-ir", false, ' data-paso="1"')),
      hilo: { pantalla: "aviso", pc: envio, servicio: recibio, destino: { detalle: "Le llegó", estado: "ok" }, alt: "La prueba llegó hasta el final." } };
    case "nosale": return { t: "La prueba no salió de esta PC", p: p.motivo, b: p.datos ? datos + aviBoton("Enviar otra vez", "avi-probar") : otra,
      hilo: { a: "roto", b: "falta", rotulo: HILO_CORTE, pc: { detalle: [`Lo intentó ${hora}`, corta], estado: "ok" }, servicio: { detalle: "No le llegó nada", estado: "mal" }, destino: { detalle: "Sin nada que recibir" }, alt: "La prueba no pasó de la PC." } };
    case "rechazada": return { t: `${s === "Correo" ? "El correo" : s} no aceptó la prueba`, p: p.motivo, b: p.datos ? datos + aviBoton("Enviar otra vez", "avi-probar") : otra,
      hilo: { b: "falta", pc: envio, servicio: { detalle: "La rechazó", estado: "mal" }, destino: { detalle: "Sin nada que recibir" }, alt: `La prueba llegó a ${s}, que no la aceptó.` } };
    case "sinrespuesta": return { t: "No se sabe si salió la prueba", p: `${p.motivo} Mira si te llegó algo antes de enviar otra.`, b: otra,
      hilo: { a: "nd", b: "nd", pantalla: "nose", pc: { detalle: "No contestó", estado: "nd" }, servicio: { detalle: "No se sabe", estado: "nd" }, destino: { detalle: "No se sabe", estado: "nd" }, alt: "No se sabe hasta dónde llegó la prueba." } };
    default: return { t: "Envía una prueba", p: `Los avisos salen por ${v.en}. Si llegan solo se sabe mirándolo: envía uno y compruébalo.`, b: aviBoton("Enviar la prueba", "avi-probar", true),
      hilo: { a: "falta", b: "falta", pc: { detalle: ["Lista para enviar", "Lista"] }, servicio: { detalle: aviDonde() }, destino: { detalle: ["Todavía sin probar", "Sin probar"] }, alt: `El camino de los avisos: de la PC a ${s} y de ahí a ti.` } };
  }
}
const aviDonde = () => ({ ntfy: aviServidorNombre(), telegram: `Chat ${aviCfg("telegram").chat_id || ""}`, email: String(aviCfg("email").host || "") }[avi.via]);
const aviMira = (ico, t, p) => `<li><span class="avi-ico">${icon(ico, "ico-lg")}</span><div><b>${t}</b><p>${p}</p></div></li>`;
function aviQueMirar() {
  const nom = (t) => `<span class="mono avi-nom">${esc(t)}</span>`;
  const [titulo, lista] = {
    ntfy: ["Qué mirar en el móvil", aviMira("edit", "¿El canal está escrito igual?", `En ntfy tiene que salir ${nom(aviCanal())}. Con una letra distinta no llega nada.`) + aviMira("bell", "¿ntfy tiene permiso para avisar?", "En los ajustes del móvil: Aplicaciones, ntfy, Notificaciones.")
      + aviMira("wifi", "¿El móvil tiene internet?", "Abre cualquier página en el móvil para comprobarlo.") + aviMira("clock", "¿Está en silencio o ahorrando batería?", "Quita «No molestar». Con el ahorro de batería el aviso puede tardar.")],
    telegram: ["Qué mirar en Telegram", aviMira("search", "¿Miraste el chat de tu bot?", "El aviso sale ahí, no en tus mensajes guardados ni en el chat de @BotFather.") + aviMira("edit", "¿El número es el de tu chat?", `Los avisos van al chat ${nom(aviCfg("telegram").chat_id || "")}.`)
      + aviMira("bell", "¿Telegram tiene permiso para avisar?", "En los ajustes del móvil: Aplicaciones, Telegram, Notificaciones.") + aviMira("clock", "¿El chat está en silencio?", "Un chat silenciado recibe el aviso, pero no suena.")],
    email: ["Qué mirar en el correo", aviMira("filter", "¿Está en correo no deseado?", "El primer correo de un remitente nuevo acaba muchas veces ahí. Márcalo como «No es spam».") + aviMira("edit", "¿La dirección es la tuya?", `Los avisos van a ${nom(aviCfg("email").to || "")}.`)
      + aviMira("clock", "¿Pasaron unos minutos?", "Algunos servicios retienen un rato el primer correo.") + aviMira("bell", "¿Tu app de correo avisa?", "En los ajustes del móvil: Aplicaciones, tu correo, Notificaciones.")],
  }[avi.via];
  return `<section class="panel" aria-labelledby="avi-mirar"><header class="panel-head"><h2 id="avi-mirar">${titulo}</h2><button type="button" class="avi-enlace" data-hacer="avi-ir" data-paso="1">${avi.via === "ntfy" ? "Probar por Telegram o correo" : "Probar por otra vía"}</button></header><ol class="avi-mira">${lista}</ol></section>`;
}
function aviPaso3() {
  const e = aviEstado(), hora = avi.prueba && avi.prueba.at ? FMT_HORA.format(toDate(avi.prueba.at)) : "ahora";
  return `<section class="avi-prueba" aria-label="Prueba de los avisos"><div class="avi-pr${e.aviso ? " con" : ""}"><div class="avi-pr-t"><h2>${esc(segunQuienMira(e.t))}</h2><p>${esc(segunQuienMira(e.p))}</p>${e.p2 ? `<p>${esc(e.p2)}</p>` : ""}</div>${
    e.aviso ? aviNotificacion({ titulo: "Administrador LAN", texto: "Aviso de prueba: los avisos funcionan.", hora, via: avi.via }) : ""}${e.b ? `<div class="btn-row">${e.b}</div>` : ""}${aviDemas()}</div>${aviHilo(e.hilo)}</section>${avi.fase === "no" ? aviQueMirar() : ""}`;
}

/* ---- Pintar ---- */
function aviPie() {
  const atras = '<button type="button" class="btn" data-hacer="avi-atras">Atrás</button>', v = AVI_VIA[avi.via];
  if (avi.paso === 2) return `${atras}<span>${avi.via === "ntfy" ? "Si vuelves atrás, el canal no cambia." : "Se guarda al enviar la prueba."}</span>${avi.via === "ntfy" ? aviBotonPie("Enviar la prueba") : aviBotonPie("Guardar y enviar la prueba")}`;
  return avi.paso === 3 && avi.fase !== "enviando" ? `${atras}<span>${["pregunta", "si", "no"].includes(avi.fase) ? v.sigue : "Lo guardado no cambia aunque vuelvas atrás."}</span>` : "";
}
const aviBotonPie = (t) => `<button type="button" class="btn btn-primary" id="avi-enviar" data-hacer="avi-probar">${t}</button>`;
/* Con una vía ya encendida se entra por la prueba: es lo único que falta saber. */
function aviEmpezarEn() {
  const lista = ["ntfy", "telegram", "email"].find(aviEncendida);
  avi.paso = lista ? 3 : 1;
  avi.fase = lista ? "lista" : "";
  if (lista) avi.via = lista;
}
function aviPintar() {
  if (state.view !== "avisos") return;
  const leido = !!state.notif;
  if (leido && !avi.paso) aviEmpezarEn();
  if (avi.paso === 2 && !avi.form) aviAbrirForm();
  paint($("#avi-pasos"), aviPasos());
  paint($("#avi-cuerpo"), leido ? (avi.paso === 1 ? aviPaso1() : avi.paso === 3 ? aviPaso3() : { ntfy: aviPaso2Ntfy, telegram: aviPaso2Telegram, email: aviPaso2Correo }[avi.via]())
    : state.notifError ? `<section class="panel"><div class="vacio">${icon("alert", "ico-lg n-warn")}<div><b>No se pudo leer cómo están tus avisos</b><p>${esc(segunQuienMira(state.notifError))} Lo que tengas guardado sigue igual.</p><button type="button" class="btn" data-hacer="avi-leer">${icon("scan", "ico-sm")}Volver a probar</button></div></div></section>`
      : `<section class="panel"><div class="vacio">${icon("bell", "ico-lg")}<div><b>Leyendo cómo están tus avisos…</b></div></div></section>`);
  paint($("#avi-pie"), leido ? aviPie() : "");
}
/* El fallo de un campo se dice debajo de él; el que no es de ninguno, sobre los botones. */
function aviFallo(t, campo) {
  const caja = $("#avi-fallo"), n = campo ? document.getElementById(campo) : null, suyo = n && n.closest ? n.closest(".field") : null;
  $$("#avi-cuerpo .avi-mal").forEach((x) => x.remove());
  $$("#avi-cuerpo [aria-invalid]").forEach((x) => x.removeAttribute("aria-invalid"));
  caja.textContent = suyo ? "" : t || "";
  caja.hidden = !caja.textContent;
  if (!n) return;
  const plegado = n.closest && n.closest("details");
  if (plegado) plegado.open = true;
  if (suyo) { const aviso = nodo("span", { className: "avi-mal", textContent: t }); aviso.setAttribute("role", "alert"); suyo.append(aviso); }
  n.setAttribute("aria-invalid", "true");
  n.focus();
}
/* A otro paso o a otro momento de la prueba: se pinta, se dice y el foco va al título nuevo. */
function aviMover(cambios, dicho) {
  Object.assign(avi, cambios);
  if (cambios.paso) avi.form = null;
  aviFallo("");
  if (state.view !== "avisos") return;
  aviPintar();
  const h = $("#avi-cuerpo h2");
  if (dicho) decir(dicho);
  if (!h) return;
  h.setAttribute("tabindex", "-1");
  h.focus({ preventScroll: true });
  if (cambios.paso) window.scrollTo({ top: 0 });
}

/* ---- Guardar y probar ---- */
const aviLee = (id) => { const n = document.getElementById(id); return n ? n.value.trim() : ""; };
/** Lo escrito en el paso 2, listo para mandar; null si falta o sobra algo (y se dice en el campo). */
function aviEscrito() {
  const mal = (t, campo) => { aviFallo(t, campo); return null; };
  if (avi.via === "ntfy") return { ntfy_enabled: true, ntfy_server: aviServidor(), ntfy_topic: aviCanal() };
  if (avi.via === "telegram") {
    const token = aviLee("avi-token"), chat = aviLee("avi-chat");
    if (!token && avi.form.clave !== true && !aviCfg("telegram").chat_id) return mal("Falta el código del bot: es el que te dio @BotFather.", "avi-token");
    if (token && !/^\d+:\S{20,}$/.test(token)) return mal("Ese no parece el código del bot: empieza por números, lleva dos puntos y sigue con letras.", "avi-token");
    if (!chat) return mal("Falta el número de tu chat.", "avi-chat");
    if (!/^(-?\d+|@\w+)$/.test(chat)) return mal("El número del chat lleva solo cifras, con un guion delante si es de un grupo.", "avi-chat");
    return { telegram_enabled: true, telegram_chat_id: chat, ...(token && { telegram_token: token }) };
  }
  const host = aviLee("avi-host"), to = aviLee("avi-to"), port = aviLee("avi-port"), user = aviLee("avi-user"), from = aviLee("avi-from"), pass = aviLee("avi-pass"), g = aviCfg("email");
  if (!host) return mal("Falta el servidor de correo. El de Gmail es smtp.gmail.com.", "avi-host");
  if (!to || !/^\S+@\S+$/.test(to)) return mal(to ? "La dirección a la que avisar no está completa: le falta la @ o lo que va detrás." : "Falta la dirección a la que avisar.", "avi-to");
  const puerto = smtpPortError(port);
  if (puerto) return mal(puerto, "avi-port");
  // Lo vacío solo viaja si había algo guardado que borrar.
  return { smtp_enabled: true, smtp_host: host, smtp_to: to, ...((user || g.user) && { smtp_user: user }), ...((from || g.from) && { smtp_from: from }), ...((port || g.port) && { smtp_port: port }), ...(pass && { smtp_password: pass }),
    ...((typeof g.tls === "boolean" || avi.borrador["avi-tls"] != null) && { smtp_tls: !!($("#avi-tls") || {}).checked }) };
}
async function aviGuardar(cuerpo) {
  avi.ocupado = true;
  const b = $("#avi-enviar");
  if (b) b.disabled = true;
  try { ponerNotif(await api("/api/notifications", { method: "PUT", body: JSON.stringify(cuerpo) })); return true; }
  catch (e) { aviFallo(`No se pudo guardar. ${e.message}`); return false; }
  finally { avi.ocupado = false; if (b) b.disabled = false; }
}
/* Un «no» del servicio (HTTP 4xx, 535) no es lo mismo que no haber llegado a él. */
const AVI_RECHAZO = /(?:^HTTP \d)|\b535\b|Authentication/i, AVI_DATOS = /HTTP 40[0134]|\b535\b|Authentication|getaddrinfo/i;
async function aviProbar() {
  if (avi.ocupado) return;
  if (avi.paso === 2 || !aviEncendida(avi.via)) {
    const cuerpo = avi.paso === 2 ? aviEscrito() : { [AVI_VIA[avi.via].activa]: true };
    if (!cuerpo || !await aviGuardar(cuerpo)) return;
    if (cuerpo.telegram_token) avi.claves.telegram = true;
    if (cuerpo.smtp_password) avi.claves.email = true;
    const falta = aviFalta(avi.via);
    if (falta) { aviMover({ paso: 2 }); aviFallo(`${falta.replace("el tópico", "el nombre del canal")}.`, avi.via === "telegram" ? (/token/.test(falta) ? "avi-token" : "avi-chat") : ""); return; }
    avi.borrador = {};
  }
  avi.ocupado = true;
  const via = avi.via, desde = new Date().toISOString();
  aviMover({ paso: 3, fase: "enviando", prueba: null }, "Enviando la prueba.");
  aviMovimiento("");
  let fase, prueba;
  try {
    const r = await api("/api/notifications/test", { method: "POST" }), todas = r.results || [], mia = todas.find((x) => (x.backend || x.channel) === via);
    const detalle = String((mia && mia.detail) || "");
    prueba = { at: r.tried_at || r.sent_at || desde, demas: todas.filter((x) => x !== mia && AVI_VIA[x.backend]), datos: AVI_DATOS.test(detalle) || !mia,
      motivo: mia ? mia.reason || detalle || "No se sabe por qué." : `${aviFalta(via) || "Esa vía no está encendida"}.` };
    fase = mia && mia.ok ? "pregunta" : mia && AVI_RECHAZO.test(detalle) ? "rechazada" : "nosale";
  } catch (e) {
    prueba = { at: desde, demas: [], motivo: e.message };
    fase = e.status ? "nosale" : "sinrespuesta";
  }
  avi.ocupado = false;
  const antes = avi.fase;
  aviMover({ fase, prueba });
  const e = aviEstado();
  decir(segunQuienMira(`${e.t} ${e.p || ""}`));
  aviMovimiento(antes);
}

/* ---- Lo que se mueve: el aviso avanza por el hilo cuando de verdad avanza ---- */
function aviMovimiento(antes) {
  const caja = $("#avi-cuerpo");
  if (sinMovimiento() || !seVe(caja)) return;
  const paq = $(".avi-paq", caja), [a, b] = $$(".avi-hilo>.h-tramo", caja), rot = $(".h-rot", caja), destino = $(".avi-hilo>.h-obj:last-child", caja);
  const viaja = (tramo, de, hasta, ms, retraso = 0) => {
    if (!tramo) return;
    const n = nodo("span", { className: "avi-paq" });
    n.innerHTML = icon("bell", "ico-sm");
    n.setAttribute("aria-hidden", "true");
    tramo.append(n);
    const ancho = tramo.getBoundingClientRect().width, x = (p) => `translate(calc(-50% + ${(p - .56) * ancho}px),-50%)`, fin = () => n.remove();
    n.animate([{ transform: x(de), opacity: 1 }, { transform: x(hasta), opacity: 1, offset: .85 }, { transform: x(hasta), opacity: 0 }], { duration: ms, delay: retraso, easing: MOV.viaja, fill: "both" }).finished.then(fin, fin);
  };
  if (avi.fase === "enviando" && paq) {
    const ancho = paq.parentNode.getBoundingClientRect().width;
    animar(paq, [{ transform: `translate(calc(-50% - ${.56 * ancho}px),-50%)` }, { transform: "translate(-50%,-50%)" }], MOV.tramo * 2, MOV.viaja);
    animar($("path:not(.fina)", paq.parentNode), [{ strokeDasharray: "0 200" }, { strokeDasharray: "200 200" }], MOV.tramo * 2, MOV.viaja);
  } else if (antes === "enviando" && ["pregunta", "rechazada"].includes(avi.fase)) viaja(a, .56, 1, MOV.tramo + MOV.color);
  else if (avi.fase === "si") {
    viaja(b, 0, 1, MOV.tramo * 2);
    animar($(".avi-llego", destino), [{ opacity: 0, transform: "translateY(-14px)" }, { opacity: 1, transform: "none" }], MOV.pieza, MOV.encaja, { delay: MOV.tramo * 2 - MOV.color });
  }
  if (rot && ["no", "nosale"].includes(avi.fase)) animar(rot, [{ opacity: 0, transform: "translate(-50%,-8px)" }, { opacity: 1, transform: "translate(-50%,0)" }], MOV.pieza, MOV.encaja);
}

/* ---- Lo que responde a cada botón ---- */
acciones["avi-usar"] = async (el) => {
  if (avi.ocupado) return;
  const via = el.dataset.via;
  // El canal se guarda ya, sin encenderlo: si se recarga la página con el móvil a medias, el código sigue siendo el mismo.
  if (via === "ntfy" && !aviCanal() && !await aviGuardar({ ntfy_server: aviServidor(), ntfy_topic: aviNombreNuevo() })) return;
  aviMover({ via, paso: 2, fase: "", prueba: null });
};
acciones["avi-ir"] = (el) => { if (!avi.ocupado) aviMover({ paso: Number(el.dataset.paso), fase: "", prueba: null }); };
acciones["avi-atras"] = () => { if (!avi.ocupado) aviMover({ paso: Math.max(1, avi.paso - 1), fase: "", prueba: null }); };
acciones["avi-probar"] = () => aviProbar().then(() => {});
acciones["avi-llego"] = () => { aviMover({ fase: "si" }, AVI_VIA[avi.via].bien); aviMovimiento("pregunta"); };
acciones["avi-no-llego"] = () => { aviMover({ fase: "no" }, `${AVI_VIA[avi.via].no}. Mira la lista de abajo.`); aviMovimiento("pregunta"); };
acciones["avi-copiar"] = () => copyToClipboard(aviCanal());
acciones["avi-leer"] = () => { state.notifError = ""; aviPintar(); return loadNotif(); };
/* De donde se viene la primera vez es de la portada; después, de Ajustes. */
const aviSalir = () => { if (typeof empPendiente === "function" && empPendiente()) navigate("resumen"); else goToSetting("aj-avisos"); };
acciones["avi-luego"] = () => aviSalir();
acciones["avi-terminar"] = () => { Object.assign(avi, { paso: 0, fase: "", prueba: null, form: null }); aviSalir(); };
acciones["avi-cambiar-clave"] = (el) => {
  const id = el.dataset.de;
  document.getElementById(`${id}-puesta`).hidden = true;
  document.getElementById(`${id}-caja`).hidden = false;
  document.getElementById(id).focus();
};
acciones["avi-ver-clave"] = (el) => {
  const n = document.getElementById(el.dataset.de), ver = el.getAttribute("aria-pressed") !== "true";
  el.setAttribute("aria-pressed", String(ver));
  el.setAttribute("aria-label", ver ? "Ocultar lo escrito" : "Mostrar lo escrito");
  n.type = ver ? "text" : "password";
  n.focus();
};
async function aviGuardarCanal() {
  if (avi.ocupado) return;
  const canal = aviLee("avi-canal"), servidor = aviLee("avi-servidor").replace(/\/+$/, "") || AVI_NTFY;
  if (!/^[\w-]{1,64}$/.test(canal)) { aviFallo("El nombre del canal lleva solo letras, números y guiones, y como mucho 64.", "avi-canal"); return; }
  if (!/^https?:\/\/[^\s/]+/i.test(servidor)) { aviFallo("La dirección del servidor empieza por https:// o http://.", "avi-servidor"); return; }
  if (!await aviGuardar({ ntfy_topic: canal, ntfy_server: servidor })) return;
  aviMover({ paso: 2 });
  toast("Canal guardado. Vuelve a conectar los móviles con el código nuevo.", "good");
}
const aviCaja = $("#view-avisos");
if (aviCaja && aviCaja.addEventListener) {
  aviCaja.addEventListener("submit", (ev) => { ev.preventDefault(); void (ev.target.dataset.que === "canal" ? aviGuardarCanal() : aviProbar()); });
  // Lo que se deja a medias vuelve al volver al paso. Las claves no: solo viven en su campo.
  aviCaja.addEventListener("input", (ev) => {
    const n = ev.target;
    if (n.type === "checkbox") avi.borrador[n.id] = n.checked;
    else if (n.type !== "password" && !/token|pass/.test(n.id)) avi.borrador[n.id] = n.value;
    if (n.getAttribute("aria-invalid")) aviFallo("");
  });
}

registrarVista("avisos", {
  sub: () => "Ajustes, Notificaciones",
  pintar: aviPintar,
  entrar: () => loadNotif(),
});
alLlegar("notificaciones", aviPintar);
