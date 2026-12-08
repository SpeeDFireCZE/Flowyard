# SPDX-License-Identifier: AGPL-3.0-or-later
"""A param of kind rows (plan 66: Sort's order, Summarize's sums, Switch's cases, the SQL steps' parameters): rows of
the step's own columns, at most its `max`, each with an id of its own when the param has `ids` (Switch: a case's id is
its output). What a definition's check asks of them (flowyard.definitions)."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

ROW_ID = re.compile(r"[1-9][0-9]{0,3}")


def fit(param: dict[str, Any], value: Any, max_rows: int, max_text: int) -> bool:
    """Whether `value` is rows of the param: a list of at most its `max` rows, each of its columns (a text, or one of a
    choice's choices) and, with `ids`, an id of digits of its own."""
    if not isinstance(value, list) or len(value) > min(param.get("max", max_rows), max_rows):
        return False
    with_ids = bool(param.get("ids"))
    columns = {column["name"]: column for column in param["columns"]}
    keys = set(columns) | ({"id"} if with_ids else set())
    for row in value:
        if not isinstance(row, dict) or set(row) != keys:
            return False
        if with_ids and not (isinstance(row["id"], str) and ROW_ID.fullmatch(row["id"])):
            return False
        if not all(_cell_fits(column, row[name], max_text) for name, column in columns.items()):
            return False
    if with_ids:  # each its own; every id a text by now (a list would not hash)
        ids = [row["id"] for row in value]
        if len(set(ids)) != len(ids):
            return False
    return True


def _cell_fits(column: dict[str, Any], cell: Any, max_text: int) -> bool:
    """A choice's cell is one of its choices; any other a text of at most `max_text` characters."""
    if column.get("kind") == "choice":
        return cell in column.get("choices", ())
    return isinstance(cell, str) and len(cell) <= max_text


def missing(step: Any, name: str, params: dict[str, Any], empty: Callable[[Any], bool]) -> bool:
    """Whether a required param is not filled in; rows with a `required_column` need one row with it filled (Sort's
    field, as version 1's Field 1 was)."""
    value = params.get(name)
    column = next((param.get("required_column") for param in step.params if param["name"] == name), None)
    if column and isinstance(value, list):
        return not any(isinstance(row, dict) and not empty(row.get(column)) for row in value)
    return empty(value)
