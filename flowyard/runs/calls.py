# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a workflow in a run on the server (spec 2026-11-29-flowyard-flow-control-design.md; plan 20, Task 5).

The called run is a run of the called workflow: its version by the calling run's environment (a run in
production calls the production version, any other its UAT version), started by its step When a
workflow calls, which says who may call (workflows of its project, or any). Runs call each other at
most MAX_DEPTH deep. make() queues the run (its parent is the calling run); with Wait the calling run's
worker holds it at once and runs it itself (workers.py), so a full pool of workers never waits on
itself.

A call acts for a person (review of plan 20, C1), the author of what runs: who saved the version that
runs, else (the editor's content, run by hand or by a test call) who started the run. A credential is
used for the same person (plan 21). That person
must see the called workflow and be at least a runner of it; a workflow they do not see is "not
there", never named (I1). Who may call "Any workflow" opens a workflow to other projects' workflows,
still only for people who may run it."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .. import authors, projects, roles, workflows
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Execution, User, Workflow, utcnow
from .queue import LEASE
from .start import QueueFull, WorkflowGone, queue_run

MAX_DEPTH = 5
TOO_DEEP = N_("Workflows call each other more than 5 deep.")
NOT_THERE = N_("The workflow to run is not there.")
NO_UAT_VERSION = N_("“{name}” has no version in UAT.")
NO_PRODUCTION_VERSION = N_("“{name}” has no version in production.")
NO_CALL_START = N_("“{name}” does not start with When a workflow calls.")
ONLY_ITS_PROJECT = N_("“{name}” may be called only by workflows of its project.")
CALLS_FULL = N_("“{name}” has too many runs waiting.")
CALL_FAILED = N_("The workflow “{name}” failed (its run {run}).")
CALL_STOPPED = N_("The run of the workflow “{name}” was stopped.")
CALL_FILES = N_("The files sent to “{name}” or back are gone or larger than a run may hold.")
MAY_NOT_RUN = N_("The person this run acts for may not run “{name}”.")
NOT_HELD = N_("This run is not held by a worker: it cannot run a workflow.")


def acts_for(db: Session, run: Execution) -> User | authors.Standing | None:
    """Whom a run acts for. A saved version's: who saved it, also when turned off since, or the project in the role
    kept for a deleted author (plan 82: authors.py). The editor's own content: who started it, never an account
    turned off. None: nobody."""
    if run.version_number is not None:
        return authors.of_number(db, db.get(Workflow, run.workflow_id), run.version_number)
    person = db.get(User, run.triggered_by) if run.triggered_by is not None else None
    return person if person is not None and not person.disabled else None


def _may_call(db: Session, person: User | authors.Standing, found: Workflow) -> str | None:
    """Why the person may not call the workflow (the sentence), or None. A Standing calls the workflows of its own
    project, as its role allows; nothing of another project is there for it."""
    if isinstance(person, authors.Standing):
        if found.project_id != person.project_id or person.role is None:
            return NOT_THERE
        return None if roles.at_least(person.role, "runner") else MAY_NOT_RUN
    if person.disabled:  # a version's author turned off: by its memberships and grants, no admin's reach
        role = roles.standing_role(db, person, found)
        return NOT_THERE if role is None else None if roles.at_least(role, "runner") else MAY_NOT_RUN
    try:
        workflows.get_visible(db, person, found.id)
    except projects.NotFound:
        return NOT_THERE
    return None if roles.at_least(roles.workflow_role(db, person, found), "runner") else MAY_NOT_RUN


def _target(db: Session, caller: Workflow, environment: str, workflow_id: Any,
            person: User | authors.Standing | None) -> tuple[Workflow, Any, dict[str, Any]]:
    """The workflow to call, its version for `environment` and its start; StepFailed with the reason (a
    workflow the person does not see is not there, never named)."""
    found = db.get(Workflow, workflow_id) if isinstance(workflow_id, int) and 0 < workflow_id < 2**63 else None
    if found is None or found.deleted_at is not None or person is None:
        raise StepFailed(NOT_THERE)
    refused = _may_call(db, person, found)
    if refused == NOT_THERE:  # never named to somebody who does not see it
        raise StepFailed(NOT_THERE)
    if refused is not None:
        raise StepFailed(refused, name=found.name)
    version = found.production_version if environment == "production" else found.uat_version
    if version is None:
        raise StepFailed(NO_PRODUCTION_VERSION if environment == "production" else NO_UAT_VERSION, name=found.name)
    start = next((node for node in version.definition.get("nodes", []) if node.get("type") == "calledByWorkflow"), None)
    if start is None:
        raise StepFailed(NO_CALL_START, name=found.name)
    if (start.get("params") or {}).get("callers") != "any" and found.project_id != caller.project_id:
        raise StepFailed(ONLY_ITS_PROJECT, name=found.name)
    return found, version, start


def make(db: Session, parent_id: int, workflow_id: Any, *, worker_id: str | None) -> tuple[Execution, str]:
    """The run of `workflow_id` that the run `parent_id` calls (queued; with `worker_id`, already held by
    that worker), and the called workflow's name; StepFailed when it may not be called."""
    parent = db.get(Execution, parent_id)
    if parent.call_depth + 1 >= MAX_DEPTH:  # a chain of at most MAX_DEPTH runs (review of plan 20, M2)
        raise StepFailed(TOO_DEEP)
    workflow, version, start = _target(db, db.get(Workflow, parent.workflow_id), parent.environment, workflow_id,
                                       acts_for(db, parent))
    try:
        child = queue_run(db, workflow, environment=parent.environment, start_node=start, definition=version.definition,
                          version_number=version.number, items=[], capped=worker_id is None)
    except WorkflowGone:
        raise StepFailed(NOT_THERE) from None
    except QueueFull:
        raise StepFailed(CALLS_FULL, name=workflow.name) from None
    child.parent_execution_id, child.call_depth = parent_id, parent.call_depth + 1
    if worker_id is not None:  # with Wait: this worker runs it now, nobody else takes it
        now = utcnow()
        child.status, child.started_at, child.worker_id, child.lease_until = "running", now, worker_id, now + LEASE
    db.flush()
    return child, workflow.name
