# SPDX-License-Identifier: AGPL-3.0-or-later
"""The expressions of a workflow exported from n8n (plan 79), rewritten as Flowyard's (Jinja; flowyard/engine/
expressions.py): a value starting with "=" holds them in {{ }}. What has a counterpart is rewritten (the item's data,
another step's first or last item, the files' names, now, the run, the workflow, the item's index, the operators and a
few text methods); a part still in JavaScript is said (`rewrite` gives it as `left`), never guessed."""
from __future__ import annotations

import json
import re
from typing import Any

BLOCK = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_NAME = r"""(['"])((?:\\.|(?!\1).)*)\1"""  # a quoted step name


def _step(match: re.Match[str], index: int) -> str:
    return f"steps[{json.dumps(match[2])}][{index}]"


RULES: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"\$\(\s*" + _NAME + r"\s*\)\s*\.\s*(?:item|first\(\s*\))\s*\.\s*json"), lambda m: _step(m, 0)),
    (re.compile(r"\$\(\s*" + _NAME + r"\s*\)\s*\.\s*last\(\s*\)\s*\.\s*json"), lambda m: _step(m, -1)),
    (re.compile(r"\$node\s*\[\s*" + _NAME + r"\s*\]\s*\.\s*json"), lambda m: _step(m, 0)),
    (re.compile(r"\$input\s*\.\s*item\s*\.\s*json"), "json"),
    (re.compile(r"\$input\s*\.\s*first\(\s*\)\s*\.\s*json"), "items[0]"),
    (re.compile(r"\$input\s*\.\s*last\(\s*\)\s*\.\s*json"), "items[-1]"),
    (re.compile(r"\$input\s*\.\s*all\(\s*\)\s*\.\s*length\b"), "items|length"),
    (re.compile(r"\$json\b"), "json"),
    (re.compile(r"\$binary\b"), "binary"),
    (re.compile(r"\$now\b"), "now"),
    (re.compile(r"\$execution\s*\.\s*id\b"), "execution.id"),
    (re.compile(r"\$workflow\s*\.\s*(id|name)\b"), r"workflow.\1"),
    (re.compile(r"\$itemIndex\b"), "index"),
    (re.compile(r"(\bbinary(?:\.\w+|\[[^\]]+\]))\.fileName\b"), r"\1.name"),
    (re.compile(r"(\bbinary(?:\.\w+|\[[^\]]+\]))\.mimeType\b"), r"\1.mime"),
    (re.compile(r"(\bbinary(?:\.\w+|\[[^\]]+\]))\.fileSize\b"), r"\1.size"),
    (re.compile(r"!=="), "!="),
    (re.compile(r"==="), "=="),
    (re.compile(r"\s*&&\s*"), " and "),
    (re.compile(r"\s*\|\|\s*"), " or "),
    (re.compile(r"\.toLowerCase\(\s*\)"), ".lower()"),
    (re.compile(r"\.toUpperCase\(\s*\)"), ".upper()"),
    (re.compile(r"\.trim\(\s*\)"), ".strip()"),
    (re.compile(r"\.length\b(?!\s*\()"), "|length"),
)
# What has no counterpart here: what is left of n8n's own ($…), arrows, optional chaining, template
# strings, a "not", a choice (a ? b : c), statements and the methods and objects of JavaScript
LEFT = re.compile(r"\$|=>|\?\.|`|!(?!=)|\?|;|\b(?:new|let|const|var|function|return|typeof)\b"
                  r"|\b(?:Math|JSON|Object|Array|DateTime|Date|Number|String|parseInt|parseFloat)\b"
                  r"|\.(?:map|filter|find|reduce|join|includes|some|every|forEach|slice|splice|indexOf|"
                  r"toString|toFixed|toISO\w*|format|plus|minus|keys|values|entries|concat|replace\w*)\s*\(")


def _expression(source: str) -> tuple[str, bool]:
    for pattern, replacement in RULES:
        source = pattern.sub(replacement, source)
    return source, bool(LEFT.search(_without_strings(source)))


def _without_strings(source: str) -> str:
    """The expression without its quoted texts: a "?" or "$" inside one is text, not JavaScript."""
    return re.sub(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*\"""", '""', source)


def rewrite(value: Any) -> tuple[Any, bool]:
    """(the value as Flowyard takes it, whether JavaScript is left in it): a text starting with "=" is n8n's
    expression (its {{ }} rewritten, the "=" dropped); anything else is a plain value, as it is."""
    if not isinstance(value, str) or not value.startswith("="):
        return value, False
    left = False

    def one(match: re.Match[str]) -> str:
        nonlocal left
        made, still = _expression(match[1])
        left = left or still
        return "{{" + made + "}}"

    return BLOCK.sub(one, value[1:]), left


def json_template(text: Any) -> Any:
    """A JSON body written as text with {{ }} in it (Flowyard's, already rewritten) as JSON whose texts hold the
    expressions (Flowyard evaluates them inside a JSON parameter), so it goes as JSON, not as one string; a {{ }} in
    place of a whole value stays one expression (its type kept). The text as it is when it is no such JSON."""
    if not isinstance(text, str):
        return text
    held: list[str] = []

    def hold(match: re.Match[str]) -> str:
        held.append(match[0])
        return f"@@{len(held) - 1}@@"

    marked = BLOCK.sub(hold, text)
    for candidate in (marked, re.sub(r'(?<!")@@(\d+)@@(?!")', r'"@@\1@@"', marked)):
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        return _back(parsed, held)
    return text


def _back(value: Any, held: list[str]) -> Any:
    if isinstance(value, str):
        return re.sub(r"@@(\d+)@@", lambda match: held[int(match[1])], value)
    if isinstance(value, dict):
        return {_back(key, held): _back(one, held) for key, one in value.items()}
    if isinstance(value, list):
        return [_back(one, held) for one in value]
    return value
