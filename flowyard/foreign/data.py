# SPDX-License-Identifier: AGPL-3.0-or-later
"""n8n's nodes that work with the items' data (plan 89), as Flowyard's: sorted, compared, put together, summed, dates, XML,
HTML, Markdown and cryptography. The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..engine.numbers import number
from ..i18n_keys import N_
from ..nodes.values import as_dict, as_list, written_names
from . import steps
from .made import Made, Mapper, Said, names_of, rows_of

ATTRIBUTES = N_("From n8n: an attribute of XML is read as “@name” here, and the text beside one as “{text}”.")
DIFFERENT = N_("From n8n: an item of the output Different is here the two items a and b and the names that differ: check what reads it.")
SECRET_TYPED = N_("From n8n: a secret was typed into this step: make a Secret credential of it and choose it here.")
MAX_ROWS = 10  # of Sort and Summarize
MAX_WAYS = 10  # of reading one page: a step each
PATH = re.compile(r"\{\{\s*json\.(\w+(?:\.\w+)*)\s*\}\}")  # an expression that is one field of the item


def _sort(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    rows = [row for row in rows_of(p, "sortFieldsUi", "sortField") if row.get("fieldName")]
    if p.get("type", "simple") != "simple" or not rows or len(rows) > MAX_ROWS:
        return None
    said.rest(as_dict(p.get("options")), ("disableDotNotation",), "options.")
    order = [{"field": said.text(row["fieldName"], "order"), "direction": "desc" if row.get("order") == "descending" else "asc"}
             for row in rows]
    return Made("sort", {"order": order}, adds=())


def _duplicates(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("operation") not in (None, "removeDuplicateInputItems", "removeDuplicates"):  # those of earlier runs
        return None
    compare, fields = p.get("compare", "allFields"), names_of(p.get("fieldsToCompare"), said, "fields")
    said.rest(as_dict(p.get("options")), ("disableDotNotation",), "options.")
    if compare == "selectedFields" and fields:
        return Made("removeDuplicates", {"compare": "fields", "fields": written_names(fields)}, adds=())
    if compare == "allFieldsExcept":
        said.dropped.append(f"allFieldsExcept: {', '.join(names_of(p.get('fieldsToExclude'), said, 'fields'))}")
    return Made("removeDuplicates", {"compare": "all"}, adds=())


def _renamed(p: dict[str, Any], _v: float, said: Said) -> Made:
    pairs = [{"name": said.text(row["currentKey"], "pairs"), "value": said.text(row["newKey"], "pairs")}
             for row in rows_of(p, "keys", "key") if row.get("currentKey") and row.get("newKey")]
    said.rest(as_dict(p.get("additionalOptions")), (), "additionalOptions.")
    return Made("renameKeys", {"pairs": pairs}, adds=tuple(pair["value"] for pair in pairs))


def _aggregate(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    said.rest(as_dict(p.get("options")), ("disableDotNotation",), "options.")
    if p.get("aggregate") == "aggregateAllItemData":
        if p.get("include", "allFields") != "allFields":
            said.dropped.append("include")
        return Made("aggregate", {"mode": "items", "name": said.text(p.get("destinationFieldName") or "data", "name")})
    fields = {}  # n8n's name of a list -> the field whose values are in it
    for row in rows_of(p, "fieldsToAggregate", "fieldToAggregate"):
        if row.get("fieldToAggregate"):
            field = said.text(row["fieldToAggregate"], "fields")
            renamed = row.get("outputFieldName") if row.get("renameField") else None
            fields[str(renamed or field.rpartition(".")[2])] = field
    if not fields:
        return None
    return Made("aggregate", {"mode": "fields", "fields": written_names(fields.values())},
                keys=lambda path: {theirs: path(field) for theirs, field in fields.items()})


# their calculation: ours, and how their result's name begins
SUMS = {**{name: (name, name) for name in ("sum", "count", "average", "min", "max")},
        "concatenate": ("join", "concatenated")}


def _summarize(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    sums, groups = [], names_of(p.get("fieldsToSplitBy"), said, "group_by")
    for row in rows_of(p, "fieldsToSummarize", "values"):
        kind, field = row.get("aggregation", "count"), said.text(row.get("field") or "", "sums")
        if kind not in SUMS or not field:
            said.dropped.append(f"{kind}: {field}")
            continue
        if kind == "concatenate" and (sign := row.get("separateBy", ",")) != ", ":  # as they are joined here
            said.dropped.append(f"separateBy: {field} “{row.get('customSeparator', '') if sign == 'other' else sign}”")
        if row.get("includeEmpty"):
            said.dropped.append(f"includeEmpty: {field}")
        sums.append((*SUMS[kind], field))
    if not sums or len(sums) > MAX_ROWS:
        return None
    said.rest(as_dict(p.get("options")), ("disableDotNotation", "continueIfFieldNotFound"), "options.")

    def keys(path: Callable[[str], str]) -> dict[str, str]:
        names = {field: path(field) for field in groups}
        return names | {f"{theirs}_{field}": f"{ours}_{path(field)}" for ours, theirs, field in sums}

    rows = [{"operation": ours, "field": field} for ours, _theirs, field in sums]
    return Made("summarize", {"group_by": written_names(groups), "sums": rows}, keys=keys)


# --- dates --------------------------------------------------------------------------------------------------------------

UNITS = ("seconds", "minutes", "hours", "days", "weeks", "months", "years")
LUXON = {"yyyy": "YYYY", "MM": "MM", "dd": "DD", "HH": "HH", "mm": "mm", "ss": "ss"}  # the letters of the second version
MOMENT = {ours: ours for ours in LUXON.values()}  # of the first


def _pattern(given: Any, letters: dict[str, str], said: Said) -> str:
    """The pattern in Flowyard's letters; said and left empty (ISO) when it has one no step here writes: a month's name."""
    written = str(given or "")
    runs = [run[0] for run in re.finditer(r"([A-Za-z])\1*|[^A-Za-z]+", written)]  # of one letter, or of what is none
    ours = [letters.get(run) if run[0].isalpha() else run for run in runs]
    if None in ours:
        said.dropped.append(f"format: {written}")
        return ""
    return "".join(ours)


def _unit(given: Any) -> tuple[str, int] | None:
    """(the unit here, how many of it theirs is)."""
    unit = str(given or "days")
    unit = unit if unit.endswith("s") else f"{unit}s"
    if unit == "quarters":
        return "months", 3
    return (unit, 1) if unit in UNITS else None


def _date_step(params: dict[str, Any], into: Any, default: str, zone: Any, said: Said, more: bool = False) -> Made:
    """`zone`: the node's own; else dates are in the workflow's there, never in UTC because nobody said it."""
    params["into"] = said.text(into or default, "into")
    zone = said.text(zone.strip(), "zone") if isinstance(zone, str) and zone.strip() else said.zone
    if zone != "UTC":
        params["zone"] = zone
    return Made("dateTime", params, adds=(params["into"],), more=more)


def _moved(operation: str, value: Any, p: dict[str, Any], said: Said) -> dict[str, Any] | None:
    """A date moved by the node's duration."""
    if (found := _unit(p.get("timeUnit"))) is None:
        return None
    unit, times = found
    amount = number(p.get("duration", 0))
    if amount is None:
        amount = said.expression(p.get("duration"), "amount", unit=f"* {times}" if times > 1 else "")
    else:
        amount *= times
    if amount is None:
        return None
    return {"operation": operation, "value": said.text(value, "value"), "amount": amount, "unit": unit, "pattern": ""}


def _date(p: dict[str, Any], version: float, said: Said) -> Made | None:
    if version < 2:
        return _date_before(p, said)
    options, into = as_dict(p.get("options")), p.get("outputFieldName")
    operation, zone = p.get("operation", "getCurrentDate"), options.get("timezone")
    said.rest(options, ("includeInputFields", "timezone"), "options.")
    more = options.get("includeInputFields") is not True
    if operation == "getCurrentDate":
        pattern = "" if p.get("includeTime", True) else "YYYY-MM-DD"
        return _date_step({"operation": "now", "pattern": pattern}, into, "currentDate", zone, said, more)
    if operation in ("addToDate", "subtractFromDate"):
        params = _moved("add" if operation == "addToDate" else "subtract", p.get("magnitude", ""), p, said)
        return _date_step(params, into, "newDate", zone, said, more) if params else None
    if operation == "formatDate":
        form = p.get("format", "MM/dd/yyyy")
        params = {"operation": "format", "value": said.text(p.get("date", ""), "value"),
                  "pattern": _pattern(p.get("customFormat") if form == "custom" else form, LUXON, said)}
        return _date_step(params, into, "formattedDate", zone, said, more)
    units = as_list(p.get("units")) or ["day"]
    unit = _unit(units[0])
    if operation != "getTimeBetweenDates" or len(units) != 1 or unit is None or unit[1] > 1:
        return None
    params = {"operation": "difference", "value": said.text(p.get("startDate", ""), "value"),
              "second": said.text(p.get("endDate", ""), "second"), "unit": unit[0]}
    made = _date_step(params, into, "timeDifference", zone, said, more)
    made.names[f"{made.params['into']}.{unit[0]}"] = made.params["into"]  # there an object with a field for each unit
    return made


def _date_before(p: dict[str, Any], said: Said) -> Made | None:
    """The first version: format, or calculate."""
    options, value = as_dict(p.get("options")), p.get("value", "")
    said.rest(options, ("toTimezone",), "options.")
    if p.get("action", "format") == "format":
        params = {"operation": "format", "value": said.text(value, "value"),
                  "pattern": _pattern(p.get("toFormat", "MM/DD/YYYY"), MOMENT, said)}
    else:
        params = _moved("subtract" if p.get("operation") == "subtract" else "add", value, p, said)
    return _date_step(params, p.get("dataPropertyName"), "data", options.get("toTimezone"), said) if params else None


# --- two inputs, XML, pages ---------------------------------------------------------------------------------------------

def _compare(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    pairs = [(said.text(row.get("field1") or "", "keys"), said.text(row.get("field2") or "", "keys"))
             for row in rows_of(p, "mergeByFields", "values")]
    if not pairs or any(not one or one != other for one, other in pairs):
        return None
    said.rest(as_dict(p.get("options")), ("disableDotNotation",), "options.")
    if p.get("fuzzyCompare"):
        said.dropped.append("fuzzyCompare")
    said.say(DIFFERENT)
    if p.get("fuzzyCompare", as_dict(p.get("options")).get("fuzzyCompare")) is not True:  # so it always is here
        said.say(steps.SAME_HERE)
    return Made("compare", {"keys": written_names(one for one, _other in pairs)}, inputs=("a", "b"),
                outputs=("only_a", "same", "different", "only_b"), adds=())


def _xml(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("mode", "xmlToJson") != "xmlToJson":  # there the whole item is written, here one field of it
        return None
    said.say(ATTRIBUTES, text="#text")
    field = said.text(p.get("dataPropertyName") or "data", "field")
    # not into "data", which the next step may write over: there the feed itself is the item
    return Made("xml", {"mode": "to_json", "field": field, "into": "xml", "names": "written"}, within="xml")


def _html(p: dict[str, Any], version: float, said: Said) -> Made | None:
    operation = p.get("operation", "generateHtmlTemplate")
    if operation == "extractHtmlContent":
        return _extracted(p, version, said)
    if operation != "generateHtmlTemplate":
        return None
    fields = [{"name": "html", "value": said.template(p.get("html", ""), "html")}]
    return Made("set", {"fields": fields, "keep_others": False})


GIVES = {"text", "html", "attribute"}  # what is taken of an element found, there and here


def _extracted(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    """Values by selectors; those given in another way (a text, an attribute, a list) are a step of their own, one behind
    the other: each adds its fields to the item."""
    rows = [row for row in rows_of(p, "extractionValues", "values") if row.get("key") and row.get("cssSelector")]
    if p.get("sourceData", "json") not in ("json", "html") or not rows:
        return None
    said.rest(as_dict(p.get("options")), ("trimValues", "cleanUpText"), "options.")
    field = said.text(p.get("dataPropertyName") or "data", "field")
    ways: dict[tuple[str, str, bool], list[dict[str, str]]] = {}
    for row in rows:
        gives = row.get("returnValue", "text")
        if gives not in GIVES:
            said.dropped.append(f"{gives}: {row['key']}")
            continue
        if row.get("skipSelectors"):
            said.dropped.append(f"skipSelectors: {row['key']}")
        attribute = said.text(row.get("attribute") or "", "attribute") if gives == "attribute" else ""
        pair = {"name": said.text(row["key"], "pairs"), "value": said.text(row["cssSelector"], "pairs")}
        ways.setdefault((gives, attribute, row.get("returnArray") is True), []).append(pair)
    if len(ways) > MAX_WAYS:
        return None
    made: Made | None = None
    # the way that writes over the page itself is the last one: the others read it
    order = sorted(ways.items(), key=lambda way: any(pair["name"] == field for pair in way[1]))
    for (gives, attribute, every), pairs in reversed(order):
        params = {"field": field, "pairs": pairs, "return": gives, "all": every}
        if attribute:
            params["attribute"] = attribute
        made = Made("html", params, adds=tuple(pair["name"] for pair in pairs), then=made, more=True)
    return made


def _markdown(p: dict[str, Any], _v: float, said: Said) -> Made:
    to_html = p.get("mode", "htmlToMarkdown") == "markdownToHtml"
    given = said.text(p.get("markdown" if to_html else "html", ""), "field")
    into = said.text(p.get("destinationKey") or "data", "into")
    said.rest(as_dict(p.get("options")), (), "options.")
    params = {"mode": "to_html" if to_html else "to_markdown", "field": into, "into": into}
    if field := PATH.fullmatch(given.strip()):
        return Made("markdown", {**params, "field": field[1]}, adds=(into,))
    # a text put together stands in a field first: the step here reads one
    return Made("set", {"fields": [{"name": into, "value": given}], "keep_others": True}, adds=(into,),
                then=Made("markdown", params, adds=(into,)))


# --- cryptography -------------------------------------------------------------------------------------------------------

ALGORITHMS = {"MD5": "md5", "SHA1": "sha1", "SHA256": "sha256", "SHA512": "sha512"}


def _crypto(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    action, into = p.get("action", "hash"), said.text(p.get("dataPropertyName") or "data", "into")
    if action == "generate":
        kind = p.get("encodingType", "uuid")
        if kind == "uuid":
            return Made("crypto", {"operation": "uuid", "into": into}, adds=(into,))
        if kind != "ascii":  # letters and digits here
            said.dropped.append(f"encodingType: {kind}")
        return Made("crypto", {"operation": "random", "length": said.number(p.get("stringLength"), 1, 1024, 32, "stringLength", "length"),
                               "into": into}, adds=(into,))
    algorithm = ALGORITHMS.get(p.get("type", "MD5"))
    if action not in ("hash", "hmac") or algorithm is None or p.get("binaryData"):
        return None
    if action == "hmac" and p.get("secret"):  # it never comes along, nor stands in the workflow
        said.say(SECRET_TYPED)
    return Made("crypto", {"operation": action, "algorithm": algorithm, "value": said.text(p.get("value", ""), "value"),
                           "encoding": "base64" if p.get("encoding") == "base64" else "hex", "into": into}, adds=(into,))


def _lists(p: dict[str, Any], version: float, said: Said) -> Made | None:
    """The older node of all the work with lists."""
    mapper = OF_LISTS.get(p.get("operation", "splitOutItems"))
    return mapper(p, version, said) if mapper else None


OF_LISTS: dict[str, Mapper] = {
    "splitOutItems": steps.MAPPERS["splitOut"], "limit": steps.MAPPERS["limit"], "sort": _sort,
    "removeDuplicates": _duplicates, "aggregateItems": _aggregate, "concatenateItems": _aggregate, "summarize": _summarize}
MAPPERS: dict[str, Mapper] = {
    "sort": _sort, "removeDuplicates": _duplicates, "renameKeys": _renamed, "aggregate": _aggregate,
    "summarize": _summarize, "dateTime": _date, "compareDatasets": _compare, "xml": _xml, "html": _html,
    "htmlExtract": _extracted, "markdown": _markdown, "crypto": _crypto, "itemLists": _lists}
