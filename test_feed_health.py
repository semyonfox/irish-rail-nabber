"""Feed staleness rules behind the daemon's feed-health alerts."""
import time
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time as wall_time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp

from daemon import IrishRailDaemon
from rail.feed_health import (
    FeedEvent,
    FeedHealth,
    next_feed_health,
    parse_feed_thresholds,
    stale_feeds,
)
from rail.trip_alerts import BOARD, MOVEMENT, Previous, decide, in_window, stale_data
from test_rail_movements import RecordingPool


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


if __name__ == "__main__":
    unittest.main()
