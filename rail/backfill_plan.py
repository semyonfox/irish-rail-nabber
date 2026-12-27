"""List historical journey gaps from private daily movement exports, newest first."""

import argparse
import csv
import gzip
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, UTC
from pathlib import Path
from zoneinfo import ZoneInfo


def gaps(path, day):
    close = datetime.combine(day + timedelta(days=1), time(4), ZoneInfo("Europe/Dublin"))
    cutoff = close.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    calls = defaultdict(dict)
    with gzip.open(path, "rt", newline="") as stream:
        for row in csv.reader(stream):
            code, order, station, kind, _, _, _, _, arrival, departure, _, fetched = row
            if fetched >= cutoff or not station or kind not in ("O", "S", "D"):
                continue
            stops = calls[code]
            if order not in stops or fetched >= stops[order][0]:
                stops[order] = fetched, kind, arrival, departure
    for code, stops in calls.items():
        final = next((aa for _, k, aa, _ in stops.values() if k == "D"), None)
        partial = any((k == "S" and not aa) or (k != "D" and not ad)
                      for _, k, aa, ad in stops.values())
        yield code, "final" if not final else "partial" if partial else None


def candidates(days):
    for day, known in sorted(days.items(), reverse=True):
        neighbours = Counter(
            code for offset in (-14, -7, 7, 14)
            for code in days.get(day + timedelta(days=offset), {})
            if code not in known
        )
        for code, reason in sorted(known.items()):
            if reason:
                yield day, code, reason
        for code, count in sorted(neighbours.items()):
            if count >= 2:
                yield day, code, "absent"


def plan(directories, output):
    days = {}
    for folder in directories:
        for path in sorted(folder.glob("????-??-??.csv.gz")):
            day = date.fromisoformat(path.name[:10])
            if day in days:
                raise ValueError(f"duplicate date {day}")
            days[day] = dict(gaps(path, day))
            print(day, len(days[day]), flush=True)
    if not days or len(days) != (max(days) - min(days)).days + 1:
        raise ValueError("supply one daily export per date, including empty days")
    with output.open("x", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(candidates(days))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("directories", type=Path, nargs="+")
    args = parser.parse_args()
    plan(args.directories, args.output)
