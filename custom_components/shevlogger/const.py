"""Constants for the ShevLogger integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "shevlogger"

CONF_TOKEN = "token"
CONF_CLOUD_TOKEN = "cloud_token"
CLOUD_URL = "https://smartshev.pp.ua"
CLOUD_SCAN_INTERVAL_SECONDS = 15
# A cloud write waits for the gateway's confirmation of the queued command,
# like the web cabinet does.
CLOUD_WRITE_POLL_SECONDS = 1
CLOUD_WRITE_CONFIRM_SECONDS = 35
# A gateway takes reads up to 4 s apart for a person watching and prepares data
# without a pause; a slower reader lets it rest and still gets fresh values.
DEFAULT_SCAN_INTERVAL_SECONDS = 5
AVAILABILITY_GRACE_SECONDS = 30
HTTP_REQUEST_ATTEMPTS = 2
HTTP_REQUEST_TIMEOUT_SECONDS = 3
HTTP_RETRY_DELAY_SECONDS = 0.25
# A local write is answered after the inverter confirms it: up to 8 s in the
# gateway's queue and 45 s for the confirmation. It is sent once.
HTTP_WRITE_TIMEOUT_SECONDS = 55
# The schedule changes a few times a day; one read a minute also moves the
# current/next outage states across window boundaries.
OUTAGE_SCAN_INTERVAL_SECONDS = 60

PLATFORMS = [
    Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.NUMBER,
    Platform.SELECT, Platform.SENSOR, Platform.SWITCH,
]
