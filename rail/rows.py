"""Turn API elements into rows, next to the INSERT that stores them."""

import xml.etree.ElementTree as ET
from typing import Dict, Optional

from rail.parsing import (
    extract_text,
    normalize_late_minutes,
    parse_hacon_datetime,
    stable_hash,
    to_bool,
    to_int_or_none,
    to_irish_coordinate_pair,
    to_time_or_none,
)

STATION_UPSERT_SQL = """INSERT INTO stations
    (station_code, station_id, station_desc, station_alias,
     latitude, longitude, updated_at)
    VALUES (%s, %s, %s, %s, %s, %s, NOW())
    ON CONFLICT(station_code) DO UPDATE SET
        station_id = EXCLUDED.station_id,
        station_desc = EXCLUDED.station_desc,
        station_alias = EXCLUDED.station_alias,
        latitude = CASE WHEN EXCLUDED.latitude IS NULL
            OR EXCLUDED.longitude IS NULL
            THEN stations.latitude ELSE EXCLUDED.latitude END,
        longitude = CASE WHEN EXCLUDED.latitude IS NULL
            OR EXCLUDED.longitude IS NULL
            THEN stations.longitude ELSE EXCLUDED.longitude END,
        updated_at = NOW()"""

TRAIN_INSERT_SQL = """INSERT INTO train_snapshots
    (train_code, train_status, latitude, longitude,
     train_date, direction, public_message, train_type,
     fetched_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())"""

HACON_INSERT_SQL = """INSERT INTO train_snapshots_hacon
    (train_code, train_status, latitude, longitude, train_date,
     direction, last_location_type, last_location, next_location,
     difference_seconds, train_origin, train_destination,
     train_origin_time, train_destination_time,
     scheduled_departure, scheduled_arrival, fetched_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, NOW())"""

STATION_EVENT_INSERT_SQL = """INSERT INTO station_events
    (train_code, station_code, train_date,
     origin, destination, train_type, direction,
     status, scheduled_arrival, scheduled_departure,
     expected_arrival, expected_departure,
     late_minutes, last_location, due_in,
     location_type, origin_time, destination_time,
     query_time, fetched_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())"""

_MOVEMENT_VALUES = """INSERT INTO {table}
    (train_code, train_date, location_code,
     location_full_name, location_order,
     location_type, train_origin, train_destination,
     scheduled_arrival, scheduled_departure,
     expected_arrival, expected_departure,
     actual_arrival, actual_departure,
     auto_arrival, auto_departure,
     stop_type, fetched_at{columns})
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, {fetched})"""
MOVEMENT_INSERT_SQL = _MOVEMENT_VALUES.format(table="train_movements", columns="", fetched="NOW()")
BACKFILL_INSERT_SQL = _MOVEMENT_VALUES.format(
    table="rail_backfill_calls", columns=", run_id", fetched="%s, %s"
)


def station_row(
    station: ET.Element, known_coords: Dict[str, tuple[float, float]]
) -> Optional[tuple]:
    code = extract_text(station, "StationCode").upper()
    if not code:
        return None

    lat, lon = to_irish_coordinate_pair(
        extract_text(station, "StationLatitude", "0"),
        extract_text(station, "StationLongitude", "0"),
    )
    if lat is None or lon is None:
        lat, lon = known_coords.get(code, (lat, lon))

    return (
        code,
        extract_text(station, "StationId"),
        extract_text(station, "StationDesc"),
        extract_text(station, "StationAlias"),
        lat,
        lon,
    )


def hacon_fingerprint(fields: Dict[str, str]) -> str:
    """hash of the fields that move. status and direction barely change"""
    return stable_hash(
        fields.get("TrainStatus", ""),
        fields.get("TrainLatitude", ""),
        fields.get("TrainLongitude", ""),
        fields.get("LastLocation", ""),
        fields.get("LastLocationType", ""),
        fields.get("NextLocation", ""),
        fields.get("Difference", ""),
    )


def hacon_row(fields: Dict[str, str]) -> tuple:
    lat, lon = to_irish_coordinate_pair(
        fields.get("TrainLatitude") or "0",
        fields.get("TrainLongitude") or "0",
    )
    return (
        fields["TrainCode"],
        fields.get("TrainStatus") or None,
        lat,
        lon,
        fields.get("TrainDate") or None,
        fields.get("Direction") or None,
        fields.get("LastLocationType") or None,
        fields.get("LastLocation") or None,
        fields.get("NextLocation") or None,
        to_int_or_none(fields.get("Difference", "")),
        fields.get("TrainOrigin") or None,
        fields.get("TrainDestination") or None,
        parse_hacon_datetime(fields.get("TrainOriginTime", "")),
        parse_hacon_datetime(fields.get("TrainDestinationTime", "")),
        parse_hacon_datetime(fields.get("ScheduledDeparture", "")),
        parse_hacon_datetime(fields.get("ScheduledArrival", "")),
    )


def station_event_row(fields: Dict[str, str], station_code: str) -> tuple[str, str, tuple]:
    """one train on a station board, as its dedup key, content hash and row"""
    train_code = fields["Traincode"]
    train_date = fields.get("Traindate", "")
    query_time = fields.get("Querytime", "")
    scheduled_arrival = to_time_or_none(fields.get("Scharrival", ""))
    scheduled_departure = to_time_or_none(fields.get("Schdepart", ""))
    expected_arrival = to_time_or_none(fields.get("Exparrival", ""))
    expected_departure = to_time_or_none(fields.get("Expdepart", ""))
    late_minutes = normalize_late_minutes(
        to_int_or_none(fields.get("Late", "")),
        scheduled_arrival,
        scheduled_departure,
        expected_arrival,
        expected_departure,
    )
    status = fields.get("Status", "")
    last_location = fields.get("Lastlocation", "")

    fingerprint = stable_hash(
        status,
        late_minutes,
        last_location,
        expected_arrival,
        expected_departure,
    )
    cache_key = f"{train_code}:{station_code}:{train_date}"
    row = (
        train_code,
        station_code,
        train_date or None,
        fields.get("Origin", ""),
        fields.get("Destination", ""),
        fields.get("Traintype", ""),
        fields.get("Direction", ""),
        status,
        scheduled_arrival,
        scheduled_departure,
        expected_arrival,
        expected_departure,
        late_minutes,
        last_location,
        to_int_or_none(fields.get("Duein", "")),
        fields.get("Locationtype") or None,
        to_time_or_none(fields.get("Origintime", "")),
        to_time_or_none(fields.get("Destinationtime", "")),
        to_time_or_none(query_time),
    )
    return cache_key, fingerprint, row


def movement_row(movement: ET.Element, train_date: str) -> Optional[tuple]:
    """one stop of a journey, or None without a train code.
    raises ValueError when LocationOrder is not a number"""
    code = extract_text(movement, "TrainCode").strip()
    if not code:
        return None

    location_code = extract_text(movement, "LocationCode").strip().upper()
    stop_type = extract_text(movement, "StopType") or None
    if stop_type == "-":
        stop_type = None

    return (
        code,
        (extract_text(movement, "TrainDate") or train_date).strip(),
        location_code,
        extract_text(movement, "LocationFullName") or None,
        int(extract_text(movement, "LocationOrder", "0") or "0"),
        extract_text(movement, "LocationType"),
        extract_text(movement, "TrainOrigin"),
        extract_text(movement, "TrainDestination"),
        to_time_or_none(extract_text(movement, "ScheduledArrival")),
        to_time_or_none(extract_text(movement, "ScheduledDeparture")),
        to_time_or_none(extract_text(movement, "ExpectedArrival")),
        to_time_or_none(extract_text(movement, "ExpectedDeparture")),
        to_time_or_none(extract_text(movement, "Arrival")),
        to_time_or_none(extract_text(movement, "Departure")),
        to_bool(extract_text(movement, "AutoArrival")),
        to_bool(extract_text(movement, "AutoDepart")),
        stop_type,
    )
