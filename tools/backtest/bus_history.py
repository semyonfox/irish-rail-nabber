import argparse
from collections import Counter
from datetime import date
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from bus_audit import cohort, describe
from bus_shape import Line, MARGIN, crossings, locate_stops, trajectory


def add_probes(probes, options, times, thin):
    for k in range(1, len(times) - 1, 2):
        a, b = thin[k // 2:k // 2 + 2]
        if len(options[k]) != 1 or not b - a >= 30:
            continue
        x = options[k][0]
        width = times[k + 1] - times[k - 1]
        if a < x < b and width <= 300 and b - a <= 35 * width:
            t = times[k - 1] + width * (x - a) / (b - a)
            probes.append((width, t - times[k]))


def reconstruct(runs, calls, geometry, fixes):
    stop_groups = calls.groupby("trip_id", sort=False).indices
    fix_groups = fixes.groupby("trip_id", sort=False).indices
    stops = calls[["stop_lat", "stop_lon"]].to_numpy(dtype=float)
    points = fixes[["lat", "lon"]].to_numpy(dtype=float)
    clock = fixes.source_ts.to_numpy(dtype=np.int64)
    last_poll = fixes.last_poll.to_numpy()
    stop_ids = calls.stop_id.to_numpy()
    finish = runs.finish.to_dict()
    events = np.full((len(calls), 6), np.nan)
    kind = np.full(len(calls), "unmapped", dtype=object)
    dwell = (calls.departure - calls.arrival).to_numpy() >= 60
    probes, stats, thin_stats = [], Counter(), Counter()
    for key, group in runs.groupby(["version", "shape_id"]):
        path = geometry.get(key)
        if path is None or len(path) < 2:
            stats["missing_shape_trips"] += len(group)
            continue
        line = Line(path)
        mapped = {}
        for trip in group.index:
            rows = stop_groups[trip]
            pattern = tuple(stop_ids[rows])
            if pattern not in mapped:
                mapped[pattern] = locate_stops(line, stops[rows])
            chain = mapped[pattern]
            for i, d in zip(rows, chain):
                if isfinite(d):
                    kind[i] = "margin" if min(d, line.length - d) < MARGIN else "interior"
            ids = fix_groups.get(trip)
            if ids is None:
                continue
            times = clock[ids].tolist()
            options = line.choices(points[ids])
            positions = trajectory(options, times, stats)
            thin = trajectory(options[::2], times[::2], thin_stats)
            stats["input_fixes"] += len(times)
            stats["runs"] += 1
            if any(not opts and np.isfinite(points[idx]).all() for opts, idx in zip(options, ids)):
                stats["trips_with_off_shape_fix"] += 1
            near = [k for k, d in enumerate(positions) if abs(d - chain[-1]) <= 150]
            late = finish[trip] + 900
            if any(times[k] > late for k in near):
                stats["late_near_terminus"] += 1
            if any(last_poll[ids[k]] > late and last_poll[ids[k]] - times[k] >= 300 for k in near):
                stats["repeated_near_terminus"] += 1
            for i, bounds in crossings(chain, times, positions).items():
                events[rows[i], :3] = bounds
            for i, bounds in crossings(chain, times[::2], thin).items():
                events[rows[i], 3:] = bounds
            add_probes(probes, options, times, thin)
    kind[dwell] = "layover"
    for rows in stop_groups.values():
        kind[rows[0]], kind[rows[-1]] = "first", "last"
    print("map", dict(stats))
    probe = pd.DataFrame(probes, columns=["width", "error"])
    for width in (180, 300):
        describe(f"omitted fix absolute movement <={width}s", probe.error[probe.width <= width].abs())
    result = calls.drop(columns=["stop_lat", "stop_lon"]).copy()
    result["kind"] = kind
    result[["lo", "at", "hi", "thin_lo", "thin", "thin_hi"]] = events
    return result


def counts(result):
    width = result.hi - result.lo
    summary = pd.DataFrame({s: width <= s for s in (120, 180, 300)})
    summary["scheduled"] = 1
    print(summary.groupby(result.kind).sum().to_string())
    print("total", summary.sum().to_dict())
    for width in (180, 300):
        use = result[(result.kind == "interior") & (result.hi - result.lo <= 180)
                     & (result.thin_hi - result.thin_lo <= width)]
        describe(f"thinned <={width}s", (use["at"] - use.thin).abs())
        print("dense in thin", use["at"].between(use.thin_lo, use.thin_hi).sum(),
              "thin in dense", use.thin.between(use.lo, use.hi).sum(),
              "overlap", ((use.thin_hi >= use.lo) & (use.hi >= use.thin_lo)).sum())


def rebuild(day):
    runs, calls, geometry, fixes, eligible = cohort(day)
    result = reconstruct(runs, calls, geometry, fixes)
    counts(result)
    folder = Path("results") / str(day)
    folder.mkdir(exist_ok=True, parents=True)
    runs.to_csv(folder / "trips.csv")
    eligible.to_csv(folder / "versions.csv", index=False)
    result.to_csv(folder / "calls.csv", index=False, float_format="%.3f")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    for service_day in parser.parse_args().days:
        rebuild(service_day)
