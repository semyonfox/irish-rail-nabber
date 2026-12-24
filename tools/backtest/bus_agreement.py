import argparse
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from bus_audit import describe
from bus_schedule import DUBLIN

CALL = ["trip_id", "stop_sequence", "stop_id"]
GROUP = ["agency_name", "route_short_name", "direction_id", "stop_id", "day_type", "hour"]


def changes(folder, day):
    ids = pd.read_csv(folder / "versions.csv", dtype={"trip_id": str})
    fields = CALL + ["feed_version_id", "service_date", "fetched", "schedule_relationship",
                     "trip_schedule_relationship", "arr", "dep", "arrival_delay_seconds",
                     "departure_delay_seconds"]
    data = pd.read_csv(Path("pred") / f"{day}.csv.gz", usecols=fields,
                       dtype={"trip_id": str, "stop_id": str, "fetched": float})
    valid = data[(data.service_date == str(day)) & data.stop_sequence.notna()]
    active = valid.merge(ids, on=["feed_version_id", "trip_id"], validate="many_to_one")
    active["stop_sequence"] = active.stop_sequence.astype(int)
    active["withdrawn"] = ((active.schedule_relationship != "SCHEDULED")
                           | (active.trip_schedule_relationship != "SCHEDULED"))
    active["tied"] = active.duplicated(CALL + ["fetched"], keep=False)
    return active.sort_values("fetched")


def latest(events, pred, instant):
    calls = events[CALL + ["arrival", "departure", instant]].sort_values(instant).reset_index()
    m = pd.merge_asof(calls, pred, left_on=instant, right_on="fetched",
                      by=CALL, allow_exact_matches=False).set_index("index")
    arrival = m.arr.fillna(m.arrival + m.arrival_delay_seconds)
    departure = m.dep.fillna(m.departure + m.departure_delay_seconds)
    direct = arrival.fillna(departure)
    blocked = m.withdrawn.eq(True) | m.tied.eq(True)
    return direct.mask(blocked), blocked, m.fetched


def compare(day):
    folder = Path("results") / str(day)
    trips = pd.read_csv(folder / "trips.csv", dtype=str, na_filter=False).set_index("trip_id")
    calls = pd.read_csv(folder / "calls.csv", dtype={"trip_id": str, "stop_id": str})
    calls = calls[calls.kind == "interior"].copy()
    active = calls.hi - calls.lo <= 180
    events = calls[active]
    pred = changes(folder, day)
    print(day, "interior", len(calls), "bracketed", len(events))
    describe("bracket width", events.hi - events.lo)
    describe("interpolation worst side", np.maximum(events.hi - events["at"], events["at"] - events.lo))
    for label in ["lo", "at"]:
        value, blocked, fetched = latest(events, pred, label)
        calls[label + "_forecast"] = value
        diff = (value - events["at"]).dropna()
        describe(label + " last direct absolute diff", diff.abs())
        print(label, "withdrawn/tied", blocked.sum(), "inside bracket",
              value.between(events.lo.reindex(value.index), events.hi.reindex(value.index)).sum(),
              "median signed", round(diff.median(), 1), "within 180s", (diff.abs() <= 180).sum())
        describe(label + " time since change", (events["at"] - fetched)[value.notna()])
        if label == "lo":
            active.loc[blocked.index[blocked]] = False
    conflict = (events.thin_hi < events.lo) | (events.thin_lo > events.hi)
    implausible = events.hi < events.arrival - 3600
    suspect = events.loc[conflict | implausible, "trip_id"].unique()
    print("disjoint brackets", conflict.sum(), "over an hour early", implausible.sum(),
          "suspect trips", len(suspect), "history rows before quarantine", active.sum())
    calls["usable"] = active
    calls["suspect"] = calls.trip_id.isin(suspect)
    calls = calls.join(trips[["agency_name", "route_short_name", "direction_id"]], on="trip_id")
    scheduled = pd.to_datetime(calls.arrival, unit="s", utc=True).dt.tz_convert(DUBLIN)
    calls["hour"] = scheduled.dt.hour
    calls["day_type"] = (
        "weekday" if day.weekday() < 5 else day.strftime("%A")
    )
    print(calls.groupby("agency_name").agg(
        eligible=("trip_id", "size"), primary=("usable", "sum"), compared=("at_forecast", "count")
    ).to_string())
    calls.to_csv(folder / "interior.csv", index=False, float_format="%.3f")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    for service_day in parser.parse_args().days:
        compare(service_day)
