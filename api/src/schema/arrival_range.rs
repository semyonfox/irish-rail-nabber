use async_graphql::{Enum, SimpleObject};
use chrono::{DateTime, Datelike, Duration, NaiveDate, Utc, Weekday};
use sqlx::{FromRow, PgPool};

use super::{instant, DayKind, Run, TripTrainState, UsualRun};

#[derive(Clone, SimpleObject)]
pub(super) struct ArrivalRange {
    earliest: String,
    likely: String,
    latest: String,
    runs: i32,
}

#[derive(Clone, SimpleObject)]
pub(super) struct ArriveBy {
    in_time: i32,
    runs: i32,
    basis: ArriveByBasis,
    chance: Chance,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum Chance {
    VeryLikely,
    Probable,
    EitherWay,
    Unlikely,
}

/// Percent of runs needed for very likely, probably and either way.
const PLAIN_BARS: [i32; 3] = [95, 75, 40];
/// Similar runs promise too much, so these ask for more. Set to `PLAIN_BARS` to turn that off.
const LIVE_BARS: [i32; 3] = [97, 84, 49];

impl ArriveBy {
    fn new(in_time: usize, runs: i32, basis: ArriveByBasis) -> Self {
        let in_time = in_time as i32;
        let [very_likely, probable, either_way] = match basis {
            ArriveByBasis::Usual => PLAIN_BARS,
            ArriveByBasis::Live => LIVE_BARS,
        };
        let reaches = |bar| in_time * 100 >= runs * bar;
        let chance = if reaches(very_likely) {
            Chance::VeryLikely
        } else if reaches(probable) {
            Chance::Probable
        } else if reaches(either_way) {
            Chance::EitherWay
        } else {
            Chance::Unlikely
        };
        Self {
            in_time,
            runs,
            basis,
            chance,
        }
    }

    pub(super) fn positive(&self) -> bool {
        matches!(self.chance, Chance::VeryLikely | Chance::Probable)
    }
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum ArriveByBasis {
    Usual,
    Live,
}

#[derive(FromRow)]
struct Forecast {
    ordinal: i64,
    delay_s: i32,
    padding_s: i32,
    changes_s: Vec<i32>,
    runs: i32,
}

fn accepts_deadline(state: TripTrainState) -> bool {
    !matches!(state, TripTrainState::Arrived | TripTrainState::Cancelled)
}

fn usual_count(
    delays: &[i32],
    scheduled: DateTime<Utc>,
    deadline: Option<DateTime<Utc>>,
) -> Option<ArriveBy> {
    let by = deadline?;
    let in_time = delays
        .iter()
        .filter(|&&s| scheduled + Duration::seconds(s.into()) <= by)
        .count();
    Some(ArriveBy::new(
        in_time,
        delays.len() as i32,
        ArriveByBasis::Usual,
    ))
}

impl Forecast {
    fn predict(
        &self,
        scheduled: DateTime<Utc>,
        deadline: Option<DateTime<Utc>>,
    ) -> (ArrivalRange, Option<ArriveBy>) {
        let base = scheduled + Duration::seconds(self.delay_s.into());
        let at = |s: i32| base + Duration::seconds(s.into());
        let quantile = |decile| {
            let rank = (self.runs * decile + 9) / 10;
            at(self.changes_s[rank as usize - 1])
        };
        let margin = Duration::seconds(self.padding_s.into());
        let range = ArrivalRange {
            earliest: instant(quantile(1) - margin),
            likely: instant(quantile(5)),
            latest: instant(quantile(9) + margin),
            runs: self.runs,
        };
        let count = deadline.map(|by| {
            let in_time = self.changes_s.partition_point(|&change| at(change) <= by);
            ArriveBy::new(in_time, self.runs, ArriveByBasis::Live)
        });
        (range, count)
    }
}

#[derive(FromRow)]
struct History {
    ordinal: i64,
    runs: i32,
    since: NaiveDate,
    delays: Vec<i32>,
    within_5: i32,
    late_6_to_10: i32,
    over_10: i32,
    median: i32,
}

pub(super) async fn add_run_details(
    pool: &PgPool,
    runs: &mut [Run],
    to: &[&str],
    now: DateTime<Utc>,
    deadline: Option<DateTime<Utc>>,
    stale: bool,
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
    let forecasts = if stale || tracked.is_empty() {
        vec![]
    } else {
        sqlx::query_as::<_, Forecast>(include_str!("rail_trip/ranges.sql"))
            .bind(&codes)
            .bind(&days)
            .bind(start)
            .bind(now.naive_utc())
            .bind(to)
            .persistent(false)
            .fetch_all(pool)
            .await?
    };
    for ordinal in tracked {
        runs[ordinal as usize - 1].train.tracked = true;
    }
    for row in rows {
        let run = &mut runs[row.ordinal as usize - 1];
        if accepts_deadline(run.train.state) {
            run.train.arrive_by = usual_count(&row.delays, run.working_arrival, deadline);
        }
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
    for forecast in forecasts {
        let run = &mut runs[forecast.ordinal as usize - 1];
        if matches!(
            run.train.state,
            TripTrainState::Live | TripTrainState::Departed
        ) {
            let (range, count) = forecast.predict(run.working_arrival, deadline);
            run.train.arrival_range = Some(range);
            run.train.arrive_by = count;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deadlines_include_equal_arrivals_and_keep_the_supplied_date() {
        let scheduled = "2026-12-22T23:58:00Z".parse::<DateTime<Utc>>().unwrap();
        let by = scheduled + Duration::minutes(3);
        let usual = usual_count(&[-60, 0, 180, 181, 240], scheduled, Some(by)).unwrap();
        assert_eq!(
            (usual.in_time, usual.runs, usual.basis),
            (3, 5, ArriveByBasis::Usual)
        );
        let forecast = Forecast {
            ordinal: 1,
            delay_s: 300,
            padding_s: 60,
            runs: 40,
            changes_s: [vec![-180; 5], vec![-120; 20], vec![0; 15]].concat(),
        };
        let (range, count) = forecast.predict(scheduled, Some(by));
        assert_eq!(range.earliest, "2026-12-22T23:59:00Z");
        assert_eq!(range.likely, "2026-12-23T00:01:00Z");
        assert_eq!(range.latest, "2026-12-23T00:04:00Z");
        let live = count.unwrap();
        assert_eq!(
            (live.in_time, live.runs, live.basis),
            (25, 40, ArriveByBasis::Live)
        );
        assert_eq!(
            forecast
                .predict(scheduled, Some(scheduled))
                .1
                .unwrap()
                .in_time,
            0
        );
        assert!(forecast.predict(scheduled, None).1.is_none());
    }

    #[test]
    fn similar_runs_need_a_better_record_than_usual_runs() {
        use ArriveByBasis::{Live, Usual};
        for (in_time, usual, live) in [
            (97, Chance::VeryLikely, Chance::VeryLikely),
            (95, Chance::VeryLikely, Chance::Probable),
            (84, Chance::Probable, Chance::Probable),
            (75, Chance::Probable, Chance::EitherWay),
            (40, Chance::EitherWay, Chance::Unlikely),
        ] {
            assert_eq!(ArriveBy::new(in_time, 100, Usual).chance, usual);
            assert_eq!(ArriveBy::new(in_time, 100, Live).chance, live);
        }
    }

    #[tokio::test]
    #[ignore = "requires disposable PostgreSQL via TEST_DATABASE_URL"]
    async fn trouble_on_the_remaining_route_withholds_the_range_and_positive_promises() {
        use super::super::{trouble, Journey, Timetable};
        use crate::state::QueryCache;
        use sqlx::postgres::PgPoolOptions;

        let pool = PgPoolOptions::new()
            .max_connections(1)
            .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
            .await
            .unwrap();
        sqlx::raw_sql(include_str!("rail_trip/trouble_test.sql"))
            .execute(&pool)
            .await
            .unwrap();
        let at = |s: &str| {
            format!("2026-10-22T{s}+01:00")
                .parse::<DateTime<Utc>>()
                .unwrap()
        };
        for (train, time, found) in [
            ("E208", "08:34:21", true),
            ("E205", "07:48:15", false),
            ("E212", "09:34:57", true),
            ("E213", "09:44:03", false),
            ("E213", "09:44:40", false),
            ("E907", "08:37:35", false),
            ("E207", "08:15:31", false),
            ("E208", "08:21:22", true),
            ("next", "08:34:21", true),
            ("next", "08:24:59", false),
        ] {
            let now = at(time);
            let departure = at("09:25:00");
            let arrival = at("09:30:00");
            let mut runs = Vec::new();
            let positive = if train == "next" { 30 } else { 34 };
            for in_time in [positive - 1, positive, 40] {
                let mut run = Journey {
                    timetable: Some(Timetable {
                        trip_id: train.into(),
                        train_code: train.into(),
                        service_date: now.date_naive(),
                        departure,
                        arrival,
                        origin: None,
                        destination: None,
                        cancelled: None,
                    }),
                    reports: vec![],
                }
                .merge(train.into(), now.date_naive(), at("06:00:00"))
                .unwrap();
                let changes = [vec![0; in_time], vec![60; 40 - in_time]].concat();
                if train == "next" {
                    run.train.arrive_by = usual_count(&changes, arrival, Some(arrival));
                } else {
                    run.train.state = TripTrainState::Departed;
                    let forecast = Forecast {
                        ordinal: 1,
                        delay_s: 0,
                        padding_s: 0,
                        changes_s: changes,
                        runs: 40,
                    };
                    let (range, count) = forecast.predict(arrival, Some(arrival));
                    run.train.arrival_range = Some(range);
                    run.train.arrive_by = count;
                }
                runs.push(run);
            }
            let target = if train == "E907" { "GCDK" } else { "LDWNE" };
            trouble::check(&pool, &QueryCache::new(), &mut runs, &[target], now)
                .await
                .unwrap();
            for (i, run) in runs.iter().enumerate() {
                let t = &run.train;
                assert_eq!(t.trouble.is_some(), found, "{train} {time}");
                assert_eq!(t.arrive_by.is_some(), !found || i == 0, "{train} {time}");
                assert_eq!(t.arrival_range.is_some(), train != "next" && !found);
            }
            if train == "E208" && time == "08:34:21" {
                use async_graphql::{EmptyMutation, EmptySubscription, Schema};
                let schema = Schema::new(runs.remove(1).train, EmptyMutation, EmptySubscription);
                let result = schema
                    .execute(
                        "{ trouble { fromName toName trains lostMinutes until }
                                arriveBy { inTime } arrivalRange { likely } }",
                    )
                    .await;
                assert!(result.errors.is_empty(), "{:?}", result.errors);
                assert_eq!(
                    result.data.into_json().unwrap(),
                    serde_json::json!({
                        "trouble": {"fromName":"Grand Canal Dock","toName":"Lansdowne Road","trains":3,
                                    "lostMinutes":13,"until":"2026-10-22T08:21:22Z"},
                        "arriveBy": null, "arrivalRange": null
                    })
                );
            }
        }
    }
}
