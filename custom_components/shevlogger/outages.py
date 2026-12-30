"""The outage schedule stored on the gateway, as its LAN or cloud API serves it.

The gateway keeps the confirmed queue for today and tomorrow in flash and
answers offline. Missing, moved or expired data arrives as a reason with no
windows; it is never shown as a current schedule.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

MAX_DAYS = 2
MAX_WINDOWS_PER_DAY = 48

# What a reason means for the owner. Any other one, also of newer firmware,
# leaves them without current hours.
STATUS_OF_REASON = {
    "emergency": "emergency",
    "schedule_missing": "not_published",
    "location_missing": "queue_needed",
    "location_changed": "queue_needed",
    "binding_missing": "queue_needed",
    "binding_changed": "queue_needed",
    "queue_missing": "queue_needed",
}
STATUSES = ["active", "preliminary", "emergency", "not_published", "queue_needed", "no_data"]


def _utc(value: Any) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("invalid timestamp")
    return datetime.fromtimestamp(value, tz=timezone.utc)


@dataclass(frozen=True)
class OutageWindow:
    """One continuous period without power."""

    start: datetime
    end: datetime

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "minutes": self.minutes,
        }


@dataclass(frozen=True)
class OutageDay:
    """One local calendar day of the queue (its own midnight boundaries)."""

    date: str
    start: datetime
    end: datetime
    windows: tuple[OutageWindow, ...]

    @property
    def outage_minutes(self) -> int:
        return sum(window.minutes for window in self.windows)


@dataclass(frozen=True)
class OutageSchedule:
    """A validated outage document."""

    reason: str
    queue: str
    source: str
    fetched_at: datetime | None
    valid_until: datetime | None
    alerts_only: bool
    days: tuple[OutageDay, ...]

    def usable(self, now: datetime) -> bool:
        """Windows exist and the gateway still vouches for them."""
        return (
            not self.reason
            and bool(self.days)
            and self.valid_until is not None
            and now < self.valid_until
        )

    def status(self, now: datetime) -> str:
        """Whether there are hours to go by and, if not, why."""
        if self.usable(now):
            return "preliminary" if self.alerts_only else "active"
        return STATUS_OF_REASON.get(self.reason, "no_data")

    @property
    def windows(self) -> tuple[OutageWindow, ...]:
        """All windows in order; one outage across midnight stays one window."""
        merged: list[OutageWindow] = []
        for day in self.days:
            for window in day.windows:
                if merged and merged[-1].end == window.start:
                    merged[-1] = OutageWindow(merged[-1].start, window.end)
                else:
                    merged.append(window)
        return tuple(merged)

    def current(self, now: datetime) -> OutageWindow | None:
        if not self.usable(now):
            return None
        return next(
            (w for w in self.windows if w.start <= now < w.end), None
        )

    def upcoming(self, now: datetime) -> OutageWindow | None:
        if not self.usable(now):
            return None
        return next((w for w in self.windows if w.start > now), None)

    def power_return(self, now: datetime) -> datetime | None:
        """When power is due back: the end of the current or next outage."""
        window = self.current(now) or self.upcoming(now)
        return window.end if window else None

    def day(self, now: datetime, offset: int = 0) -> OutageDay | None:
        """Today's (offset 0) or tomorrow's (offset 1) day of the schedule."""
        if not self.usable(now):
            return None
        for index, day in enumerate(self.days):
            if day.start <= now < day.end:
                target = index + offset
                return self.days[target] if target < len(self.days) else None
        return None

    def events(self, start: datetime, end: datetime) -> list[OutageWindow]:
        """Windows overlapping [start, end) for a calendar view."""
        if self.reason or not self.days:
            return []
        return [w for w in self.windows if w.start < end and w.end > start]

    def attributes(self, now: datetime) -> dict[str, Any]:
        """Queue details and both days' windows for dashboards and templates."""
        result: dict[str, Any] = {
            "queue": self.queue or None,
            "source": self.source or None,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
            "valid_until": self.valid_until.isoformat() if self.valid_until else None,
            "preliminary": self.alerts_only,
        }
        for name, offset in (("today", 0), ("tomorrow", 1)):
            day = self.day(now, offset)
            result[f"{name}_date"] = day.date if day else None
            result[f"{name}_windows"] = (
                [window.as_dict() for window in day.windows] if day else []
            )
            result[f"{name}_outage_minutes"] = day.outage_minutes if day else None
        return result


def parse_outages(payload: Mapping[str, Any]) -> OutageSchedule:
    """Validate the gateway document; malformed data raises ValueError."""
    if not isinstance(payload, Mapping) or payload.get("apiVersion") != 1:
        raise ValueError("unsupported outage document")
    reason = payload.get("reason")
    days_payload = payload.get("days")
    if not isinstance(reason, str) or not isinstance(days_payload, list):
        raise ValueError("invalid outage document")
    if len(days_payload) > MAX_DAYS or (reason and days_payload):
        raise ValueError("invalid outage days")
    fetched = payload.get("fetchedAt")
    until = payload.get("validUntil")
    days: list[OutageDay] = []
    previous_end: datetime | None = None
    for item in days_payload:
        if not isinstance(item, Mapping) or not isinstance(item.get("date"), str):
            raise ValueError("invalid outage day")
        day_start, day_end = _utc(item.get("start")), _utc(item.get("end"))
        intervals = item.get("intervals")
        if (
            day_end <= day_start
            or (previous_end is not None and day_start < previous_end)
            or not isinstance(intervals, list)
            or len(intervals) > MAX_WINDOWS_PER_DAY
        ):
            raise ValueError("invalid outage day")
        windows: list[OutageWindow] = []
        cursor = day_start
        for span in intervals:
            if not isinstance(span, list) or len(span) != 2:
                raise ValueError("invalid outage window")
            start, end = _utc(span[0]), _utc(span[1])
            if start < cursor or end <= start or end > day_end:
                raise ValueError("invalid outage window")
            windows.append(OutageWindow(start, end))
            cursor = end
        days.append(OutageDay(item["date"], day_start, day_end, tuple(windows)))
        previous_end = day_end
    if not reason and not days:
        raise ValueError("schedule without days")
    return OutageSchedule(
        reason=reason,
        queue=str(payload.get("queueId") or ""),
        source=str(payload.get("sourceId") or ""),
        fetched_at=_utc(fetched) if isinstance(fetched, int) and fetched > 0 else None,
        valid_until=_utc(until) if isinstance(until, int) and until > 0 else None,
        alerts_only=payload.get("alertsOnly") is True,
        days=tuple(days),
    )
