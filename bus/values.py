"""Tolerant readers for GTFS and GTFS-Realtime field values."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from functools import lru_cache
from typing import Any

from bus.common import UTC


def parse_gtfs_time(value: str | None) -> int | None:
    """Convert a GTFS ``HH:MM:SS`` value to seconds after service-day start.

    GTFS hours may exceed 23 for trips continuing after midnight. Empty values
    remain ``None`` because arrival or departure can be omitted at some stops.
    """

    if value is None or not value.strip():
        return None

    cleaned = value.strip()
    parts = cleaned.split(":")
    if len(parts) != 3 or any(not part.isdigit() for part in parts):
        raise ValueError(f"invalid GTFS time: {value!r}")

    hours, minutes, seconds = (int(part) for part in parts)
    if minutes > 59 or seconds > 59:
        raise ValueError(f"invalid GTFS time: {value!r}")

    return hours * 3_600 + minutes * 60 + seconds


@lru_cache(maxsize=512)
def _canonical_key(value: str) -> str:
    return "".join(character for character in value.lower() if character.isalnum())


def get_field(mapping: Mapping[str, Any] | None, *names: str) -> Any:
    """Read camelCase, PascalCase, or snake_case protobuf JSON fields."""

    if type(mapping) is not dict and not isinstance(mapping, Mapping):
        return None

    if len(names) == 1:
        name = names[0]
        if name in mapping:
            return mapping[name]
    else:
        for name in names:
            if name in mapping:
                return mapping[name]

    wanted = {_canonical_key(name) for name in names}
    for key, value in mapping.items():
        if _canonical_key(key if type(key) is str else str(key)) in wanted:
            return value
    return None


def optional_text(value: object) -> str | None:
    if value is None:
        return None
    cleaned = value.strip() if type(value) is str else str(value).strip()
    return cleaned or None


def optional_int(value: object) -> int | None:
    if value is None or value == "" or type(value) is bool:
        return None
    t = type(value)
    if t is int:
        return value
    if t is str:
        try:
            return int(value)
        except ValueError:
            return None
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def optional_float(value: object) -> float | None:
    if value is None or value == "" or type(value) is bool:
        return None
    t = type(value)
    if t is float:
        return value
    if t is int:
        return float(value)
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def enum_text(value: object) -> str | None:
    cleaned = optional_text(value)
    return cleaned.upper() if cleaned is not None else None


_TRIP_SCHEDULE_RELATIONSHIPS = {
    "0": "SCHEDULED",
    "1": "ADDED",
    "2": "UNSCHEDULED",
    "3": "CANCELED",
    "5": "REPLACEMENT",
    "6": "DUPLICATED",
    "7": "DELETED",
    "8": "NEW",
}
_STOP_SCHEDULE_RELATIONSHIPS = {
    "0": "SCHEDULED",
    "1": "SKIPPED",
    "2": "NO_DATA",
    "3": "UNSCHEDULED",
}
_VEHICLE_STOP_STATUSES = {
    "0": "INCOMING_AT",
    "1": "STOPPED_AT",
    "2": "IN_TRANSIT_TO",
}
_CONGESTION_LEVELS = {
    "0": "UNKNOWN_CONGESTION_LEVEL",
    "1": "RUNNING_SMOOTHLY",
    "2": "STOP_AND_GO",
    "3": "CONGESTION",
    "4": "SEVERE_CONGESTION",
}
_OCCUPANCY_STATUSES = {
    "0": "EMPTY",
    "1": "MANY_SEATS_AVAILABLE",
    "2": "FEW_SEATS_AVAILABLE",
    "3": "STANDING_ROOM_ONLY",
    "4": "CRUSHED_STANDING_ROOM_ONLY",
    "5": "FULL",
    "6": "NOT_ACCEPTING_PASSENGERS",
    "7": "NO_DATA_AVAILABLE",
    "8": "NOT_BOARDABLE",
}


def read_trip_schedule_relationship(value: object) -> str:
    relationship = enum_text(value)
    if relationship is None:
        return "SCHEDULED"
    return _TRIP_SCHEDULE_RELATIONSHIPS.get(relationship, relationship)


def read_stop_schedule_relationship(value: object) -> str | None:
    relationship = enum_text(value)
    if relationship is None:
        return None
    return _STOP_SCHEDULE_RELATIONSHIPS.get(relationship, relationship)


def read_vehicle_stop_status(value: object) -> str | None:
    status = enum_text(value)
    if status is None:
        return None
    return _VEHICLE_STOP_STATUSES.get(status, status)


def read_congestion_level(value: object) -> str | None:
    level = enum_text(value)
    if level is None:
        return None
    return _CONGESTION_LEVELS.get(level, level)


def read_occupancy_status(value: object) -> str | None:
    status = enum_text(value)
    if status is None:
        return None
    return _OCCUPANCY_STATUSES.get(status, status)


def parse_timestamp(value: object) -> datetime | None:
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


def parse_service_date(value: object) -> date | None:
    cleaned = optional_text(value)
    if cleaned is None:
        return None

    try:
        if len(cleaned) == 8 and cleaned.isdigit():
            return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:]))
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def as_mapping(value: object) -> Mapping[str, Any] | None:
    return value if type(value) is dict or isinstance(value, Mapping) else None


def as_items(value: object) -> Sequence[object]:
    t = type(value)
    if t is list or t is tuple:
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    if t is dict or isinstance(value, Mapping):
        return [value]
    return []


def is_true(value: object) -> bool:
    if value is None:
        return False
    t = type(value)
    if t is bool:
        return value
    if t is int or t is float:
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes"}
