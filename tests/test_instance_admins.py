# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance knows only admins and members (design of roles and workflow permissions, W1):
every admin may do what only the instance's owner did, and the instance always keeps an active
local admin with a password. The people are those of tests/test_users_admin.py: Olivia and Adam
are admins (local, with a password), Mia and Otto members, Dee a member from LDAP."""
from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

import manage
from flowyard import users_admin
from flowyard.db import Database
from flowyard.models import ADMIN_ROLES, INSTANCE_ROLES, User
from flowyard.projects import Invalid
from tests._world import sign_in
from tests.test_manage import env  # noqa: F401 - the fixture
from tests.test_users_admin import world  # noqa: F401 - the fixture


def test_there_are_two_instance_roles():
    assert INSTANCE_ROLES == ("admin", "member") and ADMIN_ROLES == ("admin",)


def _only_olivia_keeps_it(database, people):
    with database.session() as db:
        users_admin.set_role(db, users_admin.SYSTEM, people["admin"].id, "member")
        db.get(User, people["dee"].id).instance_role = "admin"  # an admin from LDAP counts not


@pytest.mark.parametrize("change", ["role", "disable", "delete"])
def test_the_last_local_admin_stays(database, world, change):  # noqa: F811
    people, _ids = world
    _only_olivia_keeps_it(database, people)
    with database.session() as db, pytest.raises(Invalid) as refused:
        olivia = people["owner"].id
        if change == "role":
            users_admin.set_role(db, db.get(User, olivia), olivia, "member")
        elif change == "disable":
            users_admin.disable(db, users_admin.SYSTEM, olivia)
        else:
            users_admin.delete(db, users_admin.SYSTEM, olivia)
    assert refused.value.problems[0].message == users_admin.LAST_LOCAL_ADMIN


def test_admins_are_equal(database, world):  # noqa: F811
    """Adam changes what only an owner of the instance changed: Olivia's password, state and role."""
    people, _ids = world
    with database.session() as db:
        adam = db.get(User, people["admin"].id)
        assert users_admin.set_password(db, adam, people["owner"].id, "new-pass-word-1").changed
        assert users_admin.disable(db, adam, people["owner"].id).changed
        assert users_admin.enable(db, adam, people["owner"].id).changed
        assert users_admin.set_role(db, adam, people["owner"].id, "member").changed
        assert users_admin.actions(db, adam, people["mia"].id).roles == ("admin", "member")


def test_owner_is_no_instance_role(database, world):  # noqa: F811
    people, _ids = world
    with database.session() as db, pytest.raises(Invalid) as refused:
        users_admin.set_role(db, db.get(User, people["admin"].id), people["mia"].id, "owner")
    assert refused.value.problems[0].field == "role"


def test_an_admin_runs_the_update_check(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["admin"])
    page = client.get("/settings?section=updates")
    assert page.status_code == 200 and 'action="/settings/updates/check"' in page.text


def test_create_admin_makes_the_first_admin_only(env, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("FLOWYARD_ADMIN_PASSWORD", "admin-password-1")
    assert manage.main(["create-admin", "--email", "a@example.com", "--name", "Ann"]) == 0
    database = Database(env)
    with database.session() as db:
        assert [user.instance_role for user in db.query(User)] == ["admin"]
    database.dispose()
    assert manage.main(["create-admin", "--email", "b@example.com", "--name", "Bob"]) == 1
    assert "An admin exists already" in capsys.readouterr().err


STALE = re.compile(r"owners? (?:and|or) admins|owner of the instance|instance'?s owner|owners of the instance"
                   r"|but not the owners|never an owner|Add an owner in Members|(?-i:project's Members)", re.IGNORECASE)


def test_nothing_speaks_of_an_owner_of_the_instance():
    """Review of plan 08, I1/M1/M2: the texts, docstrings and README know admins and members only;
    "owner" is a project's or a workflow's (the migration that made the change may say so)."""
    root = Path(__file__).resolve().parents[1]
    files = [*root.joinpath("flowyard").rglob("*.py"), *root.joinpath("flowyard", "templates").rglob("*.html"),
             root / "flowyard" / "translations" / "en.json", root / "README.md", root / "manage.py",
             root / "tests" / "_world.py"]
    found = [f"{path.relative_to(root)}:{number}: {line.strip()[:90]}"
             for path in files if "migrations" not in path.parts
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
             if STALE.search(line)]
    assert found == []


def test_the_roles_say_what_an_admin_and_a_member_do(client, world):  # noqa: F811
    from flowyard.web.settings.users import ROLE_DESCRIPTIONS

    people, _ids = world
    assert set(ROLE_DESCRIPTIONS) == {"admin", "member"}
    sign_in(client, people["owner"])
    page = client.get("/settings?section=users").text
    assert "Manages everything: the settings, users, groups, API keys, updates and every project, the other admins too." \
        in html.unescape(page)


def test_the_older_names_work_and_the_help_leaves_them_out(env, monkeypatch, capsys):  # noqa: F811
    """1.2.2 itself said at its first start: "or run: python manage.py create-owner"."""
    monkeypatch.setenv("FLOWYARD_OWNER_PASSWORD", "admin-password-1")
    assert manage.main(["create-owner", "--email", "a@example.com", "--name", "Ann"]) == 0
    assert "Admin a@example.com created." in capsys.readouterr().out
    with pytest.raises(SystemExit):
        manage.main(["--help"])
    shown = capsys.readouterr().out
    assert "create-admin" in shown and "create-owner" not in shown
