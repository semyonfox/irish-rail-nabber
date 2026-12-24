import argparse
import csv
import io
import zipfile
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

DUBLIN = ZoneInfo("Europe/Dublin")
COMPANIES = {"Bus Átha Cliath – Dublin Bus", "Go-Ahead Ireland", "Bus Éireann", "Bus Éireann Waterford"}


def midnight(day):
    return int(datetime.combine(day, time(), DUBLIN).timestamp())


def service_epoch(day):
    return int(datetime.combine(day, time(12), DUBLIN).timestamp()) - 43200


def active_services(z, day):
    def records(name):
        with z.open(name + ".txt") as member:
            yield from csv.DictReader(io.TextIOWrapper(member, encoding="utf-8-sig"))

    key = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    services = {
        row["service_id"] for row in records("calendar")
        if row["start_date"] <= key <= row["end_date"] and row[weekday] == "1"
    }
    for row in records("calendar_dates"):
        if row["date"] == key:
            change = {"1": services.add, "2": services.discard}[row["exception_type"]]
            change(row["service_id"])
    return services


def seconds(series):
    def convert(value):
        h, m, s = map(int, value.split(":"))
        return h * 3600 + m * 60 + s

    return series.map({v: convert(v) for v in series.unique() if v})


def extract(folder, version, days):
    def read(name, columns):
        with z.open(name + ".txt") as member:
            return pd.read_csv(member, usecols=columns.split(), dtype=str, na_filter=False)

    def subset(name, columns, key, values):
        with z.open(name + ".txt") as member:
            frames = pd.read_csv(member, usecols=columns.split(), dtype=str,
                                 na_filter=False, chunksize=250_000)
            return pd.concat([f[f[key].isin(values)] for f in frames], ignore_index=True)

    target = folder / "cache" / version
    target.mkdir(exist_ok=True, parents=True)
    with zipfile.ZipFile(folder / ".." / "gtfs" / f"{version}.zip") as z:
        agencies = read("agency", "agency_id agency_name")
        agencies = agencies[agencies.agency_name.isin(COMPANIES)]
        assert set(agencies.agency_name) == COMPANIES
        routes = read("routes", "agency_id route_id route_short_name").merge(agencies)
        trips = read("trips", "route_id service_id trip_id shape_id direction_id").merge(routes)
        trips[["trip_id", "route_id", "service_id"]].to_csv(target / "ids.csv", index=False)
        active = {day: active_services(z, day) for day in days}
        trips = trips[trips.service_id.isin(set.union(*active.values()))].copy()
        print(version, "selected", len(trips), "trips", trips.shape_id.nunique(), "shapes")
        times = subset("stop_times", "trip_id stop_id stop_sequence arrival_time departure_time",
                       "trip_id", trips.trip_id)
        times["stop_sequence"] = times.stop_sequence.astype(int)
        times["arrival"] = seconds(times.pop("arrival_time"))
        times["departure"] = seconds(times.pop("departure_time"))
        times["arrival"] = times.arrival.fillna(times.departure)
        times["departure"] = times.departure.fillna(times.arrival)
        times.sort_values(["trip_id", "stop_sequence"], inplace=True, ignore_index=True)
        for day, service in active.items():
            group = trips[trips.service_id.isin(service)].copy()
            group.to_csv(target / f"{day}.trips", index=False)
            rows = times[times.trip_id.isin(group.trip_id)]
            rows.to_csv(target / f"{day}.times", index=False, float_format="%.0f")
            print(version, day, len(group), len(rows))
        del times, rows
        stops = read("stops", "stop_id stop_lat stop_lon")
        stops.to_csv(target / "stops.csv", index=False)
        shapes = subset("shapes", "shape_id shape_pt_lat shape_pt_lon shape_pt_sequence",
                        "shape_id", trips.shape_id.unique())
        shapes["shape_pt_sequence"] = shapes.shape_pt_sequence.astype(int)
        shapes.sort_values(["shape_id", "shape_pt_sequence"], inplace=True, ignore_index=True)
        shapes.to_csv(target / "shapes.csv", index=False)
        print(version, "shape points", len(shapes))


def load(folder, version, day):
    base = folder / "cache" / str(version)
    trips = pd.read_csv(base / f"{day}.trips", dtype=str, na_filter=False)
    times = pd.read_csv(base / f"{day}.times", dtype={"trip_id": str, "stop_id": str})
    if times[["arrival", "departure"]].isna().any().any():
        raise ValueError("untimed stops")
    grouped = times.groupby("trip_id", sort=False)
    runs = trips.set_index("trip_id").join(grouped.agg(
        start=("departure", "first"), finish=("arrival", "last"), calls=("stop_id", "size")
    ))
    if runs.start.isna().any():
        raise ValueError("trip without calls")
    for col in ("start", "finish"):
        runs[col] += service_epoch(day)
    stops = pd.read_csv(base / "stops.csv", dtype={"stop_id": str}).set_index("stop_id")
    shapes = pd.read_csv(base / "shapes.csv", dtype={"shape_id": str})
    geometry = {key: block[["shape_pt_lat", "shape_pt_lon"]].to_numpy(dtype=float)
                for key, block in shapes.groupby("shape_id", sort=False)}
    times = times.join(stops, on="stop_id")
    times["arrival"] += service_epoch(day)
    times["departure"] += service_epoch(day)
    return runs, times, geometry


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    parser.add_argument("--folder", type=Path, default=Path("."))
    args = parser.parse_args()
    extract(args.folder, args.version, args.days)
