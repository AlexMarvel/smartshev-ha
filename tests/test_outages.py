"""The gateway outage schedule as Home Assistant reads it."""

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "shevlogger"
spec = importlib.util.spec_from_file_location("_shevlogger_outages", ROOT / "outages.py")
OUTAGES = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = OUTAGES
spec.loader.exec_module(OUTAGES)

KYIV = timezone(timedelta(hours=2))
DAY = datetime(2026, 12, 8, tzinfo=KYIV)


def ts(day_offset, hour, minute=0):
    return int((DAY + timedelta(days=day_offset, hours=hour, minutes=minute)).timestamp())


def at(day_offset, hour, minute=0):
    return datetime.fromtimestamp(ts(day_offset, hour, minute), tz=timezone.utc)


def document(today, tomorrow=None, **extra):
    days = [{"date": "2026-12-08", "start": ts(0, 0), "end": ts(1, 0), "intervals": today}]
    if tomorrow is not None:
        days.append({"date": "2026-12-09", "start": ts(1, 0), "end": ts(2, 0), "intervals": tomorrow})
    return {"apiVersion": 1, "reason": "", "queueId": "3.1", "sourceId": "volyn",
            "fetchedAt": ts(0, 7), "validUntil": ts(2, 0), "alertsOnly": False,
            "days": days, **extra}


class OutageScheduleTests(unittest.TestCase):
    def test_the_day_total_counts_every_window_not_only_the_first(self):
        # The user's case: 08:30-12:00 and 15:30-19:00 is 7 h without power.
        schedule = OUTAGES.parse_outages(document(
            [[ts(0, 8, 30), ts(0, 12)], [ts(0, 15, 30), ts(0, 19)]],
            [[ts(1, 10), ts(1, 13)]],
        ))
        now = at(0, 7)
        today = schedule.day(now)
        self.assertEqual(today.outage_minutes, 420)
        self.assertEqual(len(today.windows), 2)
        self.assertEqual(schedule.day(now, 1).outage_minutes, 180)
        attributes = schedule.attributes(now)
        self.assertEqual(attributes["queue"], "3.1")
        self.assertEqual(attributes["today_outage_minutes"], 420)
        self.assertEqual([w["minutes"] for w in attributes["today_windows"]], [210, 210])
        self.assertEqual(attributes["tomorrow_date"], "2026-12-09")

    def test_current_next_and_power_return_follow_the_clock(self):
        schedule = OUTAGES.parse_outages(document(
            [[ts(0, 8, 30), ts(0, 12)], [ts(0, 15, 30), ts(0, 19)]]
        ))
        self.assertIsNone(schedule.current(at(0, 7)))
        self.assertEqual(schedule.upcoming(at(0, 7)).start, at(0, 8, 30))
        self.assertEqual(schedule.power_return(at(0, 7)), at(0, 12))
        self.assertEqual(schedule.current(at(0, 9)).end, at(0, 12))
        self.assertEqual(schedule.power_return(at(0, 9)), at(0, 12))
        self.assertEqual(schedule.upcoming(at(0, 9)).start, at(0, 15, 30))
        self.assertIsNone(schedule.upcoming(at(0, 20)))
        self.assertIsNone(schedule.power_return(at(0, 20)))

    def test_an_outage_across_midnight_is_one_window(self):
        schedule = OUTAGES.parse_outages(document(
            [[ts(0, 22), ts(1, 0)]], [[ts(1, 0), ts(1, 2)]]
        ))
        self.assertEqual(len(schedule.windows), 1)
        self.assertEqual(schedule.current(at(0, 23)).end, at(1, 2))
        self.assertEqual(schedule.power_return(at(0, 23)), at(1, 2))
        # Each day still counts only its own part.
        self.assertEqual(schedule.day(at(0, 23)).outage_minutes, 120)
        self.assertEqual(schedule.day(at(0, 23), 1).outage_minutes, 120)
        self.assertEqual(len(schedule.events(at(0, 0), at(2, 0))), 1)

    def test_expired_or_failed_data_is_never_a_current_schedule(self):
        schedule = OUTAGES.parse_outages(document([[ts(0, 8), ts(0, 9)]], validUntil=ts(0, 7, 30)))
        self.assertFalse(schedule.usable(at(0, 7, 30)))
        self.assertIsNone(schedule.upcoming(at(0, 7, 30)))
        self.assertIsNone(schedule.day(at(0, 7, 30)))
        failed = OUTAGES.parse_outages({"apiVersion": 1, "reason": "stale_schedule", "days": []})
        self.assertFalse(failed.usable(at(0, 7)))
        self.assertEqual(failed.events(at(0, 0), at(2, 0)), [])
        self.assertEqual(failed.attributes(at(0, 7))["reason"], "stale_schedule")

    def test_a_day_without_outages_is_zero_hours(self):
        schedule = OUTAGES.parse_outages(document([]))
        self.assertTrue(schedule.usable(at(0, 7)))
        self.assertEqual(schedule.day(at(0, 7)).outage_minutes, 0)
        self.assertIsNone(schedule.upcoming(at(0, 7)))

    def test_preliminary_schedules_are_marked(self):
        schedule = OUTAGES.parse_outages(document([[ts(0, 8), ts(0, 9)]], alertsOnly=True))
        self.assertTrue(schedule.attributes(at(0, 7))["preliminary"])

    def test_malformed_documents_are_rejected(self):
        good = document([[ts(0, 8), ts(0, 9)]])
        for broken in (
            {**good, "apiVersion": 2},
            {**good, "days": "x"},
            {**good, "reason": "emergency"},  # a reason never carries windows
            {**good, "days": []},  # a valid schedule always has a day
            document([[ts(0, 9), ts(0, 8)]]),
            document([[ts(0, 8), ts(0, 10)], [ts(0, 9), ts(0, 11)]]),
            document([[ts(0, 23), ts(1, 1)]]),
            document([[True, ts(0, 9)]]),
        ):
            with self.subTest(broken=broken):
                with self.assertRaises(ValueError):
                    OUTAGES.parse_outages(broken)


if __name__ == "__main__":
    unittest.main()
