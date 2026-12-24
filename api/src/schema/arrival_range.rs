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
    cumulative: Option<Vec<i32>>,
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
    Some(ArriveBy {
        in_time: in_time as i32,
        runs: delays.len() as i32,
        basis: ArriveByBasis::Usual,
    })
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
            let index = match &self.cumulative {
                Some(ranks) => ranks.partition_point(|&n| n < rank),
                None => rank as usize - 1,
            };
            at(self.changes_s[index])
        };
        let margin = Duration::seconds(self.padding_s.into());
        let range = ArrivalRange {
            earliest: instant(quantile(1) - margin),
            likely: instant(quantile(5)),
            latest: instant(quantile(9) + margin),
            runs: self.runs,
        };
        let count = deadline.map(|by| {
            let n = self.changes_s.partition_point(|&change| at(change) <= by);
            let in_time = match &self.cumulative {
                Some(ranks) if n > 0 => ranks[n - 1],
                _ => n as i32,
            };
            ArriveBy {
                in_time,
                runs: self.runs,
                basis: ArriveByBasis::Live,
            }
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
            changes_s: vec![-180, -120, 0],
            cumulative: Some(vec![5, 25, 40]),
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
}
