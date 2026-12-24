"""Expand the NTA Irish Rail GTFS archive into dated station calls."""

import asyncio
import csv
import hashlib
import io
import logging
import math
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DUBLIN = ZoneInfo("Europe/Dublin")
URL = "https://www.transportforireland.ie/transitData/Data/GTFS_Irish_Rail.zip"
MAX_DOWNLOAD = 32 * 1024 * 1024
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
logger = logging.getLogger(__name__)


def service_start(day: date) -> datetime:
    """GTFS measures elapsed time from local noon minus twelve hours."""
    return datetime.combine(day, time(12), DUBLIN).astimezone(UTC) - timedelta(hours=12)


def elapsed(value: str) -> timedelta:
    hour, minute, second = map(int, value.split(":"))
    if not (0 <= hour < 48 and 0 <= minute < 60 and 0 <= second < 60):
        raise ValueError(f"invalid rail time {value}")
    return timedelta(hours=hour, minutes=minute, seconds=second)


def service_days(calendar, exceptions, start: date, end: date):
    days = defaultdict(set)
    window = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    for row in calendar:
        first = date.fromisoformat(row["start_date"])
        last = date.fromisoformat(row["end_date"])
        if last < first or any(row[key] not in ("0", "1") for key in WEEKDAYS):
            raise ValueError("invalid rail service calendar")
        active = days[row["service_id"]]
        for day in window:
            if first <= day <= last and row[WEEKDAYS[day.weekday()]] == "1":
                active.add(day)
    for row in exceptions:
        day = date.fromisoformat(row["date"])
        active = days[row["service_id"]]
        if row["exception_type"] == "2":
            active.discard(day)
        elif row["exception_type"] == "1":
            if start <= day <= end:
                active.add(day)
        else:
            raise ValueError("invalid rail calendar exception")
    return dict(days)


def nearest_station(stop, stations):
    lat, lon = float(stop["stop_lat"]), float(stop["stop_lon"])
    distance, code = min(
        (111 * math.hypot(lat - y, (lon - x) * math.cos(math.radians(lat))), code)
        for code, y, x in stations
    )
    if not distance <= 3:
        raise ValueError(f"no station near {stop['stop_name']}")
    return code


def rows(archive, name):
    with archive.open(name + ".txt") as source:
        yield from csv.DictReader(io.TextIOWrapper(source, encoding="utf-8-sig", newline=""))


def expand(data, stations, today):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 128 * 1024 * 1024:
            raise ValueError("oversized rail archive")
        info, = rows(archive, "feed_info")
        first = date.fromisoformat(info["feed_start_date"])
        last = date.fromisoformat(info["feed_end_date"])
        if not first <= today <= last:
            raise ValueError("rail feed does not cover today")
        start = max(today - timedelta(days=1), first)
        end = min(today + timedelta(days=8), last)
        days = service_days(rows(archive, "calendar"), rows(archive, "calendar_dates"), start, end)
        codes = {s["stop_id"]: nearest_station(s, stations) for s in rows(archive, "stops")}
        trips = {t["trip_id"]: t for t in rows(archive, "trips")}
        stops = defaultdict(list)
        for row in rows(archive, "stop_times"):
            stops[row["trip_id"]].append((
                int(row["stop_sequence"]), codes[row["stop_id"]],
                elapsed(row["arrival_time"]), elapsed(row["departure_time"]),
                row["pickup_type"], row["drop_off_type"],
            ))

    if stops.keys() != trips.keys() or set(codes.values()) != {s[1] for route in stops.values() for s in route}:
        raise ValueError("rail trips and stop times disagree")
    calls = []
    for trip_id, trip in trips.items():
        code = trip["trip_short_name"].strip()
        route = sorted(stops[trip_id])
        if not code or not trip_id or len(route) < 2 or route[0][5] != "1" or route[-1][4] != "1":
            raise ValueError(f"incomplete rail trip {trip_id}")
        if any(a[0] == b[0] or a[3] > b[2] for a, b in zip(route, route[1:])):
            raise ValueError(f"invalid stop sequence for {trip_id}")
        for day in days[trip["service_id"]]:
            base = service_start(day)
            for order, station, arrival, departure, _, _ in route:
                calls.append((day, code, trip_id, order, station, base + arrival,
                              base + departure, trip["trip_headsign"] or None))
    if not calls:
        raise ValueError("empty rail timetable")
    return calls, (first, last, start, end)


class RailTimetable:
    def __init__(self, pool, session):
        self.pool = pool
        self.session = session
        self.data = None
        self.expanded = None
        self.etag = None
        self.modified = None

    async def refresh(self):
        headers = {}
        if self.etag:
            headers["If-None-Match"] = self.etag
        if self.modified:
            headers["If-Modified-Since"] = self.modified
        today = datetime.now(DUBLIN).date()
        async with self.session.get(URL, headers=headers, timeout=90) as response:
            if response.status == 304 and self.data is not None:
                data, etag, modified = self.data, self.etag, self.modified
            elif response.status == 200:
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(data) + len(chunk) > MAX_DOWNLOAD:
                        raise ValueError("oversized rail timetable download")
                    data.extend(chunk)
                etag = response.headers.get("ETag")
                modified = response.headers.get("Last-Modified")
            else:
                raise ValueError(f"rail timetable HTTP {response.status}")
        if self.expanded == today and data == self.data:
            return

        async with self.pool.connection() as conn:
            stations = await (await conn.execute(
                """SELECT station_code, latitude::float8, longitude::float8 FROM stations
                   WHERE latitude IS NOT NULL AND longitude IS NOT NULL"""
            )).fetchall()
        calls, dates = await asyncio.to_thread(expand, data, stations, today)
        async with self.pool.connection() as conn:
            await conn.execute(
                "DELETE FROM rail_timetable_calls WHERE service_date < %s OR service_date >= %s",
                (today - timedelta(days=1), dates[2]),
            )
            async with conn.cursor() as cursor:
                async with cursor.copy(
                    """COPY rail_timetable_calls (service_date, train_code, trip_id,
                       stop_order, station_code, arrival, departure, headsign) FROM STDIN"""
                ) as copy:
                    for call in calls:
                        await copy.write_row(call)
            await conn.execute(
                """INSERT INTO rail_timetable_import
                       (etag, last_modified, sha256, feed_start, feed_end, window_start, window_end)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (singleton) DO UPDATE SET
                       etag = EXCLUDED.etag, last_modified = EXCLUDED.last_modified,
                       sha256 = EXCLUDED.sha256, imported_at = NOW(),
                       feed_start = EXCLUDED.feed_start, feed_end = EXCLUDED.feed_end,
                       window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end""",
                (etag, modified, hashlib.sha256(data).hexdigest(), *dates),
            )
        self.data, self.etag, self.modified = data, etag, modified
        self.expanded = today
        logger.info("rail timetable: %s calls for %s to %s", len(calls), dates[2], dates[3])
