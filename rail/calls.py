"""Final station calls and timing points for My trip."""

import logging
from datetime import time
from itertools import groupby
from typing import NamedTuple

from rail.filed_times import EARLY
from rail.rollups import RAIL_SEGMENT_DAYS_PER_RUN, RAIL_SEGMENT_LOOKBACK_DAYS, rail_day_params

logger = logging.getLogger(__name__)
RAIL_CALL_LOGIC = 4
SENSOR_OVERLAP_SECONDS = 180

MOVEMENTS = """
SELECT DISTINCT ON (train_code, location_order)
       train_code, location_order, location_code, location_type,
       scheduled_arrival, scheduled_departure, actual_arrival, actual_departure,
       auto_arrival, auto_departure
FROM train_movements
WHERE train_date = %(service_date)s
  AND fetched_at >= %(movements_from)s AND fetched_at < %(movements_to)s
ORDER BY train_code, location_order, fetched_at DESC, id DESC
"""


SECTION_CHANGES = """
INSERT INTO rail_section_changes (service_date, from_code, to_code, changes_s)
WITH booked AS (
    SELECT service_date, lag(station_code) OVER journey AS from_code, station_code AS to_code,
           arrival_delay_s - lag(departure_delay_s) OVER journey AS change_s,
           lag(auto_arrival) OVER journey AS previous_auto, auto_arrival, valid_arrival
    FROM rail_calls
    WHERE service_date = %s
      AND (scheduled_arrival IS NOT NULL OR actual_arrival IS NOT NULL OR auto_arrival)
    WINDOW journey AS (PARTITION BY service_date, train_code ORDER BY stop_order)
)
SELECT service_date, from_code, to_code, array_agg(change_s)
FROM booked
WHERE previous_auto AND auto_arrival AND valid_arrival
  AND from_code <> to_code AND abs(change_s) <= 3600
GROUP BY service_date, from_code, to_code
"""


class Movement(NamedTuple):
    train: str
    order: int
    station: str | None
    kind: str | None
    scheduled_arrival: time | None
    scheduled_departure: time | None
    arrival: time | None
    departure: time | None
    auto_arrival: bool | None
    auto_departure: bool | None


def seconds(t: time) -> int:
    return t.hour * 3600 + t.minute * 60 + t.second


def delay(actual: time | None, scheduled: time | None) -> int | None:
    if actual is None or scheduled is None:
        return None
    return (seconds(actual) - seconds(scheduled) + 43200) % 86400 - 43200


def _clear_early(actual: time | None, scheduled: time | None, auto: bool | None):
    """Older reports still hold times from another run of the train."""
    if actual and scheduled and time(0) not in (actual, scheduled):
        if delay(actual, scheduled) < -EARLY.total_seconds():
            return None, False
    return actual, auto


def final_calls(day, movements):
    """Include automatic passes at timing points when checking the next arrival."""
    for train, journey in groupby(movements, key=lambda row: row.train):
        last_auto = previous_departure = previous_schedule = None
        for row in journey:
            sa = row.scheduled_arrival if row.kind != "O" else None
            sd = row.scheduled_departure if row.kind != "D" else None
            arrival = row.arrival if row.kind != "O" else None
            departure = row.departure if row.kind != "D" else None
            arrival, auto_arrival = _clear_early(arrival, sa, row.auto_arrival)
            departure, auto_departure = _clear_early(departure, sd, row.auto_departure)
            late = delay(arrival, sa)
            valid = late is not None
            overlap = SENSOR_OVERLAP_SECONDS if auto_arrival else 0
            if valid and last_auto is not None:
                valid = delay(arrival, last_auto) >= -overlap
            if valid and previous_departure is not None:
                run = delay(arrival, previous_departure)
                valid = run >= -overlap if auto_arrival else run > 0
                if valid and previous_schedule is not None:
                    gain = late - delay(previous_departure, previous_schedule)
                    scheduled_run = (seconds(sa) - seconds(previous_schedule)) % 86400
                    valid = abs(gain) <= 3600 and scheduled_run <= 21600

            for automatic, passing in ((auto_arrival, arrival), (auto_departure, departure)):
                if automatic and passing is not None:
                    if last_auto is None or delay(passing, last_auto) > 0:
                        last_auto = passing
            if not row.station:
                continue
            if row.kind == "T":
                if departure is None:
                    departure, sd = arrival, sa
                yield (day, train, row.order, row.station, None, sd, None, departure,
                       None, delay(departure, sd), False, False)
                continue
            previous_departure, previous_schedule = departure, sd
            yield (day, train, row.order, row.station, sa, sd, arrival, departure,
                   late, delay(departure, sd), bool(auto_arrival), valid)


async def rollup_rail_calls(pool):
    async with pool.connection() as conn:
        days = await (await conn.execute(
            """SELECT d::date
               FROM generate_series(
                   (NOW() AT TIME ZONE 'Europe/Dublin')::date - %s,
                   (NOW() AT TIME ZONE 'Europe/Dublin' - INTERVAL '28 hours')::date,
                   INTERVAL '1 day'
               ) d
               WHERE NOT EXISTS (
                   SELECT 1 FROM rail_call_rollup_days r
                   WHERE r.service_date = d::date AND r.logic >= %s
               )
               ORDER BY d DESC LIMIT %s""",
            (RAIL_SEGMENT_LOOKBACK_DAYS, RAIL_CALL_LOGIC, RAIL_SEGMENT_DAYS_PER_RUN),
        )).fetchall()
        await conn.commit()

        for (day,) in days:
            async with conn.transaction():
                rows = await (await conn.execute(
                    MOVEMENTS, rail_day_params(day), prepare=False
                )).fetchall()
                calls = final_calls(day, (Movement(*row) for row in rows))
                await conn.execute("DELETE FROM rail_calls WHERE service_date = %s", (day,))
                count = 0
                async with conn.cursor() as cursor:
                    async with cursor.copy(
                        """COPY rail_calls (service_date, train_code, stop_order, station_code,
                               scheduled_arrival, scheduled_departure, actual_arrival,
                               actual_departure, arrival_delay_s, departure_delay_s,
                               auto_arrival, valid_arrival) FROM STDIN"""
                    ) as copy:
                        for call in calls:
                            await copy.write_row(call)
                            count += 1
                await conn.execute("DELETE FROM rail_section_changes WHERE service_date = %s", (day,))
                await conn.execute(SECTION_CHANGES, (day,), prepare=False)
                await conn.execute(
                    """INSERT INTO rail_call_rollup_days (service_date, calls, logic)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (service_date) DO UPDATE SET
                           calls = EXCLUDED.calls, logic = EXCLUDED.logic,
                           computed_at = NOW()""",
                    (day, count, RAIL_CALL_LOGIC),
                )
            logger.info("rail calls %s: %s stops", day, count)
