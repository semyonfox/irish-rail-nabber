# Scraper (daemon)

The Python daemon polls the Irish Rail Realtime API on a fixed schedule, deduplicates by content hash, and writes time-series rows to TimescaleDB. The bus daemon also writes rail cancellations from its TripUpdates poll. `daemon.py` holds the polling and the schedule, and `rail/` holds the parsing, SQL and rollups. Bus data has its own daemon ([buses.md](buses.md)).

For upstream API behaviour and field semantics, see [data-sources.md](data-sources.md).

## Upstream pipeline

```
track circuits / signal blocks
  → Irish Rail CTC (centralised traffic control)
    → HACON / Siemens Mobility middleware  (10s refresh)
      → SQL Server
        → ASP.NET ASMX API (no HTTP cache)
          → daemon.py
```

Position data is signal-block-triggered, not continuous GPS. Newer rolling stock (DART, modern InterCity) reports GPS bundled with signaling updates; western/rural lines often report `lat=0, lon=0` between blocks. Details in [data-sources.md](data-sources.md#how-train-positions-update).

## Polling intervals

Irish Rail refreshes trains and boards together on every tenth second of the clock ([measurements](data-sources.md#refresh-cadence-measured)). The daemon asks at :02, :12, :22 and so on, just after each refresh lands. A pass that runs past its next start skips it. This relies on the host clock being synchronised. If Irish Rail moves its refresh, changes arrive up to 10 seconds later until `POLL_AFTER_REFRESH_SECONDS` is updated. Unchanged responses are dropped before any insert. Every other interval is counted from the end of the previous run, except trip alerts, which keep a steady 60s.

| Resource | Interval | Why |
|----------|----------|-----|
| Train positions (`getCurrentTrainsXML`) | 10s, 2s after each refresh | upstream refreshes every 10s |
| Station boards (`getStationDataByCodeXML`) | 10s, 2s after each refresh | same refresh as train positions |
| Train movements (`getTrainMovementsXML`) | 60s | event-driven; changes only on arrival/departure |
| Station reference (`getAllStationsXML`) | 24h | static |
| HACON enriched feed (`getHaconTrainsXML`) | 10s, 2s after each refresh | same refresh, richer fields per train |
| Delay history rollup | 5 min | recomputes the current hour and the two before it |
| Customer notices (`connect.irishrail.ie/realtime/messages`) | 120s, off with `RAIL_NOTICES=0` | notices are posted by hand, 20 or so live at once |
| Alert impact matching | 15 min | only alerts that ended more than 2h ago, once each |
| NTA rail timetable | 6h | conditional download, expand the window again each day |
| Arrival ranges | 1h | score one finished day and refresh the published model once per day, outside 02:00 to 04:00 Dublin time |
| Rail call history | 1h | up to three finished service days, newest first |
| Rail segment rollup | 1h | one service day at a time from 04:00 the next morning, backfilling 3 older days per run |

After a train leaves the live list, movement polling asks about it once, then every 30 minutes for 24 hours, or 12 if none of its stops has an actual time, stopping once the destination has an actual arrival. Heuston arrivals are typed in and can take over two hours to appear, and some evening arrivals only appear the next morning. On restart, recent unfinished journeys and their stop hashes are restored from the database, with the remaining window based on their last stored update.

## Feed health alerts

Every 60s the daemon checks when each feed last fetched successfully. A feed is stale once that is older than its limit:

| Feed | Stale after |
|------|-------------|
| `getCurrentTrainsXML`, `getHaconTrainsXML` | 5 min |
| `getStationDataByCodeXML` | 10 min |
| `getTrainMovementsXML` | 30 min |
| `getAllStationsXML` | 2 days |
| `connect/messages` (only with `RAIL_NOTICES=1`) | 6 h |

Only a missing success counts. Current trains and station boards succeed with zero rows overnight, which is normal. Time before the daemon started doesn't count, so after a restart each feed gets one full limit to catch up.

When a feed goes stale the daemon logs an error, and logs again when it recovers. Nothing repeats while the state holds. Set `FEED_ALERT_WEBHOOK_URL` to also POST those lines as plain text, which an ntfy topic URL accepts as it is. If the POST fails or gets an error status, the same alert goes again on the next check, a minute later. An outage that ends before any alert got through ends quietly, with no recovery message. Override limits in seconds with `FEED_STALE_SECONDS`, for example `getTrainMovementsXML=3600,getAllStationsXML=259200`.

## Deduplication

Each feed keeps hashes in memory and skips what has not changed. They are lost on a restart, so the first poll after one stores everything again, apart from the restored movement follow-ups.

1. **Trains**: one hash over every train's code and position. If any train moved, the whole snapshot is stored.
2. **HACON trains**: one hash over the raw response, then one per train over status, position, last and next location and delay.
3. **Station boards**: one hash per station, then one per train on the board over `(status, late, last location, expected times)`. `due_in` is left out because it counts down on every poll.
4. **Movements**: one hash per stop of each journey, keyed on `(train_code, train_date, location_code, location_order)`.

### The `Servertime`/`Querytime` trap

Station boards contain `<Servertime>` and `<Querytime>` tags that change on every request. Hashing the raw XML defeats dedup because every poll appears changed, so `daemon.py` strips both before hashing a board.

This was the root cause of duplicate station_events rows before April 2026.

## Schema

`schema.sql` and the numbered files in `migrations/` are the reference for columns. Both run on every deploy. These are the rail tables:

| Table | One row per |
|-------|-------------|
| `stations` | station, with type (`D`, `M`, `S`) and coordinates |
| `train_snapshots` | train in a poll where any train moved |
| `train_snapshots_hacon` | change to one train in the HACON feed |
| `station_events` | change to one train on one station board |
| `train_movements` | change to one stop of one journey. `location_type` is `O`, `S`, `T` or `D` for origin, stop, timing point or destination |
| `delay_history_hourly` | hour and station, plus the whole network under an empty code |

The snapshot, event and movement tables are hypertables on `fetched_at`, which is naive UTC.

### Hourly delay history

`delay_history_hourly` counts each train's call at a station once, with its last delay, in the hour its board entry last changed. The task replaces the current hour and the two before it every 5 minutes, because a call moves on when its entry changes again. After that an hour is final.

A call can count in two hours if its entry stays the same for over two hours and then changes. Boards list a train 90 minutes ahead, so this needs one stuck for at least 30 minutes past its expected time without a single update.

Hours stored before this counted every change to a board entry instead, so they hold several times more events and lean towards late trains, whose entries change more often. Totals that span both are weighted towards the older hours.

### Customer notices

```sql
rail_service_alerts (
    alert_key       TEXT PRIMARY KEY,  -- md5(head, start, location codes)
    head, body      TEXT,
    category        TEXT,              -- delay, disruption, works, accessibility, capacity, booking, other
    starts_at       TIMESTAMPTZ,       -- upstream sends Europe/Dublin local time
    ends_at         TIMESTAMPTZ,
    location_codes  TEXT[],            -- endpoints only, e.g. {GSTNS,MHIDE}
    products        TEXT[],            -- Train, DART, Bus
    event_stops     JSONB,
    revisions       INT,               -- bumped when the body or window is edited
    first_seen      TIMESTAMPTZ,       -- when we first saw it, not when it was posted
    last_seen       TIMESTAMPTZ,       -- before ends_at means it was withdrawn early
    corridor_codes  TEXT[],            -- every stop between the endpoints
    impact_*, baseline_avg_late, pre_avg_late, pre_baseline_avg_late
)
```

The feed keeps no history, so this table is the only record of a notice once it drops off.

Impact matching runs for `delay`, `disruption` and `works` alerts once they are over (the earlier of `ends_at` and `last_seen`, capped at 24h) and the trailing hourly rollups have settled. The corridor is every stop between the named endpoints on trains that called at all of them that day, from `train_movements`. Delays come from `delay_history_hourly` for the corridor stations:

- `impact_avg_late`: the alert window, starting at the hour the alert began
- `baseline_avg_late`: the same window on the same weekday over the previous 4 weeks
- `pre_avg_late` and `pre_baseline_avg_late`: the 2 hours before the alert, today and on those weekdays

If `pre_avg_late` is well above `pre_baseline_avg_late`, delays were already building before the notice's stated start. That is not the same as before it was posted: only `first_seen` says when it appeared, to within the 2 minute poll. The measured window is capped at 24 hours and ends at `impact_window_end`. Alerts that were withdrawn or stopped being seen before their start get no impact. Averages are weighted by station calls and cover all trains at the corridor stations, not only the affected ones. Baseline weeks are offset by 7 days in UTC, so the week either side of a clock change compares hours one apart.

### My trip

`rail/timetable.py` matches GTFS stops to the nearest station within 3 km. Belfast is
about 2.5 km from the coordinates in the station list. The API accepts both codes at
each of the five stations that have separate fast lines west of Heuston.

The daemon keeps the last successful ZIP in memory and checks its ETag or Last-Modified
when available. Each new file or Dublin date replaces `rail_timetable_calls` from
yesterday through eight days ahead in one transaction. If a new feed begins today,
yesterday's calls stay for trains still running after midnight. `rail_timetable_import`
records the file hash, validators, import time, feed dates and expanded window. A day
with no service can fall inside that window. GTFS times count from local noon minus
twelve elapsed hours, including on clock changes. The importer ignores unused
stops and logs each trip it cannot expand. An unmapped stop affects only trips
that use it. If more than 2% of trips fail or the window is empty, the daemon
keeps the previous timetable.

After storing bus data the bus daemon matches cancelled trips in the full TripUpdates
snapshot against the timetable by service date and trip ID. It removes withdrawn
cancellations from `rail_trip_cancellations` in the same statement. A failed rail
write leaves the bus poll intact.

`rail/calls.py` keeps each finished train's last report per station and timing
point in `rail_calls`. For a timing point, store the passing in the departure
columns. Use the actual departure and its working time if reported, otherwise
the actual arrival and its working time. Arrival times and arrival delay stay
null and `valid_arrival` is false. A timing point can start a prediction but
cannot be its destination or contribute to `usual`.

Station delays use Irish Rail's working times. The rollup checks arrivals against
the previous station departure and the last automatic passing, including timing points.
Sensors can overlap by up to three minutes. The rollup accepts that overlap for
automatic arrivals only and keeps the latest passing as the reference for the
next stop. It keeps rejected observations with `valid_arrival` false.

Irish Rail sometimes files another train's time, mostly at Oranmore where trains
cross. The rollup clears a time over an hour early, or 20 minutes early if it comes
before the previous stop or the next known time is 20 minutes later against plan.
`train_movements` keeps them all. Raise `RAIL_CALL_LOGIC` to reprocess earlier days.
The lookback and 04:00 cut-off follow the segment rollup.

Some final arrivals are filed later that morning. Once a day is two days old in UTC,
the rollup compares it with the saved reports again and rebuilds it if they differ.
It always rebuilds that day's segment and dwell totals. Neither happens from 02:00
to 06:00 UTC or for days more than three days old.

The same transaction saves the change in delay between consecutive booked
stops in `rail_section_changes`. Each day keeps all qualifying observations
per direction so the API can take the median across 28 days. It skips timing
points when finding the previous booked stop.

### Arrival ranges

A service gets a range only if it has beaten both Irish Rail's estimate and the
train keeping its current delay on days it had never seen. We also check that the
range contains roughly eight out of ten arrivals, including when trains are late.
The check applies to a whole service, so an individual station can fare worse.
Missing and hand-entered arrivals do not count as evidence that the estimate works.

`rail/arrival_ranges.py` waits for the call rollup for a finished day and the
60 preceding service dates. It takes the newest missing day among the last 21
finished dates, at most one per hour, and skips the nightly dump. A transaction
lock and `rail_range_days` cover overlapping starts and restarts. A run still
going at 02:00 is cancelled. Backfilling an older date never moves the published
window backwards.

**History.** `rail/arrival_model.py` pairs a departure or timing point passing
with later valid automatic arrivals on the same journey in `rail_calls`. When the
preceding call has both scheduled and actual times, the run from that call must
be positive and within an hour of its scheduled duration. This includes timing
points. At least 80% of the recorded arrivals at a destination must have been
automatic. A sample is the arrival delay minus the departure delay, in seconds.
`rail_arrival_ranges` stores sorted samples by train code and ordered station
pair. If a station appears twice, take the first valid pair in stop order.
Each service date contributes at most once. Fewer than 30 runs in 60 days
means no range or LIVE count. This usually affects Saturday and Sunday trains.
Show Irish Rail's estimate and the USUAL count when available.

**Replay.** Score against the previous publication, rebuilding from the preceding
60 dates for backfills. `rail/arrival_replay.py` reads movement changes in fetch
order up to 04:00 the following morning. Apply the whole fetch and use the latest
departure or timing point passing. Score only stops beyond the furthest recorded
movement with both a schedule and an estimate. Skip pairs missing from the
model and score each train and station pair once per day. Only then consult
final outcomes.
The replay follows the backtest's strict checks for automatic, positive runs,
including timing points and adjacent run errors of at most an hour. This is
stricter than the sensor overlap allowance for `usual`.

**Calibration.** Add the 10th, 50th and 90th percentiles of delay change to the
current delay. Store how many seconds each actual arrival fell outside the two
outer times, zero inside. Widen both ends by the 80th percentile of those misses
from the preceding 21 days, using rank `ceil(0.8 × (n + 1))`. Calibrate trains
at least five minutes late separately. A backfill recalculates coverage in date
order. The adjustment leaves the median and deadline counts alone.

**Service check.** A service is the train code initial and ordered endpoints
known at the time. `rail_range_scores` stores daily error sums and coverage.
Over the latest 21 scored dates per service, require at least 500 predictions
on at least 10 dates. Resample whole dates together 2,000 times, comparing the
median's mean absolute error to the better alternative in each draw. Both the
observed gain and the lower end of the 95% interval must exceed zero. Coverage
must be 75–88% overall and separately for trains at least five minutes late.
No late examples means no range. `rail_range_model` publishes eligible services,
stations and both margins atomically with the distributions. A service can
lose its range as new results arrive.

### Segment delay

`rail_segment_delay_hourly` holds delay picked up between consecutive station calls of each train (timing points skipped), per service date, scheduled departure hour and station pair. `rail_dwell_delay_hourly` holds delay picked up while standing at a station. Both use the last state of each call in `train_movements` and wrap times across midnight. The columns are sums, the same as the bus table in [buses.md](buses.md#segment-delay). Express trains produce pairs like Connolly to Drogheda alongside the stopping pairs. Calls without actual times are skipped, which drops the Park West to Heuston leg entirely.

`rail_segment_rollup_days` records which days are done. The hourly task works newest first and backfills up to 400 days, three a run.

Irish Rail copies the previous departure as the arrival at Ashtown, Pelletstown and Broombridge on some Maynooth line trains, so those hops would read as 0 second runs and their running time would show up as dwell at the next station. A leg with a 0 second run and a stop whose arrival equals the previous departure are left out. Actual times are to the second and no other pair ever records a 0 second run. `rail_segment_rollup_days.logic` records which version of the rollup produced a day. Raising `RAIL_SEGMENT_LOGIC` in `rail/rollups.py` makes the hourly task redo older days, newest first.

### Audit

`fetch_history` gets one row per poll with the endpoint, status (`success`, `skipped` or `failed`), rows stored, duration and error. Feed health reads it. When no train has moved, a `getCurrentTrainsXML` row holds the number of trains listed instead, so the API can keep showing trains that are standing still and still drop them once the feed is empty.

### Compression and retention

- `migrations/019_train_compression.sql` compresses the rail hypertables after **2 days** with 1 day chunks.
- No Timescale retention policy exists, so history is never dropped automatically.
- `prune_fetch_history` deletes `fetch_history` rows older than 30 days, every hour.

## Daily volume (steady state)

Estimates from the slower polling this page used to describe. They have not been measured again since.

| Table | Inserts/day | Notes |
|-------|-------------|-------|
| `train_snapshots` | ~50 k | 10s poll × ~40 trains × ~15% change rate |
| `station_events` | ~100 k | 15s poll × 171 stations × ~10% change rate |
| `train_movements` | ~5 k | event-driven, per-stop dedup |
| `train_snapshots_hacon` | ~30 k | per-train dedup |

## Known operational hazards

### nftables blocks docker bridge

In early April 2026 the daemon container could not reach the upstream API for weeks (2565 of 2620 polls failed). Cause: host nftables drops outbound TCP from docker bridge networks. DNS resolved (docker internal resolver at 127.0.0.11) but TCP timed out to every external IP.

Fix options (pick one):
1. Add an nftables forward rule allowing the docker bridge subnet.
2. Set `network_mode: host` for the daemon in `docker-compose.yml` (temporary, breaks isolation).
3. Switch docker to nftables backend: `"iptables": false` in `/etc/docker/daemon.json`.

Option 1 is the one to prefer. Neither compose file uses option 2.

### Station board startup race

`getAllStationsXML` runs at boot and then daily to refresh the station list. If it fails, board polling falls back to the codes already in `stations`. On an empty database there are none, so each poll logs "no stations loaded" and records nothing until the next daily refresh or a restart.

## Quick verification

```bash
test "$(docker inspect -f '{{.State.Health.Status}}' irish_rail_daemon)" = healthy
docker logs irish_rail_daemon --tail=20
```

Full verification checklist in [testing.md](testing.md).

## Related docs

- [api.md](api.md) — how the data is read out
- [data-sources.md](data-sources.md) — upstream API reference and weak-coverage areas
- [deployment.md](deployment.md) — backups and recovery
- [analysis/overview.md](analysis/overview.md) — what the data shows
