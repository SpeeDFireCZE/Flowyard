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
import json
import math
import secrets
import string
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from ..engine import StepFailed
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .steps import _number, _pairs, _set_path

_MISSING = object()
MAX_ITEMS = 100_000
BAD_COUNT = N_("Keep 1 to 100 000 items.")
DIRECTIONS = ["asc", "desc"]
DIRECTION_LABELS = {"asc": N_("Ascending"), "desc": N_("Descending")}


def at(data: Any, dotted: str) -> Any:
    """The value at a dotted path of an item's data, or _MISSING."""
    for part in dotted.split("."):
        if not isinstance(data, dict) or part not in data:
            return _MISSING
        data = data[part]
    return data


def _names(text: Any) -> list[str]:
    """Field names written as a list separated by commas."""
    return [name.strip() for name in str(text or "").split(",") if name.strip()]


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


# -- Task 4 -------------------------------------------------------------------------------------------------
def _empty(value: Any) -> bool:
    return value is _MISSING or value is None or value == ""


def _order_of(value: Any) -> tuple[int, Any]:
    """Numbers as numbers, then texts by their letters, then the rest as JSON; "NaN" or "inf" is a text
    (review of plan 19, I5: a name like Nan broke the order)."""
    number = _number(value)
    if number is not None and math.isfinite(number):
        return (0, number)
    if isinstance(value, str):
        return (1, value.casefold())
    return (2, _key(value))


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
        rows = [row for row in (ctx.param("order", 0) or []) if isinstance(row, dict)]
        for row in reversed(rows):  # the last key first: stable sorts keep the earlier keys' order
            field = str(row.get("field") or "").strip()
            if not field:
                continue
            descending = row.get("direction") == "desc"
            present = [one for one in items if not _empty(at(one.get("json", {}), field))]  # empties last (I5)
            absent = [one for one in items if _empty(at(one.get("json", {}), field))]
            present.sort(key=lambda one: _order_of(at(one.get("json", {}), field)), reverse=descending)
            items = present + absent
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
        count = _number(ctx.param("count", 0))
        if count is None or count != int(count) or not 1 <= count <= MAX_ITEMS:
            raise StepFailed(BAD_COUNT)
        count = int(count)
        return {"main": list(ctx.items[-count:] if ctx.param("keep", 0) == "last" else ctx.items[:count])}


class RemoveDuplicates(NodeType):
    """Keeps the first of the items equal in all their fields, or in the fields named."""
    type = "removeDuplicates"
    label = N_("Remove duplicates")
    description = N_("Keeps the first of the items that are the same.")
    group = "data"
    params = [
        {"name": "compare", "label": N_("Compare"), "kind": "choice", "choices": ["all", "fields"],
         "choice_labels": {"all": N_("All fields"), "fields": N_("The fields named")}, "default": "all"},
        {"name": "fields", "from_input": "field", "several": True, "label": N_("Fields"), "kind": "text", "default": "",
         "hint": N_("Separated by commas, a dot for depth, e.g. email, customer.id.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        names = _names(ctx.param("fields", 0)) if ctx.param("compare", 0) == "fields" else None
        seen, kept = set(), []
        for one in ctx.items:
            data = one.get("json", {})
            key = _key(data) if names is None else _key([at(data, name) if at(data, name) is not _MISSING else None
                                                           for name in names])
            if key not in seen:
                seen.add(key)
                kept.append(one)
        return {"main": kept}


class RenameKeys(NodeType):
    """Renames fields: pairs of the old name and the new one, a dot for depth."""
    type = "renameKeys"
    label = N_("Rename fields")
    description = N_("Gives fields new names.")
    group = "data"
    params = [{"name": "pairs", "label": N_("Old name → new name"), "kind": "pairs", "default": [], "required": True}]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        data = copy.deepcopy(item.get("json", {}))
        for old, new in _pairs(ctx.param("pairs", index)):
            parts = old.split(".")
            holder = at(data, ".".join(parts[:-1])) if len(parts) > 1 else data
            if not isinstance(holder, dict) or parts[-1] not in holder or not new.strip():
                continue
            _set_path(data, new.strip(), holder.pop(parts[-1]))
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
        {"name": "keep_other", "label": N_("Keep the other fields"), "kind": "switch", "default": True},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        field = str(ctx.param("field", index) or "").strip()
        data = item.get("json", {})
        found = at(data, field) if field else _MISSING
        if not isinstance(found, list):
            raise StepFailed(NO_LIST, field=field)
        rest = copy.deepcopy(data) if ctx.param("keep_other", index) else {}
        if rest:
            parts = field.split(".")
            holder = at(rest, ".".join(parts[:-1])) if len(parts) > 1 else rest
            if isinstance(holder, dict):
                holder.pop(parts[-1], None)
        name = field.split(".")[-1]
        made = []
        for element in found:
            one = {**rest, **element} if isinstance(element, dict) else {**rest, name: element}
            made.append({"json": one, **({"binary": item["binary"]} if rest and item.get("binary") else {})})
        return {"main": made}


class Aggregate(NodeType):
    """Puts all items into one: the whole items as a list under a name, or the values of fields named
    as lists, each under its field's name."""
    type = "aggregate"
    label = N_("Aggregate")
    description = N_("Puts all items into one item.")
    group = "data"
    params = [
        {"name": "mode", "label": N_("Put together"), "kind": "choice", "choices": ["items", "fields"],
         "choice_labels": {"items": N_("Whole items as a list"), "fields": N_("Values of the fields named")},
         "default": "items"},
        {"name": "name", "label": N_("Name of the list"), "kind": "text", "default": "items"},
        {"name": "fields", "from_input": "field", "several": True, "label": N_("Fields"), "kind": "text", "default": "",
         "hint": N_("Separated by commas, a dot for depth, e.g. email, customer.id.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        data = [one.get("json", {}) for one in ctx.items]
        if ctx.param("mode", 0) == "fields":
            names = _names(ctx.param("fields", 0))
            return {"main": [{"json": {name: [at(one, name) for one in data if at(one, name) is not _MISSING]
                                       for name in names}}]}  # by the whole name: a.id and b.id stay apart
        return {"main": [{"json": {str(ctx.param("name", 0) or "items"): data}}]}


OPERATIONS = ["count", "sum", "average", "min", "max", "join"]
OPERATION_LABELS = {"count": N_("Count"), "sum": N_("Sum"), "average": N_("Average"), "min": N_("Minimum"),
                    "max": N_("Maximum"), "join": N_("Join texts")}


def _whole(number: float) -> Any:
    return int(number) if number == int(number) else number


def _summed(operation: str, values: list[Any]) -> Any:
    if operation == "join":
        return ", ".join(str(value) for value in values if value is not None and value != "")
    numbers = [number for number in (_number(value) for value in values) if number is not None and math.isfinite(number)]
    if not numbers:
        return 0 if operation == "sum" else None
    if operation == "sum":
        return _whole(sum(numbers))
    if operation == "average":
        return _whole(sum(numbers) / len(numbers))
    return _whole(min(numbers) if operation == "min" else max(numbers))


class Summarize(NodeType):
    """Groups the items by up to three fields and gives one item for each group: the group's values and its sums
    (plan 66: rows, up to ten: count, sum, average, minimum, maximum, or the joined texts of a field)."""
    type = "summarize"
    type_version = 2  # version 1 had three fixed pairs operation1/field1… (step_versions.py)
    label = N_("Summarize")
    description = N_("Counts and sums the items by groups.")
    group = "data"
    params = [
        {"name": "group_by", "from_input": "field", "several": True,
         "label": N_("Group by"), "kind": "text", "default": "",
         "hint": N_("Up to three fields separated by commas; empty: all items are one group.")},
        {"name": "sums", "label": N_("Calculations"), "kind": "rows", "max": 10,
         "default": [{"operation": "count", "field": ""}],
         "columns": [{"name": "operation", "label": N_("Calculation"), "kind": "choice", "choices": OPERATIONS,
                      "choice_labels": OPERATION_LABELS, "default": "count"},
                     {"name": "field", "label": N_("Of the field"), "kind": "text", "from_input": "field"}]},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        by = _names(ctx.param("group_by", 0))[:3]
        sums = [(row.get("operation"), str(row.get("field") or "").strip()) for row in (ctx.param("sums", 0) or [])
                if isinstance(row, dict)]
        sums = [(operation, field) for operation, field in sums if operation in OPERATIONS]
        groups: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        for one in ctx.items:
            data = one.get("json", {})
            values = {name: (None if at(data, name) is _MISSING else at(data, name)) for name in by}
            groups.setdefault(_key(values), (values, []))[1].append(data)
        made = []
        for values, members in groups.values():
            result = dict(values)  # by the whole name: a.id and b.id stay apart
            for operation, field in sums:
                if operation == "count":
                    result[f"count_{field}" if field else "count"] = len(
                        [one for one in members if at(one, field) is not _MISSING]) if field else len(members)
                else:
                    found = [at(one, field) for one in members if field and at(one, field) is not _MISSING]
                    result[f"{operation}_{field}"] = _summed(operation, found)
            made.append({"json": result})
        return {"main": made}


# -- Task 6 -------------------------------------------------------------------------------------------------
NO_DATE = N_("“{value}” is no date.")
OUT_OF_RANGE = N_("The date would be out of range.")
NO_ZONE = N_("The time zone “{zone}” is unknown.")
UNITS = ["seconds", "minutes", "hours", "days", "weeks", "months", "years"]
UNIT_LABELS = {"seconds": N_("Seconds"), "minutes": N_("Minutes"), "hours": N_("Hours"), "days": N_("Days"),
               "weeks": N_("Weeks"), "months": N_("Months"), "years": N_("Years")}
SECONDS_OF = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400, "weeks": 604800}
# Offered to pick (plan 64): every zone the server knows, UTC first; the common patterns
ZONES = ["UTC", *sorted(available_timezones() - {"UTC"})]
PATTERNS = ["DD.MM.YYYY", "DD.MM.YYYY HH:mm", "DD.MM.YYYY HH:mm:ss", "YYYY-MM-DD", "YYYY-MM-DD HH:mm:ss",
            "MM/DD/YYYY", "DD/MM/YYYY", "HH:mm", "HH:mm:ss", "YYYYMMDD"]
# Flowyard's own tokens of a pattern, as strftime's directives.
TOKENS = (("YYYY", "%Y"), ("MM", "%m"), ("DD", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S"))


def _zone(name: Any) -> Any:
    try:
        return ZoneInfo(str(name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise StepFailed(NO_ZONE, zone=str(name)[:80]) from None


def _directives(pattern: str) -> str:
    text = pattern.replace("%", "%%")
    for token, directive in TOKENS:
        text = text.replace(token, directive)
    return text


def _date(value: Any, zone: Any, pattern: str = "") -> Any:
    """A date of a value: ISO text, a pattern's text, or a number of seconds since 1970; a date
    without its zone is in `zone`."""
    if isinstance(value, str) and not pattern and _number(value) is not None and value.strip().lstrip("-").replace(".", "", 1).isdigit():
        value = _number(value)  # seconds since 1970 written as text (a CSV, a query)
    if isinstance(value, datetime):
        found = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = value / 1000 if abs(value) > 1e11 else value  # milliseconds
        try:
            found = datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            raise StepFailed(NO_DATE, value=str(value)[:80]) from None
    else:
        text = str(value if value is not None else "").strip()
        try:
            found = datetime.strptime(text, _directives(pattern)) if pattern else \
                datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise StepFailed(NO_DATE, value=text[:80]) from None
    return found.replace(tzinfo=zone) if found.tzinfo is None else found


def _plus_months(moment: Any, months: int) -> Any:
    year, month = divmod(moment.month - 1 + months, 12)
    year, month = moment.year + year, month + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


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
         "hint": N_("ISO text, a number of seconds since 1970, or (Read a text) a text in the pattern.")},
        {"name": "second", "label": N_("Second date"), "kind": "text", "default": "", "hint": N_("For the difference.")},
        {"name": "amount", "label": N_("Amount"), "kind": "number", "default": 1},
        {"name": "unit", "label": N_("Unit"), "kind": "choice", "choices": UNITS, "choice_labels": UNIT_LABELS,
         "default": "days"},
        {"name": "pattern", "label": N_("Pattern"), "kind": "text", "default": "",
         "hint": N_("YYYY MM DD HH mm ss, e.g. DD.MM.YYYY HH:mm; empty: ISO."), "suggestions": PATTERNS,
         "sample": "date_pattern"},  # the window writes now in it (plan 64)
        {"name": "zone", "label": N_("Time zone"), "kind": "text", "default": "UTC", "hint": N_("E.g. Europe/Prague."),
         "suggestions": ZONES},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "date"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, zone = ctx.param("operation", index), _zone(ctx.param("zone", index))
        pattern = str(ctx.param("pattern", index) or "")
        if operation == "now":
            result: Any = ctx.run.clock().astimezone(zone).isoformat(timespec="seconds")
        elif operation == "difference":
            first, second, unit = _date(ctx.param("value", index), zone), _date(ctx.param("second", index), zone), \
                ctx.param("unit", index)
            if unit in ("seconds", "minutes", "hours"):  # real time, across a change of summer time (review I6)
                seconds = (second.astimezone(UTC) - first.astimezone(UTC)).total_seconds()
            else:  # calendar time on the clock of the zone
                seconds = (second.astimezone(zone).replace(tzinfo=None)
                           - first.astimezone(zone).replace(tzinfo=None)).total_seconds()
            if unit in ("months", "years"):
                seconds /= 86400 * (30.436875 if unit == "months" else 365.2425)
                result = round(seconds, 4)
            else:
                result = seconds / SECONDS_OF.get(unit, 86400)
            result = int(result) if result == int(result) else round(result, 4)
        else:
            moment = _date(ctx.param("value", index), zone, pattern if operation == "parse" else "")
            if operation in ("add", "subtract"):
                amount = _number(ctx.param("amount", index)) or 0
                amount = -amount if operation == "subtract" else amount
                unit = ctx.param("unit", index)
                try:
                    if not math.isfinite(amount):
                        raise OverflowError(amount)
                    if unit in ("months", "years"):
                        moment = _plus_months(moment.astimezone(zone), int(amount) * (12 if unit == "years" else 1))
                    elif unit in ("seconds", "minutes", "hours"):  # real time (review of plan 19, I6)
                        moment = moment.astimezone(UTC) + timedelta(seconds=amount * SECONDS_OF[unit])
                    else:  # days and weeks on the clock of the zone
                        local = moment.astimezone(zone).replace(tzinfo=None)
                        moment = (local + timedelta(seconds=amount * SECONDS_OF.get(unit, 86400))).replace(tzinfo=zone)
                except (OverflowError, ValueError):
                    raise StepFailed(OUT_OF_RANGE) from None
            moment = moment.astimezone(zone)
            result = moment.strftime(_directives(pattern)) if operation == "format" and pattern \
                else moment.isoformat(timespec="seconds")
        data = copy.deepcopy(item.get("json", {}))
        _set_path(data, str(ctx.param("into", index) or "date").strip(), result)
        return {"main": [{**item, "json": data}]}


NO_BASE64 = N_("This is no Base64.")
ALGORITHMS = ["md5", "sha1", "sha256", "sha512"]


class Crypto(NodeType):
    """Hashes (MD5, SHA-1, SHA-256, SHA-512), HMAC with a secret, a UUID, a random text, Base64; the
    result into a field, as hex or Base64."""
    type = "crypto"
    label = N_("Cryptography")
    description = N_("Hashes, signs, encodes and makes random values.")
    group = "data"
    credential_slots = [{"name": "secret", "label": N_("Secret credential"), "types": ["secret"],
                         "optional": True}]  # HMAC's own check says when it is needed
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice",
         "choices": ["hash", "hmac", "uuid", "random", "base64_encode", "base64_decode"],
         "choice_labels": {"hash": N_("Hash"), "hmac": N_("HMAC signature"), "uuid": N_("UUID"),
                           "random": N_("Random text"), "base64_encode": N_("Base64 encode"),
                           "base64_decode": N_("Base64 decode")}, "default": "hash"},
        {"name": "value", "label": N_("Value"), "kind": "text", "default": ""},
        {"name": "algorithm", "label": N_("Algorithm"), "kind": "choice", "choices": ALGORITHMS, "default": "sha256"},
        {"name": "secret", "label": N_("Secret"), "kind": "text", "default": "",
         "hint": N_("For the HMAC signature, when no Secret credential is chosen. It is stored in the workflow: its versions and runs show it.")},
        {"name": "encoding", "label": N_("Written as"), "kind": "choice", "choices": ["hex", "base64"],
         "choice_labels": {"hex": N_("Hexadecimal"), "base64": N_("Base64")}, "default": "hex"},
        {"name": "length", "label": N_("Length"), "kind": "number", "default": 32, "hint": N_("Of the random text, 1 to 1024.")},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "result"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, value = ctx.param("operation", index), ctx.param("value", index)
        text = "" if value is None else (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        algorithm = ctx.param("algorithm", index) if ctx.param("algorithm", index) in ALGORITHMS else "sha256"
        if operation in ("hash", "hmac"):
            if operation == "hmac":  # a Secret credential (plan 21), else the old parameter; a hash asks for none
                secret = ctx.credential("secret")["secret"] if (ctx.node.get("credentials") or {}).get("secret") \
                    else str(ctx.param("secret", index) or "")
                digest = hmac.new(secret.encode(), text.encode(), algorithm).digest()
            else:
                digest = hashlib.new(algorithm, text.encode()).digest()
            result = base64.b64encode(digest).decode() if ctx.param("encoding", index) == "base64" else digest.hex()
        elif operation == "uuid":
            result = str(uuid.uuid4())
        elif operation == "random":
            length = int(min(max(_number(ctx.param("length", index)) or 32, 1), 1024))
            result = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(length))
        elif operation == "base64_decode":
            try:
                result = base64.b64decode(text, validate=True).decode("utf-8", "replace")
            except (binascii.Error, ValueError):
                raise StepFailed(NO_BASE64) from None
        else:
            result = base64.b64encode(text.encode()).decode()
        data = copy.deepcopy(item.get("json", {}))
        _set_path(data, str(ctx.param("into", index) or "result").strip(), result)
        return {"main": [{**item, "json": data}]}


STEPS: tuple[type[NodeType], ...] = (Sort, Limit, RemoveDuplicates, RenameKeys, SplitOut, Aggregate, Summarize,
                                     DateTime, Crypto)
