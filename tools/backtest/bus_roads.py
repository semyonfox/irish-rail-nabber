"""Directed stop pairs, hourly rollups and expanding normals for the bus study."""

import csv
import gzip
from collections import Counter, defaultdict
from datetime import date
from itertools import groupby
from math import cos, radians

import numpy as np
import pandas as pd

DEVELOP = "2026-12-13"
TEST = "2026-12-20"
END = "2026-12-24"
CITIES = {
    "Dublin": (53.35, -6.26), "Cork": (51.90, -8.47), "Galway": (53.27, -9.05),
    "Limerick": (52.66, -8.63), "Waterford": (52.26, -7.11),
}


def split(day):
    return "develop" if day <= DEVELOP else "test" if day <= TEST else "christmas"


def distance(a, b):
    lat, lon = a
    y, x = b
    return abs(complex(y - lat, (x - lon) * cos(radians((lat + y) / 2)))) * 111200


class Roads:
    def __init__(self, path):
        with gzip.open(path / "bus_stops.csv.gz", "rt", newline="") as stream:
            stops = list(csv.reader(stream))
        self.points = {k: (float(y), float(x)) for k, _, y, x in stops}
        self.names = {k: name for k, name, _, _ in stops}
        self.near = defaultdict(set)
        grid = defaultdict(list)
        for key, point in sorted(self.points.items()):
            i, j = (int(value * 1000) for value in point)
            for y in range(i - 1, i + 2):
                for x in range(j - 1, j + 2):
                    for other in grid[y, x]:
                        if distance(point, self.points[other]) <= 60:
                            self.near[key].add(other)
                            self.near[other].add(key)
            self.near[key].add(key)
            grid[i, j].append(key)
        self.index = {}
        self.members = []
        self.city = {}
        self.mapping = []

    def parallel(self, a, b, c, d):
        if c not in self.near[a] or d not in self.near[b]:
            return False
        (y, x), (v, u), (j, i), (l, k) = (self.points[p] for p in (a, b, c, d))
        return (y - v) * (j - l) + (x - u) * (i - k) * cos(radians(y)) ** 2 > 0

    def assign(self, day, a, b):
        if (a, b) in self.index:
            return self.index[a, b]
        candidates = sorted({self.index[c, d] for c in self.near[a] for d in self.near[b]
                             if (c, d) in self.index})
        for road in candidates:
            if all(self.parallel(a, b, c, d) for c, d in self.members[road]):
                break
        else:
            road = len(self.members)
            self.members.append([])
            if a in self.points:
                for city, centre in CITIES.items():
                    if distance(self.points[a], centre) <= 15000:
                        self.city[road] = city
        self.members[road].append((a, b))
        self.index[a, b] = road
        self.mapping.append((day, road, a, b, *self.points.get(a, (None, None)),
                             *self.points.get(b, (None, None))))
        return road

    def nearby(self, keys):
        return set(keys).union(*(self.near[key] for key in keys))


def days(path, end):
    last = ""
    for file in sorted((path / "seg").glob("*.csv.gz")):
        if file.name[:10] > end:
            break
        with gzip.open(file, "rt", newline="") as stream:
            for day, rows in groupby(csv.reader(stream), lambda row: row[0]):
                if day > end:
                    return
                assert last < day
                last = day
                yield day, rows


def outages(path):
    gaps = pd.read_csv(path / "bus-outages.csv")
    start = pd.to_datetime(gaps.gap_start_utc, utc=True)
    end = pd.to_datetime(gaps.gap_end_utc, utc=True)
    pad = pd.to_timedelta(2 * ((end - start).dt.total_seconds() >= 1800), unit="h")
    drop = set()
    for a, b in zip(start - pad, end + pad):
        for hour in pd.date_range(a.floor("h"), b.floor("h"), freq="h"):
            drop.add((hour.date().isoformat(), hour.hour))
    return drop


def rollup(roads, day, rows, drop, successors):
    cells = {}
    counts = defaultdict(int)
    for _, hour, a, b, n, gain, _, sq, run, sched, routes in rows:
        h = int(hour)
        counts[h] += int(n)
        assert int(run) - int(sched) == int(gain)
        if (day == "2026-11-25" and h < 12) or (day == END and h > 14):
            continue
        if (day, h) in drop:
            continue
        if routes and " " not in routes:
            successors[routes, a][b] += int(n)
        key = h, roads.assign(day, a, b)
        if key not in cells:
            cells[key] = [0, 0, 0, 0, set(), set(), set(), []]
        cell = cells[key]
        for i, v in enumerate([n, gain, sq, sched]):
            cell[i] += int(v)
        cell[4].update(routes.split())
        cell[5].add(a)
        cell[6].add(b)
        cell[7].append((routes, int(n), int(gain)))
    table = pd.DataFrame.from_records(
        [(h, r, *c[:4], *(" ".join(sorted(x)) for x in c[4:7]), c[7])
         for (h, r), c in cells.items()],
        columns="hour road n total sq scheduled routes starts ends parts".split(),
    )
    table["mean"] = table.total / table.n
    table["day"] = day
    table["split"] = split(day)
    table["city"] = table.road.map(roads.city)
    return table, counts


def add_history(frame, history):
    # one value per date, including quieter hours, never the target day
    idx = pd.MultiIndex.from_frame(frame[["hour", "road"]])
    if len(history) >= 5:
        past = pd.concat(history, axis=1).reindex(idx)
        frame["normal"] = past.median(axis=1).where(past.count(axis=1) >= 5).values
    else:
        frame["normal"] = np.nan
    history.append(pd.Series(frame["mean"].values, index=idx))
    frame["excess"] = frame["mean"] - frame.normal
    frame["eligible"] = frame.normal.notna() & (frame.n >= 3)


def add_forecasts(frame, prior_routes):
    # the route mix in the target hour is unknown at issue
    source = frame.loc[frame.hour >= 5, ["road", "hour", "routes", "mean", "eligible", "excess"]].copy()
    source["hour"] += 3
    source["flag"] = source.eligible & (source.excess >= 120)
    source = source.rename(columns={"routes": "past_routes", "mean": "any_road"})
    source = source.drop(columns="excess").rename(columns={"eligible": "supported"})
    frame = frame.merge(source, how="left", on=["hour", "road"])
    frame["flag"] = frame.flag.eq(True)
    frame["supported"] = frame.supported.eq(True)
    frame["expected_route"] = frame.road.map(prior_routes)
    same = frame.expected_route.eq(frame.past_routes) & frame.past_routes.ne("")
    frame["same_route"] = frame.any_road.where(same)
    city = frame.groupby(["hour", "city"])[["total", "n"]].sum().reset_index()
    city["city_gain"] = city.total / city.n
    city["hour"] += 3
    frame = frame.merge(city[["hour", "city", "city_gain"]], how="left", on=["hour", "city"])
    for road, routes in frame[["road", "routes"]].itertuples(index=False, name=None):
        if road not in prior_routes:
            prior_routes[road] = routes
        if routes != prior_routes[road] or " " in routes:
            prior_routes[road] = ""
    return frame


def prepare(path, end, roads):
    history = defaultdict(list)
    prior_routes = {}
    counts = []
    drop = outages(path)
    successors = defaultdict(Counter)
    for day, rows in days(path, end):
        fine = (path / f"{day}.csv.gz").exists()
        if fine:
            modes = []
            for (route, a), options in successors.items():
                top = options.most_common(2)
                if len(top) == 1 or top[0][1] > top[1][1]:
                    b = top[0][0]
                    modes.append((route, a, b, roads.index[a, b]))
            pd.DataFrame(modes, columns=["route", "a", "b", "road"]).to_csv(
                path / f"bus-next-{day}.csv", index=False)
        frame, totals = rollup(roads, day, rows, drop, successors)
        counts.extend((day, h, totals[h]) for h in range(24))
        add_history(frame, history[max(4, date.fromisoformat(day).weekday())])
        if fine:
            past = pd.concat(history[4][:-1], axis=1)
            past.median(axis=1).where(past.count(axis=1) >= 5).dropna().rename("normal").to_csv(
                path / f"bus-norms-{day}.csv")
        yield add_forecasts(frame, prior_routes)
    pd.DataFrame(counts, columns=["day", "hour", "trips"]).to_csv(path / "bus-hours.csv", index=False)
    pd.DataFrame(roads.mapping, columns="day road a b lat1 lon1 lat2 lon2".split()).to_csv(
        path / "bus-roads.csv", index=False)
