use std::sync::Arc;

use async_graphql::{Context, Error, Object, Result};
use chrono::Duration;
use sqlx::PgPool;

use super::bounds::{clamp_i32, STATION_BOARD_LIMIT};
use super::rail_cutoff;
use super::sql::{
    country_board_delay_outlier, delay_exceeds_twelve_hours, early_delay_threshold,
    irish_coordinates, null_if_midnight, timetable_early_outlier,
};
use super::types::{CountryBoardEvent, Station, StationEvent};
use crate::models::{CountryBoardEventRow, StationEventRow, StationRow};
use crate::state::QueryCache;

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

async fn cached_stations(pool: &PgPool, cache: &QueryCache) -> Result<Arc<Vec<Station>>> {
    let pool = pool.clone();
    cache
        .stations
        .try_get_with((), async move {
            let rows = sqlx::query_as::<_, StationRow>(stations_sql!(" ORDER BY station_desc"))
                .fetch_all(&pool)
                .await?;
            Ok::<_, sqlx::Error>(Arc::new(rows.into_iter().map(Station::from).collect()))
        })
        .await
        .map_err(|error| Error::new(error.to_string()))
}

#[Object]
impl StationQuery {
    async fn stations(
        &self,
        ctx: &Context<'_>,
        station_type: Option<String>,
        is_dart: Option<bool>,
    ) -> Result<Arc<Vec<Station>>> {
        let pool = ctx.data::<PgPool>()?;
        let cache = ctx.data::<QueryCache>()?;
        let all = cached_stations(pool, cache).await?;

        if station_type.is_none() && is_dart.is_none() {
            return Ok(all);
        }

        Ok(Arc::new(
            all.iter()
                .filter(|station| {
                    station_type
                        .as_deref()
                        .is_none_or(|st| station.station_type.as_deref() == Some(st))
                        && is_dart.is_none_or(|dart| station.is_dart == Some(dart))
                })
                .cloned()
                .collect(),
        ))
    }

    async fn station(&self, ctx: &Context<'_>, station_code: String) -> Result<Option<Station>> {
        let pool = ctx.data::<PgPool>()?;
        let cache = ctx.data::<QueryCache>()?;
        let target = station_code.trim().to_uppercase();
        let all = cached_stations(pool, cache).await?;

        Ok(all
            .iter()
            .find(|station| station.station_code == target)
            .cloned())
    }

    async fn station_board(
        &self,
        ctx: &Context<'_>,
        station_code: String,
        #[graphql(default = 20)] limit: i32,
    ) -> Result<Arc<Vec<StationEvent>>> {
        let pool = ctx.data::<PgPool>()?.clone();
        let cache = ctx.data::<QueryCache>()?;
        let code = station_code.trim().to_uppercase();
        let bounded_limit = clamp_i32(limit, STATION_BOARD_LIMIT.0, STATION_BOARD_LIMIT.1);
        let cache_key = format!("{code}:{bounded_limit}");

        let result = cache
            .station_boards
            .try_get_with(cache_key, async move {
                // ADR-0003
                let rows = sqlx::query_as::<_, StationEventRow>(concat!(
                    "WITH recent AS MATERIALIZED (
                        SELECT * FROM station_events
                        WHERE station_code = $1 AND fetched_at > $3
                     )
                     SELECT DISTINCT ON (train_code)
                        train_code, station_code, train_date, origin, destination, train_type,
                        direction, NULLIF(BTRIM(status), '') AS status, scheduled_arrival, scheduled_departure,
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
                        NULLIF(BTRIM(last_location), '') AS last_location,
                        due_in, fetched_at
                     FROM recent
                     ORDER BY train_code, fetched_at DESC
                     LIMIT $2"
                ))
                .bind(code)
                .bind(bounded_limit as i64)
                .bind(rail_cutoff(Duration::minutes(10)))
                .persistent(false)
                .fetch_all(&pool)
                .await?;

                Ok::<_, sqlx::Error>(Arc::new(
                    rows.into_iter().map(StationEvent::from).collect(),
                ))
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;

        Ok(result)
    }

    async fn country_board(
        &self,
        ctx: &Context<'_>,
        #[graphql(default = 80)] limit: i32,
        #[graphql(default = 45)] minutes: i32,
    ) -> Result<Arc<Vec<CountryBoardEvent>>> {
        let pool = ctx.data::<PgPool>()?.clone();
        let cache = ctx.data::<QueryCache>()?;
        let bounded_limit = limit.clamp(20, 200);
        let bounded_minutes = minutes.clamp(5, 180);

        let result = cache
            .country_boards
            .try_get_with((bounded_limit, bounded_minutes), async move {
                let rows = fetch_country_board(&pool, bounded_limit, bounded_minutes).await?;
                Ok::<_, sqlx::Error>(Arc::new(
                    rows.into_iter().map(CountryBoardEvent::from).collect(),
                ))
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;

        Ok(result)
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

pub(crate) async fn fetch_country_board_late_minutes(
    pool: &PgPool,
    limit: i32,
    minutes: i32,
) -> sqlx::Result<Vec<Option<i32>>> {
    let bounded_limit = limit.clamp(20, 200);
    let bounded_minutes = minutes.clamp(5, 180);

    sqlx::query_scalar::<_, Option<i32>>(concat!(
        "WITH latest AS (
            SELECT DISTINCT ON (se.train_code, se.station_code, se.train_date)
                ", null_if_midnight!("se.scheduled_arrival"), " AS scheduled_arrival,
                ", null_if_midnight!("se.scheduled_departure"), " AS scheduled_departure,
                ", null_if_midnight!("se.expected_arrival"), " AS expected_arrival,
                ", null_if_midnight!("se.expected_departure"), " AS expected_departure,
                CASE
                    WHEN ", country_board_delay_outlier!(), " THEN NULL
                    ELSE se.late_minutes
                END AS late_minutes,
                se.due_in,
                se.fetched_at
            FROM station_events se
            WHERE se.fetched_at > $1
                AND EXISTS (
                    SELECT 1 FROM stations s WHERE s.station_code = se.station_code
                )
                AND (se.due_in IS NULL OR se.due_in >= -5)
                AND (se.late_minutes IS NULL OR se.late_minutes >= ", early_delay_threshold!(), ")
                AND COALESCE(se.expected_departure, se.expected_arrival, se.scheduled_departure, se.scheduled_arrival) IS NOT NULL
            ORDER BY se.train_code, se.station_code, se.train_date, se.fetched_at DESC
        )
        SELECT late_minutes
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
    ))
    .bind(rail_cutoff(Duration::minutes(i64::from(bounded_minutes))))
    .bind(bounded_limit as i64)
    .persistent(false)
    .fetch_all(pool)
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn stations_and_station_serve_from_cache_without_database_hits() {
        let pool = sqlx::postgres::PgPoolOptions::new()
            .connect_lazy("postgresql://postgres:postgres@127.0.0.1:1/unreachable")
            .unwrap();
        let cache = QueryCache::new();
        cache
            .stations
            .insert(
                (),
                Arc::new(vec![
                    Station {
                        station_code: "CNLLY".into(),
                        station_desc: "Dublin Connolly".into(),
                        station_type: Some("D".into()),
                        is_dart: Some(true),
                        latitude: Some(53.3531),
                        longitude: Some(-6.2459),
                    },
                    Station {
                        station_code: "GLWY".into(),
                        station_desc: "Galway".into(),
                        station_type: Some("M".into()),
                        is_dart: Some(false),
                        latitude: Some(53.2736),
                        longitude: Some(-9.0470),
                    },
                ]),
            )
            .await;

        let schema = crate::schema::build_schema(pool, cache);
        let response = schema
            .execute(
                r#"query {
                    all: stations { stationCode }
                    dart: stations(isDart: true) { stationCode }
                    mainline: stations(stationType: "M") { stationCode }
                    single: station(stationCode: " cnlly ") { stationCode stationDesc }
                }"#,
            )
            .await;

        assert!(response.errors.is_empty(), "{:?}", response.errors);
        let json = serde_json::to_value(response.data).unwrap();
        assert_eq!(json["all"].as_array().unwrap().len(), 2);
        assert_eq!(json["dart"][0]["stationCode"], "CNLLY");
        assert_eq!(json["mainline"][0]["stationCode"], "GLWY");
        assert_eq!(json["single"]["stationDesc"], "Dublin Connolly");
    }
}
