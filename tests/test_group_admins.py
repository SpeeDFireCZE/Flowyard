# SPDX-License-Identifier: AGPL-3.0-or-later
"""Group admins (plan 28d, task 2; the owner, 3. 12.): an instance admin makes a group and marks members as its group
admins; a group admin adds people and removes members who are neither group admins nor filled by the directory, in
that group only. Renaming, the description and deleting stay the instance admin's."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard import groups
from flowyard.models import AuditEvent, GroupMember
from flowyard.projects import NotFound
from flowyard.roles import Forbidden
from tests._world import add_user


@pytest.fixture
def world(database):
    with database.session() as db:
        people = {name: add_user(db, name.title(), role) for name, role in
                  (("admin", "admin"), ("gina", "member"), ("hugo", "member"), ("ivan", "member"), ("jane", "member"))}
        admin = people["admin"]
        books = groups.create(db, admin, name="Books", description="", may_have_api_keys=False).id
        other = groups.create(db, admin, name="Other", description="", may_have_api_keys=False).id
        for name in ("gina", "hugo"):
            groups.add_member(db, admin, books, people[name].id)
        groups.add_member(db, admin, other, people["ivan"].id)
    return database, people, books, other


def test_only_an_instance_admin_marks_a_group_admin(world):
    database, people, books, _other = world
    with database.session() as db, pytest.raises(Forbidden):
        groups.set_admin(db, people["gina"], books, people["gina"].id, True)
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
    with database.session() as db:
        assert [(row.name, row.group_admin) for row in groups.members(db, people["admin"], books)] == \
            [("Gina", True), ("Hugo", False)]
        assert db.scalars(select(AuditEvent.action).where(AuditEvent.action == "group.admin_set")).all() == \
            ["group.admin_set"]
    with database.session() as db, pytest.raises(NotFound):  # only a member of the group
        groups.set_admin(db, people["admin"], books, people["ivan"].id, True)


def test_a_group_admin_adds_and_removes_people_in_their_group_only(world):
    database, people, books, other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
    with database.session() as db:
        groups.add_member(db, people["gina"], books, people["jane"].id)
        assert [row.name for row in groups.members(db, people["gina"], books)] == ["Gina", "Hugo", "Jane"]
        groups.remove_member(db, people["gina"], books, people["hugo"].id)
    with database.session() as db:
        for refused in (lambda: groups.add_member(db, people["gina"], other, people["jane"].id),
                        lambda: groups.members(db, people["gina"], other),
                        lambda: groups.members(db, people["hugo"], books),  # removed: no more a member
                        lambda: groups.update(db, people["gina"], books, name="Novels"),
                        lambda: groups.delete(db, people["gina"], books),
                        lambda: groups.set_admin(db, people["gina"], books, people["jane"].id, True)):
            with pytest.raises(Forbidden):
                refused()


def test_a_group_admin_never_removes_another_group_admin_or_a_member_of_the_directory(world):
    database, people, books, _other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
        groups.set_admin(db, people["admin"], books, people["hugo"].id, True)
        groups.add_member(db, people["admin"], books, people["jane"].id)
        db.get(GroupMember, (books, people["jane"].id)).source = "ldap"
    with database.session() as db:
        for person in ("hugo", "jane", "gina"):  # another group admin, the directory's member, oneself
            with pytest.raises(Forbidden):
                groups.remove_member(db, people["gina"], books, people[person].id)
    with database.session() as db:  # the instance admin still may, as before
        groups.remove_member(db, people["admin"], books, people["hugo"].id)


def test_losing_the_flag_or_the_group_ends_it_at_once(world):
    """Review Focus 1."""
    database, people, books, _other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, False)
    with database.session() as db, pytest.raises(Forbidden):
        groups.add_member(db, people["gina"], books, people["jane"].id)


def test_mine_lists_the_groups_one_is_in(world):
    database, people, books, other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
    with database.session() as db:
        assert [(row.name, row.member_count, row.i_manage) for row in groups.mine(db, people["gina"])] == \
            [("Books", 2, True)]
        assert [row.name for row in groups.mine(db, people["admin"])] == ["Books", "Other"]  # an admin: every group


def test_settings_marks_a_group_admin(client, world):
    from tests._world import sign_in
    from tests.conftest import form_token

    database, people, books, _other = world
    sign_in(client, people["admin"])
    page = f"/settings?section=groups&group={books}"
    answer = client.post(f"/settings/groups/{books}/members/{people['gina'].id}/admin",
                         data={"csrf_token": form_token(client, page), "on": "1"})
    assert answer.status_code == 303 and "saved=group_admin_saved" in answer.headers["location"]
    assert f'data-group-admin="{people["gina"].id}" aria-pressed="true"' in client.get(page).text
    sign_in(client, people["gina"])  # a group admin is no instance admin: Settings stays closed
    assert client.post(f"/settings/groups/{books}/members/{people['hugo'].id}/admin",
                       data={"csrf_token": form_token(client, "/"), "on": "1"}).status_code in (403, 404)


def test_a_member_leaves_a_group_but_not_one_the_directory_fills(world, client):
    """The owner, 3. 12.: a user may leave a group (its roles in projects go with it); a membership the directory
    fills stays (the next sync would only bring it back)."""
    from tests._world import sign_in
    from tests.conftest import form_token

    database, people, books, _other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
        groups.add_member(db, people["admin"], books, people["jane"].id)
        db.get(GroupMember, (books, people["jane"].id)).source = "ldap"
    with database.session() as db:
        groups.leave(db, people["gina"], books)  # a group admin too
        with pytest.raises(Forbidden):
            groups.leave(db, people["jane"], books)
        with pytest.raises(NotFound):
            groups.leave(db, people["ivan"], books)  # no member of it
    with database.session() as db:
        assert [row.name for row in groups.members(db, people["admin"], books)] == ["Hugo", "Jane"]
        assert db.scalars(select(AuditEvent.action).where(AuditEvent.action == "group.member_left")).all() == \
            ["group.member_left"]
    sign_in(client, people["hugo"])
    page = client.get("/groups").text
    assert f'data-group-leave="{books}"' in page
    left = client.post(f"/groups/{books}/leave", data={"csrf_token": form_token(client, "/groups")})
    assert left.status_code == 303 and "saved=group_left" in left.headers["location"]
    assert "Books" not in client.get("/groups").text
