# Scraper (daemon)

The Python daemon polls the Irish Rail Realtime API on a fixed cadence, deduplicates by content hash, and writes time-series rows to TimescaleDB. It is the only writer of the live data tables.

For upstream API behaviour and field semantics, see [data-sources.md](data-sources.md).

## Upstream pipeline

```
track circuits / signal blocks
  → Irish Rail CTC (centralised traffic control)
    → HACON / Siemens Mobility middleware  (~60s bulk refresh)
      → SQL Server
        → ASP.NET ASMX API (no HTTP cache)
          → daemon.py
```

Position data is signal-block-triggered, not continuous GPS. Newer rolling stock (DART, modern InterCity) reports GPS bundled with signaling updates; western/rural lines often report `lat=0, lon=0` between blocks. Details in [data-sources.md](data-sources.md#how-train-positions-update).

## Polling intervals

Benchmarked April 2026. Earlier 3s intervals were ~75% wasted.

| Resource | Interval | Why |
|----------|----------|-----|
| Train positions (`getCurrentTrainsXML`) | 10s | matches the ~10s server-side refresh |
| Station boards (`getStationDataByCodeXML`) | 15s | bulk flush is ~60s but busy stations trickle ~15–30s |
| Train movements (`getTrainMovementsXML`) | 60s | event-driven; changes only on arrival/departure |
| Station reference (`getAllStationsXML`) | 24h | static |
| HACON enriched feed (`getHaconTrainsXML`) | 10s | same cadence, richer fields per train |
| Customer notices (`connect.irishrail.ie/realtime/messages`) | 120s, off with `RAIL_NOTICES=0` | notices are posted by hand, 20 or so live at once |
| Alert impact matching | 15 min | only alerts that ended more than 2h ago, once each |
| Rail segment rollup | 1h | one service day at a time from 04:00 the next morning, backfilling 3 older days per run |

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

Hash-based at four granularities. Without this, the database would grow ~10× faster with identical rows.

1. **Whole-endpoint** — the trains XML is hashed as one blob.
2. **Per-station** — each of the 171 station boards is hashed independently.
3. **Per-train-per-station** — station events are fingerprinted by `(status, late, location, due_in, expected times)` minus volatile fields.
4. **Per-journey** — `train_movements` is hashed per `(train_code, train_date)`.

### The `Servertime`/`Querytime` trap

Every Irish Rail response contains `<Servertime>` and `<Querytime>` tags that change every request — not real data. Hashing raw XML defeats dedup entirely because every poll appears "changed".

The fix is in `daemon.py`:

```python
_TIMESTAMP_RE = re.compile(
    r"<(?:Servertime|Querytime)>[^<]*</(?:Servertime|Querytime)>"
)
cleaned = _TIMESTAMP_RE.sub("", xml_body)
content_hash = hashlib.md5(cleaned.encode()).hexdigest()
```

This was the root cause of duplicate station_events rows before April 2026.

## Schema

Schema lives in `schema.sql` and runs at container startup. Migrations under `migrations/` apply incrementally.

### Reference

```sql
stations (
    station_code      TEXT PRIMARY KEY,
    name              TEXT,
    latitude          DOUBLE PRECISION,
    longitude         DOUBLE PRECISION,
    station_type      TEXT          -- M, S, D
)
```

### Hypertables (time-series)

```sql
train_snapshots (
    train_code     TEXT,
    train_date     DATE,
    fetched_at     TIMESTAMPTZ,
    train_status   TEXT,
    latitude       DOUBLE PRECISION,
    longitude      DOUBLE PRECISION,
    public_message TEXT,
    direction      TEXT,
    train_type     TEXT
)  -- hypertable by fetched_at

station_events (
    station_code   TEXT,
    train_code     TEXT,
    train_date     DATE,
    fetched_at     TIMESTAMPTZ,
    sch_arrival    TIME,
    sch_depart     TIME,
    exp_arrival    TIME,
    exp_depart     TIME,
    due_in         INT,
    late           INT,
    status         TEXT,
    last_location  TEXT,
    origin         TEXT,
    destination    TEXT,
    location_type  TEXT
)  -- hypertable by fetched_at

train_movements (
    train_code         TEXT,
    train_date         DATE,
    location_code      TEXT,
    location_full_name TEXT,
    location_order     INT,
    location_type      TEXT,            -- O, S, T, D
    scheduled_arrival  TIME,
    scheduled_depart   TIME,
    arrival            TIME,
    depart             TIME,
    stop_type          TEXT,            -- C, N
    fetched_at         TIMESTAMPTZ
)  -- hypertable by fetched_at

hacon_snapshots (
    train_code            TEXT,
    fetched_at            TIMESTAMPTZ,
    last_location_type    TEXT,         -- A, D, E, T
    last_location         TEXT,
    next_location         TEXT,
    train_origin          TEXT,
    train_destination     TEXT,
    train_origin_time     TIMESTAMPTZ,
    train_destination_time TIMESTAMPTZ,
    difference_seconds    INT,
    scheduled_arrival     TIMESTAMPTZ,
    scheduled_departure   TIMESTAMPTZ
)  -- hypertable by fetched_at
```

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

If `pre_avg_late` is well above `pre_baseline_avg_late`, delays were already building before the notice's stated start. That is not the same as before it was posted: only `first_seen` says when it appeared, to within the 2 minute poll. The measured window is capped at 24 hours and ends at `impact_window_end`. Alerts that were withdrawn or stopped being seen before their start get no impact. Averages are weighted by station board readings, every poll of every train on the boards, and cover all trains at the corridor stations, not only the affected ones. Baseline weeks are offset by 7 days in UTC, so the week either side of a clock change compares hours one apart.

### Segment delay

`rail_segment_delay_hourly` holds delay picked up between consecutive station calls of each train (timing points skipped), per service date, scheduled departure hour and station pair. `rail_dwell_delay_hourly` holds delay picked up while standing at a station. Both use the last state of each call in `train_movements` and wrap times across midnight. The columns are sums, the same as the bus table in [buses.md](buses.md#segment-delay). Express trains produce pairs like Connolly to Drogheda alongside the stopping pairs. Calls without actual times are skipped, which drops the Park West to Heuston leg entirely.

`rail_segment_rollup_days` records which days are done. The hourly task works newest first and backfills up to 400 days, three a run.

Irish Rail copies the previous departure as the arrival at Ashtown, Pelletstown and Broombridge on some Maynooth line trains, so those hops would read as 0 second runs and their running time would show up as dwell at the next station. A leg with a 0 second run and a stop whose arrival equals the previous departure are left out. Actual times are to the second and no other pair ever records a 0 second run. `rail_segment_rollup_days.logic` records which version of the rollup produced a day. Raising `RAIL_SEGMENT_LOGIC` in `daemon.py` makes the hourly task redo older days, newest first.

### Audit

```sql
fetch_history (
    endpoint      TEXT,
    status        TEXT,            -- success, skipped, failed
    error_msg     TEXT,
    fetched_at    TIMESTAMPTZ,
    rows_inserted INT
)
```

### Compression and retention

- `migrations/019_train_compression.sql` compresses the rail hypertables after **2 days** with 1 day chunks.
- No Timescale retention policy exists, so history is never dropped automatically.
- `prune_fetch_history` deletes `fetch_history` rows older than 30 days, every hour.

## Daily volume (steady state)

| Table | Inserts/day | Notes |
|-------|-------------|-------|
| `train_snapshots` | ~50 k | 10s poll × ~40 trains × ~15% change rate |
| `station_events` | ~100 k | 15s poll × 171 stations × ~10% change rate |
| `train_movements` | ~5 k | event-driven, journey hash dedup |
| `hacon_snapshots` | ~30 k | per-train dedup |

## Known operational hazards

### nftables blocks docker bridge

The daemon container could not reach the upstream API for weeks (2565 / 2620 polls failed in early April 2026). Cause: host nftables drops outbound TCP from docker bridge networks. DNS resolved (docker internal resolver at 127.0.0.11) but TCP timed out to every external IP.

Fix options (pick one):
1. Add an nftables forward rule allowing the docker bridge subnet.
2. Set `network_mode: host` for the daemon in `docker-compose.yml` (temporary, breaks isolation).
3. Switch docker to nftables backend: `"iptables": false` in `/etc/docker/daemon.json`.

Option 2 is what is currently deployed; option 1 is the correct long-term fix.

### Station board startup race

`getAllStationsXML` runs once at boot to populate the station code list. If it fails, every subsequent station board poll is skipped with "no stations loaded" and the daemon silently stops collecting board data. The fix is to retry station fetch on a timer until it succeeds.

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
