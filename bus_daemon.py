#!/usr/bin/env python3
"""Collect NTA static GTFS and GTFS-Realtime bus updates.

The static feed is the identity boundary for realtime data. NTA may change
route, trip, and stop IDs whenever it publishes a new feed, so every imported
row and every realtime observation carries the matching feed version ID.

Runtime configuration:

* DATABASE_URL: PostgreSQL connection string (required)
* NTA_API_KEY: key sent only in the ``x-api-key`` request header (optional)
* NTA_GTFS_URL: static GTFS ZIP URL
* NTA_TRIP_UPDATES_URL: NTA v2 TripUpdates JSON URL
* NTA_VEHICLES_URL: NTA v2 Vehicles JSON URL
* NTA_GTFSR_URL: legacy name for the TripUpdates URL
* NTA_ALERTS_URL: NTA v2 Alerts JSON URL, polled at most every 10 minutes
* BUS_GTFS_ARCHIVE_DIRECTORY: optional directory for imported ZIP versions
* BUS_STATIC_REFRESH_SECONDS: static refresh period, default 86400
* BUS_REALTIME_INTERVAL_SECONDS: realtime period, clamped to at least 60
* BUS_WRITE_LEGACY_STOP_UPDATES: optional rollback write to the old table, default 0
* Bus stop prediction changes and trip freshness are retained indefinitely.
"""

from __future__ import annotations

import asyncio
import csv
import email.utils
import functools
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import signal
import shutil
import tempfile
import time
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from types import FrameType
from typing import Any, BinaryIO, cast

try:
    import aiohttp
except ModuleNotFoundError:
    aiohttp = None  # type: ignore[assignment]

try:
    import psycopg
except ModuleNotFoundError:
    psycopg = None  # type: ignore[assignment]

try:
    from psycopg_pool import AsyncConnectionPool, PoolTimeout
except ModuleNotFoundError:
    AsyncConnectionPool = None  # type: ignore[assignment,misc]
    PoolTimeout = None  # type: ignore[assignment,misc]


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

DEFAULT_GTFS_URL = (
    "https://www.transportforireland.ie/transitData/Data/GTFS_Realtime.zip"
)
DEFAULT_TRIP_UPDATES_URL = "https://api.nationaltransport.ie/gtfsr/v2/gtfsr?format=json"
DEFAULT_VEHICLES_URL = "https://api.nationaltransport.ie/gtfsr/v2/Vehicles?format=json"
DEFAULT_ALERTS_URL = "https://api.nationaltransport.ie/gtfsr/v2/Alerts?format=json"
# alerts take one slot of the shared one-request-a-minute token. notices are
# posted by hand, so ten minutes costs trip updates and vehicles very little
ALERTS_INTERVAL_SECONDS = 600
# NTA marks open-ended alerts with an end in the year 3000
OPEN_ENDED_ALERT_AFTER = datetime(2100, 1, 1, tzinfo=timezone.utc)
# Kept for imports and deployments which still use the old variable name.
DEFAULT_REALTIME_URL = DEFAULT_TRIP_UPDATES_URL
FEED_SOURCE = "nta_gtfs"
# Basic buses/trolleybuses and published extended coach and bus types.
BUS_ROUTE_TYPES = frozenset({3, 11, 800, *range(200, 210), *range(700, 717)})
DEFAULT_AGENCY_ID = "__default_agency__"
MIN_REALTIME_INTERVAL_SECONDS = 60
RATE_LIMIT_SAFETY_SECONDS = 1
DEFAULT_STATIC_REFRESH_SECONDS = 86_400
MAX_STATIC_DOWNLOAD_BYTES = 1_000_000_000
MAX_REALTIME_DOWNLOAD_BYTES = 64 * 1024 * 1024
COPY_BATCH_ROWS = 5_000
INSERT_BATCH_ROWS = 1_000
# trips expire in batches, and a run keeps going while it finds full batches
# so a backlog after downtime clears in hours rather than days
EXPIRY_BATCH_TRIPS = 5_000
EXPIRY_RUN_SECONDS = 120
STATIC_IMPORT_LOCK = "irish-rail-nabber:nta-static-feed"
MAX_RETRY_AFTER_SECONDS = 900.0
MAX_REALTIME_BACKOFF_SECONDS = 600.0
STATIC_RETRY_MAX_WAIT_SECONDS = 60.0

UTC = timezone.utc
DatabaseRow = tuple[object, ...]

# trips still running when a new timetable lands keep using the old version's
# stop times until they finish, or the segment rollup can't time them
PRUNE_STOP_TIMES_SQL = """DELETE FROM bus_stop_times
   WHERE feed_version_id IN (
       SELECT version.id FROM transit_feed_versions version
       WHERE version.source = %s AND version.id <> %s
         AND NOT EXISTS (
             SELECT 1 FROM bus_stop_live live WHERE live.feed_version_id = version.id
         )
   )"""

# retired versions that still hold stop times and no live trip. probing the
# primary key per version avoids scanning millions of stop times every pass
RETIRED_TIMETABLES_SQL = """SELECT version.id FROM transit_feed_versions version
   WHERE version.source = %s AND NOT version.is_active
     AND EXISTS (SELECT 1 FROM bus_stop_times st WHERE st.feed_version_id = version.id)
     AND NOT EXISTS (
         SELECT 1 FROM bus_stop_live live WHERE live.feed_version_id = version.id
     )"""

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
    JOIN bus_stop_times st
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


class FeedFormatError(ValueError):
    """The downloaded GTFS archive cannot be imported safely."""


class RealtimeFetchError(RuntimeError):
    """HTTP failure while fetching a GTFS-Realtime or static feed."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _parse_retry_after(
    value: str | None, *, now: datetime | None = None
) -> float | None:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) in seconds."""

    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        seconds = float(cleaned)
    except ValueError:
        try:
            retry_at = email.utils.parsedate_to_datetime(cleaned)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        reference = now if now is not None else datetime.now(tz=UTC)
        seconds = (retry_at.astimezone(UTC) - reference).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(MAX_RETRY_AFTER_SECONDS, max(0.0, seconds))


def _backoff_seconds(
    failures: int,
    *,
    base: float,
    maximum: float,
    retry_after: float | None = None,
) -> float:
    """Compute bounded exponential backoff with jitter, respecting Retry-After."""

    exponential = min(maximum, base * (2 ** max(0, failures - 1)))
    jittered = random.uniform(exponential * 0.5, exponential)
    if retry_after is not None:
        return min(MAX_RETRY_AFTER_SECONDS, max(retry_after, base))
    return min(maximum, jittered)


def _is_transient_db_error(error: BaseException) -> bool:
    """Return True for dropped connections or transient pool timeouts."""

    transient_types: list[type[BaseException]] = []
    if psycopg is not None:
        transient_types.extend((psycopg.OperationalError, psycopg.InterfaceError))
    if PoolTimeout is not None:
        transient_types.append(PoolTimeout)
    return bool(transient_types) and isinstance(error, tuple(transient_types))


def parse_gtfs_time(value: str | None) -> int | None:
    """Convert a GTFS ``HH:MM:SS`` value to seconds after service-day start.

    GTFS hours may exceed 23 for trips continuing after midnight. Empty values
    remain ``None`` because arrival or departure can be omitted at some stops.
    """

    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    if len(cleaned) == 8 and cleaned[2] == ":" and cleaned[5] == ":":
        h_str, m_str, s_str = cleaned[0:2], cleaned[3:5], cleaned[6:8]
        if h_str.isdigit() and m_str.isdigit() and s_str.isdigit():
            minutes = int(m_str)
            seconds = int(s_str)
            if minutes <= 59 and seconds <= 59:
                return int(h_str) * 3_600 + minutes * 60 + seconds
            raise ValueError(f"invalid GTFS time: {value!r}")

    parts = cleaned.split(":")
    if len(parts) != 3 or any(not part.isdigit() for part in parts):
        raise ValueError(f"invalid GTFS time: {value!r}")

    hours, minutes, seconds = (int(part) for part in parts)
    if minutes > 59 or seconds > 59:
        raise ValueError(f"invalid GTFS time: {value!r}")

    return hours * 3_600 + minutes * 60 + seconds


@functools.lru_cache(maxsize=256)
def _canonical_key(value: str) -> str:
    return "".join(character for character in value.lower() if character.isalnum())


def _get(mapping: Mapping[str, Any] | None, *names: str) -> Any:
    """Read camelCase, PascalCase, or snake_case protobuf JSON fields."""

    if not isinstance(mapping, dict) and not isinstance(mapping, Mapping):
        return None

    for name in names:
        if name in mapping:
            return mapping[name]

    if len(names) == 1:
        wanted_key = _canonical_key(names[0])
        for key, value in mapping.items():
            if _canonical_key(key if isinstance(key, str) else str(key)) == wanted_key:
                return value
        return None

    wanted = {_canonical_key(name) for name in names}
    for key, value in mapping.items():
        if _canonical_key(key if isinstance(key, str) else str(key)) in wanted:
            return value
    return None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _optional_int(value: object) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _optional_float(value: object) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _enum_text(value: object) -> str | None:
    cleaned = _optional_text(value)
    return cleaned.upper() if cleaned is not None else None


def _trip_schedule_relationship(value: object) -> str:
    relationship = _enum_text(value)
    if relationship is None:
        return "SCHEDULED"
    return {
        "0": "SCHEDULED",
        "1": "ADDED",
        "2": "UNSCHEDULED",
        "3": "CANCELED",
        "5": "REPLACEMENT",
        "6": "DUPLICATED",
        "7": "DELETED",
        "8": "NEW",
    }.get(relationship, relationship)


def _stop_schedule_relationship(value: object) -> str | None:
    relationship = _enum_text(value)
    if relationship is None:
        return None
    return {
        "0": "SCHEDULED",
        "1": "SKIPPED",
        "2": "NO_DATA",
        "3": "UNSCHEDULED",
    }.get(relationship, relationship)


def _vehicle_stop_status(value: object) -> str | None:
    status = _enum_text(value)
    if status is None:
        return None
    return {
        "0": "INCOMING_AT",
        "1": "STOPPED_AT",
        "2": "IN_TRANSIT_TO",
    }.get(status, status)


def _congestion_level(value: object) -> str | None:
    level = _enum_text(value)
    if level is None:
        return None
    return {
        "0": "UNKNOWN_CONGESTION_LEVEL",
        "1": "RUNNING_SMOOTHLY",
        "2": "STOP_AND_GO",
        "3": "CONGESTION",
        "4": "SEVERE_CONGESTION",
    }.get(level, level)


def _occupancy_status(value: object) -> str | None:
    status = _enum_text(value)
    if status is None:
        return None
    return {
        "0": "EMPTY",
        "1": "MANY_SEATS_AVAILABLE",
        "2": "FEW_SEATS_AVAILABLE",
        "3": "STANDING_ROOM_ONLY",
        "4": "CRUSHED_STANDING_ROOM_ONLY",
        "5": "FULL",
        "6": "NOT_ACCEPTING_PASSENGERS",
        "7": "NO_DATA_AVAILABLE",
        "8": "NOT_BOARDABLE",
    }.get(status, status)


def _parse_timestamp(value: object) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None

    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=UTC)

        cleaned = str(value).strip()
        if not cleaned:
            return None
        try:
            return datetime.fromtimestamp(float(cleaned), tz=UTC)
        except ValueError:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
    except (OverflowError, OSError, TypeError, ValueError):
        return None


def _parse_service_date(value: object) -> date | None:
    cleaned = _optional_text(value)
    if cleaned is None:
        return None

    try:
        if len(cleaned) == 8 and cleaned.isdigit():
            return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:]))
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def _as_mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, dict) or isinstance(value, Mapping) else None


def _as_items(value: object) -> Sequence[object]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    if isinstance(value, Mapping):
        return [value]
    return []


def _is_true(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes"}


def _json_default(value: object) -> str:
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


_PRE_SORTED_JSON_ENCODER = json.JSONEncoder(
    sort_keys=False,
    separators=(",", ":"),
    ensure_ascii=False,
    default=_json_default,
)
_SORTED_JSON_ENCODER = json.JSONEncoder(
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    default=_json_default,
)


def _stable_payload_hash(
    fields: Mapping[str, object], *, pre_sorted: bool = False
) -> str:
    encoder = _PRE_SORTED_JSON_ENCODER if pre_sorted else _SORTED_JSON_ENCODER
    return hashlib.sha256(encoder.encode(fields).encode("utf-8")).hexdigest()


# keep the archive hash conversion in sync with scripts/compact_bus_archive.py
# so old and new rows use the same fingerprint representation
# ADR-0004
ARCHIVE_HASH_SQL = "('x' || left(%s, 16))::bit(64)::bigint"


async def _archive_hash_placeholder(connection: Any, table: str) -> str:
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


def _normalized_start_time(value: object) -> int | str | None:
    cleaned = _optional_text(value)
    if cleaned is None:
        return None
    try:
        return parse_gtfs_time(cleaned)
    except ValueError:
        return cleaned


def _normalized_incrementality(value: object) -> str:
    incrementality = _enum_text(value)
    if incrementality in {None, "0", "FULL_DATASET"}:
        return "FULL_DATASET"
    if incrementality in {"1", "DIFFERENTIAL"}:
        return "DIFFERENTIAL"
    return incrementality


@dataclass(frozen=True, slots=True)
class ParsedTripFreshness:
    trip_instance_key: str
    trip_id: str | None
    route_id: str | None
    source_timestamp: datetime | None
    schedule_relationship: str

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.trip_instance_key,
            fetched_at,
            self.source_timestamp,
            self.schedule_relationship,
        )


@dataclass(frozen=True, slots=True)
class ParsedStopUpdate:
    entity_id: str | None
    trip_id: str | None
    route_id: str | None
    service_date: date | None
    vehicle_id: str | None
    trip_instance_key: str
    stop_id: str | None
    stop_sequence: int | None
    schedule_relationship: str | None
    arrival_time: datetime | None
    departure_time: datetime | None
    arrival_delay_seconds: int | None
    departure_delay_seconds: int | None
    update_hash: str
    source_timestamp: datetime | None

    @property
    def state_key(self) -> tuple[object, ...]:
        """Identity used to compare this stop with the previous poll."""

        return (self.trip_instance_key, self.stop_key)

    @property
    def stop_key(self) -> str:
        if self.stop_sequence is not None:
            return f"sequence:{self.stop_sequence}"
        if self.stop_id is not None:
            return f"stop_id:{self.stop_id}"
        return "unknown"

    @property
    def delay_seconds(self) -> int | None:
        if self.departure_delay_seconds is not None:
            return self.departure_delay_seconds
        return self.arrival_delay_seconds

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.entity_id,
            self.trip_id,
            self.route_id,
            self.service_date,
            self.vehicle_id,
            self.trip_instance_key,
            self.stop_id,
            self.stop_sequence,
            self.schedule_relationship,
            self.arrival_time,
            self.departure_time,
            self.arrival_delay_seconds,
            self.departure_delay_seconds,
            self.update_hash,
            self.source_timestamp,
            fetched_at,
            fetched_at,
        )


@dataclass(frozen=True, slots=True)
class ParsedVehiclePosition:
    entity_id: str | None
    vehicle_instance_key: str
    vehicle_id: str | None
    vehicle_label: str | None
    license_plate: str | None
    trip_instance_key: str
    trip_id: str | None
    route_id: str | None
    service_date: date | None
    schedule_relationship: str
    latitude: float | None
    longitude: float | None
    bearing: float | None
    speed: float | None
    current_stop_sequence: int | None
    stop_id: str | None
    current_status: str | None
    congestion_level: str | None
    occupancy_status: str | None
    occupancy_percentage: int | None
    update_hash: str
    source_timestamp: datetime | None

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.vehicle_instance_key,
            self.entity_id,
            self.vehicle_id,
            self.vehicle_label,
            self.license_plate,
            self.trip_instance_key,
            self.trip_id,
            self.route_id,
            self.service_date,
            self.schedule_relationship,
            self.latitude,
            self.longitude,
            self.bearing,
            self.speed,
            self.current_stop_sequence,
            self.stop_id,
            self.current_status,
            self.congestion_level,
            self.occupancy_status,
            self.occupancy_percentage,
            self.update_hash,
            self.source_timestamp,
            fetched_at,
            fetched_at,
        )


@dataclass(frozen=True, slots=True)
class ParsedRealtimeFeed:
    incrementality: str
    stop_updates: tuple[ParsedStopUpdate, ...]
    trip_freshness: tuple[ParsedTripFreshness, ...]
    vehicle_positions: tuple[ParsedVehiclePosition, ...]


@dataclass(frozen=True, slots=True)
class ActiveBusIds:
    feed_version_id: int
    route_ids: frozenset[str]
    trip_routes: Mapping[str, str]


# NTA renumbers entity ids each poll. Exclude them so unchanged rows keep the same hash
# ADR-0004
def _stop_update_state_hash_fields(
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
    return _stable_payload_hash(
        {
            "arrival_delay_seconds": arrival_delay_seconds,
            "arrival_time": arrival_time.isoformat() if arrival_time is not None else None,
            "departure_delay_seconds": departure_delay_seconds,
            "departure_time": departure_time.isoformat() if departure_time is not None else None,
            "route_id": route_id,
            "schedule_relationship": schedule_relationship,
            "service_date": service_date.isoformat() if service_date is not None else None,
            "stop_id": stop_id,
            "stop_sequence": stop_sequence,
            "trip_id": trip_id,
            "trip_instance_key": trip_instance_key,
            "vehicle_id": vehicle_id,
        },
        pre_sorted=True,
    )


def _stop_update_state_hash(update: ParsedStopUpdate) -> str:
    return _stop_update_state_hash_fields(
        update.trip_id,
        update.route_id,
        update.service_date,
        update.vehicle_id,
        update.trip_instance_key,
        update.stop_id,
        update.stop_sequence,
        update.schedule_relationship,
        update.arrival_time,
        update.departure_time,
        update.arrival_delay_seconds,
        update.departure_delay_seconds,
    )


def _vehicle_position_state_hash_fields(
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
    return _stable_payload_hash(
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
            "service_date": service_date.isoformat() if service_date is not None else None,
            "speed": speed,
            "stop_id": stop_id,
            "trip_id": trip_id,
            "trip_instance_key": trip_instance_key,
            "vehicle_id": vehicle_id,
            "vehicle_instance_key": vehicle_instance_key,
            "vehicle_label": vehicle_label,
        },
        pre_sorted=True,
    )


def _vehicle_position_state_hash(position: ParsedVehiclePosition) -> str:
    return _vehicle_position_state_hash_fields(
        position.vehicle_instance_key,
        position.vehicle_id,
        position.vehicle_label,
        position.license_plate,
        position.trip_instance_key,
        position.trip_id,
        position.route_id,
        position.service_date,
        position.schedule_relationship,
        position.latitude,
        position.longitude,
        position.bearing,
        position.speed,
        position.current_stop_sequence,
        position.stop_id,
        position.current_status,
        position.congestion_level,
        position.occupancy_status,
        position.occupancy_percentage,
    )


def _trip_instance_key(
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
    iso_date = service_date.isoformat() if service_date is not None else None
    if trip_id is not None and (service_date is not None or start_time is not None):
        fields: dict[str, object] = {
            "service_date": iso_date,
            "start_time": start_time,
            "trip_id": trip_id,
        }
    elif entity_id is not None:
        fields = {
            "entity_id": entity_id,
            "service_date": iso_date,
            "start_time": start_time,
        }
    elif any((trip_id, route_id, service_date, start_time)):
        fields = {
            "route_id": route_id,
            "service_date": iso_date,
            "start_time": start_time,
            "trip_id": trip_id,
        }
    else:
        fields = {"vehicle_id": vehicle_id}
    return _stable_payload_hash(fields, pre_sorted=True)


def _vehicle_instance_key(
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
    return _stable_payload_hash(fields, pre_sorted=True)


def _parse_trip_update_entity(
    entity: Mapping[str, Any],
    trip_update: Mapping[str, Any],
    header_timestamp: datetime | None,
) -> tuple[ParsedTripFreshness, list[ParsedStopUpdate]]:
    trip = _as_mapping(_get(trip_update, "trip"))
    vehicle = _as_mapping(_get(trip_update, "vehicle"))
    entity_id = _optional_text(_get(entity, "id"))
    trip_id = _optional_text(_get(trip, "tripId"))
    route_id = _optional_text(_get(trip, "routeId"))
    service_date = _parse_service_date(_get(trip, "startDate"))
    start_time = _normalized_start_time(_get(trip, "startTime"))
    vehicle_id = _optional_text(_get(vehicle, "id"))
    trip_relationship = _trip_schedule_relationship(_get(trip, "scheduleRelationship"))
    source_timestamp = (
        _parse_timestamp(_get(trip_update, "timestamp")) or header_timestamp
    )
    instance_key = _trip_instance_key(
        entity_id,
        trip_id,
        route_id,
        service_date,
        start_time,
        vehicle_id,
    )
    freshness = ParsedTripFreshness(
        trip_instance_key=instance_key,
        trip_id=trip_id,
        route_id=route_id,
        source_timestamp=source_timestamp,
        schedule_relationship=trip_relationship,
    )
    updates: list[ParsedStopUpdate] = []

    for raw_stop_update in _as_items(_get(trip_update, "stopTimeUpdate")):
        stop_update = _as_mapping(raw_stop_update)
        if stop_update is None:
            continue

        arrival = _as_mapping(_get(stop_update, "arrival"))
        departure = _as_mapping(_get(stop_update, "departure"))
        stop_id = _optional_text(_get(stop_update, "stopId"))
        stop_sequence = _optional_int(_get(stop_update, "stopSequence"))
        relationship = (
            _stop_schedule_relationship(_get(stop_update, "scheduleRelationship"))
            or trip_relationship
        )
        arrival_time = _parse_timestamp(_get(arrival, "time"))
        departure_time = _parse_timestamp(_get(departure, "time"))
        arrival_delay = _optional_int(_get(arrival, "delay"))
        departure_delay = _optional_int(_get(departure, "delay"))
        update_hash = _stop_update_state_hash_fields(
            trip_id,
            route_id,
            service_date,
            vehicle_id,
            instance_key,
            stop_id,
            stop_sequence,
            relationship,
            arrival_time,
            departure_time,
            arrival_delay,
            departure_delay,
        )
        updates.append(
            ParsedStopUpdate(
                entity_id=entity_id,
                trip_id=trip_id,
                route_id=route_id,
                service_date=service_date,
                vehicle_id=vehicle_id,
                trip_instance_key=instance_key,
                stop_id=stop_id,
                stop_sequence=stop_sequence,
                schedule_relationship=relationship,
                arrival_time=arrival_time,
                departure_time=departure_time,
                arrival_delay_seconds=arrival_delay,
                departure_delay_seconds=departure_delay,
                update_hash=update_hash,
                source_timestamp=source_timestamp,
            )
        )

    return freshness, updates


def _parse_vehicle_position_entity(
    entity: Mapping[str, Any],
    vehicle_position: Mapping[str, Any],
    header_timestamp: datetime | None,
) -> ParsedVehiclePosition:
    trip = _as_mapping(_get(vehicle_position, "trip"))
    vehicle = _as_mapping(_get(vehicle_position, "vehicle"))
    position = _as_mapping(_get(vehicle_position, "position"))
    entity_id = _optional_text(_get(entity, "id"))
    trip_id = _optional_text(_get(trip, "tripId"))
    route_id = _optional_text(_get(trip, "routeId"))
    service_date = _parse_service_date(_get(trip, "startDate"))
    start_time = _normalized_start_time(_get(trip, "startTime"))
    schedule_relationship = _trip_schedule_relationship(
        _get(trip, "scheduleRelationship")
    )
    vehicle_id = _optional_text(_get(vehicle, "id"))
    vehicle_label = _optional_text(_get(vehicle, "label"))
    license_plate = _optional_text(_get(vehicle, "licensePlate"))
    trip_key = _trip_instance_key(
        entity_id,
        trip_id,
        route_id,
        service_date,
        start_time,
        vehicle_id,
    )
    vehicle_key = _vehicle_instance_key(vehicle_id, vehicle_label, entity_id, trip_key)
    source_timestamp = (
        _parse_timestamp(_get(vehicle_position, "timestamp")) or header_timestamp
    )
    latitude = _optional_float(_get(position, "latitude"))
    longitude = _optional_float(_get(position, "longitude"))
    # Dublin Bus sends 0, 0 for a vehicle without a fix, hundreds of buses at
    # once on 26 November 2026. the rest of the entity is still current
    if latitude == 0 and longitude == 0:
        latitude = longitude = None
    bearing = _optional_float(_get(position, "bearing"))
    speed = _optional_float(_get(position, "speed"))
    current_stop_sequence = _optional_int(_get(vehicle_position, "currentStopSequence"))
    stop_id = _optional_text(_get(vehicle_position, "stopId"))
    current_status = _vehicle_stop_status(_get(vehicle_position, "currentStatus"))
    congestion_level = _congestion_level(_get(vehicle_position, "congestionLevel"))
    occupancy_status = _occupancy_status(_get(vehicle_position, "occupancyStatus"))
    occupancy_percentage = _optional_int(_get(vehicle_position, "occupancyPercentage"))
    update_hash = _vehicle_position_state_hash_fields(
        vehicle_key,
        vehicle_id,
        vehicle_label,
        license_plate,
        trip_key,
        trip_id,
        route_id,
        service_date,
        schedule_relationship,
        latitude,
        longitude,
        bearing,
        speed,
        current_stop_sequence,
        stop_id,
        current_status,
        congestion_level,
        occupancy_status,
        occupancy_percentage,
    )
    return ParsedVehiclePosition(
        entity_id=entity_id,
        vehicle_instance_key=vehicle_key,
        vehicle_id=vehicle_id,
        vehicle_label=vehicle_label,
        license_plate=license_plate,
        trip_instance_key=trip_key,
        trip_id=trip_id,
        route_id=route_id,
        service_date=service_date,
        schedule_relationship=schedule_relationship,
        latitude=latitude,
        longitude=longitude,
        bearing=bearing,
        speed=speed,
        current_stop_sequence=current_stop_sequence,
        stop_id=stop_id,
        current_status=current_status,
        congestion_level=congestion_level,
        occupancy_status=occupancy_status,
        occupancy_percentage=occupancy_percentage,
        update_hash=update_hash,
        source_timestamp=source_timestamp,
    )


def parse_realtime_feed(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> ParsedRealtimeFeed:
    """Normalize TripUpdates and VehiclePositions from one FeedMessage."""

    if isinstance(payload, (str, bytes, bytearray)):
        try:
            decoded = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("GTFS-Realtime response is not valid JSON") from error
    else:
        decoded = payload

    if not isinstance(decoded, Mapping):
        raise ValueError("GTFS-Realtime response must be a JSON object")

    header = _as_mapping(_get(decoded, "header"))
    header_timestamp = _parse_timestamp(_get(header, "timestamp"))
    incrementality = _normalized_incrementality(_get(header, "incrementality"))
    updates: list[ParsedStopUpdate] = []
    trip_freshness: dict[str, ParsedTripFreshness] = {}
    vehicle_positions: list[ParsedVehiclePosition] = []

    for raw_entity in _as_items(_get(decoded, "entity", "entities")):
        entity = _as_mapping(raw_entity)
        if entity is None or _is_true(_get(entity, "isDeleted")):
            continue

        trip_update = _as_mapping(_get(entity, "tripUpdate"))
        if trip_update is not None:
            freshness, entity_updates = _parse_trip_update_entity(
                entity, trip_update, header_timestamp
            )
            trip_freshness[freshness.trip_instance_key] = freshness
            updates.extend(entity_updates)

        vehicle_position = _as_mapping(_get(entity, "vehicle"))
        if vehicle_position is not None:
            vehicle_positions.append(
                _parse_vehicle_position_entity(
                    entity, vehicle_position, header_timestamp
                )
            )

    return ParsedRealtimeFeed(
        incrementality=incrementality,
        stop_updates=tuple(updates),
        trip_freshness=tuple(trip_freshness.values()),
        vehicle_positions=tuple(vehicle_positions),
    )


def _parse_trip_updates_feed(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> ParsedRealtimeFeed:
    """Backward-compatible name for the combined realtime parser."""

    return parse_realtime_feed(payload)


def parse_trip_updates(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedStopUpdate]:
    """Normalize stop updates from a GTFS-Realtime JSON FeedMessage.

    Generated protobuf JSON is normally camelCase, while some gateways return
    snake_case or PascalCase. Key lookup ignores case and separators. Invalid
    optional scalar values become ``None`` rather than dropping the entity.
    """

    return list(parse_realtime_feed(payload).stop_updates)


def parse_vehicle_positions(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedVehiclePosition]:
    """Normalize vehicle positions from a GTFS-Realtime JSON FeedMessage."""

    return list(parse_realtime_feed(payload).vehicle_positions)


# first match wins, header is checked before description. NTA leaves cause and
# effect as UNKNOWN on every alert, so the text is all there is to go on
_BUS_ALERT_CATEGORY_RULES = (
    (
        "disruption",
        re.compile(
            r"cancel|suspend|withdrawn|not (?:be )?(?:served|serving|operat)"
            r"|unable to serve|no services?\b",
            re.I,
        ),
    ),
    ("diversion", re.compile(r"divert|diversion", re.I)),
    (
        "stop_change",
        re.compile(
            r"stop (?:closure|change|relocat|move)|temporary stop|terminus change"
            r"|change of stop",
            re.I,
        ),
    ),
    ("delay", re.compile(r"delay|reduced (?:frequency|service)|reliability", re.I)),
    ("works", re.compile(r"\bworks\b|roadworks|road closure|road closed", re.I)),
    (
        "timetable",
        re.compile(r"revised times|timetable|new .*service|pilot|frequency", re.I),
    ),
)


def classify_bus_alert(header: str, description: str) -> str:
    for text in (header, description):
        for category, pattern in _BUS_ALERT_CATEGORY_RULES:
            if pattern.search(text):
                return category
    return "other"


def _translated_text(value: object) -> str:
    """first English translation of a GTFS-RT TranslatedString, else the first"""

    translations = [
        item for item in map(_as_mapping, _as_items(_get(_as_mapping(value), "translation")))
        if item is not None
    ]
    for item in translations:
        if (_optional_text(_get(item, "language")) or "en").lower().startswith("en"):
            return _optional_text(_get(item, "text")) or ""
    return _optional_text(_get(translations[0], "text")) or "" if translations else ""


@dataclass(frozen=True)
class ParsedServiceAlert:
    alert_key: str
    entity_id: str | None
    header: str
    description: str
    url: str | None
    cause: str | None
    effect: str | None
    severity: str | None
    category: str
    starts_at: datetime | None
    ends_at: datetime | None
    active_periods: str
    agency_ids: list[str]
    route_ids: list[str]
    stop_ids: list[str]
    informed_entities: str
    content_hash: str


def parse_service_alerts(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedServiceAlert]:
    """Normalize GTFS-Realtime Alert entities. Bad entities are skipped."""

    decoded = json.loads(payload) if isinstance(payload, (str, bytes, bytearray)) else payload
    if not isinstance(decoded, Mapping):
        raise ValueError("GTFS-Realtime response must be a JSON object")

    alerts: dict[str, ParsedServiceAlert] = {}
    for raw_entity in _as_items(_get(decoded, "entity", "entities")):
        entity = _as_mapping(raw_entity)
        alert = _as_mapping(_get(entity, "alert"))
        if alert is None or _is_true(_get(entity, "isDeleted")):
            continue
        header = _translated_text(_get(alert, "headerText"))
        if not header:
            continue
        description = _translated_text(_get(alert, "descriptionText"))

        periods = []
        for raw_period in _as_items(_get(alert, "activePeriod")):
            period = _as_mapping(raw_period)
            start = _parse_timestamp(_get(period, "start"))
            end = _parse_timestamp(_get(period, "end"))
            if end is not None and end >= OPEN_ENDED_ALERT_AFTER:
                end = None
            periods.append((start, end))
        starts = [start for start, _end in periods if start is not None]
        open_ended = not periods or any(end is None for _start, end in periods)
        ends = [end for _start, end in periods if end is not None]

        entities = []
        for raw_informed in _as_items(_get(alert, "informedEntity")):
            informed = _as_mapping(raw_informed)
            if informed is None:
                continue
            trip = _as_mapping(_get(informed, "trip"))
            entities.append(
                {
                    key: value
                    for key, value in (
                        ("agency_id", _optional_text(_get(informed, "agencyId"))),
                        ("route_id", _optional_text(_get(informed, "routeId"))
                         or _optional_text(_get(trip, "routeId"))),
                        ("route_type", _optional_int(_get(informed, "routeType"))),
                        ("stop_id", _optional_text(_get(informed, "stopId"))),
                        ("trip_id", _optional_text(_get(trip, "tripId"))),
                    )
                    if value is not None
                }
            )
        entities.sort(key=lambda item: json.dumps(item, sort_keys=True))
        agency_ids = sorted({e["agency_id"] for e in entities if "agency_id" in e})
        route_ids = sorted({e["route_id"] for e in entities if "route_id" in e})
        stop_ids = sorted({e["stop_id"] for e in entities if "stop_id" in e})
        starts_at = min(starts) if starts else None
        periods_json = json.dumps(
            [[s.isoformat() if s else None, e.isoformat() if e else None] for s, e in periods]
        )
        entities_json = json.dumps(entities, sort_keys=True)
        parsed = ParsedServiceAlert(
            # NTA entity ids look like ID-<creation time> and survive edits.
            # without one, header, start and agencies are the best identity left
            alert_key=_optional_text(_get(entity, "id"))
            or _stable_payload_hash(
                {"header": header, "starts_at": starts_at, "agencies": agency_ids}
            ),
            entity_id=_optional_text(_get(entity, "id")),
            header=header,
            description=description,
            url=_translated_text(_get(alert, "url")) or None,
            cause=_enum_text(_get(alert, "cause")),
            effect=_enum_text(_get(alert, "effect")),
            severity=_enum_text(_get(alert, "severityLevel")),
            category=classify_bus_alert(header, description),
            starts_at=starts_at,
            ends_at=None if open_ended else max(ends),
            active_periods=periods_json,
            agency_ids=agency_ids,
            route_ids=route_ids,
            stop_ids=stop_ids,
            informed_entities=entities_json,
            content_hash=_stable_payload_hash(
                {
                    "header": header,
                    "description": description,
                    "periods": periods_json,
                    "entities": entities_json,
                }
            ),
        )
        alerts[parsed.alert_key] = parsed
    return list(alerts.values())


_DYNAMIC_TRIP_RELATIONSHIPS = frozenset(
    {
        "ADDED",
        "UNSCHEDULED",
        "CANCELED",
        "REPLACEMENT",
        "DUPLICATED",
        "DELETED",
        "NEW",
    }
)


def _resolve_bus_route(
    trip_id: str | None,
    route_id: str | None,
    schedule_relationship: str,
    bus_ids: ActiveBusIds,
) -> str | None:
    if trip_id is not None and trip_id in bus_ids.trip_routes:
        return bus_ids.trip_routes[trip_id]
    if (
        route_id in bus_ids.route_ids
        and schedule_relationship in _DYNAMIC_TRIP_RELATIONSHIPS
    ):
        return route_id
    return None


def filter_bus_realtime_feed(
    feed: ParsedRealtimeFeed, bus_ids: ActiveBusIds
) -> ParsedRealtimeFeed:
    """Keep static bus trips plus dynamic trips on known bus routes."""

    accepted_trip_keys: dict[str, str] = {}
    freshness: list[ParsedTripFreshness] = []
    for trip in feed.trip_freshness:
        route_id = _resolve_bus_route(
            trip.trip_id,
            trip.route_id,
            trip.schedule_relationship,
            bus_ids,
        )
        if route_id is None:
            continue
        accepted_trip_keys[trip.trip_instance_key] = route_id
        freshness.append(trip if trip.route_id == route_id else replace(trip, route_id=route_id))

    stop_updates: list[ParsedStopUpdate] = []
    for update in feed.stop_updates:
        route_id = accepted_trip_keys.get(update.trip_instance_key)
        if route_id is None:
            continue
        if update.route_id == route_id:
            stop_updates.append(update)
        else:
            normalized = replace(update, route_id=route_id)
            stop_updates.append(
                replace(normalized, update_hash=_stop_update_state_hash(normalized))
            )
    vehicle_positions: list[ParsedVehiclePosition] = []
    for position in feed.vehicle_positions:
        route_id = _resolve_bus_route(
            position.trip_id,
            position.route_id,
            position.schedule_relationship,
            bus_ids,
        )
        if route_id is not None:
            if position.route_id == route_id:
                vehicle_positions.append(position)
            else:
                normalized_position = replace(position, route_id=route_id)
                vehicle_positions.append(
                    replace(
                        normalized_position,
                        update_hash=_vehicle_position_state_hash(normalized_position),
                    )
                )

    return ParsedRealtimeFeed(
        incrementality=feed.incrementality,
        stop_updates=tuple(stop_updates),
        trip_freshness=tuple(freshness),
        vehicle_positions=tuple(vehicle_positions),
    )


def bus_poll_delay_histogram(
    updates: Iterable[ParsedStopUpdate],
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


def _clean_csv_row(row: Mapping[str | None, str | None]) -> dict[str, str]:
    return {
        str(key).strip().lower(): (value or "").strip()
        for key, value in row.items()
        if key is not None
    }


def _find_zip_member(archive: zipfile.ZipFile, filename: str) -> str:
    matches = [
        name
        for name in archive.namelist()
        if name.rsplit("/", 1)[-1].lower() == filename.lower()
    ]
    if len(matches) != 1:
        raise FeedFormatError(
            f"expected one {filename} in GTFS archive, found {len(matches)}"
        )
    return matches[0]


def _gtfs_rows(
    archive: zipfile.ZipFile, filename: str
) -> Iterator[tuple[int, dict[str, str]]]:
    member = _find_zip_member(archive, filename)
    with archive.open(member) as raw_file:
        with io.TextIOWrapper(raw_file, encoding="utf-8-sig", newline="") as text_file:
            reader = csv.reader(text_file)
            header = next(reader, None)
            if header is None:
                raise FeedFormatError(f"{filename} has no header")
            names = [name.strip().lower() for name in header]
            name_count = len(names)
            for line_number, raw_row in enumerate(reader, start=2):
                row_len = len(raw_row)
                yield line_number, {
                    names[i]: raw_row[i].strip() if i < row_len else ""
                    for i in range(name_count)
                }


def _gtfs_columns(
    archive: zipfile.ZipFile, filename: str, fields: tuple[str, ...]
) -> Iterator[tuple[int, list[str], tuple[int | None, ...]]]:
    member = _find_zip_member(archive, filename)
    with archive.open(member) as raw_file:
        with io.TextIOWrapper(raw_file, encoding="utf-8-sig", newline="") as text_file:
            reader = csv.reader(text_file)
            header = next(reader, None)
            if header is None:
                raise FeedFormatError(f"{filename} has no header")
            index_by_name = {name.strip().lower(): idx for idx, name in enumerate(header)}
            indices = tuple(index_by_name.get(field) for field in fields)
            for line_number, raw_row in enumerate(reader, start=2):
                yield line_number, raw_row, indices


def _required_field(
    row: Mapping[str, str], field: str, filename: str, line_number: int
) -> str:
    value = row.get(field, "").strip()
    if not value:
        raise FeedFormatError(f"{filename}:{line_number} has no {field}")
    return value


def _csv_int(
    value: str, field: str, filename: str, line_number: int, *, required: bool
) -> int | None:
    cleaned = value.strip()
    if not cleaned and not required:
        return None
    try:
        return int(cleaned)
    except ValueError as error:
        raise FeedFormatError(
            f"{filename}:{line_number} has invalid {field}: {value!r}"
        ) from error


def _csv_float(
    value: str, field: str, filename: str, line_number: int, *, required: bool
) -> float | None:
    cleaned = value.strip()
    if not cleaned and not required:
        return None
    try:
        return float(cleaned)
    except ValueError as error:
        raise FeedFormatError(
            f"{filename}:{line_number} has invalid {field}: {value!r}"
        ) from error


@dataclass(frozen=True, slots=True)
class StaticFeedSelection:
    agencies: tuple[DatabaseRow, ...]
    routes: tuple[DatabaseRow, ...]
    stops: tuple[DatabaseRow, ...]
    trips: tuple[DatabaseRow, ...]
    trip_ids: frozenset[str]
    shape_ids: frozenset[str]
    stop_time_count: int
    shape_point_count: int


def _select_static_feed(archive: zipfile.ZipFile) -> StaticFeedSelection:
    """Select bus rows and dependencies without buffering every stop time."""

    raw_agencies: list[tuple[str | None, str, str | None, str | None]] = []
    for line_number, row in _gtfs_rows(archive, "agency.txt"):
        raw_agencies.append(
            (
                row.get("agency_id") or None,
                _required_field(row, "agency_name", "agency.txt", line_number),
                row.get("agency_url") or None,
                row.get("agency_timezone") or None,
            )
        )

    if not raw_agencies:
        raise FeedFormatError("agency.txt contains no agencies")
    if any(agency[0] is None for agency in raw_agencies) and len(raw_agencies) != 1:
        raise FeedFormatError("agency_id is required when agency.txt has multiple rows")

    all_agencies: dict[str, DatabaseRow] = {}
    for agency_id, agency_name, agency_url, agency_timezone in raw_agencies:
        normalized_id = agency_id or DEFAULT_AGENCY_ID
        if normalized_id in all_agencies:
            raise FeedFormatError(f"agency.txt repeats agency_id {normalized_id!r}")
        all_agencies[normalized_id] = (
            normalized_id,
            agency_name,
            agency_url,
            agency_timezone,
        )

    routes: list[DatabaseRow] = []
    route_ids: set[str] = set()
    agency_ids: set[str] = set()
    sole_agency_id = next(iter(all_agencies)) if len(all_agencies) == 1 else None
    for line_number, row in _gtfs_rows(archive, "routes.txt"):
        route_type = _csv_int(
            row.get("route_type", ""),
            "route_type",
            "routes.txt",
            line_number,
            required=True,
        )
        if route_type not in BUS_ROUTE_TYPES:
            continue

        route_id = _required_field(row, "route_id", "routes.txt", line_number)
        agency_id = row.get("agency_id") or sole_agency_id
        if agency_id is None:
            raise FeedFormatError(
                f"routes.txt:{line_number} has no agency_id in a multi-agency feed"
            )
        agency_ids.add(agency_id)
        route_ids.add(route_id)
        routes.append(
            (
                route_id,
                agency_id,
                row.get("route_short_name") or None,
                row.get("route_long_name") or None,
                route_type,
                row.get("route_color") or None,
                row.get("route_text_color") or None,
            )
        )

    if not routes:
        raise FeedFormatError("GTFS archive contains no supported bus or coach routes")

    missing_agencies = agency_ids - all_agencies.keys()
    if missing_agencies:
        sample = ", ".join(sorted(missing_agencies)[:5])
        raise FeedFormatError(f"bus routes reference missing agencies: {sample}")

    agencies = tuple(all_agencies[key] for key in sorted(agency_ids))

    trips: list[DatabaseRow] = []
    trip_ids: set[str] = set()
    shape_ids: set[str] = set()
    for line_number, row in _gtfs_rows(archive, "trips.txt"):
        route_id = row.get("route_id", "")
        if route_id not in route_ids:
            continue
        trip_id = _required_field(row, "trip_id", "trips.txt", line_number)
        trip_ids.add(trip_id)
        shape_id = row.get("shape_id") or None
        if shape_id is not None:
            shape_ids.add(shape_id)
        trips.append(
            (
                trip_id,
                route_id,
                _required_field(row, "service_id", "trips.txt", line_number),
                row.get("trip_headsign") or None,
                _csv_int(
                    row.get("direction_id", ""),
                    "direction_id",
                    "trips.txt",
                    line_number,
                    required=False,
                ),
                shape_id,
            )
        )

    if not trips:
        raise FeedFormatError("GTFS archive contains no trips for bus routes")

    used_stop_ids: set[str] = set()
    stop_time_count = 0
    for line_number, raw_row, (i_trip, i_stop, i_seq, i_arr, i_dep) in _gtfs_columns(
        archive,
        "stop_times.txt",
        ("trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"),
    ):
        row_len = len(raw_row)
        trip_id = raw_row[i_trip].strip() if i_trip is not None and i_trip < row_len else ""
        if trip_id not in trip_ids:
            continue
        stop_id = raw_row[i_stop].strip() if i_stop is not None and i_stop < row_len else ""
        if not stop_id:
            raise FeedFormatError(f"stop_times.txt:{line_number} has no stop_id")
        seq_str = raw_row[i_seq].strip() if i_seq is not None and i_seq < row_len else ""
        _csv_int(
            seq_str,
            "stop_sequence",
            "stop_times.txt",
            line_number,
            required=True,
        )
        arr_str = raw_row[i_arr] if i_arr is not None and i_arr < row_len else None
        dep_str = raw_row[i_dep] if i_dep is not None and i_dep < row_len else None
        try:
            parse_gtfs_time(arr_str)
            parse_gtfs_time(dep_str)
        except ValueError as error:
            raise FeedFormatError(f"stop_times.txt:{line_number}: {error}") from error
        used_stop_ids.add(stop_id)
        stop_time_count += 1

    if stop_time_count == 0:
        raise FeedFormatError("GTFS archive contains no stop times for bus trips")

    shape_point_count = 0
    found_shape_ids: set[str] = set()
    for shape_id, *_point in _iter_bus_shape_points(archive, frozenset(shape_ids)):
        found_shape_ids.add(str(shape_id))
        shape_point_count += 1

    missing_shapes = shape_ids - found_shape_ids
    if missing_shapes:
        sample = ", ".join(sorted(missing_shapes)[:5])
        raise FeedFormatError(f"bus trips reference missing shapes: {sample}")

    all_stops: dict[str, DatabaseRow] = {}
    for line_number, row in _gtfs_rows(archive, "stops.txt"):
        stop_id = _required_field(row, "stop_id", "stops.txt", line_number)
        try:
            stop_lat = float(row["stop_lat"]) if row.get("stop_lat") else None
            stop_lon = float(row["stop_lon"]) if row.get("stop_lon") else None
        except ValueError as error:
            raise FeedFormatError(
                f"stops.txt:{line_number} has invalid coordinates"
            ) from error
        # float() accepts nan and inf, and a stop off the globe would poison every map that draws it
        if (
            stop_lat is not None
            and (not math.isfinite(stop_lat) or not -90 <= stop_lat <= 90)
        ) or (
            stop_lon is not None
            and (not math.isfinite(stop_lon) or not -180 <= stop_lon <= 180)
        ):
            raise FeedFormatError(
                f"stops.txt:{line_number} has invalid stop coordinates"
            )
        all_stops[stop_id] = (
            stop_id,
            row.get("stop_code") or None,
            row.get("stop_name") or None,
            stop_lat,
            stop_lon,
            row.get("parent_station") or None,
        )

    missing_stops = used_stop_ids - all_stops.keys()
    if missing_stops:
        sample = ", ".join(sorted(missing_stops)[:5])
        raise FeedFormatError(f"bus stop times reference missing stops: {sample}")

    selected_stop_ids = set(used_stop_ids)
    pending_stop_ids = list(used_stop_ids)
    while pending_stop_ids:
        stop_id = pending_stop_ids.pop()
        parent_station = all_stops[stop_id][5]
        if not isinstance(parent_station, str) or not parent_station:
            continue
        if parent_station not in all_stops:
            raise FeedFormatError(
                f"stop {stop_id} references missing parent station {parent_station}"
            )
        if parent_station not in selected_stop_ids:
            selected_stop_ids.add(parent_station)
            pending_stop_ids.append(parent_station)

    stops = tuple(all_stops[key] for key in sorted(selected_stop_ids))
    return StaticFeedSelection(
        agencies=agencies,
        routes=tuple(sorted(routes, key=lambda route: str(route[0]))),
        stops=stops,
        trips=tuple(sorted(trips, key=lambda trip: str(trip[0]))),
        trip_ids=frozenset(trip_ids),
        shape_ids=frozenset(shape_ids),
        stop_time_count=stop_time_count,
        shape_point_count=shape_point_count,
    )


def _iter_bus_stop_times(
    archive: zipfile.ZipFile, trip_ids: frozenset[str]
) -> Iterator[DatabaseRow]:
    for line_number, raw_row, (i_trip, i_stop, i_seq, i_arr, i_dep) in _gtfs_columns(
        archive,
        "stop_times.txt",
        ("trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"),
    ):
        row_len = len(raw_row)
        trip_id = raw_row[i_trip].strip() if i_trip is not None and i_trip < row_len else ""
        if trip_id not in trip_ids:
            continue
        stop_id = raw_row[i_stop].strip() if i_stop is not None and i_stop < row_len else ""
        if not stop_id:
            raise FeedFormatError(f"stop_times.txt:{line_number} has no stop_id")
        seq_str = raw_row[i_seq].strip() if i_seq is not None and i_seq < row_len else ""
        stop_sequence = _csv_int(
            seq_str,
            "stop_sequence",
            "stop_times.txt",
            line_number,
            required=True,
        )
        arr_str = raw_row[i_arr] if i_arr is not None and i_arr < row_len else None
        dep_str = raw_row[i_dep] if i_dep is not None and i_dep < row_len else None
        try:
            arrival_seconds = parse_gtfs_time(arr_str)
            departure_seconds = parse_gtfs_time(dep_str)
        except ValueError as error:
            raise FeedFormatError(f"stop_times.txt:{line_number}: {error}") from error
        yield (
            trip_id,
            stop_sequence,
            stop_id,
            arrival_seconds,
            departure_seconds,
        )


def _iter_bus_shape_points(
    archive: zipfile.ZipFile, shape_ids: frozenset[str]
) -> Iterator[DatabaseRow]:
    if not shape_ids:
        return

    for line_number, raw_row, (i_shape, i_seq, i_lat, i_lon, i_dist) in _gtfs_columns(
        archive,
        "shapes.txt",
        (
            "shape_id",
            "shape_pt_sequence",
            "shape_pt_lat",
            "shape_pt_lon",
            "shape_dist_traveled",
        ),
    ):
        row_len = len(raw_row)
        shape_id = raw_row[i_shape].strip() if i_shape is not None and i_shape < row_len else ""
        if shape_id not in shape_ids:
            continue

        sequence = _csv_int(
            raw_row[i_seq] if i_seq is not None and i_seq < row_len else "",
            "shape_pt_sequence",
            "shapes.txt",
            line_number,
            required=True,
        )
        latitude = _csv_float(
            raw_row[i_lat] if i_lat is not None and i_lat < row_len else "",
            "shape_pt_lat",
            "shapes.txt",
            line_number,
            required=True,
        )
        longitude = _csv_float(
            raw_row[i_lon] if i_lon is not None and i_lon < row_len else "",
            "shape_pt_lon",
            "shapes.txt",
            line_number,
            required=True,
        )
        distance = _csv_float(
            raw_row[i_dist] if i_dist is not None and i_dist < row_len else "",
            "shape_dist_traveled",
            "shapes.txt",
            line_number,
            required=False,
        )
        if sequence is None or sequence < 0:
            raise FeedFormatError(
                f"shapes.txt:{line_number} has negative shape_pt_sequence"
            )
        if (
            latitude is None
            or not math.isfinite(latitude)
            or not -90 <= latitude <= 90
        ):
            raise FeedFormatError(
                f"shapes.txt:{line_number} has invalid shape_pt_lat"
            )
        if (
            longitude is None
            or not math.isfinite(longitude)
            or not -180 <= longitude <= 180
        ):
            raise FeedFormatError(
                f"shapes.txt:{line_number} has invalid shape_pt_lon"
            )
        if distance is not None and (not math.isfinite(distance) or distance < 0):
            raise FeedFormatError(
                f"shapes.txt:{line_number} has invalid shape_dist_traveled"
            )

        yield shape_id, sequence, latitude, longitude, distance


def _select_static_feed_file(feed_file: BinaryIO) -> StaticFeedSelection:
    feed_file.seek(0)
    with zipfile.ZipFile(feed_file) as archive:
        return _select_static_feed(archive)


@dataclass(frozen=True, slots=True)
class StaticImportResult:
    feed_version_id: int
    imported: bool
    row_count: int
    agencies: int = 0
    routes: int = 0
    stops: int = 0
    trips: int = 0
    stop_times: int = 0
    shape_points: int = 0
    pruned_stop_times: int = 0


def _prefixed_rows(
    prefix: object, rows: Iterable[DatabaseRow]
) -> Iterator[DatabaseRow]:
    for row in rows:
        yield (prefix, *row)


async def _copy_rows(
    connection: Any,
    table: str,
    columns: Sequence[str],
    rows: Iterable[DatabaseRow],
) -> int:
    """COPY rows in bounded CSV chunks without buffering the full feed."""

    statement = (
        f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT CSV, NULL '')"
    )
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    count = 0

    async with connection.cursor() as cursor:
        async with cursor.copy(statement) as copy:
            for row in rows:
                writer.writerow(row)
                count += 1
                if count % COPY_BATCH_ROWS == 0:
                    await copy.write(buffer.getvalue())
                    buffer.seek(0)
                    buffer.truncate(0)
            if buffer.tell():
                await copy.write(buffer.getvalue())

    return count


def _chunks(rows: Sequence[DatabaseRow], size: int) -> Iterator[Sequence[DatabaseRow]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


class NtaBusDaemon:
    def __init__(
        self,
        database_url: str,
        *,
        api_key: str | None = None,
        gtfs_url: str = DEFAULT_GTFS_URL,
        trip_updates_url: str = DEFAULT_TRIP_UPDATES_URL,
        vehicles_url: str = DEFAULT_VEHICLES_URL,
        alerts_url: str | None = DEFAULT_ALERTS_URL,
        static_refresh_seconds: int = DEFAULT_STATIC_REFRESH_SECONDS,
        realtime_interval_seconds: int = MIN_REALTIME_INTERVAL_SECONDS,
        write_legacy_stop_updates: bool = False,
        archive_directory: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.api_key = api_key.strip() if api_key and api_key.strip() else None
        self.gtfs_url = gtfs_url
        self.archive_directory = Path(archive_directory) if archive_directory else None
        # Preserve the old attribute/constructor contract for callers that use
        # realtime_url for TripUpdates.
        self.realtime_url = trip_updates_url
        self.trip_updates_url = trip_updates_url
        self.vehicles_url = vehicles_url
        self.alerts_url = alerts_url
        self.static_refresh_seconds = max(60, static_refresh_seconds)
        self.realtime_interval_seconds = max(
            MIN_REALTIME_INTERVAL_SECONDS, realtime_interval_seconds
        )
        self.write_legacy_stop_updates = write_legacy_stop_updates
        self.pool: Any = None
        self.session: Any = None
        self._shutdown = asyncio.Event()
        self._feed_lock = asyncio.Lock()
        self._realtime_lock = asyncio.Lock()
        self._previous_update_hashes: dict[tuple[object, ...], str] = {}
        self._previous_update_feed: int | None = None
        self._previous_vehicle_hashes: dict[tuple[int, str], str] = {}
        self._active_bus_ids_cache: ActiveBusIds | None = None
        self._archive_hash_placeholders: dict[str, str] = {}
        self._consecutive_realtime_failures = 0
        self._realtime_backoff_until = 0.0

        if realtime_interval_seconds < MIN_REALTIME_INTERVAL_SECONDS:
            logger.warning(
                "BUS_REALTIME_INTERVAL_SECONDS=%s is below NTA fair use; using 60s",
                realtime_interval_seconds,
            )

    async def init(self) -> None:
        if aiohttp is None or AsyncConnectionPool is None:
            raise RuntimeError("runtime packages are missing; install requirements.txt")

        pool = AsyncConnectionPool(
            self.database_url,
            min_size=1,
            max_size=4,
            timeout=30,
            max_lifetime=3600,
            max_idle=600,
            reconnect_timeout=300,
            check=AsyncConnectionPool.check_connection,
            kwargs={
                "connect_timeout": 10,
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 3,
            },
            open=False,
        )
        self.pool = pool
        try:
            await pool.open()
            connector = aiohttp.TCPConnector(
                limit=10,
                ttl_dns_cache=300,
                enable_cleanup_closed=True,
            )
            self.session = aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=300, connect=20, sock_read=90),
                headers={"User-Agent": "irish-rail-nabber-bus/1.0"},
            )
        except BaseException:
            await pool.close()
            self.pool = None
            raise
        logger.info("NTA bus daemon initialized")

    async def close(self) -> None:
        try:
            if self.session is not None:
                await self.session.close()
        finally:
            self.session = None
            if self.pool is not None:
                await self.pool.close()
            self.pool = None
        logger.info("NTA bus daemon stopped")

    def _handle_signal(self, received_signal: signal.Signals) -> None:
        logger.info("received %s, stopping", received_signal.name)
        self._shutdown.set()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for handled_signal in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(
                    handled_signal, self._handle_signal, handled_signal
                )
            except NotImplementedError:

                def fallback_handler(
                    _signum: int,
                    _frame: FrameType | None,
                    signal_to_handle: signal.Signals = handled_signal,
                ) -> None:
                    self._handle_signal(signal_to_handle)

                signal.signal(handled_signal, fallback_handler)

    async def record_fetch(
        self,
        endpoint: str,
        record_count: int,
        status: str,
        *,
        error: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        try:
            async with self.pool.connection() as connection:
                await connection.execute(
                    """INSERT INTO fetch_history
                       (endpoint, record_count, status, error_msg, duration_ms,
                        fetched_at)
                       VALUES (%s, %s, %s, %s, %s, NOW())""",
                    (endpoint, record_count, status, error, duration_ms),
                )
                await connection.commit()
        except Exception as fetch_error:
            logger.warning("could not record bus fetch: %s", fetch_error)

    def _archive_static_feed(self, feed_file: BinaryIO, content_sha256: str) -> None:
        """Keep each imported ZIP and atomically update the source's latest copy."""
        if self.archive_directory is None:
            return
        self.archive_directory.mkdir(parents=True, exist_ok=True)
        versions_directory = self.archive_directory / "versions"
        versions_directory.mkdir(parents=True, exist_ok=True)
        version_destination = versions_directory / f"{content_sha256}.zip"
        source_key = hashlib.sha256(self.gtfs_url.encode()).hexdigest()
        destination = self.archive_directory / f"{source_key}.zip"
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.archive_directory, suffix=".tmp", delete=False
            ) as output:
                temporary_path = Path(output.name)
                feed_file.seek(0)
                shutil.copyfileobj(feed_file, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary_path, version_destination)
            except FileExistsError:
                temporary_path.unlink()
                os.link(version_destination, temporary_path)
            os.replace(temporary_path, destination)
        finally:
            feed_file.seek(0)
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    async def _download_static_feed(self) -> tuple[BinaryIO, str, datetime, int]:
        if self.session is None:
            raise RuntimeError("daemon has not been initialized")

        last_error: Exception | None = None
        request_kwargs: dict[str, Any] = {}
        if aiohttp is not None:
            request_kwargs["timeout"] = aiohttp.ClientTimeout(
                total=300, connect=20, sock_read=90
            )
        for attempt in range(1, 4):
            spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024, mode="w+b")
            digest = hashlib.sha256()
            byte_count = 0
            try:
                async with self.session.get(self.gtfs_url, **request_kwargs) as response:
                    if response.status != 200:
                        headers = getattr(response, "headers", None)
                        retry_after = (
                            _parse_retry_after(headers.get("Retry-After"))
                            if headers is not None
                            else None
                        )
                        raise RealtimeFetchError(
                            f"static GTFS returned HTTP {response.status}",
                            status=response.status,
                            retry_after=retry_after,
                        )
                    if (
                        response.content_length is not None
                        and response.content_length > MAX_STATIC_DOWNLOAD_BYTES
                    ):
                        raise RuntimeError(
                            "static GTFS exceeds the download size limit"
                        )

                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        byte_count += len(chunk)
                        if byte_count > MAX_STATIC_DOWNLOAD_BYTES:
                            raise RuntimeError(
                                "static GTFS exceeds the download size limit"
                            )
                        digest.update(chunk)
                        spool.write(chunk)

                if byte_count == 0:
                    raise RuntimeError("static GTFS response was empty")
                spool.seek(0)
                return (
                    cast(BinaryIO, spool),
                    digest.hexdigest(),
                    datetime.now(tz=UTC),
                    byte_count,
                )
            except Exception as error:
                spool.close()
                last_error = error
                logger.warning(
                    "static GTFS download failed on attempt %s/3: %s", attempt, error
                )
                if (
                    isinstance(error, RealtimeFetchError)
                    and error.status is not None
                    and 400 <= error.status < 500
                    and error.status != 429
                ):
                    raise
                if attempt < 3:
                    retry_after = (
                        error.retry_after
                        if isinstance(error, RealtimeFetchError)
                        else None
                    )
                    wait_seconds = min(
                        STATIC_RETRY_MAX_WAIT_SECONDS,
                        _backoff_seconds(
                            attempt,
                            base=1.0,
                            maximum=STATIC_RETRY_MAX_WAIT_SECONDS,
                            retry_after=retry_after,
                        ),
                    )
                    await asyncio.sleep(wait_seconds)

        raise RuntimeError(
            "static GTFS download failed after three attempts"
        ) from last_error

    async def _activate_existing_version(
        self, content_sha256: str
    ) -> StaticImportResult | None:
        async with self.pool.connection() as connection:
            async with connection.transaction():
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))", (STATIC_IMPORT_LOCK,)
                )
                cursor = await connection.execute(
                    """SELECT id, imported_at,
                              EXISTS (
                                  SELECT 1 FROM bus_stop_times
                                  WHERE feed_version_id = transit_feed_versions.id
                              ),
                              shapes_imported
                       FROM transit_feed_versions
                       WHERE source = %s AND content_sha256 = %s
                       ORDER BY id DESC
                       LIMIT 1""",
                    (FEED_SOURCE, content_sha256),
                )
                existing = await cursor.fetchone()
                if existing is None:
                    return None
                if existing[1] is None:
                    raise RuntimeError(
                        "matching static feed version exists but was never imported"
                    )

                # keep inactive feed identities, but prune their stop times and shape points
                if not existing[2] or not existing[3]:
                    return None

                version_id = int(existing[0])
                pruned = await self._activate_version_and_prune_stop_times(
                    connection, version_id
                )
                return StaticImportResult(
                    version_id,
                    imported=False,
                    row_count=0,
                    pruned_stop_times=pruned,
                )

    async def _activate_version_and_prune_stop_times(
        self, connection: Any, version_id: int
    ) -> int:
        """Activate one feed and remove bulky inactive data in the same transaction."""

        await connection.execute(
            "UPDATE transit_feed_versions SET is_active = FALSE WHERE source = %s",
            (FEED_SOURCE,),
        )
        await connection.execute(
            "UPDATE transit_feed_versions SET is_active = TRUE WHERE id = %s",
            (version_id,),
        )
        await connection.execute(
            """UPDATE transit_feed_versions
               SET shapes_imported = FALSE
               WHERE source = %s AND id <> %s""",
            (FEED_SOURCE, version_id),
        )
        await connection.execute(
            """DELETE FROM bus_shape_points
               WHERE feed_version_id IN (
                   SELECT id FROM transit_feed_versions
                   WHERE source = %s AND id <> %s
               )""",
            (FEED_SOURCE, version_id),
        )
        cursor = await connection.execute(PRUNE_STOP_TIMES_SQL, (FEED_SOURCE, version_id))
        return max(0, cursor.rowcount)

    async def _import_static_feed(
        self,
        feed_file: BinaryIO,
        content_sha256: str,
        downloaded_at: datetime,
    ) -> StaticImportResult:
        existing = await self._activate_existing_version(content_sha256)
        if existing is not None:
            return existing

        selection = await asyncio.to_thread(_select_static_feed_file, feed_file)
        feed_file.seek(0)
        with zipfile.ZipFile(feed_file) as archive:
            async with self.pool.connection() as connection:
                async with connection.transaction():
                    await connection.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(%s))",
                        (STATIC_IMPORT_LOCK,),
                    )
                    cursor = await connection.execute(
                        """SELECT id, imported_at,
                                  EXISTS (
                                      SELECT 1 FROM bus_stop_times
                                      WHERE feed_version_id = transit_feed_versions.id
                                  ),
                                  shapes_imported
                           FROM transit_feed_versions
                           WHERE source = %s AND content_sha256 = %s
                           ORDER BY id DESC
                           LIMIT 1""",
                        (FEED_SOURCE, content_sha256),
                    )
                    existing_row = await cursor.fetchone()
                    if existing_row is not None:
                        if existing_row[1] is None:
                            raise RuntimeError(
                                "matching static feed version exists but was "
                                "never imported"
                            )
                        version_id = int(existing_row[0])
                        has_stop_times = bool(existing_row[2])
                        shapes_imported = bool(existing_row[3])
                        if has_stop_times and shapes_imported:
                            pruned = await self._activate_version_and_prune_stop_times(
                                connection, version_id
                            )
                            return StaticImportResult(
                                version_id,
                                imported=False,
                                row_count=0,
                                pruned_stop_times=pruned,
                            )

                        stop_time_count = 0
                        if not has_stop_times:
                            await connection.execute(
                                "DELETE FROM bus_stop_times WHERE feed_version_id = %s",
                                (version_id,),
                            )
                            stop_time_count = await _copy_rows(
                                connection,
                                "bus_stop_times",
                                (
                                    "feed_version_id",
                                    "trip_id",
                                    "stop_sequence",
                                    "stop_id",
                                    "arrival_seconds",
                                    "departure_seconds",
                                ),
                                _prefixed_rows(
                                    version_id,
                                    _iter_bus_stop_times(archive, selection.trip_ids),
                                ),
                            )
                            if stop_time_count != selection.stop_time_count:
                                raise RuntimeError(
                                    "stop-time count changed while restoring the "
                                    "static archive"
                                )

                        shape_point_count = 0
                        if not shapes_imported:
                            await connection.execute(
                                """DELETE FROM bus_shape_points
                                   WHERE feed_version_id = %s""",
                                (version_id,),
                            )
                            shape_point_count = await _copy_rows(
                                connection,
                                "bus_shape_points",
                                (
                                    "feed_version_id",
                                    "shape_id",
                                    "shape_pt_sequence",
                                    "shape_pt_lat",
                                    "shape_pt_lon",
                                    "shape_dist_traveled",
                                ),
                                _prefixed_rows(
                                    version_id,
                                    _iter_bus_shape_points(
                                        archive, selection.shape_ids
                                    ),
                                ),
                            )
                            if shape_point_count != selection.shape_point_count:
                                raise RuntimeError(
                                    "shape-point count changed while restoring the "
                                    "static archive"
                                )
                            await connection.execute(
                                """UPDATE transit_feed_versions
                                   SET shapes_imported = TRUE WHERE id = %s""",
                                (version_id,),
                            )
                        pruned = await self._activate_version_and_prune_stop_times(
                            connection, version_id
                        )
                        imported_count = stop_time_count + shape_point_count
                        return StaticImportResult(
                            version_id,
                            imported=True,
                            row_count=imported_count,
                            stop_times=stop_time_count,
                            shape_points=shape_point_count,
                            pruned_stop_times=pruned,
                        )

                    version_cursor = await connection.execute(
                        """INSERT INTO transit_feed_versions
                           (source, content_sha256, downloaded_at, imported_at,
                            is_active)
                           VALUES (%s, %s, %s, NULL, FALSE)
                           RETURNING id""",
                        (FEED_SOURCE, content_sha256, downloaded_at),
                    )
                    version_row = await version_cursor.fetchone()
                    if version_row is None:
                        raise RuntimeError("database did not return a feed version ID")
                    version_id = int(version_row[0])

                    agency_count = await _copy_rows(
                        connection,
                        "bus_agencies",
                        (
                            "feed_version_id",
                            "agency_id",
                            "agency_name",
                            "agency_url",
                            "agency_timezone",
                        ),
                        _prefixed_rows(version_id, selection.agencies),
                    )
                    route_count = await _copy_rows(
                        connection,
                        "bus_routes",
                        (
                            "feed_version_id",
                            "route_id",
                            "agency_id",
                            "route_short_name",
                            "route_long_name",
                            "route_type",
                            "route_color",
                            "route_text_color",
                        ),
                        _prefixed_rows(version_id, selection.routes),
                    )
                    stop_count = await _copy_rows(
                        connection,
                        "bus_stops",
                        (
                            "feed_version_id",
                            "stop_id",
                            "stop_code",
                            "stop_name",
                            "stop_lat",
                            "stop_lon",
                            "parent_station",
                        ),
                        _prefixed_rows(version_id, selection.stops),
                    )
                    trip_count = await _copy_rows(
                        connection,
                        "bus_trips",
                        (
                            "feed_version_id",
                            "trip_id",
                            "route_id",
                            "service_id",
                            "trip_headsign",
                            "direction_id",
                            "shape_id",
                        ),
                        _prefixed_rows(version_id, selection.trips),
                    )
                    shape_point_count = await _copy_rows(
                        connection,
                        "bus_shape_points",
                        (
                            "feed_version_id",
                            "shape_id",
                            "shape_pt_sequence",
                            "shape_pt_lat",
                            "shape_pt_lon",
                            "shape_dist_traveled",
                        ),
                        _prefixed_rows(
                            version_id,
                            _iter_bus_shape_points(archive, selection.shape_ids),
                        ),
                    )
                    if shape_point_count != selection.shape_point_count:
                        raise RuntimeError(
                            "shape-point count changed while reading the static archive"
                        )
                    stop_time_count = await _copy_rows(
                        connection,
                        "bus_stop_times",
                        (
                            "feed_version_id",
                            "trip_id",
                            "stop_sequence",
                            "stop_id",
                            "arrival_seconds",
                            "departure_seconds",
                        ),
                        _prefixed_rows(
                            version_id,
                            _iter_bus_stop_times(archive, selection.trip_ids),
                        ),
                    )
                    if stop_time_count != selection.stop_time_count:
                        raise RuntimeError(
                            "stop-time count changed while reading the static archive"
                        )

                    await connection.execute("ANALYZE bus_trips (feed_version_id)")
                    await connection.execute(
                        """UPDATE transit_feed_versions
                           SET imported_at = NOW(), shapes_imported = TRUE
                           WHERE id = %s""",
                        (version_id,),
                    )
                    pruned_stop_times = (
                        await self._activate_version_and_prune_stop_times(
                            connection, version_id
                        )
                    )

        row_count = (
            agency_count
            + route_count
            + stop_count
            + trip_count
            + stop_time_count
            + shape_point_count
        )
        return StaticImportResult(
            feed_version_id=version_id,
            imported=True,
            row_count=row_count,
            agencies=agency_count,
            routes=route_count,
            stops=stop_count,
            trips=trip_count,
            stop_times=stop_time_count,
            shape_points=shape_point_count,
            pruned_stop_times=pruned_stop_times,
        )

    async def refresh_static_feed(self) -> None:
        started = time.monotonic()
        async with self._feed_lock:
            feed_file: BinaryIO | None = None
            try:
                (
                    feed_file,
                    content_hash,
                    downloaded_at,
                    byte_count,
                ) = await self._download_static_feed()
                result = await self._import_static_feed(
                    feed_file, content_hash, downloaded_at
                )
                await asyncio.to_thread(
                    self._archive_static_feed, feed_file, content_hash
                )
                duration_ms = int((time.monotonic() - started) * 1_000)
                status = "success" if result.imported else "skipped"
                await self.record_fetch(
                    "nta_static_gtfs",
                    result.row_count,
                    status,
                    duration_ms=duration_ms,
                )
                self._previous_update_hashes = {
                    key: value
                    for key, value in self._previous_update_hashes.items()
                    if key[0] == result.feed_version_id
                }
                self._previous_vehicle_hashes = {
                    key: value
                    for key, value in self._previous_vehicle_hashes.items()
                    if key[0] == result.feed_version_id
                }
                if (
                    self._active_bus_ids_cache is not None
                    and self._active_bus_ids_cache.feed_version_id
                    != result.feed_version_id
                ):
                    self._active_bus_ids_cache = None
                if result.imported:
                    logger.info(
                        "static GTFS version %s imported from %s bytes: "
                        "%s agencies, %s routes, %s stops, %s trips, "
                        "%s stop times, %s shape points",
                        result.feed_version_id,
                        byte_count,
                        result.agencies,
                        result.routes,
                        result.stops,
                        result.trips,
                        result.stop_times,
                        result.shape_points,
                    )
                else:
                    logger.info(
                        "static GTFS unchanged; feed version %s remains active",
                        result.feed_version_id,
                    )
                if result.pruned_stop_times:
                    logger.info(
                        "pruned %s stop times belonging to inactive static feeds",
                        result.pruned_stop_times,
                    )
            except Exception as error:
                duration_ms = int((time.monotonic() - started) * 1_000)
                logger.error("static GTFS refresh failed: %s", error)
                await self.record_fetch(
                    "nta_static_gtfs",
                    0,
                    "failed",
                    error=str(error),
                    duration_ms=duration_ms,
                )
            finally:
                if feed_file is not None:
                    feed_file.close()

    async def _active_feed_version_id(self) -> int | None:
        async with self.pool.connection() as connection:
            cursor = await connection.execute(
                """SELECT id
                   FROM transit_feed_versions
                   WHERE source = %s AND is_active = TRUE AND imported_at IS NOT NULL
                   ORDER BY imported_at DESC, id DESC
                   LIMIT 1""",
                (FEED_SOURCE,),
            )
            row = await cursor.fetchone()
            return int(row[0]) if row is not None else None

    async def _load_active_bus_ids(self, feed_version_id: int) -> ActiveBusIds:
        cached = self._active_bus_ids_cache
        if cached is not None and cached.feed_version_id == feed_version_id:
            return cached

        async with self.pool.connection() as connection:
            route_cursor = await connection.execute(
                """SELECT route_id
                   FROM bus_routes
                   WHERE feed_version_id = %s AND route_type = ANY(%s)""",
                (feed_version_id, sorted(BUS_ROUTE_TYPES)),
            )
            route_ids = frozenset(str(row[0]) for row in await route_cursor.fetchall())
            route_intern = {route_id: route_id for route_id in route_ids}
            trip_cursor = await connection.execute(
                """SELECT trip.trip_id, trip.route_id
                   FROM bus_trips AS trip
                   JOIN bus_routes AS route
                     ON route.feed_version_id = trip.feed_version_id
                    AND route.route_id = trip.route_id
                   WHERE trip.feed_version_id = %s AND route.route_type = ANY(%s)""",
                (feed_version_id, sorted(BUS_ROUTE_TYPES)),
            )
            trip_routes: dict[str, str] = {}
            fetchmany = getattr(trip_cursor, "fetchmany", None)
            if callable(fetchmany):
                while True:
                    batch = await fetchmany(10_000)
                    if not batch:
                        break
                    for trip_id, route_id in batch:
                        route_key = str(route_id)
                        trip_routes[str(trip_id)] = route_intern.get(
                            route_key, route_key
                        )
            else:
                for trip_id, route_id in await trip_cursor.fetchall():
                    route_key = str(route_id)
                    trip_routes[str(trip_id)] = route_intern.get(route_key, route_key)

        loaded = ActiveBusIds(feed_version_id, route_ids, trip_routes)
        self._active_bus_ids_cache = loaded
        logger.info(
            "cached active bus IDs for feed %s: %s routes, %s trips",
            feed_version_id,
            len(route_ids),
            len(trip_routes),
        )
        return loaded

    async def _read_limited_response(self, response: Any, limit: int) -> bytes:
        if response.content_length is not None and response.content_length > limit:
            raise RuntimeError("GTFS-Realtime response exceeds the size limit")
        chunks: list[bytes] = []
        byte_count = 0
        async for chunk in response.content.iter_chunked(256 * 1024):
            byte_count += len(chunk)
            if byte_count > limit:
                raise RuntimeError("GTFS-Realtime response exceeds the size limit")
            chunks.append(chunk)
        return b"".join(chunks)

    async def _reserve_realtime_request(self) -> str | None:
        """Reserve the NTA token and choose the next realtime feed.

        The reservation happens before network I/O. If a process dies between
        the reservation and request, one poll is lost, but the shared API token
        still cannot exceed NTA's one-request-per-60-seconds ceiling.

        Feed choice comes from the latest completed request rather than state
        written beside the reservation. A crash can repeat the unrecorded feed
        on the next slot, which is safe and avoids adding scheduler schema.
        """

        reservation_seconds = self.realtime_interval_seconds + RATE_LIMIT_SAFETY_SECONDS
        async with self.pool.connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """INSERT INTO fetch_schedules
                           (endpoint, interval_seconds, last_fetched, next_fetch,
                            enabled, updated_at)
                       VALUES (%s, %s, clock_timestamp(),
                               clock_timestamp() + (%s * INTERVAL '1 second'),
                               TRUE, clock_timestamp())
                       ON CONFLICT (endpoint) DO UPDATE SET
                           interval_seconds = EXCLUDED.interval_seconds,
                           last_fetched = EXCLUDED.last_fetched,
                           next_fetch = EXCLUDED.next_fetch,
                           updated_at = EXCLUDED.updated_at
                       WHERE fetch_schedules.enabled = TRUE
                         AND (fetch_schedules.next_fetch IS NULL
                              OR fetch_schedules.next_fetch <= clock_timestamp())
                       RETURNING last_fetched""",
                    (
                        "nta_realtime",
                        self.realtime_interval_seconds,
                        reservation_seconds,
                    ),
                )
                if await cursor.fetchone() is None:
                    return None

                # one index probe per endpoint. IN (...) ORDER BY fetched_at
                # walks every row those endpoints have ever stored.
                latest_cursor = await connection.execute(
                    """SELECT endpoint
                       FROM (
                           (SELECT endpoint, fetched_at, id
                              FROM fetch_history
                             WHERE endpoint = %s
                             ORDER BY fetched_at DESC, id DESC
                             LIMIT 1)
                           UNION ALL
                           (SELECT endpoint, fetched_at, id
                              FROM fetch_history
                             WHERE endpoint = %s
                             ORDER BY fetched_at DESC, id DESC
                             LIMIT 1)
                       ) latest
                       ORDER BY fetched_at DESC, id DESC
                       LIMIT 1""",
                    ("nta_trip_updates", "nta_vehicles"),
                )
                latest = await latest_cursor.fetchone()
                if self.alerts_url:
                    # failed attempts count too, so a broken alerts feed
                    # can't take every slot from trip updates and vehicles
                    alerts_cursor = await connection.execute(
                        """SELECT max(fetched_at) IS NULL
                                  OR max(fetched_at) < NOW() - %s * INTERVAL '1 second'
                           FROM fetch_history
                           WHERE endpoint = %s""",
                        (ALERTS_INTERVAL_SECONDS, "nta_alerts"),
                    )
                    alerts_due = await alerts_cursor.fetchone()
                    if alerts_due is not None and alerts_due[0]:
                        return "alerts"
                if latest is None or latest[0] == "nta_trip_updates":
                    return "vehicles"
                return "trip_updates"

    async def _extend_realtime_backoff(self, delay_seconds: float) -> None:
        """Push back the shared fetch schedule so replicas respect upstream backoff."""

        if self.pool is None or delay_seconds <= 0:
            return
        try:
            async with self.pool.connection() as connection:
                await connection.execute(
                    """UPDATE fetch_schedules
                       SET next_fetch = GREATEST(
                               COALESCE(next_fetch, clock_timestamp()),
                               clock_timestamp() + (%s * INTERVAL '1 second')
                           ),
                           updated_at = clock_timestamp()
                       WHERE endpoint = %s""",
                    (delay_seconds, "nta_realtime"),
                )
                await connection.commit()
        except Exception as backoff_error:
            logger.warning(
                "could not extend shared realtime backoff: %s", backoff_error
            )

    async def _cached_archive_hash_placeholder(
        self, connection: Any, table: str
    ) -> str:
        """Cache bigint archive hash placeholders once compaction has swapped."""

        cached = self._archive_hash_placeholders.get(table)
        if cached is not None:
            return cached
        placeholder = await _archive_hash_placeholder(connection, table)
        if placeholder == ARCHIVE_HASH_SQL:
            self._archive_hash_placeholders[table] = placeholder
        return placeholder

    async def _fetch_realtime_payload(self, url: str) -> bytes:
        if self.session is None:
            raise RuntimeError("daemon has not been initialized")

        headers = {
            "x-api-key": self.api_key,
            "Accept": "application/json",
        }
        timeout = (
            aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)
            if aiohttp is not None
            else None
        )
        request_kwargs: dict[str, Any] = {"headers": headers}
        if timeout is not None:
            request_kwargs["timeout"] = timeout
        async with self.session.get(url, **request_kwargs) as response:
            if response.status != 200:
                resp_headers = getattr(response, "headers", None)
                retry_after = (
                    _parse_retry_after(resp_headers.get("Retry-After"))
                    if resp_headers is not None
                    else None
                )
                raise RealtimeFetchError(
                    f"GTFS-Realtime returned HTTP {response.status}",
                    status=response.status,
                    retry_after=retry_after,
                )
            return await self._read_limited_response(response, MAX_REALTIME_DOWNLOAD_BYTES)

    async def _insert_trip_updates(
        self,
        feed_version_id: int,
        updates: Sequence[ParsedStopUpdate],
        trip_freshness: Sequence[ParsedTripFreshness],
        fetched_at: datetime,
    ) -> int:
        if self._previous_update_feed != feed_version_id:
            async with self.pool.connection() as connection:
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
            self._previous_update_hashes = {
                (feed_version_id, trip_instance_key, stop_key): update_hash
                for trip_instance_key, stop_key, update_hash in saved_states
            }
            self._previous_update_feed = feed_version_id

        current: dict[tuple[object, ...], ParsedStopUpdate] = {}
        for update in updates:
            key = (feed_version_id, *update.state_key)
            current[key] = update

        changed = [
            update
            for key, update in current.items()
            if self._previous_update_hashes.get(key) != update.update_hash
        ]
        update_statement = """INSERT INTO bus_stop_updates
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

        live_direct_statement = """INSERT INTO bus_stop_live
            (feed_version_id, entity_id, trip_id, route_id, service_date,
             vehicle_id, trip_instance_key, stop_id, stop_sequence,
             schedule_relationship, arrival_time, departure_time,
             arrival_delay_seconds, departure_delay_seconds, update_hash,
             source_timestamp, fetched_at, last_seen_at, stop_key)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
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
        live_lookup_statement = """WITH timetable_stop AS (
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
        delay_statement = """INSERT INTO bus_delay_samples
            (feed_version_id, trip_instance_key, stop_key, route_id,
             delay_seconds, last_seen_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (feed_version_id, trip_instance_key, stop_key)
            DO UPDATE SET
                route_id = EXCLUDED.route_id,
                delay_seconds = EXCLUDED.delay_seconds,
                last_seen_at = EXCLUDED.last_seen_at"""
        delay_lookup_statement = """WITH incoming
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

        freshness_statement = """INSERT INTO bus_trip_update_freshness
            (feed_version_id, trip_instance_key, last_seen_at, source_timestamp,
             schedule_relationship)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (feed_version_id, trip_instance_key) DO UPDATE SET
                last_seen_at = EXCLUDED.last_seen_at,
                source_timestamp = COALESCE(
                    EXCLUDED.source_timestamp,
                    bus_trip_update_freshness.source_timestamp
                ),
                schedule_relationship = EXCLUDED.schedule_relationship"""
        observation_template = """INSERT INTO bus_stop_observations
            (feed_version_id, entity_id, trip_id, route_id, service_date,
             vehicle_id, trip_instance_key, stop_id, stop_sequence,
             schedule_relationship, arrival_time, departure_time,
             arrival_delay_seconds, departure_delay_seconds, update_hash,
             source_timestamp, fetched_at, last_seen_at,
             trip_schedule_relationship)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, {update_hash}, %s, %s, %s, %s)
            ON CONFLICT (fetched_at, feed_version_id, update_hash) DO NOTHING"""
        trip_observation_statement = """INSERT INTO bus_trip_observations
            (feed_version_id, trip_instance_key, last_seen_at, source_timestamp,
             schedule_relationship)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (last_seen_at, feed_version_id, trip_instance_key)
            DO NOTHING"""

        if current or trip_freshness:
            async with self.pool.connection() as connection:
                async with connection.transaction():
                    async with connection.cursor() as cursor:
                        if changed:
                            rows = [
                                update.database_row(feed_version_id, fetched_at)
                                for update in changed
                            ]
                            if self.write_legacy_stop_updates:
                                for batch in _chunks(rows, INSERT_BATCH_ROWS):
                                    await cursor.executemany(update_statement, batch)

                            live_direct_rows: list[DatabaseRow] = []
                            live_lookup_rows: list[DatabaseRow] = []
                            delay_rows: list[DatabaseRow] = []
                            delay_lookups: list[DatabaseRow] = []
                            for update, row in zip(changed, rows):
                                stop_key = update.stop_key
                                if update.stop_id is not None:
                                    live_direct_rows.append((*row, stop_key))
                                else:
                                    live_lookup_rows.append(
                                        (
                                            feed_version_id,
                                            update.trip_id,
                                            update.stop_sequence,
                                            *row,
                                            stop_key,
                                        )
                                    )
                                delay = update.delay_seconds
                                if delay is None:
                                    continue
                                if update.route_id is None:
                                    delay_lookups.append(
                                        (
                                            feed_version_id,
                                            update.trip_instance_key,
                                            stop_key,
                                            update.trip_id,
                                            update.route_id,
                                            delay,
                                            fetched_at,
                                        )
                                    )
                                else:
                                    delay_rows.append(
                                        (
                                            feed_version_id,
                                            update.trip_instance_key,
                                            stop_key,
                                            update.route_id,
                                            delay,
                                            fetched_at,
                                        )
                                    )
                            for batch in _chunks(live_direct_rows, INSERT_BATCH_ROWS):
                                await cursor.executemany(live_direct_statement, batch)
                            for batch in _chunks(live_lookup_rows, INSERT_BATCH_ROWS):
                                await cursor.executemany(live_lookup_statement, batch)
                            for batch in _chunks(delay_rows, INSERT_BATCH_ROWS):
                                await cursor.executemany(delay_statement, batch)
                            for batch in _chunks(delay_lookups, INSERT_BATCH_ROWS):
                                await cursor.executemany(delay_lookup_statement, batch)

                        freshness_rows = [
                            trip.database_row(feed_version_id, fetched_at)
                            for trip in trip_freshness
                        ]
                        for batch in _chunks(freshness_rows, INSERT_BATCH_ROWS):
                            await cursor.executemany(freshness_statement, batch)

                        if changed:
                            trip_relationships = {
                                trip.trip_instance_key: trip.schedule_relationship
                                for trip in trip_freshness
                            }
                            observation_rows = [
                                (*row, trip_relationships.get(update.trip_instance_key, "SCHEDULED"))
                                for update, row in zip(changed, rows)
                            ]
                            observation_statement = observation_template.format(
                                update_hash=await self._cached_archive_hash_placeholder(
                                    connection, "bus_stop_observations"
                                )
                            )
                            for batch in _chunks(observation_rows, INSERT_BATCH_ROWS):
                                await cursor.executemany(observation_statement, batch)
                        for batch in _chunks(freshness_rows, INSERT_BATCH_ROWS):
                            await cursor.executemany(trip_observation_statement, batch)

                    histogram = bus_poll_delay_histogram(
                        current.values(), trip_freshness
                    )
                    if histogram:
                        marker = await connection.execute(
                            """INSERT INTO bus_histogram_polls
                               (fetched_at, feed_version_id) VALUES (%s, %s)
                               ON CONFLICT DO NOTHING RETURNING fetched_at""",
                            (fetched_at, feed_version_id),
                        )
                        if await marker.fetchone() is not None:
                            histogram_statement = """INSERT INTO bus_delay_histogram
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
                                for batch in _chunks(histogram_rows, INSERT_BATCH_ROWS):
                                    await cursor.executemany(histogram_statement, batch)

        self._previous_update_hashes = {
            key: update.update_hash for key, update in current.items()
        }
        return len(changed)

    async def _upsert_vehicle_positions(
        self,
        feed_version_id: int,
        positions: Sequence[ParsedVehiclePosition],
        fetched_at: datetime,
    ) -> int:
        """Replace the current FULL_DATASET vehicle snapshot and refresh freshness."""

        current = {
            (feed_version_id, position.vehicle_instance_key): position
            for position in positions
        }
        changed_positions = [
            position
            for key, position in current.items()
            if self._previous_vehicle_hashes.get(key) != position.update_hash
        ]
        statement = """INSERT INTO bus_vehicle_positions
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
        observation_template = """INSERT INTO bus_vehicle_observations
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

        async with self.pool.connection() as connection:
            async with connection.transaction():
                observation_statement = observation_template.format(
                    update_hash=await self._cached_archive_hash_placeholder(
                        connection, "bus_vehicle_observations"
                    )
                )
                async with connection.cursor() as cursor:
                    rows = [
                        position.database_row(feed_version_id, fetched_at)
                        for position in current.values()
                    ]
                    for batch in _chunks(rows, INSERT_BATCH_ROWS):
                        await cursor.executemany(statement, batch)
                    for batch in _chunks(rows, INSERT_BATCH_ROWS):
                        await cursor.executemany(observation_statement, batch)

                current_keys = [key[1] for key in current]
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

        self._previous_vehicle_hashes = {
            key: position.update_hash for key, position in current.items()
        }
        return len(changed_positions)

    async def _upsert_service_alerts(
        self, feed_version_id: int, alerts: Sequence[ParsedServiceAlert]
    ) -> int:
        """Store every live alert and bump last_seen. Returns rows written."""

        if not alerts:
            return 0
        async with self.pool.connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """WITH incoming AS (
                           SELECT * FROM jsonb_to_recordset(%s::jsonb) AS row(
                               alert_key text, entity_id text, header text,
                               description text, url text, cause text, effect text,
                               severity text, category text, starts_at timestamptz,
                               ends_at timestamptz, active_periods jsonb,
                               agency_ids text[], route_ids text[], stop_ids text[],
                               informed_entities jsonb, content_hash text)
                       )
                       INSERT INTO bus_service_alerts AS alert (
                           alert_key, feed_version_id, entity_id, header, description,
                           url, cause, effect, severity, category, starts_at, ends_at,
                           active_periods, agency_ids, route_ids, stop_ids,
                           informed_entities, content_hash
                       )
                       SELECT alert_key, %s, entity_id, header, description, url,
                              cause, effect, severity, category, starts_at, ends_at,
                              active_periods, agency_ids, route_ids, stop_ids,
                              informed_entities, content_hash
                       FROM incoming
                       ON CONFLICT (alert_key) DO UPDATE SET
                           last_seen = NOW(),
                           feed_version_id = EXCLUDED.feed_version_id,
                           entity_id = EXCLUDED.entity_id,
                           header = EXCLUDED.header,
                           starts_at = EXCLUDED.starts_at,
                           description = EXCLUDED.description,
                           url = EXCLUDED.url,
                           cause = EXCLUDED.cause,
                           effect = EXCLUDED.effect,
                           severity = EXCLUDED.severity,
                           category = EXCLUDED.category,
                           ends_at = EXCLUDED.ends_at,
                           active_periods = EXCLUDED.active_periods,
                           agency_ids = EXCLUDED.agency_ids,
                           route_ids = EXCLUDED.route_ids,
                           stop_ids = EXCLUDED.stop_ids,
                           informed_entities = EXCLUDED.informed_entities,
                           content_hash = EXCLUDED.content_hash,
                           revisions = alert.revisions
                               + (alert.content_hash <> EXCLUDED.content_hash)::int""",
                    (
                        json.dumps(
                            [
                                {
                                    **{
                                        field: getattr(alert, field)
                                        for field in ParsedServiceAlert.__dataclass_fields__
                                        if field not in ("active_periods", "informed_entities")
                                    },
                                    "starts_at": alert.starts_at.isoformat()
                                    if alert.starts_at else None,
                                    "ends_at": alert.ends_at.isoformat()
                                    if alert.ends_at else None,
                                    "active_periods": json.loads(alert.active_periods),
                                    "informed_entities": json.loads(alert.informed_entities),
                                }
                                for alert in alerts
                            ]
                        ),
                        feed_version_id,
                    ),
                )
                return cursor.rowcount

    async def _run_db_write(self, operation: Any, *args: Any) -> Any:
        """Retry one transient DB connection failure without losing fetched data."""

        try:
            return await operation(*args)
        except Exception as error:
            if not _is_transient_db_error(error):
                raise
            logger.warning("transient DB error during bus write, retrying once: %s", error)
            await asyncio.sleep(0.5)
            return await operation(*args)

    async def poll_realtime(self) -> None:
        """Poll exactly one NTA realtime feed after the shared reservation."""

        if self.api_key is None:
            return

        now_monotonic = time.monotonic()
        if now_monotonic < self._realtime_backoff_until:
            remaining = self._realtime_backoff_until - now_monotonic
            logger.info(
                "GTFS-Realtime poll backing off for %.1fs after upstream failure",
                remaining,
            )
            return

        started = now_monotonic
        endpoint = "nta_realtime"
        async with self._realtime_lock:
            try:
                feed_version_id = await self._active_feed_version_id()
                if feed_version_id is None:
                    raise RuntimeError("no imported static GTFS version is active")
                bus_ids = await self._load_active_bus_ids(feed_version_id)
                feed_name = await self._reserve_realtime_request()
                if feed_name is None:
                    logger.info(
                        "GTFS-Realtime request not due according to shared rate limit"
                    )
                    return

                endpoint = f"nta_{feed_name}"
                if feed_name == "alerts" and self.alerts_url:
                    payload = await self._fetch_realtime_payload(self.alerts_url)
                    alerts = parse_service_alerts(payload)
                    del payload
                    stored = await self._run_db_write(
                        self._upsert_service_alerts, feed_version_id, alerts
                    )
                    self._consecutive_realtime_failures = 0
                    self._realtime_backoff_until = 0.0
                    await self.record_fetch(
                        endpoint,
                        stored,
                        "success",
                        duration_ms=int((time.monotonic() - started) * 1_000),
                    )
                    logger.info("GTFS-Realtime alerts: %s live", stored)
                    return
                url = (
                    self.trip_updates_url
                    if feed_name == "trip_updates"
                    else self.vehicles_url
                )
                payload = await self._fetch_realtime_payload(url)
                fetched_at = datetime.now(tz=UTC)
                parsed_feed = parse_realtime_feed(payload)
                del payload
                if parsed_feed.incrementality != "FULL_DATASET":
                    raise FeedFormatError(
                        "NTA GTFS-Realtime must be a FULL_DATASET feed; "
                        f"received {parsed_feed.incrementality!r}"
                    )
                source_count = (
                    len(parsed_feed.stop_updates)
                    if feed_name == "trip_updates"
                    else len(parsed_feed.vehicle_positions)
                )
                bus_feed = filter_bus_realtime_feed(parsed_feed, bus_ids)
                del parsed_feed
                if feed_name == "trip_updates":
                    changed = await self._run_db_write(
                        self._insert_trip_updates,
                        feed_version_id,
                        bus_feed.stop_updates,
                        bus_feed.trip_freshness,
                        fetched_at,
                    )
                    accepted_count = len(bus_feed.stop_updates)
                    kind = "bus stop updates"
                else:
                    changed = await self._run_db_write(
                        self._upsert_vehicle_positions,
                        feed_version_id,
                        bus_feed.vehicle_positions,
                        fetched_at,
                    )
                    accepted_count = len(bus_feed.vehicle_positions)
                    kind = "bus vehicles"
                self._consecutive_realtime_failures = 0
                self._realtime_backoff_until = 0.0
                duration_ms = int((time.monotonic() - started) * 1_000)
                await self.record_fetch(
                    endpoint,
                    changed,
                    "success",
                    duration_ms=duration_ms,
                )
                logger.info(
                    "GTFS-Realtime %s: %s/%s %s, %s changed",
                    feed_name,
                    accepted_count,
                    source_count,
                    kind,
                    changed,
                )
            except Exception as error:
                duration_ms = int((time.monotonic() - started) * 1_000)
                should_backoff = False
                retry_after: float | None = None
                if isinstance(error, RealtimeFetchError):
                    if error.status == 429 or (
                        error.status is not None and error.status >= 500
                    ):
                        should_backoff = True
                        retry_after = error.retry_after
                elif isinstance(error, asyncio.TimeoutError) or (
                    aiohttp is not None and isinstance(error, aiohttp.ClientError)
                ):
                    should_backoff = True
                if should_backoff:
                    self._consecutive_realtime_failures += 1
                    base = float(
                        self.realtime_interval_seconds + RATE_LIMIT_SAFETY_SECONDS
                    )
                    delay = _backoff_seconds(
                        self._consecutive_realtime_failures,
                        base=base,
                        maximum=MAX_REALTIME_BACKOFF_SECONDS,
                        retry_after=retry_after,
                    )
                    self._realtime_backoff_until = time.monotonic() + delay
                    await self._extend_realtime_backoff(delay)
                    logger.warning(
                        "GTFS-Realtime backoff set to %.1fs after failure #%s",
                        delay,
                        self._consecutive_realtime_failures,
                    )
                logger.error("GTFS-Realtime poll failed: %s", error)
                await self.record_fetch(
                    endpoint,
                    0,
                    "failed",
                    error=str(error),
                    duration_ms=duration_ms,
                )

    async def poll_trip_updates(self) -> None:
        """Compatibility alias for callers using the former poll method."""

        await self.poll_realtime()

    async def prune_working_tables(self) -> None:
        """Expire API projections only after the legacy source has been retired."""

        async with self.pool.connection() as connection:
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
                # the daily import holds this lock for its whole transaction, so
                # skip and try again next pass rather than wait it out
                locked = await (
                    await connection.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
                        (STATIC_IMPORT_LOCK,),
                    )
                ).fetchone()
                if locked and locked[0]:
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

            if finished_stops or samples or trips:
                logger.info(
                    "expired %s live bus states into %s segment-hours, "
                    "%s delay samples, %s trip freshness rows",
                    finished_stops,
                    rolled_segments,
                    samples,
                    trips,
                )

    async def schedule_task(
        self,
        name: str,
        function: Any,
        interval_seconds: int,
        *,
        initial_delay: bool = False,
    ) -> None:
        logger.info("starting %s task every %ss", name, interval_seconds)
        if initial_delay:
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=interval_seconds)
                return
            except asyncio.TimeoutError:
                pass

        while not self._shutdown.is_set():
            try:
                await function()
            except Exception as error:
                logger.error("%s task failed: %s", name, error)

            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue
            break

    async def run(self) -> None:
        startup_task: asyncio.Task[None] | None = None
        shutdown_waiter: asyncio.Task[bool] | None = None
        workers: list[asyncio.Task[None]] = []
        try:
            await self.init()
            self._install_signal_handlers()
            has_active_feed = await self._active_feed_version_id() is not None
            startup_task = asyncio.create_task(self.refresh_static_feed())
            shutdown_waiter = asyncio.create_task(self._shutdown.wait())
            if not has_active_feed:
                completed, _pending = await asyncio.wait(
                    (startup_task, shutdown_waiter),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if shutdown_waiter in completed:
                    return

                await startup_task
                startup_task = None
                if self._shutdown.is_set():
                    return

            workers = [
                asyncio.create_task(
                    self.schedule_task(
                        "static GTFS",
                        self.refresh_static_feed,
                        self.static_refresh_seconds,
                        initial_delay=True,
                    )
                )
            ]
            if self.api_key is None:
                logger.info("NTA_API_KEY is absent; running in static-only mode")
            else:
                workers.append(
                    asyncio.create_task(
                        self.schedule_task(
                            "GTFS-Realtime",
                            self.poll_realtime,
                            self.realtime_interval_seconds
                            + RATE_LIMIT_SAFETY_SECONDS,
                        )
                    )
                )
                workers.append(
                    asyncio.create_task(
                        self.schedule_task(
                            "bus working-table cleanup",
                            self.prune_working_tables,
                            300,
                            initial_delay=True,
                        )
                    )
                )
            await shutdown_waiter
        finally:
            tasks = [
                task for task in (startup_task, shutdown_waiter, *workers)
                if task is not None
            ]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()


def _positive_int_environment(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


def _binary_environment(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    if value not in ("0", "1"):
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1"


def _trip_updates_url_from_environment() -> str:
    """Prefer the explicit URL setting, then the legacy name."""

    return (
        os.getenv("NTA_TRIP_UPDATES_URL")
        or os.getenv("NTA_GTFSR_URL")
        or DEFAULT_TRIP_UPDATES_URL
    )


def _vehicles_url_from_environment() -> str:
    return os.getenv("NTA_VEHICLES_URL") or DEFAULT_VEHICLES_URL


def _alerts_url_from_environment() -> str | None:
    """empty NTA_ALERTS_URL turns alert polling off"""

    value = os.getenv("NTA_ALERTS_URL")
    if value is None:
        return DEFAULT_ALERTS_URL
    return value.strip() or None


def _realtime_url_from_environment() -> str:
    """Backward-compatible alias for the TripUpdates URL setting."""

    return _trip_updates_url_from_environment()


async def main() -> None:
    daemon = NtaBusDaemon(
        os.environ["DATABASE_URL"],
        api_key=os.getenv("NTA_API_KEY"),
        archive_directory=os.getenv("BUS_GTFS_ARCHIVE_DIRECTORY"),
        gtfs_url=os.getenv("NTA_GTFS_URL", DEFAULT_GTFS_URL),
        trip_updates_url=_trip_updates_url_from_environment(),
        vehicles_url=_vehicles_url_from_environment(),
        alerts_url=_alerts_url_from_environment(),
        static_refresh_seconds=_positive_int_environment(
            "BUS_STATIC_REFRESH_SECONDS", DEFAULT_STATIC_REFRESH_SECONDS
        ),
        realtime_interval_seconds=_positive_int_environment(
            "BUS_REALTIME_INTERVAL_SECONDS", MIN_REALTIME_INTERVAL_SECONDS
        ),
        write_legacy_stop_updates=_binary_environment(
            "BUS_WRITE_LEGACY_STOP_UPDATES", False
        ),
    )
    await daemon.run()


if __name__ == "__main__":
    asyncio.run(main())
