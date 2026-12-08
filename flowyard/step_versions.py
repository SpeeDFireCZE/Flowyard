# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versions of the steps (plan 66): Sort, Summarize, Switch and the SQL steps took fixed boxes in version 1 and
take rows in version 2. `upgrade` turns a definition's steps of version 1 into version 2 (a copy; anything else as it
is); every way a definition comes in calls it: the migration, the import, the API (a save, a check, a preview, a run by
hand, a run's copy given out) and the engine's walk (a run queued or waiting from before)."""
from __future__ import annotations

import copy
import json
from typing import Any

CASES = 10  # version 1's Switch: up to ten cases, four by default


def _rows(value: Any) -> bool:
    """Whether a param already holds version 2's rows (a list of rows): kept as they are (review of plans 64-67: a
    step pasted from an older editor and given rows, an API client's without type_version)."""
    return isinstance(value, list) and all(isinstance(row, dict) for row in value)


def _sort(params: dict[str, Any]) -> dict[str, Any]:
    rest = {key: value for key, value in params.items() if not key.startswith(("field", "direction"))}
    if _rows(params.get("order")):
        return rest
    rows = [{"field": str(params.get(f"field{index}") or ""), "direction": params.get(f"direction{index}") or "asc"}
            for index in (1, 2, 3)]
    kept = [row for row in rows if row["field"].strip()]
    return {**rest, "order": kept or [{"field": "", "direction": "asc"}]}


def _summarize(params: dict[str, Any]) -> dict[str, Any]:
    rest = {key: value for key, value in params.items() if not key.startswith(("operation", "field"))}
    if _rows(params.get("sums")):
        return rest
    defaults = {1: "count"}  # version 1 counted by default with its first calculation
    rows = [{"operation": params.get(f"operation{index}", defaults.get(index, "")) or "",
             "field": str(params.get(f"field{index}") or "")} for index in (1, 2, 3)]
    return {**rest, "sums": [row for row in rows if row["operation"]]}


def _switch(params: dict[str, Any]) -> dict[str, Any]:
    count = params.get("cases")
    rest = {key: value for key, value in params.items() if key != "cases" and not key.startswith("case")}
    if _rows(count):  # already its cases as rows
        return {**rest, "cases": count}
    count = int(count) if isinstance(count, str) and count.isdigit() and 1 <= int(count) <= CASES else 4
    # each case keeps its output ("1"-"10"): every connection stays
    return {**rest, "cases": [{"id": str(index), "value": str(params.get(f"case{index}") or "")}
                              for index in range(1, count + 1)]}


def _value(value: Any) -> str:
    """A value of version 1's list as a row's text: a text as it is, anything else one expression of itself, so it keeps
    its type (5 stays a number, None is NULL: the expressions read JSON's null, true and false)."""
    return value if isinstance(value, str) else "{{ " + json.dumps(value, ensure_ascii=False) + " }}"


def _sql(params: dict[str, Any]) -> dict[str, Any]:
    given = params.get("parameters")
    if isinstance(given, list) and given and all(isinstance(one, dict) and set(one) == {"value"} for one in given):
        return params  # already rows of a value
    if isinstance(given, str) and given.strip():  # one expression giving the whole list: kept as one (review I3)
        return {**params, "parameters": [], "parameters_list": given}
    rows = [{"value": _value(one)} for one in given] if isinstance(given, list) else []
    return {**params, "parameters": rows}


CONVERT = {"sort": _sort, "summarize": _summarize, "switch": _switch, "postgres": _sql, "mysql": _sql}


def _of_version_1(node: Any) -> bool:
    """Whether `node` is a step of version 1 that version 2 gives rows."""
    # a type that is no text (a list: no definition) is left for the check to refuse in words, never a TypeError
    return isinstance(node, dict) and isinstance(node.get("type"), str) and node["type"] in CONVERT \
        and node.get("type_version", 1) == 1


def upgrade(definition: Any) -> Any:
    """The definition with its steps of version 1 in version 2 (a copy when anything changes)."""
    if not isinstance(definition, dict) or not isinstance(definition.get("nodes"), list):
        return definition
    if not any(_of_version_1(node) for node in definition["nodes"]):
        return definition
    made = copy.deepcopy(definition)
    for node in made["nodes"]:
        if _of_version_1(node):
            params = node.get("params") if isinstance(node.get("params"), dict) else {}
            node["params"] = CONVERT[node["type"]](params)
            node["type_version"] = 2
    return made
