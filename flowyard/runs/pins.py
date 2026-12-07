# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow (plan 53; TODO of the editor): a step's pinned output, taken by the editor's runs
instead of running the step (runs.service._pins checks it against the content of each run), kept on the server for
the workflow's editors across reloads. Who sees the workflow reads them; an editor of it pins and unpins."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, roles, workflows
from ..i18n_keys import N_
from ..models import PinnedStep, User, utcnow
from ..projects import FieldProblem, Invalid

# Characters of a workflow's pins together, as JSON with their steps' ids (as runs.service._pins measures them): the
# editor sends them all in a run's body, 2 MiB at most with the content (web/body_limit.py; review of plans 51-54, I2).
MAX_PINNED = 1_500_000
MAX_NAME = 64
NOT_OUTPUTS = N_("Pinned data are the outputs of a step: each a list of items, an item an object with \"json\".")
TOO_MUCH = N_("The pinned data of a workflow can be 1.5 MB together at most.")
BAD_STEP = N_("This is no step of the workflow.")


def _checked(outputs: Any) -> dict[str, list[dict[str, Any]]]:
    """{output: [items]} as the editor sends it; Invalid for anything else."""
    def item(value: Any) -> bool:
        return (isinstance(value, dict) and isinstance(value.get("json"), dict)
                and set(value) <= {"json", "binary"} and isinstance(value.get("binary", {}), dict))

    if not isinstance(outputs, dict) or not outputs or not all(
            isinstance(name, str) and 0 < len(name) <= MAX_NAME and isinstance(items, list)
            and all(item(one) for one in items) for name, items in outputs.items()):
        raise Invalid([FieldProblem("outputs", NOT_OUTPUTS)])
    return outputs


def of_workflow(db: Session, viewer: Any, workflow_id: int) -> dict[str, dict[str, Any]]:
    workflow = workflows.get_visible(db, viewer, workflow_id)
    return {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == workflow.id).order_by(PinnedStep.id))}


def _editable(db: Session, actor: User, workflow_id: int) -> int:
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "editor")
    return workflow.id


def _row(db: Session, workflow_id: int, node_id: str) -> PinnedStep | None:
    return db.scalar(select(PinnedStep).where(PinnedStep.workflow_id == workflow_id, PinnedStep.node_id == node_id))


def pin(db: Session, actor: User, workflow_id: int, node_id: Any, outputs: Any) -> None:
    """The step's pinned output (its earlier one replaced)."""
    found = _editable(db, actor, workflow_id)
    if not isinstance(node_id, str) or not 0 < len(node_id) <= MAX_NAME:
        raise Invalid([FieldProblem("node_id", BAD_STEP)])
    outputs = _checked(outputs)
    together = {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == found, PinnedStep.node_id != node_id))}
    if len(json.dumps({**together, node_id: outputs}, default=str)) > MAX_PINNED:
        raise Invalid([FieldProblem("outputs", TOO_MUCH)])
    row = _row(db, found, node_id)
    if row is None:
        try:  # another pinned it meanwhile (a double click): its row is replaced (review of plans 51-54, M5)
            with db.begin_nested():
                db.add(PinnedStep(workflow_id=found, node_id=node_id, outputs=outputs, pinned_by=actor.id,
                                  pinned_at=utcnow()))
        except IntegrityError:
            row = db.scalar(select(PinnedStep).where(PinnedStep.workflow_id == found, PinnedStep.node_id == node_id))
    if row is not None:
        row.outputs, row.pinned_by, row.pinned_at = outputs, actor.id, utcnow()
    audit.record(db, "workflow.pinned", actor=actor, target_type="workflow", target_id=found,
                 details={"node_id": node_id})
    db.flush()


def unpin(db: Session, actor: User, workflow_id: int, node_id: str) -> None:
    found = _editable(db, actor, workflow_id)
    gone = db.execute(delete(PinnedStep).where(PinnedStep.workflow_id == found, PinnedStep.node_id == node_id))
    if gone.rowcount:
        audit.record(db, "workflow.unpinned", actor=actor, target_type="workflow", target_id=found,
                     details={"node_id": node_id})


def tidy(db: Session, workflow_id: int, definition: dict[str, Any]) -> None:
    """The pins of steps the saved content no longer has go (review of plans 51-54, I3): nobody could unpin them
    in the editor, and they would count towards the limit."""
    steps = [node.get("id") for node in definition.get("nodes", []) if isinstance(node, dict)]
    db.execute(delete(PinnedStep).where(PinnedStep.workflow_id == workflow_id, PinnedStep.node_id.not_in(steps)))
