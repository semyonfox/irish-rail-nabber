"""Decide when a feed has gone stale, and when to say so."""

import json
from enum import Enum
from pathlib import Path
from typing import Dict, Optional

from rail.notices import RAIL_NOTICES_ENABLED

# ADR-0005
FEED_STALE_SECONDS = json.loads(
    (Path(__file__).parents[1] / "api" / "feed-stale-seconds.json").read_text(
        encoding="utf-8"
    )
)
if RAIL_NOTICES_ENABLED:
    FEED_STALE_SECONDS["connect/messages"] = 6 * 3600
FEED_HEALTH_INTERVAL = 60


def parse_feed_thresholds(raw: str, defaults: Dict[str, int]) -> Dict[str, int]:
    thresholds = dict(defaults)
    for item in filter(None, (part.strip() for part in raw.split(","))):
        endpoint, _, seconds = item.partition("=")
        thresholds[endpoint.strip()] = int(seconds)
    return thresholds


def stale_feeds(
    ages: Dict[str, Optional[float]], thresholds: Dict[str, int], uptime: float
) -> Dict[str, float]:
    """feeds past their threshold, with how long they have gone without a
    success. time before this daemon started doesn't count, so a restart after
    downtime gets one threshold to catch up before anything is reported"""
    stale = {}
    for endpoint, threshold in thresholds.items():
        age = ages.get(endpoint)
        effective = uptime if age is None else min(age, uptime)
        if effective > threshold:
            stale[endpoint] = effective
    return stale


class FeedHealth(Enum):
    HEALTHY = "healthy"
    STALE_UNSENT = "stale, alert not delivered"
    STALE = "stale"
    RECOVERED_UNSENT = "recovered, alert not delivered"


class FeedEvent(Enum):
    STALE = "seen stale"
    FRESH = "seen fresh"
    DELIVERED = "alert delivered"


# ADR-0005
FEED_HEALTH_TRANSITIONS: Dict[tuple[FeedHealth, FeedEvent], FeedHealth] = {
    (FeedHealth.HEALTHY, FeedEvent.FRESH): FeedHealth.HEALTHY,
    (FeedHealth.HEALTHY, FeedEvent.STALE): FeedHealth.STALE_UNSENT,
    (FeedHealth.STALE_UNSENT, FeedEvent.STALE): FeedHealth.STALE_UNSENT,
    (FeedHealth.STALE_UNSENT, FeedEvent.FRESH): FeedHealth.HEALTHY,
    (FeedHealth.STALE_UNSENT, FeedEvent.DELIVERED): FeedHealth.STALE,
    (FeedHealth.STALE, FeedEvent.STALE): FeedHealth.STALE,
    (FeedHealth.STALE, FeedEvent.FRESH): FeedHealth.RECOVERED_UNSENT,
    (FeedHealth.RECOVERED_UNSENT, FeedEvent.FRESH): FeedHealth.RECOVERED_UNSENT,
    (FeedHealth.RECOVERED_UNSENT, FeedEvent.STALE): FeedHealth.STALE,
    (FeedHealth.RECOVERED_UNSENT, FeedEvent.DELIVERED): FeedHealth.HEALTHY,
}


def next_feed_health(state: FeedHealth, event: FeedEvent) -> FeedHealth:
    try:
        return FEED_HEALTH_TRANSITIONS[(state, event)]
    except KeyError:
        raise ValueError(
            f"feed health can't go from {state.value} on {event.value}"
        ) from None
