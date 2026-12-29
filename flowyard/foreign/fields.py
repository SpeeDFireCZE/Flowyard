# SPDX-License-Identifier: AGPL-3.0-or-later
"""n8n's Set (plan 79), the fields of an item: three versions of its settings, a value of the kind the node says (a list or an
object typed as a text is one), and the item written as one JSON text (plan 89, task 8). The format is the export's; nothing of
n8n's code or texts."""
from __future__ import annotations

from typing import Any

from ..engine.numbers import number
from ..i18n_keys import N_
from ..nodes.values import as_dict, as_list
from .expressions import as_expression, by_expression
from .made import Made, Mapper, NoStep, Said, names_of, rows_of
from .texts import path_of

ONE_TEXT = N_("the fields of its item come from one expression")


# what an expression's value is made there, whatever it gives
KINDS = {"string": "text, kept", "number": "number, kept", "boolean": "yes or no"}


def _given(value: Any, kind: str, name: str, said: Said, version: float) -> str:
    """A value of the kind the node says, since its version 3: a number, a list or an object typed as a text is one."""
    if kind in ("array", "object") and isinstance(value, str):
        found = said.data(value, name)
        return found if isinstance(found, str) else "{{ " + as_expression(found) + " }}"
    if by_expression(value):
        return str(said.rewritten(value, name, to=KINDS.get(kind) if version >= 3 else None))
    if isinstance(value, str):
        if kind == "number" and (found := number(value)) is not None:
            value = found
        elif kind == "boolean" and value.strip().lower() in ("true", "false"):
            value = value.strip().lower() == "true"
    return said.value(value, name)


NONE_GIVEN = {"string": "", "number": 0, "boolean": False}  # of the second version: a value the file leaves out
Row = tuple[Any, str, Any]  # a field: its name, the kind of its value, the value


def _set_rows(p: dict[str, Any], version: float) -> list[Row]:
    if version < 3:
        values = as_dict(p.get("values"))
        return [(row.get("name", ""), kind, row.get("value", usual))
                for kind, usual in NONE_GIVEN.items() for row in map(as_dict, as_list(values.get(kind)))]
    if "fields" in p:  # until 3.2: a value stands under its kind, as "numberValue"
        rows = [(row, str(row.get("type", "stringValue"))) for row in rows_of(p, "fields", "values")]
        return [(row.get("name", ""), kind.removesuffix("Value"), row.get(kind, "")) for row, kind in rows]
    return [(row.get("name", ""), str(row.get("type", "string")), row.get("value", "")) for row in rows_of(p, "assignments", "assignments")]


def _set_as_json(p: dict[str, Any], said: Said) -> list[dict[str, str]]:
    """The fields of an item written as one JSON text."""
    found = said.data(p.get("jsonOutput", "{}"), "fields")
    if not isinstance(found, dict) or any("{{" in name for name in found):
        raise NoStep(ONE_TEXT)
    return [{"name": name, "value": value if isinstance(value, str) else "{{ " + as_expression(value) + " }}"}
            for name, value in found.items()]


def _others(p: dict[str, Any], version: float, options: dict[str, Any]) -> Any:
    """Which of the other fields of the item stay: none, all, selected, or in a way no step here has."""
    if version >= 3.3 or "assignments" in p:
        kept = p.get("includeOtherFields", options.get("includeOtherFields", False))
        return p.get("include", "all") if kept is True else "none"
    if version >= 3:
        return p.get("include", "all")
    return "none" if p.get("keepOnlySet", False) else "all"


def _set(p: dict[str, Any], version: float, said: Said) -> Made | None:
    options = as_dict(p.get("options"))
    kept = _others(p, version, options)
    if kept not in ("none", "all", "selected"):
        return None
    if p.get("mode", "manual") != "manual":
        fields = _set_as_json(p, said)
    else:
        fields = [{"name": said.text(name, "fields"), "value": _given(value, kind, str(name), said, version)}
                  for name, kind, value in _set_rows(p, version)]
    if kept == "selected":
        chosen = names_of(p.get("includeFields"), said, "includeFields")
        fields = [{"name": name, "value": "{{ json" + path_of(name.split(".")) + " }}"} for name in chosen] + fields
    said.rest(options, ("includeOtherFields",), "options.")
    return Made("set", {"fields": fields, "keep_others": kept == "all"}, adds=tuple(row["name"] for row in fields) if kept == "all" else None)


MAPPERS: dict[str, Mapper] = {"set": _set}
