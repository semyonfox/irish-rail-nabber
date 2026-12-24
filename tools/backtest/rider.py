import argparse
import csv
import json
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from resource import RUSAGE_SELF, getrusage

import numpy as np
import pandas as pd

from bus_agreement import CALL
from bus_schedule import midnight
from live_fit import folder
from live_inputs import VERSIONS, day
from live_match import match, positions
from live_replay import CARRIED, changes, estimate, reports

OFFSETS = [0, 35, 70, 105, 140]
WIDTH = OFFSETS[-1] + 2
BANDS = [(-300, 0), (-600, -300), (-1200, -600), (-1800, -1200),
         (-3600, -1800), (0, 301), (301, 86400)]
DTYPE = [("age", "u1"), ("offset", "u1"), ("base", "f4"), ("gps", "f4"), ("left", "f4")]
MODES = ["gps", "single", "pair"]
SNAPSHOT = DTYPE + [("single", "f4"), ("pair", "f4")]


def routes():
    rules = defaultdict(list)
    with Path(__file__).with_name("rider_routes.csv").open() as stream:
        for row in csv.DictReader(stream):
            rules[row["route"]].append(BANDS[int(row["band"])])
    return rules


def intervals(polls, versions, version, updates, midnight_after):
    rows = []
    for i, t in enumerate(polls):
        if versions[i] != version:
            continue
        end = polls[i + 1] if i + 1 < len(polls) else midnight_after
        j = max(0, updates.searchsorted(t, side="right") - 1)
        while j < len(updates) and updates[j] < end:
            fetch = updates[j]
            until = updates[j + 1] if j + 1 < len(updates) else midnight_after
            left, right = max(t, fetch), min(end, until, fetch + 240)
            if right > left:
                rows.append((fetch, t, left, right))
            j += 1
    return pd.DataFrame(rows, columns=["fetched", "poll", "start", "end"])


def schedule(code, version, calls, rules):
    base = folder(code)
    ids = pd.read_csv(base / "versions.csv", dtype={"trip_id": str})
    cols = CALL + ["arrival", "departure", "at", "suspect", "usable"]
    labels = pd.read_csv(base / "interior.csv", usecols=cols, dtype={"trip_id": str, "stop_id": str})
    labels = labels[labels.arrival == labels.departure].copy()
    labels.loc[~labels.usable | labels.suspect, "at"] = np.nan
    active = ids[ids.feed_version_id == version].trip_id
    target = calls[calls.trip_id.isin(active)].reset_index(names="target")
    target["line"] = target.company.replace("03C", "3") + "/" + target.route
    target = target[target.line.isin(rules)]
    return target.merge(labels, on=CALL + ["arrival", "departure"], validate="one_to_one")


def opportunities(target, changes, spans, rules):
    schedules = target.groupby("trip_id", sort=False).indices
    groups = changes.groupby("trip_id", sort=False).indices
    times = target.arrival.to_numpy()
    ids = target.target.to_numpy()
    lines = target.line.to_numpy()
    values = changes[["fetched", "target", "direct", "onward", "skip"]].to_numpy(dtype=float)
    columns = ["fetched", "since", "poll", "start", "end", "age", "anchor", "delay"]
    if "single_anchor" in spans:
        columns.extend(["single_anchor", "single_delay", "pair_anchor", "pair_delay"])
    checks = spans[columns].to_numpy(dtype=float)
    batch = []
    for trip, idx in spans.groupby("trip_id", sort=False).indices.items():
        if trip not in groups:
            continue
        stops = schedules[trip]
        windows = rules[lines[stops[0]]]
        calls = sorted(zip(times[stops].tolist(), ids[stops].tolist()))
        rows = values[groups[trip]].tolist()
        k = 0
        state = {}
        for fetched, since, poll, start, end, age, anchor, delay, *extra in checks[idx].tolist():
            while k < len(rows) and rows[k][0] <= fetched:
                t, seq, direct, onward, skip = rows[k]
                state[int(seq)] = (t, direct, onward, skip)
                k += 1
            if since:
                state = {s: u for s, u in state.items() if u[0] >= since}
            if not state:
                continue
            ordered = sorted(state)
            for low, high in windows:
                a = bisect_left(calls, (start - high + 1,))
                b = bisect_left(calls, (end - low,))
                for when, seq in calls[a:b]:
                    source, base = estimate(state, ordered, seq)
                    if source != CARRIED:
                        continue
                    left = max(start, when + low) - poll
                    right = min(end, when + high) - poll
                    if extra:
                        single, one, pair, two = extra
                        batch.append((seq, when - poll, left, right, base, age,
                                      delay if anchor < seq else np.nan,
                                      one if single < seq else np.nan,
                                      two if pair < seq else np.nan))
                    else:
                        usable = age if anchor < seq else np.nan
                        batch.append((seq, when - poll, left, right, base, usable, delay))
        if len(batch) >= 80000:
            yield np.array(batch).T
            batch = []
    if batch:
        yield np.array(batch).T


def duration(ahead, start, end, base, age, totals):
    boarding_end = np.minimum(end, ahead + np.maximum(base, 0) + 601)
    for i, right in enumerate([end, boarding_end]):
        totals[i, 0] += np.maximum(right - start, 0).sum()
        ok = (age <= 90) & (right > start) & (start <= OFFSETS[-1])
        bins = totals[i, 1:]
        lower = (age[ok] * WIDTH + start[ok]).astype(int)
        upper = (age[ok] * WIDTH + np.minimum(WIDTH - 1, right[ok])).astype(int)
        bins += np.bincount(lower, minlength=len(bins)) - np.bincount(upper, minlength=len(bins))


def record(batch, truth, totals, out):
    seq, ahead, start, end, base, age, *estimates = batch
    actual = truth[seq.astype(int)]
    compare = len(estimates) > 1
    if compare:
        for i, estimate in enumerate(estimates):
            usable = np.where(np.isfinite(estimate), age, np.nan)
            duration(ahead, start, end, base, usable, totals[i])
    else:
        duration(ahead, start, end, base, age, totals)
    known = np.isfinite(actual) & (age <= 90)
    for offset in OFFSETS:
        keep = known & (start <= offset) & (offset < end)
        rows = np.empty(keep.sum(), dtype=SNAPSHOT if compare else DTYPE)
        remain = ahead[keep] - offset
        rows["age"] = age[keep]
        rows["offset"] = offset
        rows["base"] = np.maximum(base[keep], -remain) - actual[keep]
        for name, delay in zip(MODES, estimates):
            rows[name] = np.maximum(delay[keep], -remain) - actual[keep]
        rows["left"] = actual[keep] + remain
        rows.tofile(out)


def replay(code, snapshots=False):
    date = day(code)
    root = Path("snapshots" if snapshots else "rider") / str(code)
    root.mkdir(parents=True, exist_ok=True)
    if (root / "checks.bin").exists():
        raise ValueError(f"{code} already complete")
    rules = routes()
    clock = pd.read_csv(f"pos/{date}.csv.gz", usecols=["fetched", "feed_version_id"])
    clock = clock.drop_duplicates().sort_values("fetched")
    assert clock.fetched.is_unique
    raw = positions(date)
    raw["check"] = ~raw.duplicated(["trip_id", "fetched"], keep=False)
    polls, presence, pred = reports(date)
    totals = np.zeros((2, 1 + 91 * WIDTH), dtype=np.int64)
    comparison = None
    if snapshots:
        totals = np.zeros((3, *totals.shape), dtype=np.int64)
        previous = dict(zip(clock.fetched.iloc[1:], clock.fetched.iloc[:-1]))
        counts = Counter()
        comparison = previous, rules, counts
    with (root / "writing.bin").open("wb") as out:
        for version in VERSIONS[code]:
            periods = intervals(clock.fetched.to_numpy(), clock.feed_version_id.to_numpy(),
                                version, polls, midnight(date + timedelta(days=1)))
            calls, gps = match(date, version, raw[raw.feed_version_id == version], comparison)
            target = schedule(code, version, calls, rules)
            live = (presence.feed_version_id == version) & ~presence.cancel
            current = presence[live & presence.trip_id.isin(target.trip_id)]
            if current.empty or periods.empty:
                continue
            spans = current.merge(periods, on="fetched").merge(
                gps.rename(columns={"now": "poll"}).drop(columns="end"),
                on=["trip_id", "poll"], how="left", validate="many_to_one")
            spans.sort_values("start", inplace=True)
            selected = (pred.feed_version_id == version) & pred.trip_id.isin(target.trip_id)
            events = changes(calls, pred[selected])
            truth = np.full(len(calls), np.nan)
            truth[target.target] = target["at"] - target.arrival
            del calls, gps
            for batch in opportunities(target, events, spans, rules):
                record(batch, truth, totals, out)
            print(code, version, "rows", out.tell() // np.dtype(SNAPSHOT if snapshots else DTYPE).itemsize,
                  "peak KiB", getrusage(RUSAGE_SELF).ru_maxrss)
            del target, spans, events
    if snapshots:
        (root / "positions.json").write_text(json.dumps(counts))
    np.save(root / "coverage.npy", totals)
    (root / "writing.bin").replace(root / "checks.bin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("codes", nargs="+", type=int)
    parser.add_argument("--snapshots", action="store_true")
    args = parser.parse_args()
    for item in args.codes:
        replay(item, args.snapshots)
