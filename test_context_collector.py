import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone

import aiohttp

from context_collector import (
    LIVE_TIMEOUT,
    ContextCollector,
    TiiUnavailable,
    parse_archive_header,
    parse_archive_row,
    parse_live_observations,
    parse_tii_daily_class,
    parse_tii_sites,
    parse_tii_week,
    warning_rows,
)


class WeatherParsingTests(unittest.TestCase):
    def test_live_report_time_is_irish_local(self) -> None:
        summer = {"date": "24-07-2026", "reportTime": "19:00", "temperature": "4",
                  "rainfall": " 0.2 ", "windSpeed": "7", "windGust": "-", "humidity": " 98 "}
        (row,) = parse_live_observations(532, [summer, {"date": "garbage"}])

        # 19:00 IST is 18:00 UTC
        self.assertEqual(row[1], datetime(2026, 7, 24, 18, tzinfo=timezone.utc))
        self.assertEqual(row[3], 0.2)
        self.assertIsNone(row[5])
        self.assertEqual(row[7], 98.0)

    def test_live_missing_value_codes_are_not_stored(self) -> None:
        malin = {"date": "25-11-2026", "reportTime": "03:00", "temperature": "-",
                 "humidity": "-99", "weatherDescription": "N/A"}
        (row,) = parse_live_observations(1575, [malin])

        self.assertIsNone(row[2])
        self.assertIsNone(row[7])
        self.assertIsNone(row[10])

    def test_live_numeric_fields_and_invalid_dates(self) -> None:
        numeric = {
            "date": "25-11-2026",
            "reportTime": "04:00",
            "temperature": 11,
            "rainfall": 0.5,
            "windSpeed": -99,
            "humidity": True,
            "weatherDescription": "Fair",
        }
        (row,) = parse_live_observations(
            532, [numeric, {"date": "99-99-2026", "reportTime": "04:00"}]
        )
        self.assertEqual(row[2], 11.0)
        self.assertEqual(row[3], 0.5)
        self.assertIsNone(row[4])
        self.assertIsNone(row[7])
        self.assertEqual(row[10], "Fair")

    def test_archive_columns_follow_the_header_not_a_fixed_order(self) -> None:
        header = parse_archive_header(
            "date,ind,rain,ind,temp,ind,wetb,dewpt,vappr,rhum,msl,ind,wdsp,ind,wddir,ww,w,sun,vis,clht,clamt\n"
        )
        row = parse_archive_row(
            532, header,
            "01-nov-2026 00:00,2,0.4,0,11.8,0,11.4,11.1,13.2,95,1033.7,2,6,2,310,50,52,0.0,6000,12,7\n",
        )

        self.assertEqual(row[1], datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual((row[2], row[3], row[4], row[6], row[7], row[8], row[9]),
                         (11.8, 0.4, 6.0, 310.0, 95.0, 1033.7, 6000.0))
        self.assertIsNone(parse_archive_header("Station Name: DUBLIN AIRPORT"))
        self.assertIsNone(parse_archive_row(532, header, "01-nov-2026 00:00,2\n"))

    def test_warnings_without_an_id_still_get_a_stable_key(self) -> None:
        warning = {"headline": "Wind warning", "onset": "2026-11-25T06:00:00Z", "regions": ["EI07"]}
        self.assertEqual(warning_rows([warning])[0][0], warning_rows([dict(warning)])[0][0])
        self.assertEqual(warning_rows([{**warning, "id": "w1"}])[0][0], "w1")


class TrafficParsingTests(unittest.TestCase):
    def test_tii_speeds_are_converted_from_mm_per_second(self) -> None:
        (site,) = parse_tii_sites({"data": {"a": {
            "id": "a", "cosit": "000000001011", "speedLimit": 22222,
            "location": {"lat": 53.4, "lng": -6.2},
            "parameters": {"category": "Regional", "county": "Dublin"},
        }}})
        self.assertEqual(site[8], 80)

        week = parse_tii_week("a", date(2026, 11, 24), {"data": {
            "sourceDays": {"0": "2026-11-22 00:00:00", "1": "2026-11-17 00:00:00"},
            "speedBins": [None, [0, 4470]],
            "total": {"count": 432858, "averageSpeed": 18146.6, "workDayAverageSpeed": 17896.9},
            "byDirection": [{"direction": 2, "count": 1, "averageSpeed": 19472.9}],
        }})
        self.assertEqual(week[2], ["2026-11-17", "2026-11-22"])
        self.assertEqual(week[4], 65.3)
        self.assertEqual(json.loads(week[7])[0]["avg_kmh"], 70.1)
        self.assertIsNone(parse_tii_week("a", date(2026, 11, 24), {"data": []}))

    def test_bulk_class_csv(self) -> None:
        header = '"cosit","class","year","month","day","VehicleCount"\n'
        rows = parse_tii_daily_class(header + '"000000001012","1","2019","6","1","236"\n')
        self.assertEqual(rows, [("000000001012", date(2019, 6, 1), 1, 236)])
        # a damaged row must fail the whole file, not quietly shrink the day
        with self.assertRaises(ValueError):
            parse_tii_daily_class(header + '"000000001012","x","2019","6","2","236"\n')


class MemoryPool:
    def __init__(self):
        self.written = []

    @asynccontextmanager
    async def connection(self):
        yield self

    @asynccontextmanager
    async def cursor(self):
        yield self

    async def executemany(self, _statement, rows):
        self.written.extend(rows)

    async def commit(self):
        return None


class Query:
    def __init__(self, row):
        self._row = row

    async def fetchone(self):
        return self._row


class SitesPool:
    def __init__(self, fresh):
        self.fresh = fresh

    @asynccontextmanager
    async def connection(self):
        yield self

    async def execute(self, _statement, values=None):
        return Query((self.fresh,))

    async def commit(self):
        return None


class ContextRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_live_calls_use_a_short_timeout(self):
        collector = ContextCollector(None, None)

        class Session:
            def __init__(self):
                self.timeouts = []

            def get(self, _url, timeout=None):
                self.timeouts.append(timeout)
                raise asyncio.TimeoutError()

        collector.session = Session()
        with self.assertRaises(asyncio.TimeoutError):
            await collector._get_json("https://example.test/observations")
        self.assertEqual(collector.session.timeouts[0].total, LIVE_TIMEOUT.total)
        self.assertEqual(LIVE_TIMEOUT.total, 30)

    async def test_one_station_timeout_does_not_drop_the_others(self):
        pool = MemoryPool()
        recorded = []

        async def record(*args, **_kwargs):
            recorded.append(args)

        collector = ContextCollector(pool, record)

        async def ready():
            return None

        collector.ensure_weather_stations = ready

        async def get_json(url):
            if "dublinairport" in url and url.endswith("/today"):
                raise asyncio.TimeoutError()
            return [{"date": "24-07-2026", "reportTime": "12:00", "temperature": "10"}]

        collector._get_json = get_json
        await collector.fetch_live_weather()
        self.assertGreater(len(pool.written), 0)
        self.assertEqual(recorded[-1][2], "partial")

    async def test_warnings_outage_is_a_failed_fetch_and_does_not_raise(self):
        recorded = []

        async def record(*args, **_kwargs):
            recorded.append(args)

        collector = ContextCollector(None, record)

        async def get_json(_url):
            raise aiohttp.ClientError("met.ie refused")

        collector._get_json = get_json
        await collector.fetch_weather_warnings()
        self.assertEqual(recorded[-1][:3], ("met/warnings", 0, "failed"))

    async def test_tii_refusal_is_a_failed_fetch_and_does_not_raise(self):
        recorded = []

        async def record(*args, **_kwargs):
            recorded.append(args)

        collector = ContextCollector(SitesPool(False), record)

        async def refused(*_args, **_kwargs):
            raise TiiUnavailable("sites: HTTP 503")

        collector._tii = refused
        await collector.refresh_tii_sites()
        self.assertEqual(recorded[-1][:3], ("tii/sites", 0, "failed"))

    async def test_live_weather_skips_unchanged_observations_and_prunes_old_cache(self):
        pool = MemoryPool()
        recorded = []

        async def record(*args, **_kwargs):
            recorded.append(args)

        collector = ContextCollector(pool, record)
        collector._stations_ready = True
        hour = "12:00"

        async def get_json(url):
            if url.endswith("/today"):
                return [{"date": "24-07-2026", "reportTime": hour, "temperature": "10"}]
            return [{"date": "23-07-2026", "reportTime": "12:00", "temperature": "9"}]

        collector._get_json = get_json
        await collector.fetch_live_weather()
        first_written = len(pool.written)
        self.assertEqual(first_written, 50)

        await collector.fetch_live_weather()
        self.assertEqual(len(pool.written), first_written)
        self.assertEqual(recorded[-1][:3], ("met/observations", 0, "success"))

        hour = "13:00"
        await collector.fetch_live_weather()
        self.assertEqual(len(pool.written), first_written + 25)
        self.assertEqual(recorded[-1][:3], ("met/observations", 25, "success"))

        old_key = (532, datetime(2026, 7, 1, 0, tzinfo=timezone.utc))
        collector._prev_live_weather[old_key] = ()
        await collector.fetch_live_weather()
        self.assertNotIn(old_key, collector._prev_live_weather)


if __name__ == "__main__":
    unittest.main()
