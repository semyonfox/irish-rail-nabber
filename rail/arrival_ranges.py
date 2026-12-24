"""One held-out service day per hour. Publish a new 60-day model once per day."""

import asyncio
import logging
import random
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from datetime import datetime, time, timedelta
from functools import cache
from itertools import groupby
from operator import itemgetter
from typing import NamedTuple

from rail.arrival_model import historical_model, publish_model
from rail.arrival_replay import Call, REPLAY_SQL, Score, cutoff, score_trains
from rail.calls import RAIL_CALL_LOGIC
from rail.rollups import rail_day_params
from rail.timetable import DUBLIN

logger = logging.getLogger(__name__)

NEXT_DAY_SQL = """
SELECT d.service_date
FROM rail_call_rollup_days d
WHERE d.service_date BETWEEN %(latest)s::date - 20 AND %(latest)s
  AND d.logic >= %(logic)s
  AND NOT EXISTS (SELECT 1 FROM rail_range_days s WHERE s.service_date = d.service_date)
  AND NOT EXISTS (SELECT 1 FROM rail_range_days WHERE scored_at > now() - interval '1 hour')
  AND (SELECT count(*) FROM rail_call_rollup_days earlier
       WHERE earlier.service_date >= d.service_date - 60 AND earlier.service_date < d.service_date
         AND earlier.logic >= %(logic)s) = 60
ORDER BY d.service_date DESC LIMIT 1
"""

MISSES_SQL = """
SELECT service_date, service, misses_s, late_misses_s
FROM rail_range_scores
WHERE service_date BETWEEN %s::date - 21 AND %s
ORDER BY service_date
"""

SCORES_SQL = """
SELECT service, predictions, covered, late, late_covered, history_error_s,
       estimate_error_s, unchanged_error_s
FROM (
    SELECT service, predictions, covered, cardinality(late_misses_s) AS late,
           late_covered, history_error_s, estimate_error_s, unchanged_error_s,
           row_number() OVER (PARTITION BY service ORDER BY service_date DESC) AS position
    FROM rail_range_scores
) ranked
WHERE position <= 21
ORDER BY service, position
"""


class Totals(NamedTuple):
    predictions: int
    covered: int
    late: int
    late_covered: int
    history: int
    estimate: int
    unchanged: int


@cache
def draws(days):
    rng = random.Random(20261224)
    return [rng.choices(range(days), k=days) for _ in range(2000)]


def passes_gate(days):
    if len(days) < 10:
        return False
    totals = Totals(*map(sum, zip(*days)))
    if totals.predictions < 500 or not totals.late:
        return False
    if not (0.75 <= totals.covered / totals.predictions <= 0.88
            and 0.75 <= totals.late_covered / totals.late <= 0.88):
        return False
    if totals.history >= min(totals.estimate, totals.unchanged):
        return False
    gains = []
    for sample in draws(len(days)):
        n = model = estimate = unchanged = 0
        for i in sample:
            d = days[i]
            n += d.predictions
            model += d.history
            estimate += d.estimate
            unchanged += d.unchanged
        gains.append((min(estimate, unchanged) - model) / n)
    gains.sort()
    return gains[49] * 0.025 + gains[50] * 0.975 > 0


def padding(misses):
    # rolling conformal margins by lateness keep the more frequent on-time runs from masking late misses
    rank = (4 * (misses.total() + 1) + 4) // 5
    for distance in sorted(misses):
        rank -= misses[distance]
        if rank <= 0:
            return distance
    return 0


def calibrate(rows, first, latest):
    """Recompute coverage in date order even when the backfill runs backwards."""
    window = deque()
    prior = (Counter(), Counter())
    updates = []
    for day, batch in groupby(rows, itemgetter(0)):
        while window and window[0][0] < day - timedelta(days=21):
            _, expired = window.popleft()
            for counts, old in zip(prior, expired):
                counts.subtract(old)
        widths = tuple(map(padding, prior))
        today = (Counter(), Counter())
        for _, service, normal, late in batch:
            if day >= first:
                late_hits = bisect_right(late, widths[1])
                hits = late_hits + bisect_right(normal, widths[0])
                updates.append((hits, late_hits, day, service))
            today[0].update(normal)
            today[1].update(late)
        for counts, new in zip(prior, today):
            counts.update(new)
        window.append((day, today))
    recent = (Counter(), Counter())
    for day, counts in window:
        if day > latest - timedelta(days=21):
            for dest, source in zip(recent, counts):
                dest.update(source)
    return updates, tuple(map(padding, recent))


def accepted_services(rows):
    return [
        service for service, group in groupby(rows, itemgetter(0))
        if passes_gate([Totals(*row[1:]) for row in group])
    ]


async def replay(conn, day, table, targets):
    params = rail_day_params(day)
    params["movements_to"] = cutoff(day + timedelta(days=1))
    scores = defaultdict(Score)
    async with conn.cursor(name="range_replay") as cursor:
        cursor.itersize = 2000
        await cursor.execute(REPLAY_SQL, params)
        train = None
        rows, batch = [], []
        async for record in cursor:
            if train != record[0]:
                if rows:
                    batch.append((train, rows))
                if len(batch) == 20:
                    await asyncio.to_thread(score_trains, batch, day, table, targets, scores)
                    batch = []
                train, rows = record[0], []
            rows.append(Call(*record[1:]))
        if rows:
            batch.append((train, rows))
        await asyncio.to_thread(score_trains, batch, day, table, targets, scores)
    return [score.row(day, service) for service, score in scores.items()]


async def refresh(conn, day, published):
    table, targets = await historical_model(conn, day)
    scores = await replay(conn, day, table, targets)
    async with conn.cursor() as cursor:
        await cursor.executemany(
            """INSERT INTO rail_range_scores
               (service_date, service, predictions, history_error_s, estimate_error_s,
                unchanged_error_s, misses_s, late_misses_s)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", scores,
        )
    latest = max(day, published) if published else day
    misses = await (await conn.execute(MISSES_SQL, (day, latest))).fetchall()
    updates, margins = await asyncio.to_thread(calibrate, misses, day, latest)
    async with conn.cursor() as cursor:
        await cursor.executemany(
            """UPDATE rail_range_scores SET covered = %s, late_covered = %s
               WHERE service_date = %s AND service = %s""", updates,
        )
    totals = await (await conn.execute(SCORES_SQL)).fetchall()
    services = await asyncio.to_thread(accepted_services, totals)
    if published is None or day > published:
        targets = await publish_model(conn, day + timedelta(days=1))
        await conn.execute(
            """INSERT INTO rail_range_model
               (through_date, targets, services, padding_s, late_padding_s)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (singleton) DO UPDATE SET through_date = excluded.through_date,
                 targets = excluded.targets, services = excluded.services,
                 padding_s = excluded.padding_s, late_padding_s = excluded.late_padding_s""",
            (day, targets, services, *margins),
        )
    else:
        await conn.execute(
            """UPDATE rail_range_model SET services = %s, padding_s = %s, late_padding_s = %s""",
            (services, *margins),
        )
    await conn.execute("INSERT INTO rail_range_days (service_date) VALUES (%s)", (day,))
    logger.info("rail ranges scored %s: %s services enabled", day, len(services))


async def refresh_arrival_ranges(pool):
    now = datetime.now(DUBLIN)
    if 2 <= now.hour < 4:
        return
    latest = (now - timedelta(hours=28)).date()
    dump = datetime.combine(now.date(), time(2), DUBLIN)
    if dump <= now:
        dump += timedelta(days=1)
    async with asyncio.timeout(dump.timestamp() - now.timestamp()), pool.connection() as conn:
        lock = await conn.execute("SELECT pg_try_advisory_xact_lock(290029)")
        if not (await lock.fetchone())[0]:
            return
        await conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        await conn.execute("SET LOCAL statement_timeout = '10min'")
        row = await (await conn.execute(
            NEXT_DAY_SQL, {"latest": latest, "logic": RAIL_CALL_LOGIC}
        )).fetchone()
        if row:
            model = await (await conn.execute("SELECT through_date FROM rail_range_model")).fetchone()
            await refresh(conn, row[0], model[0] if model else None)
