"""Regression coverage for the movement fix recovered from legacy master."""
import io
import unittest
import zipfile
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import AsyncMock

from daemon import TYPE_MAP_REFRESH_INTERVAL, TYPE_MAP_RETRY_SECONDS, IrishRailDaemon
from rail.arrival_ranges import Totals, calibrate, passes_gate
from rail.arrival_replay import Call, Score, score_trains
from rail.calls import Movement, final_calls
from rail.notices import classify_service_alert, parse_service_alert
from rail.timetable import WEEKDAYS, elapsed, expand, service_days, service_start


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


class TimetableTests(unittest.TestCase):
    def test_calendar_exceptions_override_weekdays_and_date_bounds(self):
        calendar = [{
            **dict.fromkeys(WEEKDAYS, "0"), "thursday": "1", "friday": "1",
            "service_id": "a", "start_date": "20261224", "end_date": "20261225",
        }]
        exceptions = [
            {"service_id": "a", "date": "20261225", "exception_type": "2"},
            {"service_id": "a", "date": "20261226", "exception_type": "1"},
            {"service_id": "b", "date": "20261227", "exception_type": "1"},
        ]
        days = service_days(calendar, exceptions, date(2026, 12, 24), date(2026, 12, 31))
        self.assertEqual(days, {
            "a": {date(2026, 12, 24), date(2026, 12, 26)}, "b": {date(2026, 12, 27)}
        })

    def test_elapsed_time_uses_the_noon_offset_across_clock_changes(self):
        spring = service_start(date(2026, 3, 29))
        autumn = service_start(date(2026, 10, 25))
        self.assertEqual(spring, datetime(2026, 3, 28, 23, tzinfo=UTC))
        self.assertEqual(autumn, datetime(2026, 10, 25, tzinfo=UTC))
        self.assertEqual(spring + elapsed("25:19:00"), datetime(2026, 3, 30, 0, 19, tzinfo=UTC))

    def test_bad_trips_are_skipped_up_to_two_per_cent(self):
        def archive(second_bad=False):
            data = io.BytesIO()
            trips = ["trip_id,service_id,trip_short_name,trip_headsign"]
            stops = ["trip_id,stop_sequence,stop_id,arrival_time,departure_time,pickup_type,drop_off_type"]
            for number in range(50):
                trips.append(f"{number},a,T{number},Heuston")
                origin = "unmapped" if number == 0 else "cork"
                arrival = "bad" if second_bad and number == 1 else "08:00:00"
                stops.append(f"{number},1,{origin},06:00:00,06:00:00,0,1")
                stops.append(f"{number},2,hston,{arrival},08:00:00,1,0")
            with zipfile.ZipFile(data, "w") as feed:
                feed.writestr("feed_info.txt", "feed_start_date,feed_end_date\n20261224,20261224")
                feed.writestr("calendar.txt", "service_id," + ",".join(WEEKDAYS) +
                              ",start_date,end_date\na,1,1,1,1,1,1,1,20261224,20261224")
                feed.writestr("calendar_dates.txt", "service_id,date,exception_type")
                feed.writestr("stops.txt", "stop_id,stop_name,stop_lat,stop_lon\n"
                              "cork,Cork,51.9,-8.5\nhston,Heuston,53.3,-6.3\n"
                              "unused,Unused,,\nunmapped,Unknown,0,0")
                feed.writestr("trips.txt", "\n".join(trips))
                feed.writestr("stop_times.txt", "\n".join(stops))
            return data.getvalue()

        stations = [("CORK", 51.9, -8.5), ("HSTON", 53.3, -6.3)]
        with self.assertLogs("rail.timetable", "WARNING"):
            calls, _ = expand(archive(), stations, date(2026, 12, 24))
            self.assertEqual(len(calls), 98)
            self.assertNotIn("T0", {call[1] for call in calls})
            with self.assertRaisesRegex(ValueError, "2 of 50"):
                expand(archive(second_bad=True), stations, date(2026, 12, 24))


class FinalCallTests(unittest.TestCase):
    def test_manual_arrival_before_an_automatic_pass_is_invalid(self):
        day = date(2026, 12, 23)
        passing = Movement("A203", 40, "PWESF", "T", time(8, 20), None,
                           time(8, 28, 48), None, True, False)
        destination = Movement("A203", 44, "HSTON", "D", time(8, 29), time(0),
                               time(8, 21), time(0), False, False)
        point, call = final_calls(day, [passing, destination])
        self.assertEqual(point[4:], (None, time(8, 20), None, time(8, 28, 48),
                                     None, 528, False, False))
        self.assertEqual(call[5:], (None, time(8, 21), None, -480, None, False, False))
        _, later = final_calls(day, [passing, destination._replace(arrival=time(8, 39))])
        self.assertTrue(later[-1])

    def test_timing_point_uses_departure_without_replacing_the_previous_station(self):
        day = date(2026, 12, 22)
        origin = Movement("A1", 1, "CORK", "O", None, time(6), None, time(6), False, True)
        point = Movement("A1", 2, "T1", "T", time(6, 8), time(6, 10),
                         time(6, 9), time(6, 12), True, True)
        stop = Movement("A1", 3, "MLOW", "S", time(6, 15), None,
                        time(6, 12), None, False, False)
        _, passing, arrival = final_calls(day, [origin, point, stop])
        self.assertEqual(passing[4:], (None, time(6, 10), None, time(6, 12),
                                       None, 120, False, False))
        self.assertTrue(arrival[-1])

    def test_overlapping_sensors_do_not_move_the_last_passing_back(self):
        day = date(2026, 12, 22)
        point = Movement("D302", 5, "T1", "T", None, None, None, time(8, 10, 42), False, True)
        stop = Movement("D302", 7, "PHNPK", "S", time(8, 5, 30), time(8, 6),
                        time(8, 7, 42), time(8, 9, 48), True, True)
        manual = Movement("D302", 8, "CNOCK", "D", time(8, 11), None,
                          time(8, 10), None, False, False)
        _, first, second = final_calls(day, [point, stop, manual])
        self.assertTrue(first[-1])
        self.assertFalse(second[-1])
        _, earlier = final_calls(day, [point, stop._replace(arrival=time(8, 7, 41))])
        self.assertFalse(earlier[-1])

    def test_midnight_wrap_and_simultaneous_automatic_reports(self):
        origin = Movement("E1", 1, "BRAY", "O", time(0), time(23, 55),
                          None, time(23, 57), False, True)
        stop = Movement("E1", 2, "SHILL", "S", time(23, 58), None,
                        time(0, 3), None, True, False)
        day = date(2026, 12, 23)
        _, call = final_calls(day, [origin, stop])
        self.assertEqual(call[8:], (300, None, True, True))
        _, simultaneous = final_calls(day, [origin, stop._replace(arrival=origin.departure)])
        self.assertTrue(simultaneous[-1])

    def test_time_from_another_run_is_cleared_and_the_next_arrival_counts(self):
        origin = Movement("A1", 1, "ATHRY", "O", None, time(9), None, time(9), False, True)
        stop = Movement("A1", 2, "ATLNE", "S", time(9, 50), time(9, 52),
                        time(7, 40), time(7, 42), True, True)
        end = Movement("A1", 3, "HSTON", "D", time(11), None, time(11, 5), None, True, False)
        _, early, arrival = final_calls(date(2026, 11, 3), [origin, stop, end])
        self.assertEqual(early[4:], (time(9, 50), time(9, 52), None, None,
                                     None, None, False, False))
        self.assertEqual(arrival[8:], (300, None, True, True))

    def test_time_of_a_crossing_train_is_cleared_but_a_whole_early_run_is_kept(self):
        day = date(2026, 11, 2)
        origin = Movement("A709", 1, "GALWY", "O", None, time(9, 5), None, time(9, 6), False, True)
        crossing = Movement("A709", 3, "ORNMR", "S", time(9, 12), time(9, 13),
                            time(8, 30, 36), time(8, 39, 12), True, True)
        end = Movement("A709", 6, "ATHRY", "D", time(9, 26), None, time(9, 28), None, True, False)
        for journey in ([origin, crossing, end], [crossing, end]):
            *_, cleared, arrival = final_calls(day, journey)
            self.assertEqual(cleared[6:], (None, None, None, None, False, False))
            self.assertEqual(arrival[8:], (120, None, True, True))
        early = [origin._replace(departure=time(8, 35)),
                 crossing._replace(arrival=time(8, 43), departure=time(8, 44)),
                 end._replace(arrival=time(8, 57))]
        self.assertEqual([call[7] for call in final_calls(day, early)],
                         [time(8, 35), time(8, 44), None])


class ArrivalRangeTests(unittest.TestCase):
    def test_midnight_replay_uses_the_whole_fetch_but_no_later_estimate(self):
        day = date(2026, 12, 22)
        fetched = datetime(2026, 12, 22, 23, 58)
        source = Call(fetched, 1, "X", "O", None, time(23, 53), None,
                      None, time(23, 58), False)
        target = Call(fetched, 2, "Y", "D", time(0, 5), None, time(0, 11),
                      None, None, False)
        final = target._replace(fetched=datetime(2026, 12, 23, 0, 10),
                                arrival=time(0, 9), expected=time(0, 9), auto=True)
        scores = defaultdict(Score)
        table = {("P1", "X", "Y"): (-120, -60, 0)}
        score_trains([("P1", [source, target, final])], day, table, {"Y"}, scores)
        self.assertEqual(scores["P X>Y"].row(day, "P X>Y"),
                         (day, "P X>Y", 1, 0, 120, 60, [], [0]))

    def test_replay_skips_runs_without_the_latest_station_pair(self):
        day = date(2026, 12, 22)
        fetched = datetime(2026, 12, 22, 8, 6)
        start = Call(fetched, 1, "X", "O", None, time(8), None, None, time(8), False)
        passing = Call(fetched, 2, "Z", "S", time(8, 4), time(8, 5), None,
                       time(8, 4), time(8, 5), True)
        target = Call(fetched, 3, "Y", "D", time(8, 10), None, time(8, 11),
                      None, None, False)
        final = target._replace(fetched=datetime(2026, 12, 22, 8, 12),
                                arrival=time(8, 11), auto=True)
        table = {("P1", "X", "Y"): (0, 60, 120), ("P2", "Z", "Y"): (0, 60, 120)}
        scores = defaultdict(Score)
        score_trains([("P1", [start, passing, target, final])], day, table, {"Y"}, scores)
        self.assertFalse(scores)

    def test_the_scored_day_cannot_widen_its_own_range(self):
        first, next_day = date(2026, 12, 22), date(2026, 12, 23)
        rows = [(first, "A", [0] * 10, [60] * 10),
                (next_day, "A", [40] * 10, [40] * 10),
                (next_day, "B", [30] * 10, [90] * 10)]
        coverage, _ = calibrate(rows, first, next_day)
        self.assertEqual(coverage, [(10, 0, first, "A"), (10, 10, next_day, "A"),
                                    (0, 0, next_day, "B")])

    def test_gate_closes_for_bad_late_coverage_or_an_uncertain_gain(self):
        good = Totals(50, 40, 10, 8, 500, 600, 700)
        self.assertTrue(passes_gate([good] * 10))
        self.assertFalse(passes_gate([good] * 9))
        self.assertFalse(passes_gate([good._replace(late_covered=7)] * 10))
        self.assertFalse(passes_gate([good._replace(covered=45)] * 10))
        self.assertFalse(passes_gate([good] * 9 + [good._replace(history=1200)]))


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

    async def test_a_time_still_to_come_is_not_stored_as_the_arrival(self):
        day = datetime.now(UTC).date() + timedelta(days=1)
        self.daemon.fetch_api.return_value = feed(movement(
            "bray", 1, date=f"{day:%d %b %Y}"
        ).replace("<Arrival>", "<ScheduledArrival>12:00</ScheduledArrival><Arrival>"))
        self.assertEqual(await self.fetch(), 1)
        self.assertIsNone(self.pool.rows[0][12])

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
        for field, value in (("start", None), ("head", " "), ("head", 7), ("text", True),
                             ("locationCodes", "TEST"), ("products", 7), ("eventStops", True)):
            with self.subTest(field=field, value=value):
                self.assertIsNone(parse_service_alert({**self.RAW, field: value}))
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
