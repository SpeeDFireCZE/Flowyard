# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of data (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md; plan 19): Sort,
Limit, Remove duplicates, Rename fields (Task 4); Split out, Aggregate, Summarize (Task 5); Date and
time, Cryptography (Task 6). Designed for Flowyard (clean room): the kinds of steps are concepts."""
from __future__ import annotations

import base64
import binascii
import calendar
import copy
import hashlib
import hmac
import re
import secrets
import string
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from ..engine import StepFailed
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .values import MISSING, Reader, amounts, at, last_key, names, nothing, number, order, pairs, put, take, text, written

MAX_ITEMS = 100_000
BAD_COUNT = N_("Keep 1 to 100 000 items.")
DIRECTIONS = ["asc", "desc"]
DIRECTION_LABELS = {"asc": N_("Ascending"), "desc": N_("Descending")}
NO_ITEM_HAS = N_("No item has the field “{field}”.")


def data_of(one: dict[str, Any]) -> dict[str, Any]:
    return one.get("json", {})


def with_fields(item: dict[str, Any], *fields: Iterable[Any]) -> dict[str, Any]:
    """The item with the `fields`, (name, value) each, in its data; the item itself, which other steps read, stays as it
    was."""
    data = copy.deepcopy(data_of(item))
    for name, value in fields:
        put(data, name, value)
    return {**item, "json": data}


def tell_unknown(ctx: StepContext, fields: Iterable[str]) -> list[str]:
    """The fields a step names that no item has, a typing error mostly: said in the step's console."""
    unknown = [field for field in fields if ctx.items and all(at(one, field) is MISSING for one in ctx.items_data)]
    for field in unknown:
        ctx.say(NO_ITEM_HAS, field=field)
    return unknown


# -- Task 4 -------------------------------------------------------------------------------------------------
class Sort(NodeType):
    """Sorts the items by its rows of fields (plan 66: up to ten, the first row first); an item without the field goes
    last either way."""
    type = "sort"
    type_version = 2  # version 1 had three fixed pairs field1/direction1… (step_versions.py)
    label = N_("Sort")
    description = N_("Puts the items in the order of their fields.")
    group = "data"
    params = [
        {"name": "order", "label": N_("Sort by"), "kind": "rows", "max": 10, "required": True, "required_column": "field",
         "default": [{"field": "", "direction": "asc"}],
         "hint": N_("A dot for depth, e.g. customer.name; the first row first."),
         "columns": [{"name": "field", "label": N_("Field"), "kind": "text", "from_input": "field"},
                     {"name": "direction", "label": N_("Order#of a sort"), "kind": "choice", "choices": DIRECTIONS,
                      "choice_labels": DIRECTION_LABELS, "default": "asc"}]},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        items = list(ctx.items)
        rows = [(str(row.get("field") or "").strip(), row.get("direction") == "desc")
                for row in ctx.param("order", 0) or [] if isinstance(row, dict)]
        rows = [(field, descending) for field, descending in rows if field]
        tell_unknown(ctx, (field for field, _descending in rows))
        for field, descending in reversed(rows):  # the last key first: stable sorts keep the earlier keys' order
            found = [(at(data_of(one), field), one) for one in items]
            there, read = [pair for pair in found if not nothing(pair[0])], amounts(value for value, _one in found)
            there.sort(key=lambda pair: order(pair[0], read), reverse=descending)
            items = [one for _value, one in there] + [one for value, one in found if nothing(value)]
        return {"main": items}


class Limit(NodeType):
    """Keeps the first or the last N items."""
    type = "limit"
    label = N_("Limit")
    description = N_("Keeps the first or the last items.")
    group = "data"
    params = [
        {"name": "count", "label": N_("How many"), "kind": "number", "default": 10, "required": True},
        {"name": "keep", "label": N_("Keep"), "kind": "choice", "choices": ["first", "last"],
         "choice_labels": {"first": N_("The first"), "last": N_("The last")}, "default": "first"},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        count = number(ctx.param("count", 0))
        if count is None or count != int(count) or not 1 <= count <= MAX_ITEMS:
            raise StepFailed(BAD_COUNT)
        count = int(count)
        return {"main": list(ctx.items[-count:] if ctx.param("keep", 0) == "last" else ctx.items[:count])}


NO_FIELDS = N_("Name the fields.")
FIELDS = {"name": "fields", "from_input": "field", "several": True, "label": N_("Fields"), "kind": "text", "default": "",
          "required": True, "hint": N_("Separated by commas, a dot for depth, e.g. email, customer.id.")}


def named(ctx: StepContext) -> list[str]:
    fields = names(ctx.param("fields", 0))
    if not fields:
        raise StepFailed(NO_FIELDS)
    return fields


def values_of(data: dict[str, Any], fields: list[str]) -> list[Any]:
    """The values of the fields, null for one that is not there."""
    return [None if value is MISSING else value for value in (at(data, field) for field in fields)]


class RemoveDuplicates(NodeType):
    """Keeps the first of the items equal in all their fields, or in the fields named."""
    type = "removeDuplicates"
    label = N_("Remove duplicates")
    description = N_("Keeps the first of the items that are the same.")
    group = "data"
    params = [
        {"name": "compare", "label": N_("Compare"), "kind": "choice", "choices": ["all", "fields"],
         "choice_labels": {"all": N_("All fields"), "fields": N_("The fields named")}, "default": "all"},
        {**FIELDS, "shown_when": {"compare": ["fields"]}},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        fields = named(ctx) if ctx.param("compare", 0) == "fields" else None
        unknown = tell_unknown(ctx, fields or [])  # none has a phone today: they are told apart by the other fields
        if fields and len(unknown) == len(fields) and len(ctx.items) > 1:  # all of them would be one
            raise StepFailed(NO_ITEM_HAS, field=unknown[0])
        seen, kept = set(), []
        for one in ctx.items:
            data = data_of(one)
            key = written(data if fields is None else values_of(data, fields))
            if key not in seen:
                seen.add(key)
                kept.append(one)
        return {"main": kept}


class RenameKeys(NodeType):
    """Renames fields: pairs of the old name and the new one, a dot for depth; all at once, so two may change places."""
    type = "renameKeys"
    label = N_("Rename fields")
    description = N_("Gives fields new names.")
    group = "data"
    params = [{"name": "pairs", "label": N_("Old name → new name"), "kind": "pairs", "default": [], "required": True}]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        data = copy.deepcopy(data_of(item))
        taken = [(new.strip(), take(data, old)) for old, new in pairs(ctx.param("pairs", index)) if new.strip()]
        for new, value in taken:
            if value is not MISSING:
                put(data, new, value)
        return {"main": [{**item, "json": data}]}


# -- Task 5 -------------------------------------------------------------------------------------------------
NO_LIST = N_("The field “{field}” holds no list.")


class SplitOut(NodeType):
    """Makes an item of each element of the list in a field: an object's fields, or the element under
    the field's name; the item's other fields kept or not."""
    type = "splitOut"
    label = N_("Split out")
    description = N_("Makes an item of each element of a list.")
    group = "data"
    params = [
        {"name": "field", "from_input": "list",
         "label": N_("Field with the list"), "kind": "text", "default": "", "required": True,
         "hint": N_("A dot for depth, e.g. order.lines.")},
        {"name": "keep_other", "label": N_("Keep other fields"), "kind": "switch", "default": True},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        field, data = ctx.text("field", index), data_of(item)
        found = at(data, field) if field else MISSING
        if not isinstance(found, list):
            raise StepFailed(NO_LIST, field=field)
        kept, rest = ctx.param("keep_other", index), {}
        if kept:
            rest = copy.deepcopy(data)
            take(rest, field)
        files = {"binary": item["binary"]} if kept and item.get("binary") else {}
        name = last_key(data, field)
        # one at a time, as the walk counts them: a list of 100 000 beside 10 000 fields filled the memory
        return {"main": ({"json": {**rest, **(element if isinstance(element, dict) else {name: element})}, **files}
                         for element in found)}


class Aggregate(NodeType):
    """Puts all items into one: the whole items as a list under a name, or the values of fields named
    as lists, each under its field's name. The items' files are left out."""
    type = "aggregate"
    label = N_("Aggregate")
    description = N_("Puts all items into one item.")
    group = "data"
    params = [
        {"name": "mode", "label": N_("Put together"), "kind": "choice", "choices": ["items", "fields"],
         "choice_labels": {"items": N_("Whole items as a list"), "fields": N_("Values of the fields named")},
         "default": "items"},
        {"name": "name", "label": N_("Name of the list"), "kind": "text", "default": "items",
         "shown_when": {"mode": ["items"]}},
        {**FIELDS, "shown_when": {"mode": ["fields"]}},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        if ctx.param("mode", 0) == "fields":
            fields = named(ctx)
            tell_unknown(ctx, fields)
            return {"main": [{"json": {field: [value for value in (at(one, field) for one in ctx.items_data)
                                               if value is not MISSING] for field in fields}}]}  # a.id and b.id stay apart
        return {"main": [{"json": {str(ctx.param("name", 0) or "items"): ctx.items_data}}]}


OPERATIONS = ["count", "sum", "average", "min", "max", "join"]
OPERATION_LABELS = {"count": N_("Count"), "sum": N_("Sum"), "average": N_("Average"), "min": N_("Minimum"),
                    "max": N_("Maximum"), "join": N_("Join texts")}


WITH_COMMA = re.compile(r"\s*[-+]?\d[\d\s.]*(?:,\d+)+(?:\.\d+)?\s*")  # "1,250" is more than "900", and by its letters less
NOT_A_NUMBER = N_("“{value}” in the field “{field}” is no number.")
LEFT_OUT = N_("“{value}” in the field “{field}” is no number: it was left out, and so was whatever else is none.")
TOO_LARGE = N_("The numbers in the field “{field}” are too large.")


def _numbers(field: str, values: list[Any], left_out: dict[str, str], read: Reader) -> list[int | float]:
    """The numbers among the values. One that cannot be read, "1,250" or "10 EUR", fails the step, as a comparison does: it
    was left out of a sum without a word (audit of 24. 12. 2026). A cell with a dash or "N/A" holds none: it is left out, and
    `left_out` has the first of a field."""
    found = []
    for value in values:
        if (one := read(value)) is not None:
            found.append(one)
        elif any(sign.isdigit() for sign in text(value)):
            raise StepFailed(NOT_A_NUMBER, value=text(value)[:100], field=field)
        elif text(value).strip():
            left_out.setdefault(field, text(value)[:100])
    return found


def _summed(operation: str, field: str, values: list[Any], left_out: dict[str, str], read: Reader) -> Any:
    """What the calculation gives for the values that are there. The least and the greatest of texts, such as dates, are by
    their letters; "1,250" is a number, though nobody can tell which."""
    values = [value for value in values if not nothing(value)]
    if operation == "join":
        return ", ".join(text(value) for value in values)
    if values and operation in ("min", "max") and not any(read(value) is not None or WITH_COMMA.fullmatch(text(value)) for value in values):
        return (min if operation == "min" else max)(values, key=order)
    numbers = _numbers(field, values, left_out, read)
    if not numbers:
        return 0 if operation == "sum" else None
    try:
        found = {"sum": sum, "min": min, "max": max, "average": lambda given: sum(given) / len(given)}[operation](numbers)
    except OverflowError:  # whole numbers of hundreds of digits beside one with a decimal point
        raise StepFailed(TOO_LARGE, field=field) from None
    return int(found) if isinstance(found, float) and found.is_integer() and abs(found) < 2**53 else found


class Summarize(NodeType):
    """Groups the items by fields and gives one item for each group: the group's values and its sums (plan 66: rows, up
    to ten: count, sum, average, minimum, maximum, or the joined texts of a field)."""
    type = "summarize"
    type_version = 2  # version 1 had three fixed pairs operation1/field1… (step_versions.py)
    label = N_("Summarize")
    description = N_("Counts and sums the items by groups.")
    group = "data"
    params = [
        {"name": "group_by", "from_input": "field", "several": True,
         "label": N_("Group by"), "kind": "text", "default": "",
         "hint": N_("Fields separated by commas; empty: all items are one group.")},
        {"name": "sums", "label": N_("Calculations"), "kind": "rows", "max": 10,
         "default": [{"operation": "count", "field": ""}],
         "columns": [{"name": "operation", "label": N_("Calculation"), "kind": "choice", "choices": OPERATIONS,
                      "choice_labels": OPERATION_LABELS, "default": "count"},
                     {"name": "field", "label": N_("Of the field"), "kind": "text", "from_input": "field"}]},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        by = names(ctx.param("group_by", 0))
        sums = [(row.get("operation"), str(row.get("field") or "").strip()) for row in ctx.param("sums", 0) or []
                if isinstance(row, dict)]
        sums = [(operation, field) for operation, field in sums if operation in OPERATIONS and (field or operation == "count")]
        tell_unknown(ctx, dict.fromkeys([*by, *(field for _operation, field in sums if field)]))
        groups: dict[str, tuple[list[Any], list[dict[str, Any]]]] = {}
        left_out: dict[str, str] = {}
        for one in ctx.items:
            values = values_of(data_of(one), by)
            groups.setdefault(written(values), (values, []))[1].append(data_of(one))
        made = []
        readers = {field: amounts(at(data_of(one), field) for one in ctx.items) for operation, field in sums if operation not in ("count", "join")}
        for values, members in groups.values():
            result = dict(zip(by, values, strict=True))  # by the whole name: a.id and b.id stay apart
            for operation, field in sums:
                found = [value for value in (at(one, field) for one in members) if value is not MISSING] if field else members
                result[f"{operation}_{field}" if field else operation] = \
                    len(found) if operation == "count" else _summed(operation, field, found, left_out, readers.get(field, number))
            made.append({"json": result})
        for field, value in left_out.items():
            ctx.say(LEFT_OUT, value=value, field=field)
        return {"main": made}


# -- Task 6 -------------------------------------------------------------------------------------------------
NO_DATE = N_("“{value}” is no date.")
OUT_OF_RANGE = N_("The date would be out of range.")
WHOLE_MONTHS = N_("Only whole months are added; {amount} is no number of them.")
NO_ZONE = N_("The time zone “{zone}” is unknown.")
UNITS = ["seconds", "minutes", "hours", "days", "weeks", "months", "years"]
UNIT_LABELS = {"seconds": N_("Seconds"), "minutes": N_("Minutes"), "hours": N_("Hours"), "days": N_("Days"),
               "weeks": N_("Weeks"), "months": N_("Months"), "years": N_("Years")}
SECONDS_OF = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400, "weeks": 604800}
# Offered to pick (plan 64): every zone the server knows, UTC first; the common patterns
ZONES = ["UTC", *sorted(available_timezones() - {"UTC"})]
PATTERNS = ["DD.MM.YYYY", "DD.MM.YYYY HH:mm", "DD.MM.YYYY HH:mm:ss", "YYYY-MM-DD", "YYYY-MM-DD HH:mm:ss",
            "MM/DD/YYYY", "DD/MM/YYYY", "HH:mm", "HH:mm:ss", "YYYYMMDD"]
# Flowyard's own tokens of a pattern, as strftime's directives; the editor shows a pattern the same way (datePattern.js)
TOKENS = {"YYYY": "%Y", "MM": "%m", "DD": "%d", "HH": "%H", "mm": "%M", "ss": "%S", "%": "%%"}
TOKEN = re.compile("|".join(TOKENS))
DAY = re.compile(r"[0-9]{8}")


def _zone(name: Any) -> Any:
    try:
        return ZoneInfo(str(name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise StepFailed(NO_ZONE, zone=str(name)[:80]) from None


def _directives(pattern: str) -> str:
    return TOKEN.sub(lambda found: TOKENS[found[0]], pattern)


def _date(value: Any, zone: Any, pattern: str = "") -> datetime:
    """A date of a value: ISO text (20261224 too), a pattern's text, the date of a mail or a feed ("Sun, 27 Dec 2026 23:30:00
    GMT"), or a number of seconds or milliseconds since 1970; a date without its zone is in `zone`."""
    said = text(value).strip()
    try:
        since = None if pattern or DAY.fullmatch(said) and _is_day(said) else number(value)
        if since is not None:
            found = datetime.fromtimestamp(since / 1000 if abs(since) > 1e11 else since, UTC)
        else:
            found = datetime.strptime(said, _directives(pattern)) if pattern else _written_date(said)
    except (OverflowError, OSError, ValueError):
        raise StepFailed(NO_DATE, value=said) from None
    return found.replace(tzinfo=zone) if found.tzinfo is None else found


def _written_date(said: str) -> datetime:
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


def _plus_months(moment: datetime, months: int) -> datetime:
    year, month = divmod(moment.month - 1 + months, 12)
    year, month = moment.year + year, month + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


def _added(moment: datetime, amount: float, unit: str, zone: Any) -> datetime:
    """`amount` units later: seconds, minutes and hours of real time, across a change of summer time (review of plan 19,
    I6); days and weeks on the clock of the zone, months and years by its calendar."""
    if unit in ("months", "years"):
        months = amount * (12 if unit == "years" else 1)
        if months != int(months):
            raise StepFailed(WHOLE_MONTHS, amount=text(round(months, 4)))
        return _plus_months(moment.astimezone(zone), int(months))
    if unit in ("seconds", "minutes", "hours"):
        return moment.astimezone(UTC) + timedelta(seconds=amount * SECONDS_OF[unit])
    local = moment.astimezone(zone).replace(tzinfo=None)
    return (local + timedelta(seconds=amount * SECONDS_OF[unit])).replace(tzinfo=zone)


def _between(first: datetime, second: datetime, unit: str, zone: Any) -> float:
    """How many units later the second is, as _added counts them: from 1 January to the next one is a year. A part of a
    month is the part of that very month."""
    if unit in ("seconds", "minutes", "hours"):
        return (second.astimezone(UTC) - first.astimezone(UTC)).total_seconds() / SECONDS_OF[unit]
    first, second = (one.astimezone(zone).replace(tzinfo=None) for one in (first, second))
    if unit not in ("months", "years"):
        return (second - first).total_seconds() / SECONDS_OF[unit]
    way = 1 if second >= first else -1
    whole = abs((second.year - first.year) * 12 + second.month - first.month)
    while whole and (_plus_months(first, way * whole) - second) * way > timedelta(0):
        whole -= 1
    here, next_ = _plus_months(first, way * whole), _plus_months(first, way * (whole + 1))
    return way * (whole + (second - here) / (next_ - here)) / (12 if unit == "years" else 1)


class DateTime(NodeType):
    """Dates and times: now, format, add or subtract, the difference of two dates, read a text; in a
    time zone; the result into a field. Patterns use YYYY MM DD HH mm ss."""
    type = "dateTime"
    label = N_("Date and time")
    description = N_("Works with dates and times.")
    group = "data"
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice",
         "choices": ["now", "format", "add", "subtract", "difference", "parse"],
         "choice_labels": {"now": N_("Now"), "format": N_("Format"), "add": N_("Add"), "subtract": N_("Subtract"),
                           "difference": N_("Difference of two dates"), "parse": N_("Read a text")}, "default": "now"},
        {"name": "value", "label": N_("Date"), "kind": "text", "default": "",
         "shown_when": {"operation": ["format", "add", "subtract", "difference", "parse"]},
         "hint": N_("ISO text, a number of seconds since 1970, or (Read a text) a text in the pattern.")},
        {"name": "second", "label": N_("Second date"), "kind": "text", "default": "",
         "shown_when": {"operation": ["difference"]}},
        {"name": "amount", "label": N_("Amount"), "kind": "number", "default": 1,
         "shown_when": {"operation": ["add", "subtract"]}},
        {"name": "unit", "label": N_("Unit"), "kind": "choice", "choices": UNITS, "choice_labels": UNIT_LABELS,
         "default": "days", "shown_when": {"operation": ["add", "subtract", "difference"]}},
        {"name": "pattern", "label": N_("Pattern"), "kind": "text", "default": "",
         "shown_when": {"operation": ["now", "format", "add", "subtract", "parse"]},
         "hint": N_("YYYY MM DD HH mm ss, e.g. DD.MM.YYYY HH:mm; empty: ISO."), "suggestions": PATTERNS,
         "sample": "date_pattern"},  # the window writes now in it (plan 64)
        {"name": "zone", "label": N_("Time zone"), "kind": "text", "default": "UTC", "hint": N_("E.g. Europe/Prague."),
         "suggestions": ZONES},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "date"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, zone = ctx.param("operation", index), _zone(ctx.param("zone", index))
        pattern, unit = text(ctx.param("pattern", index)), ctx.param("unit", index)
        moment = ctx.run.clock() if operation == "now" else \
            _date(ctx.param("value", index), zone, pattern if operation == "parse" else "")
        try:
            if operation == "difference":
                result: Any = round(_between(moment, _date(ctx.param("second", index), zone), unit, zone), 4)
                result = int(result) if result.is_integer() else result
            else:
                if operation in ("add", "subtract"):
                    amount = number(ctx.param("amount", index)) or 0
                    moment = _added(moment, -amount if operation == "subtract" else amount, unit, zone)
                moment = moment.astimezone(zone)
                result = moment.strftime(_directives(pattern)) if pattern and operation != "parse" \
                    else moment.isoformat(timespec="seconds")
        except (OverflowError, ValueError):
            raise StepFailed(OUT_OF_RANGE) from None
        return {"main": [with_fields(item, (ctx.text("into", index, "date"), result))]}


NO_BASE64 = N_("This is no Base64.")
ALGORITHMS = ["md5", "sha1", "sha256", "sha512"]


class Crypto(NodeType):
    """Hashes (MD5, SHA-1, SHA-256, SHA-512), HMAC with a secret, a UUID, a random text, Base64; the
    result into a field, as hex or Base64."""
    type = "crypto"
    label = N_("Cryptography")
    description = N_("Hashes, signs, encodes and makes random values.")
    group = "data"
    credential_slots = [{"name": "secret", "label": N_("Secret credential"), "types": ["secret"], "optional": True,
                         "shown_when": {"operation": ["hmac"]}}]  # HMAC's own check says when it is needed
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice",
         "choices": ["hash", "hmac", "uuid", "random", "base64_encode", "base64_decode"],
         "choice_labels": {"hash": N_("Hash"), "hmac": N_("HMAC signature"), "uuid": N_("UUID"),
                           "random": N_("Random text"), "base64_encode": N_("Base64 encode"),
                           "base64_decode": N_("Base64 decode")}, "default": "hash"},
        {"name": "value", "label": N_("Value"), "kind": "text", "default": "",
         "shown_when": {"operation": ["hash", "hmac", "base64_encode", "base64_decode"]}},
        {"name": "algorithm", "label": N_("Algorithm"), "kind": "choice", "choices": ALGORITHMS, "default": "sha256",
         "shown_when": {"operation": ["hash", "hmac"]}},
        {"name": "secret", "label": N_("Secret"), "kind": "text", "default": "", "shown_when": {"operation": ["hmac"]},
         "hint": N_("For the HMAC signature, when no Secret credential is chosen. It is stored in the workflow: its versions and runs show it.")},
        {"name": "encoding", "label": N_("Written as"), "kind": "choice", "choices": ["hex", "base64"],
         "choice_labels": {"hex": N_("Hexadecimal"), "base64": N_("Base64")}, "default": "hex",
         "shown_when": {"operation": ["hash", "hmac"]}},
        {"name": "length", "label": N_("Length"), "kind": "number", "default": 32, "hint": N_("Of the random text, 1 to 1024."),
         "shown_when": {"operation": ["random"]}},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "result"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, value = ctx.param("operation", index), text(ctx.param("value", index))
        algorithm = ctx.param("algorithm", index) if ctx.param("algorithm", index) in ALGORITHMS else "sha256"
        if operation in ("hash", "hmac"):
            if operation == "hmac":  # a Secret credential (plan 21), else the old parameter; a hash asks for none
                secret = ctx.credential("secret")["secret"] if (ctx.node.get("credentials") or {}).get("secret") \
                    else str(ctx.param("secret", index) or "")
                digest = hmac.new(secret.encode(), value.encode(), algorithm).digest()
            else:
                digest = hashlib.new(algorithm, value.encode()).digest()
            result = base64.b64encode(digest).decode() if ctx.param("encoding", index) == "base64" else digest.hex()
        elif operation == "uuid":
            result = str(uuid.uuid4())
        elif operation == "random":
            length = int(min(max(number(ctx.param("length", index)) or 32, 1), 1024))
            result = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(length))
        elif operation == "base64_decode":
            try:
                result = base64.b64decode("".join(value.split()), validate=True).decode("utf-8", "replace")  # MIME's lines too
            except (binascii.Error, ValueError):
                raise StepFailed(NO_BASE64) from None
        else:
            result = base64.b64encode(value.encode()).decode()
        return {"main": [with_fields(item, (ctx.text("into", index, "result"), result))]}


STEPS: tuple[type[NodeType], ...] = (Sort, Limit, RemoveDuplicates, RenameKeys, SplitOut, Aggregate, Summarize,
                                     DateTime, Crypto)
