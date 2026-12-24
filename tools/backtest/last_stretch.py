"""Audit terminal coverage and score last-point forecasts without filling in missing labels."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from last_calls import AGES, SPLITS

PAIR = ["dest", "point"]
PARK = ("PWESF", "CHORC")


def difference(a, b):
    return (a - b + 43200) % 86400 - 43200


def load(root, split):
    gaps = {"2026-12-13"} if split == "seen" else set()
    return read_rows(root / f"{split}.csv", *SPLITS[split], gaps)


def read_rows(path, start, end, gaps=()):
    rows = pd.read_csv(path, parse_dates=["day"], keep_default_na=False, na_values=[""])
    expected = set(pd.date_range(start, end)) - set(pd.to_datetime(list(gaps)))
    if set(rows.day) != expected or rows.duplicated(["train", "day"]).any():
        raise ValueError(f"{path} missing dates or repeated journeys")
    rows["seen"] = rows.actual.notna()
    rows["moving"] = rows["last"] != "-"
    rows["auto"] = rows.flag == "t"
    rows["manual"] = rows.flag == "f"
    rows["minute"] = rows.actual.mod(60).eq(0).where(rows.seen).astype(float)
    rows["five"] = rows.actual.mod(300).eq(0).where(rows.seen).astype(float)
    rows["exact"] = rows.actual.eq(rows.scheduled).where(rows.seen).astype(float)
    rows["late"] = difference(rows.actual, rows.scheduled).ge(300).where(rows.seen).astype(float)
    rows["missing"] = ~rows.seen
    rows["future_final"] = rows.final_lag < 0
    rows["month"] = rows.day.dt.month
    rows["hour"] = rows.scheduled // 3600
    rows["kind"] = np.choose((rows.day.dt.dayofweek - 4).clip(lower=0), ["weekday", "Sat", "Sun"])
    rows["band"] = pd.cut(rows.delay0.fillna(rows.last_delay), [-np.inf, 0, 120, 300, 600, np.inf],
                          labels=["early", "0-2", "2-5", "5-10", "10+"], right=False)
    return rows


def view(rows, age):
    df = rows.loc[rows[f"moved{age}"].notna()].copy()
    for col in ("moved", "delay", "due", "rail", "now"):
        df[col] = df[f"{col}{age}"]
    df["run"] = difference(df.actual, df.moved)
    df["plan"] = difference(df.due, df.moved - df.delay)
    df["usable"] = (df.valid == 1) & (df.run > 0) & ((df.run - df.plan).abs() <= 3600)
    df["duration"] = df.run.where(df.usable)
    df["already"] = (difference(df.actual, df.now) <= 0).where(df.usable).astype(float)
    df["expected_run"] = df.plan + df.rail - df.delay
    df["rail_same"] = df.rail.eq(df.delay).where(df.rail.notna()).astype(float)
    return df


def write(table, path):
    table.to_csv(path, float_format="%.4f")


def profile(df, keys):
    return df.groupby(keys, observed=True, dropna=False).agg(
        n=("train", "size"), moving=("moving", "sum"), missing=("missing", "sum"),
        recorded=("seen", "sum"), auto=("auto", "sum"), manual=("manual", "sum"),
        valid=("valid", "sum"), minute=("minute", "mean"), five=("five", "mean"),
        exact=("exact", "mean"), revised=("revised", "sum"), lag=("final_lag", "median"),
        late=("late", "sum"), future=("future_final", "sum"),
    ).sort_values("missing", ascending=False)


def runs(df, keys):
    table = profile(df, keys)
    groups = df.groupby(keys, observed=True, dropna=False)
    detail = groups.agg(
        usable=("usable", "sum"), run=("duration", "median"), planned=("plan", "median"),
        irish=("expected_run", "median"), same=("rail_same", "mean"), fetch=("fetch_lag", "median"),
        already=("already", "mean"), recent=("previous", "count"), waiting=("waiting", "sum"),
    )
    limits = groups.duration.quantile([0.1, 0.9]).unstack().rename(columns={0.1: "p10", 0.9: "p90"})
    return table.join(detail).join(limits)


def audit(rows, out):
    totals = profile(rows, ["dest"])
    totals["min_late"] = totals.late / totals.n
    totals["max_late"] = (totals.late + totals.missing) / totals.n
    write(totals, out / "destinations.csv")
    write(profile(rows, ["dest", "last"]), out / "last.csv")
    for key in ["month", "hour", "kind", "service", "band", "flag", "train"]:
        write(profile(rows, ["dest", key]), out / f"truth-{key}.csv")
    write(profile(rows, ["dest", "last", "last_depart"]), out / "departures.csv")
    live = view(rows, 0)
    live["backwards"] = live.run <= 0
    live["extreme"] = (live.run - live.plan).abs() > 3600
    live["very_short"] = live.run.between(1, 179)
    live["very_long"] = live.run > 1200
    live["queue"] = live.waiting.gt(0)
    live["prior"] = pd.cut(live.previous, [-np.inf, 300, np.inf], labels=["under5", "late"], right=False)
    write(live.groupby(PAIR + ["flag"]).agg(
        n=("train", "size"), backwards=("backwards", "sum"), extreme=("extreme", "sum"),
        future=("future_final", "sum"), short=("very_short", "sum"), long=("very_long", "sum"),
        lag10=("final_lag", lambda s: s.quantile(.1)), lag90=("final_lag", lambda s: s.quantile(.9)),
    ), out / "checks.csv")
    write(runs(live, PAIR), out / "runs.csv")
    for key in ["hour", "kind", "service", "band", "flag", "depart_flag", "point_auto"]:
        write(runs(live, PAIR + [key]), out / f"runs-{key}.csv")
    heuston = live[(live.dest == "HSTON") & live.point.isin(PARK)]
    write(runs(heuston.assign(route="Park West"), ["route"]), out / "park.csv")
    for key in ["month", "hour", "kind", "service", "band", "queue", "prior", "flag"]:
        write(runs(heuston, [key]), out / f"park-{key}.csv")


def fit(history):
    sample = history.loc[history.usable]
    tables = []
    for keys in [PAIR + ["service", "band"], PAIR + ["service"], PAIR + ["band"], PAIR]:
        groups = sample.groupby(keys, observed=True).duration
        if sample.empty:
            break
        limits = groups.quantile([.1, .5, .9]).unstack()
        limits.columns = ["lo", "usual", "hi"]
        limits = limits.loc[groups.size() >= 30]
        if len(limits):
            tables.append(limits)
    return tables


def forecast(tables, targets):
    result = targets.copy()
    result[["lo", "usual", "hi"]] = np.nan
    for limits in tables:
        keys = list(limits.index.names)
        result.update(result[keys].join(limits, on=keys)[limits.columns], overwrite=False)
    return result


def metrics(df):
    actual = df.run
    scores = dict(n=len(df), days=df.day.nunique(), already=df.already.mean(),
                  coverage=actual.between(df.lo, df.hi).mean(), width=(df.hi - df.lo).median(),
                  past=(difference(df.moved + df.usual, df.now) <= 0).mean())
    for method, col in [("ir", "expected_run"), ("delay", "plan"), ("usual", "usual")]:
        signed = df[col] - actual
        error = signed.abs()
        scores.update({
            method + "_bias": signed.median(), method + "_med": error.median(),
            method + "_mae": error.mean(), method + "_2": (error <= 120).mean(),
            method + "_5": (error <= 300).mean(),
        })
    return scores


def lower_gain(df):
    errors = df[["expected_run", "plan", "usual"]].sub(df.run, axis=0).abs()
    totals = errors.assign(n=1).groupby(df.day).sum().to_numpy()
    rng = np.random.default_rng(42)
    counts = rng.multinomial(len(totals), np.full(len(totals), 1 / len(totals)), size=2000)
    ir, delay, usual, n = (counts @ totals).T
    return np.quantile((np.minimum(ir, delay) - usual) / n, .025)


def punctuality(df, out):
    df = df.copy()
    df["estimated"] = difference(df.moved + df.usual, df.due).ge(300).where(df.usual.notna()).astype(float)
    df["known"] = df.late.where(df.matched)
    df["on_matched"] = df.estimated.where(df.matched)
    df["on_missing"] = df.estimated.where(df.missing)
    write(df.groupby(PAIR).agg(
        n=("train", "size"), checked=("known", "count"), observed=("known", "mean"),
        estimated=("on_matched", "mean"), missing=("missing", "sum"),
        can_estimate=("on_missing", "count"), estimated_missing=("on_missing", "mean"),
    ), out / "punctuality.csv")


def baselines(df, age):
    df = df.loc[df.usable & df.rail.notna()].copy()
    for method, col in [("ir", "expected_run"), ("delay", "plan")]:
        signed = df[col] - df.run
        df[method + "_bias"] = signed
        df[method + "_med"] = signed.abs()
        df[method + "_2"] = signed.abs() <= 120
        df[method + "_5"] = signed.abs() <= 300
    stats = {"train": "size", "already": "mean"}
    for method in ["ir", "delay"]:
        for suffix in ["_bias", "_med", "_2", "_5"]:
            stats[method + suffix] = "median" if suffix in ("_bias", "_med") else "mean"
    return df.groupby(PAIR + ["flag"]).agg(stats).assign(age=age)


def score(history, current, out, frozen=None):
    tables = []
    availability = []
    simple = []
    unchanged = []
    for age in AGES:
        model = frozen[age] if frozen is not None else fit(view(history, age))
        df = forecast(model, view(current, age))
        df["matched"] = df.usable & df.rail.notna() & df.usual.notna()
        if age == 0:
            punctuality(df, out)
            write(runs(df, PAIR), out / "evaluated.csv")
        simple.append(baselines(df, age))
        counts = df.groupby(PAIR).agg(
            live=("train", "size"), reported_later=("seen", "sum"), with_ir=("rail", "count"),
            with_history=("usual", "count"), matched=("matched", "sum"),
        )
        availability.append(counts.assign(age=age))
        paired = df.loc[df.matched]
        for (dest, point), group in paired.groupby(PAIR):
            row = dict(dest=dest, point=point, age=age)
            scores = metrics(group)
            if scores["n"] >= 100 and scores["days"] >= 10:
                scores["lower_gain"] = lower_gain(group)
            tables.append(dict(**row, flag="all", **scores))
            for flag, subset in group.groupby("flag"):
                tables.append(dict(**row, flag=flag, **metrics(subset)))
        park = paired[(paired.dest == "HSTON") & paired.point.isin(PARK)]
        stable = park[park.moved == park.moved0]
        if len(stable):
            unchanged.append(dict(age=age, **metrics(stable)))
        if len(park):
            tables.append(dict(dest="HSTON", point="both", age=age, flag="all", **metrics(park)))
    write(pd.DataFrame(unchanged, columns=["age"] if not unchanged else None).set_index("age"),
          out / "park-unchanged-clock.csv")
    write(pd.concat(simple), out / "baselines.csv")
    write(pd.concat(availability), out / "availability.csv")
    index = ["dest", "point", "age", "flag"]
    scores = pd.DataFrame(tables) if tables else pd.DataFrame(columns=index + ["n"])
    write(scores.set_index(index), out / "scores.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("split", choices=SPLITS)
    args = parser.parse_args()
    output = args.root / args.split
    output.mkdir(exist_ok=True)
    data = load(args.root, args.split)
    audit(data, output)
    if args.split == "dev":
        june = data[(data.dest == "HSTON") & (data.day < "2026-07-01")]
        (output / "june").mkdir(exist_ok=True)
        score(june[june.day < "2026-06-17"], june[june.day >= "2026-06-17"], output / "june")
        score(data[data.day < "2026-09-01"], data[data.day >= "2026-09-01"], output)
    else:
        score(load(args.root, "dev"), data, output)
