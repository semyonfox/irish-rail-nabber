import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from bus_agreement import CALL
from bus_shape import expand
from live_inputs import TRAIN, VERSIONS, day, labels
from live_match import match, positions
from live_replay import replay, reports

LEVELS = ["company_band", "route_band", "pair", "hour_pair"]


def candidates(calls, checks):
    anchor = checks.anchor.to_numpy()
    idx, offsets = expand(checks.end.to_numpy() - anchor)
    target = anchor[idx] + 1 + offsets
    ahead = calls.arrival.to_numpy()[target] - checks.now.to_numpy()[idx]
    ok = (ahead <= 3600) & calls.located.to_numpy()[target]
    return pd.DataFrame({
        "check": idx[ok].astype("int32"),
        "target": target[ok].astype("int32"),
        "ahead": ahead[ok].astype("int32"),
        "band": np.select([ahead[ok] < -300, ahead[ok] <= 0], [6, 5],
                          np.searchsorted([300, 600, 1200, 1800, 3600], ahead[ok])).astype("int8"),
    })


def hashes(table):
    return pd.util.hash_pandas_object(table, index=False).to_numpy()


def sample(calls, checks, trials):
    trials = trials.drop_duplicates(["target", "band"])
    t = trials.target.to_numpy()
    k = trials.check.to_numpy()
    anchor = checks.anchor.to_numpy()[k]
    now = checks.now.to_numpy()[k]
    out = trials[["ahead", "band"]].reset_index(drop=True)
    for field in ("age", "delay"):
        out[field] = checks[field].to_numpy()[k].astype("float32")
    for field in ("source", "base"):
        if field in trials:
            out[field] = trials[field].to_numpy()
    for field in ["company", "route", "direction", *CALL]:
        out[field] = calls[field].to_numpy()[t]
    pair = out[["company", "route", "direction", "stop_id"]].copy()
    pair["anchor"] = calls.stop_id.to_numpy()[anchor]
    out["pair"] = hashes(pair)
    pair["hour"] = now // 3600 % 24
    out["hour_pair"] = hashes(pair)
    out["route_band"] = hashes(out[["company", "route", "direction", "band"]])
    out["company_band"] = hashes(out[["company", "band"]])
    out["now"] = now
    return out.drop(columns="direction")


def attach_truth(folder, observed):
    names = ["lo", "at", "hi", "lo_forecast", "at_forecast"]
    labels = pd.read_csv(folder / "interior.csv", usecols=CALL + names + ["usable", "suspect", "arrival"],
                         dtype={"trip_id": str, "stop_id": str})
    labels = labels[labels.usable & ~labels.suspect].copy()
    for key in names:
        labels[key] = (labels[key] - labels.arrival).astype("float32")
    versions = pd.read_csv(folder / "versions.csv", dtype={"trip_id": str})
    keep = observed.merge(versions, on=["feed_version_id", "trip_id"], validate="many_to_one")
    keep["arrival"] = keep.now + keep.ahead
    use = keep.merge(labels, on=CALL + ["arrival"], validate="many_to_one")
    keys = ["age", "delay", "band", "ahead", *names, *LEVELS]
    if "base" in use:
        keys.extend(["base", "source"])
    result = {key: use[key].to_numpy() for key in keys}
    route = use.company + "/" + use.route
    codes, names = pd.factorize(route)
    result["route"] = codes.astype("int16")
    result["names"] = np.asarray(names, dtype=str)
    print(folder, "scheduled candidates", len(observed), "matched", len(use))
    return result


def build(code):
    date = day(code)
    folder = Path("results") / str(date)
    if (folder / "trials.npz").exists():
        return
    labels(code)
    raw = positions(date)
    data = reports(date) if code not in TRAIN else None
    samples = []
    for version in VERSIONS[code]:
        calls, checks = match(date, version, raw[raw.feed_version_id == version])
        if checks.empty:
            continue
        calls.loc[calls.company == "03C", "company"] = "3"
        trials = candidates(calls, checks)
        if data is not None:
            trials = replay(calls, checks, trials, version, data)
        part = sample(calls, checks, trials)
        part["feed_version_id"] = version
        samples.append(part)
        del calls, checks, trials
    del data, raw
    rows = pd.concat(samples, ignore_index=True).sort_values("now")
    del samples
    rows.drop_duplicates(["trip_id", "stop_sequence", "band"], inplace=True)
    values = attach_truth(folder, rows)
    np.savez(folder / "partial.npz", **values)
    (folder / "partial.npz").replace(folder / "trials.npz")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("codes", nargs="+", type=int)
    for code in parser.parse_args().codes:
        build(code)
