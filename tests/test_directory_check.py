# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accounts gone from LDAP (plan 47; the owner chose it on 4. 12.: the directory daily, SSO by hand): a daily task asks
the directory for each LDAP account; one that is no longer there is deleted when it has no workflow of its own, else
disabled and marked. A directory that cannot be asked, or that lost too many at once, changes nothing."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard import directory_check, workflows
from flowyard.auth import ldap
from flowyard.models import AuditEvent, Setting, User
from flowyard.task_jobs import JobFailed


def person(username, dn):
    return ldap.DemoPerson(username=username, dn=dn, password="x", email=f"{username}@example.com", name=username,
                           groups=())


def account(db, username, dn, *, with_workflow=False):
    from tests._world import add_user

    made = add_user(db, username, "member")
    made.auth_source, made.external_id = "ldap", dn
    db.flush()
    if with_workflow:
        workflows.create(db, made, name=f"{username}'s flow")
    return made


@pytest.fixture
def directory(database):
    with database.session() as db:
        for one in ("ada", "bob", "cyd", "dan"):
            account(db, one, f"uid={one},ou=people,dc=example,dc=org", with_workflow=one == "cyd")
    return ldap.DemoDirectory([person(one, f"uid={one},ou=people,dc=example,dc=org") for one in ("ada", "dan")])


def test_gone_accounts_are_deleted_or_disabled_and_marked(database, directory):
    with database.session() as db:
        report = directory_check.run(db, directory)
    assert (report.checked, report.deleted, report.disabled) == (4, 1, 1)
    with database.session() as db:
        left = {one.name: one for one in db.scalars(select(User).where(User.auth_source == "ldap"))}
        assert set(left) == {"ada", "cyd", "dan"}
        from flowyard.models import DirectoryGone

        assert left["cyd"].disabled and db.get(DirectoryGone, left["cyd"].id) is not None
        assert not left["ada"].disabled and db.get(DirectoryGone, left["ada"].id) is None
        actions = {event.action for event in db.scalars(select(AuditEvent))}
        assert {"user.deleted", "user.disabled"} <= actions
        assert set(db.scalars(select(AuditEvent.actor_email).where(AuditEvent.action.in_(("user.deleted", "user.disabled"))))) \
            == {"the directory check"}  # not manage.py, which nobody ran


def test_a_directory_that_cannot_be_asked_changes_nothing(database, directory):
    class Broken(ldap.DemoDirectory):
        def look_up(self, people):
            raise ldap.Unavailable("down")

    with database.session() as db, pytest.raises(JobFailed) as failed:
        directory_check.run(db, Broken([]))
    assert failed.value.values == {"detail": "down"}
    with database.session() as db:
        assert len(list(db.scalars(select(User).where(User.auth_source == "ldap", User.disabled.is_(False))))) == 4


def test_too_many_gone_at_once_changes_nothing(database, directory):
    with database.session() as db, pytest.raises(JobFailed) as refused:
        directory_check.run(db, ldap.DemoDirectory([]))
    assert refused.value.values["count"] == 4
    with database.session() as db:
        assert not any(one.disabled for one in db.scalars(select(User).where(User.auth_source == "ldap")))


def test_an_account_already_disabled_is_left_as_it_is(database, directory):
    with database.session() as db:
        db.scalar(select(User).where(User.name == "bob")).disabled = True
    with database.session() as db:
        report = directory_check.run(db, directory)
    assert (report.checked, report.deleted, report.disabled) == (3, 0, 1)


def test_the_task_exists_and_says_when_ldap_is_off(client):
    from flowyard import tasks

    assert "ldap_accounts" in tasks.TASKS
    database, settings = client.app.state.database, client.app.state.settings
    assert tasks.run(database, settings, "ldap_accounts", owner_id="test")
    with database.session() as db:
        state = tasks.state(db, "ldap_accounts")
    assert state["outcome"] == "ok" and state["message"] == directory_check.LDAP_OFF


def test_the_task_names_whom_it_leaves_to_the_admins(client, monkeypatch):
    from flowyard import tasks

    moved = [person("ada", "uid=ada,ou=managers,dc=x"), person("bob", "uid=bob,ou=people,dc=x"), person("cyd", "uid=cyd,ou=people,dc=x")]
    monkeypatch.setattr(ldap, "directory_for", lambda *given: ldap.DemoDirectory(moved))
    database, settings = client.app.state.database, client.app.state.settings
    with database.session() as db:
        for one in ("ada", "bob", "cyd"):
            account(db, one, f"uid={one},ou=people,dc=x").email = f"{one}@example.com"
        db.add(Setting(key="ldap.enabled", value="1"))
    assert tasks.run(database, settings, "ldap_accounts", owner_id="test")
    with database.session() as db:
        state = tasks.state(db, "ldap_accounts")
    assert (state["outcome"], state["message"], state["values"]["left"]) == ("ok", directory_check.LEFT, "ada")


def test_the_users_page_marks_one_gone_from_the_directory(client, owner):
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login

    with client.app.state.database.session() as db:
        made = account(db, "eve", "uid=eve,dc=example,dc=org")
        made.disabled = True
        from flowyard.models import DirectoryGone

        db.add(DirectoryGone(user_id=made.id))
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert "Not in the directory" in client.get("/settings?section=users").text


def test_a_marked_account_goes_once_its_workflows_are_moved_away(database, directory):
    from flowyard.models import Workflow, utcnow

    with database.session() as db:
        directory_check.run(db, directory)
    with database.session() as db:
        cyd = db.scalar(select(User).where(User.name == "cyd"))
        for flow in db.scalars(select(Workflow).where(Workflow.created_by == cyd.id)):
            flow.deleted_at = utcnow()
    with database.session() as db:
        report = directory_check.run(db, directory)
        assert report.deleted == 1 and db.scalar(select(User).where(User.name == "cyd")) is None
