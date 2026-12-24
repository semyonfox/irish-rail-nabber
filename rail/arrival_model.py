"""Fit earlier finished days. Bucket -1 is a train and station pair, 16 is pooled."""

from bisect import bisect_left
from datetime import timedelta

MIN_GROUP = 30
POOLED = 16

TARGETS_SQL = """
SELECT station_code
FROM rail_calls
WHERE service_date >= %(as_of)s::date - 60 AND service_date < %(as_of)s
  AND actual_arrival IS NOT NULL
GROUP BY station_code
HAVING count(*) FILTER (WHERE auto_arrival) * 5 >= count(*) * 4
"""

PUBLISHED_SQL = """
SELECT train_code, from_code, to_code, bucket, changes_s, cumulative, runs
FROM rail_arrival_ranges
"""

MODEL_SQL = """
WITH history AS MATERIALIZED (
    SELECT service_date, train_code, stop_order, station_code, actual_departure,
           scheduled_arrival, actual_arrival, arrival_delay_s, departure_delay_s,
           valid_arrival, auto_arrival,
           lag(actual_departure) OVER (
               PARTITION BY service_date, train_code ORDER BY stop_order
           ) AS previous_departure
    FROM rail_calls
    WHERE service_date >= %(as_of)s::date - 60 AND service_date < %(as_of)s
), pairs AS MATERIALIZED (
    SELECT x.train_code, x.station_code AS from_code, y.station_code AS to_code,
           y.arrival_delay_s - x.departure_delay_s AS change,
           4 * width_bucket(
               (extract(epoch FROM y.scheduled_arrival - x.actual_departure)::int
                 + 129600) %% 86400 - 43200, ARRAY[600,1800,3600]
           ) + width_bucket(x.departure_delay_s, ARRAY[0,120,300]) AS bucket
    FROM history x JOIN history y USING (service_date, train_code)
    WHERE x.stop_order < y.stop_order AND x.departure_delay_s IS NOT NULL
      AND y.valid_arrival AND y.auto_arrival AND y.arrival_delay_s IS NOT NULL
      AND y.station_code = ANY(%(targets)s::text[])
      AND (extract(epoch FROM y.actual_arrival - x.actual_departure)::int
           + 129600) %% 86400 > 43200
      AND (y.previous_departure IS NULL OR
           (extract(epoch FROM y.actual_arrival - y.previous_departure)::int
            + 129600) %% 86400 > 43200)
), frequencies AS (
    SELECT coalesce(bucket, 16) AS bucket, change, count(*)::int AS n
    FROM pairs GROUP BY GROUPING SETS ((bucket, change), (change))
), ranks AS (
    SELECT bucket, change, sum(n) OVER (PARTITION BY bucket ORDER BY change)::int AS rank
    FROM frequencies
)
SELECT train_code, from_code, to_code, -1 AS bucket,
       array_agg(change ORDER BY change) AS changes_s, NULL::int[] AS cumulative,
       count(*)::int AS runs
FROM pairs
GROUP BY train_code, from_code, to_code
HAVING count(*) >= %(minimum)s
UNION ALL
SELECT '', '', '', bucket, array_agg(change ORDER BY change),
       array_agg(rank ORDER BY change), max(rank)
FROM ranks GROUP BY bucket
HAVING max(rank) >= %(minimum)s
"""


def quantiles(changes, cumulative, runs):
    ranks = [(runs * decile + 9) // 10 for decile in (1, 5, 9)]
    return tuple(changes[bisect_left(cumulative, r) if cumulative else r - 1] for r in ranks)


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
        async for train, source, target, bucket, changes, cumulative, runs in cursor:
            key = (train, source, target) if train else bucket
            table[key] = quantiles(changes, cumulative, runs)
    return table, set(targets)


async def publish_model(conn, as_of):
    params = await model_params(conn, as_of)
    await conn.execute("DELETE FROM rail_arrival_ranges")
    await conn.execute(
        """INSERT INTO rail_arrival_ranges
           (train_code, from_code, to_code, bucket, changes_s, cumulative, runs)
        """ + MODEL_SQL, params,
    )
    return params["targets"]
