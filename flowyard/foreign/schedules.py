# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a clock starts, from n8n, as Flowyard's Schedule: its Schedule Trigger (plan 79), and the older Cron and Interval
(plan 89). The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

from typing import Any

from ..nodes.values import as_dict, as_list
from .expressions import by_expression
from .made import Made, Mapper, Said

DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
MOST = {"minutes": 1440, "hours": 168}  # what Schedule takes (definitions.BAD_EVERY)
# what the item of its start holds there: when it is, and the same in words and in numbers
NAMES = {"timestamp": "fired_at", **dict.fromkeys((
    "Readable date", "Readable time", "Day of week", "Year", "Month", "Day of month", "Hour", "Minute", "Second", "Timezone"))}


def _first_time(p: dict[str, Any], setting: str, name: str, said: Said) -> dict[str, Any] | None:
    """The first of a node's times, if it has any: a start has one here, more of them are said."""
    times = [one for one in as_list(as_dict(p.get(setting)).get(name)) if isinstance(one, dict)]
    if len(times) > 1:
        said.dropped.append(setting)
    return times[0] if times else None


def _start(**params: Any) -> Made:
    return Made("scheduleTrigger", params, inputs=(), names=NAMES)


def _daily(hour: int, minute: int) -> Made:
    return _start(mode="at", at=f"{hour:02}:{minute:02}", days="every_day")


def _every(count: Any, unit: Any, usual: int, said: Said) -> Made | None:
    """`usual`: how many it is when the file does not say. A minute is the least here; None for more than there is."""
    if by_expression(count):  # nobody knows how often
        return None
    count = said.whole(count, 1, 10**9, usual, "interval")
    if unit == "seconds":
        if count % 60:
            said.dropped.append(f"interval: {count} s")
        count, unit = max(1, round(count / 60)), "minutes"
    unit = "hours" if unit == "hours" else "minutes"
    if unit == "minutes" and count > MOST[unit] and not count % 60:
        count, unit = count // 60, "hours"
    return _start(mode="every", every=count, unit=unit) if count <= MOST[unit] else None


def _by_cron(cron: str) -> Made:
    return _start(mode="cron", cron=cron)


def _typed_cron(cron: Any, said: Said) -> str:
    """A typed cron expression as it is here: n8n's may start with the seconds, and has "?" for any day."""
    parts = ["*" if part == "?" else part for part in str(cron or "").split()]
    if len(parts) == 6 and not parts.pop(0).isdigit():  # more often than once a minute, the least here
        said.dropped.append(f"cronExpression: {cron}")
    return " ".join(parts)


def _schedule(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    one = _first_time(p, "rule", "interval", said)
    if one is None:
        return None
    kind = one.get("field", "days")
    hour, minute = _time(one, "triggerAtHour", "triggerAtMinute", 0, said)
    if kind in ("seconds", "minutes", "hours"):
        if kind == "hours" and minute:
            said.dropped.append("triggerAtMinute")
        return _every(one.get(f"{kind}Interval"), kind, {"seconds": 30, "minutes": 5, "hours": 1}[kind], said)
    if kind == "days":
        days = said.whole(one.get("daysInterval"), 1, 31, 1, "daysInterval")
        return _daily(hour, minute) if days == 1 else _by_cron(f"{minute} {hour} */{days} * *")
    if kind == "weeks":
        chosen = [DAYS[said.whole(day, 0, 6, 0, "triggerAtDay")] for day in as_list(one.get("triggerAtDay"))] or ["sun"]
        if one.get("weeksInterval", 1) != 1:
            said.dropped.append("weeksInterval")
        return _by_cron(f"{minute} {hour} * * {','.join(dict.fromkeys(chosen))}")
    if kind == "months":
        months = said.whole(one.get("monthsInterval"), 1, 12, 1, "monthsInterval")
        day = said.whole(one.get("triggerAtDayOfMonth"), 1, 31, 1, "triggerAtDayOfMonth")
        return _by_cron(f"{minute} {hour} {day} {'*' if months == 1 else f'*/{months}'} *")
    if kind == "cronExpression":
        return _by_cron(_typed_cron(one.get("expression"), said))
    return None


def _time(one: dict[str, Any], hour: str, minute: str, usual: int, said: Said) -> tuple[int, int]:
    return said.whole(one.get(hour), 0, 23, usual, hour), said.whole(one.get(minute), 0, 59, 0, minute)


def _cron(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    one = _first_time(p, "triggerTimes", "item", said)
    if one is None:
        return None
    mode = one.get("mode", "everyDay")
    hour, minute = _time(one, "hour", "minute", 14, said)
    if mode == "everyDay":
        return _daily(hour, minute)
    if mode == "everyMinute":
        return _every(1, "minutes", 1, said)
    if mode == "everyX":
        return _every(one.get("value"), one.get("unit", "hours"), 2, said)
    cron = {"everyHour": f"{minute} * * * *", "everyWeek": f"{minute} {hour} * * {one.get('weekday', '1')}",
            "everyMonth": f"{minute} {hour} {said.whole(one.get('dayOfMonth'), 1, 31, 1, 'dayOfMonth')} * *",
            "custom": _typed_cron(one.get("cronExpression"), said)}.get(mode)
    return _by_cron(cron) if cron else None


def _interval(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    return _every(p.get("interval"), p.get("unit", "seconds"), 1, said)


MAPPERS: dict[str, Mapper] = {"scheduleTrigger": _schedule, "cron": _cron, "interval": _interval}
