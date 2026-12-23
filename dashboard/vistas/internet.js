/* internet.js: la vista Internet. El mismo bloque de la portada, con «Las páginas» como cuarto punto. */
"use strict";

const inetVista = crearConexion("#inet-vista", { paginas: true });
alLlegar("internet_check", (d) => { inetVista.paso(d); });
alLlegar("internet", (net) => { if (state.view === "internet") inetVista.pintar(net); });
registrarVista("internet", {
  sub: () => (state.internet && state.internet.enabled === false ? "La vigilancia está apagada: solo se mide cuando lo pides" : "Se comprueba cada 30 segundos mientras la aplicación está abierta"),
  pintar: () => inetVista.pintar(state.internet),
});
