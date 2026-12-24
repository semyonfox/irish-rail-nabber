"""Store stop predictions, delay samples and the delay histogram."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from bus.common import INSERT_BATCH_ROWS, in_batches
from bus.identity import archive_hash_placeholder
from bus.realtime import ParsedStopUpdate, ParsedTripFreshness


def bus_poll_delay_histogram(
    updates: Sequence[ParsedStopUpdate],
    trip_freshness: Sequence[ParsedTripFreshness],
) -> list[tuple[str, str, int, int]]:
    """Count each reported prediction once per poll without archiving repeats."""

    trip_relationships = {
        trip.trip_instance_key: trip.schedule_relationship.upper()
        for trip in trip_freshness
    }
    excluded = {"CANCELED", "CANCELLED", "DELETED"}
    skipped = {"SKIPPED", "NO_DATA", *excluded}
    counts: Counter[tuple[str, str, int]] = Counter()
    for update in updates:
        delay = update.delay_seconds
        if delay is None:
            continue
        if trip_relationships.get(update.trip_instance_key, "SCHEDULED") in excluded:
            continue
        if (update.schedule_relationship or "SCHEDULED").upper() in skipped:
            continue
        counts[("network", "", delay)] += 1
        if update.route_id is not None:
            counts[("route", update.route_id, delay)] += 1
        if update.stop_id is not None:
            counts[("stop", update.stop_id, delay)] += 1
    return [(*scope, count) for scope, count in sorted(counts.items())]


LEGACY_UPDATE_SQL = """INSERT INTO bus_stop_updates
    (feed_version_id, entity_id, trip_id, route_id, service_date,
     vehicle_id, trip_instance_key, stop_id, stop_sequence,
     schedule_relationship, arrival_time, departure_time,
     arrival_delay_seconds, departure_delay_seconds, update_hash,
     source_timestamp, fetched_at, last_seen_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s)
    ON CONFLICT (feed_version_id, update_hash) DO UPDATE SET
        last_seen_at = EXCLUDED.last_seen_at,
        source_timestamp = COALESCE(
            EXCLUDED.source_timestamp, bus_stop_updates.source_timestamp
        )"""

LIVE_SQL = """WITH timetable_stop AS (
    SELECT stop_id FROM bus_stop_times
    WHERE feed_version_id = %s AND trip_id = %s AND stop_sequence = %s
)
    INSERT INTO bus_stop_live
    (feed_version_id, entity_id, trip_id, route_id, service_date,
     vehicle_id, trip_instance_key, stop_id, stop_sequence,
     schedule_relationship, arrival_time, departure_time,
     arrival_delay_seconds, departure_delay_seconds, update_hash,
     source_timestamp, fetched_at, last_seen_at, stop_key)
    VALUES (%s, %s, %s, %s, %s, %s, %s,
            COALESCE(%s, (SELECT stop_id FROM timetable_stop)),
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (feed_version_id, trip_instance_key, stop_key)
    DO UPDATE SET
        entity_id = EXCLUDED.entity_id,
        trip_id = EXCLUDED.trip_id,
        route_id = EXCLUDED.route_id,
        service_date = EXCLUDED.service_date,
        vehicle_id = EXCLUDED.vehicle_id,
        stop_id = EXCLUDED.stop_id,
        stop_sequence = EXCLUDED.stop_sequence,
        schedule_relationship = EXCLUDED.schedule_relationship,
        arrival_time = EXCLUDED.arrival_time,
        departure_time = EXCLUDED.departure_time,
        arrival_delay_seconds = EXCLUDED.arrival_delay_seconds,
        departure_delay_seconds = EXCLUDED.departure_delay_seconds,
        source_timestamp = CASE
            WHEN bus_stop_live.update_hash = EXCLUDED.update_hash
            THEN COALESCE(EXCLUDED.source_timestamp,
                          bus_stop_live.source_timestamp)
            ELSE EXCLUDED.source_timestamp
        END,
        fetched_at = CASE
            WHEN bus_stop_live.update_hash = EXCLUDED.update_hash
            THEN bus_stop_live.fetched_at
            ELSE EXCLUDED.fetched_at
        END,
        update_hash = EXCLUDED.update_hash,
        last_seen_at = EXCLUDED.last_seen_at"""
# the realtime filter resolves route IDs before writes. An unresolved ID
# needs a timetable lookup because delay samples cannot store a null route
# ADR-0004
DELAY_SQL = """INSERT INTO bus_delay_samples
    (feed_version_id, trip_instance_key, stop_key, route_id,
     delay_seconds, last_seen_at)
    VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (feed_version_id, trip_instance_key, stop_key)
    DO UPDATE SET
        route_id = EXCLUDED.route_id,
        delay_seconds = EXCLUDED.delay_seconds,
        last_seen_at = EXCLUDED.last_seen_at"""

DELAY_LOOKUP_SQL = """WITH incoming
    (feed_version_id, trip_instance_key, stop_key, trip_id, route_id,
     delay_seconds, last_seen_at)
    AS (VALUES (%s, %s, %s, %s, %s, %s, %s))
    INSERT INTO bus_delay_samples
    (feed_version_id, trip_instance_key, stop_key, route_id,
     delay_seconds, last_seen_at)
    SELECT incoming.feed_version_id, incoming.trip_instance_key,
           incoming.stop_key,
           COALESCE(incoming.route_id, trip.route_id),
           incoming.delay_seconds, incoming.last_seen_at
    FROM incoming
    LEFT JOIN bus_trips trip
      ON trip.feed_version_id = incoming.feed_version_id
     AND trip.trip_id = incoming.trip_id
    WHERE COALESCE(incoming.route_id, trip.route_id) IS NOT NULL
    ON CONFLICT (feed_version_id, trip_instance_key, stop_key)
    DO UPDATE SET
        route_id = EXCLUDED.route_id,
        delay_seconds = EXCLUDED.delay_seconds,
        last_seen_at = EXCLUDED.last_seen_at"""

FRESHNESS_SQL = """INSERT INTO bus_trip_update_freshness
    (feed_version_id, trip_instance_key, last_seen_at, source_timestamp,
     schedule_relationship, trip_id, service_date)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (feed_version_id, trip_instance_key) DO UPDATE SET
        trip_id = EXCLUDED.trip_id, service_date = EXCLUDED.service_date,
        last_seen_at = EXCLUDED.last_seen_at,
        source_timestamp = COALESCE(
            EXCLUDED.source_timestamp,
            bus_trip_update_freshness.source_timestamp
        ),
        schedule_relationship = EXCLUDED.schedule_relationship,
        trip_id = EXCLUDED.trip_id"""

STOP_OBSERVATION_SQL = """INSERT INTO bus_stop_observations
    (feed_version_id, entity_id, trip_id, route_id, service_date,
     vehicle_id, trip_instance_key, stop_id, stop_sequence,
     schedule_relationship, arrival_time, departure_time,
     arrival_delay_seconds, departure_delay_seconds, update_hash,
     source_timestamp, fetched_at, last_seen_at,
     trip_schedule_relationship)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, {update_hash}, %s, %s, %s, %s)
    ON CONFLICT (fetched_at, feed_version_id, update_hash) DO NOTHING"""

TRIP_OBSERVATION_SQL = """INSERT INTO bus_trip_observations
    (feed_version_id, trip_instance_key, last_seen_at, source_timestamp,
     schedule_relationship)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (last_seen_at, feed_version_id, trip_instance_key)
    DO NOTHING"""

HISTOGRAM_SQL = """INSERT INTO bus_delay_histogram
    (bucket, scope_kind, feed_version_id, scope_id,
     delay_seconds, sample_count, last_updated)
    VALUES (time_bucket(INTERVAL '1 hour', %s::timestamptz),
            %s, %s, %s, %s, %s, %s)
    ON CONFLICT (bucket, scope_kind, feed_version_id,
                 scope_id, delay_seconds)
    DO UPDATE SET
        sample_count = bus_delay_histogram.sample_count
            + EXCLUDED.sample_count,
        last_updated = GREATEST(
            bus_delay_histogram.last_updated,
            EXCLUDED.last_updated)"""


async def load_live_hashes(pool: Any, feed_version_id: int) -> dict[tuple[object, ...], str]:
    """Fingerprints of the stop states already stored, to spot changes after a restart."""

    async with pool.connection() as connection:
        cursor = await connection.execute(
            """SELECT live.trip_instance_key, live.stop_key,
                      live.update_hash
               FROM bus_stop_live live
               JOIN bus_trip_update_freshness freshness
                 ON freshness.feed_version_id = live.feed_version_id
                AND freshness.trip_instance_key = live.trip_instance_key
               WHERE live.feed_version_id = %s
                 AND freshness.last_seen_at >
                     NOW() - INTERVAL '30 minutes'""",
            (feed_version_id,),
        )
        saved_states = await cursor.fetchall()
    return {
        (feed_version_id, trip_instance_key, stop_key): update_hash
        for trip_instance_key, stop_key, update_hash in saved_states
    }


async def store_trip_updates(
    pool: Any,
    feed_version_id: int,
    current: Sequence[ParsedStopUpdate],
    changed: Sequence[ParsedStopUpdate],
    trip_freshness: Sequence[ParsedTripFreshness],
    fetched_at: datetime,
    *,
    write_legacy: bool,
) -> None:
    """Write one poll. Only changed stops are stored, the histogram counts them all."""

    async with pool.connection() as connection:
        async with connection.transaction():
            await _store_changes(
                connection,
                feed_version_id,
                changed,
                trip_freshness,
                fetched_at,
                write_legacy=write_legacy,
            )
            await _store_histogram(
                connection, feed_version_id, current, trip_freshness, fetched_at
            )


async def _store_changes(
    connection: Any,
    feed_version_id: int,
    changed: Sequence[ParsedStopUpdate],
    trip_freshness: Sequence[ParsedTripFreshness],
    fetched_at: datetime,
    *,
    write_legacy: bool,
) -> None:
    async with connection.cursor() as cursor:
        rows = [
            update.database_row(feed_version_id, fetched_at)
            for update in changed
        ]
        if write_legacy:
            for batch in in_batches(rows, INSERT_BATCH_ROWS):
                await cursor.executemany(LEGACY_UPDATE_SQL, batch)

        live_rows = [
            (
                feed_version_id,
                update.trip_id,
                update.stop_sequence,
                *row,
                update.stop_key,
            )
            for update, row in zip(changed, rows)
        ]
        for batch in in_batches(live_rows, INSERT_BATCH_ROWS):
            await cursor.executemany(LIVE_SQL, batch)

        delay_rows = []
        delay_lookups = []
        for update in changed:
            if update.delay_seconds is None:
                continue
            if update.route_id is None:
                delay_lookups.append(
                    (
                        feed_version_id,
                        update.trip_instance_key,
                        update.stop_key,
                        update.trip_id,
                        update.route_id,
                        update.delay_seconds,
                        fetched_at,
                    )
                )
            else:
                delay_rows.append(
                    (
                        feed_version_id,
                        update.trip_instance_key,
                        update.stop_key,
                        update.route_id,
                        update.delay_seconds,
                        fetched_at,
                    )
                )
        for batch in in_batches(delay_rows, INSERT_BATCH_ROWS):
            await cursor.executemany(DELAY_SQL, batch)
        for batch in in_batches(delay_lookups, INSERT_BATCH_ROWS):
            await cursor.executemany(DELAY_LOOKUP_SQL, batch)

        freshness_rows = [
            trip.database_row(feed_version_id, fetched_at)
            for trip in trip_freshness
        ]
        current_trips = [(*row, trip.trip_id, trip.service_date)
                         for row, trip in zip(freshness_rows, trip_freshness)]
        for batch in in_batches(current_trips, INSERT_BATCH_ROWS):
            await cursor.executemany(FRESHNESS_SQL, batch)

        trip_relationships = {
            trip.trip_instance_key: trip.schedule_relationship
            for trip in trip_freshness
        }
        observation_rows = [
            (*row, trip_relationships.get(update.trip_instance_key, "SCHEDULED"))
            for update, row in zip(changed, rows)
        ]
        observation_statement = STOP_OBSERVATION_SQL.format(
            update_hash=await archive_hash_placeholder(
                connection, "bus_stop_observations"
            )
        )
        for batch in in_batches(observation_rows, INSERT_BATCH_ROWS):
            await cursor.executemany(observation_statement, batch)
        for batch in in_batches(freshness_rows, INSERT_BATCH_ROWS):
            await cursor.executemany(TRIP_OBSERVATION_SQL, batch)


async def _store_histogram(
    connection: Any,
    feed_version_id: int,
    current: Sequence[ParsedStopUpdate],
    trip_freshness: Sequence[ParsedTripFreshness],
    fetched_at: datetime,
) -> None:
    histogram = bus_poll_delay_histogram(current, trip_freshness)
    if not histogram:
        return
    marker = await connection.execute(
        """INSERT INTO bus_histogram_polls
           (fetched_at, feed_version_id) VALUES (%s, %s)
           ON CONFLICT DO NOTHING RETURNING fetched_at""",
        (fetched_at, feed_version_id),
    )
    if await marker.fetchone() is None:
        return
    histogram_rows = [
        (
            fetched_at,
            kind,
            feed_version_id,
            scope_id,
            delay,
            count,
            fetched_at,
        )
        for kind, scope_id, delay, count in histogram
    ]
    async with connection.cursor() as cursor:
        for batch in in_batches(histogram_rows, INSERT_BATCH_ROWS):
            await cursor.executemany(HISTOGRAM_SQL, batch)
