"""Keep the realtime rows that belong to bus routes in the active timetable."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from bus.common import BUS_ROUTE_TYPES
from bus.identity import stop_update_fields_hash, vehicle_position_fields_hash
from bus.realtime import (
    ParsedRealtimeFeed,
    ParsedStopUpdate,
    ParsedTripFreshness,
    ParsedVehiclePosition,
)


@dataclass(frozen=True, slots=True)
class ActiveBusIds:
    feed_version_id: int
    route_ids: frozenset[str]
    trip_routes: Mapping[str, str]


_DYNAMIC_TRIP_RELATIONSHIPS = frozenset(
    {
        "ADDED",
        "UNSCHEDULED",
        "CANCELED",
        "REPLACEMENT",
        "DUPLICATED",
        "DELETED",
        "NEW",
    }
)


def _resolve_bus_route(
    trip_id: str | None,
    route_id: str | None,
    schedule_relationship: str,
    bus_ids: ActiveBusIds,
) -> str | None:
    if trip_id is not None and trip_id in bus_ids.trip_routes:
        return bus_ids.trip_routes[trip_id]
    if (
        route_id in bus_ids.route_ids
        and schedule_relationship in _DYNAMIC_TRIP_RELATIONSHIPS
    ):
        return route_id
    return None


def filter_bus_realtime_feed(
    feed: ParsedRealtimeFeed, bus_ids: ActiveBusIds
) -> ParsedRealtimeFeed:
    """Keep static bus trips plus dynamic trips on known bus routes."""

    accepted_trip_keys: dict[str, str] = {}
    freshness: list[ParsedTripFreshness] = []
    for trip in feed.trip_freshness:
        route_id = _resolve_bus_route(
            trip.trip_id,
            trip.route_id,
            trip.schedule_relationship,
            bus_ids,
        )
        if route_id is None:
            continue
        accepted_trip_keys[trip.trip_instance_key] = route_id
        freshness.append(trip if trip.route_id == route_id else replace(trip, route_id=route_id))

    stop_updates: list[ParsedStopUpdate] = []
    for update in feed.stop_updates:
        route_id = accepted_trip_keys.get(update.trip_instance_key)
        if route_id is None:
            continue
        if update.route_id == route_id:
            stop_updates.append(update)
            continue
        stop_updates.append(
            replace(
                update,
                route_id=route_id,
                update_hash=stop_update_fields_hash(
                    update.trip_id,
                    route_id,
                    update.service_date,
                    update.vehicle_id,
                    update.trip_instance_key,
                    update.stop_id,
                    update.stop_sequence,
                    update.schedule_relationship,
                    update.arrival_time,
                    update.departure_time,
                    update.arrival_delay_seconds,
                    update.departure_delay_seconds,
                ),
            )
        )
    vehicle_positions: list[ParsedVehiclePosition] = []
    for position in feed.vehicle_positions:
        route_id = _resolve_bus_route(
            position.trip_id,
            position.route_id,
            position.schedule_relationship,
            bus_ids,
        )
        if route_id is None:
            continue
        if position.route_id == route_id:
            vehicle_positions.append(position)
            continue
        vehicle_positions.append(
            replace(
                position,
                route_id=route_id,
                update_hash=vehicle_position_fields_hash(
                    position.vehicle_instance_key,
                    position.vehicle_id,
                    position.vehicle_label,
                    position.license_plate,
                    position.trip_instance_key,
                    position.trip_id,
                    route_id,
                    position.service_date,
                    position.schedule_relationship,
                    position.latitude,
                    position.longitude,
                    position.bearing,
                    position.speed,
                    position.current_stop_sequence,
                    position.stop_id,
                    position.current_status,
                    position.congestion_level,
                    position.occupancy_status,
                    position.occupancy_percentage,
                ),
            )
        )

    return ParsedRealtimeFeed(
        incrementality=feed.incrementality,
        stop_updates=tuple(stop_updates),
        trip_freshness=tuple(freshness),
        vehicle_positions=tuple(vehicle_positions),
    )


async def load_active_bus_ids(pool: Any, feed_version_id: int) -> ActiveBusIds:
    async with pool.connection() as connection:
        route_cursor = await connection.execute(
            """SELECT route_id
               FROM bus_routes
               WHERE feed_version_id = %s AND route_type = ANY(%s)""",
            (feed_version_id, sorted(BUS_ROUTE_TYPES)),
        )
        route_ids = frozenset(str(row[0]) for row in await route_cursor.fetchall())
        trip_cursor = await connection.execute(
            """SELECT trip.trip_id, trip.route_id
               FROM bus_trips AS trip
               JOIN bus_routes AS route
                 ON route.feed_version_id = trip.feed_version_id
                AND route.route_id = trip.route_id
               WHERE trip.feed_version_id = %s AND route.route_type = ANY(%s)""",
            (feed_version_id, sorted(BUS_ROUTE_TYPES)),
        )
        trip_routes = {
            str(row[0]): str(row[1]) for row in await trip_cursor.fetchall()
        }
    return ActiveBusIds(feed_version_id, route_ids, trip_routes)
