"""Feed staleness rules behind the daemon's feed-health alerts."""
import asyncio
import os
import time
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time as wall_time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp

from daemon import MOVEMENT_FOLLOWUP_SECONDS, IrishRailDaemon, day_time
from rail.feed_health import (
    FeedEvent,
    FeedHealth,
    next_feed_health,
    parse_feed_thresholds,
    stale_feeds,
)
from rail import alert_push as push
from rail.trip_alerts import BOARD, MOVEMENT, Previous, decide, in_window, quiet, stale_data
from test_rail_movements import RecordingPool, feed, movement


class TripAlertsTest(unittest.TestCase):
    def test_repeat_alerts_require_ten_more_minutes_or_a_cancellation(self):
        def check(delay, previous=None, cancelled=False):
            return decide(minimum=5, delay=delay, cancelled=cancelled, stale=False,
                          departed=False, previous=previous).number

        self.assertIsNone(check(4))
        self.assertEqual(check(5), 1)
        first = Previous(1, 5, False)
        self.assertIsNone(check(14, first))
        self.assertEqual(check(15, first), 2)
        self.assertEqual(check(None, first, True), 2)
        self.assertEqual(check(None, Previous(2, 15, False), True), 3)
        self.assertIsNone(check(40, Previous(2, 15, False)))
        self.assertIsNone(check(40, Previous(1, None, True)))

    def test_stale_evidence_or_a_recorded_departure_blocks_an_alert(self):
        now = datetime(2026, 12, 24, 8, tzinfo=UTC)
        old = now - timedelta(minutes=31)
        limits = {BOARD: 600, MOVEMENT: 1800}
        row = dict(board_poll=now, movement_poll=now, source="board",
                   reported_at=now, cancelled_at=None)
        self.assertFalse(stale_data(row, now, limits))
        for field in ("board_poll", "movement_poll", "reported_at", "cancelled_at"):
            stale = stale_data({**row, field: old}, now, limits)
            result = decide(minimum=5, delay=15, cancelled=field == "cancelled_at",
                            stale=stale, departed=False, previous=None)
            self.assertIsNone(result.number, field)
        self.assertIsNone(decide(minimum=5, delay=15, cancelled=False, stale=False,
                                 departed=True, previous=None).number)

    def test_windows_use_irish_wall_time_and_the_day_the_window_started(self):
        monday = datetime(2026, 6, 1, 6, tzinfo=UTC)
        self.assertTrue(in_window(monday, [1], wall_time(7), wall_time(8)))
        self.assertFalse(in_window(monday + timedelta(hours=1), [1], wall_time(7), wall_time(8)))
        tuesday = datetime(2026, 12, 22, 0, 15, tzinfo=UTC)
        self.assertTrue(in_window(tuesday, [1], wall_time(23), wall_time(1)))
        self.assertFalse(in_window(tuesday, [2], wall_time(23), wall_time(1)))

    def test_clock_changes_and_quiet_window(self):
        for day in ("2026-03-29", "2026-10-25"):
            for hour in (0, 1):
                at = datetime.fromisoformat(f"{day}T0{hour}:30:00+00:00")
                self.assertTrue(in_window(at, [6], wall_time(23), wall_time(3)))
                self.assertTrue(quiet(at, wall_time(22), wall_time(7)))
                self.assertEqual(in_window(at, [7], wall_time(1), wall_time(2)), day == "2026-10-25")
        self.assertFalse(quiet(datetime(2026, 3, 29, 6, tzinfo=UTC), wall_time(22), wall_time(7)))
        self.assertFalse(quiet(datetime(2026, 10, 25, 7, tzinfo=UTC), wall_time(22), wall_time(7)))


class PushTests(unittest.IsolatedAsyncioTestCase):
    async def test_untrusted_replies_and_redirects(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        answers = [b"{", b'{"data":[]}', b"x" * (push.MAX_RESPONSE + 1),
                   b'{"data":[{"status":"error","details":"invalid"}]}',
                   b'{"data":[{"status":"error","details":{"error":"DeviceNotRegistered"}}]}']
        calls = []

        async def handler(request):
            calls.append(request.path)
            if request.path == "/slow":
                await asyncio.Event().wait()
            if request.path == "/redirect":
                raise web.HTTPFound("/send")
            return web.Response(body=answers.pop(0))

        app = web.Application()
        app.router.add_route("*", "/{path}", handler)
        row = dict(endpoint="ExponentPushToken[test_endpoint_not_real_01]", mode="rail",
                   alert_id="saved", evidence={"label": "Galway", "from": "HSTON", "to": "GALWY"},
                   scheduled_departure=datetime(2026, 12, 24, 17, 25, tzinfo=UTC), cancelled=True)
        server = TestServer(app)
        self.addAsyncCleanup(server.close)
        loop = asyncio.get_running_loop()
        debug = loop.get_debug()
        loop.set_debug(False)
        try:
            await server.start_server(access_log=None)
        finally:
            loop.set_debug(debug)
        async with aiohttp.ClientSession() as session:
            base = str(server.make_url("/"))
            with patch.object(push, "EXPO", base), patch.dict(os.environ, {"EXPO_ACCESS_TOKEN": "fixture"}):
                result = await push.post(session, base + "redirect", {}, b"")
                self.assertEqual(result, (push.FAILED, None))
                self.assertEqual(calls, ["/redirect"])
                with patch.object(push, "TIMEOUT", aiohttp.ClientTimeout(total=0.1)):
                    result = await push.post(session, base + "slow", {}, b"")
                    self.assertEqual(result, (push.RETRY, None))
                for status in [push.FAILED] * 4 + [push.REFUSED]:
                    self.assertEqual(await push.expo(session, [row]), [(status, None)])
            self.assertFalse(push.allowed_web("https://web.push.apple.com@localhost/test"))
            self.assertFalse(push.allowed_web("https://web.push.apple.com:443/test"))

    @unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "requires disposable PostgreSQL")
    async def test_only_a_claim_uses_a_notice(self):
        from pathlib import Path
        from psycopg_pool import AsyncConnectionPool
        from rail.alert_delivery import claim
        from rail.trip_alerts import decisions

        async with AsyncConnectionPool(os.environ["TEST_DATABASE_URL"], min_size=1, max_size=1) as pool:
            async with pool.connection() as conn:
                await conn.execute("SET search_path=pg_temp")
                sql = Path("schema.sql").read_text().split("CREATE TABLE IF NOT EXISTS fetch_schedules")[0]
                for statement in sql.split(";"):
                    if "CREATE TABLE" in statement:
                        await conn.execute(statement)
                for migration in ("011_bus_gtfs", "028_rail_trips", "032_trip_alerts"):
                    await conn.execute(Path(f"migrations/{migration}.sql").read_text())
                await conn.execute(Path("rail/alert_test.sql").read_text())
            limits = {BOARD: 600, MOVEMENT: 1800}

            async def check():
                return await decisions(pool, limits, datetime.now(UTC), "send")

            with patch.dict(os.environ):
                ids = await check()
                self.assertEqual(len(ids), 1)
                os.environ.pop("TRIP_ALERTS_ALLOW", None)
                self.assertFalse(await claim(pool, ids, limits))
                os.environ["TRIP_ALERTS_ALLOW"] = "11111111-1111-4111-8111-111111111111,"
                self.assertFalse(await claim(pool, ids, limits))
                os.environ["TRIP_ALERTS_ALLOW"] = "all"
                async with pool.connection() as conn:
                    await conn.execute("UPDATE train_movements SET expected_departure=expected_departure+interval '1 minute'")
                self.assertFalse(await claim(pool, ids, limits))
                ids = await check()
                self.assertEqual(len(await claim(pool, ids, limits)), 1)
                self.assertFalse(await claim(pool, ids, limits))
                self.assertFalse(await check())
                async with pool.connection() as conn:
                    await conn.execute("UPDATE train_movements SET actual_departure=now()::time")
                self.assertFalse(await claim(pool, ids, limits, retry=True))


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


if __name__ == "__main__":
    unittest.main()
