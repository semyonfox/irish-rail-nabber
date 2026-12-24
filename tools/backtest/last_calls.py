"""Reduce daily movement exports to one audit row and six as-of views per train."""

import argparse
import csv
import gzip
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, UTC
from itertools import groupby
from operator import attrgetter
from pathlib import Path

from arrival_replay import DUBLIN, delta, movement, outcomes, read_day, seconds

AGES = (0, 2, 5, 10, 15, 20)
SPLITS = {
    "dev": ("2026-06-03", "2026-10-15"),
    "test": ("2026-10-16", "2026-11-30"),
    "seen": ("2026-12-01", "2026-12-23"),
}


def local(stamp):
    now = stamp.astimezone(DUBLIN)
    return now.hour * 3600 + now.minute * 60 + now.second


def departures(path):
    if not path:
        return {}
    with gzip.open(path, "rt", newline="") as stream:
        flags = {}
        for train, order, station, stamp, flag in csv.reader(stream):
            fetched = datetime.fromisoformat(stamp).replace(tzinfo=UTC, microsecond=0)
            key = train, int(order), station, fetched
            if flags.setdefault(key, flag) != flag:
                raise ValueError(f"{path}: conflicting departure flags in one second")
        return flags


def board(rows, board_events, train):
    for c in rows:
        if c.station == "HSTON" and c.kind in ("D", "O"):
            board_events[(train, c.kind)].append(c)


def traffic(board_events, train, now):
    clock = local(now)
    waiting = 0
    recent = []
    for (other, kind), history in board_events.items():
        if other == train:
            continue
        i = bisect_right(history, now, key=attrgetter("fetched"))
        if not i:
            continue
        c = history[i - 1]
        if kind == "O" and c.sd and not c.departure:
            waiting += 0 <= delta(clock, seconds(c.sd)) <= 900
        if kind == "D" and c.arrival and c.sa:
            gap = delta(clock, seconds(c.arrival))
            if 0 <= gap <= 1800:
                recent.append((gap, delta(seconds(c.arrival), seconds(c.sa))))
    return waiting, min(recent)[1] if recent else None


def audit(state, rows, flags, train):
    dest = max((c for c in state.values() if c.kind == "D"), default=None, key=attrgetter("order"))
    if not dest:
        return None
    prior = [c for c in state.values() if c.order < dest.order and c.kind in ("S", "T", "O")]
    movements = [c for c in prior if movement(c)[0]]
    last = max(movements, key=attrgetter("order"), default=None)
    first = next((c for c in rows if c.order == dest.order and c.arrival), None)
    actual = seconds(dest.arrival) if dest.arrival else None
    return dict(
        dest=dest.station, origin=next((c.station for c in prior if c.kind == "O"), "?"),
        scheduled=seconds(dest.sa) if dest.sa else None, actual=actual,
        flag=dest.auto or "?" if dest.arrival else "missing",
        final_lag=delta(local(first.fetched), actual) if first and dest.arrival else None,
        valid=int(dest.order in outcomes(state)), last=last.station if last else "-",
        last_delay=delta(*map(seconds, movement(last))) if last and movement(last)[1] else None,
        revised=int(bool(first and first.arrival != dest.arrival)),
        last_depart=flags.get((train, last.order, last.station, last.fetched)) if last and last.departure else None,
    )


def approach_points(path):
    counts = defaultdict(Counter)
    if path:
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                if row["day"] > "2026-07-15":
                    break
                if row["last"] != "-":
                    for code in (row["train"], row["train"][0], ""):
                        counts[row["dest"], code][row["last"]] += 1
    return {key: counts.most_common(1)[0][0] for key, counts in counts.items() if counts.total() >= 5}


def trigger(state, train, points):
    dest = next((c for c in state.values() if c.kind == "D"), None)
    if not dest or not dest.sa or dest.arrival:
        return None
    x = max((c for c in state.values() if c.order < dest.order and c.kind in ("O", "S", "T")
             and (c.arrival or c.departure)), key=attrgetter("order"), default=None)
    if not x or not all(movement(x)):
        return None
    if dest.station == "HSTON":
        if x.station not in ("CHORC", "PWESF"):
            return None
    else:
        point = next((points[dest.station, code] for code in (train, train[0], "")
                      if (dest.station, code) in points), None)
        if x.station != point:
            return None
    return x, dest


def replay(train, rows, start, events, flags, counts, points):
    state = {}
    anchor = None
    views = {}
    origin = "?"
    for fetched, batch in groupby(rows, attrgetter("fetched")):
        for c in batch:
            old = state.get(c.order)
            if old and old.fetched == fetched and old != c:
                raise ValueError(f"{train} ambiguous order {c.order} at {fetched}")
            state[c.order] = c
        if fetched < start:
            continue
        if anchor and (fetched - anchor).total_seconds() > AGES[-1] * 60:
            continue
        if not anchor:
            pair = trigger(state, train, points)
            if not pair:
                continue
            x, dest = pair
            lag = delta(local(fetched), seconds(movement(x)[0]))
            if lag < -60:
                counts["future_point"] += 1
                continue
            anchor = fetched
            origin = next((c.station for c in state.values() if c.kind == "O"), "?")
        elapsed = (fetched - anchor).total_seconds()
        current = trigger(state, train, points)
        if current:
            point, target = current
            if (point.order, point.station, target.station) != (x.order, x.station, dest.station):
                current = None
            elif delta(local(fetched), seconds(movement(point)[0])) < -60:
                current = None
        for age in AGES:
            if elapsed <= age * 60:
                views[age] = current
    result = audit(state, rows, flags, train)
    if not result:
        counts["no_dest"] += 1
        return None
    if anchor and result["dest"] != dest.station:
        counts["changed_destination"] += 1
        anchor = None
        views.clear()
    result["point"] = x.station if anchor else "-"
    result["service"] = train[0] + " " + result["origin"]
    result["depart_flag"] = None
    result["point_auto"] = None
    result["fetch_lag"] = None
    result["waiting"] = None
    result["previous"] = None
    if anchor:
        result["service"] = train[0] + " " + origin
        result["depart_flag"] = flags.get((train, x.order, x.station, x.fetched)) if x.departure else None
        result["point_auto"] = x.auto if x.arrival else None
        result["fetch_lag"] = delta(local(anchor), seconds(movement(x)[0]))
        if dest.station == "HSTON":
            result["waiting"], result["previous"] = traffic(events, train, anchor)
    for age in AGES:
        view = views.get(age)
        values = [None] * 5
        if view:
            call, target = view
            moved, planned = map(seconds, movement(call))
            due = seconds(target.sa)
            expected = delta(seconds(target.expected), due) if target.expected else None
            values = [moved, delta(moved, planned), due, expected, local(anchor + timedelta(minutes=age))]
        for name, value in zip(("moved", "delay", "due", "rail", "now"), values, strict=True):
            result[f"{name}{age}"] = value
    return result


def journeys(path, day, flags, counts, points):
    events = defaultdict(list)
    trains = list(read_day(path, day, counts))
    for train, rows, _ in trains:
        board(rows, events, train)
    for train, rows, start in trains:
        result = replay(train, rows, start, events, flags, counts, points)
        if result:
            yield dict(day=day, train=train, **result)


def extract(root, split, sidecar, output, history):
    points = approach_points(history)
    if not history and split != "dev":
        raise ValueError("supply the development history")
    day, end = map(date.fromisoformat, SPLITS[split])
    if not history:
        end = date(2026, 7, 15)
    writer = None
    with output.open("x", newline="") as stream:
        while day <= end:
            name = f"{day}.csv.gz"
            path = root / ("early" if day.month < 10 else "full") / name
            counts = Counter()
            flags = departures(sidecar / name if sidecar else None)
            for row in journeys(path, day, flags, counts, points):
                if not writer:
                    writer = csv.DictWriter(stream, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                counts["journeys"] += 1
            print(day, dict(counts), flush=True)
            day += timedelta(days=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("split", choices=SPLITS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sidecar", type=Path)
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    extract(args.root, args.split, args.sidecar, args.output, args.history)
