use std::sync::Arc;

use async_graphql::{Context, Error, Object, Result};
use chrono::{Duration, NaiveDate};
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
        let pool = ctx.data::<PgPool>()?.clone();
        let cache = ctx.data::<QueryCache>()?;
        let key = train_type.clone();

        let result = cache
            .live_trains
            .try_get_with(key, async move {
                let rows = fetch_live_trains(&pool, train_type.as_deref()).await?;
                Ok::<_, sqlx::Error>(Arc::new(
                    rows.into_iter().map(TrainPosition::from).collect(),
                ))
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;

        Ok((*result).clone())
    }

    async fn train_journey(
        &self,
        ctx: &Context<'_>,
        train_code: String,
        train_date: Option<String>,
    ) -> Result<Vec<TrainMovement>> {
        let pool = ctx.data::<PgPool>()?.clone();
        let cache = ctx.data::<QueryCache>()?;

        let date = train_date
            .map(|value| {
                NaiveDate::parse_from_str(&value, "%Y-%m-%d")
                    .map_err(|_| Error::new("trainDate must use YYYY-MM-DD"))
            })
            .transpose()?;

        let cache_key = format!(
            "{}:{}",
            train_code,
            date.map(|d| d.to_string()).unwrap_or_default()
        );

        let result = cache
            .train_journeys
            .try_get_with(cache_key, async move {
                let rows = sqlx::query_as::<_, TrainMovementRow>(
                    "SELECT DISTINCT ON (location_order)
                        train_code, train_date, location_code, location_full_name,
                        location_order, location_type, train_origin, train_destination,
                        scheduled_arrival, scheduled_departure,
                        expected_arrival, expected_departure,
                        actual_arrival, actual_departure,
                        NULLIF(stop_type, '-') AS stop_type, fetched_at
                     FROM train_movements
                     WHERE train_code = $1
                        AND train_date = COALESCE(
                            $2,
                            (
                                SELECT snapshot.train_date
                                FROM train_snapshots snapshot
                                WHERE snapshot.train_code = $1
                                    AND snapshot.train_date IS NOT NULL
                                    AND snapshot.fetched_at > $3
                                ORDER BY snapshot.fetched_at DESC
                                LIMIT 1
                            ),
                            (NOW() AT TIME ZONE 'Europe/Dublin')::date
                        )
                        AND location_type <> 'T'
                        AND EXISTS (
                            SELECT 1 FROM stations s WHERE s.station_code = location_code
                        )
                     ORDER BY location_order, fetched_at DESC",
                )
                .bind(&train_code)
                .bind(date)
                .bind(rail_cutoff(Duration::minutes(2)))
                .persistent(false)
                .fetch_all(&pool)
                .await?;

                Ok::<_, sqlx::Error>(Arc::new(
                    rows.into_iter().map(TrainMovement::from).collect(),
                ))
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;

        Ok((*result).clone())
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
        let pool = ctx.data::<PgPool>()?.clone();
        let cache = ctx.data::<QueryCache>()?;
        let bounded_hours = hours.clamp(1, 72);
        let bounded_limit = limit.clamp(50, 500);

        let result = cache
            .route_segments
            .try_get_with((bounded_hours, bounded_limit), async move {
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
                .fetch_all(&pool)
                .await?;

                Ok::<_, sqlx::Error>(Arc::new(
                    rows.into_iter().map(RouteSegment::from).collect(),
                ))
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;

        Ok((*result).clone())
    }
}

pub(crate) async fn fetch_live_trains(
    pool: &PgPool,
    train_type: Option<&str>,
) -> sqlx::Result<Vec<TrainPositionRow>> {
    let cutoff = rail_cutoff(Duration::minutes(2));
    let query = match train_type {
        Some(train_type) => sqlx::query_as(live_trains_sql!("fetched_at > $2 AND train_type = $1"))
            .bind(train_type)
            .bind(cutoff),
        None => sqlx::query_as(live_trains_sql!("fetched_at > $1")).bind(cutoff),
    };

    query.persistent(false).fetch_all(pool).await
}
