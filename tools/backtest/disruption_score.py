"""Score all and published ranges. Resample whole service dates in paired comparisons."""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import numpy as np

from arrival_range import HORIZONS, date_weights
from arrival_replay import DUBLIN
from disruption import split, table

THRESHOLDS = (3, 5, 10, 15, 20)
FAMILIES = {"ahead": ["last1", "last2", "last3"], "area": ["line_now", "network"],
            "turn": ["incoming"]}


def forecast(s, key, factor):
    if key == "history":
        return np.zeros(len(s), dtype=int)
    if key == "irish_rail":
        return s["ir"] - s["mid"]
    return np.rint(np.clip(s[key], -600, 600) * factor).astype(int)


def ratio(num, denom):
    return num / denom if denom else None


def interval(out, prefix, values, denominators, weights):
    out[prefix] = ratio(values.sum(), denominators.sum())
    counts = weights @ denominators
    valid = counts > 0
    bounds = (None, None)
    if (denominators > 0).sum() > 1:
        bounds = np.quantile((weights @ values)[valid] / counts[valid], [0.025, 0.975])
    out[prefix + "_lo"], out[prefix + "_hi"] = bounds


def middle(errors, index, weights):
    # Bound the CDF grid by searching only around the median.
    values, inverse = np.unique(errors, return_inverse=True)
    hist = np.zeros((weights.shape[1], len(values)), dtype=int)
    np.add.at(hist, (index, inverse), 1)
    cdf = hist.cumsum(axis=1)
    n = weights @ cdf[:, -1]
    result = np.zeros(len(n))
    for k in (0, 1):
        left = np.zeros(len(n), dtype=int)
        right = np.full(len(n), len(values)-1)
        while (left < right).any():
            pivot = (left + right) // 2
            less = np.einsum("ij,ji->i", weights, cdf[:, pivot]) <= (n-k)//2
            left = np.where(less, pivot+1, left)
            right = np.where(less, right, pivot)
        result += values[left] / 2
    return np.quantile(result, [0.025, 0.975])


def cohorts(s):
    for name, mask in (("normal", s["event"] == 0), ("disrupted", s["event"] != 0)):
        if mask.any():
            yield name, s[mask]


def tune(s, out):
    candidates = []
    selected = {}
    for family, keys in FAMILIES.items():
        options = []
        for key in keys:
            for factor in (.125, .25, .5):
                row = dict(family=family, feature=key, factor=factor)
                shift = forecast(s, key, factor)
                benefit = np.abs(s["actual"] - s["mid"]) - np.abs(s["actual"] - s["mid"] - shift)
                for name, mask in (("normal", s["event"] == 0), ("disrupted", s["event"] != 0)):
                    row[name] = benefit[mask].mean() if mask.any() else 0
                    row[name + "_changed"] = int(np.count_nonzero(shift[mask]))
                candidates.append(row)
                options.append((min(row["normal"], 0) + row["disrupted"], row["normal"], key, factor))
        _, _, key, factor = max(options)
        selected[family] = [key, factor]
    table(out / "rail-tuning.csv", candidates)
    return selected


def deadlines(s, shift, ir):
    for minutes in (0, 5, 10):
        deadline = s["ir"] + 60 * minutes
        valid = (deadline <= 21600) & (s["remaining"] + deadline > 0)
        if ir:
            masks = {"point": valid}
        else:
            yes = valid & (s["probable"] + shift <= deadline)
            very = s["likely"] + shift <= deadline
            masks = {"both": yes, "probably": yes & ~very, "very_likely": yes & very}
        yield minutes, masks, s["actual"] > deadline


def event_count(ids):
    return int(np.count_nonzero(np.bincount(ids)[1:]))


def evaluate(s, meta, models, tables):
    dates, idx, n = np.unique(s["date"], return_inverse=True, return_counts=True)
    weights = date_weights(len(dates))
    base_error = np.abs(s["mid"] - s["actual"])
    events = event_count(s["event"])
    for model, (key, factor) in models.items():
        shift = forecast(s, key, factor)
        error = np.abs(s["mid"] + shift - s["actual"])
        row = dict(**meta, model=model, dates=len(dates), events=events, predictions=len(s),
                   stale=int((~s["fresh"]).sum()), matched=int(s["paired"].sum()),
                   changed=int(np.count_nonzero(shift)), median_s=np.median(error))
        if len(dates) > 1:
            row["median_s_lo"], row["median_s_hi"] = middle(error, idx, weights)
        for label, x in (("mae_s", error), ("saved_s", base_error - error)):
            interval(row, label, np.bincount(idx, x), n, weights)
        ir = key == "irish_rail"
        if not ir:
            hit = (s["low"] + shift <= s["actual"]) & (s["actual"] <= s["high"] + shift)
            interval(row, "coverage", np.bincount(idx, hit), n, weights)
        tables["metrics"].append(row)
        for minutes, masks, late in deadlines(s, shift, ir):
            for band, promise in masks.items():
                p = dict(**meta, model=model, minutes=minutes, band=band, promises=int(promise.sum()),
                         wrong=int((promise & late).sum()), events=event_count(s["event"][promise]))
                interval(p, "rate", np.bincount(idx, promise & late), np.bincount(idx, promise), weights)
                if band == "both" and key != "history":
                    deadline = s["ir"] + 60 * minutes
                    base = ((s["probable"] <= deadline) & (deadline <= 21600)
                            & (s["remaining"] + deadline > 0))
                    p["withdrawn_wrong"] = int((base & ~promise & late).sum())
                    p["withdrawn_correct"] = int((base & ~promise & ~late).sum())
                    p["added_wrong"] = int((~base & promise & late).sum())
                    p["added_correct"] = int((~base & promise & ~late).sum())
                    old = weights @ np.bincount(idx, base)
                    new = weights @ np.bincount(idx, promise)
                    ok = (old > 0) & (new > 0)
                    if ok.any() and len(dates) > 1:
                        diff = ((weights @ np.bincount(idx, base & late))[ok] / old[ok]
                                - (weights @ np.bincount(idx, promise & late))[ok] / new[ok])
                        p["rate_saved_lo"], p["rate_saved_hi"] = np.quantile(diff, [.025, .975])
                tables["promises"].append(p)


def warnings(s, period, tables, thresholds):
    days, idx = np.unique(s["date"], return_inverse=True)
    weights = date_weights(len(days))
    for rule, signal in (("own", s["own"]), ("ahead", s["peak"]), ("either", np.maximum(s["own"], s["peak"]))):
        for threshold in thresholds:
            warn = signal >= threshold * 60
            normal = ~s["bad_day"]
            record = dict(split=period, rule=rule, minutes=threshold, predictions=len(s), fires=int(warn.sum()),
                          normal_predictions=int(normal.sum()), normal_fires=int((normal & warn).sum()),
                          normal_days=len(np.unique(s["date"][normal])),
                          normal_days_fired=len(np.unique(s["date"][normal & warn])))
            interval(record, "normal_rate", np.bincount(idx, normal & warn), np.bincount(idx, normal), weights)
            for minutes, masks, late in deadlines(s, 0, False):
                yes = masks["both"]
                for cohort, use in (("all", yes), ("disrupted", yes & (s["event"] > 0))):
                    wrong, correct = use & late, use & ~late
                    row = dict(**record, deadline=minutes, cohort=cohort, wrong=int(wrong.sum()),
                               caught=int((wrong & warn).sum()), correct=int(correct.sum()),
                               withdrawn=int((correct & warn).sum()),
                               events=event_count(s["event"][wrong & warn]))
                    for key, mask in (("recall", wrong), ("cost", correct)):
                        interval(row, key, np.bincount(idx, warn & mask), np.bincount(idx, mask), weights)
                    tables["warnings"].append(row)


def examples(s):
    def clock(t):
        return datetime.fromtimestamp(int(t), DUBLIN).strftime("%H:%M:%S")
    for day in np.unique(s["date"]):
        day_rows = s[(s["date"] == day) & s["bad_day"] & (s["event"] > 0)]
        valid = day_rows[(day_rows["likely"] <= day_rows["ir"] + 300)
                         & (day_rows["actual"] > day_rows["ir"] + 300)
                         & day_rows["fresh"] & (day_rows["actual"] == day_rows["first"])
                         & (day_rows["remaining"] + day_rows["ir"] > 0)]
        if len(valid):
            q = valid[np.argmax(valid["actual"] - valid["ir"])]
            scheduled = q["now"] + q["remaining"]
            yield dict(date=date.fromordinal(int(day)), event=q["event"], train=q["train"].decode(),
                       source=q["source"].decode(), station=q["target"].decode(), fetch=clock(q["now"]),
                       history=clock(scheduled+q["mid"]), ir=clock(scheduled+q["ir"]),
                       actual=clock(scheduled+q["actual"]), ahead_s=q["peak"], own_s=q["own"])


def sections(rows):
    for cohort, group in cohorts(rows):
        yield cohort, "all", group
        horizons = np.searchsorted([600, 1800, 3600], group["remaining"], side="right")
        for i, horizon in enumerate(HORIZONS):
            if (horizons == i).any():
                yield cohort, horizon, group[horizons == i]


def run(out, period, part):
    chunks = []
    for path in sorted((out / "rail-scores").glob("*.npy")):
        day = date.fromisoformat(path.stem)
        if split(day) == period:
            chunks.append(np.load(path, allow_pickle=False))
    scores = np.concatenate(chunks)
    del chunks
    live = scores[scores["enabled"]]
    if not len(live):
        raise ValueError("no publishable forecasts")
    frozen = out / "rail-frozen.json"
    tables = defaultdict(list)
    baseline = {"history": ("history", 0), "irish_rail": ("irish_rail", 0)}
    if part == "a":
        chosen = baseline
    elif period == "develop":
        chosen = tune(live, out)
        thresholds = THRESHOLDS
    else:
        config = json.loads(frozen.read_text())
        chosen = config["models"]
        thresholds = [config["threshold"]]
    for scope in (("published", "ungated", "first_report") if part == "a" else ("published", "first_report")):
        if scope == "ungated":
            rows = scores
        elif scope == "first_report":
            rows = live[live["fresh"] & (live["first"] != -99999)]
            rows["actual"] = rows["first"]
        else:
            rows = live
        for cohort, horizon, group in sections(rows):
            meta = dict(split=period, scope=scope, cohort=cohort, horizon=horizon)
            evaluate(group, meta, chosen, tables)
    if part == "b":
        warnings(live, period, tables, thresholds)
        if period == "develop":
            allowed = [r["minutes"] for r in tables["warnings"]
                       if r["rule"] == "either" and r["normal_rate"] <= .05]
            threshold = min(allowed, default=max(THRESHOLDS))
            frozen.write_text(json.dumps(dict(models=chosen, threshold=threshold), indent=2) + "\n")
    elif period == "test":
        tables["examples"] = list(examples(live))
    for name, rows in tables.items():
        table(out / f"rail-{part}-{period}-{name}.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("period", choices=("develop", "test", "seen", "future"))
    parser.add_argument("part", choices=("a", "b"))
    args = parser.parse_args()
    run(args.out, args.period, args.part)
