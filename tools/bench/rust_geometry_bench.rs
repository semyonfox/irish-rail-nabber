#[path = "../../api/src/geometry.rs"]
mod geometry;

use std::env;
use std::hint::black_box;
use std::time::Instant;

fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    let idx = (((p / 100.0) * sorted.len() as f64).ceil() as usize)
        .saturating_sub(1)
        .min(sorted.len() - 1);
    sorted[idx]
}

struct Stats {
    min: f64,
    p50: f64,
    p95: f64,
    max: f64,
    mean: f64,
    n: usize,
}

fn bench<F: FnMut() -> usize>(iterations: usize, mut f: F) -> Stats {
    for _ in 0..3 {
        black_box(f());
    }
    let mut times = Vec::with_capacity(iterations);
    for _ in 0..iterations {
        let t0 = Instant::now();
        black_box(f());
        times.push(t0.elapsed().as_secs_f64() * 1000.0);
    }
    times.sort_by(|a, b| a.total_cmp(b));
    let min = *times.first().unwrap_or(&0.0);
    let p50 = percentile(&times, 50.0);
    let p95 = percentile(&times, 95.0);
    let max = *times.last().unwrap_or(&0.0);
    let mean = times.iter().sum::<f64>() / times.len().max(1) as f64;
    Stats {
        min,
        p50,
        p95,
        max,
        mean,
        n: times.len(),
    }
}

fn make_route(n: usize) -> Vec<geometry::LatLon> {
    (0..n)
        .map(|i| {
            let t = i as f64 / n as f64;
            let lat = 53.28 + t * 0.14 + (t * 25.0).sin() * 0.0025;
            let lon = -6.38 + t * 0.22 + (t * 17.0).cos() * 0.0030;
            (lat, lon)
        })
        .collect()
}

fn fmt_stats(name: &str, s: &Stats) -> String {
    format!(
        "\"{}\":{{\"min_ms\":{:.3},\"p50_ms\":{:.3},\"p95_ms\":{:.3},\"max_ms\":{:.3},\"mean_ms\":{:.3},\"n\":{}}}",
        name, s.min, s.p50, s.p95, s.max, s.mean, s.n
    )
}

fn main() {
    let iterations: usize = env::args()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(20);

    let route_500 = make_route(500);
    let route_400 = make_route(400);
    let vehicles: Vec<geometry::LatLon> = (0..200)
        .map(|i| {
            let base = route_400[(i * 2) % route_400.len()];
            (base.0 + 0.00012, base.1 - 0.00015)
        })
        .collect();

    let simplify_stats = bench(iterations, || {
        let mut total = 0usize;
        for _ in 0..25 {
            total += geometry::simplify(black_box(&route_500), 15.0).len();
        }
        total
    });

    let encode_stats = bench(iterations, || {
        let mut total = 0usize;
        for _ in 0..50 {
            total += geometry::encode_polyline(black_box(&route_500)).len();
        }
        total
    });

    let route_line = geometry::RouteLine::new(&route_400).expect("valid route line");
    let project_stats = bench(iterations, || {
        let mut acc = 0.0f64;
        for _ in 0..5 {
            for &v in &vehicles {
                let proj = route_line.project(black_box(v));
                acc += proj.along_m + proj.offset_m;
            }
        }
        acc as usize
    });

    println!(
        "{{{},{},{}}}",
        fmt_stats("api_geometry_simplify_25x500", &simplify_stats),
        fmt_stats("api_geometry_encode_50x500", &encode_stats),
        fmt_stats("api_geometry_project_1000x400", &project_stats),
    );
}
