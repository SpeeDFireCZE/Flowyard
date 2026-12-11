# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow (plan 53; TODO of the editor): a step's pinned output, taken by the editor's runs
instead of running the step (runs.service._pins checks it against the content of each run), kept on the server for
the workflow's editors across reloads. Who sees the workflow reads them; an editor of it pins and unpins."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, roles, workflows
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, PinnedStep, User, utcnow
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


def pin(db: Session, actor: User, workflow_id: int, node_id: Any, outputs: Any, from_run: Any = None) -> None:
    """The step's pinned output (its earlier one replaced); `from_run`: the run of the workflow it was taken from, said
    in the audit with its environment (a pin outlives the run's keep days: security review of 1.1.2, M2)."""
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
    source = db.get(Execution, from_run) if isinstance(from_run, int) and not isinstance(from_run, bool) else None
    taken = {"from_run": source.id, "environment": source.environment} if source and source.workflow_id == found else {}
    audit.record(db, "workflow.pinned", actor=actor, target_type="workflow", target_id=found,
                 details={"node_id": node_id, **taken})
    db.flush()


def unpin(db: Session, actor: User, workflow_id: int, node_id: str) -> None:
    found = _editable(db, actor, workflow_id)
    gone = db.execute(delete(PinnedStep).where(PinnedStep.workflow_id == found, PinnedStep.node_id == node_id))
    if gone.rowcount:
        audit.record(db, "workflow.unpinned", actor=actor, target_type="workflow", target_id=found,
                     details={"node_id": node_id})


def drop_all(db: Session, actor: Any, workflow_id: int, *, ip: str | None = None) -> None:
    """Every pin of the workflow goes at a save (the owner, 11. 12. 2026: pins are for trying the flow out in the
    editor; once saved, every step works as saved), said once in the audit."""
    gone = sorted(db.scalars(delete(PinnedStep).where(PinnedStep.workflow_id == workflow_id)
                             .returning(PinnedStep.node_id)))
    if gone:
        audit.record(db, "workflow.unpinned", actor=actor, target_type="workflow", target_id=workflow_id,
                     details={"node_ids": gone, "why": "saved"}, ip=ip)


LOOKED_AT = 50  # the newest records of a step looked at for a whole output (plan 75)


def last_run(db: Session, actor: User, workflow_id: int, node_id: str) -> dict[str, Any] | None:
    """The newest run of the workflow in which the step succeeded with its whole output stored, any environment (plan
    75; the owner, 9. 12. 2026: Pin the last run's output): {"run": its id, "at": when it started}; None when no run
    of the last LOOKED_AT records of the step gave one. A run's last record of the step counts, the one its data are
    read from (a step of a loop's body has one a batch; review of plans 74-75, M7). An editor of the workflow asks
    (pins are theirs); who sees the workflow reads its runs' data already."""
    _editable(db, actor, workflow_id)
    found = db.execute(select(ExecutionStep.execution_id, ExecutionStep.status, ExecutionStep.output_counts,
                              ExecutionStep.outputs_shown, Execution.started_at, Execution.queued_at)
                       .join(Execution, Execution.id == ExecutionStep.execution_id)
                       .where(Execution.workflow_id == workflow_id, ExecutionStep.node_id == node_id,
                              # a run to a step is its person's: never another editor's (security review, M1)
                              or_(Execution.debug.is_(False), Execution.triggered_by == actor.id))
                       .order_by(ExecutionStep.execution_id.desc(), ExecutionStep.position.desc())
                       .limit(LOOKED_AT)).all()
    seen: set[int] = set()
    for run_id, status, counts, shown, started_at, queued_at in found:
        if run_id in seen:
            continue
        seen.add(run_id)
        if status == "success" and all(int((shown or {}).get(name, 0)) >= int(count)
                                       for name, count in (counts or {}).items()):
            return {"run": run_id, "at": started_at or queued_at}
    return None
