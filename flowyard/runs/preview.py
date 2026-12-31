# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of a field's value (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
what its `{{ }}` give for the first item of a step's input in a run of the workflow, with the outputs of
the steps that ran before it, as the run recorded them (given.py), in the same
sandbox and with the same limits as a run. A run of another workflow is not found. For an editor of the workflow: the
preview is the editor's, and it runs the server's time."""
from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from typing import Any

from sqlalchemy.orm import Session

from ..engine import StepFailed, links
from ..engine.changes import TOO_LARGE
from ..engine.explained import Explained
from ..engine.expressions import SECRET_MARK, default_engine
from ..engine.limits import charge, evaluation_budget
from ..engine.plain import written_number
from ..i18n import translate_with
from ..i18n_keys import N_
from ..masking import MASK
from ..nodes.base import number_of
from ..nodes.conditions import compare
from ..projects import FieldProblem, Invalid
from . import counting, given
from .given import Now

MAX_VALUE = 10_000  # characters, as a field's (definitions.MAX_TEXT)
MAX_VALUES, MOST_VALUES = 40_000, 60  # characters of several values together, and how many
MAX_SHOWN = 2000
# As the editor names them (run/schema.js); yes and no come first, they are numbers to Python too
KINDS = {"yes/no": bool, "text": str, "number": (int, float), "list": list, "object": dict}
AT_ONCE = 4  # previews of a person that may wait for each other; the editor asks for one after another
TOO_LONG = N_("The result is shown for a value of at most {count} characters.")
TOO_MANY = N_("Too many previews at once: try again in a while.")
_asking: dict[int, tuple[threading.Lock, int]] = {}  # by person: held by the preview worked out, how many asked
_guard = threading.Lock()


@contextlib.contextmanager
def _turn(person_id: int) -> Iterator[None]:
    """One preview of a person is worked out at a time (audit of 24. 12.: a dozen slow ones held the whole server)."""
    with _guard:
        turn, asked = _asking.get(person_id, (threading.Lock(), 0))
        if asked >= AT_ONCE:
            raise Invalid([FieldProblem("expression", TOO_MANY)])
        _asking[person_id] = turn, asked + 1
    try:
        with turn:
            yield
    finally:
        with _guard:
            turn, asked = _asking.pop(person_id)
            if asked > 1:
                _asking[person_id] = turn, asked - 1


def _masked(text: str) -> str:
    """What stands for the secret of a call until it goes is shown as one."""
    return text.replace(SECRET_MARK, MASK)


def _shown(value: Any) -> str:
    """The value as a text holds it, 10 for 10.0 (nodes/values.text), and of a long one the beginning."""
    if value is None:
        return ""
    if isinstance(value, float):
        text = written_number(value)
    else:
        text = _masked(value if isinstance(value, str) else _begun(value))
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "…"


def _begun(value: Any) -> str:
    """The value as JSON, no further than it takes to show it: all of sixteen megabytes were written for its first two thousand letters."""
    pieces, letters = [], 0
    for piece in json.JSONEncoder(ensure_ascii=False, default=str).iterencode(value):
        pieces.append(piece)
        letters += len(piece)
        if letters > 2 * MAX_SHOWN:  # what is masked gets shorter
            break
    return "".join(pieces)


def _kind(value: Any) -> str:
    return next((name for name, kinds in KINDS.items() if isinstance(value, kinds)), "empty")


def preview(db: Session, viewer: Any, workflow_id: int, *, value: Any, run_id: int | None, node_id: str,
            now: Now | None = None, param: dict[str, Any] | None = None, unit: str | None = None) -> dict[str, Any]:
    """{"ran": whether there is an input to show it for, "result": the text it gives, "error": why not}. `now`: the
    editor's workflow, with the pins kept for it; without it the one the run ran. `run_id` None: nothing ran yet, the
    pins alone may give an input. `param`: the parameter (nodes/base.py) of a number, in `unit`: then the result is what its step gets."""
    _within([value], MAX_VALUE)

    def number(given: str, known: dict[str, Any]) -> Any:
        return number_of(param, given, known, unit)

    evaluate = default_engine.evaluate if param is None or not isinstance(value, str) else number
    with _working(db, viewer):
        got = _of_step(db, viewer, workflow_id, [value], run_id, node_id, now)
        if got is None:
            return {"ran": False, "result": None, "error": None}
        with evaluation_budget():
            one = _gives(value, got.context(0), evaluate)
    kind = one.pop("kind")
    return {"ran": True, **one, "result": "null" if kind == "empty" else one["result"]}


def preview_each(db: Session, viewer: Any, workflow_id: int, *, values: list[Any], run_id: int | None, node_id: str,
                 now: Now | None = None, item: int = 0, conditions: list[dict[str, Any]] | None = None, combine: str = "all",
                 switch: dict[str, Any] | None = None) -> dict[str, Any]:
    """The same of several values at once (plan 91), for one of the items of the input (the last one, when there are not so many):
    {"ran", "items": how many there are, "results": [{"result", "kind", "error"}]}.

    `conditions` (plan 92): rows {left, operator, right, group} of IF and Filter, with what each gives under the same name: [{"operator", "holds",
    "left", "right", "error"}], a side being {"result", "kind"}; and (plan 93) how many of the items meet it, and for how many nobody can
    tell: "met", "failed"; "together" is what they make for the item as `combine` has it (counting.together). `switch`: the parameters of
    one, with "routes": {output: how many items go there}. Beside either "counted": {"of", "all", "met", "failed"} of them all, None where
    there is nothing to count (counting.py)."""
    rows = conditions or []
    texts = [text for row in rows for text in (row["left"], row["right"])]
    if switch is not None:
        texts += [switch["value"], *(case["value"] for case in switch["cases"])]
    _within([*values, *texts], MAX_VALUES)
    with _working(db, viewer):
        got = _of_step(db, viewer, workflow_id, [*values, *texts], run_id, node_id, now, alone=True)
        answer: dict[str, Any] = {"ran": got is not None, "items": len(got.items) if got else 0, "results": []}
        if conditions is not None:
            answer |= {"conditions": [], "together": None, "counted": None}
        if switch is not None:
            answer |= {"routes": {}, "counted": None}
        if got is None:
            return answer
        with evaluation_budget():
            context = got.context(max(0, min(item, len(got.items) - 1)))
            answer["results"] = [_gives(value, context) for value in values]
            compared = [_compared(row, context) for row in rows]
        if rows:
            each, answer["counted"] = counting.met(got, rows, combine)
            answer["conditions"] = [{**one, **many} for one, many in zip(compared, each, strict=True)]
            answer["together"] = counting.together(rows, [one["holds"] for one in compared], combine)
        if switch is not None:
            answer["routes"], answer["counted"] = counting.routed(got, switch)
    return answer


def _within(values: list[Any], most: int) -> None:
    """Refuse values of more letters than one call takes."""
    if sum(len(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)) + 1 for value in values) > most + 1:
        raise Invalid([FieldProblem("expression", TOO_LONG, {"count": most})])


@contextlib.contextmanager
def _working(db: Session, viewer: Any) -> Iterator[None]:
    """One of a person's previews at a time, and none waits with a connection."""
    person = viewer.id  # read before: after the rollback it would be read again
    db.rollback()
    with _turn(person):
        yield


def _of_step(db: Session, viewer: Any, workflow_id: int, values: list[Any], run_id: int | None, node_id: str, now: Now | None,
             alone: bool = False) -> counting.Input | None:
    run = given.read(db, viewer, workflow_id, given.reads(values), run_id, node_id, now)
    db.rollback()  # the connection goes back: what follows may take its time, and needs nothing more of the database
    return given.of_step(run, alone)


def _found(value: Any, context: dict[str, Any], evaluate: Callable[[Any, dict[str, Any]], Any] = default_engine.evaluate) -> tuple[Any, dict[str, Any]]:
    """(what a value gives, that as it is shown)."""
    charge(0)  # the time: of many large ones none may take much of it by itself
    found = evaluate(value, context)
    try:
        return found, {"result": _shown(found), "kind": _kind(found)}
    except ValueError:  # a number of more digits than Python writes
        raise Explained(TOO_LARGE) from None


def _gives(value: Any, context: dict[str, Any], evaluate: Callable[[Any, dict[str, Any]], Any] = default_engine.evaluate) -> dict[str, Any]:
    try:
        _value, shown = _found(value, context, evaluate)
    except counting.REFUSED as error:
        return {"result": None, "kind": None, "error": _why(error), **({"untold": True} if isinstance(error, links.Untold) else {})}
    return {**shown, "error": None}


def _compared(row: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Whether a condition is met, as a run has it, how it was compared, and both its sides as far as they are known."""
    said: dict[str, Any] = {"operator": row["operator"], "holds": None, "left": None, "right": None, "error": None}
    try:
        left, said["left"] = _found(row["left"], context)
        right, said["right"] = _found(row["right"], context)
        said["holds"] = compare(row["operator"], left, right)
    except counting.REFUSED as error:
        said["error"] = _why(error)
    return said


def _why(error: Exception) -> str:
    said = translate_with(error.message, None, **error.values) if isinstance(error, (StepFailed, Explained)) else str(error)
    return _masked(said)[:500]
