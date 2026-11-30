// Reference kernels shared with the C, Rust and Python versions.
// Usage: node kernels.js <nbody|spectral|mandelbrot|binarytrees> <n>
'use strict';
const PI = Math.PI, SOLAR_MASS = 4 * PI * PI, DPY = 365.24;

function nbody(steps) {
  const d = [
    [4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01, 1.66007664274403694e-03, 7.69901118419740425e-03, -6.90460016972063023e-05, 9.54791938424326609e-04],
    [8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01, -2.76742510726862411e-03, 4.99852801234917238e-03, 2.30417297573763929e-05, 2.85885980666130812e-04],
    [1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01, 2.96460137564761618e-03, 2.37847173959480950e-03, -2.96589568540237556e-05, 4.36624404335156298e-05],
    [1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01, 2.68067772490389322e-03, 1.62824170038242295e-03, -9.51592254519715870e-05, 5.15138902046611451e-05]];
  const x = new Float64Array(15), v = new Float64Array(15), m = new Float64Array(5);
  m[0] = SOLAR_MASS;
  for (let i = 0; i < 4; i++) {
    for (let k = 0; k < 3; k++) { x[(i + 1) * 3 + k] = d[i][k]; v[(i + 1) * 3 + k] = d[i][k + 3] * DPY; }
    m[i + 1] = d[i][6] * SOLAR_MASS;
  }
  for (let k = 0; k < 3; k++) { let p = 0; for (let i = 0; i < 5; i++) p += v[i * 3 + k] * m[i]; v[k] = -p / SOLAR_MASS; }
  const dt = 0.01;
  for (let s = 0; s < steps; s++) {
    for (let i = 0; i < 5; i++) for (let j = i + 1; j < 5; j++) {
      const dx = x[i * 3] - x[j * 3], dy = x[i * 3 + 1] - x[j * 3 + 1], dz = x[i * 3 + 2] - x[j * 3 + 2];
      const d2 = dx * dx + dy * dy + dz * dz, mag = dt / (d2 * Math.sqrt(d2));
      const mi = m[i] * mag, mj = m[j] * mag;
      v[i * 3] -= dx * mj; v[i * 3 + 1] -= dy * mj; v[i * 3 + 2] -= dz * mj;
      v[j * 3] += dx * mi; v[j * 3 + 1] += dy * mi; v[j * 3 + 2] += dz * mi;
    }
    for (let i = 0; i < 15; i++) x[i] += dt * v[i];
  }
  let e = 0;
  for (let i = 0; i < 5; i++) {
    e += 0.5 * m[i] * (v[i * 3] ** 2 + v[i * 3 + 1] ** 2 + v[i * 3 + 2] ** 2);
    for (let j = i + 1; j < 5; j++) {
      const dx = x[i * 3] - x[j * 3], dy = x[i * 3 + 1] - x[j * 3 + 1], dz = x[i * 3 + 2] - x[j * 3 + 2];
      e -= m[i] * m[j] / Math.sqrt(dx * dx + dy * dy + dz * dz);
    }
  }
  return e.toFixed(9);
}

function spectral(n) {
  const A = (i, j) => 1 / (((i + j) * (i + j + 1)) / 2 + i + 1);
  const av = (u, v) => { for (let i = 0; i < n; i++) { let s = 0; for (let j = 0; j < n; j++) s += A(i, j) * u[j]; v[i] = s; } };
  const atv = (u, v) => { for (let i = 0; i < n; i++) { let s = 0; for (let j = 0; j < n; j++) s += A(j, i) * u[j]; v[i] = s; } };
  const u = new Float64Array(n).fill(1), v = new Float64Array(n), t = new Float64Array(n);
  for (let i = 0; i < 10; i++) { av(u, t); atv(t, v); av(v, t); atv(t, u); }
  let vbv = 0, vv = 0;
  for (let i = 0; i < n; i++) { vbv += u[i] * v[i]; vv += v[i] * v[i]; }
  return Math.sqrt(vbv / vv).toFixed(9);
}

function mandelbrot(n) {
  let inside = 0;
  for (let y = 0; y < n; y++) {
    const ci = 2 * y / n - 1;
    for (let x = 0; x < n; x++) {
      const cr = 2 * x / n - 1.5;
      let zr = 0, zi = 0, escaped = false;
      for (let i = 0; i < 50; i++) {
        const tr = zr * zr - zi * zi + cr, ti = 2 * zr * zi + ci;
        zr = tr; zi = ti;
        if (zr * zr + zi * zi > 4) { escaped = true; break; }
      }
      if (!escaped) inside++;
    }
  }
  return String(inside);
}

function binarytrees(n) {
  const make = (d) => d === 0 ? {l: null, r: null} : {l: make(d - 1), r: make(d - 1)};
  const check = (t) => 1 + (t.l ? check(t.l) + check(t.r) : 0);
  const min = 4, max = Math.max(min + 2, n);
  let total = check(make(max + 1));
  const ll = make(max);
  for (let d = min; d <= max; d += 2) {
    const iters = 2 ** (max - d + min);
    for (let i = 0; i < iters; i++) total += check(make(d));
  }
  return String(total + check(ll));
}

const [kernel, n] = [process.argv[2], parseInt(process.argv[3], 10)];
const fns = {nbody, spectral, mandelbrot, binarytrees};
console.log(fns[kernel](n));
