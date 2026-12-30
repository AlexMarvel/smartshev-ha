"""Entities for the outage schedule configured on the gateway."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .entity import gateway_device_info
from .outage_coordinator import ShevLoggerOutageCoordinator, utcnow
from .outages import STATUSES, OutageSchedule


class ShevLoggerOutageEntity(CoordinatorEntity[ShevLoggerOutageCoordinator]):
    """Shared identity and freshness for every outage entity."""

    _attr_has_entity_name = True
    # Four entities list the same windows. They are for dashboards; in the
    # history Home Assistant would store every list again with each new state.
    _unrecorded_attributes = frozenset({"windows", "today_windows", "tomorrow_windows"})

    def __init__(
        self,
        coordinator: ShevLoggerOutageCoordinator,
        info: dict[str, Any],
        key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{info['device']['id']}_outage_{key}"
        self._attr_translation_key = key
        self._attr_device_info = gateway_device_info(info, coordinator.api)

    @property
    def schedule(self) -> OutageSchedule | None:
        return self.coordinator.data

    @property
    def available(self) -> bool:
        # Expired, moved or missing data is unavailable, never a stale schedule.
        schedule = self.schedule
        return super().available and schedule is not None and schedule.usable(utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        schedule = self.schedule
        return schedule.attributes(utcnow()) if schedule else {}


class OutageStatusSensor(ShevLoggerOutageEntity, SensorEntity):
    """Says why there is no schedule while the other outage entities are gone."""

    _attr_device_class = "enum"
    _attr_options = STATUSES
    _attr_icon = "mdi:calendar-text"

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and self.schedule is not None

    @property
    def native_value(self) -> str | None:
        return self.schedule.status(utcnow()) if self.schedule else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        schedule = self.schedule
        if schedule is None:
            return {}
        return {"queue": schedule.queue or None, "reason": schedule.reason or None}


class OutageTimestampSensor(ShevLoggerOutageEntity, SensorEntity):
    """Start of the next outage, or when power is due back."""

    _attr_device_class = "timestamp"

    def __init__(self, coordinator, info, key: str) -> None:
        super().__init__(coordinator, info, key)
        self._attr_icon = (
            "mdi:transmission-tower-off" if key == "next_outage"
            else "mdi:transmission-tower"
        )

    @property
    def native_value(self) -> datetime | None:
        schedule, now = self.schedule, utcnow()
        if schedule is None:
            return None
        if self._attr_translation_key == "next_outage":
            window = schedule.upcoming(now)
            return window.start if window else None
        return schedule.power_return(now)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # The timestamp sensors stay compact; the calendar carries the days.
        schedule, now = self.schedule, utcnow()
        if schedule is None:
            return {}
        window = (
            schedule.upcoming(now) if self._attr_translation_key == "next_outage"
            else schedule.current(now) or schedule.upcoming(now)
        )
        return {"queue": schedule.queue or None, **(
            {"outage_start": window.start.isoformat(),
             "outage_end": window.end.isoformat(),
             "outage_minutes": window.minutes} if window else {}
        )}


class OutageHoursSensor(ShevLoggerOutageEntity, SensorEntity):
    """Total time without power on today's or tomorrow's schedule."""

    _attr_device_class = "duration"
    _attr_native_unit_of_measurement = "h"
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:clock-alert-outline"

    def __init__(self, coordinator, info, key: str) -> None:
        super().__init__(coordinator, info, key)
        self._offset = 1 if key == "outage_hours_tomorrow" else 0

    @property
    def available(self) -> bool:
        return super().available and self._day() is not None

    def _day(self):
        schedule = self.schedule
        return schedule.day(utcnow(), self._offset) if schedule else None

    @property
    def native_value(self) -> float | None:
        day = self._day()
        return round(day.outage_minutes / 60, 2) if day else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        day = self._day()
        if day is None:
            return {}
        return {
            "date": day.date,
            "outages": len(day.windows),
            "windows": [window.as_dict() for window in day.windows],
        }


OUTAGE_SENSORS = {
    "outage_schedule_status": OutageStatusSensor,
    "next_outage": OutageTimestampSensor,
    "power_return": OutageTimestampSensor,
    "outage_hours_today": OutageHoursSensor,
    "outage_hours_tomorrow": OutageHoursSensor,
}

