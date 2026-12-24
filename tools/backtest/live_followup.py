import json
from pathlib import Path

import numpy as np
import pandas as pd

from bus_agreement import CALL, changes, latest
from live_fit import combined, folder, inputs
from live_inputs import DEVELOP, TEST, day
from live_replay import CARRIED
from live_score import COMPANY, ROUTE, choose, compare, scores


def timings(code):
    root = folder(code)
    trips = pd.read_csv(root / "trips.csv", dtype=str, na_filter=False).set_index("trip_id")
    route = trips.agency_id.replace("03C", "3") + "/" + trips.route_short_name
    cols = CALL + ["arrival", "departure", "lo", "at", "hi", "usable", "suspect"]
    types = {"trip_id": str, "stop_id": str}
    table = pd.read_csv(root / "interior.csv", usecols=cols, dtype=types)
    suspect = table.loc[table.suspect, "trip_id"].unique()
    label = table[table.usable & ~table.suspect].copy()
    label["route"] = label.trip_id.map(route)
    fields = ["route", "lo", "at", "hi"]
    for field in fields[1:]:
        label[field] = (label[field] - label.arrival).astype("float32")
    diff = label.departure != label.arrival
    if (label.duplicated(fields, keep=False) & diff).any():
        raise ValueError("ambiguous timing point")
    raw = inputs(code)
    left = pd.DataFrame({k: raw[k] for k in fields[1:]})
    left["route"] = raw["names"][raw["route"]]
    flag = left.merge(label.loc[diff, fields].assign(timed=True), how="left", on=fields,
                      validate="many_to_one", sort=False).timed.notna().to_numpy()
    np.save(root / "timed.npy", flag)
    del left, table, label
    calls = pd.read_csv(root / "calls.csv", dtype=types)
    calls = calls[~calls.kind.isin(["first", "last"]) & (calls.departure > calls.arrival)].copy()
    valid = (calls.hi - calls.lo <= 180) & ~calls.trip_id.isin(suspect)
    valid &= (calls.hi >= calls.arrival - 3600) & ~(calls.thin_hi < calls.lo) & ~(calls.thin_lo > calls.hi)
    _, blocked, _ = latest(calls[valid], changes(root, day(code)), "lo")
    calls["eligible"] = valid
    calls.loc[blocked.index[blocked], "eligible"] = False
    calls["company"] = calls.trip_id.map(trips.agency_id).replace("03C", "3")
    calls["band"] = np.where(calls.departure - calls.arrival < 60, "30s", "60s+")
    for field in ["lo", "at", "hi"]:
        calls[field] = (calls[field] < calls.departure) & calls.eligible
    calls["scheduled"] = 1
    return calls[["band", "company", "scheduled", "eligible", "lo", "at", "hi"]]


def company_pass(split):
    rows = pd.read_csv(split + "_company.csv", dtype={"company": str})
    return rows[(rows.source == CARRIED) & (rows.model == "A") & rows.passes][COMPANY]


def summary(rows, label, subset, days, models=("base", "A")):
    for row in compare(subset, models, days):
        eta = subset[row["model"]].to_numpy()
        actual = subset["at"].to_numpy()
        for limit in [60, 120, 180]:
            row["over" + str(limit)] = (eta - actual > limit).sum()
        for since in [0, 30, 60]:
            row["gone" + str(since)] = (subset.ahead + actual <= since).sum()
        rows.append(dict(label=label, **row))


def breakdown(df, days, keys):
    rows = scores(df, days, keys, ["base", "A"])
    base = rows[rows.model == "base"].set_index(keys)
    gps = rows[rows.model == "A"].set_index(keys)
    for field in ("mae", "typical", "late", "late120"):
        gps["delta_" + field] = gps[field] - base[field]
    gps["supported"] = (gps.n >= 100) & (gps.min_day >= 10)
    gps["hurts_mean"] = gps.delta_mae > 0
    gps["hurts_median"] = gps.delta_typical > 0
    gps["hurts_safety"] = (gps.delta_late > 0) | (gps.delta_late120 > 0)
    return gps.reset_index()


def sample(codes):
    data = combined(codes)
    if codes == TEST:
        data["timed"] = np.concatenate([np.load(folder(code) / "timed.npy") for code in codes])
    return data[(data.source == CARRIED) & (data.age <= (90 if codes == DEVELOP else 30))]


def compare_lists(codes, name, rules, plain, rows):
    days = pd.Index(codes)
    data = sample(codes)
    primary = data[data.age <= 30]
    a = choose(primary, rules[rules.model == "A"], ROUTE)
    b = choose(primary, rules[rules.model == "B"], ROUTE)
    summary(rows, name + "_A171", a, days)
    summary(rows, name + "_B32", b, days, ["base", "A", "B"])
    table = breakdown(b, days, ROUTE)
    table.to_csv("post_" + name + "_B32.csv", index=False)
    if codes == TEST:
        frozen = pd.DataFrame(json.loads(Path("frozen.json").read_text())["rules"])
        for key, subset in [("A171", a), ("frozen", choose(primary, frozen, ROUTE))]:
            print(key, "timing", subset.timed.sum(), "of", len(subset))
            summary(rows, key + "_equal", subset[~subset.timed], days)
    simple = choose(primary, plain.assign(model="A"), COMPANY)
    summary(rows, name + "_simple", simple, days)
    for op, group in primary.groupby("company", observed=True):
        summary(rows, name + "_all_" + op, group, days)
    for label, group in [("simple", simple), ("all", primary)]:
        for unit, keys in [("routes", ["company", "route"]), ("bands", ROUTE)]:
            out = breakdown(group, days, keys)
            out.to_csv(f"post_{name}_{label}_{unit}.csv", index=False, float_format="%.5f")
    return table.loc[table.passes, ROUTE]


def extended(codes, name, keep, rows):
    days = pd.Index(codes)
    data = choose(sample(codes), keep, ROUTE)
    group = data[data.age <= 30]
    summary(rows, name + "_extended", group, days)
    if codes == DEVELOP:
        for age in [30, 60, 90]:
            use = data[data.age <= age]
            summary(rows, f"age{age}", use, days)
            cells = scores(use, days, ROUTE, ["A"])
            print("age", age, "route passes", cells.passes.sum())
        return
    equal = group[~group.timed].copy()
    summary(rows, name + "_extended_equal", equal, days)
    fields = []
    for method in ["base", "A"]:
        for limit in [60, 120, 180]:
            field = method + str(limit)
            equal[field] = equal[method] - equal["at"] > limit
            fields.append(field)
    for place, keys in [("route", ROUTE), ("company", COMPANY)]:
        by_place = equal.groupby(keys, observed=True)
        stats = by_place[fields].sum()
        stats["n"] = by_place.size()
        stats.to_csv("post_board_" + place + ".csv")


if __name__ == "__main__":
    points = pd.concat([timings(d) for d in TEST])
    points.groupby(["band", "company"]).sum().to_csv("post_timing.csv")
    plain = company_pass("develop").merge(company_pass("test"), on=COMPANY)
    rules = pd.read_csv("test_candidates.csv", dtype={"company": str})
    rows = []
    dev = compare_lists(DEVELOP, "develop", rules, plain, rows)
    test = compare_lists(TEST, "test", rules, plain, rows)
    also = dev.merge(test, on=ROUTE)
    keep = pd.concat([rules[rules.model == "A"], also.assign(model="A")], ignore_index=True)
    keep.sort_values(ROUTE)[["band", "route"]].to_csv("choices.csv", index=False)
    extended(DEVELOP, "develop", keep, rows)
    extended(TEST, "test", keep, rows)
    pd.DataFrame(rows).to_csv("post_summary.csv", index=False, float_format="%.6f")
