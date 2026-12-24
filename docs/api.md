# API

Rust service built on Axum 0.8. Exposes a public GraphQL query layer and REST endpoints for authentication and billing. Source under `api/`.

## Endpoints at a glance

| Path | Method | Auth | Purpose |
|------|--------|------|---------|
| `/graphql` | GET | none | Playground UI |
| `/graphql` | POST | optional | Query the live data |
| `/auth/config` | GET | none | Public Clerk key and billing availability |
| `/auth/session` | GET | optional Clerk session | Current app account or `null` |
| `/auth/me` | GET | Clerk session | Current app account |
| `/billing/checkout` | POST | Clerk session | Polar checkout session |
| `/billing/portal` | POST | Clerk session | Polar customer portal |
| `/billing/webhook` | POST | provider signature | Subscription state sync |
| `/health` | GET | none | Liveness probe |

Auth + billing details live in [auth-billing.md](auth-billing.md).

## Module layout

```
api/src/
├── main.rs          Router wiring, CORS, middleware chain
├── state.rs         AppState (pool + GraphQL schema)
├── models.rs        sqlx rows + AuthUser
├── db/
│   ├── mod.rs       pool factory
│   └── users.rs     user lookup + Polar entitlement updates
├── auth/
│   ├── mod.rs
│   ├── clerk.rs     Clerk JWT verification + account provisioning
│   ├── middleware.rs Clerk session extraction → Option<AuthUser>
│   └── handlers.rs  config / session / me
├── billing/
│   ├── mod.rs
│   └── handlers.rs  checkout / portal / webhook
└── schema/
    ├── mod.rs       MergedObject root query + build_schema
    ├── types.rs     scalar mappings
    ├── station.rs   station resolvers
    ├── train.rs     train + movement resolvers
    ├── rail_trip.rs direct trains, live reports and usual arrivals
    ├── bus.rs       bus stop boards + route delay resolvers
    └── analytics.rs gated analytics resolvers
```

## GraphQL schema

The root `Query` is a `MergedObject`:

```rust
#[derive(MergedObject, Default)]
pub struct Query(
    StationQuery, TrainQuery, RailTripQuery, AnalyticsQuery, BusQuery,
    BusHistoryQuery, BusLiveQuery, BusPublishedQuery, BusTripQuery, InsightsQuery,
);
```

Examples:

```graphql
query LiveTrains {
  liveTrains {
    trainCode
    latitude
    longitude
    direction
    trainStatus
  }
}

query StationBoard {
  stationBoard(stationCode: "CNLLY") {
    trainCode
    scheduledArrival
    expectedArrival
    lateMinutes
    status
  }
}

query BusStopBoard {
  busStops(search: "Eyre Square", limit: 10) {
    stopId
    stopCode
    stopName
  }

  busStopBoard(stopId: "8460B5220401", limit: 20) {
    routeShortName
    headsign
    scheduledTime
    expectedTime
    delaySeconds
  }
}

query BusRoutePressure {
  busRouteDelays(hours: 24, limit: 20) {
    routeId
    routeShortName
    avgDelaySeconds
    onTimePct
    sampleCount
  }
}

query BusVehicles {
  busVehicles(limit: 2000) {
    vehicleId
    routeShortName
    headsign
    latitude
    longitude
    bearing
    speedMetersPerSecond
    currentStatus
    fetchedAt
  }
}

# gated to coffee/pro/admin roles
query DelayHistory {
  delayHistory(stationCode: "GLWY", hours: 168, bucket: "hour") {
    bucket
    avgLateMinutes
    p95LateMinutes
  }
}
```

### Auth in resolvers

The middleware verifies the Clerk bearer token, falling back to Clerk's `__session` cookie, and inserts `Option<AuthUser>` on every request, including `/graphql`. `main.rs` forwards that into the GraphQL execution context:

```rust
state.schema.execute(req.into_inner().data(auth_user)).await
```

A resolver opts in:

```rust
async fn delay_history(&self, ctx: &Context<'_>, ...) -> Result<Vec<DelayBucket>> {
    let user = ctx.data::<Option<AuthUser>>().ok().and_then(|u| u.as_ref());
    match user {
        Some(u) if u.role != "free" => { /* query */ }
        _ => Err("Paid plan required".into()),
    }
}
```

This keeps anonymous queries working while letting individual fields enforce a paywall.

### Admin insights

These fields require the `admin` role:

| Field | Window and limits |
|---|---|
| `serviceAlerts` | Up to 90 inclusive Irish dates. Optional source and category filters. Pages contain 25 alerts by default, up to 100, with a maximum of 100 pages. |
| `serviceAlert` | Latest revision by source (`RAIL` or `BUS`) and alert key, including rail corridor, impact figures and `impactWindowEnd` when available. `neverRan` flags rail notices marked as withdrawn or last seen before their stated start. |
| `delayStretches` | Up to 7 inclusive service dates for bus and 31 for rail. Ranks directed stretches by net delay. Returns 30 rows by default, up to 100. |
| `railDwellHotspots` | Up to 31 inclusive service dates, ranked by net delay while stopped. Returns 10 rows by default, up to 100. |

Both rankings accept a scheduled departure hour band in Irish time with an exclusive end.
The minimum trip count defaults to 10. `netDelayMinutes` is the sum of signed delay gains
in minutes. Both rankings require a positive net sum. `addedMinutes` counts only positive gains.
Stretch means and population standard deviations use trip-weighted sums. Schedule overrun
is relative to total scheduled time and is null when that total is zero.

For each stretch, `daysWithData` counts distinct service dates with records in the selected
date range and hour band. Today counts as one day when partial data is available.

Bus stretches combine all matching hours by directed stop pair. Stop names, coordinates
and route names come from the newest timetable version in the group. The median bucket
contains the lower middle trip in the merged signed gain histogram. `medianGainLowerS`
is inclusive and `medianGainUpperS` is exclusive. A null bound means the bucket is open
on that side. `gainAtLeastTwoMinutesPct` is the percentage of histogram observations with
a gain of 120 seconds or more. Both median bounds and this percentage are null for rail.
The bus range is capped at seven days until query times on production data have been
measured, since every Insights query has a five-second statement timeout.

Rail impact is measured for delay, disruption and works notices. `impactWindowEnd`
is the earliest of the scheduled end, last sighting and 24 hours after the stated start.
`impactEvents` counts station calls during that window. For hours stored before the
rollup counted calls, it counts every board reading. Averages cover every train on the
boards at the corridor stations, weighted the same way. The earlier window
covers the two hours before the notice's stated start.
When impact processing marks a notice as never having run, `neverRan` is true and
`impactWindowEnd` and the impact figures are null.

Each Insights query runs with a five-second statement timeout, parallel query workers
disabled and a custom plan for the selected dates.

### Numeric query bounds

GraphQL numeric inputs are clamped before SQL binding so direct callers cannot
bypass the service's query-cost limits:

| Field | Inclusive range |
|---|---|
| `stationBoard.limit` | 1–200 |
| `railTrip.limit` | 1–12 |
| `trainHistory.hours` | 1–168 |
| `hourlyDelays.hours` | 1–168 |
| `stationDelayStats.hours` | 1–168 |
| `stationDelayStats.limit` | 1–200 |
| `routeReliability.hours` | 1–720 |
| `routeReliability.minTrains` | 1–20 |
| `busStops.limit` | 1–200 |
| `busStopBoard.limit` | 1–200 |
| `busRouteDelays.hours` | 1–72 public; 1–168 Coffee/Pro/admin |
| `busRouteDelays.limit` | 1–100 |
| `busVehicles.limit` | 1–3000 |

## Auth middleware

`auth::middleware::auth_middleware` runs once per request:

1. Read the Clerk bearer token, falling back to Clerk's `__session` cookie.
2. Verify its RS256 signature, issuer, lifetime and authorized party against Clerk's JWKS.
3. Insert `Some(AuthUser { id, email, role })` into request extensions on success, `None` otherwise.

It never rejects. Handlers and resolvers decide whether auth is required.

See [auth-billing.md](auth-billing.md) for Clerk provisioning and Polar role sync.

## Anonymous rate limits behind proxies

Anonymous POST requests to `/graphql` and `/chat` use the TCP peer address as
their rate-limit identity. Client-supplied `X-Real-IP` and `CF-Connecting-IP` are
ignored. `X-Forwarded-For` is accepted only when the immediate peer is listed in
`API_RATE_LIMIT_TRUSTED_PROXIES`, a comma-separated list of exact IPv4 or IPv6
addresses. The default is empty, so forwarding headers have no effect.

For a trusted peer, the API walks `X-Forwarded-For` from right to left, stopping
at the first untrusted address. Missing or malformed headers fall back to the
peer. Configure only proxies that overwrite the incoming header or append the
actual peer address. Never trust an entire client network. Missing peer metadata
shares one anonymous bucket rather than trusting a header.

The dashboard nginx proxy currently derives its forwarded identity from
`CF-Connecting-IP`. Trust that nginx peer only when it is reachable exclusively
through the Cloudflare Tunnel boundary that supplies that header. Keep the API
port private. Without trusted proxy configuration, visitors behind a proxy share
its anonymous quota. Set stable proxy addresses before enabling trust.

Set `API_RATE_LIMIT_IP_SALT` to a strong random value in the private operator
environment. Startup warns when it is missing, empty or still `rail-salt`.
Raw IP addresses are hashed before usage storage and are not logged here.

GET `/graphql` serves only the playground HTML, so it remains unmetered.
GraphQL queries execute via POST and count towards the quota. OPTIONS remains
unmetered for CORS preflight.

## My trip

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
movement poll. `liveStale` is true if either source is stale or missing. Times stay
visible during an outage.

`usual` counts the last 20 valid arrivals of that train code at the destination
over the preceding 60 days. The scheduled arrival must be within 15 minutes and
the service dates must match by `WEEKDAY`, `SATURDAY` or `SUNDAY`. Fewer than five
runs gives null. Historical delays use Irish Rail's working schedule. Early arrivals
count in `within5`, and the other buckets count delays over five through ten minutes
and over ten minutes respectively.

### Direct buses

`busTrip(fromStopId: String!, toStopId: String!, after: String, limit: Int = 6)`
returns direct buses in scheduled departure order. Limits are clamped to 1 to 12. The
default start is ten minutes ago. `hasTimetable` requires coverage from the
previous Dublin service day through six days after the start date. Otherwise
only `LIVE` and `CANCELLED` buses appear.

A `SCHEDULED` bus has no live report. Expected times, delays and `lastSeenAt`
are null. Sources are `REPORTED`, `CARRIED_FORWARD` or `NONE`. `operatorHasLive`
means a route for that operator had delay samples in the last seven days,
cached for six hours. Silence does not confirm a cancellation.

`busTripStops(tripId: String!, serviceDate: String!, to: String)` takes the
service date from the bus row and returns null for an unknown run. Timed
stops appear in sequence, including skips. Pass the destination stop ID as
`to` to match `busTrip`. Each call there prefers the scheduled arrival and
arrival delay. Other calls prefer departure, as do all calls when `to` is
omitted. `changeMinutes` compares the displayed delay with the previous
`REPORTED` stop and is null on the first report and all other sources.
These are NTA predictions, not observed arrivals.

### Will I make it?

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

### Trouble ahead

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

## Which trains a board shows

The collector stores a board entry only when it changes and the feed never says that a train has left a board, so `stationBoard` works it out from the newest entry per train in the last 3 hours. A train leaves the board when:

- it has terminated
- its expected time has passed and another station's board has shown it at a newer location for more than 2 minutes, while this one has not
- it is 5 minutes past its expected time and not in the latest list of current trains

A late train that is still running stays, however far past its expected time it is. `dueIn` is counted from the expected time when the request is made, and stops at 0. The placeholder times at the two ends of a journey, an origin's arrival and a destination's departure, are null.

`countryBoard` applies the same rules to every station and lists the calls in the next `minutes`. A train has a row for each of those calls, so pass `onePerTrain: true` to get only its next one before counting trains.

## Live rail stream

`GET /live/rail` sends server-sent events with a JSON snapshot in each `data` message. The top-level fields are `liveTrains`, with the live map's GraphQL train fields, `countryBoard`, with one `{ "lateMinutes": number | null }` for each of up to 200 trains that call somewhere in the next 45 minutes, and `railFeedStatus`. New connections receive the current snapshot at once, or the next one if the producer was idle.

One producer per API process refreshes both queries every 15 seconds while subscribers are connected. If a refresh fails, the API drops the previous snapshot rather than serve frozen data, keeps sending keep-alive comments and retries on the next tick.

Each GET counts once in a separate live rail usage bucket under the existing plan limits. The stream returns HTTP 503 at the concurrent connection cap. Set `LIVE_RAIL_MAX_CONNECTIONS` to override the default of 256 per API process. Set it to 0 to disable the stream. The dashboard nginx also caps each client address at 8 concurrent streams.

### Rail feed freshness

`railFeedStatus` is available on the stream and as a public GraphQL field for polling clients. Both share a 15-second cache and one indexed lookup for the latest success per feed. Each entry has the feed's `endpoint`, its UTC `lastSuccessAt` (null if no success is on record), and a `stale` boolean. If the freshness lookup fails, the whole field is null.

`railFeedStatus` covers train positions, HACON, station boards, train movements and the station list. A feed is stale when its last success exceeds the limit or there is no success on record. A successful poll with no new rows still counts, including overnight. So stale means the fetches are failing, not that upstream keeps serving the same data. A frozen but reachable upstream does not show as stale.

`api/feed-stale-seconds.json` holds the defaults for both the API and the daemon. The repo `docker-compose.yml` passes `FEED_STALE_SECONDS` to both services. The production `stack.yaml` passes it to neither, so add it to both the daemon and the API there before relying on an override. The public status reflects fetch history across restarts. The daemon's startup grace applies to operator alerts.

## Environment

The API reads `.env.local` first, then `.env`. Required:

```
DATABASE_URL=<private connection string>
CLERK_PUBLISHABLE_KEY=pk_live_...
CLERK_SECRET_KEY=sk_live_...
CORS_ORIGINS=https://traein.semyon.ie
APP_URL=https://traein.semyon.ie
API_RATE_LIMIT_FREE_TIER_LIMIT=25000
API_RATE_LIMIT_COFFEE_TIER_LIMIT=100000
API_RATE_LIMIT_UNLIMITED_ROLES=pro,admin
API_RATE_LIMIT_IP_SALT=<strong-random-value>
```

Polar keys and the checkout kill switch are in [auth-billing.md](auth-billing.md).

## Building and running

```bash
cd api
cargo build --release
DATABASE_URL='<private connection string>' cargo run --release
```

Inside the compose stack the service is named `api`, exposes `8000` on the docker network, and is reached by the dashboard via the nginx proxy.

## Related docs

- [auth-billing.md](auth-billing.md) — Clerk login, Polar checkout and role gating
- [dashboard.md](dashboard.md) — how the frontend consumes the API
- [chatbot.md](chatbot.md) — how the chatbot wraps GraphQL as MCP tools
- [scraper.md](scraper.md#schema) — the underlying schema being queried
- [data-sources.md](data-sources.md) — upstream field semantics
- [buses.md](buses.md) — NTA feed ingestion, schema, and bus query semantics
