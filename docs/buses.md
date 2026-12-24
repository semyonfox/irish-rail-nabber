# Bus data

The bus collector adds NTA GTFS schedules, realtime trip updates and current vehicle positions beside the existing Irish Rail feed. It does not replace or rename the rail tables.

## Sources

| Data | URL | Access | Refresh |
|---|---|---|---|
| Matching GTFS schedule | `https://www.transportforireland.ie/transitData/Data/GTFS_All.zip` | public | daily |
| TripUpdates | `https://api.nationaltransport.ie/gtfsr/v2/gtfsr?format=json` | `x-api-key` | alternating, normally about every two minutes |
| Vehicles | `https://api.nationaltransport.ie/gtfsr/v2/Vehicles?format=json` | `x-api-key` | alternating, normally about every two minutes |
| Alerts | `https://api.nationaltransport.ie/gtfsr/v2/Alerts?format=json` | `x-api-key` | one slot every 10 minutes, set `NTA_ALERTS_URL=` to turn off |

The collector keeps only routes whose GTFS `route_type` is `3` or `11`, or the extended bus/coach types `200–209`, `700–716` and `800`, plus their agencies, trips, stops, stop times, predictions and vehicle positions. The NTA exposes trip updates and vehicle positions through separate operations, but its fair-usage policy permits only one realtime API request per token every 60 seconds. The collector therefore alternates the operations within one shared request budget. With the one-second safety margin, each kind normally refreshes about every 122 seconds.

The NTA describes its live feed as covering services provided by Dublin Bus, Bus Éireann and Go-Ahead Ireland. The matching static schedule covers a broader bus network, so a route appearing in the schedule does not by itself mean realtime positions are available for it.

NTA data uses CC BY 4.0. Public views must name the NTA, link to the source and say that the data is supplied as is. The dashboard bus page includes this notice. Review the NTA's commercial-use wording before placing bus data behind a paid plan.

## Service alerts

`/gtfsr/v2/Alerts` is standard GTFS-Realtime ServiceAlerts for Dublin Bus, Bus Éireann, Go-Ahead, Luas and some Irish Rail notices. It takes one slot of the shared one-request-a-minute budget at most every 10 minutes, counting failed attempts, so trip updates and vehicles lose about one refresh in ten. `/gtfsr/v2/ServiceAlerts` is a 404.

Alerts land in `bus_service_alerts`, keyed by NTA's entity id (`ID-<creation time>`), falling back to header, first start and agencies when an alert has none, so edits update the row and bump `revisions`. NTA marks open-ended alerts with an end in the year 3000, stored as `ends_at = NULL`. NTA sets `cause` and `effect` to `UNKNOWN` on every alert, so `category` comes from the text: disruption, diversion, stop_change, delay, works, timetable or other. Route and stop ids belong to the row's `feed_version_id`.

## Segment delay

`bus_segment_delay_hourly` holds delay picked up between consecutive stops, per service date, scheduled hour, and stop pair. A trip is folded in when it leaves `bus_stop_live`, 30 minutes after its last update, in the same statement that deletes it. NTA sends delays without times, so each stop uses the last delay predicted for it, and run times are the timetable run from `bus_stop_times` plus the delay gained. Legs that gain more than 30 minutes, or that would arrive before they left, are prediction resets and are dropped.

Rows are keyed by stop pair, not timetable version: NTA publishes a new version most days but keeps stop ids, so `feed_version_id` is only the newest version seen, for names and coordinates. A timetable's stop times are kept until its last live trip has been rolled up, so trips running when a new timetable lands still count.

Cancelled trips and skipped stops are left out. So is any leg the bus was not due to finish until more than 5 minutes after the feed last listed the trip, since a trip that vanishes early leaves forecasts for legs it never ran. When the daily timetable switch lands, running trips keep a frozen copy under the old version. A leg in that copy is skipped when the active version is still tracking its starting stop, since the active version will count it from there. The check runs after stops are paired, so the old copy keeps the legs the new version can no longer see.

After the trip key fix ships, rows written under the old keys roll up within about 30 minutes, some of them several times. Delete that day's rows once, the morning after the deploy: `DELETE FROM bus_segment_delay_hourly WHERE service_date <= '<deploy date>'`. Nothing else reads the table yet. A collector outage longer than 30 minutes double counts the trips running through it: they are rolled up when their rows expire and again when they finish, because NTA keeps listing passed stops. Treat the hours around an outage with care.

Trips are keyed on their trip id, service date and start time. NTA's trip-update entity ids are positions in each poll (`T577`, then `T576` a poll later), and keying on them split one trip into about 9 keys while lumping unrelated trips with the same start time under one. NTA's added trips carry no trip id, so they still fall back to the entity id and stay fragmented, but they never reach the segment rollup. Change detection ignores entity ids too, so a renumbered but unchanged prediction is not written again. Legs are also only formed within a single `trip_id`, so rows written under the old keys can't pair stops from two buses.

Each stop's value is the last delay NTA predicted for it, not an observed time, so per-leg gains are noisy. Columns are sums (`trips`, `gain_sum_s`, `gain_pos_sum_s`, `gain_sq_sum`, `run_sum_s`, `sched_run_sum_s`) plus `gain_hist`, trip counts per signed gain bucket (edges -300, -120, -60, -30, 0, 30, 60, 120 and 300 s). Everything adds up across days and hours, so any window can be averaged at read time. On a live snapshot with trips separated properly, net gain averaged -1.4 s per leg and most legs sat within 30 s either way. Rank on net delay (`gain_sum_s`) over many trips and read medians from `gain_hist`. `gain_pos_sum_s` counts only increases, so it reads busy routes as worse than they are. History starts when this ships. The archive could backfill it but nothing does yet.

## Why schedules are versioned

NTA route, trip and stop IDs are internal join keys. They can change when the schedule is regenerated. Realtime rows are therefore tied to the exact static feed SHA-256 and `feed_version_id` that was active when the collector received them.

Old feed versions remain in the database so historical departures still resolve to the right stop, route and operator. A new static feed becomes active only after its related rows load successfully in one transaction.

## Tables

```text
transit_feed_versions
  ├── bus_agencies
  ├── bus_routes
  ├── bus_trips
  ├── bus_service_dates
  ├── bus_stops
  ├── bus_stop_times
  └── bus_shape_points

bus_stop_observations
  └── compressed archive of each changed stop prediction

bus_stop_live
  └── latest prediction per active trip and stop for departure boards

bus_delay_samples
  └── latest non-null delay per trip and stop for seven-day route statistics

bus_trip_update_freshness
  └── recent TripUpdate presence, relationship and last-seen time

bus_trip_observations
  └── compressed archive of trip presence at each successful poll

bus_vehicle_positions
  └── one current row per vehicle in the latest full-dataset Vehicles response

bus_vehicle_observations
  └── compressed archive of each full vehicle snapshot

bus_delay_histogram
  └── hourly counts of each reported prediction delay by network, route and stop

bus_histogram_polls
  └── poll receipts that prevent duplicate histogram counts after a retry

bus_published_imports
  └── each imported NTA published-performance snapshot, with its raw source responses

bus_published_performance
  └── published route-period statistics for each snapshot

```

The backfill copied every surviving legacy stop state and trip-presence row
before the legacy table was retired. That table deduplicated repeated stop
states, and an earlier retention job had already removed some older rows, so
polls and changes missing from it cannot be reconstructed. New observations
are archived as they arrive. The verified pre-retirement backup retains the
legacy table for recovery.

GTFS schedule times use integer seconds since the start of the service day. This preserves valid values beyond `24:00:00`, which PostgreSQL `TIME` cannot represent.

## Runtime

`bus_daemon.py` schedules two independent jobs, with the parsing and SQL in `bus/`:

1. Download and import the matching static feed when its SHA-256 changes.
2. Reserve one shared realtime request slot, then alternate TripUpdates and Vehicles. TripUpdates appends changed stop states and records trip presence. Vehicles replaces the current vehicle snapshot and archives every vehicle seen in each poll.

If an active static feed already exists, realtime polling starts during the
startup static refresh and continues while that feed imports. A first install
waits for its initial static feed before polling realtime data.

The static import still runs when `NTA_API_KEY` is empty. Realtime collection stays disabled until the key is present. The key is sent only in the `x-api-key` header and must never appear in logs.

The database-backed request reservation adds a one-second safety margin and applies across restarts or concurrent collectors sharing the database. Both operations use the same reservation, so replicas cannot turn the alternating schedule into extra NTA requests. The API reads the resulting database state and serves it to every user without calling NTA again.

Differential feeds are rejected because absence only means removal in a full-dataset feed. TripUpdates changes only stop predictions and trip freshness; Vehicles changes only the vehicle snapshot. One operation never clears the other operation's data. Trip-level freshness lets boards retire removed or canceled trips without rewriting every unchanged stop prediction. The board reads `bus_stop_live`; the statistics page reads `bus_delay_samples` joined to recent trip freshness. Predictions and poll presence remain in the compressed observation tables after the live and statistics projections expire.

My trip uses the trip IDs in the latest poll to narrow the timetable matches
before checking their full dated keys. For a poll stored before migration 031
it checks every candidate. The stop index includes both times so a search can
read the calls for a busy stop without fetching each timetable row.

When a prediction has no stop ID, the collector looks up its trip and stop sequence in the same timetable version as the live row. If there is no match, the live row keeps a null stop ID and does not appear on the board. The observation archive keeps the stop ID as received.

The full NTA archive has about 10.6 million bus stop times. Inactive versions
keep their metadata. The collector prunes shapes and stop times, then restores
them from ZIPs kept under `BUS_GTFS_ARCHIVE_DIRECTORY/versions` if needed.
Older versions may lack a ZIP. Observation history has no expiry and compresses
after three hours. Monitor disk space.

See [bus operations](bus-operations.md) for configuration, checks, [history windows](bus-operations.md#history-windows), archive upkeep, published performance and regional coverage.

## GraphQL

```graphql
busStops(search: String, limit: Int = 50)
busRealtimeStatus
busStopBoard(stopId: String!, limit: Int = 30)
busTrip(fromStopId: String!, toStopId: String!, after: String, limit: Int = 6)
busTripStops(tripId: String!, serviceDate: String!, to: String)
busRouteDelays(hours: Int = 24, limit: Int = 30)
busVehicles(routeId: String, limit: Int = 2000)
busLiveRouteShapes(limit: Int = 100)
busScheduledRouteShapes(stopId: String, limit: Int = 24)
busBunching
busServiceNotices
busDelayHistory(routeId: String, stopId: String, feedVersionId: Int, hours: Int = 24, resolution: BusHistoryResolution = HOUR)
busRoutes(search: String, routeId: String, feedVersionId: Int, limit: Int = 60)
busStopStats(hours: Int = 24, search: String, feedVersionId: Int, stopId: String, limit: Int = 100)
busRouteStopDelays(routeId: String!, feedVersionId: Int!, limit: Int = 100)
busJourneys(feedVersionId: Int!, routeId: String!, hours: Int = 24, limit: Int = 100)
busJourneyStops(feedVersionId: Int!, routeId: String!, tripInstanceKey: String!, hours: Int = 72)
busPublishedDataset
busPublishedPerformance(importId: String!, search: String, operatorName: String, routeShortName: String, year: Int, limit: Int = 200, offset: Int = 0)
```

`busDelayHistory` derives hourly averages, p95 and on-time shares from the
poll-weighted histogram. It counts unchanged predictions again when they are
reported in a later poll, and is not a measure of actual arrivals. Choose at
most one of `routeId` and `stopId`. `routeId` requires `feedVersionId`
because NTA renumbered route ids in November 2026. Stop ids have stayed the
same in every feed since September, so stop history and `busStopStats` combine
all feeds by stop id and ignore `feedVersionId`. A stop's name and returned
`feedVersionId` come from the latest feed it appears in. Missing polls remain
gaps in the series. `HOUR` resolution covers up to 168 hours, longer windows
must ask for `DAY`, whose buckets start at midnight UTC. See [history windows](bus-operations.md#history-windows).
The existing `busRouteDelays` ranking has different semantics: its samples are
the latest recorded delay per trip and stop, not one sample per poll.

The list queries return an empty list before the first feed import. `busRealtimeStatus`
reports the newest successful poll plus separate `vehiclesLastSuccessAt` and
`tripUpdatesLastSuccessAt` timestamps. Its legacy `isLive` field means either
feed succeeded in the last three minutes; the dashboard uses the source-specific
times so fresh predictions cannot make stale vehicle positions appear live.
Stops, boards, current vehicles, scheduled route shapes and up to 72 hours of
route-delay history are public. Coffee, Pro and admin accounts may query up to
seven days through the route-delay API.

`busLiveRouteShapes` returns one line per shape used by a bus seen in the last five minutes, busiest first, up to 2,000. It stays empty until realtime collection succeeds. Each shape is simplified once per feed version to within 8 m (about a tenth of the original points) and kept in the API's memory for a day. A cold start reads about 700,000 points once, and later requests only read shapes not seen before. The dashboard asks for every live shape through the `polyline` field, a Google encoded polyline at five decimal places. In November 2026 that was 542 shapes in about 390 KB (230 KB gzipped), against 5.8 MB for the same shapes as `points`. `points` stays for existing API users.

`busBunching` lists buses on the same shape and direction running within 400 m of each other although their trips start at least six minutes apart. Each bus is placed along its own simplified shape. It must be within 150 m of the line and more than 600 m from either end, so terminus layovers don't count. Both positions must be reported within 90 seconds of each other. Buses keep reporting a finished trip while they lay over or return to the depot, so only trips the timetable has running now count, allowing up to 45 minutes late. Neighbouring bunched buses are merged into one group, and `tripIds` matches `BusVehicle.tripId`. NTA stop predictions only cover about five stops per trip, which is too sparse to measure gaps at stops, so this uses positions.

`busServiceNotices` returns NTA notices seen in the last 25 minutes whose active period covers now. The alerts feed also carries Irish Rail and Luas notices, so a notice must name a bus route, stop or agency from its feed version, and must not name any agency outside it.

`busScheduledRouteShapes` does not depend on realtime. Without `stopId`, it returns representative directions from the most frequently scheduled routes in the active feed. With `stopId`, it returns representative directions for routes serving that stop. The API returns at most 40 shapes, samples each to at most 300 points, and keeps one common shape per route and direction. The dashboard requests 24. This gives the map useful route lines in static-only mode without sending the full national feed to the browser.

Identical stop searches, boards, delay aggregates, vehicle snapshots and route shapes are coalesced and cached in the API. Non-empty scheduled geometry uses a 15-minute cache because it changes only when the static feed changes. Empty scheduled-shape results are evicted immediately, so a request made during the initial shape import cannot hide the completed import for 15 minutes.

The dashboard polls positions and stop boards every 15 seconds, geometry and
route statistics every minute. It never projects positions past the last fix.

The 24 December GTFS_All feed covers 23 December 2026 to 23 December 2027
inclusive. Weekly rules and exceptions yield 19,147 dates across 246 bus
service IDs. Each date starts at Dublin noon minus 12 hours. A 24:32 call
belongs to the previous service day.

`busTrip` matches the latest NTA poll by trip and service date. A cancellation
can have no stop rows. Until a new feed imports its calendar, or outside its
coverage, `hasTimetable` is false and only reported trips appear. Predictions
go stale after four minutes. `tracked` stays false.

`busTripStops` uses that same trip ID and service date. A skipped stop has no
expected time and does not interrupt a carried delay. `NO_DATA` stops the
carry. Changes compare consecutive reports, ignoring carried estimates.

## How much does carrying a delay help?

Run `python tools/backtest/bus_predictions.py DIRECTORY` on the three local
CSV archives. The NTA sample covers a tenth of trips on Christmas Eve 2026,
08:00 to 14:00 UTC, version 138. It says nothing about normal weekdays.
19,505 added rows lacked trip IDs, leaving 693 scheduled trips.

At polls where a trip changed, 665 trips had calls still ahead by the clock.
641 ever had a report at a call ahead and 662 could carry a delay to one.
Across 7,687 such trip polls, 6,605 had a direct estimate and 7,369 a carried
one (7,656 either). Of 194,895 future calls, 41,374 (21.2%) had their own
estimate, 152,189 (78.1%) could inherit one and 1,332 had neither. The exact
stop filter in `busStopBoard` misses 152,079 carried calls inside its time
window before the row limit.
[GTFS](https://gtfs.org/documentation/realtime/feed-entities/trip-updates/)
passes delays over skipped stops and clears them at NO_DATA.

Of 572 trips with GPS, 510 yielded 9,201 intermediate passes. Interpolate
between fixes at most four minutes apart, both within 1 km, crossing within
50 m in route order. Ambiguous passes stay unknown. A pass doesn't prove
the bus stopped.

Replay at fixed offsets before **scheduled** arrival, using only changes
received by then. Both clock times must fall in the sample. In the absence
of poll receipts, require a trip change in the preceding three minutes.
This misses unchanged trips. Mean absolute errors in seconds use the same
GPS calls for both estimates.

| Minutes before | GPS pairs | Live | Timetable | Carried pairs | Carried | Timetable |
|---|---:|---:|---:|---:|---:|---:|
| 5 | 4,881 | 223 | 307 | 3,300 | 226 | 307 |
| 15 | 4,045 | 281 | 335 | 3,148 | 274 | 324 |
| 30 | 2,641 | 341 | 372 | 2,133 | 335 | 370 |
| 60 | 988 | 368 | 361 | 763 | 365 | 354 |

Reports over an hour early are dropped here and in the API. One faulty trip
had skewed the averages. An hour ahead, live times don't beat the timetable. At five minutes, route ID prefixes `1_`, `2_` and `3_` scored
280 vs 319, 159 vs 197 and 155 vs 403. Show the estimate source. These results cannot support a promised arrival or a usual delay.
