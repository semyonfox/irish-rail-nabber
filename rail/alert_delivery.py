"""Only the current check can submit its committed decisions."""

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import aiohttp
from psycopg.rows import dict_row

from rail import alert_push as push
from rail.trip_alerts import BOARD, MOVEMENT, candidates, forecast, fresh, polls, quiet, stale_data

logger = logging.getLogger(__name__)


def allowed():
    value = os.getenv("TRIP_ALERTS_ALLOW", "")
    if value == "all":
        return None
    ids = []
    for item in value.split(","):
        item = item.strip()
        try:
            device = UUID(item)
        except ValueError:
            return []
        if str(device) != item.lower():
            return []
        ids.append(device)
    return ids


async def capacity(cur, count):
    await cur.execute("SELECT pg_advisory_xact_lock(hashtext('trip-alert-sends'))")
    await cur.execute("""
        SELECT EXISTS(SELECT FROM trip_alert_checks WHERE blocked_until > now()) AS blocked,
          (SELECT count(*) FROM rail_trip_alert_log WHERE claimed_at >= now()-interval '10 minutes')
          + (SELECT count(*) FROM rail_trip_alert_log WHERE retried_at >= now()-interval '10 minutes') AS used
    """)
    row = await cur.fetchone()
    if row["blocked"]:
        return False
    if row["used"] + count > 200:
        await cur.execute("UPDATE trip_alert_checks SET blocked_until=now()+interval '10 minutes'")
        logger.error("trip alerts paused for ten minutes after exceeding the send limit")
        return False
    return True


async def targets(pool, ids):
    async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("""
            SELECT l.id FROM rail_trip_alert_log l JOIN rail_push_subscribers s ON s.id=l.subscriber_id
            WHERE l.id=ANY(%s) AND l.stage='send' AND l.claimed_at IS NULL
              AND l.decision IN ('delayed','delay_increased','cancelled')
              AND (%s::uuid[] IS NULL OR s.id=ANY(%s))
              AND l.decided_at BETWEEN now()-interval '5 minutes' AND now()
            ORDER BY l.id LIMIT 201
        """, (ids, allowed(), allowed()))
        rows = await cur.fetchall()
        return [r["id"] for r in rows] if await capacity(cur, len(rows)) else []


async def claim(pool, ids, thresholds, retry=False):
    async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SET LOCAL statement_timeout='5s'")
        await cur.execute("""
            SELECT l.*,a.min_delay_minutes,s.kind,s.endpoint,s.p256dh,s.auth_secret,s.quiet_start,s.quiet_end
            FROM rail_trip_alert_log l
            JOIN rail_push_subscribers s ON s.id=l.subscriber_id
            JOIN rail_trip_alerts a ON a.id=l.alert_id AND a.subscriber_id=s.id
            WHERE l.id=ANY(%s) AND stage='send' AND (retry_at IS NOT NULL)=%s
              AND (claimed_at IS NOT NULL)=(retry_at IS NOT NULL) AND retried_at IS NULL
              AND decision IN ('delayed','delay_increased','cancelled')
              AND (%s::uuid[] IS NULL OR s.id=ANY(%s))
              AND a.updated_at=(l.evidence->>'updated_at')::timestamptz
              AND l.sent_at IS NULL AND s.last_used_at>now()-interval '90 days'
              AND l.decided_at BETWEEN now()-interval '5 minutes' AND now()
              AND COALESCE(l.expected_departure,l.scheduled_departure)>now()
            FOR UPDATE OF l
        """, (ids, retry, allowed(), allowed()))
        rows = await cur.fetchall()
        now = datetime.now(UTC)
        ready = []
        seen = await polls(cur, now)
        for mode in {r["mode"] for r in rows}:
            if not fresh(mode, seen, now, thresholds):
                continue
            group = {(r["alert_id"], r["service_date"], r["train_code"]): r
                     for r in rows if r["mode"] == mode}
            async for live in candidates(cur, mode, now, thresholds, [key[0] for key in group]):
                key = live["alert_id"], live["service_date"], live["train_code"]
                row = group.pop(key, None)
                if not row or live["departed"] or bool(live["cancelled_at"]) != row["cancelled"]:
                    continue
                live.update(board_poll=seen[BOARD], movement_poll=seen[MOVEMENT])
                if mode == "rail" and stale_data(live, now, thresholds):
                    continue
                expected, delay = forecast(live)
                if (expected or live["departure"]) <= now:
                    continue
                if retry and not row["cancelled"] and delay is not None and delay >= row["min_delay_minutes"]:
                    # a minute has passed, so say what is true now
                    row.update(expected_departure=expected, delay_minutes=delay)
                elif delay != row["delay_minutes"]:
                    continue
                if quiet(now, row["quiet_start"], row["quiet_end"]):
                    continue
                ready.append(row)
        if not ready or not await capacity(cur, len(ready)):
            return []
        if retry:
            await cur.executemany("""
                UPDATE rail_trip_alert_log SET retried_at=clock_timestamp(),
                    expected_departure=%s,delay_minutes=%s WHERE id=%s
            """, [(r["expected_departure"], r["delay_minutes"], r["id"]) for r in ready])
        else:
            await cur.execute("""
                UPDATE rail_trip_alert_log SET claimed_at=clock_timestamp(),
                    alert_number=coalesce((evidence->>'previous')::int,0)+1
                WHERE id=ANY(%s)
            """, ([r["id"] for r in ready],))
    return ready


async def complete(pool, rows, results):
    async with pool.connection() as conn, conn.transaction():
        for row, (status, wait) in zip(rows, results, strict=True):
            if status == push.REFUSED:
                await conn.execute("DELETE FROM rail_push_subscribers WHERE id=%s", (row["subscriber_id"],))
            elif status == push.SENT:
                await conn.execute("UPDATE rail_trip_alert_log SET sent_at=now() WHERE id=%s", (row["id"],))
            elif status in (push.RETRY, push.LIMITED):
                await conn.execute("UPDATE rail_trip_alert_log SET retry_at=now()+%s*interval '1 second' WHERE id=%s",
                                   (wait, row["id"]))
        if wait := max((r.wait for r in results if r.status == push.LIMITED), default=0):
            await conn.execute("""
                UPDATE trip_alert_checks
                SET blocked_until=greatest(blocked_until, now()+%s*interval '1 second')
            """, (wait,))


async def due(pool):
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("""
            SELECT id FROM rail_trip_alert_log
            WHERE retry_at<=now() AND retried_at IS NULL AND decided_at>now()-interval '5 minutes'
            ORDER BY id LIMIT 200
        """)
        return [r["id"] for r in await cur.fetchall()]


async def submit(session, pool, ids, thresholds, retry):
    rows = await claim(pool, ids, thresholds, retry)
    now = datetime.now(UTC)
    rows = [r for r in rows if now-r["decided_at"] <= timedelta(minutes=5)
            and (r["expected_departure"] or r["scheduled_departure"]) > now
            and not quiet(now, r["quiet_start"], r["quiet_end"])]
    if rows:
        await complete(pool, rows, await asyncio.gather(*(push.send(session, row) for row in rows)))


async def deliver(pool, pending, thresholds):
    if os.getenv("TRIP_ALERTS") != "send" or allowed() == []:
        return
    async with aiohttp.ClientSession(headers={"Accept-Encoding": "identity"},
                                     cookie_jar=aiohttp.DummyCookieJar()) as session:
        for ids, retry in ((await due(pool), True), (await targets(pool, pending), False)):
            for i in range(0, len(ids), 8):
                await submit(session, pool, ids[i:i+8], thresholds, retry)
