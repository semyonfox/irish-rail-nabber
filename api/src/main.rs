mod auth;
mod billing;
mod chat;
mod db;
mod geometry;
mod live_rail;
mod models;
mod rate_limit;
mod schema;
mod state;

use async_graphql::http::{playground_source, GraphQLPlaygroundConfig};
use async_graphql_axum::{GraphQLRequest, GraphQLResponse};
use axum::{
    extract::State,
    http::{header, Method, StatusCode},
    middleware as axum_middleware,
    response::{Html, IntoResponse},
    routing::{get, post},
    Extension, Router,
};
use std::{path::Path, time::Duration};
use tower_http::{
    compression::CompressionLayer, cors::CorsLayer, limit::RequestBodyLimitLayer,
};

use models::AuthUser;
use state::{AppState, QueryCache};

const MAX_GRAPHQL_BODY_BYTES: usize = 128 * 1024;
const HEALTH_CHECK_TIMEOUT: Duration = Duration::from_secs(2);

async fn graphql_handler(
    State(state): State<AppState>,
    Extension(auth_user): Extension<Option<AuthUser>>,
    req: GraphQLRequest,
) -> GraphQLResponse {
    state
        .schema
        .execute(req.into_inner().data(auth_user))
        .await
        .into()
}

async fn graphql_playground() -> impl IntoResponse {
    Html(playground_source(GraphQLPlaygroundConfig::new("/graphql")))
}

async fn health(State(state): State<AppState>) -> impl IntoResponse {
    match tokio::time::timeout(
        HEALTH_CHECK_TIMEOUT,
        sqlx::query_scalar::<_, i32>("SELECT 1").fetch_one(&state.pool),
    )
    .await
    {
        Ok(Ok(_)) => (StatusCode::OK, "ok"),
        Ok(Err(error)) => {
            tracing::warn!(%error, "health check database query failed");
            (StatusCode::SERVICE_UNAVAILABLE, "database unavailable")
        }
        Err(_) => {
            tracing::warn!("health check timed out waiting for database");
            (StatusCode::SERVICE_UNAVAILABLE, "database unavailable")
        }
    }
}

fn load_dotenv() {
    dotenvy::from_filename(".env.local").ok();
    dotenvy::dotenv().ok();

    if let Some(repo_root) =
        option_env!("CARGO_MANIFEST_DIR").and_then(|dir| Path::new(dir).parent())
    {
        dotenvy::from_path(repo_root.join(".env.local")).ok();
        dotenvy::from_path(repo_root.join(".env")).ok();
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    load_dotenv();

    tracing_subscriber::fmt()
        .with_env_filter("irish_rail_api=info")
        .init();

    let client_ip_config = rate_limit::ClientIpConfig::from_env()?;

    let pool = db::create_pool().await;
    tracing::info!("connected to database");

    let cache = QueryCache::new();
    let schema = schema::build_schema(pool.clone(), cache.clone());
    let app_state = AppState { pool, schema };

    let cors_origins = std::env::var("CORS_ORIGINS")
        .unwrap_or_else(|_| "http://localhost:3000,http://localhost:5173".to_string());
    let origins: Vec<_> = cors_origins
        .split(',')
        .filter_map(|origin| origin.trim().parse().ok())
        .collect();

    let cors = CorsLayer::new()
        .allow_origin(origins)
        .allow_methods([Method::GET, Method::POST, Method::OPTIONS])
        .allow_headers([header::CONTENT_TYPE, header::AUTHORIZATION, header::COOKIE])
        .allow_credentials(true);

    let auth_routes = Router::new()
        .route("/config", get(auth::handlers::config))
        .route("/session", get(auth::handlers::session))
        .route("/me", get(auth::handlers::me));

    let billing_routes = Router::new()
        .route(
            "/checkout",
            post(billing::handlers::checkout).layer(axum_middleware::from_fn_with_state(
                app_state.clone(),
                rate_limit::billing_checkout_rate_limit,
            )),
        )
        .route(
            "/portal",
            post(billing::handlers::portal).layer(axum_middleware::from_fn_with_state(
                app_state.clone(),
                rate_limit::billing_portal_rate_limit,
            )),
        )
        .route("/limits", get(billing::handlers::limits))
        .route("/usage", get(billing::handlers::usage));

    let chat_routes = Router::new().route("/chat", post(chat::chat));

    let graphql_routes = Router::new()
        .route("/graphql", get(graphql_playground).post(graphql_handler))
        .layer(RequestBodyLimitLayer::new(MAX_GRAPHQL_BODY_BYTES))
        .layer(axum_middleware::from_fn_with_state(
            app_state.clone(),
            rate_limit::graphql_rate_limit,
        ));

    let live_rail_routes = Router::new()
        .route(
            "/live/rail",
            get(live_rail::live_rail).head(|| async { StatusCode::METHOD_NOT_ALLOWED }),
        )
        .layer(Extension(live_rail::LiveRail::spawn(
            app_state.pool.clone(),
            cache,
        )))
        .layer(axum_middleware::from_fn_with_state(
            app_state.clone(),
            rate_limit::live_rail_rate_limit,
        ));

    let app = Router::new()
        .merge(graphql_routes)
        .merge(live_rail_routes)
        .merge(chat_routes.layer(axum_middleware::from_fn_with_state(
            app_state.clone(),
            rate_limit::graphql_rate_limit,
        )))
        .nest("/auth", auth_routes)
        .nest("/billing", billing_routes)
        .route("/billing/webhook", post(billing::handlers::webhook))
        .route("/health", get(health))
        .layer(axum_middleware::from_fn_with_state(
            app_state.clone(),
            auth::middleware::auth_middleware,
        ))
        .layer(Extension(client_ip_config))
        .layer(CompressionLayer::new())
        .layer(cors)
        .with_state(app_state);

    let addr = "0.0.0.0:8000";
    tracing::info!("listening on {}", addr);

    let listener = tokio::net::TcpListener::bind(addr).await?;
    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<std::net::SocketAddr>(),
    )
    .await?;

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::HeaderValue;
    use sqlx::postgres::PgPoolOptions;

    async fn spawn_test_server(app: Router) -> (std::net::SocketAddr, tokio::task::JoinHandle<()>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });
        (addr, handle)
    }

    #[tokio::test]
    async fn compression_shrinks_json_and_skips_event_streams() {
        let sample_json: String = {
            let mut items = Vec::with_capacity(200);
            for i in 0..200 {
                items.push(format!(
                    r#"{{"trainCode":"D{:03}","latitude":53.{:04},"longitude":-6.{:04},"direction":"Northbound","trainStatus":"R","trainType":"DART"}}"#,
                    i,
                    3000 + i,
                    2000 + i
                ));
            }
            format!(r#"{{"data":{{"liveTrains":[{}]}}}}"#, items.join(","))
        };
        let raw_len = sample_json.len();

        let json_payload = sample_json.clone();
        let app = Router::new()
            .route(
                "/json",
                get(move || {
                    let body = json_payload.clone();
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
            .route(
                "/sse",
                get(|| async {
                    (
                        [(
                            header::CONTENT_TYPE,
                            HeaderValue::from_static("text/event-stream"),
                        )],
                        "data: {\"liveTrains\":[]}\n\n",
                    )
                }),
            )
            .layer(CompressionLayer::new());

        let (addr, handle) = spawn_test_server(app).await;
        let client = reqwest::Client::new();

        let gzip_res = client
            .get(format!("http://{addr}/json"))
            .header(header::ACCEPT_ENCODING, "gzip")
            .send()
            .await
            .unwrap();
        assert_eq!(
            gzip_res
                .headers()
                .get(header::CONTENT_ENCODING)
                .and_then(|v| v.to_str().ok()),
            Some("gzip")
        );
        let gzip_bytes = gzip_res.bytes().await.unwrap();
        assert!(
            gzip_bytes.len() * 4 < raw_len,
            "expected >75% gzip reduction: {} vs {}",
            gzip_bytes.len(),
            raw_len
        );

        let br_res = client
            .get(format!("http://{addr}/json"))
            .header(header::ACCEPT_ENCODING, "br")
            .send()
            .await
            .unwrap();
        assert_eq!(
            br_res
                .headers()
                .get(header::CONTENT_ENCODING)
                .and_then(|v| v.to_str().ok()),
            Some("br")
        );
        let br_bytes = br_res.bytes().await.unwrap();
        assert!(
            br_bytes.len() * 4 < raw_len,
            "expected >75% brotli reduction: {} vs {}",
            br_bytes.len(),
            raw_len
        );

        let sse_res = client
            .get(format!("http://{addr}/sse"))
            .header(header::ACCEPT_ENCODING, "gzip, br")
            .send()
            .await
            .unwrap();
        assert!(
            sse_res.headers().get(header::CONTENT_ENCODING).is_none(),
            "SSE stream must not be compressed"
        );

        handle.abort();
    }

    #[tokio::test]
    async fn health_returns_service_unavailable_when_database_is_unreachable() {
        let pool = PgPoolOptions::new()
            .acquire_timeout(Duration::from_millis(200))
            .connect_lazy("postgresql://postgres:postgres@127.0.0.1:1/unreachable")
            .unwrap();
        let schema = schema::build_schema(pool.clone(), QueryCache::new());
        let app = Router::new()
            .route("/health", get(health))
            .with_state(AppState { pool, schema });

        let (addr, handle) = spawn_test_server(app).await;
        let client = reqwest::Client::new();
        let started = std::time::Instant::now();
        let res = client
            .get(format!("http://{addr}/health"))
            .send()
            .await
            .unwrap();
        assert_eq!(res.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert!(started.elapsed() < Duration::from_secs(3));

        handle.abort();
    }
}
