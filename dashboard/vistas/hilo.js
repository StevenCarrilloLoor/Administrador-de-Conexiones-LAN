/* hilo.js: el movimiento del hilo. No sabe nada de la red: recibe un estado y lo cuenta.
   Sin dependencias, sin style= ni on…=. Todo cambio sale de un suceso; entre suceso y suceso no hay reloj corriendo.

   API   const hilo = crearHilo(document.querySelector('.inet'))
         hilo.fijar(estado)                                      lo pone de golpe
         hilo.medicion(estado, { fuera, alLlegar })              llegó un resultado completo
         hilo.preguntar() y hilo.contesta(quien, { alLlegar })   medición en vivo, respuesta a respuesta
         estado: 'funciona' | 'corte' | 'sinrouter' | 'nosesabe' · quien: 'router' | 'internet' | 'nombres' | 'corte' | 'sinrouter'
         { cambia: true } si el estado es otro: las marcas pasan a «?» hasta que cada uno conteste.
         alLlegar(quien) avisa de que la respuesta acaba de llegar a ese aparato: ahí se cambia su cifra.

   GUION  Llega una medición · disparo: el resultado · cada minuto · interrumpible
      ms   quién                     de → a                  dura  curva     qué dice
       0   título, hora, botón       → los nuevos               0  —         ya está
       0   onda hueca                esta PC → router         320  llega     se pregunta
     320   router: tres luces        0 → encendida, de 50 en 50  260  encaja contesta (antenas 320; su cifra gira, 260 llega)
     320   onda hueca                router → poste           320  llega     se pregunta fuera
     640   centro del poste          lleno → hueco            160  llega     fuera aún no contestó
     640   onda hueca                poste → fuera            160  llega     sale de lo que se ve
     800   nada                      —           10 por ms de más  —         lo que tarda fuera, en proporción
     980   onda maciza               fuera → poste            160  llega     vuelve con respuesta (21 ms)
    1140   centro del poste          hueco → lleno            260  encaja    contestó (y su cifra gira, 260)
    1140   onda maciza               poste → router → PC    2×320  llega     la respuesta vuelve a casa
    1780   líneas de la pantalla     vacías → escritas, cada 80  160  llega  queda apuntado

   GUION  Se corta internet · disparo: medición con corte
       0   título y qué hacer        → los nuevos               0  —         ya está (el bloque crece en 320)
       0   marcas del router y de internet  las de antes → «?»  0  —         se está mirando otra vez: nunca contradicen al título
       0   onda hueca                PC → router → la rotura 2×320 llega     se pregunta y no pasa de ahí: el hilo se rompe donde ella llega
     640   los dos cabos             tensos → colgando        260  encaja    el hilo se partió AQUÍ
     640   centro del poste          lleno → hueco            160  llega     nadie contesta
     800   «Se corta aquí»           −8 px → su sitio         260  encaja    lo mismo, con palabras
   GUION  Cae el router: igual, con el corte entre la PC y el router en 320; las antenas caen 58° (260, encaja), sus luces se apagan (160)
          y el hilo de después pasa a puntos desde el router hacia fuera (3 × 320, llega, cada 80), porque de ahí en adelante no se sabe.
   GUION  Vuelve: los cabos suben y se tensan (260, viaja) justo antes de que pase la onda; después, una medición normal.
          El aparato que falló conserva su cruz hasta que contesta: el dibujo nunca dice que va bien antes de saberlo.

   GUION  «¿Qué falla?» · disparo: la persona pulsa; cada respuesta, su suceso. Es el del lienzo (.viva) más la onda.
       0   hilo y aparatos           color → puntos grises    160  color     se vuelve a mirar todo
       0   onda hueca                PC → router y espera     320  llega     se pregunta al router
   resp.   tramo                     puntos → hilo            320  llega     contestó hasta aquí
   resp.   aparato                   gris → color             160  color     este funciona
   Sin movimiento: todo en 0 ms; lo dicen el título, las cifras, la marca de cada aparato y «Se corta aquí». */
const crearHilo = raiz => {
  const T = { tramo: 320, color: 160, pieza: 260, sale: 160, cola: 90, paso: 50, porMs: 10, fueraMax: 900 };
  const bez = (a, b, c, d) => t => { if (t <= 0) return 0; if (t >= 1) return 1; let lo = 0, hi = 1, s = t; for (let i = 0; i < 22; i++) { const x = 3 * (1 - s) ** 2 * s * a + 3 * (1 - s) * s * s * c + s ** 3; if (x < t) lo = s; else hi = s; s = (lo + hi) / 2; } return 3 * (1 - s) ** 2 * s * b + 3 * (1 - s) * s * s * d + s ** 3; };
  const LLEGA = bez(.2, .8, .2, 1), ENCAJA = bez(.3, 1.5, .5, 1), VIAJA = bez(.45, 0, .2, 1);
  const CSS = { llega: 'cubic-bezier(.2,.8,.2,1)', encaja: 'cubic-bezier(.3,1.5,.5,1)', viaja: 'cubic-bezier(.45,0,.2,1)' };
  const quieto = matchMedia('(prefers-reduced-motion: reduce)'), $ = s => raiz.querySelector(s), $$ = s => [...raiz.querySelectorAll(s)];
  const hilo = $('.hilo'), CLASES = ['r0', 'r1', 'r2', 'r3', 'corte', 'sinrouter', 'duda', 'espera2', 't1ya', 't2ya', 'rotulo', 'pend1', 'pend2'];
  const FINAL = { funciona: 'r0 r1 r2 r3', corte: 'r0 r1 corte rotulo', sinrouter: 'r0 sinrouter rotulo', nosesabe: 'duda' };
  const NS = 'http://www.w3.org/2000/svg', nuevo = (svg, clase, antes) => { const p = document.createElementNS(NS, 'path'); p.setAttribute('class', clase); svg.insertBefore(p, antes || null); return p; };

  /* ---- Piezas que se deforman ---- */
  const cajas = $$('svg[data-tramo]').map(svg => { const hebras = [...svg.querySelectorAll('.hb')].map(p => ({ p, de: +p.dataset.de, a: +p.dataset.a, d: p.getAttribute('d') })), sigue = hebras.at(-1).p.nextSibling; return { svg, hebras, vw: +svg.dataset.tramo, borde: nuevo(svg, 'pulso-b', sigue), centro: nuevo(svg, 'pulso-n', sigue), sucia: false }; });
  const cortes = [null, ...['.ct1', '.ct2'].map(s => { const caja = $(s), svg = caja.querySelector('.rt'), q = c => svg.querySelector('.' + c); return { caja, svg, ri: q('ri'), rd: q('rd'), fi: q('fi'), fd: q('fd'), x: 0, y: 0, de: { x: 0, y: 0 }, a: 0, t0: -1e9, tiron: -1e9, pintado: '' }; })];
  let g = null; const medir = () => {
    const o = hilo.getBoundingClientRect(), r = e => { const b = e.getBoundingClientRect(); return [b.left - o.left, b.right - o.left]; }, h = $('.n0 svg').getBoundingClientRect().height, s = h / 132;
    const pc = r($('.n0 svg')), ro = r($('.n1 svg')), po = r($('.n2 svg')), xp = (po[0] + po[1]) / 2;
    g = { s, y: 72 * s, ancho: o.width, pc: pc[1] - 2 * s, r0: ro[0], r1: ro[1], poste: xp, fuera: o.width + 46 * s }; g.fijos = [g.pc, g.r0, g.r1, g.poste];
    for (const c of cajas) [c.x0, c.x1] = r(c.svg);
    for (const c of cortes.slice(1)) { const [a, b] = r(c.caja), L = b - a, hueco = Math.min(26.4 * s, L * .2), w = Math.min(54 * s, (L - hueco) / 2); Object.assign(c, { gx: a, L, hueco, w, xa: (L - hueco) / 2 - w, k: w / 54, pintado: '' }); }
  };

  /* ---- La onda: un arco entre la cola y la cabeza. La cabeza llega con la curva del lienzo y el cuerpo la sigue ---- */
  let ondas = []; const largo = () => 34 * g.s;
  const arco = (o, t) => { // → { x0, x1, alto, llena } o null si ya no existe
    const p = t - o.t0, D = o.dura, total = Math.abs(o.b - o.a), dir = Math.sign(o.b - o.a); if (p < 0) return null;
    const suelta = o.espera ? (o.suelta ?? Infinity) : o.t0 + D, resto = t - suelta; const cola = o.cola ?? T.cola; if (p > D && resto > cola) return null;
    const cab = total * LLEGA(p / D); let col = total * VIAJA((p - 30) / D), min = largo() * (o.espera ? 1 : 1 - .6 * VIAJA((p / D - .5) / .5)); if (p > D) /* al final del tramo el aparato la va absorbiendo: sin tiempo muerto */ min *= 1 - Math.max(0, resto) / cola;
    col = Math.max(0, Math.min(p > D ? total : col, cab - min)); if (p <= D) col = Math.min(col, Math.max(0, cab - min));
    const L = cab - col; if (L < .5) return null; const posa = p > D ? 1 - Math.min(1, Math.max(0, resto) / cola) : 1, calma = (o.espera && p > D ? Math.max(0, 1 - (p - D) / T.color) : 1) * posa * Math.min(1, L / largo());
    return { x0: o.a + dir * (dir > 0 ? col : cab), x1: o.a + dir * (dir > 0 ? cab : col), alto: (o.llena ? 1 : -1) * 13 * g.s * Math.min(1, Math.sqrt(largo() * 1.9 / L)) * calma, llena: o.llena };
  };
  const dy = (x, arcos) => { let y = 0; for (const a of arcos) if (x > a.x0 && x < a.x1) y += a.alto * Math.sin(Math.PI * (x - a.x0) / (a.x1 - a.x0)) ** 2; if (!y) return 0; let f = 1; for (const p of g.fijos) f = Math.min(f, Math.abs(x - p) / (22 * g.s)); return y * Math.sin(Math.PI / 2 * f); };
  const acaba = o => (o.suelta ?? (o.espera ? Infinity : o.t0 + o.dura)) + (o.cola ?? T.cola);
  const linea = (x0, x1, arcos, fx, fy) => { const n = Math.max(1, Math.ceil((x1 - x0) / 3)); let d = ''; for (let i = 0; i <= n; i++) { const x = x0 + (x1 - x0) * i / n; d += (i ? 'L' : 'M') + fx(x).toFixed(2) + ' ' + fy(g.y + dy(x, arcos)).toFixed(2); } return d; };
  const pintaTramos = arcos => {
    for (const c of cajas) {
      const w = c.x1 - c.x0, toca = w > 0 && arcos.some(a => a.x1 > c.x0 - 8 && a.x0 < c.x1 + 8); if (!toca && !c.sucia) continue;
      const fx = x => (x - c.x0) / w * c.vw, fy = y => y / g.s;
      for (const h of c.hebras) h.p.setAttribute('d', toca ? linea(c.x0 + w * h.de / c.vw, c.x0 + w * h.a / c.vw, arcos, fx, fy) : h.d);
      let b = '', n = ''; if (toca) for (const a of arcos) { const i = Math.max(a.x0, c.x0 - 9), f = Math.min(a.x1, c.x1 + 9); if (f - i < .5) continue; const d = linea(i, f, arcos, fx, fy); b += d; if (!a.llena) n += d; }
      c.borde.setAttribute('d', b); c.centro.setAttribute('d', n); c.sucia = toca;
    }
  };

  /* ---- El corte: los mismos cabos del lienzo, dibujados entre tensos (0) y colgando (1) ---- */
  const pintaCorte = (c, t, arcos) => {
    const p = t - c.t0, q = t - c.tiron; let x, y;
    if (c.a) { x = c.de.x + (1 - c.de.x) * LLEGA(p / T.color); y = c.de.y + (1 - c.de.y) * ENCAJA(p / T.pieza); } else { const v = VIAJA(p / T.pieza); x = c.de.x * (1 - v); y = c.de.y * (1 - v); }
    if (q >= 0 && q < T.pieza + 60) y -= q < 60 ? .3 * q / 60 : .3 * (1 - ENCAJA((q - 60) / T.pieza));
    c.x = x; c.y = y; const clave = x.toFixed(3) + y.toFixed(3) + arcos.length; if (clave === c.pintado && !arcos.length) return; c.pintado = clave;
    const { L, xa, k, w, hueco } = c, s = g.s, Y = g.y, f = n => n.toFixed(2), cen = L / 2, tira = (a, b) => linea(c.gx + a, c.gx + b, arcos, X => X - c.gx, v => v);
    const ix = cen + (xa + 34 * k - cen) * x, iy = Y + 26 * s * y, dx = cen + (L - xa - 35 * k - cen) * x, dY = Y + 21 * s * y;
    c.ri.setAttribute('d', `${tira(0, xa)}C${f(xa + 18 * k)} ${f(Y)} ${f(xa + (38 - 8 * x) * k)} ${f(Y + 5 * s * y)} ${f(ix)} ${f(iy)}`);
    c.rd.setAttribute('d', `${tira(L - xa, L)}M${f(L - xa)} ${f(Y)}C${f(L - xa - 18 * k)} ${f(Y)} ${f(L - xa - (38 - 8 * x) * k)} ${f(Y + 4 * s * y)} ${f(dx)} ${f(dY)}`);
    const m = Math.max(0, Math.min(1.2, y)) * s, hilos = (a, b, l) => m < .05 ? '' : l.map(([u, v]) => `M${f(a)} ${f(b - s)}l${f(u * m)} ${f(v * m)}`).join('');
    c.fi.setAttribute('d', hilos(ix, iy, [[-6, 13], [1, 15], [8, 11]])); c.fd.setAttribute('d', hilos(dx, dY, [[-8, 11], [-1, 15], [6, 13]]));
  };
  const abrir = (i, a) => { const c = cortes[i]; c.de = { x: c.x, y: c.y }; c.a = a ? 1 : 0; c.t0 = ahora; };

  /* ---- El reloj solo corre mientras queda algo por contar ---- */
  let ahora = 0, hitos = [], cuadro = 0, base = null;
  const pinta = () => { const arcos = ondas.map(o => arco(o, ahora)).filter(Boolean); pintaTramos(arcos); for (const c of cortes.slice(1)) pintaCorte(c, ahora, arcos.filter(a => a.x1 > c.gx && a.x0 < c.gx + c.L)); };
  const vivo = () => hitos.length || ondas.some(o => (o.espera && o.suelta == null ? ahora - o.t0 < o.dura + T.color : ahora < (o.suelta ?? o.t0 + o.dura) + T.cola + 20)) || cortes.slice(1).some(c => ahora - c.t0 < T.pieza + 20 || ahora - c.tiron < T.pieza + 80);
  const suelta = () => { while (hitos.length && hitos[0].ms <= ahora) { const h = hitos.shift(); const real = ahora; ahora = h.ms; h.hacer(); ahora = Math.max(real, ahora); } };
  const tic = t => { base ??= t - ahora; ahora = t - base; suelta(); ondas = ondas.filter(o => ahora <= acaba(o)); pinta(); if (vivo()) cuadro = requestAnimationFrame(tic); else { cuadro = 0; base = null; } };
  const arranca = () => { if (quieto.matches || document.hidden) return deGolpe(); if (!cuadro) { base = null; cuadro = requestAnimationFrame(tic); } };
  const en = (ms, hacer) => { hitos.push({ ms: ahora + ms, hacer }); hitos.sort((a, b) => a.ms - b.ms); };
  const deGolpe = () => { raiz.classList.add('quieto'); while (hitos.length) { ahora = Math.max(ahora, hitos[0].ms); hitos.shift().hacer(); } ondas = []; ahora += 1e4; pinta(); raiz.getBoundingClientRect(); raiz.classList.remove('quieto'); cancelAnimationFrame(cuadro); cuadro = 0; base = null; };
  document.addEventListener('visibilitychange', () => { if (document.hidden && (hitos.length || cuadro)) deGolpe(); });

  /* ---- Gestos ---- */
  const pon = lista => { const s = new Set(lista.split(' ').filter(Boolean)); for (const c of CLASES) raiz.classList.toggle(c, s.has(c)); };
  const suma = (...c) => raiz.classList.add(...c), quita = (...c) => raiz.classList.remove(...c), tiene = c => raiz.classList.contains(c);
  const anima = (e, marcos, dura, curva, espera = 0) => { if (e && !quieto.matches && !document.hidden) e.animate(marcos, { duration: dura, easing: curva, delay: espera, fill: 'backwards' }); };
  const onda = (a, b, dura, mas = {}) => { ondas.push({ t0: ahora, a, b, dura, ...mas }); };
  const haciaElCorte = (a, c) => onda(a, c.gx + (c.a ? c.xa + 2 * g.s : c.L / 2), T.tramo, { cola: 1 }); // si el hilo está entero, se rompe justo donde llega
  const routerContesta = () => {
    $$('.n1 .led').forEach((l, i) => anima(l, [{ transform: 'scale(0)', easing: CSS.encaja }, { transform: 'scale(1)' }], T.pieza, 'linear', i * T.paso));
    for (const [c, v] of [['.ant-i', -9], ['.ant-d', 9]]) anima($(c), [{ transform: 'none', easing: CSS.llega }, { transform: `rotate(${v}deg)`, offset: .3, easing: CSS.encaja }, { transform: 'none' }], T.tramo, 'linear');
  };
  const posteContesta = () => anima($('.n2 .nudo'), [{ transform: 'none', easing: CSS.llega }, { transform: 'scale(1.35)', offset: .35, easing: CSS.encaja }, { transform: 'none' }], T.tramo, 'linear');
  const pcApunta = () => $$('.n0 .renglon').forEach((l, i) => anima(l, [{ strokeDasharray: '1 1', strokeDashoffset: 1 }, { strokeDasharray: '1 1', strokeDashoffset: 0 }], T.color, CSS.llega, i * T.paso * 1.6));
  const seParte = i => { if (cortes[i].a) cortes[i].tiron = ahora; else abrir(i, true); };

  /* ---- Sucesos ---- */
  let es = 'nosesabe';
  const limpia = () => { hitos = []; const t = ahora; for (const o of ondas) if (o.espera) o.suelta ??= t; else if (t < o.t0) o.dura = 0; ondas = ondas.filter(o => o.dura); medir(); }; // lo que está en el aire termina solo; lo que faltaba por contar, no
  const fijar = estado => { hitos = []; ondas = []; medir(); es = estado; raiz.classList.add('quieto'); pon(FINAL[estado]); cortes[1].a = +(estado === 'sinrouter'); cortes[2].a = +(estado === 'corte'); for (const c of cortes.slice(1)) { c.t0 = c.tiron = -1e9; c.de = { x: 0, y: 0 }; } ahora += 1e4; pinta(); raiz.getBoundingClientRect(); raiz.classList.remove('quieto'); };

  const medicion = (estado, { fuera = 180, cambia = false, alLlegar: avisa = () => { } } = {}) => {
    const alLlegar = q => { quita(q === 'router' ? 'pend1' : 'pend2'); avisa(q); };
    limpia(); if (cambia) suma('pend1', 'pend2'); const antes = tiene('sinrouter') ? 'sinrouter' : tiene('corte') ? 'corte' : es, sabia = antes === 'funciona' || antes === 'corte'; es = estado; fuera = Math.min(T.fueraMax, Math.max(0, fuera)); quita('duda', 'espera2'); suma('r0');
    let t = 0;
    if (antes === 'sinrouter' && estado !== 'sinrouter') { suma('t1ya'); quita('rotulo'); abrir(1, false); en(T.pieza, () => quita('sinrouter')); t = T.pieza; }
    if (estado === 'sinrouter') {
      const c = cortes[1]; raiz.classList.toggle('entera', antes !== 'nosesabe'); haciaElCorte(g.pc, c);
      en(T.tramo, () => { const ya = c.a; seParte(1); quita('r1', 'r2', 'r3', 'corte', 't1ya', 't2ya', ...(ya ? [] : ['rotulo'])); suma('sinrouter'); cortes[2].a = 0; alLlegar('router'); alLlegar('internet'); }); en(T.tramo + T.color, () => suma('rotulo')); return arranca();
    }
    en(t, () => onda(g.pc, g.r0, T.tramo));
    const a = t + T.tramo; en(a, () => { suma('r1'); quita('t1ya'); routerContesta(); alLlegar('router'); });
    if (estado === 'corte') {
      const c = cortes[2]; en(a, () => { raiz.classList.toggle('entera', sabia); haciaElCorte(g.r1, c); });
      en(a + T.tramo, () => { if (!c.a) quita('rotulo'); seParte(2); quita('r2', 'r3', 't2ya'); suma('corte'); alLlegar('internet'); }); en(a + T.tramo + T.color, () => suma('rotulo')); return arranca();
    }
    if (antes === 'corte') { en(a - T.pieza - 40, () => { quita('rotulo'); abrir(2, false); }); en(a - 20, () => { suma('t2ya', 'espera2'); quita('corte'); }); }
    en(a, () => onda(g.r1, g.poste, T.tramo));
    const b = a + T.tramo; en(b, () => { suma('espera2'); onda(g.poste, g.fuera, T.sale); });
    const c = b + T.sale + fuera;
    if (!sabia) { en(c, () => { suma('r2', 'r3'); quita('espera2'); posteContesta(); alLlegar('internet'); }); en(c + T.tramo, () => { pcApunta(); alLlegar('pc'); }); return arranca(); }
    en(c, () => onda(g.fuera, g.poste, T.sale, { llena: true }));
    en(c + T.sale, () => { suma('r2', 'r3'); quita('espera2', 't2ya'); posteContesta(); alLlegar('internet'); onda(g.poste, g.r1, T.tramo, { llena: true }); });
    en(c + T.sale + T.tramo, () => onda(g.r0, g.pc, T.tramo, { llena: true }));
    en(c + T.sale + 2 * T.tramo, () => { pcApunta(); alLlegar('pc'); }); arranca();
  };

  const preguntar = () => { limpia(); es = 'midiendo'; pon('r0'); raiz.classList.remove('entera'); for (const i of [1, 2]) { const c = cortes[i]; if (c.a) { c.de = { x: c.x, y: c.y }; c.a = 0; c.t0 = ahora + T.color; } } onda(g.pc, g.r0, T.tramo, { espera: true }); arranca(); };
  const contesta = (quien, { alLlegar = () => { } } = {}) => {
    medir(); for (const o of ondas) if (o.espera) o.suelta ??= Math.max(ahora, o.t0 + o.dura);
    if (quien === 'router') { suma('r1'); routerContesta(); alLlegar('router'); en(0, () => onda(g.r1, g.poste, T.tramo)); en(T.tramo, () => { suma('espera2'); onda(g.poste, g.fuera, T.sale); }); }
    if (quien === 'internet') { suma('r2'); quita('espera2'); posteContesta(); alLlegar('internet'); }
    if (quien === 'nombres') { suma('r3'); es = 'funciona'; alLlegar('nombres'); en(T.tramo, pcApunta); }
    if (quien === 'corte') { quita('espera2'); suma('corte'); es = 'corte'; seParte(2); alLlegar('internet'); en(T.color, () => suma('rotulo')); }
    if (quien === 'sinrouter') { suma('sinrouter'); es = 'sinrouter'; seParte(1); alLlegar('router'); en(T.color, () => suma('rotulo')); }
    arranca();
  };
  new ResizeObserver(() => { if (!cuadro) { medir(); pinta(); } else medir(); }).observe(hilo);
  medir();
  return { fijar, medicion, preguntar, contesta, T, CSS, geometria: () => g, sinMovimiento: () => quieto.matches || document.hidden, get estado() { return es; } };
};
