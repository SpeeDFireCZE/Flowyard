# SPDX-License-Identifier: AGPL-3.0-or-later
"""The people, projects and workflows the tests of the API (test_api_projects, test_api_workflows)
and of rows deleted meanwhile (test_vanished_rows) work with, and the helpers they share.

Olivia and Adam are admins of the instance; Mia and Otto are members. Finance is a team
project Olivia founded with Mia as a member. Workflows: Plan (Olivia's personal project), Invoices
(Finance), Notes (Mia's personal project) and List (Otto's personal project). Mia is an owner of
Finance; set_role() gives somebody another role there."""
from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select

from flowyard import api_keys, projects, web_sessions, workflows
from flowyard.models import ApiKey, AuditEvent, Group, GroupMember, Project, ProjectMember, User, UserSession, Workflow
from flowyard.text_keys import fold
from tests.conftest import sign_in_cookie

API = {"X-Flowyard": "1"}
PEOPLE = (("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("mia", "Mia", "member"),
          ("otto", "Otto", "member"))
WORKFLOWS = (("Plan", "owner", "owner", ["plan"]), ("Invoices", "mia", "finance", ["money", "shared"]),
             ("Notes", "mia", "mia", ["mia-only", "shared"]), ("List", "otto", "otto", ["otto-only"]))


def add_user(db, name: str, role: str = "member", **fields: Any) -> User:
    """A person with a personal project of their own, at an address no other test's person has."""
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role, **fields)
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


def another_sign_in(client, user_id: int, *, ip: str | None = None, agent: str | None = None, **fields: Any) -> tuple[str, str]:
    """A sign-in of the account elsewhere, some `fields` of its session as given: (its id, its cookie)."""
    with client.app.state.database.session() as db:
        token = web_sessions.create_session(db, db.get(User, user_id), max_age=timedelta(hours=1), ip=ip, agent=agent)
        db.flush()
        row = db.scalar(select(UserSession).where(UserSession.token_hash == web_sessions._hash(token)))
        for name, value in fields.items():
            setattr(row, name, value)
        return row.id, token


def last_event(database) -> int:
    with database.session() as db:
        return db.scalar(select(func.max(AuditEvent.id))) or 0


def events_after(database, last: int) -> list[tuple[Any, ...]]:
    """(action, actor id, target type, target id, details, ip) of the events after `last`."""
    with database.session() as db:
        return [(event.action, event.actor_id, event.target_type, event.target_id, event.details, event.ip)
                for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last).order_by(AuditEvent.id))]


def changes_after(database, last: int) -> list[tuple[Any, ...]]:
    """events_after without the address."""
    return [event[:5] for event in events_after(database, last)]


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


def until(what: Callable[[], Any], seconds: float = 10.0) -> Any:
    """What `what()` gives once it is true, looked at again and again for so long; else what it gave last."""
    end = time.monotonic() + seconds
    while not (found := what()) and time.monotonic() < end:
        time.sleep(0.02)
    return found


class Beside(threading.Thread):
    """Somebody else's work at the same moment, in a thread of its own: what it `gave`, or how it `failed`."""

    def __init__(self, work: Callable[[], Any], name: str | None = None) -> None:
        super().__init__(name=name)
        self.work, self.gave, self.failed = work, None, None

    def run(self) -> None:
        try:
            self.gave = self.work()
        except Exception as error:  # noqa: BLE001 - the test looks at it
            self.failed = error

    def end(self) -> Exception | None:
        """How it failed, once it is over; None when it did its work."""
        self.join(40)
        assert not self.is_alive()
        return self.failed


def stored_workflow(database, workflow_id: int) -> tuple | None:
    """(name, project id, description, tag names) as stored; None when it is gone or in the trash
    (design of the trash: nobody sees it there)."""
    with database.session() as db:
        workflow = db.get(Workflow, workflow_id)
        return None if workflow is None or workflow.deleted_at is not None else (
            workflow.name, workflow.project_id, workflow.description, [tag.name for tag in workflow.tags])


def personal_id(database, user) -> int:
    with database.session() as db:
        return db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == user.id))


def problems_of(error) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in error.value.problems]


def stored_user(database, user_id: int) -> User | None:
    with database.session() as db:
        return db.get(User, user_id)


def sessions_of(database, user: User) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == user.id))


def own_keys(database, user_id: int) -> list[str]:
    with database.session() as db:
        return list(db.scalars(select(ApiKey.name).where(ApiKey.user_id == user_id).order_by(ApiKey.id)))


def add_group(db, name, users=()) -> Group:
    group = Group(name=name, name_key=fold(name))
    db.add(group)
    db.flush()
    db.add_all([GroupMember(group_id=group.id, user_id=user.id) for user in users])
    return group


def personal_key(client, user, name="Laptop") -> str:
    with client.app.state.database.session() as db:
        _key, token = api_keys.create_personal(db, db.get(User, user.id), name=name)
    return token


def service_key(client, scopes=("*",), name="Grafana") -> str:
    with client.app.state.database.session() as db:
        actor = db.scalar(select(User).where(User.instance_role == "admin").order_by(User.id).limit(1))
        _key, token = api_keys.create_service(db, actor, name=name, scopes=list(scopes))
    return token


def use_language(client, language: str) -> None:
    assert client.put("/api/v1/me/language", json={"language": language}, headers=API).status_code == 200
