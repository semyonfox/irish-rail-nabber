"""Private descriptive tables. Notice matching runs after all predictions are saved."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

from disruption import table


def read(out, key):
    with (out / f"rail-{key}.csv").open() as stream:
        return list(csv.DictReader(stream))


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def notices(out, events):
    alerts = []
    with gzip.open(out / "rail_service_alerts.jsonl.gz") as stream:
        for line in stream:
            a = json.loads(line)
            if a["category"] in ("delay", "disruption", "works"):
                stops = set(a["corridor_codes"] or a["location_codes"] or [])
                alerts.append((epoch(a["first_seen"]), stops, epoch(a["starts_at"]),
                               epoch(a["ends_at"]), a["revisions"]))
    coverage = min(a[0] for a in alerts)
    rows = []
    for event in events:
        start, end = epoch(event["first"]), epoch(event["end"])
        if start < coverage:
            continue
        edges = [set(e.split(">")) for e in event["edges"].split()]
        candidates = []
        for t, stops, a, b, edits in alerts:
            if start - 3600 <= t <= end + 3600 and any(e & stops for e in edges):
                candidates.append((t, any(e <= stops for e in edges), a, b, edits))
        strict = [a for a in candidates if a[1]]
        row = dict(date=event["date"], event=event["event"], near=len(candidates),
                   both=len(strict), any_live=any(a <= start <= b and match
                                                 for _, match, a, b, _ in candidates))
        if candidates:
            first, same, a, b, edits = min(candidates)
            row.update(near_lag_min=(first-start)/60, both_first=same, first_window=a <= start <= b,
                       first_overlap=a <= end and b >= start, first_revisions=edits)
        if strict:
            first, _, a, b, edits = min(strict)
            row.update(lag_min=(first-start)/60, in_window=a <= start <= b,
                       overlap=a <= end and b >= start, revisions=edits)
        rows.append(row)
    table(out / "rail-notices.csv", rows)


def monthly(out):
    groups = defaultdict(Counter)
    for r in read(out, "days"):
        c = groups[r["date"][:7], r["line"]]
        c.update(days=1, disrupted=int(r["disrupted"] == "True"), hours=int(r["hours"]),
                 events=int(r["events"]), arrivals=int(r["arrivals"]), late=int(r["late"]))
    table(out / "rail-monthly.csv", [dict(month=m, line=l, **c) for (m, l), c in sorted(groups.items())])


def bootstrap(values):
    if not values:
        return None, None, None
    samples = np.array(values)
    if len(samples) < 2:
        return samples.mean(), None, None
    rng = np.random.default_rng(20261224)
    draws = rng.choice(samples, (2000, len(samples))).mean(axis=1)
    return samples.mean(), *np.quantile(draws, [.025, .975])


def propagation(out):
    rows = []
    links = read(out, "links")
    for section in ("all", "develop", "test", "seen"):
        for kind in ("following", "opposing", "junction", "terminal", "return"):
            matches = [r for r in links if r["link"] == kind and section in ("all", r["split"])]
            result = dict(split=section, link=kind, events=len(matches))
            for metric in ("seconds", "lag_s"):
                values = [float(r[metric]) for r in matches]
                value, lo, hi = bootstrap(values)
                result.update({metric: value, metric+"_lo": lo, metric+"_hi": hi})
            rows.append(result)
    table(out / "rail-spread.csv", rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    monthly(out)
    propagation(out)
    notices(out, read(out, "events"))


if __name__ == "__main__":
    main()
