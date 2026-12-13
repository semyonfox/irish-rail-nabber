"""Regression coverage for the movement fix recovered from legacy master."""
import asyncio
import time
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg

from daemon import (
    MAX_HASH_CACHE_SIZE,
    TRAIN_SNAPSHOT_HEARTBEAT_SECONDS,
    IrishRailDaemon,
    _trim_cache,
    classify_service_alert,
    normalize_late_minutes,
    parse_hacon_datetime,
    parse_service_alert,
)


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


class BatchingPool:
    def __init__(self):
        self.batches = []
        self.commits = 0

    @asynccontextmanager
    async def connection(self):
        yield self

    @asynccontextmanager
    async def cursor(self):
        yield self

    async def execute(self, statement, values=None):
        return SimpleNamespace(rowcount=1)

    async def executemany(self, statement, rows):
        self.batches.append((statement, list(rows)))

    async def commit(self):
        self.commits += 1


class EfficiencyAndBoundsTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_trains_dedups_unchanged_trains_until_heartbeat(self):
        daemon = IrishRailDaemon("unused")
        pool = BatchingPool()
        daemon.pool = pool
        daemon._refresh_type_map = AsyncMock()
        daemon.record_fetch = AsyncMock()

        def xml(lat_a, lat_b):
            return (
                f"<trains>"
                f"<train><TrainCode>A1</TrainCode><TrainStatus>R</TrainStatus>"
                f"<TrainLatitude>{lat_a}</TrainLatitude><TrainLongitude>-6.2</TrainLongitude>"
                f"<TrainDate>11 Dec 2026</TrainDate><Direction>N</Direction><PublicMessage/></train>"
                f"<train><TrainCode>B2</TrainCode><TrainStatus>R</TrainStatus>"
                f"<TrainLatitude>{lat_b}</TrainLatitude><TrainLongitude>-6.2</TrainLongitude>"
                f"<TrainDate>11 Dec 2026</TrainDate><Direction>S</Direction><PublicMessage/></train>"
                f"</trains>"
            )

        daemon.fetch_api = AsyncMock(return_value=xml("53.30", "53.40"))
        await daemon.fetch_trains()
        self.assertEqual(len(pool.batches), 1)
        self.assertEqual(len(pool.batches[0][1]), 2)

        daemon.fetch_api = AsyncMock(return_value=xml("53.31", "53.40"))
        await daemon.fetch_trains()
        self.assertEqual(len(pool.batches), 2)
        self.assertEqual([row[0] for row in pool.batches[1][1]], ["A1"])

        await daemon.fetch_trains()
        self.assertEqual(len(pool.batches), 2)

        fp, _ts = daemon.prev_train_hashes["B2"]
        daemon.prev_train_hashes["B2"] = (
            fp,
            time.monotonic() - TRAIN_SNAPSHOT_HEARTBEAT_SECONDS - 1,
        )
        await daemon.fetch_trains()
        self.assertEqual(len(pool.batches), 3)
        self.assertEqual([row[0] for row in pool.batches[2][1]], ["B2"])

    async def test_cleanup_stale_hashes_bounds_all_caches(self):
        daemon = IrishRailDaemon("unused")
        daemon.station_codes = ["BRAY"]
        daemon.prev_train_hashes = {"A1": ("h1", 1.0), "OLD": ("h2", 1.0)}
        daemon.prev_hacon_train_hashes = {"A1": "h1", "OLD": "h2"}
        daemon.prev_boards_hashes = {"BRAY": "b1", "GONE": "b2"}
        daemon.prev_train_at_station_hashes = {
            "A1:BRAY:14 Sep 2026": "ok",
            "OLD:BRAY:14 Sep 2026": "stale",
            "malformed": "stale",
        }
        daemon.fetch_api = AsyncMock(
            return_value=(
                "<trains><train><TrainCode>A1</TrainCode>"
                "<TrainDate>14 Sep 2026</TrainDate></train></trains>"
            )
        )
        await daemon.cleanup_stale_hashes()
        self.assertEqual(set(daemon.prev_train_hashes), {"A1"})
        self.assertEqual(set(daemon.prev_hacon_train_hashes), {"A1"})
        self.assertEqual(set(daemon.prev_boards_hashes), {"BRAY"})
        self.assertEqual(
            set(daemon.prev_train_at_station_hashes), {"A1:BRAY:14 Sep 2026"}
        )

        big = {i: i for i in range(MAX_HASH_CACHE_SIZE + 5)}
        self.assertEqual(_trim_cache(big, MAX_HASH_CACHE_SIZE), 5)
        self.assertEqual(len(big), MAX_HASH_CACHE_SIZE)

    async def test_recover_pool_serializes_concurrent_reopens(self):
        daemon = IrishRailDaemon("unused")
        daemon.pool = type("Pool", (), {"closed": True})()
        opened = 0

        async def open_pool():
            nonlocal opened
            await asyncio.sleep(0.01)
            opened += 1
            daemon.pool = type("Pool", (), {"closed": False})()

        daemon._open_pool = open_pool
        err = psycopg.OperationalError("connection dropped")
        await asyncio.gather(*(daemon._recover_pool(err) for _ in range(5)))
        self.assertEqual(opened, 1)

    async def test_refresh_delay_history_rollups_commits(self):
        daemon = IrishRailDaemon("unused")
        pool = BatchingPool()
        daemon.pool = pool
        await daemon.refresh_delay_history_rollups()
        self.assertEqual(pool.commits, 1)

    def test_parse_hacon_datetime_and_normalize_late_minutes(self):
        self.assertEqual(
            parse_hacon_datetime("11/12/2026 10:42:05"),
            datetime(2026, 12, 11, 10, 42, 5),
        )
        self.assertEqual(
            parse_hacon_datetime("1/2/2026 9:05:00"),
            datetime(2026, 2, 1, 9, 5, 0),
        )
        self.assertIsNone(parse_hacon_datetime("01/01/1900 00:00:00"))
        self.assertIsNone(parse_hacon_datetime("not-a-date"))
        self.assertEqual(normalize_late_minutes(-5, "10:00", "10:01", "09:55", "09:56"), -5)
        self.assertIsNone(normalize_late_minutes(-900, "23:55", "23:56", "00:05", "00:06"))
        self.assertIsNone(normalize_late_minutes(-120, "23:55", "23:56", "21:55", "21:56"))

    async def test_station_boards_combine_commits_and_isolate_failures(self):
        class PartialFailPool(BatchingPool):
            def __init__(self):
                super().__init__()
                self.rollbacks = 0

            async def executemany(self, statement, rows):
                row_list = list(rows)
                if any(row[1] == "BAD" for row in row_list):
                    raise RuntimeError("bad station")
                self.batches.append((statement, row_list))

            async def rollback(self):
                self.rollbacks += 1

        daemon = IrishRailDaemon("unused")
        pool = PartialFailPool()
        daemon.pool = pool
        daemon.station_codes = ["GOOD", "BAD"]
        daemon.record_fetch = AsyncMock()

        def board_xml(code):
            return (
                '<ArrayOfObjStationData xmlns="http://api.irishrail.ie/realtime/">'
                f"<objStationData><Traincode>E1</Traincode><Stationcode>{code}</Stationcode>"
                "<Traindate>11 Dec 2026</Traindate><Status>En Route</Status>"
                "<Late>2</Late><Exparrival>10:02</Exparrival><Expdepart>10:03</Expdepart>"
                "<Scharrival>10:00</Scharrival><Schdepart>10:01</Schdepart></objStationData>"
                "</ArrayOfObjStationData>"
            )

        async def fake_fetch(endpoint, params=None):
            return board_xml(params["StationCode"])

        daemon.fetch_api = fake_fetch
        await daemon.fetch_all_station_boards()
        self.assertEqual(len(pool.batches), 1)
        self.assertEqual(pool.batches[0][1][0][1], "GOOD")
        self.assertGreaterEqual(pool.rollbacks, 2)
        self.assertIn("GOOD", daemon.prev_boards_hashes)
        self.assertNotIn("BAD", daemon.prev_boards_hashes)

    async def test_movements_combine_batches_and_cache_unchanged_xml(self):
        daemon = IrishRailDaemon("unused")
        pool = BatchingPool()
        daemon.pool = pool
        daemon.record_fetch = AsyncMock()

        async def fake_fetch(endpoint, params=None):
            if endpoint == "getCurrentTrainsXML":
                return (
                    '<ArrayOfObjTrainPositions xmlns="http://api.irishrail.ie/realtime/">'
                    "<objTrainPositions><TrainCode>A1</TrainCode><TrainDate>11 Dec 2026</TrainDate></objTrainPositions>"
                    "<objTrainPositions><TrainCode>A2</TrainCode><TrainDate>11 Dec 2026</TrainDate></objTrainPositions>"
                    "</ArrayOfObjTrainPositions>"
                )
            code = params["TrainId"]
            return (
                '<ArrayOfObjTrainMovements xmlns="http://api.irishrail.ie/realtime/">'
                f"<objTrainMovements><TrainCode>{code}</TrainCode><TrainDate>11 Dec 2026</TrainDate>"
                "<LocationCode>CNLLY</LocationCode><LocationOrder>1</LocationOrder>"
                "<Arrival>10:00</Arrival><StopType>C</StopType></objTrainMovements>"
                "</ArrayOfObjTrainMovements>"
            )

        daemon.fetch_api = fake_fetch
        await daemon.fetch_all_train_movements()
        self.assertEqual(len(pool.batches), 1)
        self.assertEqual(len(pool.batches[0][1]), 2)
        self.assertEqual(pool.commits, 1)

        await daemon.fetch_all_train_movements()
        self.assertEqual(len(pool.batches), 1)
        self.assertEqual(pool.commits, 1)

    async def test_fetch_trains_commits_batch_and_fetch_history_together(self):
        daemon = IrishRailDaemon("unused")
        pool = BatchingPool()
        daemon.pool = pool
        daemon._refresh_type_map = AsyncMock()
        daemon.fetch_api = AsyncMock(
            return_value=(
                "<trains><train><TrainCode>A1</TrainCode><TrainStatus>R</TrainStatus>"
                "<TrainLatitude>53.30</TrainLatitude><TrainLongitude>-6.2</TrainLongitude>"
                "<TrainDate>11 Dec 2026</TrainDate><Direction>N</Direction><PublicMessage/></train></trains>"
            )
        )
        await daemon.fetch_trains()
        self.assertEqual(len(pool.batches), 1)
        self.assertEqual(pool.commits, 1)


if __name__ == "__main__":
    unittest.main()
