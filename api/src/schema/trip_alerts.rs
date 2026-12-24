use async_graphql::{Context, Enum, Error, InputObject, Object, Result, SimpleObject};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use chrono::NaiveTime;
use sqlx::FromRow;
use uuid::Uuid;

use super::{bus::validate_identifier, rail_trip::station_codes};
use crate::rate_limit::AlertIp;

pub struct TripAlertMutation;

#[derive(Default)]
pub struct TripAlertQuery;

#[derive(SimpleObject, Clone)]
pub(super) struct TripAlertConfig {
    enabled: bool,
    web_push_public_key: Option<String>,
}

#[derive(Enum, Copy, Clone, Eq, PartialEq)]
enum AlertDeviceKind {
    Expo,
    Web,
}

#[derive(Enum, Copy, Clone, Eq, PartialEq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
enum AlertMode {
    Rail,
    Bus,
}

#[derive(InputObject)]
struct AlertDeviceInput {
    kind: AlertDeviceKind,
    #[graphql(secret)]
    endpoint: String,
    #[graphql(secret)]
    keys: Option<PushKeys>,
}

#[derive(SimpleObject, FromRow)]
struct AlertDevice {
    id: String,
    quiet_starts_at: String,
    quiet_ends_at: String,
    #[sqlx(skip)]
    alerts: Vec<TripAlert>,
}

#[derive(InputObject)]
struct PushKeys {
    #[graphql(secret)]
    p256dh: String,
    #[graphql(secret)]
    auth: String,
}

#[derive(InputObject)]
struct TripAlertInput {
    mode: AlertMode,
    from: String,
    to: String,
    days: Vec<i32>,
    starts_at: String,
    ends_at: String,
    #[graphql(default = 10)]
    min_delay_minutes: i32,
}

#[derive(SimpleObject, FromRow)]
struct TripAlert {
    mode: AlertMode,
    id: String,
    from: String,
    to: String,
    days: Vec<i32>,
    starts_at: String,
    ends_at: String,
    min_delay_minutes: i32,
}

#[derive(SimpleObject)]
struct RegisteredAlertDevice {
    id: String,
    token: String,
}

mod device;
use device::*;

impl Default for TripAlertConfig {
    fn default() -> Self {
        let enabled = matches!(std::env::var("TRIP_ALERTS").as_deref(), Ok("log" | "send"));
        Self {
            enabled,
            web_push_public_key: enabled.then(public_key).flatten(),
        }
    }
}

#[Object]
impl TripAlertQuery {
    async fn trip_alert_config(&self, ctx: &Context<'_>) -> Result<TripAlertConfig> {
        Ok(ctx.data::<TripAlertConfig>()?.clone())
    }
}

fn clock(value: &str) -> Result<NaiveTime> {
    NaiveTime::parse_from_str(value, "%H:%M")
        .ok()
        .filter(|t| t.format("%H:%M").to_string() == value)
        .ok_or_else(|| Error::new("Use HH:MM for Irish times"))
}

#[Object(name = "Mutation")]
impl TripAlertMutation {
    #[graphql(complexity = 150)]
    async fn register_alert_device(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] input: AlertDeviceInput,
    ) -> Result<RegisteredAlertDevice> {
        let pool = metered_pool(ctx, false).await?;
        let invalid = || Error::new("Cannot register device");
        let (kind, key, auth) = match (input.kind, input.keys) {
            (AlertDeviceKind::Expo, None) if expo_address(&input.endpoint) => ("expo", None, None),
            (AlertDeviceKind::Web, Some(keys))
                if allowed_endpoint(&input.endpoint)
                    && ctx.data::<TripAlertConfig>()?.web_push_public_key.is_some() =>
            {
                let key = URL_SAFE_NO_PAD.decode(keys.p256dh).map_err(|_| invalid())?;
                let auth = URL_SAFE_NO_PAD.decode(keys.auth).map_err(|_| invalid())?;
                if key.len() != 65 || key[0] != 4 || auth.len() != 16 {
                    return Err(invalid());
                }
                ("web", Some(key), Some(auth))
            }
            _ => return Err(invalid()),
        };
        let ip = ctx.data::<AlertIp>()?;
        charge(pool, format!("trip-alert:new:{}", ip.0), 20).await?;
        let cap = std::env::var("TRIP_ALERTS_MAX_DEVICES")
            .ok()
            .map_or(5000, |v| v.parse::<i64>().unwrap_or(0));
        let token = Uuid::new_v4().simple().to_string();
        let mut tx = pool.begin().await.map_err(unavailable)?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtext('trip-alert-registration'))")
            .execute(&mut *tx)
            .await
            .map_err(unavailable)?;
        // the address is unguessable and the old token may be lost for good, so a
        // repeat registration starts empty instead of locking the device out
        sqlx::query("DELETE FROM rail_push_subscribers WHERE endpoint=$1")
            .bind(&input.endpoint)
            .execute(&mut *tx)
            .await
            .map_err(unavailable)?;
        let id = sqlx::query_scalar::<_, Uuid>(
            "INSERT INTO rail_push_subscribers
            (token_hash, kind, endpoint, p256dh, auth_secret)
            SELECT $1,$2,$3,$4,$5 WHERE (SELECT count(*) FROM rail_push_subscribers) < $6
            ON CONFLICT DO NOTHING RETURNING id",
        )
        .bind(token_hash(&token))
        .bind(kind)
        .bind(input.endpoint)
        .bind(key)
        .bind(auth)
        .bind(cap)
        .fetch_optional(&mut *tx)
        .await
        .map_err(unavailable)?
        .ok_or_else(invalid)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(RegisteredAlertDevice {
            id: id.to_string(),
            token,
        })
    }

    #[graphql(complexity = 100)]
    async fn alert_device(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
    ) -> Result<AlertDevice> {
        let (mut tx, owner) = owned(ctx, &token, false).await?;
        sqlx::query(
            "UPDATE rail_push_subscribers SET last_used_at=now()
            WHERE id=$1 AND last_used_at <= now() - interval '1 day'",
        )
        .bind(owner)
        .execute(&mut *tx)
        .await
        .map_err(unavailable)?;
        let mut device = sqlx::query_as::<_, AlertDevice>(
            "SELECT id::text,
            to_char(quiet_start,'HH24:MI') AS quiet_starts_at,
            to_char(quiet_end,'HH24:MI') AS quiet_ends_at FROM rail_push_subscribers WHERE id=$1",
        )
        .bind(owner)
        .fetch_one(&mut *tx)
        .await
        .map_err(unavailable)?;
        device.alerts = sqlx::query_as(
            r#"SELECT id::text, mode, from_codes[1] AS "from", to_codes[1] AS "to", days,
            to_char(starts_at, 'HH24:MI') AS starts_at, to_char(ends_at, 'HH24:MI') AS ends_at,
            min_delay_minutes
            FROM rail_trip_alerts WHERE subscriber_id=$1 ORDER BY created_at,id"#,
        )
        .bind(owner)
        .fetch_all(&mut *tx)
        .await
        .map_err(unavailable)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(device)
    }

    #[graphql(complexity = 100)]
    async fn set_alert_quiet_hours(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
        starts_at: String,
        ends_at: String,
    ) -> Result<bool> {
        let (mut tx, owner) = owned(ctx, &token, false).await?;
        let (start, end) = (clock(&starts_at)?, clock(&ends_at)?);
        if start == end {
            return Err(Error::new("Invalid time window"));
        }
        sqlx::query("UPDATE rail_push_subscribers SET quiet_start=$2,quiet_end=$3 WHERE id=$1")
            .bind(owner)
            .bind(start)
            .bind(end)
            .execute(&mut *tx)
            .await
            .map_err(unavailable)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(true)
    }

    #[graphql(complexity = 150)]
    async fn save_trip_alert(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
        mut input: TripAlertInput,
        id: Option<String>,
    ) -> Result<TripAlert> {
        let (mut tx, owner) = owned(ctx, &token, false).await?;
        let id = id
            .map(|v| Uuid::parse_str(&v).map_err(|_| missing()))
            .transpose()?;
        if let Some(id) = id {
            sqlx::query("SELECT 1 FROM rail_trip_alerts WHERE subscriber_id=$1 AND id=$2")
                .bind(owner)
                .bind(id)
                .fetch_optional(&mut *tx)
                .await
                .map_err(unavailable)?
                .ok_or_else(missing)?;
        }
        let start = clock(&input.starts_at)?;
        let end = clock(&input.ends_at)?;
        input.days.sort_unstable();
        input.days.dedup();
        if start == end
            || input.days.is_empty()
            || input.days.iter().any(|d| !(1..=7).contains(d))
            || !matches!(input.min_delay_minutes, 5 | 10 | 15)
        {
            return Err(Error::new("Invalid trip alert"));
        }
        let mut from = validate_identifier(input.from, "from")?;
        let mut to = validate_identifier(input.to, "to")?;
        let rail = input.mode == AlertMode::Rail;
        if rail {
            from.make_ascii_uppercase();
            to.make_ascii_uppercase();
        }
        let codes = |code: &str| {
            let mut list = if rail {
                station_codes(code)
            } else {
                vec![code]
            };
            list.sort_by_key(|s| *s != code);
            list.into_iter().map(str::to_owned).collect::<Vec<_>>()
        };
        let (origins, destinations) = (codes(&from), codes(&to));
        let known = if rail {
            "SELECT count(*)=2 FROM stations WHERE station_code IN ($1,$2)"
        } else {
            "SELECT EXISTS(SELECT 1 FROM transit_feed_versions v
             JOIN bus_stop_times f ON f.feed_version_id=v.id AND f.stop_id=$1
             JOIN bus_stop_times t ON t.feed_version_id=v.id AND t.trip_id=f.trip_id
                 AND t.stop_id=$2 AND t.stop_sequence>f.stop_sequence
             WHERE v.source='nta_gtfs' AND v.is_active)"
        };
        if origins.contains(&to)
            || !sqlx::query_scalar::<_, bool>(known)
                .bind(from)
                .bind(to)
                .fetch_one(&mut *tx)
                .await
                .map_err(unavailable)?
        {
            return Err(Error::new("Invalid trip"));
        }
        let alert = sqlx::query_as::<_, TripAlert>(r#"WITH added AS (
            INSERT INTO rail_trip_alerts (subscriber_id,mode,from_codes,to_codes,days,starts_at,ends_at,min_delay_minutes)
            SELECT $1,$2,$3,$4,$5,$6,$7,$8
            WHERE $9::uuid IS NULL AND (SELECT count(*) FROM rail_trip_alerts WHERE subscriber_id=$1)<10
            ON CONFLICT DO NOTHING RETURNING *
        ), edited AS (
            UPDATE rail_trip_alerts SET mode=$2,from_codes=$3,to_codes=$4,days=$5,
                starts_at=$6,ends_at=$7,min_delay_minutes=$8,updated_at=clock_timestamp()
            WHERE subscriber_id=$1 AND id=$9 RETURNING *
        )
        SELECT id::text, mode, from_codes[1] AS "from", to_codes[1] AS "to", days,
            to_char(starts_at, 'HH24:MI') AS starts_at, to_char(ends_at, 'HH24:MI') AS ends_at,
            min_delay_minutes FROM (SELECT * FROM added UNION ALL SELECT * FROM edited) saved"#)
            .bind(owner)
            .bind(input.mode)
            .bind(origins)
            .bind(destinations)
            .bind(input.days)
            .bind(start)
            .bind(end)
            .bind(input.min_delay_minutes)
            .bind(id)
            .fetch_optional(&mut *tx)
            .await
            .map_err(unavailable)?
            .ok_or_else(|| Error::new("Duplicate trip or ten saved alerts already"))?;
        tx.commit().await.map_err(unavailable)?;
        Ok(alert)
    }

    #[graphql(complexity = 100)]
    async fn delete_trip_alert(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
        id: String,
    ) -> Result<bool> {
        let (mut tx, owner) = owned(ctx, &token, false).await?;
        sqlx::query("DELETE FROM rail_trip_alerts WHERE subscriber_id=$1 AND id=$2 RETURNING id")
            .bind(owner)
            .bind(Uuid::parse_str(&id).map_err(|_| missing())?)
            .fetch_optional(&mut *tx)
            .await
            .map_err(unavailable)?
            .ok_or_else(missing)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(true)
    }

    #[graphql(complexity = 100)]
    async fn delete_alert_device(
        &self,
        ctx: &Context<'_>,
        #[graphql(secret)] token: String,
    ) -> Result<bool> {
        let (mut tx, owner) = owned(ctx, &token, true).await?;
        sqlx::query("DELETE FROM rail_push_subscribers WHERE id=$1")
            .bind(owner)
            .execute(&mut *tx)
            .await
            .map_err(unavailable)?;
        tx.commit().await.map_err(unavailable)?;
        Ok(true)
    }
}

pub(crate) fn redact_alert_error(error: &mut async_graphql::ServerError) {
    let message = match error.message.as_str() {
        "Alert not found"
        | "Trip alerts unavailable"
        | "Cannot register device"
        | "Daily trip alert limit reached"
        | "Use HH:MM for Irish times"
        | "Invalid time window"
        | "Invalid trip alert"
        | "Invalid trip"
        | "Duplicate trip or ten saved alerts already" => &error.message,
        _ => "Invalid trip alert request",
    };
    *error = async_graphql::ServerError::new(message, None);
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

    #[tokio::test]
    #[ignore = "needs disposable PostgreSQL via TEST_DATABASE_URL"]
    async fn alert_ownership_and_device_erasure() {
        use async_graphql::{Request, Variables};
        use serde_json::json;
        use sqlx::postgres::PgPoolOptions;
        let pool = PgPoolOptions::new()
            .max_connections(1)
            .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
            .await
            .unwrap();
        sqlx::raw_sql(
            "SET search_path=pg_temp;
            CREATE TEMP TABLE bus_trip_update_freshness (id int);
            CREATE TEMP TABLE stations(station_code text);
            INSERT INTO stations VALUES ('GALWY'),('HSTON');",
        )
        .execute(&pool)
        .await
        .unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/006_add_api_daily_usage.sql"
        ))
        .execute(&pool)
        .await
        .unwrap();
        sqlx::raw_sql(include_str!("../../../migrations/034_trip_alerts.sql"))
            .execute(&pool)
            .await
            .unwrap();
        let schema = crate::schema::build_schema(pool.clone(), crate::state::QueryCache::new());
        let run = |q: &'static str, vars| {
            schema.execute(
                Request::new(q)
                    .variables(Variables::from_json(vars))
                    .data(TripAlertConfig {
                        enabled: !q.contains("deleteAlertDevice"),
                        web_push_public_key: None,
                    })
                    .data(AlertIp("test-only".into())),
            )
        };
        let register =
            "mutation($input:AlertDeviceInput!){ registerAlertDevice(input:$input){ id token } }";
        let mut tokens = Vec::new();
        for n in 1..=2 {
            let address = format!("ExponentPushToken[private_test_endpoint_{n}]");
            let r = run(
                register,
                json!({"input":{"kind":"EXPO","endpoint":address}}),
            )
            .await;
            assert!(r.errors.is_empty());
            tokens.push(r.data.into_json().unwrap()["registerAlertDevice"]["token"].clone());
        }
        let save = "mutation($token:String!,$id:String){saveTripAlert(token:$token,id:$id,input:{mode:RAIL,from:\"HSTON\",to:\"GALWY\",days:[1],startsAt:\"23:00\",endsAt:\"01:00\"}){id minDelayMinutes}}";
        let r = run(save, json!({"token":tokens[0]})).await;
        assert!(r.errors.is_empty());
        let alert = &r.data.into_json().unwrap()["saveTripAlert"];
        assert_eq!(alert["minDelayMinutes"], 10);
        let delete = "mutation($token:String!,$id:String!){deleteTripAlert(token:$token,id:$id)}";
        for token in [tokens[1].clone(), json!("private_unknown_token")] {
            for q in [delete, save] {
                let r = run(q, json!({"token":token,"id":alert["id"]})).await;
                assert_eq!(r.errors.len(), 1);
                assert!(r.errors[0].message == "Alert not found");
            }
        }
        let read = "mutation($token:String!){alertDevice(token:$token){quietStartsAt quietEndsAt alerts{id mode}}}";
        let r = run(read, json!({"token":tokens[0]})).await;
        assert!(r.errors.is_empty());
        let device = &r.data.into_json().unwrap()["alertDevice"];
        assert_eq!(device["quietStartsAt"], "22:00");
        assert_eq!(device["alerts"][0]["id"], alert["id"]);
        let r = run(read, json!({"token":tokens[1]})).await;
        assert_eq!(
            r.data.into_json().unwrap()["alertDevice"]["alerts"],
            json!([])
        );
        sqlx::query("INSERT INTO rail_trip_alert_log (alert_id,subscriber_id,mode,stage,service_date,train_code,decided_at,
            decision,scheduled_departure,cancelled,evidence) SELECT id,subscriber_id,mode,'log',current_date,'A1',now(),
            'delayed',now(),false,'{}' FROM rail_trip_alerts").execute(&pool).await.unwrap();
        let update = run(save, json!({"token":tokens[0],"id":alert["id"]})).await;
        assert!(update.errors.is_empty());
        for n in 3..=21 {
            let address = format!("ExponentPushToken[private_test_endpoint_{n}]");
            let r = run(
                register,
                json!({"input":{"kind":"EXPO","endpoint":address}}),
            )
            .await;
            assert_eq!(r.errors.is_empty(), n <= 20);
        }
        let again = json!({"input":{"kind":"EXPO","endpoint":"ExponentPushToken[private_test_endpoint_2]"}});
        sqlx::query("DELETE FROM api_daily_usage")
            .execute(&pool)
            .await
            .unwrap();
        assert!(run(register, again).await.errors.is_empty());
        assert!(run(read, json!({"token":tokens[1]})).await.errors[0].message == "Alert not found");
        let r = run(
            "mutation($token:String!){deleteAlertDevice(token:$token)}",
            json!({"token":tokens[0]}),
        )
        .await;
        assert!(r.errors.is_empty());
        assert!(sqlx::query_scalar::<_, bool>(
            "SELECT subscriber_id IS NULL AND alert_id IS NULL
            AND NOT EXISTS(SELECT FROM rail_trip_alerts) FROM rail_trip_alert_log"
        )
        .fetch_one(&pool)
        .await
        .unwrap());
        assert!(run(read, json!({"token":tokens[0]})).await.errors[0].message == "Alert not found");
        let bad = run(
            register,
            json!({"input":{"kind":"EXPO","endpoint":{"invalid":"private_test_endpoint"}}}),
        )
        .await;
        let mut err = bad.errors.into_iter().next().unwrap();
        redact_alert_error(&mut err);
        assert!(!serde_json::to_string(&err)
            .unwrap()
            .contains("private_test_endpoint"));
    }
}
