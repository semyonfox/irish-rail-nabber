use super::*;

#[derive(SimpleObject)]
pub(super) struct BusTripStops {
    trip_id: String,
    service_date: String,
    route_short_name: Option<String>,
    headsign: Option<String>,
    operator_name: Option<String>,
    operator_has_live: bool,
    state: TripBusState,
    last_seen_at: Option<String>,
    live_stale: bool,
    stops: Vec<BusTripStop>,
}

#[derive(SimpleObject)]
struct BusTripStop {
    sequence: i32,
    stop_id: String,
    name: String,
    scheduled: String,
    expected: Option<String>,
    delay_minutes: Option<i32>,
    source: BusTimeSource,
    skipped: bool,
    change_minutes: Option<i32>,
}

#[derive(FromRow)]
struct Detail {
    route_short_name: Option<String>,
    headsign: Option<String>,
    operator_name: Option<String>,
    base: DateTime<Utc>,
    last_seen_at: Option<DateTime<Utc>>,
    live_updated_at: Option<DateTime<Utc>>,
    cancelled: bool,
    stops: Json<Vec<Stop>>,
    updates: Json<Vec<Update>>,
}

#[derive(Deserialize)]
struct Stop {
    sequence: i32,
    stop_id: String,
    name: String,
    seconds: i64,
}

fn stop_list(base: DateTime<Utc>, stops: Vec<Stop>, updates: &[Update]) -> Vec<BusTripStop> {
    let mut previous = None;
    stops
        .into_iter()
        .map(|stop| {
            let scheduled = base + Duration::seconds(stop.seconds);
            let prediction = call(scheduled, estimate(updates, stop.sequence));
            let skipped = prediction.is_none();
            let time = prediction.unwrap_or(Call {
                expected: None,
                minutes: None,
                source: BusTimeSource::None,
            });
            let change_minutes = match (time.source, time.minutes) {
                (BusTimeSource::Reported, Some(delay)) => {
                    previous.replace(delay).map(|p| delay - p)
                }
                _ => None,
            };
            BusTripStop {
                sequence: stop.sequence,
                stop_id: stop.stop_id,
                name: stop.name,
                scheduled: instant(scheduled),
                expected: time.expected.map(instant),
                delay_minutes: time.minutes,
                source: time.source,
                skipped,
                change_minutes,
            }
        })
        .collect()
}

pub(super) async fn load(
    ctx: &Context<'_>,
    trip_id: String,
    day: NaiveDate,
) -> Result<Option<BusTripStops>> {
    let pool = ctx.data::<PgPool>()?;
    let Some(version) = sqlx::query_scalar::<_, i64>(
        "SELECT id FROM transit_feed_versions WHERE source = 'nta_gtfs' AND is_active",
    )
    .fetch_optional(pool)
    .await?
    else {
        return Ok(None);
    };
    let Some(run) = sqlx::query_as::<_, Detail>(concat!(
        "WITH calls AS (SELECT $2::text AS trip_id), ",
        include_str!("live.sql"),
        include_str!("detail.sql"),
        include_str!("updates.sql")
    ))
    .bind(version)
    .bind(&trip_id)
    .bind(day)
    .persistent(false)
    .fetch_optional(pool)
    .await?
    else {
        return Ok(None);
    };
    let operators = live_operators(ctx).await?;
    Ok(Some(BusTripStops {
        trip_id,
        service_date: day.to_string(),
        route_short_name: run.route_short_name,
        headsign: run.headsign,
        operator_has_live: run
            .operator_name
            .as_ref()
            .is_some_and(|name| operators.contains(name)),
        operator_name: run.operator_name,
        state: bus_state(run.cancelled, run.last_seen_at),
        last_seen_at: run.last_seen_at.map(instant),
        live_stale: live_stale(run.live_updated_at, Utc::now()),
        stops: stop_list(run.base, run.stops.0, &run.updates),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_reports_change_the_delay_and_skipped_stops_stay_visible() {
        let stops = (1..=5)
            .map(|sequence| Stop {
                sequence,
                seconds: i64::from(sequence) * 60,
                name: sequence.to_string(),
                stop_id: sequence.to_string(),
            })
            .collect();
        let updates = [
            Update {
                sequence: 5,
                relationship: None,
                arrival: Some(60),
                departure: None,
            },
            Update {
                sequence: 4,
                relationship: Some("NO_DATA".into()),
                arrival: None,
                departure: None,
            },
            Update {
                sequence: 2,
                relationship: Some("SKIPPED".into()),
                arrival: None,
                departure: None,
            },
            Update {
                sequence: 1,
                relationship: None,
                arrival: Some(60),
                departure: Some(180),
            },
        ];
        let list = stop_list(DateTime::UNIX_EPOCH, stops, &updates);
        assert!(list[1].skipped);
        assert_eq!(list[1].expected, None);
        assert_eq!(list[2].source, BusTimeSource::CarriedForward);
        assert_eq!(list[2].delay_minutes, Some(3));
        assert_eq!(list[3].source, BusTimeSource::None);
        assert_eq!(
            list.iter().map(|s| s.change_minutes).collect::<Vec<_>>(),
            [None, None, None, None, Some(-2)]
        );
    }
}
