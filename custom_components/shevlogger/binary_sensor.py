"""Whether the gateway's outage schedule has power off right now."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ShevLoggerRuntimeData
from .const import DOMAIN
from .outage_coordinator import utcnow
from .outage_entities import ShevLoggerOutageEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: ShevLoggerRuntimeData = hass.data[DOMAIN][entry.entry_id]
    if runtime.outage_coordinator is not None:
        async_add_entities([
            ScheduledOutageBinarySensor(runtime.outage_coordinator, runtime.info, "outage_now")
        ])


class ScheduledOutageBinarySensor(ShevLoggerOutageEntity, BinarySensorEntity):
    """On during a scheduled outage window (the schedule, not a grid reading)."""

    _attr_icon = "mdi:transmission-tower-off"

    @property
    def is_on(self) -> bool | None:
        schedule = self.schedule
        return schedule.current(utcnow()) is not None if schedule else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes = super().extra_state_attributes
        schedule, now = self.schedule, utcnow()
        window = schedule.current(now) if schedule else None
        if window:
            attributes["outage_end"] = window.end.isoformat()
        return attributes
