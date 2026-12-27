"""Evaluate direct trips once per minute, before any push requests."""

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rail.timetable import DUBLIN

logger = logging.getLogger(__name__)
HERE = Path(__file__).parent
CANDIDATES = {
    mode: """
    WITH alerts AS MATERIALIZED (
        SELECT a.*, s.quiet_start, s.quiet_end FROM rail_trip_alerts a
        JOIN rail_push_subscribers s ON s.id = a.subscriber_id
        WHERE mode = %(mode)s AND (%(ids)s::uuid[] IS NULL OR a.id=ANY(%(ids)s))
          AND s.last_used_at > now() - interval '90 days'
    ), pairs AS MATERIALIZED (SELECT DISTINCT from_codes,to_codes FROM alerts),
    """ + (HERE / name).read_text() + (HERE / "alert_matches.sql").read_text()
    for mode, name in (("rail", "trip_alerts.sql"), ("bus", "bus_alerts.sql"))
}
BUS = "nta_trip_updates"
BOARD = "getStationDataByCodeXML"
MOVEMENT = "getTrainMovementsXML"


@dataclass(frozen=True)
class Previous:
    number: int
    delay: int | None
    cancelled: bool


@dataclass(frozen=True)
class Decision:
    reason: str
    number: int | None = None


def in_window(departure: datetime, days: list[int], start: time, end: time) -> bool:
    local = departure.astimezone(DUBLIN)
    clock = local.time()
    if start < end:
        return local.isoweekday() in days and start <= clock < end
    if clock < end:
        return (local.date() - timedelta(days=1)).isoweekday() in days
    return local.isoweekday() in days and clock >= start


def decide(*, minimum: int, delay: int | None, cancelled: bool, stale: bool,
           departed: bool, previous: Previous | None) -> Decision:
    if departed:
        return Decision("departed")
    if stale:
        return Decision("stale")
    if previous and previous.cancelled:
        return Decision("already_alerted")
    if cancelled:
        return Decision("cancelled", previous.number + 1 if previous else 1)
    if previous and previous.number >= 2:
        return Decision("already_alerted")
    if delay is None or delay < minimum:
        return Decision("below_threshold")
    if previous:
        if previous.delay is None or delay < previous.delay + 10:
            return Decision("already_alerted")
        return Decision("delay_increased", 2)
    return Decision("delayed", 1)


def live_departure(public: datetime, scheduled: time | None, expected: time | None):
    if expected is None:
        return None, None
    local = public.astimezone(DUBLIN)

    def difference(later, earlier):
        delta = datetime.combine(local.date(), later) - datetime.combine(local.date(), earlier)
        return (delta + timedelta(hours=12)) % timedelta(days=1) - timedelta(hours=12)

    working = scheduled or local.time()
    delay = difference(expected, working)
    minutes = int((abs(delay.total_seconds()) + 30) // 60)
    at = public + difference(working, local.time()) + delay
    return at, -minutes if delay < timedelta(0) else minutes


def stale_data(row, now, thresholds):
    def stale(at, seconds):
        return at is None or not 0 <= (now - at).total_seconds() <= seconds

    if stale(row["board_poll"], thresholds[BOARD]) or stale(row["movement_poll"], thresholds[MOVEMENT]):
        return True
    if row["cancelled_at"] is not None:
        return stale(row["cancelled_at"], 240)
    source = BOARD if row["source"] == "board" else MOVEMENT
    return stale(row["reported_at"], thresholds[source])


def quiet(now, start, end):
    return in_window(now, range(1, 8), start, end)


def forecast(row):
    if row["cancelled_at"]:
        return None, None
    if row["mode"] == "rail":
        return live_departure(row["departure"], row["scheduled_departure"], row["expected_departure"])
    seconds = row["seconds"]
    minutes = (abs(seconds) + 30) // 60
    return row["departure"] + timedelta(seconds=seconds), -minutes if seconds < 0 else minutes


async def polls(cursor, now):
    await cursor.execute("""
        SELECT feed, (SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
          WHERE endpoint=feed AND status='success' AND fetched_at <= %s
          ORDER BY fetched_at DESC LIMIT 1) AS at
        FROM unnest(%s::text[]) feed
    """, (now.replace(tzinfo=None), [BOARD, MOVEMENT, BUS]))
    return {r["feed"]: r["at"] for r in await cursor.fetchall()}


def fresh(mode, seen, now, thresholds):
    if mode == "bus":
        return seen[BUS] is not None and 0 <= (now - seen[BUS]).total_seconds() < 240
    return all(seen[k] is not None and 0 <= (now - seen[k]).total_seconds() <= thresholds[k]
               for k in (BOARD, MOVEMENT))


async def candidates(cursor, mode, now, thresholds, ids=None):
    until = now.replace(tzinfo=None)
    async with cursor.connection.cursor(name="alert_candidates", row_factory=dict_row) as stream:
        await stream.execute(CANDIDATES[mode], {
            "mode": mode, "ids": ids, "now": now, "cutoff": until - timedelta(hours=24), "until": until,
            "since": until - timedelta(seconds=max(thresholds[BOARD], thresholds[MOVEMENT])),
        })
        async for row in stream:
            if ids is None:
                yield row
            else:
                for alert_id in row["ids"]:
                    yield dict(row, alert_id=alert_id)


def evaluate(row, now, thresholds, selected, recovering):
    departure = row["departure"]
    if not in_window(departure, row["days"], row["starts_at"], row["ends_at"]):
        return
    expected, delay = forecast(row)
    if (expected or departure) <= now:
        return
    previous = None
    if row["alert_number"]:
        previous = Previous(row["alert_number"], row["prior_delay"], row["prior_cancelled"])
    decision = decide(
        minimum=row["min_delay_minutes"], delay=delay, cancelled=row["cancelled_at"] is not None,
        stale=row["mode"] == "rail" and stale_data(row, now, thresholds),
        departed=row["departed"], previous=previous,
    )
    groups = []
    if decision.number:
        if quiet(now, row["quiet_start"], row["quiet_end"]):
            decision = Decision("quiet")
        elif recovering:
            decision = Decision("recovery")
        first, overlap = [], []
        for alert, owner in zip(row["ids"], row["owners"], strict=True):
            key = owner, row["service_date"], row["train_code"]
            if key in selected:
                overlap.append(alert)
            else:
                selected.add(key)
                first.append(alert)
        groups.extend([(first, decision), (overlap, Decision("overlapping_window"))])
    else:
        groups.append((row["ids"], decision))
    if len(groups) == 1 and (decision.reason, delay) == (row["last_decision"], row["last_delay"]):
        return
    evidence = {
        "from": row["from_codes"][0], "to": row["to_codes"][0],
        "alternate": next(iter(row["from_codes"][1:]), None),
        "minimum": row["min_delay_minutes"],
        "source": "rail_cancelled" if row["mode"] == "rail" and row["cancelled_at"] else row["source"],
        "departed": row["departed"], "days": row["days"], "previous": row["alert_number"],
        "previous_delay": row["prior_delay"], "previous_cancelled": row["prior_cancelled"],
        "label": row["label"],
    }
    for field in ("starts_at", "ends_at", "board_poll", "movement_poll", "reported_at",
                  "cancelled_at", "scheduled_departure"):
        value = row.get(field)
        evidence[field] = value.isoformat() if value is not None else None
    for ids, outcome in groups:
        if ids and (outcome.reason, delay) != (row["last_decision"], row["last_delay"]):
            yield dict(ids=list(map(str, ids)), service_date=row["service_date"].isoformat(),
                       train_code=row["train_code"], decision=outcome.reason, alert_number=outcome.number,
                       scheduled_departure=departure.isoformat(),
                       expected_departure=expected.isoformat() if expected else None,
                       delay_minutes=delay, cancelled=row["cancelled_at"] is not None, evidence=evidence)


async def record(cursor, stage, now, mode, batch):
    await cursor.execute("""
        INSERT INTO rail_trip_alert_log (stage, decided_at, mode, alert_id, subscriber_id,
            service_date, train_code, decision, alert_number, scheduled_departure,
            expected_departure, delay_minutes, cancelled, evidence)
        SELECT %s,%s,%s,a.id,a.subscriber_id,b.service_date,b.train_code,b.decision,
            CASE WHEN %s THEN b.alert_number END,
            b.scheduled_departure,b.expected_departure,b.delay_minutes,b.cancelled,
            b.evidence || jsonb_build_object('updated_at',a.updated_at)
        FROM jsonb_to_recordset(%s) AS b(
            ids uuid[], service_date date, train_code text,
            decision text, alert_number smallint, scheduled_departure timestamptz,
            expected_departure timestamptz, delay_minutes int, cancelled boolean, evidence jsonb)
        CROSS JOIN LATERAL unnest(b.ids) member
        JOIN rail_trip_alerts a ON a.id=member AND a.updated_at <= transaction_timestamp()
        ON CONFLICT DO NOTHING RETURNING id, decision
    """, (stage, now, mode, stage == "log", Jsonb(batch)))
    return [r["id"] for r in await cursor.fetchall() if r["decision"] in
            ("cancelled", "delayed", "delay_increased")]


async def decisions(pool, thresholds, now, stage):
    pending = []
    async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext('rail_trip_alerts')) AS locked")
        if not (await cursor.fetchone())["locked"]:
            return []
        await cursor.execute("SET LOCAL statement_timeout = '30s'")
        await cursor.execute("""
            DELETE FROM rail_trip_alert_log WHERE stage='send' AND claimed_at IS NULL
              AND decision IN ('delayed','delay_increased','cancelled')
        """)
        if stage == "log":
            await cursor.execute("INSERT INTO trip_alert_silent_checks VALUES (%s) ON CONFLICT DO NOTHING", (now,))
        seen = await polls(cursor, now)
        for mode in CANDIDATES:
            healthy = fresh(mode, seen, now, thresholds)
            await cursor.execute("""
                INSERT INTO trip_alert_checks AS c (mode,last_checked,healthy) VALUES (%s,%s,%s)
                ON CONFLICT (mode) DO UPDATE SET last_checked=excluded.last_checked,
                    healthy=excluded.healthy, resume_after=CASE
                        WHEN NOT c.healthy OR excluded.last_checked-c.last_checked > interval '5 minutes'
                        THEN excluded.last_checked + interval '5 minutes' ELSE c.resume_after END
                RETURNING coalesce(resume_after > last_checked,false) AS recovering
            """, (mode,now,healthy))
            recovering = (await cursor.fetchone())["recovering"]
            if not healthy:
                continue
            selected, batch = set(), []
            async for row in candidates(cursor, mode, now, thresholds):
                row.update(board_poll=seen[BOARD], movement_poll=seen[MOVEMENT])
                batch.extend(evaluate(row, now, thresholds, selected, recovering))
                if len(batch) >= 500:
                    pending.extend(await record(cursor, stage, now, mode, batch))
                    batch.clear()
            if batch:
                pending.extend(await record(cursor, stage, now, mode, batch))
    return pending


async def expire_trip_alerts(pool):
    try:
        async with pool.connection() as conn:
            await conn.execute("DELETE FROM trip_alert_silent_checks WHERE checked_at < now() - interval '30 days'")
            await conn.execute("DELETE FROM rail_push_subscribers WHERE last_used_at <= now() - interval '90 days'")
        while True:
            async with pool.connection() as conn:
                rows = await conn.execute("""
                    DELETE FROM rail_trip_alert_log WHERE id IN (
                        SELECT id FROM rail_trip_alert_log WHERE decided_at < now() - interval '30 days'
                        ORDER BY decided_at LIMIT 5000
                    )
                """)
            if rows.rowcount < 5000:
                break
    except Exception:
        logger.error("trip alert retention failed")


async def check_trip_alerts(pool, thresholds):
    stage = os.getenv("TRIP_ALERTS", "off")
    if stage not in ("log", "send"):
        return
    try:
        async with asyncio.timeout(55):
            pending = await decisions(pool, thresholds, datetime.now(UTC), stage)
            if stage == "send":
                from rail.alert_delivery import deliver
                await deliver(pool, pending, thresholds)
    except Exception:
        logger.error("trip alert check failed")
