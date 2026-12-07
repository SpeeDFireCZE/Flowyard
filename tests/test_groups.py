# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groups (flowyard.groups): the owners and admins of the instance create, change and delete them
and choose their members (design of users and API keys, R4, R8 and R16). Anybody else reads only
their names. A group's name is unique regardless of case and accents (text_keys.fold), and every
change records its audit event; a change to the same records nothing. A group's role in a project
counts for its members at once, and goes with the group or the membership."""
import dataclasses
import secrets

import pytest
from sqlalchemy import func, select

from flowyard import groups, projects, roles
from flowyard.models import Group, GroupMember, Project, ProjectMember, User
from flowyard.principals import ServiceKeyViewer
from flowyard.text_keys import fold
from tests._world import delete_meanwhile, events_after, last_event

GROUPS_FORBIDDEN = "You can't change groups."
MEMBERS_HIDDEN = "Only the admins of the instance see the members of a group."
NAME_TAKEN = "A group with this name exists already."
USER_UNKNOWN = "This user does not exist."
ALREADY_IN_GROUP = "Already a member of the group."
UNKNOWN_IDS = [0, -1, 999999, 2**40]


def _user(db, name, role="member", *, disabled=False) -> User:
    user = User(email=f"{name.lower()}-{secrets.token_hex(3)}@example.com", name=name, instance_role=role,
                disabled=disabled)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


def _group(db, name, users=(), *, description="", may_have_api_keys=False) -> int:
    group = Group(name=name, name_key=fold(name), description=description, may_have_api_keys=may_have_api_keys)
    db.add(group)
    db.flush()
    db.add_all([GroupMember(group_id=group.id, user_id=user.id) for user in users])
    db.flush()
    return group.id


@pytest.fixture
def world(database):
    """Olivia owns the instance, Adam is an admin, Dora a disabled admin; Mia and Otto are
    members. The group Support holds Mia and Otto and is an editor of Finance (Olivia's team
    project); the group "Cafe" with an accent on its e has nobody."""
    with database.session() as db:
        people = {key: _user(db, name, role, disabled=key == "dora") for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("dora", "Dora", "admin"),
            ("mia", "Mia", "member"), ("otto", "Otto", "member"))}
    ids = {}
    with database.session() as db:
        ids["finance"] = projects.create_team(db, people["owner"], name="Finance", color="#7db2ff", description="").id
        ids["support"] = _group(db, "Support", [people["mia"], people["otto"]], description="Helpdesk",
                                may_have_api_keys=True)
        ids["cafe"] = _group(db, "Café")
        db.add(ProjectMember(project_id=ids["finance"], group_id=ids["support"], role="editor"))
    return people, ids


def _problems(error) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in error.value.problems]


def _stored(database, group_id) -> tuple | None:
    """(name, name_key, description, may_have_api_keys, member user ids) as stored; None when gone."""
    with database.session() as db:
        group = db.get(Group, group_id)
        if group is None:
            return None
        members = sorted(db.scalars(select(GroupMember.user_id).where(GroupMember.group_id == group_id)))
        return group.name, group.name_key, group.description, group.may_have_api_keys, members


def _role_in(database, user, project_id) -> str | None:
    with database.session() as db:
        return roles.effective_role(db, db.get(User, user.id), db.get(Project, project_id))


# --- reading --------------------------------------------------------------------------------------

@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_owners_and_admins_read_every_detail_of_the_groups(database, world, actor):
    people, ids = world
    with database.session() as db:
        found = groups.list(db, people[actor])
    assert [type(entry) for entry in found] == [groups.GroupRow, groups.GroupRow]
    cafe, support = found  # by the folded name
    assert (support.id, support.name, support.description, support.may_have_api_keys, support.member_count) == \
        (ids["support"], "Support", "Helpdesk", True, 2)
    assert (cafe.name, cafe.member_count, cafe.may_have_api_keys) == ("Café", 0, False)
    assert support.created_at.utcoffset().total_seconds() == 0 and support.updated_at >= support.created_at


def test_the_list_folds_the_names_in_python(database, world):
    people, _ids = world
    with database.session() as db:
        _group(db, "Zed")
        _group(db, "éclair")
    with database.session() as db:
        assert [entry.name for entry in groups.list(db, people["owner"])] == ["Café", "éclair", "Support", "Zed"]


@pytest.mark.parametrize("viewer", ["mia", "dora", "key"])
def test_anybody_else_reads_only_the_names(database, world, viewer):
    """R16: a member, a disabled admin and a service key learn the id and the name, nothing more."""
    people, ids = world
    asking = ServiceKeyViewer(1, "backup", frozenset({"users:read"})) if viewer == "key" else people[viewer]
    with database.session() as db:
        found = groups.list(db, asking)
        one = groups.get(db, asking, ids["support"])
    assert [dataclasses.asdict(entry) for entry in found] == [{"id": ids["cafe"], "name": "Café"},
                                                              {"id": ids["support"], "name": "Support"}]
    assert type(one) is groups.GroupName and dataclasses.asdict(one) == {"id": ids["support"], "name": "Support"}


def test_an_admin_reads_one_group(database, world):
    people, ids = world
    with database.session() as db:
        one = groups.get(db, people["admin"], ids["support"])
    assert (type(one), one.name, one.member_count) == (groups.GroupRow, "Support", 2)


def test_only_owners_and_admins_read_the_members(database, world):
    people, ids = world
    with database.session() as db:
        found = groups.members(db, people["admin"], ids["support"])
    assert [(row.id, row.name, row.email) for row in found] == [
        (people["mia"].id, "Mia", people["mia"].email), (people["otto"].id, "Otto", people["otto"].email)]
    for viewer in ("mia", "otto", "dora"):
        with database.session() as db, pytest.raises(roles.Forbidden) as refused:
            groups.members(db, people[viewer], ids["support"])
        assert refused.value.message == MEMBERS_HIDDEN


@pytest.mark.parametrize("group_id", UNKNOWN_IDS)
def test_an_unknown_group_is_not_found(database, world, group_id):
    people, _ids = world
    owner, otto = people["owner"], people["otto"].id
    for step in (lambda db: groups.get(db, owner, group_id), lambda db: groups.members(db, owner, group_id),
                 lambda db: groups.update(db, owner, group_id, name="X"),
                 lambda db: groups.delete(db, owner, group_id),
                 lambda db: groups.add_member(db, owner, group_id, otto),
                 lambda db: groups.remove_member(db, owner, group_id, otto)):
        with database.session() as db, pytest.raises(projects.NotFound):
            step(db)


# --- who may change them --------------------------------------------------------------------------

@pytest.mark.parametrize("actor", ["mia", "dora"])
def test_nobody_else_changes_a_group(database, world, actor):
    """A member and a disabled admin are refused with the groups' own sentence, before any lookup;
    nothing changes and nothing is recorded."""
    people, ids = world
    who, last = people[actor], last_event(database)
    before = _stored(database, ids["support"])
    for step in (lambda db: groups.create(db, who, name="Mine", description="", may_have_api_keys=True),
                 lambda db: groups.update(db, who, ids["support"], may_have_api_keys=False),
                 lambda db: groups.update(db, who, 999999, name="X"),
                 lambda db: groups.delete(db, who, ids["support"]),
                 lambda db: groups.add_member(db, who, ids["cafe"], who.id),
                 lambda db: groups.remove_member(db, who, ids["support"], people["otto"].id)):
        with database.session() as db, pytest.raises(roles.Forbidden) as refused:
            step(db)
        assert refused.value.message == GROUPS_FORBIDDEN
    assert _stored(database, ids["support"]) == before
    assert events_after(database, last) == []


# --- create, change, delete -----------------------------------------------------------------------

@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_owners_and_admins_create_a_group(database, world, actor):
    people, _ids = world
    last = last_event(database)
    with database.session() as db:
        row = groups.create(db, people[actor], name="  Night  shift ", description=" Late\r\nwork ",
                            may_have_api_keys=True, ip="10.0.0.1")
    assert (type(row), row.name, row.description, row.may_have_api_keys, row.member_count) == \
        (groups.GroupRow, "Night  shift", "Late\nwork", True, 0)
    assert _stored(database, row.id) == ("Night  shift", "night shift", "Late\nwork", True, [])
    assert events_after(database, last) == [("group.created", people[actor].id, "group", str(row.id),
                                             {"name": "Night  shift", "api_access": True}, "10.0.0.1")]


@pytest.mark.parametrize("name", ["support", "SUPPORT ", "Cafe", "CAFÉ", " café"])
def test_a_name_is_taken_regardless_of_case_and_accents(database, world, name):
    people, ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        groups.create(db, people["owner"], name=name, description="", may_have_api_keys=False)
    assert _problems(refused) == [("name", NAME_TAKEN, {})]
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        groups.update(db, people["owner"], ids["support" if fold(name) == "cafe" else "cafe"], name=name)
    assert _problems(refused) == [("name", NAME_TAKEN, {})]


def test_a_group_may_take_another_spelling_of_its_own_name(database, world):
    people, ids = world
    with database.session() as db:
        row = groups.update(db, people["owner"], ids["cafe"], name="CAFE")
    assert row.name == "CAFE"
    assert _stored(database, ids["cafe"])[:2] == ("CAFE", "cafe")


def test_every_problem_of_a_group_is_listed(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        groups.create(db, people["owner"], name="x" * 101, description="y" * 501, may_have_api_keys=False)
    # The group's own texts, not those of a project or workflow (the note after # tells them apart).
    assert _problems(refused) == [("name", "The name can have at most {max} characters.#of a group", {"max": 100}),
                                  ("description", "The description can have at most {max} characters.",
                                   {"max": 500})]
    for name, problem in ((" ", "Enter a name.#of a group"),
                          ("Tab\there", "The name contains characters that are not allowed.#of a group")):
        with database.session() as db, pytest.raises(projects.Invalid) as refused:
            groups.create(db, people["owner"], name=name, description="Bell\x07", may_have_api_keys=False)
        assert _problems(refused) == [("name", problem, {}), ("description",
                                                              "The description contains characters that are not "
                                                              "allowed.", {})]


def test_a_name_taken_meanwhile_is_a_field_problem_and_the_session_goes_on(database, world, monkeypatch):
    people, _ids = world
    monkeypatch.setattr(groups, "_name_taken", lambda *args, **kwargs: False)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as refused:
            groups.create(db, people["owner"], name="SUPPORT", description="", may_have_api_keys=False)
        assert _problems(refused) == [("name", NAME_TAKEN, {})]
        groups.create(db, people["owner"], name="Night shift", description="", may_have_api_keys=False)
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(Group)) == 3


def test_a_change_sets_only_what_it_names_and_records_what_changed(database, world):
    people, ids = world
    last = last_event(database)
    with database.session() as db:
        row = groups.update(db, people["admin"], ids["support"], name="Service desk", may_have_api_keys=False,
                            ip="10.0.0.2")
    assert (row.name, row.description, row.may_have_api_keys, row.member_count) == ("Service desk", "Helpdesk",
                                                                                    False, 2)
    with database.session() as db:
        groups.update(db, people["admin"], ids["support"], description="Calls")
    assert _stored(database, ids["support"])[:4] == ("Service desk", "service desk", "Calls", False)
    group_id = str(ids["support"])
    assert events_after(database, last) == [
        ("group.updated", people["admin"].id, "group", group_id,
         {"name": "Service desk", "changed": ["name", "api_access"], "from_name": "Support", "api_access": False},
         "10.0.0.2"),
        ("group.updated", people["admin"].id, "group", group_id,
         {"name": "Service desk", "changed": ["description"]}, None)]


def test_a_change_to_the_same_records_nothing(database, world):
    people, ids = world
    last = last_event(database)
    with database.session() as db:
        groups.update(db, people["owner"], ids["support"], name=" Support ", description="Helpdesk",
                      may_have_api_keys=True)
        groups.update(db, people["owner"], ids["support"])
    assert events_after(database, last) == []


def test_deleting_a_group_takes_its_members_and_its_roles_with_it(database, world):
    people, ids = world
    assert _role_in(database, people["mia"], ids["finance"]) == "editor"
    last = last_event(database)
    with database.session() as db:
        groups.delete(db, people["admin"], ids["support"], ip="10.0.0.3")
    assert _stored(database, ids["support"]) is None
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(GroupMember)) == 0
        assert db.scalar(select(func.count()).select_from(ProjectMember).where(
            ProjectMember.group_id.is_not(None))) == 0
    assert _role_in(database, people["mia"], ids["finance"]) is None
    assert events_after(database, last) == [("group.deleted", people["admin"].id, "group", str(ids["support"]),
                                             {"name": "Support", "members": 2, "projects": 1}, "10.0.0.3")]
    with database.session() as db, pytest.raises(projects.NotFound):
        groups.delete(db, people["admin"], ids["support"])


# --- members --------------------------------------------------------------------------------------

def test_an_admin_adds_a_member_who_gets_the_groups_role_at_once(database, world):
    people, ids = world
    with database.session() as db:
        db.add(ProjectMember(project_id=ids["finance"], group_id=ids["cafe"], role="viewer"))
    assert _role_in(database, people["owner"], ids["finance"]) == "owner"
    last = last_event(database)
    with database.session() as db:
        row = groups.add_member(db, people["admin"], ids["cafe"], people["otto"].id, ip="10.0.0.4")
    assert (row.id, row.name, row.email) == (people["otto"].id, "Otto", people["otto"].email)
    assert _stored(database, ids["cafe"])[4] == [people["otto"].id]
    assert events_after(database, last) == [("group.member_added", people["admin"].id, "group", str(ids["cafe"]),
                                             {"user_id": people["otto"].id, "name": "Otto"}, "10.0.0.4")]
    with database.session() as db:
        found = groups.list(db, people["admin"])
    assert {entry.name: entry.member_count for entry in found} == {"Café": 1, "Support": 2}


@pytest.mark.parametrize(("user", "problem"), [("mia", ALREADY_IN_GROUP), (999999, USER_UNKNOWN),
                                               (0, USER_UNKNOWN), (2**40, USER_UNKNOWN)])
def test_a_member_is_added_once_and_only_when_the_user_exists(database, world, user, problem):
    people, ids = world
    last = last_event(database)
    user_id = people[user].id if isinstance(user, str) else user
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        groups.add_member(db, people["owner"], ids["support"], user_id)
    assert _problems(refused) == [("user_id", problem, {})]
    assert events_after(database, last) == []


def test_a_member_added_meanwhile_is_a_field_problem_and_the_session_goes_on(database, world, monkeypatch):
    people, ids = world
    monkeypatch.setattr(groups, "_in_group", lambda *args, **kwargs: False)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as refused:
            groups.add_member(db, people["owner"], ids["support"], people["mia"].id)
        assert _problems(refused) == [("user_id", ALREADY_IN_GROUP, {})]
        groups.add_member(db, people["owner"], ids["cafe"], people["mia"].id)
    assert _stored(database, ids["cafe"])[4] == [people["mia"].id]


def test_a_user_deleted_meanwhile_is_a_field_problem(database, world, monkeypatch):
    people, ids = world
    delete_meanwhile(monkeypatch, database, groups, "_name_and_email", User, people["otto"].id)
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        groups.add_member(db, people["owner"], ids["cafe"], people["otto"].id)
    assert _problems(refused) == [("user_id", USER_UNKNOWN, {})]


def test_a_group_deleted_meanwhile_is_not_found(database, world, monkeypatch):
    people, ids = world
    delete_meanwhile(monkeypatch, database, groups, "_name_and_email", Group, ids["cafe"])
    with database.session() as db, pytest.raises(projects.NotFound):
        groups.add_member(db, people["owner"], ids["cafe"], people["otto"].id)


def test_removing_a_member_takes_the_groups_role_away_at_once(database, world):
    people, ids = world
    last = last_event(database)
    with database.session() as db:
        groups.remove_member(db, people["owner"], ids["support"], people["mia"].id, ip="10.0.0.5")
    assert _role_in(database, people["mia"], ids["finance"]) is None
    assert _role_in(database, people["otto"], ids["finance"]) == "editor"
    assert events_after(database, last) == [("group.member_removed", people["owner"].id, "group",
                                             str(ids["support"]), {"user_id": people["mia"].id, "name": "Mia"},
                                             "10.0.0.5")]
    for user_id in (people["mia"].id, 999999, 2**40):  # no member (any more): not found
        with database.session() as db, pytest.raises(projects.NotFound):
            groups.remove_member(db, people["owner"], ids["support"], user_id)
    assert events_after(database, last)[1:] == []
