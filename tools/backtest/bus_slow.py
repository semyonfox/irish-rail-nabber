"""Replay a road warning with the target company or Galway route hidden.

Use bus_slow_schedule.py first. Inputs are the daily position CSV and the
per-version cache. Only observations already received may support a warning.
"""

import argparse
import csv
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from math import cos, radians
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from bus_coverage import TRACKED
from bus_predictions import dot
from bus_roads import CITIES, Roads, distance

GALWAY = "Bus Éireann"
WINDOW = 1800
LOSS = 120
MIN_BUSES = 2


class Call(NamedTuple):
    stop: str
    arrival: int
    departure: int
    point: complex


class Pass(NamedTuple):
    entry: float
    exit: float
    known: float
    company: str
    route: str
    vehicle: str
    start: str
    end: str
    loss: float


def schedule(folder, day, roads):
    with (folder / f"{day}.trips").open() as stream:
        trips = {r["trip_id"]: (TRACKED[r["agency_name"]], r["route_short_name"], r["route_id"])
                 for r in csv.DictReader(stream)}
    runs = defaultdict(list)
    with (folder / "times.csv").open() as stream:
        rows = csv.reader(stream)
        tid, stop, seq, arr, dep = map(next(rows).index, (
            "trip_id", "stop_id", "stop_sequence", "arrival", "departure"))
        for r in rows:
            if r[tid] in trips:
                runs[r[tid]].append((int(r[seq]), r[stop], int(r[arr]), int(r[dep])))
    patterns = {}
    schedules = {}
    for trip, rows in runs.items():
        rows.sort()
        stops = tuple(r[1] for r in rows)
        if stops not in patterns:
            lat, lon = roads.points[stops[0]]
            scale = 111200 * cos(radians(lat))
            points = [complex((x - lon) * scale, (y - lat) * 111200)
                      for y, x in map(roads.points.get, stops)]
            patterns[stops] = lat, lon, scale, points
        lat, lon, scale, points = patterns[stops]
        calls = [Call(s, a, d, p) for (_, s, a, d), p in zip(rows, points)]
        schedules[trip] = (*trips[trip], lat, lon, scale, calls)
    return schedules


def interior(c):
    return 0 <= c.departure - c.arrival < 60


def crossings(calls, fixes):
    # use only the two fixes bracketing the stop. never resolve a loop by looking ahead
    previous = None
    last = -1
    passed = {}
    for fetched, clock, point in fixes:
        if previous is None:
            previous = clock, point
            continue
        start, a = previous
        if clock <= start:
            continue
        previous = clock, point
        delta = point - a
        length = abs(delta)
        if clock - start > 180 or not 30 <= length <= 35 * (clock - start):
            continue
        candidates = []
        for i in range(1, len(calls) - 1):
            p = calls[i].point
            if abs(p - a) > 1000 or abs(p - point) > 1000:
                continue
            if dot(delta, calls[i + 1].point - calls[i - 1].point) <= 0:
                continue
            fraction = dot(p - a, delta) / length**2
            if 0 <= fraction < 1 and abs(a + fraction * delta - p) <= 50:
                candidates.append((i, start + fraction * (clock - start)))
        if any(j != i + 1 or y <= x for (i, x), (j, y) in zip(candidates, candidates[1:])):
            continue
        for i, t in candidates:
            if i <= last:
                continue
            last = i
            passed[i] = t, fetched
            if i - 1 not in passed:
                continue
            earlier, later = calls[i - 1], calls[i]
            enter, _ = passed[i - 1]
            scheduled = later.arrival - earlier.departure
            if not (interior(earlier) and interior(later) and scheduled >= 0 and t > enter):
                continue
            yield enter, t, fetched, earlier.stop, later.stop, t - enter - scheduled


def traversals(group, timetable, midnight):
    streams = defaultdict(list)
    owners = {}
    for r in group.sort_values(["fetched", "source_ts"]).itertuples():
        trip = r.trip_id
        run = timetable.get(trip)
        if not run or run[2] != r.route_id or r.source_ts > r.fetched or r.source_ts < midnight:
            continue
        if owners.setdefault(trip, r.vehicle_id) != r.vehicle_id:
            continue
        _, _, _, lat, lon, scale, _ = run
        point = complex((r.lon - lon) * scale, (r.lat - lat) * 111200)
        streams[trip].append((r.fetched - midnight, r.source_ts - midnight, point))
    for trip, fixes in streams.items():
        company, route, _, _, _, _, calls = timetable[trip]
        for entry, end, known, a, b, loss in crossings(calls, fixes):
            yield Pass(entry, end, known, company, route, owners[trip], a, b, loss)


def linked(timetable, roads):
    starts = defaultdict(set)
    for company, route, _, _, _, _, calls in timetable.values():
        for a, b in zip(calls, calls[1:]):
            starts[a.stop].add((b.stop, company, route))
    for a, pairs in starts.items():
        for b in {p[0] for p in pairs}:
            yield (a, b), [(c, d, op, line) for c in roads.near[a] for d, op, line in starts.get(c, ())
                           if roads.parallel(a, b, c, d)]


def recent(pool, t, vehicle=None):
    latest = {}
    for r in pool:
        if r.known >= t or r.exit < t - WINDOW or r.vehicle == vehicle:
            continue
        if r.vehicle not in latest or r.exit > latest[r.vehicle].exit:
            latest[r.vehicle] = r
    return len(latest), sum(r.loss >= LOSS for r in latest.values())


def score(passes, timetable, roads, day):
    links = dict(linked(timetable, roads))
    other = defaultdict(deque)
    by_receipt = iter(sorted(passes, key=lambda p: p.known))
    new = next(by_receipt, None)
    for p in sorted(passes, key=lambda p: p.entry):
        while new and new.known < p.entry:
            other[new.start, new.end].append(new)
            new = next(by_receipt, None)
        edges = links[p.start, p.end]
        origin = roads.points[p.start]
        galway = p.company == GALWAY and distance(origin, CITIES["Galway"]) <= 10000
        dublin = distance(origin, CITIES["Dublin"]) <= 15000
        for mode in (["company", "galway_route"] if galway else ["company"]):
            if mode == "company":
                keys = {(a, b) for a, b, op, _ in edges if op != p.company}
            else:
                keys = {(a, b) for a, b, op, line in edges if op == GALWAY and line != p.route}
            if not keys:
                continue
            pool = []
            for key in keys:
                queue = other[key]
                while queue and queue[0].known < p.entry - WINDOW:
                    queue.popleft()
                for r in queue:
                    if mode == "company" and r.company != p.company:
                        pool.append(r)
                    if mode == "galway_route" and r.company == GALWAY and r.route != p.route:
                        pool.append(r)
            n, slow = recent(pool, p.entry, p.vehicle)
            yield dict(day=day, mode=mode, company=p.company, route=p.route, dublin=dublin,
                       hour=int(p.entry // 3600), starts=p.start, ends=p.end, n=n, slow=slow,
                       flag=slow >= MIN_BUSES, hit=p.loss >= LOSS and p.exit - p.entry <= WINDOW,
                       loss=round(p.loss, 1))


def galway_windows(targets, passes, roads, day, lo, hi):
    starts = defaultdict(set)
    groups = defaultdict(list)
    for r in passes:
        if r.company == GALWAY:
            starts[r.start].add(r.end)
            groups[r.start, r.end].append(r)
    for a, b in targets:
        pool = [r for c in roads.near[a] for d in starts[c] if roads.parallel(a, b, c, d)
                for r in groups[c, d]]
        for t in range(7 * 3600, 19 * 3600, 300):
            sample = lo <= t < hi
            n, slow = recent(pool, t) if sample else (0, 0)
            count = sum(t <= p.exit < t + 300 for p in pool)
            if not sample and not count:
                continue
            yield dict(day=day, a=a, b=b, hour=t // 3600, clock=t, n=n, slow=slow,
                       sample=sample, passes=count)


def run(path, positions, day):
    if day in {date(2026, 12, 1), date(2026, 12, 2)}:
        raise ValueError("incomplete coverage")
    midnight = datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()
    with (path / "screen/matches.csv").open() as f:
        targets = sorted({(r["a"], r["b"]) for r in csv.DictReader(f)
                          if r["company"] == "City Direct" and r["route"].startswith("292_41")
                          and r["other"] == GALWAY})
    df = pd.read_csv(positions / f"{day}.csv.gz", dtype={k: str for k in (
        "trip_id", "route_id", "vehicle_id", "service_date")})
    first = df.groupby("feed_version_id").fetched.min().sort_values()
    limits = [0, *(first.iloc[1:] - midnight), 86400]
    df = df[(df.service_date == str(day)) & (df.schedule_relationship == "SCHEDULED")]
    df = df.dropna(subset=["trip_id", "route_id", "vehicle_id", "source_ts", "lat", "lon"])
    results, windows = [], []
    for version, lo, hi in zip(first.index, limits, limits[1:]):
        folder = path / str(version)
        if str(day) not in (folder / "ready").read_text().split():
            raise ValueError(f"missing active schedule for {day} in {version}")
        roads = Roads(folder)
        timetable = schedule(folder, day, roads)
        group = df[df.feed_version_id == version]
        passes = list(traversals(group, timetable, midnight))
        results.extend(score(passes, timetable, roads, day))
        windows.extend(galway_windows(targets, passes, roads, day, lo, hi))
        print(day, version, len(timetable), len(passes), flush=True)
        del timetable, passes
    pd.DataFrame(results).to_csv(path / f"{day}.scored.csv.gz", index=False)
    pd.DataFrame(windows).to_csv(path / f"{day}.galway.csv.gz", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("positions", type=Path)
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    args = parser.parse_args()
    for service_day in args.days:
        run(args.path, args.positions, service_day)
