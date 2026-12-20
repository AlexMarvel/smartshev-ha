"""Lookup selects keep their state when an older gateway cuts the label."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from support import ENTITY_MODULES, load_entity_platforms


load_entity_platforms()
SELECT = ENTITY_MODULES["select"]

OPTIONS = {
    "0": "SBU — сонце, батарея, мережа",
    "1": "SOL — сонце, мережа, батарея",
    "2": "UTI — мережа, сонце, батарея",
}


class SelectEntityTests(unittest.TestCase):
    def entity(self, data):
        coordinator = SimpleNamespace(
            api=SimpleNamespace(host="gateway.local", async_write=AsyncMock()),
            data={"data": data}, data_available=True,
            async_request_refresh=AsyncMock(),
        )
        return SELECT.ShevLoggerSelect(
            coordinator, {"device": {"id": "SL-TEST"}},
            {"key": "output_priority", "name": "Пріоритет", "options": OPTIONS},
        )

    def test_register_value_selects_option_when_label_was_cut(self):
        # Firmware with the 23-byte label store reported this for value 2.
        for raw in (2, 2.0):
            with self.subTest(raw=raw):
                entity = self.entity(
                    {"output_priority": "UTI — мережа, �", "output_priority_r": raw}
                )
                self.assertEqual(entity.current_option, OPTIONS["2"])

    def test_label_or_value_text_without_register_value(self):
        self.assertEqual(
            self.entity({"output_priority": OPTIONS["1"]}).current_option, OPTIONS["1"]
        )
        self.assertEqual(self.entity({"output_priority": 0}).current_option, OPTIONS["0"])

    def test_unknown_values_stay_unknown(self):
        for data in (
            {"output_priority": "UTI — мережа, �"},
            {"output_priority": "x", "output_priority_r": 7},
            {"output_priority": "x", "output_priority_r": True},
            {},
        ):
            with self.subTest(data=data):
                self.assertIsNone(self.entity(data).current_option)


if __name__ == "__main__":
    unittest.main()
