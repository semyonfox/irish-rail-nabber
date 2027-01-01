# Bus operations and history

See [Bus data](buses.md) for sources, tables and GraphQL queries.

## Configuration

| Variable | Default |
|---|---|
| `DATABASE_URL` | required |
| `NTA_API_KEY` | empty, realtime disabled |
| `NTA_GTFS_URL` | matching NTA static ZIP |
| `NTA_TRIP_UPDATES_URL` | NTA v2 TripUpdates JSON endpoint |
| `NTA_VEHICLES_URL` | NTA v2 Vehicles JSON endpoint |
| `NTA_GTFSR_URL` | deprecated fallback for `NTA_TRIP_UPDATES_URL` |
| `BUS_GTFS_ARCHIVE_DIRECTORY` | optional outside Docker; `/data/gtfs` in Compose |
| `BUS_INCREMENTAL_TIMETABLE_ENABLED` | `0`. `1` stores only changed timetable rows, see `incremental-bus-import.md` |
| `BUS_REALTIME_INTERVAL_SECONDS` | `60`, shared by both operations; values below 60 are clamped |
| `BUS_WRITE_LEGACY_STOP_UPDATES` | `0`; `1` is only for rollback to a database that still has the legacy table |

## Timetable import

The collector checks for a new timetable when it starts, at 00:15 UTC and at 10:00 UTC. The times are in `bus/schedule.py`.

NTA usually publishes around 23:20 UTC. The 00:15 import uses it before the morning buses and should finish before the 02:00 database backup. The 10:00 check catches a late file or a failed night import. It takes under a minute when the file hasn't changed.

## Checks

```bash
python -m unittest test_bus_daemon.py
python -m compileall -q bus bus_daemon.py

cd api
cargo test --all-targets

cd ../dashboard
vp check
vp build
```

After starting the stack:

```sql
SELECT id, content_sha256, imported_at, is_active
FROM transit_feed_versions
ORDER BY imported_at DESC;

SELECT COUNT(*) FROM bus_stops
WHERE feed_version_id = (
  SELECT id FROM transit_feed_versions WHERE is_active ORDER BY imported_at DESC LIMIT 1
);

SELECT COUNT(*) FROM bus_stop_observations
WHERE fetched_at > NOW() - INTERVAL '10 minutes';

SELECT COUNT(*), MAX(last_seen_at) FROM bus_vehicle_positions;

SELECT endpoint, status, fetched_at, record_count
FROM fetch_history
WHERE endpoint IN ('nta_trip_updates', 'nta_vehicles')
ORDER BY fetched_at DESC
LIMIT 10;
```

The last query should show both realtime endpoints alternating, with consecutive requests at least 60 seconds apart.

## History windows

Every history query is capped at 72 hours for public requests. Coffee, Pro and
admin accounts get longer windows only where the query stays cheap:

| Query | Public | Paid |
|---|---|---|
| `busDelayHistory` | 72 hours | 90 days, daily beyond 7 days |
| `busStopStats` | 72 hours | 72 hours |
| `busJourneys`, `busJourneyStops` | 72 hours | 7 days |

The limits come from `EXPLAIN (ANALYZE, BUFFERS)` on a local TimescaleDB built
to production's volume, in October 2026. The public API reported a median of
about 293,000 counted predictions an hour, and a simulation of the collector's
histogram rule put that at roughly 200,000 histogram rows an hour across about
6,400 network, route and stop scopes. The dataset used 181,000 rows an hour
for 31 days
and a further 334 days for the measured scopes, with every other scope kept in
each chunk so segment counts matched. The archive held 58 days for the busiest
route at about 4,400 changed predictions an hour. Chunks older than the
production compression windows were compressed.

The local stop rankings took about four times as long as the same uncached
requests to production (6.3 s against 1.5 s for 24 hours, 18.8 s against
4.7 s for 72 hours), so the estimates below divide local times by four. The
busiest scope sets each limit, since anyone can open it.

| Query and scope | Window | Local | Production estimate |
|---|---|---|---|
| Delay history, network or busiest route | 7 days hourly | 1.8 s | 0.5 s |
| | 30 days daily | 2.7 s | 0.7 s |
| | 90 days daily | 8.6 s | 2 s |
| | 1 year daily | 34 s | 8 s |
| Delay history, median route or stop | 1 year daily | 2 to 4 s | under 1 s |
| Stop rankings, every stop | 72 hours | 18.8 s | 4.7 s measured |
| | 7 days | 39 s | 10 s |
| Journeys, busiest route | 7 days | 3.9 s | 1 s |
| | 30 days | 17 s | 4 s |

A year of delay history would exceed the 15-second statement timeout on the
local data, and stop rankings already cost seconds at 72 hours, so neither is
offered. Daily delay history refreshes every 15 minutes in the dashboard
rather than every minute. A daily continuous aggregate per scope would make a
year cheap if it is ever needed.

The archive is written into hourly chunks and kept indefinitely. A cutoff
written as `NOW() - interval` can't exclude chunks while planning, so a 24-hour
journeys query spent 9.7 s planning across 1,392 chunks, and a prepared
statement's sixth execution spent 9 s building a generic plan. History queries
therefore bind an absolute cutoff and run with
`plan_cache_mode = force_custom_plan`, which brought that planning down to
about 50 ms.

### Archive layout

Each compressed hourly chunk merges into one chunk per day
(`compress_chunk_time_interval = '1 day'`), so a year is about 365 chunks
rather than 8,760. `update_hash` in the stop and vehicle archives is the first
8 bytes of the state's SHA-256 stored as a `BIGINT`. The full hex hash is
random text that doesn't compress, and it was 71% of each compressed stop
chunk. The collector still compares full hex hashes in memory and in
`bus_stop_live`, and converts only what it archives.

On one real day (6 November 2026) the compact layout measured:

| Archive | Rows | Hourly chunks, hex hash | Daily chunks, bigint hash |
|---|---|---|---|
| Stop observations | 8.4M | 678 MB | 235 MB |
| Vehicle observations | 526k | 90 MB | 57 MB |
| Trip observations | 1.25M | 79 MB | 76 MB |

Migration 020 sets this layout on a new, empty install. A populated archive is
rebuilt by `scripts/compact_bus_archive.py` while the collector keeps running.
Rows never change once written, so the script copies closed hours from the
live table into `<archive>_compact`, checking a whole-row checksum for each
hour, and compresses each finished day. The stop archive copy also leaves out
rows that repeat the previous state of the same stop on the same dated trip.
Until November 2026 NTA's per-poll entity id was part of the trip key and the
change hash, so about 87% of stop rows were such repeats (6.6M of 7.6M on
15 October). Trip presence at each poll stays in the trip archive. The swap
then locks both tables, copies the rows from the last few minutes and renames
them, which took under a second
in testing. The collector reads the column type at the start of each write
and switches to the bigint form by itself. A write already waiting on the lock
can fail once and is retried on the next poll.

### Running the compaction

Before copying the archive, confirm a current, verified production backup is
available. See [Backups and recovery](deployment.md#backups-and-recovery).

```bash
docker exec -i irish_bus_daemon python - --expected-db ireland_public \
    --phase copy < scripts/compact_bus_archive.py
docker exec -i irish_bus_daemon python - --expected-db ireland_public \
    --phase swap < scripts/compact_bus_archive.py
# check the history pages, then
docker exec -i irish_bus_daemon python - --expected-db ireland_public \
    --phase drop < scripts/compact_bus_archive.py
```

Each phase resumes where it stopped and can be rerun. `--archive` limits a run
to one table and `--limit-hours` stops the copy early. Progress lives in
`bus_storage_backfill_progress` under `compact:<archive>`, and the number of
copied rows under `compact:<archive>:rows`. Until the drop phase,
`<archive>_legacy` keeps the original rows. Drop refuses to run unless the new
table holds exactly the recorded number of copied rows up to the last legacy
row.

### Working-table upkeep

`bus_delay_samples` and `bus_trip_update_freshness` keep seven days. Expiry
takes the oldest 5,000 expired trips at a time and checks them against the
trip archive only within their own time range. The earlier correlated check
decompressed every archive chunk older than a week (5.7 s planning and 167 s
per batch in November 2026), ran as a parallel query and failed on the
database container's 64 MB `/dev/shm`. Most runs failed, so the table held
9.5 days and 14 GB. The batch now comes from the index on `last_seen_at`.
The archive check runs inside a delete, so PostgreSQL 18 cannot parallelise
it. The same applies to the segment rollup, which deletes finished stops
and inserts the totals in one statement. Neither needs a worker override.
Each expiry pass takes batches for up to two minutes, so a backlog after
downtime clears within a few runs. Migration 021 vacuums the working tables
after 2% of a table is dead rather than the default 20%.

In [the synthetic benchmark](https://github.com/semyonfox/irish-rail-nabber/issues/156),
three concurrent seven-day route rankings with parallel hash joins used
65.7 MiB on a larger mount. One failed at 64 MiB. Bus Insights and the
stop archive checksum used little shared memory alone, but both failed
when the test left only 220 KiB free. Their serial plans still finished.

A poll can finish after its timetable retires, which leaves those vehicles in
`bus_vehicle_positions` with no active timetable to replace them. The same
upkeep run deletes them once their final poll is in the vehicle archive. Before
this, 76,068 rows had built up by December 2026, and 7,803 of them had never
reached the archive.

Space freed this way is reused but not returned. A fresh primary key on
`bus_delay_samples` takes about 114 bytes a row against 225 in production
after the backlog, so once expiry has caught up, rebuild the bloated keys
without blocking writes:

```sql
REINDEX INDEX CONCURRENTLY bus_delay_samples_pkey;
REINDEX INDEX CONCURRENTLY bus_trip_update_freshness_pkey;
REINDEX INDEX CONCURRENTLY bus_stop_live_pkey;
```

## Published NTA performance

The NTA publishes route statistics for its PSO bus contracts on a
[public dashboard](https://www.nationaltransport.ie/public-transport-services/public-transport-contracts/operator-performance/pso-bus-performance-dashboard/pso-bus-performance-dashboard/).
`import_bus_performance.py` copies them into `bus_published_performance`, and
`/data?view=nta` shows them with search, contract and year filters and a
per-route trend. The bus route pages link to it.

These are reporting-period aggregates, not observations. Each record covers one
route in one contract for one of the NTA's 13 four-week periods. Low-frequency
routes report punctuality and departure counts, high-frequency routes report
excess passenger waiting time, and both report planned, operated and lost
kilometres. The NTA's punctuality window runs from one minute early to five
minutes 59 seconds late, so it is not comparable with the five-minute target
used for collected predictions. Nothing is written to the realtime tables or
`bus_delay_histogram`.

The importer reads three bulk tables from the dashboard's public
publish-to-web endpoint. It does not use the NTA realtime key or its request
budget. That endpoint is undocumented, so the importer refuses any response
whose columns, row layout, periods or metric ranges differ from what it
expects, and any truncated page. A failed run changes nothing. Missing metrics
stay null, and a period with no departures is not reported as 0% on time. The
EWT table labels the Bus Éireann DAC contract "Bus Éireann", which is mapped
back to "Bus Éireann DAC". The raw responses keep the original labels.

Each snapshot is identified by a hash of its normalised records. Replaying the
same snapshot inserts nothing. A changed snapshot is stored beside the earlier
ones and becomes the active one in the same transaction, so the page never
shows a partial import. Earlier snapshots stay in the database for comparison.

### Running an import

The import is manual. It reads no database credentials. It writes a SQL file
that you review and then apply.

1. Prepare the SQL on any machine with `requirements.txt` installed. Source
   responses are cached in the directory you give, and `--refresh` downloads a
   new snapshot instead of reusing them.

   ```bash
   python3 import_bus_performance.py \
     --directory ~/nta-published-cache \
     --refresh \
     --output /tmp/nta-published.sql
   ```

   It prints the record count, contracts and first and last periods. The first
   import in September 2026 had about 11,500 records for 443 route contracts,
   from 2024 P1. Stop if the numbers look wrong.

2. Apply it to production. Migration 018 creates the tables during deploy, so
   they already exist.

   ```bash
   docker exec -i irish_rail_db \
     psql -X -v ON_ERROR_STOP=1 -U irish_data -d ireland_public \
     < /tmp/nta-published.sql
   ```

   The file runs in one transaction with a 120-second timeout and checks its
   own record count before committing.

3. The page updates within five minutes, when the API cache expires.

To return to an earlier snapshot, change which row in `bus_published_imports`
has `is_active` set. At most one may be active.

### Tests

```bash
python3 -m unittest test_bus_performance_import
```

The database replay test runs only against a disposable Postgres container
that you name. It never reads `DATABASE_URL`.

```bash
docker run -d --name nta-published-test -e POSTGRES_PASSWORD=test postgres:18
BUS_PUBLISHED_TEST_CONTAINER=nta-published-test \
  python3 -m unittest test_bus_performance_import
docker rm -f nta-published-test
```

## Official references

- [GTFS `shapes.txt` reference](https://gtfs.org/documentation/schedule/reference/#shapestxt)
- [NTA GTFS dataset](https://data.gov.ie/dataset/nta-gtfs)
- [NTA GTFS-Realtime migration and ID guidance](https://www.nationaltransport.ie/news/attention-developers-upgrade-to-gtfs-realtime-api/)
- [NTA fair-usage policy](https://developer.nationaltransport.ie/usagepolicy)

## Persistent bulk archive and regional coverage

The database already stores the imported national schedule and current realtime
snapshots. API requests read that state rather than calling NTA for each visitor.
The bus collector keeps each successfully imported ZIP under
`BUS_GTFS_ARCHIVE_DIRECTORY/versions`, named by its content SHA-256. It also
atomically updates the latest copy for each configured source URL. Failed imports
leave those files alone. The complete ZIP retains
calendar files and other source tables even when the importer does not use them.
An upstream outage leaves the imported database schedule available. The collector
does not activate an older archive automatically, because its IDs may no longer
match current realtime data.

Regional bus and coach route types are accepted on subsequent new feed imports,
alongside ordinary buses. Existing imported versions remain immutable. A separate
operator ZIP must not replace the matching realtime schedule simply to add routes:
its IDs may collide or fail to match NTA's live feed. Additional independent feeds
need separate source/version handling before they can be combined safely.

Route types: [published extended GTFS types](https://developers.google.com/transit/gtfs/reference/extended-route-types).

The matching ZIP inspected on 13 September 2026 contained 382 bus routes:
197 Bus Éireann, 5 Bus Éireann Waterford, 116 Dublin Bus and 64 Go-Ahead Ireland.
All used route type 3, so accepting extended types does not add routes to that
particular archive. It prepares the importer for regional/coach feeds using those
codes; it does not create live coverage where the operator publishes none.

NTA's [download catalogue](https://www.transportforireland.ie/transitData/PT_Data.html)
also lists [all operators](https://www.transportforireland.ie/transitData/Data/GTFS_All.zip),
[Local Link](https://www.transportforireland.ie/transitData/Data/GTFS_Local_Link.zip),
[Citylink](https://www.transportforireland.ie/transitData/Data/GTFS_Citylink.zip),
Aircoach, JJ Kavanagh, Wexford Bus and smaller operators as separate schedule
archives. These are candidates for additional scheduled coverage, not evidence of
additional realtime positions. They are not automatically imported alongside the
matching realtime schedule by this collector.
