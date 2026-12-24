"""Run on the private export directory, first with --develop, then once without it.

Requires numpy and pandas. Inputs are seg/*.csv.gz, bus_stops.csv.gz,
bus-outages.csv, bus_service_alerts.jsonl.gz and optional daily changes.
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from bus_events import catalogue, events
from bus_roads import DEVELOP, END, Roads, prepare


def interval(values, clusters):
    totals = pd.Series(np.asarray(values)).groupby(np.asarray(clusters)).agg(["sum", "size"])
    n = len(totals)
    if n < 2:
        return n, np.nan, np.nan
    rng = np.random.default_rng(413)
    x = totals.to_numpy()
    samples = []
    for _ in range(20):
        draws = x[rng.integers(n, size=(50, n))].sum(axis=1)
        samples.extend(draws[:, 0] / draws[:, 1])
    return n, *np.quantile(samples, [.025, .975])


def scores(f, estimates, cluster, **info):
    for model in estimates:
        ok = f[model].notna()
        if not ok.any():
            continue
        y = f.loc[ok, "target"]
        base = (y - f.loc[ok, "carry"]).abs()
        err = (y - f.loc[ok, model]).abs()
        delta = err - base
        n, lo, hi = interval(delta, f.loc[ok, cluster])
        yield dict(**info, model=model, pairs=len(err), clusters=n, base=base.mean(),
                   mae=err.mean(), base_median=base.median(), median=err.median(),
                   delta=delta.mean(), low=lo, high=hi)


def forecast(frame, bad):
    f = frame[(frame.hour >= 8) & frame.normal.notna()].copy()
    f["trouble"] = f.eligible & (f.excess >= 120)
    f["target"] = f["mean"]
    f["carry"] = 0
    f["switch"] = f.hour.between(13, 16) | (f.hour - 3).between(13, 16)
    ev = bad[["hour", "road", "event"]]
    f = f.merge(ev, on=["hour", "road"], how="left")
    f = f.merge(ev.assign(hour=ev.hour + 3).rename(columns={"event": "source"}),
                on=["hour", "road"], how="left")
    assert (f.source.notna() == f.flag).all()
    return f[["day", "split", "hour", "road", "eligible", "supported", "flag", "trouble", "switch",
              "target", "carry", "event", "source", "same_route", "any_road", "city_gain"]]


def evaluate(path, f):
    results = []
    rates = []
    ranges = []
    for flag, g in f.groupby("flag"):
        for model in ["carry", "any_road", "same_route", "city_gain"]:
            residuals = (g.target - g[model]).dropna()
            prior = residuals[g.loc[residuals.index, "split"] == "develop"]
            low, high = prior.quantile([.1, .9])
            for split, err in residuals.groupby(g.split):
                if split != "develop":
                    ranges.append(dict(split=split, flag=flag, model=model, pairs=len(err),
                                       low=low, high=high, coverage=err.between(low, high).mean()))
    pd.DataFrame(ranges).to_csv(path / "bus-ranges.csv", index=False)
    for split, g in f.groupby("split"):
        for subset, mask, cluster in [
            ("normal", ~g.flag, "day"), ("clear", g.supported & ~g.flag, "day"), ("flag", g.flag, "source"),
            ("eventual", g.trouble, "event"), ("all", g.flag.notna(), "day"),
            ("flag_no_switch", g.flag & ~g.switch, "source"),
        ]:
            results.extend(scores(g[mask], ["same_route", "any_road", "city_gain"],
                                  cluster, split=split, subset=subset))
        for flag, b in g[g.eligible & g.supported].groupby("flag"):
            n, lo, hi = interval(b.trouble, b.source if flag else b.day)
            rates.append(dict(split=split, flag=flag, opportunities=len(b), hits=b.trouble.sum(),
                              rate=b.trouble.mean(), clusters=n, low=lo, high=hi))
    pd.DataFrame(results).to_csv(path / "bus-score.csv", index=False, float_format="%.5f")
    pd.DataFrame(rates).to_csv(path / "bus-hit.csv", index=False, float_format="%.6f")
    f["hit"] = f.trouble & f.flag
    f[f.flag].to_csv(path / "bus-flags.csv", index=False, float_format="%.4f")
    return f[f.eligible & f.supported].groupby("day").agg(opportunities=("flag", "size"), flags=("flag", "sum"),
        hits=("hit", "sum"), lost=("trouble", "sum"), source_events=("source", "nunique"))


def summaries(path, cells, spread, cuts, flags):
    daily = pd.DataFrame(cuts)
    daily["share"] = daily.affected / daily.eligible
    daily["usual"] = daily.groupby("threshold").share.transform(
        lambda s: s.shift().expanding(5).median())
    daily["high"] = ((daily.share >= daily.usual * 2) & (daily.share > 0)).where(
        daily.usual.notna() & daily.share.notna())
    daily = daily.join(flags, on="day")
    daily.loc[daily.threshold != 120, flags.columns] = np.nan
    daily.to_csv(path / "bus-days.csv", index=False, float_format="%.7g")
    links = pd.DataFrame(spread, columns=["event", "split", "lag", "kind", "hit"])
    rows = []
    for (split, lag, kind), g in links.groupby(["split", "lag", "kind"]):
        n, lo, hi = interval(g.hit, g.event)
        rows.append(dict(split=split, lag=lag, kind=kind, events=n, cases=len(g),
                         hits=g.hit.sum(), rate=g.hit.mean(), low=lo, high=hi))
    for split, g in cells.groupby("split"):
        for kind in ["multi", "distinct", "robust", "switch", "long_run"]:
            n, lo, hi = interval(g[kind], g.event)
            rows.append(dict(split=split, lag=0, kind=kind, events=n, cases=len(g),
                             hits=g[kind].sum(), rate=g[kind].mean(), low=lo, high=hi))
    pd.DataFrame(rows).to_csv(path / "bus-spread.csv", index=False, float_format="%.6f")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--develop", action="store_true")
    args = parser.parse_args()
    path = args.directory
    roads = Roads(path)
    cuts, spread, cells, replay = [], [], [], []
    for frame in prepare(path, DEVELOP if args.develop else END, roads):
        bad = events(frame, roads, cuts, spread)
        cells.append(bad)
        replay.append(forecast(frame, bad))
        print(frame.day.iloc[0], len(bad), bad.event.nunique(), flush=True)
    all_cells = pd.concat(cells, ignore_index=True)
    catalogue(path, all_cells)
    flags = evaluate(path, pd.concat(replay, ignore_index=True))
    summaries(path, all_cells, spread, cuts, flags)


if __name__ == "__main__":
    main()
