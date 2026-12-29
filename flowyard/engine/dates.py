# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dates in data, for the step Date and time and for expressions (changes.py): read as they come, written in a pattern of YYYY MM DD HH
mm ss."""
from __future__ import annotations

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..i18n_keys import N_
from . import StepFailed
from .explained import begun
from .numbers import number
from .plain import finalize

NO_DATE = N_("“{value}” is no date.")
NO_ZONE = N_("The time zone “{zone}” is unknown.")
TWICE = N_("The pattern “{pattern}” names a part of the date twice.")
MOST = 1000  # letters of a text that may be a date
# Flowyard's own tokens of a pattern, as strftime's directives; the editor shows a pattern the same way (datePattern.js)
TOKENS = {"YYYY": "%Y", "MM": "%m", "DD": "%d", "HH": "%H", "mm": "%M", "ss": "%S", "%": "%%"}
TOKEN = re.compile("|".join(TOKENS))
DAY = re.compile(r"[0-9]{8}")


def zone_of(name: Any) -> Any:
    try:
        return ZoneInfo(str(name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise StepFailed(NO_ZONE, zone=begun(name, 80)) from None


def _directives(pattern: str) -> str:
    return TOKEN.sub(lambda found: TOKENS[found[0]], pattern)


def read(value: Any, zone: Any, pattern: str = "") -> datetime:
    """A date of a value: ISO text (20261224 too), a pattern's text, the date of a mail or a feed ("Sun, 27 Dec 2026 23:30:00
    GMT"), or a number of seconds or milliseconds since 1970; a date without its zone is in `zone`."""
    said = str(finalize(value)).strip()
    if any(pattern.count(token) > 1 for token in TOKENS if token != "%"):
        raise StepFailed(TWICE, pattern=pattern)
    try:
        if len(said) > MOST:
            raise ValueError
        since = None if pattern or DAY.fullmatch(said) and _is_day(said) else number(value)
        if since is not None:
            found = datetime.fromtimestamp(since / 1000 if abs(since) > 1e11 else since, UTC)
        else:
            found = datetime.strptime(said, _directives(pattern)) if pattern else _as_mail_writes(said)
    except (OverflowError, OSError, ValueError):
        raise StepFailed(NO_DATE, value=said) from None
    return found.replace(tzinfo=zone) if found.tzinfo is None else found


def _as_mail_writes(said: str) -> datetime:
    try:
        return datetime.fromisoformat(said)
    except ValueError:
        found = parsedate_to_datetime(said)
        if found.tzinfo is None and re.search(r":[0-9]{2}\s+[A-Za-z]+$", said):  # a zone nobody knows, or p.m.: hours apart
            raise
        return found.replace(tzinfo=UTC) if said.endswith("-0000") else found  # its way of UTC (RFC 2822)


def _is_day(digits: str) -> bool:
    """Whether eight digits are a day, as YYYYMMDD writes one; as seconds they would be a moment of 1970 to 1973."""
    try:
        return bool(datetime.fromisoformat(digits))
    except ValueError:
        return False


def written(moment: datetime, pattern: str) -> str:
    """The moment in the pattern, or as ISO text when it is empty."""
    return moment.strftime(_directives(pattern)) if pattern else moment.isoformat(timespec="seconds")
