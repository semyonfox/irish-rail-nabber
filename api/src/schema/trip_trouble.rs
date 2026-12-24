use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

use async_graphql::SimpleObject;
use chrono::{DateTime, Duration, NaiveDate, NaiveDateTime, Utc};
use sqlx::{FromRow, PgPool};

use super::{Run, TripTrainState};
use crate::state::QueryCache;

#[derive(Clone, SimpleObject)]
pub(super) struct TripTrouble {
    from_name: String,
    to_name: String,
    trains: i32,
    lost_minutes: i32,
    until: String,
}

#[derive(FromRow)]
pub(crate) struct Normal {
    from_code: String,
    to_code: String,
    from_name: String,
    to_name: String,
    median_s: f64,
}

#[derive(FromRow)]
pub(crate) struct Passing {
    train_date: NaiveDate,
    train_code: String,
    from_code: String,
    to_code: String,
    fetched_at: NaiveDateTime,
    change_s: i32,
    closes_at: DateTime<Utc>,
}

const CORRIDORS: &[&str] = &[
    "GALWY ORNMR ATHRY ATMON WLAWN BSLOE ATLNE CLARA TMORE PTRTN",
    "ATHRY CRGHW ARHAN GORT ENNIS SXMBR LMRCK",
    "ATLNE RSCMN CSREA BYHNS CLMRS MNLAJ CLBAR WPORT",
    "MNLAJ FXFRD BALNA",
    "MYNTH KCOCK ENFLD MLGAR ETOWN LFORD DRMOD CKOSH BOYLE BMOTE COLNY SLIGO",
    "BRAY GSTNS KCOOL WLOW RDRUM ARKLW GOREY ECRTY WXFRD RLSTD RLEPT",
    "KDARE ATHY CRLOW MNEBG KKNNY THTWN WFORD",
    "MLLOW BTEER MLSRT RMORE KLRNY KILCK FFORE TRLEE",
    "LMRKJ TIPRY CAHIR CLMEL CKOSR WFORD",
    "LMRCK CCONL BHILL NNAGH CJRDN RCREA BBRHY",
    "GHANE CGTWL MDLTN",
];

fn single_track(from: &str, to: &str) -> bool {
    CORRIDORS.iter().any(|line| {
        line.split_whitespace().any(|code| code == from)
            && line.split_whitespace().any(|code| code == to)
    })
}

type Warnings = BTreeMap<(NaiveDate, String, String), TripTrouble>;

fn warnings(
    day: NaiveDate,
    now: NaiveDateTime,
    reports: &[Passing],
    normals: &[Normal],
    out: &mut Warnings,
) {
    let typical: BTreeMap<_, _> = normals
        .iter()
        .map(|n| ((&n.from_code, &n.to_code), n))
        .collect();
    let mut groups = BTreeMap::<_, Vec<_>>::new();
    let mut seen = BTreeSet::new();
    for p in reports {
        if p.train_date != day
            || p.closes_at <= now.and_utc()
            || p.fetched_at <= now - Duration::hours(1)
            || p.fetched_at > now
        {
            continue;
        }
        let pair = (&p.from_code, &p.to_code);
        let Some(n) = typical.get(&pair) else {
            continue;
        };
        let loss = f64::from(p.change_s) - n.median_s;
        if loss >= 300.0 && seen.insert((pair, &p.train_code)) {
            groups.entry(pair).or_default().push((p.fetched_at, loss));
        }
    }
    for (pair, mut reports) in groups {
        if reports.len() < 2 {
            continue;
        }
        let n = typical[&pair];
        let until = reports[1].0 + Duration::hours(1);
        reports.sort_by(|a, b| a.1.total_cmp(&b.1));
        let count = reports.len();
        let median = (reports[(count - 1) / 2].1 + reports[count / 2].1) / 2.0;
        out.insert(
            (day, n.from_code.clone(), n.to_code.clone()),
            TripTrouble {
                from_name: n.from_name.clone(),
                to_name: n.to_name.clone(),
                trains: count as i32,
                lost_minutes: (median / 60.0).floor() as i32,
                until: until
                    .and_utc()
                    .to_rfc3339_opts(chrono::SecondsFormat::AutoSi, true),
            },
        );
    }
}

fn on_route(alerts: &Warnings, day: NaiveDate, stops: &[String]) -> Option<TripTrouble> {
    for pair in stops.windows(2) {
        let (from, to) = (&pair[0], &pair[1]);
        if let Some(warning) = alerts.get(&(day, from.clone(), to.clone())) {
            return Some(warning.clone());
        }
        if single_track(from, to) {
            if let Some(warning) = alerts.get(&(day, to.clone(), from.clone())) {
                let mut reverse = warning.clone();
                std::mem::swap(&mut reverse.from_name, &mut reverse.to_name);
                return Some(reverse);
            }
        }
    }
    None
}

pub(super) async fn check(
    pool: &PgPool,
    cache: &QueryCache,
    runs: &mut [Run],
    to: &[&str],
    now: DateTime<Utc>,
) -> Result<(), Arc<sqlx::Error>> {
    let at = now.naive_utc();
    let start = at - Duration::hours(30);
    let reports = cache
        .rail_passings
        .try_get_with((), async {
            let mut transaction = pool.begin().await?;
            sqlx::query("SET LOCAL jit = off")
                .execute(&mut *transaction)
                .await?;
            let rows = sqlx::query_as::<_, Passing>(include_str!("rail_trip/trouble_live.sql"))
                .bind(at)
                .bind(at - Duration::hours(1))
                .bind(start)
                .persistent(false)
                .fetch_all(&mut *transaction)
                .await?;
            transaction.commit().await?;
            Ok::<_, sqlx::Error>(Arc::new(rows))
        })
        .await?;
    let mut alerts = Warnings::new();
    for day in reports
        .iter()
        .map(|p| p.train_date)
        .collect::<BTreeSet<_>>()
    {
        if !runs.iter().any(|r| r.day == day) {
            continue;
        }
        let normals = cache
            .rail_normals
            .try_get_with(day, async {
                sqlx::query_as::<_, Normal>(include_str!("rail_trip/trouble_usual.sql"))
                    .bind(day)
                    .persistent(false)
                    .fetch_all(pool)
                    .await
                    .map(Arc::new)
            })
            .await?;
        warnings(day, at, &reports, &normals, &mut alerts);
    }
    if alerts.is_empty() {
        return Ok(());
    }
    let routes =
        sqlx::query_as::<_, (i64, Vec<String>)>(include_str!("rail_trip/trouble_route.sql"))
            .bind(
                runs.iter()
                    .map(|r| r.train.train_code.as_str())
                    .collect::<Vec<_>>(),
            )
            .bind(runs.iter().map(|r| r.day).collect::<Vec<_>>())
            .bind(
                runs.iter()
                    .map(|r| r.trip_id.as_deref())
                    .collect::<Vec<_>>(),
            )
            .bind(start)
            .bind(at)
            .bind(to)
            .persistent(false)
            .fetch_all(pool)
            .await?;
    for (ordinal, stops) in routes {
        let run = &mut runs[ordinal as usize - 1];
        if matches!(
            run.train.state,
            TripTrainState::Cancelled | TripTrainState::Arrived
        ) {
            continue;
        }
        if let Some(warning) = on_route(&alerts, run.day, &stops) {
            run.train.trouble = Some(warning);
            run.train.arrival_range = None;
            run.train.arrive_by = run.train.arrive_by.take().filter(|a| !a.positive());
        }
    }
    Ok(())
}
