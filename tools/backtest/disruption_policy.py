"""Post-test comparisons on frozen forecasts. No training or threshold selection."""

import argparse
import gzip
import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import numpy as np

from arrival_range import HORIZONS, date_weights
from disruption import split, table
from disruption_score import deadlines, event_count, forecast, interval
from disruption_tables import read
from disruption_warnings import notice_flags


def observed_notices(out):
    # Only first_seen and location codes (part of the alert key) survive
    # later edits reliably. Ignore text, category, last_seen and revisions.
    windows = []
    first = float("inf")
    with gzip.open(out / "rail_service_alerts.jsonl.gz") as stream:
        for record in map(json.loads, stream):
            seen = datetime.fromisoformat(record["first_seen"]).timestamp()
            first = min(first, seen)
            if record["location_codes"]:
                windows.append((seen, seen + 3600, set(record["location_codes"])))
    return first, windows


def compact(out, account):
    first, windows = observed_notices(out)
    days = {date.fromisoformat(r["date"]): r["disrupted"] for r in read(out, "days")
            if r["line"] == "all"}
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
        fields = ["date", "event", "remaining", "probable", "likely", "ir", "actual"]
        data = np.zeros(len(live), dtype=[(k, live[k].dtype) for k in fields] + [
            ("shift", "i4"), ("normal_day", "?"), ("observed", "?"), ("notice", "?"),
        ])
        for k in fields:
            data[k] = live[k]
        data["shift"] = forecast(live, *account)
        data["normal_day"] = days[day] == "False"
        data["observed"] = live["now"] >= first
        if data["observed"].any():
            data["notice"] = notice_flags(out, day, live, windows)
        chunks[period].append(data)
    return chunks


def ratios(row, dates, measures):
    _, idx = np.unique(dates, return_inverse=True)
    weights = date_weights(idx.max() + 1)
    draws = {}
    for key, (numerator, denominator) in measures.items():
        a = np.bincount(idx, numerator)
        b = np.bincount(idx, denominator)
        interval(row, key, a, b, weights)
        if key in ("downgraded_error", "normal_probably_error"):
            n = weights @ b
            draws[key] = (weights @ a) / np.where(n, n, np.nan)
    if draws:
        diff = draws["downgraded_error"] - draws["normal_probably_error"]
        if np.isfinite(diff).any() and len(weights[0]) > 1:
            row["difference_lo"], row["difference_hi"] = np.nanquantile(diff, [.025, .975])


def policies(s, meta, name, trigger, shift, tables):
    normal = s["normal_day"]
    base = dict(**meta, rule=name, predictions=len(s), fires=int(trigger.sum()),
                normal_predictions=int(normal.sum()), normal_fires=int((normal & trigger).sum()))
    ratios(base, s["date"], {"normal_rate": (normal & trigger, normal),
                             "fire_rate": (trigger, np.ones(len(s), dtype=bool))})
    for minutes, masks, late in deadlines(s, shift, False):
        promises = masks["both"]
        for band, yes in masks.items():
            lost = yes & trigger
            wrong = late & yes
            caught = lost & late
            correct = lost & ~late
            row = dict(**base, deadline=minutes, band=band, promises=int(yes.sum()),
                       all_promises=int(promises.sum()), withdrawn=int(lost.sum()),
                       wrong=int(wrong.sum()), caught=int(caught.sum()), correct_lost=int(correct.sum()),
                       events=event_count(s["event"][lost]))
            ratios(row, s["date"], {
                "share_all": (lost, promises), "share_band": (lost, yes),
                "recall": (caught, wrong), "correct_per_catch": (correct, caught),
                "withdrawn_error": (caught, lost), "remaining_error": (wrong & ~trigger, yes & ~trigger),
            })
            tables["policies"].append(row)
        if name != "trouble":
            continue
        downgrade = masks["very_likely"] & trigger
        ordinary = masks["probably"] & ~trigger
        combined = downgrade | ordinary
        row = dict(**meta, deadline=minutes, downgraded=int(downgrade.sum()),
                   wrong_downgraded=int((downgrade & late).sum()), normal_probably=int(ordinary.sum()),
                   wrong_normal_probably=int((ordinary & late).sum()))
        ratios(row, s["date"], {
            "downgraded_error": (downgrade & late, downgrade),
            "normal_probably_error": (ordinary & late, ordinary),
            "combined_probably_error": (combined & late, combined),
        })
        tables["downgrade"].append(row)


def run(out):
    model = json.loads((out / "rail-frozen.json").read_text())["models"]["ahead"]
    tables = defaultdict(list)
    for period, blocks in compact(out, model).items():
        rows = np.concatenate(blocks)
        bands = np.searchsorted([600, 1800, 3600], rows["remaining"], side="right")
        for i, horizon in enumerate((*HORIZONS, "all")):
            s = rows if horizon == "all" else rows[bands == i]
            if not len(s):
                continue
            meta = dict(split=period, horizon=horizon)
            trouble = s["event"] > 0
            policies(s, meta, "trouble", trouble, 0, tables)
            policies(s, meta, "corrected_trouble", trouble, s["shift"], tables)
            if s["observed"].any():
                observed = s[s["observed"]]
                policies(observed, meta, "notice_at_fetch", observed["notice"], 0, tables)
            for label, mask in (("normal", ~trouble), ("disrupted", trouble)):
                size = np.abs(s["shift"][mask])
                if len(size):
                    row = dict(**meta, cohort=label, predictions=len(size))
                    for minutes in (1, 3, 5):
                        moved = size > minutes * 60
                        row[f"over_{minutes}m"] = int(moved.sum())
                        ratios(row, s["date"][mask], {f"share_{minutes}m": (moved, np.ones(len(size), bool))})
                    tables["shifts"].append(row)
    for name, rows in tables.items():
        table(out / f"rail-{name}.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
