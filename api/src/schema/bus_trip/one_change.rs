use std::collections::HashMap;

use super::*;

#[derive(Clone, Copy, Debug, Enum, Eq, PartialEq)]
pub(super) enum ChangeState {
    Fine,
    Tight,
    Missed,
    NotKnown,
}

#[derive(SimpleObject)]
pub(super) struct BusConnection {
    first: TripBus,
    second: TripBus,
    off: TripStop,
    on: TripStop,
    walking_metres: i32,
    change_seconds: i32,
    spare_seconds: i32,
    state: ChangeState,
    reason: String,
}

#[derive(FromRow)]
struct Path {
    first_trip: String,
    first_day: NaiveDate,
    first_boarding: i32,
    first_alighting: i32,
    first_departure: DateTime<Utc>,
    first_arrival: DateTime<Utc>,
    second_trip: String,
    second_day: NaiveDate,
    second_boarding: i32,
    second_alighting: i32,
    second_departure: DateTime<Utc>,
    second_arrival: DateTime<Utc>,
    off_id: String,
    on_id: String,
    off_name: String,
    on_name: String,
    walking_metres: i32,
    change_seconds: i32,
}

fn shown(
    scheduled: &str,
    expected: Option<&str>,
    source: BusTimeSource,
    fresh: bool,
) -> DateTime<Utc> {
    let value = if fresh && source != BusTimeSource::None {
        expected.unwrap_or(scheduled)
    } else {
        scheduled
    };
    // these strings are produced by instant(), never by the client
    value.parse().expect("internal trip instant")
}

/// `gap` runs from one bus arriving to the next leaving, `walk` is the walk alone, and
/// `allowed` adds the two minutes we leave for getting off and finding the stop.
fn change_state(
    gap: i64,
    walk: i64,
    allowed: i64,
    known: bool,
    carried: bool,
) -> (ChangeState, &'static str) {
    if !known {
        (
            ChangeState::NotKnown,
            "By the timetable. Live times are missing or out of date.",
        )
    } else if gap < walk {
        (
            ChangeState::Missed,
            "The second bus leaves before you could reach it, by the times shown.",
        )
    } else if gap < allowed {
        (
            ChangeState::Tight,
            "Less time than we allow for the change, by the times shown.",
        )
    } else if gap - allowed < 420 {
        (
            ChangeState::Tight,
            "Under 7 minutes to spare after changing, by the times shown.",
        )
    } else if carried {
        (
            ChangeState::NotKnown,
            "One time is an estimate from an earlier stop, so we can't be sure.",
        )
    } else {
        (
            ChangeState::Fine,
            "Enough time to change, by the live times shown.",
        )
    }
}

impl ChangeState {
    fn rank(self) -> u8 {
        match self {
            Self::Fine => 0,
            Self::NotKnown => 1,
            Self::Tight => 2,
            Self::Missed => 3,
        }
    }
}

#[derive(Clone, Copy)]
struct Choice {
    state: ChangeState,
    departure: DateTime<Utc>,
    arrival: DateTime<Utc>,
}

impl Choice {
    fn beats(&self, other: &Self) -> bool {
        let better = (
            self.state.rank(),
            std::cmp::Reverse(self.departure),
            self.arrival,
        );
        let worse = (
            other.state.rank(),
            std::cmp::Reverse(other.departure),
            other.arrival,
        );
        better != worse && better.0 <= worse.0 && better.1 <= worse.1 && better.2 <= worse.2
    }
}

/// Drops journeys another one matches or beats on leaving, arriving and the change,
/// then puts missed changes last. One of the three places is kept for a missed change, so a
/// journey someone was counting on doesn't just disappear.
fn best(mut journeys: Vec<(Choice, BusConnection)>) -> Vec<BusConnection> {
    let choices: Vec<_> = journeys.iter().map(|(o, _)| *o).collect();
    journeys.retain(|(choice, _)| !choices.iter().any(|other| other.beats(choice)));
    journeys.sort_by_key(|(o, _)| (o.state == ChangeState::Missed, o.departure, o.arrival));
    journeys.dedup_by_key(|(o, _)| (o.departure, o.arrival, o.state));
    let missed = journeys.partition_point(|(o, _)| o.state != ChangeState::Missed);
    if missed < journeys.len() {
        journeys.drain(missed.min(2)..missed);
    }
    journeys.truncate(3);
    journeys.into_iter().map(|(_, journey)| journey).collect()
}

type Key = (String, String, i32, i32);

fn key(bus: &TripBus) -> Key {
    (
        bus.trip_id.clone(),
        bus.service_date.clone(),
        bus.boarding,
        bus.alighting,
    )
}

pub(super) async fn load(
    ctx: &Context<'_>,
    stops: &Stops,
    from: &str,
    to: &str,
    after: DateTime<Utc>,
    now: DateTime<Utc>,
    operators: &HashSet<String>,
    direct: &[TripBus],
) -> Result<Vec<BusConnection>> {
    let pool = ctx.data::<PgPool>()?;
    let paths = sqlx::query_as::<_, Path>(include_str!("connections.sql"))
        .bind(stops.version)
        .bind(from)
        .bind(to)
        .bind(after)
        .bind(stops.day)
        .persistent(false)
        .fetch_all(pool)
        .await?;
    if paths.is_empty() {
        return Ok(vec![]);
    }
    let mut legs = HashMap::new();
    for path in &paths {
        for (trip, day, boarding, alighting, departure, arrival) in [
            (
                &path.first_trip,
                path.first_day,
                path.first_boarding,
                path.first_alighting,
                path.first_departure,
                path.first_arrival,
            ),
            (
                &path.second_trip,
                path.second_day,
                path.second_boarding,
                path.second_alighting,
                path.second_departure,
                path.second_arrival,
            ),
        ] {
            legs.insert(
                (trip.clone(), day.to_string(), boarding, alighting),
                serde_json::json!({
                    "trip_id": trip, "service_date": day, "boarding": boarding,
                    "alighting": alighting, "departure": departure, "arrival": arrival,
                }),
            );
        }
    }
    let runs = sqlx::query_as::<_, Run>(concat!(
        include_str!("connection_runs.sql"),
        include_str!("live.sql"),
        include_str!("connection_live.sql"),
        include_str!("select.sql"),
        include_str!("updates.sql")
    ))
    .bind(stops.version)
    .bind(Json(legs.into_values().collect::<Vec<_>>()))
    .persistent(false)
    .fetch_all(pool)
    .await?;
    let mut buses: Vec<_> = runs
        .into_iter()
        // the second leg may have already left its origin, but not the change stop
        .filter_map(|run| run.bus(after, operators))
        .collect();
    apply_positions(
        ctx,
        stops.version,
        now,
        live_stale(stops.live_updated_at, now),
        &mut buses,
    )
    .await?;
    let buses: HashMap<_, _> = buses.into_iter().map(|bus| (key(&bus), bus)).collect();
    let feed_fresh = !live_stale(stops.live_updated_at, now);
    let mut journeys = vec![];
    for path in paths {
        let Some(first) = buses.get(&(
            path.first_trip,
            path.first_day.to_string(),
            path.first_boarding,
            path.first_alighting,
        )) else {
            continue;
        };
        let Some(second) = buses.get(&(
            path.second_trip,
            path.second_day.to_string(),
            path.second_boarding,
            path.second_alighting,
        )) else {
            continue;
        };
        if first.state == TripBusState::Cancelled || second.state == TripBusState::Cancelled {
            continue;
        }
        let fresh = |bus: &TripBus| {
            feed_fresh
                && bus.state == TripBusState::Live
                && bus
                    .scheduled_departure
                    .parse::<DateTime<Utc>>()
                    .is_ok_and(|at| at - now <= Duration::minutes(45))
                && bus
                    .last_seen_at
                    .as_deref()
                    .and_then(|at| at.parse().ok())
                    .is_some_and(|at| !live_stale(Some(at), now))
        };
        let first_fresh = fresh(first);
        let second_fresh = fresh(second);
        let departure = shown(
            &first.scheduled_departure,
            first.expected_departure.as_deref(),
            first.departure_source,
            first_fresh,
        );
        if departure < now {
            continue;
        }
        let arrival = shown(
            &first.scheduled_arrival,
            first.expected_arrival.as_deref(),
            first.arrival_source,
            first_fresh,
        );
        let onward = shown(
            &second.scheduled_departure,
            second.expected_departure.as_deref(),
            second.departure_source,
            second_fresh,
        );
        let final_arrival = shown(
            &second.scheduled_arrival,
            second.expected_arrival.as_deref(),
            second.arrival_source,
            second_fresh,
        );
        if onward - arrival > Duration::minutes(60) {
            continue;
        }
        let dominated = direct
            .iter()
            .filter(|bus| bus.state != TripBusState::Cancelled)
            .any(|bus| {
                let fresh = fresh(bus);
                shown(
                    &bus.scheduled_departure,
                    bus.expected_departure.as_deref(),
                    bus.departure_source,
                    fresh,
                ) >= departure
                    && shown(
                        &bus.scheduled_arrival,
                        bus.expected_arrival.as_deref(),
                        bus.arrival_source,
                        fresh,
                    ) <= final_arrival
            });
        if dominated {
            continue;
        }
        let spare = (onward - arrival).num_seconds() - i64::from(path.change_seconds);
        let usable = |bus: &TripBus, arrival: bool| {
            let (source, delay) = if arrival {
                (bus.arrival_source, bus.arrival_delay_minutes)
            } else {
                (bus.departure_source, bus.departure_delay_minutes)
            };
            source != BusTimeSource::None
                && delay.is_some_and(|delay| {
                    delay != 0 || bus.tracked || source == BusTimeSource::Position
                })
        };
        let known = first_fresh && second_fresh && usable(first, true) && usable(second, false);
        let carried = first.arrival_source == BusTimeSource::CarriedForward
            || second.departure_source == BusTimeSource::CarriedForward;
        let allowed = i64::from(path.change_seconds);
        let (state, reason) = change_state(
            (onward - arrival).num_seconds(),
            i64::from(path.walking_metres),
            allowed,
            known,
            carried,
        );
        journeys.push((
            Choice {
                state,
                departure,
                arrival: final_arrival,
            },
            BusConnection {
                first: first.clone(),
                second: second.clone(),
                off: TripStop {
                    stop_id: path.off_id,
                    name: path.off_name,
                },
                on: TripStop {
                    stop_id: path.on_id,
                    name: path.on_name,
                },
                walking_metres: path.walking_metres,
                change_seconds: path.change_seconds,
                spare_seconds: spare.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32,
                state,
                reason: reason.into(),
            },
        ));
    }
    Ok(best(journeys))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_change_never_gets_more_certainty_than_its_reports() {
        let state = |gap, known, carried| change_state(gap, 100, 220, known, carried).0;
        assert_eq!(state(640, true, false), ChangeState::Fine);
        assert_eq!(state(639, true, false), ChangeState::Tight);
        assert_eq!(state(100, true, false), ChangeState::Tight);
        assert_eq!(state(99, true, false), ChangeState::Missed);
        assert_eq!(state(820, false, false), ChangeState::NotKnown);
        assert_eq!(state(-1, false, false), ChangeState::NotKnown);
        assert_eq!(state(820, true, true), ChangeState::NotKnown);
        assert_eq!(state(280, true, true), ChangeState::Tight);
    }

    #[test]
    fn a_riskier_change_never_hides_a_safer_one() {
        let at = |minutes| DateTime::UNIX_EPOCH + Duration::minutes(minutes);
        let choice = |state, leaves, arrives| Choice {
            state,
            departure: at(leaves),
            arrival: at(arrives),
        };
        let safe = choice(ChangeState::Fine, 0, 60);
        assert!(!choice(ChangeState::Tight, 5, 40).beats(&safe));
        assert!(safe.beats(&choice(ChangeState::Fine, 0, 70)));
        assert!(safe.beats(&choice(ChangeState::Tight, 0, 60)));
        assert!(!safe.beats(&safe));
    }
}
