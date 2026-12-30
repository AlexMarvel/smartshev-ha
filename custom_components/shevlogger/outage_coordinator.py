"""Polling of the outage schedule held by the gateway."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ShevLoggerApi, ShevLoggerAuthError, ShevLoggerError
from .const import DOMAIN, OUTAGE_SCAN_INTERVAL_SECONDS
from .outages import OutageSchedule, parse_outages

_LOGGER = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ShevLoggerOutageCoordinator(DataUpdateCoordinator[OutageSchedule]):
    """One read a minute; without an answer the schedule stays while it is valid."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: ShevLoggerApi
    ) -> None:
        super().__init__(
            hass,
            logger=_LOGGER,
            name=f"{DOMAIN}_outages",
            config_entry=entry,
            update_interval=timedelta(seconds=OUTAGE_SCAN_INTERVAL_SECONDS),
        )
        self.api = api

    async def _async_update_data(self) -> OutageSchedule:
        # The gateway already vouched for these windows until validUntil; a
        # short interruption must not blank them.
        valid = self.data if self.data and self.data.usable(utcnow()) else None
        try:
            schedule = parse_outages(await self.api.async_get_outages())
        except ShevLoggerAuthError as error:
            raise ConfigEntryAuthFailed(str(error)) from error
        except (ShevLoggerError, ValueError) as error:
            if valid is None:
                raise UpdateFailed(str(error)) from error
            _LOGGER.debug("Outage schedule read failed; keeping it: %s", error)
            return valid
        # This reason does not withdraw the schedule: the gateway is saving a new
        # one at this moment, or the server waits for the source after midnight.
        if schedule.reason == "source_unavailable" and valid is not None:
            return valid
        return schedule
