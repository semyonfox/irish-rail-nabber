# Recovering old train calls

Use this for gaps in retrospective history. The archive can return times long after the journey and can change an automatic flag to false. A false flag means the source no longer confirms an automatic observation. It does not establish who entered a time.

Migration 031 creates one table, `rail_backfill_calls`. It can run before the release containing 028 to 030 because it has no dependencies on them. Use the command below to run just that file. The normal migration runner can repeat it later. Deploy the branch through the release with the preceding migrations.

The collector and API never read this table. Keep it out of punctuality counts, usual delays, arrival ranges, recent disruption checks, replays and training. A future history view should prefer live data, check the last automatic movement, hide impossible times and label the remaining non-automatic times as unverified. Keep `fetched_at` as the UTC instant of recovery. No historical expected times or stop status are saved.

## Prepare a private plan

Use the headerless daily movement exports in the arrival replay format, one gzip CSV per service date including empty days. Keep all inputs, plans, run IDs and logs outside the checkout.

```bash
python -m rail.backfill_plan "$work/gaps.csv" "$exports/early" "$exports/full"
```

Each line is a date, train code and reason. Use the last report by 04:00 Dublin time the next day. A missing destination or arrival takes precedence over a missing stop arrival or departure. An absent train is a hypothesis from at least two of the four neighbouring weeks on the same weekday. It may have been cancelled or absent from the timetable.

## Run

Use the collector environment with `DATABASE_URL` set. Set `work` to a persistent private directory containing the plan. Set `disk` to the PostgreSQL data directory or a directory with just its real `PG_VERSION` file bind-mounted read-only. Free space is measured on the file's filesystem. Without `--disk`, the server's data directory must be mounted at its original path.

```bash
python -m rail.backfill --init --apply
mkdir -p "$work/state"
test -s "$work/state/id" || cat /proc/sys/kernel/random/uuid > "$work/state/id"
batch=$(cat "$work/state/id")
args=(--plan "$work/gaps.csv" --batch "$batch" --state "$work/state" --disk "$disk" \
      --start 2026-10-25 --end 2026-12-23)
python -m rail.backfill "${args[@]}" --limit 5
python -m rail.backfill "${args[@]}" --limit 19239 --apply
```

The preview makes real requests and writes nothing. The limit counts requests per invocation. Without a limit it stops at ten. The default takes only journeys with a known destination and a missing final, newest dates first. It also recovers missing observations on those journeys. Cobh and Midleton are excluded. The optional `--all-gaps` includes partial and inferred journeys, where the destination may only become known after a request. Keep this off for the first run. Each invocation accepts up to 60 service dates after the overnight close and 12 hours of follow-ups.

Only one process can hold the database lock. Requests start at least two seconds after the last reply. HTTP errors, a five-second timeout, five unusable journeys in a row and less than 10 GiB free stop the run. It pauses while a collector poll has failed or gone stale, and stops if that lasts 30 minutes. It does the same if the median duration of the last three polls exceeds both twice the previous 30 polls' median and that median plus 250 ms, for any of the four live feeds. A server load of 12 or more, or less than 6 GiB of available memory, pauses it in the same way.

Stop with Ctrl-C. Investigate any failure before repeating the same command with the same ID and state directory. Each train commits atomically. The table records successful additions and the local `.empty` journal records journeys with nothing to add. A journey is skipped and logged if its response is malformed or its route or timetable differs from the live record. A stop that became the origin, the destination or cancelled during the day is not a conflict. A failed request remains pending. Losing the journal can repeat empty requests. No existing records are updated.

## Undo

Stop the run first. The first command counts rows and the second removes just that run. It checks for cascading actions before deleting. Keep the table in place. Use a fresh ID for a new run.

```bash
python -m rail.backfill --undo "$batch"
python -m rail.backfill --undo "$batch" --apply
```

For the database tests, point `RAIL_BACKFILL_TEST_SOCKET` at a disposable local PostgreSQL socket and run `python -m unittest test_feed_health.py test_rail_movements.py`. These tests use temporary tables and recorded examples only.
