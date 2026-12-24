use async_graphql::{Context, Error, Result};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use reqwest::Url;
use sha2::{Digest, Sha256};
use sqlx::{PgPool, Postgres, Transaction};
use uuid::Uuid;

use crate::{db::usage::record_daily_request, rate_limit::AlertIp};

pub(super) fn allowed_endpoint(endpoint: &str) -> bool {
    if endpoint.len() > 2048 || !endpoint.is_ascii() {
        return false;
    }
    let Ok(url) = Url::parse(endpoint) else {
        return false;
    };
    if url.as_str() != endpoint
        || url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
        || url.fragment().is_some()
        || url.path().trim_matches('/').is_empty()
    {
        return false;
    }
    match url.host_str() {
        Some("fcm.googleapis.com" | "updates.push.services.mozilla.com" | "web.push.apple.com") => {
            true
        }
        Some(host) => host
            .strip_suffix(".notify.windows.com")
            .is_some_and(|label| {
                (1..=63).contains(&label.len())
                    && !label.starts_with('-')
                    && !label.ends_with('-')
                    && label
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b == b'-')
            }),
        None => false,
    }
}

pub(super) fn unavailable(_: sqlx::Error) -> Error {
    Error::new("Trip alerts unavailable")
}

pub(super) fn token_hash(token: &str) -> Vec<u8> {
    Sha256::digest(token.as_bytes()).to_vec()
}

pub(super) async fn charge(pool: &PgPool, bucket: String, limit: i64) -> Result<()> {
    let count = record_daily_request(pool, &bucket, "free")
        .await
        .map_err(unavailable)?;
    if count > limit {
        return Err(Error::new("Daily trip alert limit reached"));
    }
    Ok(())
}

pub(super) async fn metered_pool<'a>(ctx: &'a Context<'_>, deleting: bool) -> Result<&'a PgPool> {
    if !deleting && !ctx.data::<super::TripAlertConfig>()?.enabled {
        return Err(Error::new("Trip alerts unavailable"));
    }
    let pool = ctx.data::<PgPool>()?;
    let ip = ctx.data::<AlertIp>()?;
    charge(pool, format!("trip-alert:ip:{}", ip.0), 100).await?;
    Ok(pool)
}

pub(super) fn public_key() -> Option<String> {
    let key = std::env::var("VAPID_PUBLIC_KEY").ok()?;
    let bytes = URL_SAFE_NO_PAD.decode(&key).ok()?;
    (bytes.len() == 65
        && bytes[0] == 4
        && ["VAPID_PRIVATE_KEY", "VAPID_SUBJECT"]
            .iter()
            .all(|name| std::env::var(name).is_ok_and(|v| !v.trim().is_empty())))
    .then_some(key)
}

pub(super) fn expo_address(s: &str) -> bool {
    s.strip_prefix("ExponentPushToken[")
        .and_then(|s| s.strip_suffix(']'))
        .is_some_and(|s| {
            (20..=64).contains(&s.len())
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        })
}

pub(super) fn missing() -> Error {
    Error::new("Alert not found")
}

pub(super) async fn owned<'a>(
    ctx: &'a Context<'_>,
    token: &str,
    deleting: bool,
) -> Result<(Transaction<'a, Postgres>, Uuid)> {
    let pool = metered_pool(ctx, deleting).await?;
    let hash = token_hash(token);
    let id = sqlx::query_scalar::<_, Uuid>(
        "SELECT id FROM rail_push_subscribers
        WHERE token_hash = $1 AND last_used_at > now() - interval '90 days'",
    )
    .bind(&hash)
    .fetch_optional(pool)
    .await
    .map_err(unavailable)?
    .ok_or_else(missing)?;
    let subject = hex::encode(Sha256::digest(id.as_bytes()));
    charge(pool, format!("trip-alert:subscriber:{subject}"), 30).await?;
    let mut tx = pool.begin().await.map_err(unavailable)?;
    sqlx::query("SELECT id FROM rail_push_subscribers WHERE id=$1 AND token_hash=$2 FOR UPDATE")
        .bind(id)
        .bind(hash)
        .fetch_optional(&mut *tx)
        .await
        .map_err(unavailable)?
        .ok_or_else(missing)?;
    Ok((tx, id))
}
