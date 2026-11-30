/* Reference kernels shared with the Rust, Python and JavaScript versions.
 * Build: cc -O3 -ffp-contract=off kernels.c -o kernels -lm
 * Usage: kernels <nbody|spectral|mandelbrot|binarytrees> <n>
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PI 3.141592653589793
#define SOLAR_MASS (4 * PI * PI)
#define DAYS_PER_YEAR 365.24

typedef struct { double x[3], v[3], m; } body;

static void init_bodies(body *b) {
    static const double d[4][7] = {
        {4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01,
         1.66007664274403694e-03, 7.69901118419740425e-03, -6.90460016972063023e-05, 9.54791938424326609e-04},
        {8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01,
         -2.76742510726862411e-03, 4.99852801234917238e-03, 2.30417297573763929e-05, 2.85885980666130812e-04},
        {1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01,
         2.96460137564761618e-03, 2.37847173959480950e-03, -2.96589568540237556e-05, 4.36624404335156298e-05},
        {1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01,
         2.68067772490389322e-03, 1.62824170038242295e-03, -9.51592254519715870e-05, 5.15138902046611451e-05}};
    memset(b, 0, sizeof(body) * 5);
    b[0].m = SOLAR_MASS;
    for (int i = 0; i < 4; i++) {
        for (int k = 0; k < 3; k++) { b[i + 1].x[k] = d[i][k]; b[i + 1].v[k] = d[i][k + 3] * DAYS_PER_YEAR; }
        b[i + 1].m = d[i][6] * SOLAR_MASS;
    }
}

static double energy(const body *b) {
    double e = 0;
    for (int i = 0; i < 5; i++) {
        e += 0.5 * b[i].m * (b[i].v[0] * b[i].v[0] + b[i].v[1] * b[i].v[1] + b[i].v[2] * b[i].v[2]);
        for (int j = i + 1; j < 5; j++) {
            double dx = b[i].x[0] - b[j].x[0], dy = b[i].x[1] - b[j].x[1], dz = b[i].x[2] - b[j].x[2];
            e -= b[i].m * b[j].m / sqrt(dx * dx + dy * dy + dz * dz);
        }
    }
    return e;
}

static void nbody(long steps) {
    body b[5];
    init_bodies(b);
    double p[3] = {0, 0, 0};
    for (int i = 0; i < 5; i++) for (int k = 0; k < 3; k++) p[k] += b[i].v[k] * b[i].m;
    for (int k = 0; k < 3; k++) b[0].v[k] = -p[k] / SOLAR_MASS;
    const double dt = 0.01;
    for (long s = 0; s < steps; s++) {
        for (int i = 0; i < 5; i++)
            for (int j = i + 1; j < 5; j++) {
                double d[3] = {b[i].x[0] - b[j].x[0], b[i].x[1] - b[j].x[1], b[i].x[2] - b[j].x[2]};
                double d2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
                double mag = dt / (d2 * sqrt(d2));
                double mi = b[i].m * mag, mj = b[j].m * mag;
                for (int k = 0; k < 3; k++) { b[i].v[k] -= d[k] * mj; b[j].v[k] += d[k] * mi; }
            }
        for (int i = 0; i < 5; i++) for (int k = 0; k < 3; k++) b[i].x[k] += dt * b[i].v[k];
    }
    printf("%.9f\n", energy(b));
}

static inline double A(long i, long j) { return 1.0 / (double)((i + j) * (i + j + 1) / 2 + i + 1); }

static void av(const double *u, double *v, long n) {
    for (long i = 0; i < n; i++) { double s = 0; for (long j = 0; j < n; j++) s += A(i, j) * u[j]; v[i] = s; }
}
static void atv(const double *u, double *v, long n) {
    for (long i = 0; i < n; i++) { double s = 0; for (long j = 0; j < n; j++) s += A(j, i) * u[j]; v[i] = s; }
}

static void spectral(long n) {
    double *u = malloc(n * sizeof(double)), *v = malloc(n * sizeof(double)), *t = malloc(n * sizeof(double));
    for (long i = 0; i < n; i++) u[i] = 1.0;
    for (int it = 0; it < 10; it++) { av(u, t, n); atv(t, v, n); av(v, t, n); atv(t, u, n); }
    double vbv = 0, vv = 0;
    for (long i = 0; i < n; i++) { vbv += u[i] * v[i]; vv += v[i] * v[i]; }
    printf("%.9f\n", sqrt(vbv / vv));
    free(u); free(v); free(t);
}

static void mandelbrot(long n) {
    uint64_t inside = 0;
    for (long y = 0; y < n; y++) {
        double ci = 2.0 * (double)y / (double)n - 1.0;
        for (long x = 0; x < n; x++) {
            double cr = 2.0 * (double)x / (double)n - 1.5, zr = 0, zi = 0;
            int escaped = 0;
            for (int i = 0; i < 50; i++) {
                double tr = zr * zr - zi * zi + cr, ti = 2.0 * zr * zi + ci;
                zr = tr; zi = ti;
                if (zr * zr + zi * zi > 4.0) { escaped = 1; break; }
            }
            inside += !escaped;
        }
    }
    printf("%llu\n", (unsigned long long)inside);
}

typedef struct node { struct node *l, *r; } node;

static node *make(int d) {
    node *t = malloc(sizeof(node));
    if (d > 0) { t->l = make(d - 1); t->r = make(d - 1); } else { t->l = t->r = NULL; }
    return t;
}
static uint64_t check(node *t) { return 1 + (t->l ? check(t->l) + check(t->r) : 0); }
static void release(node *t) { if (t->l) { release(t->l); release(t->r); } free(t); }

static void binarytrees(int n) {
    int min = 4, max = n > min + 2 ? n : min + 2;
    node *s = make(max + 1);
    uint64_t total = check(s);
    release(s);
    node *ll = make(max);
    for (int d = min; d <= max; d += 2) {
        long iters = 1L << (max - d + min);
        for (long i = 0; i < iters; i++) { node *t = make(d); total += check(t); release(t); }
    }
    total += check(ll);
    release(ll);
    printf("%llu\n", (unsigned long long)total);
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    long n = atol(argv[2]);
    if (!strcmp(argv[1], "nbody")) nbody(n);
    else if (!strcmp(argv[1], "spectral")) spectral(n);
    else if (!strcmp(argv[1], "mandelbrot")) mandelbrot(n);
    else if (!strcmp(argv[1], "binarytrees")) binarytrees((int)n);
    else return 2;
    return 0;
}
