"""Calendar of the outage windows configured on the gateway."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ShevLoggerRuntimeData
from .const import DOMAIN
from .outage_coordinator import utcnow
from .outage_entities import ShevLoggerOutageEntity
from .outages import OutageWindow

# Event text is data rather than an entity name, so it follows the Home
# Assistant language here; anything other than Ukrainian reads English.
_TEXT = {
    "uk": ("Відключення світла", "Черга {queue}", "Попередній графік, ще не підтверджений."),
    "en": ("Power outage", "Queue {queue}", "Preliminary schedule, not confirmed yet."),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: ShevLoggerRuntimeData = hass.data[DOMAIN][entry.entry_id]
    if runtime.outage_coordinator is not None:
        async_add_entities([
            OutageScheduleCalendar(runtime.outage_coordinator, runtime.info, "outage_schedule")
        ])


class OutageScheduleCalendar(ShevLoggerOutageEntity, CalendarEntity):
    """Today's and tomorrow's outage windows as calendar events."""

    _attr_icon = "mdi:calendar-clock"

    def _event(self, window: OutageWindow) -> CalendarEvent:
        language = getattr(getattr(getattr(self, "hass", None), "config", None), "language", "en")
        summary, queue, preliminary = _TEXT["uk" if str(language).startswith("uk") else "en"]
        schedule = self.schedule
        lines = [queue.format(queue=schedule.queue)] if schedule and schedule.queue else []
        if schedule and schedule.alerts_only:
            lines.append(preliminary)
        return CalendarEvent(
            start=window.start,
            end=window.end,
            summary=summary,
            description="\n".join(lines) or None,
        )

    @property
    def event(self) -> CalendarEvent | None:
        schedule, now = self.schedule, utcnow()
        if schedule is None:
            return None
        window = schedule.current(now) or schedule.upcoming(now)
        return self._event(window) if window else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        schedule = self.schedule
        if schedule is None or not schedule.usable(utcnow()):
            return []
        return [self._event(window) for window in schedule.events(start_date, end_date)]
