# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every mapper of a node from n8n works with (plan 79): its settings as the file gives them, what is to be said of
them, and the step it becomes. The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ..nodes.values import as_dict, as_list, names, written_names
from ..step_names import is_expression
from .expressions import Rewritten, as_expression, by_expression, rewrite, rewrite_json

JOINERS = "\u200c\u200d"  # of a picture made of several, of the letters of a word in Persian


def readable(text: Any) -> str:
    """A text of the file as a person reads it, on one line or more: each blank a space, and of the signs nobody sees only those
    that join."""
    return "".join(char if char.isprintable() or char in "\n\r\t" + JOINERS else " " if char.isspace() else "" for char in str(text or ""))


def on_one_line(text: Any) -> str:
    """The same as a name or a label may be: no line breaks, nothing that is not seen."""
    return "".join(" " if char.isspace() else char for char in readable(text) if char not in JOINERS)


def listed(names: Iterable[str]) -> str:
    """Names in a sentence, each once."""
    return ", ".join(dict.fromkeys(names))


class NoStep(Exception):
    """The settings of a node have no step here though its type has one; `message` (N_) says why, `values` fill it, as in a
    definitions.Problem."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message, self.values = message, values


@dataclass
class Said:
    """What is to be said of a step in its note: fields whose expressions keep JavaScript, sentences (key, values), settings
    left out, the names of the typed secrets that stay in it under none, and what it reads that is not here, or not in one place;
    where it takes a whole item, which fields have other names in it and which steps left in it what came to them
    (flowyard/foreign/after.py). `zone`: of the dates that say none."""
    fields: list[str] = field(default_factory=list)
    sentences: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    typed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    mixed: list[str] = field(default_factory=list)
    renamed: list[str] = field(default_factory=list)
    more: list[str] = field(default_factory=list)
    zone: str = "UTC"

    def say(self, sentence: str, **values: Any) -> None:
        """One more sentence (N_) for the note."""
        self.sentences.append((sentence, values))

    def _said(self, made: Rewritten, name: str) -> Any:
        """The value; the field `name` is said when JavaScript is left in it."""
        if made.left and name not in self.fields:
            self.fields.append(name)
        return made.value

    def rewritten(self, value: Any, name: str, *, to: str | None = None) -> Any:
        """The value as Flowyard takes it. `to`: what it is to be, as rewrite() has it."""
        return self._said(rewrite(value, to=to), name)

    def data(self, value: Any, name: str) -> Any:
        """JSON written as a text, as data; ValueError for a text that is none."""
        return self._said(rewrite_json(value), name)

    def text(self, value: Any, name: str) -> str:
        made = self.rewritten(value, name)
        if isinstance(made, bool):
            return "true" if made else "false"
        return "" if made is None else str(made)

    def template(self, value: Any, name: str) -> str:
        """As text() has it, of a field whose {{ }} n8n works out with no = before it too: a page's, a query's."""
        return self.text(f"={value}" if isinstance(value, str) and not value.startswith("=") else value, name)

    def value(self, value: Any, name: str) -> str:
        """As a text; what is none stands in {{ }}, so that it keeps its kind."""
        return self.text(value, name) if isinstance(value, str) else "{{ " + as_expression(value) + " }}"

    def whole(self, given: Any, low: int, high: int, default: int, name: str) -> int:
        """whole(), and said when it is not what the node had: an expression, no number, one past what a step here takes."""
        found = whole(given, low, high, default)
        if given is not None and given != "" and _number(given) != found:
            self.dropped.append(f"{name}: {given}")
        return found

    def number(self, given: Any, low: int, high: int, default: int, name: str, param: str, *, unit: str = "") -> int | str:
        """whole(), or the expression the node had for it. `unit` as expression() has it; of a number written there the mapper
        makes it itself."""
        made = self.expression(given, param, unit=unit)
        if made is not None:
            return made
        if by_expression(given) and "{{" not in given:  # "=12" is a number written there
            given = given[1:]
        return self.whole(given, low, high, default, name)

    def expression(self, given: Any, param: str, *, unit: str = "") -> str | None:
        """The one expression that gives the setting `param` the number a node had by expressions (plan 96), also by several and by
        texts beside them; None where it had none, or none that can be one here. `unit`: what makes the unit here of the one
        there ("* 60")."""
        if not by_expression(given) or "{{" not in given:
            return None
        for to in ("number, kept",) if unit else (None, "number, kept"):  # as it is, where that is one
            made = rewrite(given, to=to)
            if not isinstance(made.value, str) or not is_expression(made.value):
                continue
            value = made.value
            if unit:
                inside = value.strip()[2:-2].strip()
                value = f"{{{{ ({inside}) {unit} }}}}"
            return self._said(Rewritten(value, made.left), param)
        return None

    def renamed_param(self, old: str, new: str) -> None:
        """Another step was made of it, whose setting has another name."""
        self.fields = [new if one == old else one for one in self.fields]

    def forget(self) -> None:
        for said in (self.fields, self.sentences, self.dropped, self.typed, self.missing, self.mixed, self.renamed, self.more):
            said.clear()

    def rest(self, given: dict[str, Any], used: tuple[str, ...], prefix: str = "") -> None:
        """The settings not used and not empty, said by their names; one turned off with that: a file holds what is not as it is
        there by itself (the header row of a table)."""
        self.dropped.extend(f"{prefix}{key}{': false' if value is False else ''}" for key, value in given.items()
                            if key not in used and value not in ({}, [], "", None))


class Given(dict):
    """A node's settings, which know those a mapper asked for: whatever it did not ask for is said, not lost."""

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        self.asked: set[str] = set()

    def get(self, name: str, default: Any = None) -> Any:
        self.asked.add(name)
        return super().get(name, default)

    def __getitem__(self, name: str) -> Any:
        self.asked.add(name)
        return super().__getitem__(name)


@dataclass
class Made:
    """The step a node became, and what the rest of the import has to know of it (flowyard/foreign/after.py)."""
    type: str
    params: dict[str, Any]
    outputs: tuple[str, ...] = ("main",)
    inputs: tuple[str, ...] = ("main",)
    # n8n's name of what its item holds -> the way to it here ("to.0.address"), an expression for it that starts with "="
    # ({item}: the item), or None when nothing here has it. `within`: where its item holds what n8n's item is. `keys`:
    # such names made of those of the fields it works with (sum_total), given what writes a field as it is here
    names: dict[str, str | None] = field(default_factory=dict)
    within: str | None = None
    keys: Callable[[Callable[[str], str]], dict[str, str]] | None = None
    # the fields it adds to the items it got and gives on; None: its items are its own. `more`: there its item holds those alone
    adds: tuple[str, ...] | None = None
    more: bool = False
    # n8n's name of a file of its item -> the one here, "*" for whatever its name was; and the params that name a file of
    # the item it gets, with n8n's value
    files: dict[str, str] = field(default_factory=dict)
    file_params: dict[str, Any] = field(default_factory=dict)
    then: Made | None = None  # a second step behind it, for what one here does not do


Mapper = Callable[[dict[str, Any], float, Said], "Made | None"]


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def whole(value: Any, low: int, high: int, default: int) -> int:
    """A whole number from `low` to `high`, the nearest there is; `default` for what is none (Infinity too)."""
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(low, min(high, number))


def rows_of(given: dict[str, Any], setting: str, name: str) -> list[dict[str, Any]]:
    """The rows of a setting, which holds them under one more name; an empty one for what is no row."""
    return [as_dict(row) for row in as_list(as_dict(given.get(setting)).get(name))]


def chosen(given: Any) -> Any:
    """The value of a setting that is chosen in a list there, or typed."""
    return given.get("value") if isinstance(given, dict) else given


def pairs(rows: Any, said: Said, name: str) -> list[dict[str, str]]:
    """The names and the values of the rows, each of which an expression may give."""
    return [{"name": said.text(row.get("name", ""), name), "value": said.text(row.get("value", ""), name)}
            for row in as_list(rows) if isinstance(row, dict)]


def names_of(given: Any, said: Said, param: str) -> list[str]:
    """Names of fields: a text separated by commas, or rows of an older version; what an expression gives is one."""
    if isinstance(given, dict):
        rows = given.get("fields") or given.get("values")
        given = written_names(str(as_dict(row).get("fieldName") or "") for row in as_list(rows))
    given = said.text(given or "", param)
    return [given.strip()] if "{{" in given else names(given)


def item_file(made: Made, param: str, named: Any, said: Said) -> None:
    """A param naming a file of the item, n8n's name kept for flowyard/foreign/after.py to rename."""
    made.params[param] = made.file_params[param] = said.text(named, param)
