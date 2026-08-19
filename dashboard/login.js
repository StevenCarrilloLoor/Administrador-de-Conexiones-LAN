/* Acceso al panel — script externo (la CSP no permite scripts en linea). */
"use strict";

/* URL de esta misma aplicacion vista desde la PC que la ejecuta.
   Se deriva del propio origen en vez de escribir un puerto fijo: si la app
   escucha en 80 o 443, `location.port` viene VACIO y anadir un numero por
   defecto mandaba al usuario a un puerto donde no hay nada escuchando. */
function urlLocalDeEstaApp() {
  const puerto = location.port ? ":" + location.port : "";
  return location.protocol + "//localhost" + puerto + "/";
}

let setupMode = false;
let localMachine = true;
const $ = (id) => document.getElementById(id);

function show(kind, text) {
  const msg = $("msg");
  msg.className = "msg" + (kind ? " " + kind : "");
  msg.textContent = text || "";
}

async function init() {
  try {
    const r = await fetch("/api/auth/status");
    const s = await r.json();
    if (s.authenticated) { location.href = "/"; return; }
    setupMode = !s.configured;
    localMachine = s.local_client !== false;
  } catch (_) { /* sin backend: se muestra el formulario igual */ }

  if (setupMode && !localMachine) {
    // Sin cuenta y desde otro equipo: no se puede crear el administrador aqui.
    $("mode-sub").textContent = "Falta crear la cuenta de administrador";
    $("form").hidden = true;
    $("hint").textContent =
      "Todavia no hay cuenta de administrador. Por seguridad debe crearse desde la propia " +
      "computadora que ejecuta la aplicacion, abriendo " + urlLocalDeEstaApp() +
      " . Cuando exista, podras entrar desde aqui.";
    return;
  }

  if (setupMode) {
    $("mode-sub").textContent = "Primer uso: crea la cuenta de administrador";
    $("confirm-wrap").hidden = false;
    $("submit").textContent = "Crear cuenta";
    $("password").setAttribute("autocomplete", "new-password");
    $("password").setAttribute("minlength", "8");
    $("confirm").required = true;
    $("hint").textContent =
      "Esta cuenta protege el panel. Minimo 8 caracteres. La contraseña se guarda con hash " +
      "(bcrypt) y no se puede recuperar, asi que anotala en un lugar seguro.";
  } else {
    $("hint").textContent =
      "El acceso al panel requiere sesion porque queda expuesto en la red.";
  }
}

$("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  show("", "");
  const username = $("username").value.trim();
  const password = $("password").value;
  if (setupMode && password !== $("confirm").value) {
    show("err", "Las contraseñas no coinciden.");
    $("confirm").focus();
    return;
  }
  $("submit").disabled = true;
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
    if (detail && typeof detail === "object") detail = detail.message || JSON.stringify(detail);
    if (r.status === 429) {
      const wait = r.headers.get("Retry-After");
      show("err", detail || ("Demasiados intentos. Espera " + (wait || "unos") + " segundos."));
    } else {
      show("err", detail || "No se pudo autenticar.");
    }
    $("submit").disabled = false;
    $("password").focus();
    $("password").select();
  } catch (err) {
    show("err", "Error de red: " + err.message);
    $("submit").disabled = false;
  }
});

init();
