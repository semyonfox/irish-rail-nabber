use async_graphql::{Context, Enum, Error, Object, Result, SimpleObject};
use chrono::{DateTime, Duration, NaiveDate, SecondsFormat, Utc};
use serde::Deserialize;
use sqlx::{types::Json, FromRow, PgPool};

use super::bus::validate_identifier;

#[derive(Default)]
pub struct BusTripQuery;

#[derive(SimpleObject)]
struct BusTrip {
    from: TripStop,
    to: TripStop,
    buses: Vec<TripBus>,
    has_timetable: bool,
    timetable_updated_at: Option<String>,
    live_updated_at: Option<String>,
    live_stale: bool,
}

#[derive(SimpleObject)]
struct TripStop {
    stop_id: String,
    name: String,
}

#[derive(SimpleObject)]
struct TripBus {
    trip_id: String,
    service_date: String,
    route_short_name: Option<String>,
    headsign: Option<String>,
    origin: Option<String>,
    destination: Option<String>,
    state: TripBusState,
    scheduled_departure: String,
    expected_departure: Option<String>,
    departure_delay_minutes: Option<i32>,
    departure_source: BusTimeSource,
    scheduled_arrival: String,
    expected_arrival: Option<String>,
    arrival_delay_minutes: Option<i32>,
    arrival_source: BusTimeSource,
    last_seen_at: String,
    tracked: bool,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum TripBusState {
    Live,
    Cancelled,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum BusTimeSource {
    Reported,
    CarriedForward,
    None,
}

#[derive(FromRow)]
struct Stops {
    version: i64,
    imported_at: Option<DateTime<Utc>>,
    from_name: String,
    to_name: String,
    live_updated_at: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
struct Run {
    trip_id: String,
    service_date: NaiveDate,
    route_short_name: Option<String>,
    headsign: Option<String>,
    origin: Option<String>,
    destination: Option<String>,
    boarding: i32,
    alighting: i32,
    departure: DateTime<Utc>,
    arrival: DateTime<Utc>,
    last_seen_at: DateTime<Utc>,
    cancelled: bool,
    updates: Json<Vec<Update>>,
}

#[derive(Deserialize)]
struct Update {
    sequence: i32,
    relationship: Option<String>,
    arrival: Option<i64>,
    departure: Option<i64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Estimate {
    Skipped,
    Unknown,
    Reported(i64),
    Carried(i64),
}

const EARLIEST_CREDIBLE_DELAY: i64 = -3600;

fn estimate(updates_desc: &[Update], sequence: i32, boarding: bool) -> Estimate {
    for update in updates_desc.iter().filter(|u| u.sequence <= sequence) {
        let here = update.sequence == sequence;
        match update.relationship.as_deref() {
            Some("SKIPPED") if here => return Estimate::Skipped,
            Some("SKIPPED") => continue,
            Some("SCHEDULED") | None => {}
            _ => return Estimate::Unknown,
        }
        let credible = |delay: Option<i64>| delay.filter(|s| *s >= EARLIEST_CREDIBLE_DELAY);
        let (arrival, departure) = (credible(update.arrival), credible(update.departure));
        let delay = if here && !boarding {
            arrival.or(departure)
        } else {
            departure.or(arrival)
        };
        return match delay {
            Some(seconds) if here => Estimate::Reported(seconds),
            Some(seconds) => Estimate::Carried(seconds),
            None => Estimate::Unknown,
        };
    }
    Estimate::Unknown
}

struct Call {
    expected: Option<DateTime<Utc>>,
    minutes: Option<i32>,
    source: BusTimeSource,
}

fn call(scheduled: DateTime<Utc>, estimate: Estimate) -> Option<Call> {
    let (seconds, source) = match estimate {
        Estimate::Skipped => return None,
        Estimate::Unknown => (None, BusTimeSource::None),
        Estimate::Reported(s) => (Some(s), BusTimeSource::Reported),
        Estimate::Carried(s) => (Some(s), BusTimeSource::CarriedForward),
    };
    Some(Call {
        expected: seconds.map(|s| scheduled + Duration::seconds(s)),
        minutes: seconds.map(|s| (s as f64 / 60.0).round() as i32),
        source,
    })
}

fn instant(at: DateTime<Utc>) -> String {
    at.to_rfc3339_opts(SecondsFormat::Secs, true)
}

impl Run {
    fn bus(self, after: DateTime<Utc>) -> Option<TripBus> {
        let updates = if self.cancelled {
            &[][..]
        } else {
            &self.updates[..]
        };
        let departure = call(self.departure, estimate(updates, self.boarding, true))?;
        let arrival = call(self.arrival, estimate(updates, self.alighting, false))?;
        if self.departure < after && departure.expected.is_none_or(|at| at < after) {
            return None;
        }
        Some(TripBus {
            trip_id: self.trip_id,
            service_date: self.service_date.to_string(),
            route_short_name: self.route_short_name,
            headsign: self.headsign,
            origin: self.origin,
            destination: self.destination,
            state: if self.cancelled {
                TripBusState::Cancelled
            } else {
                TripBusState::Live
            },
            scheduled_departure: instant(self.departure),
            expected_departure: departure.expected.map(instant),
            departure_delay_minutes: departure.minutes,
            departure_source: departure.source,
            scheduled_arrival: instant(self.arrival),
            expected_arrival: arrival.expected.map(instant),
            arrival_delay_minutes: arrival.minutes,
            arrival_source: arrival.source,
            last_seen_at: instant(self.last_seen_at),
            tracked: false,
        })
    }
}

#[Object]
impl BusTripQuery {
    #[graphql(complexity = "100 + child_complexity * 12")]
    async fn bus_trip(
        &self,
        ctx: &Context<'_>,
        from_stop_id: String,
        to_stop_id: String,
        after: Option<String>,
        #[graphql(default_with = "Some(6)")] limit: Option<i32>,
    ) -> Result<BusTrip> {
        let from = validate_identifier(from_stop_id, "fromStopId")?;
        let to = validate_identifier(to_stop_id, "toStopId")?;
        if from == to {
            return Err(Error::new("Choose two different stops"));
        }
        let now = Utc::now();
        let after = after
            .map(|value| {
                DateTime::parse_from_rfc3339(&value)
                    .map(|date| date.with_timezone(&Utc))
                    .map_err(|_| Error::new("after must be an RFC 3339 instant"))
            })
            .transpose()?
            .unwrap_or(now - Duration::minutes(10));
        let pool = ctx.data::<PgPool>()?;
        let stops = sqlx::query_as::<_, Stops>(include_str!("bus_trip/stops.sql"))
            .bind(&from)
            .bind(&to)
            .fetch_optional(pool)
            .await?
            .ok_or_else(|| Error::new("Unknown stop ID"))?;
        let runs = sqlx::query_as::<_, Run>(include_str!("bus_trip/direct.sql"))
            .bind(stops.version)
            .bind(&from)
            .bind(&to)
            .persistent(false)
            .fetch_all(pool)
            .await?;
        let mut buses: Vec<_> = runs.into_iter().filter_map(|run| run.bus(after)).collect();
        buses.sort_by(|a, b| a.scheduled_departure.cmp(&b.scheduled_departure));
        buses.truncate(limit.unwrap_or(6).clamp(1, 12) as usize);
        Ok(BusTrip {
            from: TripStop {
                stop_id: from,
                name: stops.from_name,
            },
            to: TripStop {
                stop_id: to,
                name: stops.to_name,
            },
            buses,
            has_timetable: false,
            timetable_updated_at: stops.imported_at.map(instant),
            live_updated_at: stops.live_updated_at.map(instant),
            live_stale: stops
                .live_updated_at
                .is_none_or(|at| at > now || now - at >= Duration::minutes(4)),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn update(
        sequence: i32,
        relationship: &str,
        arrival: Option<i64>,
        departure: Option<i64>,
    ) -> Update {
        Update {
            sequence,
            relationship: Some(relationship.into()),
            arrival,
            departure,
        }
    }

    #[test]
    fn carries_departure_across_a_skip_until_no_data_or_a_new_report() {
        let updates = [
            update(10, "SCHEDULED", Some(0), None),
            update(7, "NO_DATA", None, None),
            update(4, "SKIPPED", None, None),
            update(2, "SCHEDULED", Some(-60), Some(150)),
        ];
        assert_eq!(estimate(&updates, 1, true), Estimate::Unknown);
        assert_eq!(estimate(&updates, 2, false), Estimate::Reported(-60));
        assert_eq!(estimate(&updates, 2, true), Estimate::Reported(150));
        assert_eq!(estimate(&updates, 4, true), Estimate::Skipped);
        assert_eq!(estimate(&updates, 6, false), Estimate::Carried(150));
        assert_eq!(estimate(&updates, 7, false), Estimate::Unknown);
        assert_eq!(estimate(&updates, 9, true), Estimate::Unknown);
        assert_eq!(estimate(&updates, 11, false), Estimate::Carried(0));

        let impossible = [
            update(5, "SCHEDULED", Some(-9400), Some(-9400)),
            update(2, "SCHEDULED", None, Some(60)),
        ];
        assert_eq!(estimate(&impossible, 5, false), Estimate::Unknown);
        assert_eq!(estimate(&impossible, 6, false), Estimate::Unknown);
    }

    #[test]
    fn late_bus_remains_visible_but_a_cancellation_has_no_live_times() {
        let departure = DateTime::parse_from_rfc3339("2026-12-25T00:02:00Z")
            .unwrap()
            .to_utc();
        let run = |cancelled| Run {
            trip_id: "night".into(),
            service_date: departure.date_naive().pred_opt().unwrap(),
            route_short_name: None,
            headsign: None,
            origin: None,
            destination: None,
            boarding: 3,
            alighting: 9,
            departure,
            arrival: departure + Duration::minutes(20),
            last_seen_at: departure,
            cancelled,
            updates: Json(vec![update(1, "SCHEDULED", None, Some(151))]),
        };
        let after = departure + Duration::minutes(2);
        let bus = run(false).bus(after).unwrap();
        assert_eq!(bus.service_date, "2026-12-24");
        assert_eq!(bus.departure_source, BusTimeSource::CarriedForward);
        assert_eq!(bus.departure_delay_minutes, Some(3));
        assert_eq!(
            bus.expected_arrival.as_deref(),
            Some("2026-12-25T00:24:31Z")
        );
        assert!(run(true).bus(after).is_none());
        let cancelled = run(true).bus(departure).unwrap();
        assert_eq!(cancelled.state, TripBusState::Cancelled);
        assert_eq!(cancelled.arrival_source, BusTimeSource::None);
        assert_eq!(cancelled.expected_departure, None);
    }
}
