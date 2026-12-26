# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner, 11. 12. 2026: the empty personal projects of users deleted before stayed under All projects → Personal
for good; migration 0053 trashes them, and keeps one that holds a live workflow for it to be moved."""
from __future__ import annotations

from alembic import command
from sqlalchemy import delete, select

from flowyard.db import Database
from flowyard.models import Project, User, Workflow
from tests._world import add_user
from tests.test_migrations import _migrate


def test_0053_trashes_the_empty_personal_projects_of_deleted_users(database_url):
    database = Database(database_url)
    try:
        with database.session() as db:
            from flowyard import projects

            empty, holding, alive = (add_user(db, name, "member") for name in ("Ema", "Hugo", "Iva"))
            ids = {user.name: projects.ensure_personal_project(db, user).id for user in (empty, holding, alive)}
            db.add(Workflow(project_id=ids["Hugo"], name="Kept", name_key="kept", created_by=holding.id,
                            updated_by=holding.id))
            db.flush()
            db.execute(delete(User).where(User.id.in_([empty.id, holding.id])))
    finally:
        database.dispose()
    _migrate(database_url, command.downgrade, "0052")
    database = Database(database_url)
    try:
        with database.session() as db:
            assert db.scalar(select(Project.deleted_at).where(Project.id == ids["Ema"])) is None
    finally:
        database.dispose()
    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    try:
        with database.session() as db:
            trashed = {name: db.scalar(select(Project.deleted_at).where(Project.id == ids[name])) is not None
                       for name in ids}
    finally:
        database.dispose()
    assert trashed == {"Ema": True, "Hugo": False, "Iva": False}
