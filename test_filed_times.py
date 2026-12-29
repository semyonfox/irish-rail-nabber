import unittest
from datetime import datetime

from rail.filed_times import drop_impossible_times


def filed(day, *stops):
    """stops as scheduled, expected and actual departures"""
    return [
        ("A1", day, f"S{order}", None, order, "S", "", "", "00:00:00", scheduled,
         "00:00:00", expected, None, actual, False, actual is not None, None)
        for order, (scheduled, expected, actual) in enumerate(stops, 1)
    ]


def kept(rows, now):
    return [(row[11], row[13]) for row in drop_impossible_times(rows, now)]


class FiledTimeTests(unittest.TestCase):
    DAY = "27 Dec 2026"

    def test_times_still_to_come_and_their_estimates_are_cleared(self):
        rows = filed(self.DAY, ("14:54:30", "14:54:30", None),
                     ("14:59:00", "21:59:36", "22:00:24"), ("15:05:00", "22:06:24", None))
        self.assertEqual(kept(rows, datetime(2026, 12, 27, 4, 0, 20)),
                         [("14:54:30", None), ("14:59:00", None), ("15:05:00", None)])
        self.assertEqual(kept(rows, datetime(2026, 12, 27, 22, 1)),
                         [(row[11], row[13]) for row in rows])

    def test_early_times_from_before_the_trains_own_stops_are_cleared(self):
        rows = filed("30 Aug 2026", ("12:00:00", "12:00:00", "12:03:00"),
                     ("12:20:00", "09:33:00", "09:33:00"), ("12:40:00", "09:53:00", None),
                     ("13:00:00", "13:02:00", "13:02:00"), ("13:10:00", "13:12:00", None))
        self.assertEqual(kept(rows, datetime(2026, 8, 30, 13, 5)),
                         [("12:00:00", "12:03:00"), ("12:20:00", None), ("12:40:00", None),
                          ("13:02:00", "13:02:00"), ("13:12:00", None)])

    def test_another_runs_times_are_not_taken_for_an_early_train(self):
        rows = filed("28 Dec 2026", ("19:25:00", "10:25:30", "10:25:30"),
                     ("19:34:00", "10:34:30", "10:34:30"), ("19:40:00", "10:40:30", None))
        self.assertEqual(kept(rows, datetime(2026, 12, 28, 10, 35)),
                         [("19:25:00", None), ("19:34:00", None), ("19:40:00", None)])
        rows = filed("28 Dec 2026", ("19:25:00", "18:45:00", "18:45:00"))
        self.assertEqual(kept(rows, datetime(2026, 12, 28, 18, 50)), [("18:45:00", "18:45:00")])

    def test_trains_past_midnight_keep_real_times_and_lose_future_ones(self):
        rows = filed("22 Dec 2026", ("23:40:00", "23:44:00", "23:44:00"),
                     ("23:58:00", "00:02:00", "00:02:00"), ("00:10:00", "00:14:00", "00:14:00"))
        self.assertEqual(kept(rows, datetime(2026, 12, 23, 0, 15)),
                         [(row[11], row[13]) for row in rows])
        self.assertEqual(kept(rows, datetime(2026, 12, 22, 23, 50)),
                         [("23:44:00", "23:44:00"), ("00:02:00", None), ("00:14:00", None)])

    def test_last_nights_times_are_not_this_mornings(self):
        rows = filed(self.DAY, ("06:00:00", "22:00:00", "22:00:00"))
        self.assertEqual(kept(rows, datetime(2026, 12, 27, 4)), [("06:00:00", None)])


if __name__ == "__main__":
    unittest.main()
