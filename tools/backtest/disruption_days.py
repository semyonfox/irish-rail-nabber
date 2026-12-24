"""Private per-day cache. Preserve fetch time separately from the reported clock."""

import argparse
import json
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

from arrival_replay import DUBLIN, delta, movement, outcomes, read_day, seconds, snapshots

FIRST = date(2026, 6, 3)
TEST = date(2026, 10, 16)
SEEN = date(2026, 12, 1)
END = date(2026, 12, 24)
DAY = timedelta(days=1)


def files(root, start, end):
    paths = {}
    while start < end:
        folder = "early" if start < date(2026, 10, 1) else "full"
        path = root / folder / f"{start}.csv.gz"
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"missing or empty: {path}")
        paths[start] = path
        start += DAY
    return paths


def local_clock(epoch):
    now = datetime.fromtimestamp(epoch, DUBLIN)
    return now.hour * 3600 + now.minute * 60 + now.second


def history(state, audit):
    # #192 fits rail_calls with the 180s sensor tolerance, then checks the
    # immediately preceding run strictly, including timing points.
    last = prev = adjacent = None
    fit, recorded = [], []
    for order, c in sorted(state.items()):
        arr = seconds(c.arrival) if c.arrival else None
        actual, scheduled = movement(c)
        dep = seconds(actual) if actual else None
        source = (dep, seconds(scheduled)) if actual and scheduled else None
        target = None
        if c.kind in ("S", "D") and c.arrival:
            recorded.append((c.station, int(c.auto == "t")))
            if c.auto == "t" and c.sa:
                sa = seconds(c.sa)
                ok = last is None or delta(arr, last) >= -180
                if prev:
                    ok &= delta(arr, prev[0]) >= -180 and (sa - prev[1]) % 86400 <= 21600
                    ok &= abs(delta(arr, sa) - delta(*prev)) <= 3600
                if adjacent:
                    run = delta(arr, adjacent[0])
                    ok &= run > 0 and abs(run - delta(sa, adjacent[1])) <= 3600
                if ok:
                    target = (arr, delta(arr, sa))
            elif c.auto != "t":
                audit["manual"] += 1
        if c.auto == "t":
            for clock in (arr, dep):
                if clock is not None and (last is None or delta(clock, last) > 0):
                    last = clock
        adjacent = source
        if c.kind != "T":
            prev = source
        fit.append((c.station, (dep, delta(*source)) if source else None, target))
    return fit, recorded


def forecasts(rows, start, audit):
    state, pending, used = {}, [], set()
    fetch = None
    for origin, dest, x, y, late, remaining in snapshots(rows, start, state):
        if fetch != x.fetched:
            fetch = x.fetched
            latest = max(c.order for c in state.values()
                         if c.kind in ("O", "S", "T") and movement(c)[0])
            group = None
        if x.order != latest or (x.station, y.station) in used:
            continue
        used.add((x.station, y.station))
        if group is None:
            # T rows only appear after passing. Never read a future route
            # from the final state, even to join an express to a local.
            path = [(i, c.station) for i, c in sorted(state.items())
                    if i >= x.order and (i == x.order or c.kind in ("S", "D"))]
            group = []
            pending.append((int(fetch.timestamp()), origin, dest, x.station, late, seconds(movement(x)[0]), path, group))
        assert y.fetched <= fetch
        group.append((y, seconds(movement(x)[0]), remaining))
    labels = outcomes(state)
    for _, _, _, _, _, _, _, group in pending:
        for i, (y, departed, remaining) in enumerate(group):
            label = labels.get(y.order)
            answer = None
            if label and label[2] and label[0] == y.station and delta(label[1], departed) > 0:
                answer = delta(label[1], seconds(y.sa))
            else:
                audit["unscorable"] += 1
            group[i] = (y.order, y.station, remaining, delta(seconds(y.expected), seconds(y.sa)), answer)
    return pending, state, labels


def reports(train, rows, audit, stamps):
    # Only first automatic calls. A later edit is not another train passing.
    origin = dest = "?"
    route, arrivals, departures = {}, {}, {}
    points, moves = [], []
    for c in rows:
        t = int(c.fetched.timestamp())
        stamps.add(t)
        if c.kind not in ("O", "S", "D"):
            continue
        route[c.order] = c.station
        if c.kind == "O":
            origin = c.station
        if c.kind == "D":
            dest = c.station
        if c.auto != "t":
            continue
        if c.arrival and c.sa and c.order not in arrivals:
            a = seconds(c.arrival)
            lag = delta(local_clock(t), a)
            late = delta(a, seconds(c.sa))
            arrivals[c.order] = (c.station, a, late)
            if not -30 <= lag <= 300:
                audit["arrival_clock"] += 1
            else:
                at = t - lag
                if c.kind == "D":
                    moves.append((t, c.station, "in", train, at, late, origin))
                before = max((i for i in route if i < c.order), default=None)
                loss = source = entered = None
                if before in departures:
                    source, entered, previous = departures[before]
                    if at <= entered or abs(late - previous) > 3600 or source == c.station:
                        audit["bad_run"] += 1
                        source = None
                    else:
                        loss = late - previous
                points.append((t, train, origin, dest, c.station, late, at, source, loss, entered))
        if c.departure and c.sd and c.order not in departures:
            d = seconds(c.departure)
            lag = delta(local_clock(t), d)
            late = delta(d, seconds(c.sd))
            if -30 <= lag <= 300:
                departures[c.order] = (c.station, t - lag, late)
                if c.kind == "O":
                    moves.append((t, c.station, "out", train, t - lag, late, dest))
            else:
                audit["departure_clock"] += 1
    return points, moves, arrivals, departures


def extract(day, path):
    audit, stamps = Counter(), set()
    data = dict(trains={}, audit=audit, gaps=[], galway=[])
    for train, rows, start in read_day(path, day, audit):
        pending, state, labels = forecasts(rows, start, audit)
        fit, recorded = history(state, audit)
        points, moves, first, departures = reports(train, rows, audit, stamps)
        actual = []
        for i, (code, a, auto) in labels.items():
            if auto and state[i].sa:
                actual.append((code, delta(a, seconds(state[i].sa))))
                if i in first and abs(delta(a, first[i][1])) >= 300:
                    audit["label_edit_5m"] += 1
        if any(c.station == "GALWY" and c.kind == "O" for c in state.values()):
            route = {c.station: i for i, c in state.items()}
            if "ATHRY" in route:
                g, a = route["GALWY"], route["ATHRY"]
                data["galway"].append((train, departures.get(g), first.get(a),
                                       bool(state[g].departure), bool(state[a].arrival)))
        for now, _, _, _, _, _, _, group in pending:
            for j, (order, station, remaining, ir, answer) in enumerate(group):
                initial = first.get(order)
                alternative = None
                if initial and initial[0] == station:
                    alternative = delta(initial[1], local_clock(now) + remaining)
                group[j] = (order, station, remaining, ir, answer, alternative)
        data["trains"][train] = (pending, fit, recorded, actual, points, moves)
    left, right = [int(datetime.combine(day, time(h), DUBLIN).timestamp()) for h in (6, 23)]
    times = [left, *sorted(t for t in stamps if left < t < right), right]
    data["gaps"] = [(a, b) for a, b in zip(times, times[1:]) if b - a >= 1800]
    return data


def cache_day(day, path, target):
    data = extract(day, path)
    target.with_suffix(".tmp").write_text(json.dumps(data, separators=(",", ":")))
    target.with_suffix(".tmp").replace(target)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat, help="exclusive")
    args = parser.parse_args()
    cache = args.root / "dis" / "rail-days"
    cache.mkdir(exist_ok=True)
    for day, path in files(args.root, args.start, args.end).items():
        target = cache / f"{day}.json"
        data = cache_day(day, path, target)
        print(day, len(data["trains"]), flush=True)


if __name__ == "__main__":
    main()
