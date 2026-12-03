use async_graphql::{Context, Object, Result};
use chrono::Duration;
use sqlx::PgPool;

use super::bounds::{clamp_i32, STATION_BOARD_LIMIT};
use super::rail_cutoff;
use super::sql::{
    country_board_delay_outlier, delay_exceeds_twelve_hours, early_delay_threshold,
    irish_coordinates, latest_rows, null_if_midnight, timetable_early_outlier, trim_to_null,
};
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

#[derive(Default)]
pub struct StationQuery;

#[Object]
impl StationQuery {
    // all stations, optionally filtered by type or dart status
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

    // single station by code
    async fn station(&self, ctx: &Context<'_>, station_code: String) -> Result<Option<Station>> {
        let pool = ctx.data::<PgPool>()?;

        let row = sqlx::query_as::<_, StationRow>(stations_sql!(" WHERE station_code = $1"))
            .bind(station_code.trim().to_uppercase())
            .fetch_optional(pool)
            .await?;

        Ok(row.map(Station::from))
    }

    // live station board: latest events for a specific station
    async fn station_board(
        &self,
        ctx: &Context<'_>,
        station_code: String,
        #[graphql(default = 20)] limit: i32,
    ) -> Result<Vec<StationEvent>> {
        let pool = ctx.data::<PgPool>()?;
        let bounded_limit = clamp_i32(limit, STATION_BOARD_LIMIT.0, STATION_BOARD_LIMIT.1);

        // materialising the station's recent rows first keeps the planner on
        // the (station_code, fetched_at) index. without it a bound cutoff can
        // send it to a SkipScan over every train's index entries (266 ms)
        let rows = sqlx::query_as::<_, StationEventRow>(concat!(
            "WITH recent AS MATERIALIZED (
                    SELECT * FROM station_events
                    WHERE station_code = $1 AND fetched_at > $3
                 )
                 ",
            latest_rows!(
                "train_code",
                "fetched_at",
                concat!(
                    "train_code, station_code, train_date, origin, destination, train_type,
                    direction, ",
                    trim_to_null!("status"),
                    " AS status, scheduled_arrival, scheduled_departure,
                    expected_arrival, expected_departure,
                    CASE
                        WHEN ",
                    delay_exceeds_twelve_hours!("late_minutes"),
                    " THEN NULL
                        WHEN ",
                    timetable_early_outlier!(),
                    " THEN NULL
                        ELSE late_minutes
                    END AS late_minutes,
                    ",
                    trim_to_null!("last_location"),
                    " AS last_location,
                    due_in, fetched_at
                 FROM recent"
                )
            ),
            "\nLIMIT $2"
        ))
        .bind(station_code.trim().to_uppercase())
        .bind(bounded_limit as i64)
        .bind(rail_cutoff(Duration::minutes(10)))
        .persistent(false)
        .fetch_all(pool)
        .await?;

        Ok(rows.into_iter().map(StationEvent::from).collect())
    }

    // country-wide arrivals/departures board from the latest station events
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
                ",
            latest_rows!("se.train_code, se.station_code, se.train_date", "se.fetched_at", concat!(
                "se.train_code,
                    se.station_code,
                    s.station_desc,
                    se.train_date,
                    ", trim_to_null!("se.origin"), " AS origin,
                    ", trim_to_null!("se.destination"), " AS destination,
                    ", trim_to_null!("se.train_type"), " AS train_type,
                    ", trim_to_null!("se.direction"), " AS direction,
                    ", trim_to_null!("se.status"), " AS status,
                    ", null_if_midnight!("se.scheduled_arrival"), " AS scheduled_arrival,
                    ", null_if_midnight!("se.scheduled_departure"), " AS scheduled_departure,
                    ", null_if_midnight!("se.expected_arrival"), " AS expected_arrival,
                    ", null_if_midnight!("se.expected_departure"), " AS expected_departure,
                    CASE
                        WHEN ", country_board_delay_outlier!(), " THEN NULL
                        ELSE se.late_minutes
                    END AS late_minutes,
                    ", trim_to_null!("se.last_location"), " AS last_location,
                    se.due_in,
                    se.fetched_at
                FROM station_events se
                JOIN stations s ON s.station_code = se.station_code
                WHERE se.fetched_at > $1
                    AND (se.due_in IS NULL OR se.due_in >= -5)
                    AND (se.late_minutes IS NULL OR se.late_minutes >= ", early_delay_threshold!(), ")
                    AND COALESCE(se.expected_departure, se.expected_arrival, se.scheduled_departure, se.scheduled_arrival) IS NOT NULL"
            )),
            "\n)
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
