// SVC (kernel RBF o polinomial, uno contra uno) exportado de scikit-learn, evaluado en el navegador.
// Reproduce SVC.predict y SVC.decision_function (decision_function_shape="ovr").
export function crearSVM(meta, buf) {
  const { n_sv: nSV, n_features: nF, n_support: nSup, classes, gamma } = meta;
  const poly = meta.kernel === "poly", coef0 = meta.coef0 || 0, grado = meta.degree || 3;
  const nC = classes.length;
  const sv = new Float32Array(buf, 0, nSV * nF);
  const dc = new Float32Array(buf, nSV * nF * 4, (nC - 1) * nSV);
  const ic = new Float32Array(buf, (nSV * nF + (nC - 1) * nSV) * 4, (nC * (nC - 1)) / 2);
  const inicio = [0];
  for (let i = 0; i < nC; i++) inicio.push(inicio[i] + nSup[i]);
  const k = new Float64Array(nSV);

  function evaluar(x) {
    for (let s = 0; s < nSV; s++) {
      let d = 0;
      const o = s * nF;
      if (poly) {
        for (let f = 0; f < nF; f++) d += x[f] * sv[o + f];
        k[s] = (gamma * d + coef0) ** grado;
      } else {
        for (let f = 0; f < nF; f++) {
          const t = x[f] - sv[o + f];
          d += t * t;
        }
        k[s] = Math.exp(-gamma * d);
      }
    }
    const votos = new Float64Array(nC);
    const conf = new Float64Array(nC);
    let p = 0;
    for (let i = 0; i < nC; i++) {
      for (let j = i + 1; j < nC; j++) {
        let dec = ic[p];
        for (let s = inicio[i]; s < inicio[i + 1]; s++) dec += dc[(j - 1) * nSV + s] * k[s];
        for (let s = inicio[j]; s < inicio[j + 1]; s++) dec += dc[i * nSV + s] * k[s];
        if (dec > 0) votos[i]++;
        else votos[j]++;
        conf[i] += dec;
        conf[j] -= dec;
        p++;
      }
    }
    // Igual que sklearn: votos + confianza acotada a (-1/3, 1/3) para desempatar.
    let mejor = 0;
    for (let i = 1; i < nC; i++) if (votos[i] > votos[mejor]) mejor = i;
    const puntaje = Array.from(votos, (v, i) => v + conf[i] / (3 * (Math.abs(conf[i]) + 1)));
    const orden = puntaje.map((v, i) => [v, i]).sort((a, b) => b[0] - a[0]);
    return {
      letra: classes[mejor],
      votos: Array.from(votos),
      ranking: orden.map(([v, i]) => ({ letra: classes[i], votos: votos[i], puntaje: v })),
    };
  }
  return { evaluar, clases: classes, nFeatures: nF };
}

/** z-score de un bloque (media 0, desviación poblacional 1). */
export function zscore(v) {
  const n = v.length;
  let m = 0;
  for (const a of v) m += a;
  m /= n;
  let s = 0;
  for (const a of v) s += (a - m) ** 2;
  s = Math.sqrt(s / n) || 1;
  return v.map((a) => (a - m) / s);
}

/**
 * Arma las 84 entradas del modelo M-F a partir de dos cuadros (mitad y final de la ventana).
 * Cada cuadro: 21 puntos {x, y} normalizados de MediaPipe. Orden: K0_X, K0_Y, …, K20_Y (F15) y luego F30.
 */
export function entradaMF(cuadroMitad, cuadroFinal) {
  const fila = [];
  for (const c of [cuadroMitad, cuadroFinal]) {
    const xs = zscore(c.map((p) => p.x));
    const ys = zscore(c.map((p) => p.y));
    for (let i = 0; i < 21; i++) fila.push(xs[i], ys[i]);
  }
  return fila;
}

/**
 * Proyección a la base local de la palma, igual que LandmarkLocalProjectorNew (palm_static=False):
 * origen en la muñeca (0), eje Y hacia el nudillo medio (9), eje X de índice (5) a meñique (17)
 * ortogonalizado, eje Z = X × Y, y escala = largo muñeca–nudillo medio. La mano izquierda se refleja en X.
 * Recibe 21 puntos {x, y, z} (world) y devuelve 63 números: K0 x,y,z, K1 x,y,z, …
 */
export function proyectarPalma(puntos, izquierda) {
  const eps = 2.220446049250313e-16;
  const P = puntos.map((q) => [izquierda ? -q.x : q.x, q.y, q.z]);
  const resta = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const punto = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const norma = (a) => Math.hypot(a[0], a[1], a[2]);
  const w = P[0];
  const vMedio = resta(P[9], w), nMedio = norma(vMedio) + eps;
  const eY = vMedio.map((v) => v / nMedio);
  const vT = resta(P[17], P[5]), pr = punto(vT, eY);
  const vTo = vT.map((v, i) => v - pr * eY[i]), nT = norma(vTo) + eps;
  const eX = vTo.map((v) => v / nT);
  const z = [eX[1] * eY[2] - eX[2] * eY[1], eX[2] * eY[0] - eX[0] * eY[2], eX[0] * eY[1] - eX[1] * eY[0]];
  const nZ = norma(z) + eps, eZ = z.map((v) => v / nZ);
  const out = [];
  for (const q of P) {
    const d = resta(q, w);
    out.push(punto(d, eX) / nMedio, punto(d, eY) / nMedio, punto(d, eZ) / nMedio);
  }
  return out;
}

/**
 * Estabilizador ("retraso") para no rebotar entre clases cuadro a cuadro.
 * Promedia el puntaje de cada clase en los últimos `ventana` cuadros con mano y solo cambia
 * la clase mostrada cuando otra encabeza ese promedio `confirmar` cuadros seguidos, con
 * ventaja mínima `margen` (en votos) y siendo también la del cuadro actual.
 * Si no hay mano `olvidar` cuadros seguidos, se borra.
 */
export function crearEstabilizador({ ventana = 8, confirmar = 5, margen = 1, olvidar = 15 } = {}) {
  let hist = [], actual = null, pendiente = null, n = 0, sinMano = 0;
  return {
    reiniciar() { hist = []; actual = null; pendiente = null; n = 0; sinMano = 0; },
    empujar(r) {
      if (!r) {
        if (++sinMano >= olvidar) { hist = []; actual = null; pendiente = null; n = 0; }
        return { clase: actual, candidata: null, ventaja: 0 };
      }
      sinMano = 0;
      hist.push(r.ranking); if (hist.length > ventana) hist.shift();
      const suma = {};
      for (const rk of hist) for (const o of rk) suma[o.letra] = (suma[o.letra] || 0) + o.puntaje / hist.length;
      const orden = Object.entries(suma).sort((a, b) => b[1] - a[1]);
      const [lider, p1] = orden[0], ventaja = p1 - (orden[1]?.[1] ?? 0);
      if (actual === null && hist.length >= Math.min(confirmar, ventana) && ventaja >= margen) actual = lider;
      else if (lider !== actual) {
        // Solo cuenta si el cuadro actual también la elige: evita clases "intermedias" en la transición.
        if (lider === r.letra) { if (lider === pendiente) n++; else { pendiente = lider; n = 1; } }
        if (n >= confirmar && ventaja >= margen) { actual = lider; pendiente = null; n = 0; }
      } else { pendiente = null; n = 0; }
      return { clase: actual, candidata: lider, ventaja };
    },
  };
}
