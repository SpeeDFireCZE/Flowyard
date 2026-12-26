# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person's unsaved changes of a workflow (the owner, 7. 12.: leave a workflow being worked on without saving it
to UAT or production, and find it as it was): the editor keeps them here as they are made, one draft for each person
and workflow, never seen by anyone else, never run. A save to UAT or production ends the draft
(workflow_versions.save), and so does Discard. Who may: one who may save the workflow (an editor of it).

One draft, but the workflow may be open twice, on the phone and at the desk: a page never writes over what another one
kept and it has not seen, nor takes it away (Page; audit of 24. 12. 2026: the last one that sent won, without a word)."""
from __future__ import annotations

import copy
import dataclasses
from typing import Any

from sqlalchemy import String, and_, cast, delete, or_, select, true, update
from sqlalchemy.orm import Session

from . import definitions, step_versions, workflows
from .db import added
from .i18n_keys import N_
from .models import User, WorkflowDraft, utcnow
from .projects import FieldProblem, Invalid

NOT_A_FLOW = N_("This is no workflow.")


# What names a draft as it is now: each page counts for itself, so its number alone names two (review of the audit's changes)
REVISION = WorkflowDraft.page + ":" + cast(WorkflowDraft.revision, String)


def revision_of(page: str, number: int) -> str:
    return f"{page}:{number}"


@dataclasses.dataclass(frozen=True)
class Page:
    """An open page of the editor: its name (made up as it opens), the number it gives what it sends now, one more with
    each, and the draft it knows (revision_of), which another page may have kept (None: it knows none). Its own requests
    are told by their numbers, so one that comes late never puts older content over a newer one."""

    name: str
    revision: int
    knows: str | None

    def seen(self) -> Any:
        """The drafts it may write over: the one it knows, and one of its own of before."""
        return or_(REVISION == self.knows, and_(WorkflowDraft.page == self.name, WorkflowDraft.revision < self.revision))


class ChangedElsewhere(Exception):
    """Another page kept a draft this one has not seen; `revision`: which."""

    def __init__(self, revision: str) -> None:
        super().__init__(revision)
        self.revision = revision


def _own(workflow_id: int, user_id: int, page: Page | None = None) -> Any:
    """The person's draft of the workflow, with a page only one it has seen."""
    return and_(WorkflowDraft.workflow_id == workflow_id, WorkflowDraft.user_id == user_id,
                page.seen() if page else true())


def get(db: Session, actor: User, workflow_id: int) -> WorkflowDraft | None:
    """The actor's draft of a workflow they see, or None."""
    workflow = workflows.get_visible(db, actor, workflow_id)
    return db.scalar(select(WorkflowDraft).where(_own(workflow.id, actor.id)).execution_options(populate_existing=True))


def put(db: Session, actor: User, workflow_id: int, *, base_version: int, definition: Any, page: Page | None = None) -> None:
    """The actor's draft, made or replaced: Forbidden unless they may save the workflow; Invalid for no workflow's
    content; ChangedElsewhere for a page that has not seen the draft there. Not checked as a save is: a draft may be
    unfinished. No `page`: the editor of 1.2.2, open since before the update; its work is no known page's."""
    definition = step_versions.upgrade(definition)  # a draft kept from before the update (plan 66)
    workflow = workflows.get_as(db, actor, workflow_id, "editor")
    if not definitions.is_a_flow(definition):  # who goes over the drafts reads their steps
        raise Invalid([FieldProblem("definition", NOT_A_FLOW)])
    values = {"base_version": int(base_version), "definition": copy.deepcopy(definition), "updated_at": utcnow(),
              "page": page.name if page else "", "revision": page.revision if page else 0}
    change = update(WorkflowDraft).where(_own(workflow.id, actor.id, page)) \
        .values({**values, **({} if page else {"revision": WorkflowDraft.revision + 1})}) \
        .execution_options(synchronize_session=False)  # one statement: a save ends the draft meanwhile
    if db.execute(change).rowcount or added(db, WorkflowDraft(workflow_id=workflow.id, user_id=actor.id, **values)):
        return
    if not db.execute(change).rowcount:  # there is one: another page's, else this page's, made by its other request
        raise ChangedElsewhere(db.scalar(select(REVISION).where(_own(workflow.id, actor.id))) or "")


def end(db: Session, workflow_id: int, user_id: int, page: Page | None = None) -> None:
    """The person's draft goes; with a page only one it has seen."""
    db.execute(delete(WorkflowDraft).where(_own(workflow_id, user_id, page)).execution_options(synchronize_session=False))


def discard(db: Session, actor: User, workflow_id: int, page: Page | None = None) -> None:
    end(db, workflows.get_visible(db, actor, workflow_id).id, actor.id, page)
