# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow (plan 53; TODO of the editor): a step's pinned output, taken by the editor's runs
instead of running the step (runs.beside_pins.checked_pins checks it against the content of each run), kept on the server for
the workflow's editors across reloads. Who sees the workflow reads them; an editor of it pins and unpins."""
from __future__ import annotations

import dataclasses
import json
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from .. import audit, workflows
from ..db import added
from ..files import FileRef
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, PinnedStep, User, utcnow
from ..projects import FieldProblem, Invalid, by_id
from . import run_files

# Characters of a workflow's pins together, as JSON with their steps' ids (as runs.beside_pins.checked_pins measures them): the
# editor sends them all in a run's body, 2 MiB at most with the content (web/body_limit.py; review of plans 51-54, I2).
MAX_PINNED = 1_500_000
MAX_NAME = 64
FILE_KEYS = tuple(one.name for one in dataclasses.fields(FileRef))
NOT_OUTPUTS = N_("Pinned data are the outputs of a step: each a list of items, an item an object with \"json\".")
TOO_MUCH = N_("The pinned data of a workflow can be 1.5 MB together at most.")
BAD_STEP = N_("This is no step of the workflow.")


def _checked(outputs: Any) -> dict[str, list[dict[str, Any]]]:
    """{output: [items]} as the editor sends it; Invalid for anything else."""
    def item(value: Any) -> bool:
        return (isinstance(value, dict) and isinstance(value.get("json"), dict)
                and set(value) <= {"json", "binary"} and isinstance(value.get("binary", {}), dict)
                and all(isinstance(ref, dict) and isinstance(ref.get("id"), str) for ref in value.get("binary", {}).values()))

    if not isinstance(outputs, dict) or not outputs or not all(
            isinstance(name, str) and 0 < len(name) <= MAX_NAME and isinstance(items, list)
            and all(item(one) for one in items) for name, items in outputs.items()):
        raise Invalid([FieldProblem("outputs", NOT_OUTPUTS)])
    # of a file only what it is: when somebody worked with it, which a step's data say too, is no part of a pin (plan 90)
    files = {ref["id"]: {name: ref[name] for name in FILE_KEYS if name in ref} for ref in run_files.refs_of(outputs)}
    return {name: run_files.with_files(items, files) for name, items in outputs.items()} if files else outputs


def of_workflow(db: Session, viewer: Any, workflow_id: int) -> dict[str, dict[str, Any]]:
    found = workflows.get_visible(db, viewer, workflow_id)
    return {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == found.id).order_by(PinnedStep.id))}


def files_of(db: Session, workflow_id: int, *outputs: dict[str, Any]) -> dict[str, int]:
    """{the id of a file the pinned `outputs` carry: the run of the workflow that holds it}; one that is gone has none."""
    return {row.id: row.execution_id for row in run_files.held(db, run_files.ids_of(*outputs), Execution.workflow_id == workflow_id)}


def _row(db: Session, workflow_id: int, node_id: str) -> PinnedStep | None:
    return db.scalar(select(PinnedStep).where(PinnedStep.workflow_id == workflow_id, PinnedStep.node_id == node_id))


def pin(db: Session, actor: User, workflow_id: int, node_id: Any, outputs: Any, from_run: Any = None) -> None:
    """The step's pinned output (its earlier one replaced); `from_run`: the run of the workflow it was taken from, said
    in the audit with its environment (a pin outlives the run's keep days: security review of 1.1.2, M2)."""
    found = workflows.get_as(db, actor, workflow_id, "editor").id
    if not isinstance(node_id, str) or not 0 < len(node_id) <= MAX_NAME:
        raise Invalid([FieldProblem("node_id", BAD_STEP)])
    outputs = _checked(outputs)
    together = {row.node_id: row.outputs for row in db.scalars(
        select(PinnedStep).where(PinnedStep.workflow_id == found, PinnedStep.node_id != node_id))}
    if len(json.dumps({**together, node_id: outputs}, default=str)) > MAX_PINNED:
        raise Invalid([FieldProblem("outputs", TOO_MUCH)])
    row = _row(db, found, node_id)
    if row is None and not added(db, PinnedStep(workflow_id=found, node_id=node_id, outputs=outputs, pinned_by=actor.id,
                                                pinned_at=utcnow())):
        row = _row(db, found, node_id)  # pinned meanwhile (a double click): replaced (review of plans 51-54, M5)
    if row is not None:
        row.outputs, row.pinned_by, row.pinned_at = outputs, actor.id, utcnow()
    source = by_id(db, Execution, from_run)
    taken = {"from_run": source.id, "environment": source.environment} if source and source.workflow_id == found else {}
    audit.record(db, "workflow.pinned", actor=actor, target_type="workflow", target_id=found,
                 details={"node_id": node_id, **taken})
    db.flush()


def unpin(db: Session, actor: User, workflow_id: int, node_id: str) -> None:
    found = workflows.get_as(db, actor, workflow_id, "editor").id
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


def last_run(db: Session, actor: User, workflow_id: int, node_id: str, other_than: int | None = None) -> dict[str, Any] | None:
    """The newest run of the workflow in which the step succeeded with its whole output stored, any environment (plan
    75; the owner, 9. 12. 2026: Pin the last run's output): {"run": its id, "at": when it started}; None when no run
    of the last LOOKED_AT records of the step gave one. A run's last record of the step counts, the one its data are
    read from (a step of a loop's body has one a batch; review of plans 74-75, M7). An editor of the workflow asks
    (pins are theirs); who sees the workflow reads its runs' data already. `other_than`: the run the editor shows, whose output
    can be pinned as it is."""
    workflows.get_as(db, actor, workflow_id, "editor")
    found = db.execute(select(ExecutionStep.execution_id, ExecutionStep.status, ExecutionStep.output_counts,
                              ExecutionStep.outputs_shown, Execution.started_at, Execution.queued_at)
                       .join(Execution, Execution.id == ExecutionStep.execution_id)
                       .where(Execution.workflow_id == workflow_id, ExecutionStep.node_id == node_id,
                              Execution.id != (other_than or 0),  # no run has the id 0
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
