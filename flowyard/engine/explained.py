# SPDX-License-Identifier: AGPL-3.0-or-later
"""Why an expression could not be read, in words for whoever wrote it and in their language (the owner, 28. 12.): a field that is not
in the data was "Undefined is not safely callable", and what somebody used to JavaScript writes an unexpected character."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from jinja2 import ChainableUndefined, Undefined
from jinja2.utils import missing

from ..i18n_keys import N_
from .limits import ExpressionError

MOST = 80  # letters of a name in what is said
SHOWN = 50  # of a value
LOOKED_AT = 2000  # letters of an expression, for a sign of JavaScript
NOT_IN_DATA = N_("There is no “{name}” in the data.")
NOT_IN_LIST = N_("The list has no element {name}.")
NOT_KNOWN = N_("“{name}” is not known in an expression.")
EMPTY_BEFORE = N_("The value before “{name}” is empty.")
EMPTY = N_("The value is empty: there is nothing to work with.")
NUMBER_HAS_NOT = N_("A number has no “{name}”.")
HAS_NOT = {str: N_("A text has no “{name}”."), list: N_("A list has no “{name}”."), int: NUMBER_HAS_NOT, float: NUMBER_HAS_NOT}
OTHER_HAS_NOT = N_("This value has no “{name}”.")
NO_FUNCTION = N_("What is before the parentheses is a value, not a function.")
NO_JSON = N_("“{value}” is not JSON.")
NOT_A_NUMBER = N_("“{value}” is not a number.")
MIXED = N_("Values of different kinds cannot be sorted together.")
NO_COMPARE = N_("Lists and objects cannot be compared here.")
NO_LIST = N_("A list is needed here, but the value is not one.")
JOINED = N_("Join texts with “~”, not “+”.")
CHANGES = N_("“{name}” would change the data; an expression only reads it.")
CHANGING = frozenset({"fill", "push", "splice", "unshift"})  # of JavaScript; Python's are known to the sandbox
ARROW = N_("“=>” is JavaScript. Go through a list with a filter, such as json.rows | map(attribute=\"id\"), or with the step Code.")
SIGN = N_("“{sign}” is JavaScript: write “{instead}” here.")
SIGNS = {"===": "==", "!==": "!=", "&&": "and", "||": "or", "?.": ".", "??": '| default("x", true)', "`": '"a " ~ json.b',
         "?": "1 if json.a else 2", "!": "not"}
_LAST_WORD = re.compile(r"\s*(?:\s|\A)\S*\Z")
_SIGN = re.compile(r"=>|===|!==|&&|\|\||\?\.|\?\?|`|\?|!(?!=)")
_TEXTS = re.compile(r"'(?:[^'\\]|\\[\s\S])*+(?:'|\\?\Z)|\"(?:[^\"\\]|\\[\s\S])*+(?:\"|\\?\Z)")
# What Python says of a value of the wrong kind, and what is said instead
_OF_TYPE = [(re.compile(pattern), message) for pattern, message in (
    (r"^'<' not supported between instances of ", MIXED), (r"^unhashable type: '(?:dict|list)'", NO_COMPARE), (r"NoneType", EMPTY),
    (r"^'(?:int|float|bool|datetime\.datetime)' object is not (?:iterable|reversible)"
     r"|^object of type '(?:int|float|bool|datetime\.datetime)' has no len", NO_LIST),
    (r"^can only concatenate str |^unsupported operand type\(s\) for \+: '(?:int|float)' and 'str'", JOINED))]


def begun(value: Any, most: int) -> str:
    """The beginning of what a value writes, for what is said of it: as many whole words as `most` letters hold, and … A part of a secret
    nobody would find any more, to hide it (runs/records.kept_error)."""
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= most else _LAST_WORD.sub("", text[:most + 1]) + "…"


class Explained(ExpressionError):
    """`message` is a translation key and `values` fill it; `source`: the expression, as it is shown (expressions.py)."""

    source = ""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message.format(**values))
        self.message, self.values = message, values

    def said(self) -> dict[str, Any]:
        """As the values of a sentence with a place for {source} and {why_said}."""
        return {**self.values, "source": self.source, "why_said": self.message}


def of_nothing(asked: Undefined) -> Explained:
    """What was not there, of what something is asked."""
    owner, name = asked._undefined_obj, asked._undefined_name
    if name is None:
        return Explained(EMPTY)
    named = begun(name, MOST)
    if owner is missing:
        return Explained(NOT_KNOWN, name=named)
    if isinstance(owner, Mapping):
        return Explained(NOT_IN_DATA, name=named)
    if owner is None:
        return Explained(EMPTY_BEFORE, name=named)
    if not isinstance(name, str):
        return Explained(NOT_IN_LIST, name=named)
    return Explained(CHANGES if name in CHANGING else HAS_NOT.get(type(owner), OTHER_HAS_NOT), name=named)


def of_javascript(source: str) -> Explained | None:
    """The sign of JavaScript in an expression that does not read as one of Flowyard's."""
    found = _SIGN.search(_TEXTS.sub("", source[:LOOKED_AT]))
    if found is None:
        return None
    return Explained(ARROW) if found[0] == "=>" else Explained(SIGN, sign=found[0], instead=SIGNS[found[0]])


def of_type(error: TypeError) -> Explained | None:
    """A mistake of Python's said for whoever wrote no Python; None for one that is said as it is."""
    said = str(error)
    return next((Explained(message) for pattern, message in _OF_TYPE if pattern.search(said)), None)


def _refuse(asked: Undefined, *_args: Any, **_kwargs: Any) -> Any:
    raise of_nothing(asked)


class NotThere(ChainableUndefined):
    """What is not there. A field of it is not there either; whatever else is done with it says what is missing."""

    __slots__ = ()
    locals().update({name: _refuse for name, one in vars(Undefined).items()
                     if one is Undefined._fail_with_undefined_error and name not in vars(ChainableUndefined)})
