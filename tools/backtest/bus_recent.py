"""Illustrative replay on dated prediction changes after running bus_disruption.py."""

import argparse
from collections import Counter, defaultdict, deque
from itertools import groupby
from pathlib import Path

import numpy as np
import pandas as pd

from bus_disruption import interval, scores
from bus_events import components
from bus_roads import Roads, outages, split


def records(path, day, excluded):
    df = pd.read_csv(path / f"{day}.csv.gz", dtype={"stop_id": str, "route_id": str})
    df["time"] = df.fetched - pd.Timestamp(day, tz="UTC").timestamp()
    df["hour"] = df.time.floordiv(3600).astype(int)
    print(day, df.groupby("feed_version_id").time.agg(["min", "max", "size"]))
    assert df.groupby("trip_instance_key").trip_id.nunique().max() == 1
    # reset accumulated predictions after gaps and timetable switches
    df["block"] = df.hour.map(lambda h: sum(i < h for i in excluded))
    df = df[~df.hour.isin(excluded)].copy()
    a, d = df.arrival_delay_seconds, df.departure_delay_seconds
    ok = df.trip_schedule_relationship.eq("SCHEDULED") & df.schedule_relationship.eq("SCHEDULED")
    df["arr"] = a.fillna(d).where(ok & (a.fillna(d) >= -3600))
    df["dep"] = d.fillna(a).where(ok & (d.fillna(a) >= -3600))
    df["trip"] = pd.factorize(df.trip_instance_key)[0]
    df.sort_values("time", inplace=True)
    df["key"] = df.groupby(["trip", "feed_version_id", "block"], sort=False).ngroup()
    df.sort_values(["key", "time", "stop_sequence"], inplace=True)
    return df[["key", "time", "trip", "route_id", "stop_sequence", "stop_id", "arr", "dep"]]


def examples(rows, modes, roads, counts):
    # no label or last-change timestamp enters any of the as-of features
    sources, targets = [], []
    issued, passed = set(), set()
    for _, trip_rows in groupby(rows.itertuples(index=False), lambda r: r.key):
        state, pending = {}, []
        furthest = 0
        for time, batch in groupby(trip_rows, lambda r: r.time):
            updates = {r.stop_sequence: r for r in batch}
            first = updates.keys() - state.keys()
            state.update(updates)
            furthest = max(furthest, max(updates))
            for seq in first:
                a = state[seq]
                key = a.trip, seq
                if seq <= 1 or key in issued or not np.isfinite(a.dep):
                    continue
                issued.add(key)
                if not 7 * 3600 <= time < 19 * 3600 or furthest > seq + 1:
                    continue
                mode = modes.get((a.route_id, a.stop_id))
                if not mode:
                    continue
                b = state.get(seq + 1)
                if b and (b.time != time or b.stop_id != mode.b or not np.isfinite(b.arr)):
                    continue
                counts["issued"] += 1
                pending.append((a, mode, b.arr if b else None))
            # a further downstream change is a progress proxy, never proof of a pass
            for seq in first:
                if seq < 4:
                    continue
                a, b = state.get(seq - 2), state.get(seq - 1)
                if not a or not b or not np.isfinite(b.arr - a.dep) or abs(b.arr - a.dep) > 1800:
                    continue
                road = roads.index.get((a.stop_id, b.stop_id))
                if road is None or (a.trip, road) in passed:
                    continue
                passed.add((a.trip, road))
                sources.append((time, road, a.trip, a.route_id, b.arr - a.dep, b.arr))
        for a, mode, direct in pending:
            seq = a.stop_sequence
            b = state.get(seq + 1)
            if not b or b.stop_id != mode.b or seq + 2 not in state:
                counts["unverified"] += 1
                continue
            gain = b.arr - state[seq].dep
            if not np.isfinite(gain) or abs(gain) > 1800:
                counts["invalid"] += 1
                continue
            targets.append((a.time, mode.road, a.trip, a.route_id, a.dep, direct, b.arr, gain,
                            a.stop_id, b.stop_id, b.time - a.time))
    return sorted(sources), sorted(targets, key=lambda row: row[0])


class CityWindow:
    def __init__(self):
        self.items = deque()
        self.totals = defaultdict(Counter)

    def update(self, row, sign):
        _, _, trip, _, gain, delay = row
        for key in (None, trip):
            sums = self.totals[key]
            sums["n"] += sign
            sums["gain"] += sign * gain
            sums["delay"] += sign * delay

    def add(self, row):
        self.items.append(row)
        self.update(row, 1)

    def estimates(self, clock, trip):
        while self.items and self.items[0][0] < clock - 3600:
            self.update(self.items.popleft(), -1)
        total, own = self.totals[None], self.totals[trip]
        n = total["n"] - own["n"]
        if not n:
            return np.nan, np.nan
        return tuple((total[k] - own[k]) / n for k in ("gain", "delay"))


def replay(day, sources, targets, roads, norms):
    by_road, cities = defaultdict(deque), defaultdict(CityWindow)
    i = 0
    for time, road, trip, route, carry, direct, target, gain, a, b, lead in targets:
        while i < len(sources) and sources[i][0] < time:
            row = sources[i]
            by_road[row[1]].append(row)
            if row[1] in roads.city:
                cities[roads.city[row[1]]].add(row)
            i += 1
        recent = by_road[road]
        while recent and recent[0][0] < time - 3600:
            recent.popleft()
        past = [s for s in recent if s[2] != trip]
        hour = int(time // 3600)
        normal = norms.get((hour, road))
        if normal is None:
            continue
        city_gain, level = cities[roads.city.get(road)].estimates(time, trip)
        same = [s for s in past if s[3] == route]
        other = [s for s in past if s[3] != route]

        def average(pool):
            return sum(s[4] for s in pool) / len(pool) if pool else np.nan

        any_gain = average(past)
        flag = len(past) >= 3 and any_gain - normal >= 120
        yield dict(day=day, hour=hour, road=road, starts=a, ends=b, carry=carry, target=target,
                   nta=direct, same=carry + average(same), other=carry + average(other),
                   any_route=carry + any_gain, city_gain=carry + city_gain, city_level=level,
                   flag=flag, lost=gain - normal >= 120, lead=lead, n=len(past),
                   age=(time - past[-1][0]) / 60 if past else np.nan,
                   multi=any(s[4] - normal >= 120 for s in other),
                   shared=len({s[3] for s in past if s[4] - normal >= 120}) >= 2)


def analyse(path, day):
    roads = Roads(path)
    mapping = pd.read_csv(path / "bus-roads.csv", dtype={"a": str, "b": str})
    for r in mapping[mapping.day < day].itertuples():
        road = roads.assign(r.day, r.a, r.b)
        assert road == r.road
    modes = pd.read_csv(path / f"bus-next-{day}.csv", dtype=str).astype({"road": int})
    lookup = {(r.route, r.a): r for r in modes.itertuples()}
    norms = pd.read_csv(path / f"bus-norms-{day}.csv").set_index(["hour", "road"]).normal.to_dict()
    counts = Counter()
    changes = records(path, day, {h for d, h in outages(path) if d == day})
    sources, targets = examples(changes, lookup, roads, counts)
    print(counts, len(sources), len(targets), flush=True)
    f = pd.DataFrame(replay(day, sources, targets, roads, norms))
    f["age_band"] = pd.cut(f.age, [0, 5, 15, 30, 60], labels=["0-5", "5-15", "15-30", "30-60"])
    f["type"] = np.where(f.nta.isna(), "carried", "reported")
    flags = f[f.flag].sort_values("hour").copy()
    flags["event"] = components(flags, roads)
    f["event"] = flags.event
    f[f.flag].to_csv(path / f"bus-warnings-{day}.csv", index=False, float_format="%.4f")
    bounds = path / "bus-fine-development.csv"
    models = ["carry", "any_route", "same", "other", "city_gain", "city_level", "nta"]
    if split(day) == "develop":
        calibration = []
        for (kind, flag), g in f.groupby(["type", "flag"]):
            for model in models:
                error = (g.target - g[model]).dropna()
                if len(error):
                    q10, q90, q75, q95 = error.quantile([.1, .9, .75, .95], interpolation="higher")
                    calibration.append(dict(kind=kind, flag=flag, model=model, q10=q10,
                                            q90=q90, q75=q75, q95=q95, n=len(error)))
        pd.DataFrame(calibration).to_csv(bounds, index=False)
    else:
        results = []
        for r in pd.read_csv(bounds).itertuples():
            g = f[(f.type == r.kind) & (f.flag == r.flag) & f[r.model].notna()]
            err = g.target - g[r.model]
            item = dict(kind=r.kind, flag=r.flag, model=r.model, n=len(g),
                        coverage=err.between(r.q10, r.q90).mean())
            if r.kind == "reported":
                for minutes in (0, 5, 10):
                    deadline = g.nta + minutes * 60
                    for label, q in [("probably", r.q75), ("very_likely", r.q95)]:
                        promise = (g[r.model] + q <= deadline)
                        item[f"{label}_{minutes}"] = promise.sum()
                        item[f"miss_{label}_{minutes}"] = (promise & (g.target > deadline)).sum()
            results.append(item)
        pd.DataFrame(results).to_csv(path / f"bus-coverage-{day}.csv", index=False)
    results = []
    for kind, g in f.groupby("type"):
        for subset, mask in [("normal", ~g.flag), ("flag", g.flag), ("all", g.flag.notna()),
                             ("no_switch", ~g.hour.between(13, 16)), ("lost", g.lost)]:
            group = g[mask]
            models = ["same", "any_route", "other", "city_gain", "city_level", "nta"]
            results.extend(scores(group, models, "event" if subset == "flag" else "day",
                                  kind=kind, subset=subset))
            common = group[group.same.notna() & group.other.notna()]
            results.extend(scores(common, ["same", "any_route", "other"], "event" if subset == "flag"
                                  else "day", kind=kind, subset="matched_" + subset))
        for age, group in g.groupby("age_band", observed=True):
            results.extend(scores(group, ["any_route"], "day", kind=kind, subset=age))
    pd.DataFrame(results).to_csv(path / f"bus-fine-{day}.csv", index=False, float_format="%.4f")
    summary = []
    for (kind, flag), g in f.groupby(["type", "flag"]):
        n, lo, hi = interval(g.lost, g.event if flag else g.day)
        summary.append(dict(day=day, split=split(day), kind=kind, flag=flag, count=len(g),
                            hits=g.lost.sum(), rate=g.lost.mean(), clusters=n, low=lo, high=hi,
                            last_change_later=(g.lead > 0).sum(), other_loss=g.multi.sum(),
                            shared=g.shared.sum(), baseline=g.n.ge(3).sum(),
                            all_flag_events=flags.event.nunique(), **counts))
    pd.DataFrame(summary).to_csv(path / f"bus-fine-flags-{day}.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("day")
    args = parser.parse_args()
    analyse(args.directory, args.day)
