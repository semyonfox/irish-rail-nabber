"""Constants and small helpers shared by the bus collector."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import timezone

FEED_SOURCE = "nta_gtfs"
# Basic buses/trolleybuses and published extended coach and bus types.
BUS_ROUTE_TYPES = frozenset({3, 11, 800, *range(200, 210), *range(700, 717)})
STATIC_IMPORT_LOCK = "irish-rail-nabber:nta-static-feed"
INSERT_BATCH_ROWS = 1_000

UTC = timezone.utc
DatabaseRow = tuple[object, ...]


class FeedFormatError(ValueError):
    """The downloaded GTFS archive cannot be imported safely."""


def in_batches(rows: Sequence[DatabaseRow], size: int) -> Iterator[Sequence[DatabaseRow]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]
