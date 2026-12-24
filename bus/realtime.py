"""Parse trip updates and vehicle positions from a GTFS-Realtime feed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from bus.common import DatabaseRow
from bus.identity import (
    make_trip_key,
    make_vehicle_key,
    normalized_start_time,
    stop_update_fields_hash,
    vehicle_position_fields_hash,
)
from bus.values import (
    as_items,
    as_mapping,
    enum_text,
    get_field,
    is_true,
    optional_float,
    optional_int,
    optional_text,
    parse_service_date,
    parse_timestamp,
    read_congestion_level,
    read_occupancy_status,
    read_stop_schedule_relationship,
    read_trip_schedule_relationship,
    read_vehicle_stop_status,
)


def _normalized_incrementality(value: object) -> str:
    incrementality = enum_text(value)
    if incrementality in {None, "0", "FULL_DATASET"}:
        return "FULL_DATASET"
    if incrementality in {"1", "DIFFERENTIAL"}:
        return "DIFFERENTIAL"
    return incrementality


@dataclass(frozen=True, slots=True)
class ParsedTripFreshness:
    service_date: date | None
    trip_instance_key: str
    trip_id: str | None
    route_id: str | None
    source_timestamp: datetime | None
    schedule_relationship: str

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.trip_instance_key,
            fetched_at,
            self.source_timestamp,
            self.schedule_relationship,
        )


@dataclass(frozen=True, slots=True)
class ParsedStopUpdate:
    entity_id: str | None
    trip_id: str | None
    route_id: str | None
    service_date: date | None
    vehicle_id: str | None
    trip_instance_key: str
    stop_id: str | None
    stop_sequence: int | None
    schedule_relationship: str | None
    arrival_time: datetime | None
    departure_time: datetime | None
    arrival_delay_seconds: int | None
    departure_delay_seconds: int | None
    update_hash: str
    source_timestamp: datetime | None

    @property
    def state_key(self) -> tuple[object, ...]:
        """Identity used to compare this stop with the previous poll."""

        return (self.trip_instance_key, self.stop_key)

    @property
    def stop_key(self) -> str:
        if self.stop_sequence is not None:
            return f"sequence:{self.stop_sequence}"
        if self.stop_id is not None:
            return f"stop_id:{self.stop_id}"
        return "unknown"

    @property
    def delay_seconds(self) -> int | None:
        if self.departure_delay_seconds is not None:
            return self.departure_delay_seconds
        return self.arrival_delay_seconds

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.entity_id,
            self.trip_id,
            self.route_id,
            self.service_date,
            self.vehicle_id,
            self.trip_instance_key,
            self.stop_id,
            self.stop_sequence,
            self.schedule_relationship,
            self.arrival_time,
            self.departure_time,
            self.arrival_delay_seconds,
            self.departure_delay_seconds,
            self.update_hash,
            self.source_timestamp,
            fetched_at,
            fetched_at,
        )


@dataclass(frozen=True, slots=True)
class ParsedVehiclePosition:
    entity_id: str | None
    vehicle_instance_key: str
    vehicle_id: str | None
    vehicle_label: str | None
    license_plate: str | None
    trip_instance_key: str
    trip_id: str | None
    route_id: str | None
    service_date: date | None
    schedule_relationship: str
    latitude: float | None
    longitude: float | None
    bearing: float | None
    speed: float | None
    current_stop_sequence: int | None
    stop_id: str | None
    current_status: str | None
    congestion_level: str | None
    occupancy_status: str | None
    occupancy_percentage: int | None
    update_hash: str
    source_timestamp: datetime | None

    def database_row(self, feed_version_id: int, fetched_at: datetime) -> DatabaseRow:
        return (
            feed_version_id,
            self.vehicle_instance_key,
            self.entity_id,
            self.vehicle_id,
            self.vehicle_label,
            self.license_plate,
            self.trip_instance_key,
            self.trip_id,
            self.route_id,
            self.service_date,
            self.schedule_relationship,
            self.latitude,
            self.longitude,
            self.bearing,
            self.speed,
            self.current_stop_sequence,
            self.stop_id,
            self.current_status,
            self.congestion_level,
            self.occupancy_status,
            self.occupancy_percentage,
            self.update_hash,
            self.source_timestamp,
            fetched_at,
            fetched_at,
        )


@dataclass(frozen=True, slots=True)
class ParsedRealtimeFeed:
    incrementality: str
    stop_updates: tuple[ParsedStopUpdate, ...]
    trip_freshness: tuple[ParsedTripFreshness, ...]
    vehicle_positions: tuple[ParsedVehiclePosition, ...]


def _parse_trip_update_entity(
    entity: Mapping[str, Any],
    trip_update: Mapping[str, Any],
    header_timestamp: datetime | None,
) -> tuple[ParsedTripFreshness, list[ParsedStopUpdate]]:
    trip = as_mapping(get_field(trip_update, "trip"))
    vehicle = as_mapping(get_field(trip_update, "vehicle"))
    entity_id = optional_text(get_field(entity, "id"))
    trip_id = optional_text(get_field(trip, "tripId"))
    route_id = optional_text(get_field(trip, "routeId"))
    service_date = parse_service_date(get_field(trip, "startDate"))
    start_time = normalized_start_time(get_field(trip, "startTime"))
    vehicle_id = optional_text(get_field(vehicle, "id"))
    trip_relationship = read_trip_schedule_relationship(get_field(trip, "scheduleRelationship"))
    source_timestamp = (
        parse_timestamp(get_field(trip_update, "timestamp")) or header_timestamp
    )
    instance_key = make_trip_key(
        entity_id,
        trip_id,
        route_id,
        service_date,
        start_time,
        vehicle_id,
    )
    freshness = ParsedTripFreshness(
        service_date=service_date,
        trip_instance_key=instance_key,
        trip_id=trip_id,
        route_id=route_id,
        source_timestamp=source_timestamp,
        schedule_relationship=trip_relationship,
    )
    updates: list[ParsedStopUpdate] = []

    for raw_stop_update in as_items(get_field(trip_update, "stopTimeUpdate")):
        stop_update = as_mapping(raw_stop_update)
        if stop_update is None:
            continue

        arrival = as_mapping(get_field(stop_update, "arrival"))
        departure = as_mapping(get_field(stop_update, "departure"))
        stop_id = optional_text(get_field(stop_update, "stopId"))
        stop_sequence = optional_int(get_field(stop_update, "stopSequence"))
        relationship = (
            read_stop_schedule_relationship(get_field(stop_update, "scheduleRelationship"))
            or trip_relationship
        )
        arrival_time = parse_timestamp(get_field(arrival, "time"))
        departure_time = parse_timestamp(get_field(departure, "time"))
        arrival_delay = optional_int(get_field(arrival, "delay"))
        departure_delay = optional_int(get_field(departure, "delay"))
        updates.append(
            ParsedStopUpdate(
                entity_id=entity_id,
                trip_id=trip_id,
                route_id=route_id,
                service_date=service_date,
                vehicle_id=vehicle_id,
                trip_instance_key=instance_key,
                stop_id=stop_id,
                stop_sequence=stop_sequence,
                schedule_relationship=relationship,
                arrival_time=arrival_time,
                departure_time=departure_time,
                arrival_delay_seconds=arrival_delay,
                departure_delay_seconds=departure_delay,
                update_hash=stop_update_fields_hash(
                    trip_id,
                    route_id,
                    service_date,
                    vehicle_id,
                    instance_key,
                    stop_id,
                    stop_sequence,
                    relationship,
                    arrival_time,
                    departure_time,
                    arrival_delay,
                    departure_delay,
                ),
                source_timestamp=source_timestamp,
            )
        )

    return freshness, updates


def _parse_vehicle_position_entity(
    entity: Mapping[str, Any],
    vehicle_position: Mapping[str, Any],
    header_timestamp: datetime | None,
) -> ParsedVehiclePosition:
    trip = as_mapping(get_field(vehicle_position, "trip"))
    vehicle = as_mapping(get_field(vehicle_position, "vehicle"))
    position = as_mapping(get_field(vehicle_position, "position"))
    entity_id = optional_text(get_field(entity, "id"))
    trip_id = optional_text(get_field(trip, "tripId"))
    route_id = optional_text(get_field(trip, "routeId"))
    service_date = parse_service_date(get_field(trip, "startDate"))
    start_time = normalized_start_time(get_field(trip, "startTime"))
    schedule_relationship = read_trip_schedule_relationship(
        get_field(trip, "scheduleRelationship")
    )
    vehicle_id = optional_text(get_field(vehicle, "id"))
    vehicle_label = optional_text(get_field(vehicle, "label"))
    license_plate = optional_text(get_field(vehicle, "licensePlate"))
    trip_key = make_trip_key(
        entity_id,
        trip_id,
        route_id,
        service_date,
        start_time,
        vehicle_id,
    )
    vehicle_key = make_vehicle_key(vehicle_id, vehicle_label, entity_id, trip_key)
    source_timestamp = (
        parse_timestamp(get_field(vehicle_position, "timestamp")) or header_timestamp
    )
    latitude = optional_float(get_field(position, "latitude"))
    longitude = optional_float(get_field(position, "longitude"))
    # Dublin Bus sends 0, 0 for a vehicle without a fix, hundreds of buses at
    # once on 26 November 2026. the rest of the entity is still current
    if latitude == 0 and longitude == 0:
        latitude = longitude = None
    bearing = optional_float(get_field(position, "bearing"))
    speed = optional_float(get_field(position, "speed"))
    current_stop_sequence = optional_int(get_field(vehicle_position, "currentStopSequence"))
    stop_id = optional_text(get_field(vehicle_position, "stopId"))
    current_status = read_vehicle_stop_status(get_field(vehicle_position, "currentStatus"))
    congestion_level = read_congestion_level(get_field(vehicle_position, "congestionLevel"))
    occupancy_status = read_occupancy_status(get_field(vehicle_position, "occupancyStatus"))
    occupancy_percentage = optional_int(get_field(vehicle_position, "occupancyPercentage"))
    return ParsedVehiclePosition(
        entity_id=entity_id,
        vehicle_instance_key=vehicle_key,
        vehicle_id=vehicle_id,
        vehicle_label=vehicle_label,
        license_plate=license_plate,
        trip_instance_key=trip_key,
        trip_id=trip_id,
        route_id=route_id,
        service_date=service_date,
        schedule_relationship=schedule_relationship,
        latitude=latitude,
        longitude=longitude,
        bearing=bearing,
        speed=speed,
        current_stop_sequence=current_stop_sequence,
        stop_id=stop_id,
        current_status=current_status,
        congestion_level=congestion_level,
        occupancy_status=occupancy_status,
        occupancy_percentage=occupancy_percentage,
        update_hash=vehicle_position_fields_hash(
            vehicle_key,
            vehicle_id,
            vehicle_label,
            license_plate,
            trip_key,
            trip_id,
            route_id,
            service_date,
            schedule_relationship,
            latitude,
            longitude,
            bearing,
            speed,
            current_stop_sequence,
            stop_id,
            current_status,
            congestion_level,
            occupancy_status,
            occupancy_percentage,
        ),
        source_timestamp=source_timestamp,
    )


def parse_realtime_feed(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> ParsedRealtimeFeed:
    """Normalize TripUpdates and VehiclePositions from one FeedMessage."""

    if isinstance(payload, (str, bytes, bytearray)):
        try:
            decoded = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("GTFS-Realtime response is not valid JSON") from error
    else:
        decoded = payload

    if not isinstance(decoded, Mapping):
        raise ValueError("GTFS-Realtime response must be a JSON object")

    header = as_mapping(get_field(decoded, "header"))
    header_timestamp = parse_timestamp(get_field(header, "timestamp"))
    incrementality = _normalized_incrementality(get_field(header, "incrementality"))
    updates: list[ParsedStopUpdate] = []
    trip_freshness: dict[str, ParsedTripFreshness] = {}
    vehicle_positions: list[ParsedVehiclePosition] = []

    for raw_entity in as_items(get_field(decoded, "entity", "entities")):
        entity = as_mapping(raw_entity)
        if entity is None or is_true(get_field(entity, "isDeleted")):
            continue

        trip_update = as_mapping(get_field(entity, "tripUpdate"))
        if trip_update is not None:
            freshness, entity_updates = _parse_trip_update_entity(
                entity, trip_update, header_timestamp
            )
            trip_freshness[freshness.trip_instance_key] = freshness
            updates.extend(entity_updates)

        vehicle_position = as_mapping(get_field(entity, "vehicle"))
        if vehicle_position is not None:
            vehicle_positions.append(
                _parse_vehicle_position_entity(
                    entity, vehicle_position, header_timestamp
                )
            )

    return ParsedRealtimeFeed(
        incrementality=incrementality,
        stop_updates=tuple(updates),
        trip_freshness=tuple(trip_freshness.values()),
        vehicle_positions=tuple(vehicle_positions),
    )


def parse_trip_updates(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedStopUpdate]:
    """Normalize stop updates from a GTFS-Realtime JSON FeedMessage.

    Generated protobuf JSON is normally camelCase, while some gateways return
    snake_case or PascalCase. Key lookup ignores case and separators. Invalid
    optional scalar values become ``None`` rather than dropping the entity.
    """

    return list(parse_realtime_feed(payload).stop_updates)


def parse_vehicle_positions(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedVehiclePosition]:
    """Normalize vehicle positions from a GTFS-Realtime JSON FeedMessage."""

    return list(parse_realtime_feed(payload).vehicle_positions)
