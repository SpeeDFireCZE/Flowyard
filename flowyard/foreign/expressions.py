# SPDX-License-Identifier: AGPL-3.0-or-later
"""The values of a workflow exported from n8n (plan 79) as Flowyard's: one starting with "=" holds expressions in {{ }}
(written.py has what stands in one), any other is a text as it is, whatever braces are in it. A sum of texts becomes a
text with {{ }} in it, and JSON written as a text becomes JSON whose texts hold the expressions."""
from __future__ import annotations

import itertools
import json
import re
import secrets
from typing import Any, NamedTuple

from .. import definitions, strict_json
from ..engine.expressions import MAX_EXPRESSIONS, split
from . import written
from .javascript import Literal, Many, Named, NotRead, Row
from .texts import as_words, in_blocks, over_texts, quoted
from .written import LIST, NOTHING, NUMBERS, OBJECT, RECKONED, TEXT, YES_NO, Written

_JSON_TEXT = r'"(?:[^"\\]|\\.)*(?:"|\\?\Z)'  # one whose end is missing reaches to the end of its source
# what a value is to be, the filter that makes it so, and the kinds that are so already; "kept": nothing stays nothing
MADE_BY = {"text": ("text", (TEXT,)), "text, kept": ("text(none)", (TEXT, NOTHING)), "number, kept": ("number(none)", (*NUMBERS, NOTHING)), "yes or no": ("fromjson", (YES_NO,)),
           "json": ("fromjson", (OBJECT, LIST, *NUMBERS, YES_NO, NOTHING))}


class Rewritten(NamedTuple):
    value: Any  # as Flowyard takes it
    left: bool = False  # whether JavaScript is left in it


class _Left(NamedTuple):
    """An expression nobody here can write: as it is there, the data in it by their names here."""
    text: str


Piece = str | Written | _Left  # of a text: words, or an expression


def _written(source: str) -> Written | _Left:
    try:
        return written.written(source)
    except NotRead:
        return _Left(written.left_over(source))


def _alone(one: Written, to: str | None = None) -> str:
    """The expression by itself: what it gives keeps its kind, or is made one of the kind asked `to`."""
    if to is not None and one.kind not in MADE_BY[to][1]:
        one = one.through(MADE_BY[to][0], to)
    elif one.kind == RECKONED:
        one = one.through("number", RECKONED)
    return "{{ " + one.text + " }}"


def _between_words(piece: Piece) -> str:
    """The same in a text."""
    if isinstance(piece, str):
        return as_words(piece)
    if isinstance(piece, _Left):
        return "{{" + piece.text + "}}"
    return _alone(piece, TEXT if piece.added else None)


def _in_words(pieces: list[Piece]) -> str:
    made: list[str] = []
    for piece in pieces:
        text = _between_words(piece)
        if text.startswith("{{ ") and made and made[-1].endswith("{"):  # {{{ is read in another way
            made[-1] = made[-1][:-1] + '{{ "{" }}'
        made.append(text)
    return "".join(made)


def _apart(one: Written) -> list[Piece]:
    """The parts of a text that is put together: "Order " + $json.id is Order {{ json.id }}."""
    return [part.says if isinstance(part.says, str) else part for part in one.parts]


def _says_words(pieces: list[Piece]) -> bool:
    """Whether they stay a text: one expression between blanks alone gives its own kind here."""
    return sum(not isinstance(piece, str) for piece in pieces) > 1 or any(isinstance(piece, str) and piece.strip() for piece in pieces)


def _pieces(text: str) -> list[Piece]:
    found: list[Piece] = []

    def put(piece: Piece) -> str:
        if piece != "":
            found.append(piece)
        return ""

    in_blocks(text, lambda source: put(_written(source)), put)
    return found


def by_expression(given: Any) -> bool:
    return isinstance(given, str) and given.startswith("=")


def rewrite(value: Any, *, to: str | None = None) -> Rewritten:
    """The value as Flowyard takes it. `to`: what it is to be (MADE_BY), whatever an expression gives."""
    if not by_expression(value):
        return Rewritten(as_words(value) if isinstance(value, str) and "{{" in value else value)
    text = value[1:]
    if (many := text.count("{{")) == 0:
        return Rewritten(text)
    if many > MAX_EXPRESSIONS:  # no text of so many is worked out here
        return Rewritten(text, True)
    pieces = _pieces(text)
    left = any(isinstance(piece, _Left) for piece in pieces)
    if not _says_words(pieces):
        [one] = [piece for piece in pieces if not isinstance(piece, str)] or [""]
        if not isinstance(one, Written):
            return Rewritten(_between_words(one), left)
        if (to is None or to.startswith(TEXT)) and one.parts and _says_words(_apart(one)):
            return Rewritten(_in_words(_apart(one)), left)
        return Rewritten(_alone(one, to), left)
    if to is None or to.startswith(TEXT) or left:
        return Rewritten(_in_words(pieces), left)
    return Rewritten(_alone(written.joined([_literal(piece) if isinstance(piece, str) else piece for piece in pieces]), to))


def _literal(text: str) -> Written:
    return Written(quoted(text), kind=TEXT, says=text)


# --- JSON ---------------------------------------------------------------------------------------------------------------

def _data(node: Any) -> Any:
    """What an expression gives as JSON whose texts hold the expressions: a list and an object in it are taken apart."""
    if isinstance(node, Named) and all(isinstance(name, Literal) for name, _value in node.pairs):
        return {str(name.value): _data(value) for name, value in node.pairs}
    if isinstance(node, Many):
        return [*map(_data, node.parts)]
    if isinstance(node, Literal):
        return as_words(node.value) if isinstance(node.value, str) and "{{" in node.value else node.value
    return _alone(written.write(node))


def _of_one(node: Any) -> Any:
    """The JSON one expression gives: data, or a text whose JSON is read there at once. NotRead for what has none here."""
    node = written.unwrapped(node)
    if isinstance(node, (Named, Many)):
        return _data(node)
    return _alone(written.write(node), "json")


def _sum_of_texts(node: Any) -> list[Any] | None:
    """The parts of "{…" + a + "…}", a JSON text put together; None for any other expression."""
    if isinstance(node, Row) and node.sign == "+" and any(isinstance(one, Literal) and isinstance(one.value, str) for one in node.parts[:2]):
        return [one.value if isinstance(one, Literal) and isinstance(one.value, str) else one for one in node.parts]
    return None


def _node(source: str) -> Any:
    """The tree of an expression that can be written here, else what is _Left of it."""
    try:
        node = written.tree(source)
        written.write(node)
    except NotRead:
        return _Left(written.left_over(source))
    return node


def rewrite_json(given: Any) -> Rewritten:
    """JSON written as a text: as data whose texts hold its expressions (Flowyard works them out inside a JSON setting), so it
    goes as JSON, not as one text. A {{ }} between quotes gives a text; one in place of a value the value whole, also where it is
    written as JSON there. What is JSON only once it is put together is read as such by the filter fromjson."""
    if not isinstance(given, str):
        return Rewritten(over_texts(given, lambda text: rewrite(text).value))
    if not by_expression(given):
        return Rewritten(over_texts(_shallow(strict_json.loads(given)), lambda text: as_words(text) if "{{" in text else text, keys=True))
    pieces: list[Any] = []

    def put(piece: Any) -> str:
        pieces.append(piece)
        return ""

    in_blocks(given[1:], lambda source: put(_node(source)), put)
    pieces = [piece for piece in pieces if piece != ""]
    [one, *more] = [piece for piece in pieces if not isinstance(piece, str)] or [None]
    if one is not None and not more and not any(isinstance(piece, str) and piece.strip() for piece in pieces):
        if isinstance(one, _Left):
            return Rewritten(_between_words(one), True)
        if (parts := _sum_of_texts(one)) is None:
            return Rewritten(_of_one(one))
        pieces = parts
    left = any(isinstance(piece, _Left) for piece in pieces)
    return Rewritten(_template(pieces), left)


def _shallow(data: Any) -> Any:
    if definitions.too_deep(data, definitions.MAX_JSON_DEPTH):
        raise ValueError
    return data


def _template(pieces: list[Any]) -> Any:
    sign = secrets.token_hex(8)  # a mark no text of the file can hold
    mark = re.compile(f"@{sign}-([0-9]+)@")
    marked = "".join(piece if isinstance(piece, str) else f"@{sign}-{number}@" for number, piece in enumerate(pieces))
    # one outside of the texts stands in place of a value
    whole = re.sub(f"{_JSON_TEXT}|{mark.pattern}", lambda found: f'"={found[0]}"' if found[1] else found[0], marked, flags=re.DOTALL)

    def in_text(found: re.Match[str]) -> str:
        piece = pieces[int(found[1])]
        return _between_words(piece if isinstance(piece, _Left) else written.write(piece))

    def put(text: str) -> Any:
        if text.startswith("=") and (alone := mark.fullmatch(text, 1)):
            piece = pieces[int(alone[1])]
            if isinstance(piece, _Left):
                return _between_words(piece)
            if not isinstance(written.unwrapped(piece), (Named, Many)) and written.write(written.unwrapped(piece)).kind == TEXT:
                raise ValueError  # it may write more than one value, or a part of one
            return _of_one(piece)
        if alone := mark.fullmatch(text):  # between quotes: a text, whatever it gives
            piece = pieces[int(alone[1])]
            return _between_words(piece) if isinstance(piece, _Left) else _alone(written.write(piece), TEXT)
        between = mark.split(text)
        return "".join(as_words(one) if number % 2 == 0 else in_text(mark.fullmatch(f"@{sign}-{one}@")) for number, one in enumerate(between))

    try:
        found = over_texts(_shallow(strict_json.loads(whole)), put, keys=True)
    except (ValueError, TypeError):  # a name that is no text
        if any(isinstance(piece, _Left) for piece in pieces):
            return _in_words([piece if isinstance(piece, (str, _Left)) else written.write(piece) for piece in pieces])
        return _alone(written.joined([_literal(piece) if isinstance(piece, str) else written.write(piece) for piece in pieces]), "json")
    return found


def as_expression(value: Any) -> str:
    """Data whose texts may hold {{ }} as the inside of one expression."""
    if isinstance(value, dict):
        made = "{" + ", ".join(f"{quoted(name)}: {as_expression(one)}" for name, one in value.items()) + "}"
        return made[:-1] + " }" if made.endswith("}}") else made  # two braces would end the expression
    if isinstance(value, list):
        return "[" + ", ".join(map(as_expression, value)) + "]"
    if value is None:
        return "none"
    if not isinstance(value, str):
        return json.dumps(value)
    words, expressions = split(value)
    if not expressions:
        return quoted(value)
    if len(expressions) == 1 and not "".join(words):
        return f"({expressions[0][2:-2].strip()})"
    parts = []
    for text, one in itertools.zip_longest(words, expressions):
        parts += [quoted(text)] if text else []
        parts += [f"({one[2:-2].strip()})|text"] if one else []
    return " ~ ".join(parts)
