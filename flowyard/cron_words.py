# SPDX-License-Identifier: AGPL-3.0-or-later
"""A cron said in one sentence of the reader's language (plan 63; the owner, 8. 12.: under the cron, the rule in
words). Flowyard's own wording, built from the reading the scheduler uses (flowyard/cron.py) and only from keys of
the dictionaries, so a language needs no code of its own.

The sentence is the time, then the days, then the months. The time is a short list of times when minutes and hours
are both restricted and give at most six; otherwise a part for the minutes and one for the hours. Time and days are
joined by a template chosen by the kind of the day part, so each language sets its own punctuation. A key of a time
or of a minute has a second variant for the numbers before which Czech says "ve" (ve 2:30, ve 20. minutu)."""
from __future__ import annotations

from . import i18n
from .cron import Cron
from .i18n_keys import N_, Nn_

MAX_TIMES = 6
VE = frozenset({2, 3, 4, 12, 13, 14, *range(20, 50)})  # numbers whose Czech words begin with "dv", "tr" or "ct"

AT_TIMES = (N_("at {times}"), N_("at {times}#before 2, 3, 4, 12-14, 20-49"))
AT_MINUTE = (N_("at minute {minute}"), N_("at minute {minute}#before 2, 3, 4, 12-14, 20-49"))
AT_MINUTES = N_("at minutes {list}")
EVERY_MINUTE = N_("every minute")
EVERY_MINUTES = Nn_("every {count} minutes")
OF_EVERY_HOUR = N_("{minutes} of every hour")
FROM_TO = N_("{minutes} from {first} to {last}")
EVERY_HOURS = Nn_("{minutes} every {count} hours")
DURING_HOURS = N_("{minutes} during the hours {list}")

ON_DAY = N_("on day {day} of the month")
ON_DAYS = N_("on days {list} of the month")
WEEKDAYS_LIST = N_("{days}#several days of the week")
EITHER = N_("{days} or {weekdays}")
EVERY_DAY = N_("{time} every day")
ONE_WEEKDAY = N_("{time} {days}#one day of the week")
SEVERAL_WEEKDAYS = N_("{time}, {days}#several days of the week")
MONTH_DAYS = N_("{time} {days}#days of the month")
BOTH = N_("{time} {days}#days of the month or of the week")
IN_MONTHS = N_("in {months}#several months")
WITH_MONTHS = N_("{sentence}, {months}")
AND = N_("{list} and {last}")
TO = N_("{first} to {last}#names")

ON_WEEKDAY = (N_("on Monday#one day"), N_("on Tuesday#one day"), N_("on Wednesday#one day"),
              N_("on Thursday#one day"), N_("on Friday#one day"), N_("on Saturday#one day"), N_("on Sunday#one day"))
WEEKDAY_NAMES = (N_("Monday#in a sentence"), N_("Tuesday#in a sentence"), N_("Wednesday#in a sentence"),
                 N_("Thursday#in a sentence"), N_("Friday#in a sentence"), N_("Saturday#in a sentence"),
                 N_("Sunday#in a sentence"))
IN_MONTH = (N_("in January#one month"), N_("in February#one month"), N_("in March#one month"),
            N_("in April#one month"), N_("in May#one month"), N_("in June#one month"), N_("in July#one month"),
            N_("in August#one month"), N_("in September#one month"), N_("in October#one month"),
            N_("in November#one month"), N_("in December#one month"))
MONTH_NAMES = (N_("January#in a sentence"), N_("February#in a sentence"), N_("March#in a sentence"),
               N_("April#in a sentence"), N_("May#in a sentence"), N_("June#in a sentence"), N_("July#in a sentence"),
               N_("August#in a sentence"), N_("September#in a sentence"), N_("October#in a sentence"),
               N_("November#in a sentence"), N_("December#in a sentence"))


def _runs(values: list[int]) -> list[list[int]]:
    """Sorted values in runs of consecutive numbers."""
    runs: list[list[int]] = []
    for value in values:
        if runs and value == runs[-1][-1] + 1:
            runs[-1].append(value)
        else:
            runs.append([value])
    return runs


def _joined(items: list[str], language: str | None) -> str:
    if len(items) == 1:
        return items[0]
    return i18n.translate_with(AND, language, list=", ".join(items[:-1]), last=items[-1])


def _numbers(values: list[int], language: str | None) -> str:
    """1–5 and 15: runs of three or more as a range."""
    items: list[str] = []
    for run in _runs(values):
        if len(run) >= 3:
            items.append(f"{run[0]}–{run[-1]}")
        else:
            items += [str(value) for value in run]
    return _joined(items, language)


def _names(values: list[int], names: tuple[str, ...], language: str | None) -> str:
    """Monday to Friday, Saturday and Sunday: runs of three or more as a range of names."""
    items: list[str] = []
    for run in _runs(values):
        if len(run) >= 3:
            items.append(i18n.translate_with(TO, language, first=i18n.translate(names[run[0]], language),
                                             last=i18n.translate(names[run[-1]], language)))
        else:
            items += [i18n.translate(names[value], language) for value in run]
    return _joined(items, language)


def _step(values: list[int], size: int) -> int:
    """N when the values are every Nth from 0 and N divides `size` (1 when they are all), else 0: */7 of the minutes
    is no rhythm, :56 is followed by :00 (review of plan 63)."""
    if len(values) < 2 or values[0] != 0:
        return 0
    step = values[1]
    return step if size % step == 0 and values == list(range(0, size, step)) else 0


def _variant(keys: tuple[str, str], number: int) -> str:
    return keys[1] if number in VE else keys[0]


def _time(found: Cron, language: str | None) -> tuple[str, bool]:
    """The time part, and whether it is a list of times."""
    minutes, hours = sorted(found.minutes), sorted(found.hours)
    if len(minutes) < 60 and len(hours) < 24 and len(minutes) * len(hours) <= MAX_TIMES:
        times = [f"{hour}:{minute:02d}" for hour in hours for minute in minutes]
        return i18n.translate_with(_variant(AT_TIMES, hours[0]), language, times=_joined(times, language)), True
    minute_step = _step(minutes, 60)
    if len(minutes) == 60:
        said = i18n.translate(EVERY_MINUTE, language)
    elif minute_step:
        said = i18n.translate_plural(EVERY_MINUTES, minute_step, language)
    elif len(minutes) == 1:
        said = i18n.translate_with(_variant(AT_MINUTE, minutes[0]), language, minute=minutes[0])
    else:
        said = i18n.translate_with(AT_MINUTES, language, list=_numbers(minutes, language))
    if len(hours) == 24:
        if len(minutes) == 60 or minute_step:  # every minute or every N minutes needs no "of every hour"
            return said, False
        return i18n.translate_with(OF_EVERY_HOUR, language, minutes=said), False
    if len(_runs(hours)) == 1:
        return i18n.translate_with(FROM_TO, language, minutes=said, first=f"{hours[0]}:{minutes[0]:02d}",
                                   last=f"{hours[-1]}:{minutes[-1]:02d}"), False
    hour_step = _step(hours, 24)
    if hour_step and len(minutes) == 1:  # every minute of every other hour is not "every 2 hours"
        return i18n.translate_plural(EVERY_HOURS, hour_step, language, minutes=said), False
    return i18n.translate_with(DURING_HOURS, language, minutes=said, list=_numbers(hours, language)), False


def _weekdays(found: Cron, language: str | None) -> tuple[str, bool]:
    """The days of the week, and whether there is one only."""
    days = sorted(found.weekdays)
    if len(days) == 1:
        return i18n.translate(ON_WEEKDAY[days[0]], language), True
    return i18n.translate_with(WEEKDAYS_LIST, language, days=_names(days, WEEKDAY_NAMES, language)), False


def _month_days(found: Cron, language: str | None) -> str:
    days = sorted(found.days)
    if len(days) == 1:
        return i18n.translate_with(ON_DAY, language, day=days[0])
    return i18n.translate_with(ON_DAYS, language, list=_numbers(days, language))


def _months(found: Cron, language: str | None) -> str:
    months = sorted(found.months)
    if len(months) == 1:
        return i18n.translate(IN_MONTH[months[0] - 1], language)
    names = _names([month - 1 for month in months], MONTH_NAMES, language)
    return i18n.translate_with(IN_MONTHS, language, months=names)


def describe(found: Cron, language: str | None = None) -> str:
    """One sentence that says when the cron runs, its first letter a capital, a full stop at the end."""
    time, listed = _time(found, language)
    if found.days_restricted and found.weekdays_restricted:
        either = i18n.translate_with(EITHER, language, days=_month_days(found, language),
                                     weekdays=_weekdays(found, language)[0])
        sentence = i18n.translate_with(BOTH, language, time=time, days=either)
    elif found.days_restricted:
        sentence = i18n.translate_with(MONTH_DAYS, language, time=time, days=_month_days(found, language))
    elif found.weekdays_restricted:
        days, one = _weekdays(found, language)
        sentence = i18n.translate_with(ONE_WEEKDAY if one else SEVERAL_WEEKDAYS, language, time=time, days=days)
    else:
        sentence = i18n.translate_with(EVERY_DAY, language, time=time) if listed else time
    if len(found.months) < 12:
        sentence = i18n.translate_with(WITH_MONTHS, language, sentence=sentence, months=_months(found, language))
    return sentence[:1].upper() + sentence[1:] + "."
