use std::collections::HashMap;
use std::hint::black_box;
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::http::{header, HeaderValue};
use axum::routing::get;
use axum::Router;
use chrono::DateTime;
use irish_rail_api::geometry::{encode_polyline, simplify, LatLon, RouteLine};
use irish_rail_api::rate_limit::plan_limit;
use irish_rail_api::schema::build_schema;
use irish_rail_api::schema::bus_live::{find_bunches, RunningVehicle, ShapeKey};
use irish_rail_api::schema::types::{BusRouteShape, BusShapePoint, Station, TrainPosition};
use irish_rail_api::state::QueryCache;
use serde::Serialize;
use sqlx::postgres::PgPoolOptions;
use tokio::sync::watch;
use tower_http::compression::CompressionLayer;

fn bench_sync<F: FnMut()>(name: &str, warmup: usize, iters: usize, mut f: F) {
    for _ in 0..warmup {
        f();
    }
    let start = Instant::now();
    for _ in 0..iters {
        f();
    }
    print_result(name, iters, start.elapsed());
}

async fn bench_async<F, Fut>(name: &str, warmup: usize, iters: usize, mut f: F)
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = ()>,
{
    for _ in 0..warmup {
        f().await;
    }
    let start = Instant::now();
    for _ in 0..iters {
        f().await;
    }
    print_result(name, iters, start.elapsed());
}

fn print_result(name: &str, iters: usize, elapsed: Duration) {
    let per_op_ns = elapsed.as_nanos() as f64 / iters as f64;
    let ops_per_sec = iters as f64 / elapsed.as_secs_f64();
    if per_op_ns >= 1_000_000.0 {
        println!(
            "{name:<42} {:>9.2} ms/op   {:>10.1} ops/s  ({iters} iters)",
            per_op_ns / 1_000_000.0,
            ops_per_sec
        );
    } else if per_op_ns >= 1_000.0 {
        println!(
            "{name:<42} {:>9.2} us/op   {:>10.1} ops/s  ({iters} iters)",
            per_op_ns / 1_000.0,
            ops_per_sec
        );
    } else {
        println!(
            "{name:<42} {:>9.2} ns/op   {:>10.1} ops/s  ({iters} iters)",
            per_op_ns, ops_per_sec
        );
    }
}

fn sample_curve(len: usize) -> Vec<LatLon> {
    (0..len)
        .map(|i| {
            let t = i as f64 / len as f64;
            let lat = 53.30 + t * 0.12 + (t * 25.0).sin() * 0.0008;
            let lon = -6.30 + t * 0.10 + (t * 17.0).cos() * 0.0006;
            (lat, lon)
        })
        .collect()
}

fn sample_stations(count: usize) -> Vec<Station> {
    (0..count)
        .map(|i| Station {
            station_code: format!("ST{i:03}"),
            station_desc: format!("Dublin Station {i}"),
            station_type: Some(if i % 3 == 0 { "D" } else { "M" }.to_string()),
            is_dart: Some(i % 3 == 0),
            latitude: Some(53.30 + (i as f64) * 0.001),
            longitude: Some(-6.25 - (i as f64) * 0.001),
        })
        .collect()
}

fn sample_bus_shapes(shape_count: usize, points_per_shape: usize) -> Vec<BusRouteShape> {
    let base_curve = sample_curve(points_per_shape);
    (0..shape_count)
        .map(|s| {
            let offset = (s as f64) * 0.0002;
            let points: Vec<BusShapePoint> = base_curve
                .iter()
                .enumerate()
                .map(|(idx, &(lat, lon))| BusShapePoint {
                    latitude: lat + offset,
                    longitude: lon - offset,
                    sequence: idx as i64,
                })
                .collect();
            let polyline = encode_polyline(
                &base_curve
                    .iter()
                    .map(|&(lat, lon)| (lat + offset, lon - offset))
                    .collect::<Vec<_>>(),
            );
            BusRouteShape {
                route_id: format!("R{s:03}"),
                route_short_name: Some(format!("{}", 10 + (s % 90))),
                shape_id: format!("SHP_{s:03}"),
                route_color: Some("0072CE".to_string()),
                points,
                polyline,
            }
        })
        .collect()
}

fn sample_running_vehicles(
    route_count: usize,
    vehicles_per_route: usize,
) -> (Vec<RunningVehicle>, HashMap<ShapeKey, Arc<Vec<LatLon>>>) {
    let mut vehicles = Vec::with_capacity(route_count * vehicles_per_route);
    let mut geometry = HashMap::with_capacity(route_count);
    let base_ts = DateTime::from_timestamp(1_800_000_000, 0).unwrap();

    for r in 0..route_count {
        let shape_id = format!("shape_{r:02}");
        let route_id = format!("route_{r:02}");
        let curve = sample_curve(200);
        geometry.insert((1, shape_id.clone()), Arc::new(curve));

        for v in 0..vehicles_per_route {
            let frac = 0.15 + (v as f64) * 0.03;
            vehicles.push(RunningVehicle {
                feed_version_id: 1,
                trip_id: format!("trip_{r:02}_{v:02}"),
                route_id: route_id.clone(),
                route_short_name: Some(format!("{}A", r + 1)),
                headsign: Some("City Centre".to_string()),
                shape_id: shape_id.clone(),
                latitude: 53.30 + frac * 0.12,
                longitude: -6.30 + frac * 0.10,
                start_seconds: (600 + v as i32 * 12) * 60,
                reported_at: base_ts,
            });
        }
    }

    (vehicles, geometry)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct BenchSsePayload<'a> {
    live_trains: &'a [TrainPosition],
    country_board: &'a [Option<i32>],
}

fn main() {
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("tokio runtime");

    rt.block_on(run_benchmarks());
}

async fn run_benchmarks() {
    println!("irish-rail-api hot-path benchmarks");
    println!("{}", "-".repeat(78));

    let curve_1000 = sample_curve(1_000);
    bench_sync("geometry::simplify (1000 pts, 8m)", 20, 400, || {
        black_box(simplify(black_box(&curve_1000), 8.0));
    });

    let curve_500 = sample_curve(500);
    bench_sync("geometry::encode_polyline (500 pts)", 50, 2_000, || {
        black_box(encode_polyline(black_box(&curve_500)));
    });

    let route_line = RouteLine::new(&sample_curve(400)).unwrap();
    let probe_points = sample_curve(200);
    bench_sync("geometry::RouteLine::project (200x400)", 20, 500, || {
        let mut acc = 0.0_f64;
        for &pt in &probe_points {
            let p = route_line.project(black_box(pt));
            acc += p.along_m + p.offset_m;
        }
        black_box(acc);
    });

    let (vehicles, geometry) = sample_running_vehicles(20, 20);
    bench_sync("bus_live::find_bunches (400 vehicles)", 10, 150, || {
        black_box(find_bunches(black_box(&vehicles), black_box(&geometry)));
    });

    let pool = PgPoolOptions::new()
        .connect_lazy("postgresql://postgres:postgres@127.0.0.1:1/bench")
        .unwrap();
    let cache = QueryCache::new();
    cache.stations.insert((), Arc::new(sample_stations(171))).await;
    cache
        .bus_live_route_shapes
        .insert(200, Arc::new(sample_bus_shapes(200, 120)))
        .await;
    let schema = build_schema(pool, cache);

    let stations_query = "{ stations { stationCode stationDesc stationType isDart latitude longitude } }";
    bench_async("graphql::stations cache hit (171 rows)", 20, 500, || {
        let schema = schema.clone();
        async move {
            let res = schema.execute(stations_query).await;
            assert!(res.errors.is_empty());
            black_box(res.data);
        }
    })
    .await;

    let shapes_query = "{ busLiveRouteShapes(limit: 200) { routeId routeShortName shapeId routeColor polyline } }";
    bench_async("graphql::busLiveRouteShapes (200x120)", 5, 100, || {
        let schema = schema.clone();
        async move {
            let res = schema.execute(shapes_query).await;
            assert!(res.errors.is_empty());
            black_box(res.data);
        }
    })
    .await;

    let trains: Vec<TrainPosition> = (0..120)
        .map(|i| TrainPosition {
            train_code: format!("D{i:03}"),
            train_date: Some("2026-12-11".to_string()),
            latitude: Some(53.30 + (i as f64) * 0.001),
            longitude: Some(-6.20 - (i as f64) * 0.001),
            train_status: Some("R".to_string()),
            direction: Some("Northbound".to_string()),
            train_type: Some("DART".to_string()),
            fetched_at: Some("2026-12-11T12:00:00".to_string()),
        })
        .collect();
    let board: Vec<Option<i32>> = (0..100).map(|i| Some(i % 15)).collect();
    let (tx, _rx) = watch::channel::<Option<Arc<str>>>(None);
    let mut receivers: Vec<_> = (0..64).map(|_| tx.subscribe()).collect();

    bench_sync("sse::serialize + watch fanout (64 cli)", 50, 2_000, || {
        let json = serde_json::to_string(&BenchSsePayload {
            live_trains: &trains,
            country_board: &board,
        })
        .unwrap();
        let shared: Arc<str> = json.into();
        tx.send_replace(Some(shared));
        for rx in &mut receivers {
            let current = rx.borrow_and_update().clone();
            black_box(current);
        }
    });

    bench_sync("rate_limit::plan_limit (cached config)", 1_000, 200_000, || {
        black_box(plan_limit(black_box("free")));
        black_box(plan_limit(black_box("coffee")));
        black_box(plan_limit(black_box("pro")));
    });

    let sample_json = serde_json::to_string(&BenchSsePayload {
        live_trains: &trains,
        country_board: &board,
    })
    .unwrap();
    let raw_len = sample_json.len();
    let payload = sample_json.clone();
    let app = Router::new()
        .route(
            "/json",
            get(move || {
                let body = payload.clone();
                async move {
                    (
                        [(
                            header::CONTENT_TYPE,
                            HeaderValue::from_static("application/json"),
                        )],
                        body,
                    )
                }
            }),
        )
        .layer(CompressionLayer::new());

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });
    let client = reqwest::Client::new();
    let url = format!("http://{addr}/json");

    let gzip_sample = client
        .get(&url)
        .header(header::ACCEPT_ENCODING, "gzip")
        .send()
        .await
        .unwrap()
        .bytes()
        .await
        .unwrap();
    let br_sample = client
        .get(&url)
        .header(header::ACCEPT_ENCODING, "br")
        .send()
        .await
        .unwrap()
        .bytes()
        .await
        .unwrap();
    println!(
        "compression ratio ({raw_len} B raw): gzip = {} B ({:.1}% saved), br = {} B ({:.1}% saved)",
        gzip_sample.len(),
        (1.0 - gzip_sample.len() as f64 / raw_len as f64) * 100.0,
        br_sample.len(),
        (1.0 - br_sample.len() as f64 / raw_len as f64) * 100.0,
    );

    bench_async("http::compression gzip (24KB JSON)", 5, 50, || {
        let client = client.clone();
        let url = url.clone();
        async move {
            let bytes = client
                .get(&url)
                .header(header::ACCEPT_ENCODING, "gzip")
                .send()
                .await
                .unwrap()
                .bytes()
                .await
                .unwrap();
            black_box(bytes);
        }
    })
    .await;

    bench_async("http::compression br (24KB JSON)", 5, 30, || {
        let client = client.clone();
        let url = url.clone();
        async move {
            let bytes = client
                .get(&url)
                .header(header::ACCEPT_ENCODING, "br")
                .send()
                .await
                .unwrap()
                .bytes()
                .await
                .unwrap();
            black_box(bytes);
        }
    })
    .await;

    server.abort();
}
