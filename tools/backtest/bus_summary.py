import argparse
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from bus_audit import describe
from bus_history import counts


def report(days):
    trips, categories, measures = [], [], []
    for day in days:
        folder = Path("results") / str(day)
        trips.append(pd.read_csv(folder / "trips.csv"))
        columns = ["kind", "lo", "at", "hi", "thin_lo", "thin", "thin_hi"]
        categories.append(pd.read_csv(folder / "calls.csv", usecols=columns))
        columns.extend(["arrival", "agency_name", "usable", "suspect", "lo_forecast", "at_forecast"])
        measures.append(pd.read_csv(folder / "interior.csv", usecols=columns))
    schedules = pd.concat(trips, ignore_index=True)
    print("trips", len(schedules), "observed", schedules.observed.sum(),
          "multiple vehicles", schedules.conflict.sum())
    print(schedules.groupby("agency_name").agg(
        starts=("calls", "size"), observed=("observed", "sum"), conflicts=("conflict", "sum")
    ).to_string())
    calls = pd.concat(categories, ignore_index=True)
    counts(calls)
    data = pd.concat(measures, ignore_index=True)
    primary = data.hi - data.lo <= 180
    data["primary"] = primary
    data["clean"] = data.usable & ~data.suspect
    print("usable", data.usable.sum(), "after sensitivity exclusions", data.clean.sum())
    print(data.groupby("agency_name").agg(
        eligible=("arrival", "size"), primary=("primary", "sum"), usable=("usable", "sum"),
        clean=("clean", "sum"), compared=("at_forecast", "count")
    ).to_string())
    events = data[primary]
    describe("bracket width", events.hi - events.lo)
    describe("worst side", np.maximum(events.hi - events["at"], events["at"] - events.lo))
    print("earlier than schedule by over an hour even at upper bound",
          (events.hi < events.arrival - 3600).sum())
    for name in ("lo_forecast", "at_forecast"):
        value = events[name]
        diff = (value - events["at"]).dropna()
        describe(name + " absolute difference", diff.abs())
        print("within 180s", (diff.abs() <= 180).sum(), "in bracket",
              value.between(events.lo, events.hi).sum(), "median signed", round(diff.median(), 1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="+", type=date.fromisoformat)
    report(parser.parse_args().days)
