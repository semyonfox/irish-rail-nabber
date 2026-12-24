"""Freeze development quantiles for Park West and recheck new whole days without refitting."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from last_calls import AGES, departures, journeys
from last_stretch import audit, fit, load, read_rows, score, view


def freeze(root, path):
    rows = load(root, "dev")
    park = rows[rows.dest == "HSTON"]
    model = {}
    for age in AGES:
        tables = fit(view(park, age))
        model[age] = [
            {"keys": list(table.index.names), "rows": table.reset_index().to_dict("records")}
            for table in tables
        ]
    payload = json.dumps(model, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    with path.open("xb") as stream:
        stream.write(payload)
    print(hashlib.sha256(payload).hexdigest(), path)


def restore(path, digest):
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("estimator hash mismatch")
    model = json.loads(payload)
    return {
        age: [pd.DataFrame(t["rows"]).set_index(t["keys"]) for t in model[str(age)]]
        for age in AGES
    }


def check(args):
    frozen = restore(args.model, args.sha256)
    if args.start > args.end:
        raise ValueError("start follows end")
    args.output.mkdir(parents=True)
    path = args.output / "journeys.csv"
    day = args.start
    writer = None
    with path.open("x", newline="") as stream:
        while day <= args.end:
            name = f"{day}.csv.gz"
            flags = departures(args.sidecar / name if args.sidecar else None)
            counts = Counter()
            for row in journeys(args.calls / name, day, flags, counts, {}):
                if row["dest"] != "HSTON":
                    continue
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                counts["journeys"] += 1
            if not counts["D"]:
                raise ValueError(f"{day} has no destination records")
            print(day, dict(counts), flush=True)
            day += timedelta(days=1)
    data = read_rows(path, args.start, args.end)
    audit(data, args.output)
    score(None, data, args.output, frozen=frozen)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("freeze")
    save.add_argument("work", type=Path)
    save.add_argument("model", type=Path)
    run = commands.add_parser("check")
    run.add_argument("model", type=Path)
    run.add_argument("sha256")
    run.add_argument("calls", type=Path)
    run.add_argument("start", type=date.fromisoformat)
    run.add_argument("end", type=date.fromisoformat)
    run.add_argument("output", type=Path)
    run.add_argument("--sidecar", type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        freeze(args.work, args.model)
    else:
        check(args)
