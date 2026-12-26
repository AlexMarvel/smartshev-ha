"""Outage entities built from the gateway schedule, with real constructors."""

import asyncio
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from support import ENTITY_MODULES, cached_translations, load_entity_platforms

load_entity_platforms()
OUTAGES = ENTITY_MODULES["outages"]
BINARY = ENTITY_MODULES["binary_sensor"]
CALENDAR = ENTITY_MODULES["calendar"]
ENTITIES = ENTITY_MODULES["outage_entities"]

KYIV = timezone(timedelta(hours=2))
DAY = datetime(2026, 12, 8, tzinfo=KYIV)


def ts(day, hour, minute=0):
    return int((DAY + timedelta(days=day, hours=hour, minutes=minute)).timestamp())


def at(day, hour, minute=0):
    return datetime.fromtimestamp(ts(day, hour, minute), tz=timezone.utc)


SCHEDULE = OUTAGES.parse_outages({
    "apiVersion": 1, "reason": "", "queueId": "3.1", "sourceId": "volyn",
    "fetchedAt": ts(0, 7), "validUntil": ts(2, 0), "alertsOnly": False,
    "days": [
        {"date": "2026-12-08", "start": ts(0, 0), "end": ts(1, 0),
         "intervals": [[ts(0, 8, 30), ts(0, 12)], [ts(0, 15, 30), ts(0, 19)]]},
        {"date": "2026-12-09", "start": ts(1, 0), "end": ts(2, 0), "intervals": []},
    ],
})


class OutageEntityTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = SimpleNamespace(
            api=SimpleNamespace(host="gateway.local"), data=SCHEDULE, last_update_success=True,
        )
        self.info = {"device": {"id": "SL-TEST", "name": "Дейка дома"}}

    def now(self, moment):
        return patch.multiple(ENTITIES, utcnow=lambda: moment)

    def sensors(self):
        return {
            key: (ENTITIES.OutageTimestampSensor if key in ("next_outage", "power_return")
                  else ENTITIES.OutageHoursSensor)(self.coordinator, self.info, key)
            for key in ENTITIES.OUTAGE_SENSOR_KEYS
        }

    def test_sensors_report_the_next_outage_return_and_daily_hours(self):
        sensors = self.sensors()
        with self.now(at(0, 7)):
            self.assertEqual(sensors["next_outage"].native_value, at(0, 8, 30))
            self.assertEqual(sensors["power_return"].native_value, at(0, 12))
            self.assertEqual(sensors["outage_hours_today"].native_value, 7)
            self.assertEqual(sensors["outage_hours_today"].extra_state_attributes["outages"], 2)
            self.assertEqual(sensors["outage_hours_tomorrow"].native_value, 0)
            self.assertTrue(all(sensor.available for sensor in sensors.values()))
        with self.now(at(0, 9)):
            self.assertEqual(sensors["next_outage"].native_value, at(0, 15, 30))
            self.assertEqual(sensors["power_return"].native_value, at(0, 12))
        self.assertEqual(sensors["next_outage"]._attr_unique_id, "SL-TEST_outage_next_outage")
        self.assertEqual(sensors["next_outage"]._attr_translation_key, "next_outage")
        self.assertEqual(sensors["outage_hours_today"]._attr_native_unit_of_measurement, "h")
        # Once the gateway no longer vouches for the data, nothing is shown.
        with self.now(at(2, 0)):
            self.assertFalse(any(sensor.available for sensor in sensors.values()))
        # A refused key ends the polling, so a valid schedule is hidden too.
        self.coordinator.last_update_success = False
        with self.now(at(0, 7)):
            self.assertFalse(any(sensor.available for sensor in sensors.values()))
        self.coordinator.last_update_success, self.coordinator.data = True, None
        with self.now(at(0, 7)):
            self.assertFalse(sensors["next_outage"].available)

    def test_the_windows_are_shown_but_not_stored_in_the_history(self):
        # Four entities list the same windows; Home Assistant would store every
        # list again with each new state.
        calendar = CALENDAR.OutageScheduleCalendar(self.coordinator, self.info, "outage_schedule")
        binary = BINARY.ScheduledOutageBinarySensor(self.coordinator, self.info, "outage_now")
        sensors = self.sensors()
        with self.now(at(0, 9)), patch.multiple(BINARY, utcnow=lambda: at(0, 9)):
            for entity, listed in (
                (calendar, {"today_windows", "tomorrow_windows"}),
                (binary, {"today_windows", "tomorrow_windows"}),
                (sensors["outage_hours_today"], {"windows"}),
                (sensors["outage_hours_tomorrow"], {"windows"}),
            ):
                with self.subTest(entity=entity._attr_translation_key):
                    self.assertLessEqual(listed, set(entity.extra_state_attributes))
                    self.assertLessEqual(listed, getattr(entity, "_unrecorded_attributes", set()))

    def test_binary_sensor_is_on_only_inside_a_window(self):
        sensor = BINARY.ScheduledOutageBinarySensor(self.coordinator, self.info, "outage_now")
        with patch.multiple(BINARY, utcnow=lambda: at(0, 9)), self.now(at(0, 9)):
            self.assertTrue(sensor.is_on)
            self.assertEqual(sensor.extra_state_attributes["outage_end"], at(0, 12).isoformat())
            self.assertEqual(sensor.extra_state_attributes["today_outage_minutes"], 420)
        with patch.multiple(BINARY, utcnow=lambda: at(0, 13)), self.now(at(0, 13)):
            self.assertFalse(sensor.is_on)

    def test_calendar_lists_every_window_in_the_hass_language(self):
        calendar = CALENDAR.OutageScheduleCalendar(self.coordinator, self.info, "outage_schedule")
        calendar.hass = SimpleNamespace(config=SimpleNamespace(language="uk"))
        with patch.multiple(CALENDAR, utcnow=lambda: at(0, 7)), self.now(at(0, 7)):
            events = asyncio.run(calendar.async_get_events(None, at(0, 0), at(2, 0)))
            self.assertEqual([(e.start, e.end) for e in events],
                             [(at(0, 8, 30), at(0, 12)), (at(0, 15, 30), at(0, 19))])
            self.assertEqual(events[0].summary, "Відключення світла")
            self.assertEqual(events[0].description, "Черга 3.1")
            self.assertEqual(calendar.event.start, at(0, 8, 30))
        with patch.multiple(CALENDAR, utcnow=lambda: at(2, 1)), self.now(at(2, 1)):
            self.assertEqual(asyncio.run(calendar.async_get_events(None, at(0, 0), at(2, 0))), [])
        # A language without a translation reads English.
        self.coordinator.data = replace(SCHEDULE, alerts_only=True)
        for language, summary, description in (
            ("uk", "Відключення світла", "Черга 3.1\nПопередній графік, ще не підтверджений."),
            ("pl", "Power outage", "Queue 3.1\nPreliminary schedule, not confirmed yet."),
        ):
            calendar.hass.config.language = language
            with patch.multiple(CALENDAR, utcnow=lambda: at(0, 7)), self.now(at(0, 7)):
                self.assertEqual(calendar.event.summary, summary)
                self.assertEqual(calendar.event.description, description)
        # Home Assistant has no texts yet for a language chosen since its start.
        calendar.hass.config.language = "uk"
        with patch.multiple(
            CALENDAR, utcnow=lambda: at(0, 7),
            async_get_cached_translations=lambda hass, language, *rest: (
                cached_translations(hass, language, *rest) if language == "en" else {}
            ),
        ), self.now(at(0, 7)):
            self.assertEqual(calendar.event.summary, "Power outage")
            self.assertEqual(
                calendar.event.description,
                "Queue 3.1\nPreliminary schedule, not confirmed yet.",
            )


if __name__ == "__main__":
    unittest.main()
