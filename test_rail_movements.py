"""Regression coverage for the movement fix recovered from legacy master."""
import unittest
from contextlib import asynccontextmanager
from datetime import time
from unittest.mock import AsyncMock, patch

from daemon import (
    MOVEMENT_FOLLOWUP_SECONDS, TYPE_MAP_REFRESH_INTERVAL, TYPE_MAP_RETRY_SECONDS,
    IrishRailDaemon,
)
from rail.notices import classify_service_alert, parse_service_alert


def movement(location, order, arrival="12:00", date="14 Sep 2026"):
    return (
        f"<movement><TrainCode> A1 </TrainCode><TrainDate>{date}</TrainDate>"
        f"<LocationCode>{location}</LocationCode><LocationOrder>{order}</LocationOrder>"
        f"<Arrival>{arrival}</Arrival><StopType>-</StopType></movement>"
    )


def feed(*stops):
    return "<movements>" + "".join(stops) + "</movements>"


class RecordingPool:
    def __init__(self):
        self.rows = []
        self.pending = []
        self.fail_commit = False
        self.fail_after = None

    @asynccontextmanager
    async def connection(self):
        try:
            yield self
        finally:
            self.pending = []

    async def execute(self, _statement, values):
        if self.fail_after == len(self.pending):
            raise RuntimeError("insert failed")
        self.pending.append(values)

    async def commit(self):
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.rows.extend(self.pending)
        self.pending = []


class MovementDedupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.daemon = IrishRailDaemon("unused")
        self.pool = RecordingPool()
        self.daemon.pool = self.pool
        self.daemon.fetch_api = AsyncMock(return_value=feed(
            movement("cnlly", 1), movement("bray", 2)
        ))

    async def fetch(self):
        return await self.daemon._fetch_train_movements("A1", "14 Sep 2026")

    async def test_only_the_changed_stop_is_inserted(self):
        self.assertEqual(await self.fetch(), 2)
        self.assertEqual(await self.fetch(), -1)
        self.daemon.fetch_api.return_value = feed(
            movement("cnlly", 1), movement("bray", 2, arrival="12:03")
        )
        self.assertEqual(await self.fetch(), 1)
        self.assertEqual(len(self.pool.rows), 3)
        self.assertEqual(self.pool.rows[-1][2], "BRAY")
        self.assertEqual(self.pool.rows[-1][12], "12:03")
        self.assertIsNone(self.pool.rows[-1][16])

    async def test_commit_failure_does_not_suppress_the_retry(self):
        self.pool.fail_commit = True
        self.assertEqual(await self.fetch(), 0)
        self.assertEqual(self.daemon.prev_movement_hashes, {})
        self.assertEqual(self.pool.rows, [])
        self.pool.fail_commit = False
        self.assertEqual(await self.fetch(), 2)

    async def test_insert_failure_does_not_publish_partial_hashes(self):
        self.pool.fail_after = 1
        self.assertEqual(await self.fetch(), 0)
        self.assertEqual(self.daemon.prev_movement_hashes, {})
        self.assertEqual(self.pool.rows, [])
        self.pool.fail_after = None
        self.assertEqual(await self.fetch(), 2)

    async def test_repeated_station_visits_have_separate_hashes(self):
        self.daemon.fetch_api.return_value = feed(
            movement("bray", 1), movement("bray", 3, arrival="12:30")
        )
        self.assertEqual(await self.fetch(), 2)
        self.assertEqual(await self.fetch(), -1)
        self.assertEqual(len(self.daemon.prev_movement_hashes), 2)

    async def test_cleanup_keeps_all_stops_for_active_services(self):
        await self.fetch()
        self.daemon.prev_movement_hashes[("old", "13 Sep 2026", "BRAY", 1)] = "old"
        self.daemon.fetch_api.return_value = (
            "<trains><train><TrainCode> A1 </TrainCode>"
            "<TrainDate>14 Sep 2026</TrainDate></train></trains>"
        )
        await self.daemon.cleanup_stale_hashes()
        self.assertEqual(len(self.daemon.prev_movement_hashes), 2)
        self.assertTrue(all(key[0] == "A1" for key in self.daemon.prev_movement_hashes))

    async def test_a_pass_where_every_train_failed_is_recorded_as_failed(self):
        trains = (
            "<trains><train><TrainCode>A1</TrainCode><TrainDate>14 Sep 2026</TrainDate></train>"
            "<train><TrainCode>A2</TrainCode><TrainDate>14 Sep 2026</TrainDate></train></trains>"
        )
        self.daemon.fetch_api = AsyncMock(
            side_effect=lambda endpoint, *_: trains if endpoint == "getCurrentTrainsXML" else None
        )
        await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.pool.rows[-1][:4], ("getTrainMovementsXML", 0, "failed", "2/2 trains failed"))

        self.daemon.fetch_api = AsyncMock(side_effect=lambda endpoint, params=None: (
            trains if endpoint == "getCurrentTrainsXML"
            else feed(movement("cnlly", 1)) if params["TrainId"] == "A1" else None
        ))
        await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.pool.rows[-1][:4], ("getTrainMovementsXML", 1, "success", "1/2 trains failed"))

    async def test_followup_stores_final_arrival_then_stops(self):
        live = (
            "<trains><train><TrainCode> A1 </TrainCode>"
            "<TrainDate> 14 Sep 2026 </TrainDate></train></trains>"
        )
        current = live
        arrival = ""

        async def response(endpoint, params=None):
            if endpoint == "getCurrentTrainsXML":
                return current
            return feed(movement("bray", 2, arrival=arrival).replace(
                "<StopType>", "<LocationType>D</LocationType><StopType>"
            ))

        self.daemon.fetch_api = AsyncMock(side_effect=response)
        self.daemon.record_fetch = AsyncMock()
        await self.daemon.fetch_all_train_movements()
        current = "<trains/>"
        await self.daemon.fetch_all_train_movements()
        self.assertEqual(len(self.pool.rows), 1)
        current = None
        await self.daemon.fetch_all_train_movements()
        self.assertIn(("A1", "14 Sep 2026"), self.daemon.movement_trains)
        current = live
        await self.daemon.fetch_all_train_movements()
        self.assertIsNone(self.daemon.movement_trains[("A1", "14 Sep 2026")])
        current = "<trains/>"
        arrival = "12:04"
        await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.pool.rows[-1][12], "12:04")
        self.assertEqual(len(self.pool.rows), 2)
        self.assertNotIn(("A1", "14 Sep 2026"), self.daemon.movement_trains)
        self.daemon.fetch_api.reset_mock()
        await self.daemon.fetch_all_train_movements()
        self.daemon.fetch_api.assert_awaited_once_with("getCurrentTrainsXML")

    async def test_followup_expires_without_extending_the_window(self):
        self.daemon.movement_trains[("A1", "14 Sep 2026")] = 100
        self.daemon.fetch_api = AsyncMock(side_effect=lambda endpoint, *_: (
            "<trains/>" if endpoint == "getCurrentTrainsXML" else None
        ))
        self.daemon.record_fetch = AsyncMock()
        with patch("daemon.time.monotonic", return_value=100 + MOVEMENT_FOLLOWUP_SECONDS - 1):
            await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.daemon.movement_trains[("A1", "14 Sep 2026")], 100)
        self.daemon.fetch_api.reset_mock()
        with patch("daemon.time.monotonic", return_value=100 + MOVEMENT_FOLLOWUP_SECONDS):
            await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.daemon.movement_trains, {})
        self.daemon.fetch_api.assert_awaited_once_with("getCurrentTrainsXML")

    async def test_followup_waits_between_requests(self):
        train = ("A1", "14 Sep 2026")
        self.daemon.movement_trains[train] = 100
        self.daemon._movement_pass_at = 100
        self.daemon.fetch_api = AsyncMock(side_effect=lambda endpoint, *_: (
            "<trains/>" if endpoint == "getCurrentTrainsXML" else None
        ))
        self.daemon.record_fetch = AsyncMock()
        requests = []
        for elapsed in (60, 1799, 1801, 1860, 3601):
            self.daemon.fetch_api.reset_mock()
            with patch("daemon.time.monotonic", return_value=100 + elapsed):
                await self.daemon.fetch_all_train_movements()
            requests.append(self.daemon.fetch_api.await_count - 1)
        self.assertEqual(requests, [0, 0, 1, 0, 1])

    async def test_cleanup_keeps_followed_hashes(self):
        await self.fetch()
        self.daemon.movement_trains[("A1", "14 Sep 2026")] = 100
        self.daemon.prev_movement_hashes[("old", "13 Sep 2026", "BRAY", 1)] = "old"
        self.daemon.fetch_api.return_value = "<trains/>"
        await self.daemon.cleanup_stale_hashes()
        self.assertEqual(len(self.daemon.prev_movement_hashes), 2)
        self.assertTrue(all(key[0] == "A1" for key in self.daemon.prev_movement_hashes))

    async def test_empty_followup_does_not_fail_live_pass(self):
        self.daemon.movement_trains[("A2", "14 Sep 2026")] = None
        self.daemon.fetch_api = AsyncMock(side_effect=lambda endpoint, params=None: (
            "<trains><train><TrainCode>A1</TrainCode>"
            "<TrainDate>14 Sep 2026</TrainDate></train></trains>"
            if endpoint == "getCurrentTrainsXML"
            else feed(movement("bray", 2)) if params["TrainId"] == "A1" else None
        ))
        await self.daemon.fetch_all_train_movements()
        self.assertEqual(self.pool.rows[-1][:4], ("getTrainMovementsXML", 1, "success", None))

    async def test_seed_restores_hashes_and_remaining_window(self):
        row = (
            "A1", "14 Sep 2026", "BRAY", None, 2, "D", "", "",
            time(12), None, None, None, None, None, False, False, None, 120,
        )
        self.pool.execute = AsyncMock(return_value=AsyncMock(
            fetchall=AsyncMock(return_value=[row])
        ))
        with patch("daemon.time.monotonic", return_value=1000):
            await self.daemon.seed_movement_followups()
        self.assertEqual(self.daemon.movement_trains[("A1", "14 Sep 2026")], 880)
        self.daemon.fetch_api.return_value = feed(
            movement("bray", 2, arrival="").replace(
                "<StopType>", "<LocationType>D</LocationType>"
                "<ScheduledArrival>12:00</ScheduledArrival><StopType>"
            )
        )
        self.assertEqual(await self.fetch(), -1)
        self.assertEqual(self.pool.rows, [])


class TypeMapTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_type_keeps_its_codes_and_retries_soon(self):
        daemon = IrishRailDaemon("unused")
        codes = {"D": {"E101"}, "M": {"A1"}, "S": {"P1"}}
        daemon._fetch_train_codes_by_type = AsyncMock(side_effect=lambda t: codes[t])
        await daemon._refresh_type_map()
        self.assertEqual(daemon._type_map, {"E101": "DART", "A1": "Mainline", "P1": "Suburban"})

        codes["D"] = None
        codes["M"] = {"A2"}
        daemon._type_map_attempted_at -= TYPE_MAP_REFRESH_INTERVAL
        await daemon._refresh_type_map()
        self.assertEqual(daemon._type_map, {"E101": "DART", "A2": "Mainline", "P1": "Suburban"})

        calls = daemon._fetch_train_codes_by_type.await_count
        await daemon._refresh_type_map()
        self.assertEqual(daemon._fetch_train_codes_by_type.await_count, calls)
        daemon._type_map_attempted_at -= TYPE_MAP_RETRY_SECONDS
        codes["D"] = {"E102"}
        await daemon._refresh_type_map()
        self.assertEqual(daemon._type_map["E102"], "DART")
        self.assertNotIn("E101", daemon._type_map)


class ServiceAlertParsingTest(unittest.TestCase):
    RAW = {
        "head": "Delays of up to +10/15minutes",
        "text": "Due to a signalling fault.",
        "start": "2026-11-24T16:44:00",
        "end": "2026-11-24T23:59:00",
        "locationCodes": ["gstns", "MHIDE"],
        "products": ["Train", "DART"],
        "eventStops": [{"sStop": "Malahide", "eStop": "Greystones", "direction": "1"}],
    }

    def test_body_edit_updates_the_same_alert(self):
        first = parse_service_alert(self.RAW)
        edited = parse_service_alert({**self.RAW, "text": "Now up to 30 minutes."})
        self.assertEqual(first["alert_key"], edited["alert_key"])
        self.assertNotEqual(first["content_hash"], edited["content_hash"])
        self.assertEqual(first["location_codes"], ["GSTNS", "MHIDE"])
        self.assertEqual(first["starts_local"], "2026-11-24T16:44")
        self.assertEqual(first["category"], "delay")

    def test_unusable_items_are_skipped(self):
        self.assertIsNone(parse_service_alert({**self.RAW, "start": None}))
        self.assertIsNone(parse_service_alert({**self.RAW, "head": " "}))
        self.assertIsNone(parse_service_alert("not a dict"))

    def test_categories_from_live_notices(self):
        cases = {
            "Balbriggan - Lift out of order": "accessibility",
            "Howth Junction - Lift out of order due to Door Project Works": "accessibility",
            "19:00 Dublin Heuston to Cork (Kent) expected +25 minutes delayed.": "delay",
            "Customer Notice: This train has reduced capacity": "capacity",
            "Enterprise services currently unavailable to book": "booking",
            "Bus transfer between Ballina and Manulla Junction": "disruption",
            "Delays of up to +15mins": "delay",
        }
        for head, category in cases.items():
            self.assertEqual(classify_service_alert(head, ""), category, head)


if __name__ == "__main__":
    unittest.main()
