# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drafts of custom steps (plan 60, Task 1): a step being made in Flowyard. A draft keeps its file's content as it
is typed, valid or not, and is seen by no workflow; it is checked as a file only when it is installed (then it
goes). Edit of an installed step makes a draft of the next patch version: installed versions never change (plan
59). A save names the revision it was made on; another one is refused (two tabs, two people). Who may: rights.py."""
from __future__ import annotations

import copy
import json
import math
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..i18n_keys import N_
from ..models import CustomStep, CustomStepDraft, User, utcnow
from ..projects import FieldProblem, Invalid, NotFound
from ..workflow_files import MAX_BYTES, TOO_BIG
from . import format as step_format
from . import rights, store

SKELETON: dict[str, Any] = {
    "format": step_format.FORMAT, "id": "my.step", "version": "1.0.0", "name": "My step", "description": "",
    "icon": "custom", "allowed": {"http": []}, "fields": [],
    "operations": [{"name": "run", "label": "Run", "fields": [], "blocks": []}], "scripts": {}}


NOT_JSON = N_("This is no JSON. Paste the whole file, from its first curly bracket to its last.")
TOO_DEEP = N_("The file is nested too deep: a step's file is a few levels deep.")
MAX_DEPTH = 40  # a step's file is about 8 levels deep (review of plan 61, I2: deeper ones broke the parser and copy)


def _no_constant(name: str) -> Any:
    raise ValueError(name)  # NaN, Infinity: no JSON number (a JSON column refuses them)


def _finite(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(text)  # 1e999: inf, no JSON number (security review of 7. 12., L4)
    return number


def _too_deep(value: Any) -> bool:
    """Deeper than MAX_DEPTH, or a number that is no JSON number (NaN, inf: the drafts' API reads them; security review
    of 7. 12., L4), looked at without recursion."""
    waiting = [(value, 1)]
    while waiting:
        found, depth = waiting.pop()
        if depth > MAX_DEPTH or (isinstance(found, float) and not math.isfinite(found)):
            return True
        if isinstance(found, dict):
            waiting.extend((one, depth + 1) for one in found.values())
        elif isinstance(found, list):
            waiting.extend((one, depth + 1) for one in found)
    return False


class Changed(Exception):
    """The draft was saved meanwhile on another revision."""


def _next_patch(version: str) -> str:
    major, minor, patch = store.version_key(version)
    return f"{major}.{minor}.{patch + 1}"


def new(db: Session, actor: User, data: dict[str, Any] | None = None) -> CustomStepDraft:
    """A new draft: the skeleton, or a copy of `data` (an example, a pasted file; plan 61), as it is, valid or not."""
    draft = CustomStepDraft(data=copy.deepcopy(SKELETON if data is None else data), created_by=actor.id,
                            updated_by=actor.id)
    db.add(draft)
    db.flush()
    return draft


def read_json(text: str | bytes, field: str, not_json: str = NOT_JSON) -> Any:
    """A step's file as text, read once for every way in (a pasted text, an import, an install; security review of
    7. 12., L4): Invalid when it is over the file's limit, no JSON (`not_json` at `field`), holds NaN, Infinity or a
    number too large for a float, or is too deep."""
    if len(text if isinstance(text, bytes) else text.encode("utf-8")) > MAX_BYTES:
        raise Invalid([FieldProblem(field, TOO_BIG)])
    try:
        data = json.loads(text, parse_constant=_no_constant, parse_float=_finite)
    except RecursionError:
        raise Invalid([FieldProblem(field, TOO_DEEP)]) from None
    except ValueError:  # UnicodeDecodeError too
        raise Invalid([FieldProblem(field, not_json)]) from None
    if _too_deep(data):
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
    newest = max(versions, key=store.version_key)
    data = copy.deepcopy(row.data)
    data["version"] = _next_patch(newest)
    draft = CustomStepDraft(data=data, from_version=row.version, created_by=actor.id, updated_by=actor.id)
    db.add(draft)
    db.flush()
    return draft


def listed(db: Session, viewer: User) -> list[CustomStepDraft]:
    """The drafts `viewer` sees: an admin all, anybody else their own; the newest first."""
    query = select(CustomStepDraft).order_by(CustomStepDraft.updated_at.desc(), CustomStepDraft.id.desc())
    if not rights.sees_all_drafts(viewer):
        query = query.where(CustomStepDraft.created_by == viewer.id)
    return list(db.scalars(query))


def get(db: Session, viewer: User, draft_id: int) -> CustomStepDraft:
    draft = db.get(CustomStepDraft, draft_id) if isinstance(draft_id, int) and 0 < draft_id < 2**63 else None
    if draft is None or not (rights.sees_all_drafts(viewer) or draft.created_by == viewer.id):
        raise NotFound()
    return draft


def save(db: Session, actor: User, draft_id: int, data: Any, revision: int) -> CustomStepDraft:
    """The draft's content as typed, on `revision`: Changed on another one, Invalid when it is no object or over the
    file's limit."""
    draft = get(db, actor, draft_id)
    if not isinstance(data, dict):
        raise Invalid([FieldProblem("data", step_format.NOT_A_STEP)])
    if _too_deep(data):
        raise Invalid([FieldProblem("data", TOO_DEEP)])
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise Invalid([FieldProblem("data", TOO_BIG)])
    # One conditional UPDATE (review of plan 60, M2): of two saves on one revision at the same time, one passes
    done = db.execute(update(CustomStepDraft).where(CustomStepDraft.id == draft.id, CustomStepDraft.revision == revision)
                      .values(data=data, revision=revision + 1, updated_by=actor.id, updated_at=utcnow())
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
