# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name and password a form asks for (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): set by an editor of
the workflow in the step's window, one pair a Form start step for its three addresses, kept outside the definition
(never in a version, an export or a copy), the password hashed as Flowyard's own and never shown again."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import accounts, audit
from ..db import added
from ..i18n_keys import N_
from ..models import FormLogin, User, utcnow
from ..projects import FieldProblem, Invalid
from . import step_keeps

MAX_USERNAME = 200
NAME_NEEDED = N_("Enter a name.")


def get(db: Session, actor: User, workflow_id: int, node_id: Any) -> dict[str, Any]:
    """The step's name and whether a password is set (an editor of the workflow); never the password."""
    workflow = step_keeps.editable(db, actor, workflow_id, node_id)
    row = login(db, workflow.id, node_id)
    return {"username": row.username if row else "", "password_set": row is not None}


def put(db: Session, actor: User, workflow_id: int, node_id: Any, username: Any, password: Any, *,
        ip: str | None) -> dict[str, Any]:
    """Set the step's name and password (at least as long as an account's); audited with the step only."""
    workflow = step_keeps.editable(db, actor, workflow_id, node_id)
    name = username.strip() if isinstance(username, str) else ""
    problems = []
    if not name or len(name) > MAX_USERNAME or not name.isprintable():
        problems.append(FieldProblem("username", NAME_NEEDED))
    problem = accounts.password_problem(password if isinstance(password, str) else "")
    if problem is not None:
        problems.append(FieldProblem("password", problem, {"min": accounts.MIN_PASSWORD_LENGTH}
                                     if "{min}" in problem else {}))
    if problems:
        raise Invalid(problems)
    kept = {"username": name, "password_hash": accounts.hash_password(password), "updated_by": actor.id,
            "updated_at": utcnow()}  # a new password ends the old cookies (they carry the time)
    row = login(db, workflow.id, node_id)
    if row is None and not added(db, FormLogin(workflow_id=workflow.id, node_id=node_id, **kept)):
        row = login(db, workflow.id, node_id)  # set meanwhile by another request (a double click)
    if row is not None:
        for column, value in kept.items():
            setattr(row, column, value)
    db.flush()
    audit.record(db, "form_login.changed", actor=actor, target_type="workflow", target_id=workflow.id, ip=ip,
                 details={"step": node_id})
    return {"username": name, "password_set": True}


def login(db: Session, workflow_id: int, node_id: str) -> FormLogin | None:
    return db.scalar(select(FormLogin).where(FormLogin.workflow_id == workflow_id, FormLogin.node_id == node_id))


def matches(db: Session, workflow_id: int, node_id: str, username: str, password: str) -> FormLogin | None:
    """The step's login when the name and password are right (the hash's check takes its time either way)."""
    row = login(db, workflow_id, node_id)
    right = accounts.verify_password(password, row.password_hash if row else None)
    return row if row is not None and right and username.strip() == row.username else None


def tidy(db: Session, workflow: Any, started_from: Any) -> None:
    """After a save, as a Webhook step's tokens (review of plan 29, 10): the logins of steps that are gone."""
    for row in step_keeps.left_behind(db, workflow, FormLogin, FormLogin.updated_at, started_from):
        db.delete(row)
