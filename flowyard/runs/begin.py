# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a worker takes a run up (runs/workers.py): what the run needs of its row and of the settings is read at once, so that the database is let go
while it runs."""
from __future__ import annotations

import dataclasses
from typing import Any

from sqlalchemy.orm import Session

from .. import instance_settings
from ..engine import walk
from ..files import DiskFileStore, FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..models import Execution, Workflow, utcnow
from ..secret_box import SecretBox
from . import approvals, run_files
from .start import CALLED

FILES_NOT_TAKEN = N_("A file of the last run is gone or larger than this run may hold: run from the start.")
WAITED_IN_VAIN = N_("What the run waited with is gone (the encryption key was changed): run it again.")


@dataclasses.dataclass
class Begun:
    """What a run needs of its row and of the settings, the database let go."""
    definition: dict[str, Any]
    start: str
    first: list[Any]
    stop_at: str | None
    stop_before: bool
    reused: dict[str, Any] | None
    resume: dict[str, Any] | None
    debug: bool
    about: dict[str, Any]
    limits: dict[str, Any]
    file_max: int
    files_max: int
    files_size: int


def _taken_over(db: Session, files: DiskFileStore, reused: dict[str, Any], execution: Execution,
                file_max: int, left: int) -> tuple[dict[str, Any], int] | None:
    """What the run takes of the last one, with copies of its files in this run (review of plan 19, I1), only of runs of the same workflow, and the
    size of them, `left` at most; None when it cannot have one of them."""
    ids = run_files.ids_of(*(items for one in reused.values() for items in (one["input"], one["outputs"])))
    ours = Execution.workflow_id == execution.workflow_id
    there = {row.id for row in run_files.held(db, ids, ours)}  # one that is deleted, the step that reads it says
    try:
        new, size = run_files.given(db, files, there, into=execution.id, file_max=file_max, left=left, where=ours)
    except (OSError, FileTooLarge, RunFilesFull):
        return None
    taken = {}
    for node_id, one in reused.items():
        outputs = {name: run_files.with_files(items, new) for name, items in one["outputs"].items()}
        taken[node_id] = {**one, "input": run_files.with_files(one["input"], new), "outputs": outputs}
    return taken, size


def _pretends(execution: Execution) -> bool:
    """Whether Approval and Form go on with their answers for debugging, nobody asked: in a run to a step, and in Run beside pinned data. The
    run of a call through the whole flow asks for real, also beside pinned data (review of plan 99: one pin anywhere, and a payment approved
    itself)."""
    # Run begins with such a start only when data are pinned to it
    by_a_call = execution.trigger_type in CALLED and execution.start_node_id not in (execution.reused or {})
    return execution.debug and (execution.stop_at is not None or not by_a_call)


def begin(db: Session, files: DiskFileStore, box: SecretBox, execution_id: int, given: list[Any] | None) -> Begun | walk.Outcome:
    """The run as it starts, or goes on after it waited; an outcome when it cannot."""
    execution = db.get(Execution, execution_id)
    workflow = db.get(Workflow, execution.workflow_id)
    reused, resume = execution.reused, None  # of the last run, in a run to a step (plan 19), and what is pinned (plan 30)
    waking = approvals.waking_of(db, execution_id)  # a waiting run woken (plan 35)
    if waking is not None:
        resume = {"wake": approvals.wake_of(waking), "paused": approvals.snapshot_of(waking, box)}
        if not resume["paused"]:
            return walk.Outcome("error", WAITED_IN_VAIN)
        approvals.taken(db, waking.id, resume["wake"])
    file_max, files_max = instance_settings.file_max_bytes(db), instance_settings.run_files_max_bytes(db)
    size = run_files.size_of(db, execution_id)  # its files so far (a webhook's call) count in its cap
    if reused and waking is None:
        taken = _taken_over(db, files, reused, execution, file_max, files_max - size)
        if taken is None:
            return walk.Outcome("error", FILES_NOT_TAKEN)
        reused, more = taken
        size += more
        execution.reused = reused  # with its own copies of the files: one that waits goes on with them, and with what is pinned behind (plan 99)
    return Begun(
        definition=execution.definition, start=execution.start_node_id,
        first=execution.start_items if given is None else given,  # a waited call's as sent (kept masked)
        stop_at=execution.stop_at, stop_before=execution.stop_before, reused=reused, resume=resume,
        debug=_pretends(execution),
        about={"execution_id": execution_id, "workflow_id": workflow.id, "workflow_name": workflow.name,
               "environment": execution.environment, "started_at": execution.started_at or utcnow()},
        limits={"store_bytes": instance_settings.run_data_store_bytes(db),
                "max_minutes": instance_settings.run_max_minutes(db),
                "allowed_hosts": instance_settings.http_allowed_hosts(db)},
        file_max=file_max, files_max=files_max, files_size=size)
