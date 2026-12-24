from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from bus_schedule import load, midnight

KEY = ["service_date", "trip_id", "vehicle_id"]


def describe(label, values):
    v = np.asarray(values)
    if len(v):
        print(label, len(v), "median/p90/p95/max", *np.round(np.percentile(v, [50, 90, 95, 100]), 1))


def observations(day):
    raw = pd.read_csv(Path("pos") / f"{day}.csv.gz", dtype={k: str for k in KEY + ["route_id"]})
    raw.loc[(raw.lat == 0) & (raw.lon == 0), ["lat", "lon"]] = np.nan
    polls = raw.groupby("fetched").size()
    bounds = [midnight(day), midnight(day + timedelta(days=1))]
    gaps = np.diff([bounds[0], *polls.index, bounds[1]])
    if gaps.min() < 0:
        raise ValueError("export outside the requested day")
    print(day, "rows", len(raw), "polls", len(polls), "poll gaps >240s", sum(gaps > 240),
          "max", gaps.max(), "day edges", gaps[0], gaps[-1])
    describe("source age", raw.fetched - raw.source_ts)
    print("relationships", raw.schedule_relationship.value_counts().to_dict(),
          "outside service day", sum(raw.service_date != str(day)),
          "no coordinates", raw.lat.isna().sum(),
          "future", sum(raw.source_ts > raw.fetched))
    raw = raw.sort_values(["fetched", "source_ts"])
    same = KEY + ["source_ts"]
    raw["last_poll"] = raw.groupby(same, sort=False).fetched.transform("max")
    repeated = raw.duplicated(same)
    distinct = raw.drop_duplicates(same + ["lat", "lon"])
    conflicts = distinct[distinct.duplicated(same, keep=False)]
    print("same source timestamp", repeated.sum(), "conflicting coordinates", len(conflicts))
    p = raw[~repeated].copy()
    p.loc[p.set_index(same).index.isin(conflicts.set_index(same).index), ["lat", "lon"]] = np.nan
    p = p.sort_values(same)
    groups = p.groupby(KEY, sort=False)
    gaps = groups.source_ts.diff().dropna()
    describe("source gaps", gaps)
    print("gap counts <=120/180/300", *[sum(gaps <= s) for s in (120, 180, 300)])
    frozen = (p.lat == groups.lat.shift()) & (p.lon == groups.lon.shift())
    spans = p.groupby((~frozen).cumsum()).source_ts.agg(["min", "max"])
    print("new time same position", frozen.sum(), "frozen >=300s", ((spans["max"] - spans["min"]) >= 300).sum())
    p.loc[(p.source_ts > p.fetched) | (p.source_ts < bounds[0]), ["lat", "lon"]] = np.nan
    versions = raw.groupby("feed_version_id").fetched.min().sort_values()
    cuts = [bounds[0], *versions.iloc[1:], bounds[1]]
    for i, v in enumerate(versions.index):
        if raw.loc[raw.feed_version_id == v, "fetched"].max() >= cuts[i + 1]:
            raise ValueError("overlapping feed versions")
    return p, list(zip(versions.index, cuts, cuts[1:]))


def cohort(day):
    if str(day) in {"2026-12-01", "2026-12-02"}:
        raise ValueError("incomplete vehicle coverage")
    p, windows = observations(day)
    tables, runs, calls, positions = {}, [], [], []
    for version, start, end in windows:
        group, times, shapes = load(Path("."), version, day)
        group["version"] = version
        group["pattern"] = pd.util.hash_pandas_object(
            times.drop(columns="trip_id"), index=False
        ).groupby(times.trip_id).sum()
        tables[version] = (group, shapes)
        selected = group[(group.start >= start) & (group.start < end)]
        runs.append(selected)
        calls.append(times[times.trip_id.isin(selected.index)])
        obs = p[p.feed_version_id == version]
        ids = pd.read_csv(f"cache/{version}/ids.csv", dtype=str).set_index("trip_id")
        known = obs.trip_id.isin(ids.index)
        current = obs.service_date == str(day)
        running = obs.trip_id.isin(group.index)
        right_route = obs.route_id == obs.trip_id.map(ids.route_id)
        print(version, "distinct fixes", len(obs), "unknown trip ID", (~known).sum(),
              "unknown scheduled", (~known & (obs.schedule_relationship == "SCHEDULED")).sum(),
              "inactive on date", (known & current & ~running).sum(),
              "route mismatch", (known & ~right_route).sum(), "starts", len(selected))
        positions.append(obs[current & running & right_route & (obs.schedule_relationship == "SCHEDULED")])
    runs = pd.concat(runs, verify_integrity=True)
    calls = pd.concat(calls, ignore_index=True)
    geometry, accepted, eligible = {}, [], []
    for obs, (version, _, _) in zip(positions, windows):
        group, shapes = tables[version]
        for shape_id in runs[runs.version == version].shape_id.unique():
            if shape_id in shapes:
                geometry[version, shape_id] = shapes[shape_id]
        other = runs[runs.version != version].join(group, rsuffix="_other", how="inner")
        incompatible = (other.pattern != other.pattern_other) | (other.route_id != other.route_id_other)
        for (v, s1, s2), rows in other.groupby(["version", "shape_id", "shape_id_other"]):
            if not np.array_equal(tables[v][1].get(s1), shapes.get(s2)):
                incompatible.loc[rows.index] = True
        invalid = other.index[incompatible]
        print(version, "incompatible switch fixes", obs.trip_id.isin(invalid).sum())
        eligible.append(pd.DataFrame({"feed_version_id": version,
                                      "trip_id": group.index.intersection(runs.index).difference(invalid)}))
        accepted.append(obs[obs.trip_id.isin(runs.index) & ~obs.trip_id.isin(invalid)])
    fixes = pd.concat(accepted).sort_values(["trip_id", "source_ts"])
    valid = fixes.dropna(subset=["lat", "lon", "vehicle_id"])
    counts = valid.groupby("trip_id").vehicle_id.nunique()
    runs["observed"] = runs.index.isin(counts.index)
    runs["conflict"] = runs.index.isin(counts[counts > 1].index)
    print("cohort", len(runs), "with positions", runs.observed.sum(), "calls", len(calls),
          "multiple vehicles", runs.conflict.sum())
    print(runs.groupby("agency_name").agg(
        starts=("calls", "size"), observed=("observed", "sum"), conflicts=("conflict", "sum")
    ).to_string())
    fixes = fixes[fixes.trip_id.isin(counts[counts == 1].index) & fixes.vehicle_id.notna()]
    return runs, calls, geometry, fixes, pd.concat(eligible, ignore_index=True)


if __name__ == "__main__":
    from datetime import date
    import sys

    cohort(date.fromisoformat(sys.argv[1]))
