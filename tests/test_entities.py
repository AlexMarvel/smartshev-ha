"""Entity metadata and state contracts, using real integration constructors."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from support import ENTITY_MODULES, HomeAssistantError, load_entity_platforms, translation


SENSOR, NUMBER = load_entity_platforms()


class EntityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.info = {
            "device": {"id": "SL-TEST"},
            "mapping": {"battery_soc": "battery"},
        }
        self.coordinator = SimpleNamespace(
            api=SimpleNamespace(host="gateway.local", async_write=AsyncMock()),
            data={"data": {"battery": 100, "program_1_soc": 80}},
            data_available=True,
            write_lock=asyncio.Lock(),
            async_request_refresh=AsyncMock(),
        )

    def test_battery_alias_has_percent_metadata_and_keeps_identity_and_numeric_state(self):
        sensor = SENSOR.ShevLoggerSensor(
            self.coordinator, self.info, {"key": "battery", "name": "Battery"}
        )
        self.assertEqual(sensor.native_unit_of_measurement, "%")
        self.assertEqual(sensor.device_class, "battery")
        self.assertEqual(sensor.state_class, "measurement")
        self.assertEqual(sensor._attr_unique_id, "SL-TEST_battery")
        self.assertEqual(sensor.extra_state_attributes["key"], "battery")
        self.assertEqual(sensor._attr_name, "Battery")
        self.assertIsInstance(sensor.native_value, int)
        self.assertEqual(sensor.native_value, 100)
        self.coordinator.data["data"]["battery"] = 75
        self.assertEqual(sensor.native_value, 75)
        self.coordinator.data["data"]["battery"] = None
        self.assertIsNone(sensor.native_value)
        self.assertFalse(sensor.available)

    def test_a_sensor_carries_only_the_attributes_an_owner_can_use(self):
        sensor = SENSOR.ShevLoggerSensor(self.coordinator, self.info, {
            "key": "battery", "name": "Battery", "group": "BMS", "description": "Charge",
            "writable": False, "platform": "sensor", "unit": "%",
        })
        self.assertEqual(
            sensor.extra_state_attributes,
            {"key": "battery", "group": "BMS", "description": "Charge"},
        )

    def test_unrelated_electrical_values_and_modifiers_are_preserved(self):
        for key, value, unit, device_class in (
            ("battery_current", 0.04, "A", "current"),
            ("battery_power", -21, "W", "power"),
            ("battery_voltage", 53.5, "V", "voltage"),
            ("battery_temperature", 22.5, "°C", "temperature"),
        ):
            with self.subTest(key=key):
                self.coordinator.data["data"][key] = value
                sensor = SENSOR.ShevLoggerSensor(
                    self.coordinator, self.info, {"key": key, "modifier": 2}
                )
                self.assertEqual(sensor.native_unit_of_measurement, unit)
                self.assertEqual(sensor.device_class, device_class)
                self.assertEqual(sensor.native_value, value * 2)

    def meaning(self, description):
        sensor = SENSOR.ShevLoggerSensor(self.coordinator, self.info, description)
        return sensor, lambda: (
            sensor.native_unit_of_measurement, sensor.device_class, sensor.state_class
        )

    def test_a_label_listed_by_the_gateway_is_never_presented_as_a_measurement(self):
        # "Grid frequency: 50 Hz" is a choice made in the inverter. Home Assistant
        # refuses a text for a sensor with a unit, even one that comes later.
        for description, label in (
            ({"key": "grid_frequency_2", "name": "Grid frequency",
              "options": {"0": "50 Hz", "1": "60 Hz"}}, "50 Hz"),
            ({"key": "battery_state", "name": "Battery state", "unit": "RAW",
              "options": {"0": "Idle", "1": "Charging"}}, "Charging"),
        ):
            with self.subTest(key=description["key"]):
                sensor, meaning = self.meaning(description)
                self.assertEqual(meaning(), (None, None, None))
                self.coordinator.data["data"][description["key"]] = label
                self.assertEqual(meaning(), (None, None, None))
                self.assertEqual(sensor.native_value, label)

    def test_a_label_from_the_cloud_is_recognized_by_its_reading(self):
        # The cloud catalogue does not list the labels of a reading.
        sensor, meaning = self.meaning({"key": "grid_frequency_2", "name": "Grid frequency"})
        self.coordinator.data["data"]["grid_frequency_2"] = "50 Hz"
        self.assertEqual(meaning(), (None, None, None))
        self.assertEqual(sensor.native_value, "50 Hz")
        self.coordinator.data["data"]["grid_frequency"] = 49.9
        _, meaning = self.meaning({"key": "grid_frequency", "name": "Grid frequency"})
        self.assertEqual(meaning(), ("Hz", "frequency", "measurement"))

    async def test_soc_control_retains_number_semantics_and_original_write_key(self):
        number = NUMBER.ShevLoggerNumber(
            self.coordinator,
            self.info,
            {"key": "program_1_soc", "min": 0, "max": 100, "step": 1},
        )
        self.assertEqual(number._attr_native_unit_of_measurement, "%")
        self.assertIsNone(number._attr_device_class)
        self.assertEqual(number._attr_native_min_value, 0)
        self.assertEqual(number._attr_native_max_value, 100)
        self.assertEqual(number._attr_native_step, 1)
        self.assertEqual(number.native_value, 80)
        self.assertEqual(number._attr_unique_id, "SL-TEST_program_1_soc")
        await number.async_set_native_value(90)
        self.coordinator.api.async_write.assert_awaited_once_with("program_1_soc", 90)
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def failed_write(self, error):
        """What the owner reads, in Ukrainian and in English."""
        self.coordinator.api.async_write.side_effect = error
        number = NUMBER.ShevLoggerNumber(
            self.coordinator, self.info, {"key": "program_1_soc", "name": "Заряд 1"}
        )
        with self.assertRaises(HomeAssistantError) as raised:
            await number.async_set_native_value(90)
        shown = raised.exception
        self.assertEqual(shown.translation_domain, "shevlogger")
        return tuple(
            translation(language)["exceptions"][shown.translation_key]["message"].format(
                **shown.translation_placeholders
            )
            for language in ("uk", "en")
        )

    async def test_a_refused_setting_is_explained_in_the_language_of_the_user(self):
        error = ENTITY_MODULES["api"].ShevLoggerConnectionError("out of range")
        self.assertEqual(await self.failed_write(error), (
            "Не вдалося змінити «Заряд 1»: out of range",
            "Could not change “Заряд 1”: out of range",
        ))

    async def test_a_lost_answer_does_not_say_that_the_setting_was_refused(self):
        error = ENTITY_MODULES["api"].ShevLoggerNoAnswerError("No answer in time")
        self.assertEqual(await self.failed_write(error), (
            "Шлюз ще не підтвердив зміну «Заряд 1». Перевірте значення пізніше.",
            "The gateway has not confirmed the change of “Заряд 1” yet. Check the value later.",
        ))

    async def test_a_switch_follows_the_register_and_writes_one_or_zero(self):
        added = []
        switch = {"key": "grid_charge", "platform": "switch", "writable": True}
        await ENTITY_MODULES["switch"].async_setup_entry(
            SimpleNamespace(data={"shevlogger": {"entry": SimpleNamespace(
                coordinator=self.coordinator, info=self.info, entities=[
                    switch,
                    {"key": "grid_state", "platform": "switch", "writable": False},
                    {"key": "charge_current", "platform": "number", "writable": True},
                ],
            )}}),
            SimpleNamespace(entry_id="entry"),
            added.extend,
        )
        self.assertEqual([entity._attr_unique_id for entity in added], ["SL-TEST_grid_charge"])
        [entity] = added
        for reading, shown in (
            ({"grid_charge": 1}, True),
            ({"grid_charge": 0}, False),
            ({"grid_charge": "1"}, True),
            ({"grid_charge": None}, None),
            # A profile with labels: the label, and the number beside it.
            ({"grid_charge": "Enabled", "grid_charge_r": 1}, True),
            ({"grid_charge": "Вимкнено", "grid_charge_r": 0}, False),
        ):
            with self.subTest(reading=reading):
                self.coordinator.data["data"] = reading
                self.assertIs(entity.is_on, shown)
        await entity.async_turn_on()
        await entity.async_turn_off()
        self.assertEqual(
            [call.args for call in self.coordinator.api.async_write.await_args_list],
            [("grid_charge", 1), ("grid_charge", 0)],
        )

    def test_the_device_page_names_the_inverter_on_the_lan_as_in_the_cloud(self):
        for device, model in (
            # The gateway names itself and, beside it, the inverter.
            ({"model": "ShevLogger", "inverterModel": "SUN-12K-SG04LP3-EU"}, "SUN-12K-SG04LP3-EU"),
            ({"model": "ShevLogger", "inverterModel": ""}, "ShevLogger"),
            # The cloud already sends the inverter as the model.
            ({"model": "SUN-12K-SG04LP3-EU"}, "SUN-12K-SG04LP3-EU"),
        ):
            with self.subTest(device=device):
                sensor = SENSOR.ShevLoggerSensor(
                    self.coordinator, {"device": {"id": "SL-TEST", **device}}, {"key": "battery"}
                )
                self.assertEqual(sensor._attr_device_info["model"], model)

    async def test_every_gateway_shows_its_own_firmware_version_once(self):
        self.coordinator.data = {"device": {"id": "SL-TEST", "firmware": "3.22.34"}, "data": {}}
        self.coordinator.last_update_success = True
        added = []
        await SENSOR.async_setup_entry(
            SimpleNamespace(data={"shevlogger": {"entry": SimpleNamespace(
                coordinator=self.coordinator, info=self.info, entities=[], outage_coordinator=None,
            )}}),
            SimpleNamespace(entry_id="entry"),
            added.extend,
        )
        self.assertEqual(len(added), 1)
        version = added[0]
        self.assertEqual(version._attr_unique_id, "SL-TEST_gateway_firmware")
        self.assertEqual(version._attr_translation_key, "gateway_firmware")
        self.assertEqual(version._attr_entity_category, "diagnostic")
        self.assertEqual(version._attr_device_info["identifiers"], {("shevlogger", "SL-TEST")})
        self.assertEqual(version.native_value, "3.22.34")
        # The shared poll brings the new version; a silent inverter does not hide it.
        self.coordinator.data["device"]["firmware"] = "3.22.35"
        self.coordinator.data_available = False
        self.assertEqual(version.native_value, "3.22.35")
        self.assertTrue(version.available)
        # Unknown until the gateway reports it to the cloud, never an empty text.
        self.coordinator.data["device"]["firmware"] = ""
        self.assertIsNone(version.native_value)


if __name__ == "__main__":
    unittest.main()
