# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code (plan 37; spec 2026-12-04 Akamai and Code, B; the owner, 4. 12.): a few lines of JavaScript over the items,
run in QuickJS (quickjs-ng), which has no files, network, modules, timers or anything of Flowyard's process (checked
4. 12.: std, os, fetch and require are undefined, import() is refused), in a process of its own for a step's items
(apart.py with code_child.py): QuickJS's own time limit counts the CPU of the whole process, and the answer's JSON was
made past it.

- Once for all items: `items` (the input's data) and `files` (each item's files: id, name, mime, size) -> an array;
  each element an object (the item's data) or {json, binary} whose files are the input's, by their id.
- For each item: `item`, `index`, `files` -> an object, an array of objects (several items) or null (none); each new
  item keeps the input item's files.
- Both see `steps` (the data of the steps before, by name, as {{ }} has them), `env` ("production" or "uat") and `vars`
  (the project's variables). The steps' data and the variables go there only when the code asks for them: 20 MB of data
  in the steps before broke every Code step (audit of 24. 12. 2026).
- JavaScript has only floating-point numbers, exact to 2**53: a longer whole number goes in as its text, or an id would
  come back as another one."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from ..masking import cut
from ..whole_numbers import is_number
from .apart import Apart
from .base import MAX_LOG_LINES, NodeType, ProjectVars, StepContext

CHILD = Path(__file__).with_name("code_child.py")
MEMORY = 256 * 2**20  # what 64 MB of items take as JavaScript has them, mostly
MAX_CODE = 100_000
MAX_ITEMS = 100_000  # the walk's own caps (engine/walk.py), refused before they cross
MAX_CHARS = 64 * 2**20
STARTUP = 10.0  # seconds a sandbox may take to start
LIMITS = (1, 60)
EXAMPLE = "// items: the input's data. Return the new items.\nreturn items.map(item => ({ ...item, checked: true }));"
FAILED = N_("The code failed on line {line}: {detail}")
FAILED_SOMEWHERE = N_("The code failed: {detail}")
TOO_LONG = N_("The code ran longer than its time limit.")
TOO_MUCH_MEMORY = N_("The code used more than 256 MB of memory.")
TOO_DEEP = N_("The code called itself too deep.")
TOO_MANY = N_("The code returned more than 100 000 items or about 64 MB.")
ASYNC = N_("The code returns its items, not a promise: it runs without async.")
GONE = N_("The code's sandbox stopped.")
NOT_A_LIST = N_("Once for all items, the code returns an array of objects.")
NOT_AN_OBJECT = N_("Each item the code returns is an object (or null for none, For each item).")
CODE_TOO_LONG = N_("The code has at most 100 000 characters.")
SYNTAX = N_("Line {line}, column {column}: {detail}")  # the engine's own words (plan 81)
UNFINISHED = N_("Line {line}, column {column}: the code ends here before it is whole; a bracket or a quote is not closed.")
BAD_TIME_LIMIT = N_("1 to 60 seconds.")
MODES = {"all": N_("Once for all items"), "each": N_("For each item")}
NAMES = {"all": ["items", "files", "steps", "env", "vars"], "each": ["item", "index", "files", "steps", "env", "vars"]}
NOTHING = object()  # the code returned undefined, a function or a symbol
KINDS = {"memory": TOO_MUCH_MEMORY, "time": TOO_LONG, "deep": TOO_DEEP, "promise": ASYNC, "too_many": TOO_MANY,
         "too_big": TOO_MANY}


VARS_CLOSED = "flowyard: the project's variables are closed to this run"  # what `vars` throws then (code_child)
LINE_KEPT = 5000  # characters of a console's line, cut to what a record holds once its secrets are masked (workers.py)
EXACT = 2**53 - 1
LONG = re.compile(r"[0-9]{16}")
LONG_NUMBER = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|(?<![0-9.])-?[0-9]{16,}(?![0-9.eE])')  # a text is gone over whole


def _to_js(value: Any) -> str:
    """The value as JSON for JavaScript, a whole number past EXACT as a text."""
    given = json.dumps(value)
    return given if not LONG.search(given) else LONG_NUMBER.sub(
        lambda found: found[0] if found[0].startswith('"') or abs(int(found[0])) <= EXACT else f'"{found[0]}"', given)


def _asks(code: str, name: str) -> bool:
    """Whether the code may read `name`: it says so, or can come to it without saying it."""
    return any(one in code for one in (name, "arguments", "eval"))


def _setup(code: str, names: list[str], **more: Any) -> dict[str, Any]:
    return {"code": code, "names": names, "steps": "{}", "vars": "{}", "env": "uat", "memory": MEMORY,
            "max_lines": MAX_LOG_LINES, "max_line": LINE_KEPT, "max_items": MAX_ITEMS, "max_chars": MAX_CHARS, **more}


class Sandbox:
    """The engine for a step's items (nodes/code_child.py): set up once, then a call at a time."""

    def __init__(self, ctx: StepContext, code: str, names: list[str], *, shown: bool = True) -> None:
        # `shown` False (a custom step's script, plan 59): neither the other steps' data nor the project's variables.
        # Variables that are not the run's to read (13. 12.) fail the code only when it asks for one: `closed`
        given, self.closed = {}, None
        if shown and _asks(code, "vars"):
            try:
                given = dict(ProjectVars(ctx.run))
            except StepFailed as refused:
                self.closed = refused
        self.lines = code.count("\n") + 1
        self.apart = Apart(CHILD, late=TOO_LONG, gone=GONE, large=TOO_MANY)
        self.ended = self.apart.ended
        ready = self.apart.ask(_setup(
            code, names, steps=_to_js(ctx.steps) if shown and _asks(code, "steps") else "{}", env=ctx.run.environment,
            vars=_to_js(given), vars_closed=VARS_CLOSED if self.closed else ""), STARTUP, ctx.pause)
        if ready != ["ready"]:
            raise self._failure(ready)

    def call(self, ctx: StepContext, args: list[Any], seconds: float) -> Any:
        given = self.apart.ask({"args": _to_js(args), "seconds": seconds}, seconds + 0.5, ctx.pause)
        lines, left = given["log"]
        if lines or left:
            ctx.log(lines, left)  # console's lines, kept even when the code threw (plan 39)
        answer = given["answer"]
        if answer[0] == "ok":
            return answer[1]
        if answer[0] == "nothing":
            return NOTHING
        raise self._failure(answer)

    def _failure(self, answer: list[Any]) -> StepFailed:
        """Why the code gave nothing; the next item starts afresh."""
        self.ended()
        if answer[0] != "thrown":
            return StepFailed(KINDS[answer[0]])
        _kind, detail, line, _column = answer
        if self.closed is not None and VARS_CLOSED in detail:
            return self.closed  # the code asked for a variable that is not the run's to read: that sentence
        detail = cut(detail, 300)
        if 1 <= line <= self.lines:  # a line of the code, not of what is around it
            return StepFailed(FAILED, line=line, detail=detail)
        return StepFailed(FAILED_SOMEWHERE, detail=detail)


def sandbox(ctx: StepContext, key: str, code: str, names: list[str], *, shown: bool = True) -> Sandbox:
    """The step's sandbox `key`: kept across its items, made again after one ended."""
    found = ctx.kept.get(key)
    if found is None or not found.ended.alive:
        found = ctx.kept[key] = Sandbox(ctx, code, names, shown=shown)
    return found


def _files(item: dict[str, Any]) -> dict[str, Any]:
    """An item's files as the code sees them: what they are, never their bytes."""
    return {key: {"id": ref.get("id"), "name": ref.get("name"), "mime": ref.get("mime"), "size": ref.get("size")}
            for key, ref in (item.get("binary") or {}).items() if isinstance(ref, dict)}


def _seconds(ctx: StepContext, index: int) -> float:
    """The time limit, never past the run's deadline (and at least 0.1 s). One past LIMITS that is written there, which UAT and
    the editor run too, counts as the nearest."""
    seconds = ctx.raw("time_limit")
    if isinstance(seconds, str):
        seconds = ctx.param("time_limit", index)
    lowest, highest = LIMITS
    seconds = min(max(5.0 if seconds is None else seconds, lowest), highest)
    return max(0.1, min(seconds, ctx.run.deadline - time.monotonic()))


def _code(ctx: StepContext) -> str:
    code = str((ctx.node.get("params") or {}).get("code") or "")  # as written: {{ }} is JavaScript's here
    if len(code) > MAX_CODE:
        raise StepFailed(CODE_TOO_LONG)
    return code


def _item(found: Any, files: dict[str, Any] | None, refs: dict[str, Any]) -> dict[str, Any]:
    """An item the code returned; `files`: For each item's (the input item's), else the input's refs by id: a file the
    code names keeps the input's own ref (what it says of the file is not taken)."""
    if not isinstance(found, dict):
        raise StepFailed(NOT_AN_OBJECT)
    if files is not None:
        return {"json": found, "binary": files} if files else {"json": found}
    if isinstance(found.get("json"), dict) and set(found) <= {"json", "binary"}:
        binary = found.get("binary") if isinstance(found.get("binary"), dict) else {}
        kept = {key: refs[ref.get("id")] for key, ref in binary.items()
                if isinstance(ref, dict) and ref.get("id") in refs}
        return {"json": found["json"], **({"binary": kept} if kept else {})}
    return {"json": found}


class Code(NodeType):
    type = "code"
    label = N_("Code")
    description = N_("Runs a few lines of JavaScript over the items, apart from the server: no files, network or "
                     "modules.")
    group = "data"
    by_item_when = {"param": "mode", "value": "each"}
    params = [
        {"name": "mode", "label": N_("Run"), "kind": "choice", "choices": list(MODES), "choice_labels": MODES,
         "default": "all"},
        {"name": "code", "label": N_("JavaScript"), "kind": "text", "default": EXAMPLE, "required": True, "lines": 12,
         "code": "javascript", "max": MAX_CODE,
         "hint": N_("The body of a function: items (or item and index), files, steps, env and vars; return the new "
                    "items. No files of the server, network or modules. A whole number of more than 15 digits comes in as "
                    "a text.")},
        {"name": "time_limit", "label": N_("Time limit (seconds)"), "kind": "number", "range": (*LIMITS, BAD_TIME_LIMIT), "default": 5,
         "hint": N_("1 to 60 seconds.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        found = sandbox(ctx, "code", _code(ctx), NAMES["all"]).call(
            ctx, [ctx.items_data, [_files(one) for one in ctx.items]], _seconds(ctx, 0))
        if not isinstance(found, list):
            raise StepFailed(NOT_A_LIST)
        refs = {ref.get("id"): ref for one in ctx.items for ref in (one.get("binary") or {}).values()
                if isinstance(ref, dict)}
        return {"main": [_item(one, None, refs) for one in found]}

    @staticmethod
    def run_item(ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        found = sandbox(ctx, "code", _code(ctx), NAMES["each"]).call(
            ctx, [item.get("json", {}), index, _files(item)], _seconds(ctx, index))
        if found is None:
            return []
        files = item.get("binary") or {}
        return [_item(one, files, {}) for one in (found if isinstance(found, list) else [found])]


# The syntax checked as the code is written (plan 81): the same QuickJS as runs, in its process, the code compiled only
CHECK_SECONDS = 3.0  # the whole check, the process's start included
CHECKS_SECONDS = 5.0  # those of all the steps of a definition: what is left over is not told of
OWN_SECONDS = 0.5  # what a code that closes its function early may run meanwhile
UNTOLD_SECONDS = 60.0  # what the check could not tell is asked again after them
CHECKED: OrderedDict[str, tuple[tuple[int, int, str] | None, float]] = OrderedDict()  # by mode and code, and how long; the newest last
MAX_CHECKED = 256
_checked_lock = threading.Lock()


def _compiled(code: str, names: list[str], seconds: float) -> list[Any]:
    """What the engine says of the code: ["ready"], ["thrown", its words, line, column], or that it could not tell
    (StepFailed: out of time). The function is only defined; what a code that closes it early runs, it runs in the
    sandbox."""
    process = Apart(CHILD, late=TOO_LONG, gone=GONE, large=TOO_MANY)
    try:
        return process.ask(_setup(code, names, compile_seconds=OWN_SECONDS), seconds)
    finally:
        process.ended()


def _remember(key: str, found: tuple[int, int, str] | None, seconds: float) -> None:
    with _checked_lock:
        CHECKED[key] = found, time.monotonic() + seconds
        CHECKED.move_to_end(key)
        while len(CHECKED) > MAX_CHECKED:
            CHECKED.popitem(last=False)


def syntax(code: str, mode: str, until: float = math.inf) -> tuple[int, int, str] | None:
    """The code's syntax error (line, column, the engine's words, none for code that ends too early), or None: it
    compiles, or the check could not tell (out of time or memory; past `until` it is not asked at all). The same code is
    checked once (a small cache)."""
    names = NAMES.get(mode, NAMES["all"])
    key = hashlib.sha256(f"{','.join(names)}\n{code}".encode()).hexdigest()
    now = time.monotonic()
    with _checked_lock:
        known, forgotten = CHECKED.get(key, (None, now))
        if forgotten > now:
            CHECKED.move_to_end(key)
            return known
    if until <= now:
        return None
    try:
        answer = _compiled(code, names, min(CHECK_SECONDS, until - now))
    except StepFailed:
        answer = ["late"]
    if answer[0] not in ("ready", "thrown"):
        _remember(key, None, UNTOLD_SECONDS)
        return None
    found = None
    if answer[0] == "thrown":
        _kind, words, line, column = answer
        lines = code.split("\n")
        if line <= len(lines):  # the engine counts a column in bytes, people in letters
            found = line, len(lines[line - 1].encode()[:max(0, column - 1)].decode(errors="ignore")) + 1, words
        else:
            found = len(lines), len(lines[-1]) + 1, ""
    _remember(key, found, math.inf)
    return found


def syntax_said(error: tuple[int, int, str]) -> tuple[str, dict[str, Any]]:
    """syntax()'s error as a sentence and its values."""
    line, column, words = error
    return SYNTAX if words else UNFINISHED, {"line": line, "column": column, **({"detail": words} if words else {})}


def problems(params: dict[str, Any], *, compiled: bool = True, until: float = math.inf) -> list[tuple[str, str, dict[str, Any]]]:
    """(param, sentence, its values) of the limits, and of the syntax when `compiled` (the full check only: the
    editor's and Save to production; a run's or an import's never starts a process for it, code review of 1.2.0),
    `until` then."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    written = str(params.get("code") or "")
    if len(written) > MAX_CODE:
        found.append(("code", CODE_TOO_LONG, {}))
    elif compiled and written.strip():
        error = syntax(written, str(params.get("mode") or "all"), until)
        if error is not None:
            found.append(("code", *syntax_said(error)))
    seconds = params.get("time_limit")  # none means the usual time; an expression gives one within LIMITS when it runs (_seconds)
    if not (seconds is None or isinstance(seconds, str) or (is_number(seconds) and LIMITS[0] <= seconds <= LIMITS[1])):
        found.append(("time_limit", BAD_TIME_LIMIT, {}))
    return found


STEPS: tuple[type[NodeType], ...] = (Code,)
