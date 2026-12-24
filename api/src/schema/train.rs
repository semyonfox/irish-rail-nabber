use async_graphql::{Context, Error, Object, Result};
use chrono::{Duration, NaiveDate, NaiveDateTime};
use sqlx::PgPool;

use super::bounds::{clamp_i32, TRAIN_HISTORY_HOURS};
use super::rail_cutoff;
use super::rail_freshness::{self, RailFeedStatus};
use super::sql::{irish_coordinates, zero_coordinates};
use super::types::{RouteSegment, TrainMovement, TrainPosition};
use crate::models::{RouteSegmentRow, TrainMovementRow, TrainPositionRow};
use crate::state::QueryCache;

macro_rules! live_trains_sql {
    ($filter:literal) => {
        concat!(
            "SELECT DISTINCT ON (train_code)
                train_code, train_date,
                CASE WHEN ",
            zero_coordinates!(),
            " THEN NULL ELSE latitude END AS latitude,
                CASE WHEN ",
            zero_coordinates!(),
            " THEN NULL ELSE longitude END AS longitude,
                train_status, direction, train_type, fetched_at
             FROM train_snapshots
             WHERE ",
            $filter,
            "
             ORDER BY train_code, fetched_at DESC"
        )
    };
}

#[derive(Default)]
pub struct TrainQuery;

#[Object]
impl TrainQuery {
    async fn rail_feed_status(&self, ctx: &Context<'_>) -> Result<Option<Vec<RailFeedStatus>>> {
        let pool = ctx.data::<PgPool>()?;
        let cache = ctx.data::<QueryCache>()?;
        Ok(rail_freshness::rail_feed_status(pool, cache).await)
    }

    async fn live_trains(
        &self,
        ctx: &Context<'_>,
        train_type: Option<String>,
    ) -> Result<Vec<TrainPosition>> {
        let pool = ctx.data::<PgPool>()?;
        let rows = fetch_live_trains(pool, train_type.as_deref()).await?;

        Ok(rows.into_iter().map(TrainPosition::from).collect())
    }

    async fn train_journey(
        &self,
        ctx: &Context<'_>,
        train_code: String,
        train_date: Option<String>,
    ) -> Result<Vec<TrainMovement>> {
        let pool = ctx.data::<PgPool>()?;

        let date = train_date
            .map(|value| {
                NaiveDate::parse_from_str(&value, "%Y-%m-%d")
                    .map_err(|_| Error::new("trainDate must use YYYY-MM-DD"))
            })
            .transpose()?;

        let batch = latest_trains_at(pool, Duration::minutes(2)).await?;
        let rows = sqlx::query_as::<_, TrainMovementRow>(
            "WITH service AS MATERIALIZED (
                SELECT COALESCE(
                    $2,
                    (
                        SELECT snapshot.train_date
                        FROM train_snapshots snapshot
                        WHERE snapshot.train_code = $1
                            AND snapshot.train_date IS NOT NULL
                            AND snapshot.fetched_at = $3
                        LIMIT 1
                    ),
                    (NOW() AT TIME ZONE 'Europe/Dublin')::date
                ) AS day
             )
             SELECT DISTINCT ON (location_order)
                train_code, train_date, location_code, location_full_name,
                location_order, location_type, train_origin, train_destination,
                scheduled_arrival, scheduled_departure,
                expected_arrival, expected_departure,
                actual_arrival, actual_departure,
                NULLIF(stop_type, '-') AS stop_type, fetched_at
             FROM train_movements
             WHERE train_code = $1
                AND train_date = (SELECT day FROM service)
                AND fetched_at >= (SELECT day - 1 FROM service)
                AND fetched_at < (SELECT day + 3 FROM service)
                AND location_type <> 'T'
                AND EXISTS (
                    SELECT 1 FROM stations s WHERE s.station_code = location_code
                )
             ORDER BY location_order, fetched_at DESC",
        )
        .bind(&train_code)
        .bind(date)
        .bind(batch)
        .persistent(false)
        .fetch_all(pool)
        .await?;

        Ok(rows.into_iter().map(TrainMovement::from).collect())
    }

    async fn train_history(
        &self,
        ctx: &Context<'_>,
        train_code: String,
        #[graphql(default = 24)] hours: i32,
    ) -> Result<Vec<TrainPosition>> {
        let pool = ctx.data::<PgPool>()?;
        let bounded_hours = clamp_i32(hours, TRAIN_HISTORY_HOURS.0, TRAIN_HISTORY_HOURS.1);

        let rows = sqlx::query_as::<_, TrainPositionRow>(
            concat!(
                "SELECT train_code, train_date, latitude, longitude, train_status, direction, train_type, fetched_at
                 FROM train_snapshots
                 WHERE train_code = $1 AND fetched_at > $2
                    AND NOT (", zero_coordinates!(), ")
                 ORDER BY fetched_at DESC
                 LIMIT 500"
            ),
        )
        .bind(&train_code)
        .bind(rail_cutoff(Duration::hours(i64::from(bounded_hours))))
        .persistent(false)
        .fetch_all(pool)
        .await?;

        Ok(rows.into_iter().map(TrainPosition::from).collect())
    }

    async fn route_segments(
        &self,
        ctx: &Context<'_>,
        #[graphql(default = 12)] hours: i32,
        #[graphql(default = 300)] limit: i32,
    ) -> Result<Vec<RouteSegment>> {
        let pool = ctx.data::<PgPool>()?;
        let bounded_hours = hours.clamp(1, 72);
        let bounded_limit = limit.clamp(50, 500);

        let rows = sqlx::query_as::<_, RouteSegmentRow>(concat!(
            "WITH latest_stops AS (
                SELECT DISTINCT ON (train_code, train_date, location_order)
                    train_code, train_date, location_order, location_code, fetched_at
                FROM train_movements
                WHERE fetched_at > $1
                    AND location_type <> 'T'
                    AND location_code IS NOT NULL
                ORDER BY train_code, train_date, location_order, fetched_at DESC
             ),
             transitions AS (
                SELECT
                    train_code,
                    train_date,
                    location_code AS from_code,
                    LEAD(location_code) OVER journey AS to_code,
                    GREATEST(
                        fetched_at,
                        LEAD(fetched_at) OVER journey
                    ) AS seen_at
                FROM latest_stops
                WINDOW journey AS (
                    PARTITION BY train_code, train_date
                    ORDER BY location_order
                )
             )
             SELECT
                t.from_code AS from_station_code,
                sf.station_desc AS from_station_name,
                CASE
                    WHEN ",
            irish_coordinates!("sf.latitude", "sf.longitude"),
            "
                    THEN sf.latitude ELSE NULL
                END AS from_latitude,
                CASE
                    WHEN ",
            irish_coordinates!("sf.latitude", "sf.longitude"),
            "
                    THEN sf.longitude ELSE NULL
                END AS from_longitude,
                t.to_code AS to_station_code,
                st.station_desc AS to_station_name,
                CASE
                    WHEN ",
            irish_coordinates!("st.latitude", "st.longitude"),
            "
                    THEN st.latitude ELSE NULL
                END AS to_latitude,
                CASE
                    WHEN ",
            irish_coordinates!("st.latitude", "st.longitude"),
            "
                    THEN st.longitude ELSE NULL
                END AS to_longitude,
                COUNT(DISTINCT t.train_code || ':' || t.train_date::text) AS train_count,
                MAX(t.seen_at) AS last_seen
             FROM transitions t
             JOIN stations sf ON sf.station_code = t.from_code
             JOIN stations st ON st.station_code = t.to_code
             WHERE t.to_code IS NOT NULL
                AND t.from_code <> t.to_code
                AND ",
            irish_coordinates!("sf.latitude", "sf.longitude"),
            "
                AND ",
            irish_coordinates!("st.latitude", "st.longitude"),
            "
             GROUP BY
                t.from_code, sf.station_desc, sf.latitude, sf.longitude,
                t.to_code, st.station_desc, st.latitude, st.longitude
             ORDER BY train_count DESC, last_seen DESC
             LIMIT $2"
        ))
        .bind(rail_cutoff(Duration::hours(i64::from(bounded_hours))))
        .bind(bounded_limit as i64)
        .persistent(false)
        .fetch_all(pool)
        .await?;

        Ok(rows.into_iter().map(RouteSegment::from).collect())
    }
}

pub(crate) async fn fetch_live_trains(
    pool: &PgPool,
    train_type: Option<&str>,
) -> sqlx::Result<Vec<TrainPositionRow>> {
    let Some(batch) = latest_trains_at(pool, Duration::minutes(2)).await? else {
        return Ok(Vec::new());
    };
    let query = match train_type {
        Some(train_type) => sqlx::query_as(live_trains_sql!("fetched_at = $2 AND train_type = $1"))
            .bind(train_type)
            .bind(batch),
        None => sqlx::query_as(live_trains_sql!("fetched_at = $1")).bind(batch),
    };

    query.persistent(false).fetch_all(pool).await
}

/// When the current list of trains was stored. The collector stores the whole
/// list when any train moves and nothing while they all stand still, so a list
/// of any age is current as long as a poll within `max_poll_age` still saw trains.
pub(crate) async fn latest_trains_at(
    pool: &PgPool,
    max_poll_age: Duration,
) -> sqlx::Result<Option<NaiveDateTime>> {
    sqlx::query_scalar(
        "SELECT batch.fetched_at
         FROM (
            SELECT fetched_at FROM train_snapshots
            WHERE fetched_at > $1
            ORDER BY fetched_at DESC LIMIT 1
         ) batch
         LEFT JOIN LATERAL (
            SELECT record_count, fetched_at FROM fetch_history
            WHERE endpoint = 'getCurrentTrainsXML' AND status = 'success'
            ORDER BY fetched_at DESC LIMIT 1
         ) poll ON TRUE
         WHERE batch.fetched_at > $2
            OR (poll.record_count > 0 AND poll.fetched_at > $3)",
    )
    .bind(rail_cutoff(Duration::days(1)))
    .bind(rail_cutoff(Duration::minutes(2)))
    .bind(rail_cutoff(max_poll_age))
    .persistent(false)
    .fetch_optional(pool)
    .await
}
