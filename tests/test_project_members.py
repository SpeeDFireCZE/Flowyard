# SPDX-License-Identifier: AGPL-3.0-or-later
"""The members of a project (flowyard.project_members): people and groups, each with a role. Every
member reads the list; only an owner of the project (or an admin of the instance) changes
it, with an audit event for every change and none for a change to the same. A personal project
takes no members. A team project always keeps at least one active direct owner (R6), also when
two requests take two owners away at once, on both databases."""
import secrets
import threading

import pytest
from sqlalchemy import func, select

from flowyard import project_members, projects, roles
from flowyard.models import Group, GroupMember, Project, ProjectMember, User
from flowyard.text_keys import fold
from tests._world import events_after, last_event

LAST_OWNER = "The project must keep at least one owner."


def _user(db, name, role="member", *, disabled=False):
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role, disabled=disabled)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


def _group(db, name, users=()) -> Group:
    group = Group(name=name, name_key=fold(name))
    db.add(group)
    db.flush()
    db.add_all([GroupMember(group_id=group.id, user_id=user.id) for user in users])
    return group


def _row(db, project_id, role, *, user=None, group=None) -> int:
    member = ProjectMember(project_id=project_id, user_id=user.id if user else None,
                           group_id=group.id if group else None, role=role)
    db.add(member)
    db.flush()
    return member.id


@pytest.fixture
def world(database):
    """Olivia owns the instance and Adam is an admin. Finance, founded by Olivia (so its owner),
    has Paul as a second owner, Eda as an editor and Vera as a viewer; Otto and Gina are in no
    project; the group Support holds Gina. Legal, founded by Adam, has Adam as its only owner."""
    with database.session() as db:
        people = {key: _user(db, name, role) for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("paul", "Paul", "member"),
            ("eda", "Eda", "member"), ("vera", "Vera", "member"), ("otto", "Otto", "member"),
            ("gina", "Gina", "member"))}
    ids = {}
    with database.session() as db:
        ids["finance"] = projects.create_team(db, people["owner"], name="Finance", color="#7db2ff", description="").id
        ids["legal"] = projects.create_team(db, people["admin"], name="Legal", color="#f07a7a", description="").id
        for key, role in (("paul", "owner"), ("eda", "editor"), ("vera", "viewer")):
            ids[key] = _row(db, ids["finance"], role, user=people[key])
        ids["olivia"] = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"],
                                                                 ProjectMember.user_id == people["owner"].id))
        ids["adam"] = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["legal"]))
        ids["support"] = _group(db, "Support", [people["gina"]]).id
        ids["otto_personal"] = projects.ensure_personal_project(db, people["otto"]).id
    return people, ids


def _members(database, viewer, project_id) -> list[tuple]:
    with database.session() as db:
        return [(m.kind, m.name, m.role) for m in project_members.list(db, viewer, project_id)]


def _rows(database, project_id) -> list[tuple]:
    """(user id, group id, role) of the project's member rows, people first."""
    with database.session() as db:
        return sorted(((m.user_id, m.group_id, m.role) for m in db.scalars(
            select(ProjectMember).where(ProjectMember.project_id == project_id))), key=lambda row: (
            row[0] is None, row[0] or 0, row[1] or 0, row[2]))


def _problems(error) -> list[tuple]:
    return [(problem.field, problem.message) for problem in error.value.problems]


# --- the list -----------------------------------------------------------------------------------

def test_the_list_holds_people_by_name_then_groups(database, world):
    people, ids = world
    with database.session() as db:
        _row(db, ids["finance"], "runner", group=db.get(Group, ids["support"]))
        _row(db, ids["finance"], "viewer", group=_group(db, "Auditors"))
    expected = [("user", "Eda", "editor"), ("user", "Olivia", "owner"), ("user", "Paul", "owner"),
                ("user", "Vera", "viewer"), ("group", "Auditors", "viewer"), ("group", "Support", "runner")]
    for key in ("vera", "eda", "paul", "admin"):  # every member reads it, and an admin who is not one
        assert _members(database, people[key], ids["finance"]) == expected, key
    with database.session() as db:
        found = project_members.list(db, people["vera"], ids["finance"])
    assert [(m.id, m.principal_id) for m in found[:2]] == [(ids["eda"], people["eda"].id),
                                                           (ids["olivia"], people["owner"].id)]
    assert (found[-1].kind, found[-1].principal_id) == ("group", ids["support"])


def test_a_disabled_member_is_listed_only_to_the_owners_and_admins_of_the_instance(database, world):
    """R16, as users_admin.directory: for anybody else a disabled account does not exist, so the
    list tells no state (Dora, a disabled owner, would also explain why Olivia and Paul count as
    two owners, not three); an admin of the instance sees it, marked. A group has no state."""
    people, ids = world
    with database.session() as db:
        _row(db, ids["finance"], "owner", user=_user(db, "Dora", disabled=True))
        _row(db, ids["finance"], "runner", group=db.get(Group, ids["support"]))
    for key in ("vera", "paul"):
        with database.session() as db:
            found = project_members.list(db, people[key], ids["finance"])
        assert [(m.name, m.role, m.disabled) for m in found] == [
            ("Eda", "editor", None), ("Olivia", "owner", None), ("Paul", "owner", None), ("Vera", "viewer", None),
            ("Support", "runner", None)], key
    for key in ("owner", "admin"):
        with database.session() as db:
            found = project_members.list(db, people[key], ids["finance"])
        assert [(m.name, m.disabled) for m in found] == [
            ("Dora", True), ("Eda", False), ("Olivia", False), ("Paul", False), ("Vera", False), ("Support", None)], key


def test_the_list_is_not_found_for_who_does_not_see_the_project(database, world):
    people, ids = world
    for project in ("finance", "otto_personal", "missing"):
        with database.session() as db, pytest.raises(projects.NotFound):
            project_members.list(db, people["gina"], ids.get(project, 999999))


def test_a_personal_project_lists_no_members(database, world):
    """Its owner is who it belongs to, not a member row."""
    people, ids = world
    assert _members(database, people["otto"], ids["otto_personal"]) == []
    assert _members(database, people["admin"], ids["otto_personal"]) == []


# --- adding -------------------------------------------------------------------------------------

def test_an_owner_of_the_project_adds_a_person_and_a_group(database, world):
    people, ids = world
    paul, last = people["paul"], last_event(database)
    with database.session() as db:
        otto = project_members.add(db, paul, ids["finance"], user_id=people["otto"].id, role="editor")
        support = project_members.add(db, paul, ids["finance"], group_id=ids["support"], role="runner")
    assert (otto.kind, otto.principal_id, otto.name, otto.role) == ("user", people["otto"].id, "Otto", "editor")
    assert (support.kind, support.principal_id, support.name, support.role) == ("group", ids["support"], "Support",
                                                                               "runner")
    assert events_after(database, last) == [
        ("project.member_added", paul.id, "project", str(ids["finance"]),
         {"member_id": otto.id, "kind": "user", "principal_id": people["otto"].id, "name": "Otto", "role": "editor"},
         None),
        ("project.member_added", paul.id, "project", str(ids["finance"]),
         {"member_id": support.id, "kind": "group", "principal_id": ids["support"], "name": "Support",
          "role": "runner"}, None)]
    # The roles count at once, also the group's for its people.
    with database.session() as db:
        finance = db.get(Project, ids["finance"])
        assert roles.effective_role(db, people["otto"], finance) == "editor"
        assert roles.effective_role(db, people["gina"], finance) == "runner"


@pytest.mark.parametrize("key", ["owner", "admin"])
def test_an_owner_or_admin_of_the_instance_manages_the_members_of_any_project(database, world, key):
    people, ids = world
    with database.session() as db:
        member = project_members.add(db, people[key], ids["finance"], user_id=people["otto"].id, role="viewer")
        project_members.change_role(db, people[key], ids["finance"], member.id, "editor")
        project_members.remove(db, people[key], ids["finance"], ids["vera"])
    assert ("user", "Otto", "editor") in _members(database, people[key], ids["finance"])
    assert ("user", "Vera", "viewer") not in _members(database, people[key], ids["finance"])


@pytest.mark.parametrize(("key", "refusal"), [("eda", roles.Forbidden), ("vera", roles.Forbidden),
                                              ("otto", projects.NotFound)])
def test_only_an_owner_of_the_project_changes_its_members(database, world, key, refusal):
    """An editor or viewer reads the members but changes none of them (403); somebody outside the
    project does not even find it (404)."""
    people, ids = world
    actor = people[key]
    before, last = _rows(database, ids["finance"]), last_event(database)
    with database.session() as db:
        for change in (lambda: project_members.add(db, actor, ids["finance"], user_id=people["gina"].id,
                                                   role="viewer"),
                       lambda: project_members.change_role(db, actor, ids["finance"], ids["vera"], "owner"),
                       lambda: project_members.remove(db, actor, ids["finance"], ids["paul"])):
            with pytest.raises(refusal):
                change()
    assert _rows(database, ids["finance"]) == before
    assert events_after(database, last) == []


@pytest.mark.parametrize("key", ["otto", "admin"])
def test_a_personal_project_takes_no_members(database, world, key):
    people, ids = world
    last = last_event(database)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        project_members.add(db, people[key], ids["otto_personal"], user_id=people["vera"].id, role="viewer")
    assert _problems(error) == [(None, "A personal project cannot have other members.")]
    assert _rows(database, ids["otto_personal"]) == []
    assert events_after(database, last) == []


@pytest.mark.parametrize(("who", "role", "expected"), [
    ({"user_id": "otto"}, "boss", [("role", "Choose one of the roles.")]),
    # The field is the key of the body that was sent (user_id when there is none), so an API client finds it.
    ({}, "viewer", [("user_id", "Choose a user or a group.")]),
    ({"user_id": "otto", "group_id": "support"}, "viewer", [("user_id", "Choose a user or a group.")]),
    ({"user_id": 999999}, "viewer", [("user_id", "This user or group does not exist.")]),
    ({"user_id": 2**40}, "viewer", [("user_id", "This user or group does not exist.")]),
    ({"group_id": 999999}, "viewer", [("group_id", "This user or group does not exist.")]),
    ({"user_id": "vera"}, "editor", [("user_id", "Already a member of the project.")]),
    ({"user_id": 999999}, "", [("user_id", "This user or group does not exist."),
                               ("role", "Choose one of the roles.")]),
])
def test_refused_additions(database, world, who, role, expected):
    people, ids = world
    names = {"otto": people["otto"].id, "vera": people["vera"].id, "support": ids["support"]}
    chosen = {field: names.get(value, value) for field, value in who.items()}
    before, last = _rows(database, ids["finance"]), last_event(database)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        project_members.add(db, people["paul"], ids["finance"], role=role, **chosen)
    assert _problems(error) == expected
    assert _rows(database, ids["finance"]) == before
    assert events_after(database, last) == []


def test_a_disabled_account_is_unknown_to_an_owner_who_is_no_admin(database, world):
    """R16: for Paul, an owner of Finance and no admin, a disabled account does not exist, so naming
    one by its id gets exactly what an unknown id gets: Nell (in no project) and Dora (an editor
    of Finance, so not "Already a member") are unknown, Dora's member row is not found."""
    people, ids = world
    with database.session() as db:
        nell = _user(db, "Nell", disabled=True).id
        dora_user = _user(db, "Dora", disabled=True)
        dora = _row(db, ids["finance"], "editor", user=dora_user)
        dora_user = dora_user.id
    paul = people["paul"]
    before, last = _rows(database, ids["finance"]), last_event(database)
    for role in ("viewer", ""):
        answers = []
        for user_id in (999999, nell, dora_user):
            with database.session() as db, pytest.raises(projects.Invalid) as error:
                project_members.add(db, paul, ids["finance"], user_id=user_id, role=role)
            answers.append(_problems(error))
        assert answers == [answers[0]] * 3 and answers[0][0] == ("user_id", "This user or group does not exist."), role
    for member_id in (999999, dora):
        for how in ("remove", "viewer", "owner", "boss"):
            with database.session() as db, pytest.raises(projects.NotFound):
                _take_away(db, paul, ids["finance"], member_id, how)
    assert _rows(database, ids["finance"]) == before
    assert events_after(database, last) == []


def test_an_owner_or_admin_of_the_instance_still_names_a_disabled_account(database, world):
    """They see disabled accounts (R16), so the domain takes one from them as before."""
    people, ids = world
    with database.session() as db:
        nell = _user(db, "Nell", disabled=True).id
        dora = _row(db, ids["finance"], "editor", user=_user(db, "Dora", disabled=True))
    with database.session() as db:
        added = project_members.add(db, people["admin"], ids["finance"], user_id=nell, role="viewer")
        project_members.change_role(db, people["owner"], ids["finance"], dora, "runner")
    assert (added.name, added.disabled) == ("Nell", True)
    with database.session() as db:
        project_members.remove(db, people["admin"], ids["finance"], dora)
        project_members.remove(db, people["owner"], ids["finance"], added.id)
    assert {user_id for user_id, _group, _role in _rows(database, ids["finance"])} == {
        people[key].id for key in ("owner", "paul", "eda", "vera")}


def test_a_member_added_meanwhile_is_a_field_problem_and_the_session_goes_on(database, world, monkeypatch):
    """Two owners adding Otto at once: both pass the check, the unique key stops the second."""
    people, ids = world
    with database.session() as db:
        _row(db, ids["finance"], "viewer", user=people["otto"])
    monkeypatch.setattr(project_members, "_is_member", lambda *args, **kwargs: False)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as error:
            project_members.add(db, people["paul"], ids["finance"], user_id=people["otto"].id, role="editor")
        project_members.add(db, people["paul"], ids["finance"], user_id=people["gina"].id, role="viewer")
    assert _problems(error) == [("user_id", "Already a member of the project.")]
    assert (people["otto"].id, None, "viewer") in _rows(database, ids["finance"])
    assert (people["gina"].id, None, "viewer") in _rows(database, ids["finance"])


# --- changing a role and removing ---------------------------------------------------------------

def test_change_a_role(database, world):
    people, ids = world
    paul, last = people["paul"], last_event(database)
    with database.session() as db:
        changed = project_members.change_role(db, paul, ids["finance"], ids["eda"], "viewer")
        same = project_members.change_role(db, paul, ids["finance"], ids["vera"], "viewer")
    assert (changed.id, changed.name, changed.role) == (ids["eda"], "Eda", "viewer")
    assert (same.id, same.role) == (ids["vera"], "viewer")
    assert events_after(database, last) == [  # the change to the same role records nothing
        ("project.member_role_changed", paul.id, "project", str(ids["finance"]),
         {"member_id": ids["eda"], "kind": "user", "principal_id": people["eda"].id, "name": "Eda", "from": "editor",
          "to": "viewer"}, None)]


def test_refused_role_changes(database, world):
    people, ids = world
    before, last = _rows(database, ids["finance"]), last_event(database)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as error:
            project_members.change_role(db, people["paul"], ids["finance"], ids["eda"], "boss")
        for member_id in (999999, 2**40, ids["adam"]):  # Adam is a member of Legal, not of Finance
            with pytest.raises(projects.NotFound):
                project_members.change_role(db, people["paul"], ids["finance"], member_id, "viewer")
            with pytest.raises(projects.NotFound):
                project_members.remove(db, people["paul"], ids["finance"], member_id)
    assert _problems(error) == [("role", "Choose one of the roles.")]
    assert _rows(database, ids["finance"]) == before
    assert events_after(database, last) == []


def test_remove_a_member(database, world):
    people, ids = world
    paul, last = people["paul"], last_event(database)
    with database.session() as db:
        project_members.remove(db, paul, ids["finance"], ids["eda"])
    assert people["eda"].id not in [user_id for user_id, _group, _role in _rows(database, ids["finance"])]
    assert events_after(database, last) == [
        ("project.member_removed", paul.id, "project", str(ids["finance"]),
         {"member_id": ids["eda"], "kind": "user", "principal_id": people["eda"].id, "name": "Eda",
          "role": "editor"}, None)]
    with database.session() as db, pytest.raises(projects.NotFound):
        projects.get_visible(db, people["eda"], ids["finance"])


def test_an_owner_may_leave_while_another_owner_stays(database, world):
    people, ids = world
    with database.session() as db:
        project_members.remove(db, people["paul"], ids["finance"], ids["paul"])  # Olivia stays
    with database.session() as db:
        project_members.change_role(db, people["owner"], ids["finance"], ids["eda"], "owner")
    with database.session() as db:
        project_members.change_role(db, people["eda"], ids["finance"], ids["olivia"], "editor")  # Eda stays
    assert sorted(_rows(database, ids["finance"])) == sorted([(people["owner"].id, None, "editor"),
                                                              (people["eda"].id, None, "owner"),
                                                              (people["vera"].id, None, "viewer")])


# --- the last owner (R6) ------------------------------------------------------------------------

def _take_away(db, actor, project_id, member_id, how):
    if how == "remove":
        project_members.remove(db, actor, project_id, member_id)
    else:
        project_members.change_role(db, actor, project_id, member_id, how)


@pytest.mark.parametrize("how", ["remove", "editor", "viewer"])
def test_the_last_owner_of_a_team_project_stays(database, world, how):
    """Adam is Legal's only direct owner. An owner through a group, a disabled owner and the
    admins (owners of every project, but not its members) do not count."""
    people, ids = world
    with database.session() as db:
        _row(db, ids["legal"], "owner", group=db.get(Group, ids["support"]))
        _row(db, ids["legal"], "owner", user=_user(db, "Dora", disabled=True))
    before, last = _rows(database, ids["legal"]), last_event(database)
    for actor in ("admin", "owner"):
        with database.session() as db, pytest.raises(projects.Invalid) as error:
            _take_away(db, people[actor], ids["legal"], ids["adam"], how)
        assert _problems(error) == [(None if how == "remove" else "role", LAST_OWNER)]
    assert _rows(database, ids["legal"]) == before
    assert events_after(database, last) == []


@pytest.mark.parametrize("how", ["remove", "editor", "viewer"])
def test_the_last_owner_stays_for_an_owner_who_is_no_admin_beside_a_disabled_member(database, world, how):
    """R6 for actors to whom a disabled account does not exist (R16): Olivia is an editor of
    Finance now, so Paul is its only active direct owner beside Dora, a disabled owner, and Rita, a
    disabled editor. Paul taking himself away and Gina (an owner through Support) taking Paul away
    both meet the last owner, not a missing row, on both databases."""
    people, ids = world
    with database.session() as db:
        db.get(ProjectMember, ids["olivia"]).role = "editor"
        _row(db, ids["finance"], "owner", user=_user(db, "Dora", disabled=True))
        _row(db, ids["finance"], "editor", user=_user(db, "Rita", disabled=True))
        _row(db, ids["finance"], "owner", group=db.get(Group, ids["support"]))
    before, last = _rows(database, ids["finance"]), last_event(database)
    for actor in ("paul", "gina"):
        with database.session() as db, pytest.raises(projects.Invalid) as error:
            _take_away(db, people[actor], ids["finance"], ids["paul"], how)
        assert _problems(error) == [(None if how == "remove" else "role", LAST_OWNER)], actor
    assert _rows(database, ids["finance"]) == before
    assert events_after(database, last) == []


@pytest.mark.parametrize("how", ["remove", "editor"])
def test_a_disabled_owner_may_go(database, world, how):
    """Taking a disabled owner away leaves as many active owners as before."""
    people, ids = world
    with database.session() as db:
        dora = _row(db, ids["legal"], "owner", user=_user(db, "Dora", disabled=True))
    with database.session() as db:
        _take_away(db, people["admin"], ids["legal"], dora, how)


def _owners(database, project_id) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(ProjectMember).where(
            ProjectMember.project_id == project_id, ProjectMember.role == "owner", ProjectMember.user_id.is_not(None)))


@pytest.mark.parametrize(("first", "second"), [("remove", "remove"), ("editor", "remove"), ("viewer", "editor")])
def test_two_owners_taken_away_at_once_leave_one(database, world, monkeypatch, first, second):
    """Olivia and Paul, Finance's two owners, are taken away by two admins at the same moment:
    both checks would pass alone. Both requests wait for each other right before they lock the
    owners; one goes through, the other then finds the last owner and is refused - on SQLite and
    on PostgreSQL."""
    people, ids = world
    barrier = threading.Barrier(2, timeout=10)
    original = project_members._lock_owners

    def lock_together(*args, **kwargs):
        barrier.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(project_members, "_lock_owners", lock_together)
    outcomes = {}

    def run(name, actor, member_id, how):
        try:
            with database.session() as db:
                _take_away(db, actor, ids["finance"], member_id, how)
            outcomes[name] = "done"
        except projects.Invalid as refused:
            outcomes[name] = [problem.message for problem in refused.problems]
        except Exception as error:  # the test shows whatever else went wrong
            outcomes[name] = repr(error)

    threads = [threading.Thread(target=run, args=("olivia", people["admin"], ids["olivia"], first)),
               threading.Thread(target=run, args=("paul", people["owner"], ids["paul"], second))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(outcomes.values(), key=str) == sorted(["done", [LAST_OWNER]], key=str), outcomes
    assert _owners(database, ids["finance"]) == 1
