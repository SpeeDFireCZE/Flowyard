# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person's unsaved changes of a workflow (the owner, 7. 12.: leave a workflow being worked on without saving it
to UAT or production, and find it as it was): the editor keeps them here as they are made, one draft for each person
and workflow, never seen by anyone else, never run. A save to UAT or production ends the draft
(workflow_versions.save), and so does Discard. Who may: one who may save the workflow (an editor of it)."""
from __future__ import annotations

import copy
import json
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import roles, step_versions, workflows
from .db import savepoint
from .i18n_keys import N_
from .models import User, WorkflowDraft, utcnow
from .projects import FieldProblem, Invalid
from .workflow_files import MAX_BYTES, TOO_BIG

NOT_A_FLOW = N_("This is no workflow.")


def may_draft(db: Session, actor: User, workflow_id: int) -> bool:
    workflow = workflows.get_visible(db, actor, workflow_id)
    return roles.at_least(roles.workflow_role(db, actor, workflow), "editor")


def _own(db: Session, workflow_id: int, user_id: int) -> WorkflowDraft | None:
    return db.scalar(select(WorkflowDraft).where(WorkflowDraft.workflow_id == workflow_id,
                                                 WorkflowDraft.user_id == user_id))


def get(db: Session, actor: User, workflow_id: int) -> WorkflowDraft | None:
    """The actor's draft of a workflow they see, or None."""
    workflow = workflows.get_visible(db, actor, workflow_id)
    return _own(db, workflow.id, actor.id)


def put(db: Session, actor: User, workflow_id: int, *, base_version: int, definition: Any) -> WorkflowDraft:
    """The actor's draft, made or replaced: Forbidden unless they may save the workflow; Invalid for no workflow's
    content or one over a file's limit. Not checked as a save is: a draft may be unfinished."""
    definition = step_versions.upgrade(definition)  # a draft kept from before the update (plan 66)
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "editor")
    if not isinstance(definition, dict) or not isinstance(definition.get("nodes", []), list):
        raise Invalid([FieldProblem("definition", NOT_A_FLOW)])
    if len(json.dumps(definition, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise Invalid([FieldProblem("definition", TOO_BIG)])
    values = {"base_version": int(base_version), "definition": copy.deepcopy(definition), "updated_at": utcnow()}
    draft = get(db, actor, workflow.id)
    if draft is None:
        try:
            with savepoint(db):
                draft = WorkflowDraft(workflow_id=workflow.id, user_id=actor.id, **values)
                db.add(draft)
                db.flush()
            return draft
        except IntegrityError:  # made meanwhile by the same person's other request (security review of 7. 12.)
            draft = _own(db, workflow.id, actor.id)
    for name, value in values.items():
        setattr(draft, name, value)
    db.flush()
    return draft


def discard(db: Session, actor: User, workflow_id: int) -> None:
    workflow = workflows.get_visible(db, actor, workflow_id)
    db.execute(delete(WorkflowDraft).where(WorkflowDraft.workflow_id == workflow.id, WorkflowDraft.user_id == actor.id))
