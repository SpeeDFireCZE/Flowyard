# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drafts of custom steps (plan 60, Task 1): a step being made in Flowyard. A draft keeps its file's content as it
is typed, valid or not, and is seen by no workflow; it is checked as a file only when it is installed (then it
goes). Edit of an installed step makes a draft of the next patch version: installed versions never change (plan
59). A save names the revision it was made on; another one is refused (two tabs, two people). Who may: rights.py."""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import definitions, strict_json
from ..i18n_keys import N_
from ..models import CustomStep, CustomStepDraft, User, utcnow
from ..projects import FieldProblem, Invalid, NotFound, by_id
from . import format as step_format
from . import rights, store

SKELETON: dict[str, Any] = {
    "format": step_format.FORMAT, "id": "my.step", "version": "1.0.0", "name": "My step", "description": "",
    "icon": "custom", "allowed": {"http": []}, "fields": [],
    "operations": [{"name": "run", "label": "Run", "fields": [], "blocks": []}], "scripts": {}}


NOT_JSON = N_("This is no JSON. Paste the whole file, from its first curly bracket to its last.")
TOO_DEEP = N_("The file is nested too deep: a step's file is a few levels deep.")
MAX_DEPTH = 40  # a step's file is about 8 levels deep (review of plan 61, I2: deeper ones broke the parser and copy)


class Changed(Exception):
    """The draft was saved meanwhile on another revision."""


def _next_patch(version: str) -> str:
    major, minor, patch = store.version_key(version)
    return f"{major}.{minor}.{patch + 1}"


def new(db: Session, actor: User, data: dict[str, Any] | None = None) -> CustomStepDraft:
    """A new draft: the skeleton, or a copy of `data` (an example, a pasted file; plan 61), as it is, valid or not."""
    draft = CustomStepDraft(data=copy.deepcopy(SKELETON if data is None else data), created_by=actor.id)
    db.add(draft)
    db.flush()
    return draft


def read_json(text: str | bytes, field: str, not_json: str = NOT_JSON) -> Any:
    """A step's file as text, read once for every way in (a pasted text, an import, an install; security review of
    7. 12., L4): Invalid when it is no JSON (`not_json` at `field`) or too deep. A request brings at most 2 MB."""
    try:
        data = strict_json.loads(text)
    except ValueError:  # UnicodeDecodeError too
        raise Invalid([FieldProblem(field, not_json)]) from None
    if definitions.too_deep(data, MAX_DEPTH):
        raise Invalid([FieldProblem(field, TOO_DEEP)])
    return data


def from_text(text: str) -> dict[str, Any]:
    """A pasted file (an AI's answer; plan 61) read as a draft's content: Invalid as read_json says, or for no object.
    Whether it is a valid step, the draft's problems say."""
    data = read_json(text, "text")
    if not isinstance(data, dict):
        raise Invalid([FieldProblem("text", step_format.NOT_A_STEP)])
    return data


def from_installed(db: Session, actor: User, row_id: int) -> CustomStepDraft:
    """A draft of the installed version `row_id`, as the next patch above the newest installed version of the step
    (review of plan 60, M3: Edit of an older one made a version installed already)."""
    row = store.get(db, row_id)
    versions = db.scalars(select(CustomStep.version).where(CustomStep.step_id == row.step_id)).all()
    draft = new(db, actor, {**row.data, "version": _next_patch(max(versions, key=store.version_key))})
    draft.from_version = row.version
    db.flush()
    return draft


def listed(db: Session, viewer: User) -> list[CustomStepDraft]:
    """The drafts `viewer` sees: an admin all, anybody else their own; the newest first."""
    query = select(CustomStepDraft).order_by(CustomStepDraft.updated_at.desc(), CustomStepDraft.id.desc())
    if not rights.sees_all_drafts(viewer):
        query = query.where(CustomStepDraft.created_by == viewer.id)
    return list(db.scalars(query))


def get(db: Session, viewer: User, draft_id: int) -> CustomStepDraft:
    draft = by_id(db, CustomStepDraft, draft_id)
    if draft is None or not (rights.sees_all_drafts(viewer) or draft.created_by == viewer.id):
        raise NotFound()
    return draft


def save(db: Session, actor: User, draft_id: int, data: Any, revision: int) -> CustomStepDraft:
    """The draft's content as typed, on `revision`: Changed on another one, Invalid when it is no object or nested too
    deep. A request brings at most 2 MB."""
    draft = get(db, actor, draft_id)
    if not isinstance(data, dict):
        raise Invalid([FieldProblem("data", step_format.NOT_A_STEP)])
    if definitions.too_deep(data, MAX_DEPTH):
        raise Invalid([FieldProblem("data", TOO_DEEP)])
    # One conditional UPDATE (review of plan 60, M2): of two saves on one revision at the same time, one passes
    done = db.execute(update(CustomStepDraft).where(CustomStepDraft.id == draft.id, CustomStepDraft.revision == revision)
                      .values(data=data, revision=revision + 1, updated_at=utcnow())
                      .execution_options(synchronize_session=False))
    if done.rowcount != 1:
        raise Changed()
    db.refresh(draft)
    return draft


def problems(data: Any) -> list[dict[str, Any]]:
    """What the draft still lacks to be installed, by part ({"part", "message", "values"}); [] when it is a step."""
    try:
        step_format.check(data)
    except Invalid as refused:
        return [{"part": one.field, "message": one.message, "values": dict(one.values)} for one in refused.problems]
    return []


def install(db: Session, actor: User, draft_id: int, ip: str | None) -> CustomStep:
    """The draft checked and installed as an import is (store.install, audited there); then the draft goes. The
    caller refreshes the registry after its commit."""
    draft = get(db, actor, draft_id)
    row = store.install(db, actor, copy.deepcopy(draft.data), ip)
    db.delete(draft)
    db.flush()
    return row


def delete(db: Session, actor: User, draft_id: int) -> None:
    db.delete(get(db, actor, draft_id))
    db.flush()
