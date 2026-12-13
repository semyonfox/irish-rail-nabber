import asyncio
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bus_daemon import (
    ARCHIVE_HASH_SQL,
    DEFAULT_AGENCY_ID,
    DEFAULT_TRIP_UPDATES_URL,
    DEFAULT_VEHICLES_URL,
    EXPIRY_BATCH_TRIPS,
    MAX_RETRY_AFTER_SECONDS,
    RATE_LIMIT_SAFETY_SECONDS,
    ActiveBusIds,
    FeedFormatError,
    NtaBusDaemon,
    RealtimeFetchError,
    StaticImportResult,
    _iter_bus_shape_points,
    _iter_bus_stop_times,
    _parse_retry_after,
    _parse_trip_updates_feed,
    _stable_payload_hash,
    _stop_update_state_hash,
    _vehicle_position_state_hash,
    bus_poll_delay_histogram,
    _realtime_url_from_environment,
    _vehicles_url_from_environment,
    _select_static_feed,
    filter_bus_realtime_feed,
    parse_gtfs_time,
    parse_realtime_feed,
    parse_trip_updates,
    parse_vehicle_positions,
    parse_service_alerts,
)


class _AsyncContext:
    def __init__(self, value) -> None:
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, _exception_type, _exception, _traceback) -> None:
        return None


class _RecordingCursor:
    def __init__(self, calls: list[tuple[str, list[tuple[object, ...]]]]) -> None:
        self.calls = calls

    async def executemany(self, statement, rows) -> None:
        self.calls.append((statement, list(rows)))


class _ExecuteResult:
    def __init__(self, *, rowcount: int = 1, rows=None) -> None:
        self.rowcount = rowcount
        self.rows = list(rows or [])

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _RecordingConnection:
    def __init__(self, calls: list[tuple[str, list[tuple[object, ...]]]]) -> None:
        self.recording_cursor = _RecordingCursor(calls)
        self.execute_calls: list[tuple[str, tuple[object, ...]]] = []
        # format_type of the archive update_hash column, None if absent
        self.archive_hash_type: str | None = "text"

    def transaction(self) -> _AsyncContext:
        return _AsyncContext(None)

    def cursor(self) -> _AsyncContext:
        return _AsyncContext(self.recording_cursor)

    async def execute(self, statement, parameters=()) -> _ExecuteResult:
        self.execute_calls.append((statement, tuple(parameters)))
        if "RETURNING last_fetched" in statement:
            return _ExecuteResult(rows=[(datetime.now(tz=timezone.utc),)])
        if "INSERT INTO bus_histogram_polls" in statement:
            return _ExecuteResult(rows=[(parameters[0],)])
        if "FROM pg_attribute" in statement and self.archive_hash_type is not None:
            return _ExecuteResult(rows=[(self.archive_hash_type,)])
        return _ExecuteResult()


class _RecordingPool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[tuple[object, ...]]]] = []
        self.recording_connection = _RecordingConnection(self.calls)

    def connection(self) -> _AsyncContext:
        return _AsyncContext(self.recording_connection)

    @property
    def execute_calls(self):
        return self.recording_connection.execute_calls


class ParseGtfsTimeTests(unittest.TestCase):
    def test_times_after_midnight_keep_service_day_offset(self) -> None:
        self.assertEqual(parse_gtfs_time("25:12:30"), 90_750)
        self.assertEqual(parse_gtfs_time("24:00:00"), 86_400)

    def test_empty_times_are_null(self) -> None:
        self.assertIsNone(parse_gtfs_time(""))
        self.assertIsNone(parse_gtfs_time(None))

    def test_invalid_minutes_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_gtfs_time("12:60:00")


class ParseTripUpdatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.camel_payload = {
            "header": {"gtfsRealtimeVersion": "2.0", "timestamp": "1789286400"},
            "entity": [
                {
                    "id": "entity-1",
                    "tripUpdate": {
                        "trip": {
                            "tripId": "trip-1",
                            "routeId": "route-1",
                            "startDate": "20260913",
                            "startTime": "25:10:00",
                            "scheduleRelationship": "scheduled",
                        },
                        "vehicle": {"id": "vehicle-1"},
                        "timestamp": "1789286410",
                        "stopTimeUpdate": [
                            {
                                "stopSequence": 7,
                                "stopId": "stop-1",
                                "arrival": {"time": "1789286500", "delay": -15},
                                "departure": {"time": "1789286530", "delay": 15},
                                "scheduleRelationship": "scheduled",
                            }
                        ],
                    },
                }
            ],
        }

    def test_camel_case_payload_is_normalized(self) -> None:
        updates = parse_trip_updates(json.dumps(self.camel_payload))

        self.assertEqual(len(updates), 1)
        update = updates[0]
        self.assertEqual(update.entity_id, "entity-1")
        self.assertEqual(update.trip_id, "trip-1")
        self.assertEqual(update.route_id, "route-1")
        self.assertEqual(update.service_date, date(2026, 9, 13))
        self.assertEqual(update.vehicle_id, "vehicle-1")
        self.assertEqual(len(update.trip_instance_key), 64)
        self.assertEqual(update.stop_sequence, 7)
        self.assertEqual(update.schedule_relationship, "SCHEDULED")
        self.assertEqual(update.arrival_delay_seconds, -15)
        self.assertEqual(update.departure_delay_seconds, 15)
        self.assertEqual(
            update.arrival_time,
            datetime.fromtimestamp(1_789_286_500, tz=timezone.utc),
        )
        self.assertEqual(
            update.source_timestamp,
            datetime.fromtimestamp(1_789_286_410, tz=timezone.utc),
        )

    def test_snake_and_pascal_case_produce_the_same_state_hash(self) -> None:
        snake_payload = {
            "Header": {"Timestamp": "1789289999"},
            "Entity": {
                "ID": "entity-1",
                "Trip_Update": {
                    "Trip": {
                        "Trip_ID": "trip-1",
                        "Route_ID": "route-1",
                        "Start_Date": "2026-09-13",
                        "Start_Time": "25:10:00",
                        "Schedule_Relationship": "SCHEDULED",
                    },
                    "Vehicle": {"ID": "vehicle-1"},
                    "Timestamp": "1789289998",
                    "Stop_Time_Update": {
                        "Stop_Sequence": "7",
                        "Stop_ID": "stop-1",
                        "Arrival": {"Time": 1_789_286_500, "Delay": "-15"},
                        "Departure": {"Time": 1_789_286_530, "Delay": "15"},
                        "Schedule_Relationship": "SCHEDULED",
                    },
                },
            },
        }

        camel_update = parse_trip_updates(self.camel_payload)[0]
        snake_update = parse_trip_updates(snake_payload)[0]

        self.assertNotEqual(
            camel_update.source_timestamp, snake_update.source_timestamp
        )
        self.assertEqual(camel_update.trip_instance_key, snake_update.trip_instance_key)
        self.assertEqual(camel_update.update_hash, snake_update.update_hash)

        snake_payload["Entity"]["Trip_Update"]["Stop_Time_Update"]["Departure"][
            "Delay"
        ] = "16"
        changed_update = parse_trip_updates(snake_payload)[0]
        self.assertEqual(
            camel_update.trip_instance_key, changed_update.trip_instance_key
        )
        self.assertNotEqual(camel_update.update_hash, changed_update.update_hash)

        snake_payload["Entity"]["Trip_Update"]["Trip"]["Start_Time"] = "25:11:00"
        next_run_update = parse_trip_updates(snake_payload)[0]
        self.assertNotEqual(
            camel_update.trip_instance_key, next_run_update.trip_instance_key
        )

        del snake_payload["Entity"]["ID"]
        fallback_first = parse_trip_updates(snake_payload)[0]
        snake_payload["Entity"]["Trip_Update"]["Trip"]["Start_Time"] = "25:12:00"
        fallback_next = parse_trip_updates(snake_payload)[0]
        self.assertNotEqual(
            fallback_first.trip_instance_key, fallback_next.trip_instance_key
        )

    def test_missing_optional_fields_do_not_drop_a_stop_update(self) -> None:
        payload = {
            "entity": [
                {
                    "tripUpdate": {
                        "trip": {},
                        "stopTimeUpdate": [
                            {"stopSequence": "not-an-int", "arrival": {}}
                        ],
                    }
                },
                {"id": "deleted", "isDeleted": True, "tripUpdate": {}},
                {"id": "vehicle-only", "vehicle": {}},
            ]
        }

        updates = parse_trip_updates(payload)

        self.assertEqual(len(updates), 1)
        update = updates[0]
        self.assertIsNone(update.entity_id)
        self.assertIsNone(update.trip_id)
        self.assertIsNone(update.stop_id)
        self.assertIsNone(update.stop_sequence)
        self.assertIsNone(update.arrival_time)
        self.assertEqual(len(update.trip_instance_key), 64)
        self.assertEqual(len(update.update_hash), 64)

    def test_trip_without_stops_still_has_freshness(self) -> None:
        parsed = _parse_trip_updates_feed(
            {
                "header": {"incrementality": "FULL_DATASET", "timestamp": "1"},
                "entity": [
                    {
                        "id": "empty-trip",
                        "tripUpdate": {
                            "trip": {
                                "tripId": "trip-with-no-stops",
                                "scheduleRelationship": 3,
                            }
                        },
                    }
                ],
            }
        )

        self.assertEqual(parsed.stop_updates, ())
        self.assertEqual(len(parsed.trip_freshness), 1)
        self.assertEqual(parsed.trip_freshness[0].schedule_relationship, "CANCELED")
        self.assertEqual(parsed.incrementality, "FULL_DATASET")

    def test_cancellation_without_vehicle_reuses_the_trip_instance(self) -> None:
        scheduled = _parse_trip_updates_feed(
            {
                "entity": [
                    {
                        "id": "daily-entity",
                        "tripUpdate": {
                            "trip": {
                                "tripId": "trip",
                                "startDate": "20260913",
                                "startTime": "25:00:00",
                            },
                            "vehicle": {"id": "vehicle"},
                        },
                    }
                ]
            }
        )
        canceled = _parse_trip_updates_feed(
            {
                "entity": [
                    {
                        "id": "daily-entity",
                        "tripUpdate": {
                            "trip": {
                                "tripId": "trip",
                                "startDate": "20260913",
                                "startTime": "25:00:00",
                                "scheduleRelationship": "CANCELED",
                            }
                        },
                    }
                ]
            }
        )

        self.assertEqual(
            scheduled.trip_freshness[0].trip_instance_key,
            canceled.trip_freshness[0].trip_instance_key,
        )
        self.assertEqual(canceled.trip_freshness[0].schedule_relationship, "CANCELED")

    def test_one_trip_keeps_its_key_when_nta_renumbers_the_entity(self) -> None:
        def poll(entity_id: str) -> str:
            return _parse_trip_updates_feed(
                {
                    "entity": [
                        {
                            "id": entity_id,
                            "tripUpdate": {
                                "trip": {
                                    "tripId": "6056_30802",
                                    "startDate": "20261124",
                                    "startTime": "19:30:00",
                                },
                                "stopTimeUpdate": {"stopSequence": 4, "arrival": {"delay": 60}},
                            },
                        }
                    ]
                }
            ).trip_freshness[0].trip_instance_key

        self.assertEqual(poll("T577"), poll("T576"))

    def test_differential_incrementality_is_exposed(self) -> None:
        parsed = _parse_trip_updates_feed(
            {"header": {"incrementality": "DIFFERENTIAL"}, "entity": []}
        )

        self.assertEqual(parsed.incrementality, "DIFFERENTIAL")

    def test_default_endpoint_requests_json(self) -> None:
        self.assertEqual(
            DEFAULT_TRIP_UPDATES_URL,
            "https://api.nationaltransport.ie/gtfsr/v2/gtfsr?format=json",
        )

    def test_explicit_trip_updates_url_precedes_legacy_setting(self) -> None:
        with patch.dict(
            "os.environ", {"NTA_GTFSR_URL": "https://legacy.test"}, clear=True
        ):
            self.assertEqual(_realtime_url_from_environment(), "https://legacy.test")
        with patch.dict(
            "os.environ",
            {
                "NTA_TRIP_UPDATES_URL": "https://trips.test",
                "NTA_GTFSR_URL": "https://legacy.test",
            },
            clear=True,
        ):
            self.assertEqual(_realtime_url_from_environment(), "https://trips.test")

    def test_vehicles_url_uses_its_own_setting(self) -> None:
        self.assertEqual(
            DEFAULT_VEHICLES_URL,
            "https://api.nationaltransport.ie/gtfsr/v2/Vehicles?format=json",
        )
        with patch.dict(
            "os.environ", {"NTA_VEHICLES_URL": "https://vehicles.test"}, clear=True
        ):
            self.assertEqual(_vehicles_url_from_environment(), "https://vehicles.test")

    def test_stop_identity_prefers_sequence_when_stop_id_appears_or_disappears(
        self,
    ) -> None:
        with_stop_id = parse_trip_updates(self.camel_payload)[0]
        without_stop_id_payload = json.loads(json.dumps(self.camel_payload))
        del without_stop_id_payload["entity"][0]["tripUpdate"]["stopTimeUpdate"][0][
            "stopId"
        ]
        without_stop_id = parse_trip_updates(without_stop_id_payload)[0]

        self.assertEqual(with_stop_id.state_key, without_stop_id.state_key)
        self.assertNotEqual(with_stop_id.update_hash, without_stop_id.update_hash)


class ParseVehiclePositionsTests(unittest.TestCase):
    def test_casing_and_numeric_enums_are_normalized(self) -> None:
        camel_payload = {
            "header": {"timestamp": "1789286400"},
            "entity": [
                {
                    "id": "vehicle-entity",
                    "vehicle": {
                        "trip": {
                            "tripId": "added-trip",
                            "routeId": "bus-route",
                            "startDate": "20260913",
                            "startTime": "25:10:00",
                            "scheduleRelationship": 1,
                        },
                        "vehicle": {
                            "id": "fleet-42",
                            "label": "Bus 42",
                            "licensePlate": "12-G-42",
                        },
                        "position": {
                            "latitude": "53.274",
                            "longitude": -9.049,
                            "bearing": "90",
                            "speed": 12.5,
                        },
                        "currentStopSequence": "4",
                        "stopId": "stop-4",
                        "currentStatus": 2,
                        "congestionLevel": 3,
                        "occupancyStatus": 5,
                        "occupancyPercentage": "80",
                        "timestamp": "1789286410",
                    },
                }
            ],
        }
        pascal_payload = {
            "Header": {"Timestamp": "1789289999"},
            "Entity": {
                "ID": "vehicle-entity",
                "Vehicle": {
                    "Trip": {
                        "Trip_ID": "added-trip",
                        "Route_ID": "bus-route",
                        "Start_Date": "2026-09-13",
                        "Start_Time": "25:10:00",
                        "Schedule_Relationship": "ADDED",
                    },
                    "Vehicle": {
                        "ID": "fleet-42",
                        "Label": "Bus 42",
                        "License_Plate": "12-G-42",
                    },
                    "Position": {
                        "Latitude": 53.274,
                        "Longitude": "-9.049",
                        "Bearing": 90,
                        "Speed": "12.5",
                    },
                    "Current_Stop_Sequence": 4,
                    "Stop_ID": "stop-4",
                    "Current_Status": "IN_TRANSIT_TO",
                    "Congestion_Level": "CONGESTION",
                    "Occupancy_Status": "FULL",
                    "Occupancy_Percentage": 80,
                    "Timestamp": "1789289998",
                },
            },
        }

        camel = parse_vehicle_positions(camel_payload)[0]
        pascal = parse_vehicle_positions(pascal_payload)[0]

        self.assertEqual(camel.vehicle_id, "fleet-42")
        self.assertEqual(camel.schedule_relationship, "ADDED")
        self.assertEqual(camel.current_status, "IN_TRANSIT_TO")
        self.assertEqual(camel.congestion_level, "CONGESTION")
        self.assertEqual(camel.occupancy_status, "FULL")
        self.assertEqual(camel.occupancy_percentage, 80)
        self.assertEqual((camel.latitude, camel.longitude), (53.274, -9.049))
        self.assertEqual(camel.vehicle_instance_key, pascal.vehicle_instance_key)
        self.assertEqual(camel.update_hash, pascal.update_hash)
        self.assertNotEqual(camel.source_timestamp, pascal.source_timestamp)

    def test_combined_message_parses_both_entity_types(self) -> None:
        parsed = parse_realtime_feed(
            {
                "header": {"incrementality": 0},
                "entity": [
                    {
                        "id": "trip-entity",
                        "tripUpdate": {
                            "trip": {"tripId": "trip"},
                            "stopTimeUpdate": {"stopSequence": 1},
                        },
                    },
                    {
                        "id": "vehicle-entity",
                        "vehicle": {
                            "trip": {"tripId": "trip"},
                            "vehicle": {"id": "vehicle"},
                            "position": {"latitude": 53, "longitude": -9},
                        },
                    },
                ],
            }
        )

        self.assertEqual(parsed.incrementality, "FULL_DATASET")
        self.assertEqual(len(parsed.stop_updates), 1)
        self.assertEqual(len(parsed.trip_freshness), 1)
        self.assertEqual(len(parsed.vehicle_positions), 1)


class BusRealtimeFilterTests(unittest.TestCase):
    def test_new_trips_survive_filter_in_numeric_and_named_forms(self) -> None:
        bus_ids = ActiveBusIds(7, frozenset({"bus-route"}), {})
        results = []
        for relationship in (8, "8", "NEW"):
            trip = {
                "tripId": "extra-trip",
                "routeId": "bus-route",
                "startDate": "20261204",
                "scheduleRelationship": relationship,
            }
            feed = parse_realtime_feed(
                {
                    "entity": [
                        {
                            "id": "extra-trip",
                            "tripUpdate": {
                                "trip": trip,
                                "stopTimeUpdate": {"stopId": "stop", "stopSequence": 1},
                            },
                        },
                        {
                            "id": "extra-vehicle",
                            "vehicle": {"trip": trip, "vehicle": {"id": "bus"}},
                        },
                    ],
                }
            )
            filtered = filter_bus_realtime_feed(feed, bus_ids)
            results.append(filtered)
            with self.subTest(relationship=relationship):
                self.assertEqual(
                    [trip.schedule_relationship for trip in filtered.trip_freshness],
                    ["NEW"],
                )
                self.assertEqual(len(filtered.stop_updates), 1)
                self.assertEqual(len(filtered.vehicle_positions), 1)
        self.assertEqual(results, [results[0]] * len(results))

    def test_static_bus_trips_and_added_bus_routes_are_kept(self) -> None:
        entities = []
        cases = (
            ("static-bus", "bus-trip", "wrong-route", "SCHEDULED"),
            ("static-rail", "rail-trip", "rail-route", "SCHEDULED"),
            ("added-bus", "added-trip", "bus-route", "ADDED"),
            ("canceled-added-bus", "added-trip", "bus-route", "CANCELED"),
            ("unknown-scheduled", "unknown-trip", "bus-route", "SCHEDULED"),
        )
        for prefix, trip_id, route_id, relationship in cases:
            descriptor = {
                "tripId": trip_id,
                "routeId": route_id,
                "scheduleRelationship": relationship,
            }
            entities.extend(
                (
                    {
                        "id": f"{prefix}-trip",
                        "tripUpdate": {
                            "trip": descriptor,
                            "stopTimeUpdate": {"stopSequence": 1},
                        },
                    },
                    {
                        "id": f"{prefix}-vehicle",
                        "vehicle": {
                            "trip": descriptor,
                            "vehicle": {"id": f"{prefix}-vehicle-id"},
                        },
                    },
                )
            )

        feed = parse_realtime_feed({"entity": entities})
        filtered = filter_bus_realtime_feed(
            feed,
            ActiveBusIds(
                feed_version_id=7,
                route_ids=frozenset({"bus-route"}),
                trip_routes={"bus-trip": "bus-route"},
            ),
        )

        self.assertEqual(
            {trip.trip_id for trip in filtered.trip_freshness},
            {"bus-trip", "added-trip"},
        )
        self.assertEqual(len(filtered.trip_freshness), 3)
        self.assertEqual(
            {update.trip_id for update in filtered.stop_updates},
            {"bus-trip", "added-trip"},
        )
        self.assertEqual(len(filtered.stop_updates), 3)
        self.assertEqual(
            {position.trip_id for position in filtered.vehicle_positions},
            {"bus-trip", "added-trip"},
        )
        self.assertEqual(len(filtered.vehicle_positions), 3)
        self.assertEqual(
            {item.route_id for item in filtered.trip_freshness}, {"bus-route"}
        )

        alternate_entities = json.loads(json.dumps(entities))
        for entity in alternate_entities:
            if not entity["id"].startswith("static-bus"):
                continue
            if "tripUpdate" in entity:
                entity["tripUpdate"]["trip"]["routeId"] = "another-wrong-route"
            else:
                entity["vehicle"]["trip"]["routeId"] = "another-wrong-route"
        alternate = filter_bus_realtime_feed(
            parse_realtime_feed({"entity": alternate_entities}),
            ActiveBusIds(7, frozenset({"bus-route"}), {"bus-trip": "bus-route"}),
        )
        first_stop_hash = next(
            update.update_hash
            for update in filtered.stop_updates
            if update.entity_id == "static-bus-trip"
        )
        alternate_stop_hash = next(
            update.update_hash
            for update in alternate.stop_updates
            if update.entity_id == "static-bus-trip"
        )
        first_vehicle_hash = next(
            position.update_hash
            for position in filtered.vehicle_positions
            if position.entity_id == "static-bus-vehicle"
        )
        alternate_vehicle_hash = next(
            position.update_hash
            for position in alternate.vehicle_positions
            if position.entity_id == "static-bus-vehicle"
        )
        self.assertEqual(first_stop_hash, alternate_stop_hash)
        self.assertEqual(first_vehicle_hash, alternate_vehicle_hash)


class StopUpdatePersistenceTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _feed(delay: int):
        return _parse_trip_updates_feed(
            {
                "header": {"incrementality": "FULL_DATASET", "timestamp": "10"},
                "entity": [
                    {
                        "id": "entity",
                        "tripUpdate": {
                            "trip": {
                                "tripId": "trip",
                                "routeId": "route",
                                "startDate": "20260913",
                                "startTime": "25:00:00",
                            },
                            "timestamp": "9",
                            "stopTimeUpdate": [
                                {
                                    "stopId": "stop",
                                    "stopSequence": 1,
                                    "arrival": {"time": "20", "delay": delay},
                                }
                            ],
                        },
                    }
                ],
            }
        )

    async def test_cutover_keeps_archiving_without_legacy_writes(self) -> None:
        daemon = NtaBusDaemon("unused", write_legacy_stop_updates=False)
        pool = _RecordingPool()
        daemon.pool = pool
        feed = self._feed(10)

        changed = await daemon._insert_trip_updates(
            1,
            feed.stop_updates,
            feed.trip_freshness,
            datetime(2026, 9, 13, tzinfo=timezone.utc),
        )

        self.assertEqual(changed, 1)
        self.assertFalse(
            any("INSERT INTO bus_stop_updates" in sql for sql, _ in pool.calls)
        )
        for table in (
            "bus_stop_live",
            "bus_delay_samples",
            "bus_stop_observations",
            "bus_trip_observations",
            "bus_delay_histogram",
        ):
            self.assertTrue(
                any(f"INSERT INTO {table}" in sql for sql, _ in pool.calls),
                table,
            )

    async def test_unchanged_polls_only_refresh_trip_and_a_b_a_reactivates_a(
        self,
    ) -> None:
        daemon = NtaBusDaemon("unused", write_legacy_stop_updates=True)
        pool = _RecordingPool()
        daemon.pool = pool
        fetched_at = datetime(2026, 9, 13, tzinfo=timezone.utc)
        feed_a = self._feed(10)
        feed_b = self._feed(20)

        first_count = await daemon._insert_trip_updates(
            1, feed_a.stop_updates, feed_a.trip_freshness, fetched_at
        )
        unchanged_count = await daemon._insert_trip_updates(
            1, feed_a.stop_updates, feed_a.trip_freshness, fetched_at + timedelta(minutes=1)
        )
        changed_count = await daemon._insert_trip_updates(
            1, feed_b.stop_updates, feed_b.trip_freshness, fetched_at + timedelta(minutes=2)
        )
        returned_count = await daemon._insert_trip_updates(
            1, feed_a.stop_updates, feed_a.trip_freshness, fetched_at + timedelta(minutes=3)
        )

        self.assertEqual(
            (first_count, unchanged_count, changed_count, returned_count),
            (1, 0, 1, 1),
        )
        state_calls = [call for call in pool.calls if "bus_stop_updates" in call[0]]
        freshness_calls = [
            call for call in pool.calls if "bus_trip_update_freshness" in call[0]
        ]
        stop_observations = [
            call for call in pool.calls if "INSERT INTO bus_stop_observations" in call[0]
        ]
        live_calls = [
            call for call in pool.calls if "INSERT INTO bus_stop_live" in call[0]
        ]
        delay_calls = [
            call for call in pool.calls if "INSERT INTO bus_delay_samples" in call[0]
        ]
        trip_observations = [
            call for call in pool.calls if "INSERT INTO bus_trip_observations" in call[0]
        ]
        histogram_calls = [
            call for call in pool.calls if "INSERT INTO bus_delay_histogram" in call[0]
        ]
        self.assertEqual(len(state_calls), 3)
        self.assertEqual(len(freshness_calls), 4)
        self.assertEqual(len(stop_observations), 3)
        self.assertEqual(len(live_calls), 3)
        self.assertEqual(len(delay_calls), 3)
        self.assertEqual(len(trip_observations), 4)
        self.assertEqual(len(histogram_calls), 4)
        self.assertEqual(len(stop_observations[0][1][0]), 19)
        self.assertEqual(stop_observations[0][1][0][-1], "SCHEDULED")
        self.assertEqual(len(trip_observations[0][1][0]), 5)
        self.assertIn("last_seen_at = EXCLUDED.last_seen_at", state_calls[0][0])
        self.assertEqual(len(state_calls[0][1][0]), 18)
        self.assertEqual(live_calls[0][1][0][-1], "sequence:1")
        self.assertEqual(delay_calls[0][1][0][-2], 10)
        self.assertNotIn("bus_trips", delay_calls[0][0])
        self.assertEqual(len(freshness_calls[0][1][0]), 5)
        self.assertEqual(len(daemon._previous_update_hashes), 1)

    async def test_delay_sample_without_a_route_still_reads_the_timetable(self) -> None:
        daemon = NtaBusDaemon("unused", write_legacy_stop_updates=False)
        pool = _RecordingPool()
        daemon.pool = pool
        feed = self._feed(10)
        update = replace(feed.stop_updates[0], route_id=None)
        fetched_at = datetime(2026, 9, 13, tzinfo=timezone.utc)

        await daemon._insert_trip_updates(
            1, (update,), feed.trip_freshness, fetched_at
        )

        delay_calls = [
            call for call in pool.calls if "INSERT INTO bus_delay_samples" in call[0]
        ]
        self.assertEqual(len(delay_calls), 1)
        self.assertIn("bus_trips", delay_calls[0][0])
        self.assertEqual(delay_calls[0][1][0][3], "trip")

    async def test_restart_uses_persisted_live_hash_to_skip_unchanged_state(self) -> None:
        daemon = NtaBusDaemon("unused")
        pool = _RecordingPool()
        daemon.pool = pool
        feed = self._feed(10)
        update = feed.stop_updates[0]
        original_execute = pool.recording_connection.execute

        async def execute_with_saved_state(statement, parameters=()):
            if "FROM bus_stop_live live" in statement:
                return _ExecuteResult(
                    rows=[
                        (
                            update.trip_instance_key,
                            update.stop_key,
                            update.update_hash,
                        )
                    ]
                )
            return await original_execute(statement, parameters)

        pool.recording_connection.execute = execute_with_saved_state
        changed = await daemon._insert_trip_updates(
            1,
            feed.stop_updates,
            feed.trip_freshness,
            datetime(2026, 9, 13, tzinfo=timezone.utc),
        )

        self.assertEqual(changed, 0)
        self.assertFalse(
            any("INSERT INTO bus_stop_observations" in sql for sql, _ in pool.calls)
        )
        self.assertTrue(
            any("INSERT INTO bus_trip_observations" in sql for sql, _ in pool.calls)
        )

    async def test_retried_poll_does_not_add_histogram_twice(self) -> None:
        daemon = NtaBusDaemon("unused")
        pool = _RecordingPool()
        daemon.pool = pool
        feed = self._feed(10)
        fetched_at = datetime(2026, 9, 13, tzinfo=timezone.utc)
        original_execute = pool.recording_connection.execute
        seen_markers: set[tuple[object, ...]] = set()

        async def execute_with_unique_marker(statement, parameters=()):
            if "INSERT INTO bus_histogram_polls" in statement:
                marker = tuple(parameters)
                if marker in seen_markers:
                    return _ExecuteResult()
                seen_markers.add(marker)
            return await original_execute(statement, parameters)

        pool.recording_connection.execute = execute_with_unique_marker
        for _ in range(2):
            await daemon._insert_trip_updates(
                1, feed.stop_updates, feed.trip_freshness, fetched_at
            )

        histogram_calls = [
            call for call in pool.calls if "INSERT INTO bus_delay_histogram" in call[0]
        ]
        self.assertEqual(len(histogram_calls), 1)

    def test_poll_histogram_counts_repeats_but_excludes_canceled_trips(self) -> None:
        feed = self._feed(10)
        first = replace(feed.stop_updates[0], route_id="route", stop_id="stop")
        repeated = replace(first, trip_instance_key="other-trip")
        canceled = replace(first, trip_instance_key="canceled-trip")
        skipped = replace(first, schedule_relationship="SKIPPED")
        freshness = (
            *feed.trip_freshness,
            replace(feed.trip_freshness[0], trip_instance_key="other-trip"),
            replace(
                feed.trip_freshness[0],
                trip_instance_key="canceled-trip",
                schedule_relationship="CANCELED",
            ),
        )

        bins = bus_poll_delay_histogram(
            (first, repeated, canceled, skipped), freshness
        )

        self.assertEqual(
            bins,
            [
                ("network", "", 10, 2),
                ("route", "route", 10, 2),
                ("stop", "stop", 10, 2),
            ],
        )


    async def test_archive_hash_follows_the_column_type_during_compaction(self) -> None:
        for column_type, expect_bigint in (("text", False), ("bigint", True)):
            daemon = NtaBusDaemon("unused")
            pool = _RecordingPool()
            pool.recording_connection.archive_hash_type = column_type
            daemon.pool = pool
            feed = self._feed(10)

            await daemon._insert_trip_updates(
                1, feed.stop_updates, feed.trip_freshness,
                datetime(2026, 9, 13, tzinfo=timezone.utc),
            )

            [(statement, rows)] = [
                call for call in pool.calls if "INSERT INTO bus_stop_observations" in call[0]
            ]
            self.assertEqual(ARCHIVE_HASH_SQL in statement, expect_bigint, column_type)
            self.assertEqual(statement.count("%s"), len(rows[0]))


class VehiclePositionPersistenceTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _position(latitude: float):
        return parse_vehicle_positions(
            {
                "entity": {
                    "id": "vehicle-entity",
                    "vehicle": {
                        "trip": {"tripId": "trip", "routeId": "route"},
                        "vehicle": {"id": "vehicle"},
                        "position": {"latitude": latitude, "longitude": -9},
                    },
                }
            }
        )

    def test_a_position_at_zero_zero_is_no_fix(self) -> None:
        position = parse_vehicle_positions(
            {
                "entity": {
                    "id": "vehicle-entity",
                    "vehicle": {
                        "trip": {"tripId": "trip", "routeId": "route"},
                        "vehicle": {"id": "vehicle"},
                        "position": {"latitude": 0, "longitude": 0},
                    },
                }
            }
        )[0]

        self.assertIsNone(position.latitude)
        self.assertIsNone(position.longitude)
        self.assertEqual(position.trip_id, "trip")

    async def test_unchanged_refreshes_and_a_b_a_updates_current_row(self) -> None:
        daemon = NtaBusDaemon("unused")
        pool = _RecordingPool()
        daemon.pool = pool
        fetched_at = datetime(2026, 9, 13, tzinfo=timezone.utc)
        position_a = self._position(53.0)
        position_b = self._position(53.1)

        counts = (
            await daemon._upsert_vehicle_positions(1, position_a, fetched_at),
            await daemon._upsert_vehicle_positions(1, position_a, fetched_at),
            await daemon._upsert_vehicle_positions(1, position_b, fetched_at),
            await daemon._upsert_vehicle_positions(1, position_a, fetched_at),
        )

        self.assertEqual(counts, (1, 0, 1, 1))
        current_calls = [
            call for call in pool.calls if "INSERT INTO bus_vehicle_positions" in call[0]
        ]
        observations = [
            call for call in pool.calls if "INSERT INTO bus_vehicle_observations" in call[0]
        ]
        self.assertEqual(len(current_calls), 4)
        self.assertEqual(len(observations), 4)
        self.assertTrue(all(len(call[1][0]) == 25 for call in pool.calls))
        self.assertEqual(
            [call[1][0][11] for call in observations], [53.0, 53.0, 53.1, 53.0]
        )
        self.assertIn("last_seen_at = EXCLUDED.last_seen_at", pool.calls[0][0])
        self.assertIn("IS DISTINCT FROM", pool.calls[0][0])
        self.assertEqual(len(daemon._previous_vehicle_hashes), 1)
        snapshot_deletes = [
            statement
            for statement, _parameters in pool.execute_calls
            if "DELETE FROM bus_vehicle_positions" in statement
        ]
        self.assertEqual(len(snapshot_deletes), 4)

    async def test_archive_hash_follows_the_column_type_during_compaction(self) -> None:
        for column_type, expect_bigint in (("text", False), ("bigint", True)):
            daemon = NtaBusDaemon("unused")
            pool = _RecordingPool()
            pool.recording_connection.archive_hash_type = column_type
            daemon.pool = pool

            await daemon._upsert_vehicle_positions(
                1, self._position(53.0), datetime(2026, 9, 13, tzinfo=timezone.utc)
            )

            [(statement, rows)] = [
                call for call in pool.calls if "INSERT INTO bus_vehicle_observations" in call[0]
            ]
            self.assertEqual(ARCHIVE_HASH_SQL in statement, expect_bigint, column_type)
            self.assertEqual(statement.count("%s"), len(rows[0]))


class RealtimePollingTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _bus_ids() -> ActiveBusIds:
        return ActiveBusIds(1, frozenset({"route"}), {"trip": "route"})

    @staticmethod
    def _trip_updates_payload() -> bytes:
        return json.dumps(
            {
                "entity": [
                    {
                        "id": "trip-entity",
                        "tripUpdate": {
                            "trip": {"tripId": "trip", "routeId": "route"},
                            "stopTimeUpdate": {
                                "stopId": "stop",
                                "stopSequence": 1,
                            },
                        },
                    },
                    {
                        "id": "vehicle-entity",
                        "vehicle": {
                            "trip": {"tripId": "trip", "routeId": "route"},
                            "vehicle": {"id": "vehicle"},
                            "position": {"latitude": 53, "longitude": -9},
                        },
                    },
                ]
            }
        ).encode()

    @staticmethod
    def _vehicles_payload() -> bytes:
        return json.dumps(
            {
                "entity": [
                    {
                        "id": "vehicle-entity",
                        "vehicle": {
                            "trip": {"tripId": "trip", "routeId": "route"},
                            "vehicle": {"id": "vehicle"},
                            "position": {"latitude": 53, "longitude": -9},
                        },
                    },
                    {
                        "id": "trip-entity",
                        "tripUpdate": {
                            "trip": {"tripId": "trip", "routeId": "route"},
                            "stopTimeUpdate": {
                                "stopId": "stop",
                                "stopSequence": 1,
                            },
                        },
                    },
                ]
            }
        ).encode()

    async def test_reservation_uses_one_global_key_and_defaults_to_vehicles(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        pool = _RecordingPool()
        daemon.pool = pool

        selected = await daemon._reserve_realtime_request()

        self.assertEqual(selected, "vehicles")
        reservation_statement, reservation_parameters = pool.execute_calls[0]
        self.assertIn("ON CONFLICT (endpoint)", reservation_statement)
        self.assertEqual(reservation_parameters[0], "nta_realtime")
        self.assertEqual(
            pool.execute_calls[1][1], ("nta_trip_updates", "nta_vehicles")
        )

    async def test_reservation_selects_the_opposite_of_latest_attempt(self) -> None:
        class LatestHistoryConnection(_RecordingConnection):
            async def execute(self, statement, parameters=()):
                if "SELECT endpoint" in statement and "fetch_history" in statement:
                    self.execute_calls.append((statement, tuple(parameters)))
                    return _ExecuteResult(rows=[("nta_vehicles",)])
                return await super().execute(statement, parameters)

        daemon = NtaBusDaemon("unused", api_key="key")
        calls: list[tuple[str, list[tuple[object, ...]]]] = []
        connection = LatestHistoryConnection(calls)
        daemon.pool = AsyncMock()
        daemon.pool.connection = lambda: _AsyncContext(connection)

        selected = await daemon._reserve_realtime_request()

        self.assertEqual(selected, "trip_updates")
        self.assertNotIn("status = 'success'", connection.execute_calls[-1][0])

    async def test_trip_updates_poll_does_not_touch_vehicle_snapshot(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(return_value=self._bus_ids())
        daemon._reserve_realtime_request = AsyncMock(return_value="trip_updates")
        daemon._fetch_realtime_payload = AsyncMock(
            return_value=self._trip_updates_payload()
        )
        daemon._insert_trip_updates = AsyncMock(return_value=1)
        daemon._upsert_vehicle_positions = AsyncMock()
        daemon.record_fetch = AsyncMock()

        await daemon.poll_realtime()

        daemon._fetch_realtime_payload.assert_awaited_once_with(
            daemon.trip_updates_url
        )
        daemon._insert_trip_updates.assert_awaited_once()
        daemon._upsert_vehicle_positions.assert_not_awaited()
        self.assertEqual(daemon.record_fetch.await_args.args[:3], (
            "nta_trip_updates",
            1,
            "success",
        ))

    async def test_vehicles_poll_does_not_touch_trip_updates(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(return_value=self._bus_ids())
        daemon._reserve_realtime_request = AsyncMock(return_value="vehicles")
        daemon._fetch_realtime_payload = AsyncMock(
            return_value=self._vehicles_payload()
        )
        daemon._insert_trip_updates = AsyncMock()
        daemon._upsert_vehicle_positions = AsyncMock(return_value=1)
        daemon.record_fetch = AsyncMock()

        await daemon.poll_realtime()

        daemon._fetch_realtime_payload.assert_awaited_once_with(daemon.vehicles_url)
        daemon._insert_trip_updates.assert_not_awaited()
        daemon._upsert_vehicle_positions.assert_awaited_once()
        self.assertEqual(daemon.record_fetch.await_args.args[:3], (
            "nta_vehicles",
            1,
            "success",
        ))

    async def test_fetch_error_is_recorded_against_the_selected_feed(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(return_value=self._bus_ids())
        daemon._reserve_realtime_request = AsyncMock(return_value="vehicles")
        daemon._fetch_realtime_payload = AsyncMock(
            side_effect=RuntimeError("GTFS-Realtime returned HTTP 503")
        )
        daemon._insert_trip_updates = AsyncMock()
        daemon._upsert_vehicle_positions = AsyncMock()
        daemon.record_fetch = AsyncMock()

        await daemon.poll_realtime()

        daemon._insert_trip_updates.assert_not_awaited()
        daemon._upsert_vehicle_positions.assert_not_awaited()
        self.assertEqual(daemon.record_fetch.await_args.args[:3], (
            "nta_vehicles",
            0,
            "failed",
        ))
        self.assertEqual(
            daemon.record_fetch.await_args.kwargs["error"],
            "GTFS-Realtime returned HTTP 503",
        )


class ServiceAlertTests(unittest.TestCase):
    @staticmethod
    def _payload(description: str = "Stop 7940 is suspended.") -> dict:
        return {
            "header": {"gtfs_realtime_version": "2.0", "incrementality": "FULL_DATASET"},
            "entity": [
                {
                    "id": "alert-1",
                    "alert": {
                        "active_period": [{"start": "1787115600", "end": "32472144000"}],
                        "cause": "UNKNOWN_CAUSE",
                        "effect": "UNKNOWN_EFFECT",
                        "header_text": {
                            "translation": [
                                {"text": "Dúnadh stad", "language": "ga"},
                                {"text": "Temporary Stop Closure on Route 80", "language": "en"},
                            ]
                        },
                        "description_text": {"translation": [{"text": description}]},
                        "informed_entity": [
                            {"stop_id": "8230DB007940"},
                            {"agency_id": "7778019", "route_id": "80"},
                        ],
                    },
                },
                {"id": "no-header", "alert": {"informed_entity": [{"stop_id": "x"}]}},
                {"id": "trip", "tripUpdate": {"trip": {"tripId": "t"}}},
            ],
        }

    def test_nta_alert_is_normalized(self) -> None:
        (alert,) = parse_service_alerts(json.dumps(self._payload()).encode())

        self.assertEqual(alert.header, "Temporary Stop Closure on Route 80")
        self.assertEqual(alert.category, "stop_change")
        self.assertEqual(alert.starts_at, datetime.fromtimestamp(1787115600, tz=timezone.utc))
        # the year-3000 end NTA uses for open-ended alerts is not a real end
        self.assertIsNone(alert.ends_at)
        self.assertEqual(alert.route_ids, ["80"])
        self.assertEqual(alert.stop_ids, ["8230DB007940"])
        self.assertEqual(alert.agency_ids, ["7778019"])

    def test_text_edit_keeps_the_same_alert(self) -> None:
        (first,) = parse_service_alerts(self._payload())
        (edited,) = parse_service_alerts(self._payload("Stop 7940 reopens Friday."))

        self.assertEqual(first.alert_key, edited.alert_key)
        self.assertNotEqual(first.content_hash, edited.content_hash)


class AlertRotationTests(unittest.IsolatedAsyncioTestCase):
    async def _select(self, *, alerts_due: bool, alerts_url: str | None) -> str | None:
        class AlertsDueConnection(_RecordingConnection):
            async def execute(self, statement, parameters=()):
                if "endpoint = %s" in statement and "nta_alerts" in parameters:
                    self.execute_calls.append((statement, tuple(parameters)))
                    return _ExecuteResult(rows=[(alerts_due,)])
                return await super().execute(statement, parameters)

        daemon = NtaBusDaemon("unused", api_key="key", alerts_url=alerts_url)
        connection = AlertsDueConnection([])
        daemon.pool = AsyncMock()
        daemon.pool.connection = lambda: _AsyncContext(connection)
        return await daemon._reserve_realtime_request()

    async def test_due_alerts_take_the_slot(self) -> None:
        self.assertEqual(await self._select(alerts_due=True, alerts_url="https://a"), "alerts")

    async def test_recent_alerts_leave_the_slot_to_realtime(self) -> None:
        self.assertEqual(await self._select(alerts_due=False, alerts_url="https://a"), "vehicles")

    async def test_disabled_alerts_never_take_the_slot(self) -> None:
        self.assertEqual(await self._select(alerts_due=True, alerts_url=None), "vehicles")


class _ExpiryConnection(_RecordingConnection):
    """Serves one candidate count per expiry batch, then an empty batch."""

    def __init__(self, batches: list[tuple[int, int]]) -> None:
        super().__init__([])
        # (candidates, archived trips deleted) per batch
        self.batches = batches
        self.batch = -1

    async def execute(self, statement, parameters=(), *, prepare=None):
        self.execute_calls.append((statement, tuple(parameters)))
        if "to_regclass('public.bus_stop_updates')" in statement:
            return _ExecuteResult(rows=[(False,)])
        if "CREATE TEMP TABLE expired_bus_trips" in statement:
            self.batch += 1
        candidates, deleted = (
            self.batches[self.batch] if 0 <= self.batch < len(self.batches)
            else (0, 0)
        )
        start = datetime(2026, 10, 30, 9, tzinfo=timezone.utc)
        if "FROM expired_bus_trips" in statement and "count(*)" in statement:
            return _ExecuteResult(rows=[(candidates, start, start + timedelta(minutes=15))])
        if "DELETE FROM bus_trip_update_freshness" in statement:
            return _ExecuteResult(rowcount=deleted)
        return _ExecuteResult(rowcount=deleted * 10)


class WorkingTableExpiryTests(unittest.IsolatedAsyncioTestCase):
    async def _prune(self, batches: list[tuple[int, int]]) -> _ExpiryConnection:
        daemon = NtaBusDaemon("unused")
        connection = _ExpiryConnection(batches)
        daemon.pool = AsyncMock()
        daemon.pool.connection = lambda: _AsyncContext(connection)
        await daemon.prune_working_tables()
        return connection

    def _creates(self, connection: _ExpiryConnection) -> int:
        return sum(
            "CREATE TEMP TABLE expired_bus_trips" in statement
            for statement, _ in connection.execute_calls
        )

    async def test_full_batches_continue_until_the_backlog_is_short(self) -> None:
        connection = await self._prune([(EXPIRY_BATCH_TRIPS, 5_000), (40, 40)])

        self.assertEqual(self._creates(connection), 2)
        archive_checks = [
            parameters
            for statement, parameters in connection.execute_calls
            if "FROM bus_trip_observations archive" in statement
        ]
        # the archive check is bound to the batch's own time range
        self.assertEqual(len(archive_checks), 2)
        self.assertTrue(all(len(parameters) == 2 for parameters in archive_checks))
        self.assertTrue(
            any(
                "max_parallel_workers_per_gather = 0" in statement
                for statement, _ in connection.execute_calls
            )
        )

    async def test_unarchived_trips_do_not_block_later_ones(self) -> None:
        with self.assertLogs("bus_daemon", "WARNING"):
            connection = await self._prune([(EXPIRY_BATCH_TRIPS, 0), (30, 30)])

        lookups = [
            parameters
            for statement, parameters in connection.execute_calls
            if "CREATE TEMP TABLE expired_bus_trips" in statement
        ]
        self.assertEqual(len(lookups), 2)
        self.assertEqual(
            lookups[1][0], datetime(2026, 10, 30, 9, 15, tzinfo=timezone.utc)
        )

    async def test_no_expired_trips_ends_after_one_lookup(self) -> None:
        connection = await self._prune([])

        self.assertEqual(self._creates(connection), 1)
        self.assertFalse(
            any(
                "DELETE FROM bus_delay_samples" in statement
                for statement, _ in connection.execute_calls
            )
        )


class DatabaseRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_static_prune_excludes_the_newly_active_version(self) -> None:
        daemon = NtaBusDaemon("unused")
        pool = _RecordingPool()

        pruned = await daemon._activate_version_and_prune_stop_times(
            pool.recording_connection, 42
        )

        self.assertEqual(pruned, 1)
        delete_statement, parameters = pool.execute_calls[-1]
        self.assertIn("DELETE FROM bus_stop_times", delete_statement)
        self.assertIn("id <> %s", delete_statement)
        self.assertEqual(parameters, ("nta_gtfs", 42))
        self.assertTrue(
            any(
                "DELETE FROM bus_shape_points" in statement
                for statement, _parameters in pool.execute_calls
            )
        )
        self.assertTrue(
            any(
                "SET shapes_imported = FALSE" in statement
                for statement, _parameters in pool.execute_calls
            )
        )

    async def test_active_bus_ids_are_cached_per_feed_version(self) -> None:
        daemon = NtaBusDaemon("unused")
        connection = AsyncMock()
        connection.execute = AsyncMock(
            side_effect=[
                _ExecuteResult(rows=[("route",)]),
                _ExecuteResult(rows=[("trip", "route")]),
            ]
        )
        daemon.pool = AsyncMock()
        daemon.pool.connection = lambda: _AsyncContext(connection)

        first = await daemon._load_active_bus_ids(7)
        second = await daemon._load_active_bus_ids(7)

        self.assertIs(first, second)
        self.assertEqual(first.route_ids, frozenset({"route"}))
        self.assertEqual(first.trip_routes, {"trip": "route"})
        self.assertEqual(connection.execute.await_count, 2)

    async def test_pruned_historical_hash_rehydrates_stop_times_before_activation(
        self,
    ) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": "route_id,service_id,trip_id\nr,s,t\n",
            "stops.txt": "stop_id,stop_name\nstop,Stop\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
        }
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        archive_bytes.seek(0)

        class _RehydrateConnection(_RecordingConnection):
            async def execute(self, statement, parameters=()):
                self.execute_calls.append((statement, tuple(parameters)))
                if "content_sha256" in statement and "SELECT id" in statement:
                    return _ExecuteResult(
                        rows=[
                            (
                                42,
                                datetime(2026, 9, 1, tzinfo=timezone.utc),
                                False,
                                True,
                            )
                        ]
                    )
                return _ExecuteResult()

        pool = _RecordingPool()
        pool.recording_connection = _RehydrateConnection(pool.calls)
        daemon = NtaBusDaemon("unused")
        daemon.pool = pool
        copied_rows = []

        async def strict_copy(_connection, table, columns, rows):
            copied_rows.extend(rows)
            self.assertEqual(table, "bus_stop_times")
            self.assertEqual(len(columns), 6)
            return len(copied_rows)

        with patch("bus_daemon._copy_rows", side_effect=strict_copy):
            result = await daemon._import_static_feed(
                archive_bytes,
                "old-content-hash",
                datetime(2026, 9, 13, tzinfo=timezone.utc),
            )

        self.assertTrue(result.imported)
        self.assertEqual(result.feed_version_id, 42)
        self.assertEqual(result.stop_times, 1)
        self.assertEqual(copied_rows, [(42, "t", 1, "stop", 43_200, 43_260)])
        delete_statements = [
            statement
            for statement, _parameters in pool.execute_calls
            if "DELETE FROM bus_stop_times" in statement
        ]
        self.assertEqual(len(delete_statements), 2)

    async def test_existing_active_hash_backfills_shapes_after_migration(self) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": (
                "route_id,service_id,trip_id,shape_id\n"
                "r,s,t,bus-shape\n"
            ),
            "stops.txt": "stop_id,stop_name\nstop,Stop\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
            "shapes.txt": (
                "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
                "bus-shape,53,-9,0\n"
                "bus-shape,53.1,-8.9,1\n"
            ),
        }
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        archive_bytes.seek(0)

        class _ShapeBackfillConnection(_RecordingConnection):
            async def execute(self, statement, parameters=()):
                self.execute_calls.append((statement, tuple(parameters)))
                if "content_sha256" in statement and "SELECT id" in statement:
                    return _ExecuteResult(
                        rows=[
                            (
                                42,
                                datetime(2026, 9, 1, tzinfo=timezone.utc),
                                True,
                                False,
                            )
                        ]
                    )
                return _ExecuteResult()

        pool = _RecordingPool()
        pool.recording_connection = _ShapeBackfillConnection(pool.calls)
        daemon = NtaBusDaemon("unused")
        daemon.pool = pool
        copied_rows = []

        async def strict_copy(_connection, table, columns, rows):
            copied_rows.extend(rows)
            self.assertEqual(table, "bus_shape_points")
            self.assertEqual(len(columns), 6)
            return len(copied_rows)

        with patch("bus_daemon._copy_rows", side_effect=strict_copy):
            result = await daemon._import_static_feed(
                archive_bytes,
                "current-content-hash",
                datetime(2026, 9, 13, tzinfo=timezone.utc),
            )

        self.assertTrue(result.imported)
        self.assertEqual(result.feed_version_id, 42)
        self.assertEqual(result.stop_times, 0)
        self.assertEqual(result.shape_points, 2)
        self.assertEqual(
            copied_rows,
            [
                (42, "bus-shape", 0, 53.0, -9.0, None),
                (42, "bus-shape", 1, 53.1, -8.9, None),
            ],
        )
        self.assertTrue(
            any(
                "SET shapes_imported = TRUE" in statement
                for statement, _parameters in pool.execute_calls
            )
        )


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_realtime_worker_waits_for_the_reservation_margin(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key", realtime_interval_seconds=60)
        daemon.init = AsyncMock()
        daemon.close = AsyncMock()
        daemon._active_feed_version_id = AsyncMock(return_value=None)
        daemon._install_signal_handlers = lambda: None
        daemon.refresh_static_feed = AsyncMock()
        scheduled: list[tuple[str, int]] = []

        async def record_schedule(name, _function, interval_seconds, **_kwargs) -> None:
            scheduled.append((name, interval_seconds))
            if name == "GTFS-Realtime":
                daemon._shutdown.set()

        daemon.schedule_task = record_schedule

        await daemon.run()

        self.assertIn(
            (
                "GTFS-Realtime",
                daemon.realtime_interval_seconds + RATE_LIMIT_SAFETY_SECONDS,
            ),
            scheduled,
        )

    async def test_shutdown_cancels_an_active_initial_import_before_close(self) -> None:
        daemon = NtaBusDaemon("unused")
        daemon.init = AsyncMock()
        daemon.close = AsyncMock()
        daemon._active_feed_version_id = AsyncMock(return_value=None)
        daemon._install_signal_handlers = lambda: None
        import_started = asyncio.Event()
        import_cancelled = asyncio.Event()

        async def blocked_import() -> None:
            import_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                import_cancelled.set()

        daemon.refresh_static_feed = blocked_import
        run_task = asyncio.create_task(daemon.run())
        await import_started.wait()

        daemon._shutdown.set()
        await asyncio.wait_for(run_task, timeout=1)

        self.assertTrue(import_cancelled.is_set())
        daemon.close.assert_awaited_once()

    async def test_existing_feed_polls_while_static_refresh_is_running(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon.init = AsyncMock()
        daemon.close = AsyncMock()
        daemon._install_signal_handlers = lambda: None
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(
            return_value=ActiveBusIds(1, frozenset(), {})
        )
        daemon._reserve_realtime_request = AsyncMock(return_value=None)
        import_started = asyncio.Event()
        import_cancelled = asyncio.Event()
        realtime_polled = asyncio.Event()

        async def blocked_import() -> None:
            async with daemon._feed_lock:
                import_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    import_cancelled.set()

        async def run_worker(name, _function, _interval_seconds, **_kwargs) -> None:
            if name == "GTFS-Realtime":
                await import_started.wait()
                await daemon.poll_realtime()
                realtime_polled.set()
                daemon._shutdown.set()
            else:
                await daemon._shutdown.wait()

        daemon.refresh_static_feed = blocked_import
        daemon.schedule_task = run_worker

        await asyncio.wait_for(daemon.run(), timeout=1)

        self.assertTrue(realtime_polled.is_set())
        self.assertTrue(import_cancelled.is_set())
        daemon.close.assert_awaited_once()


class StaticFeedSelectionTests(unittest.TestCase):
    def test_invalid_stop_coordinates_reject_the_feed(self) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": "route_id,service_id,trip_id\nr,s,t\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
        }
        for latitude, longitude in (("nan", "-9"), ("53", "inf"), ("91", "-9"), ("53", "-181")):
            with self.subTest(latitude=latitude, longitude=longitude):
                zip_bytes = io.BytesIO()
                with zipfile.ZipFile(zip_bytes, "w") as archive:
                    for filename, contents in files.items():
                        archive.writestr(filename, contents)
                    archive.writestr(
                        "stops.txt",
                        "stop_id,stop_name,stop_lat,stop_lon\n"
                        f"stop,Stop,{latitude},{longitude}\n",
                    )
                zip_bytes.seek(0)
                with zipfile.ZipFile(zip_bytes) as archive:
                    with self.assertRaisesRegex(FeedFormatError, "invalid stop coordinates"):
                        _select_static_feed(archive)

    def test_only_bus_rows_and_their_parent_stops_are_selected(self) -> None:
        for route_type in (3, 11, 200, 204, 209, 700, 701, 715, 716, 800):
            with self.subTest(route_type=route_type):
                self.check_bus_selection(route_type)

    def check_bus_selection(self, route_type: int) -> None:
        files = {
            "agency.txt": (
                "agency_id,agency_name,agency_url,agency_timezone\n"
                "bus-agency,Bus Co,https://bus.test,Europe/Dublin\n"
                "rail-agency,Rail Co,https://rail.test,Europe/Dublin\n"
            ),
            "routes.txt": (
                "route_id,agency_id,route_short_name,route_long_name,route_type,route_color,route_text_color\n"
                f"bus-route,bus-agency,10,Town,{route_type},112233,FFFFFF\n"
                "rail-route,rail-agency,R1,Rail,2,,\n"
            ),
            "trips.txt": (
                "route_id,service_id,trip_id,trip_headsign,direction_id,shape_id\n"
                "bus-route,weekday,bus-trip,Town,1,bus-shape\n"
                "rail-route,weekday,rail-trip,City,0,rail-shape\n"
            ),
            "stops.txt": (
                "stop_id,stop_code,stop_name,stop_lat,stop_lon,parent_station\n"
                "bus-stop,100,Bus stop,53.0,-9.0,bus-parent\n"
                "bus-parent,,Bus station,53.0,-9.0,\n"
                "rail-stop,200,Rail stop,54.0,-8.0,\n"
            ),
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "bus-trip,24:10:00,24:11:00,bus-stop,1\n"
                "rail-trip,12:00:00,12:01:00,rail-stop,1\n"
            ),
            "shapes.txt": (
                "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled\n"
                "bus-shape,53.0,-9.0,0,0\n"
                "bus-shape,53.1,-8.9,4,12.5\n"
                "rail-shape,54.0,-8.0,0,0\n"
            ),
        }
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        zip_bytes.seek(0)

        with zipfile.ZipFile(zip_bytes) as archive:
            selection = _select_static_feed(archive)
            stop_times = list(_iter_bus_stop_times(archive, selection.trip_ids))
            shape_points = list(
                _iter_bus_shape_points(archive, selection.shape_ids)
            )

        self.assertEqual({row[0] for row in selection.agencies}, {"bus-agency"})
        self.assertEqual({row[0] for row in selection.routes}, {"bus-route"})
        self.assertEqual(
            {row[0] for row in selection.stops}, {"bus-stop", "bus-parent"}
        )
        self.assertEqual({row[0] for row in selection.trips}, {"bus-trip"})
        self.assertEqual(selection.shape_ids, frozenset({"bus-shape"}))
        self.assertEqual(selection.shape_point_count, 2)
        self.assertEqual(
            stop_times,
            [("bus-trip", 1, "bus-stop", 87_000, 87_060)],
        )
        self.assertEqual(
            shape_points,
            [
                ("bus-shape", 0, 53.0, -9.0, 0.0),
                ("bus-shape", 4, 53.1, -8.9, 12.5),
            ],
        )

    def test_missing_referenced_shape_rejects_the_feed(self) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": (
                "route_id,service_id,trip_id,shape_id\n"
                "r,s,t,missing-shape\n"
            ),
            "stops.txt": "stop_id,stop_name\nstop,Stop\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
            "shapes.txt": (
                "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
                "another-shape,53,-9,0\n"
            ),
        }
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        zip_bytes.seek(0)

        with zipfile.ZipFile(zip_bytes) as archive:
            with self.assertRaisesRegex(
                FeedFormatError, "reference missing shapes: missing-shape"
            ):
                _select_static_feed(archive)

    def test_shapes_file_is_optional_when_bus_trips_have_no_shape(self) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": "route_id,service_id,trip_id\nr,s,t\n",
            "stops.txt": "stop_id,stop_name\nstop,Stop\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
        }
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        zip_bytes.seek(0)

        with zipfile.ZipFile(zip_bytes) as archive:
            selection = _select_static_feed(archive)

        self.assertEqual(selection.shape_ids, frozenset())
        self.assertEqual(selection.shape_point_count, 0)

    def test_missing_stop_dependency_rejects_the_feed(self) -> None:
        files = {
            "agency.txt": "agency_id,agency_name\na,Agency\n",
            "routes.txt": "route_id,agency_id,route_type\nr,a,3\n",
            "trips.txt": "route_id,service_id,trip_id\nr,s,t\n",
            "stops.txt": "stop_id,stop_name\nother,Other\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:00:00,missing,1\n"
            ),
        }
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        zip_bytes.seek(0)

        with zipfile.ZipFile(zip_bytes) as archive:
            with self.assertRaises(FeedFormatError):
                _select_static_feed(archive)

    def test_single_agency_id_may_be_omitted(self) -> None:
        files = {
            "agency.txt": "agency_name\nOnly Agency\n",
            "routes.txt": "route_id,route_type\nr,3\n",
            "trips.txt": "route_id,service_id,trip_id\nr,s,t\n",
            "stops.txt": "stop_id,stop_name\nstop,Stop\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t,12:00:00,12:01:00,stop,1\n"
            ),
        }
        zip_bytes = io.BytesIO()
        with zipfile.ZipFile(zip_bytes, "w") as archive:
            for filename, contents in files.items():
                archive.writestr(filename, contents)
        zip_bytes.seek(0)

        with zipfile.ZipFile(zip_bytes) as archive:
            selection = _select_static_feed(archive)

        self.assertEqual(selection.agencies[0][0], DEFAULT_AGENCY_ID)
        self.assertEqual(selection.routes[0][1], DEFAULT_AGENCY_ID)


class StaticArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_refresh_keeps_each_zip_and_replaces_latest_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            daemon = NtaBusDaemon("unused", archive_directory=directory)
            daemon.record_fetch = AsyncMock()
            daemon._import_static_feed = AsyncMock(
                return_value=StaticImportResult(1, imported=True, row_count=1)
            )
            for payload in (
                b"first imported archive",
                b"replacement archive",
                b"replacement archive",
            ):
                daemon._download_static_feed = AsyncMock(return_value=(
                    io.BytesIO(payload), hashlib.sha256(payload).hexdigest(),
                    datetime.now(timezone.utc), len(payload),
                ))
                await daemon.refresh_static_feed()
                archives = list(Path(directory).glob("*.zip"))
                self.assertEqual(len(archives), 1)
                self.assertEqual(archives[0].read_bytes(), payload)
                version = Path(directory, "versions", f"{hashlib.sha256(payload).hexdigest()}.zip")
                self.assertEqual(version.read_bytes(), payload)
                self.assertEqual(version.stat().st_ino, archives[0].stat().st_ino)
            self.assertEqual(len(list(Path(directory, "versions").glob("*.zip"))), 2)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    async def test_failed_import_keeps_last_successful_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            daemon = NtaBusDaemon("unused", archive_directory=directory)
            daemon._archive_static_feed(
                io.BytesIO(b"last good archive"),
                hashlib.sha256(b"last good archive").hexdigest(),
            )
            daemon.record_fetch = AsyncMock()
            daemon._download_static_feed = AsyncMock(return_value=(
                io.BytesIO(b"invalid"), "hash", datetime.now(timezone.utc), 7,
            ))
            daemon._import_static_feed = AsyncMock(side_effect=FeedFormatError("invalid"))
            await daemon.refresh_static_feed()
            self.assertEqual(next(Path(directory).glob("*.zip")).read_bytes(), b"last good archive")
            self.assertEqual(daemon.record_fetch.call_args.args[2], "failed")

    def test_failed_archive_write_is_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            daemon = NtaBusDaemon("unused", archive_directory=directory)
            daemon._archive_static_feed(
                io.BytesIO(b"last good archive"),
                hashlib.sha256(b"last good archive").hexdigest(),
            )
            with patch("bus_daemon.shutil.copyfileobj", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    daemon._archive_static_feed(
                        io.BytesIO(b"replacement"),
                        hashlib.sha256(b"replacement").hexdigest(),
                    )
            self.assertEqual(next(Path(directory).glob("*.zip")).read_bytes(), b"last good archive")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_different_sources_keep_separate_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            for source in ("https://example.test/a.zip", "https://example.test/b.zip"):
                daemon = NtaBusDaemon("unused", gtfs_url=source, archive_directory=directory)
                daemon._archive_static_feed(
                    io.BytesIO(source.encode()), hashlib.sha256(source.encode()).hexdigest()
                )
            self.assertEqual(len(list(Path(directory).glob("*.zip"))), 2)


class ResilienceAndOptimizationTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_retry_after_supports_delta_seconds_and_http_date(self) -> None:
        now = datetime(2026, 12, 11, 20, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(_parse_retry_after("120", now=now), 120.0)
        self.assertEqual(_parse_retry_after(" 0 ", now=now), 0.0)
        self.assertEqual(_parse_retry_after("-5", now=now), 0.0)
        self.assertEqual(_parse_retry_after("99999", now=now), MAX_RETRY_AFTER_SECONDS)
        self.assertEqual(
            _parse_retry_after("Fri, 11 Dec 2026 20:03:00 GMT", now=now),
            180.0,
        )
        self.assertEqual(
            _parse_retry_after("Fri, 11 Dec 2026 19:55:00 GMT", now=now),
            0.0,
        )
        self.assertIsNone(_parse_retry_after("not-a-date", now=now))
        self.assertIsNone(_parse_retry_after(None, now=now))

    def test_presorted_hashes_match_sorted_canonical_json(self) -> None:
        stop_update = parse_trip_updates(
            {
                "entity": [
                    {
                        "id": "e1",
                        "tripUpdate": {
                            "trip": {
                                "tripId": "t1",
                                "routeId": "r1",
                                "startDate": "20261211",
                                "startTime": "09:15:00",
                            },
                            "vehicle": {"id": "v1"},
                            "stopTimeUpdate": [
                                {
                                    "stopSequence": 3,
                                    "stopId": "s1",
                                    "arrival": {"time": "1789286500", "delay": 45},
                                    "departure": {"time": "1789286520", "delay": 50},
                                }
                            ],
                        },
                    }
                ]
            }
        )[0]
        expected_stop_hash = _stable_payload_hash(
            {
                "trip_id": stop_update.trip_id,
                "route_id": stop_update.route_id,
                "service_date": stop_update.service_date,
                "vehicle_id": stop_update.vehicle_id,
                "trip_instance_key": stop_update.trip_instance_key,
                "stop_id": stop_update.stop_id,
                "stop_sequence": stop_update.stop_sequence,
                "schedule_relationship": stop_update.schedule_relationship,
                "arrival_time": stop_update.arrival_time,
                "departure_time": stop_update.departure_time,
                "arrival_delay_seconds": stop_update.arrival_delay_seconds,
                "departure_delay_seconds": stop_update.departure_delay_seconds,
            },
            pre_sorted=False,
        )
        self.assertEqual(stop_update.update_hash, expected_stop_hash)
        self.assertEqual(_stop_update_state_hash(stop_update), expected_stop_hash)

        vehicle = parse_vehicle_positions(
            {
                "entity": [
                    {
                        "id": "v1",
                        "vehicle": {
                            "trip": {"tripId": "t1", "routeId": "r1", "startDate": "20261211"},
                            "vehicle": {"id": "fleet-1", "label": "Bus 1", "licensePlate": "261-D-1"},
                            "position": {"latitude": 53.3, "longitude": -6.2, "bearing": 90, "speed": 8.5},
                            "currentStopSequence": 2,
                            "stopId": "s1",
                            "currentStatus": 1,
                            "congestionLevel": 2,
                            "occupancyStatus": 3,
                            "occupancyPercentage": 55,
                        },
                    }
                ]
            }
        )[0]
        expected_vehicle_hash = _stable_payload_hash(
            {
                "vehicle_instance_key": vehicle.vehicle_instance_key,
                "vehicle_id": vehicle.vehicle_id,
                "vehicle_label": vehicle.vehicle_label,
                "license_plate": vehicle.license_plate,
                "trip_instance_key": vehicle.trip_instance_key,
                "trip_id": vehicle.trip_id,
                "route_id": vehicle.route_id,
                "service_date": vehicle.service_date,
                "schedule_relationship": vehicle.schedule_relationship,
                "latitude": vehicle.latitude,
                "longitude": vehicle.longitude,
                "bearing": vehicle.bearing,
                "speed": vehicle.speed,
                "current_stop_sequence": vehicle.current_stop_sequence,
                "stop_id": vehicle.stop_id,
                "current_status": vehicle.current_status,
                "congestion_level": vehicle.congestion_level,
                "occupancy_status": vehicle.occupancy_status,
                "occupancy_percentage": vehicle.occupancy_percentage,
            },
            pre_sorted=False,
        )
        self.assertEqual(vehicle.update_hash, expected_vehicle_hash)
        self.assertEqual(_vehicle_position_state_hash(vehicle), expected_vehicle_hash)

    async def test_live_insert_skips_stop_times_cte_when_stop_id_is_present(self) -> None:
        daemon = NtaBusDaemon("unused")
        pool = _RecordingPool()
        daemon.pool = pool
        feed = _parse_trip_updates_feed(
            {
                "header": {"incrementality": "FULL_DATASET"},
                "entity": [
                    {
                        "id": "e1",
                        "tripUpdate": {
                            "trip": {"tripId": "t1", "routeId": "r1", "startDate": "20261211"},
                            "stopTimeUpdate": [
                                {"stopSequence": 1, "stopId": "s1", "arrival": {"delay": 10}},
                                {"stopSequence": 2, "arrival": {"delay": 20}},
                            ],
                        },
                    }
                ],
            }
        )

        await daemon._insert_trip_updates(
            1,
            feed.stop_updates,
            feed.trip_freshness,
            datetime(2026, 12, 11, tzinfo=timezone.utc),
        )

        live_calls = [
            call for call in pool.calls if "INSERT INTO bus_stop_live" in call[0]
        ]
        self.assertEqual(len(live_calls), 2)
        direct_calls = [c for c in live_calls if "bus_stop_times" not in c[0]]
        lookup_calls = [c for c in live_calls if "bus_stop_times" in c[0]]
        self.assertEqual(len(direct_calls), 1)
        self.assertEqual(len(lookup_calls), 1)
        self.assertEqual(len(direct_calls[0][1]), 1)
        self.assertEqual(len(lookup_calls[0][1]), 1)

    async def test_429_retry_after_sets_backoff_and_skips_next_poll(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(
            return_value=ActiveBusIds(1, frozenset({"r1"}), {"t1": "r1"})
        )
        daemon._reserve_realtime_request = AsyncMock(return_value="trip_updates")
        daemon._fetch_realtime_payload = AsyncMock(
            side_effect=RealtimeFetchError(
                "GTFS-Realtime returned HTTP 429",
                status=429,
                retry_after=240.0,
            )
        )
        daemon._extend_realtime_backoff = AsyncMock()
        daemon.record_fetch = AsyncMock()

        await daemon.poll_realtime()

        self.assertEqual(daemon._consecutive_realtime_failures, 1)
        self.assertGreater(daemon._realtime_backoff_until, 0.0)
        daemon._extend_realtime_backoff.assert_awaited_once_with(240.0)

        daemon._reserve_realtime_request.reset_mock()
        await daemon.poll_realtime()
        daemon._reserve_realtime_request.assert_not_awaited()

    async def test_5xx_backoff_resets_after_successful_poll(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        daemon._active_feed_version_id = AsyncMock(return_value=1)
        daemon._load_active_bus_ids = AsyncMock(
            return_value=ActiveBusIds(1, frozenset({"r1"}), {"t1": "r1"})
        )
        daemon._reserve_realtime_request = AsyncMock(return_value="vehicles")
        daemon._fetch_realtime_payload = AsyncMock(
            side_effect=RealtimeFetchError(
                "GTFS-Realtime returned HTTP 503", status=503
            )
        )
        daemon._extend_realtime_backoff = AsyncMock()
        daemon.record_fetch = AsyncMock()

        await daemon.poll_realtime()
        self.assertEqual(daemon._consecutive_realtime_failures, 1)
        daemon._extend_realtime_backoff.assert_awaited_once()

        daemon._realtime_backoff_until = 0.0
        daemon._fetch_realtime_payload = AsyncMock(
            return_value=json.dumps({"entity": []}).encode()
        )
        daemon._upsert_vehicle_positions = AsyncMock(return_value=0)
        await daemon.poll_realtime()
        self.assertEqual(daemon._consecutive_realtime_failures, 0)
        self.assertEqual(daemon._realtime_backoff_until, 0.0)

    async def test_transient_db_write_error_retries_once_and_recovers(self) -> None:
        daemon = NtaBusDaemon("unused", api_key="key")
        attempts = 0

        async def flaky_write(*_args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionResetError("connection lost")
            return 7

        with (
            patch("bus_daemon._is_transient_db_error", return_value=True),
            patch("bus_daemon.asyncio.sleep", new=AsyncMock()),
        ):
            result = await daemon._run_db_write(flaky_write, 1)

        self.assertEqual(result, 7)
        self.assertEqual(attempts, 2)

    async def test_static_download_does_not_retry_404(self) -> None:
        class _Resp:
            status = 404
            headers: dict[str, str] = {}
            content_length = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

        calls = 0

        class _Session:
            def get(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                return _Resp()

        daemon = NtaBusDaemon("unused")
        daemon.session = _Session()
        with self.assertRaises(RealtimeFetchError):
            await daemon._download_static_feed()
        self.assertEqual(calls, 1)

    def test_fast_hashes_match_json_dumps_for_unicode_and_edge_values(self) -> None:
        stop_update = parse_trip_updates(
            {
                "header": {"timestamp": "1765480000"},
                "entity": [
                    {
                        "id": "e1",
                        "tripUpdate": {
                            "trip": {
                                "tripId": 't"1\\x',
                                "routeId": "Bus Éireann",
                                "startDate": "20261211",
                                "startTime": "08:00:00",
                            },
                            "vehicle": {"id": "Dún\nLaoghaire"},
                            "stopTimeUpdate": [
                                {
                                    "stopSequence": 1,
                                    "stopId": "Baile Átha Cliath",
                                    "arrival": {"delay": -5, "time": "1765480100"},
                                    "departure": {"delay": 0, "time": "99999999999999999999"},
                                    "scheduleRelationship": "CUSTOM_REL",
                                }
                            ],
                        },
                    }
                ],
            }
        )[0]
        self.assertIsNone(stop_update.departure_time)
        expected_stop = _stable_payload_hash(
            {
                "trip_id": stop_update.trip_id,
                "route_id": stop_update.route_id,
                "service_date": stop_update.service_date,
                "vehicle_id": stop_update.vehicle_id,
                "trip_instance_key": stop_update.trip_instance_key,
                "stop_id": stop_update.stop_id,
                "stop_sequence": stop_update.stop_sequence,
                "schedule_relationship": stop_update.schedule_relationship,
                "arrival_time": stop_update.arrival_time,
                "departure_time": stop_update.departure_time,
                "arrival_delay_seconds": stop_update.arrival_delay_seconds,
                "departure_delay_seconds": stop_update.departure_delay_seconds,
            },
            pre_sorted=False,
        )
        self.assertEqual(stop_update.update_hash, expected_stop)
        self.assertEqual(_stop_update_state_hash(stop_update), expected_stop)

        vehicle = parse_vehicle_positions(
            {
                "entity": [
                    {
                        "id": "v1",
                        "vehicle": {
                            "trip": {"tripId": "t1", "routeId": "Bus Éireann", "startDate": "20261211"},
                            "vehicle": {
                                "id": "fleet-É",
                                "label": 'L"1\\2',
                                "licensePlate": "261-D-É",
                            },
                            "position": {
                                "latitude": 53.3498,
                                "longitude": -6.2603,
                                "bearing": float("nan"),
                                "speed": float("inf"),
                            },
                            "currentStatus": "CUSTOM_STATUS",
                            "congestionLevel": "CUSTOM_CONGESTION",
                            "occupancyStatus": "CUSTOM_OCCUPANCY",
                        },
                    }
                ]
            }
        )[0]
        expected_vehicle = _stable_payload_hash(
            {
                "vehicle_instance_key": vehicle.vehicle_instance_key,
                "vehicle_id": vehicle.vehicle_id,
                "vehicle_label": vehicle.vehicle_label,
                "license_plate": vehicle.license_plate,
                "trip_instance_key": vehicle.trip_instance_key,
                "trip_id": vehicle.trip_id,
                "route_id": vehicle.route_id,
                "service_date": vehicle.service_date,
                "schedule_relationship": vehicle.schedule_relationship,
                "latitude": vehicle.latitude,
                "longitude": vehicle.longitude,
                "bearing": vehicle.bearing,
                "speed": vehicle.speed,
                "current_stop_sequence": vehicle.current_stop_sequence,
                "stop_id": vehicle.stop_id,
                "current_status": vehicle.current_status,
                "congestion_level": vehicle.congestion_level,
                "occupancy_status": vehicle.occupancy_status,
                "occupancy_percentage": vehicle.occupancy_percentage,
            },
            pre_sorted=False,
        )
        self.assertEqual(vehicle.update_hash, expected_vehicle)
        self.assertEqual(_vehicle_position_state_hash(vehicle), expected_vehicle)


if __name__ == "__main__":
    unittest.main()
