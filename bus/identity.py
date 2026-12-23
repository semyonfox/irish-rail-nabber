"""Keys and content hashes that decide whether a realtime row is new."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from bus.values import optional_text, parse_gtfs_time


def _json_hash_default(value: object) -> str:
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


_HASH_ENCODER_PRESORTED = json.JSONEncoder(
    sort_keys=False,
    separators=(",", ":"),
    ensure_ascii=False,
    default=_json_hash_default,
)
_HASH_ENCODER_SORTED = json.JSONEncoder(
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    default=_json_hash_default,
)


def stable_payload_hash(fields: Mapping[str, object], *, presorted: bool = False) -> str:
    encoder = _HASH_ENCODER_PRESORTED if presorted else _HASH_ENCODER_SORTED
    return hashlib.sha256(encoder.encode(fields).encode("utf-8")).hexdigest()


# keep the archive hash conversion in sync with scripts/compact_bus_archive.py
# so old and new rows use the same fingerprint representation
# ADR-0004
ARCHIVE_HASH_SQL = "('x' || left(%s, 16))::bit(64)::bigint"


async def archive_hash_placeholder(connection: Any, table: str) -> str:
    """Return the VALUES placeholder for update_hash in an archive table.

    The archive is compacted by an operator script while the daemon runs, so
    the column can be hex text before the swap and bigint after it.
    """
    cursor = await connection.execute(
        """SELECT format_type(atttypid, atttypmod) FROM pg_attribute
           WHERE attrelid = to_regclass(%s) AND attname = 'update_hash'
             AND NOT attisdropped""",
        (table,),
    )
    row = await cursor.fetchone()
    return ARCHIVE_HASH_SQL if row is not None and row[0] == "bigint" else "%s"


def normalized_start_time(value: object) -> int | str | None:
    cleaned = optional_text(value)
    if cleaned is None:
        return None
    try:
        return parse_gtfs_time(cleaned)
    except ValueError:
        return cleaned


# NTA renumbers entity ids each poll. Exclude them so unchanged rows keep the same hash
# ADR-0004


def stop_update_fields_hash(
    trip_id: str | None,
    route_id: str | None,
    service_date: date | None,
    vehicle_id: str | None,
    trip_instance_key: str,
    stop_id: str | None,
    stop_sequence: int | None,
    schedule_relationship: str | None,
    arrival_time: datetime | None,
    departure_time: datetime | None,
    arrival_delay_seconds: int | None,
    departure_delay_seconds: int | None,
) -> str:
    return stable_payload_hash(
        {
            "arrival_delay_seconds": arrival_delay_seconds,
            "arrival_time": arrival_time,
            "departure_delay_seconds": departure_delay_seconds,
            "departure_time": departure_time,
            "route_id": route_id,
            "schedule_relationship": schedule_relationship,
            "service_date": service_date,
            "stop_id": stop_id,
            "stop_sequence": stop_sequence,
            "trip_id": trip_id,
            "trip_instance_key": trip_instance_key,
            "vehicle_id": vehicle_id,
        },
        presorted=True,
    )


def vehicle_position_fields_hash(
    vehicle_instance_key: str,
    vehicle_id: str | None,
    vehicle_label: str | None,
    license_plate: str | None,
    trip_instance_key: str,
    trip_id: str | None,
    route_id: str | None,
    service_date: date | None,
    schedule_relationship: str,
    latitude: float | None,
    longitude: float | None,
    bearing: float | None,
    speed: float | None,
    current_stop_sequence: int | None,
    stop_id: str | None,
    current_status: str | None,
    congestion_level: str | None,
    occupancy_status: str | None,
    occupancy_percentage: int | None,
) -> str:
    return stable_payload_hash(
        {
            "bearing": bearing,
            "congestion_level": congestion_level,
            "current_status": current_status,
            "current_stop_sequence": current_stop_sequence,
            "latitude": latitude,
            "license_plate": license_plate,
            "longitude": longitude,
            "occupancy_percentage": occupancy_percentage,
            "occupancy_status": occupancy_status,
            "route_id": route_id,
            "schedule_relationship": schedule_relationship,
            "service_date": service_date,
            "speed": speed,
            "stop_id": stop_id,
            "trip_id": trip_id,
            "trip_instance_key": trip_instance_key,
            "vehicle_id": vehicle_id,
            "vehicle_instance_key": vehicle_instance_key,
            "vehicle_label": vehicle_label,
        },
        presorted=True,
    )


def make_trip_key(
    entity_id: str | None,
    trip_id: str | None,
    route_id: str | None,
    service_date: date | None,
    start_time: int | str | None,
    vehicle_id: str | None,
) -> str:
    # NTA entity ids are poll positions and can split one trip into several keys.
    # Prefer the dated or timed descriptor and fall back for added trips without one
    # ADR-0004
    if trip_id is not None and (service_date is not None or start_time is not None):
        fields: dict[str, object] = {
            "service_date": service_date,
            "start_time": start_time,
            "trip_id": trip_id,
        }
    elif entity_id is not None:
        fields = {
            "entity_id": entity_id,
            "service_date": service_date,
            "start_time": start_time,
        }
    elif any((trip_id, route_id, service_date, start_time)):
        fields = {
            "route_id": route_id,
            "service_date": service_date,
            "start_time": start_time,
            "trip_id": trip_id,
        }
    else:
        fields = {"vehicle_id": vehicle_id}
    return stable_payload_hash(fields, presorted=True)


def make_vehicle_key(
    vehicle_id: str | None,
    vehicle_label: str | None,
    entity_id: str | None,
    trip_instance_key: str,
) -> str:
    if vehicle_id is not None:
        fields: dict[str, object] = {"vehicle_id": vehicle_id}
    elif vehicle_label is not None:
        fields = {"vehicle_label": vehicle_label}
    elif entity_id is not None:
        fields = {"entity_id": entity_id}
    else:
        fields = {"trip_instance_key": trip_instance_key}
    return stable_payload_hash(fields, presorted=True)
