# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name and password a form asks for (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): set by an editor of
the workflow in the step's window, one pair a Form start step for its three addresses, kept outside the definition
(never in a version, an export or a copy), the password hashed as Flowyard's own and never shown again."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import accounts, audit, roles, workflows
from ..i18n_keys import N_
from ..models import FormLogin, User, utcnow
from ..projects import FieldProblem, Invalid

MAX_USERNAME = 200
NAME_NEEDED = N_("Enter a name.")
NOT_A_STEP = N_("Not a step of this workflow.")


def _editable(db: Session, actor: User, workflow_id: int, node_id: Any) -> Any:
    workflow = workflows.get_visible(db, actor, workflow_id)
    roles.require_workflow(db, actor, workflow, "editor")
    if not isinstance(node_id, str) or not 0 < len(node_id) <= 64:
        raise Invalid([FieldProblem("node_id", NOT_A_STEP)])
    return workflow


def get(db: Session, actor: User, workflow_id: int, node_id: Any) -> dict[str, Any]:
    """The step's name and whether a password is set (an editor of the workflow); never the password."""
    workflow = _editable(db, actor, workflow_id, node_id)
    row = login(db, workflow.id, node_id)
    return {"username": row.username if row else "", "password_set": row is not None}


def put(db: Session, actor: User, workflow_id: int, node_id: Any, username: Any, password: Any, *,
        ip: str | None) -> dict[str, Any]:
    """Set the step's name and password (at least as long as an account's); audited with the step only."""
    workflow = _editable(db, actor, workflow_id, node_id)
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
    row = login(db, workflow.id, node_id)
    if row is None:
        row = FormLogin(workflow_id=workflow.id, node_id=node_id)
        db.add(row)
    row.username, row.password_hash = name, accounts.hash_password(password)
    row.updated_at, row.updated_by = utcnow(), actor.id  # a new password ends the old cookies (they carry the time)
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
    """After a save, as a Webhook step's tokens (review of plan 29, 10): the logins of steps that neither the version
    in UAT nor the one in production holds, set before the version the editor started from and over a day ago."""
    held = {node.get("id") for version in (workflow.uat_version, workflow.production_version) if version is not None
            for node in (version.definition or {}).get("nodes", []) if isinstance(node, dict)}
    before = min(started_from, utcnow() - timedelta(days=1))
    gone = [row.id for row in db.scalars(select(FormLogin).where(FormLogin.workflow_id == workflow.id))
            if row.node_id not in held and row.updated_at <= before]
    if gone:
        db.execute(delete(FormLogin).where(FormLogin.id.in_(gone)))

