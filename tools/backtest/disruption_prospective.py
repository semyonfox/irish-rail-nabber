"""One fixed 90-day prospective check, with no fitting of candidate parameters."""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime, time
from pathlib import Path

import numpy as np

from arrival_range import HORIZONS
from arrival_replay import DUBLIN
from disruption import build, table
from disruption_days import DAY, END, FIRST, files
from disruption_score import deadlines, evaluate, event_count, sections
from disruption_tables import read
from disruption_warnings import breakdown

START = END + DAY
LAST = date(2027, 3, 24)
MODELS = {"history": ("history", 0), "ahead": ("last1", .25)}


def ahead_qualified(original):
    rows = [r for r in read(original, "fixed-warnings")
            if r["split"] in ("test", "seen") and r["horizon"] == "all" and r["deadline"] == "5"
            and r["cohort"] == "all" and r["rule"] == "ahead3"]
    if {r["split"] for r in rows} != {"test", "seen"}:
        raise ValueError("need the historic ahead3 rows in rail-fixed-warnings.csv")
    return all(r["withdrawn_per_catch"] and r["normal_rate"]
               and float(r["withdrawn_per_catch"]) <= 5 and float(r["normal_rate"]) <= .02
               for r in rows)


def live_rows(out):
    fields = ("date", "event", "remaining", "bad_day", "peak", "ir", "actual", "probable",
              "likely", "last1", "mid", "low", "high", "fresh", "paired")
    blocks = []
    for path in sorted((out / "rail-scores").glob("*.npy")):
        scores = np.load(path, allow_pickle=False)
        live = scores[scores["enabled"]]
        block = np.empty(len(live), dtype=[(k, live[k].dtype) for k in fields])
        for k in fields:
            block[k] = live[k]
        blocks.append(block)
    return np.concatenate(blocks)


def gate(s, classified, include_ahead, complete, tables):
    _, masks, late = next(row for row in deadlines(s, 0, False) if row[0] == 5)
    positive = masks["both"]
    exposed = positive & (s["event"] > 0)
    events = event_count(s["event"][exposed])
    dates = len(np.unique(s["date"][exposed]))
    normal_dates = len(np.unique(s["date"][classified & ~s["bad_day"]]))
    enough = events >= 100 and dates >= 30 and normal_dates >= 20
    report = dict(events=events, exposed_dates=dates, normal_dates=normal_dates,
                  status="interim" if not complete else "assessed" if enough else "inconclusive",
                  ahead3_qualified=include_ahead)
    if not len(s):
        return report
    for cohort, horizon, group in sections(s):
        evaluate(group, dict(split="future", cohort=cohort, horizon=horizon), MODELS, tables)
    rules = ["trouble", "ahead3"] if include_ahead else ["trouble"]
    bands = np.searchsorted([600, 1800, 3600], s["remaining"], side="right")
    for j, horizon in enumerate((*HORIZONS, "all")):
        mask = bands == j if horizon != "all" else np.ones(len(s), bool)
        if not mask.any():
            continue
        rows = s[mask]
        for rule in rules:
            minutes = 5 if rule == "trouble" else 3
            warn = rows["event"] > 0 if rule == "trouble" else rows["peak"] >= 180
            tables["warnings"].extend(breakdown(rows, "future", horizon, rule, minutes,
                                                warn, classified[mask]))
    if report["status"] != "assessed":
        return report
    for rule in rules:
        row = next(r for r in tables["warnings"] if r["rule"] == rule and r["deadline"] == 5
                   and r["cohort"] == "all" and r["horizon"] == "all")
        warning = s["event"] > 0 if rule == "trouble" else s["peak"] >= 180
        caught_dates = len(np.unique(s["date"][warning & positive & late]))
        checks = [caught_dates >= 10, row["withdrawn_per_catch_hi"] is not None
                  and row["withdrawn_per_catch_hi"] <= 5, row["recall_lo"] is not None
                  and row["recall_lo"] >= .02, row["normal_rate_hi"] is not None
                  and row["normal_rate_hi"] <= .02]
        report[rule] = dict(caught_dates=caught_dates, passed=all(checks))

    metrics = {r["cohort"]: r for r in tables["metrics"]
               if r["model"] == "ahead" and r["horizon"] == "all"}
    promises = {(r["cohort"], r["model"]): r for r in tables["promises"]
                if r["horizon"] == "all" and r["band"] == "both" and r["minutes"] == 5}
    regular = promises.get(("normal", "history"), {}).get("promises", 0)
    normal = promises.get(("normal", "ahead"), {})
    trouble = promises.get(("disrupted", "ahead"), {})
    bounds = [metrics.get(c, {}).get("saved_s_lo") for c in ("normal", "disrupted")]
    bounds.extend(row.get("rate_saved_lo") for row in (normal, trouble))
    report["quarter_passed"] = bool(
        regular and normal["promises"] >= .9 * regular and all(b is not None for b in bounds)
        and bounds[0] >= -1 and bounds[1] > 0 and bounds[2] >= -.0025 and bounds[3] > 0
    )
    report["range_passed"] = len(metrics) == 2 and all(.75 <= r["coverage"] <= .88
                                                      for r in metrics.values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--through", type=date.fromisoformat, default=LAST)
    args = parser.parse_args()
    if not START <= args.through <= LAST:
        parser.error(f"through must be {START} to {LAST}")
    if datetime.now(DUBLIN) < datetime.combine(args.through + DAY, time(4), DUBLIN):
        parser.error("last service date is not closed yet")
    original = args.root / "dis"
    include_ahead = ahead_qualified(original)
    files(args.root, FIRST, args.through + DAY)
    out = original / f"prospective-{args.through}"
    out.mkdir()
    build(args.root, args.through + DAY, prospective=out)
    known = [date.fromisoformat(r["date"]).toordinal() for r in read(out, "days")
             if r["line"] == "all" and r["disrupted"]]
    live = live_rows(out)
    tables = defaultdict(list)
    result = gate(live, np.isin(live["date"], known), include_ahead, args.through == LAST, tables)
    for name, rows in tables.items():
        table(out / f"rail-{name}.csv", rows)
    text = json.dumps(result, indent=2, allow_nan=False)
    (out / "decision.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
