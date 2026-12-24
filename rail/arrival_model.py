"""Fit delay changes by train and ordered station pair on earlier finished days."""

from datetime import timedelta

MIN_GROUP = 30

TARGETS_SQL = """
SELECT station_code
FROM rail_calls
WHERE service_date >= %(as_of)s::date - 60 AND service_date < %(as_of)s
  AND actual_arrival IS NOT NULL
GROUP BY station_code
HAVING count(*) FILTER (WHERE auto_arrival) * 5 >= count(*) * 4
"""

PUBLISHED_SQL = """
SELECT train_code, from_code, to_code, changes_s, runs
FROM rail_arrival_ranges
"""

MODEL_SQL = """
WITH history AS MATERIALIZED (
    SELECT service_date, train_code, stop_order, station_code, actual_departure,
           actual_arrival, arrival_delay_s, departure_delay_s,
           valid_arrival, auto_arrival,
           (extract(epoch FROM actual_arrival - lag(actual_departure) OVER journey)::int
            + 129600) %% 86400 - 43200 AS run_s,
           (extract(epoch FROM scheduled_arrival - lag(scheduled_departure) OVER journey)::int
            + 129600) %% 86400 - 43200 AS scheduled_run_s
    FROM rail_calls
    WHERE service_date >= %(as_of)s::date - 60 AND service_date < %(as_of)s
    WINDOW journey AS (PARTITION BY service_date, train_code ORDER BY stop_order)
), pairs AS (
    SELECT DISTINCT ON (x.train_code, x.station_code, y.station_code, x.service_date)
           x.train_code, x.station_code AS from_code, y.station_code AS to_code,
           y.arrival_delay_s - x.departure_delay_s AS change
    FROM history x JOIN history y USING (service_date, train_code)
    WHERE x.stop_order < y.stop_order AND x.departure_delay_s IS NOT NULL
      AND y.valid_arrival AND y.auto_arrival AND y.arrival_delay_s IS NOT NULL
      AND y.station_code = ANY(%(targets)s::text[])
      AND (extract(epoch FROM y.actual_arrival - x.actual_departure)::int
           + 129600) %% 86400 > 43200
      AND (y.run_s IS NULL OR y.scheduled_run_s IS NULL OR
           (y.run_s > 0 AND abs(y.run_s - y.scheduled_run_s) <= 3600))
    ORDER BY x.train_code, x.station_code, y.station_code, x.service_date,
             x.stop_order, y.stop_order
)
SELECT train_code, from_code, to_code, array_agg(change ORDER BY change), count(*)::int
FROM pairs
GROUP BY train_code, from_code, to_code
HAVING count(*) >= %(minimum)s
"""


async def model_params(conn, as_of):
    targets = await (await conn.execute(TARGETS_SQL, {"as_of": as_of})).fetchall()
    return {"as_of": as_of, "targets": [row[0] for row in targets], "minimum": MIN_GROUP}


async def historical_model(conn, day):
    previous = await (await conn.execute(
        "SELECT targets FROM rail_range_model WHERE through_date = %s",
        (day - timedelta(days=1),),
    )).fetchone()
    table = {}
    async with conn.cursor(name="range_history") as cursor:
        cursor.itersize = 1000
        if previous:
            targets = previous[0]
            await cursor.execute(PUBLISHED_SQL)
        else:
            params = await model_params(conn, day)
            targets = params["targets"]
            await cursor.execute(MODEL_SQL, params)
        async for train, source, target, changes, runs in cursor:
            table[train, source, target] = tuple(
                changes[(runs * decile - 1) // 10] for decile in (1, 5, 9)
            )
    return table, set(targets)


async def publish_model(conn, as_of):
    params = await model_params(conn, as_of)
    await conn.execute("DELETE FROM rail_arrival_ranges")
    await conn.execute(
        """INSERT INTO rail_arrival_ranges
           (train_code, from_code, to_code, changes_s, runs)
        """ + MODEL_SQL, params,
    )
    return params["targets"]
