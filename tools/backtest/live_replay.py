from bisect import bisect_right

import numpy as np
import pandas as pd

from bus_agreement import CALL

ABSENT, NONE, CARRIED, REPORTED, SKIPPED = range(5)


def reports(day):
    presence = pd.read_csv(f"presence/{day}.csv.gz", dtype={"trip_id": str})
    polls = np.sort(presence.fetched.unique())
    known = presence[(presence.service_date == str(day)) & (presence.ids_for_key == 1)].copy()
    known.sort_values("fetched", inplace=True)
    identity = ["feed_version_id", "trip_id"]
    keys = identity + ["fetched"]
    print(day, "polls", len(polls), "duplicate trip polls", known.duplicated(keys).sum())
    known["cancel"] = known.schedule_relationship.isin(["CANCELED", "CANCELLED", "DELETED"])
    known = known[known.cancel | (known.schedule_relationship == "SCHEDULED")]
    known = known.sort_values("cancel", kind="stable").drop_duplicates(keys, keep="last")
    known.sort_values("fetched", inplace=True)
    gap = known.groupby(identity, sort=False).fetched.diff()
    known["since"] = known.fetched.where(gap > 1800, 0)
    known["since"] = known.groupby(identity, sort=False).since.cummax()
    fields = CALL + ["feed_version_id", "fetched", "service_date", "schedule_relationship",
                     "arr", "dep", "arrival_delay_seconds", "departure_delay_seconds"]
    raw = pd.read_csv(f"pred/{day}.csv.gz", usecols=fields, dtype={"trip_id": str, "stop_id": str})
    current = raw[raw.service_date == str(day)].sort_values("fetched")
    return polls, known[keys + ["cancel", "since"]], current


def changes(calls, raw):
    table = calls[CALL + ["arrival", "departure"]].reset_index(names="target")
    missing = raw.stop_sequence.isna()
    if missing.any():
        ids = ["trip_id", "stop_id"]
        single = table[~table.duplicated(ids, keep=False)]
        no_seq = raw[missing].drop(columns="stop_sequence").merge(single, on=ids)
        raw = pd.concat([raw[~missing].merge(table, on=CALL), no_seq]).sort_values("fetched")
    else:
        raw = raw.merge(table, on=CALL, validate="many_to_one")
    a = (raw.arr - raw.arrival).fillna(raw.arrival_delay_seconds)
    b = (raw.dep - raw.departure).fillna(raw.departure_delay_seconds)
    ok = raw.schedule_relationship.isna() | (raw.schedule_relationship == "SCHEDULED")
    a = a.where(ok & (a >= -3600))
    b = b.where(ok & (b >= -3600))
    raw["direct"] = a.fillna(b)
    raw["onward"] = b.fillna(a)
    raw["skip"] = raw.schedule_relationship == "SKIPPED"
    cols = ["fetched", "target", "direct", "onward", "skip"]
    return raw[["trip_id", *cols]].sort_values(["trip_id", "fetched"])


def latest(checks, version, data):
    polls, presence, _ = data
    ix = np.searchsorted(polls, checks.now, side="right") - 1
    checks = checks.copy()
    checks["fetched"] = np.where(ix >= 0, polls[ix], 0)
    p = presence[presence.feed_version_id == version]
    result = checks.merge(p, on=["trip_id", "fetched"], how="left", validate="many_to_one")
    result["present"] = result.since.notna() & (result.now - result.fetched < 240)
    return result


def estimate(state, sequences, target):
    j = bisect_right(sequences, target)
    for k in range(j - 1, -1, -1):
        seq = sequences[k]
        _, direct, onward, skip = state[seq]
        if skip:
            if seq == target:
                return SKIPPED, 0
            continue
        value = direct if seq == target else onward
        if value != value:
            return NONE, 0
        return (REPORTED if seq == target else CARRIED), value
    return NONE, 0


def replay(calls, checks, trials, version, data):
    checks = latest(checks, version, data)
    raw = data[2]
    updates = changes(calls, raw[raw.feed_version_id == version])
    by_trip = updates.groupby("trip_id", sort=False).indices
    by_check = trials.groupby("check", sort=False).indices
    targets = trials.target.to_numpy()
    source = np.full(len(trials), ABSENT, dtype=np.int8)
    base = np.zeros(len(trials), dtype=np.int32)
    fields = ["fetched", "target", "direct", "onward", "skip"]
    values = updates[fields].to_numpy(dtype=float)
    fetched = checks.fetched.to_numpy()
    since = checks.since.to_numpy()
    cancel = checks.cancel.eq(True).to_numpy()
    for trip, idx in checks[checks.present].groupby("trip_id", sort=False).groups.items():
        rows = values[by_trip[trip]].tolist() if trip in by_trip else []
        k = 0
        state = {}
        for check in idx:
            ids = by_check.get(check)
            if ids is None:
                continue
            if cancel[check]:
                source[ids] = SKIPPED
                continue
            while k < len(rows) and rows[k][0] <= fetched[check]:
                t, seq, direct, onward, skip = rows[k]
                state[int(seq)] = (t, direct, onward, skip)
                k += 1
            if since[check]:
                state = {s: u for s, u in state.items() if u[0] >= since[check]}
            ordered = sorted(state)
            for i, target in zip(ids.tolist(), targets[ids].tolist()):
                source[i], base[i] = estimate(state, ordered, target)
    trials["source"] = source
    trials["base"] = base
    return trials[trials.source != SKIPPED]
