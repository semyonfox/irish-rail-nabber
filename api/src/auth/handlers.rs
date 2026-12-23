use axum::{extract::State, http::StatusCode, Extension, Json};
use serde::Serialize;
use sqlx::PgPool;
use uuid::Uuid;

use crate::{
    db::users,
    models::{AuthUser, UserRow},
    state::AppState,
};

// Clerk owns sign-in, sign-up and sessions. Account endpoints expose the signed-in
// user's local plan role and billing state
// ADR-0001

#[derive(Debug, Serialize)]
pub struct MeResponse {
    pub id: String,
    pub email: String,
    pub display_name: Option<String>,
    pub role: String,
    pub can_manage_billing: bool,
    pub created_at: String,
}

#[derive(Debug, Serialize)]
pub struct SessionResponse {
    pub user: Option<MeResponse>,
}

#[derive(Debug, Serialize)]
pub struct ErrorResponse {
    pub error: String,
}

pub type ApiError = (StatusCode, Json<ErrorResponse>);

pub fn json_error(status: StatusCode, message: &str) -> ApiError {
    (
        status,
        Json(ErrorResponse {
            error: message.to_string(),
        }),
    )
}

pub fn require_auth(auth_user: Option<AuthUser>) -> Result<AuthUser, ApiError> {
    auth_user.ok_or_else(|| json_error(StatusCode::UNAUTHORIZED, "not authenticated"))
}

pub async fn load_user(pool: &PgPool, id: Uuid) -> Result<UserRow, ApiError> {
    users::find_user_by_id(pool, id)
        .await
        .map_err(|_| json_error(StatusCode::INTERNAL_SERVER_ERROR, "database error"))?
        .ok_or_else(|| json_error(StatusCode::UNAUTHORIZED, "user not found"))
}

fn as_me(user: UserRow) -> MeResponse {
    MeResponse {
        id: user.id.to_string(),
        email: user.email,
        display_name: user.display_name,
        role: user.role,
        can_manage_billing: user.polar_customer_id.is_some(),
        created_at: user.created_at.to_rfc3339(),
    }
}

#[derive(Debug, Serialize)]
pub struct ConfigResponse {
    pub clerk_publishable_key: Option<String>,
    pub billing_enabled: bool,
}

// the publishable key is public; serving it at runtime keeps it out of the
// dashboard build, whose docker context ignores .env files
pub async fn config() -> Json<ConfigResponse> {
    Json(ConfigResponse {
        clerk_publishable_key: std::env::var("CLERK_PUBLISHABLE_KEY")
            .ok()
            .filter(|key| key.starts_with("pk_")),
        billing_enabled: crate::billing::handlers::billing_enabled(),
    })
}

pub async fn me(
    State(state): State<AppState>,
    Extension(auth_user): Extension<Option<AuthUser>>,
) -> Result<Json<MeResponse>, ApiError> {
    let auth_user = require_auth(auth_user)?;
    let user = load_user(&state.pool, auth_user.id).await?;

    Ok(Json(as_me(user)))
}

pub async fn session(
    State(state): State<AppState>,
    Extension(auth_user): Extension<Option<AuthUser>>,
) -> Result<Json<SessionResponse>, ApiError> {
    let Some(auth_user) = auth_user else {
        return Ok(Json(SessionResponse { user: None }));
    };

    let user = users::find_user_by_id(&state.pool, auth_user.id)
        .await
        .map_err(|_| json_error(StatusCode::INTERNAL_SERVER_ERROR, "database error"))?;

    Ok(Json(SessionResponse {
        user: user.map(as_me),
    }))
}
