use async_graphql::{Context, Object, Result};
use chrono::Duration;
use sqlx::PgPool;

use super::bounds::{clamp_i32, STATION_BOARD_LIMIT};
use super::rail_cutoff;
use super::sql::{
    country_board_delay_outlier, delay_exceeds_twelve_hours, early_delay_threshold,
    irish_coordinates, null_if_midnight, timetable_early_outlier,
};
use super::train::latest_trains_at;
use super::types::{CountryBoardEvent, Station, StationEvent};
use crate::models::CountryBoardEventRow;
use crate::models::StationEventRow;
use crate::models::StationRow;

macro_rules! stations_sql {
    ($tail:literal) => {
        concat!(
            "SELECT station_code, station_id, station_desc, station_alias, station_type, is_dart,
                CASE WHEN ",
            irish_coordinates!("latitude", "longitude"),
            " THEN latitude ELSE NULL END AS latitude,
                CASE WHEN ",
            irish_coordinates!("latitude", "longitude"),
            " THEN longitude ELSE NULL END AS longitude
             FROM stations",
            $tail
        )
    };
}

// boards list trains up to 90 minutes ahead and an unchanged entry is stored
// once, so this leaves 90 more for a train held up without any update
const BOARD_LOOKBACK: Duration = Duration::hours(3);
// upstream refreshes its boards up to a minute apart
const BOARD_SETTLE: Duration = Duration::minutes(2);

// minutes from now to a time of day, within 12 hours either way (ADR-0005)
macro_rules! minutes_until {
    ($time:literal) => {
        concat!(
            "((EXTRACT(HOUR FROM ",
            $time,
            ")::int * 60 + EXTRACT(MINUTE FROM ",
            $time,
            ")::int - clock.minute + 2160) % 1440 - 720)"
        )
    };
}

// The calls still on the boards, read from rows that are only stored on change.
// The feed never says a train has left a board. It has once it terminates, once
// another board reports it further on, or 5 minutes past its expected time if it
// is no longer in the list of current trains.
// Binds: $1 look-back, $2 settle cutoff, $3 when the current trains were stored.
macro_rules! board_calls_sql {
    ($filter:literal) => {
        concat!(
            // ADR-0003
            "WITH recent AS MATERIALIZED (
                SELECT * FROM station_events WHERE ",
            $filter,
            " fetched_at > $1
             ),
             latest AS MATERIALIZED (
                SELECT DISTINCT ON (train_code, station_code, train_date) *
                FROM recent
                ORDER BY train_code, station_code, train_date, fetched_at DESC
             ),
             trains AS MATERIALIZED (
                SELECT train.*, seen.last_location, seen.fetched_at AS seen_at,
                    position.train_status, position.fetched_at AS position_at
                FROM (SELECT DISTINCT train_code, train_date FROM latest) train
                LEFT JOIN LATERAL (
                    SELECT last_location, fetched_at FROM station_events
                    WHERE train_code = train.train_code AND train_date = train.train_date
                        AND fetched_at > $1 AND fetched_at <= $2
                    ORDER BY fetched_at DESC LIMIT 1
                ) seen ON TRUE
                LEFT JOIN LATERAL (
                    SELECT train_status, fetched_at FROM train_snapshots
                    WHERE train_code = train.train_code AND train_date = train.train_date
                        AND fetched_at > $1
                    ORDER BY fetched_at DESC LIMIT 1
                ) position ON TRUE
             ),
             timed AS (
                SELECT train_code, station_code, train_date,
                    origin, destination, train_type, direction, status,
                    -- 00:00 stands in for an origin's arrival and a destination's departure
                    CASE WHEN location_type IS DISTINCT FROM 'O' THEN scheduled_arrival END AS scheduled_arrival,
                    CASE WHEN location_type IS DISTINCT FROM 'D' THEN scheduled_departure END AS scheduled_departure,
                    CASE WHEN location_type IS DISTINCT FROM 'O' THEN expected_arrival END AS expected_arrival,
                    CASE WHEN location_type IS DISTINCT FROM 'D' THEN expected_departure END AS expected_departure,
                    late_minutes, latest.last_location, latest.fetched_at,
                    trains.last_location AS train_location, seen_at, train_status, position_at
                FROM latest JOIN trains USING (train_code, train_date)
             ),
             calls AS (
                SELECT timed.*, leaves_in, GREATEST(arrives_in, 0) AS due_in
                FROM timed,
                    (SELECT NOW() AT TIME ZONE 'Europe/Dublin' AS now) dublin,
                    LATERAL (SELECT ",
            "EXTRACT(HOUR FROM now)::int * 60 + EXTRACT(MINUTE FROM now)::int AS minute) clock,
                    LATERAL (SELECT ",
            minutes_until!("COALESCE(expected_departure, expected_arrival, scheduled_departure, scheduled_arrival)"),
            " AS leaves_in, ",
            minutes_until!("COALESCE(expected_arrival, expected_departure, scheduled_arrival, scheduled_departure)"),
            " AS arrives_in) due
                WHERE train_status IS DISTINCT FROM 'T'
                    AND (seen_at > timed.fetched_at
                        AND train_location IS DISTINCT FROM timed.last_location) IS NOT TRUE
                    AND (leaves_in >= -5 OR position_at = $3)
             )
             "
        )
    };
}

#[derive(Default)]
pub struct StationQuery;

#[Object]
impl StationQuery {
    async fn stations(
        &self,
        ctx: &Context<'_>,
        station_type: Option<String>,
        is_dart: Option<bool>,
    ) -> Result<Vec<Station>> {
        let pool = ctx.data::<PgPool>()?;

        let query = match (&station_type, is_dart) {
            (Some(st), Some(dart)) => sqlx::query_as::<_, StationRow>(stations_sql!(
                " WHERE station_type = $1 AND is_dart = $2 ORDER BY station_desc"
            ))
            .bind(st)
            .bind(dart),
            (Some(st), None) => sqlx::query_as::<_, StationRow>(stations_sql!(
                " WHERE station_type = $1 ORDER BY station_desc"
            ))
            .bind(st),
            (None, Some(dart)) => sqlx::query_as::<_, StationRow>(stations_sql!(
                " WHERE is_dart = $1 ORDER BY station_desc"
            ))
            .bind(dart),
            (None, None) => {
                sqlx::query_as::<_, StationRow>(stations_sql!(" ORDER BY station_desc"))
            }
        };
        let rows = query.fetch_all(pool).await?;

        Ok(rows.into_iter().map(Station::from).collect())
    }

    async fn station(&self, ctx: &Context<'_>, station_code: String) -> Result<Option<Station>> {
        let pool = ctx.data::<PgPool>()?;

        let row = sqlx::query_as::<_, StationRow>(stations_sql!(" WHERE station_code = $1"))
            .bind(station_code.trim().to_uppercase())
            .fetch_optional(pool)
            .await?;

        Ok(row.map(Station::from))
    }

    async fn station_board(
        &self,
        ctx: &Context<'_>,
        station_code: String,
        #[graphql(default = 20)] limit: i32,
    ) -> Result<Vec<StationEvent>> {
        let pool = ctx.data::<PgPool>()?;
        let bounded_limit = clamp_i32(limit, STATION_BOARD_LIMIT.0, STATION_BOARD_LIMIT.1);

        let trains_at = latest_trains_at(pool, BOARD_LOOKBACK).await?;

        let rows = sqlx::query_as::<_, StationEventRow>(concat!(
            board_calls_sql!("station_code = $4 AND"),
            "SELECT
                train_code, station_code, train_date, origin, destination, train_type,
                direction, NULLIF(BTRIM(status), '') AS status,
                scheduled_arrival, scheduled_departure, expected_arrival, expected_departure,
                CASE
                    WHEN ",
            delay_exceeds_twelve_hours!("late_minutes"),
            " THEN NULL
                    WHEN ",
            timetable_early_outlier!(),
            " THEN NULL
                    ELSE late_minutes
                END AS late_minutes,
                NULLIF(BTRIM(last_location), '') AS last_location,
                due_in, fetched_at
             FROM calls
             ORDER BY leaves_in, train_code
             LIMIT $5"
        ))
        .bind(rail_cutoff(BOARD_LOOKBACK))
        .bind(rail_cutoff(BOARD_SETTLE))
        .bind(trains_at)
        .bind(station_code.trim().to_uppercase())
        .bind(bounded_limit as i64)
        .persistent(false)
        .fetch_all(pool)
        .await?;

        Ok(rows.into_iter().map(StationEvent::from).collect())
    }

    async fn country_board(
        &self,
        ctx: &Context<'_>,
        #[graphql(default = 80)] limit: i32,
        #[graphql(default = 45)] minutes: i32,
    ) -> Result<Vec<CountryBoardEvent>> {
        let pool = ctx.data::<PgPool>()?;
        let rows = fetch_country_board(pool, limit, minutes).await?;

        Ok(rows.into_iter().map(CountryBoardEvent::from).collect())
    }
}

pub(crate) async fn fetch_country_board(
    pool: &PgPool,
    limit: i32,
    minutes: i32,
) -> sqlx::Result<Vec<CountryBoardEventRow>> {
    let bounded_limit = limit.clamp(20, 200);
    let bounded_minutes = minutes.clamp(5, 180);

    sqlx::query_as::<_, CountryBoardEventRow>(
        concat!(
            "WITH latest AS (
                SELECT DISTINCT ON (se.train_code, se.station_code, se.train_date)
                    se.train_code,
                    se.station_code,
                    s.station_desc,
                    se.train_date,
                    NULLIF(BTRIM(se.origin), '') AS origin,
                    NULLIF(BTRIM(se.destination), '') AS destination,
                    NULLIF(BTRIM(se.train_type), '') AS train_type,
                    NULLIF(BTRIM(se.direction), '') AS direction,
                    NULLIF(BTRIM(se.status), '') AS status,
                    ", null_if_midnight!("se.scheduled_arrival"), " AS scheduled_arrival,
                    ", null_if_midnight!("se.scheduled_departure"), " AS scheduled_departure,
                    ", null_if_midnight!("se.expected_arrival"), " AS expected_arrival,
                    ", null_if_midnight!("se.expected_departure"), " AS expected_departure,
                    CASE
                        WHEN ", country_board_delay_outlier!(), " THEN NULL
                        ELSE se.late_minutes
                    END AS late_minutes,
                    NULLIF(BTRIM(se.last_location), '') AS last_location,
                    se.due_in,
                    se.fetched_at
                FROM station_events se
                JOIN stations s ON s.station_code = se.station_code
                WHERE se.fetched_at > $1
                    AND (se.due_in IS NULL OR se.due_in >= -5)
                    AND (se.late_minutes IS NULL OR se.late_minutes >= ", early_delay_threshold!(), ")
                    AND COALESCE(se.expected_departure, se.expected_arrival, se.scheduled_departure, se.scheduled_arrival) IS NOT NULL
                ORDER BY se.train_code, se.station_code, se.train_date, se.fetched_at DESC
            )
            SELECT
                train_code,
                station_code,
                station_desc,
                train_date,
                origin,
                destination,
                train_type,
                direction,
                status,
                scheduled_arrival,
                scheduled_departure,
                expected_arrival,
                expected_departure,
                late_minutes,
                last_location,
                due_in,
                fetched_at
            FROM latest
            ORDER BY
                CASE
                    WHEN late_minutes >= 15 THEN 0
                    WHEN late_minutes >= 5 THEN 1
                    WHEN COALESCE(due_in, 9999) <= 10 THEN 2
                    ELSE 3
                END,
                COALESCE(due_in, 9999),
                COALESCE(expected_departure, expected_arrival, scheduled_departure, scheduled_arrival),
                fetched_at DESC
            LIMIT $2"
        ),
    )
    .bind(rail_cutoff(Duration::minutes(i64::from(bounded_minutes))))
    .bind(bounded_limit as i64)
    .persistent(false)
    .fetch_all(pool)
    .await
}
