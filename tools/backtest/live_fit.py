import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from live_inputs import DEVELOP, TEST, TRAIN, day
from live_trials import LEVELS


def folder(code):
    return Path("results") / str(day(code))


def inputs(code):
    return np.load(folder(code) / "trials.npz")


def medians(history, residual, level):
    groups = np.concatenate([inputs(code)[level] for code in history])
    table = pd.Series(residual).groupby(groups, sort=False).agg(["size", "median"])
    return table.loc[table["size"] >= 10, "median"]


def train(code):
    path = folder(code) / "correction.npz"
    if path.exists():
        return
    history = [k for k in TRAIN + DEVELOP + TEST if k < code]
    residual = np.concatenate([inputs(k)["at"] - inputs(k)["delay"] for k in history])
    raw = inputs(code)
    delay = raw["delay"]
    correction = np.zeros_like(delay)
    used = np.zeros(len(delay), dtype=np.int8)
    for i, level in enumerate(LEVELS, 1):
        lookup = medians(history, residual, level)
        found = lookup.reindex(raw[level]).to_numpy()
        hit = np.isfinite(found)
        correction[hit] = found[hit]
        used[hit] = i
        print(code, level, "groups", len(lookup), "matches", hit.sum())
        del lookup, found
    print(code, "support", np.bincount(used))
    np.savez(path.with_suffix(".partial.npz"), correction=correction, used=used)
    path.with_suffix(".partial.npz").replace(path)


def forecasts(code):
    raw = inputs(code)
    extra = np.load(folder(code) / "correction.npz")
    values = {k: raw[k] for k in ["age", "band", "source", "ahead", "at", "lo", "hi",
                                  "lo_forecast", "at_forecast", "base"]}
    values["A"] = np.maximum(raw["delay"], -values["ahead"]).astype("float32")
    values["B"] = np.maximum(raw["delay"] + extra["correction"], -values["ahead"]).astype("float32")
    values["used"] = extra["used"]
    values["route"] = pd.Categorical.from_codes(raw["route"], raw["names"])
    values["day"] = np.int16(code)
    return pd.DataFrame(values)


def combined(codes):
    frames = [forecasts(code) for code in codes]
    routes = pd.api.types.union_categoricals([df.route for df in frames])
    for frame in frames:
        frame["route"] = frame.route.cat.set_categories(routes.categories)
    data = pd.concat(frames, ignore_index=True)
    data["company"] = data.route.cat.codes.map(dict(enumerate(routes.categories.str.split("/").str[0])))
    data["company"] = data.company.astype("category")
    data["schedule"] = np.int8(0)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("codes", nargs="+", type=int)
    for code in parser.parse_args().codes:
        train(code)
