"""Calendar of the outage windows configured on the gateway."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.translation import async_get_cached_translations

from . import ShevLoggerRuntimeData
from .const import DOMAIN
from .outage_coordinator import utcnow
from .outage_entities import ShevLoggerOutageEntity
from .outages import OutageWindow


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

    def _text(self, key: str, **values: str) -> str:
        """Event text is data, so it follows the language of Home Assistant itself."""
        name = f"component.{DOMAIN}.common.{key}"
        # A language chosen since the start may have no texts in the cache yet.
        for language in (self.hass.config.language, "en"):
            texts = async_get_cached_translations(self.hass, language, "common", DOMAIN)
            if name in texts:
                return texts[name].format(**values)
        return key

    def _event(self, window: OutageWindow) -> CalendarEvent:
        schedule = self.schedule
        lines = []
        if schedule and schedule.queue:
            lines.append(self._text("outage_event_queue", queue=schedule.queue))
        if schedule and schedule.alerts_only:
            lines.append(self._text("outage_event_preliminary"))
        return CalendarEvent(
            start=window.start,
            end=window.end,
            summary=self._text("outage_event"),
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
