from bisect import bisect_right
from collections import Counter
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from bus_schedule import load, midnight
from bus_shape import Line, MARGIN, NOISE, locate_stops, trajectory


def forward(options, times):
    high = -np.inf
    last = -np.inf
    points = []
    for choices, t in zip(options, times):
        valid = [s for s in choices if s >= high - NOISE
                 and (not isfinite(high) or s - high <= 35 * (t - last))]
        if len(valid) != 1 or t <= last:
            points.append(np.nan)
            continue
        high = max(high, valid[0])
        last = t
        points.append(high)
    return points


def positions(day):
    raw = pd.read_csv(f"pos/{day}.csv.gz", dtype={"trip_id": str, "route_id": str, "vehicle_id": str})
    raw.sort_values(["fetched", "source_ts"], inplace=True)
    polls = raw.fetched.unique()
    checks = polls[np.r_[True, np.diff(polls // 300) != 0]]
    raw = raw[(raw.schedule_relationship == "SCHEDULED") & (raw.service_date == str(day))
              & (raw.source_ts <= raw.fetched) & (raw.source_ts >= midnight(day))
              & raw.vehicle_id.notna() & raw.lat.notna() & raw.lon.notna()].copy()
    raw["check"] = raw.fetched.isin(checks) & ~raw.duplicated(["trip_id", "fetched"], keep=False)
    return raw


def diagnostic(opts, clock, live, stats):
    past = trajectory(opts, clock, Counter())
    for a, b in zip(live, past):
        stats["fixes"] += 1
        if isfinite(a) and isfinite(b):
            stats["both"] += 1
            if abs(a - b) > NOISE:
                stats["different"] += 1
        elif isfinite(a):
            stats["only_live"] += 1
        elif isfinite(b):
            stats["only_past"] += 1
        else:
            stats["neither"] += 1


def match(day, version, raw):
    runs, calls, shapes = load(Path("."), version, day)
    fixes = raw[raw.route_id == raw.trip_id.map(runs.route_id)].reset_index(drop=True)
    stops = calls[["stop_lat", "stop_lon"]].to_numpy(dtype=float)
    stop_ids = calls.stop_id.to_numpy()
    departures = calls.departure.to_numpy()
    arrivals = calls.arrival.to_numpy()
    stop_groups = calls.groupby("trip_id", sort=False).indices
    fixes["stream"] = fixes.groupby(["trip_id", "vehicle_id"], sort=False).ngroup()
    points = fixes[["lat", "lon"]].to_numpy(dtype=float)
    times = fixes.source_ts.to_numpy(dtype=np.int64)
    now = fixes.fetched.to_numpy()
    checks = fixes.check.to_numpy()
    streams = fixes.groupby(["trip_id", "stream"], sort=False).indices
    stats, rows = Counter(), []
    distance = np.full(len(calls), np.nan)
    lines, patterns = {}, {}
    shapes_by_trip = runs.shape_id.to_dict()
    for (trip, _), ids in streams.items():
        key = shapes_by_trip[trip]
        if key not in shapes or len(shapes[key]) < 2:
            continue
        if key not in lines:
            lines[key] = Line(shapes[key])
        line = lines[key]
        targets = stop_groups[trip]
        pattern = (key, tuple(stop_ids[targets]))
        if pattern not in patterns:
            chain = locate_stops(line, stops[targets])
            valid = [i for i, d in enumerate(chain) if isfinite(d)]
            patterns[pattern] = chain, valid, [chain[i] for i in valid]
        chain, valid, measured = patterns[pattern]
        distance[targets] = chain
        ordered = times[ids]
        keep = np.r_[True, ordered[1:] > np.maximum.accumulate(ordered[:-1])]
        unique = ids[keep]
        opts = line.choices(points[unique])
        clock = times[unique].tolist()
        live = forward(opts, clock)
        diagnostic(opts, clock, live, stats)
        ix = np.cumsum(keep) - 1
        for offset in np.flatnonzero(checks[ids]):
            idx = ids[offset]
            k = ix[offset]
            stats["checks"] += 1
            if times[idx] != clock[k] or not np.array_equal(points[idx], points[unique[k]]):
                stats["conflict"] += 1
                continue
            d = live[k]
            if not isfinite(d):
                stats["refused"] += 1
                continue
            age = now[idx] - clock[k]
            if age > 180:
                stats["old"] += 1
                continue
            j = bisect_right(measured, d)
            if min(d, line.length - d) < MARGIN or not 0 < j < len(measured):
                stats["edge"] += 1
                continue
            left, right = targets[valid[j - 1]], targets[valid[j]]
            if right != left + 1 or arrivals[right] < departures[left]:
                stats["untimed"] += 1
                continue
            frac = (d - measured[j - 1]) / (measured[j] - measured[j - 1])
            delay = clock[k] - (departures[left] + frac * (arrivals[right] - departures[left]))
            if abs(delay) > 3600:
                stats["implausible"] += 1
                continue
            rows.append((trip, now[idx], age, left, targets[-1], delay))
    stats["accepted"] = len(rows)
    print(day, version, "matcher", dict(stats))
    calls["located"] = np.isfinite(distance)
    calls["company"] = calls.trip_id.map(runs.agency_id)
    calls["route"] = calls.trip_id.map(runs.route_short_name)
    calls["direction"] = calls.trip_id.map(runs.direction_id)
    checks = pd.DataFrame(rows, columns=["trip_id", "now", "age", "anchor", "end", "delay"])
    return calls.drop(columns=["stop_lat", "stop_lon"]), checks.sort_values("now").reset_index(drop=True)
