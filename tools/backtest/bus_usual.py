import argparse
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from bus_agreement import GROUP
from bus_audit import describe


def read(day):
    fields = GROUP + ["arrival", "lo", "at", "hi", "usable", "suspect"]
    data = pd.read_csv(Path("results") / str(day) / "interior.csv", usecols=fields,
                       dtype={key: str for key in GROUP}, keep_default_na=False,
                       na_values={k: [""] for k in ("lo", "at", "hi")})
    data["day"] = str(day)
    for k in ("lo", "at", "hi"):
        data[k] -= data.arrival
    data["group"] = pd.util.hash_pandas_object(data[GROUP], index=False)
    return data.drop(columns=["arrival", *GROUP])


def evaluate(rows):
    if rows.empty:
        print("no test observations")
        return
    error = (rows["at"] - rows.estimate).abs()
    baseline = rows["at"].abs()
    print("trials", len(rows), "absolute error median/mean/p90 seconds",
          *np.round([error.median(), error.mean(), error.quantile(.9)], 1),
          "timetable", *np.round([baseline.median(), baseline.mean(), baseline.quantile(.9)], 1))
    certain = (rows.lo >= rows.estimate - 180) & (rows.hi <= rows.estimate + 180)
    possible = (rows.hi >= rows.estimate - 180) & (rows.lo <= rows.estimate + 180)
    print("within 3 min certain/point/possible/timetable",
          certain.sum(), (error <= 180).sum(), possible.sum(), (baseline <= 180).sum())
    later = rows.groupby(["day", "group"], sort=False).agg(
        delay=("at", "median"), estimate=("estimate", "first"), n=("at", "size"))
    delta = (later.delay - later.estimate).abs()
    describe("error against later group medians", delta)
    describe("error against later medians with at least 3 passes", delta[later.n >= 3])
    print("group medians within 180s", (delta <= 180).sum(), "of", len(delta),
          "later groups with >=3 passes", (later.n >= 3).sum())


def walk(days, quarantine):
    history, trials = [], {k: [] for k in ["3", "5", "10", "claim"]}
    totals = dict.fromkeys(trials, 0)
    eligible = 0
    for day in days:
        data = read(day)
        seen = data[data.usable & (~data.suspect if quarantine else True)]
        print(day, "eligible", len(data), "passes", len(seen), "suspect usable", (data.usable & data.suspect).sum())
        if history:
            train = pd.concat(history, ignore_index=True)
            past = train.groupby("group", sort=False).agg(
                n=("at", "size"), days=("day", "nunique"), estimate=("at", "median"),
                lower=("lo", "median"), upper=("hi", "median"))
            past["estimate"] = (past.estimate / 60).round() * 60
            today = data.groupby("group", sort=False).size()
            eligible += len(data)
            for name in trials:
                if name == "claim":
                    repeat = (past.n >= 10) & (past.days >= 3)
                    enough = repeat & (past.upper - past.lower <= 120)
                    print("10 passes on 3+ days before width filter", repeat.sum(),
                          "groups after filter", enough.sum())
                else:
                    enough = past.n >= int(name)
                supported = past.loc[enough, ["estimate"]]
                n = today[today.index.isin(supported.index)].sum()
                totals[name] += n
                rows = seen.join(supported, on="group", how="inner")
                trials[name].append(rows)
                print(day, name, "supported scheduled", n, "tested", len(rows))
        history.append(seen.drop(columns=["suspect", "usable"]))
    for name in trials:
        print("quarantine", quarantine, name, "supported", totals[name], "of", eligible)
        rows = pd.concat(trials[name], ignore_index=True)
        evaluate(rows)
        if name == "claim":
            print("claims of at least 3 minutes late")
            evaluate(rows[rows.estimate >= 180])
            print("claims of 6 minutes late")
            evaluate(rows[rows.estimate == 360])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    parser.add_argument("--quarantine", action="store_true")
    args = parser.parse_args()
    if args.days != sorted(set(args.days)) or len(args.days) < 2:
        parser.error("provide at least two unique days in chronological order")
    walk(args.days, args.quarantine)
