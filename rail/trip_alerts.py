"""Evaluate saved rail journeys. The only sender records decisions locally."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rail.timetable import DUBLIN

CANDIDATES = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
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


async def send_alert(cursor, row, now, expected, delay, decision):
    evidence = {
        "from": row["from_codes"][0],
        "to": row["to_codes"][0],
        "minimum": row["min_delay_minutes"],
        "source": row["source"],
        "departed": row["departed"],
        "days": row["days"],
        "previous": row["alert_number"],
        "previous_delay": row["prior_delay"],
        "previous_cancelled": row["prior_cancelled"],
    }
    for field in ("starts_at", "ends_at", "board_poll", "movement_poll", "reported_at",
                  "cancelled_at", "scheduled_departure"):
        value = row[field]
        evidence[field] = value.isoformat() if value is not None else None
    await cursor.execute(
        """INSERT INTO rail_trip_alert_log
           (alert_id, subscriber_id, service_date, train_code, decided_at, decision,
            alert_number, scheduled_departure, expected_departure, delay_minutes,
            cancelled, evidence)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (subscriber_id, service_date, train_code, alert_number) DO NOTHING""",
        (row["alert_id"], row["subscriber_id"], row["service_date"], row["train_code"],
         now, decision.reason, decision.number, row["departure"], expected, delay,
         row["cancelled_at"] is not None, Jsonb(evidence)),
    )


async def check_trip_alerts(pool, thresholds):
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext('rail_trip_alerts')) AS locked")
        if not (await cursor.fetchone())["locked"]:
            return
        await cursor.execute("SELECT EXISTS (SELECT 1 FROM rail_trip_alerts) AS active")
        if not (await cursor.fetchone())["active"]:
            return
        now = datetime.now(UTC)
        until = now.replace(tzinfo=None)
        await cursor.execute(
            CANDIDATES,
            {"now": now, "cutoff": until - timedelta(hours=24), "until": until},
            prepare=False,
        )
        selected = set()
        for row in await cursor.fetchall():
            departure = row["departure"]
            if not in_window(departure, row["days"], row["starts_at"], row["ends_at"]):
                continue
            expected, delay = live_departure(
                departure, row["scheduled_departure"], row["expected_departure"]
            )
            if (expected or departure) <= now:
                continue
            key = row["subscriber_id"], row["service_date"], row["train_code"]
            previous = None
            if row["alert_number"]:
                previous = Previous(row["alert_number"], row["prior_delay"], row["prior_cancelled"])
            decision = decide(
                minimum=row["min_delay_minutes"], delay=delay, cancelled=row["cancelled_at"] is not None,
                stale=stale_data(row, now, thresholds), departed=row["departed"], previous=previous,
            )
            if decision.number:
                if key in selected:
                    decision = Decision("overlapping_window")
                else:
                    selected.add(key)
            if (decision.reason, delay) == (row["last_decision"], row["last_delay"]):
                continue
            await send_alert(cursor, row, now, expected, delay, decision)
