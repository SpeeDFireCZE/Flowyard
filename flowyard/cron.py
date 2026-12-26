# SPDX-License-Identifier: AGPL-3.0-or-later
"""A cron of the step Schedule (plan 63; the owner, 8. 12.: a schedule given by a cron, built by clicking).

Five parts: minute, hour, day of the month, month, day of the week. Each a comma list of `*`, `N` or `A-B`, each
with an optional step `/S` (`N/S` is `N-high/S`); names of months and days in any case; Sunday is 0 or 7; and the
shorthands @hourly, @daily, @weekly, @monthly and @yearly. Nothing else (no seconds, L, W, # or ?).

A day runs when its month fits and its day fits: when both day parts are restricted, a day that fits either; when
not, both (an unrestricted part fits every day). A part is restricted when it leaves out a value of its range, so
`1-31` is as `*` and what the editor's buttons show is what runs.

Slots are counted in the instance's time zone: a wall time that does not exist (the hour skipped in spring) is
skipped; a fixed hour that repeats in autumn runs once, its first time, and every hour (`*`) runs in both. The editor
reads the same cases (frontend/src/cron.cases.json) only to light its buttons; slots are counted here alone."""
from __future__ import annotations

import dataclasses
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .i18n_keys import N_
from .whole_numbers import whole

FIVE_PARTS = N_("A cron has five parts: minute, hour, day of the month, month, day of the week.")
OUT_OF_RANGE = N_("{part_label}: {value} is not from {low} to {high}.")
UNREADABLE = N_("{part_label}: {value} cannot be read.")
NEVER = N_("This cron never runs.")
TOO_LONG = N_("A cron is at most 200 characters.")

MAX_LENGTH = 200
SEARCH_DAYS = 2930  # eight years and some: a 29th of February comes within them even over 2100
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
# name, lowest, highest, names from the lowest on; the day of the week takes 7 for Sunday too
PARTS = (
    (N_("Minute"), 0, 59, ()),
    (N_("Hour"), 0, 23, ()),
    (N_("Day of the month"), 1, 31, ()),
    (N_("Month"), 1, 12, MONTHS),
    (N_("Day of the week"), 0, 7, WEEKDAYS),
)
WEEKDAY_PART = 4  # its index in PARTS
SHORTHANDS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *",
              "@yearly": "0 0 1 1 *"}
ITEM = re.compile(r"(\*|[0-9a-z]+(?:-[0-9a-z]+)?)(?:/([0-9]+))?")


class CronError(ValueError):
    """A cron that does not read or never runs: a message key and its values."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message = message
        self.values = values


@dataclasses.dataclass(frozen=True)
class Cron:
    """A cron read: the values of each part; weekdays 0 = Monday ... 6 = Sunday, as date.weekday()."""
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_restricted: bool
    weekdays_restricted: bool


def _value(token: str, index: int, item: str) -> int:
    name, low, high, names = PARTS[index]
    number = low + names.index(token) if token in names else whole(token, 0, 10**18)
    if number is None:
        raise CronError(UNREADABLE, part_label=name, value=item)
    if not low <= number <= high:
        raise CronError(OUT_OF_RANGE, part_label=name, value=token, low=low, high=high)
    return number


def _part(text: str, index: int) -> frozenset[int]:
    """The values of one part, in cron's own numbering (Sunday 0)."""
    name, low, high, _names = PARTS[index]
    values: set[int] = set()
    for item in text.split(","):
        found = ITEM.fullmatch(item)
        if found is None:
            raise CronError(UNREADABLE, part_label=name, value=item or text)
        body, step_text = found.groups()
        step = int(step_text) if step_text is not None else 1
        if body == "*":
            first, last = low, high
        elif "-" in body:
            start, end = body.split("-")
            first, last = _value(start, index, item), _value(end, index, item)
        else:
            first = _value(body, index, item)
            last = high if step_text is not None else first
        if step < 1 or first > last:
            raise CronError(UNREADABLE, part_label=name, value=item)
        values.update(range(first, last + 1, step))
    if index == WEEKDAY_PART:
        values = {0 if value == 7 else value for value in values}  # 7 is Sunday too
    return frozenset(values)


def parse(text: str) -> Cron:
    """A cron read, or CronError."""
    text = str(text or "").strip().lower()
    if len(text) > MAX_LENGTH:
        raise CronError(TOO_LONG)
    parts = SHORTHANDS.get(text, text).split()
    if len(parts) != 5:
        raise CronError(FIVE_PARTS)
    minutes, hours, days, months, weekdays = (_part(part, index) for index, part in enumerate(parts))
    return Cron(minutes=minutes, hours=hours, days=days, months=months,
                weekdays=frozenset((day - 1) % 7 for day in weekdays),
                days_restricted=len(days) < 31, weekdays_restricted=len(weekdays) < 7)


def _day_fits(found: Cron, day: date) -> bool:
    in_month, on_weekday = day.day in found.days, day.weekday() in found.weekdays
    if found.days_restricted and found.weekdays_restricted:
        return in_month or on_weekday
    return in_month and on_weekday


def next_after(found: Cron, after: datetime, zone: ZoneInfo) -> datetime:
    """The first slot strictly after `after` (aware), in UTC; CronError(NEVER) when none comes in SEARCH_DAYS."""
    first_day = after.astimezone(zone).date()
    hours, minutes = sorted(found.hours), sorted(found.minutes)
    # the repeated hour of autumn: a fixed hour runs once (its first time); every hour keeps its rhythm through both
    # (review of plan 63: */15 lost 75 minutes)
    folds = (0, 1) if len(found.hours) == 24 else (0,)
    for offset in range(SEARCH_DAYS):
        day = first_day + timedelta(days=offset)
        if day.month not in found.months or not _day_fits(found, day):
            continue
        for hour in hours:
            for fold in folds:
                for minute in minutes:
                    wall = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone, fold=fold)
                    moment = wall.astimezone(UTC)
                    if moment.astimezone(zone).replace(tzinfo=None) != wall.replace(tzinfo=None):
                        continue  # skipped by summer time
                    if fold and moment == wall.replace(fold=0).astimezone(UTC):
                        continue  # an hour that does not repeat: its second time is its first
                    if moment > after:
                        return moment
    raise CronError(NEVER)


def next_runs(text: str, after: datetime, zone: ZoneInfo, count: int = 5) -> list[datetime]:
    """The next `count` slots of a cron after `after`, in UTC; CronError as parse and next_after."""
    found = parse(text)
    runs = []
    for _ in range(count):
        after = next_after(found, after, zone)
        runs.append(after)
    return runs
