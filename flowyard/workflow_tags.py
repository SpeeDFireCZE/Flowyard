# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tags of workflows: shared by the whole instance, one tag per folded name ("Slack" and
"slack" are one tag, the first spelling stays), and gone when no workflow has them any more.

The list of tags somebody is offered holds only the tags of the workflows they see (design 0.1
section 6.5). Being shared, a tag still says a little: who tags a workflow with a name that only a
project they do not see has gets that tag, in its first spelling, so a guessed name can tell that
it exists and how it is spelled (tags of a project's own would end that)."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, delete, exists, or_, select, true
from sqlalchemy.orm import Session

from . import projects
from .db import added
from .i18n_keys import N_
from .models import MAX_TAG_NAME, Project, Tag, Workflow, WorkflowTag
from .models.workflows import MAX_TAG_NAME_KEY
from .principals import Viewer
from .projects import FieldProblem
from .text_keys import fold, has_control_characters

MAX_TAGS = 20

TOO_MANY = N_("A workflow can have at most {max} tags.")
TOO_LONG = N_("A tag can have at most {max} characters.")
# fold() made the tag longer than its key column (ligatures and the like come apart).
KEY_TOO_LONG = N_("A tag is too long.")
# The pages enter tags as one text separated by commas, so a comma cannot be part of a tag.
NOT_ALLOWED = N_("A tag contains characters that are not allowed.")


def _tag_problem(name: str) -> FieldProblem | None:
    if len(name) > MAX_TAG_NAME:
        return FieldProblem("tags", TOO_LONG, {"max": MAX_TAG_NAME})
    if has_control_characters(name) or "," in name:
        return FieldProblem("tags", NOT_ALLOWED)
    if len(fold(name)) > MAX_TAG_NAME_KEY:
        return FieldProblem("tags", KEY_TOO_LONG)
    return None


def normalize(names: Iterable[str]) -> tuple[dict[str, str], list[FieldProblem]]:
    """({folded key: name} of the distinct tags, trimmed and without empty ones, the first
    spelling of each key; the problems for the field "tags", each once)."""
    wanted: dict[str, str] = {}
    problems: list[FieldProblem] = []
    for raw in names:
        name = raw.strip()
        if not fold(name):
            continue
        problem = _tag_problem(name)
        if problem is not None:
            if problem not in problems:
                problems.append(problem)
            continue
        wanted.setdefault(fold(name), name)
    if len(wanted) > MAX_TAGS:
        problems.append(FieldProblem("tags", TOO_MANY, {"max": MAX_TAGS}))
    return wanted, problems


def _held(db: Session, which: Any) -> list[Tag]:
    """The tags, held until the transaction ends, always in one order (two requests never wait for each other): a tag that
    one gives never goes as another's orphan at the same moment (audit of 24. 12. 2026)."""
    return list(db.scalars(select(Tag).where(which).order_by(Tag.id).with_for_update()))


def _tag(db: Session, key: str, name: str) -> Tag:
    """A new tag, or the one another request made meanwhile."""
    tag = Tag(name=name, name_key=key)
    return tag if added(db, tag) else db.scalar(select(Tag).where(Tag.name_key == key))


def resolve(db: Session, wanted: dict[str, str], removed: Iterable[int] = ()) -> list[Tag]:
    """The tags for normalize()'s keys, existing ones reused and missing ones created, by key; those `removed` are held
    with them (drop_orphans comes after)."""
    found = {tag.name_key: tag for tag in _held(db, or_(Tag.name_key.in_(sorted(wanted)), Tag.id.in_(list(removed))))}
    return [found[key] if key in found else _tag(db, key, wanted[key]) for key in sorted(wanted)]


def drop_orphans(db: Session, tag_ids: Iterable[int]) -> None:
    """Delete those of the tags that no workflow has any more."""
    tag_ids = list(tag_ids)
    if tag_ids:
        _held(db, Tag.id.in_(tag_ids))
        db.execute(delete(Tag).where(Tag.id.in_(tag_ids), ~exists().where(WorkflowTag.tag_id == Tag.id))
                   .execution_options(synchronize_session="fetch"))


def visible_tags(db: Session, viewer: Viewer, *, project_id: int | None = None, mine: bool = False) -> list[str]:
    """The names of the tags on workflows of the viewer's default lists (the overview's), or of
    one project the viewer may see (NotFound otherwise), by their folded name; with `mine`, only
    of the projects the viewer owns (the overview's Mine)."""
    if project_id is not None:
        where = and_(Workflow.project_id == projects.get_visible(db, viewer, project_id).id,
                     projects.workflow_condition(viewer))
    else:
        from .workflows import readable_condition  # flowyard.workflows imports this module

        where = readable_condition(viewer, include_others_personal=False)
    owned = projects.owned_workflow_condition(viewer) if mine else true()
    used = exists().where(WorkflowTag.tag_id == Tag.id, WorkflowTag.workflow_id == Workflow.id,
                          Workflow.project_id == Project.id, where, owned)
    return list(db.scalars(select(Tag.name).where(used).order_by(Tag.name_key, Tag.name)))
