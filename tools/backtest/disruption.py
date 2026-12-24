"""Build private study tables in service-date order, then score frozen forecasts."""

import argparse
import csv
import json
from collections import Counter, defaultdict, deque
from datetime import date, datetime
from pathlib import Path
from statistics import median

import numpy as np

from arrival_replay import DUBLIN, delta
from disruption_days import END, FIRST, SEEN, TEST, cache_day, files, local_clock
from disruption_history import History
from disruption_signals import (
    Feed, RULES, SINGLE, events, observations, service, spread, triggers, turnarounds,
)

FEATURES = ["last1", "last2", "last3", "peak", "line_now", "network", "incoming"]
SCORES = np.dtype([
    ("date", "i4"), ("now", "i8"), ("line", "S24"), ("train", "S8"), ("source", "S8"),
    ("target", "S8"), ("enabled", "?"), ("event", "i4"), ("bad_day", "?"), ("paired", "?"), ("fresh", "?"),
    *((key, "i4") for key in ("remaining", "own", "ir", "actual", "first",
                             "low", "mid", "high", "probable", "likely", *FEATURES)),
])


def stamp(t):
    return datetime.fromtimestamp(t, DUBLIN).isoformat()


def split(day):
    if day >= END:
        return "future" if day > END else "gap"
    return "develop" if day < TEST else "test" if day < SEEN else "seen"


def table(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)


def scores(day, trains, history, feed, pairs, index, bad, audit):
    rows = []
    snapshots = sorted((p[0], code, p) for code, values in trains.items() for p in values[0])
    for now, train, (_, origin, dest, x, late, clock, path, group) in snapshots:
        line = service(train, origin, dest)
        enabled = line.encode() in history.enabled
        departed = now - delta(local_clock(now), clock)
        fresh = -30 <= now - departed <= 300 and abs(late) <= 10800
        features = feed.path(train, now, departed, path)
        current = feed.residual(line, train, now)
        network = feed.residual("network", train, now)
        pair = pairs.get(train)
        matched = bool(pair and pair[0] <= now and pair[6] == origin)
        incoming = pair[3] if matched else 0
        for order, target, remaining, ir, answer, first in group:
            prediction = history.estimate(train, x, target, late)
            if prediction is None:
                continue
            trigger, *ahead = features[order]
            event = index.get(trigger, 0)
            audit["available"] += 1
            if answer is None:
                audit["missing_disrupted" if event else "missing_normal"] += 1
                continue
            rows.append((day.toordinal(), now, line, train, x, target, enabled, event, bad, matched, fresh,
                         remaining, late, ir, answer, first if first is not None else -99999,
                         *prediction, *ahead, current, network, incoming))
    return np.array(rows, dtype=SCORES)


def describe(groups, day, reports, moves, pairs, tables):
    ids, by_line, hours = {}, defaultdict(set), defaultdict(set)
    for group in groups:
        seq = len(tables["events"]) + 1
        p = group[0][0]
        first = min(q.t for _, live, _ in group for q in live)
        end = max(t for _, _, t in group)
        lines, edges = set(), set()
        for q, live, until in group:
            ids[q] = seq
            edges.add(">".join(q.edge))
            for item in live:
                lines.add(item.line)
                by_line[item.line].add(seq)
                for h in range(q.t // 3600, (until - 1) // 3600 + 1):
                    hours[item.line].add(h)
                    hours["all"].add(h)
        tables["events"].append(dict(
            date=day, split=split(day), event=seq, first=stamp(first), trigger=stamp(p.t),
            end=stamp(end), train=p.train, edges=" ".join(sorted(edges)), lines="|".join(sorted(lines)),
            triggers=len(group), loss_s=p.loss,
            distinct_clocks=any(len({v.at for v in live}) >= 2 for _, live, _ in group),
            single=any(q.edge in SINGLE for q, _, _ in group),
        ))
        seen = set()
        for item in group:
            for kind, (size, lag) in spread(item, reports, moves, pairs).items():
                if kind not in seen:
                    tables["links"].append(dict(date=day, split=split(day), event=seq, link=kind,
                                                seconds=size, lag_s=lag, edge=">".join(item[0].edge)))
                    seen.add(kind)
    for line, times in hours.items():
        for h in sorted(times):
            tables["hours"].append(dict(date=day, line=line, hour=stamp(h * 3600)))
    return ids, by_line, hours


def daily(day, data, tables, history, recent, daily_shares, past_types, offset, saved=None):
    audit = Counter(data["audit"])
    for a, b in data["gaps"]:
        tables["outages"].append(dict(date=day, start=stamp(a), end=stamp(b), minutes=(b-a)/60))
    trains = {} if data["gaps"] else data["trains"]
    points = [p for train in trains.values() for p in train[4]]
    moves = [m for train in trains.values() for m in train[5]]
    normal = {k: median(v) for k, v in recent.items() if len(v) >= 20} if offset >= 28 else {}
    reports, today = observations(points, normal)
    pairs = turnarounds(moves)
    kind = max(0, day.weekday() - 4)
    arrivals = defaultdict(list)
    for train, (pending, _, _, actual, *_) in trains.items():
        line = service(train, *pending[0][1:3]) if pending else "unknown"
        arrivals[line].extend(delay >= 600 for _, delay in actual)
        arrivals["all"].extend(delay >= 600 for _, delay in actual)
    rate = {}
    for line, calls in arrivals.items():
        if calls:
            rate[line] = sum(calls) / len(calls)
    prior = defaultdict(list)
    for category, values in daily_shares:
        if category == kind:
            for line, share in values.items():
                prior[line].append(share)
    bad = {k: v >= 2 * median(prior[k]) for k, v in rate.items() if prior[k] and offset >= 28}
    if offset >= 28 and trains:
        for rule in RULES:
            trouble = list(triggers(reports, *rule))
            groups = events(trouble)
            tables["sensitivity"].append(dict(date=day, split=split(day), loss_min=rule[0],
                                               trains=rule[1], window_min=rule[2], events=len(groups)))
            if rule == RULES[0]:
                ids, by_line, hours = describe(groups, day, reports, moves, pairs, tables)
                feed = Feed(reports, trouble, normal)
                n = len(groups)
            if rule == (5, 1, 60):
                for event, group in enumerate(groups):
                    for item in group:
                        q = item[0]
                        if q.edge not in SINGLE:
                            continue
                        hit = spread(item, reports, moves, pairs).get("opposing")
                        if hit:
                            tables["opposing"].append(dict(date=day, split=split(day), event=event,
                                                            edge=">".join(q.edge), seconds=hit[0], lag_s=hit[1]))
                            break
        for line, share in rate.items():
            longer = past_types[line, kind]
            tables["days"].append(dict(
                date=day, split=split(day), line=line, arrivals=len(arrivals[line]), late=sum(arrivals[line]),
                share=share, median28=median(prior[line]) if prior[line] else None,
                disrupted=bad.get(line), network_disrupted=bad.get("all"),
                previous28_of_type=share >= 2 * median(longer) if len(longer) == 28 else None,
                hours=len(hours[line]), events=n if line == "all" else len(by_line[line]),
            ))
        for train, g, a, manual_g, any_a in data["galway"]:
            tables["galway"].append(dict(
                date=day, train=train, galway_departed=manual_g, athenry_arrived=any_a,
                auto_origin=bool(g), auto_target=bool(a), change_s=a[2] - g[2] if g and a else None,
            ))
        for train, (t, incoming, at, late, out, delay, station) in pairs.items():
            tables["turns"].append(dict(date=day, train=train, incoming=incoming, station=station,
                                        lag_s=out-at, incoming_s=late, departure_s=delay))
    result = np.empty(0, dtype=SCORES)
    if offset >= 60:
        if saved is not None:
            result = saved
        elif trains:
            result = scores(day, trains, history, feed, pairs, ids, bad.get("all", False), audit)
        history.calibrate(result)
    history.advance(trains)
    daily_shares.append((kind, rate))
    for line, share in rate.items():
        past_types[line, kind].append(share)
    audit.update(dict(passings=len(reports), edges=sum(p.loss is not None for p in reports),
                      forecasts=len(result), published=int(result["enabled"].sum())))
    tables["audit"].append(dict(date=day, excluded=bool(data["gaps"]), **audit))
    return today, result


def build(root, end, *, prospective=None):
    original = root / "dis"
    out = prospective or original
    directory = out / "rail-scores"
    directory.mkdir(exist_ok=True)
    tables = defaultdict(list)
    history, recent, window = History(), defaultdict(deque), deque()
    shares = deque(maxlen=28)
    past = defaultdict(lambda: deque(maxlen=28))
    cache = original / "rail-days"
    cache.mkdir(exist_ok=True)
    for offset, (day, path) in enumerate(files(root, FIRST, end).items()):
        target = cache / f"{day}.json"
        saved = None
        if prospective and day < END:
            previous = original / "rail-scores" / f"{day}.npy"
            if previous.exists():
                saved = np.load(previous, allow_pickle=False)
        if prospective and (day >= END or not target.exists()):
            data = cache_day(day, path, target)
        else:
            data = json.loads(target.read_text())
        today, result = daily(day, data, tables, history, recent, shares, past, offset, saved)
        if offset >= 60 and (not prospective or day > END):
            np.save(directory / f"{day}.npy", result, allow_pickle=False)
        if len(window) == 28:
            for key, values in window.popleft().items():
                for v in values:
                    if recent[key].popleft() != v:
                        raise ValueError(f"window mismatch for {key}")
        for key, values in today.items():
            recent[key].extend(values)
        window.append(today)
        print(day, flush=True)
    for name in ("days", "events", "hours", "links", "galway", "audit", "turns",
                 "opposing", "outages", "sensitivity"):
        rows = tables[name]
        if prospective:
            rows = [r for r in rows if r["date"] > END]
        table(out / f"rail-{name}.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--end", type=date.fromisoformat, default=TEST)
    args = parser.parse_args()
    build(args.root, args.end)
