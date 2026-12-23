"""Station coordinates for stations the API places at 0,0."""

import json
import logging
from pathlib import Path
from typing import Dict

from rail.parsing import is_valid_irish_coordinate, parse_float_or_none

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_STATIONS_FILE = PROJECT_ROOT / "network_graphs" / "irish_rail_stations.json"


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
        lat = parse_float_or_none(str(station.get("latitude", "")))
        lon = parse_float_or_none(str(station.get("longitude", "")))
        if code and is_valid_irish_coordinate(lat, lon):
            coords[code] = (lat, lon)
    return coords
