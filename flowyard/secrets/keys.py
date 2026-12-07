# SPDX-License-Identifier: AGPL-3.0-or-later
"""The keys of projects and workflows (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 1): a
secret in a vault says in its tag, comment or metadata which project (`fy-pr-…`) or workflow (`fy-wf-…`) it
belongs to. A key is made at random when first asked for (not from the id: two instances on one vault would
share ids) and never changes."""
from __future__ import annotations

import re
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import savepoint
from ..models import Project, SecretKey, Workflow

ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
LENGTH = 10
KEY = re.compile(r"(?<![a-z0-9-])fy-(?:pr|wf)-[a-z0-9]{10}(?![a-z0-9-])")


def key_of(db: Session, owner: Any) -> str:
    """The key of a project or workflow, made now when it has none."""
    if isinstance(owner, Project):
        column, prefix = SecretKey.project_id, "fy-pr-"
    elif isinstance(owner, Workflow):
        column, prefix = SecretKey.workflow_id, "fy-wf-"
    else:
        raise TypeError(f"no key for {type(owner).__name__}")
    found = db.scalar(select(SecretKey.key).where(column == owner.id))
    if found:
        return found
    key = prefix + "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    try:
        with savepoint(db):  # another request made it meanwhile: theirs
            db.add(SecretKey(key=key, **{column.key: owner.id}))
            db.flush()
    except IntegrityError:
        return db.scalar(select(SecretKey.key).where(column == owner.id))
    return key


def existing(db: Session, owner: Any) -> str | None:
    """The key of a project or workflow if it has one (a run never makes one: no secret can carry it yet)."""
    column = SecretKey.project_id if isinstance(owner, Project) else SecretKey.workflow_id
    return db.scalar(select(SecretKey.key).where(column == owner.id))


def found_in(text: str) -> set[str]:
    """The keys written in a tag, comment or metadata (whole words: fy-wf-abc… inside a longer word is none)."""
    return set(KEY.findall((text or "").lower()))
