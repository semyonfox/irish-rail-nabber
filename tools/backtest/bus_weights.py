"""Private development-only follow-up. Run with tools/backtest on PYTHONPATH."""

import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from bus_recent import examples, records, replay
from bus_roads import DEVELOP, Roads, outages, prepare


def fit(x, y):
    # absolute error in y - w*x is weighted absolute error in y/x
    use = x != 0
    if not use.any():
        return 0.
    ratios = y[use] / x[use]
    order = np.argsort(ratios)
    weights = np.abs(x[use][order]).cumsum()
    return float(np.clip(ratios[order[np.searchsorted(weights, weights[-1] / 2)]], 0, 1))


def evaluate(frame, model, band, hourly):
    f = frame[frame[model].notna()]
    if f.empty:
        return
    x = (f[model] - f.carry).to_numpy()
    y = (f.target - f.carry).to_numpy()
    weight = fit(x, y)
    w = np.full(len(f), weight)
    if hourly:
        for day in f.day.unique():
            held = f.day.to_numpy() == day
            w[held] = fit(x[~held], y[~held])
    for name, mask in [('all', np.ones(len(f), dtype=bool)), ('normal', ~f.flag.to_numpy()),
                       ('flag', f.flag.to_numpy())]:
        if not mask.any():
            continue
        yield dict(sample='hourly_loo' if hourly else 'fine_in_sample', model=model, age=band,
                   group=name, pairs=mask.sum(), days=f.day[mask].nunique(), weight=weight,
                   min_fold=w[mask].min(), max_fold=w[mask].max(), carry=np.abs(y[mask]).mean(),
                   raw=np.abs((y-x)[mask]).mean(), weighted=np.abs((y-w*x)[mask]).mean())


def main(path):
    roads = Roads(path)
    frames = []
    for frame in prepare(path, DEVELOP, roads):
        f = frame[(frame.hour >= 8) & frame.normal.notna()]
        frames.append(f[['day', 'flag', 'mean', 'same_route', 'any_road', 'city_gain']].copy())
    hourly = pd.concat(frames, ignore_index=True).rename(columns={'mean': 'target'})
    hourly['carry'] = 0.
    results = []
    for model in ['same_route', 'any_road', 'city_gain']:
        results.extend(evaluate(hourly, model, 'all', True))
    day = '2026-12-10'
    roads = Roads(path)
    mapping = pd.read_csv(path / 'bus-roads.csv', dtype={'a': str, 'b': str})
    for r in mapping[mapping.day < day].itertuples():
        road = roads.assign(r.day, r.a, r.b)
        assert road == r.road
    modes = pd.read_csv(path / f'bus-next-{day}.csv', dtype=str).astype({'road': int})
    lookup = {(r.route, r.a): r for r in modes.itertuples()}
    norms = pd.read_csv(path / f'bus-norms-{day}.csv').set_index(['hour', 'road']).normal.to_dict()
    changes = records(path, day, {h for d, h in outages(path) if d == day})
    sources, targets = examples(changes, lookup, roads, Counter())
    fine = pd.DataFrame(replay(day, sources, targets, roads, norms))
    # same age bands as the raw comparison, relative to newest preceding road evidence
    ages = pd.cut(fine.age, [0, 5, 15, 30, 60], labels=['0-5', '5-15', '15-30', '30-60'])
    for band, group in fine.groupby(ages.cat.add_categories('none').fillna('none'), observed=True):
        for model in ['same', 'any_route', 'other', 'city_gain', 'city_level']:
            results.extend(evaluate(group, model, band, False))
    pd.DataFrame(results).to_csv(path / 'bus-weights-develop.csv', index=False)


if __name__ == '__main__':
    main(Path(sys.argv[1]))
