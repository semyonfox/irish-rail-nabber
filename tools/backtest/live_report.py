import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from live_fit import combined, train
from live_inputs import DEVELOP, TEST
from live_score import CELL, COMPANY, ROUTE, choose, compare, routes, scores, shortlist

CAPS = [30, 60, 90, 120, 180]
POLICY = Path("frozen.json")


def save(name, table):
    table.to_csv(name + ".csv", index=False, float_format="%.4f")


def develop(data, dates):
    if POLICY.exists():
        raise ValueError("policy already frozen")
    plans = []
    for cap in CAPS:
        subset = data if cap == 180 else data[data.age <= cap]
        companies = shortlist(subset, dates)
        keep = routes(subset, companies, dates)
        seconds = float((keep.n * keep.gain).sum())
        before = choose(subset, companies, COMPANY)
        error = abs(before.base - before["at"]) - abs(before.selected - before["at"])
        print("age", cap, "company cells", len(companies), "route cells", len(keep),
              "checks", keep.n.sum(), "seconds saved", round(seconds), "before", round(error.sum()))
        del before
        save(f"age{cap}", scores(subset, dates, models=["base", "A", "B"]))
        plans.append((seconds, error.sum(), cap, keep))
        del subset, error
    axis = 0 if any(p[0] for p in plans) else 1
    _, _, cap, keep = max(plans, key=lambda p: p[axis])
    rules = keep[ROUTE + ["model"]].sort_values(ROUTE).to_dict("records")
    POLICY.write_text(json.dumps({"age": cap, "rules": rules}, indent=2) + "\n")
    print("frozen", cap, len(rules))


def checks(data, dates, name):
    methods = ["base", "A", "B"]
    for field in ("at_forecast", "lo_forecast"):
        paired = data[data[field].notna()]
        err = abs(paired[field] - paired["at"])
        print(name, field, "count", len(paired), "mae", round(err.mean(), 2),
              "median", round(err.median(), 2), "over180", (err > 180).sum())
        save(name + "_" + field, scores(paired, dates, models=methods, truth=field))
        save(name + "_" + field + "_gps", scores(paired, dates, models=methods))
        del paired
    clean = data[data.lo > -data.ahead]
    save(name + "_future", scores(clean, dates, models=methods))
    print(name, "future bracket", len(clean))


def selected_report(data, dates, rules, name):
    selected = choose(data, rules, ROUTE)
    if selected.empty:
        print(name, "no selected checks")
        return
    methods = ["base", "selected"]
    for key, group in [("route", ROUTE), ("company", COMPANY), ("band", CELL)]:
        table = scores(selected, dates, group, methods, detail=True)
        save(name + "_selected_" + key, table)
        print(name, key, "passes", table.passes.sum(), "of", len(table) // 2)
    rows = []
    for key, truth in [
        ("all", "at"), ("future", "at"), ("last", "at_forecast"), ("lower", "lo_forecast"),
        ("last_gps", "at"), ("lower_gps", "at"),
    ]:
        if key == "all":
            subset = selected
        elif key == "future":
            subset = selected[selected.lo > -selected.ahead]
        else:
            field = "at_forecast" if key.startswith("last") else "lo_forecast"
            subset = selected[selected[field].notna()]
        if len(subset):
            for row in compare(subset, methods, dates, truth, truth == "at"):
                rows.append(dict(subset=key, **row))
    save(name + "_policy", pd.DataFrame(rows))
    by_day = selected.groupby("day").size()
    print(name, "selected per day", by_day.to_dict())


def report(test):
    name = "test" if test else "develop"
    if test and not POLICY.exists():
        raise ValueError("freeze the development choices first")
    codes = TEST if test else DEVELOP
    dates = pd.Index(codes)
    for code in codes:
        train(code)
    data = combined(codes)
    if not test:
        develop(data, dates)
    policy = json.loads(POLICY.read_text())
    rules = pd.DataFrame(policy["rules"], columns=ROUTE + ["model"])
    print(name, "before age limit", len(data))
    if policy["age"] < 180:
        data = data[data.age <= policy["age"]]
    print(name, "matched", len(data), "support", np.bincount(data.used))
    save(name + "_cells", scores(data, dates, detail=True))
    save(name + "_company", scores(data, dates, COMPANY, detail=True))
    save(name + "_sources", scores(data, dates, ["source"], detail=True))
    save(name + "_operators", scores(data, dates, ["source", "company"], detail=True))
    checks(data, dates, name)
    selected_report(data, dates, rules, name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true")
    report(parser.parse_args().test)
