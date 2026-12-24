"""Summarise the frozen company holdout, keeping Christmas separate."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from bus_disruption import interval
from bus_events import components
from bus_roads import Roads, split
from bus_slow import MIN_BUSES


def stats(g, roads):
    flags = g[g.flag].sort_values(["day", "hour"]).copy()
    flags["event"] = [event for _, day in flags.groupby("day", sort=False)
                      for event in components(day, roads)]
    events, low, high = interval(flags.hit, flags.event)
    # resampling no successes or no failures gives a misleading zero-width interval
    if flags.hit.nunique() < 2:
        low = high = np.nan
    _, fire_low, fire_high = interval(g.flag, g.day)
    _, base_low, base_high = interval(g.hit, g.day)
    # match each alert to the rate on the same road and hour on other dates
    keys = ["company", "starts", "ends", "hour"]
    if g["mode"].iloc[0] == "galway_route":
        keys.append("route")
    all_days = g.groupby(keys).hit.transform
    own_day = g.groupby(keys + ["day"]).hit.transform
    matches = all_days("size") - own_day("size")
    chance = (all_days("sum") - own_day("sum")) / matches.replace(0, np.nan)
    compare = g.flag & chance.notna()
    return dict(days=g.day.nunique(), opportunities=len(g), losses=g.hit.sum(),
                base=g.hit.mean(), base_low=base_low, base_high=base_high,
                enough=(g.n >= MIN_BUSES).sum(), enough_base=g.hit[g.n >= MIN_BUSES].mean(),
                flags=len(flags), firing=g.flag.mean(), fire_low=fire_low, fire_high=fire_high,
                events=events, hits=flags.hit.sum(), precision=flags.hit.mean(),
                low=low, high=high, unflagged=g.hit[~g.flag].mean(), matched=compare.sum(),
                matched_rate=g.hit[compare].mean(), matched_chance=chance[compare].mean())


def summarise(path, days, label):
    roads = Roads(path / "screen")
    matches = pd.read_csv(path / "screen/matches.csv", dtype=str)
    local = matches[(matches.company == "City Direct") & matches.route.str.startswith("292_41")]
    keys = set(zip(local.c, local.d))
    frame = pd.concat([pd.read_csv(path / f"{day}.scored.csv.gz", dtype={"route": str,
                       "starts": str, "ends": str}) for day in days], ignore_index=True)
    windows = pd.concat([pd.read_csv(path / f"{day}.galway.csv.gz") for day in days])
    summary, supply = [], []
    for period, group in frame.groupby(frame.day.map(split)):
        for subset, pool in (("all", group), ("weekdays", group[pd.to_datetime(group.day).dt.weekday < 5])):
            company = pool[pool["mode"] == "company"]
            galway = pool[pool["mode"] == "galway_route"]
            on_corridor = pd.MultiIndex.from_frame(galway[["starts", "ends"]]).isin(keys)
            groups = {"all": company, "Galway routes": galway, "City Direct roads": galway[on_corridor]}
            for name, g in company.groupby("company"):
                groups[name] = g
                groups[name + " (Dublin area)"] = g[g.dublin]
            for name, rows in groups.items():
                if len(rows):
                    summary.append(dict(period=period, subset=subset, hidden=name, **stats(rows, roads)))
        w = windows[(windows.day.map(split) == period) & (pd.to_datetime(windows.day).dt.weekday < 5)]
        hourly = w.groupby(["day", "a", "b", "hour"]).passes.sum()
        grid = w[w["sample"]]
        assert len(grid) == 12 * len(hourly)
        supply.append(dict(period=period, days=w.day.nunique(), pairs=len(hourly) // (12 * w.day.nunique()),
                           hours=len(hourly), passes=hourly.sum(), mean=hourly.mean(),
                           median=hourly.median(), p90=hourly.quantile(.9), empty=(hourly == 0).sum(),
                           windows=len(grid), enough=(grid.n >= MIN_BUSES).sum(), one=(grid.slow >= 1).sum(),
                           flags=(grid.slow >= MIN_BUSES).sum()))
    pd.DataFrame(summary).to_csv(path / f"{label}-summary.csv", index=False, float_format="%.7f")
    pd.DataFrame(supply).to_csv(path / f"{label}-supply.csv", index=False)
    windows.groupby(["day", "a", "b", "hour"]).passes.sum().to_csv(path / f"{label}-passings.csv")
    frame.groupby(["day", "mode", "company"]).agg(cases=("flag", "size"), flags=("flag", "sum"),
        losses=("hit", "sum")).to_csv(path / f"{label}-dates.csv")
    frame[frame.flag].to_csv(path / f"{label}-flags.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("label")
    parser.add_argument("days", nargs="+")
    args = parser.parse_args()
    summarise(args.path, args.days, args.label)
