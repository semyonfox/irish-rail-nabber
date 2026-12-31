"""Hourly delay history, and segment and dwell totals per service day."""

import logging
from datetime import datetime, timedelta
from typing import Dict

from psycopg import sql

logger = logging.getLogger(__name__)

# rail segment rollups. a service day is final once its late trains have
# finished, so a day is rolled up from 04:00 the next morning
RAIL_SEGMENT_DAYS_PER_RUN = 3
# bump when the rollup SQL changes, days rolled up by an older version are redone
RAIL_SEGMENT_LOGIC = 2
RAIL_SEGMENT_LOOKBACK_DAYS = 400
RAIL_RECHECK_DAYS = 3

# ADR-0005
_LATE = "((EXTRACT(EPOCH FROM {a} - {s})::int + 129600) %% 86400 - 43200)"
_RUN = "((EXTRACT(EPOCH FROM {b} - {a})::int + 86400) %% 86400)"

# last known state of every station call for one service date. 00:00 is the
# feed's placeholder for an origin arrival or destination departure
RAIL_CALLS_SQL = """
CREATE TEMP TABLE segment_calls ON COMMIT DROP AS
SELECT train_code, location_order, location_code, location_type,
       CASE WHEN location_type <> 'O' THEN scheduled_arrival END AS sa,
       CASE WHEN location_type <> 'D' THEN scheduled_departure END AS sd,
       actual_arrival AS aa, actual_departure AS ad
FROM (
    SELECT DISTINCT ON (train_code, location_order)
           train_code, location_order, location_code, location_type,
           scheduled_arrival, scheduled_departure, actual_arrival, actual_departure
    FROM train_movements
    WHERE train_date = %(service_date)s
      AND fetched_at >= %(movements_from)s
      AND fetched_at < %(movements_to)s
      AND location_code IS NOT NULL
    ORDER BY train_code, location_order, fetched_at DESC
) latest
WHERE location_type <> 'T'
"""

RAIL_SEGMENT_INSERT_SQL = f"""
INSERT INTO rail_segment_delay_hourly (
    service_date, hour_local, from_code, to_code, trains, gain_sum_s,
    gain_pos_sum_s, gain_sq_sum, max_gain_s, run_sum_s, sched_run_sum_s
)
SELECT %(service_date)s, hour_local, from_code, to_code, count(*), sum(gain),
       sum(GREATEST(gain, 0)), sum(gain::bigint * gain), max(gain),
       sum(sched_run + gain), sum(sched_run)
FROM (
    SELECT from_code, to_code, EXTRACT(HOUR FROM sd)::smallint AS hour_local,
           {_LATE.format(a="naa", s="nsa")} - {_LATE.format(a="ad", s="sd")} AS gain,
           {_RUN.format(a="sd", b="nsa")} AS sched_run
    FROM (
        SELECT location_code AS from_code, sd, ad,
               lead(location_code) OVER w AS to_code,
               lead(sa) OVER w AS nsa,
               lead(aa) OVER w AS naa
        FROM segment_calls
        WINDOW w AS (PARTITION BY train_code ORDER BY location_order)
    ) legs
    WHERE to_code IS NOT NULL
      AND sd IS NOT NULL AND ad IS NOT NULL
      AND nsa IS NOT NULL AND naa IS NOT NULL
) segs
-- ADR-0005
WHERE abs(gain) <= 3600 AND sched_run <= 21600 AND sched_run + gain > 0
GROUP BY hour_local, from_code, to_code
"""

RAIL_DWELL_INSERT_SQL = f"""
INSERT INTO rail_dwell_delay_hourly (
    service_date, hour_local, station_code, trains, gain_sum_s, gain_pos_sum_s,
    max_gain_s, dwell_sum_s, sched_dwell_sum_s
)
SELECT %(service_date)s, hour_local, location_code, count(*), sum(gain),
       sum(GREATEST(gain, 0)), max(gain), sum(sched_dwell + gain), sum(sched_dwell)
FROM (
    SELECT location_code, EXTRACT(HOUR FROM sd)::smallint AS hour_local,
           {_LATE.format(a="ad", s="sd")} - {_LATE.format(a="aa", s="sa")} AS gain,
           {_RUN.format(a="sa", b="sd")} AS sched_dwell
    FROM (
        SELECT *, lag(ad) OVER (PARTITION BY train_code ORDER BY location_order) AS prev_ad
        FROM segment_calls
    ) with_previous
    WHERE location_type = 'S'
      AND sa IS NOT NULL AND sd IS NOT NULL AND aa IS NOT NULL AND ad IS NOT NULL
      -- a copied arrival would count the run from the previous station as dwell
      AND aa IS DISTINCT FROM prev_ad
) calls
WHERE abs(gain) <= 3600 AND sched_dwell <= 3600 AND sched_dwell + gain >= 0
GROUP BY hour_local, location_code
"""


def rail_day_params(service_date) -> Dict:
    """bounds for one service date's movements, bound as plain values so
    timescale skips every other chunk at plan time"""
    day_start = datetime.combine(service_date, datetime.min.time())
    return {
        "service_date": service_date,
        "movements_from": day_start - timedelta(days=1),
        "movements_to": day_start + timedelta(days=2),
    }


RAIL_DAYS_DUE_SQL = """
SELECT d::date, r.service_date IS NOT NULL
FROM generate_series(
    (NOW() AT TIME ZONE 'Europe/Dublin')::date - %(lookback)s,
    (NOW() AT TIME ZONE 'Europe/Dublin' - INTERVAL '28 hours')::date,
    INTERVAL '1 day'
) d
LEFT JOIN {table} r ON r.service_date = d::date AND r.logic >= %(logic)s
WHERE r.service_date IS NULL
   OR (d::date >= (NOW() AT TIME ZONE 'UTC')::date - %(recheck)s
       AND r.computed_at < (d::date + 2)::timestamp AT TIME ZONE 'UTC'
       AND NOW() >= (d::date + 2)::timestamp AT TIME ZONE 'UTC'
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE 'UTC') NOT BETWEEN 2 AND 5)
ORDER BY d DESC LIMIT %(limit)s
"""


async def rail_days_due(conn, table: str, logic: int):
    """finished days not built yet, then each day once more when its late
    arrivals are in. true marks a day that was built before"""
    days = await (await conn.execute(
        sql.SQL(RAIL_DAYS_DUE_SQL).format(table=sql.Identifier(table)),
        {
            "lookback": RAIL_SEGMENT_LOOKBACK_DAYS, "recheck": RAIL_RECHECK_DAYS,
            "logic": logic, "limit": RAIL_SEGMENT_DAYS_PER_RUN,
        },
    )).fetchall()
    # end the implicit transaction so each day commits on its own
    # and its ON COMMIT DROP temp table goes with it
    await conn.commit()
    return days


async def rollup_rail_segments(pool) -> None:
    """roll finished service days into segment and dwell totals, newest
    first, a few days per run so the backfill stays gentle"""
    async with pool.connection() as conn:
        days = await rail_days_due(conn, "rail_segment_rollup_days", RAIL_SEGMENT_LOGIC)
        for service_date, _ in days:
            params = rail_day_params(service_date)
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM rail_segment_delay_hourly WHERE service_date = %s",
                    (service_date,),
                )
                await conn.execute(
                    "DELETE FROM rail_dwell_delay_hourly WHERE service_date = %s",
                    (service_date,),
                )
                await conn.execute(RAIL_CALLS_SQL, params)
                segments = await conn.execute(RAIL_SEGMENT_INSERT_SQL, params)
                await conn.execute(RAIL_DWELL_INSERT_SQL, params)
                await conn.execute(
                    """INSERT INTO rail_segment_rollup_days (service_date, legs, logic)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (service_date) DO UPDATE SET
                           legs = EXCLUDED.legs, logic = EXCLUDED.logic,
                           computed_at = NOW()""",
                    (service_date, segments.rowcount, RAIL_SEGMENT_LOGIC),
                )
            logger.info(f"rail segments {service_date}: {segments.rowcount} segment-hours")


async def refresh_delay_history_rollups(pool) -> None:
    """Recompute only recent mutable hourly history buckets.

    a train's call at a station counts once, in the hour its board entry last
    changed. counting every stored row would weigh late trains more, because
    their entries change more often. the trailing buckets are replaced because a
    call moves out of an hour when it changes again in the next one.

    a call is only repeated if its entry sits unchanged for over two hours and
    then changes, because its old hour is final by then. boards list a call 90
    minutes ahead, so the train has to be stuck half an hour past its time"""
    async with pool.connection() as conn:
        await conn.execute(
            """DELETE FROM delay_history_hourly
               WHERE bucket >= date_trunc('hour', NOW()) - INTERVAL '2 hours'"""
        )
        cursor = await conn.execute(
            """INSERT INTO delay_history_hourly (
                   bucket, scope_code, avg_late_minutes, p95_late_minutes,
                   max_late_minutes, on_time_pct, event_count, refreshed_at
               )
               SELECT
                   bucket,
                   CASE WHEN GROUPING(station_code) = 1 THEN '' ELSE station_code END,
                   AVG(late_minutes)::float8,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY late_minutes)::float8,
                   MAX(late_minutes),
                   (COUNT(*) FILTER (WHERE late_minutes <= 5) * 100.0 / COUNT(*))::float8,
                   COUNT(*),
                   NOW()
               FROM (
                   SELECT DISTINCT ON (train_code, station_code, train_date)
                       date_trunc('hour', fetched_at) AS bucket, station_code, late_minutes
                   FROM station_events
                   WHERE fetched_at >= date_trunc('hour', NOW()) - INTERVAL '2 hours'
                       AND late_minutes IS NOT NULL
                       AND station_code IS NOT NULL
                       AND NOT (
                           ABS(late_minutes) > 720
                           OR (
                               late_minutes < -60
                               AND COALESCE(expected_arrival, expected_departure) IS NOT NULL
                               AND COALESCE(NULLIF(scheduled_arrival, TIME '00:00'), NULLIF(scheduled_departure, TIME '00:00'), scheduled_arrival, scheduled_departure) IS NOT NULL
                               AND COALESCE(expected_arrival, expected_departure) < COALESCE(NULLIF(scheduled_arrival, TIME '00:00'), NULLIF(scheduled_departure, TIME '00:00'), scheduled_arrival, scheduled_departure)
                           )
                       )
                   ORDER BY train_code, station_code, train_date, fetched_at DESC
               ) calls
               GROUP BY GROUPING SETS ((bucket, station_code), (bucket))"""
        )
        logger.info(f"history rollups: {cursor.rowcount} hourly scopes refreshed")
