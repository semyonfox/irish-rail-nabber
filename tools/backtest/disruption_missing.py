"""Recover unscored checks and inspect later evidence without changing their labels."""

import argparse
import json
from collections import Counter, defaultdict, deque
from pathlib import Path
from statistics import median

import numpy as np

from arrival_replay import read_day
from disruption import split, table
from disruption_days import END, FIRST, files
from disruption_history import History
from disruption_signals import Feed, RULES, observations, service, triggers
from disruption_tables import read


def unscored(trains, model, feed):
    candidates = []
    for train, data in trains.items():
        for now, origin, dest, x, late, _, path, group in data[0]:
            missing = [g for g in group if g[4] is None]
            if missing:
                candidates.append((now, train, origin, dest, x, late, path, missing))
    for now, train, origin, dest, x, late, path, missing in sorted(candidates):
        enabled = service(train, origin, dest).encode() in model.enabled
        # The trouble flag depends only on the active legs, not the separate
        # train-ahead feature. No movement clock is needed for this audit.
        edges = feed.path(train, now, now, path)
        for order, station, remaining, ir, _, _ in missing:
            estimate = model.estimate(train, x, station, late)
            if estimate is None or edges[order][0] is None:
                continue
            by = ir + 300
            yes = by <= 21600 and remaining + by > 0 and estimate[3] <= by
            yield train, now, order, station, enabled, yes


def evidence(rows, now, order, station):
    found = set()
    for c in rows:
        if c.fetched.timestamp() <= now or c.order < order:
            continue
        if c.order == order:
            if c.station != station:
                continue
            if c.arrival:
                if c.auto == "t":
                    found.add("rejected_auto")
                elif c.auto == "f":
                    found.add("manual")
                else:
                    found.add("unknown_flag")
            if c.departure:
                found.add("target_departure")
        elif c.arrival or c.departure:
            found.add("downstream_auto" if c.auto == "t" else "downstream_other")
    return found


def run(root):
    out = root / "dis"
    audit = {r["date"]: r for r in read(out, "audit")}
    model, window = History(), deque(maxlen=28)
    counts = defaultdict(Counter)
    details = []
    for offset, (day, path) in enumerate(files(root, FIRST, END).items()):
        entry = audit[str(day)]
        data = json.loads((out / "rail-days" / f"{day}.json").read_text())
        trains = {} if data["gaps"] else data["trains"]
        points = [p for values in trains.values() for p in values[4]]
        expected = int(entry["missing_disrupted"] or 0)
        history = defaultdict(list)
        if expected:
            for daily in window:
                for edge, values in daily.items():
                    history[edge].extend(values)
        normal = {k: median(v) for k, v in history.items() if len(v) >= 20}
        reports, today = observations(points, normal)
        window.append({key: v for key, v in today.items() if isinstance(key[1], str)})
        if offset >= 60:
            saved = np.load(out / "rail-scores" / f"{day}.npy", allow_pickle=False)
            check = np.isin(saved["line"], list(model.enabled)) if model.enabled else False
            if not np.all(check == saved["enabled"]):
                raise ValueError(f"{day}: publication gate differs")
            for scope, mask in (("eligible", saved["event"] > 0),
                                ("published", (saved["event"] > 0) & saved["enabled"])):
                counts[split(day), scope]["scored"] += int(mask.sum())
            if expected:
                feed = Feed(reports, triggers(reports, *RULES[0]), normal)
                missing = list(unscored(trains, model, feed))
                if len(missing) != expected:
                    raise ValueError(f"{day}: {len(missing)} instead of {expected}")
                wanted = {m[0] for m in missing}
                later = {code: rows for code, rows, _ in read_day(path, day, Counter()) if code in wanted}
                for train, now, order, station, enabled, yes in missing:
                    found = evidence(later[train], now, order, station)
                    no_auto = "rejected_auto" not in found
                    details.append(dict(date=day, train=train, fetch=now, order=order, target=station,
                                        published=enabled, promised5=yes, evidence=" ".join(sorted(found))))
                    for scope in (("eligible", "published") if enabled else ("eligible",)):
                        count = counts[split(day), scope]
                        count.update(missing=1, any_sign=int(bool(found)), no_auto=int(no_auto),
                                     no_auto_sign=int(no_auto and bool(found)), promised5=int(yes))
                        count.update(found)
                        if no_auto:
                            count.update("no_auto_" + flag for flag in found)
                del later
            # Reconstruct the frozen daily eligibility gate from saved errors.
            model.calibrate(saved)
        model.advance(trains)
        if offset % 20 == 0:
            print(day, flush=True)
    table(out / "rail-missing.csv", [dict(split=k, scope=s, **c) for (k, s), c in counts.items()])
    table(out / "rail-missing-checks.csv", details)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    run(parser.parse_args().root)
