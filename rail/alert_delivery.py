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
            SELECT l.id,s.kind FROM rail_trip_alert_log l JOIN rail_push_subscribers s ON s.id=l.subscriber_id
            WHERE l.id=ANY(%s) AND l.stage='send' AND l.claimed_at IS NULL
              AND l.decision IN ('delayed','delay_increased','cancelled')
              AND (%s::uuid[] IS NULL OR s.id=ANY(%s))
              AND l.decided_at BETWEEN now()-interval '5 minutes' AND now()
            ORDER BY l.id LIMIT 201
        """, (ids, allowed(), allowed()))
        rows = await cur.fetchall()
        return rows if await capacity(cur, len(rows)) else []


async def claim(pool, ids, thresholds, retry=False):
    async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SET LOCAL statement_timeout='5s'")
        await cur.execute("""
            SELECT l.*,s.endpoint,s.p256dh,s.auth_secret,s.quiet_start,s.quiet_end
            FROM rail_trip_alert_log l
            JOIN rail_push_subscribers s ON s.id=l.subscriber_id
            JOIN rail_trip_alerts a ON a.id=l.alert_id AND a.subscriber_id=s.id
            WHERE l.id=ANY(%s) AND stage='send' AND (claimed_at IS NOT NULL)=%s AND retried_at IS NULL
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
                if (expected or live["departure"]) <= now or delay != row["delay_minutes"]:
                    continue
                if quiet(now, row["quiet_start"], row["quiet_end"]):
                    continue
                ready.append(row)
        if not ready or not await capacity(cur, len(ready)):
            return []
        query = "UPDATE rail_trip_alert_log SET retried_at=clock_timestamp() WHERE id=ANY(%s)" if retry else """
            UPDATE rail_trip_alert_log SET claimed_at=clock_timestamp(),
                alert_number=coalesce((evidence->>'previous')::int,0)+1
            WHERE id=ANY(%s)
        """
        await cur.execute(query, ([r["id"] for r in ready],))
    return ready


async def complete(pool, rows, results, receipts=False):
    async with pool.connection() as conn, conn.transaction():
        for row, (status, ticket) in zip(rows, results, strict=True):
            if status == push.REFUSED:
                await conn.execute("DELETE FROM rail_push_subscribers WHERE id=%s", (row["subscriber_id"],))
            elif receipts:
                await conn.execute("UPDATE rail_trip_alert_log SET receipt_id=NULL WHERE id=%s", (row["id"],))
            elif status == push.SENT:
                await conn.execute("UPDATE rail_trip_alert_log SET sent_at=now(),receipt_id=%s WHERE id=%s",
                                   (ticket, row["id"]))


async def check_receipts(pool, session):
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("""
            SELECT id, subscriber_id, receipt_id FROM rail_trip_alert_log
            WHERE receipt_id IS NOT NULL AND subscriber_id IS NOT NULL
              AND sent_at <= now()-interval '15 minutes'
              AND (%s::uuid[] IS NULL OR subscriber_id=ANY(%s))
            ORDER BY sent_at LIMIT 100
        """, (allowed(), allowed()))
        rows = await cur.fetchall()
    if rows:
        results = await push.expo(session, rows, receipts=True)
        if results[0][0] == push.RETRY:
            results = await push.expo(session, rows, receipts=True)
        await complete(pool, rows, results, receipts=True)


async def submit(session, pool, ids, kind, thresholds):
    for retry in (False, True):
        rows = await claim(pool, ids, thresholds, retry)
        now = datetime.now(UTC)
        rows = [r for r in rows if now-r["decided_at"] <= timedelta(minutes=5)
                and (r["expected_departure"] or r["scheduled_departure"]) > now
                and not quiet(now, r["quiet_start"], r["quiet_end"])]
        if not rows:
            return
        if kind == "expo":
            results = await push.expo(session, rows)
        else:
            statuses = await asyncio.gather(*(push.browser(session, row) for row in rows))
            results = [(s, None) for s in statuses]
        await complete(pool, rows, results)
        ids = [row["id"] for row, result in zip(rows, results) if result[0] == push.RETRY]
        if not ids:
            return


async def deliver(pool, pending, thresholds):
    if os.getenv("TRIP_ALERTS") != "send" or allowed() == []:
        return
    async with aiohttp.ClientSession(headers={"Accept-Encoding": "identity"},
                                     cookie_jar=aiohttp.DummyCookieJar()) as session:
        await check_receipts(pool, session)
        if not pending:
            return
        rows = await targets(pool, pending)
        for kind, size in (("expo", 100), ("web", 8)):
            ids = [r["id"] for r in rows if r["kind"] == kind]
            for i in range(0, len(ids), size):
                await submit(session, pool, ids[i:i+size], kind, thresholds)
