"""Reference kernels in pure Python and NumPy (same maths as the C/Rust/JS versions).

Usage: python -m duetbench.kernels.py_kernels <kernel> <n>
Kernels: nbody spectral mandelbrot binarytrees spectral_np mandelbrot_np
"""
import math
import sys

PI = math.pi
SOLAR_MASS = 4 * PI * PI
DPY = 365.24
PLANETS = [
    (4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01, 1.66007664274403694e-03, 7.69901118419740425e-03, -6.90460016972063023e-05, 9.54791938424326609e-04),
    (8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01, -2.76742510726862411e-03, 4.99852801234917238e-03, 2.30417297573763929e-05, 2.85885980666130812e-04),
    (1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01, 2.96460137564761618e-03, 2.37847173959480950e-03, -2.96589568540237556e-05, 4.36624404335156298e-05),
    (1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01, 2.68067772490389322e-03, 1.62824170038242295e-03, -9.51592254519715870e-05, 5.15138902046611451e-05),
]


def nbody(steps):
    xs = [[0.0, 0.0, 0.0]] + [list(p[:3]) for p in PLANETS]
    vs = [[0.0, 0.0, 0.0]] + [[p[3] * DPY, p[4] * DPY, p[5] * DPY] for p in PLANETS]
    ms = [SOLAR_MASS] + [p[6] * SOLAR_MASS for p in PLANETS]
    for k in range(3):
        vs[0][k] = -sum(v[k] * m for v, m in zip(vs, ms)) / SOLAR_MASS
    pairs = [(i, j) for i in range(5) for j in range(i + 1, 5)]
    dt = 0.01
    for _ in range(steps):
        for i, j in pairs:
            xi, xj, vi, vj = xs[i], xs[j], vs[i], vs[j]
            dx, dy, dz = xi[0] - xj[0], xi[1] - xj[1], xi[2] - xj[2]
            d2 = dx * dx + dy * dy + dz * dz
            mag = dt / (d2 * math.sqrt(d2))
            mi, mj = ms[i] * mag, ms[j] * mag
            vi[0] -= dx * mj; vi[1] -= dy * mj; vi[2] -= dz * mj
            vj[0] += dx * mi; vj[1] += dy * mi; vj[2] += dz * mi
        for x, v in zip(xs, vs):
            x[0] += dt * v[0]; x[1] += dt * v[1]; x[2] += dt * v[2]
    e = 0.0
    for i in range(5):
        e += 0.5 * ms[i] * (vs[i][0] ** 2 + vs[i][1] ** 2 + vs[i][2] ** 2)
        for j in range(i + 1, 5):
            dx, dy, dz = (xs[i][k] - xs[j][k] for k in range(3))
            e -= ms[i] * ms[j] / math.sqrt(dx * dx + dy * dy + dz * dz)
    return f"{e:.9f}"


def spectral(n):
    def a(i, j):
        return 1.0 / ((i + j) * (i + j + 1) // 2 + i + 1)

    def av(u):
        return [sum(a(i, j) * u[j] for j in range(n)) for i in range(n)]

    def atv(u):
        return [sum(a(j, i) * u[j] for j in range(n)) for i in range(n)]

    u = [1.0] * n
    for _ in range(10):
        v = atv(av(u))
        u = atv(av(v))
    vbv = sum(x * y for x, y in zip(u, v))
    vv = sum(x * x for x in v)
    return f"{math.sqrt(vbv / vv):.9f}"


def mandelbrot(n):
    inside = 0
    for y in range(n):
        ci = 2.0 * y / n - 1.0
        for x in range(n):
            cr = 2.0 * x / n - 1.5
            zr = zi = 0.0
            for _ in range(50):
                zr, zi = zr * zr - zi * zi + cr, 2.0 * zr * zi + ci
                if zr * zr + zi * zi > 4.0:
                    break
            else:
                inside += 1
    return str(inside)


def binarytrees(n):
    def make(d):
        return (make(d - 1), make(d - 1)) if d else (None, None)

    def check(t):
        return 1 + (check(t[0]) + check(t[1]) if t[0] else 0)

    lo, hi = 4, max(6, n)
    total = check(make(hi + 1))
    long_lived = make(hi)
    for d in range(lo, hi + 1, 2):
        for _ in range(2 ** (hi - d + lo)):
            total += check(make(d))
    return str(total + check(long_lived))


def spectral_np(n):
    import numpy as np
    i = np.arange(n, dtype=np.float64)[:, None]
    j = np.arange(n, dtype=np.float64)[None, :]
    A = 1.0 / ((i + j) * (i + j + 1) / 2 + i + 1)
    u = np.ones(n)
    for _ in range(10):
        v = A.T @ (A @ u)
        u = A.T @ (A @ v)
    return f"{math.sqrt(u @ v / (v @ v)):.9f}"


def mandelbrot_np(n):
    import numpy as np
    x = 2.0 * np.arange(n) / n - 1.5
    y = 2.0 * np.arange(n) / n - 1.0
    cr, ci = np.meshgrid(x, y)
    zr, zi = np.zeros_like(cr), np.zeros_like(ci)
    alive = np.ones(cr.shape, dtype=bool)
    for _ in range(50):
        tr = zr * zr - zi * zi + cr
        ti = 2.0 * zr * zi + ci
        zr = np.where(alive, tr, zr)
        zi = np.where(alive, ti, zi)
        alive &= zr * zr + zi * zi <= 4.0
    return str(int(alive.sum()))


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    print(globals()[sys.argv[1]](int(sys.argv[2])))
