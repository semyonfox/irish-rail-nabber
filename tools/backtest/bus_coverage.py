"""Count scheduled bus legs that a different operator could cover on a given day."""

import argparse
import csv
import gzip
import io
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from bus_roads import Roads

TRACKED = {
    "Bus Átha Cliath – Dublin Bus": "Dublin Bus",
    "Bus Éireann": "Bus Éireann",
    "Bus Éireann Waterford": "Bus Éireann",
    "Go-Ahead Ireland": "Go-Ahead Ireland",
}


def table(archive, name):
    with archive.open(name + ".txt") as member:
        yield from csv.DictReader(io.TextIOWrapper(member, encoding="utf-8-sig", newline=""))


def active_services(archive, day):
    key = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    services = {r["service_id"] for r in table(archive, "calendar")
                if r["start_date"] <= key <= r["end_date"] and r[weekday] == "1"}
    for row in table(archive, "calendar_dates"):
        if row["date"] == key:
            change = {"1": services.add, "2": services.discard}[row["exception_type"]]
            change(row["service_id"])
    return services


def scheduled(archive, day, patterns):
    services = active_services(archive, day)
    names = {r["agency_id"]: r["agency_name"] for r in table(archive, "agency")}
    agents = {k: TRACKED.get(name, name) for k, name in names.items()}
    buses = {3, 11, *range(200, 210), *range(700, 717), 800}
    routes = {r["route_id"]: agents[r["agency_id"]] for r in table(archive, "routes")
              if int(r["route_type"]) in buses}
    trips = {r["trip_id"]: (r["route_id"], r["shape_id"]) for r in table(archive, "trips")
             if r["service_id"] in services and r["route_id"] in routes}
    legs = Counter()
    previous = {}
    with archive.open("stop_times.txt") as stream:
        rows = csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
        header = next(rows)
        trip, seq, stop = map(header.index, ("trip_id", "stop_sequence", "stop_id"))
        for row in rows:
            tid = row[trip]
            if tid not in trips:
                continue
            sequence, b = int(row[seq]), row[stop]
            route, shape = trips[tid]
            company = routes[route]
            if company in {"Aircoach", "Citylink", "City Direct"}:
                patterns[company, route, shape, tid].append(b)
            if tid in previous:
                last, a = previous[tid]
                if sequence <= last:
                    raise ValueError(f"unordered stop times for {tid}")
                legs[company, route, a, b] += 1
            previous[tid] = sequence, b
    return legs


def overlaps(legs, roads):
    starts = defaultdict(set)
    for company, _, a, b in legs:
        if company in TRACKED.values():
            starts[a].add((company, b))
    for (company, route, a, b), n in legs.items():
        matches = [(other, c, d) for c in roads.near[a] for other, d in starts[c]
                   if other != company and roads.parallel(a, b, c, d)]
        yield company, route, a, b, n, matches


def kilometrage(archive, roads, patterns, shared, path):
    # project calls in order onto each scheduled shape, including loops
    need = {k[2] for k in patterns}
    shapes = defaultdict(list)
    with archive.open("shapes.txt") as stream:
        rows = csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
        header = next(rows)
        key, lat, lon, seq, metres = map(header.index, (
            "shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence", "shape_dist_traveled"))
        for r in rows:
            if r[key] in need:
                shapes[r[key]].append((int(r[seq]), float(r[lat]), float(r[lon]), float(r[metres])))
    counts = Counter((c, r, s, tuple(stops)) for (c, r, s, _), stops in patterns.items())
    with (path / "distance.csv").open("w", newline="") as stream:
        out = csv.writer(stream)
        out.writerow(["company", "route", "shape", "trips", "shared_trips", "km", "shared_km",
                      "max_offset_m", "legs", "shared_legs"])
        for (company, route, shape, stops), n in counts.items():
            _, y, x, metres = np.array(sorted(shapes[shape])).T
            if (np.diff(metres) < 0).any():
                raise ValueError(f"non-monotone shape distance {shape}")
            scale = np.cos(np.radians(y.mean()))
            costs = np.zeros(len(y))
            links = []
            offsets = []
            for stop in stops:
                lat, lon = roads.points[stop]
                err = np.hypot(y - lat, (x - lon) * scale) * 111200
                best = np.minimum.accumulate(costs)
                links.append(np.maximum.accumulate(np.where(costs == best, np.arange(len(y)), 0)))
                costs = best + err ** 2
                offsets.append(err)
            i = int(costs.argmin())
            points = []
            for link in reversed(links):
                points.append(i)
                i = link[i]
            points.reverse()
            distance = np.diff(metres[points]) * n / 1000
            ok = [(company, route, a, b) in shared for a, b in zip(stops, stops[1:])]
            worst = max(v[i] for v, i in zip(offsets, points))
            out.writerow([company, route, shape, n, n * any(ok), distance.sum(), distance[ok].sum(),
                          worst, n * len(ok), n * sum(ok)])


def coverage(archive, day, path):
    with gzip.open(path / "bus_stops.csv.gz", "wt", newline="") as stream:
        output = csv.writer(stream)
        for row in table(archive, "stops"):
            output.writerow([row[k] for k in ("stop_id", "stop_name", "stop_lat", "stop_lon")])
    roads = Roads(path)
    groups = defaultdict(list)
    patterns = defaultdict(list)
    shared = set()
    with (path / "matches.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["company", "route", "a", "b", "legs", "other", "c", "d"])
        for company, route, a, b, n, matches in overlaps(scheduled(archive, day, patterns), roads):
            if matches:
                shared.add((company, route, a, b))
            for other, c, d in sorted(matches):
                writer.writerow([company, route, a, b, n, other, c, d])
            groups[company].append((route, a, b, n, bool(matches)))
    kilometrage(archive, roads, patterns, shared, path)
    with (path / "coverage.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["company", "routes", "shared_routes", "pairs", "shared_pairs",
                         "legs", "shared_legs", "fraction"])
        for company, rows in sorted(groups.items()):
            fields = []
            for part in (rows, [r for r in rows if r[-1]]):
                fields.append((len({r[0] for r in part}), len({r[1:3] for r in part}),
                               sum(r[3] for r in part)))
            writer.writerow([company, *(i for pair in zip(*fields) for i in pair),
                             fields[1][2] / fields[0][2]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("date", type=date.fromisoformat)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    with ZipFile(args.archive) as source:
        coverage(source, args.date, args.output)
