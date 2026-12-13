#!/usr/bin/env python3
"""irish rail data collection daemon.

polls the Irish Rail realtime API and stores train positions, station boards,
and full journey movements in TimescaleDB for research purposes.

bug fixes over the original version:
- empty TIME strings (e.g. <Arrival />) now stored as NULL instead of crashing
- negative late_minutes (early trains) no longer silently discarded
- AutoArrival/AutoDepart "1"/"0" parsed correctly (was checking == "true")
- train_date added to station_events for journey disambiguation
- query_time populated in station_events
- train type map cached (was 115k unnecessary API calls/day)
- movement dedup via content hash (was re-inserting every 60s)
- station board fetches throttled with semaphore (was 171 concurrent)
- stable MD5 hash for dedup (Python hash() varies across restarts)
- proper signal handling for graceful shutdown
- aiohttp.ClientTimeout object (was passing raw int, deprecated)
- connection pool sized for actual workload (was min=5 max=50)
"""

import asyncio
import functools
import hashlib
import itertools
import json
import logging
import os
import random
import re
import signal
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import aiohttp
import psycopg
from psycopg_pool import AsyncConnectionPool

from context_collector import ContextCollector

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

BASE_URL = "http://api.irishrail.ie/realtime/realtime.asmx"

TYPE_MAP_REFRESH_INTERVAL = 300

# max concurrent station board fetches (171 stations, pool max 20)
STATION_FETCH_CONCURRENCY = 30
MOVEMENT_FETCH_CONCURRENCY = 8

HASH_CLEANUP_INTERVAL = 3600
TRAIN_SNAPSHOT_HEARTBEAT_SECONDS = 60.0
MAX_HASH_CACHE_SIZE = 20_000

# the notices API key is public browser config. Read it from the Irish Rail
# homepage so key rotation does not require a deploy. Keep notice data private
# because the site's terms restrict copying its content
# ADR-0005
RAIL_NOTICES_ENABLED = os.getenv("RAIL_NOTICES", "1") == "1"
# back off after refusals or outages so the poller does not keep retrying on schedule
CONNECT_BACKOFF_START_SECONDS = 600
CONNECT_BACKOFF_MAX_SECONDS = 6 * 3600
DUBLIN_TZ = ZoneInfo("Europe/Dublin")
CONNECT_BASE_URL = "https://connect.irishrail.ie"
CONNECT_KEY_PAGE = "https://www.irishrail.ie/en-ie/"
_CONNECT_KEY_RE = re.compile(r'apiKey:"([A-Za-z0-9_-]{16,})"')

# ADR-0005
FEED_STALE_SECONDS = json.loads(
    (Path(__file__).parent / "api" / "feed-stale-seconds.json").read_text(
        encoding="utf-8"
    )
)
if RAIL_NOTICES_ENABLED:
    FEED_STALE_SECONDS["connect/messages"] = 6 * 3600
FEED_HEALTH_INTERVAL = 60

UPSTREAM_ATTEMPTS = 3
UPSTREAM_PAUSE_START_SECONDS = 5.0
UPSTREAM_PAUSE_MAX_SECONDS = 120.0
STATION_LIST_RETRY_SECONDS = 60
STATION_LIST_INTERVAL_SECONDS = 86400
STATEMENT_TIMEOUT_MS = 60_000
LONG_STATEMENT_TIMEOUT_MS = "600000"
HEARTBEAT_INTERVAL_SECONDS = 15
HEARTBEAT_STALE_SECONDS = 45
LOOP_STALL_SECONDS = 180
TASK_BUDGET_SECONDS = {
    "boards": 180,
    "movements": 240,
    "stations": 180,
    "weather-archive": 660,
    "tii-bulk": 600,
    "tii-weekly": 600,
    "tii-yearly": 600,
    "tii-sites": 120,
    "rail-segments": 180,
    "history-rollups": 180,
    "alert-impacts": 240,
    "fetch-history-retention": 180,
    "hash-cleanup": 120,
    "service-alerts": 120,
    "feed-health": 60,
}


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


def retry_delay(attempt: int, rng: random.Random) -> float:
    """equal jitter over 1s, 2s, 4s. attempt is how many tries have already failed"""
    base = min(8.0, 2.0 ** attempt)
    return base / 2 + rng.random() * (base / 2)


def next_upstream_pause(previous_base: float, rng: random.Random) -> Tuple[float, float]:
    """the stored base doubles from 5s to 120s. the wait is equal-jittered"""
    if previous_base <= 0:
        base = UPSTREAM_PAUSE_START_SECONDS
    else:
        base = min(UPSTREAM_PAUSE_MAX_SECONDS, previous_base * 2)
    return base, base / 2 + rng.random() * (base / 2)


def station_poll_interval(loaded: bool) -> int:
    """an empty station list retries in a minute. a loaded list refreshes daily"""
    if loaded:
        return STATION_LIST_INTERVAL_SECONDS
    return STATION_LIST_RETRY_SECONDS


def poll_interval(name: str, nominal: int, stations_loaded: bool) -> int:
    if name == "stations":
        return station_poll_interval(stations_loaded)
    return nominal


def task_budget(name: str) -> float:
    return float(TASK_BUDGET_SECONDS.get(name, 90))


def _trim_cache(cache: dict, max_size: int) -> int:
    """evict oldest entries so long-lived caches stay strictly bounded"""
    overflow = len(cache) - max_size
    if overflow <= 0:
        return 0
    for key in tuple(itertools.islice(cache, overflow)):
        del cache[key]
    return overflow


async def _execute_batch(conn, statement: str, rows: list) -> None:
    """execute a batch of inserts using psycopg3 pipelined executemany"""
    if not rows:
        return
    if hasattr(conn, "cursor"):
        async with conn.cursor() as cur:
            await cur.executemany(statement, rows)
    else:
        for row in rows:
            await conn.execute(statement, row)


def heartbeat_healthy(path: Optional[Path] = None, now: Optional[float] = None) -> bool:
    """alive when the loop has written lately and finished an iteration inside
    the stall window. a hung fetch stops updating the iteration time"""
    path = path or Path(os.getenv("DAEMON_HEARTBEAT_PATH", "/tmp/rail-daemon-heartbeat"))
    now = time.time() if now is None else now
    try:
        iteration_at, written_at = (
            float(part) for part in path.read_text(encoding="utf-8").split()
        )
    except (OSError, ValueError):
        return False
    if now - written_at > HEARTBEAT_STALE_SECONDS:
        return False
    if now - iteration_at > LOOP_STALL_SECONDS:
        return False
    return True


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


ALERT_IMPACT_CATEGORIES = ["delay", "disruption", "works"]

_ALERT_CATEGORY_RULES = (
    # lift notices often blame works, they are still accessibility
    ("accessibility", re.compile(r"\blifts?\b|escalator", re.I)),
    (
        "disruption",
        re.compile(
            r"cancel|suspend|no (?:train )?services?|bus transfer|replacement bus"
            r"|disrupt|line (?:is )?(?:closed|blocked)",
            re.I,
        ),
    ),
    ("delay", re.compile(r"\bdelay|\blate\b|\+\s*\d+\s*min", re.I)),
    ("works", re.compile(r"\bworks\b|engineering|closure", re.I)),
    ("capacity", re.compile(r"capacity", re.I)),
    ("booking", re.compile(r"\bbook|ticket", re.I)),
)

# ADR-0005
ALERT_IMPACT_SQL = """
WITH stops AS (
    SELECT DISTINCT m.train_code, m.location_code, m.location_order
    FROM train_movements m
    WHERE m.train_date = %(service_date)s
      AND m.fetched_at >= %(movements_from)s
      AND m.fetched_at < %(movements_to)s
      AND m.location_type <> 'T'
      AND m.location_code IS NOT NULL
), spans AS (
    SELECT train_code, MIN(location_order) AS lo, MAX(location_order) AS hi
    FROM stops
    WHERE location_code = ANY(%(codes)s::text[])
    GROUP BY train_code
    HAVING cardinality(%(codes)s::text[]) > 1
       AND COUNT(DISTINCT location_code) = cardinality(%(codes)s::text[])
), corridor AS (
    SELECT array_agg(DISTINCT code ORDER BY code) AS codes
    FROM (
        SELECT s.location_code AS code
        FROM stops s JOIN spans p USING (train_code)
        WHERE s.location_order BETWEEN p.lo AND p.hi
        UNION
        SELECT unnest(%(codes)s::text[])
    ) c
), w (label, weeks_back, s, f) AS (
    SELECT 'during', 0, %(h0)s::timestamp, %(t1)s::timestamp
    UNION ALL SELECT 'pre', 0, %(h0)s::timestamp - INTERVAL '2 hours', %(h0)s::timestamp
    UNION ALL SELECT 'baseline', g, %(h0)s::timestamp, %(t1)s::timestamp
        FROM generate_series(1, 4) g
    UNION ALL SELECT 'pre_baseline', g, %(h0)s::timestamp - INTERVAL '2 hours', %(h0)s::timestamp
        FROM generate_series(1, 4) g
)
SELECT c.codes, w.label, SUM(d.event_count)::bigint,
       SUM(d.avg_late_minutes * d.event_count) / NULLIF(SUM(d.event_count), 0),
       MAX(d.max_late_minutes)
FROM corridor c
CROSS JOIN w
JOIN delay_history_hourly d
  ON d.scope_code = ANY(c.codes)
 AND d.bucket >= w.s - w.weeks_back * INTERVAL '7 days'
 AND d.bucket < w.f - w.weeks_back * INTERVAL '7 days'
GROUP BY c.codes, w.label
"""

# rail segment rollups. a service day is final once its late trains have
# finished, so a day is rolled up from 04:00 the next morning
RAIL_SEGMENT_DAYS_PER_RUN = 3
# bump when the rollup SQL changes, days rolled up by an older version are redone
RAIL_SEGMENT_LOGIC = 2
RAIL_SEGMENT_LOOKBACK_DAYS = 400

# ADR-0005
_LATE = "((EXTRACT(EPOCH FROM {a} - {s})::int + 129600) %% 86400 - 43200)"
_RUN = "((EXTRACT(EPOCH FROM {b} - {a})::int + 86400) %% 86400)"

# last known state of every station call for one service date. 00:00 is the
# feed's placeholder for an origin arrival or destination departure
RAIL_CALLS_SQL = """
CREATE TEMP TABLE rail_calls ON COMMIT DROP AS
SELECT train_code, location_order, location_code, location_type,
       NULLIF(scheduled_arrival, TIME '00:00') AS sa,
       NULLIF(scheduled_departure, TIME '00:00') AS sd,
       actual_arrival AS aa, actual_departure AS ad
FROM (
    SELECT DISTINCT ON (train_code, location_order)
           train_code, location_order, location_code, location_type,
           scheduled_arrival, scheduled_departure, actual_arrival, actual_departure
    FROM train_movements
    WHERE train_date = %(service_date)s
      AND fetched_at >= %(movements_from)s
      AND fetched_at < %(movements_to)s
      AND location_code IS NOT NULL
    ORDER BY train_code, location_order, fetched_at DESC
) latest
WHERE location_type <> 'T'
"""

RAIL_SEGMENT_INSERT_SQL = f"""
INSERT INTO rail_segment_delay_hourly (
    service_date, hour_local, from_code, to_code, trains, gain_sum_s,
    gain_pos_sum_s, gain_sq_sum, max_gain_s, run_sum_s, sched_run_sum_s
)
SELECT %(service_date)s, hour_local, from_code, to_code, count(*), sum(gain),
       sum(GREATEST(gain, 0)), sum(gain::bigint * gain), max(gain),
       sum(sched_run + gain), sum(sched_run)
FROM (
    SELECT from_code, to_code, EXTRACT(HOUR FROM sd)::smallint AS hour_local,
           {_LATE.format(a="naa", s="nsa")} - {_LATE.format(a="ad", s="sd")} AS gain,
           {_RUN.format(a="sd", b="nsa")} AS sched_run
    FROM (
        SELECT location_code AS from_code, sd, ad,
               lead(location_code) OVER w AS to_code,
               lead(sa) OVER w AS nsa,
               lead(aa) OVER w AS naa
        FROM rail_calls
        WINDOW w AS (PARTITION BY train_code ORDER BY location_order)
    ) legs
    WHERE to_code IS NOT NULL
      AND sd IS NOT NULL AND ad IS NOT NULL
      AND nsa IS NOT NULL AND naa IS NOT NULL
) segs
-- ADR-0005
WHERE abs(gain) <= 3600 AND sched_run <= 21600 AND sched_run + gain > 0
GROUP BY hour_local, from_code, to_code
"""

RAIL_DWELL_INSERT_SQL = f"""
INSERT INTO rail_dwell_delay_hourly (
    service_date, hour_local, station_code, trains, gain_sum_s, gain_pos_sum_s,
    max_gain_s, dwell_sum_s, sched_dwell_sum_s
)
SELECT %(service_date)s, hour_local, location_code, count(*), sum(gain),
       sum(GREATEST(gain, 0)), max(gain), sum(sched_dwell + gain), sum(sched_dwell)
FROM (
    SELECT location_code, EXTRACT(HOUR FROM sd)::smallint AS hour_local,
           {_LATE.format(a="ad", s="sd")} - {_LATE.format(a="aa", s="sa")} AS gain,
           {_RUN.format(a="sa", b="sd")} AS sched_dwell
    FROM (
        SELECT *, lag(ad) OVER (PARTITION BY train_code ORDER BY location_order) AS prev_ad
        FROM rail_calls
    ) with_previous
    WHERE location_type = 'S'
      AND sa IS NOT NULL AND sd IS NOT NULL AND aa IS NOT NULL AND ad IS NOT NULL
      -- a copied arrival would count the run from the previous station as dwell
      AND aa IS DISTINCT FROM prev_ad
) calls
WHERE abs(gain) <= 3600 AND sched_dwell <= 3600 AND sched_dwell + gain >= 0
GROUP BY hour_local, location_code
"""

# fetch_history only backs the latest-status checks and the 14-day analysis
# report. it grew by about 50k rows a day with no limit
FETCH_HISTORY_RETENTION_DAYS = 30
FETCH_HISTORY_DELETE_BATCH = 50_000

IE_LAT_MIN = 51.0
IE_LAT_MAX = 56.0
IE_LON_MIN = -11.0
IE_LON_MAX = -5.0

PROJECT_ROOT = Path(__file__).resolve().parent
CANONICAL_STATIONS_FILE = PROJECT_ROOT / "network_graphs" / "irish_rail_stations.json"

# server injects Servertime and Querytime into station board responses every request.
# these change every second and are not real data — strip before hashing for dedup.
_TIMESTAMP_RE = re.compile(
    r"<(?:Servertime|Querytime)>[^<]*</(?:Servertime|Querytime)>"
)




def _parse_xml_root(xml_str: str) -> Tuple[ET.Element, str]:
    """parse XML without copying the string and return (root, namespace_prefix)"""
    root = ET.fromstring(xml_str)
    tag = root.tag
    if tag and tag[0] == "{":
        return root, tag[: tag.index("}") + 1]
    return root, ""


def parse_xml(xml_str: str) -> ET.Element:
    """strip namespaces and parse XML"""
    xml_content = xml_str.replace("xmlns=", "xmlnamespace=")
    return ET.fromstring(xml_content)


def extract_text(element: Optional[ET.Element], tag: str, default: str = "") -> str:
    """pull text from XML element, return default if missing"""
    if element is None:
        return default
    child = element.find(tag)
    if child is None or child.text is None:
        return default
    return child.text.strip()


def to_time_or_none(val: str) -> Optional[str]:
    """convert empty/missing time strings to None for TIME columns.
    non-empty strings are returned as-is for PostgreSQL to parse."""
    if not val:
        return None
    stripped = val.strip()
    return stripped or None


def to_int_or_none(val: str) -> Optional[int]:
    """parse integers including negatives. handles '-1', '0', '5', etc.
    returns None for empty or non-numeric strings."""
    if not val:
        return None
    try:
        return int(val)
    except ValueError:
        return None


def _parse_float_or_none(val: str) -> Optional[float]:
    if not val:
        return None
    try:
        return float(val)
    except ValueError:
        return None


def is_valid_irish_coordinate(lat: Optional[float], lon: Optional[float]) -> bool:
    """Reject the upstream (0,0) sentinel and impossible Irish coordinates."""
    if lat is None or lon is None:
        return False
    if lat == 0 and lon == 0:
        return False
    return IE_LAT_MIN <= lat <= IE_LAT_MAX and IE_LON_MIN <= lon <= IE_LON_MAX


def to_irish_coordinate_pair(lat_val: str, lon_val: str) -> tuple[Optional[float], Optional[float]]:
    lat = _parse_float_or_none(lat_val)
    lon = _parse_float_or_none(lon_val)
    if not is_valid_irish_coordinate(lat, lon):
        return None, None
    return lat, lon


def _time_to_minutes(val: Optional[str]) -> Optional[int]:
    if not val:
        return None
    parts = val.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]) * 60 + int(parts[1])
    except ValueError:
        return None


def normalize_late_minutes(
    late: Optional[int],
    scheduled_arrival: Optional[str],
    scheduled_departure: Optional[str],
    expected_arrival: Optional[str],
    expected_departure: Optional[str],
) -> Optional[int]:
    """Drop unambiguous upstream delay garbage before it reaches analytics.

    Irish Rail board times are time-only fields. Around midnight the feed can
    wrap expected times onto the wrong date and emit impossible negative delays
    such as -1079 minutes. Keep normal early trains; reject only clear wraps and
    a hard 12-hour outlier guard.
    """
    if late is None:
        return None
    if abs(late) > 720:
        return None
    if late >= -60:
        return late

    scheduled = (
        _time_to_minutes(scheduled_arrival if scheduled_arrival != "00:00" else None)
        or _time_to_minutes(scheduled_departure if scheduled_departure != "00:00" else None)
        or _time_to_minutes(scheduled_arrival)
        or _time_to_minutes(scheduled_departure)
    )
    expected = _time_to_minutes(expected_arrival) or _time_to_minutes(expected_departure)

    if scheduled is not None and expected is not None and expected < scheduled:
        return None

    return late


def to_bool(val: str) -> bool:
    """convert API boolean strings. '1' -> True, everything else -> False."""
    return val.strip() == "1" if val else False


@functools.lru_cache(maxsize=256)
def parse_hacon_datetime(val: str) -> Optional[datetime]:
    """parse HACON dd/MM/yyyy HH:mm:ss timestamps.

    returns None for the 01/01/1900 default sentinel — that date is the .NET
    DateTime default and cannot be a real Irish Rail timestamp under any
    circumstance, so we clean it at ingest. (this is the one place we deviate
    from "store exactly what the API sends" because the sentinel is unambiguous,
    unlike the 00:00 sentinel in other endpoints which collides with real
    midnight services.)"""
    if not val:
        return None
    val = val.strip()
    if not val or val.startswith("01/01/1900"):
        return None
    if (
        len(val) == 19
        and val[2] == "/"
        and val[5] == "/"
        and val[10] == " "
        and val[13] == ":"
        and val[16] == ":"
    ):
        try:
            return datetime(
                int(val[6:10]),
                int(val[3:5]),
                int(val[0:2]),
                int(val[11:13]),
                int(val[14:16]),
                int(val[17:19]),
            )
        except ValueError:
            return None
    try:
        return datetime.strptime(val, "%d/%m/%Y %H:%M:%S")
    except ValueError:
        return None


def stable_hash(*args) -> str:
    """deterministic hash from multiple values. returns hex digest.
    unlike Python's hash(), this is stable across process restarts."""
    h = hashlib.md5()
    for arg in args:
        h.update(str(arg).encode("utf-8"))
    return h.hexdigest()


def classify_service_alert(head: str, body: str) -> str:
    for text in (head, body):
        for category, pattern in _ALERT_CATEGORY_RULES:
            if pattern.search(text):
                return category
    return "other"


def _local_iso_or_none(val) -> Optional[str]:
    """upstream sends naive Europe/Dublin times, postgres converts them on insert"""
    if not isinstance(val, str):
        return None
    try:
        return datetime.fromisoformat(val).isoformat(timespec="minutes")
    except ValueError:
        return None


def rail_day_params(service_date) -> Dict:
    """bounds for one service date's movements, bound as plain values so
    timescale skips every other chunk at plan time"""
    day_start = datetime.combine(service_date, datetime.min.time())
    return {
        "service_date": service_date,
        "movements_from": day_start - timedelta(days=1),
        "movements_to": day_start + timedelta(days=2),
    }


def alert_impact_params(codes: List[str], starts_at: datetime, ends_at: datetime) -> Dict:
    """bind plain values so timescale can skip chunks at plan time. bounds
    derived inside the SQL made the planner scan every train_movements chunk"""
    return {
        **rail_day_params(starts_at.astimezone(DUBLIN_TZ).date()),
        "codes": codes,
        # rollup buckets and fetched_at are naive UTC
        "h0": starts_at.astimezone(timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0),
        "t1": ends_at.astimezone(timezone.utc).replace(tzinfo=None),
    }


def parse_service_alert(raw) -> Optional[Dict]:
    """turn one /realtime/messages item into a row, or None if it is unusable"""
    if not isinstance(raw, dict):
        return None
    head = (raw.get("head") or "").strip()
    body = (raw.get("text") or "").strip()
    starts = _local_iso_or_none(raw.get("start"))
    ends = _local_iso_or_none(raw.get("end"))
    if not head or not starts or not ends:
        return None

    codes = sorted(
        {c.strip().upper() for c in raw.get("locationCodes") or [] if isinstance(c, str) and c.strip()}
    )
    products = sorted({p for p in raw.get("products") or [] if isinstance(p, str)})
    stops = [s for s in raw.get("eventStops") or [] if isinstance(s, dict)]
    stops_json = json.dumps(stops, sort_keys=True)

    return {
        # identity survives body edits so a revised notice updates in place
        "alert_key": stable_hash("\x1f".join([head, starts, ",".join(codes)])),
        "head": head,
        "body": body,
        "category": classify_service_alert(head, body),
        "starts_local": starts,
        "ends_local": ends,
        "location_codes": codes,
        "products": products,
        "event_stops": stops_json,
        "content_hash": stable_hash(
            "\x1f".join([head, body, starts, ends, ",".join(codes), ",".join(products), stops_json])
        ),
    }


def load_canonical_station_coords() -> Dict[str, tuple[float, float]]:
    """Load local station coordinates as a fallback for broken upstream rows."""
    if not CANONICAL_STATIONS_FILE.exists():
        return {}

    try:
        with CANONICAL_STATIONS_FILE.open("r", encoding="utf-8") as handle:
            stations = json.load(handle)
    except Exception as error:
        logger.warning(f"could not load canonical stations: {error}")
        return {}

    coords: Dict[str, tuple[float, float]] = {}
    for station in stations:
        code = str(station.get("code", "")).strip().upper()
        lat = _parse_float_or_none(str(station.get("latitude", "")))
        lon = _parse_float_or_none(str(station.get("longitude", "")))
        if code and is_valid_irish_coordinate(lat, lon):
            coords[code] = (lat, lon)
    return coords




class IrishRailDaemon:
    def __init__(self, db_url: str):
        self.db_url = db_url
        self.pool: Optional[AsyncConnectionPool] = None
        self.session: Optional[aiohttp.ClientSession] = None
        self.station_codes: List[str] = []

        self.prev_trains_hash: Optional[str] = None
        self.prev_train_hashes: Dict[str, Tuple[str, float]] = {}
        self.prev_boards_hashes: Dict[str, int] = {}
        self.prev_movement_hashes: Dict[tuple[str, str, str, int], int] = {}
        self.prev_movement_xml_hashes: Dict[tuple[str, str], int] = {}
        self.prev_train_at_station_hashes: Dict[str, int] = {}

        self.prev_hacon_hash: Optional[str] = None
        self.prev_hacon_train_hashes: Dict[str, str] = {}

        self._type_map: Dict[str, str] = {}
        self._type_map_updated: Optional[datetime] = None

        # local station coordinates are only used when upstream sends invalid
        # coordinates, e.g. the known 0,0 sentinel stations.
        self.canonical_station_coords = load_canonical_station_coords()

        self._shutdown = asyncio.Event()

        self._started_at = time.monotonic()
        self._feed_health: Dict[str, FeedHealth] = {}
        self.feed_thresholds = parse_feed_thresholds(
            os.getenv("FEED_STALE_SECONDS", ""), FEED_STALE_SECONDS
        )
        # optional, gets a plain text POST (an ntfy topic URL works as is)
        self.feed_alert_url = os.getenv("FEED_ALERT_WEBHOOK_URL") or None

        self._connect_api_key: Optional[str] = None
        self._connect_backoff_seconds = 0
        self._connect_blocked_until = 0.0

        # weather and road traffic, off with CONTEXT_COLLECTION=0
        self.context: Optional[ContextCollector] = None

        self._rng = random.Random()
        self._sleep = asyncio.sleep
        self._pool_lock = asyncio.Lock()
        self._task_budgets: Dict[str, float] = {}
        self._upstream_pause: Dict[str, float] = {}
        self._upstream_blocked_until: Dict[str, float] = {}
        self._last_iteration_at = time.time()
        self.heartbeat_path = Path(
            os.getenv("DAEMON_HEARTBEAT_PATH", "/tmp/rail-daemon-heartbeat")
        )

    async def _open_pool(self) -> None:
        pool = AsyncConnectionPool(
            self.db_url,
            min_size=2,
            max_size=20,
            timeout=30,
            max_lifetime=1800,
            check=AsyncConnectionPool.check_connection,
            kwargs={
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 5,
                "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
            },
        )
        await pool.open()
        previous = self.pool
        self.pool = pool
        if self.context is not None:
            self.context.pool = pool
        if previous is not None and previous is not pool:
            try:
                await previous.close()
            except Exception as error:
                logger.warning(f"closing the old database pool failed: {error}")

    async def _recover_pool(self, exc: BaseException) -> None:
        if isinstance(exc, psycopg.errors.QueryCanceled):
            return
        if self.pool is None or not getattr(self.pool, "closed", False):
            return
        async with self._pool_lock:
            if self.pool is None or not getattr(self.pool, "closed", False):
                return
            logger.warning(f"database pool is closed after {exc}, reopening")
            try:
                await self._open_pool()
            except Exception as error:
                logger.error(f"database pool reopen failed: {error}")

    async def _allow_long_query(self, conn) -> None:
        await conn.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (LONG_STATEMENT_TIMEOUT_MS,),
        )

    def upstream_paused(self, endpoint: str, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        return now < self._upstream_blocked_until.get(endpoint, 0.0)

    def _clear_upstream(self, endpoint: str) -> None:
        self._upstream_pause.pop(endpoint, None)
        self._upstream_blocked_until.pop(endpoint, None)

    def _pause_upstream(self, endpoint: str) -> None:
        base, delay = next_upstream_pause(self._upstream_pause.get(endpoint, 0.0), self._rng)
        self._upstream_pause[endpoint] = base
        self._upstream_blocked_until[endpoint] = time.monotonic() + delay
        logger.warning(f"{endpoint} pausing for {delay:.0f}s after upstream failures")

    async def init(self):
        """set up database pool and HTTP session"""
        delay = 1.0
        while not self._shutdown.is_set():
            try:
                await self._open_pool()
                break
            except Exception as error:
                logger.error(f"database unavailable, retrying in {delay:.0f}s: {error}")
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    delay = min(delay * 2, 30)
        if self.pool is None or self._shutdown.is_set():
            return
        connector = aiohttp.TCPConnector(
            limit=32,
            limit_per_host=16,
            ttl_dns_cache=300,
            enable_cleanup_closed=True,
        )
        self.session = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=20, connect=10, sock_read=20),
        )
        if os.getenv("CONTEXT_COLLECTION", "1") != "0":
            self.context = ContextCollector(self.pool, self.record_fetch)
            await self.context.open()
        logger.info("daemon initialized (pool: 2-20, timeout: 20s)")

    async def close(self):
        """clean up connections"""
        if self.context:
            await self.context.close()
        if self.session:
            await self.session.close()
        if self.pool:
            await self.pool.close()
        logger.info("daemon shutdown complete")

    def _install_signal_handlers(self, loop):
        """register SIGTERM and SIGINT for graceful shutdown"""
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._handle_signal, sig)

    def _handle_signal(self, sig):
        logger.info(f"received {sig.name}, shutting down gracefully...")
        self._shutdown.set()


    async def fetch_api(self, endpoint: str, params: Dict = None) -> Optional[str]:
        """hit Irish Rail API with jittered retries. a timeout or 5xx pauses the endpoint"""
        if self.upstream_paused(endpoint):
            return None
        url = f"{BASE_URL}/{endpoint}"
        outage = False

        for attempt in range(UPSTREAM_ATTEMPTS):
            if attempt and self.upstream_paused(endpoint):
                return None
            try:
                async with self.session.get(url, params=params) as resp:
                    if resp.status == 200:
                        self._clear_upstream(endpoint)
                        return await resp.text()
                    logger.warning(
                        f"API {endpoint}: status {resp.status} "
                        f"(attempt {attempt + 1}/{UPSTREAM_ATTEMPTS})"
                    )
                    if resp.status >= 500 or resp.status == 429:
                        outage = True
            except (asyncio.TimeoutError, aiohttp.ClientError) as error:
                outage = True
                logger.warning(
                    f"timeout {endpoint}: {error} "
                    f"(attempt {attempt + 1}/{UPSTREAM_ATTEMPTS})"
                )
            except Exception as error:
                outage = True
                logger.warning(
                    f"error {endpoint}: {error} "
                    f"(attempt {attempt + 1}/{UPSTREAM_ATTEMPTS})"
                )

            if attempt < UPSTREAM_ATTEMPTS - 1:
                await self._sleep(retry_delay(attempt, self._rng))

        if outage:
            self._pause_upstream(endpoint)
        logger.error(f"failed to fetch {endpoint} after {UPSTREAM_ATTEMPTS} attempts")
        return None

    async def record_fetch(
        self,
        endpoint: str,
        count: int,
        status: str,
        error: str = None,
        duration_ms: int = 0,
        *,
        conn=None,
    ):
        """log fetch attempt to database for monitoring"""
        sql = """INSERT INTO fetch_history
                 (endpoint, record_count, status, error_msg, duration_ms, fetched_at)
                 VALUES (%s, %s, %s, %s, %s, NOW())"""
        params = (endpoint, count, status, error, duration_ms)
        if conn is not None:
            await conn.execute(sql, params)
            return
        try:
            async with self.pool.connection() as pooled_conn:
                await pooled_conn.execute(sql, params)
                await pooled_conn.commit()
        except Exception as e:
            logger.warning(f"failed to record fetch: {e}")


    async def _refresh_type_map(self):
        """rebuild train_code -> type map from type-filtered endpoints.
        called at most every TYPE_MAP_REFRESH_INTERVAL seconds."""
        now = datetime.now()
        if (
            self._type_map_updated
            and (now - self._type_map_updated).total_seconds()
            < TYPE_MAP_REFRESH_INTERVAL
        ):
            return

        try:
            dart_codes, mainline_codes, suburban_codes = await asyncio.gather(
                self._fetch_train_codes_by_type("D"),
                self._fetch_train_codes_by_type("M"),
                self._fetch_train_codes_by_type("S"),
            )

            new_map = {}
            for code in dart_codes:
                new_map[code] = "DART"
            for code in mainline_codes:
                new_map[code] = "Mainline"
            for code in suburban_codes:
                new_map[code] = "Suburban"

            self._type_map = new_map
            self._type_map_updated = now
            logger.info(f"type map refreshed: {len(new_map)} trains")
        except Exception as e:
            logger.warning(f"type map refresh failed: {e}")

    async def _fetch_train_codes_by_type(self, train_type: str) -> set:
        """fetch set of train codes for a specific type (D/M/S)"""
        xml = await self.fetch_api(
            "getCurrentTrainsXML_WithTrainType", {"TrainType": train_type}
        )
        if not xml:
            return set()

        try:
            root, ns = _parse_xml_root(xml)
            code_tag = f"{ns}TrainCode"
            codes = set()
            try:
                for t in root:
                    child = t.find(code_tag)
                    if child is not None and child.text:
                        code = child.text.strip()
                        if code:
                            codes.add(code)
            finally:
                root.clear()
            return codes
        except Exception as e:
            logger.debug(f"error fetching {train_type} trains: {e}")
            return set()


    async def fetch_stations(self):
        """load all Irish Rail stations into database (once daily)"""
        start = datetime.now()
        if self.upstream_paused("getAllStationsXML"):
            return
        xml = await self.fetch_api("getAllStationsXML")

        if not xml:
            await self.record_fetch("getAllStationsXML", 0, "failed", "no response")
            return

        try:
            root, ns = _parse_xml_root(xml)
            t_code = f"{ns}StationCode"
            t_lat = f"{ns}StationLatitude"
            t_lon = f"{ns}StationLongitude"
            t_id = f"{ns}StationId"
            t_desc = f"{ns}StationDesc"
            t_alias = f"{ns}StationAlias"
            station_rows = []
            try:
                for station in root:
                    try:
                        fields = {
                            c.tag: c.text.strip() for c in station if c.text is not None
                        }
                        code = fields.get(t_code)
                        if not code:
                            continue
                        code = code.upper()

                        lat, lon = to_irish_coordinate_pair(
                            fields.get(t_lat) or "0",
                            fields.get(t_lon) or "0",
                        )
                        if lat is None or lon is None:
                            fallback = self.canonical_station_coords.get(code)
                            if fallback:
                                lat, lon = fallback

                        station_rows.append(
                            (
                                code,
                                fields.get(t_id, ""),
                                fields.get(t_desc, ""),
                                fields.get(t_alias, ""),
                                lat,
                                lon,
                            )
                        )
                    except Exception as e:
                        logger.debug(f"station parse error: {e}")
            finally:
                root.clear()
            del root, xml

            count = len(station_rows)
            if station_rows:
                async with self.pool.connection() as conn:
                    await _execute_batch(
                        conn,
                        """INSERT INTO stations
                           (station_code, station_id, station_desc, station_alias,
                            latitude, longitude, updated_at)
                           VALUES (%s, %s, %s, %s, %s, %s, NOW())
                           ON CONFLICT(station_code) DO UPDATE SET
                               station_id = EXCLUDED.station_id,
                               station_desc = EXCLUDED.station_desc,
                               station_alias = EXCLUDED.station_alias,
                               latitude = EXCLUDED.latitude,
                               longitude = EXCLUDED.longitude,
                               updated_at = NOW()""",
                        station_rows,
                    )
                    await conn.commit()

            logger.info("fetching station type classifications...")
            try:
                (
                    dart_stations,
                    mainline_stations,
                    suburban_stations,
                ) = await asyncio.gather(
                    self._fetch_stations_of_type("D"),
                    self._fetch_stations_of_type("M"),
                    self._fetch_stations_of_type("S"),
                )

                type_batches = (
                    ("D", True, list(dart_stations)),
                    ("M", False, list(mainline_stations)),
                    ("S", False, list(suburban_stations)),
                )
                if any(codes for _, _, codes in type_batches):
                    async with self.pool.connection() as conn:
                        for station_type, is_dart, codes in type_batches:
                            if codes:
                                await conn.execute(
                                    """UPDATE stations SET station_type = %s, is_dart = %s,
                                       updated_at = NOW() WHERE station_code = ANY(%s)""",
                                    (station_type, is_dart, codes),
                                )
                        await conn.commit()
            except Exception as e:
                logger.warning(f"could not fetch station types: {e}")

            async with self.pool.connection() as conn:
                rows = await conn.execute(
                    "SELECT station_code FROM stations ORDER BY station_code"
                )
                self.station_codes = [row[0] async for row in rows]

            duration = int((datetime.now() - start).total_seconds() * 1000)
            await self.record_fetch(
                "getAllStationsXML", count, "success", duration_ms=duration
            )
            logger.info(
                f"stations: {count} records, {len(self.station_codes)} codes loaded"
            )

        except Exception as e:
            logger.error(f"stations fetch failed: {e}")
            await self.record_fetch("getAllStationsXML", 0, "failed", str(e))

    async def _fetch_stations_of_type(self, station_type: str) -> set:
        """fetch set of station codes for a specific type (D/M/S/A)"""
        xml = await self.fetch_api(
            "getAllStationsXML_WithStationType", {"StationType": station_type}
        )
        if not xml:
            return set()

        try:
            root, ns = _parse_xml_root(xml)
            code_tag = f"{ns}StationCode"
            codes = set()
            try:
                for s in root:
                    child = s.find(code_tag)
                    if child is not None and child.text:
                        code = child.text.strip()
                        if code:
                            codes.add(code)
            finally:
                root.clear()
            return codes
        except Exception as e:
            logger.debug(f"error fetching {station_type} stations: {e}")
            return set()

    async def fetch_trains(self):
        """capture live train positions (per-train dedup with freshness heartbeat)"""
        start_mono = time.monotonic()
        if self.upstream_paused("getCurrentTrainsXML"):
            return
        xml = await self.fetch_api("getCurrentTrainsXML")

        if not xml:
            await self.record_fetch("getCurrentTrainsXML", 0, "failed", "no response")
            return

        try:
            content_hash = hash(xml)
            now_mono = time.monotonic()
            prev_hashes = self.prev_train_hashes
            if (
                content_hash == self.prev_trains_hash
                and prev_hashes
                and all(
                    (now_mono - ts) < TRAIN_SNAPSHOT_HEARTBEAT_SECONDS
                    for _, ts in prev_hashes.values()
                )
            ):
                prev_type_updated = self._type_map_updated
                await self._refresh_type_map()
                if self._type_map_updated == prev_type_updated:
                    duration = int((time.monotonic() - start_mono) * 1000)
                    await self.record_fetch(
                        "getCurrentTrainsXML", 0, "success", duration_ms=duration
                    )
                    logger.info("trains: 0 records")
                    return

            root, ns = _parse_xml_root(xml)
            if len(root):
                await self._refresh_type_map()

            t_code = f"{ns}TrainCode"
            t_status = f"{ns}TrainStatus"
            t_lat = f"{ns}TrainLatitude"
            t_lon = f"{ns}TrainLongitude"
            t_date = f"{ns}TrainDate"
            t_dir = f"{ns}Direction"
            t_msg = f"{ns}PublicMessage"
            rows_to_insert = []
            pending_hashes: Dict[str, Tuple[int, float]] = {}
            type_map = self._type_map
            try:
                for train in root:
                    try:
                        fields = {
                            c.tag: c.text.strip() for c in train if c.text
                        }
                        code = fields.get(t_code)
                        if not code:
                            continue
                        status = fields.get(t_status, "")
                        lat_str = fields.get(t_lat) or "0"
                        lon_str = fields.get(t_lon) or "0"
                        train_date = fields.get(t_date, "")
                        direction = fields.get(t_dir, "")
                        public_msg = fields.get(t_msg, "")
                        train_type = type_map.get(code)
                        fp = hash(
                            (
                                code,
                                status,
                                lat_str,
                                lon_str,
                                train_date,
                                direction,
                                public_msg,
                                train_type,
                            )
                        )
                        previous = pending_hashes.get(code)
                        if previous is None:
                            previous = prev_hashes.get(code)
                        if (
                            previous is not None
                            and previous[0] == fp
                            and (now_mono - previous[1])
                            < TRAIN_SNAPSHOT_HEARTBEAT_SECONDS
                        ):
                            continue
                        lat, lon = to_irish_coordinate_pair(lat_str, lon_str)
                        rows_to_insert.append(
                            (
                                code,
                                status,
                                lat,
                                lon,
                                train_date,
                                direction,
                                public_msg,
                                train_type,
                            )
                        )
                        pending_hashes[code] = (fp, now_mono)
                    except Exception as e:
                        logger.debug(f"train parse error: {e}")
            finally:
                root.clear()
            del root, xml

            count = len(rows_to_insert)
            if rows_to_insert:
                async with self.pool.connection() as conn:
                    await _execute_batch(
                        conn,
                        """INSERT INTO train_snapshots
                           (train_code, train_status, latitude, longitude,
                            train_date, direction, public_message, train_type,
                            fetched_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())""",
                        rows_to_insert,
                    )
                    duration = int((time.monotonic() - start_mono) * 1000)
                    await self.record_fetch(
                        "getCurrentTrainsXML",
                        count,
                        "success",
                        duration_ms=duration,
                        conn=conn,
                    )
                    await conn.commit()
            else:
                duration = int((time.monotonic() - start_mono) * 1000)
                await self.record_fetch(
                    "getCurrentTrainsXML", 0, "success", duration_ms=duration
                )

            self.prev_train_hashes.update(pending_hashes)
            _trim_cache(self.prev_train_hashes, MAX_HASH_CACHE_SIZE)
            self.prev_trains_hash = content_hash
            logger.info(f"trains: {count} records")

        except Exception as e:
            logger.error(f"trains fetch failed: {e}")
            await self.record_fetch("getCurrentTrainsXML", 0, "failed", str(e))

    async def fetch_hacon(self):
        """capture HACON enriched train data with per-train dedup.

        same trains as getCurrentTrainsXML but with structured fields the public
        feed lacks: NextLocation, LastLocationType (A/D/E/T), Difference in
        seconds, station codes instead of prose names, full datetimes.

        two layers of dedup:
        1. whole-response hash — skip everything if no train moved at all
        2. per-train hash — when something moved, only insert the trains that changed
           (benchmark shows only ~1 of 75 trains changes per poll, so per-train
            dedup eliminates 98.6% of would-be inserts)
        """
        start_mono = time.monotonic()
        if self.upstream_paused("getHaconTrainsXML"):
            return
        xml = await self.fetch_api("getHaconTrainsXML")

        if not xml:
            await self.record_fetch("getHaconTrainsXML", 0, "failed", "no response")
            return

        try:
            # whole-response dedup (cheap escape hatch — most polls hit this)
            content_hash = hash(xml)
            if content_hash == self.prev_hacon_hash:
                duration = int((time.monotonic() - start_mono) * 1000)
                await self.record_fetch(
                    "getHaconTrainsXML", 0, "success", duration_ms=duration
                )
                return

            root, ns = _parse_xml_root(xml)
            t_code = f"{ns}TrainCode"
            t_status = f"{ns}TrainStatus"
            t_lat = f"{ns}TrainLatitude"
            t_lon = f"{ns}TrainLongitude"
            t_last_loc = f"{ns}LastLocation"
            t_last_type = f"{ns}LastLocationType"
            t_next_loc = f"{ns}NextLocation"
            t_diff = f"{ns}Difference"
            t_date = f"{ns}TrainDate"
            t_dir = f"{ns}Direction"
            t_origin = f"{ns}TrainOrigin"
            t_dest = f"{ns}TrainDestination"
            t_orig_time = f"{ns}TrainOriginTime"
            t_dest_time = f"{ns}TrainDestinationTime"
            t_sched_dep = f"{ns}ScheduledDeparture"
            t_sched_arr = f"{ns}ScheduledArrival"
            rows_to_insert = []
            pending_hashes: Dict[str, int] = {}
            prev_hashes = self.prev_hacon_train_hashes
            unchanged = 0
            try:
                for train in root:
                    fields = {
                        c.tag: c.text.strip() for c in train if c.text
                    }
                    code = fields.get(t_code)
                    if not code:
                        continue

                    try:
                        status = fields.get(t_status) or None
                        lat_str = fields.get(t_lat) or None
                        lon_str = fields.get(t_lon) or None
                        last_loc = fields.get(t_last_loc) or None
                        last_type = fields.get(t_last_type) or None
                        next_loc = fields.get(t_next_loc) or None
                        diff_str = fields.get(t_diff) or None

                        # per-train fingerprint over fields that actually move.
                        # status/direction barely change; lat/lon/lastloc/nextloc/
                        # lasttype/diff are the moveable ones.
                        fp = hash(
                            (
                                status,
                                lat_str,
                                lon_str,
                                last_loc,
                                last_type,
                                next_loc,
                                diff_str,
                            )
                        )

                        previous = pending_hashes.get(code)
                        if previous is None:
                            previous = prev_hashes.get(code)
                        if previous == fp:
                            unchanged += 1
                            continue

                        lat, lon = to_irish_coordinate_pair(
                            lat_str or "0",
                            lon_str or "0",
                        )

                        values = (
                            code,
                            status,
                            lat,
                            lon,
                            fields.get(t_date) or None,
                            fields.get(t_dir) or None,
                            last_type,
                            last_loc,
                            next_loc,
                            to_int_or_none(diff_str) if diff_str else None,
                            fields.get(t_origin) or None,
                            fields.get(t_dest) or None,
                            parse_hacon_datetime(fields.get(t_orig_time, "")),
                            parse_hacon_datetime(fields.get(t_dest_time, "")),
                            parse_hacon_datetime(fields.get(t_sched_dep, "")),
                            parse_hacon_datetime(fields.get(t_sched_arr, "")),
                        )
                    except Exception as e:
                        logger.debug(f"hacon parse error for {code}: {e}")
                        continue

                    rows_to_insert.append(values)
                    pending_hashes[code] = fp
            finally:
                root.clear()
            del root, xml

            inserted = len(rows_to_insert)
            if rows_to_insert:
                async with self.pool.connection() as conn:
                    await _execute_batch(
                        conn,
                        """INSERT INTO train_snapshots_hacon
                           (train_code, train_status, latitude, longitude, train_date,
                            direction, last_location_type, last_location, next_location,
                            difference_seconds, train_origin, train_destination,
                            train_origin_time, train_destination_time,
                            scheduled_departure, scheduled_arrival, fetched_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                   %s, %s, %s, %s, NOW())""",
                        rows_to_insert,
                    )
                    duration = int((time.monotonic() - start_mono) * 1000)
                    await self.record_fetch(
                        "getHaconTrainsXML",
                        inserted,
                        "success",
                        duration_ms=duration,
                        conn=conn,
                    )
                    await conn.commit()
            else:
                duration = int((time.monotonic() - start_mono) * 1000)
                await self.record_fetch(
                    "getHaconTrainsXML", 0, "success", duration_ms=duration
                )

            self.prev_hacon_train_hashes.update(pending_hashes)
            _trim_cache(self.prev_hacon_train_hashes, MAX_HASH_CACHE_SIZE)
            self.prev_hacon_hash = content_hash
            if inserted > 0:
                total = inserted + unchanged
                logger.info(
                    f"hacon: {inserted} inserted, {unchanged} unchanged "
                    f"({100 * unchanged / total:.0f}% per-train deduped)"
                )

        except Exception as e:
            logger.error(f"hacon fetch failed: {e}")
            await self.record_fetch("getHaconTrainsXML", 0, "failed", str(e))

    async def fetch_all_station_boards(self):
        """poll all stations for arrivals/departures (per-station dedup)"""
        start_mono = time.monotonic()
        if self.upstream_paused("getStationDataByCodeXML"):
            return

        if not self.station_codes:
            async with self.pool.connection() as conn:
                rows = await conn.execute(
                    "SELECT station_code FROM stations ORDER BY station_code"
                )
                self.station_codes = [row[0] async for row in rows]

        if not self.station_codes:
            logger.warning("no stations loaded")
            return

        semaphore = asyncio.Semaphore(STATION_FETCH_CONCURRENCY)

        async def fetch_and_parse(code: str):
            async with semaphore:
                _, xml = await self._fetch_board_xml(code)
            if not xml:
                return None
            content_hash = hash(_TIMESTAMP_RE.sub("", xml))
            if self.prev_boards_hashes.get(code) == content_hash:
                return (code, content_hash, None, None)
            try:
                rows_to_insert, pending_hashes = self._parse_station_events(code, xml)
            except ET.ParseError as e:
                logger.debug(f"board parse error for {code}: {e}")
                return None
            return (code, content_hash, rows_to_insert, pending_hashes)

        board_results = await asyncio.gather(
            *(fetch_and_parse(code) for code in self.station_codes),
            return_exceptions=True,
        )

        changed_count = 0
        had_success = False
        total_records = 0
        write_error = None
        parsed_batches: List[Tuple[str, int, List[tuple], Dict[str, int]]] = []

        for idx, result in enumerate(board_results):
            board_results[idx] = None
            if isinstance(result, Exception):
                logger.debug(f"fetch error: {result}")
                continue
            if result is None:
                continue

            station_code, content_hash, rows_to_insert, pending_hashes = result
            if rows_to_insert is None:
                had_success = True
                continue
            if not rows_to_insert:
                self.prev_boards_hashes[station_code] = content_hash
                had_success = True
                changed_count += 1
                continue

            parsed_batches.append(
                (station_code, content_hash, rows_to_insert, pending_hashes)
            )

        station_insert_sql = """INSERT INTO station_events
                               (train_code, station_code, train_date,
                                origin, destination, train_type, direction,
                                status, scheduled_arrival, scheduled_departure,
                                expected_arrival, expected_departure,
                                late_minutes, last_location, due_in,
                                location_type, origin_time, destination_time,
                                query_time, fetched_at)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                       %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())"""

        recorded_in_tx = False
        if parsed_batches:
            all_rows = [
                row
                for _, _, rows_to_insert, _ in parsed_batches
                for row in rows_to_insert
            ]
            async with self.pool.connection() as conn:
                combined_ok = False
                try:
                    await _execute_batch(conn, station_insert_sql, all_rows)
                    duration = int((time.monotonic() - start_mono) * 1000)
                    await self.record_fetch(
                        "getStationDataByCodeXML",
                        len(all_rows),
                        "success",
                        error=None,
                        duration_ms=duration,
                        conn=conn,
                    )
                    await conn.commit()
                    combined_ok = True
                    recorded_in_tx = True
                except Exception:
                    if hasattr(conn, "rollback"):
                        try:
                            await conn.rollback()
                        except Exception:
                            pass

                if combined_ok:
                    for (
                        station_code,
                        content_hash,
                        rows_to_insert,
                        pending_hashes,
                    ) in parsed_batches:
                        self.prev_train_at_station_hashes.update(pending_hashes)
                        self.prev_boards_hashes[station_code] = content_hash
                        had_success = True
                        changed_count += 1
                        total_records += len(rows_to_insert)
                else:
                    for (
                        station_code,
                        content_hash,
                        rows_to_insert,
                        pending_hashes,
                    ) in parsed_batches:
                        try:
                            await _execute_batch(
                                conn, station_insert_sql, rows_to_insert
                            )
                            await conn.commit()
                        except Exception as e:
                            logger.warning(f"board insert failed for {station_code}: {e}")
                            write_error = write_error or f"{station_code}: {e}"
                            if hasattr(conn, "rollback"):
                                try:
                                    await conn.rollback()
                                except Exception:
                                    pass
                            continue

                        self.prev_train_at_station_hashes.update(pending_hashes)
                        self.prev_boards_hashes[station_code] = content_hash
                        had_success = True
                        changed_count += 1
                        total_records += len(rows_to_insert)

            _trim_cache(self.prev_train_at_station_hashes, MAX_HASH_CACHE_SIZE)

        if not recorded_in_tx:
            duration = int((time.monotonic() - start_mono) * 1000)
            status = "success" if had_success and write_error is None else "failed"
            await self.record_fetch(
                "getStationDataByCodeXML",
                total_records,
                status,
                error=write_error,
                duration_ms=duration,
            )
        if changed_count > 0:
            logger.info(
                f"station boards: {total_records} records from "
                f"{changed_count}/{len(self.station_codes)} changed stations"
            )

    async def _fetch_board_xml(self, station_code: str) -> tuple:
        """fetch station board XML, return (station_code, xml) tuple"""
        xml = await self.fetch_api(
            "getStationDataByCodeXML", {"StationCode": station_code}
        )
        return (station_code, xml)

    def _parse_station_events(
        self, station_code: str, xml: str
    ) -> Tuple[List[tuple], Dict[str, int]]:
        """parse station board XML into deduplicated row tuples and pending hashes"""
        if not xml:
            return [], {}

        root, ns = _parse_xml_root(xml)
        t_code = f"{ns}Traincode"
        t_date = f"{ns}Traindate"
        t_sch_arr = f"{ns}Scharrival"
        t_sch_dep = f"{ns}Schdepart"
        t_exp_arr = f"{ns}Exparrival"
        t_exp_dep = f"{ns}Expdepart"
        t_late = f"{ns}Late"
        t_status = f"{ns}Status"
        t_last_loc = f"{ns}Lastlocation"
        t_origin = f"{ns}Origin"
        t_dest = f"{ns}Destination"
        t_type = f"{ns}Traintype"
        t_dir = f"{ns}Direction"
        t_due = f"{ns}Duein"
        t_loc_type = f"{ns}Locationtype"
        t_orig_time = f"{ns}Origintime"
        t_dest_time = f"{ns}Destinationtime"
        t_query_time = f"{ns}Querytime"
        pending_hashes: Dict[str, int] = {}
        rows_to_insert: List[tuple] = []
        prev_hashes = self.prev_train_at_station_hashes
        try:
            for board in root:
                try:
                    fields = {
                        c.tag: c.text.strip() for c in board if c.text
                    }
                    train_code = fields.get(t_code)
                    if not train_code:
                        continue

                    train_date = fields.get(t_date, "")
                    scheduled_arrival = fields.get(t_sch_arr) or None
                    scheduled_departure = fields.get(t_sch_dep) or None
                    expected_arrival = fields.get(t_exp_arr) or None
                    expected_departure = fields.get(t_exp_dep) or None
                    late_str = fields.get(t_late)
                    if late_str:
                        try:
                            late_val = int(late_str)
                        except ValueError:
                            late_minutes = None
                        else:
                            if -60 <= late_val <= 720:
                                late_minutes = late_val
                            else:
                                late_minutes = normalize_late_minutes(
                                    late_val,
                                    scheduled_arrival,
                                    scheduled_departure,
                                    expected_arrival,
                                    expected_departure,
                                )
                    else:
                        late_minutes = None
                    status = fields.get(t_status, "")
                    last_location = fields.get(t_last_loc, "")

                    fingerprint = hash(
                        (
                            status,
                            late_minutes,
                            last_location,
                            expected_arrival,
                            expected_departure,
                        )
                    )
                    cache_key = f"{train_code}:{station_code}:{train_date}"
                    previous = pending_hashes.get(cache_key)
                    if previous is None:
                        previous = prev_hashes.get(cache_key)
                    if previous == fingerprint:
                        continue

                    due_str = fields.get(t_due)
                    if due_str:
                        try:
                            due_in = int(due_str)
                        except ValueError:
                            due_in = None
                    else:
                        due_in = None
                    values = (
                        train_code,
                        station_code,
                        train_date or None,
                        fields.get(t_origin, ""),
                        fields.get(t_dest, ""),
                        fields.get(t_type, ""),
                        fields.get(t_dir, ""),
                        status,
                        scheduled_arrival,
                        scheduled_departure,
                        expected_arrival,
                        expected_departure,
                        late_minutes,
                        last_location,
                        due_in,
                        fields.get(t_loc_type) or None,
                        fields.get(t_orig_time) or None,
                        fields.get(t_dest_time) or None,
                        fields.get(t_query_time) or None,
                    )
                except Exception as e:
                    logger.debug(f"board parse error for {station_code}: {e}")
                    continue

                rows_to_insert.append(values)
                pending_hashes[cache_key] = fingerprint
        finally:
            root.clear()
        return rows_to_insert, pending_hashes

    async def _insert_station_events(self, station_code: str, xml: str) -> int:
        """parse and insert station events for one station.

        return the committed row count. XML and storage errors reach the batch caller.
        """
        rows_to_insert, pending_hashes = self._parse_station_events(station_code, xml)
        if not rows_to_insert:
            return 0

        async with self.pool.connection() as conn:
            await _execute_batch(
                conn,
                """INSERT INTO station_events
                   (train_code, station_code, train_date,
                    origin, destination, train_type, direction,
                    status, scheduled_arrival, scheduled_departure,
                    expected_arrival, expected_departure,
                    late_minutes, last_location, due_in,
                    location_type, origin_time, destination_time,
                    query_time, fetched_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                           %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())""",
                rows_to_insert,
            )
            await conn.commit()

        self.prev_train_at_station_hashes.update(pending_hashes)
        _trim_cache(self.prev_train_at_station_hashes, MAX_HASH_CACHE_SIZE)
        return len(rows_to_insert)

    async def fetch_all_train_movements(self):
        """track full journey paths for all live trains (with dedup)"""
        start_mono = time.monotonic()
        if self.upstream_paused("getCurrentTrainsXML"):
            return

        xml = await self.fetch_api("getCurrentTrainsXML")
        if not xml:
            await self.record_fetch("getTrainMovementsXML", 0, "failed", "no trains")
            return

        try:
            root, ns = _parse_xml_root(xml)
            code_tag = f"{ns}TrainCode"
            date_tag = f"{ns}TrainDate"
            train_targets: List[Tuple[str, str]] = []
            try:
                for train in root:
                    code_el = train.find(code_tag)
                    date_el = train.find(date_tag)
                    if (
                        code_el is not None
                        and code_el.text
                        and date_el is not None
                        and date_el.text
                    ):
                        code = code_el.text.strip()
                        date = date_el.text.strip()
                        if code and date:
                            train_targets.append((code, date))
            finally:
                root.clear()
            del root, xml

            semaphore = asyncio.Semaphore(MOVEMENT_FETCH_CONCURRENCY)

            async def fetch_one(
                code: str, date: str
            ) -> Optional[
                Tuple[
                    str,
                    str,
                    int,
                    List[tuple],
                    Dict[tuple[str, str, str, int], int],
                ]
            ]:
                if self._shutdown.is_set() or self.upstream_paused(
                    "getTrainMovementsXML"
                ):
                    return None
                async with semaphore:
                    if self._shutdown.is_set() or self.upstream_paused(
                        "getTrainMovementsXML"
                    ):
                        return None
                    movement_xml = await self.fetch_api(
                        "getTrainMovementsXML",
                        {"TrainId": code, "TrainDate": date},
                    )
                    if not movement_xml:
                        return None
                    xml_hash = hash(movement_xml)
                    if self.prev_movement_xml_hashes.get((code, date)) == xml_hash:
                        return code, date, xml_hash, [], {}
                    rows, pending = self._parse_train_movements(
                        code, date, movement_xml
                    )
                    return code, date, xml_hash, rows, pending

            results = await asyncio.gather(
                *(fetch_one(code, date) for code, date in train_targets),
                return_exceptions=True,
            )
            total = 0
            skipped = 0
            parsed_batches: List[
                Tuple[
                    str,
                    str,
                    int,
                    List[tuple],
                    Dict[tuple[str, str, str, int], int],
                ]
            ] = []
            for idx, result in enumerate(results):
                results[idx] = None
                if isinstance(result, Exception):
                    logger.debug(f"movement fetch error: {result}")
                elif result is None:
                    continue
                elif not result[3]:
                    self.prev_movement_xml_hashes[(result[0], result[1])] = result[2]
                    skipped += 1
                else:
                    parsed_batches.append(result)

            movement_insert_sql = """INSERT INTO train_movements
                           (train_code, train_date, location_code,
                            location_full_name, location_order,
                            location_type, train_origin, train_destination,
                            scheduled_arrival, scheduled_departure,
                            expected_arrival, expected_departure,
                            actual_arrival, actual_departure,
                            auto_arrival, auto_departure,
                            stop_type, fetched_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                   %s, %s, %s, %s, %s, %s, %s, NOW())"""

            recorded_in_tx = False
            if parsed_batches:
                all_rows = [
                    row
                    for _, _, _, rows_to_insert, _ in parsed_batches
                    for row in rows_to_insert
                ]
                async with self.pool.connection() as conn:
                    combined_ok = False
                    try:
                        await _execute_batch(conn, movement_insert_sql, all_rows)
                        duration = int((time.monotonic() - start_mono) * 1000)
                        await self.record_fetch(
                            "getTrainMovementsXML",
                            len(all_rows),
                            "success",
                            duration_ms=duration,
                            conn=conn,
                        )
                        await conn.commit()
                        combined_ok = True
                        recorded_in_tx = True
                    except Exception:
                        if hasattr(conn, "rollback"):
                            try:
                                await conn.rollback()
                            except Exception:
                                pass

                    if combined_ok:
                        for (
                            code,
                            date,
                            xml_hash,
                            rows_to_insert,
                            pending_hashes,
                        ) in parsed_batches:
                            self.prev_movement_hashes.update(pending_hashes)
                            self.prev_movement_xml_hashes[(code, date)] = xml_hash
                            total += len(rows_to_insert)
                    else:
                        for (
                            code,
                            date,
                            xml_hash,
                            rows_to_insert,
                            pending_hashes,
                        ) in parsed_batches:
                            try:
                                await _execute_batch(
                                    conn, movement_insert_sql, rows_to_insert
                                )
                                await conn.commit()
                            except Exception as e:
                                logger.error(
                                    f"train movements fetch failed for {code}: {e}"
                                )
                                if hasattr(conn, "rollback"):
                                    try:
                                        await conn.rollback()
                                    except Exception:
                                        pass
                                continue
                            self.prev_movement_hashes.update(pending_hashes)
                            self.prev_movement_xml_hashes[(code, date)] = xml_hash
                            total += len(rows_to_insert)

                _trim_cache(self.prev_movement_hashes, MAX_HASH_CACHE_SIZE)
                _trim_cache(self.prev_movement_xml_hashes, MAX_HASH_CACHE_SIZE)

            if not recorded_in_tx:
                duration = int((time.monotonic() - start_mono) * 1000)
                await self.record_fetch(
                    "getTrainMovementsXML", total, "success", duration_ms=duration
                )
            logger.info(
                f"train movements: {total} stops inserted, {skipped} trains unchanged"
            )

        except Exception as e:
            logger.error(f"all movements fetch failed: {e}")
            await self.record_fetch("getTrainMovementsXML", 0, "failed", str(e))

    def _parse_train_movements(
        self, train_code: str, train_date: str, xml: str
    ) -> Tuple[List[tuple], Dict[tuple[str, str, str, int], int]]:
        """parse movement XML into deduplicated stop rows and pending hashes"""
        root, ns = _parse_xml_root(xml)
        t_code = f"{ns}TrainCode"
        t_date = f"{ns}TrainDate"
        t_loc_code = f"{ns}LocationCode"
        t_loc_name = f"{ns}LocationFullName"
        t_order = f"{ns}LocationOrder"
        t_loc_type = f"{ns}LocationType"
        t_origin = f"{ns}TrainOrigin"
        t_dest = f"{ns}TrainDestination"
        t_sch_arr = f"{ns}ScheduledArrival"
        t_sch_dep = f"{ns}ScheduledDeparture"
        t_exp_arr = f"{ns}ExpectedArrival"
        t_exp_dep = f"{ns}ExpectedDeparture"
        t_arr = f"{ns}Arrival"
        t_dep = f"{ns}Departure"
        t_auto_arr = f"{ns}AutoArrival"
        t_auto_dep = f"{ns}AutoDepart"
        t_stop_type = f"{ns}StopType"
        pending_hashes: Dict[tuple[str, str, str, int], int] = {}
        rows_to_insert: List[tuple] = []
        prev_hashes = self.prev_movement_hashes
        default_date = train_date.strip()
        try:
            for movement in root:
                try:
                    fields = {
                        c.tag: c.text.strip() for c in movement if c.text
                    }
                    code = fields.get(t_code)
                    if not code:
                        continue

                    location_code = fields.get(t_loc_code, "").upper()
                    stop_type = fields.get(t_stop_type) or None
                    if stop_type == "-":
                        stop_type = None
                    row_date = fields.get(t_date) or default_date
                    location_order = int(fields.get(t_order) or "0")

                    values = (
                        code,
                        row_date,
                        location_code,
                        fields.get(t_loc_name) or None,
                        location_order,
                        fields.get(t_loc_type, ""),
                        fields.get(t_origin, ""),
                        fields.get(t_dest, ""),
                        fields.get(t_sch_arr) or None,
                        fields.get(t_sch_dep) or None,
                        fields.get(t_exp_arr) or None,
                        fields.get(t_exp_dep) or None,
                        fields.get(t_arr) or None,
                        fields.get(t_dep) or None,
                        fields.get(t_auto_arr) == "1",
                        fields.get(t_auto_dep) == "1",
                        stop_type,
                    )
                except (ValueError, TypeError) as error:
                    logger.warning("invalid movement for %s: %s", train_code, error)
                    continue

                # LocationOrder distinguishes repeated visits to the same station.
                cache_key = (code, row_date, location_code, location_order)
                fingerprint = hash(values)
                previous = pending_hashes.get(cache_key)
                if previous is None:
                    previous = prev_hashes.get(cache_key)
                if previous == fingerprint:
                    continue
                rows_to_insert.append(values)
                pending_hashes[cache_key] = fingerprint
        finally:
            root.clear()
        return rows_to_insert, pending_hashes

    async def _fetch_train_movements(self, train_code: str, train_date: str) -> int:
        """get all stops for a single train's complete journey.

        returns -1 if skipped (unchanged), 0 on error, >0 for records inserted.
        """
        xml = await self.fetch_api(
            "getTrainMovementsXML", {"TrainId": train_code, "TrainDate": train_date}
        )

        if not xml:
            return 0

        try:
            xml_key = (train_code, train_date)
            xml_hash = hash(xml)
            if self.prev_movement_xml_hashes.get(xml_key) == xml_hash:
                return -1

            rows_to_insert, pending_hashes = self._parse_train_movements(
                train_code, train_date, xml
            )
            del xml

            if not rows_to_insert:
                self.prev_movement_xml_hashes[xml_key] = xml_hash
                return -1

            async with self.pool.connection() as conn:
                await _execute_batch(
                    conn,
                    """INSERT INTO train_movements
                           (train_code, train_date, location_code,
                            location_full_name, location_order,
                            location_type, train_origin, train_destination,
                            scheduled_arrival, scheduled_departure,
                            expected_arrival, expected_departure,
                            actual_arrival, actual_departure,
                            auto_arrival, auto_departure,
                            stop_type, fetched_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                   %s, %s, %s, %s, %s, %s, %s, NOW())""",
                    rows_to_insert,
                )
                await conn.commit()

            self.prev_movement_hashes.update(pending_hashes)
            self.prev_movement_xml_hashes[xml_key] = xml_hash
            _trim_cache(self.prev_movement_hashes, MAX_HASH_CACHE_SIZE)
            _trim_cache(self.prev_movement_xml_hashes, MAX_HASH_CACHE_SIZE)
            return len(rows_to_insert)

        except Exception as e:
            logger.error(f"train movements fetch failed for {train_code}: {e}")
            return 0


    async def cleanup_stale_hashes(self):
        """remove movement hashes for trains that are no longer running.
        prevents unbounded memory growth over days of operation."""
        xml = await self.fetch_api("getCurrentTrainsXML")
        if not xml:
            return

        try:
            root, ns = _parse_xml_root(xml)
            code_tag = f"{ns}TrainCode"
            date_tag = f"{ns}TrainDate"
            active_keys = set()
            active_codes = set()
            try:
                for train in root:
                    code_el = train.find(code_tag)
                    date_el = train.find(date_tag)
                    if (
                        code_el is not None
                        and code_el.text
                        and date_el is not None
                        and date_el.text
                    ):
                        code = code_el.text.strip()
                        date = date_el.text.strip()
                        if code and date:
                            active_keys.add((code, date))
                            active_codes.add(code)
            finally:
                root.clear()
            del root, xml

            stale_keys = [
                key for key in self.prev_movement_hashes
                if (key[0], key[1]) not in active_keys
            ]
            for key in stale_keys:
                del self.prev_movement_hashes[key]

            stale_xml_keys = [
                key for key in self.prev_movement_xml_hashes
                if key not in active_keys
            ]
            for key in stale_xml_keys:
                del self.prev_movement_xml_hashes[key]

            stale_hacon = set(self.prev_hacon_train_hashes.keys()) - active_codes
            for code in stale_hacon:
                del self.prev_hacon_train_hashes[code]

            stale_trains = set(self.prev_train_hashes.keys()) - active_codes
            for code in stale_trains:
                del self.prev_train_hashes[code]

            if self.station_codes:
                active_stations = set(self.station_codes)
                for code in set(self.prev_boards_hashes.keys()) - active_stations:
                    del self.prev_boards_hashes[code]

            stale_train_station_keys = []
            for key in self.prev_train_at_station_hashes:
                parts = key.split(":", 2)
                if len(parts) != 3 or (parts[0], parts[2]) not in active_keys:
                    stale_train_station_keys.append(key)

            for key in stale_train_station_keys:
                del self.prev_train_at_station_hashes[key]

            _trim_cache(self.prev_movement_hashes, MAX_HASH_CACHE_SIZE)
            _trim_cache(self.prev_movement_xml_hashes, MAX_HASH_CACHE_SIZE)
            _trim_cache(self.prev_train_at_station_hashes, MAX_HASH_CACHE_SIZE)
            _trim_cache(self.prev_hacon_train_hashes, MAX_HASH_CACHE_SIZE)
            _trim_cache(self.prev_train_hashes, MAX_HASH_CACHE_SIZE)

            if stale_keys or stale_train_station_keys or stale_trains or stale_hacon:
                logger.info(
                    f"cleaned {len(stale_keys)} stale movement hashes, "
                    f"{len(stale_train_station_keys)} stale station hashes, "
                    f"{len(self.prev_movement_hashes)} movement active, "
                    f"{len(self.prev_train_at_station_hashes)} station active"
                )
        except Exception as e:
            logger.debug(f"hash cleanup error: {e}")

    async def check_feed_health(self):
        """report feeds that stopped succeeding, and when they recover. only
        changes are reported, so an outage sends one alert, not one a minute.
        an alert the webhook didn't take is sent again on the next check"""
        ages: Dict[str, Optional[float]] = {}
        async with self.pool.connection() as conn:
            for endpoint in self.feed_thresholds:
                cursor = await conn.execute(
                    """SELECT EXTRACT(EPOCH FROM (NOW() AT TIME ZONE 'UTC') - max(fetched_at))
                       FROM fetch_history
                       WHERE endpoint = %s AND status = 'success'""",
                    (endpoint,),
                )
                row = await cursor.fetchone()
                ages[endpoint] = None if row is None or row[0] is None else float(row[0])
        stale = stale_feeds(
            ages, self.feed_thresholds, time.monotonic() - self._started_at
        )
        unsent: List[tuple[str, str]] = []
        for endpoint in sorted(self.feed_thresholds):
            previous = self._feed_health.get(endpoint, FeedHealth.HEALTHY)
            event = FeedEvent.STALE if endpoint in stale else FeedEvent.FRESH
            state = next_feed_health(previous, event)
            self._feed_health[endpoint] = state
            if state is FeedHealth.STALE_UNSENT:
                message = (
                    f"irish rail feed {endpoint} has had no successful fetch for "
                    f"{int(stale[endpoint] // 60)} min"
                )
                if previous is not state:
                    logger.error(message)
            elif state is FeedHealth.RECOVERED_UNSENT:
                message = f"irish rail feed {endpoint} is fetching again"
                if previous is not state:
                    logger.info(message)
            else:
                continue
            unsent.append((endpoint, message))

        if unsent and await self._send_feed_alert("\n".join(m for _, m in unsent)):
            for endpoint, _ in unsent:
                self._feed_health[endpoint] = next_feed_health(
                    self._feed_health[endpoint], FeedEvent.DELIVERED
                )

    async def _send_feed_alert(self, text: str) -> bool:
        """POST to the alert webhook. without one the log line is the alert"""
        if not self.feed_alert_url:
            return True
        try:
            async with self.session.post(
                self.feed_alert_url, data=text.encode()
            ) as response:
                if response.status < 300:
                    return True
                logger.warning(
                    f"feed alert webhook returned {response.status}, retrying next check"
                )
        except Exception as e:
            logger.warning(f"feed alert webhook failed: {e}, retrying next check")
        return False

    async def prune_fetch_history(self):
        """drop fetch log rows past the retention window, in batches so no
        single delete holds its locks for long"""
        deleted = 0
        while not self._shutdown.is_set():
            async with self.pool.connection() as conn:
                await self._allow_long_query(conn)
                cursor = await conn.execute(
                    """DELETE FROM fetch_history WHERE id IN (
                           SELECT id FROM fetch_history
                           WHERE fetched_at < (NOW() AT TIME ZONE 'UTC') - %s * INTERVAL '1 day'
                           ORDER BY id
                           LIMIT %s
                       )""",
                    (FETCH_HISTORY_RETENTION_DAYS, FETCH_HISTORY_DELETE_BATCH),
                )
                await conn.commit()
            deleted += cursor.rowcount
            if cursor.rowcount < FETCH_HISTORY_DELETE_BATCH:
                break
        if deleted:
            logger.info(f"pruned {deleted} fetch_history rows")


    async def _refresh_connect_api_key(self) -> Optional[str]:
        async with self.session.get(CONNECT_KEY_PAGE) as resp:
            if resp.status != 200:
                logger.warning(f"connect key page: status {resp.status}")
                return None
            match = _CONNECT_KEY_RE.search(await resp.text())
        if not match:
            logger.warning("connect key not found on irishrail.ie homepage")
            return None
        self._connect_api_key = match.group(1)
        return self._connect_api_key

    def _connect_back_off(self, retry_after: Optional[str] = None) -> None:
        self._connect_backoff_seconds = min(
            max(self._connect_backoff_seconds * 2, CONNECT_BACKOFF_START_SECONDS),
            CONNECT_BACKOFF_MAX_SECONDS,
        )
        wait = self._connect_backoff_seconds
        if retry_after and retry_after.isdigit():
            wait = max(wait, int(retry_after))
        self._connect_blocked_until = time.monotonic() + wait
        logger.warning(f"connect.irishrail.ie backing off for {wait}s")

    async def fetch_connect_json(self, path: str):
        """GET a connect.irishrail.ie path. re-reads the key once on 401/403,
        then backs off on any refusal or outage instead of retrying every poll"""
        if time.monotonic() < self._connect_blocked_until:
            return None
        for attempt in range(2):
            key = self._connect_api_key
            if key is None or attempt == 1:
                key = await self._refresh_connect_api_key()
            if key is None:
                self._connect_back_off()
                return None
            async with self.session.get(
                f"{CONNECT_BASE_URL}{path}",
                headers={"x-api-key": key, "Accept": "application/json"},
            ) as resp:
                if resp.status in (401, 403):
                    continue
                if resp.status != 200:
                    logger.warning(f"connect {path}: status {resp.status}")
                    self._connect_back_off(resp.headers.get("Retry-After"))
                    return None
                payload = await resp.json(content_type=None)
                self._connect_backoff_seconds = 0
                return payload
        self._connect_back_off()
        return None

    async def fetch_service_alerts(self):
        if time.monotonic() < self._connect_blocked_until:
            return
        start = datetime.now()
        try:
            payload = await self.fetch_connect_json("/realtime/messages")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            self._connect_back_off()
            await self.record_fetch("connect/messages", 0, "failed", str(e)[:200])
            return
        if not isinstance(payload, list):
            await self.record_fetch("connect/messages", 0, "failed", "unexpected payload")
            return

        alerts = {}
        for raw in payload:
            row = parse_service_alert(raw)
            if row:
                alerts[row["alert_key"]] = row

        if alerts:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.executemany(
                        """INSERT INTO rail_service_alerts (
                               alert_key, head, body, category, starts_at, ends_at,
                               location_codes, products, event_stops, content_hash
                           ) VALUES (
                               %(alert_key)s, %(head)s, %(body)s, %(category)s,
                               %(starts_local)s::timestamp AT TIME ZONE 'Europe/Dublin',
                               %(ends_local)s::timestamp AT TIME ZONE 'Europe/Dublin',
                               %(location_codes)s, %(products)s, %(event_stops)s::jsonb,
                               %(content_hash)s
                           )
                           ON CONFLICT (alert_key) DO UPDATE SET
                               last_seen = NOW(),
                               body = EXCLUDED.body,
                               category = EXCLUDED.category,
                               ends_at = EXCLUDED.ends_at,
                               products = EXCLUDED.products,
                               event_stops = EXCLUDED.event_stops,
                               content_hash = EXCLUDED.content_hash,
                               revisions = rail_service_alerts.revisions
                                   + (rail_service_alerts.content_hash <> EXCLUDED.content_hash)::int,
                               -- an edit, or reappearing after a gap (republished, or the
                               -- daemon was down), means the measured window was wrong
                               impact_computed_at = CASE
                                   WHEN rail_service_alerts.content_hash <> EXCLUDED.content_hash
                                     OR rail_service_alerts.last_seen < NOW() - INTERVAL '10 minutes'
                                   THEN NULL
                                   ELSE rail_service_alerts.impact_computed_at
                               END""",
                        list(alerts.values()),
                    )
                await conn.commit()

        duration = int((datetime.now() - start).total_seconds() * 1000)
        await self.record_fetch("connect/messages", len(alerts), "success", duration_ms=duration)

    async def compute_alert_impacts(self):
        """compare delays along each finished alert's corridor with the same
        window on the previous four weeks, using the hourly rollups"""
        async with self.pool.connection() as conn:
            await self._allow_long_query(conn)
            pending = await (
                await conn.execute(
                    """SELECT alert_key, location_codes, starts_at,
                              LEAST(ends_at, last_seen, starts_at + INTERVAL '24 hours'),
                              LEAST(ends_at, last_seen) <= starts_at, last_seen
                       FROM rail_service_alerts
                       WHERE impact_computed_at IS NULL
                         AND category = ANY(%s)
                         AND cardinality(location_codes) > 0
                         -- rollups rewrite the trailing two hours, wait until they settle
                         AND LEAST(ends_at, last_seen) < NOW() - INTERVAL '2 hours'
                       ORDER BY starts_at
                       LIMIT 20""",
                    (ALERT_IMPACT_CATEGORIES,),
                )
            ).fetchall()

            # every write below checks last_seen is unchanged, so a notice that
            # reappears mid-run is left for the next pass instead of being settled
            for alert_key, codes, starts_at, ends_at, never_ran, seen in pending:
                if never_ran:
                    # withdrawn, or stopped being seen, before it was due to start
                    await conn.execute(
                        """UPDATE rail_service_alerts SET
                               corridor_codes = NULL, impact_events = NULL,
                               impact_avg_late = NULL, impact_max_late = NULL,
                               baseline_avg_late = NULL, pre_avg_late = NULL,
                               pre_baseline_avg_late = NULL, impact_window_end = NULL,
                               impact_computed_at = NOW()
                           WHERE alert_key = %s AND last_seen = %s""",
                        (alert_key, seen),
                    )
                    await conn.commit()
                    continue
                await self._allow_long_query(conn)
                rows = await (
                    await conn.execute(ALERT_IMPACT_SQL, alert_impact_params(codes, starts_at, ends_at))
                ).fetchall()
                stats = {label: (n, avg, max_late) for corridor, label, n, avg, max_late in rows}
                corridor = rows[0][0] if rows else codes
                during = stats.get("during", (0, None, None))
                await conn.execute(
                    """UPDATE rail_service_alerts SET
                           corridor_codes = %s, impact_events = %s,
                           impact_avg_late = %s, impact_max_late = %s,
                           baseline_avg_late = %s, pre_avg_late = %s,
                           pre_baseline_avg_late = %s, impact_window_end = %s,
                           impact_computed_at = NOW()
                       WHERE alert_key = %s AND last_seen = %s""",
                    (
                        corridor,
                        during[0],
                        during[1],
                        during[2],
                        stats.get("baseline", (0, None, None))[1],
                        stats.get("pre", (0, None, None))[1],
                        stats.get("pre_baseline", (0, None, None))[1],
                        ends_at,
                        alert_key,
                        seen,
                    ),
                )
                await conn.commit()

            if pending:
                logger.info(f"alert impacts: {len(pending)} alerts matched to delays")

    async def rollup_rail_segments(self):
        """roll finished service days into segment and dwell totals, newest
        first, a few days per run so the backfill stays gentle"""
        async with self.pool.connection() as conn:
            await self._allow_long_query(conn)
            days = await (
                await conn.execute(
                    """SELECT d::date
                       FROM generate_series(
                           (NOW() AT TIME ZONE 'Europe/Dublin')::date - %s,
                           (NOW() AT TIME ZONE 'Europe/Dublin' - INTERVAL '28 hours')::date,
                           INTERVAL '1 day'
                       ) d
                       WHERE NOT EXISTS (
                           SELECT 1 FROM rail_segment_rollup_days r
                           WHERE r.service_date = d::date AND r.logic >= %s
                       )
                       ORDER BY d DESC
                       LIMIT %s""",
                    (RAIL_SEGMENT_LOOKBACK_DAYS, RAIL_SEGMENT_LOGIC, RAIL_SEGMENT_DAYS_PER_RUN),
                )
            ).fetchall()
            # end the implicit transaction so each day below commits on its own
            # and its ON COMMIT DROP temp table goes with it
            await conn.commit()

            for (service_date,) in days:
                params = rail_day_params(service_date)
                async with conn.transaction():
                    await self._allow_long_query(conn)
                    await conn.execute(
                        "DELETE FROM rail_segment_delay_hourly WHERE service_date = %s",
                        (service_date,),
                    )
                    await conn.execute(
                        "DELETE FROM rail_dwell_delay_hourly WHERE service_date = %s",
                        (service_date,),
                    )
                    await conn.execute(RAIL_CALLS_SQL, params)
                    segments = await conn.execute(RAIL_SEGMENT_INSERT_SQL, params)
                    await conn.execute(RAIL_DWELL_INSERT_SQL, params)
                    await conn.execute(
                        """INSERT INTO rail_segment_rollup_days (service_date, legs, logic)
                           VALUES (%s, %s, %s)
                           ON CONFLICT (service_date) DO UPDATE SET
                               legs = EXCLUDED.legs, logic = EXCLUDED.logic,
                               computed_at = NOW()""",
                        (service_date, segments.rowcount, RAIL_SEGMENT_LOGIC),
                    )
                logger.info(f"rail segments {service_date}: {segments.rowcount} segment-hours")


    async def refresh_delay_history_rollups(self):
        """Recompute only recent mutable hourly history buckets."""
        async with self.pool.connection() as conn:
            await self._allow_long_query(conn)
            cursor = await conn.execute(
                """INSERT INTO delay_history_hourly (
                       bucket, scope_code, avg_late_minutes, p95_late_minutes,
                       max_late_minutes, on_time_pct, event_count, refreshed_at
                   )
                   SELECT
                       date_trunc('hour', fetched_at),
                       CASE WHEN GROUPING(station_code) = 1 THEN '' ELSE station_code END,
                       AVG(late_minutes)::float8,
                       percentile_cont(0.95) WITHIN GROUP (ORDER BY late_minutes)::float8,
                       MAX(late_minutes),
                       (COUNT(*) FILTER (WHERE late_minutes <= 5) * 100.0 / COUNT(*))::float8,
                       COUNT(*),
                       NOW()
                   FROM station_events
                   WHERE fetched_at >= date_trunc('hour', NOW()) - INTERVAL '2 hours'
                       AND late_minutes IS NOT NULL
                       AND station_code IS NOT NULL
                       AND NOT (
                           ABS(late_minutes) > 720
                           OR (
                               late_minutes < -60
                               AND COALESCE(expected_arrival, expected_departure) IS NOT NULL
                               AND COALESCE(NULLIF(scheduled_arrival, TIME '00:00'), NULLIF(scheduled_departure, TIME '00:00'), scheduled_arrival, scheduled_departure) IS NOT NULL
                               AND COALESCE(expected_arrival, expected_departure) < COALESCE(NULLIF(scheduled_arrival, TIME '00:00'), NULLIF(scheduled_departure, TIME '00:00'), scheduled_arrival, scheduled_departure)
                           )
                       )
                   GROUP BY GROUPING SETS (
                       (date_trunc('hour', fetched_at), station_code),
                       (date_trunc('hour', fetched_at))
                   )
                   ON CONFLICT (scope_code, bucket) DO UPDATE SET
                       avg_late_minutes = EXCLUDED.avg_late_minutes,
                       p95_late_minutes = EXCLUDED.p95_late_minutes,
                       max_late_minutes = EXCLUDED.max_late_minutes,
                       on_time_pct = EXCLUDED.on_time_pct,
                       event_count = EXCLUDED.event_count,
                       refreshed_at = EXCLUDED.refreshed_at"""
            )
            await conn.commit()
            logger.info(f"history rollups: {cursor.rowcount} hourly scopes refreshed")

    def _write_heartbeat(self) -> None:
        payload = f"{self._last_iteration_at:.3f} {time.time():.3f}\n"
        temporary = self.heartbeat_path.with_name(self.heartbeat_path.name + ".tmp")
        temporary.write_text(payload, encoding="utf-8")
        temporary.replace(self.heartbeat_path)

    async def _heartbeat(self) -> None:
        while not self._shutdown.is_set():
            try:
                self._write_heartbeat()
            except Exception as error:
                logger.warning(f"heartbeat write failed: {error}")
            if await self._pause(HEARTBEAT_INTERVAL_SECONDS):
                break

    async def _pause(self, seconds: float) -> bool:
        """wait out the interval. True when shutdown won the race"""
        try:
            await asyncio.wait_for(self._shutdown.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def schedule_task(self, name: str, func, interval_seconds: int):
        """repeatedly call a function at fixed intervals, respecting shutdown"""
        logger.info(f"starting task '{name}' every {interval_seconds}s")
        budget = self._task_budgets.get(name, task_budget(name))

        while not self._shutdown.is_set():
            try:
                await asyncio.wait_for(func(), timeout=budget)
            except asyncio.TimeoutError:
                logger.error(f"task {name} exceeded {budget:.0f}s and was abandoned")
            except Exception as error:
                logger.error(f"task {name} error: {error}")
                await self._recover_pool(error)
            self._last_iteration_at = time.time()
            wait = poll_interval(name, interval_seconds, bool(self.station_codes))
            if await self._pause(wait):
                break

        logger.info(f"task '{name}' stopped")

    async def run(self):
        """start the daemon: init stations, then spawn background tasks"""
        await self.init()
        if self.pool is None:
            await self.close()
            return

        loop = asyncio.get_running_loop()
        self._install_signal_handlers(loop)
        self._last_iteration_at = time.time()

        try:
            tasks = [asyncio.create_task(self._heartbeat())]
            logger.info("initializing stations...")
            try:
                await asyncio.wait_for(
                    self.fetch_stations(), timeout=task_budget("stations")
                )
            except asyncio.TimeoutError:
                logger.error("initial station fetch exceeded its budget")
            except Exception as error:
                logger.error(f"initial station fetch failed: {error}")
            self._last_iteration_at = time.time()

            tasks.extend([
                asyncio.create_task(self.schedule_task("trains", self.fetch_trains, 5)),
                asyncio.create_task(self.schedule_task("hacon", self.fetch_hacon, 5)),
                asyncio.create_task(
                    self.schedule_task("boards", self.fetch_all_station_boards, 5)
                ),
                asyncio.create_task(
                    self.schedule_task("movements", self.fetch_all_train_movements, 60)
                ),
                asyncio.create_task(
                    self.schedule_task("stations", self.fetch_stations, 86400)
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "hash-cleanup", self.cleanup_stale_hashes, HASH_CLEANUP_INTERVAL
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "history-rollups", self.refresh_delay_history_rollups, 300
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "fetch-history-retention", self.prune_fetch_history, 3600
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "feed-health", self.check_feed_health, FEED_HEALTH_INTERVAL
                    )
                ),
                asyncio.create_task(
                    self.schedule_task("alert-impacts", self.compute_alert_impacts, 900)
                ),
                asyncio.create_task(
                    self.schedule_task("rail-segments", self.rollup_rail_segments, 3600)
                ),
            ])

            if RAIL_NOTICES_ENABLED:
                tasks.append(
                    asyncio.create_task(
                        self.schedule_task("service-alerts", self.fetch_service_alerts, 120)
                    )
                )

            if self.context:
                context = self.context
                for name, func, interval in (
                    ("weather-live", context.fetch_live_weather, 1800),
                    ("weather-warnings", context.fetch_weather_warnings, 600),
                    # one station per run, a 304 when its file hasn't changed
                    ("weather-archive", context.import_weather_archive, 600),
                    ("tii-sites", context.refresh_tii_sites, 3600),
                    ("tii-weekly", context.refresh_tii_weekly, 3600),
                    ("tii-yearly", context.refresh_tii_yearly, 3600),
                    ("tii-bulk", context.backfill_tii_daily_class, 3600),
                ):
                    tasks.append(asyncio.create_task(self.schedule_task(name, func, interval)))

            logger.info("daemon running - all tasks started")
            await asyncio.gather(*tasks)

        except Exception as e:
            logger.error(f"daemon error: {e}")
        finally:
            await self.close()


async def main():
    db_url = os.environ["DATABASE_URL"]

    daemon = IrishRailDaemon(db_url)
    await daemon.run()


if __name__ == "__main__":
    asyncio.run(main())
