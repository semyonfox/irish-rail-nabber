from bisect import bisect_left
from math import cos, isfinite, radians

import numpy as np

MARGIN = 600
RADIUS = 150
NOISE = 30


def expand(counts):
    indexes = np.repeat(np.arange(len(counts)), counts)
    offsets = np.arange(len(indexes)) - (counts.cumsum() - counts)[indexes]
    return indexes, offsets


class Line:
    def __init__(self, path):
        self.origin = path[0]
        self.scale = np.array([111200, 111200 * cos(radians(path[:, 0].mean()))])
        points = self.metres(path)
        delta = np.diff(points)
        keep = abs(delta) > 0.01
        self.a = points[:-1][keep]
        self.d = delta[keep]
        self.seg = abs(self.d)
        self.start = self.seg.cumsum() - self.seg
        self.length = self.seg.sum()
        cells = np.floor((path - self.origin) * self.scale / RADIUS).astype(np.int64)
        low = np.minimum(cells[:-1], cells[1:])[keep] - 1
        size = abs(np.diff(cells, axis=0)[keep]) + 3
        idx, pos = expand(size.prod(axis=1))
        x = low[idx, 0] + pos // size[idx, 1]
        y = low[idx, 1] + pos % size[idx, 1]
        code = x * 100000 + y
        order = np.argsort(code)
        self.code, self.segments = code[order], idx[order]

    def metres(self, coords):
        v = (coords - self.origin) * self.scale
        return v[:, 0] + 1j * v[:, 1]

    def choices(self, coords):
        points = self.metres(coords)
        codes = np.floor(points.real / RADIUS) * 100000 + np.floor(points.imag / RADIUS)
        first = self.code.searchsorted(codes)
        i, off = expand(self.code.searchsorted(codes, side="right") - first)
        j = self.segments[first[i] + off]
        v = points[i] - self.a[j]
        t = np.clip((v / self.d[j]).real, 0, 1)
        error = abs(v - self.d[j] * t)
        best = np.full(len(points), np.inf)
        np.minimum.at(best, i, error)
        ok = (error <= RADIUS) & (error <= best[i] + 20)
        options = [()] * len(coords)
        if ok.any():
            distance = self.start[j] + self.seg[j] * t
            i, error, distance = i[ok], error[ok], distance[ok]
            order = np.lexsort((distance, i))
            i, error, distance = i[order], error[order], distance[order]
            split = np.r_[True, (np.diff(i) != 0) | (np.diff(distance) > 75)]
            groups = np.cumsum(split)
            rank = np.lexsort((error, groups))
            keep = rank[np.r_[True, np.diff(groups[rank]) != 0]]
            for k, s in zip(i[keep].tolist(), distance[keep].tolist()):
                options[k] += (s,)
        return options


def ordered(options, noise):
    if all(len(x) <= 1 for x in options):
        return [v[0] if v else np.nan for v in options]
    earliest = []
    floor = -np.inf
    for v in options:
        candidates = [s for s in v if s >= floor - noise]
        if candidates:
            floor = max(floor, candidates[0])
        else:
            floor = -np.inf
        earliest.append(candidates)
    ceiling = np.inf
    result = []
    for v in reversed(earliest):
        valid = [s for s in v if s <= ceiling + noise]
        ceiling = min(ceiling, valid[-1]) if valid else np.inf
        result.append(valid[0] if len(valid) == 1 else np.nan)
    return result[::-1]


def locate_stops(line, coords):
    distance = ordered(line.choices(coords), 0)
    for i, d in enumerate(distance):
        if not isfinite(d):
            continue
        if any(x >= d for x in distance[:i]) or any(x <= d for x in distance[i + 1:]):
            distance[i] = np.nan
    return distance


def trajectory(options, times, stats):
    points = ordered(options, NOISE)
    high = -np.inf
    for k, d in enumerate(points):
        if not isfinite(d):
            stats["ambiguous" if options[k] else "off_shape_or_null"] += 1
            continue
        if d < high - NOISE:
            stats["backwards"] += 1
            points[k] = np.nan
            continue
        if k and isfinite(points[k - 1]) and d - high > 35 * (times[k] - times[k - 1]):
            stats["jump"] += 1
            points[k] = np.nan
            continue
        high = max(high, d)
        points[k] = high
    return points


def crossings(stops, times, positions):
    valid = sorted((s, i) for i, s in enumerate(stops) if isfinite(s))
    result = {}
    for k in range(1, len(times)):
        a, b = positions[k - 1], positions[k]
        if not b - a >= NOISE:
            continue
        left, right = times[k - 1], times[k]
        if not 0 < right - left <= 300 or b - a > 35 * (right - left):
            continue
        start = bisect_left(valid, (a, np.inf))
        end = bisect_left(valid, (b, np.inf))
        for distance, i in valid[start:end]:
            when = left + (right - left) * (distance - a) / (b - a)
            result[i] = (left, when, right) if i not in result else None
    return {i: event for i, event in result.items() if event is not None}
