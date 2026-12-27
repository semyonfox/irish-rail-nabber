"""Read the bus rows out of a static GTFS ZIP."""

from __future__ import annotations

import csv
import io
import logging
import math
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import BinaryIO

from bus.common import BUS_ROUTE_TYPES, DatabaseRow, FeedFormatError
from bus.values import parse_gtfs_time
from rail.timetable import service_days

logger = logging.getLogger(__name__)

DEFAULT_AGENCY_ID = "__default_agency__"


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
            # keep DictReader's last value for duplicate columns before normalising names
            positions = {key: i for i, key in enumerate(header)}
            columns = [(key.strip().lower(), i) for key, i in positions.items()]
            for line_number, row in enumerate(filter(bool, reader), start=2):
                if len(row) < len(header):
                    row.extend([""] * (len(header) - len(row)))
                yield line_number, {key: row[i].strip() for key, i in columns}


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
class BusCalendar:
    start: date
    end: date
    dates: tuple[tuple[str, date], ...]


def bus_calendar(archive: zipfile.ZipFile, services: set[str]) -> BusCalendar | None:
    files = {path.rsplit("/", 1)[-1].lower() for path in archive.namelist()}

    def rows(name: str) -> Iterator[dict[str, str]]:
        if name in files:
            for _, row in _gtfs_rows(archive, name):
                yield row

    try:
        if files.isdisjoint({"calendar.txt", "calendar_dates.txt"}):
            raise FeedFormatError("missing calendar.txt and calendar_dates.txt")
        weekly = [r for r in rows("calendar.txt") if r["service_id"] in services]
        exceptions = [r for r in rows("calendar_dates.txt") if r["service_id"] in services]
        if not weekly and not exceptions:
            raise FeedFormatError("no calendar entries for bus services")
        info = next(rows("feed_info.txt"), {})
        dates = [r["date"] for r in exceptions]
        start = date.fromisoformat(
            info.get("feed_start_date") or min(dates + [r["start_date"] for r in weekly])
        )
        end = date.fromisoformat(
            info.get("feed_end_date") or max(dates + [r["end_date"] for r in weekly])
        )
        if end < start or (end - start).days > 730:
            raise ValueError("invalid feed dates")
        active = service_days(weekly, exceptions, start, end)
        if missing := services - active.keys():
            raise FeedFormatError(f"calendar missing service ID {min(missing)}")
    except (ValueError, KeyError, csv.Error, zipfile.BadZipFile, zlib.error, EOFError) as error:
        logger.warning("importing bus timetable without service dates: %s", error)
        return None
    return BusCalendar(
        start,
        end,
        tuple((service, day) for service, days in active.items() for day in sorted(days)),
    )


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
    calendar: BusCalendar | None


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
    parse_time = lru_cache(maxsize=512)(parse_gtfs_time)
    for line_number, row in _gtfs_rows(archive, "stop_times.txt"):
        if row.get("trip_id") not in trip_ids:
            continue
        stop_id = _required_field(row, "stop_id", "stop_times.txt", line_number)
        _csv_int(
            row.get("stop_sequence", ""),
            "stop_sequence",
            "stop_times.txt",
            line_number,
            required=True,
        )
        try:
            parse_time(row.get("arrival_time"))
            parse_time(row.get("departure_time"))
        except ValueError as error:
            raise FeedFormatError(f"stop_times.txt:{line_number}: {error}") from error
        used_stop_ids.add(stop_id)
        stop_time_count += 1

    if stop_time_count == 0:
        raise FeedFormatError("GTFS archive contains no stop times for bus trips")

    shape_point_count = 0
    found_shape_ids: set[str] = set()
    for shape_id, *_point in iter_bus_shape_points(archive, frozenset(shape_ids)):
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
        calendar=bus_calendar(archive, {str(t[2]) for t in trips}),
    )


def iter_bus_stop_times(
    archive: zipfile.ZipFile, trip_ids: frozenset[str]
) -> Iterator[DatabaseRow]:
    parse_time = lru_cache(maxsize=512)(parse_gtfs_time)
    for line_number, row in _gtfs_rows(archive, "stop_times.txt"):
        trip_id = row.get("trip_id", "")
        if trip_id not in trip_ids:
            continue
        stop_id = _required_field(row, "stop_id", "stop_times.txt", line_number)
        stop_sequence = _csv_int(
            row.get("stop_sequence", ""),
            "stop_sequence",
            "stop_times.txt",
            line_number,
            required=True,
        )
        try:
            arrival_seconds = parse_time(row.get("arrival_time"))
            departure_seconds = parse_time(row.get("departure_time"))
        except ValueError as error:
            raise FeedFormatError(f"stop_times.txt:{line_number}: {error}") from error
        yield (
            trip_id,
            stop_sequence,
            stop_id,
            arrival_seconds,
            departure_seconds,
        )


def iter_bus_shape_points(
    archive: zipfile.ZipFile, shape_ids: frozenset[str]
) -> Iterator[DatabaseRow]:
    if not shape_ids:
        return

    for line_number, row in _gtfs_rows(archive, "shapes.txt"):
        shape_id = row.get("shape_id", "")
        if shape_id not in shape_ids:
            continue

        sequence = _csv_int(
            row.get("shape_pt_sequence", ""),
            "shape_pt_sequence",
            "shapes.txt",
            line_number,
            required=True,
        )
        latitude = _csv_float(
            row.get("shape_pt_lat", ""),
            "shape_pt_lat",
            "shapes.txt",
            line_number,
            required=True,
        )
        longitude = _csv_float(
            row.get("shape_pt_lon", ""),
            "shape_pt_lon",
            "shapes.txt",
            line_number,
            required=True,
        )
        distance = _csv_float(
            row.get("shape_dist_traveled", ""),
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


def select_static_feed_file(feed_file: BinaryIO) -> StaticFeedSelection:
    feed_file.seek(0)
    with zipfile.ZipFile(feed_file) as archive:
        return _select_static_feed(archive)
