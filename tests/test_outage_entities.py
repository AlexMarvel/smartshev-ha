"""Outage entities built from the gateway schedule, with real constructors."""

import asyncio
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from support import ENTITY_MODULES, cached_translations, load_entity_platforms, translation

load_entity_platforms()
API = ENTITY_MODULES["api"]
OUTAGES = ENTITY_MODULES["outages"]
READING = ENTITY_MODULES["outage_coordinator"]
SENSOR = ENTITY_MODULES["sensor"]
BINARY = ENTITY_MODULES["binary_sensor"]
CALENDAR = ENTITY_MODULES["calendar"]
ENTITIES = ENTITY_MODULES["outage_entities"]

KYIV = timezone(timedelta(hours=2))
DAY = datetime(2026, 12, 8, tzinfo=KYIV)


def ts(day, hour, minute=0):
    return int((DAY + timedelta(days=day, hours=hour, minutes=minute)).timestamp())


def at(day, hour, minute=0):
    return datetime.fromtimestamp(ts(day, hour, minute), tz=timezone.utc)


DOCUMENT = {
    "apiVersion": 1, "reason": "", "now": ts(0, 7), "queueId": "3.1", "sourceId": "volyn",
    "fetchedAt": ts(0, 7), "validUntil": ts(2, 0), "alertsOnly": False,
    "days": [
        {"date": "2026-12-08", "start": ts(0, 0), "end": ts(1, 0),
         "intervals": [[ts(0, 8, 30), ts(0, 12)], [ts(0, 15, 30), ts(0, 19)]]},
        {"date": "2026-12-09", "start": ts(1, 0), "end": ts(2, 0), "intervals": []},
    ],
}
SCHEDULE = OUTAGES.parse_outages(DOCUMENT)


def refusal(reason):
    """The gateway and the server give a reason without any hours."""
    return {**DOCUMENT, "reason": reason, "fetchedAt": 0, "validUntil": 0, "days": []}


class OutageReadingTests(unittest.IsolatedAsyncioTestCase):
    """What the entities have after each answer about the schedule."""

    def setUp(self):
        self.api = SimpleNamespace()
        self.coordinator = READING.ShevLoggerOutageCoordinator(None, None, self.api)

    async def read(self, moment, answer):
        self.api.async_get_outages = AsyncMock(side_effect=[answer])
        with patch.multiple(READING, utcnow=lambda: moment):
            self.coordinator.data = await self.coordinator._async_update_data()
        return self.coordinator.data

    async def test_an_answer_that_says_nothing_about_the_schedule_does_not_hide_it(self):
        schedule = await self.read(at(0, 7), {**DOCUMENT, "validUntil": ts(0, 7, 10)})
        for name, answer in (
            ("the gateway is saving a new schedule",
             {"apiVersion": 1, "reason": "source_unavailable", "days": []}),
            ("the server waits for the source to begin a new day", refusal("source_unavailable")),
            ("a short interruption", API.ShevLoggerConnectionError("HTTP 503")),
            ("a broken document", {"apiVersion": 1}),
        ):
            with self.subTest(name):
                self.assertIs(await self.read(at(0, 7, 9), answer), schedule)
        # Nobody vouches for the old hours any longer.
        expired = await self.read(at(0, 7, 10), refusal("source_unavailable"))
        self.assertEqual(expired.reason, "source_unavailable")

    async def test_a_withdrawn_schedule_is_gone_at_once(self):
        for reason in ("emergency", "schedule_missing", "location_changed", "queue_missing"):
            with self.subTest(reason=reason):
                await self.read(at(0, 7), DOCUMENT)
                self.assertEqual((await self.read(at(0, 7, 1), refusal(reason))).reason, reason)

    async def test_without_a_valid_schedule_a_failed_read_is_a_failure(self):
        lost = API.ShevLoggerConnectionError("HTTP 503")
        for known in (None, OUTAGES.parse_outages(refusal("emergency"))):
            with self.subTest(known=known):
                self.coordinator.data = known
                with self.assertRaises(READING.UpdateFailed):
                    await self.read(at(0, 7), lost)
        self.coordinator.data = SCHEDULE
        with self.assertRaises(READING.ConfigEntryAuthFailed):
            await self.read(at(0, 7), API.ShevLoggerAuthError("HTTP 401"))


class OutageEntityTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = SimpleNamespace(
            api=SimpleNamespace(host="gateway.local"), data=SCHEDULE, last_update_success=True,
        )
        self.info = {"device": {"id": "SL-TEST", "name": "Дейка дома"}}

    def now(self, moment):
        return patch.multiple(ENTITIES, utcnow=lambda: moment)

    def sensors(self):
        """The outage sensors as the platform adds them, the status apart."""
        added = []
        runtime = SimpleNamespace(
            coordinator=self.coordinator, info=self.info, entities=[],
            outage_coordinator=self.coordinator,
        )
        asyncio.run(SENSOR.async_setup_entry(
            SimpleNamespace(data={"shevlogger": {"entry": runtime}}),
            SimpleNamespace(entry_id="entry"), added.extend,
        ))
        sensors = {sensor._attr_translation_key: sensor for sensor in added}
        del sensors["gateway_firmware"]
        self.status = sensors.pop("outage_schedule_status")
        return sensors

    def test_the_status_stays_and_says_why_there_is_no_schedule(self):
        hidden = [
            *self.sensors().values(),
            CALENDAR.OutageScheduleCalendar(self.coordinator, self.info, "outage_schedule"),
            BINARY.ScheduledOutageBinarySensor(self.coordinator, self.info, "outage_now"),
        ]
        self.assertEqual(len(hidden), 6)
        with self.now(at(0, 7)):
            self.assertTrue(self.status.available)
            self.assertEqual(self.status.native_value, "active")
            self.coordinator.data = OUTAGES.parse_outages(refusal("emergency"))
            self.assertFalse(any(entity.available for entity in hidden))
            self.assertTrue(self.status.available)
            self.assertEqual(self.status.native_value, "emergency")
            self.assertEqual(
                self.status.extra_state_attributes, {"queue": "3.1", "reason": "emergency"}
            )
            # Nothing is known while the gateway itself does not answer.
            self.coordinator.last_update_success = False
            self.assertFalse(self.status.available)
            self.coordinator.last_update_success, self.coordinator.data = True, None
            self.assertFalse(self.status.available)
        self.assertEqual(self.status._attr_unique_id, "SL-TEST_outage_outage_schedule_status")

    def test_every_status_has_its_words_in_both_languages(self):
        self.sensors()
        self.assertEqual(self.status.device_class, "enum")
        for language in ("en", "uk"):
            words = translation(language)["entity"]["sensor"]["outage_schedule_status"]
            self.assertEqual(sorted(words["state"]), sorted(self.status._attr_options))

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
