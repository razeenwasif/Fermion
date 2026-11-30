//! Reference kernels shared with the C, Python and JavaScript versions.
//! Usage: kernels <nbody|spectral|mandelbrot|mandelbrot_mt|binarytrees> <n> [threads]
use std::env;
use std::f64::consts::PI;

const SOLAR_MASS: f64 = 4.0 * PI * PI;
const DAYS_PER_YEAR: f64 = 365.24;

#[derive(Clone, Copy)]
struct Body {
    pos: [f64; 3],
    vel: [f64; 3],
    mass: f64,
}

fn body(p: [f64; 3], v: [f64; 3], m: f64) -> Body {
    Body { pos: p, vel: [v[0] * DAYS_PER_YEAR, v[1] * DAYS_PER_YEAR, v[2] * DAYS_PER_YEAR], mass: m * SOLAR_MASS }
}

fn bodies() -> [Body; 5] {
    [
        Body { pos: [0.0; 3], vel: [0.0; 3], mass: SOLAR_MASS },
        body([4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01],
             [1.66007664274403694e-03, 7.69901118419740425e-03, -6.90460016972063023e-05], 9.54791938424326609e-04),
        body([8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01],
             [-2.76742510726862411e-03, 4.99852801234917238e-03, 2.30417297573763929e-05], 2.85885980666130812e-04),
        body([1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01],
             [2.96460137564761618e-03, 2.37847173959480950e-03, -2.96589568540237556e-05], 4.36624404335156298e-05),
        body([1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01],
             [2.68067772490389322e-03, 1.62824170038242295e-03, -9.51592254519715870e-05], 5.15138902046611451e-05),
    ]
}

fn energy(b: &[Body; 5]) -> f64 {
    let mut e = 0.0;
    for i in 0..5 {
        let v = b[i].vel;
        e += 0.5 * b[i].mass * (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
        for j in i + 1..5 {
            let d = [b[i].pos[0] - b[j].pos[0], b[i].pos[1] - b[j].pos[1], b[i].pos[2] - b[j].pos[2]];
            e -= b[i].mass * b[j].mass / (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
        }
    }
    e
}

fn nbody(steps: usize) -> String {
    let mut b = bodies();
    let mut p = [0.0; 3];
    for x in b.iter() {
        for k in 0..3 {
            p[k] += x.vel[k] * x.mass;
        }
    }
    for k in 0..3 {
        b[0].vel[k] = -p[k] / SOLAR_MASS;
    }
    let dt = 0.01;
    for _ in 0..steps {
        for i in 0..5 {
            for j in i + 1..5 {
                let d = [b[i].pos[0] - b[j].pos[0], b[i].pos[1] - b[j].pos[1], b[i].pos[2] - b[j].pos[2]];
                let d2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
                let mag = dt / (d2 * d2.sqrt());
                let (mi, mj) = (b[i].mass * mag, b[j].mass * mag);
                for k in 0..3 {
                    b[i].vel[k] -= d[k] * mj;
                    b[j].vel[k] += d[k] * mi;
                }
            }
        }
        for x in b.iter_mut() {
            for k in 0..3 {
                x.pos[k] += dt * x.vel[k];
            }
        }
    }
    format!("{:.9}", energy(&b))
}

fn a(i: usize, j: usize) -> f64 {
    1.0 / (((i + j) * (i + j + 1) / 2 + i + 1) as f64)
}

fn av(u: &[f64], v: &mut [f64]) {
    for i in 0..u.len() {
        v[i] = (0..u.len()).map(|j| a(i, j) * u[j]).sum();
    }
}

fn atv(u: &[f64], v: &mut [f64]) {
    for i in 0..u.len() {
        v[i] = (0..u.len()).map(|j| a(j, i) * u[j]).sum();
    }
}

fn atav(u: &[f64], v: &mut [f64], tmp: &mut [f64]) {
    av(u, tmp);
    atv(tmp, v);
}

fn spectral(n: usize) -> String {
    let (mut u, mut v, mut tmp) = (vec![1.0; n], vec![0.0; n], vec![0.0; n]);
    for _ in 0..10 {
        atav(&u, &mut v, &mut tmp);
        atav(&v, &mut u, &mut tmp);
    }
    let vbv: f64 = u.iter().zip(&v).map(|(x, y)| x * y).sum();
    let vv: f64 = v.iter().map(|x| x * x).sum();
    format!("{:.9}", (vbv / vv).sqrt())
}

fn mandel_rows(n: usize, rows: std::ops::Range<usize>) -> u64 {
    let mut inside = 0u64;
    for y in rows {
        let ci = 2.0 * y as f64 / n as f64 - 1.0;
        for x in 0..n {
            let cr = 2.0 * x as f64 / n as f64 - 1.5;
            let (mut zr, mut zi) = (0.0f64, 0.0f64);
            let mut escaped = false;
            for _ in 0..50 {
                let tr = zr * zr - zi * zi + cr;
                let ti = 2.0 * zr * zi + ci;
                zr = tr;
                zi = ti;
                if zr * zr + zi * zi > 4.0 {
                    escaped = true;
                    break;
                }
            }
            if !escaped {
                inside += 1;
            }
        }
    }
    inside
}

fn mandelbrot_mt(n: usize, threads: usize) -> String {
    let chunk = (n + threads - 1) / threads;
    let total: u64 = std::thread::scope(|s| {
        let handles: Vec<_> = (0..threads)
            .map(|t| {
                let lo = (t * chunk).min(n);
                let hi = ((t + 1) * chunk).min(n);
                s.spawn(move || mandel_rows(n, lo..hi))
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).sum()
    });
    total.to_string()
}

struct Node {
    l: Option<Box<Node>>,
    r: Option<Box<Node>>,
}

fn make(d: u32) -> Box<Node> {
    if d == 0 {
        Box::new(Node { l: None, r: None })
    } else {
        Box::new(Node { l: Some(make(d - 1)), r: Some(make(d - 1)) })
    }
}

fn check(t: &Node) -> u64 {
    1 + t.l.as_ref().map_or(0, |n| check(n)) + t.r.as_ref().map_or(0, |n| check(n))
}

fn binarytrees(n: u32) -> String {
    let min = 4;
    let max = n.max(min + 2);
    let mut total = check(&make(max + 1));
    let long_lived = make(max);
    let mut d = min;
    while d <= max {
        for _ in 0..(1u64 << (max - d + min)) {
            total += check(&make(d));
        }
        d += 2;
    }
    total += check(&long_lived);
    total.to_string()
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let n: usize = args[2].parse().unwrap();
    let out = match args[1].as_str() {
        "nbody" => nbody(n),
        "spectral" => spectral(n),
        "mandelbrot" => mandel_rows(n, 0..n).to_string(),
        "mandelbrot_mt" => {
            let t = args.get(3).and_then(|s| s.parse().ok()).unwrap_or_else(|| {
                std::thread::available_parallelism().map(|p| p.get()).unwrap_or(1)
            });
            mandelbrot_mt(n, t)
        }
        "binarytrees" => binarytrees(n as u32),
        k => panic!("unknown kernel {k}"),
    };
    println!("{out}");
}
