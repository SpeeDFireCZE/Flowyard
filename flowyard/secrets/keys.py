# SPDX-License-Identifier: AGPL-3.0-or-later
"""The keys of projects and workflows (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 1): a
secret in a vault says in its tag, comment or metadata which project (`fy-pr-…`) or workflow (`fy-wf-…`) it
belongs to. A key is made at random when first asked for (not from the id: two instances on one vault would
share ids) and never changes."""
from __future__ import annotations

import re
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import maintenance
from ..db import added
from ..models import Project, SecretKey, Workflow

ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
LENGTH = 10
KEY = re.compile(r"(?<![a-z0-9-])fy-(?:pr|wf)-[a-z0-9]{10}(?![a-z0-9-])")


def key_of(db: Session, owner: Project | Workflow) -> str:
    """The key of a project or workflow, made now when it has none."""
    found = existing(db, owner)
    if found:
        return found
    column, prefix = ("project_id", "fy-pr-") if isinstance(owner, Project) else ("workflow_id", "fy-wf-")
    key = prefix + "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    if added(db, SecretKey(key=key, **{column: owner.id})):
        return key
    return existing(db, owner)  # another request made it meanwhile: theirs


def shown(db: Session, owner: Project | Workflow) -> str | None:
    """The key as a page shows it, made now when it has none; not while the database moves: the new one would have
    another (audit of 24. 12. 2026)."""
    return existing(db, owner) if maintenance.on() else key_of(db, owner)


def existing(db: Session, owner: Project | Workflow) -> str | None:
    """The key of a project or workflow if it has one (a run never makes one: no secret can carry it yet)."""
    column = SecretKey.project_id if isinstance(owner, Project) else SecretKey.workflow_id
    return db.scalar(select(SecretKey.key).where(column == owner.id))


def found_in(text: str) -> frozenset[str]:
    """The keys written in a tag, comment or metadata (whole words: fy-wf-abc… inside a longer word is none)."""
    return frozenset(KEY.findall((text or "").lower()))
