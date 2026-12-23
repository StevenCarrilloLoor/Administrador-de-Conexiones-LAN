/* Acceso al panel — script externo (la CSP no permite scripts en linea).
   Esta página se carga sin app.js: antes de entrar el servidor solo entrega /login y /login.js. */
"use strict";

/* URL de esta misma aplicacion vista desde la PC que la ejecuta.
   Se deriva del propio origen en vez de escribir un puerto fijo: si la app
   escucha en 80 o 443, `location.port` viene VACIO y anadir un numero por
   defecto mandaba al usuario a un puerto donde no hay nada escuchando. */
function urlLocalDeEstaApp() {
  const puerto = location.port ? ":" + location.port : "";
  return location.protocol + "//localhost" + puerto + "/";
}

/* El tema que se eligió en el panel, si se eligió: sin esto la entrada salía siempre con el de Windows. */
try {
  const tema = localStorage.getItem("acl-theme");
  if (tema === "dark" || tema === "light") document.documentElement.setAttribute("data-theme", tema);
} catch (_) { /* sin almacenamiento: el de Windows */ }

let setupMode = false;
const $ = (id) => document.getElementById(id);

/* El mensaje va encima del botón. `campo` es el que hay que corregir, si se sabe cuál. */
function show(kind, text, campo) {
  const msg = $("msg");
  msg.className = "msg" + (kind ? " " + kind : "");
  msg.textContent = text || "";
  ["username", "password", "confirm"].forEach((id) => { if (id === campo) $(id).setAttribute("aria-invalid", "true"); else $(id).removeAttribute("aria-invalid"); });
  if (campo) $(campo).focus();
}

async function init() {
  let localMachine = true;
  try {
    const r = await fetch("/api/auth/status");
    const s = await r.json();
    if (s.authenticated) { location.href = "/"; return; }
    // Solo se ofrece crear la cuenta si el servidor dice que no la hay: un error suyo no es un «no».
    setupMode = s.configured === false;
    localMachine = s.local_client !== false;
  } catch (_) { /* sin backend: se muestra el formulario igual */ }

  // Sin cuenta y desde otro equipo: no se puede crear el administrador aqui.
  const falta = setupMode && !localMachine;
  $("form").hidden = falta;
  $("falta").hidden = !falta;
  $("hint").hidden = falta;
  if (falta) {
    $("mode-sub").textContent = "Todavía no se puede entrar";
    $("falta-url").textContent = urlLocalDeEstaApp();
    return;
  }
  if (!setupMode) return;
  $("mode-sub").textContent = "Primer uso: crea la cuenta de administrador";
  $("confirm-wrap").hidden = false;
  $("olvide").hidden = true;
  $("submit").textContent = "Crear cuenta";
  $("password").setAttribute("autocomplete", "new-password");
  $("password").setAttribute("minlength", "8");
  $("confirm").required = true;
  $("note").textContent = "Mínimo 8 caracteres. Anótala: la aplicación no puede decírtela después. Si la olvidas, se quita desde esta misma PC.";
  $("hint").textContent = "Esta cuenta protege el panel frente al resto de equipos de la red.";
}

/* Cuánto hay que esperar, con su hora: «Espera 90 segundos» deja de ser verdad en cuanto se lee. */
function esperaDe(segundos) {
  const s = Number(segundos);
  if (!(s > 0)) return "Espera unos minutos y vuelve a probar.";
  const hora = new Intl.DateTimeFormat("es", { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(Date.now() + s * 1000 + 59999));
  return "Podrás volver a probar a las " + hora + ".";
}

$("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("submit").disabled) return;
  show("", "");
  const username = $("username").value.trim();
  const password = $("password").value;
  // El formulario no usa la validación nativa (sus globos ignoran el tema y el
  // idioma): se comprueba aquí y el servidor vuelve a validar todo.
  if (!username || !password) { show("err", "Escribe el usuario y la contraseña.", username ? "password" : "username"); return; }
  if (setupMode && password.length < 8) { show("err", "La contraseña debe tener al menos 8 caracteres.", "password"); return; }
  if (setupMode && password !== $("confirm").value) { show("err", "Las contraseñas no coinciden.", "confirm"); return; }
  const boton = $("submit"), decia = boton.textContent;
  boton.disabled = true;
  boton.textContent = setupMode ? "Creando la cuenta…" : "Entrando…";
  try {
    const r = await fetch(setupMode ? "/api/auth/setup" : "/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (r.ok) {
      show("ok", "Listo, entrando…");
      location.href = "/";
      return;
    }
    const d = await r.json().catch(() => ({}));
    let detail = d.detail;
    if (detail && typeof detail === "object") detail = detail.message || "";
    // Ni el texto ni el campo marcado dicen cuál de los dos falló: quien prueba nombres no aprende nada.
    if (!setupMode && r.status === 401) show("err", "El usuario o la contraseña no son correctos.");
    else if (r.status === 429) show("err", "Demasiados intentos fallidos. " + esperaDe(r.headers.get("Retry-After")));
    else show("err", detail || (setupMode ? "No se pudo crear la cuenta. Vuelve a probar." : "No se pudo entrar. Vuelve a probar."));
    $("password").focus();
    $("password").select();
  } catch (_) {
    show("err", "La aplicación no contesta. Comprueba que siga abierta en la PC donde está instalada.");
  }
  boton.disabled = false;
  boton.textContent = decia;
});
// El aviso se va en cuanto se corrige algo.
$("form").addEventListener("input", () => { if ($("msg").className.includes("err")) show("", ""); });

/* Mostrar u ocultar la contraseña (y su confirmación) sin perder el foco. */
$("reveal").addEventListener("click", () => {
  const visible = $("reveal").getAttribute("aria-pressed") !== "true";
  $("reveal").setAttribute("aria-pressed", String(visible));
  $("reveal").setAttribute("aria-label", visible ? "Ocultar la contraseña" : "Mostrar la contraseña");
  ["password", "confirm"].forEach((id) => { $(id).type = visible ? "text" : "password"; });
  $("password").focus();
});

/* La contraseña olvidada: se abre al lado (debajo, si no cabe) y el formulario va a su sitio en vez de saltar. */
function olvido(abrir) {
  const main = $("entrar"), caja = $("olvido");
  const quieto = typeof matchMedia !== "function" || matchMedia("(prefers-reduced-motion: reduce)").matches || !main.animate;
  const antes = quieto ? null : main.getBoundingClientRect();
  if (abrir) $("reloj").textContent = new Intl.DateTimeFormat("es", { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date()) + "\n" + new Intl.DateTimeFormat("es", { day: "2-digit", month: "2-digit", year: "numeric" }).format(new Date());
  caja.hidden = !abrir;
  $("olvide").setAttribute("aria-expanded", String(abrir));
  if (!quieto) {
    const ahora = main.getBoundingClientRect(), x = antes.left - ahora.left, y = antes.top - ahora.top;
    // El hilo cuelga de la cabecera: se mueve con ella solo de arriba abajo, porque a lo ancho llega a los dos lados.
    if (x || y) main.animate([{ transform: `translate(${x}px,${y}px)` }, { transform: "none" }], { duration: 320, easing: "cubic-bezier(.45,0,.2,1)" });
    if (abrir) caja.animate([{ opacity: 0, transform: "translateY(12px)" }, { opacity: 1, transform: "none" }], { duration: 260, easing: "cubic-bezier(.2,.8,.2,1)" });
  }
  if (abrir && caja.scrollIntoView) caja.scrollIntoView({ block: "nearest", behavior: quieto ? "auto" : "smooth" });
}
$("olvide").addEventListener("click", () => olvido($("olvido").hidden));
$("olvido").addEventListener("keydown", (e) => { if (e.key === "Escape") { olvido(false); $("olvide").focus(); } });
$("olvide").addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("olvido").hidden) olvido(false); });
$("otra-vez").addEventListener("click", () => location.reload());

void init();
