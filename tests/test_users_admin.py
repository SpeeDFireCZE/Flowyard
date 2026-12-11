# SPDX-License-Identifier: AGPL-3.0-or-later
"""User management (flowyard.users_admin): the owners and admins of the instance list, create,
change, disable, enable and delete accounts (design of users and API keys, R1-R3 and R14).

- R1: an admin leaves the owners alone and makes nobody an owner; nobody disables or deletes
  themselves, and one's own password changes only in My account (roles.Forbidden);
- R2: the last active local owner with a password stays, also when two requests take two owners
  away at the same moment, on both databases;
- R3: a change of role, a disable, a delete or a password set by an admin ends the sessions;
- P2 (formerly R14): the team projects whose last active direct owner is disabled or deleted stay without an owner; formerly they passed to whoever
  does it; the personal project of a deleted user stays, without an owner.
Every change records its audit event; a change to the same records nothing."""
import dataclasses
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from flowyard import accounts, project_members, projects, users_admin, web_sessions
from flowyard.models import AuditEvent, Project, ProjectMember, User, UserSession, Workflow
from flowyard.principals import ServiceKeyViewer
from flowyard.roles import Forbidden
from flowyard.text_keys import fold
from tests._world import events_after, last_event

PASSWORD = "a-good-password-1"
HASH = accounts.hash_password(PASSWORD)
LAST_ADMIN = "The instance must keep at least one active local admin with a password."
EMAIL_TAKEN = "A user with this email address exists already."
NO_PASSWORD_HERE = "This account signs in through its directory and has no password here."
ROLE_UNKNOWN = "Choose one of the roles."
OPTION_UNKNOWN = "Choose one of the options."
PROJECT_LAST_ADMIN = "The project must keep at least one owner."
ACCOUNT_FORBIDDEN = "You can't change this account."
SYSTEM = users_admin.SYSTEM


def _user(db, key, name, role="member", *, password=True, source="local", disabled=False) -> User:
    user = User(email=f"{key}@example.com", name=name, instance_role=role, auth_source=source,
                password_hash=HASH if password else None, disabled=disabled)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


def _team(db, name, founder, members) -> int:
    """A team project with these (user, role) members, founded by `founder`."""
    project = Project(kind="team", owner_user_id=founder.id, name=name, name_key=fold(name), color="#7db2ff",
                      description="")
    db.add(project)
    db.flush()
    db.add_all([ProjectMember(project_id=project.id, user_id=user.id, role=role) for user, role in members])
    db.flush()
    return project.id


@pytest.fixture
def world(database):
    """Olivia owns the instance (local, with a password) and Adam is an admin. Mia and Otto are
    members, Dee a member from LDAP (no password). Finance has the owners Olivia and Mia and Otto as
    a viewer; Marketing and Ops have Mia as their only owner, Marketing Otto as an editor too."""
    with database.session() as db:
        people = {key: _user(db, key, name, role, password=source == "local", source=source)
                  for key, name, role, source in (
                      ("owner", "Olivia", "admin", "local"), ("admin", "Adam", "admin", "local"),
                      ("mia", "Mia", "member", "local"), ("otto", "Otto", "member", "local"),
                      ("dee", "Dee", "member", "ldap"))}
    ids = {}
    with database.session() as db:
        ids["finance"] = _team(db, "Finance", people["owner"], [(people["owner"], "owner"), (people["mia"], "owner"),
                                                                (people["otto"], "viewer")])
        ids["marketing"] = _team(db, "Marketing", people["mia"], [(people["mia"], "owner"), (people["otto"], "editor")])
        ids["ops"] = _team(db, "Ops", people["mia"], [(people["mia"], "owner")])
    return people, ids


def _sign_in(database, user: User) -> None:
    with database.session() as db:
        web_sessions.create_session(db, db.get(User, user.id), max_age=timedelta(hours=1), ip=None, user_agent=None)


def _sessions(database, user: User) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == user.id))


def _stored(database, user_id: int) -> User | None:
    with database.session() as db:
        return db.get(User, user_id)


def _problems(error) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in error.value.problems]


def _members(database, project_id) -> list[tuple]:
    """(user id, role) of the project's direct members, by user id."""
    with database.session() as db:
        return sorted((row.user_id, row.role) for row in db.scalars(
            select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id.is_not(None))))


def _actor_emails(database, last) -> list[tuple]:
    with database.session() as db:
        return [(event.action, event.actor_id, event.actor_email)
                for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last).order_by(AuditEvent.id))]


def _admin(db, key, name, **fields) -> User:
    return _user(db, key, name, "admin", **fields)


def _only_olivia(db, people) -> None:
    """Adam steps down: Olivia is the only active local admin with a password (R2, W1)."""
    db.get(User, people["admin"].id).instance_role = "member"


# --- the list -------------------------------------------------------------------------------------

@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_owners_and_admins_list_every_account(database, world, actor):
    people, _ids = world
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
        db.get(User, people["mia"].id).api_keys_override = "deny"
    with database.session() as db:
        rows = users_admin.list_users(db, people[actor])
    assert [row.name for row in rows] == ["Adam", "Dee", "Mia", "Olivia", "Otto"]  # by the folded name
    mia = rows[2]
    assert (mia.id, mia.email, mia.instance_role, mia.auth_source, mia.disabled, mia.last_login_at,
            mia.api_keys_override) == (people["mia"].id, "mia@example.com", "member", "local", False, None, "deny")
    assert rows[4].disabled and rows[1].auth_source == "ldap"


@pytest.mark.parametrize("viewer", ["mia", "dee", "key"])
def test_the_directory_shows_anybody_else_only_the_names(database, world, viewer):
    """R16: who chooses members reads the ids and names of every account; a member (and a
    member from LDAP) also every detail of their own account, a service key of none."""
    people, _ids = world
    asking = ServiceKeyViewer(1, "backup", frozenset({"users:read"})) if viewer == "key" else people[viewer]
    with database.session() as db:
        found = users_admin.directory(db, asking)
    assert [entry.name for entry in found] == ["Adam", "Dee", "Mia", "Olivia", "Otto"]
    own = None if viewer == "key" else people[viewer].id
    assert [type(entry) for entry in found] == [users_admin.UserRow if entry.id == own else users_admin.Person
                                                for entry in found]
    others = [dataclasses.asdict(entry) for entry in found if entry.id != own]
    assert others == [{"id": people[key].id, "name": people[key].name}
                      for key in ("admin", "dee", "mia", "owner", "otto") if people[key].id != own]
    if own is not None:
        mine = next(entry for entry in found if entry.id == own)
        assert (mine.email, mine.auth_source) == (people[viewer].email, people[viewer].auth_source)


@pytest.mark.parametrize("viewer", ["mia", "key"])
def test_a_disabled_account_is_not_in_the_directory_of_anybody_else(database, world, viewer):
    """For whoever is no owner or admin of the instance a disabled account does not exist: comparing
    the directory with a list without it would tell its state, which R16 hides."""
    people, _ids = world
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    asking = ServiceKeyViewer(1, "backup", frozenset({"users:read"})) if viewer == "key" else people[viewer]
    with database.session() as db:
        assert [entry.name for entry in users_admin.directory(db, asking)] == ["Adam", "Dee", "Mia", "Olivia"]
        assert "Otto" in [entry.name for entry in users_admin.directory(db, people["admin"])]


@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_the_directory_shows_owners_and_admins_every_detail(database, world, actor):
    people, _ids = world
    with database.session() as db:
        found = users_admin.directory(db, people[actor])
        assert found == users_admin.list_users(db, people[actor])
    assert {type(entry) for entry in found} == {users_admin.UserRow}


def test_a_disabled_admin_reads_only_the_names(database, world):
    people, _ids = world
    with database.session() as db:
        db.get(User, people["admin"].id).disabled = True
    with database.session() as db:
        found = users_admin.directory(db, db.get(User, people["admin"].id))
    assert {type(entry) for entry in found if entry.id != people["admin"].id} == {users_admin.Person}


def test_the_list_folds_names_in_python(database, world):
    with database.session() as db:
        _user(db, "eva", "éva")
        _user(db, "zed", "Zed")
    with database.session() as db:
        names = [row.name for row in users_admin.list_users(db, SYSTEM)]
    assert names == ["Adam", "Dee", "éva", "Mia", "Olivia", "Otto", "Zed"]


def test_a_member_lists_no_accounts(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(Forbidden):
        users_admin.list_users(db, people["mia"])


# --- a new account --------------------------------------------------------------------------------

def test_an_admin_creates_a_member_with_a_personal_project(database, world):
    people, _ids = world
    last = last_event(database)
    with database.session() as db:
        user = users_admin.create(db, people["admin"], name="  Nina  ", email=" Nina@Example.com ", role="member",
                                  password="nina-password-1", ip="10.0.0.9")
        user_id = user.id
    stored = _stored(database, user_id)
    assert (stored.name, stored.email, stored.instance_role, stored.auth_source, stored.disabled) == (
        "Nina", "nina@example.com", "member", "local", False)
    assert accounts.verify_password("nina-password-1", stored.password_hash)
    with database.session() as db:
        personal = db.scalar(select(Project).where(Project.kind == "personal", Project.owner_user_id == user_id))
    assert personal is not None
    assert events_after(database, last) == [
        ("user.created", people["admin"].id, "user", str(user_id),
         {"email": "nina@example.com", "name": "Nina", "role": "member", "via": "admin"}, "10.0.0.9"),
        ("project.created", None, "project", str(personal.id), {"kind": "personal", "owner_id": user_id}, None),
    ]


def test_nobody_becomes_an_owner_of_the_instance(database, world):
    """W1: the instance knows admins and members only."""
    people, _ids = world
    last = last_event(database)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.create(db, people["admin"], name="Nina", email="nina@example.com", role="owner",
                           password="nina-password-1")
    assert _problems(error) == [("role", ROLE_UNKNOWN, {})]
    assert events_after(database, last) == []


def test_a_member_creates_no_account(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(Forbidden):
        users_admin.create(db, people["mia"], name="Nina", email="nina@example.com", role="member",
                           password="nina-password-1")


def test_a_new_account_with_every_problem(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.create(db, people["admin"], name="N" * 201, email="no address", role="boss", password="short")
    assert _problems(error) == [
        ("name", "The name can have at most {max} characters.", {"max": 200}),
        ("email", "Enter a valid email address.", {}),
        ("role", ROLE_UNKNOWN, {}),
        ("password", "Password must have at least {min} characters.", {"min": 8}),
    ]


@pytest.mark.parametrize(("fields", "problem"), [
    ({"name": " "}, ("name", "Enter a name.", {})),
    ({"name": "Ni\x00na"}, ("name", "The name contains characters that are not allowed.", {})),
    ({"email": "MIA@example.com"}, ("email", EMAIL_TAKEN, {})),
    ({"password": "p" * 1025}, ("password", "Password is too long.", {})),
])
def test_a_new_account_is_refused(database, world, fields, problem):
    people, _ids = world
    values = {"name": "Nina", "email": "nina@example.com", "role": "member", "password": "nina-password-1", **fields}
    with database.session() as db:
        before = db.scalar(select(func.count()).select_from(User))
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.create(db, people["admin"], **values)
    assert _problems(error) == [problem]
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(User)) == before


def test_an_address_taken_meanwhile_is_a_field_problem(database, world, monkeypatch):
    """Another request created the same address after the check: the unique key says so, and the
    session goes on."""
    people, _ids = world
    monkeypatch.setattr(users_admin, "_email_taken", lambda db, address: False)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as error:
            users_admin.create(db, people["admin"], name="Mia 2", email="mia@example.com", role="member",
                               password="nina-password-1")
        assert _problems(error) == [("email", EMAIL_TAKEN, {})]
        assert db.scalar(select(func.count()).select_from(User)) == 5


# --- the role -------------------------------------------------------------------------------------

def test_a_new_role_ends_the_sessions(database, world):
    people, _ids = world
    _sign_in(database, people["mia"])
    _sign_in(database, people["mia"])
    last = last_event(database)
    with database.session() as db:
        change = users_admin.set_role(db, people["admin"], people["mia"].id, "admin", ip="10.0.0.9")
    assert (change.changed, change.sessions_ended) == (True, 2)
    assert _stored(database, people["mia"].id).instance_role == "admin"
    assert _sessions(database, people["mia"]) == 0
    assert events_after(database, last) == [
        ("user.role_changed", people["admin"].id, "user", str(people["mia"].id),
         {"from": "member", "to": "admin", "sessions_ended": 2}, "10.0.0.9")]


def test_the_same_role_changes_nothing(database, world):
    people, _ids = world
    _sign_in(database, people["mia"])
    last = last_event(database)
    with database.session() as db:
        change = users_admin.set_role(db, people["admin"], people["mia"].id, "member")
    assert not change.changed
    assert _sessions(database, people["mia"]) == 1
    assert events_after(database, last) == []


def test_an_admin_makes_an_admin_and_takes_the_role_away_again(database, world):
    people, _ids = world
    with database.session() as db:
        users_admin.set_role(db, people["admin"], people["mia"].id, "admin")
    with database.session() as db:
        users_admin.set_role(db, people["owner"], people["mia"].id, "member")
    assert _stored(database, people["mia"].id).instance_role == "member"


def test_admins_may_step_down_while_another_stays(database, world):
    people, _ids = world
    with database.session() as db:
        oscar = _admin(db, "oscar", "Oscar")
    with database.session() as db:
        users_admin.set_role(db, people["admin"], people["admin"].id, "member")
    with database.session() as db:
        users_admin.set_role(db, people["owner"], people["owner"].id, "member")
    assert _stored(database, people["admin"].id).instance_role == "member"
    assert _stored(database, people["owner"].id).instance_role == "member"
    assert _stored(database, oscar.id).instance_role == "admin"


@pytest.mark.parametrize("actor", ["owner", "system"])
def test_an_admin_may_come_from_the_directory_or_have_no_password(database, world, actor):
    """W1: such an admin is an admin; only the last local one with a password is kept (R2)."""
    people, _ids = world
    with database.session() as db:
        nopass = _user(db, "nopass", "Nopass", password=False)
    by = SYSTEM if actor == "system" else people["owner"]
    for user_id in (people["dee"].id, nopass.id):
        with database.session() as db:
            users_admin.set_role(db, by, user_id, "admin")
        assert _stored(database, user_id).instance_role == "admin"


def test_an_unknown_role_is_refused(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.set_role(db, people["owner"], people["mia"].id, "boss")
    assert _problems(error) == [("role", ROLE_UNKNOWN, {})]


@pytest.mark.parametrize("user_id", [0, -1, 2**31, 99999])
def test_an_unknown_account_is_not_found(database, world, user_id):
    people, _ids = world
    for change in (lambda db: users_admin.set_role(db, people["owner"], user_id, "admin"),
                   lambda db: users_admin.disable(db, people["owner"], user_id),
                   lambda db: users_admin.enable(db, people["owner"], user_id),
                   lambda db: users_admin.set_password(db, people["owner"], user_id, "a-new-password"),
                   lambda db: users_admin.delete(db, people["owner"], user_id),
                   lambda db: users_admin.projects_left_without_owner(db, people["owner"], user_id),
                   lambda db: users_admin.set_api_keys_override(db, people["owner"], user_id, "allow"),
                   lambda db: users_admin.revoke_sessions(db, people["owner"], user_id)):
        with database.session() as db, pytest.raises(projects.NotFound):
            change(db)


def test_a_member_changes_no_account(database, world):
    people, _ids = world
    otto = people["otto"].id
    for change in (lambda db: users_admin.set_role(db, people["mia"], otto, "admin"),
                   lambda db: users_admin.disable(db, people["mia"], otto),
                   lambda db: users_admin.enable(db, people["mia"], otto),
                   lambda db: users_admin.set_password(db, people["mia"], otto, "a-new-password"),
                   lambda db: users_admin.delete(db, people["mia"], otto),
                   lambda db: users_admin.projects_left_without_owner(db, people["mia"], otto),
                   lambda db: users_admin.set_api_keys_override(db, people["mia"], otto, "allow"),
                   lambda db: users_admin.revoke_sessions(db, people["mia"], otto)):
        with database.session() as db, pytest.raises(Forbidden) as refused:
            change(db)
        assert refused.value.message == ACCOUNT_FORBIDDEN


def test_every_refusal_says_the_account_may_not_be_changed(database, world):
    """The 403 of user management has its own sentence, not the project's: for a member and for
    oneself."""
    people, _ids = world
    for refusal in (lambda db: users_admin.list_users(db, people["mia"]),
                    lambda db: users_admin.disable(db, people["admin"], people["admin"].id),
                    lambda db: users_admin.delete(db, people["owner"], people["owner"].id)):
        with database.session() as db, pytest.raises(Forbidden) as refused:
            refusal(db)
        assert refused.value.message == ACCOUNT_FORBIDDEN
        assert str(refused.value) == ACCOUNT_FORBIDDEN


# --- R2: the last active local owner with a password ----------------------------------------------

def _not_counted_admins(db, people) -> None:
    """Admins that do not keep the instance: disabled, from the directory, without a password; and
    Adam steps down, so Olivia is the last one who counts."""
    _only_olivia(db, people)
    _admin(db, "dora", "Dora", disabled=True)
    _admin(db, "lars", "Lars", source="ldap", password=False)
    _admin(db, "nora", "Nora", password=False)


@pytest.mark.parametrize("actor", ["owner", "system", "nora"])
def test_the_last_local_owner_keeps_the_role(database, world, actor):
    people, _ids = world
    with database.session() as db:
        _not_counted_admins(db, people)
    with database.session() as db:
        by = {"owner": people["owner"], "system": SYSTEM}.get(actor) or db.scalar(
            select(User).where(User.email == "nora@example.com"))
    last = last_event(database)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.set_role(db, by, people["owner"].id, "member")
    assert _problems(error) == [("role", LAST_ADMIN, {})]
    assert _stored(database, people["owner"].id).instance_role == "admin"
    assert events_after(database, last) == []


@pytest.mark.parametrize("how", ["disable", "delete"])
def test_the_last_local_owner_is_neither_disabled_nor_deleted(database, world, how):
    people, _ids = world
    with database.session() as db:
        _not_counted_admins(db, people)
        nora = db.scalar(select(User).where(User.email == "nora@example.com"))
    last = last_event(database)
    for by in (SYSTEM, nora):
        with database.session() as db, pytest.raises(projects.Invalid) as error:
            getattr(users_admin, how)(db, by, people["owner"].id)
        assert _problems(error) == [(None, LAST_ADMIN, {})]
    stored = _stored(database, people["owner"].id)
    assert stored is not None and not stored.disabled
    assert events_after(database, last) == []


@pytest.mark.parametrize("how", ["demote", "disable", "delete"])
def test_with_a_second_local_admin_one_may_go(database, world, how):
    people, _ids = world
    with database.session() as db:
        _only_olivia(db, people)
        _admin(db, "oscar", "Oscar")
    _take_away(database, SYSTEM, people["owner"].id, how)
    assert _active_local_owners(database) == ["oscar@example.com"]


def test_a_disabled_owner_may_be_demoted_and_deleted(database, world):
    with database.session() as db:
        dora = _admin(db, "dora", "Dora", disabled=True)
    with database.session() as db:
        users_admin.set_role(db, SYSTEM, dora.id, "member")
    with database.session() as db:
        users_admin.delete(db, SYSTEM, dora.id)
    assert _stored(database, dora.id) is None


def _take_away(database, actor, user_id, how) -> None:
    with database.session() as db:
        if how == "demote":
            users_admin.set_role(db, actor, user_id, "member")
        else:
            getattr(users_admin, how)(db, actor, user_id)


def _active_local_owners(database) -> list[str]:
    with database.session() as db:
        return sorted(db.scalars(select(User.email).where(
            User.instance_role == "admin", User.disabled.is_(False), User.auth_source == "local",
            User.password_hash.is_not(None))))


# --- R1: oneself, and the owners ------------------------------------------------------------------

@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_nobody_disables_deletes_or_sets_the_password_of_themselves(database, world, actor):
    people, _ids = world
    with database.session() as db:
        _admin(db, "oscar", "Oscar")  # so R2 would not be what refuses
    me = people[actor]
    last = last_event(database)
    for change in (lambda db: users_admin.disable(db, me, me.id),
                   lambda db: users_admin.delete(db, me, me.id),
                   lambda db: users_admin.set_password(db, me, me.id, "a-new-password"),
                   lambda db: users_admin.revoke_sessions(db, me, me.id)):
        with database.session() as db, pytest.raises(Forbidden):
            change(db)
    stored = _stored(database, me.id)
    assert stored is not None and not stored.disabled and accounts.verify_password(PASSWORD, stored.password_hash)
    assert events_after(database, last) == []


def test_an_owner_manages_an_admin(database, world):
    people, _ids = world
    with database.session() as db:
        users_admin.disable(db, people["owner"], people["admin"].id)
    with database.session() as db:
        users_admin.enable(db, people["owner"], people["admin"].id)
    with database.session() as db:
        users_admin.set_password(db, people["owner"], people["admin"].id, "adams-new-password")
    with database.session() as db:
        users_admin.delete(db, people["owner"], people["admin"].id)
    assert _stored(database, people["admin"].id) is None


# --- disable and enable ---------------------------------------------------------------------------

def test_disable_ends_the_sessions_and_enable_lets_the_user_back(database, world):
    people, _ids = world
    _sign_in(database, people["otto"])
    last = last_event(database)
    with database.session() as db:
        change = users_admin.disable(db, people["admin"], people["otto"].id, ip="10.0.0.9")
    assert (change.changed, change.sessions_ended, change.left_without_owner) == (True, 1, [])
    assert _stored(database, people["otto"].id).disabled and _sessions(database, people["otto"]) == 0
    with database.session() as db:
        again = users_admin.disable(db, people["admin"], people["otto"].id)
    assert not again.changed
    with database.session() as db:
        enabled = users_admin.enable(db, people["admin"], people["otto"].id, ip="10.0.0.9")
    with database.session() as db:
        assert not users_admin.enable(db, people["admin"], people["otto"].id).changed
    assert enabled.changed and not _stored(database, people["otto"].id).disabled
    otto = str(people["otto"].id)
    assert events_after(database, last) == [
        ("user.disabled", people["admin"].id, "user", otto, {"sessions_ended": 1, "projects_left_without_owner": []},
         "10.0.0.9"),
        ("user.enabled", people["admin"].id, "user", otto, {}, "10.0.0.9")]


# --- passwords ------------------------------------------------------------------------------------

def test_an_admin_sets_a_password_and_ends_the_sessions(database, world):
    people, _ids = world
    _sign_in(database, people["mia"])
    last = last_event(database)
    with database.session() as db:
        change = users_admin.set_password(db, people["admin"], people["mia"].id, "mias-new-password", ip="10.0.0.9")
    assert (change.changed, change.sessions_ended) == (True, 1)
    assert accounts.verify_password("mias-new-password", _stored(database, people["mia"].id).password_hash)
    assert _sessions(database, people["mia"]) == 0
    assert events_after(database, last) == [
        ("user.password_set_by_admin", people["admin"].id, "user", str(people["mia"].id), {"sessions_ended": 1},
         "10.0.0.9")]


def test_a_directory_account_has_no_password_here(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.set_password(db, people["admin"], people["dee"].id, "dees-new-password")
    assert _problems(error) == [("password", NO_PASSWORD_HERE, {})]
    assert _stored(database, people["dee"].id).password_hash is None


def test_a_short_password_is_refused(database, world):
    people, _ids = world
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.set_password(db, people["admin"], people["mia"].id, "short")
    assert _problems(error) == [("password", "Password must have at least {min} characters.", {"min": 8})]
    assert accounts.verify_password(PASSWORD, _stored(database, people["mia"].id).password_hash)


# --- delete ---------------------------------------------------------------------------------------

def test_delete_keeps_the_personal_project_without_an_owner(database, world):
    people, ids = world
    with database.session() as db:
        personal = db.scalar(select(Project.id).where(Project.kind == "personal",
                                                      Project.owner_user_id == people["otto"].id))
        workflow = Workflow(project_id=personal, name="Otto's list", name_key="otto's list",
                            created_by=people["otto"].id, updated_by=people["otto"].id)
        db.add(workflow)
        db.flush()
        workflow_id = workflow.id
    _sign_in(database, people["otto"])
    last = last_event(database)
    with database.session() as db:
        report = users_admin.delete(db, people["admin"], people["otto"].id, ip="10.0.0.9")
    assert isinstance(report, users_admin.DeleteReport)
    assert (report.left_without_owner, report.sessions_ended) == ([], 1)
    assert _stored(database, people["otto"].id) is None
    with database.session() as db:
        assert db.get(Project, personal).owner_user_id is None
        assert db.get(Workflow, workflow_id).project_id == personal
        assert db.scalar(select(func.count()).select_from(UserSession)) == 0
    assert _members(database, ids["finance"]) == sorted([(people["owner"].id, "owner"), (people["mia"].id, "owner")])
    assert events_after(database, last) == [
        ("user.deleted", people["admin"].id, "user", str(people["otto"].id),
         {"email": "otto@example.com", "name": "Otto", "role": "member", "projects_left_without_owner": []}, "10.0.0.9")]


# --- P2: no take-over, the projects of the last owner stay without one --------------------------------

def test_the_projects_left_without_owner(database, world):
    """Marketing and Ops lose their last active direct owner with Mia; Finance keeps Olivia. A
    disabled owner and an owner through a group do not keep a project."""
    people, ids = world
    from flowyard.models import Group, GroupMember

    with database.session() as db:
        dora = _user(db, "dora", "Dora", disabled=True)
        db.add(ProjectMember(project_id=ids["ops"], user_id=dora.id, role="owner"))
        group = Group(name="Crew", name_key="crew")
        db.add(group)
        db.flush()
        db.add(GroupMember(group_id=group.id, user_id=people["otto"].id))
        db.add(ProjectMember(project_id=ids["marketing"], group_id=group.id, role="owner"))
    for actor in (people["owner"], people["admin"], SYSTEM):
        with database.session() as db:
            assert [p.name for p in users_admin.projects_left_without_owner(db, actor, people["mia"].id)] == [
                "Marketing", "Ops"]
    with database.session() as db:
        assert users_admin.projects_left_without_owner(db, people["owner"], people["otto"].id) == []
        assert users_admin.projects_left_without_owner(db, people["owner"], dora.id) == []  # not an active owner


@pytest.mark.parametrize("how", ["disable", "delete"])
def test_a_disable_or_delete_leaves_the_projects_without_an_owner(database, world, how):
    """Nobody takes them over (P2): the admin who did it stays outside, as an admin, and appoints
    an owner in the project's Members."""
    people, ids = world
    last = last_event(database)
    with database.session() as db:
        report = getattr(users_admin, how)(db, people["admin"], people["mia"].id, ip="10.0.0.9")
    assert report.left_without_owner == ["Marketing", "Ops"]
    adam, mia, otto = people["admin"].id, people["mia"].id, people["otto"].id
    kept = [(mia, "owner")] if how == "disable" else []
    assert _members(database, ids["marketing"]) == sorted([(otto, "editor"), *kept])
    assert _members(database, ids["ops"]) == sorted(kept)
    assert all(member != adam for project in ("marketing", "ops", "finance")
               for member, _role in _members(database, ids[project]))
    events = events_after(database, last)
    # a deleted owner's empty personal project goes to the trash with them (the owner, 11. 12. 2026)
    assert [event[0] for event in events] == (["project.trashed"] if how == "delete" else []) + [f"user.{how}d"]
    assert events[-1][4]["projects_left_without_owner"] == ["Marketing", "Ops"]


def test_manage_py_leaves_them_without_an_owner_too(database, world):
    """The system (manage.py) takes nothing over either, also where no local owner with a password
    is left."""
    people, ids = world
    with database.session() as db:
        db.get(User, people["owner"].id).password_hash = None
    with database.session() as db:
        change = users_admin.disable(db, SYSTEM, people["mia"].id)
    assert change.left_without_owner == ["Marketing", "Ops"]
    assert _stored(database, people["mia"].id).disabled
    assert _members(database, ids["ops"]) == [(people["mia"].id, "owner")]  # disabled: no active owner


def test_a_member_without_projects_leaves_none(database, world):
    people, _ids = world
    with database.session() as db:
        change = users_admin.disable(db, people["admin"], people["dee"].id)
    assert change.left_without_owner == []


def test_an_admin_appoints_an_owner_of_a_project_left_without_one(database, world):
    people, ids = world
    with database.session() as db:
        users_admin.disable(db, people["admin"], people["mia"].id)
    with database.session() as db:
        adam = db.get(User, people["admin"].id)
        project_members.add(db, adam, ids["ops"], user_id=people["otto"].id, role="owner")
    assert (people["otto"].id, "owner") in _members(database, ids["ops"])


# --- the exception for API keys of one's own, and sessions ----------------------------------------

def test_the_exception_for_api_keys(database, world):
    people, _ids = world
    last = last_event(database)
    for value in ("allow", "allow", "deny", None):
        with database.session() as db:
            users_admin.set_api_keys_override(db, people["admin"], people["mia"].id, value)
    assert _stored(database, people["mia"].id).api_keys_override is None
    mia = str(people["mia"].id)
    assert [event[:5] for event in events_after(database, last)] == [
        ("user.api_keys_override_changed", people["admin"].id, "user", mia, {"from": None, "to": "allow"}),
        ("user.api_keys_override_changed", people["admin"].id, "user", mia, {"from": "allow", "to": "deny"}),
        ("user.api_keys_override_changed", people["admin"].id, "user", mia, {"from": "deny", "to": None})]
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        users_admin.set_api_keys_override(db, people["admin"], people["mia"].id, "always")
    assert _problems(error) == [("api_keys_override", OPTION_UNKNOWN, {})]


def test_an_account_from_a_directory_gets_no_exception_for_api_keys(database, world):
    """It may not have keys of its own at all (api_keys.may_own_keys), so the domain refuses an
    exception for it, whoever asks (the page, the API); clearing one is still allowed."""
    people, _ids = world
    dee = people["dee"].id
    last = last_event(database)
    for value in ("allow", "deny"):
        with database.session() as db, pytest.raises(Forbidden) as refused:
            users_admin.set_api_keys_override(db, people["owner"], dee, value)
        assert refused.value.message == "Accounts from a directory can't have API keys of their own yet."
    with database.session() as db:
        assert users_admin.set_api_keys_override(db, people["owner"], dee, None).changed is False
        db.get(User, dee).api_keys_override = "allow"  # set before the rule, or by hand
    with database.session() as db:
        assert users_admin.set_api_keys_override(db, people["owner"], dee, None).changed is True
    assert _stored(database, dee).api_keys_override is None
    assert [event[0] for event in events_after(database, last)] == ["user.api_keys_override_changed"]


def test_revoke_sessions(database, world):
    people, _ids = world
    _sign_in(database, people["mia"])
    _sign_in(database, people["mia"])
    last = last_event(database)
    with database.session() as db:
        assert users_admin.revoke_sessions(db, people["admin"], people["mia"].id).sessions_ended == 2
    with database.session() as db:
        assert not users_admin.revoke_sessions(db, people["admin"], people["mia"].id).changed
    assert events_after(database, last) == [
        ("user.sessions_revoked", people["admin"].id, "user", str(people["mia"].id), {"sessions_ended": 2}, None)]


# --- two changes at once --------------------------------------------------------------------------
# Adapted from Jellyscope's tests/test_account_deletion.py (same author), "two changes at once":
# both requests check before either writes, the worst order the thread pool of the routes produces.

def _at_once(monkeypatch, steps: dict[str, tuple], *, wrap=((users_admin, "_lock_users"),)) -> dict[str, object]:
    """Run each (function, args) in a thread of its own, the threads meeting right before they
    lock; returns what each did ("done", the messages of Invalid, or the exception's name)."""
    barrier = threading.Barrier(len(steps), timeout=10)
    for module, name in wrap:
        original = getattr(module, name)

        def together(*args, _original=original, **kwargs):
            barrier.wait()
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, name, together)
    outcomes: dict[str, object] = {}

    def run(key, database, function, args):
        try:
            with database.session() as db:
                function(db, *args)
            outcomes[key] = "done"
        except projects.Invalid as refused:
            outcomes[key] = [problem.message for problem in refused.problems]
        except Exception as error:  # the test shows whatever else went wrong
            outcomes[key] = type(error).__name__ + ": " + str(error)

    threads = [threading.Thread(target=run, args=(key, *step)) for key, step in steps.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return outcomes


def _step(database, how, actor, user_id) -> tuple:
    if how == "demote":
        return database, lambda db, *args: users_admin.set_role(db, *args, "member"), (actor, user_id)
    return database, getattr(users_admin, how), (actor, user_id)


@pytest.mark.parametrize(("first", "second"), [("demote", "demote"), ("demote", "disable"),
                                               ("disable", "delete"), ("delete", "delete")])
def test_two_owners_taken_away_at_once_leave_one(database, world, monkeypatch, first, second):
    """Review Focus 1: Olivia and Oscar, the two local owners, are taken away at the same moment;
    each change alone would pass. One goes through, the other then finds the last owner - on
    SQLite and on PostgreSQL."""
    people, _ids = world
    with database.session() as db:
        _only_olivia(db, people)
        oscar = _admin(db, "oscar", "Oscar")
    outcomes = _at_once(monkeypatch, {"olivia": _step(database, first, SYSTEM, people["owner"].id),
                                      "oscar": _step(database, second, SYSTEM, oscar.id)})
    assert sorted(outcomes.values(), key=str) == sorted(["done", [LAST_ADMIN]], key=str), outcomes
    assert len(_active_local_owners(database)) == 1


def test_two_owners_demoting_each_other_leave_one(database, world, monkeypatch):
    people, _ids = world
    with database.session() as db:
        _only_olivia(db, people)
        oscar = _admin(db, "oscar", "Oscar")
    outcomes = _at_once(monkeypatch, {"olivia": _step(database, "demote", people["owner"], oscar.id),
                                      "oscar": _step(database, "demote", oscar, people["owner"].id)})
    assert "done" in outcomes.values() and len(outcomes) == 2, outcomes
    refused = [outcome for outcome in outcomes.values() if outcome != "done"]
    assert refused in ([[LAST_ADMIN]], [f"Forbidden: {ACCOUNT_FORBIDDEN}"]), outcomes
    assert len(_active_local_owners(database)) == 1


def test_a_disable_and_a_removal_from_the_project_at_once_keep_an_owner(database, world, monkeypatch):
    """Mia is disabled while Olivia, Finance's other owner, is taken out of it: neither waits for the
    other forever (users first, then the members). Whichever goes first, it ends either with Olivia
    as the owner (the removal refused) or with Finance left without an active owner, which a
    disable may do now (P2): an admin appoints one."""
    people, ids = world
    with database.session() as db:
        olivia_row = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"],
                                                              ProjectMember.user_id == people["owner"].id))
    remove = (database, project_members.remove, (people["owner"], ids["finance"], olivia_row))
    outcomes = _at_once(monkeypatch, {"disable": _step(database, "disable", people["admin"], people["mia"].id),
                                      "remove": remove},
                        wrap=((users_admin, "_lock_users"), (project_members, "_lock_owners")))
    assert outcomes["disable"] == "done", outcomes
    assert outcomes["remove"] in ("done", [PROJECT_LAST_ADMIN]), outcomes
    with database.session() as db:
        active = db.scalars(select(User.name).join(ProjectMember, ProjectMember.user_id == User.id).where(
            ProjectMember.project_id == ids["finance"], ProjectMember.role == "owner", User.disabled.is_(False)))
        assert sorted(active) == ([] if outcomes["remove"] == "done" else ["Olivia"])


def test_secrets_never_reach_the_audit_log(database, world):
    people, _ids = world
    with database.session() as db:
        users_admin.create(db, people["admin"], name="Nina", email="nina@example.com", role="member",
                           password="ninas-secret-password")
    with database.session() as db:
        users_admin.set_password(db, people["admin"], people["mia"].id, "mias-secret-password")
    with database.session() as db:
        text = repr([(event.action, event.details) for event in db.scalars(select(AuditEvent))])
    assert "secret-password" not in text


def test_deleting_a_disabled_last_owner_names_no_projects(database, world):
    """Review M11: one rule with the dialog - a disabled owner keeps no project, so its delete
    leaves none without an owner that the disable did not already."""
    people, _ids = world
    with database.session() as db:
        users_admin.disable(db, people["admin"], people["mia"].id)
    with database.session() as db:
        assert users_admin.projects_left_without_owner(db, people["admin"], people["mia"].id) == []
        assert users_admin.delete(db, people["admin"], people["mia"].id).left_without_owner == []


# A deleted user's personal project stays only while it holds a workflow to move (the owner, 11. 12. 2026: the
# empty ones stayed listed under All projects → Personal for good, and a personal project cannot be deleted): an
# empty one goes to the trash with the user, as an empty team project would; so does one emptied later by a move.
def _personal_of(database, user):
    with database.session() as db:
        return db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == user.id))


def test_delete_trashes_a_personal_project_without_a_live_workflow(database, world):
    people, _ids = world
    personal = _personal_of(database, people["otto"])
    with database.session() as db:  # one in the trash holds it no more than a team project
        db.add(Workflow(project_id=personal, name="Old", name_key="old", created_by=people["otto"].id,
                        updated_by=people["otto"].id, deleted_at=func.now()))
    last = last_event(database)
    with database.session() as db:
        users_admin.delete(db, people["admin"], people["otto"].id, ip="10.0.0.9")
    with database.session() as db:
        project = db.get(Project, personal)
        assert project.deleted_at is not None and project.deleted_by == people["admin"].id
    assert [event[0] for event in events_after(database, last)] == ["project.trashed", "user.deleted"]


def test_moving_the_last_workflow_out_trashes_the_deleted_user_s_project(database, world):
    from flowyard import workflows

    people, _ids = world
    personal = _personal_of(database, people["otto"])
    with database.session() as db:
        workflow = Workflow(project_id=personal, name="Otto's list", name_key="otto's list",
                            created_by=people["otto"].id, updated_by=people["otto"].id)
        db.add(workflow)
        db.flush()
        workflow_id = workflow.id
    with database.session() as db:
        users_admin.delete(db, people["admin"], people["otto"].id)
    with database.session() as db:
        assert db.get(Project, personal).deleted_at is None  # it holds a workflow to move
        workflows.move(db, people["owner"], workflow_id, _personal_of(database, people["owner"]))
    with database.session() as db:
        assert db.get(Project, personal).deleted_at is not None
