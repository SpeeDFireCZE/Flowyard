# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a maintenance task runs (plans 30 and 31): on or off; every N hours (counted from the instance's midnight),
every day, every few days or once a week, at a time of day in the instance's time zone. Backup's schedule also holds
how many backups are kept and where (backups.py)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .i18n_keys import N_
from .projects import FieldProblem
from .whole_numbers import WHOLE_NUMBER, whole

EVERY = ("hours", "day", "days", "week")
HOURS_RANGE, DAYS_RANGE = (1, 24), (2, 365)
BAD_TIME = N_("Enter a time as HH:MM.")
BAD_EVERY = N_("Choose how often.")


@dataclass(frozen=True)
class Schedule:
    on: bool
    at: str  # HH:MM in the instance's time zone (not with "hours": those count from midnight)
    every: str  # hours (every `hours` hours) | day | days (every `days` days) | week (on `weekday`, 0 = Monday)
    keep: int = 7  # Backup only: how many backups are kept
    folder: str = ""  # Backup only: where ("": the data folder's backups)
    files: bool = False  # Backup only: the runs' files (files/ of the data folder) beside it (plan 41)
    days: int = 2
    weekday: int = 0
    hours: int = 1


def number(text: str, field: str, limits: tuple[int, int], problems: list[FieldProblem]) -> int:
    value = whole(text, *limits)
    if value is None:
        problems.append(FieldProblem(field, WHOLE_NUMBER, {"low": limits[0], "high": limits[1]}))
    return value or 0


def parse(values: dict[str, str], problems: list[FieldProblem]) -> dict[str, Any]:
    """The fields every task's schedule has, from a form; what is wrong with one goes into `problems`."""
    at = str(values.get("at", "")).strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        problems.append(FieldProblem("at", BAD_TIME))
    every = values.get("every", "")
    if every not in EVERY:
        problems.append(FieldProblem("every", BAD_EVERY))
    return {"on": values.get("on") == "1", "at": at, "every": every,
            "hours": number(values.get("hours", "1") or "1", "hours", HOURS_RANGE, problems),
            "days": number(values.get("days", "2") or "2", "days", DAYS_RANGE, problems),
            "weekday": number(values.get("weekday", "0") or "0", "weekday", (0, 6), problems)}


def _hourly(chosen: Schedule, start: datetime, zone: ZoneInfo, step: int) -> Iterator[datetime]:
    hour = start.astimezone(zone).replace(minute=0, second=0, microsecond=0)
    for _ in range(50):
        if hour.hour % chosen.hours == 0:
            yield hour.astimezone(UTC)
        hour = (hour.astimezone(UTC) + timedelta(hours=step)).astimezone(zone)


def _slots(chosen: Schedule, start: datetime, zone: ZoneInfo, step: int) -> Iterator[datetime]:
    if chosen.every == "hours":
        yield from _hourly(chosen, start, zone, step)
        return
    hour, minute = map(int, chosen.at.split(":"))
    day = start.astimezone(zone).date()
    for shift in range(400):
        date = day + timedelta(days=shift * step)
        if chosen.every == "week" and date.weekday() != chosen.weekday:
            continue
        if chosen.every == "days" and date.toordinal() % chosen.days:
            continue
        yield datetime.combine(date, time(hour, minute), tzinfo=zone).astimezone(UTC)


def last_slot(chosen: Schedule, now: datetime, zone: ZoneInfo) -> datetime | None:
    """The last moment at or before `now` the task was due."""
    return next((moment for moment in _slots(chosen, now, zone, -1) if moment <= now), None)


def next_slot(chosen: Schedule, now: datetime, zone: ZoneInfo) -> datetime | None:
    return next((moment for moment in _slots(chosen, now, zone, 1) if moment > now), None) if chosen.on else None
