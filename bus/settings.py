"""Feed URLs and environment settings."""

from __future__ import annotations

import os

DEFAULT_GTFS_URL = (
    "https://www.transportforireland.ie/transitData/Data/GTFS_Realtime.zip"
)
DEFAULT_TRIP_UPDATES_URL = "https://api.nationaltransport.ie/gtfsr/v2/gtfsr?format=json"
DEFAULT_VEHICLES_URL = "https://api.nationaltransport.ie/gtfsr/v2/Vehicles?format=json"
DEFAULT_ALERTS_URL = "https://api.nationaltransport.ie/gtfsr/v2/Alerts?format=json"
MIN_REALTIME_INTERVAL_SECONDS = 60
DEFAULT_STATIC_REFRESH_SECONDS = 86_400


def positive_int_environment(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


def binary_environment(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    if value not in ("0", "1"):
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1"


def trip_updates_url_from_environment() -> str:
    """Prefer the explicit URL setting, then the legacy name."""

    return (
        os.getenv("NTA_TRIP_UPDATES_URL")
        or os.getenv("NTA_GTFSR_URL")
        or DEFAULT_TRIP_UPDATES_URL
    )


def vehicles_url_from_environment() -> str:
    return os.getenv("NTA_VEHICLES_URL") or DEFAULT_VEHICLES_URL


def alerts_url_from_environment() -> str | None:
    """empty NTA_ALERTS_URL turns alert polling off"""

    value = os.getenv("NTA_ALERTS_URL")
    if value is None:
        return DEFAULT_ALERTS_URL
    return value.strip() or None
