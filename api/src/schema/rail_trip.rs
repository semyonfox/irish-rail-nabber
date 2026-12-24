use std::{collections::BTreeMap, sync::Arc};

use async_graphql::{Context, Enum, Error, Object, Result, SimpleObject};
use chrono::{DateTime, Datelike, Duration, NaiveDate, NaiveDateTime, SecondsFormat, Utc, Weekday};
use sqlx::{FromRow, PgPool};

use super::{bus::validate_identifier, rail_freshness::rail_feed_status};
use crate::state::QueryCache;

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
    train_code: String,
    service_date: NaiveDate,
    departure: DateTime<Utc>,
    arrival: DateTime<Utc>,
    origin: Option<String>,
    destination: Option<String>,
    cancelled: bool,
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

fn station_codes(code: &str) -> Vec<&str> {
    match code {
        "PWESF" | "CHORC" => vec!["PWESF", "CHORC"],
        "HAZEF" | "HAZES" => vec!["HAZEF", "HAZES"],
        "ADAMF" | "ADMTN" => vec!["ADAMF", "ADMTN"],
        "KISHF" | "KISHO" => vec!["KISHF", "KISHO"],
        "CLONF" | "CLDKN" => vec!["CLONF", "CLDKN"],
        _ => vec![code],
    }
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
        let state = if timetable.is_some_and(|t| t.cancelled) {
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
        };
        Some(Run {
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

#[derive(FromRow)]
struct History {
    ordinal: i64,
    runs: i32,
    since: NaiveDate,
    within_5: i32,
    late_6_to_10: i32,
    over_10: i32,
    median: i32,
}

async fn add_run_details(
    pool: &PgPool,
    runs: &mut [Run],
    to: &[&str],
    now: DateTime<Utc>,
) -> sqlx::Result<()> {
    let Some(first) = runs.iter().map(|r| r.day).min() else {
        return Ok(());
    };
    let codes: Vec<_> = runs.iter().map(|r| r.train.train_code.as_str()).collect();
    let days: Vec<_> = runs.iter().map(|r| r.day).collect();
    let start = first.and_time(chrono::NaiveTime::MIN) - Duration::days(1);
    let tracked = sqlx::query_scalar::<_, i64>(include_str!("rail_trip/tracked.sql"))
        .bind(&codes)
        .bind(&days)
        .bind(start)
        .bind(now.naive_utc())
        .persistent(false)
        .fetch_all(pool)
        .await?;
    let rows = sqlx::query_as::<_, History>(include_str!("rail_trip/usual.sql"))
        .bind(&codes)
        .bind(&days)
        .bind(runs.iter().map(|r| r.arrival).collect::<Vec<_>>())
        .bind(to)
        .persistent(false)
        .fetch_all(pool)
        .await?;
    for ordinal in tracked {
        runs[ordinal as usize - 1].train.tracked = true;
    }
    for row in rows {
        let run = &mut runs[row.ordinal as usize - 1];
        run.train.usual = Some(UsualRun {
            runs: row.runs,
            since: row.since.to_string(),
            day_kind: match run.day.weekday() {
                Weekday::Sat => DayKind::Saturday,
                Weekday::Sun => DayKind::Sunday,
                _ => DayKind::Weekday,
            },
            within_5: row.within_5,
            late_6_to_10: row.late_6_to_10,
            over_10: row.over_10,
            median_delay_minutes: row.median,
        });
    }
    Ok(())
}

pub type TripKey = (String, String, Option<DateTime<Utc>>, i32);

async fn load_trip(pool: &PgPool, cache: &QueryCache, key: TripKey) -> Result<Arc<RailTrip>> {
    let (from, to, after, limit) = key;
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
    let mut runs = merge_trains(timetable, reports, after, limit as usize);
    add_run_details(pool, &mut runs, &to_codes, now).await?;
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
        live_updated_at: feeds.iter().filter_map(|f| f.last_success_at.clone()).max(),
        live_stale: feeds.len() != 2 || feeds.iter().any(|f| f.stale),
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
    ) -> Result<Arc<RailTrip>> {
        let from = validate_identifier(from, "from")?.to_ascii_uppercase();
        let to = validate_identifier(to, "to")?.to_ascii_uppercase();
        if station_codes(&from) == station_codes(&to) {
            return Err(Error::new("Choose two different stations"));
        }
        let after = after
            .map(|value| {
                DateTime::parse_from_rfc3339(&value)
                    .map(|date| date.with_timezone(&Utc))
                    .map_err(|_| Error::new("after must be an RFC 3339 instant"))
            })
            .transpose()?;
        let key = (from, to, after, limit.unwrap_or(6).clamp(1, 12));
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
            train_code: "A203".into(),
            service_date: at(0).date_naive(),
            departure: at(0),
            arrival: at(29),
            origin: Some("Cork".into()),
            destination: Some("Dublin Heuston".into()),
            cancelled: false,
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
    fn fast_and_slow_lines_share_a_station() {
        for (fast, slow) in [
            ("PWESF", "CHORC"),
            ("HAZEF", "HAZES"),
            ("ADAMF", "ADMTN"),
            ("KISHF", "KISHO"),
            ("CLONF", "CLDKN"),
        ] {
            assert_eq!(station_codes(fast), [fast, slow]);
            assert_eq!(station_codes(slow), [fast, slow]);
        }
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
        cancelled.cancelled = true;
        let runs = merge_trains(vec![cancelled], reports(), at(-5), 6);
        assert_eq!(runs[0].train.state, TripTrainState::Cancelled);
    }
}
