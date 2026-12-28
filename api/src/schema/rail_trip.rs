use std::{collections::BTreeMap, sync::Arc};

use async_graphql::{Context, Enum, Error, Object, Result, SimpleObject};
use chrono::{DateTime, Duration, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
use sqlx::{FromRow, PgPool};

use super::{bus::validate_identifier, rail_freshness::rail_feed_status};
use crate::state::QueryCache;

#[path = "arrival_range.rs"]
mod arrival_range;
#[path = "trip_trouble.rs"]
pub(crate) mod trouble;
use arrival_range::{add_run_details, ArrivalRange, ArriveBy};

#[derive(Clone, SimpleObject)]
pub struct RailTrip {
    from: TripStation,
    to: TripStation,
    trains: Vec<TripTrain>,
    has_timetable: bool,
    timetable_updated_at: Option<String>,
    live_updated_at: Option<String>,
    live_stale: bool,
}

#[derive(Clone, SimpleObject)]
struct TripStation {
    code: String,
    name: String,
}

#[derive(Clone, SimpleObject)]
struct TripTrain {
    train_code: String,
    train_date: String,
    origin: Option<String>,
    destination: Option<String>,
    state: TripTrainState,
    tracked: bool,
    scheduled_departure: String,
    expected_departure: Option<String>,
    departure_delay_minutes: Option<i32>,
    scheduled_arrival: String,
    expected_arrival: Option<String>,
    arrival_delay_minutes: Option<i32>,
    last_location: Option<String>,
    last_seen_at: Option<String>,
    usual: Option<UsualRun>,
    arrival_range: Option<ArrivalRange>,
    arrive_by: Option<ArriveBy>,
    trouble: Option<trouble::TripTrouble>,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum TripTrainState {
    Scheduled,
    Live,
    Departed,
    Arrived,
    Cancelled,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum DayKind {
    Weekday,
    Saturday,
    Sunday,
}

#[derive(Clone, SimpleObject)]
struct UsualRun {
    runs: i32,
    since: String,
    day_kind: DayKind,
    #[graphql(name = "within5")]
    within_5: i32,
    #[graphql(name = "late6to10")]
    late_6_to_10: i32,
    #[graphql(name = "over10")]
    over_10: i32,
    median_delay_minutes: i32,
}

#[derive(FromRow)]
struct Stations {
    from_name: String,
    to_name: String,
    today: NaiveDate,
    imported_at: Option<DateTime<Utc>>,
    covered: bool,
}

#[derive(FromRow)]
struct Timetable {
    trip_id: String,
    train_code: String,
    service_date: NaiveDate,
    departure: DateTime<Utc>,
    arrival: DateTime<Utc>,
    origin: Option<String>,
    destination: Option<String>,
    cancelled: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
struct Report {
    train_code: String,
    service_date: NaiveDate,
    departing: bool,
    stop_order: Option<i32>,
    scheduled: Option<DateTime<Utc>>,
    expected: Option<DateTime<Utc>>,
    actual: Option<DateTime<Utc>>,
    origin: Option<String>,
    destination: Option<String>,
    last_location: Option<String>,
    fetched_at: NaiveDateTime,
}

#[derive(Default)]
struct Journey {
    timetable: Option<Timetable>,
    reports: Vec<Report>,
}

struct Run {
    trip_id: Option<String>,
    working_arrival: DateTime<Utc>,
    day: NaiveDate,
    arrival: DateTime<Utc>,
    departure: DateTime<Utc>,
    train: TripTrain,
}

fn instant(at: DateTime<Utc>) -> String {
    at.to_rfc3339_opts(SecondsFormat::Secs, true)
}

fn minutes(actual: DateTime<Utc>, scheduled: DateTime<Utc>) -> i32 {
    ((actual - scheduled).num_seconds() as f64 / 60.0).round() as i32
}

// one station, a code each for the slow, fast and unused platforms. trains and the
// timetable are stored under either of the first two
const SPLIT_STATIONS: [[&str; 3]; 5] = [
    ["ADMTN", "ADAMF", "ADAMS"],
    ["CLDKN", "CLONF", "CLONS"],
    ["HZLCH", "HAZEF", "HAZES"],
    ["KISHO", "KISHF", "KISHS"],
    ["CHORC", "PWESF", "PWESS"],
];

pub(super) fn station_codes(code: &str) -> Vec<&str> {
    SPLIT_STATIONS
        .iter()
        .find(|codes| codes.contains(&code))
        .map_or_else(|| vec![code], |codes| codes[..2].to_vec())
}

impl Journey {
    fn merge(mut self, code: String, day: NaiveDate, after: DateTime<Utc>) -> Option<Run> {
        self.reports
            .sort_by_key(|r| std::cmp::Reverse(r.fetched_at));
        let reports = &self.reports;
        let timetable = self.timetable.as_ref();
        let latest = reports.first();
        let scheduled = |departing| {
            reports
                .iter()
                .filter(|r| r.departing == departing)
                .find_map(|r| r.scheduled)
        };
        let working_departure = scheduled(true);
        let working_arrival = scheduled(false);
        let departure = timetable.map(|t| t.departure).or(working_departure)?;
        let arrival = timetable.map(|t| t.arrival).or(working_arrival)?;
        let order = |departing| {
            reports
                .iter()
                .filter(|r| r.departing == departing)
                .find_map(|r| r.stop_order)
        };
        if arrival < departure
            || (timetable.is_none()
                && matches!(
                    (order(true), order(false)), (Some(f), Some(t)) if f >= t
                ))
        {
            return None;
        }
        let time = |departing| {
            let at_stop = || reports.iter().filter(|r| r.departing == departing);
            let actual = at_stop().find_map(|r| r.actual);
            (
                actual.is_some(),
                actual.or_else(|| at_stop().next()?.expected),
            )
        };
        let (left, expected_departure) = time(true);
        let (arrived, expected_arrival) = time(false);
        let state = if timetable.is_some_and(|t| t.cancelled.is_some()) {
            TripTrainState::Cancelled
        } else if arrived {
            TripTrainState::Arrived
        } else if left {
            TripTrainState::Departed
        } else if latest.is_some() {
            TripTrainState::Live
        } else {
            TripTrainState::Scheduled
        };
        if departure < after
            && (state == TripTrainState::Cancelled
                || !expected_departure.is_some_and(|at| at >= after))
        {
            return None;
        }
        let train = TripTrain {
            train_code: code,
            train_date: day.to_string(),
            origin: timetable
                .and_then(|t| t.origin.clone())
                .or_else(|| reports.iter().find_map(|r| r.origin.clone())),
            destination: timetable
                .and_then(|t| t.destination.clone())
                .or_else(|| reports.iter().find_map(|r| r.destination.clone())),
            state,
            tracked: left || arrived,
            scheduled_departure: instant(departure),
            expected_departure: expected_departure.map(instant),
            departure_delay_minutes: expected_departure
                .map(|at| minutes(at, working_departure.unwrap_or(departure))),
            scheduled_arrival: instant(arrival),
            expected_arrival: expected_arrival.map(instant),
            arrival_delay_minutes: expected_arrival
                .map(|at| minutes(at, working_arrival.unwrap_or(arrival))),
            last_location: reports.iter().find_map(|r| r.last_location.clone()),
            last_seen_at: latest.map(|r| instant(r.fetched_at.and_utc())),
            usual: None,
            arrival_range: None,
            arrive_by: None,
            trouble: None,
        };
        Some(Run {
            trip_id: self.timetable.map(|t| t.trip_id),
            working_arrival: working_arrival.unwrap_or(arrival),
            day,
            departure,
            arrival,
            train,
        })
    }
}

fn merge_trains(
    timetable: Vec<Timetable>,
    reports: Vec<Report>,
    after: DateTime<Utc>,
    limit: usize,
) -> Vec<Run> {
    let mut journeys = BTreeMap::<_, Journey>::new();
    for row in timetable {
        let key = (row.train_code.clone(), row.service_date);
        journeys.entry(key).or_default().timetable = Some(row);
    }
    for row in reports {
        let key = (row.train_code.clone(), row.service_date);
        journeys.entry(key).or_default().reports.push(row);
    }
    let mut runs: Vec<_> = journeys
        .into_iter()
        .filter_map(|((code, day), journey)| journey.merge(code, day, after))
        .collect();
    runs.sort_by_key(|r| r.departure);
    runs.truncate(limit);
    runs
}

pub type TripKey = (
    String,
    String,
    Option<DateTime<Utc>>,
    i32,
    Option<DateTime<Utc>>,
);

async fn load_trip(pool: &PgPool, cache: &QueryCache, key: TripKey) -> Result<Arc<RailTrip>> {
    let (from, to, after, limit, deadline) = key;
    let from_codes = station_codes(&from);
    let to_codes = station_codes(&to);
    let stations = sqlx::query_as::<_, Stations>(include_str!("rail_trip/stations.sql"))
        .bind(&from)
        .bind(&to)
        .fetch_optional(pool)
        .await?
        .ok_or_else(|| Error::new("Unknown station code"))?;
    let now = Utc::now();
    let after = after.unwrap_or(now - Duration::minutes(10));
    let timetable = if stations.covered {
        sqlx::query_as::<_, Timetable>(include_str!("rail_trip/timetable.sql"))
            .bind(&from_codes)
            .bind(&to_codes)
            .bind(after)
            .bind(i64::from(limit))
            .persistent(false)
            .fetch_all(pool)
            .await?
    } else {
        vec![]
    };
    let start = stations.today.and_time(chrono::NaiveTime::MIN) - Duration::hours(5);
    let reports = if after <= now + Duration::hours(12) {
        sqlx::query_as::<_, Report>(include_str!("rail_trip/live.sql"))
            .bind([from_codes.clone(), to_codes.clone()].concat())
            .bind(&from_codes)
            .bind(start)
            .bind(now.naive_utc())
            .bind(stations.today)
            .persistent(false)
            .fetch_all(pool)
            .await?
    } else {
        vec![]
    };
    let old_cancellation = timetable
        .iter()
        .filter_map(|t| t.cancelled)
        .filter(|seen| now - *seen >= Duration::minutes(4))
        .min();
    let mut runs = merge_trains(timetable, reports, after, limit as usize);
    let status = rail_feed_status(pool, cache).await.unwrap_or_default();
    let feeds: Vec<_> = status
        .iter()
        .filter(|feed| {
            matches!(
                feed.endpoint.as_str(),
                "getStationDataByCodeXML" | "getTrainMovementsXML"
            )
        })
        .collect();
    let live_stale = feeds.len() != 2 || feeds.iter().any(|f| f.stale);
    add_run_details(pool, &mut runs, &to_codes, now, deadline, live_stale).await?;
    if !live_stale && !runs.is_empty() {
        if let Err(error) = trouble::check(pool, cache, &mut runs, &to_codes, now).await {
            tracing::warn!(%error, "rail trouble unavailable");
        }
    }
    Ok(Arc::new(RailTrip {
        from: TripStation {
            code: from,
            name: stations.from_name,
        },
        to: TripStation {
            code: to,
            name: stations.to_name,
        },
        trains: runs.into_iter().map(|r| r.train).collect(),
        has_timetable: stations.covered,
        timetable_updated_at: stations.imported_at.map(instant),
        live_updated_at: feeds
            .iter()
            .filter_map(|f| f.last_success_at.clone())
            .max()
            .into_iter()
            .chain(old_cancellation.map(instant))
            .min(),
        live_stale: live_stale || old_cancellation.is_some(),
    }))
}

#[derive(Default)]
pub struct RailTripQuery;

#[Object]
impl RailTripQuery {
    #[graphql(complexity = "50 + child_complexity * 12")]
    async fn rail_trip(
        &self,
        ctx: &Context<'_>,
        from: String,
        to: String,
        after: Option<String>,
        #[graphql(default_with = "Some(6)")] limit: Option<i32>,
        arrive_by: Option<String>,
    ) -> Result<Arc<RailTrip>> {
        let from = validate_identifier(from, "from")?.to_ascii_uppercase();
        let to = validate_identifier(to, "to")?.to_ascii_uppercase();
        if station_codes(&from) == station_codes(&to) {
            return Err(Error::new("Choose two different stations"));
        }
        let parse = |value: Option<String>, field: &str| {
            value
                .map(|s| {
                    DateTime::parse_from_rfc3339(&s)
                        .map(|date| date.with_timezone(&Utc))
                        .map_err(|_| Error::new(format!("{field} must be an RFC 3339 instant")))
                })
                .transpose()
        };
        let key = (
            from,
            to,
            parse(after, "after")?,
            limit.unwrap_or(6).clamp(1, 12),
            parse(arrive_by, "arriveBy")?,
        );
        let pool = ctx.data::<PgPool>()?;
        let cache = ctx.data::<QueryCache>()?;
        cache
            .rail_trips
            .try_get_with(key.clone(), load_trip(pool, cache, key))
            .await
            .map_err(|error| (*error).clone())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(minutes: i64) -> DateTime<Utc> {
        "2026-12-24T08:00:00Z".parse::<DateTime<Utc>>().unwrap() + Duration::minutes(minutes)
    }

    fn schedule() -> Timetable {
        Timetable {
            trip_id: "trip".into(),
            train_code: "A203".into(),
            service_date: at(0).date_naive(),
            departure: at(0),
            arrival: at(29),
            origin: Some("Cork".into()),
            destination: Some("Dublin Heuston".into()),
            cancelled: None,
        }
    }

    fn report(departing: bool, fetched: i64, expected: Option<i64>) -> Report {
        Report {
            train_code: "A203".into(),
            service_date: at(0).date_naive(),
            departing,
            stop_order: None,
            scheduled: Some(at(if departing { 2 } else { 29 })),
            expected: expected.map(at),
            actual: None,
            origin: None,
            destination: None,
            last_location: None,
            fetched_at: at(fetched).naive_utc(),
        }
    }

    #[test]
    fn every_code_of_a_split_station_finds_all_its_trains() {
        for code in ["HZLCH", "HAZEF", "HAZES"] {
            assert_eq!(station_codes(code), ["HZLCH", "HAZEF"]);
        }
        assert_eq!(station_codes("GALWY"), ["GALWY"]);
    }

    #[test]
    fn newest_estimate_wins_but_cannot_replace_an_actual_or_the_public_schedule() {
        let mut actual = report(true, 5, None);
        actual.actual = Some(at(4));
        let runs = merge_trains(
            vec![schedule()],
            vec![
                report(false, 7, Some(39)),
                actual,
                report(false, 4, Some(33)),
                report(true, 6, Some(8)),
            ],
            at(-10),
            6,
        );
        let train = &runs[0].train;
        assert_eq!(train.state, TripTrainState::Departed);
        assert_eq!(train.scheduled_departure, instant(at(0)));
        assert!(train.tracked);
        assert_eq!(train.departure_delay_minutes, Some(2));
        assert_eq!(train.arrival_delay_minutes, Some(10));
        assert_eq!(train.last_seen_at, Some(instant(at(7))));
    }

    #[test]
    fn delay_uses_the_working_time_at_each_stop_when_available() {
        let from = report(true, 0, Some(2));
        let mut to = report(false, 0, Some(32));
        to.scheduled = Some(at(31));
        let runs = merge_trains(vec![schedule()], vec![from, to], at(-5), 6);
        let train = &runs[0].train;
        assert!(!train.tracked);
        assert_eq!(train.scheduled_departure, instant(at(0)));
        assert_eq!(train.scheduled_arrival, instant(at(29)));
        assert_eq!(train.departure_delay_minutes, Some(0));
        assert_eq!(train.arrival_delay_minutes, Some(1));

        let mut from = report(true, 0, Some(2));
        from.scheduled = None;
        let runs = merge_trains(vec![schedule()], vec![from], at(-5), 6);
        assert_eq!(runs[0].train.departure_delay_minutes, Some(2));
    }

    #[test]
    fn a_late_train_stays_visible_and_missing_estimates_stay_null() {
        let mut tomorrow = schedule();
        tomorrow.service_date += Duration::days(1);
        tomorrow.departure += Duration::days(1);
        tomorrow.arrival += Duration::days(1);
        let runs = merge_trains(
            vec![tomorrow, schedule()],
            vec![report(true, 12, Some(20))],
            at(10),
            6,
        );
        assert_eq!(runs.len(), 2);
        assert_eq!(runs[0].train.state, TripTrainState::Live);
        assert_eq!(runs[0].train.expected_arrival, None);
        assert_eq!(runs[1].train.state, TripTrainState::Scheduled);
        assert_eq!(runs[1].train.expected_departure, None);
        assert_eq!(runs[1].train.departure_delay_minutes, None);
    }

    #[test]
    fn live_only_needs_both_stations_in_order_and_cancellation_overrides_live() {
        let mut from = report(true, 3, None);
        from.stop_order = Some(2);
        let mut to = report(false, 35, None);
        to.stop_order = Some(1);
        to.actual = Some(at(34));
        assert!(merge_trains(vec![], vec![from, to], at(-5), 6).is_empty());
        assert!(merge_trains(vec![], vec![report(true, 3, None)], at(-5), 6).is_empty());
        let reports = || vec![report(true, 3, None), report(false, 3, Some(37))];
        let live = merge_trains(vec![], reports(), at(-5), 6);
        assert_eq!(live[0].train.scheduled_departure, instant(at(2)));
        let mut cancelled = schedule();
        cancelled.cancelled = Some(at(-10));
        let runs = merge_trains(vec![cancelled], reports(), at(-5), 6);
        assert_eq!(runs[0].train.state, TripTrainState::Cancelled);
    }

    #[tokio::test]
    #[ignore = "requires disposable PostgreSQL via TEST_DATABASE_URL"]
    async fn live_reports_take_dates_and_locations_from_this_run() {
        let pool = sqlx::postgres::PgPoolOptions::new()
            .max_connections(1)
            .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
            .await
            .unwrap();
        sqlx::raw_sql(include_str!("rail_trip/live_test.sql"))
            .execute(&pool)
            .await
            .unwrap();
        let mut rows = sqlx::query_as::<_, Report>(include_str!("rail_trip/live.sql"))
            .bind(["FROM", "TO"])
            .bind(["FROM"])
            .bind("2026-12-26T19:00:00".parse::<NaiveDateTime>().unwrap())
            .bind("2026-12-28T01:00:00".parse::<NaiveDateTime>().unwrap())
            .bind("2026-12-27".parse::<NaiveDate>().unwrap())
            .persistent(false)
            .fetch_all(&pool)
            .await
            .unwrap();
        rows.sort_by_key(|r| (r.train_code.clone(), !r.departing));
        let got: Vec<_> = rows
            .into_iter()
            .map(|r| {
                (
                    r.train_code,
                    r.scheduled.map(instant).unwrap(),
                    r.expected.map(instant).unwrap(),
                    r.actual.map(instant),
                    r.last_location,
                )
            })
            .collect();
        let row = |code: &str, scheduled: &str, expected: &str, actual: Option<&str>| {
            let on = |at: &str| format!("2026-12-{at}:00Z");
            (
                code.to_string(),
                on(scheduled),
                on(expected),
                actual.map(on),
                (code == "MOVED").then(|| "Departed Start".to_string()),
            )
        };
        assert_eq!(
            got,
            [
                row("AFTER", "27T00:35", "27T00:36", Some("27T00:36")),
                row("BOARD", "28T00:02", "28T00:05", None),
                row("CROSS", "27T23:58", "28T00:03", Some("28T00:03")),
                row("CROSS", "28T00:14", "28T00:19", None),
                row("EARLY", "27T17:25", "27T17:25", None),
                row("MOVED", "27T18:02", "27T18:05", None),
            ]
        );
    }
}
