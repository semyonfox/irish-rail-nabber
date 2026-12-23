"""Clean the text values in Irish Rail XML responses."""

import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Dict, Optional

IE_LAT_MIN = 51.0
IE_LAT_MAX = 56.0
IE_LON_MIN = -11.0
IE_LON_MAX = -5.0


def parse_xml(xml_str: str) -> ET.Element:
    """strip namespaces and parse XML"""
    xml_content = xml_str.replace("xmlns=", "xmlnamespace=")
    return ET.fromstring(xml_content)


def children_text(element: ET.Element) -> Dict[str, str]:
    """Index direct child tag texts in a single pass."""
    return {
        child.tag: child.text.strip() if child.text else ""
        for child in element
    }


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


def parse_float_or_none(val: str) -> Optional[float]:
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
    lat = parse_float_or_none(lat_val)
    lon = parse_float_or_none(lon_val)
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


def parse_hacon_datetime(val: str) -> Optional[datetime]:
    """parse HACON dd/MM/yyyy HH:mm:ss timestamps.

    returns None for the 01/01/1900 default sentinel — that date is the .NET
    DateTime default and cannot be a real Irish Rail timestamp under any
    circumstance, so we clean it at ingest. (this is the one place we deviate
    from "store exactly what the API sends" because the sentinel is unambiguous,
    unlike the 00:00 sentinel in other endpoints which collides with real
    midnight services.)"""
    if not val or not val.strip():
        return None
    val = val.strip()
    if val.startswith("01/01/1900"):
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


def elapsed_ms(start: datetime) -> int:
    return int((datetime.now() - start).total_seconds() * 1000)


def stable_hash(*args) -> str:
    """deterministic hash from multiple values. returns hex digest.
    unlike Python's hash(), this is stable across process restarts."""
    h = hashlib.md5()
    for arg in args:
        h.update(str(arg).encode("utf-8"))
    return h.hexdigest()
