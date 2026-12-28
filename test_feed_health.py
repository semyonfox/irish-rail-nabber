"""Feed staleness rules behind the daemon's feed-health alerts."""
import os
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import aiohttp
import psycopg

from daemon import IrishRailDaemon, day_time
from rail import backfill
from rail.feed_health import (
    FeedEvent,
    FeedHealth,
    next_feed_health,
    parse_feed_thresholds,
    stale_feeds,
)
from test_rail_movements import RecordingPool, feed, movement


class StaleFeedsTest(unittest.TestCase):
    def test_reports_feeds_past_their_threshold(self):
        stale = stale_feeds(
            {"trains": 400.0, "boards": 100.0},
            {"trains": 300, "boards": 600},
            uptime=3600,
        )
        self.assertEqual(stale, {"trains": 400.0})

    def test_downtime_before_a_restart_does_not_count(self):
        # last success a day ago, but the daemon only came back 2 minutes ago
        self.assertEqual(stale_feeds({"trains": 86400.0}, {"trains": 300}, 120), {})
        self.assertEqual(
            stale_feeds({"trains": 86400.0}, {"trains": 300}, 301), {"trains": 301}
        )

    def test_a_feed_that_never_succeeded_goes_stale_after_its_threshold(self):
        self.assertEqual(stale_feeds({"trains": None}, {"trains": 300}, 299), {})
        self.assertEqual(stale_feeds({}, {"trains": 300}, 400), {"trains": 400})


class ThresholdsTest(unittest.TestCase):
    def test_overrides_and_adds_to_the_defaults(self):
        self.assertEqual(
            parse_feed_thresholds(
                " trains=600, extra=60 ,", {"trains": 300, "boards": 600}
            ),
            {"trains": 600, "boards": 600, "extra": 60},
        )


class OvernightFetchTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_polls_still_succeed_after_deduplication(self):
        daemon = IrishRailDaemon("unused")
        daemon.pool = RecordingPool()
        daemon.station_codes = ["BRAY"]
        daemon._refresh_type_map = AsyncMock()
        daemon.fetch_api = AsyncMock(return_value="<empty />")

        collectors = (
            (daemon.fetch_trains, "getCurrentTrainsXML"),
            (daemon.fetch_hacon, "getHaconTrainsXML"),
            (daemon.fetch_all_station_boards, "getStationDataByCodeXML"),
        )
        for collect, endpoint in collectors:
            with self.subTest(endpoint=endpoint):
                await collect()
                await collect()
                self.assertEqual(
                    [row[:3] for row in daemon.pool.rows if row[0] == endpoint],
                    [(endpoint, 0, "success"), (endpoint, 0, "success")],
                )

        daemon.fetch_api.return_value = None
        await daemon.fetch_all_station_boards()
        self.assertEqual(daemon.pool.rows[-1][:3], ("getStationDataByCodeXML", 0, "failed"))


class AgesPool:
    """answers the feed-health query with a fixed age per endpoint"""

    def __init__(self, ages):
        self.ages = ages

    @asynccontextmanager
    async def connection(self):
        yield self

    async def execute(self, _statement, values):
        age = self.ages.get(values[0])
        return SimpleNamespace(fetchone=AsyncMock(return_value=(age,)))


class AlertSession:
    """records webhook bodies, and fails while `status` is an error"""

    def __init__(self):
        self.sent = []
        self.status = 200

    @asynccontextmanager
    async def post(self, _url, data):
        if self.status is None:
            raise aiohttp.ClientConnectionError("unreachable")
        self.sent.append(data.decode())
        yield SimpleNamespace(status=self.status)


class FeedAlertDeliveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.daemon = IrishRailDaemon("unused")
        self.daemon._started_at = time.monotonic() - 3600
        self.daemon.feed_thresholds = {"trains": 300}
        self.daemon.feed_alert_url = "http://alerts.invalid/topic"
        self.session = AlertSession()
        self.daemon.session = self.session

    async def check(self, age):
        self.daemon.pool = AgesPool({"trains": age})
        await self.daemon.check_feed_health()

    async def test_a_failed_alert_is_sent_on_the_next_check(self):
        self.session.status = None
        await self.check(400.0)
        self.assertEqual(self.session.sent, [])

        self.session.status = 200
        await self.check(460.0)
        self.assertEqual(len(self.session.sent), 1)
        self.assertIn("trains has had no successful fetch", self.session.sent[0])

        await self.check(520.0)
        self.assertEqual(len(self.session.sent), 1)

    async def test_an_error_response_counts_as_undelivered(self):
        self.session.status = 503
        await self.check(400.0)
        self.session.status = 200
        await self.check(460.0)
        self.assertEqual(len(self.session.sent), 2)
        self.assertIn("trains has had no successful fetch", self.session.sent[1])

    async def test_a_failed_recovery_is_sent_on_the_next_check(self):
        await self.check(400.0)
        self.session.status = None
        await self.check(5.0)
        self.session.status = 200
        await self.check(10.0)
        self.assertEqual(self.session.sent[-1], "irish rail feed trains is fetching again")
        self.assertEqual(len(self.session.sent), 2)

    async def test_an_outage_nobody_heard_about_ends_quietly(self):
        self.session.status = None
        await self.check(400.0)
        self.session.status = 200
        await self.check(5.0)
        await self.check(5.0)
        self.assertEqual(self.session.sent, [])

    async def test_a_recovery_nobody_heard_about_is_dropped_if_it_goes_stale_again(self):
        await self.check(400.0)
        self.session.status = None
        await self.check(5.0)
        self.session.status = 200
        await self.check(400.0)
        await self.check(460.0)
        self.assertEqual(len(self.session.sent), 1)

    def test_only_a_pending_alert_can_be_marked_delivered(self):
        for state in (FeedHealth.HEALTHY, FeedHealth.STALE):
            with self.subTest(state=state), self.assertRaises(ValueError):
                next_feed_health(state, FeedEvent.DELIVERED)


class MovementFollowupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.daemon = IrishRailDaemon("unused")
        self.pool = RecordingPool()
        self.daemon.pool = self.pool
        self.daemon.fetch_api = AsyncMock(return_value=feed(
            movement("cnlly", 1), movement("bray", 2)
        ))

    async def fetch(self):
        return await self.daemon._fetch_train_movements("A1", "14 Sep 2026")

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

    async def test_followup_expires_later_for_a_train_with_a_time(self):
        train = ("A1", "14 Sep 2026")
        self.daemon.record_fetch = AsyncMock()
        for arrival, hours in (("", 12), ("12:00", 24)):
            reply = feed(movement("bray", 2, arrival=arrival))
            self.daemon.fetch_api = AsyncMock(side_effect=lambda endpoint, *_: (
                "<trains/>" if endpoint == "getCurrentTrainsXML" else reply
            ))
            self.daemon.movement_trains[train] = 100
            for elapsed, kept in ((hours * 3600 - 1, True), (hours * 3600, False)):
                with self.subTest(hours=hours, kept=kept), patch(
                    "daemon.time.monotonic", return_value=100 + elapsed
                ):
                    await self.daemon._fetch_train_movements(*train)
                    await self.daemon.fetch_all_train_movements()
                    self.assertEqual(train in self.daemon.movement_trains, kept)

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
            day_time(12), None, None, None, None, None, False, False, None, 120,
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


def archived(code="A1"):
    calls = []
    for order, station, kind, event in [
        (1, "CORK", "O", "<Departure>09:05</Departure>"),
        (2, "HSTON", "D", "<Arrival>12:01</Arrival>"),
        (3, "OTHER", "C", ""),
    ]:
        calls.append(
            f"<objTrainMovements><TrainCode>{code}</TrainCode><TrainDate>14 Sep 2026</TrainDate>"
            f"<LocationCode>{station}</LocationCode><LocationOrder>{order}</LocationOrder>"
            f"<LocationType>{kind}</LocationType>{event}</objTrainMovements>"
        )
    return "<ArrayOfObjTrainMovements>" + "".join(calls) + "</ArrayOfObjTrainMovements>"


class ArchiveClient:
    def __init__(self, status=200):
        self.status = status
        self.requested = []

    @asynccontextmanager
    async def get(self, url, params, allow_redirects):
        self.requested.append(params["TrainId"])
        yield self

    async def text(self):
        return archived(self.requested[-1])


class ArchiveResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_or_slow_responses_are_not_retried(self):
        day = date(2026, 9, 14)
        for status, timeout, error in [(429, 5, RuntimeError), (200, 0, TimeoutError)]:
            client = ArchiveClient(status)
            with patch.object(backfill, "SLOW", timeout), self.assertRaises(error):
                await backfill.request(client, "A1", day)
            self.assertEqual(client.requested, ["A1"])
        with self.assertRaises(ValueError):
            backfill.parse_response(archived(), "A2", day)
        with self.assertRaises(ValueError):
            backfill.parse_response(archived(), "A1", date(2026, 9, 15))


@unittest.skipUnless(os.getenv("RAIL_BACKFILL_TEST_SOCKET"), "needs a disposable PostgreSQL socket")
class ArchiveDatabaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.conn = psycopg.connect(host=os.environ["RAIL_BACKFILL_TEST_SOCKET"],
                                    dbname="postgres", autocommit=True)
        self.addCleanup(self.conn.close)
        self.conn.execute("SET search_path = pg_temp")
        self.conn.execute("""
            CREATE TEMP TABLE fetch_history (
                endpoint text, status text, fetched_at timestamp, duration_ms int
            );
            CREATE TEMP TABLE train_movements (
                train_date date, train_code text, location_order int, location_code text,
                location_type text, scheduled_arrival time, scheduled_departure time,
                actual_arrival time, actual_departure time, fetched_at timestamp
            );
            INSERT INTO train_movements VALUES
                ('2026-09-14','A1',1,'CORK','O',NULL,NULL,NULL,'09:02','2026-09-14 09:03'),
                ('2026-09-14','A1',2,'HSTON','S',NULL,NULL,NULL,NULL,'2026-09-14 09:01'),
                ('2026-09-14','A1',2,'HSTON','D',NULL,NULL,NULL,NULL,'2026-09-14 09:03'),
                ('2026-09-14','A2',2,'COBH','D',NULL,NULL,NULL,NULL,'2026-09-14 09:03'),
                ('2026-09-14','A3',2,'HSTON','D',NULL,NULL,'12:02',NULL,'2026-09-14 12:03')
        """)
        self.conn.execute(Path("migrations/033_rail_backfill.sql").read_text())
        self.conn.execute("""
            INSERT INTO fetch_history SELECT feed, 'success',
                (now() AT TIME ZONE 'UTC') - n * interval '1 second', 100
            FROM unnest(%s::text[]) AS f(feed), generate_series(1,33) AS n
        """, (list(backfill.FEEDS),))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.disk = Path(folder.name)
        (self.disk / "PG_VERSION").touch()
        self.batch = uuid4()
        self.client = ArchiveClient()
        self.plan = {date(2026, 9, 14): {"A1": "final", "A2": "final", "A3": "final", "A4": "absent"}}

    async def collect(self, apply=True):
        with patch.object(backfill, "PAUSE", 0):
            return await backfill.run(self.conn, self.client, self.plan, self.batch,
                                      self.disk, 1, apply, self.disk)

    async def test_resume_only_missing_fields_and_undo_one_batch(self):
        with patch.object(backfill, "FREE", 0):
            self.assertEqual((await self.collect(False))["added"], 1)
            self.assertEqual((await self.collect())["added"], 1)
            first = self.batch
            self.batch = uuid4()
            self.assertEqual((await self.collect())["added"], 2)
            self.assertFalse(await self.collect())
        self.assertEqual(self.client.requested, ["A1", "A1", "A4"])
        self.assertEqual(self.conn.execute("""
            SELECT location_code, actual_arrival::text, actual_departure, expected_arrival
            FROM rail_backfill_calls WHERE train_code='A1'
        """).fetchall(), [("HSTON", "12:01:00", None, None)])
        backfill.undo(self.conn, first, True)
        self.assertEqual(self.conn.execute("SELECT DISTINCT train_code FROM rail_backfill_calls").fetchall(),
                         [("A4",)])
        self.assertEqual(self.conn.execute("""
            SELECT actual_departure::text FROM train_movements WHERE location_code='CORK'
        """).fetchone(), ("09:02:00",))

    async def test_empty_response_is_checkpointed_but_failure_is_not(self):
        self.client.status = 503
        with patch.object(backfill, "FREE", 0):
            with self.assertRaises(RuntimeError):
                await self.collect()
            self.client.status = 200
            self.client.text = AsyncMock(return_value="<ArrayOfObjTrainMovements/>")
            self.assertEqual((await self.collect())["empty"], 1)
            self.assertEqual((await self.collect())["empty"], 1)
        self.assertEqual(self.client.requested, ["A1", "A1", "A4"])

    async def test_one_unusable_journey_is_skipped_but_a_run_of_them_stops(self):
        self.client.text = AsyncMock(return_value=archived("OTHER"))
        with patch.object(backfill, "FREE", 0):
            self.assertEqual((await self.collect())["conflicts"], 1)
            with patch.object(backfill, "CONFLICTS", 1), self.assertRaisesRegex(RuntimeError, "in a row"):
                await self.collect()
        self.assertEqual(self.client.requested, ["A1", "A4"])

    async def test_disk_slow_and_stale_stop_before_request(self):
        with patch.object(backfill, "FREE", 2**62), self.assertRaisesRegex(RuntimeError, "free"):
            await self.collect()
        self.conn.execute("""
            UPDATE fetch_history SET duration_ms=1200
            WHERE fetched_at IN (SELECT DISTINCT fetched_at FROM fetch_history ORDER BY 1 DESC LIMIT 3)
        """)
        with patch.object(backfill, "FREE", 0), patch.object(backfill, "WAITS", 1):
            with self.assertRaisesRegex(RuntimeError, "slow"):
                await self.collect()
            self.conn.execute("UPDATE fetch_history SET status = 'failed'")
            with self.assertRaisesRegex(RuntimeError, "poll failed"):
                await self.collect()
            self.conn.execute("""
                UPDATE fetch_history SET status = 'success', fetched_at = fetched_at - interval '1 day'
            """)
            with self.assertRaisesRegex(RuntimeError, "stale"):
                await self.collect()
        self.assertFalse(self.client.requested)


if __name__ == "__main__":
    unittest.main()
