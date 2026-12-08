"""Dynamic sensor entities supplied by the active inverter profile."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ShevLoggerRuntimeData
from .const import DOMAIN
from .coordinator import ShevLoggerCoordinator
from .entity import ShevLoggerEntity
from .outage_entities import OUTAGE_SENSOR_KEYS, OutageHoursSensor, OutageTimestampSensor
from .sensor_metadata import resolve_sensor_metadata


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: ShevLoggerRuntimeData = hass.data[DOMAIN][entry.entry_id]
    if runtime.outage_coordinator is not None:
        async_add_entities(
            (OutageTimestamp if key in ("next_outage", "power_return") else OutageHours)(
                runtime.outage_coordinator, runtime.info, key
            )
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


class ShevLoggerSensor(ShevLoggerEntity, SensorEntity):
    """One value from the profile; all instances share the same poll."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ShevLoggerCoordinator,
        info: dict[str, Any],
        description: dict[str, Any],
    ) -> None:
        super().__init__(coordinator, info, description)
        unit, device_class, state_class = resolve_sensor_metadata(
            description, info.get("mapping")
        )
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class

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
                "writable": self._description.get("writable", False),
                "platform": self._description.get("platform", "sensor"),
            }.items()
            if value not in (None, "")
        }


class OutageTimestamp(OutageTimestampSensor, SensorEntity):
    """Next outage start or power return from the gateway's outage queue."""


class OutageHours(OutageHoursSensor, SensorEntity):
    """Hours without power today or tomorrow from the gateway's outage queue."""
