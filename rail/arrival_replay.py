"""Replay a service day in fetch order, keeping the final labels separate."""

from datetime import UTC, datetime, time
from itertools import groupby
from operator import attrgetter
from typing import NamedTuple

from rail.calls import delay
from rail.timetable import DUBLIN

REPLAY_SQL = """
SELECT train_code, fetched_at, location_order, location_code, location_type,
       scheduled_arrival, scheduled_departure, expected_arrival,
       CASE WHEN location_type <> 'O' THEN actual_arrival END,
       CASE WHEN location_type <> 'D' THEN actual_departure END, auto_arrival
FROM train_movements
WHERE train_date = %(service_date)s
  AND fetched_at >= %(movements_from)s AND fetched_at < %(movements_to)s
  AND location_code <> ''
ORDER BY train_code, fetched_at, location_order, id
"""


class Call(NamedTuple):
    fetched: datetime
    order: int
    station: str
    kind: str
    sa: time | None
    sd: time | None
    expected: time | None
    arrival: time | None
    departure: time | None
    auto: bool | None

    def movement(self):
        if self.kind == "T" and self.departure is None:
            return self.arrival, self.sa
        return self.departure, self.sd


def cutoff(day):
    return datetime.combine(day, time(4), DUBLIN).astimezone(UTC).replace(tzinfo=None)


def snapshots(rows, start, state):
    last_order = -1
    for fetched, batch in groupby(rows, attrgetter("fetched")):
        for call in batch:
            state[call.order] = call
        x = max((c for c in state.values() if c.kind in ("O", "S", "T") and c.movement()[0]),
                key=attrgetter("order"), default=None)
        if x is None or x.order <= last_order:
            continue
        last_order = x.order
        actual, scheduled = x.movement()
        if fetched < start or scheduled is None:
            continue
        origin = next((c.station for c in state.values() if c.kind == "O"), "?")
        dest = next((c.station for c in state.values() if c.kind == "D"), "?")
        furthest = max(c.order for c in state.values() if c.arrival or c.departure)
        late = delay(actual, scheduled)
        for y in sorted(state.values(), key=attrgetter("order")):
            if y.order > furthest and y.kind in ("S", "D") and y.sa and y.expected:
                yield origin, dest, x, y, late


def outcomes(state):
    last_auto = previous = None
    valid = {}
    for order, call in sorted(state.items()):
        if call.kind in ("S", "D") and call.arrival and call.auto:
            plausible = last_auto is None or delay(call.arrival, last_auto) > 0
            if previous and call.sa:
                run = delay(call.arrival, previous[0])
                scheduled = delay(call.sa, previous[1])
                plausible &= run > 0 and abs(run - scheduled) <= 3600
            if plausible:
                valid[order] = call
        if call.kind in ("O", "S", "T"):
            actual, scheduled = call.movement()
            previous = (actual, scheduled) if actual and scheduled else None
            if call.auto:
                for clock in (call.arrival, actual):
                    if clock and (last_auto is None or delay(clock, last_auto) > 0):
                        last_auto = clock
    return valid


class Score:
    def __init__(self):
        self.history = self.estimate = self.unchanged = 0
        self.misses = ([], [])

    def record(self, late, estimate, actual, changes):
        low, middle, high = changes
        change = actual - late
        self.history += abs(change - middle)
        self.estimate += abs(actual - estimate)
        self.unchanged += abs(change)
        self.misses[late >= 300].append(max(0, low - change, change - high))

    def row(self, day, service):
        normal, late = self.misses
        return (day, service, len(normal) + len(late), self.history, self.estimate,
                self.unchanged, sorted(normal), sorted(late))


def score_trains(trains, day, table, targets, scores):
    start = cutoff(day)
    for train, rows in trains:
        state = {}
        predictions = list(snapshots(rows, start, state))
        labels = outcomes(state)
        seen = set()
        for origin, dest, x, y, late in predictions:
            key = (train, x.station, y.station)
            if key in seen or key not in table:
                continue
            seen.add(key)
            label = labels.get(y.order)
            if not label or label.station != y.station or y.station not in targets:
                continue
            if delay(label.arrival, x.movement()[0]) <= 0:
                continue
            scores[f"{train[0]} {origin}>{dest}"].record(
                late, delay(y.expected, y.sa), delay(label.arrival, y.sa), table[key]
            )
