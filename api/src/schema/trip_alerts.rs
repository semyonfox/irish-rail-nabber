use async_graphql::{Context, Error, InputObject, Object, Result, SimpleObject};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use chrono::NaiveTime;
use reqwest::Url;
use sha2::{Digest, Sha256};
use sqlx::{FromRow, PgPool};
use uuid::Uuid;

use super::{bus::validate_identifier, rail_trip::station_codes};
use crate::{db::usage::record_daily_request, rate_limit::AlertIp};

pub struct TripAlertMutation;

#[derive(InputObject)]
struct PushKeys {
    #[graphql(secret)]
    p256dh: String,
    #[graphql(secret)]
    auth: String,
}

#[derive(InputObject)]
struct WebPushSubscription {
    #[graphql(secret)]
    endpoint: String,
    keys: PushKeys,
}

#[derive(InputObject)]
struct TripAlertInput {
    from: String,
    to: String,
    days: Vec<i32>,
    starts_at: String,
    ends_at: String,
    min_delay_minutes: i32,
}

#[derive(SimpleObject, FromRow)]
struct TripAlert {
    id: String,
    from: String,
    to: String,
    days: Vec<i32>,
    starts_at: String,
    ends_at: String,
    min_delay_minutes: i32,
}

#[derive(SimpleObject)]
struct CreatedTripAlert {
    id: String,
    token: String,
}

fn allowed_endpoint(endpoint: &str) -> bool {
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

fn unavailable(_: sqlx::Error) -> Error {
    Error::new("Trip alerts unavailable")
}

fn token_hash(token: &str) -> Vec<u8> {
    Sha256::digest(token.as_bytes()).to_vec()
}

async fn charge(pool: &PgPool, bucket: String, limit: i64) -> Result<()> {
    let count = record_daily_request(pool, &bucket, "free")
        .await
        .map_err(unavailable)?;
    if count > limit {
        return Err(Error::new("Daily trip alert limit reached"));
    }
    Ok(())
}

async fn metered_pool<'a>(ctx: &'a Context<'_>) -> Result<&'a PgPool> {
    let pool = ctx.data::<PgPool>()?;
    let ip = ctx.data::<AlertIp>()?;
    charge(pool, format!("trip-alert:ip:{}", ip.0), 100).await?;
    Ok(pool)
}

async fn subscriber(pool: &PgPool, token: &str) -> Result<Uuid> {
    let id =
        sqlx::query_scalar::<_, Uuid>("SELECT id FROM rail_push_subscribers WHERE token_hash = $1")
            .bind(token_hash(token))
            .fetch_optional(pool)
            .await
            .map_err(unavailable)?
            .ok_or_else(|| Error::new("Unknown alert token"))?;
    charge(pool, format!("trip-alert:subscriber:{id}"), 30).await?;
    Ok(id)
}

async fn touch(conn: &mut sqlx::PgConnection, id: Uuid) -> Result<()> {
    sqlx::query("UPDATE rail_push_subscribers SET last_used_at = now() WHERE id = $1 RETURNING id")
        .bind(id)
        .fetch_one(conn)
        .await
        .map_err(unavailable)?;
    Ok(())
}

fn clock(value: &str) -> Result<NaiveTime> {
    NaiveTime::parse_from_str(value, "%H:%M")
        .map_err(|_| Error::new("Use HH:MM for Irish departure times"))
}

#[Object]
impl TripAlertMutation {
    #[graphql(complexity = 150)]
    async fn create_trip_alert(
        &self,
        ctx: &Context<'_>,
        mut input: TripAlertInput,
        #[graphql(secret)] subscription: Option<WebPushSubscription>,
        #[graphql(secret)] token: Option<String>,
    ) -> Result<CreatedTripAlert> {
        let pool = metered_pool(ctx).await?;
        let from = validate_identifier(input.from, "from")?.to_ascii_uppercase();
        let to = validate_identifier(input.to, "to")?.to_ascii_uppercase();
        let mut origins = station_codes(&from);
        let mut destinations = station_codes(&to);
        if origins == destinations {
            return Err(Error::new("Choose two different stations"));
        }
        origins.sort_by_key(|code| *code != from);
        destinations.sort_by_key(|code| *code != to);
        let start = clock(&input.starts_at)?;
        let end = clock(&input.ends_at)?;
        input.days.sort_unstable();
        input.days.dedup();
        if start == end
            || input.days.is_empty()
            || input.days.iter().any(|d| !(1..=7).contains(d))
            || !(1..=180).contains(&input.min_delay_minutes)
        {
            return Err(Error::new(
                "Invalid days, departure window or minimum delay",
            ));
        }
        let existing = match (&token, &subscription) {
            (Some(value), None) => Some(subscriber(pool, value).await?),
            (None, Some(_)) => None,
            _ => {
                return Err(Error::new(
                    "Supply either a push subscription or an alert token",
                ))
            }
        };
        let mut tx = pool.begin().await.map_err(unavailable)?;
        let known = sqlx::query_scalar::<_, i64>(
            "SELECT count(*) FROM stations WHERE station_code IN ($1, $2)",
        )
        .bind(&from)
        .bind(&to)
        .fetch_one(&mut *tx)
        .await
        .map_err(unavailable)?;
        if known != 2 {
            return Err(Error::new("Unknown station code"));
        }
        let token = token.unwrap_or_else(|| Uuid::new_v4().simple().to_string());
        let owner = if let Some(id) = existing {
            touch(&mut tx, id).await?;
            id
        } else {
            let push = subscription.ok_or_else(|| Error::new("Missing subscription"))?;
            let invalid = || Error::new("Invalid push subscription");
            let key = URL_SAFE_NO_PAD
                .decode(push.keys.p256dh)
                .map_err(|_| invalid())?;
            let auth = URL_SAFE_NO_PAD
                .decode(push.keys.auth)
                .map_err(|_| invalid())?;
            if !allowed_endpoint(&push.endpoint)
                || key.len() != 65
                || key[0] != 4
                || auth.len() != 16
            {
                return Err(invalid());
            }
            sqlx::query_scalar::<_, Uuid>(
                "INSERT INTO rail_push_subscribers (token_hash, endpoint, p256dh, auth_secret)
                 VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING RETURNING id",
            )
            .bind(token_hash(&token))
            .bind(push.endpoint)
            .bind(key)
            .bind(auth)
            .fetch_optional(&mut *tx)
            .await
            .map_err(unavailable)?
            .ok_or_else(invalid)?
        };
        let id = sqlx::query_scalar::<_, Uuid>(
            "INSERT INTO rail_trip_alerts
                (subscriber_id, from_codes, to_codes, days, starts_at, ends_at, min_delay_minutes)
             SELECT $1, $2, $3, $4, $5, $6, $7
             WHERE (SELECT count(*) FROM rail_trip_alerts WHERE subscriber_id = $1) < 10
             ON CONFLICT DO NOTHING RETURNING id",
        )
        .bind(owner)
        .bind(origins)
        .bind(destinations)
        .bind(input.days)
        .bind(start)
        .bind(end)
        .bind(input.min_delay_minutes)
        .fetch_optional(&mut *tx)
        .await
        .map_err(unavailable)?
        .ok_or_else(|| Error::new("Duplicate trip or ten saved alerts already"))?;
        tx.commit().await.map_err(unavailable)?;
        Ok(CreatedTripAlert {
            id: id.to_string(),
            token,
        })
    }

    #[graphql(complexity = 100)]
    async fn list_trip_alerts(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
    ) -> Result<Vec<TripAlert>> {
        let pool = metered_pool(ctx).await?;
        let owner = subscriber(pool, &token).await?;
        let mut tx = pool.begin().await.map_err(unavailable)?;
        touch(&mut tx, owner).await?;
        let rows = sqlx::query_as::<_, TripAlert>(
            r#"SELECT id::text, from_codes[1] AS "from", to_codes[1] AS "to", days,
                      to_char(starts_at, 'HH24:MI') AS starts_at, to_char(ends_at, 'HH24:MI') AS ends_at,
                      min_delay_minutes
               FROM rail_trip_alerts WHERE subscriber_id = $1 ORDER BY created_at, id"#
        ).bind(owner).fetch_all(&mut *tx).await.map_err(unavailable)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(rows)
    }

    #[graphql(complexity = 100)]
    async fn delete_trip_alert(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
        id: String,
    ) -> Result<bool> {
        let pool = metered_pool(ctx).await?;
        let owner = subscriber(pool, &token).await?;
        let id = Uuid::parse_str(&id).map_err(|_| Error::new("Invalid alert ID"))?;
        let mut tx = pool.begin().await.map_err(unavailable)?;
        touch(&mut tx, owner).await?;
        let deleted =
            sqlx::query("DELETE FROM rail_trip_alerts WHERE subscriber_id = $1 AND id = $2")
                .bind(owner)
                .bind(id)
                .execute(&mut *tx)
                .await
                .map_err(unavailable)?;
        sqlx::query(
            "DELETE FROM rail_push_subscribers WHERE id = $1
             AND NOT EXISTS (SELECT 1 FROM rail_trip_alerts WHERE subscriber_id = $1)",
        )
        .bind(owner)
        .execute(&mut *tx)
        .await
        .map_err(unavailable)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(deleted.rows_affected() == 1)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_accepts_canonical_https_push_endpoints() {
        for endpoint in [
            "https://fcm.googleapis.com/fcm/send/example",
            "https://updates.push.services.mozilla.com/wpush/v2/example",
            "https://web.push.apple.com/example",
            "https://wns2-db5p.notify.windows.com/w/?token=example",
        ] {
            assert!(allowed_endpoint(endpoint));
        }
        for endpoint in [
            "http://web.push.apple.com/example",
            "https://fcm.googleapis.com.other.example/x",
            "https://fcm.googleapis.com@other.example/x",
            "https://user@web.push.apple.com/x",
            "https://web.push.apple.com:8080/x",
            "https://othernotify.windows.com/x",
            "https://unrelated.example.notify.windows.com/x",
            "https://127.0.0.1/x",
            "https://updates.push.services.mozilla.com/x#fragment",
            "https://web.push.apple.com/",
        ] {
            assert!(!allowed_endpoint(endpoint));
        }
    }
}
