from datetime import time, timezone
import unittest

from scheduled_brightness.config import Schedule
from scheduled_brightness.curve import target_percent


class CurveTests(unittest.TestCase):
    def setUp(self):
        self.schedule = Schedule(70, 20, 10, 360, 1080, 120)

    def test_boundaries_and_midpoints(self):
        for hour, minute, expected in [
            (0, 0, 20), (5, 59, 20), (6, 0, 20), (6, 30, 28),
            (7, 0, 45), (7, 30, 62), (8, 0, 70), (12, 0, 70),
            (17, 59, 70), (18, 0, 70), (18, 30, 62), (19, 0, 45),
            (19, 30, 28), (20, 0, 20), (23, 59, 20),
        ]:
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(target_percent(self.schedule, time(hour, minute)), expected)

    def test_midnight_crossing_morning(self):
        schedule = Schedule(80, 20, 10, 23 * 60, 11 * 60, 120)
        self.assertEqual(target_percent(schedule, time(23)), 20)
        self.assertEqual(target_percent(schedule, time(0)), 50)
        self.assertEqual(target_percent(schedule, time(1)), 80)
        self.assertEqual(target_percent(schedule, time(11)), 80)
        self.assertEqual(target_percent(schedule, time(13)), 20)

    def test_midnight_crossing_evening(self):
        schedule = Schedule(80, 20, 10, 11 * 60, 23 * 60, 120)
        self.assertEqual(target_percent(schedule, time(23)), 80)
        self.assertEqual(target_percent(schedule, time(0)), 50)
        self.assertEqual(target_percent(schedule, time(1)), 20)

    def test_monotonic_and_bounded(self):
        for start, increasing in [(6, True), (18, False)]:
            values = [
                target_percent(self.schedule, time(start + s // 3600, (s // 60) % 60, s % 60))
                for s in range(7201)
            ]
            self.assertEqual(values, sorted(values, reverse=not increasing))
            self.assertEqual((min(values), max(values)), (20, 70))
            self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(values, values[1:])))

    def test_round_half_up_in_both_directions(self):
        schedule = Schedule(21, 20, 10, 360, 1080, 2)
        self.assertEqual(target_percent(schedule, time(6, 1)), 21)
        self.assertEqual(target_percent(schedule, time(18, 1)), 21)

    def test_flat_and_adjacent_schedules(self):
        flat = Schedule(20, 20, 10, 360, 1080, 120)
        self.assertTrue(all(target_percent(flat, time(h)) == 20 for h in range(24)))
        adjacent = Schedule(70, 20, 10, 360, 1080, 720)
        self.assertEqual(target_percent(adjacent, time(18)), 70)
        self.assertEqual(target_percent(adjacent, time(6)), 20)

    def test_reject_timezone_aware_time(self):
        with self.assertRaises(ValueError):
            target_percent(self.schedule, time(6, tzinfo=timezone.utc))

    def test_microseconds_ignored(self):
        self.assertEqual(
            target_percent(self.schedule, time(7, 0, 0, 999999)),
            target_percent(self.schedule, time(7)),
        )
