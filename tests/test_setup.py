"""Start and removal of one gateway, with the real client behind scripted answers."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from support import ENTITY_MODULES, DeviceRegistry, Response, load_entity_platforms

load_entity_platforms()
SETUP, API = ENTITY_MODULES["setup"], ENTITY_MODULES["api"]

LAN = {"host": "192.168.1.20", "token": "secret"}
CLOUD = {"cloud_token": "secret"}
STATE = {
    "apiVersion": 1, "metaRevision": 7, "available": True,
    "device": {"id": "SL-TEST", "firmware": "3.22.35"}, "data": {"battery": 80, "mode": 1},
}
SCHEMA = {
    "apiVersion": 1, "metaRevision": 7, "done": True, "entities": [
        {"key": "battery"},
        {"key": "mode", "platform": "select", "writable": True, "options": {"0": "SBU"}},
        {"key": "pack_1_soc", "availabilityAnchor": "pack_1_voltage"},
    ],
}
OUTAGES = {"apiVersion": 1, "reason": "binding_missing", "days": []}


class Gateway:
    """A session whose gateway or server answers each document the same way."""

    def __init__(self, **answers):
        self.answers = {"state": (200, STATE), "schema": (200, SCHEMA),
                        "outages": (200, OUTAGES), **answers}

    def request(self, method, url, **kwargs):
        status, body = self.answers[url.rsplit("/", 1)[1].split("?")[0]]
        return Response(status, json.dumps(body).encode())


class EntityRegistry:
    """Entities by (platform, unique id), as an earlier start left them."""

    def __init__(self, *entities):
        self.entities = {f"{domain}.{unique}": (domain, unique) for domain, unique in entities}

    def async_get_entity_id(self, domain, platform, unique_id):
        entity_id = f"{domain}.{unique_id}"
        return entity_id if platform == "shevlogger" and entity_id in self.entities else None

    def async_remove(self, entity_id):
        del self.entities[entity_id]


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        delay = API.HTTP_RETRY_DELAY_SECONDS
        API.HTTP_RETRY_DELAY_SECONDS = 0
        self.addCleanup(setattr, API, "HTTP_RETRY_DELAY_SECONDS", delay)

    async def start(self, connection=LAN, registry=None, **answers):
        self.hass = SimpleNamespace(
            data={}, session=Gateway(**answers), device_registry=DeviceRegistry(),
            entity_registry=registry or EntityRegistry(),
            config_entries=SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
        )
        self.entry = SimpleNamespace(entry_id="entry", unique_id="SL-TEST", data=connection)
        self.assertTrue(await SETUP.async_setup_entry(self.hass, self.entry))
        return self.hass.data["shevlogger"]["entry"]

    def assert_nothing_started(self):
        self.assertEqual(self.hass.data, {})
        self.hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_a_gateway_starts_the_same_way_on_the_lan_and_through_the_cloud(self):
        for connection in (LAN, CLOUD):
            with self.subTest(connection=connection):
                runtime = await self.start(connection)
                self.assertEqual(runtime.coordinator.data["data"], STATE["data"])
                self.assertTrue(runtime.coordinator.data_available)
                # A battery the inverter does not have brings no entities.
                self.assertEqual([item["key"] for item in runtime.entities], ["battery", "mode"])
                self.assertEqual(runtime.outage_coordinator.data.reason, "binding_missing")
                self.hass.config_entries.async_forward_entry_setups.assert_awaited_once()

    async def test_a_refused_key_asks_the_owner_and_a_silent_gateway_is_tried_again(self):
        for answer, error in (
            ((403, {"error": "access_denied"}), SETUP.ConfigEntryAuthFailed),
            ((503, {"error": "resource_busy"}), SETUP.ConfigEntryNotReady),
        ):
            for document in ("state", "schema"):
                with self.subTest(document=document, answer=answer):
                    with self.assertRaises(error):
                        await self.start(**{document: answer})
                    self.assert_nothing_started()

    async def test_the_cloud_has_to_answer_for_the_chosen_gateway(self):
        other = {**STATE, "device": {"id": "SL-OTHER"}}
        with self.assertRaises(SETUP.ConfigEntryAuthFailed):
            await self.start(CLOUD, state=(200, other))
        self.assert_nothing_started()

    async def test_the_outage_schedule_never_holds_back_the_readings(self):
        # Firmware without the schedule: its entities appear after an update.
        runtime = await self.start(outages=(404, {}))
        self.assertIsNone(runtime.outage_coordinator)
        self.assertTrue(runtime.coordinator.reload_on_firmware_change)
        for answer in ((503, {"error": "resource_busy"}), (200, {"apiVersion": 1})):
            with self.subTest(answer=answer):
                runtime = await self.start(outages=answer)
                self.assertIsNone(runtime.outage_coordinator.data)
                self.assertFalse(runtime.coordinator.reload_on_firmware_change)

    async def test_entities_that_no_longer_exist_leave_the_registry(self):
        registry = EntityRegistry(
            ("sensor", "SL-TEST_battery"),
            ("sensor", "SL-TEST_mode"),        # a reading until it became a setting
            ("select", "SL-TEST_mode"),
            ("sensor", "SL-TEST_pack_1_soc"),  # the battery is not connected now
            ("sensor", "SL-OTHER_mode"),
        )
        await self.start(registry=registry)
        self.assertEqual(set(registry.entities), {
            "sensor.SL-TEST_battery", "select.SL-TEST_mode", "sensor.SL-OTHER_mode",
        })

    async def test_a_gateway_is_forgotten_only_after_its_entities_are_gone(self):
        await self.start()
        unload = self.hass.config_entries.async_unload_platforms
        unload.return_value = False
        self.assertFalse(await SETUP.async_unload_entry(self.hass, self.entry))
        self.assertIn("entry", self.hass.data["shevlogger"])
        unload.return_value = True
        self.assertTrue(await SETUP.async_unload_entry(self.hass, self.entry))
        self.assertEqual(self.hass.data["shevlogger"], {})


if __name__ == "__main__":
    unittest.main()
