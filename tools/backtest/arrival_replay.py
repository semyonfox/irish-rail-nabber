"""Rebuild what was known at each fetch from the exported calls, and the outcome of each stop."""

import csv
import gzip
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from functools import cache
from itertools import groupby
from operator import attrgetter
from typing import NamedTuple
from zoneinfo import ZoneInfo

DUBLIN = ZoneInfo("Europe/Dublin")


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
