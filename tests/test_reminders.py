import unittest
from datetime import datetime, timedelta, timezone
from icloud_sync.reminders import days_left, due

T0 = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
def day(n, **k): return T0 + timedelta(days=n, **k)

class ReminderTest(unittest.TestCase):
    def test_schedule(self):
        for n, want in [(0, None), (22, None), (23, "7"), (26, "7"), (27, "3"), (28, "3"), (29, "1")]:
            self.assertEqual(due(T0, day(n), None), want, n)
        self.assertRegex(due(T0, day(30), "1"), r"^expired-2026-12-3\d$")

    def test_daily_once_expired(self):
        first = due(T0, day(30), "1")
        self.assertIsNone(due(T0, day(30, minutes=5), first))
        second = due(T0, day(31), first)
        self.assertNotEqual(first, second); self.assertTrue(second.startswith("expired-"))

    def test_never_repeats_or_goes_back(self):
        self.assertIsNone(due(T0, day(24), "7"))
        self.assertIsNone(due(T0, day(23), "3"))
        self.assertIsNone(due(T0, day(23), "expired-2027-01-01"))

    def test_missed_reminders_show_only_the_most_urgent(self):
        self.assertEqual(due(T0, day(28), None), "3")

    def test_clock_moved_back(self):
        self.assertIsNone(due(T0, day(-5), None))

    def test_days_left(self):
        self.assertEqual([days_left(T0, day(n)) for n in (0, 23, 29, 30, 40, -5)], [30, 7, 1, 0, 0, 30])
