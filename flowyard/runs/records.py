# SPDX-License-Identifier: AGPL-3.0-or-later
"""Writing the record of a run (design of runs, B1): created queued with a copy of its definition,
and a row for each step as it finishes (its end: queue.finish_owned). Each function writes in the
caller's session; the caller commits (short transactions: a step is written as soon as it ran, B5)."""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..credentials import runtime as credentials_runtime
from ..db import database_error_text
from ..engine import items, walk
from ..masking import cut
from ..models import Execution, ExecutionStep, Workflow

MAX_DETAIL = 500  # characters of a text in an error a run keeps
MAX_LOG_LINE = 1000  # and of a line of a step's console


def create(db: Session, *, workflow: Workflow, environment: str, trigger_type: str, start_node_id: str,
           definition: dict[str, Any], version_number: int | None, triggered_by: int | None,
           start_items: list[Any] | None = None) -> Execution:
    """A queued run of `workflow` in `environment`, starting with the step `start_node_id`, which
    gives `start_items` on (one empty item by default), as data a run can keep (engine/items.py)."""
    execution = Execution(workflow_id=workflow.id, environment=environment, trigger_type=trigger_type,
                          start_node_id=start_node_id, definition=copy.deepcopy(definition),
                          start_items=[items.checked(one) for one in start_items] if start_items is not None
                          else [{"json": {}}],
                          version_number=version_number, triggered_by=triggered_by, status="queued",
                          cancel_requested=False)
    db.add(execution)
    db.flush()
    return execution


def add_step(db: Session, execution_id: int, fields: dict[str, Any]) -> int:
    """The record of one step that ran (the columns of ExecutionStep but its ids); its number."""
    made = ExecutionStep(execution_id=execution_id, **fields)
    db.add(made)
    db.flush()
    return made.id


# --- what it keeps of errors and data: never a credential's value (plan 21) ---------------------------------------------

def why(error: Exception) -> str:
    """What broke a run, for its page: of the database only the driver's words, never the statement."""
    if isinstance(error, SQLAlchemyError):
        return f"{type(error).__name__}: {database_error_text(error)}"
    return walk.unexpected(error)


def kept_error(values: dict[str, Any] | None, secrets: list[str]) -> dict[str, Any] | None:
    """An error's values, a long text of them cut, and masked: one cut in the middle of a secret knows the rest of it (audit of 24. 12.)."""
    return credentials_runtime.mask({name: cut(one, MAX_DETAIL) if isinstance(one, str) else one for name, one in values.items()}, secrets) if values else values


def kept_log(lines: list[Any] | None, secrets: list[str]) -> list[Any] | None:
    """A step's console, each line cut and masked."""
    kept = [cut(one, MAX_LOG_LINE) if isinstance(one, str) else {**one, "values": kept_error(one["values"], [])} for one in lines or []]
    return credentials_runtime.mask(kept, secrets) if lines else lines


def kept_step(record: walk.StepRecord, secrets: list[str]) -> dict[str, Any]:
    """The fields of a step's record."""
    return {**vars(record), "input": credentials_runtime.mask_items(record.input, secrets),
            "outputs": {name: credentials_runtime.mask_items(given, secrets) for name, given in record.outputs.items()},
            "error": record.error and {**record.error, "values": kept_error(record.error["values"], secrets)},
            "log": kept_log(record.log, secrets)}
