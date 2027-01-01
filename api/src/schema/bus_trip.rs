use std::{collections::HashSet, sync::Arc};

use async_graphql::{ComplexObject, Context, Enum, Error, Object, Result, SimpleObject};
use chrono::{DateTime, Duration, NaiveDate, SecondsFormat, Utc};
use serde::Deserialize;
use sqlx::{types::Json, FromRow, PgPool};

use super::bus::validate_identifier;
use crate::state::QueryCache;
use detail::BusTripStops;

mod detail;
mod one_change;
pub(crate) mod position;
mod projection;

#[derive(Default)]
pub struct BusTripQuery;

#[derive(SimpleObject)]
struct BusTrip {
    from: TripStop,
    to: TripStop,
    #[graphql(complexity = "child_complexity * 12")]
    buses: Vec<TripBus>,
    #[graphql(complexity = "child_complexity * 3")]
    changes: Vec<one_change::BusConnection>,
    has_timetable: bool,
    timetable_updated_at: Option<String>,
    live_updated_at: Option<String>,
    live_stale: bool,
}

#[derive(Clone, SimpleObject)]
struct TripStop {
    stop_id: String,
    name: String,
}

#[derive(Clone, SimpleObject)]
#[graphql(complex)]
struct TripBus {
    #[graphql(skip)]
    route: position::Route,
    #[graphql(skip)]
    boarding: i32,
    #[graphql(skip)]
    alighting: i32,
    trip_id: String,
    service_date: String,
    route_short_name: Option<String>,
    headsign: Option<String>,
    operator_name: Option<String>,
    origin: Option<String>,
    destination: Option<String>,
    operator_has_live: bool,
    state: TripBusState,
    scheduled_departure: String,
    expected_departure: Option<String>,
    departure_delay_minutes: Option<i32>,
    #[graphql(skip)]
    departure_source: BusTimeSource,
    scheduled_arrival: String,
    expected_arrival: Option<String>,
    arrival_delay_minutes: Option<i32>,
    #[graphql(skip)]
    arrival_source: BusTimeSource,
    last_seen_at: Option<String>,
    tracked: bool,
}

#[ComplexObject]
impl TripBus {
    async fn departure_source(&self, #[graphql(default)] position: bool) -> BusTimeSource {
        self.departure_source.known_to(position)
    }

    async fn arrival_source(&self, #[graphql(default)] position: bool) -> BusTimeSource {
        self.arrival_source.known_to(position)
    }
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum TripBusState {
    Scheduled,
    Live,
    Cancelled,
}

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
enum BusTimeSource {
    Reported,
    CarriedForward,
    Position,
    None,
}

impl BusTimeSource {
    /// Apps from before `POSITION` reject the whole answer if they see it, so clients ask for it.
    fn known_to(self, position: bool) -> Self {
        match self {
            Self::Position if !position => Self::CarriedForward,
            source => source,
        }
    }
}

#[derive(FromRow)]
struct Stops {
    version: i64,
    day: NaiveDate,
    has_timetable: bool,
    imported_at: Option<DateTime<Utc>>,
    from_name: String,
    to_name: String,
    live_updated_at: Option<DateTime<Utc>>,
}

#[derive(FromRow)]
struct Run {
    #[sqlx(flatten)]
    route: position::Route,
    trip_id: String,
    service_date: NaiveDate,
    route_short_name: Option<String>,
    headsign: Option<String>,
    operator_name: Option<String>,
    origin: Option<String>,
    destination: Option<String>,
    boarding: i32,
    alighting: i32,
    departure: DateTime<Utc>,
    arrival: DateTime<Utc>,
    last_seen_at: Option<DateTime<Utc>>,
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

async fn live_operators(ctx: &Context<'_>) -> Result<Arc<HashSet<String>>> {
    let pool = ctx.data::<PgPool>()?;
    ctx.data::<QueryCache>()?
        .live_bus_operators
        .try_get_with((), async {
            let names = sqlx::query_scalar::<_, String>(include_str!("bus_trip/operators.sql"))
                .bind(Utc::now() - Duration::days(7))
                .persistent(false)
                .fetch_all(pool)
                .await?;
            Ok::<_, sqlx::Error>(Arc::new(names.into_iter().collect()))
        })
        .await
        .map_err(|error| Error::new(error.to_string()))
}

fn live_stale(updated: Option<DateTime<Utc>>, now: DateTime<Utc>) -> bool {
    updated.is_none_or(|at| at > now || now - at >= Duration::minutes(4))
}

fn bus_state(cancelled: bool, seen: Option<DateTime<Utc>>) -> TripBusState {
    if cancelled {
        TripBusState::Cancelled
    } else if seen.is_some() {
        TripBusState::Live
    } else {
        TripBusState::Scheduled
    }
}

impl Run {
    fn bus(self, after: DateTime<Utc>, operators: &HashSet<String>) -> Option<TripBus> {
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
            route: self.route,
            boarding: self.boarding,
            alighting: self.alighting,
            trip_id: self.trip_id,
            service_date: self.service_date.to_string(),
            route_short_name: self.route_short_name,
            headsign: self.headsign,
            origin: self.origin,
            destination: self.destination,
            operator_has_live: self
                .operator_name
                .as_ref()
                .is_some_and(|name| operators.contains(name)),
            operator_name: self.operator_name,
            state: bus_state(self.cancelled, self.last_seen_at),
            scheduled_departure: instant(self.departure),
            expected_departure: departure.expected.map(instant),
            departure_delay_minutes: departure.minutes,
            departure_source: departure.source,
            scheduled_arrival: instant(self.arrival),
            expected_arrival: arrival.expected.map(instant),
            arrival_delay_minutes: arrival.minutes,
            arrival_source: arrival.source,
            last_seen_at: self.last_seen_at.map(instant),
            tracked: false,
        })
    }
}

async fn apply_positions(
    ctx: &Context<'_>,
    version: i64,
    now: DateTime<Utc>,
    stale: bool,
    buses: &mut [TripBus],
) -> Result<()> {
    if !stale {
        let today = now.date_naive().to_string();
        let requests = buses
            .iter()
            .filter(|b| {
                b.service_date == today
                    && b.state == TripBusState::Live
                    && (b.departure_source == BusTimeSource::CarriedForward
                        || b.arrival_source == BusTimeSource::CarriedForward)
            })
            .filter_map(|b| b.route.request(&b.trip_id, b.route_short_name.as_deref()));
        let times = position::load(ctx, version, now, requests).await?;
        for bus in buses.iter_mut().filter(|b| b.service_date == today) {
            if let Some(t) = times.get(&bus.trip_id) {
                t.apply(&mut [
                    position::Shown {
                        sequence: bus.boarding,
                        source: &mut bus.departure_source,
                        expected: &mut bus.expected_departure,
                        minutes: &mut bus.departure_delay_minutes,
                    },
                    position::Shown {
                        sequence: bus.alighting,
                        source: &mut bus.arrival_source,
                        expected: &mut bus.expected_arrival,
                        minutes: &mut bus.arrival_delay_minutes,
                    },
                ]);
            }
        }
    }
    Ok(())
}

#[Object]
impl BusTripQuery {
    #[graphql(complexity = "100 + child_complexity * 12")]
    async fn bus_trip_stops(
        &self,
        ctx: &Context<'_>,
        trip_id: String,
        service_date: String,
        to: Option<String>,
    ) -> Result<Option<BusTripStops>> {
        let trip = validate_identifier(trip_id, "tripId")?;
        let day = NaiveDate::parse_from_str(&service_date, "%Y-%m-%d")
            .ok()
            .filter(|d| d.to_string() == service_date)
            .ok_or_else(|| Error::new("serviceDate must be YYYY-MM-DD"))?;
        let to = to.map(|id| validate_identifier(id, "to")).transpose()?;
        detail::load(ctx, trip, day, to.as_deref()).await
    }

    #[graphql(complexity = "100 + child_complexity")]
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
            .bind(after)
            .fetch_optional(pool)
            .await?
            .ok_or_else(|| Error::new("Unknown stop ID"))?;
        let limit = limit.unwrap_or(6).clamp(1, 12);
        let one_change = stops.has_timetable
            && std::env::var("ONE_CHANGE_TRIPS_ENABLED").as_deref() == Ok("true");
        // a change is pointless if any direct bus does as well, including ones past the list
        let compared = if one_change { 60 } else { limit };
        let runs = sqlx::query_as::<_, Run>(concat!(
            include_str!("bus_trip/calls.sql"),
            include_str!("bus_trip/live.sql"),
            include_str!("bus_trip/direct.sql"),
            include_str!("bus_trip/select.sql"),
            include_str!("bus_trip/updates.sql")
        ))
        .bind(stops.version)
        .bind(&from)
        .bind(&to)
        .bind(after)
        .bind(stops.has_timetable)
        .bind(stops.day)
        .bind(i64::from(compared))
        .persistent(false)
        .fetch_all(pool);
        let (runs, operators) = tokio::join!(runs, live_operators(ctx));
        let operators = operators?;
        let mut buses: Vec<_> = runs?
            .into_iter()
            .filter_map(|run| run.bus(after, &operators))
            .collect();
        buses.sort_by(|a, b| {
            (&a.scheduled_departure, &a.trip_id).cmp(&(&b.scheduled_departure, &b.trip_id))
        });
        let mut seen = HashSet::new();
        buses.retain(|bus| seen.insert((bus.trip_id.clone(), bus.service_date.clone())));
        buses.truncate(compared as usize);
        let stale = live_stale(stops.live_updated_at, now);
        apply_positions(ctx, stops.version, now, stale, &mut buses).await?;
        let changes = if one_change {
            one_change::load(ctx, &stops, &from, &to, after, now, &operators, &buses).await?
        } else {
            Vec::new()
        };
        buses.truncate(limit as usize);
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
            changes,
            has_timetable: stops.has_timetable,
            timetable_updated_at: stops.imported_at.map(instant),
            live_updated_at: stops.live_updated_at.map(instant),
            live_stale: stale,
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

    #[tokio::test]
    async fn older_apps_never_see_a_source_they_reject() {
        let time = "2026-12-25T00:04:00Z".to_owned();
        let bus = TripBus {
            route: position::Route {
                agency_id: None,
                shape_id: None,
            },
            boarding: 1,
            alighting: 2,
            trip_id: "t".into(),
            service_date: "2026-12-24".into(),
            route_short_name: None,
            headsign: None,
            operator_name: None,
            origin: None,
            destination: None,
            operator_has_live: true,
            state: TripBusState::Live,
            scheduled_departure: time.clone(),
            expected_departure: Some(time.clone()),
            departure_delay_minutes: Some(0),
            departure_source: BusTimeSource::Position,
            scheduled_arrival: time.clone(),
            expected_arrival: Some(time),
            arrival_delay_minutes: Some(0),
            arrival_source: BusTimeSource::None,
            last_seen_at: None,
            tracked: true,
        };
        let schema = async_graphql::Schema::new(
            bus,
            async_graphql::EmptyMutation,
            async_graphql::EmptySubscription,
        );
        let answer = schema
            .execute("{ departureSource arrivalSource asked: departureSource(position: true) }")
            .await;
        assert_eq!(
            answer.data.to_string(),
            r#"{departureSource: CARRIED_FORWARD, arrivalSource: NONE, asked: POSITION}"#
        );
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
            route: position::Route {
                agency_id: None,
                shape_id: None,
            },
            trip_id: "night".into(),
            service_date: departure.date_naive().pred_opt().unwrap(),
            route_short_name: None,
            headsign: None,
            operator_name: None,
            origin: None,
            destination: None,
            boarding: 3,
            alighting: 9,
            departure,
            arrival: departure + Duration::minutes(20),
            last_seen_at: Some(departure),
            cancelled,
            updates: Json(vec![update(1, "SCHEDULED", None, Some(151))]),
        };
        let after = departure + Duration::minutes(2);
        let operators = HashSet::new();
        let bus = run(false).bus(after, &operators).unwrap();
        assert_eq!(bus.service_date, "2026-12-24");
        assert_eq!(bus.departure_source, BusTimeSource::CarriedForward);
        assert_eq!(bus.departure_delay_minutes, Some(3));
        assert_eq!(
            bus.expected_arrival.as_deref(),
            Some("2026-12-25T00:24:31Z")
        );
        assert!(run(true).bus(after, &operators).is_none());
        let cancelled = run(true).bus(departure, &operators).unwrap();
        assert_eq!(cancelled.state, TripBusState::Cancelled);
        assert_eq!(cancelled.arrival_source, BusTimeSource::None);
        assert_eq!(cancelled.expected_departure, None);

        let scheduled = Run {
            last_seen_at: None,
            updates: Json(Vec::new()),
            operator_name: Some("Bus Éireann".into()),
            ..run(false)
        }
        .bus(departure, &HashSet::from(["Bus Éireann".into()]))
        .unwrap();
        assert_eq!(scheduled.state, TripBusState::Scheduled);
        assert!(scheduled.operator_has_live);
        assert_eq!(scheduled.departure_source, BusTimeSource::None);
        assert_eq!(scheduled.expected_departure, None);
        assert_eq!(scheduled.arrival_delay_minutes, None);
        assert_eq!(scheduled.last_seen_at, None);
    }
}
