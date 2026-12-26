"""Polling and writing decisions of the real coordinator, shared by all entities."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from support import ENTITY_MODULES, DeviceRegistry, load_entity_platforms

load_entity_platforms()
COORDINATOR = ENTITY_MODULES["coordinator"]

LAN = {"host": "gateway.local", "token": "secret"}
CLOUD = {"cloud_token": "secret"}


def state(firmware):
    return {
        "device": {"id": "SL-TEST", "name": "Дейка дома", "firmware": firmware},
        "metaRevision": 7, "available": True, "data": {},
    }


class CoordinatorTestCase(unittest.IsolatedAsyncioTestCase):
    def start(self, firmware, connection=LAN):
        """A set-up entry whose device page shows the version read at start."""
        self.registry = DeviceRegistry()
        self.registry.async_get_or_create(
            config_entry_id="entry", identifiers={("shevlogger", "SL-TEST")},
            name="Дейка дома", sw_version=firmware,
        )
        self.reload = Mock()
        hass = SimpleNamespace(
            device_registry=self.registry, async_create_task=lambda task: None,
            config_entries=SimpleNamespace(async_reload=self.reload),
        )
        self.api = SimpleNamespace(host="gateway.local", async_get_state=AsyncMock())
        self.coordinator = COORDINATOR.ShevLoggerCoordinator(
            hass, SimpleNamespace(entry_id="entry", data=connection), self.api, 7, [],
        )
        self.coordinator.prime(state(firmware))

    async def poll(self, firmware):
        self.api.async_get_state.return_value = state(firmware)
        await self.coordinator._async_update_data()


class PollingTests(CoordinatorTestCase):
    def test_the_gateway_rests_between_local_reads(self):
        # Reads up to 4 s apart look to a gateway like a person watching, and it
        # prepares data without a pause (TELEMETRY_FAST_READER_GAP_MS).
        self.start("3.22.35")
        self.assertGreater(self.coordinator.update_interval.total_seconds(), 4)


class AvailabilityTests(unittest.TestCase):
    def test_readings_outlive_only_a_short_interruption(self):
        tracker = ENTITY_MODULES["availability"].AvailabilityTracker(30)
        self.assertFalse(tracker.data_fresh(100))
        # The inverter answered 4 s before the gateway did; its age counts.
        tracker.record_snapshot(
            {"available": True, "diagnostics": {"lastSuccessAgeMs": 4000}}, 100
        )
        self.assertTrue(tracker.data_fresh(126))
        self.assertFalse(tracker.data_fresh(127))
        # A gateway that goes on answering does not refresh a silent inverter.
        tracker.record_snapshot(
            {"available": False, "diagnostics": {"lastSuccessAgeMs": 31000}}, 127
        )
        self.assertFalse(tracker.data_fresh(127))


class RefusedKeyTests(CoordinatorTestCase):
    def test_no_value_is_shown_as_current_once_polling_has_stopped(self):
        # A refused key ends the polling at once, inside the 30 s that bridge a
        # short interruption; the last reading would otherwise stay on screen.
        self.start("3.22.35")
        self.assertTrue(self.coordinator.data_available)
        self.coordinator.last_update_success = False
        self.assertFalse(self.coordinator.data_available)


class WriteOrderTests(CoordinatorTestCase):
    async def test_one_action_writes_the_settings_of_a_gateway_one_by_one(self):
        # The gateway and the server take one setting at a time and refuse the
        # rest, while Home Assistant starts all writes of a scene together.
        self.start("3.22.35")
        self.coordinator.async_request_refresh = AsyncMock()
        log = []

        async def write(key, value):
            log.append(f"{key}={value} sent")
            await asyncio.sleep(0)
            log.append(f"{key} answered")
            if key == "charge_current":
                raise ENTITY_MODULES["api"].ShevLoggerConnectionError("rejected by the inverter")

        self.api.async_write = write
        info = {"device": {"id": "SL-TEST"}}
        current = ENTITY_MODULES["number"].ShevLoggerNumber(
            self.coordinator, info, {"key": "charge_current"}
        )
        mode = ENTITY_MODULES["select"].ShevLoggerSelect(
            self.coordinator, info, {"key": "mode", "options": {"0": "SBU", "1": "UTI"}}
        )
        refused, accepted = await asyncio.gather(
            current.async_set_native_value(60), mode.async_select_option("UTI"),
            return_exceptions=True,
        )
        self.assertEqual(log, [
            "charge_current=60 sent", "charge_current answered", "mode=1 sent", "mode answered",
        ])
        # A refused setting neither holds the queue nor fails its neighbour.
        self.assertEqual(refused.translation_placeholders["reason"], "rejected by the inverter")
        self.assertIsNone(accepted)


class GatewayFirmwareTests(CoordinatorTestCase):
    @property
    def device_page(self):
        [device] = self.registry.devices.values()
        return device

    async def test_a_gateway_update_reaches_the_device_page_with_the_same_poll(self):
        for connection in (LAN, CLOUD):
            with self.subTest(connection=connection):
                self.start("3.22.34", connection)
                await self.poll("3.22.34")
                self.assertEqual(self.device_page["sw_version"], "3.22.34")
                await self.poll("3.22.35")
                self.assertEqual(
                    self.device_page, {"name": "Дейка дома", "sw_version": "3.22.35"}
                )
                self.assertEqual(self.api.async_get_state.await_count, 2)
                self.reload.assert_not_called()

    async def test_a_version_the_cloud_learns_later_is_shown_and_never_erased(self):
        self.start("", CLOUD)
        await self.poll("3.22.35")
        self.assertEqual(self.device_page["sw_version"], "3.22.35")
        await self.poll("")
        self.assertEqual(self.device_page["sw_version"], "3.22.35")

    async def test_firmware_that_gains_the_outage_api_reloads_the_entry_once(self):
        self.start("3.21.0")
        self.coordinator.reload_on_firmware_change = True
        await self.poll("3.21.0")
        self.reload.assert_not_called()
        await self.poll("3.22.35")
        await self.poll("3.22.35")
        self.reload.assert_called_once_with("entry")


if __name__ == "__main__":
    unittest.main()
