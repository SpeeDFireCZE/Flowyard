# SPDX-License-Identifier: AGPL-3.0-or-later
"""The expressions of a workflow exported from n8n (plan 79), rewritten as Flowyard's (Jinja; flowyard/engine/
expressions.py): a value starting with "=" holds them in {{ }}. What has a counterpart is rewritten (the item's data,
another step's first or last item, the files' names, now, the run, the workflow, the item's index, the operators and a
few text methods); a part still in JavaScript is said (`rewrite` gives it as `left`), never guessed.

A file is anybody's, and Python's `re` holds the whole server while it matches: every pattern here takes time with the
length of its text. Eighty thousand braces kept everybody waiting for half a minute, sixty backslashes for ever (audit of
24. 12. 2026)."""
from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable
from typing import Any

from .. import definitions, strict_json

# A text in quotes, as written; one whose end is missing reaches to the end of its source
QUOTED = re.compile(r"""'(?:[^'\\]|\\.)*(?:'|\\?\Z)|"(?:[^"\\]|\\.)*(?:"|\\?\Z)""", re.DOTALL)
_NAME = r"""(['"])((?:\\.|(?!\1)[^\\])*)\1"""  # a quoted step name; a \\ is read in one way only
_ESCAPED = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|x([0-9A-Fa-f]{2})|(.))", re.DOTALL)
_SIGNS = {"n": "\n", "r": "\r", "t": "\t"}


def _step(match: re.Match[str], index: int) -> str:
    """The step by its name as it is: the backslash of 'Joe\\'s list' is JavaScript's, no part of the name."""
    name = _ESCAPED.sub(lambda sign: chr(int(sign[1] or sign[2], 16)) if sign[1] or sign[2] else _SIGNS.get(sign[3], sign[3]), match[2])
    return f"steps[{json.dumps(name, ensure_ascii=False)}][{index}]"


# Another step by its name in quotes; then, never in a text in quotes, the rest
NAMED: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"\$\(\s*" + _NAME + r"\s*\)\s*\.\s*(?:item|first\(\s*\))\s*\.\s*json"), lambda m: _step(m, 0)),
    (re.compile(r"\$\(\s*" + _NAME + r"\s*\)\s*\.\s*last\(\s*\)\s*\.\s*json"), lambda m: _step(m, -1)),
    (re.compile(r"\$node\s*\[\s*" + _NAME + r"\s*\]\s*\.\s*json"), lambda m: _step(m, 0)),
)
RULES: tuple[tuple[re.Pattern[str], str], ...] = (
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
    *((re.compile(rf"(\bbinary(?:\.\w+|\[[^\]]{{1,200}}\]))\.{theirs}\b"), rf"\1.{ours}")
      for theirs, ours in (("fileName", "name"), ("mimeType", "mime"), ("fileSize", "size"))),
    (re.compile(r"!=="), "!="),
    (re.compile(r"==="), "=="),
    (re.compile(r"(?:(?<!\s)\s+)?&&\s*"), " and "),
    (re.compile(r"(?:(?<!\s)\s+)?\|\|\s*"), " or "),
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
    """The expression rewritten, and whether JavaScript is left in it: also one with a quote that has no end."""
    for pattern, replacement in NAMED:
        source = pattern.sub(replacement, source)
    texts: list[str] = []  # 'a && b' in quotes is a text, not two conditions

    def hold(match: re.Match[str]) -> str:
        texts.append(match[0])
        return f'"{len(texts) - 1}"'

    code = QUOTED.sub(hold, source)
    for pattern, put in RULES:
        code = pattern.sub(put, code)
    left = LEFT.search(code) or any(len(text) < 2 or text[-1] != text[0] for text in texts)
    return re.sub(r'"([0-9]+)"', lambda match: texts[int(match[1])], code), bool(left)


def in_blocks(text: str, change: Callable[[str], str]) -> str:
    """The text with what stands in each of its {{ }} changed."""
    made, at = [], 0
    while (start := text.find("{{", at)) >= 0 and (end := text.find("}}", start + 2)) >= 0:
        made += [text[at:start], change(text[start + 2:end])]
        at = end + 2
    return "".join([*made, text[at:]])


def rewrite(value: Any) -> tuple[Any, bool]:
    """(the value as Flowyard takes it, whether JavaScript is left in it): a text starting with "=" is n8n's
    expression (its {{ }} rewritten, the "=" dropped); anything else is a plain value, as it is."""
    if not isinstance(value, str) or not value.startswith("="):
        return value, False
    left = False

    def one(source: str) -> str:
        nonlocal left
        made, still = _expression(source)
        left = left or still
        return "{{" + made + "}}"

    return in_blocks(value[1:], one), left


def json_template(text: Any) -> Any:
    """A JSON body written as text with {{ }} in it (Flowyard's, already rewritten) as JSON whose texts hold the
    expressions (Flowyard evaluates them inside a JSON parameter), so it goes as JSON, not as one string; a {{ }} in
    place of a whole value stays one expression (its type kept). The text as it is when it is no such JSON."""
    if not isinstance(text, str):
        return text
    held: dict[str, str] = {}
    sign = secrets.token_hex(8)  # a mark no text of the file can hold

    def hold(source: str) -> str:
        held[f"@{sign}-{len(held)}@"] = "{{" + source + "}}"
        return next(reversed(held))

    marked, mark = in_blocks(text, hold), re.compile(f"@{sign}-[0-9]+@")
    for candidate in (marked, re.sub(f'(?<!")({mark.pattern})(?!")', r'"\1"', marked)):
        try:
            parsed = strict_json.loads(candidate)
        except ValueError:
            continue
        if definitions.too_deep(parsed, definitions.MAX_JSON_DEPTH):
            break  # no step takes it: it stays the text it was
        return _back(parsed, lambda source: mark.sub(lambda match: held[match[0]], source))
    return text


def _back(value: Any, put: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return put(value)
    if isinstance(value, dict):
        return {put(key): _back(one, put) for key, one in value.items()}
    return [_back(one, put) for one in value] if isinstance(value, list) else value
