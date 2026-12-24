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


def segment(d, t, length, measured, valid, targets, arrivals, departures):
    if not isfinite(d):
        return "refused", None
    j = bisect_right(measured, d)
    if min(d, length - d) < MARGIN or not 0 < j < len(measured):
        return "edge", None
    left, right = targets[valid[j - 1]], targets[valid[j]]
    if right != left + 1 or arrivals[right] < departures[left]:
        return "untimed", None
    frac = (d - measured[j - 1]) / (measured[j] - measured[j - 1])
    delay = t - (departures[left] + frac * (arrivals[right] - departures[left]))
    if abs(delay) > 3600:
        return "implausible", None
    return "accepted", (left, delay)


def snapshots(choices, before, elapsed):
    single = choices[0] if len(choices) == 1 else np.nan
    if len(before) != 1 or elapsed <= 0:
        return single, single
    pair = forward([before, choices], [0, elapsed])[1]
    return single, pair


def match(day, version, raw, comparison=None):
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
    if comparison is not None:
        previous, routes, counts = comparison
        companies = runs.agency_id.replace("03C", "3")
        eligible = set(runs.index[(companies + "/" + runs.route_short_name).isin(routes)])
    for (trip, _), ids in streams.items():
        if comparison is not None and trip not in eligible:
            continue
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
        options = line.choices(points[ids])
        opts = [v for v, fresh in zip(options, keep) if fresh]
        clock = times[unique].tolist()
        live = forward(opts, clock)
        diagnostic(opts, clock, live, stats)
        ix = np.cumsum(keep) - 1
        for offset in np.flatnonzero(checks[ids]):
            idx = ids[offset]
            k = ix[offset]
            stats["checks"] += 1
            conflict = times[idx] != clock[k] or not np.array_equal(points[idx], points[unique[k]])
            d = np.nan if conflict else live[k]
            age = now[idx] - times[idx]
            if comparison is not None and age > 30:
                continue
            args = (times[idx], line.length, measured, valid, targets, arrivals, departures)
            reason, location = segment(d, *args)
            if comparison is not None:
                prior = ids[max(offset - 1, 0)]
                consecutive = offset > 0 and now[prior] == previous.get(now[idx])
                before = options[offset - 1] if consecutive else ()
                placements = snapshots(options[offset], before, times[idx] - times[prior])
                counts["positions"] += 1
                counts["forward"] += int(location is not None)
                fields = []
                for mode, placement in zip(("single", "pair"), placements):
                    why, alternative = segment(placement, *args)
                    if alternative is not None:
                        counts[mode] += 1
                        if location is None:
                            counts[mode + "_only"] += 1
                        elif abs(placement - d) > NOISE:
                            counts[mode + "_different"] += 1
                    elif location is not None:
                        loss = "ambiguous" if len(options[offset]) > 1 else why
                        counts[mode + "_lost_" + loss] += 1
                    fields.extend(alternative or (np.nan, np.nan))
                anchor, delay = location or (np.nan, np.nan)
                rows.append((trip, now[idx], age, anchor, targets[-1], delay, *fields))
                continue
            if location is None:
                stats["conflict" if conflict else reason] += 1
                continue
            if age > 180:
                stats["old"] += 1
                continue
            left, delay = location
            rows.append((trip, now[idx], age, left, targets[-1], delay))
    stats["accepted"] = sum(isfinite(row[3]) for row in rows)
    print(day, version, "matcher", dict(stats))
    calls["located"] = np.isfinite(distance)
    calls["company"] = calls.trip_id.map(runs.agency_id)
    calls["route"] = calls.trip_id.map(runs.route_short_name)
    calls["direction"] = calls.trip_id.map(runs.direction_id)
    columns = ["trip_id", "now", "age", "anchor", "end", "delay"]
    if comparison is not None:
        columns.extend(["single_anchor", "single_delay", "pair_anchor", "pair_delay"])
    checks = pd.DataFrame(rows, columns=columns)
    return calls.drop(columns=["stop_lat", "stop_lon"]), checks.sort_values("now").reset_index(drop=True)
