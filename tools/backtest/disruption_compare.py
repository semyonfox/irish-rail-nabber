"""Fixed warning comparisons and train-weighted checks on saved LIVE predictions."""

import argparse
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np

from arrival_range import HORIZONS, date_weights
from disruption import split, table
from disruption_score import deadlines, interval
from disruption_tables import read
from disruption_warnings import breakdown


def train_totals(s):
    # Within each date, a train contributes its fraction wrong once per
    # event and horizon. Zero denotes the unexposed part of that service.
    _, masks, late = next(row for row in deadlines(s, 0, False) if row[0] == 5)
    yes = masks["both"]
    _, trains = np.unique(s["train"], return_inverse=True)
    keys = s["event"].astype(np.int64) * (trains.max() + 1) + trains
    bands = np.searchsorted([600, 1800, 3600], s["remaining"], side="right")
    totals = np.zeros((2, len(HORIZONS), 4))
    for b in range(len(HORIZONS)):
        for trouble in (0, 1):
            use = yes & (bands == b) & ((s["event"] > 0) == trouble)
            _, idx, n = np.unique(keys[use], return_inverse=True, return_counts=True)
            errors = np.bincount(idx, late[use])
            totals[trouble, b] = len(idx), errors.sum(), len(n), (errors / n).sum()
    return totals


def standardised(normal, mix):
    # Recompute exposure weights within every date bootstrap sample.
    base = normal[..., 0]
    target = mix[..., 0]
    with np.errstate(divide="ignore", invalid="ignore"):
        rates = np.where(target == 0, 0, normal[..., 1] / base)
        return (rates * target).sum(axis=-1) / target.sum(axis=-1)


def train_summary(period, daily):
    a = np.array(daily)
    weights = date_weights(len(a))
    for label, offset in (("promise", 0), ("train_event_horizon", 2)):
        x = a[..., offset:offset+2]
        for j, horizon in enumerate((*HORIZONS, "all")):
            band = x.sum(axis=2) if horizon == "all" else x[:, :, j]
            row = dict(split=period, unit=label, horizon=horizon)
            for i, group in enumerate(("normal", "trouble")):
                n, wrong = band[:, i].T
                row[group + "_units"] = int(n.sum())
                row[group + "_wrong"] = wrong.sum()
                interval(row, group, wrong, n, weights)
            if horizon == "all":
                row["matched_normal"] = standardised(*x.sum(axis=0))
                samples = np.einsum("ij,jklm->iklm", weights, x)
                rates = standardised(samples[:, 0], samples[:, 1])
                valid = np.isfinite(rates)
                if valid.any():
                    row["matched_lo"], row["matched_hi"] = np.quantile(rates[valid], [.025, .975])
            yield row


def compare(s, period, known):
    bands = np.searchsorted([600, 1800, 3600], s["remaining"], side="right")
    for j, horizon in enumerate((*HORIZONS, "all")):
        rows = s if horizon == "all" else s[bands == j]
        if not len(rows):
            continue
        classified = np.isin(rows["date"], list(known))
        trouble = rows["event"] > 0
        ahead = rows["peak"] >= 180
        for rule, minutes, warn in (
            ("trouble", 5, trouble), ("ahead3", 3, ahead), ("ahead5", 5, rows["peak"] >= 300),
            ("trouble_or_ahead3", None, trouble | ahead),
        ):
            yield from breakdown(rows, period, horizon, rule, minutes, warn, classified)


def run(out):
    known = {date.fromisoformat(r["date"]).toordinal() for r in read(out, "days")
             if r["line"] == "all" and r["disrupted"]}
    chunks, totals = defaultdict(list), defaultdict(list)
    for path in sorted((out / "rail-scores").glob("*.npy")):
        period = split(date.fromisoformat(path.stem))
        if period not in ("develop", "test", "seen"):
            continue
        rows = np.load(path, allow_pickle=False)
        live = rows[rows["enabled"]]
        if not len(live):
            continue
        totals[period].append(train_totals(live))
        fields = ["date", "event", "remaining", "bad_day", "peak", "ir", "actual", "probable", "likely"]
        block = np.empty(len(live), dtype=[(k, live[k].dtype) for k in fields])
        for k in fields:
            block[k] = live[k]
        chunks[period].append(block)
    table(out / "rail-train-weight.csv", [row for p, days in totals.items() for row in train_summary(p, days)])
    results = []
    for period, blocks in chunks.items():
        results.extend(compare(np.concatenate(blocks), period, known))
    table(out / "rail-fixed-warnings.csv", results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
