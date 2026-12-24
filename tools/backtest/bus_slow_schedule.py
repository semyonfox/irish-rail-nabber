"""Extract the active bus schedules used by the company holdout, one archive at a time."""

import argparse
import csv
import gzip
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import pandas as pd

from bus_coverage import TRACKED, active_services, table


def seconds(values):
    def parse(s):
        h, m, sec = map(int, s.split(":"))
        return h * 3600 + m * 60 + sec

    return values.map({v: parse(v) for v in values.unique() if v})


def extract(archive, days, folder):
    folder.mkdir(exist_ok=True, parents=True)
    agencies = {r["agency_id"]: r["agency_name"] for r in table(archive, "agency")}
    routes = {r["route_id"]: (agencies[r["agency_id"]], r["route_short_name"])
              for r in table(archive, "routes") if agencies[r["agency_id"]] in TRACKED}
    active = {day: active_services(archive, day) for day in days}
    valid = set.union(*active.values())
    trips = {r["trip_id"]: (r["route_id"], r["service_id"]) for r in table(archive, "trips")
             if r["service_id"] in valid and r["route_id"] in routes}
    with gzip.open(folder / "bus_stops.csv.gz", "wt", newline="") as stream:
        writer = csv.writer(stream)
        for r in table(archive, "stops"):
            writer.writerow([r[k] for k in ("stop_id", "stop_name", "stop_lat", "stop_lon")])
    for day, service in active.items():
        with (folder / f"{day}.trips").open("w", newline="") as stream:
            out = csv.writer(stream)
            out.writerow(["trip_id", "route_id", "agency_name", "route_short_name"])
            for trip, (route, s) in trips.items():
                if s in service:
                    out.writerow([trip, route, *routes[route]])
    with archive.open("stop_times.txt") as stream:
        cols = ["trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"]
        chunks = pd.read_csv(stream, usecols=cols, dtype=str, na_filter=False, chunksize=180000)
        for i, block in enumerate(chunks):
            block = block[block.trip_id.isin(trips)].copy()
            a, d = seconds(block.pop("arrival_time")), seconds(block.pop("departure_time"))
            block["arrival"], block["departure"] = a.fillna(d), d.fillna(a)
            block.to_csv(folder / "times.csv", mode="a" if i else "w", header=not i,
                         index=False, float_format="%.0f")
    (folder / "ready").write_text(" ".join(map(str, days)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    args = parser.parse_args()
    with ZipFile(args.archive) as source:
        extract(source, args.days, args.folder)
