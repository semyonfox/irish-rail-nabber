"""Replay a single NTA service day from the three local, gzipped CSVs."""

import argparse
import csv
import gzip
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain, groupby, pairwise
from math import cos, radians
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo

HORIZONS = (5, 15, 30, 60)
EARLIEST_CREDIBLE_DELAY = -3600


def rows(directory, name):
    with gzip.open(directory / f"{name}.csv.gz", "rt", newline="") as stream:
        yield from csv.DictReader(stream)


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


@dataclass(frozen=True)
class Stop:
    sequence: int
    stop_id: str
    arrival: int
    departure: int
    point: complex


def point(lat, lon, scale):
    return complex(float(lon) * scale, float(lat) * 111_200)


def dot(a, b):
    return a.real * b.real + a.imag * b.imag


def passages(stops, fixes):
    """Bracket intermediate stops in the direction of travel. Reject ambiguous passes."""
    matches = defaultdict(list)
    for (start, a), (end, b) in pairwise(sorted(fixes.items())):
        distance = abs(b - a)
        if not (0 < end - start <= 240 and 30 <= distance <= 35 * (end - start)):
            continue
        for i in range(1, len(stops) - 1):
            p = stops[i].point
            if max(abs(p - a), abs(p - b)) > 1_000:
                continue
            if dot(b - a, stops[i + 1].point - stops[i - 1].point) <= 0:
                continue
            fraction = dot(p - a, b - a) / distance**2
            if 0 <= fraction < 1 and abs(a + fraction * (b - a) - p) <= 50:
                matches[i].append(start + fraction * (end - start))

    single = [(i, times[0]) for i, times in sorted(matches.items()) if len(times) == 1]
    return {
        stops[i].sequence: at
        for i, at in single
        if all((j - i) * (other - at) > 0 for j, other in single if j != i)
    }


def delay(row, event, scheduled):
    if value := row[f"{event}_time"]:
        seconds = timestamp(value) - scheduled
    elif value := row[f"{event}_delay_seconds"]:
        seconds = int(value)
    else:
        return None
    return seconds if seconds >= EARLIEST_CREDIBLE_DELAY else None


def forecast(stop, current):
    """Resolve the latest state at each sequence, then walk upstream."""
    for sequence in sorted(current, reverse=True):
        if sequence > stop.sequence:
            continue
        relationship, arrival, departure = current[sequence]
        if relationship == "SKIPPED":
            if sequence == stop.sequence:
                return "skipped", None
            continue
        if relationship != "SCHEDULED" or (arrival is None and departure is None):
            break
        if sequence == stop.sequence:
            return "reported", arrival if arrival is not None else departure
        return "carried", departure if departure is not None else arrival
    return "none", None


@dataclass
class Coverage:
    calls: Counter = field(default_factory=Counter)
    trips: dict = field(default_factory=lambda: defaultdict(set))

    def add(self, trip, source):
        self.calls[source] += 1
        self.trips[trip].add(source)

    def report(self, label):
        print(label, "trips", len(self.trips), "calls", self.calls.total())
        for sources in [{"reported"}, {"carried"}, {"reported", "carried"}]:
            trips = sum(bool(states & sources) for states in self.trips.values())
            calls = sum(self.calls[key] for key in sources)
            print(" + ".join(sorted(sources)), trips, calls)


def replay(stops, changes, start, end, ahead, coverage, errors, gps):
    missing = 0
    trip = changes[0]["trip_instance_key"]
    family = changes[0]["route_id"].split("_")[0]
    by_sequence = {s.sequence: s for s in stops}
    current = {}
    clocks = deque(sorted(
        (s.arrival - mins * 60, mins, s.sequence)
        for s in stops
        for mins in HORIZONS
        if start <= s.arrival - mins * 60 and s.arrival < end
    ))
    changes.sort(key=lambda r: timestamp(r["fetched_at"]))
    polls = groupby(changes, lambda r: timestamp(r["fetched_at"]))
    last_change = float("-inf")
    for fetched, batch in chain(polls, [(end, None)]):
        while clocks and clocks[0][0] < fetched:
            clock, mins, seq = clocks.popleft()
            stop = by_sequence[seq]
            source, estimate = forecast(stop, current)
            if clock - last_change > 180:
                source, estimate = "none", None
            if source == "skipped":
                continue
            coverage[mins].add(trip, source)
            if estimate is None or seq not in gps:
                continue
            actual = gps[seq] - stop.arrival
            for group in ("all", family, source):
                errors[mins, group].append((abs(estimate - actual), abs(actual), trip))

        if batch is None:
            break
        last_change = fetched
        for row in batch:
            stop = by_sequence[int(row["stop_sequence"])]
            if stop.stop_id != row["stop_id"]:
                raise ValueError("stop does not match timetable")
            current[stop.sequence] = (
                row["schedule_relationship"],
                delay(row, "arrival", stop.arrival),
                delay(row, "departure", stop.departure),
            )
        for stop in stops:
            if stop.arrival > fetched:
                source, estimate = forecast(stop, current)
                if source == "skipped":
                    continue
                ahead.add((trip, fetched), source)
                if source == "carried":
                    departure = stop.departure + estimate
                    missing += fetched - 300 <= departure <= fetched + 14_400
    return missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--start", default="2026-12-24T08:00:00Z")
    parser.add_argument("--end", default="2026-12-24T14:00:00Z")
    args = parser.parse_args()
    start, end = timestamp(args.start), timestamp(args.end)
    changes = defaultdict(list)
    excluded = Counter()
    versions = set()
    for row in rows(args.directory, "observations"):
        if not start <= timestamp(row["fetched_at"]) < end:
            continue
        versions.add((row["feed_version_id"], row["service_date"]))
        if row["trip_schedule_relationship"] == "SCHEDULED" and row["trip_id"]:
            changes[row["trip_instance_key"]].append(row)
        else:
            excluded[row["trip_schedule_relationship"]] += 1
    if len(versions) != 1:
        raise ValueError("expected one feed and service day")
    version, day = versions.pop()
    noon = datetime.fromisoformat(day + "T12:00").replace(tzinfo=ZoneInfo("Europe/Dublin"))
    midnight = int(noon.timestamp()) - 43_200
    print(version, day, len(changes), "scheduled trips,", excluded, "excluded rows")

    timetable = defaultdict(list)
    for row in rows(args.directory, "stop_times"):
        timetable[row["trip_id"]].append(row)
    fixes = defaultdict(dict)
    for row in rows(args.directory, "vehicles"):
        if not start <= timestamp(row["fetched_at"]) < end:
            continue
        if row["latitude"] and row["longitude"]:
            fixes[row["trip_instance_key"]][timestamp(row["source_timestamp"])] = (
                row["latitude"], row["longitude"]
            )

    missing = 0
    ahead = Coverage()
    coverage = defaultdict(Coverage)
    errors = defaultdict(list)
    passes = matched = tracked = 0
    for key, updates in changes.items():
        route = timetable[updates[0]["trip_id"]]
        scale = 111_200 * cos(radians(float(route[0]["stop_lat"])))
        stops = [
            Stop(
                int(r["stop_sequence"]),
                r["stop_id"],
                midnight + int(r["arrival_seconds"]),
                midnight + int(r["departure_seconds"]),
                point(r["stop_lat"], r["stop_lon"], scale),
            )
            for r in sorted(route, key=lambda r: int(r["stop_sequence"]))
        ]
        gps = passages(stops, {t: point(*p, scale) for t, p in fixes[key].items()})
        matched += bool(fixes[key])
        passes += len(gps)
        tracked += bool(gps)
        missing += replay(stops, updates, start, end, ahead, coverage, errors, gps)
    print(matched, "trips with fixes,", passes, "passes on", tracked, "trips")
    ahead.report("ahead at changed trip polls")
    print(missing, "carried calls inside the board time window")
    unique = defaultdict(set)
    for (trip, _), sources in ahead.trips.items():
        unique[trip].update(sources)
    print("distinct trips with calls ahead", len(unique))
    for source in ("reported", "carried"):
        print(source, sum(source in states for states in unique.values()))
    for mins in HORIZONS:
        coverage[mins].report(f"{mins} min")
    print("minutes group calls trips mean_abs_live_s mean_abs_static_s median_live_s median_static_s")
    for (mins, group), pairs in sorted(errors.items()):
        live, static, trips = zip(*pairs)
        print(mins, group, len(pairs), len(set(trips)),
              *(round(v, 1) for v in (mean(live), mean(static), median(live), median(static))))


if __name__ == "__main__":
    main()
