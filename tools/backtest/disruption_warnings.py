"""Break down the frozen warning at the rider's stop. No selection or refitting."""

import argparse
import gzip
import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import numpy as np

from arrival_range import HORIZONS, date_weights
from disruption import split, table
from disruption_score import deadlines, event_count, interval
from disruption_tables import read


def notice_windows(out):
    # Descriptive only. Revisions and the recorded validity window are
    # retrospective. Do not feed this flag to the estimator or live rule.
    windows = []
    first = float("inf")
    with gzip.open(out / "rail_service_alerts.jsonl.gz") as stream:
        for record in map(json.loads, stream):
            seen = datetime.fromisoformat(record["first_seen"]).timestamp()
            first = min(first, seen)
            if record["category"] not in ("delay", "disruption", "works"):
                continue
            if record["revisions"] > 1 or not record["location_codes"]:
                continue
            start = max(seen, datetime.fromisoformat(record["starts_at"]).timestamp())
            end = min(seen + 3600, datetime.fromisoformat(record["ends_at"]).timestamp())
            if start < end:
                windows.append((start, end, set(record["location_codes"])))
    return first, windows


def notice_flags(out, day, scores, windows):
    flags = np.zeros(len(scores), dtype=bool)
    live = [(a, b, codes) for a, b, codes in windows
            if a <= scores["now"][-1] and b > scores["now"][0]]
    if not live:
        return flags
    trains = json.loads((out / "rail-days" / f"{day}.json").read_text())["trains"]
    # Join to the actual in-fetch stop list. Corridor codes were expanded
    # after the fact and cannot tell us which route the rider saw.
    positions = {}
    for i, row in enumerate(scores):
        key = (int(row["now"]), row["train"], row["source"], row["target"])
        positions[key] = i
    for train, data in trains.items():
        for now, _, _, source, _, _, path, targets in data[0]:
            affected = set().union(*(codes for a, b, codes in live if a <= now < b))
            if not affected:
                continue
            hit = next((order for order, code in path if code in affected), None)
            if hit is None:
                continue
            for order, target, *_ in targets:
                if order >= hit:
                    idx = positions.get((now, train.encode(), source.encode(), target.encode()))
                    if idx is not None:
                        flags[idx] = True
    return flags


def breakdown(rows, period, horizon, rule, threshold, warn, known):
    _, idx = np.unique(rows["date"], return_inverse=True)
    weights = date_weights(idx.max() + 1)
    normal = ~rows["bad_day"] & known
    base = dict(split=period, horizon=horizon, rule=rule, threshold_min=threshold,
                predictions=len(rows), fires=int(warn.sum()), normal_predictions=int(normal.sum()),
                normal_fires=int((normal & warn).sum()), unclassified=int((~known).sum()))
    interval(base, "normal_rate", np.bincount(idx, normal & warn), np.bincount(idx, normal), weights)
    for minutes, masks, late in deadlines(rows, 0, False):
        yes = masks["both"]
        for cohort, use in (("all", yes), ("disrupted", yes & (rows["event"] > 0))):
            wrong, correct = use & late, use & ~late
            caught, lost = wrong & warn, correct & warn
            record = dict(**base, deadline=minutes, cohort=cohort, wrong=int(wrong.sum()),
                          caught=int(caught.sum()), correct=int(correct.sum()), withdrawn=int(lost.sum()),
                          events=event_count(rows["event"][caught]))
            for label, top, bottom in (("recall", caught, wrong), ("cost", lost, correct),
                                       ("withdrawn_per_catch", lost, caught)):
                interval(record, label, np.bincount(idx, top), np.bincount(idx, bottom), weights)
            yield record


def run(out):
    threshold = json.loads((out / "rail-frozen.json").read_text())["threshold"]
    first, windows = notice_windows(out)
    known = {date.fromisoformat(r["date"]).toordinal() for r in read(out, "days")
             if r["line"] == "all" and r["disrupted"]}
    chunks = defaultdict(list)
    for path in sorted((out / "rail-scores").glob("*.npy")):
        day = date.fromisoformat(path.stem)
        period = split(day)
        if period not in ("develop", "test", "seen"):
            continue
        scores = np.load(path, allow_pickle=False)
        live = scores[scores["enabled"]]
        if not len(live):
            continue
        flags = np.zeros(len(live), dtype=bool)
        if live["now"][-1] >= first:
            flags = notice_flags(out, day, live, windows)
        fields = ["date", "now", "event", "bad_day", "own", "peak", "remaining",
                  "probable", "likely", "ir", "actual"]
        compact = np.empty(len(live), dtype=[(k, live[k].dtype) for k in fields] + [("notice", "?")])
        for k in fields:
            compact[k] = live[k]
        compact["notice"] = flags
        chunks[period].append(compact)
    output = []
    for period, blocks in chunks.items():
        scores = np.concatenate(blocks)
        bands = np.searchsorted([600, 1800, 3600], scores["remaining"], side="right")
        for i, horizon in enumerate((*HORIZONS, "all")):
            s = scores if horizon == "all" else scores[bands == i]
            if not len(s):
                continue
            valid = np.isin(s["date"], list(known))
            own = s["own"] >= threshold * 60
            ahead = s["peak"] >= threshold * 60
            for rule, warning in (("own", own), ("ahead", ahead), ("either", own | ahead),
                                  ("extra_ahead", ahead & ~own)):
                output.extend(breakdown(s, period, horizon, rule, threshold, warning, valid))
            covered = s["now"] >= first
            if covered.any():
                output.extend(breakdown(s[covered], period, horizon, "notice", None,
                                        s["notice"][covered], valid[covered]))
    check_totals(out, output, threshold)
    table(out / "rail-warning-horizons.csv", output)


def check_totals(out, output, threshold):
    # The unclassified Sunday is omitted only from normal-day firing rates.
    # Withdrawals over all dates must agree with the original frozen run.
    def key(row):
        return row["split"], row["rule"], int(row["deadline"]), row["cohort"]

    totals = {key(r): r for r in output if r["horizon"] == "all"}
    for period in ("develop", "test", "seen"):
        for row in read(out, f"b-{period}-warnings"):
            if int(row["minutes"]) != threshold:
                continue
            for metric in ("predictions", "fires", "wrong", "caught", "correct", "withdrawn", "events"):
                if totals[key(row)][metric] != int(row[metric]):
                    raise ValueError(f"{key(row)}: {metric} differs from the frozen run")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
