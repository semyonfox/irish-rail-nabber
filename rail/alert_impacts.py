"""Measure how delays changed while a service notice was live."""

import logging
from datetime import datetime, timezone
from typing import Dict, List
from zoneinfo import ZoneInfo

from rail.rollups import rail_day_params

logger = logging.getLogger(__name__)

DUBLIN_TZ = ZoneInfo("Europe/Dublin")

ALERT_IMPACT_CATEGORIES = ["delay", "disruption", "works"]

# ADR-0005
ALERT_IMPACT_SQL = """
WITH stops AS (
    SELECT DISTINCT m.train_code, m.location_code, m.location_order
    FROM train_movements m
    WHERE m.train_date = %(service_date)s
      AND m.fetched_at >= %(movements_from)s
      AND m.fetched_at < %(movements_to)s
      AND m.location_type <> 'T'
      AND m.location_code IS NOT NULL
), spans AS (
    SELECT train_code, MIN(location_order) AS lo, MAX(location_order) AS hi
    FROM stops
    WHERE location_code = ANY(%(codes)s::text[])
    GROUP BY train_code
    HAVING cardinality(%(codes)s::text[]) > 1
       AND COUNT(DISTINCT location_code) = cardinality(%(codes)s::text[])
), corridor AS (
    SELECT array_agg(DISTINCT code ORDER BY code) AS codes
    FROM (
        SELECT s.location_code AS code
        FROM stops s JOIN spans p USING (train_code)
        WHERE s.location_order BETWEEN p.lo AND p.hi
        UNION
        SELECT unnest(%(codes)s::text[])
    ) c
), w (label, weeks_back, s, f) AS (
    SELECT 'during', 0, %(h0)s::timestamp, %(t1)s::timestamp
    UNION ALL SELECT 'pre', 0, %(h0)s::timestamp - INTERVAL '2 hours', %(h0)s::timestamp
    UNION ALL SELECT 'baseline', g, %(h0)s::timestamp, %(t1)s::timestamp
        FROM generate_series(1, 4) g
    UNION ALL SELECT 'pre_baseline', g, %(h0)s::timestamp - INTERVAL '2 hours', %(h0)s::timestamp
        FROM generate_series(1, 4) g
)
SELECT c.codes, w.label, SUM(d.event_count)::bigint,
       SUM(d.avg_late_minutes * d.event_count) / NULLIF(SUM(d.event_count), 0),
       MAX(d.max_late_minutes)
FROM corridor c
CROSS JOIN w
JOIN delay_history_hourly d
  ON d.scope_code = ANY(c.codes)
 AND d.bucket >= w.s - w.weeks_back * INTERVAL '7 days'
 AND d.bucket < w.f - w.weeks_back * INTERVAL '7 days'
GROUP BY c.codes, w.label
"""


def alert_impact_params(codes: List[str], starts_at: datetime, ends_at: datetime) -> Dict:
    """bind plain values so timescale can skip chunks at plan time. bounds
    derived inside the SQL made the planner scan every train_movements chunk"""
    return {
        **rail_day_params(starts_at.astimezone(DUBLIN_TZ).date()),
        "codes": codes,
        # rollup buckets and fetched_at are naive UTC
        "h0": starts_at.astimezone(timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0),
        "t1": ends_at.astimezone(timezone.utc).replace(tzinfo=None),
    }


async def compute_alert_impacts(pool) -> None:
    """compare delays along each finished alert's corridor with the same
    window on the previous four weeks, using the hourly rollups"""
    async with pool.connection() as conn:
        pending = await (
            await conn.execute(
                """SELECT alert_key, location_codes, starts_at,
                          LEAST(ends_at, last_seen, starts_at + INTERVAL '24 hours'),
                          LEAST(ends_at, last_seen) <= starts_at, last_seen
                   FROM rail_service_alerts
                   WHERE impact_computed_at IS NULL
                     AND category = ANY(%s)
                     AND cardinality(location_codes) > 0
                     -- rollups rewrite the hour and the two before it, wait until they settle
                     AND LEAST(ends_at, last_seen) < NOW() - INTERVAL '3 hours'
                   ORDER BY starts_at
                   LIMIT 20""",
                (ALERT_IMPACT_CATEGORIES,),
            )
        ).fetchall()

        # every write below checks last_seen is unchanged, so a notice that
        # reappears mid-run is left for the next pass instead of being settled
        for alert_key, codes, starts_at, ends_at, never_ran, seen in pending:
            if never_ran:
                # withdrawn, or stopped being seen, before it was due to start
                await conn.execute(
                    """UPDATE rail_service_alerts SET
                           corridor_codes = NULL, impact_events = NULL,
                           impact_avg_late = NULL, impact_max_late = NULL,
                           baseline_avg_late = NULL, pre_avg_late = NULL,
                           pre_baseline_avg_late = NULL, impact_window_end = NULL,
                           impact_computed_at = NOW()
                       WHERE alert_key = %s AND last_seen = %s""",
                    (alert_key, seen),
                )
                await conn.commit()
                continue
            rows = await (
                await conn.execute(ALERT_IMPACT_SQL, alert_impact_params(codes, starts_at, ends_at))
            ).fetchall()
            stats = {label: (n, avg, max_late) for corridor, label, n, avg, max_late in rows}
            corridor = rows[0][0] if rows else codes
            during = stats.get("during", (0, None, None))
            await conn.execute(
                """UPDATE rail_service_alerts SET
                       corridor_codes = %s, impact_events = %s,
                       impact_avg_late = %s, impact_max_late = %s,
                       baseline_avg_late = %s, pre_avg_late = %s,
                       pre_baseline_avg_late = %s, impact_window_end = %s,
                       impact_computed_at = NOW()
                   WHERE alert_key = %s AND last_seen = %s""",
                (
                    corridor,
                    during[0],
                    during[1],
                    during[2],
                    stats.get("baseline", (0, None, None))[1],
                    stats.get("pre", (0, None, None))[1],
                    stats.get("pre_baseline", (0, None, None))[1],
                    ends_at,
                    alert_key,
                    seen,
                ),
            )
            await conn.commit()

        if pending:
            logger.info(f"alert impacts: {len(pending)} alerts matched to delays")
