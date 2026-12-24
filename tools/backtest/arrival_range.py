"""Replay stored Irish Rail calls and score arrival forecasts on held-out dates."""

import argparse
import csv
import gzip
import json
import os
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from itertools import groupby
from operator import attrgetter
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np


DUBLIN = ZoneInfo("Europe/Dublin")
HORIZONS = ("under 10", "10-29", "30-59", "60+")
DEADLINES = (0, 300, 600)
CHRISTMAS = {date(2026, 12, day) for day in (21, 22, 23)}
METHODS = ("unchanged", "irish_rail", "history", "corrected")
BASES = {"history": "unchanged", "corrected": "irish_rail"}
MIN_GROUP = 30
MIN_EXAMPLES = 500
MIN_DATES = 10
COVERAGE = (0.75, 0.88)
DRAWS = 2000

EXAMPLE = np.dtype([
    ("line", "u2"), ("train", "u2"), ("pair", "u4"),
    ("horizon", "u1"), ("band", "u1"), ("hour", "u1"), ("kind", "u1"),
    ("remaining", "i4"), ("unchanged", "i4"), ("irish_rail", "i4"),
    ("actual", "i4"), ("automatic", "?"),
])


class Call(NamedTuple):
    fetched: datetime
    order: int
    station: str
    kind: str
    sa: str
    sd: str
    expected: str
    arrival: str
    departure: str
    auto: str


@cache
def seconds(clock):
    h, m, s = map(int, clock.split(":"))
    return h * 3600 + m * 60 + s


def delta(a, b):
    return (a - b + 43200) % 86400 - 43200


def movement(call):
    if call.kind == "T" and not call.departure:
        return call.arrival, call.sa
    return call.departure, call.sd


def read_day(path, day, audit):
    start = datetime.combine(day, time(4), DUBLIN).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(4), DUBLIN).astimezone(UTC)
    trains = defaultdict(list)
    with gzip.open(path, "rt", newline="") as stream:
        for row in csv.reader(stream):
            train, order, station, kind, sa, sd, ea, _, aa, ad, auto, stamp = row
            fetched = datetime.fromisoformat(stamp)
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=UTC)
            if fetched >= end:
                audit["after_close"] += 1
                continue
            if not train or not station or auto not in ("t", "f", ""):
                raise ValueError(f"{path}: invalid train, station or AutoArrival")
            if kind == "O":
                sa = ea = aa = ""
            elif kind == "D":
                sd = ad = ""
            trains[train].append(Call(fetched, int(order), station, kind, sa, sd, ea, aa, ad, auto))
            audit[kind] += 1
    for train, rows in trains.items():
        yield train, sorted(rows, key=attrgetter("fetched")), start


def snapshots(rows, start, state):
    seen = set()
    for fetched, batch in groupby(rows, attrgetter("fetched")):
        changed = []
        for call in batch:
            old = state.get(call.order)
            if old and old.fetched == fetched and old != call:
                raise ValueError(f"ambiguous call at {fetched}, order {call.order}")
            state[call.order] = call
            if call.kind in ("O", "S", "T") and movement(call)[0] and call.order not in seen:
                seen.add(call.order)
                changed.append(call)
        if not changed or fetched < start:
            continue

        # all edits in this fetch are visible, including the new estimate at Y
        origin = next((c.station for c in state.values() if c.kind == "O"), "?")
        dest = next((c.station for c in state.values() if c.kind == "D"), "?")
        now = fetched.astimezone(DUBLIN)
        clock = now.hour * 3600 + now.minute * 60 + now.second
        furthest = max(c.order for c in state.values() if c.arrival or c.departure)
        targets = [c for c in state.values() if c.order > furthest and c.kind in ("S", "D")]
        for x in changed:
            actual, scheduled = movement(x)
            if not scheduled:
                continue
            delay = delta(seconds(actual), seconds(scheduled))
            for y in targets:
                if y.sa and y.expected:
                    yield origin, dest, x, y, delay, delta(seconds(y.sa), clock)


def outcomes(state):
    """Check final observations independently of the snapshots used as features."""
    last_auto = previous = None
    valid = {}
    for order, call in sorted(state.items()):
        if call.kind in ("S", "D") and call.arrival and call.auto:
            arrival = seconds(call.arrival)
            plausible = last_auto is None or delta(arrival, last_auto) > 0
            if previous is not None and call.sa:
                run = delta(arrival, previous[0])
                scheduled = delta(seconds(call.sa), previous[1])
                plausible &= run > 0 and abs(run - scheduled) <= 3600
            if plausible:
                valid[order] = (call.station, arrival, call.auto == "t")

        if call.kind in ("O", "S", "T"):
            actual, scheduled = movement(call)
            previous = (seconds(actual), seconds(scheduled)) if actual and scheduled else None
            if call.auto == "t":
                for clock in (call.arrival, actual):
                    if clock and (last_auto is None or delta(seconds(clock), last_auto) > 0):
                        last_auto = seconds(clock)
    return valid


class Replay:
    def __init__(self):
        self.lines = {}
        self.trains = {}
        self.pairs = {}
        self.audit = {}

    def day(self, path, day):
        audit = self.audit[day.isoformat()] = Counter()
        counts = defaultdict(Counter)
        examples = []
        kind = max(0, day.weekday() - 4)
        for train, rows, start in read_day(path, day, audit):
            state = {}
            pending = list(snapshots(rows, start, state))
            labels = outcomes(state)
            train_id = self.trains.setdefault(train, len(self.trains))
            for origin, dest, x, y, delay, remaining in pending:
                name = f"{train[0]} {origin}>{dest}"
                line = self.lines.setdefault(name, len(self.lines))
                count = counts[name]
                count["eligible"] += 1
                label = labels.get(y.order)
                final = state[y.order]
                if not final.arrival:
                    count["missing"] += 1
                    continue
                departed, scheduled = movement(x)
                if not label or label[0] != y.station or delta(label[1], seconds(departed)) <= 0:
                    count["invalid"] += 1
                    continue
                pair = self.pairs.setdefault((x.station, y.station), len(self.pairs))
                horizon = (remaining >= 600) + (remaining >= 1800) + (remaining >= 3600)
                band = (delay >= 0) + (delay >= 120) + (delay >= 300)
                expected = delta(seconds(y.expected), seconds(y.sa))
                actual = delta(label[1], seconds(y.sa))
                examples.append((
                    line, train_id, pair, horizon, band, seconds(scheduled) // 14400,
                    kind, remaining, delay, expected, actual, label[2],
                ))
        return np.array(examples, dtype=EXAMPLE), counts


GROUPS = {
    "train_pair": ("pair", "train"),
    "pair": ("pair",),
    "pair_delay": ("pair", "band"),
    "line_delay": ("line", "horizon", "band"),
    "line_time": ("line", "horizon", "band", "hour", "kind"),
    "distance_delay": ("horizon", "band"),
}
# pack a group and a signed residual in sort order. two wrapped delays
# differ by less than 86400 seconds
STRIDE = 200000
RADIX = {"train": 2**16, "band": 4, "horizon": 4, "hour": 6, "kind": 3}


def keys(rows, group):
    if group == "pooled":
        return np.zeros(len(rows), dtype=np.int64)
    first, *rest = GROUPS[group]
    result = rows[first].astype(np.int64)
    for field in rest:
        result *= RADIX[field]
        result += rows[field]
    if len(result) and result.max() >= np.iinfo(np.int64).max // STRIDE:
        raise ValueError("too many distinct groups")
    return result * STRIDE


def fit(rows, base, group):
    packed = keys(rows, group)
    packed += rows["actual"] - rows[base]
    packed.sort()
    return packed


def lookup(table, rows, group):
    key = keys(rows, group)
    start = table.searchsorted(key - STRIDE // 2)
    size = table.searchsorted(key + STRIDE // 2) - start
    return key, start, size


def forecast(rows, base, tables, probabilities=False):
    result = np.empty((len(rows), 3), dtype=np.int32)
    chances = np.empty((len(rows), len(DEADLINES)), dtype=np.float64) if probabilities else None
    left = np.arange(len(rows))
    for group, table in tables.items():
        key, start, size = lookup(table, rows[left], group)
        use = size >= MIN_GROUP
        idx = left[use]
        offset = rows[base][idx] - key[use]
        lo, n = start[use], size[use]
        for col, decile in enumerate((1, 5, 9)):
            result[idx, col] = table[lo + (n * decile - 1) // 10] + offset
        if probabilities:
            for col, deadline in enumerate(DEADLINES):
                rank = table.searchsorted(deadline - offset, side="right") - lo
                chances[idx, col] = np.clip(rank, 0, n) / n
        left = left[~use]
        if not len(left):
            break
    if len(left):
        raise ValueError("insufficient history for fallback")
    return result, chances


def choose(train, validation):
    if len(train) < MIN_GROUP or not len(validation):
        raise ValueError("need at least 30 automatic training examples and non-empty automatic validation")
    scores = {}
    selected = {}
    for method, base in BASES.items():
        fallback = {g: fit(train, base, g) for g in ("distance_delay", "pooled")}
        scores[method] = {}
        for group in GROUPS:
            tables = fallback
            if group != "distance_delay":
                tables = {group: fit(train, base, group), **tables}
            estimates, _ = forecast(validation, base, tables)
            scores[method][group] = float(np.abs(estimates[:, 1] - validation["actual"]).mean())
        selected[method] = min(scores[method], key=scores[method].get)
    winner = min(selected, key=lambda m: scores[m][selected[m]])
    return scores, selected, winner


def refit(history, selected):
    return {
        method: {
            group: fit(history, BASES[method], group)
            for group in dict.fromkeys((chosen, "distance_delay", "pooled"))
        }
        for method, chosen in selected.items()
    }


SCORE = np.dtype([
    ("date", "i4"), ("line", "u2"), ("horizon", "u1"), ("late", "?"), ("automatic", "?"),
    ("error", "i4", len(METHODS)), ("covered", "?", 2), ("width", "i4", 2),
    ("chance", "f4", len(DEADLINES)), ("met", "?", len(DEADLINES)),
])


def score(rows, day, models, winner):
    out = np.empty(len(rows), dtype=SCORE)
    out["date"] = day.toordinal()
    for field in ("line", "horizon", "automatic"):
        out[field] = rows[field]
    out["late"] = rows["unchanged"] >= 300
    actual = rows["actual"]
    for i, method in enumerate(METHODS):
        if method in BASES:
            estimates, chances = forecast(rows, BASES[method], models[method], method == winner)
            low, middle, high = estimates.T
            out["covered"][:, i - 2] = (low <= actual) & (actual <= high)
            out["width"][:, i - 2] = high - low
            if method == winner:
                future = rows["remaining"][:, None] + DEADLINES > 0
                out["chance"] = np.where(future, chances, -1)
                out["met"] = actual[:, None] <= DEADLINES
        else:
            middle = rows[method]
        out["error"][:, i] = np.abs(actual - middle)
    return out


@cache
def date_weights(n):
    rng = np.random.default_rng(20261224)
    return rng.multinomial(n, np.full(n, 1 / n), size=DRAWS)


def improvements(errors, dates):
    days, index, counts = np.unique(dates, return_inverse=True, return_counts=True)
    means = errors.mean(axis=0)
    intervals = [None, None]
    if len(days) > 1:
        totals = np.column_stack([np.bincount(index, weights=e) for e in errors.T])
        draws = date_weights(len(days))
        samples = (draws @ totals) / (draws @ counts)[:, None]
        # reselect the stronger baseline inside each paired date resample
        gains = samples[:, :2].min(axis=1, keepdims=True) - samples[:, 2:]
        intervals = np.quantile(gains, [0.025, 0.975], axis=0).T.tolist()
    return len(days), means, intervals


def metrics(rows):
    if not len(rows):
        return {"n": 0, "dates": 0}
    errors = rows["error"]
    days, means, intervals = improvements(errors, rows["date"])
    result = {"n": len(rows), "dates": days}
    for i, method in enumerate(METHODS):
        m = result[method] = {
            "mae_s": float(means[i]),
            "median_ae_s": float(np.median(errors[:, i])),
            "within_120s": float((errors[:, i] <= 120).mean()),
        }
        if method in BASES:
            m.update(
                coverage=float(rows["covered"][:, i - 2].mean()),
                mean_width_s=float(rows["width"][:, i - 2].mean()),
                gain_s=float(min(means[:2]) - means[i]),
                gain_95_s=intervals[i - 2],
            )
    return result


def calibration(rows):
    chance = rows["chance"].ravel()
    valid = chance >= 0
    bands = np.minimum((chance[valid] * 10).astype(int), 9)
    counts = np.bincount(bands)
    stated = np.bincount(bands, weights=chance[valid])
    observed = np.bincount(bands, weights=rows["met"].ravel()[valid])
    return [
        {"band_pct": [i * 10, i * 10 + 10], "n": int(n),
         "stated": float(stated[i] / n), "observed": float(observed[i] / n)}
        for i, n in enumerate(counts) if n
    ]


def breakdown(rows):
    result = {}
    for source in ("all", "automatic", "manual"):
        subset = rows if source == "all" else rows[rows["automatic"] == (source == "automatic")]
        stats = result[source] = metrics(subset)
        if len(subset):
            stats["minutes_ahead"] = {
                name: metrics(subset[subset["horizon"] == i]) for i, name in enumerate(HORIZONS)
            }
            stats["late_5_plus"] = metrics(subset[subset["late"]])
            stats["calibration"] = calibration(subset)
    return result


def verdict(automatic, winner):
    if automatic["n"] < MIN_EXAMPLES or automatic["dates"] < MIN_DATES:
        return "irish_rail", ["too few automatic examples or dates"]
    method = automatic[winner]
    reasons = []
    if method["gain_95_s"][0] <= 0:
        reasons.append("no clear MAE improvement")
    if not COVERAGE[0] <= method["coverage"] <= COVERAGE[1]:
        reasons.append("coverage outside 75-88%")
    return ("irish_rail" if reasons else "show_range"), reasons


def report(scores, counts, line_ids, winner):
    rows = np.concatenate(scores) if scores else np.empty(0, dtype=SCORE)
    lines = {}
    for name in sorted(counts):
        failures = counts[name]
        stats = breakdown(rows[rows["line"] == line_ids[name]])
        decision, reasons = verdict(stats["automatic"], winner)
        missing, invalid = failures["missing"], failures["invalid"]
        if stats["all"]["n"] + missing + invalid != failures["eligible"]:
            raise ValueError(f"{name}: inconsistent outcome counts")
        lines[name] = dict(
            verdict=decision, reasons=reasons, eligible=failures["eligible"],
            missing=missing, invalid=invalid, unusable=missing + invalid, **stats,
        )
    return {"overall": breakdown(rows), "lines": lines}


def auto_rows(replay, files):
    chunks = []
    for day, path in files:
        rows, _ = replay.day(path, day)
        chunks.append(rows[rows["automatic"]])
    return np.concatenate(chunks)


def run(files, validation_start, test_start):
    train = [(d, p) for d, p in files if d < validation_start]
    validation = [(d, p) for d, p in files if validation_start <= d < test_start]
    test = [(d, p) for d, p in files if d >= test_start]
    if not train or not validation or not test:
        raise ValueError("need files for training, validation and test in chronological order")
    replay = Replay()
    past = auto_rows(replay, train)
    held = auto_rows(replay, validation)
    scores, selected, winner = choose(past, held)
    result = {
        "dates": {k: [d.isoformat() for d, _ in split]
                  for k, split in (("train", train), ("validation", validation), ("test", test))},
        "training_automatic": len(past), "validation_automatic": len(held),
        "validation_mae_s": scores, "groups": selected, "winner": winner,
        "decision": {"source": "automatic", "min_examples": MIN_EXAMPLES, "min_dates": MIN_DATES,
                     "coverage": COVERAGE, "gain_95_lower_s_above": 0},
        "rows_by_type": replay.audit,
    }
    history = np.concatenate((past, held))
    del past, held
    models = refit(history, selected)
    del history
    daily = {}
    for day, path in test:
        rows, counts = replay.day(path, day)
        daily[day] = score(rows, day, models, winner), counts
    del models
    for label, exclude in (("test", set()), ("without_dec_21_23", CHRISTMAS)):
        chunks = []
        totals = defaultdict(Counter)
        for day, (chunk, counts) in daily.items():
            if day not in exclude:
                chunks.append(chunk)
                for name, count in counts.items():
                    totals[name].update(count)
        result[label] = report(chunks, totals, replay.lines, winner)
    return result


def summary(result):
    winner = result["winner"]
    for part, dates in result["dates"].items():
        print(f"{part}: {dates[0]} to {dates[-1]} ({len(dates)} dates)")
    print(f"validation chose {winner}, groups {result['groups']}")
    if not any(day.get("T") for day in result["rows_by_type"].values()):
        print("No timing points in the export. Impossible arrivals between stops may go undetected.")
    for label in ("test", "without_dec_21_23"):
        section = result[label]
        print(f"\n{label}   errors and widths in seconds")
        for source, stats in section["overall"].items():
            print(f"{source}: {stats['n']} examples, {stats['dates']} dates")
            if not stats["n"]:
                continue
            print("                 MAE  median  within 2m   cover   width   gain [95% interval]")
            for method in METHODS:
                m = stats[method]
                row = f"{method:13} {m['mae_s']:6.1f} {m['median_ae_s']:7.1f} {m['within_120s']:9.1%}"
                if method in BASES:
                    ci = m["gain_95_s"]
                    bounds = f"[{ci[0]:.1f}, {ci[1]:.1f}]" if ci else "unavailable"
                    row += f" {m['coverage']:8.1%} {m['mean_width_s']:7.1f} {m['gain_s']:6.1f} {bounds}"
                print(row)
            print("deadline chances (stated / observed, n)")
            for band in stats["calibration"]:
                print(f"  {band['stated']:5.1%} / {band['observed']:5.1%}  {band['n']}")
        print("service          auto dates manual unusable  cover   gain   verdict")
        for name, line in section["lines"].items():
            a = line["automatic"]
            values = f"{a[winner]['coverage']:6.1%} {a[winner]['gain_s']:6.1f}" if a["n"] else "     -      -"
            reason = ", ".join(line["reasons"])
            print(f"{name:15} {a['n']:5} {a['dates']:5} {line['manual']['n']:6} {line['unusable']:8}"
                  f" {values}   {line['verdict']} {reason}".rstrip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--validation", type=date.fromisoformat, required=True)
    parser.add_argument("--test", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    files = []
    for path in sorted(args.directory.glob("????-??-??.csv.gz")):
        day = date.fromisoformat(path.name[:10])
        if args.start <= day <= args.end:
            files.append((day, path))
    result = run(files, args.validation, args.test)
    with args.json.open("w") as stream:
        json.dump(result, stream, allow_nan=False)
        stream.write("\n")
    summary(result)


if __name__ == "__main__":
    main()
