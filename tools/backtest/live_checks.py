import ast
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from live_fit import forecasts, inputs
from live_inputs import DEVELOP, TEST, TRAIN
from live_score import COMPANY, ROUTE, choose


def sensitivity(rules, age):
    risk = []
    total = 0.
    for day in TEST:
        trials = forecasts(day)
        selected = choose(trials[trials.age <= age], rules, ROUTE)
        truth = selected["at"].to_numpy(dtype=float)
        base = selected.base.to_numpy(dtype=float)
        gps = selected.selected.to_numpy(dtype=float)
        gain = abs(base - truth) - abs(gps - truth)
        total += gain.sum()
        risk.append(gain + abs(base - gps))
    impact = np.concatenate(risk)
    if not len(impact):
        return
    n = len(impact)
    worst = np.sort(impact)[::-1].cumsum()
    print("gain seconds", total, "pairs", n,
          "fewest wrong pairs to erase", np.searchsorted(worst, total) + 1)
    for pct in [1, 5, 10]:
        print("worst remaining gain at", pct, "% wrong", (total - worst[n * pct // 100 - 1]) / n)


def footprint(rules):
    routes = rules[rules.model == "B"].route.unique()
    if not len(routes):
        return
    history = TRAIN + DEVELOP + TEST[:-1]
    selected = {"hour_pair": [], "pair": [], "route_band": [], "company_band": []}
    for day in history:
        raw = inputs(day)
        names = raw["names"]
        idx = raw["route"]
        match = np.isin(names, routes)[idx]
        company = np.isin(np.char.partition(names, "/")[:, 0], [r.split("/")[0] for r in routes])[idx]
        for key, items in selected.items():
            items.append(raw[key][company if key == "company_band" else match])
    print("B routes", len(routes))
    for key, items in selected.items():
        counts = pd.Series(np.concatenate(items)).value_counts()
        print(key, "groups with 10 or more", (counts >= 10).sum())


def gates():
    policy = json.loads(Path("frozen.json").read_text())
    rules = pd.DataFrame(policy["rules"], columns=ROUTE + ["model"])
    if rules.empty:
        print("no eligible rules")
        return
    sensitivity(rules, policy["age"])
    table = pd.read_csv("test_policy.csv")
    passed = table[(table.subset == "all") & (table.model == "selected")].passes.item()
    kept = rules if passed else rules.iloc[:0]
    for key, fields in [("company", COMPANY), ("route", ROUTE)]:
        results = pd.read_csv(f"test_selected_{key}.csv", dtype={"company": str})
        winners = results[(results.model == "selected") & results.passes]
        kept = kept.merge(winners[fields], on=fields, validate="many_to_one")
    print("passing cells", len(kept), "routes", kept.route.nunique())
    print(kept.groupby(["company", "band", "model"]).size().to_string())
    footprint(kept)
    kept.to_csv("test_candidates.csv", index=False)


def coverage():
    counts = Counter()
    for line in Path("heldout.log").read_text().splitlines():
        if " matcher {" in line:
            counts.update(ast.literal_eval(line.split(" matcher ")[1]))
        if " scheduled candidates " in line:
            counts["candidates"] += int(line.split()[-3])
            counts["matched"] += int(line.split()[-1])
    print("holdout", dict(counts))


if __name__ == "__main__":
    coverage()
    gates()
