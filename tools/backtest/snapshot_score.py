import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from live_inputs import DEVELOP, TEST
from rider import DTYPE, MODES, OFFSETS, SNAPSHOT
from rider_score import ROOT, coverage, measure

BASE = Path("snapshots")


def read(code):
    rows = np.fromfile(BASE / str(code) / "checks.bin", dtype=SNAPSHOT)
    original = np.fromfile(ROOT / str(code) / "checks.bin", dtype=DTYPE)
    known = np.isfinite(rows["gps"])
    fresh = original["age"] <= 30
    for field in original.dtype.names:
        if not np.array_equal(rows[field][known], original[field][fresh]):
            raise ValueError(f"{code} forward predictions differ on {field}")
    return rows


def subset(rows, mode, group):
    forward = np.isfinite(rows["gps"])
    candidate = np.isfinite(rows[mode])
    if group == "own":
        return rows[candidate]
    if group == "joint":
        return rows[candidate & forward]
    if group == "extra":
        return rows[candidate & ~forward]
    if group == "lost":
        return rows[~candidate & forward]
    return rows[candidate | forward]


def evaluate(data, mode, group):
    pairs = [subset(rows, mode, group) for rows in data]
    if group in ("own", "extra"):
        if mode != "gps":
            for rows in pairs:
                rows["gps"] = rows[mode]
    elif group in ("joint", "union"):
        for rows in pairs:
            baseline = rows["base"].copy()
            rows["base"] = np.where(np.isfinite(rows["gps"]), rows["gps"], baseline)
            rows["gps"] = np.where(np.isfinite(rows[mode]), rows[mode], baseline)
    return measure(pairs)


def compare(split, days):
    data = [read(d) for d in days]
    counts = Counter()
    for d in days:
        counts.update(json.loads((BASE / str(d) / "positions.json").read_text()))
    print(split, "positions", dict(counts))
    totals = sum(np.load(BASE / str(d) / "coverage.npy") for d in days)
    opportunities = []
    for mode, seconds in zip(MODES, totals):
        row = coverage(seconds, 30, 140, 170)
        print(split, mode, row)
        opportunities.append(dict(split=split, mode=mode, **row))
    scores = []
    for offset in OFFSETS:
        part = [r[r["offset"] == offset] for r in data]
        for mode in MODES:
            groups = ["own"] if mode == "gps" else ["own", "joint", "lost", "extra", "union"]
            for group in groups:
                row = evaluate(part, mode, group)
                if row:
                    scores.append(dict(split=split, mode=mode, offset=offset, group=group, **row))
    return scores, opportunities, dict(split=split, **counts)


if __name__ == "__main__":
    splits = [compare("develop", DEVELOP), compare("test", TEST)]
    for name, a, b in zip(("metrics", "coverage", "positions"), *splits):
        rows = [a, b] if name == "positions" else a + b
        pd.DataFrame(rows).to_csv(BASE / f"{name}.csv", index=False, float_format="%.6f")
