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
use std::path::Path;
use tower_http::{cors::CorsLayer, limit::RequestBodyLimitLayer};

use models::AuthUser;
use state::{AppState, QueryCache};

const MAX_GRAPHQL_BODY_BYTES: usize = 128 * 1024;

async fn graphql_handler(
    State(state): State<AppState>,
    Extension(auth_user): Extension<Option<AuthUser>>,
    Extension(ip): Extension<rate_limit::AlertIp>,
    req: Result<GraphQLRequest, async_graphql_axum::rejection::GraphQLRejection>,
) -> Result<GraphQLResponse, StatusCode> {
    let req = req.map_err(|_| StatusCode::BAD_REQUEST)?.into_inner();
    let sensitive = req.query.contains("mutation") || req.query.contains("AlertDevice");
    let mut response = state.schema.execute(req.data(auth_user).data(ip)).await;
    if sensitive {
        for error in &mut response.errors {
            schema::redact_alert_error(error);
        }
    }
    Ok(response.into())
}

async fn graphql_playground() -> impl IntoResponse {
    Html(playground_source(GraphQLPlaygroundConfig::new("/graphql")))
}

async fn health() -> impl IntoResponse {
    (StatusCode::OK, "ok")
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
