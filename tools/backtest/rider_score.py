from pathlib import Path

import numpy as np
import pandas as pd

from live_inputs import DEVELOP, TEST
from live_score import errors, lower_bound
from rider import DTYPE, OFFSETS, WIDTH

ROOT = Path("rider")


def measure(groups):
    n = np.array([len(rows) for rows in groups])
    if not n.sum():
        return {}
    totals = np.array([np.sum(abs(r["base"]) - abs(r["gps"]), dtype=float) for r in groups])
    rows = np.concatenate(groups)
    ages = rows["age"] + rows["offset"]
    summary = dict(n=len(rows), minimum=n.min(), age_min=ages.min(), age_med=np.median(ages),
                   age_max=ages.max(), gone=(rows["left"] <= 0).sum(),
                   gone_pct=100 * np.mean(rows["left"] <= 0), gain=totals.sum() / n.sum(),
                   lower=lower_bound(n, totals))
    for model in ["base", "gps"]:
        values = rows[model].astype(float)
        stats = errors(values, 0)
        for seconds in (60, 180):
            stats[f"late{seconds}"] = np.mean(values > seconds) * 100
        summary.update({model + "_" + key: value for key, value in stats.items()})
    summary["passes"] = bool(
        n.min() >= 10 and n.sum() >= 100 and summary["lower"] > 0
        and summary["gps_mae"] < summary["base_mae"]
        and summary["gps_typical"] < summary["base_typical"]
        and all(summary["gps_" + k] <= summary["base_" + k]
                for k in ("late", "late60", "late120", "late180"))
    )
    return summary


def coverage(totals, age, elapsed, limit):
    t = np.arange(WIDTH - 1)
    ages = t + np.arange(91)[:, None]
    result = {}
    for name, row in zip(("all", "boarding"), totals):
        seconds = row[1:].reshape(91, WIDTH).cumsum(axis=1)
        assert (seconds[:, -1] == 0).all() and (seconds >= 0).all()
        ok = (ages <= limit) & (t <= elapsed)
        served = (seconds[:, :-1] * ok)[:age + 1].sum()
        result[name + "_eligible"] = row[0]
        result[name + "_served"] = served
        result[name + "_pct"] = served / row[0] * 100
    return result


def generate(name, days):
    data = [np.fromfile(ROOT / str(d) / "checks.bin", dtype=DTYPE) for d in days]
    totals = sum(np.load(ROOT / str(d) / "coverage.npy") for d in days)
    scores, opportunities = [], []
    for cap in [30, 90]:
        use = [rows[rows["age"] <= cap] for rows in data]
        for offset in OFFSETS:
            groups = [r[r["offset"] == offset] for r in use]
            scores.append(dict(split=name, cap=cap, kind="offset", end=offset, **measure(groups)))
        times = [r["age"] + r["offset"] for r in use]
        previous = -1
        for limit in [*range(30, cap + 140, 30), cap + 140]:
            groups = [r[(t > previous) & (t <= limit)] for r, t in zip(use, times)]
            scores.append(dict(split=name, cap=cap, kind="age", end=limit, **measure(groups)))
            previous = limit
        for offset in OFFSETS:
            for limit in range(0, cap + offset + 1):
                opportunities.append(dict(split=name, cap=cap, offset=offset, limit=limit,
                                          **coverage(totals, cap, offset, limit)))
    return scores, opportunities


def main():
    stats, counts = [], []
    for name, days in [("develop", DEVELOP), ("test", TEST)]:
        scores, coverage_rows = generate(name, days)
        stats.extend(scores)
        counts.extend(coverage_rows)
    frame = pd.DataFrame(stats)
    frame.to_csv(ROOT / "metrics.csv", index=False, float_format="%.6f")
    totals = pd.DataFrame(counts)
    totals.to_csv(ROOT / "coverage.csv", index=False, float_format="%.5f")
    for cap in [30, 90]:
        bounds = {}
        for kind in ("offset", "age"):
            subset = frame[(frame.cap == cap) & (frame.kind == kind)]
            passed = subset.groupby("end").passes.agg(lambda x: x.eq(True).sum() == 2).cummin()
            bounds[kind] = passed.index[passed].max() if passed.any() else -1
        print("cap", cap, "passing through", bounds)
        if min(bounds.values()) < 0:
            continue
        limit = min(bounds["age"], cap + bounds["offset"])
        print(totals[(totals.cap == cap) & (totals.offset == bounds["offset"])
                     & (totals.limit == limit)].to_string(index=False))


if __name__ == "__main__":
    main()
