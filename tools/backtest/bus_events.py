"""Count connected road disruptions and audit the evidence behind them."""

import gzip
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd


def components(cells, roads):
    # cells arrive in time order. check both ends against the previous two bins
    parent = {}
    seen = {}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for r in cells.itertuples():
        i = r.Index
        parent[i] = i
        stops = (r.starts + " " + r.ends).split()
        for stop in roads.nearby(stops):
            for h in (r.hour - 1, r.hour):
                if (stop, h) in seen:
                    j = root(seen[stop, h])
                    if j != i:
                        parent[j] = i
        for stop in stops:
            seen[stop, r.hour] = i
    return [f"{r.day}-{root(r.Index)}" for r in cells.itertuples()]


def matching_notices(path, cells):
    with gzip.open(path / "bus_service_alerts.jsonl.gz", "rt") as stream:
        notices = [json.loads(line) for line in stream]
    matches = {}
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    for day, group in cells.groupby("day"):
        start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        for notice in notices:
            seen = datetime.fromisoformat(notice["first_seen"])
            last = datetime.fromisoformat(notice["last_seen"]) + timedelta(minutes=25)
            if seen >= start + timedelta(days=1) or last <= start:
                continue
            for period in notice["active_periods"] or [[notice["starts_at"], notice["ends_at"]]]:
                left, right = [datetime.fromisoformat(t) if t else None for t in period]
                lo, hi = max(left or epoch, seen), min(right or last, last)
                if hi <= lo:
                    continue
                for r in group.itertuples():
                    clock = start + timedelta(hours=r.hour)
                    if hi <= clock or lo >= clock + timedelta(hours=1):
                        continue
                    stops = set((r.starts + " " + r.ends).split()).intersection(notice["stop_ids"])
                    routes = set(r.routes.split()).intersection(notice["route_ids"])
                    if stops or routes:
                        key = r.event, notice["alert_key"]
                        item = matches.setdefault(key, dict(event=r.event, notice=key[1],
                            first_seen=seen, revisions=notice["revisions"], route=False,
                            stop=False, both_same_cell=False))
                        item["route"] |= bool(routes)
                        item["stop"] |= bool(stops)
                        item["both_same_cell"] |= bool(routes and stops)
    links = pd.DataFrame(matches.values(), columns=[
        "event", "notice", "first_seen", "revisions", "route", "stop", "both_same_cell"])
    onset = pd.to_datetime(cells.day, utc=True) + pd.to_timedelta(cells.hour, unit="h")
    if len(links):
        times = onset.groupby(cells.event).min()
        links["lead_min"] = (links.event.map(times) - links.first_seen).dt.total_seconds() / 60
        links["split"] = links.event.map(cells.groupby("event").split.first())
    links.to_csv(path / "bus-matches.csv", index=False)


def distinct_losses(r):
    # only separate single-route exact pairs give attributable evidence
    loss = defaultdict(float)
    count = defaultdict(int)
    for route, n, gain in r.parts:
        if route and " " not in route:
            loss[route] += gain
            count[route] += n
    return sum(loss[k] / n >= r.normal + 120 for k, n in count.items()) >= 2


def propagation(frame, bad, roads):
    eligible = {}
    ends = defaultdict(list)
    for r in frame[frame.eligible].itertuples():
        eligible[r.hour, r.road] = r
        for stop in r.ends.split():
            ends[r.hour, stop].append(r)
    for r in bad.itertuples():
        for lag in (1, 2, 3):
            h = r.hour + lag
            other = eligible.get((h, r.road))
            if other:
                yield r.event, r.split, lag, "same", other.excess >= 120
                if r.routes and other.routes and set(r.routes.split()).isdisjoint(other.routes.split()):
                    yield r.event, r.split, lag, "disjoint_routes", other.excess >= 120
            upstream = [s for stop in roads.nearby(r.starts.split()) for s in ends[h, stop]
                        if s.road != r.road and set(s.routes.split()).intersection(r.routes.split())]
            if upstream:
                yield r.event, r.split, lag, "upstream", any(s.excess >= 120 for s in upstream)


def events(frame, roads, cuts, spread):
    supported = frame[frame.eligible].sort_values(["hour", "road"])
    for threshold in (60, 240, 120):
        bad = supported[supported.excess >= threshold].copy()
        bad["event"] = components(bad, roads)
        cuts.append(dict(day=frame.day.iloc[0], split=frame.split.iloc[0], threshold=threshold,
                         eligible=len(supported), hours=supported.hour.nunique(),
                         affected_hours=bad.hour.nunique(), affected=len(bad),
                         events=bad.event.nunique()))
    spread.extend(propagation(frame, bad, roads))
    bad["burden"] = bad.excess * bad.n
    bad["multi"] = bad.routes.str.contains(" ")
    bad["distinct"] = [distinct_losses(r) for r in bad.itertuples()]
    # max gain cannot exceed mean + population sd * sqrt(n - 1)
    var = (bad.sq / bad.n - bad["mean"] ** 2).clip(lower=0)
    bad["robust"] = bad.excess - np.sqrt(var / (bad.n - 1)) >= 120
    bad["switch"] = bad.hour.between(13, 16)
    bad["long_run"] = bad.scheduled / bad.n >= 300
    bad["place"] = [roads.names.get(r.starts.split()[0], "?") + " to " +
                    roads.names.get(r.ends.split()[0], "?") for r in bad.itertuples()]
    return bad.drop(columns=["parts"])


def catalogue(path, cells):
    matching_notices(path, cells)
    cells.to_csv(path / "bus-cells.csv", index=False, float_format="%.4f")
    groups = cells.groupby("event")
    table = groups.agg(day=("day", "first"), split=("split", "first"), first=("hour", "min"),
                       last=("hour", "max"), roads=("road", "nunique"), cells=("hour", "size"),
                       legs=("n", "sum"), excess_s=("burden", "sum"), robust=("robust", "sum"),
                       multi=("multi", "sum"), distinct=("distinct", "sum"))
    table["hours"] = table["last"] - table["first"] + 1
    peaks = cells.loc[groups.burden.idxmax()].set_index("event")
    table = table.join(peaks[["place", "road", "routes", "hour", "excess", "n"]])
    table.sort_values("excess_s", ascending=False).to_csv(path / "bus-events.csv", float_format="%.2f")
