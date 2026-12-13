"""Feed staleness rules behind the daemon's feed-health alerts."""
import asyncio
import random
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import psycopg

from daemon import (
    HEARTBEAT_STALE_SECONDS,
    LOOP_STALL_SECONDS,
    STATION_LIST_INTERVAL_SECONDS,
    STATION_LIST_RETRY_SECONDS,
    FeedEvent,
    FeedHealth,
    IrishRailDaemon,
    heartbeat_healthy,
    next_feed_health,
    next_upstream_pause,
    parse_feed_thresholds,
    poll_interval,
    retry_delay,
    stale_feeds,
)
from test_rail_movements import RecordingPool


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


class Response:
    def __init__(self, status, body=""):
        self.status = status
        self._body = body

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class ScriptedSession:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def get(self, _url, params=None):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def quiet_sleep(_seconds):
    async def _sleep(_delay):
        return None

    return _sleep


TRAIN_XML = (
    "<trains><train><TrainCode>A1</TrainCode><TrainStatus>R</TrainStatus>"
    "<TrainLatitude>53.3</TrainLatitude><TrainLongitude>-6.2</TrainLongitude>"
    "<TrainDate>11 Dec 2026</TrainDate><Direction>Northbound</Direction>"
    "<PublicMessage></PublicMessage></train></trains>"
)


class UpstreamRecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.daemon = IrishRailDaemon("unused")
        self.daemon.pool = RecordingPool()
        self.daemon._rng = random.Random(0)
        self.daemon._sleep = quiet_sleep(0)
        self.daemon._refresh_type_map = AsyncMock()

    async def test_retry_delay_is_jittered_inside_the_backoff(self):
        rng = random.Random(1)
        delays = [retry_delay(0, rng) for _ in range(30)]
        self.assertTrue(all(0.5 <= delay <= 1 for delay in delays))
        self.assertGreater(max(delays) - min(delays), 0.05)
        base, delay = next_upstream_pause(0, rng)
        self.assertEqual(base, 5)
        self.assertTrue(2.5 <= delay <= 5)
        self.assertEqual(next_upstream_pause(base, rng)[0], 10)
        self.assertEqual(next_upstream_pause(120, rng)[0], 120)

    async def test_timeout_then_a_later_poll_succeeds(self):
        session = ScriptedSession([asyncio.TimeoutError()] * 3 + [Response(200, "<trains></trains>")])
        self.daemon.session = session
        await self.daemon.fetch_trains()
        self.assertEqual(self.daemon.pool.rows[-1][:3], ("getCurrentTrainsXML", 0, "failed"))
        self.assertTrue(self.daemon.upstream_paused("getCurrentTrainsXML"))
        self.assertEqual(session.calls, 3)

        recorded = len(self.daemon.pool.rows)
        await self.daemon.fetch_trains()
        self.assertEqual(session.calls, 3)
        self.assertEqual(len(self.daemon.pool.rows), recorded)

        self.daemon._clear_upstream("getCurrentTrainsXML")
        await self.daemon.fetch_trains()
        self.assertEqual(self.daemon.pool.rows[-1][:3], ("getCurrentTrainsXML", 0, "success"))
        self.assertFalse(self.daemon.upstream_paused("getCurrentTrainsXML"))

    async def test_http_500_pauses_the_endpoint_until_the_next_attempt(self):
        session = ScriptedSession([Response(500)] * 3)
        self.daemon.session = session
        self.assertIsNone(await self.daemon.fetch_api("getHaconTrainsXML"))
        self.assertEqual(session.calls, 3)
        self.assertTrue(self.daemon.upstream_paused("getHaconTrainsXML"))
        self.assertIsNone(await self.daemon.fetch_api("getHaconTrainsXML"))
        self.assertEqual(session.calls, 3)

        self.daemon._upstream_blocked_until["getHaconTrainsXML"] = time.monotonic() - 1
        session.script.append(Response(200, "<ok/>"))
        self.assertEqual(await self.daemon.fetch_api("getHaconTrainsXML"), "<ok/>")
        self.assertFalse(self.daemon.upstream_paused("getHaconTrainsXML"))

    async def test_a_client_error_does_not_pause_the_endpoint(self):
        session = ScriptedSession([Response(404)] * 3)
        self.daemon.session = session
        self.assertIsNone(await self.daemon.fetch_api("getCurrentTrainsXML"))
        self.assertEqual(session.calls, 3)
        self.assertFalse(self.daemon.upstream_paused("getCurrentTrainsXML"))

    async def test_malformed_xml_is_a_failed_fetch_and_the_next_poll_works(self):
        self.daemon.fetch_api = AsyncMock(return_value="<not xml")
        await self.daemon.fetch_trains()
        self.assertEqual(self.daemon.pool.rows[-1][2], "failed")
        self.assertIsNone(self.daemon.prev_trains_hash)

        self.daemon.fetch_api = AsyncMock(return_value="<trains></trains>")
        await self.daemon.fetch_trains()
        self.assertEqual(self.daemon.pool.rows[-1][:3], ("getCurrentTrainsXML", 0, "success"))

    async def test_a_dropped_insert_does_not_stick_or_publish_a_partial_batch(self):
        class DroppingPool(RecordingPool):
            def __init__(self):
                super().__init__()
                self.drop = True

            async def execute(self, statement, values=None):
                if self.drop and "train_snapshots" in statement:
                    self.drop = False
                    raise psycopg.OperationalError("the database connection dropped")
                await RecordingPool.execute(self, statement, values)

        self.daemon.pool = DroppingPool()
        self.daemon.fetch_api = AsyncMock(return_value=TRAIN_XML)
        await self.daemon.fetch_trains()
        self.assertIsNone(self.daemon.prev_trains_hash)
        self.assertEqual(self.daemon.pool.rows[-1][2], "failed")
        self.assertEqual(self.daemon.pool.pending, [])
        await self.daemon.fetch_trains()
        self.assertIsNotNone(self.daemon.prev_trains_hash)
        self.assertEqual(self.daemon.pool.rows[-1][2], "success")
        self.assertEqual(sum(row[0] == "A1" for row in self.daemon.pool.rows), 1)


class SchedulerRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_raised_fetch_does_not_stop_the_loop(self):
        daemon = IrishRailDaemon("unused")
        seen = []

        async def work():
            seen.append(1)
            if len(seen) == 1:
                raise RuntimeError("upstream exploded")
            daemon._shutdown.set()

        await daemon.schedule_task("trains", work, 0.01)
        self.assertEqual(seen, [1, 1])

    async def test_a_hung_fetch_is_abandoned_and_the_next_run_happens(self):
        daemon = IrishRailDaemon("unused")
        daemon._task_budgets["trains"] = 0.05
        seen = []

        async def work():
            seen.append(1)
            if len(seen) == 1:
                await asyncio.sleep(30)
            daemon._shutdown.set()

        started = time.monotonic()
        await daemon.schedule_task("trains", work, 0.01)
        self.assertEqual(seen, [1, 1])
        self.assertLess(time.monotonic() - started, 2)

    async def test_empty_station_list_retries_in_a_minute_not_a_day(self):
        self.assertEqual(poll_interval("stations", 86400, False), STATION_LIST_RETRY_SECONDS)
        self.assertEqual(poll_interval("stations", 86400, True), STATION_LIST_INTERVAL_SECONDS)
        self.assertEqual(poll_interval("trains", 5, False), 5)

        daemon = IrishRailDaemon("unused")
        waits = []

        async def pause(seconds):
            waits.append(seconds)
            return True

        daemon._pause = pause
        await daemon.schedule_task("stations", AsyncMock(), 86400)
        self.assertEqual(waits, [STATION_LIST_RETRY_SECONDS])
        daemon.station_codes = ["BRAY"]
        await daemon.schedule_task("stations", AsyncMock(), 86400)
        self.assertEqual(waits, [STATION_LIST_RETRY_SECONDS, STATION_LIST_INTERVAL_SECONDS])

    async def test_a_closed_pool_is_reopened_and_collection_continues(self):
        daemon = IrishRailDaemon("unused")
        daemon.pool = type("Pool", (), {"closed": True})()
        opened = []

        async def open_pool():
            opened.append(1)
            daemon.pool = type("Pool", (), {"closed": False})()

        daemon._open_pool = open_pool
        seen = []

        async def work():
            seen.append(1)
            if len(seen) == 1:
                raise psycopg.OperationalError("the database connection dropped")
            daemon._shutdown.set()

        await daemon.schedule_task("history-rollups", work, 0.01)
        self.assertEqual(opened, [1])
        self.assertEqual(seen, [1, 1])

    async def test_a_statement_timeout_does_not_reopen_the_pool(self):
        daemon = IrishRailDaemon("unused")
        daemon.pool = type("Pool", (), {"closed": False})()
        opened = []

        async def open_pool():
            opened.append(1)

        daemon._open_pool = open_pool

        timeout = psycopg.errors.QueryCanceled()
        self.assertIsInstance(timeout, psycopg.OperationalError)

        async def once():
            try:
                raise timeout
            finally:
                daemon._shutdown.set()

        await daemon.schedule_task("history-rollups", once, 0.01)
        self.assertEqual(opened, [])


class HeartbeatTest(unittest.TestCase):
    def test_a_stalled_loop_fails_the_healthcheck(self):
        now = 1_000_000.0
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rail-daemon-heartbeat"
            path.write_text(f"{now - 10:.3f} {now - 5:.3f}\n", encoding="utf-8")
            self.assertTrue(heartbeat_healthy(path, now))
            path.write_text(
                f"{now - LOOP_STALL_SECONDS - 1:.3f} {now - 5:.3f}\n", encoding="utf-8"
            )
            self.assertFalse(heartbeat_healthy(path, now))
            path.write_text(
                f"{now - 10:.3f} {now - HEARTBEAT_STALE_SECONDS - 1:.3f}\n",
                encoding="utf-8",
            )
            self.assertFalse(heartbeat_healthy(path, now))
            self.assertFalse(heartbeat_healthy(path.with_name("missing"), now))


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
