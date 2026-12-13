# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code (plan 37; spec 2026-12-04 Akamai and Code, B; the owner, 4. 12.): a few lines of JavaScript over the items,
run in QuickJS (quickjs-ng), which has no files, network, modules, timers or anything of Flowyard's process (checked
4. 12.: std, os, fetch and require are undefined, import() is refused).

After the review of plan 37 the engine runs in a process of its own (nodes/code_child.py, an empty environment, a
gigabyte of address space at most), one for a step's items: Flowyard keeps the wall clock and ends that process when a
call runs past its time limit (QuickJS's own limit counts the CPU of the whole process, and the answer's JSON was made
past it), Cancel and the run's deadline end it too, and the steps' data cross once, not for each item.

- Once for all items: `items` (the input's data) and `files` (each item's files: id, name, mime, size) -> an array;
  each element an object (the item's data) or {json, binary} whose files are the input's, by their id.
- For each item: `item`, `index`, `files` -> an object, an array of objects (several items) or null (none); each new
  item keeps the input item's files.
- Both see `steps` (the data of the steps before, by name, as {{ }} has them) and `env` ("production" or "uat")."""
from __future__ import annotations

import hashlib
import json
import os
import select
import subprocess
import sys
import threading
import time
import weakref
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from .base import MAX_LOG_LINE, MAX_LOG_LINES, NodeType, ProjectVars, StepContext

CHILD = Path(__file__).with_name("code_child.py")
MEMORY = 64 * 2**20
MAX_CODE = 100_000
MAX_ITEMS = 100_000  # the walk's own caps (engine/walk.py), refused before they cross
MAX_CHARS = 64 * 2**20
STARTUP = 10.0  # seconds a sandbox may take to start
LIMITS = (1, 60)
EXAMPLE = "// items: the input's data. Return the new items.\nreturn items.map(item => ({ ...item, checked: true }));"
FAILED = N_("The code failed on line {line}: {detail}")
FAILED_SOMEWHERE = N_("The code failed: {detail}")
TOO_LONG = N_("The code ran longer than its time limit.")
TOO_MUCH_MEMORY = N_("The code used more than 64 MB of memory.")
TOO_DEEP = N_("The code called itself too deep.")
TOO_MANY = N_("The code returned more than 100 000 items or about 64 MB.")
ASYNC = N_("The code returns its items, not a promise: it runs without async.")
GONE = N_("The code's sandbox stopped.")
NOT_A_LIST = N_("Once for all items, the code returns an array of objects.")
NOT_AN_OBJECT = N_("Each item the code returns is an object (or null for none, For each item).")
CODE_TOO_LONG = N_("The code has at most 100 000 characters.")
SYNTAX = N_("Line {line}, column {column}: {detail}")  # the engine's own words (plan 81)
BAD_TIME_LIMIT = N_("1 to 60 seconds.")
MODES = {"all": N_("Once for all items"), "each": N_("For each item")}
NOTHING = object()  # the code returned undefined, a function or a symbol
KINDS = {"memory": TOO_MUCH_MEMORY, "time": TOO_LONG, "deep": TOO_DEEP, "promise": ASYNC, "too_many": TOO_MANY,
         "too_big": TOO_MANY}


def _end(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
    process.wait(5)
    for pipe in (process.stdin, process.stdout):
        if pipe is not None:
            pipe.close()


VARS_CLOSED = "flowyard: the project's variables are closed to this run"  # what `vars` throws then (code_child)


class _Sandbox:
    """One process of the engine for a step's items (nodes/code_child.py): set up once, then a call at a time."""

    def __init__(self, ctx: StepContext, code: str, names: list[str], *, shown: bool = True) -> None:
        self.process = subprocess.Popen([sys.executable, "-I", str(CHILD)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}, close_fds=True)
        self.ended = weakref.finalize(self, _end, self.process)  # with the step, or when it fails
        # `shown` False (a custom step's script, plan 59): neither the other steps' data nor the project's variables.
        # Variables that are not the run's to read (13. 12.) fail the code only when it asks for one: `closed`
        try:
            given, self.closed = dict(ProjectVars(ctx.run)) if shown else {}, None
        except StepFailed as refused:
            given, self.closed = {}, refused
        self._send({"code": code, "names": names, "steps": ctx.steps if shown else {}, "env": ctx.run.environment,
                    "vars": given, "vars_closed": VARS_CLOSED if self.closed is not None else "",
                    "memory": MEMORY, "max_lines": MAX_LOG_LINES,
                    "max_line": MAX_LOG_LINE, "max_items": MAX_ITEMS, "max_chars": MAX_CHARS})
        ready = self._read(ctx, STARTUP)
        if ready != ["ready"]:
            self.ended()
            raise _failure(ready)

    def _send(self, message: dict[str, Any]) -> None:
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            self.ended()
            raise StepFailed(GONE) from None

    def _read(self, ctx: StepContext, seconds: float) -> Any:
        """One answer within `seconds` of the wall clock; else the process ends (StepFailed TOO_LONG). Cancel and the
        run's deadline end it too (the walk's pause raises)."""
        until, kept = time.monotonic() + seconds, bytearray()
        try:
            while b"\n" not in kept:
                left = until - time.monotonic()
                if left <= 0:
                    raise StepFailed(TOO_LONG)
                if ctx.pause is not None:
                    ctx.pause(0)
                ready, _, _ = select.select([self.process.stdout], [], [], min(0.2, left))
                if ready:
                    chunk = os.read(self.process.stdout.fileno(), 1 << 20)
                    if not chunk:
                        raise StepFailed(GONE)
                    kept += chunk
                    if len(kept) > MAX_CHARS + 4096:
                        raise StepFailed(TOO_MANY)
        except BaseException:
            self.ended()
            raise
        return json.loads(bytes(kept).split(b"\n", 1)[0])

    def call(self, ctx: StepContext, args: list[Any], seconds: float) -> Any:
        self._send({"args": args, "seconds": seconds})
        given = self._read(ctx, seconds + 0.5)
        if not isinstance(given, dict):
            self.ended()
            raise StepFailed(GONE)
        lines, left = given.get("log") or [[], 0]
        if lines or left:
            ctx.log(lines, left)  # console's lines, kept even when the code threw (plan 39)
        answer = given.get("answer") or []
        if answer[0] == "ok":
            return answer[1]
        if answer[0] == "nothing":
            return NOTHING
        self.ended()  # a failed call starts the next item afresh
        if self.closed is not None and answer[0] == "thrown" and VARS_CLOSED in str(answer[1]):
            raise self.closed  # the code asked for a variable that is not the run's to read: that sentence
        raise _failure(answer)


def _failure(answer: list[Any]) -> StepFailed:
    if answer and answer[0] in KINDS:
        return StepFailed(KINDS[answer[0]])
    if answer and answer[0] == "thrown":
        detail = str(answer[1] or "?")
        if answer[2]:
            return StepFailed(FAILED, line=answer[2], detail=detail)
        return StepFailed(FAILED_SOMEWHERE, detail=detail)
    return StepFailed(GONE)


def _sandbox(ctx: StepContext, names: list[str]) -> _Sandbox:
    """The step's sandbox: kept across its items (For each item), made again after one ended."""
    found = ctx.kept.get("sandbox")
    if found is None or not found.ended.alive:
        found = ctx.kept["sandbox"] = _Sandbox(ctx, _code(ctx), names)
    return found


def _files(item: dict[str, Any]) -> dict[str, Any]:
    """An item's files as the code sees them: what they are, never their bytes."""
    return {key: {"id": ref.get("id"), "name": ref.get("name"), "mime": ref.get("mime"), "size": ref.get("size")}
            for key, ref in (item.get("binary") or {}).items() if isinstance(ref, dict)}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _seconds(ctx: StepContext, index: int) -> float:
    """The time limit within LIMITS, never past the run's deadline (and at least 0.1 s)."""
    value = ctx.param("time_limit", index)
    seconds = float(value) if _is_number(value) else 5.0
    seconds = min(max(seconds, LIMITS[0]), LIMITS[1])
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
         "code": True, "max": MAX_CODE,
         "hint": N_("The body of a function: items (or item and index), files, steps, env and vars; return the new "
                    "items. No files of the server, network or modules.")},
        {"name": "time_limit", "label": N_("Time limit (seconds)"), "kind": "number", "default": 5,
         "hint": N_("1 to 60 seconds.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        sandbox = _Sandbox(ctx, _code(ctx), ["items", "files", "steps", "env", "vars"])
        try:
            found = sandbox.call(ctx, [[one.get("json", {}) for one in ctx.items], [_files(one) for one in ctx.items]],
                                 _seconds(ctx, 0))
        finally:
            sandbox.ended()
        if not isinstance(found, list):
            raise StepFailed(NOT_A_LIST)
        refs = {ref.get("id"): ref for one in ctx.items for ref in (one.get("binary") or {}).values()
                if isinstance(ref, dict)}
        return {"main": [_item(one, None, refs) for one in found]}

    @staticmethod
    def run_item(ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        found = _sandbox(ctx, ["item", "index", "files", "steps", "env", "vars"]).call(
            ctx, [item.get("json", {}), index, _files(item)], _seconds(ctx, index))
        if found is None:
            return []
        if found is NOTHING:
            raise StepFailed(NOT_AN_OBJECT)
        files = item.get("binary") or {}
        return [_item(one, files, {}) for one in (found if isinstance(found, list) else [found])]


# The syntax checked as the code is written (plan 81): the same QuickJS as runs, in its process, the code compiled only
NAMES = {"all": ["items", "files", "steps", "env", "vars"], "each": ["item", "index", "files", "steps", "env", "vars"]}
CHECK_SECONDS = 3.0  # the whole check, the process's start included
CHECKED: OrderedDict[str, tuple[int, int, str] | None] = OrderedDict()  # by mode and code; the newest last
MAX_CHECKED = 256
_checked_lock = threading.Lock()


def _compiled(code: str, names: list[str]) -> tuple[int, int, str] | None:
    """(line, column, the engine's words) of the code's syntax error, or None: it compiles (or the check could not
    tell: out of time or memory is no syntax error). Nothing of the code runs: the wrapper only defines it."""
    process = subprocess.Popen([sys.executable, "-I", str(CHILD)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env={}, close_fds=True)
    setup = {"code": code, "names": names, "steps": {}, "env": "uat", "vars": {}, "memory": MEMORY,
             "max_items": MAX_ITEMS, "max_chars": MAX_CHARS, "compile_seconds": CHECK_SECONDS - 1}
    try:
        out, _ = process.communicate(json.dumps(setup).encode() + b"\n", timeout=CHECK_SECONDS)
        answer = json.loads(out.split(b"\n", 1)[0] or b"null")
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    finally:
        _end(process)
    if isinstance(answer, list) and len(answer) >= 3 and answer[0] == "thrown":
        return int(answer[2] or 1), int(answer[3] if len(answer) > 3 else 0), str(answer[1])
    return None


def syntax(code: str, mode: str) -> tuple[int, int, str] | None:
    """The code's syntax error (line, column, words), or None; the same code is checked once (a small cache)."""
    names = NAMES.get(mode, NAMES["all"])
    key = hashlib.sha256(f"{','.join(names)}\n{code}".encode()).hexdigest()
    with _checked_lock:
        if key in CHECKED:
            CHECKED.move_to_end(key)
            return CHECKED[key]
    found = _compiled(code, names)
    with _checked_lock:
        CHECKED[key] = found
        while len(CHECKED) > MAX_CHECKED:
            CHECKED.popitem(last=False)
    return found


def problems(params: dict[str, Any], *, compiled: bool = True) -> list[tuple[str, str, dict[str, Any]]]:
    """(param, sentence, its values) of the limits, and of the syntax when `compiled` (the full check only: the
    editor's and Save to production; a run's or an import's never starts a process for it, code review of 1.2.0)."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    written = str(params.get("code") or "")
    if len(written) > MAX_CODE:
        found.append(("code", CODE_TOO_LONG, {}))
    elif compiled and written.strip():
        error = syntax(written, str(params.get("mode") or "all"))
        if error is not None:
            found.append(("code", SYNTAX, {"line": error[0], "column": error[1], "detail": error[2]}))
    seconds = params.get("time_limit")
    if seconds is not None and not (_is_number(seconds) and LIMITS[0] <= seconds <= LIMITS[1]):
        found.append(("time_limit", BAD_TIME_LIMIT, {}))
    return found


STEPS: tuple[type[NodeType], ...] = (Code,)
