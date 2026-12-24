# My trip

```graphql
query MyTrip($from: String!, $to: String!, $after: String, $limit: Int = 6, $arriveBy: String) {
  railTrip(from: $from, to: $to, after: $after, limit: $limit, arriveBy: $arriveBy) {
    from { code name }
    to { code name }
    hasTimetable
    timetableUpdatedAt
    liveUpdatedAt
    liveStale
    trains {
      trainCode trainDate origin destination state tracked
      scheduledDeparture expectedDeparture departureDelayMinutes
      scheduledArrival expectedArrival arrivalDelayMinutes
      lastLocation lastSeenAt
      arrivalRange { earliest likely latest runs }
      arriveBy { inTime runs basis }
      trouble { fromName toName trains lostMinutes until }
      usual { runs since dayKind within5 late6to10 over10 medianDelayMinutes }
    }
  }
}
```

This public query lists direct trains in scheduled departure order, including later
service dates. `after` takes an RFC 3339 instant and defaults to ten minutes ago.
A delayed departure can still qualify on its live time. Unknown codes and two codes
for the same station give an error. Valid stations with no direct trains return an
empty list. Results are cached for eight seconds.

Instants are UTC. Display them in Europe/Dublin. Show the date too, since the next
train may be several days away. `trainDate` is the service date, which can differ
from the calendar date after midnight.

`scheduledDeparture` and `scheduledArrival` show the public timetable. Each end uses
its latest Irish Rail report, with an actual time taking precedence over an estimate.
Delay minutes use Irish Rail's working schedule for that stop when available and
fall back to the public time. A train advertised for 08:00 and due to leave at its
working time of 08:02 has zero reported delay. Positive minutes mean late. Without
a live time the expected time and delay are null.

`tracked` is true once Irish Rail records an actual arrival or departure anywhere
on that train's journey for the service date, including timing points. Some trains
only report estimates that match the schedule. When `tracked` is false and there
is no reported delay, show “No delay reported”. States are `SCHEDULED`, `LIVE`,
`DEPARTED`, `ARRIVED` and `CANCELLED`. An NTA cancellation takes precedence.

If no timetable covers today, `hasTimetable` is false and only live trains with
both calls are available. `liveUpdatedAt` is the most recent successful board or
movement poll. `liveStale` is true if either source is stale or missing, or if a listed
cancellation hasn't been confirmed by NTA for four minutes. In that case
`liveUpdatedAt` goes back to when NTA last confirmed it. Times stay
visible during an outage.

`usual` counts the last 20 valid arrivals of that train code at the destination
over the preceding 60 days. The scheduled arrival must be within 15 minutes and
the service dates must match by `WEEKDAY`, `SATURDAY` or `SUNDAY`. Fewer than five
runs gives null. Historical delays use Irish Rail's working schedule. Early arrivals
count in `within5`, and the other buckets count delays over five through ten minutes
and over ten minutes respectively.

## Direct buses

`busTrip(fromStopId: String!, toStopId: String!, after: String, limit: Int = 6)`
returns direct buses in scheduled departure order. Limits are clamped to 1 to 12. The
default start is ten minutes ago. `hasTimetable` requires coverage from the
previous Dublin service day through six days after the start date. Otherwise
only `LIVE` and `CANCELLED` buses appear.

A `SCHEDULED` bus has no live report. Expected times, delays and `lastSeenAt`
are null. `operatorHasLive` means a route for that operator had delay samples
in the last seven days, cached for six hours. Silence does not confirm a
cancellation.

Departure and arrival can use different sources. `REPORTED` uses the NTA
forecast for that stop. `CARRIED_FORWARD` uses a delay from an earlier stop.
On selected routes, Traein can replace a carried delay with a `POSITION`
estimate calculated from the bus’s recent position on its route. Label it
“Worked out from its position”, even for zero minutes of delay with
`tracked` false. `NONE` leaves only the timetable.

`busTripStops(tripId: String!, serviceDate: String!, to: String)` takes the
service date from the bus row and returns null for an unknown run. Timed
stops appear in sequence, including skips. Pass the destination stop ID as
`to` to match `busTrip`. Each call there prefers the scheduled arrival and
arrival delay. Other calls prefer departure, as do all calls when `to` is
omitted. `changeMinutes` compares the displayed delay with the previous
`REPORTED` stop and is null on the first report and all other sources.
The same four sources apply to individual stops. None confirms an arrival.

## Will I make it?

`arriveBy` takes the RFC 3339 instant the passenger needs to reach the destination.
The API uses that exact date even when the deadline has passed. `inTime` counts
arrivals on or before it. The field is null without a deadline, for a cancelled
or arrived train, or when there are too few comparable runs.

- `USUAL` uses the same arrivals as `usual`. It applies their delays to this
  train's scheduled arrival and knows nothing about its progress today. Show
  today's delay and Irish Rail's current estimate alongside the count.
- `LIVE` uses the change in delay after the train's latest recorded passing.
  The count and `arrivalRange` use the same 30 to 60 runs of this train code
  between that station and the destination. With fewer than 30 runs, the range
  is null and the API returns a `USUAL` count if available.

`arrivalRange` works without a deadline. `likely` is the median. The outer times
aim to cover eight in ten recorded arrivals. A range appears only for a running
train at an eligible destination on a [service that passed the checks](scraper.md#arrival-ranges).
When the range is null, use Irish Rail's estimate if available. Stale live feeds
suppress the range and the LIVE count. A USUAL count can still be available.
Counts describe recorded journeys. They cannot account for missing observations
or guarantee a connection.

## Trouble ahead

`trouble` names the first stretch before your stop where at least two different
trains each lost five minutes more than usual in the past hour. We compare
consecutive booked stops, so an express and a stopping train can differ.
On selected single-track lines, two trains going the other way also count.
The usual change in delay is the median of at least 20 automatic observations
over the previous 28 days.

`lostMinutes` is the median extra time lost, rounded down. The warning expires
at `until` unless another report keeps it active. Before departure we check from
the first station, only within an hour of leaving. The study covered running
trains only.

While there is trouble, `arrivalRange` is null, because the range held only 63%
of the time in trouble. `arriveBy` is null if at least 75% of the runs would
have met the deadline. Show the warning and Irish Rail's estimate. Lower counts
and Irish Rail's times stay unchanged. A null `trouble` can mean missing
history, stale feeds or no recent reports. It does not guarantee a clear route.
