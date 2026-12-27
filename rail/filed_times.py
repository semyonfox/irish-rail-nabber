"""Drop times Irish Rail filed under a train from another run of it."""

from datetime import datetime, time, timedelta
from typing import List, Optional

DAY = timedelta(days=1)
CLOCK_SKEW = timedelta(minutes=1)
# whole trains have run hours early, so this never drops a time by itself
EARLY = timedelta(hours=1)


def _clock(value: Optional[str]) -> Optional[time]:
    # the feed writes midnight for "no time"
    at = time.fromisoformat(value) if value else time(0)
    return None if at == time(0) else at


def _near(at: time, target: datetime) -> datetime:
    """the date that puts a clock time closest to target"""
    guess = datetime.combine(target.date(), at)
    return guess - round((guess - target) / DAY) * DAY


def drop_impossible_times(rows: List[tuple], now: datetime) -> List[tuple]:
    """clear each actual time that is still ahead of now (Irish local time), or
    is well early and from before the train's earlier stops or its own day.

    Irish Rail projects later stops from the last time filed, so estimates after
    a cleared time go back to the delay the train had before it"""
    if not rows:
        return rows
    try:
        day = datetime.strptime(rows[0][1], "%d %b %Y")
    except ValueError:
        return rows

    cleaned = []
    due = last = None
    delay = timedelta(0)
    projected = False
    for row in sorted(rows, key=lambda row: row[4]):
        values = list(row)
        for scheduled, expected, actual, auto in ((8, 10, 12, 14), (9, 11, 13, 15)):
            planned = _clock(values[scheduled])
            if planned is not None:
                at = datetime.combine((due or day).date(), planned)
                due = at + DAY if due and due - at > DAY / 2 else at
            if due is None:
                continue

            filed = _clock(values[actual])
            if filed is not None:
                at = _near(filed, due)
                early = due - at > EARLY and (at < day or (last is not None and at < last))
                if early or at > now + CLOCK_SKEW:
                    values[actual], values[auto] = None, False
                    projected = True
                else:
                    last = max(last or at, at)
                    projected = False

            estimate = _clock(values[expected])
            if estimate is None or planned is None:
                continue
            if projected:
                values[expected] = (due + delay).strftime("%H:%M:%S")
            else:
                delay = max(_near(estimate, due) - due, timedelta(0))
        cleaned.append(tuple(values))
    return cleaned
