"""Which trip alerts are proposed, claimed and sent."""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, time as wall_time, timedelta
from unittest.mock import patch

import aiohttp

from rail import alert_push as push
from rail.trip_alerts import BOARD, MOVEMENT, Previous, decide, in_window, quiet, stale_data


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
    async def test_what_firebase_answers_decide(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        def refusal(status, code, **headers):
            return web.json_response({"error": {"details": [{"errorCode": code}]}}, status=status, headers=headers)

        answers = [
            (web.json_response({}), (push.SENT, 0)),
            (refusal(404, "UNREGISTERED"), (push.REFUSED, 0)),
            # a wrong project id must not delete every phone
            (web.json_response({"error": {"status": "NOT_FOUND"}}, status=404), (push.FAILED, 0)),
            (refusal(400, "INVALID_ARGUMENT"), (push.FAILED, 0)),
            (refusal(429, "QUOTA_EXCEEDED"), (push.LIMITED, 60)),
            (refusal(503, "UNAVAILABLE", **{"Retry-After": "30"}), (push.RETRY, 30)),
            (web.Response(status=302, headers={"Location": "/elsewhere"}), (push.FAILED, 0)),
            (web.Response(status=500, body=b"x" * (push.MAX_RESPONSE + 1)), (push.RETRY, 10)),
            (refusal(401, "UNAUTHENTICATED"), (push.RETRY, 10)),
            (web.json_response({}), (push.SENT, 0)),
        ]
        queue = [answer for answer, _ in answers]
        paths, sent = [], []

        async def handler(request):
            paths.append(request.path)
            if request.path == "/slow":
                await asyncio.Event().wait()
            if request.path == "/token":
                return web.json_response({"access_token": "fixture", "expires_in": 3599})
            sent.append(await request.json())
            return queue.pop(0)

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        server = TestServer(app)
        self.addAsyncCleanup(server.close)
        loop = asyncio.get_running_loop()
        debug = loop.get_debug()
        loop.set_debug(False)
        try:
            await server.start_server(access_log=None)
        finally:
            loop.set_debug(debug)
        base = str(server.make_url("/"))
        row = dict(kind="android", endpoint="test_address", mode="rail", alert_id="saved",
                   train_code="A1", service_date="2026-12-24",
                   evidence={"label": "Galway", "from": "HSTON", "to": "GALWY"},
                   scheduled_departure=datetime(2026, 12, 24, 17, 25, tzinfo=UTC), cancelled=True)
        key = rsa.generate_private_key(65537, 2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        with tempfile.NamedTemporaryFile("w") as file:
            json.dump({"project_id": "traein-test", "client_email": "a@example.test",
                       "private_key": key.decode()}, file)
            file.flush()
            async with aiohttp.ClientSession() as session:
                with (patch.object(push, "FCM", base), patch.object(push, "GOOGLE_TOKEN", base + "token"),
                      patch.object(push, "access", None), patch.dict(os.environ, {"FCM_KEY_FILE": file.name}),
                      self.assertLogs("rail.alert_push")):
                    for _, expected in answers:
                        self.assertEqual(await push.send(session, row), expected)
                    with patch.object(push, "TIMEOUT", aiohttp.ClientTimeout(total=0.1)):
                        self.assertEqual((await push.post(session, base + "slow", {}, b"")).code, 0)
        self.assertNotIn("/elsewhere", paths)
        # the token is reused until firebase refuses it
        self.assertEqual(paths.count("/token"), 2)
        self.assertEqual(json.loads(sent[0]["message"]["data"]["body"])["from"], "HSTON")
        self.assertFalse(push.allowed_web("https://web.push.apple.com@localhost/test"))
        self.assertFalse(push.allowed_web("https://web.push.apple.com:443/test"))

    @unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "requires disposable PostgreSQL")
    async def test_only_a_claim_uses_a_notice(self):
        from pathlib import Path
        from psycopg_pool import AsyncConnectionPool
        from rail.alert_delivery import claim, due
        from rail.trip_alerts import decisions

        async with AsyncConnectionPool(os.environ["TEST_DATABASE_URL"], min_size=1, max_size=1) as pool:
            async with pool.connection() as conn:
                await conn.execute("SET search_path=pg_temp")
                sql = Path("schema.sql").read_text().split("CREATE TABLE IF NOT EXISTS fetch_schedules")[0]
                for statement in sql.split(";"):
                    if "CREATE TABLE" in statement:
                        await conn.execute(statement)
                for migration in ("011_bus_gtfs", "028_rail_trips", "034_trip_alerts"):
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
                self.assertFalse(await claim(pool, ids, limits, retry=True))
                async with pool.connection() as conn:
                    await conn.execute("UPDATE rail_trip_alert_log SET retry_at=now()")
                    await conn.execute("UPDATE train_movements SET expected_departure=expected_departure+interval '1 minute'")
                self.assertEqual(await due(pool), ids)
                [again] = await claim(pool, ids, limits, retry=True)
                self.assertEqual(again["delay_minutes"], 14)
                self.assertFalse(await due(pool))
                async with pool.connection() as conn:
                    await conn.execute("UPDATE rail_trip_alert_log SET retried_at=NULL")
                    await conn.execute("UPDATE train_movements SET actual_departure=now()::time")
                self.assertFalse(await claim(pool, ids, limits, retry=True))


if __name__ == "__main__":
    unittest.main()
