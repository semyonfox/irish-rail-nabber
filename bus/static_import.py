"""Copy a static GTFS archive into its versioned tables."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from typing import Any

from bus.common import FEED_SOURCE, DatabaseRow
from bus.timetable_delta import (
    SHAPE_POINTS,
    STOP_TIMES,
    baseline,
    drop_staging,
    stage,
    too_many_changes,
    write_changes,
    write_full,
)
from bus.gtfs_archive import (
    BusCalendar,
    StaticFeedSelection,
    iter_bus_shape_points,
    iter_bus_stop_times,
)

COPY_BATCH_ROWS = 5_000

# trips still running when a new timetable lands keep using the old version's
# stop times until they finish, or the segment rollup can't time them
PRUNE_STOP_TIMES_SQL = """DELETE FROM bus_stop_times
   WHERE feed_version_id IN (
       SELECT version.id FROM transit_feed_versions version
       WHERE version.source = %s AND version.id <> %s
         AND NOT EXISTS (
             SELECT 1 FROM bus_stop_live live WHERE live.feed_version_id = version.id
         )
         AND NOT EXISTS (SELECT FROM transit_feed_versions child WHERE child.timetable_base_id = version.id)
   )"""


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
    service_dates: int = 0
    timetable_rows_written: int = 0
    staged_rows: int = 0
    removed_rows: int = 0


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
    """COPY rows in bounded CSV chunks without buffering the full feed.

    Chunks are built in a thread because stop_times has millions of rows and
    psycopg's copy.write gives the loop only one turn per chunk, which stalls
    the realtime polls for the whole import.
    """

    statement = (
        f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT CSV, NULL '')"
    )
    pending = iter(rows)
    count = 0

    async with connection.cursor() as cursor:
        async with cursor.copy(statement) as copy:
            while True:
                data, written = await asyncio.to_thread(_csv_batch, pending)
                if not written:
                    break
                count += written
                await copy.write(data)

    return count


def _csv_batch(rows: Iterator[DatabaseRow]) -> tuple[str, int]:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    written = 0
    for row in islice(rows, COPY_BATCH_ROWS):
        writer.writerow(row)
        written += 1
    return buffer.getvalue(), written


async def find_imported_version(
    connection: Any, content_sha256: str
) -> tuple[int, bool, bool, bool] | None:
    """Find this archive's version, and whether its stop times, shapes and dates are loaded."""

    cursor = await connection.execute(
        """SELECT id, imported_at,
                  EXISTS (
                      SELECT 1 FROM bus_timetable_stop_times
                      WHERE feed_version_id = transit_feed_versions.id
                  ),
                  shapes_imported,
                  calendar_start IS NOT NULL
           FROM transit_feed_versions
           WHERE source = %s AND content_sha256 = %s
           ORDER BY id DESC
           LIMIT 1""",
        (FEED_SOURCE, content_sha256),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    if row[1] is None:
        raise RuntimeError("matching static feed version exists but was never imported")
    return int(row[0]), bool(row[2]), bool(row[3]), bool(row[4])


async def _copy_stop_times(
    connection: Any,
    version_id: int,
    archive: zipfile.ZipFile,
    selection: StaticFeedSelection,
    action: str,
) -> int:
    count = await _copy_rows(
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
        _prefixed_rows(version_id, iter_bus_stop_times(archive, selection.trip_ids)),
    )
    if count != selection.stop_time_count:
        raise RuntimeError(
            f"stop-time count changed while {action} the static archive"
        )
    return count


async def _copy_shape_points(
    connection: Any,
    version_id: int,
    archive: zipfile.ZipFile,
    selection: StaticFeedSelection,
    action: str,
) -> int:
    count = await _copy_rows(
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
        _prefixed_rows(version_id, iter_bus_shape_points(archive, selection.shape_ids)),
    )
    if count != selection.shape_point_count:
        raise RuntimeError(
            f"shape-point count changed while {action} the static archive"
        )
    return count


async def _copy_calendar(
    connection: Any, version_id: int, calendar: BusCalendar | None
) -> int:
    if calendar is None:
        return 0
    cursor = await connection.execute(
        """UPDATE transit_feed_versions SET calendar_start = %s, calendar_end = %s
           WHERE id = %s AND calendar_start IS NULL RETURNING id""",
        (calendar.start, calendar.end, version_id),
    )
    if await cursor.fetchone() is None:
        return 0
    return await _copy_rows(
        connection,
        "bus_service_dates",
        ("feed_version_id", "service_id", "service_date"),
        _prefixed_rows(version_id, calendar.dates),
    )


async def restore_version(
    connection: Any,
    archive: zipfile.ZipFile,
    selection: StaticFeedSelection,
    version: tuple[int, bool, bool, bool],
) -> StaticImportResult:
    """Reload what was pruned while a version was inactive, or never loaded."""

    version_id, has_stop_times, has_shapes, _ = version
    stop_time_count = 0
    if not has_stop_times:
        await connection.execute(
            "DELETE FROM bus_stop_times WHERE feed_version_id = %s", (version_id,)
        )
        stop_time_count = await _copy_stop_times(
            connection, version_id, archive, selection, "restoring"
        )

    shape_point_count = 0
    if not has_shapes:
        await connection.execute(
            "DELETE FROM bus_shape_points WHERE feed_version_id = %s", (version_id,)
        )
        shape_point_count = await _copy_shape_points(
            connection, version_id, archive, selection, "restoring"
        )
        await connection.execute(
            "UPDATE transit_feed_versions SET shapes_imported = TRUE WHERE id = %s",
            (version_id,),
        )

    date_count = await _copy_calendar(connection, version_id, selection.calendar)
    return StaticImportResult(
        version_id,
        imported=bool(date_count) or not (has_stop_times and has_shapes),
        row_count=date_count + stop_time_count + shape_point_count,
        service_dates=date_count,
        stop_times=stop_time_count,
        shape_points=shape_point_count,
    )


async def load_new_version(
    connection: Any,
    archive: zipfile.ZipFile,
    selection: StaticFeedSelection,
    content_sha256: str,
    downloaded_at: datetime,
) -> StaticImportResult:
    previous = (
        await baseline(connection)
        if os.getenv("BUS_INCREMENTAL_TIMETABLE_ENABLED") == "1"
        else None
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

    date_count = await _copy_calendar(connection, version_id, selection.calendar)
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
    staged_rows = removed_rows = 0
    if previous is None:
        shape_point_count = await _copy_shape_points(
            connection, version_id, archive, selection, "reading"
        )
        stop_time_count = await _copy_stop_times(
            connection, version_id, archive, selection, "reading"
        )
        written = shape_point_count + stop_time_count
    else:
        shapes = await stage(
            connection,
            SHAPE_POINTS,
            _prefixed_rows(version_id, iter_bus_shape_points(archive, selection.shape_ids)),
            previous.previous_id,
            _copy_rows,
        )
        calls = await stage(
            connection,
            STOP_TIMES,
            _prefixed_rows(version_id, iter_bus_stop_times(archive, selection.trip_ids)),
            previous.previous_id,
            _copy_rows,
        )
        shape_point_count, stop_time_count = shapes.rows, calls.rows
        if (shape_point_count, stop_time_count) != (
            selection.shape_point_count,
            selection.stop_time_count,
        ):
            raise RuntimeError("row count changed while reading the static archive")
        staged_rows = shapes.rows + calls.rows
        removed_rows = shapes.removed + calls.removed
        if too_many_changes(previous, (shapes, calls)):
            written = await write_full(connection, SHAPE_POINTS)
            written += await write_full(connection, STOP_TIMES)
        else:
            written = await write_changes(connection, SHAPE_POINTS, previous.base_id, version_id)
            written += await write_changes(connection, STOP_TIMES, previous.base_id, version_id)
            await connection.execute(
                """UPDATE transit_feed_versions
                   SET timetable_base_id = %s, timetable_changes = %s WHERE id = %s""",
                (previous.base_id, previous.changes + shapes.changed + calls.changed, version_id),
            )
        await drop_staging(connection)

    await connection.execute(
        """UPDATE transit_feed_versions
           SET imported_at = NOW(), shapes_imported = TRUE
           WHERE id = %s""",
        (version_id,),
    )
    return StaticImportResult(
        feed_version_id=version_id,
        imported=True,
        timetable_rows_written=written,
        staged_rows=staged_rows,
        removed_rows=removed_rows,
        row_count=(
            date_count
            + agency_count
            + route_count
            + stop_count
            + trip_count
            + written
        ),
        service_dates=date_count,
        agencies=agency_count,
        routes=route_count,
        stops=stop_count,
        trips=trip_count,
        stop_times=stop_time_count,
        shape_points=shape_point_count,
    )


async def activate_version(connection: Any, version_id: int) -> int:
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
           WHERE source = %s AND id <> %s
             AND timetable_base_id IS NULL
             AND NOT EXISTS (SELECT FROM transit_feed_versions child WHERE child.timetable_base_id = transit_feed_versions.id)""",
        (FEED_SOURCE, version_id),
    )
    await connection.execute(
        """DELETE FROM bus_shape_points
           WHERE feed_version_id IN (
               SELECT id FROM transit_feed_versions
               WHERE source = %s AND id <> %s AND timetable_base_id IS NULL
                 AND NOT EXISTS (SELECT FROM transit_feed_versions child WHERE child.timetable_base_id = transit_feed_versions.id)
           )""",
        (FEED_SOURCE, version_id),
    )
    cursor = await connection.execute(PRUNE_STOP_TIMES_SQL, (FEED_SOURCE, version_id))
    # the planner expects one row for a version its statistics lack, and trip searches time out
    await connection.execute(
        """ANALYZE bus_service_dates (feed_version_id), bus_stop_times (feed_version_id),
                   bus_stops (feed_version_id), bus_trips (feed_version_id), transit_feed_versions"""
    )
    return max(0, cursor.rowcount)
