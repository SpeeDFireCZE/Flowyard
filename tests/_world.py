# SPDX-License-Identifier: AGPL-3.0-or-later
"""The people, projects and workflows the tests of the API (test_api_projects, test_api_workflows)
and of rows deleted meanwhile (test_vanished_rows) work with, and the helpers they share.

Olivia and Adam are admins of the instance; Mia and Otto are members. Finance is a team
project Olivia founded with Mia as a member. Workflows: Plan (Olivia's personal project), Invoices
(Finance), Notes (Mia's personal project) and List (Otto's personal project). Mia is an owner of
Finance; set_role() gives somebody another role there."""
from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import delete, func, select

from flowyard import projects, workflows
from flowyard.models import AuditEvent, Project, ProjectMember, User, Workflow
from tests.conftest import sign_in_cookie

API = {"X-Flowyard": "1"}
PEOPLE = (("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("mia", "Mia", "member"),
          ("otto", "Otto", "member"))
WORKFLOWS = (("Plan", "owner", "owner", ["plan"]), ("Invoices", "mia", "finance", ["money", "shared"]),
             ("Notes", "mia", "mia", ["mia-only", "shared"]), ("List", "otto", "otto", ["otto-only"]))


def add_user(db, name: str, role: str) -> User:
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


def build(database) -> tuple[dict[str, User], dict[str, int]]:
    """(the people by key, the ids of the projects and workflows by key and name)."""
    with database.session() as db:
        people = {key: add_user(db, name, role) for key, name, role in PEOPLE}
    ids: dict[str, int] = {}
    with database.session() as db:
        finance = projects.create_team(db, people["owner"], name="Finance", color="#7db2ff", description="Money")
        db.add(ProjectMember(project_id=finance.id, user_id=people["mia"].id, role="owner"))
        ids["finance"] = finance.id
        for key, user in people.items():
            ids[key] = db.scalar(select(Project.id).where(Project.kind == "personal",
                                                          Project.owner_user_id == user.id))
    for name, actor, project, tags in WORKFLOWS:
        with database.session() as db:
            workflow = workflows.create(db, people[actor], name=name, project_id=ids[project])
            workflows.update(db, people[actor], workflow.id, name=name, description="", tags=tags)
            ids[name] = workflow.id
    return people, ids


def set_role(database, project_id: int, user: User, role: str) -> None:
    """Make `user` a direct member of the project in `role` (a member already: in that role now)."""
    with database.session() as db:
        member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id,
                                                       ProjectMember.user_id == user.id))
        if member is None:
            db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
        else:
            member.role = role


def sign_in(client, user: User):
    """The client, signed in as `user` from now on (the previous session's cookie is replaced)."""
    sign_in_cookie(client, user.id)
    return client


def last_event(database) -> int:
    with database.session() as db:
        return db.scalar(select(func.max(AuditEvent.id))) or 0


def events_after(database, last: int) -> list[tuple[Any, ...]]:
    """(action, actor id, target type, target id, details, ip) of the events after `last`."""
    with database.session() as db:
        return [(event.action, event.actor_id, event.target_type, event.target_id, event.details, event.ip)
                for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last).order_by(AuditEvent.id))]


def delete_meanwhile(monkeypatch, database, module, step: str, model, row_id: int) -> None:
    """Another request deletes the row of `model` right after `step` of `module` ran: after the
    check, before the write."""
    original = getattr(module, step)

    def step_then_delete(*args, **kwargs):
        result = original(*args, **kwargs)
        with database.session() as other:
            other.execute(delete(model).where(model.id == row_id))
        return result

    monkeypatch.setattr(module, step, step_then_delete)


def stored_workflow(database, workflow_id: int) -> tuple | None:
    """(name, project id, description, tag names) as stored; None when it is gone or in the trash
    (design of the trash: nobody sees it there)."""
    with database.session() as db:
        workflow = db.get(Workflow, workflow_id)
        return None if workflow is None or workflow.deleted_at is not None else (
            workflow.name, workflow.project_id, workflow.description, [tag.name for tag in workflow.tags])
