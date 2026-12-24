"""Reproduce the 60-date #192 model and daily publication gate offline."""

from bisect import insort
from collections import Counter, defaultdict, deque
from functools import cache
from random import Random

import numpy as np

from arrival_replay import delta


@cache
def draws(n):
    rng = Random(20261224)
    return np.array([np.bincount(rng.choices(range(n), k=n), minlength=n) for _ in range(2000)])


def eligible(days):
    if len(days) < 10:
        return False
    rows = np.array(list(reversed(days)))
    n, covered, late, late_hit, history, ir, unchanged = rows.sum(axis=0)
    if n < 500 or not late or history >= min(ir, unchanged):
        return False
    if not (0.75 <= covered / n <= 0.88 and 0.75 <= late_hit / late <= 0.88):
        return False
    size, model, estimate, same = (draws(len(days)) @ rows[:, [0, 4, 5, 6]]).T
    return np.quantile((np.minimum(estimate, same) - model) / size, 0.025) > 0


def margin(misses):
    rank = (4 * (misses.total() + 1) + 4) // 5
    for distance in sorted(misses):
        rank -= misses[distance]
        if rank <= 0:
            return distance
    return 0


class History:
    def __init__(self):
        self.samples = defaultdict(list)
        self.archive = deque()
        self.auto = Counter()
        self.recorded = Counter()
        self.by_line = defaultdict(lambda: deque(maxlen=21))
        self.misses = deque(maxlen=21)
        self.enabled = set()
        self.width = (0, 0)

    def estimate(self, train, source, target, delay):
        if self.auto[target] * 5 < self.recorded[target] * 4:
            return None
        values = self.samples.get((train, source, target))
        if not values or len(values) < 30:
            return None
        n = len(values)
        lo, mid, hi, probable, likely = (delay + values[(n * k - 1) // 100]
                                         for k in (10, 50, 90, 75, 95))
        pad = self.width[delay >= 300]
        return lo - pad, mid, hi + pad, probable, likely

    def calibrate(self, scores):
        today = [Counter(), Counter()]
        for line in np.unique(scores["line"]):
            s = scores[scores["line"] == line]
            late = s["own"] >= 300
            miss = np.maximum(s["low"] - s["actual"], s["actual"] - s["high"])
            for k, mask in enumerate((~late, late)):
                today[k].update(np.maximum(0, miss[mask] + self.width[k]).tolist())
            self.by_line[line].append((
                len(s), int((miss <= 0).sum()), int(late.sum()), int((late & (miss <= 0)).sum()),
                *(int(np.abs(s["actual"] - s[key]).sum()) for key in ("mid", "ir", "own")),
            ))
        self.misses.append(today)
        self.width = tuple(margin(sum(items, Counter())) for items in zip(*self.misses))
        self.enabled = {line for line, days in self.by_line.items() if eligible(days)}

    def advance(self, trains):
        if len(self.archive) == 60:
            old, recorded, automatic = self.archive.popleft()
            self.recorded.subtract(recorded)
            self.auto.subtract(automatic)
            for key, value in old.items():
                sample = self.samples[key]
                sample.remove(value)
                if not sample:
                    del self.samples[key]
        new, recorded, automatic = {}, Counter(), Counter()
        for train, (_, fit, seen, *_) in trains.items():
            for station, auto in seen:
                recorded[station] += 1
                automatic[station] += auto
            sources = []
            for station, source, target in fit:
                if target:
                    for code, clock, late in sources:
                        if delta(target[0], clock) > 0:
                            new.setdefault((train, code, station), target[1] - late)
                if source:
                    sources.append((station, *source))
        for key, value in new.items():
            insort(self.samples[key], value)
        self.auto.update(automatic)
        self.recorded.update(recorded)
        self.archive.append((new, recorded, automatic))
