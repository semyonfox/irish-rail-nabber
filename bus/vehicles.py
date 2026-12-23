"""Store the live vehicle snapshot and its history."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from bus.common import INSERT_BATCH_ROWS, in_batches
from bus.identity import archive_hash_placeholder
from bus.realtime import ParsedVehiclePosition

VEHICLE_SQL = """INSERT INTO bus_vehicle_positions
    (feed_version_id, vehicle_instance_key, entity_id, vehicle_id,
     vehicle_label, license_plate, trip_instance_key, trip_id, route_id,
     service_date, schedule_relationship, latitude, longitude, bearing,
     speed, current_stop_sequence, stop_id, current_status,
     congestion_level, occupancy_status, occupancy_percentage,
     update_hash, source_timestamp, fetched_at, last_seen_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (feed_version_id, vehicle_instance_key) DO UPDATE SET
        entity_id = EXCLUDED.entity_id,
        vehicle_id = EXCLUDED.vehicle_id,
        vehicle_label = EXCLUDED.vehicle_label,
        license_plate = EXCLUDED.license_plate,
        trip_instance_key = EXCLUDED.trip_instance_key,
        trip_id = EXCLUDED.trip_id,
        route_id = EXCLUDED.route_id,
        service_date = EXCLUDED.service_date,
        schedule_relationship = EXCLUDED.schedule_relationship,
        latitude = EXCLUDED.latitude,
        longitude = EXCLUDED.longitude,
        bearing = EXCLUDED.bearing,
        speed = EXCLUDED.speed,
        current_stop_sequence = EXCLUDED.current_stop_sequence,
        stop_id = EXCLUDED.stop_id,
        current_status = EXCLUDED.current_status,
        congestion_level = EXCLUDED.congestion_level,
        occupancy_status = EXCLUDED.occupancy_status,
        occupancy_percentage = EXCLUDED.occupancy_percentage,
        source_timestamp = COALESCE(
            EXCLUDED.source_timestamp,
            bus_vehicle_positions.source_timestamp
        ),
        fetched_at = CASE
            WHEN bus_vehicle_positions.update_hash IS DISTINCT FROM
                 EXCLUDED.update_hash THEN EXCLUDED.fetched_at
            ELSE bus_vehicle_positions.fetched_at
        END,
        update_hash = EXCLUDED.update_hash,
        last_seen_at = EXCLUDED.last_seen_at"""

VEHICLE_OBSERVATION_SQL = """INSERT INTO bus_vehicle_observations
    (feed_version_id, vehicle_instance_key, entity_id, vehicle_id,
     vehicle_label, license_plate, trip_instance_key, trip_id, route_id,
     service_date, schedule_relationship, latitude, longitude, bearing,
     speed, current_stop_sequence, stop_id, current_status,
     congestion_level, occupancy_status, occupancy_percentage,
     update_hash, source_timestamp, fetched_at, last_seen_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, {update_hash}, %s, %s, %s)
    ON CONFLICT (fetched_at, feed_version_id, vehicle_instance_key)
    DO NOTHING"""


async def store_vehicle_positions(
    pool: Any,
    feed_version_id: int,
    positions: Sequence[ParsedVehiclePosition],
    fetched_at: datetime,
) -> None:
    """Replace the current FULL_DATASET vehicle snapshot and refresh freshness."""

    async with pool.connection() as connection:
        async with connection.transaction():
            observation_statement = VEHICLE_OBSERVATION_SQL.format(
                update_hash=await archive_hash_placeholder(
                    connection, "bus_vehicle_observations"
                )
            )
            async with connection.cursor() as cursor:
                rows = [
                    position.database_row(feed_version_id, fetched_at)
                    for position in positions
                ]
                for batch in in_batches(rows, INSERT_BATCH_ROWS):
                    await cursor.executemany(VEHICLE_SQL, batch)
                for batch in in_batches(rows, INSERT_BATCH_ROWS):
                    await cursor.executemany(observation_statement, batch)

            current_keys = [position.vehicle_instance_key for position in positions]
            if current_keys:
                await connection.execute(
                    """DELETE FROM bus_vehicle_positions
                       WHERE feed_version_id = %s
                         AND NOT (vehicle_instance_key = ANY(%s))""",
                    (feed_version_id, current_keys),
                )
            else:
                await connection.execute(
                    "DELETE FROM bus_vehicle_positions WHERE feed_version_id = %s",
                    (feed_version_id,),
                )
