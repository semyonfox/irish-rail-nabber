"""Roll finished trips into segment totals and expire old working rows."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

from bus.common import FEED_SOURCE, STATIC_IMPORT_LOCK, UTC
from bus.timetable_delta import retire_lineages

logger = logging.getLogger(__name__)

# trips expire in batches, and a run keeps going while it finds full batches
# so a backlog after downtime clears in hours rather than days
EXPIRY_BATCH_TRIPS = 5_000
EXPIRY_RUN_SECONDS = 120

# retired versions that still hold stop times and no live trip. probing the
# primary key per version avoids scanning millions of stop times every pass
RETIRED_TIMETABLES_SQL = """SELECT version.id FROM transit_feed_versions version
   WHERE version.source = %s AND NOT version.is_active
     AND EXISTS (SELECT 1 FROM bus_stop_times st WHERE st.feed_version_id = version.id)
     AND NOT EXISTS (
         SELECT 1 FROM bus_stop_live live WHERE live.feed_version_id = version.id
     )
     AND version.timetable_base_id IS NULL
     AND NOT EXISTS (SELECT FROM transit_feed_versions child WHERE child.timetable_base_id = version.id)"""

# ADR-0004
BUS_GAIN_BUCKET_EDGES = [-300, -120, -60, -30, 0, 30, 60, 120, 300]

# fold finished trips into stop-to-stop totals in the same statement that deletes
# them from the live table so a failed rollup preserves the source rows
# ADR-0004
BUS_SEGMENT_ROLLUP_SQL = f"""
WITH finished AS (
    DELETE FROM bus_stop_live live
    WHERE NOT EXISTS (
        SELECT 1 FROM bus_trip_update_freshness freshness
        WHERE freshness.feed_version_id = live.feed_version_id
          AND freshness.trip_instance_key = live.trip_instance_key
          AND freshness.last_seen_at >= NOW() - INTERVAL '30 minutes'
    )
    RETURNING live.feed_version_id, live.trip_instance_key, live.stop_key, live.trip_id,
              live.route_id, live.service_date, live.stop_id, live.stop_sequence,
              live.schedule_relationship, live.arrival_delay_seconds,
              live.departure_delay_seconds
), legs AS (
    SELECT f.feed_version_id, f.route_id, f.service_date,
           f.stop_id AS from_stop_id,
           lead(f.stop_id) OVER trip AS to_stop_id,
           lead(f.stop_sequence) OVER trip - f.stop_sequence AS step,
           COALESCE(st.departure_seconds, st.arrival_seconds) AS left_scheduled,
           lead(COALESCE(st.arrival_seconds, st.departure_seconds)) OVER trip
               AS reached_scheduled,
           COALESCE(f.departure_delay_seconds, f.arrival_delay_seconds) AS left_delay,
           lead(COALESCE(f.arrival_delay_seconds, f.departure_delay_seconds)) OVER trip
               AS reached_delay,
           seen.last_seen_at AS trip_last_seen,
           -- a timetable switch leaves a frozen copy of running trips under the old version
           -- skip legs the active version will count after pairing stops so the old copy
           -- keeps legs the new version cannot reconstruct
           -- ADR-0004
           EXISTS (
               SELECT 1 FROM bus_stop_live current
               WHERE current.feed_version_id = (
                         SELECT id FROM transit_feed_versions
                         WHERE source = '{FEED_SOURCE}' AND is_active
                     )
                 AND current.feed_version_id <> f.feed_version_id
                 AND current.trip_instance_key = f.trip_instance_key
                 AND current.stop_key = f.stop_key
           ) AS from_tracked_elsewhere
    FROM finished f
    JOIN bus_trip_update_freshness seen
      ON seen.feed_version_id = f.feed_version_id
     AND seen.trip_instance_key = f.trip_instance_key
    JOIN bus_timetable_stop_times st
      ON st.feed_version_id = f.feed_version_id
     AND st.trip_id = f.trip_id
     AND st.stop_sequence = f.stop_sequence
    WHERE f.stop_id IS NOT NULL
      AND COALESCE(f.schedule_relationship, 'SCHEDULED') = 'SCHEDULED'
      AND seen.schedule_relationship <> 'CANCELED'

    -- trip_id as well, since rows keyed before trip keys were fixed can mix trips
    WINDOW trip AS (PARTITION BY f.feed_version_id, f.trip_instance_key, f.trip_id
                    ORDER BY f.stop_sequence)
), clean AS (
    SELECT feed_version_id, route_id, service_date, from_stop_id, to_stop_id,
           -- GTFS times run past 24:00 for trips after midnight
           (left_scheduled / 3600 % 24)::smallint AS hour_local,
           reached_delay - left_delay AS gain,
           reached_scheduled - left_scheduled AS scheduled_run
    FROM legs
    WHERE step = 1
      AND NOT from_tracked_elsewhere
      AND service_date IS NOT NULL
      AND left_delay IS NOT NULL AND reached_delay IS NOT NULL
      AND left_scheduled IS NOT NULL AND reached_scheduled IS NOT NULL
      -- only legs the bus was due to finish while the feed still listed the
      -- trip. a trip that vanished early leaves forecasts for legs never run
      AND (service_date + make_interval(secs => reached_scheduled + reached_delay))
              AT TIME ZONE 'Europe/Dublin' <= trip_last_seen + INTERVAL '5 minutes'
), bucketed AS (
    SELECT *, width_bucket(gain, ARRAY{BUS_GAIN_BUCKET_EDGES}) AS bucket
    FROM clean
    WHERE abs(gain) <= 1800
      AND scheduled_run BETWEEN 0 AND 7200
      AND scheduled_run + gain >= 0
), rolled AS (
    INSERT INTO bus_segment_delay_hourly AS segment (
        service_date, hour_local, from_stop_id, to_stop_id, feed_version_id,
        trips, gain_sum_s, gain_pos_sum_s, gain_sq_sum, max_gain_s,
        run_sum_s, sched_run_sum_s, gain_hist, route_ids
    )
    SELECT service_date, hour_local, from_stop_id, to_stop_id, max(feed_version_id),
           count(*), sum(gain), sum(GREATEST(gain, 0)), sum(gain::bigint * gain),
           max(gain), sum(scheduled_run + gain), sum(scheduled_run),
           ARRAY[count(*) FILTER (WHERE bucket = 0),
               count(*) FILTER (WHERE bucket = 1),
               count(*) FILTER (WHERE bucket = 2),
               count(*) FILTER (WHERE bucket = 3),
               count(*) FILTER (WHERE bucket = 4),
               count(*) FILTER (WHERE bucket = 5),
               count(*) FILTER (WHERE bucket = 6),
               count(*) FILTER (WHERE bucket = 7),
               count(*) FILTER (WHERE bucket = 8),
               count(*) FILTER (WHERE bucket = 9)],
           array_agg(DISTINCT route_id) FILTER (WHERE route_id IS NOT NULL)
    FROM bucketed
    GROUP BY 1, 2, 3, 4
    ON CONFLICT (service_date, hour_local, from_stop_id, to_stop_id)
    DO UPDATE SET
        feed_version_id = GREATEST(segment.feed_version_id, EXCLUDED.feed_version_id),
        trips = segment.trips + EXCLUDED.trips,
        gain_sum_s = segment.gain_sum_s + EXCLUDED.gain_sum_s,
        gain_pos_sum_s = segment.gain_pos_sum_s + EXCLUDED.gain_pos_sum_s,
        gain_sq_sum = segment.gain_sq_sum + EXCLUDED.gain_sq_sum,
        max_gain_s = GREATEST(segment.max_gain_s, EXCLUDED.max_gain_s),
        run_sum_s = segment.run_sum_s + EXCLUDED.run_sum_s,
        sched_run_sum_s = segment.sched_run_sum_s + EXCLUDED.sched_run_sum_s,
        gain_hist = ARRAY(
            SELECT old + new
            FROM unnest(segment.gain_hist, EXCLUDED.gain_hist) AS counts(old, new)
        ),
        route_ids = ARRAY(
            SELECT DISTINCT unnest(segment.route_ids || EXCLUDED.route_ids) ORDER BY 1
        )
    RETURNING 1
)
SELECT (SELECT count(*) FROM finished), (SELECT count(*) FROM rolled)
"""


async def prune_working_tables(pool: Any) -> None:
    """Roll up and expire working rows, once migration 016 has dropped the old table."""

    async with pool.connection() as connection:
        async with connection.transaction():
            legacy = await connection.execute(
                "SELECT to_regclass('public.bus_stop_updates') IS NOT NULL"
            )
            if (await legacy.fetchone())[0]:
                return
            # use the same shared-memory workaround as the expiry loop below
            await connection.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            live = await connection.execute(BUS_SEGMENT_ROLLUP_SQL)
            finished_stops, rolled_segments = await live.fetchone() or (0, 0)

        # an old timetable is dropped once its last live trip has been rolled
        # up. the import lock stops this racing a timetable being reactivated
        async with connection.transaction():
            await _drop_retired_timetables(connection)

        samples, trips = await _expire_trips(connection)

        if finished_stops or samples or trips:
            logger.info(
                "expired %s live bus states into %s segment-hours, "
                "%s delay samples, %s trip freshness rows",
                finished_stops,
                rolled_segments,
                samples,
                trips,
            )


async def _drop_retired_timetables(connection: Any) -> None:
    # the daily import holds this lock for its whole transaction, so
    # skip and try again next pass rather than wait it out
    locked = await (
        await connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
            (STATIC_IMPORT_LOCK,),
        )
    ).fetchone()
    if not locked or not locked[0]:
        return

    await retire_lineages(connection)
    retired_ids = await connection.execute(
        RETIRED_TIMETABLES_SQL, (FEED_SOURCE,)
    )
    for (retired_id,) in await retired_ids.fetchall():
        retired = await connection.execute(
            "DELETE FROM bus_stop_times WHERE feed_version_id = %s",
            (retired_id,),
        )
        logger.info(
            "pruned %s stop times from retired timetable %s",
            retired.rowcount,
            retired_id,
        )

    snapshots = await connection.execute(
        """SELECT DISTINCT p.feed_version_id, p.last_seen_at
           FROM bus_vehicle_positions p
           JOIN transit_feed_versions v ON v.id = p.feed_version_id
           WHERE v.source = %s AND NOT v.is_active""",
        (FEED_SOURCE,),
    )
    for version_id, seen_at in await snapshots.fetchall():
        await connection.execute(
            """DELETE FROM bus_vehicle_positions p
               USING bus_vehicle_observations a
               WHERE p.feed_version_id = %s AND p.last_seen_at = %s
                 AND a.fetched_at = %s
                 AND a.feed_version_id = p.feed_version_id
                 AND a.vehicle_instance_key = p.vehicle_instance_key""",
            (version_id, seen_at, seen_at),
            prepare=False,
        )


async def _expire_trips(connection: Any) -> tuple[int, int]:
    samples = trips = 0
    deadline = time.monotonic() + EXPIRY_RUN_SECONDS
    # moves past a batch whose trips were never archived, so they
    # can't hold back everything expiring after them
    after = datetime(1970, 1, 1, tzinfo=UTC)
    while True:
        async with connection.transaction():
            # parallel workers exhausted the database container's 64 MB of shared memory
            await connection.execute(
                "SET LOCAL max_parallel_workers_per_gather = 0"
            )
            await connection.execute(
                """CREATE TEMP TABLE expired_bus_trips ON COMMIT DROP AS
                   SELECT feed_version_id, trip_instance_key, last_seen_at
                   FROM bus_trip_update_freshness
                   WHERE last_seen_at < NOW() - INTERVAL '168 hours'
                     AND last_seen_at > %s
                   ORDER BY last_seen_at
                   LIMIT %s""",
                (after, EXPIRY_BATCH_TRIPS),
            )
            bounds = await connection.execute(
                """SELECT count(*), min(last_seen_at), max(last_seen_at)
                   FROM expired_bus_trips"""
            )
            candidates, earliest, latest = await bounds.fetchone()
            if not candidates:
                break
            # expire a trip only after its final state is archived. Bound the
            # lookup so TimescaleDB can exclude unrelated archive chunks
            # ADR-0004
            await connection.execute(
                """DELETE FROM expired_bus_trips expired
                   WHERE NOT EXISTS (
                       SELECT 1 FROM bus_trip_observations archive
                       WHERE archive.last_seen_at BETWEEN %s AND %s
                         AND archive.last_seen_at = expired.last_seen_at
                         AND archive.feed_version_id = expired.feed_version_id
                         AND archive.trip_instance_key = expired.trip_instance_key
                   )""",
                (earliest, latest),
                prepare=False,
            )
            await connection.execute("ANALYZE expired_bus_trips")
            deleted_samples = await connection.execute(
                """DELETE FROM bus_delay_samples sample
                   USING expired_bus_trips expired
                   WHERE sample.feed_version_id = expired.feed_version_id
                     AND sample.trip_instance_key = expired.trip_instance_key"""
            )
            deleted_trips = await connection.execute(
                """DELETE FROM bus_trip_update_freshness freshness
                   USING expired_bus_trips expired
                   WHERE freshness.feed_version_id = expired.feed_version_id
                     AND freshness.trip_instance_key = expired.trip_instance_key"""
            )
        samples += deleted_samples.rowcount
        trips += deleted_trips.rowcount
        if deleted_trips.rowcount < candidates:
            logger.warning(
                "%s expired bus trips have no archived final state, "
                "leaving them in place",
                candidates - deleted_trips.rowcount,
            )
        if not deleted_trips.rowcount:
            after = latest
        if candidates < EXPIRY_BATCH_TRIPS or time.monotonic() > deadline:
            break

    return samples, trips
