"""Dynamic sensor entities supplied by the active inverter profile."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ShevLoggerRuntimeData
from .const import DOMAIN
from .coordinator import ShevLoggerCoordinator
from .entity import ShevLoggerEntity, gateway_device_info
from .outage_entities import (
    OUTAGE_SENSOR_KEYS, OutageHoursSensor, OutageTimestampSensor,
)
from .sensor_metadata import resolve_sensor_metadata


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: ShevLoggerRuntimeData = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([GatewayFirmwareSensor(runtime.coordinator, runtime.info)])
    if runtime.outage_coordinator is not None:
        async_add_entities(
            (
                OutageTimestampSensor if key in ("next_outage", "power_return")
                else OutageHoursSensor
            )(runtime.outage_coordinator, runtime.info, key)
            for key in OUTAGE_SENSOR_KEYS
        )
    async_add_entities(
        ShevLoggerSensor(runtime.coordinator, runtime.info, description)
        for description in runtime.entities
        if description.get("key")
        and (
            not description.get("writable")
            or description.get("platform", "sensor")
            not in {"number", "select", "switch"}
        )
    )


class GatewayFirmwareSensor(CoordinatorEntity[ShevLoggerCoordinator], SensorEntity):
    """The firmware the gateway runs now, from the state every entity shares."""

    _attr_has_entity_name = True
    _attr_translation_key = "gateway_firmware"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    def __init__(self, coordinator: ShevLoggerCoordinator, info: dict[str, Any]) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{info['device']['id']}_gateway_firmware"
        self._attr_device_info = gateway_device_info(info, coordinator.api)

    @property
    def native_value(self) -> str | None:
        return (self.coordinator.data.get("device") or {}).get("firmware") or None


class ShevLoggerSensor(ShevLoggerEntity, SensorEntity):
    """One value from the profile; all instances share the same poll."""

    def __init__(
        self,
        coordinator: ShevLoggerCoordinator,
        info: dict[str, Any],
        description: dict[str, Any],
    ) -> None:
        super().__init__(coordinator, info, description)
        self._measurement = resolve_sensor_metadata(description, info.get("mapping"))

    @property
    def _metadata(self) -> tuple[str | None, str | None, str | None]:
        """Unit, device class and state class; a profile label has none of them.

        The gateway lists the labels in its catalogue. The cloud catalogue does
        not, so there the reading itself tells.
        """
        if self._description.get("options") or isinstance(self.raw_state, str):
            return None, None, None
        return self._measurement

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self._metadata[0]

    @property
    def device_class(self) -> str | None:
        return self._metadata[1]

    @property
    def state_class(self) -> str | None:
        return self._metadata[2]

    @property
    def native_value(self) -> Any:
        value = self.raw_state
        modifier = self._description.get("modifier", 1)
        if isinstance(value, (int, float)) and isinstance(modifier, (int, float)):
            return value * modifier
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "key": self._key,
                "group": self._description.get("group"),
                "description": self._description.get("description"),
            }.items()
            if value not in (None, "")
        }
