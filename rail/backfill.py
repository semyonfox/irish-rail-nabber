"""Recover missing observations in a separate history table. Dry run unless --apply."""

import argparse
import asyncio
import csv
import os
import re
import shutil
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time as clock, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import aiohttp
import psycopg

from daemon import BASE_URL
from rail.feed_health import FEED_STALE_SECONDS, parse_feed_thresholds
from rail.parsing import extract_text, parse_xml
from rail.rows import BACKFILL_INSERT_SQL, movement_row

PAUSE = 2
SLOW = 5
FREE = 10 * 1024**3
LOAD = 12
MEMORY = 6 * 1024**2
CONFLICTS = 5
WAITS = 30
STALE = parse_feed_thresholds(os.getenv("FEED_STALE_SECONDS", ""), FEED_STALE_SECONDS)
FEEDS = ("getCurrentTrainsXML", "getHaconTrainsXML", "getStationDataByCodeXML", "getTrainMovementsXML")

LIVE = """
SELECT train_code, location_order, location_code,
       (array_agg(location_type ORDER BY fetched_at DESC))[1],
       scheduled_arrival, scheduled_departure,
       bool_or(actual_arrival IS NOT NULL), bool_or(actual_departure IS NOT NULL)
FROM train_movements
WHERE train_date = %s AND fetched_at >= %s AND fetched_at < %s AND train_code = ANY(%s)
GROUP BY train_code, location_order, location_code, scheduled_arrival, scheduled_departure
"""


class Conflict(ValueError):
    """One journey is unusable. The rest of the run can continue."""


class CutShort(Conflict):
    """Cancelled before its destination, so a good answer with no final arrival."""


class Unsettled(RuntimeError):
    """The live collector is struggling, so leave it alone for a while."""


def read_plan(path, start, end, finals):
    latest = (datetime.now(ZoneInfo("Europe/Dublin")) - timedelta(hours=40)).date()
    if not 0 <= (end - start).days < 60 or end > latest:
        raise ValueError("use up to 60 days after the 04:00 close and 12 hours of follow-ups")
    by_day = defaultdict(dict)
    with path.open(newline="") as stream:
        for stamp, code, reason in csv.reader(stream):
            day = date.fromisoformat(stamp)
            if not re.fullmatch("[A-Z0-9]{1,12}", code) or reason not in ("final", "partial", "absent"):
                raise ValueError(f"bad candidate {day} {code}")
            if start <= day <= end and (not finals or reason == "final"):
                if code in by_day[day]:
                    raise ValueError(f"duplicate candidate {day} {code}")
                by_day[day][code] = reason
    return by_day


def timestamp(value):
    return clock.fromisoformat(value) if value else None


def parse_response(xml, code, day):
    root = parse_xml(xml)
    if root.tag != "ArrayOfObjTrainMovements":
        raise ValueError("unexpected movement response")
    rows = {}
    for item in root:
        stamp = extract_text(item, "TrainDate")
        row = movement_row(item, stamp)
        if (item.tag != "objTrainMovements" or not row or row[0] != code
                or datetime.strptime(stamp, "%d %b %Y").date() != day
                or not row[2] or row[4] in rows or row[5] not in ("O", "S", "T", "C", "D")):
            raise Conflict(f"invalid journey {day} {code}")
        for value in row[8:14]:
            timestamp(value)
        rows[row[4]] = row
    kinds = [rows[i][5] for i in sorted(rows)]
    active = [kind for kind in kinds if kind != "C"]
    if kinds and kinds[-1] == "C" and "D" not in active:
        raise CutShort(f"cancelled journey {day} {code}")
    if rows and (not active or active[0] != "O" or active[-1] != "D" or active.count("D") != 1):
        raise Conflict(f"incomplete journey {day} {code}")
    return rows


def additions(rows, live):
    result = []
    for order, row in rows.items():
        kind = row[5]
        if kind == "C":
            continue
        arrival = row[12] if kind != "O" else None
        departure = row[13] if kind != "D" else None
        if order in live:
            station, _, sa, sd, has_aa, has_ad = live[order]
            if (station, sa, sd) != (row[2], timestamp(row[8]), timestamp(row[9])):
                raise Conflict(f"changed schedule or stop at {row[0]} {row[1]} #{order}")
            if has_aa:
                arrival = None
            if has_ad:
                departure = None
        if arrival or departure:
            result.append((*row[:10], None, None, arrival, departure,
                           bool(arrival and row[14]), bool(departure and row[15]), None))
    return result


async def request(client, code, day):
    params = {"TrainId": code, "TrainDate": day.strftime("%d %b %Y")}
    started = time.monotonic()
    async with client.get(f"{BASE_URL}/getTrainMovementsXML", params=params, allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError(f"Irish Rail HTTP {response.status}")
        xml = await response.text()
    if time.monotonic() - started >= SLOW:
        raise TimeoutError("slow movement response")
    return parse_response(xml, code, day)


def healthy(conn, disk):
    if not (disk / "PG_VERSION").is_file():
        raise RuntimeError("point --disk at the mounted PostgreSQL data directory")
    if shutil.disk_usage(disk / "PG_VERSION").free < FREE:
        raise RuntimeError("less than 10 GiB free on database volume")
    load = os.getloadavg()[0]
    if load >= LOAD:
        raise Unsettled(f"server load {load:.0f}")
    meminfo = Path("/proc/meminfo").read_text()
    if int(re.search(r"^MemAvailable:\s+(\d+)", meminfo, re.M)[1]) < MEMORY:
        raise Unsettled("server memory low")
    for feed, age, recent, previous, failed in conn.execute("""
        SELECT feed, EXTRACT(EPOCH FROM ((clock_timestamp() AT TIME ZONE 'UTC') - max(fetched_at))),
               percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE pos <= 3),
               percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE pos > 3),
               bool_or(status <> 'success') FILTER (WHERE pos = 1)
        FROM unnest(%s::text[]) AS f(feed)
        LEFT JOIN LATERAL (
            SELECT fetched_at, duration_ms, status, row_number() OVER (ORDER BY fetched_at DESC) AS pos
            FROM fetch_history WHERE endpoint = feed
            ORDER BY fetched_at DESC LIMIT 33
        ) h ON true GROUP BY feed
    """, (list(FEEDS),)):
        if failed:
            raise Unsettled(f"collector poll failed: {feed}")
        if age is None or not 0 <= age <= STALE[feed]:
            raise Unsettled(f"stale collector: {feed}")
        if recent is not None and previous is not None and recent > max(2 * previous, previous + 250):
            raise Unsettled(f"slow collector: {feed} {recent}ms vs {previous}ms")


async def settled(conn, disk):
    for left in reversed(range(WAITS)):
        try:
            return healthy(conn, disk)
        except Unsettled as error:
            if not left:
                raise
            print(f"paused: {error}", flush=True)
            await asyncio.sleep(60)


def pending(conn, day, jobs, all_gaps=False):
    checked = {r[0] for r in conn.execute(
        "SELECT DISTINCT train_code FROM rail_backfill_calls WHERE train_date = %s", (day,)
    )}
    codes = jobs.keys() - checked
    if not codes:
        return
    live = defaultdict(dict)
    bounds = day, day - timedelta(days=1), day + timedelta(days=3), sorted(codes)
    changed = set()
    for code, order, *stop in conn.execute(LIVE, bounds):
        if order in live[code]:
            changed.add(code)
        live[code][order] = stop
    if changed:
        print(f"{day} skipped with a changed route: {sorted(changed)}", flush=True)
    for code in sorted(codes - changed):
        reason = jobs[code]
        stops = live[code]
        if reason == "absent" and stops:
            continue
        destination = next((s for s in stops.values() if s[1] == "D"), None)
        if destination and destination[0] in ("COBH", "MDLTN"):
            continue
        if reason == "final" and (destination[4] if destination else not all_gaps):
            continue
        yield code, reason, stops


def save(conn, batch, fetched_at, rows):
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(BACKFILL_INSERT_SQL, [(*row, fetched_at, batch) for row in rows])


async def run(conn, client, plan, batch, disk, limit, apply, state, all_gaps=False):
    journal = state / f"{batch}.empty"
    skipped = set(journal.read_text().splitlines()) if journal.exists() else set()
    totals = Counter()
    conflicts = 0
    print(f"batch={batch} apply={apply}", flush=True)
    for day in sorted(plan, reverse=True):
        await settled(conn, disk)
        jobs = {code: reason for code, reason in plan[day].items() if f"{day},{code}" not in skipped}
        for code, reason, live in pending(conn, day, jobs, all_gaps):
            await asyncio.sleep(PAUSE)
            await settled(conn, disk)
            print(day, code, reason, flush=True)
            try:
                rows = await request(client, code, day)
                extra = additions(rows, live)
                conflicts = 0
            except Conflict as error:
                print(f"skipped: {error}", flush=True)
                rows, extra = {}, []
                totals["conflicts"] += 1
                conflicts = 0 if isinstance(error, CutShort) else conflicts + 1
                if conflicts == CONFLICTS:
                    raise RuntimeError("too many unusable journeys in a row") from error
            fetched_at = datetime.now(UTC)
            if any(row[5] == "D" and row[2] in ("COBH", "MDLTN") for row in rows.values()):
                extra = []
            if apply:
                if extra:
                    save(conn, batch, fetched_at, extra)
                else:
                    with journal.open("a") as stream:
                        print(f"{day},{code}", file=stream)
            totals["requests"] += 1
            totals["added"] += len(extra)
            totals["empty"] += not rows and not conflicts
            print(f"received={len(rows)} add={len(extra)} totals={dict(totals)}", flush=True)
            if totals["requests"] >= limit:
                return totals
    return totals


def undo(conn, batch, apply):
    with conn.transaction():
        calls = conn.execute(
            "SELECT count(*) FROM rail_backfill_calls WHERE run_id = %s", (batch,)
        ).fetchone()[0]
        print(f"batch={batch} remove calls={calls} apply={apply}")
        if not apply:
            return
        if conn.execute("""
            SELECT 1 FROM pg_constraint WHERE contype = 'f'
              AND confrelid = 'rail_backfill_calls'::regclass AND confdeltype NOT IN ('a', 'r')
        """).fetchone():
            raise RuntimeError("unexpected foreign key delete action")
        removed = conn.execute(
            "DELETE FROM rail_backfill_calls WHERE run_id = %s", (batch,)
        ).rowcount
        if removed != calls:
            raise RuntimeError("batch row count mismatch")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--undo", type=UUID)
    action.add_argument("--init", action="store_true")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--disk", type=Path)
    parser.add_argument("--all-gaps", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--batch", type=UUID)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("limit must be positive")
    if not args.undo and not args.init:
        if not all((args.plan, args.start, args.end, args.batch, args.state)):
            parser.error("supply --plan --start --end --batch --state")
        if not args.state.is_dir():
            parser.error("--state must be an existing directory")
        plan = read_plan(args.plan, args.start, args.end, not args.all_gaps)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=5) as conn:
        conn.execute("SET statement_timeout = '30s'")
        conn.execute("SET lock_timeout = '2s'")
        conn.execute("SET max_parallel_workers_per_gather = 0")
        if not args.apply:
            conn.execute("SET default_transaction_read_only = on")
        if not conn.execute("SELECT pg_try_advisory_lock(81391265)").fetchone()[0]:
            raise RuntimeError("another rail backfill is running")
        if args.init:
            migration = Path(__file__).resolve().parents[1] / "migrations/031_rail_backfill.sql"
            if args.apply:
                conn.execute(migration.read_text())
            print(f"{migration.name} apply={args.apply}")
            return
        if args.undo:
            undo(conn, args.undo, args.apply)
            return
        if not args.disk:
            args.disk = Path(conn.execute("SHOW data_directory").fetchone()[0])
        timeout = aiohttp.ClientTimeout(total=SLOW, ceil_threshold=10)
        async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(force_close=True)) as client:
            totals = await run(conn, client, plan, args.batch, args.disk, args.limit,
                               args.apply, args.state, args.all_gaps)
            print(f"finished {dict(totals)}")


if __name__ == "__main__":
    asyncio.run(main())
