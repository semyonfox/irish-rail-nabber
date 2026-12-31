"""Store a new timetable as changes to the last full copy."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from bus.common import DatabaseRow, FEED_SOURCE


# a new full copy starts once the changes on top of one pass this share of the timetable, so
# reads stay close to one plain table and old versions can't pile up for good
MAX_CHANGED_SHARE = 0.25

# valid_until of a row that still applies, the column's default
OPEN = 2**63 - 1


@dataclass(frozen=True, slots=True)
class BulkTable:
    name: str
    view: str
    keys: tuple[str, ...]
    values: tuple[str, ...]

    @property
    def columns(self) -> tuple[str, ...]:
        return ("feed_version_id", *self.keys, *self.values)


STOP_TIMES = BulkTable(
    "bus_stop_times",
    "bus_timetable_stop_times",
    ("trip_id", "stop_sequence"),
    ("stop_id", "arrival_seconds", "departure_seconds"),
)
SHAPE_POINTS = BulkTable(
    "bus_shape_points",
    "bus_timetable_shape_points",
    ("shape_id", "shape_pt_sequence"),
    ("shape_pt_lat", "shape_pt_lon", "shape_dist_traveled"),
)


@dataclass(frozen=True, slots=True)
class Staged:
    rows: int
    changed: int
    removed: int


@dataclass(frozen=True, slots=True)
class Baseline:
    base_id: int
    previous_id: int
    changes: int


async def baseline(connection: Any) -> Baseline | None:
    cursor = await connection.execute(
        """SELECT COALESCE(active.timetable_base_id, active.id), latest.id, latest.timetable_changes
           FROM transit_feed_versions active
           JOIN LATERAL (
               SELECT id, timetable_changes FROM transit_feed_versions
               WHERE source = %s AND imported_at IS NOT NULL
                 AND (id = COALESCE(active.timetable_base_id, active.id)
                      OR timetable_base_id = COALESCE(active.timetable_base_id, active.id))
               ORDER BY id DESC LIMIT 1
           ) latest ON true
           WHERE active.source = %s AND active.is_active AND active.shapes_imported
             AND EXISTS (SELECT FROM bus_timetable_stop_times s WHERE s.feed_version_id = active.id)""",
        (FEED_SOURCE, FEED_SOURCE),
    )
    row = await cursor.fetchone()
    return Baseline(*map(int, row)) if row else None


async def stage(
    connection: Any,
    table: BulkTable,
    rows: Iterable[DatabaseRow],
    previous_id: int,
    copy_rows: Callable[[Any, str, Sequence[str], Iterable[DatabaseRow]], Awaitable[int]],
) -> Staged:
    """Load the new rows into a temporary table and work out what changed.

    PostgreSQL does the comparison, so memory here stays the same for any feed size.
    """
    staged, delta = f"stage_{table.name}", f"delta_{table.name}"
    await connection.execute(
        f"""CREATE TEMP TABLE {staged} ON COMMIT DROP AS
            SELECT {', '.join(table.columns)} FROM {table.name} WITH NO DATA"""
    )
    count = await copy_rows(connection, staged, table.columns, rows)
    await connection.execute(f"ALTER TABLE {staged} ADD PRIMARY KEY ({', '.join(table.keys)})")
    await connection.execute(f"ANALYZE {staged}")
    first = table.keys[0]
    join = " AND ".join(f"s.{key} = old.{key}" for key in table.keys)
    differs = " OR ".join(f"s.{column} IS DISTINCT FROM old.{column}" for column in table.values)
    fields = ", ".join(
        [f"COALESCE(s.{key}, old.{key}) AS {key}" for key in table.keys]
        + [
            f"CASE WHEN s.{first} IS NULL THEN old.{column} ELSE s.{column} END AS {column}"
            for column in table.values
        ]
    )
    await connection.execute(
        f"""CREATE TEMP TABLE {delta} ON COMMIT DROP AS
            SELECT {fields}, s.{first} IS NULL AS deleted
            FROM {staged} s FULL JOIN (
                SELECT * FROM {table.view} WHERE feed_version_id = %s
            ) old ON {join}
            WHERE s.{first} IS NULL OR old.{first} IS NULL OR {differs}""",
        (previous_id,),
    )
    await connection.execute(f"ANALYZE {delta}")
    cursor = await connection.execute(
        f"SELECT count(*), count(*) FILTER (WHERE deleted) FROM {delta}"
    )
    changed, removed = await cursor.fetchone()
    return Staged(count, int(changed), int(removed))


def too_many_changes(base: Baseline, staged: Sequence[Staged]) -> bool:
    changes = base.changes + sum(table.changed for table in staged)
    return changes > sum(table.rows for table in staged) * MAX_CHANGED_SHARE


async def write_full(connection: Any, table: BulkTable) -> int:
    columns = ", ".join(table.columns)
    inserted = await connection.execute(
        f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM stage_{table.name}"
    )
    return max(0, inserted.rowcount)


async def write_changes(connection: Any, table: BulkTable, base_id: int, version_id: int) -> int:
    """End the rows this version replaces and add its own. Earlier versions keep theirs."""
    match = " AND ".join(f"old.{key} = d.{key}" for key in table.keys)
    payload = ", ".join((*table.keys, *table.values))
    ended = await connection.execute(
        f"""UPDATE {table.name} old SET valid_until = %s
            FROM delta_{table.name} d
            WHERE old.feed_version_id = %s AND old.valid_until = {OPEN} AND {match}""",
        (version_id, base_id),
    )
    added = await connection.execute(
        f"""INSERT INTO {table.name} (feed_version_id, valid_from, {payload})
            SELECT %s, %s, {payload} FROM delta_{table.name} WHERE NOT deleted""",
        (base_id, version_id),
    )
    return max(0, ended.rowcount) + max(0, added.rowcount)


async def drop_staging(connection: Any) -> None:
    for table in (SHAPE_POINTS, STOP_TIMES):
        await connection.execute(f"DROP TABLE stage_{table.name}, delta_{table.name}")


async def retire_lineages(connection: Any) -> None:
    """Clear a full copy and its changes once none of its versions is active or has a bus running.

    The caller holds the static import lock in the same transaction.
    """
    cursor = await connection.execute(
        """SELECT DISTINCT child.timetable_base_id
           FROM transit_feed_versions child
           WHERE child.source = %s AND child.timetable_base_id IS NOT NULL
             AND NOT EXISTS (
                 SELECT FROM transit_feed_versions member
                 WHERE (member.id = child.timetable_base_id OR member.timetable_base_id = child.timetable_base_id)
                   AND (member.is_active OR EXISTS (
                       SELECT FROM bus_stop_live live WHERE live.feed_version_id = member.id
                   ))
             )""", (FEED_SOURCE,),
    )
    for (base_id,) in await cursor.fetchall():
        # without this a reactivated version would look loaded and never be reloaded
        await connection.execute(
            """UPDATE transit_feed_versions
               SET timetable_base_id = NULL, timetable_changes = 0, shapes_imported = FALSE
               WHERE timetable_base_id = %s OR id = %s""", (base_id, base_id),
        )
        for table in (STOP_TIMES, SHAPE_POINTS):
            await connection.execute(
                f"DELETE FROM {table.name} WHERE feed_version_id = %s", (base_id,)
            )
