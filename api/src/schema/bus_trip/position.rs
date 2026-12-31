use std::collections::HashMap;
use std::sync::LazyLock;

use chrono::Datelike;
use moka::future::Cache;
use sha2::{Digest, Sha256};

use super::projection::{Line, Stop};
use super::*;
use crate::{geometry::LatLon, schema::bus_live::ShapeKey};

const EXPIRES: NaiveDate = NaiveDate::from_ymd_opt(2027, 3, 18).unwrap();

pub(crate) fn warn_if_expiring(today: NaiveDate) {
    if today >= EXPIRES - Duration::weeks(2) {
        tracing::warn!("bus position times expire on {EXPIRES}, rerun the weekday replay before extending them");
    }
}

// Dublin is on GMT for this entire study window. Review the WRC holiday list on renewal.
fn enabled(day: NaiveDate) -> bool {
    day >= NaiveDate::from_ymd_opt(2026, 11, 12).unwrap()
        && day < EXPIRES
        && day.weekday().number_from_monday() <= 5
        && !matches!(
            (day.month(), day.day()),
            (12, 21..) | (1, 1..=6) | (2, 1) | (3, 17)
        )
}

fn band(ahead: i64) -> Option<char> {
    match ahead {
        1..=300 => Some('0'),
        301..=600 => Some('1'),
        601..=1200 => Some('2'),
        1201..=1800 => Some('3'),
        1801..=3600 => Some('4'),
        -300..=0 => Some('5'),
        -86399..=-301 => Some('6'),
        _ => None,
    }
}

struct Rule {
    bands: &'static str,
    patterns: HashSet<&'static str>,
}

static RULES: LazyLock<HashMap<&str, Rule>> = LazyLock::new(|| {
    include_str!("position_routes.txt")
        .lines()
        .filter(|s| !s.starts_with('#'))
        .map(|s| {
            let mut fields = s.split_ascii_whitespace();
            let route = fields.next().unwrap();
            let bands = fields.next().unwrap();
            (
                route,
                Rule {
                    bands,
                    patterns: fields.collect(),
                },
            )
        })
        .collect()
});

#[derive(Clone, FromRow)]
pub(super) struct Route {
    pub agency_id: Option<String>,
    pub shape_id: Option<String>,
}

pub(super) struct Request<'a> {
    trip: &'a str,
    shape: &'a str,
    rule: &'static Rule,
}

impl Route {
    pub fn request<'a>(&'a self, trip: &'a str, name: Option<&str>) -> Option<Request<'a>> {
        let agency = match self.agency_id.as_deref()? {
            "03C" => "3",
            id => id,
        };
        let rule = RULES.get(format!("{agency}/{}", name?).as_str())?;
        Some(Request {
            trip,
            shape: self.shape_id.as_deref()?,
            rule,
        })
    }
}

#[derive(Deserialize)]
struct ScheduledStop(
    i32,
    String,
    Option<i32>,
    Option<i32>,
    Option<f64>,
    Option<f64>,
);

#[derive(FromRow)]
struct Vehicle {
    trip_id: String,
    shape_id: String,
    latitude: f64,
    longitude: f64,
    last_seen_at: DateTime<Utc>,
    source_timestamp: DateTime<Utc>,
    stops: Option<Json<Vec<ScheduledStop>>>,
    points: Option<Json<Vec<LatLon>>>,
}

struct Schedule {
    stops: Vec<Stop>,
    sequences: Vec<i32>,
    distances: Vec<Option<f64>>,
}

#[derive(Clone)]
pub(crate) struct PositionCache {
    lines: Cache<ShapeKey, Arc<Line>>,
    schedules: Cache<(i64, String), Option<Arc<Schedule>>>,
}

impl PositionCache {
    pub(crate) fn new() -> Self {
        Self {
            lines: Cache::new(1024),
            schedules: Cache::new(20_000),
        }
    }
}

impl Schedule {
    fn build(rows: &[ScheduledStop], line: &Line, rule: &Rule) -> Option<Self> {
        let ids = rows
            .iter()
            .map(|s| s.1.as_str())
            .collect::<Vec<_>>()
            .join("\n");
        let hash = hex::encode(Sha256::digest(ids.as_bytes()));
        if !rule.patterns.contains(&hash[..16]) {
            return None;
        }
        let mut stops = Vec::with_capacity(rows.len());
        let mut sequences = Vec::with_capacity(rows.len());
        for ScheduledStop(sequence, _, arrival, departure, lat, lon) in rows {
            sequences.push(*sequence);
            stops.push(Stop {
                point: lat.zip(*lon),
                arrival: (*arrival)?,
                departure: (*departure)?,
            });
        }
        let distances = line.locate(&stops);
        Some(Self {
            stops,
            sequences,
            distances,
        })
    }

    fn times(
        &self,
        line: &Line,
        rule: &Rule,
        vehicle: &Vehicle,
        now: DateTime<Utc>,
    ) -> Option<Times> {
        let base = now.date_naive().and_hms_opt(0, 0, 0)?.and_utc();
        let fix = line.delay(
            (vehicle.latitude, vehicle.longitude),
            (vehicle.source_timestamp - base).num_seconds(),
            &self.stops,
            &self.distances,
        )?;
        let mut times = HashMap::new();
        for i in fix.anchor + 1..self.stops.len() - 1 {
            let stop = &self.stops[i];
            if stop.arrival != stop.departure
                || !self.distances[i].is_some_and(|d| d > fix.furthest && line.interior(d))
            {
                continue;
            }
            let scheduled = base + Duration::seconds(i64::from(stop.arrival));
            if band(scheduled.timestamp() - now.timestamp()).is_some_and(|b| rule.bands.contains(b))
            {
                let at = (scheduled + Duration::seconds(fix.seconds.round() as i64)).max(now);
                let seconds = at.timestamp() - scheduled.timestamp();
                times.insert(
                    self.sequences[i],
                    (instant(at), (seconds as f64 / 60.0).round() as i32),
                );
            }
        }
        Some(Times(times))
    }
}

pub(super) struct Times(HashMap<i32, (String, i32)>);

pub(super) struct Shown<'a> {
    pub sequence: i32,
    pub source: &'a mut BusTimeSource,
    pub expected: &'a mut Option<String>,
    pub minutes: &'a mut Option<i32>,
}

impl Times {
    /// Replaces carried times in stop order, unless that would put a stop before
    /// an earlier one or after a later one whose time isn't from the position.
    pub fn apply(&self, calls: &mut [Shown]) {
        let mut found: Vec<_> = calls
            .iter()
            .map(|call| {
                (*call.source == BusTimeSource::CarriedForward)
                    .then(|| self.0.get(&call.sequence))
                    .flatten()
            })
            .collect();
        // a refused stop keeps its carried time, which can then rule out another
        while let Some(refused) = (0..calls.len()).find(|&i| {
            found[i].is_some_and(|(at, _)| {
                calls
                    .iter()
                    .zip(&found)
                    .enumerate()
                    .any(|(j, (call, new))| {
                        new.is_none()
                            && call.expected.as_ref().is_some_and(|other| {
                                // whole-second UTC strings sort in time order
                                (j < i && other > at) || (j > i && other < at)
                            })
                    })
            })
        }) {
            found[refused] = None;
        }
        for (call, new) in calls.iter_mut().zip(found) {
            if let Some((at, delay)) = new {
                *call.source = BusTimeSource::Position;
                *call.expected = Some(at.clone());
                *call.minutes = Some(*delay);
            }
        }
    }
}

fn fresh(poll: DateTime<Utc>, source: DateTime<Utc>, now: DateTime<Utc>) -> bool {
    source <= poll
        && poll <= now
        && poll - source <= Duration::seconds(30)
        && now - source <= Duration::seconds(170)
        && source.date_naive() == now.date_naive()
}

pub(super) async fn load<'a>(
    ctx: &Context<'_>,
    version: i64,
    now: DateTime<Utc>,
    requests: impl Iterator<Item = Request<'a>>,
) -> Result<HashMap<String, Times>> {
    let mut result = HashMap::new();
    if !enabled(now.date_naive()) {
        return Ok(result);
    }
    let cache = &ctx.data::<QueryCache>()?.bus_positions;
    let mut trips = HashMap::new();
    let mut missing = Vec::new();
    let mut shapes = Vec::new();
    for req in requests.take(12) {
        let schedule = match cache.schedules.get(&(version, req.trip.to_owned())).await {
            Some(None) => continue,
            Some(Some(s)) => Some(s),
            None => {
                missing.push(req.trip);
                None
            }
        };
        let line = cache.lines.get(&(version, req.shape.to_owned())).await;
        if line.is_none() {
            shapes.push(req.shape);
        }
        trips.insert(req.trip, (req.rule, schedule, line));
    }
    if trips.is_empty() {
        return Ok(result);
    }
    let rows = sqlx::query_as::<_, Vehicle>(include_str!("position.sql"))
        .bind(version)
        .bind(trips.keys().copied().collect::<Vec<_>>())
        .bind(now.date_naive())
        .bind(now)
        .bind(missing)
        .bind(shapes)
        .persistent(false)
        .fetch_all(ctx.data::<PgPool>()?)
        .await;
    let rows = match rows {
        Ok(rows) => rows,
        Err(error) => {
            tracing::warn!(%error, "could not load bus positions");
            return Ok(result);
        }
    };
    for vehicle in rows {
        if !fresh(vehicle.last_seen_at, vehicle.source_timestamp, now) {
            continue;
        }
        let Some((rule, schedule, line)) = trips.remove(vehicle.trip_id.as_str()) else {
            continue;
        };
        let line = match line {
            Some(line) => line,
            None => {
                let Some(points) = &vehicle.points else {
                    continue;
                };
                let Some(line) = cache
                    .lines
                    .optionally_get_with((version, vehicle.shape_id.clone()), async {
                        Line::new(points).map(Arc::new)
                    })
                    .await
                else {
                    continue;
                };
                line
            }
        };
        let schedule = match schedule {
            Some(s) => s,
            None => {
                let Some(stops) = &vehicle.stops else {
                    continue;
                };
                let Some(s) = cache
                    .schedules
                    .get_with((version, vehicle.trip_id.clone()), async {
                        Schedule::build(stops, &line, rule).map(Arc::new)
                    })
                    .await
                else {
                    continue;
                };
                s
            }
        };
        if let Some(times) = schedule.times(&line, rule, &vehicle, now) {
            result.insert(vehicle.trip_id, times);
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    #[test]
    fn only_a_future_carried_call_in_the_tested_band_gets_a_position_time() {
        let now = Utc.with_ymd_and_hms(2027, 1, 7, 10, 0, 0).unwrap();
        let vehicle = Vehicle {
            trip_id: "trip".into(),
            shape_id: "shape".into(),
            latitude: 53.015,
            longitude: -6.0,
            last_seen_at: now,
            source_timestamp: now - Duration::seconds(30),
            stops: None,
            points: None,
        };
        let line = Line::new(&[(53.0, -6.0), (53.05, -6.0)]).unwrap();
        let rule = Rule {
            bands: "05",
            patterns: HashSet::from(["bb34d52cc97aefb5"]),
        };
        let mut rows: Vec<_> = "abcdef"
            .chars()
            .zip([-60, 0, 20, 60, 301, 600])
            .enumerate()
            .map(|(i, (id, seconds))| {
                ScheduledStop(
                    (i as i32 + 1) * 10,
                    id.to_string(),
                    Some(36000 + seconds),
                    Some(36000 + seconds),
                    Some(53.0 + i as f64 * 0.01),
                    Some(-6.0),
                )
            })
            .collect();
        rows[3].3 = Some(36090);
        let schedule = Schedule::build(&rows, &line, &rule).unwrap();
        let times = schedule.times(&line, &rule, &vehicle, now).unwrap();
        let apply = |sequence, mut source| {
            let mut expected = Some("original".into());
            let mut minutes = Some(5);
            times.apply(&mut [Shown {
                sequence,
                source: &mut source,
                expected: &mut expected,
                minutes: &mut minutes,
            }]);
            (source, expected, minutes)
        };
        use BusTimeSource::{CarriedForward, Position, Reported};
        assert_eq!(
            apply(30, CarriedForward),
            (Position, Some(instant(now)), Some(0))
        );
        for source in [Reported, BusTimeSource::None] {
            assert_eq!(
                apply(30, source),
                (source, Some("original".into()), Some(5))
            );
        }
        for sequence in [20, 40, 50] {
            assert_eq!(apply(sequence, CarriedForward).0, CarriedForward);
        }
        for (seconds, source) in [(-60, CarriedForward), (0, Position)] {
            let mut departure = (CarriedForward, Some(instant(now)), Some(5));
            let mut arrival = (
                Reported,
                Some(instant(now + Duration::seconds(seconds))),
                Some(1),
            );
            times.apply(&mut [
                Shown {
                    sequence: 30,
                    source: &mut departure.0,
                    expected: &mut departure.1,
                    minutes: &mut departure.2,
                },
                Shown {
                    sequence: 60,
                    source: &mut arrival.0,
                    expected: &mut arrival.1,
                    minutes: &mut arrival.2,
                },
            ]);
            assert_eq!(departure.0, source);
        }
        let turn = Line::new(&[(53.0, -6.0), (53.02, -6.0), (53.0, -6.0)]).unwrap();
        let mut at_turn = vehicle;
        at_turn.latitude = 53.0199;
        let times = schedule.times(&turn, &rule, &at_turn, now).unwrap();
        assert!(!times.0.contains_key(&30));
        rows.swap(1, 2);
        assert!(Schedule::build(&rows, &line, &rule).is_none());
        at_turn.latitude = 53.015;
        let overlap = Line::new(&[(53.0, -6.0), (53.05, -6.0), (53.0, -6.0)]).unwrap();
        assert!(schedule.times(&overlap, &rule, &at_turn, now).is_none());
    }

    #[test]
    fn position_limits_include_both_age_boundaries_and_exclude_holidays() {
        let now = Utc.with_ymd_and_hms(2027, 1, 7, 10, 0, 0).unwrap();
        let age = |s| now - Duration::seconds(s);
        assert!(fresh(age(140), age(170), now));
        assert!(!fresh(age(140), age(171), now));
        assert!(!fresh(age(141), age(171), now));
        assert!(!fresh(age(1), now, now));
        assert!(enabled(now.date_naive()));
        for day in [
            "2026-12-21",
            "2027-01-06",
            "2027-01-09",
            "2027-02-01",
            "2027-03-17",
            "2027-03-18",
        ] {
            assert!(!enabled(day.parse().unwrap()), "{day}");
        }
        assert_eq!(RULES.values().map(|r| r.bands.len()).sum::<usize>(), 198);
        assert_eq!(
            [-301, -300, 0, 1, 300, 301, 600, 601, 1200, 1201, 1800].map(|s| band(s).unwrap()),
            ['6', '5', '5', '0', '0', '1', '1', '2', '2', '3', '3']
        );
    }
}
