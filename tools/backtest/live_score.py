from functools import lru_cache
from itertools import combinations_with_replacement
from math import factorial, prod

import numpy as np
import pandas as pd

from live_replay import CARRIED, NONE

CELL = ["source", "band"]
COMPANY = CELL + ["company"]
ROUTE = COMPANY + ["route"]
METHODS = ["schedule", "base", "A", "B"]


@lru_cache
def weights(n):
    rows = np.array([np.bincount(v, minlength=n) for v in combinations_with_replacement(range(n), n)])
    freq = [factorial(n) // prod(map(factorial, row)) for row in rows]
    return rows, np.asarray(freq)


def lower_bound(count, gain):
    rows, freq = weights(len(count))
    if min(count) == 0:
        return np.nan
    boot = (rows @ gain) / (rows @ count)
    order = np.argsort(boot)
    return boot[order[np.searchsorted(freq[order].cumsum(), freq.sum() * 0.025)]]


def errors(eta, actual):
    e = eta - actual
    absolute = abs(e)
    return dict(mae=absolute.mean(), typical=np.median(absolute),
                early=np.maximum(-e, 0).mean(), late=np.maximum(e, 0).mean(),
                early120=(e < -120).mean() * 100, late120=(e > 120).mean() * 100)


def compare(block, methods, dates, truth="at", detail=False):
    actual = block[truth].to_numpy(dtype=float)
    days = dates.get_indexer(block.day)
    count = np.bincount(days, minlength=len(dates))
    baseline = block.base.to_numpy(dtype=float)
    base = errors(baseline, actual)
    base_err = abs(baseline - actual)
    for model in methods:
        eta = block[model].to_numpy(dtype=float)
        row = errors(eta, actual)
        gain = base_err - abs(eta - actual)
        total = np.bincount(days, weights=gain, minlength=len(dates))
        lower = lower_bound(count, total)
        ok = (count.min() >= 10 and len(block) >= 100 and lower > 0
              and row["mae"] < base["mae"] and row["typical"] < base["typical"]
              and row["late"] <= base["late"] and row["late120"] <= base["late120"])
        row.update(model=model, n=len(block), min_day=count.min(), gain=gain.mean(),
                   lower=lower, passes=bool(ok), improved=(gain > 0).mean() * 100)
        if detail:
            lo, hi = block.lo.to_numpy(), block.hi.to_numpy()
            left, right = abs(eta - lo), abs(eta - hi)
            worst = np.maximum(left, right)
            best = np.maximum(np.maximum(lo - eta, eta - hi), 0)
            first, last = abs(baseline - lo) - left, abs(baseline - hi) - right
            row.update(left=left.mean(), right=right.mean(), best=best.mean(), worst=worst.mean(),
                       best_med=np.median(best), worst_med=np.median(worst),
                       gain_min=np.minimum(first, last).mean(), gain_max=np.maximum(first, last).mean(),
                       gone=(actual <= -block.ahead.to_numpy()).sum(),
                       certain=(hi <= -block.ahead.to_numpy()).sum(),
                       possible=(lo <= -block.ahead.to_numpy()).sum())
        yield row


def scores(data, dates, group=CELL, models=METHODS, truth="at", detail=False):
    rows = []
    for key, idx in data.groupby(group, observed=True).indices.items():
        fields = dict(zip(group, key if isinstance(key, tuple) else (key,)))
        block = data.take(idx)
        for row in compare(block, models, dates, truth, detail):
            rows.append({**fields, **row})
    return pd.DataFrame(rows)


def eligible(data):
    return data[(data.source == CARRIED) | ((data.source == NONE) & (data.band < 5))]


def shortlist(data, dates):
    companies = scores(eligible(data), dates, COMPANY, ["A", "B"])
    best = companies[companies.passes].sort_values("mae").drop_duplicates(COMPANY)
    return best[COMPANY + ["model"]]


def choose(data, choices, group):
    if choices.empty:
        return data.iloc[:0].assign(selected=0.)
    place = group[-1]
    codes = data[place].cat
    lookup = np.zeros((4, 7, len(codes.categories)), dtype=np.int8)
    for row in choices.itertuples():
        index = codes.categories.get_indexer([getattr(row, place)])[0]
        if index >= 0:
            lookup[row.source, row.band, index] = 1 if row.model == "A" else 2
    selected = lookup[data.source, data.band, codes.codes]
    matched = data[selected != 0].copy()
    matched["selected"] = np.where(selected[selected != 0] == 1, matched.A, matched.B)
    return matched


def routes(data, choices, dates):
    selected = choose(data, choices, COMPANY)
    if selected.empty:
        return pd.DataFrame(columns=ROUTE + ["model", "gain", "n"])
    rows = scores(selected, dates, ROUTE, ["selected"])
    return rows[rows.passes].drop(columns="model").merge(choices, on=COMPANY)
