# SPDX-License-Identifier: AGPL-3.0-or-later
"""Writing the record of a run (design of runs, B1): created queued with a copy of its definition,
a row for each step as it finishes, and its end. Each function writes in the caller's session; the
caller commits (short transactions: the queue writes a step as soon as it ran, B5)."""
from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ..models import Execution, ExecutionStep, Workflow


def create(db: Session, *, workflow: Workflow, environment: str, trigger_type: str, start_node_id: str,
           definition: dict[str, Any], version_number: int | None, triggered_by: int | None,
           start_items: list[Any] | None = None) -> Execution:
    """A queued run of `workflow` in `environment`, starting with the step `start_node_id`, which
    gives `start_items` on (one empty item by default)."""
    execution = Execution(workflow_id=workflow.id, environment=environment, trigger_type=trigger_type,
                          start_node_id=start_node_id, definition=copy.deepcopy(definition),
                          start_items=copy.deepcopy(start_items) if start_items is not None else [{"json": {}}],
                          version_number=version_number, triggered_by=triggered_by, status="queued",
                          cancel_requested=False)
    db.add(execution)
    db.flush()
    return execution


def add_step(db: Session, execution_id: int, fields: dict[str, Any]) -> None:
    """The record of one step that ran (the columns of ExecutionStep but its ids)."""
    db.add(ExecutionStep(execution_id=execution_id, **fields))
    db.flush()


def finish(db: Session, execution_id: int, *, status: str, error_message: str | None = None,
           error_values: dict[str, Any] | None = None, error_node_id: str | None = None, now: datetime) -> None:
    """The end of a run: its status, its error (a translation key with its values) and its
    duration from its start (0 for a run that never started)."""
    execution = db.get(Execution, execution_id)
    if execution is None:  # its workflow was deleted meanwhile
        return
    execution.status = status
    execution.error_message, execution.error_values, execution.error_node_id = error_message, error_values, error_node_id
    execution.finished_at = now
    started = execution.started_at or now
    execution.duration_ms = max(0, int((now - started).total_seconds() * 1000))
    execution.lease_until = None
    db.flush()
