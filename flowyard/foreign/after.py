# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a converted workflow from n8n (plan 79) needs once its connections are known: Flowyard's HTTP Request gives
{status, headers, body} where n8n's gives the body itself, and its answer's file is always "file" where n8n's is named
(by default "data"); and a step may have got another name. So, in the {{ }} of the steps it leads to, `json.…` reads
`json.body.…`; anywhere, `steps["Call"][0].…` reads `steps["Call"][0].body.…`; and a file named as n8n named the answer's
file is "file". Code keeps its code: it is said to be checked (flowyard/foreign/steps.py)."""
from __future__ import annotations

import json
import re
from typing import Any

from .expressions import QUOTED, in_blocks
from .steps import Made

STEP = re.compile(r'steps\["((?:\\.|[^"\\])*)"\]\[(-?\d+)\]')
JSON = re.compile(r"(?<![\w.$\"'\]])json\b")
UNTOUCHED = ("code",)  # its code is the user's to check


def _outside_quotes(source: str, change: Any) -> str:
    """`change` on the expression's code, never on its texts in quotes: 'application/json' stays (code review of
    1.2.0, I6)."""
    parts, at = [], 0
    for match in QUOTED.finditer(source):
        parts += [change(source[at:match.start()]), match[0]]
        at = match.end()
    return "".join([*parts, change(source[at:])])


def _in_blocks(value: Any, change: Any) -> Any:
    if isinstance(value, str):
        return in_blocks(value, lambda source: "{{" + change(source) + "}}")
    if isinstance(value, dict):
        return {key: _in_blocks(one, change) for key, one in value.items()}
    if isinstance(value, list):
        return [_in_blocks(one, change) for one in value]
    return value


def adjust(steps: list[dict[str, Any]], made: dict[str, Made], edges: list[dict[str, str]], names: dict[str, str]) -> None:
    """`made`: by step id; `names`: n8n's of each step -> the one it got here; the steps' params changed in place."""
    calls = {step["name"] for step in steps if step["type"] == "httpRequest"}
    by_id = {step["id"]: step for step in steps}
    before: dict[str, set[str]] = {}
    for edge in edges:
        before.setdefault(edge["to"], set()).add(edge["from"])

    def called(match: re.Match[str]) -> str:
        try:
            given = json.loads(f'"{match[1]}"')
        except ValueError:  # no name n8n could give: left as it is (code review of 1.2.0, I5)
            return match[0]
        name = names.get(given, given)
        return f"steps[{json.dumps(name, ensure_ascii=False)}][{match[2]}]" + (".body" if name in calls else "")

    for step in steps:
        if step["type"] in UNTOUCHED:
            continue
        sources = [by_id[one] for one in before.get(step["id"], ())]
        after_calls = bool(sources) and all(source["type"] == "httpRequest" for source in sources)
        files = {made[source["id"]].answer_file for source in sources}
        step["params"] = _in_blocks(step["params"], lambda source: _outside_quotes(
            STEP.sub(called, source), lambda code: JSON.sub("json.body", code) if after_calls else code))
        if len(files) == 1 and None not in files and after_calls:
            _renamed_file(step, made[step["id"]], files.pop())


def _renamed_file(step: dict[str, Any], made: Made, named: Any) -> None:
    """The answer's file of the call before is "file", the only file it gives: every param naming a file of the item,
    and binary.<its name in n8n>."""
    for param in made.file_params:
        step["params"][param] = "file"
    if isinstance(named, str) and re.fullmatch(r"\w+", named):
        pattern = re.compile(rf"\bbinary\.{named}\b|\bbinary\[\s*(['\"]){named}\1\s*\]")
        step["params"] = _in_blocks(step["params"], lambda source: pattern.sub("binary.file", source))
