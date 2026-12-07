# SPDX-License-Identifier: AGPL-3.0-or-later
"""The API of the users (/api/v1/users), the groups (/api/v1/groups, /api/v1/groups/{id}/members)
and the members of projects (/api/v1/projects/{id}/members), for a signed-in session.

- The directory (R16): anybody signed in reads the names of the users and groups; e-mails, roles,
  states, sources and the members of groups only the owners and admins of the instance (and
  everybody their own account).
- Accounts and groups are changed by the owners and admins only (R1, R2): 403 with a sentence of
  its own for anybody else, before any lookup.
- The members of a project: every member reads them, an owner of the project changes them, a
  lower role gets 403 and who does not see the project 404.
Errors as everywhere in the API: 404, 403 {"error": "forbidden", "message"}, 422 with problems."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from flowyard import accounts, projects, roles, web_sessions
from flowyard.models import Group, GroupMember, ProjectMember, User
from tests._world import API, build, events_after, last_event, set_role, sign_in

PASSWORD = "a-good-password-1"
HASH = accounts.hash_password(PASSWORD)
ACCOUNT_FORBIDDEN = "You can't change this account."
GROUPS_FORBIDDEN = "You can't change groups."
MEMBERS_HIDDEN = "Only the admins of the instance see the members of a group."
ROLE_TOO_LOW = "You don't have permission for this in the project. Ask the project's owner."
FULL_USER = {"id", "name", "email", "instance_role", "auth_source", "disabled", "last_login_at", "api_keys_override"}
# What PATCH /api/v1/users/{id} also says: what its changes did besides.
CHANGE_REPORT = {"sessions_ended", "projects_left_without_owner"}
FULL_GROUP = {"id", "name", "description", "may_have_api_keys", "member_count", "created_at", "updated_at"}
SIGNED_IN = datetime(2026, 11, 20, 8, 30, tzinfo=UTC)


@pytest.fixture
def world(client):
    """The people of tests/_world.py (Olivia is an admin and, the only one with a password, keeps the
    instance; Adam is an admin; Mia, an owner of Finance, and Otto are members), Otto signed in once, and the
    group Support with Otto in it."""
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        db.get(User, people["owner"].id).password_hash = HASH
        db.get(User, people["otto"].id).last_login_at = SIGNED_IN
        support = Group(name="Support", name_key="support", description="Helpdesk")
        db.add(support)
        db.flush()
        db.add(GroupMember(group_id=support.id, user_id=people["otto"].id))
        ids["support"] = support.id
    return client, people, ids


def _forbidden(message: str) -> tuple[int, dict]:
    return 403, {"error": "forbidden", "message": message}


def _answer(response) -> tuple[int, dict]:
    return response.status_code, response.json()


def _refused_by_shape(response) -> bool:
    """422 for a body of the wrong shape, each problem at its field."""
    found = response.json()
    return response.status_code == 422 and found["error"] == "invalid" and bool(found["problems"]) \
        and all(problem["field"] for problem in found["problems"])


def _user(client, user_id) -> User | None:
    with client.app.state.database.session() as db:
        return db.get(User, user_id)


def _actions(database, last) -> list[str]:
    return [action for action, *_rest in events_after(database, last)]


def test_the_directory_and_its_changes_need_sign_in(world):
    client, people, ids = world
    for path in ("/api/v1/users", "/api/v1/groups", f"/api/v1/groups/{ids['support']}/members",
                 f"/api/v1/projects/{ids['finance']}/members"):
        assert _answer(client.get(path)) == (401, {"error": "unauthenticated"}), path
    assert client.post("/api/v1/users", json={}, headers=API).status_code == 401
    assert client.patch(f"/api/v1/users/{people['otto'].id}", json={}, headers=API).status_code == 401
    assert client.post("/api/v1/groups", json={"name": "X"}, headers=API).status_code == 401
    assert client.post(f"/api/v1/projects/{ids['finance']}/members", json={}, headers=API).status_code == 401


# --- the directory (R16) --------------------------------------------------------------------------

def test_a_member_reads_only_the_names_of_the_others(world):
    client, people, _ids = world
    mia = people["mia"]
    response = sign_in(client, mia).get("/api/v1/users")
    body = response.json()
    assert [item["name"] for item in body["items"]] == ["Adam", "Mia", "Olivia", "Otto"]
    assert (body["total"], body["page"], body["pages"]) == (4, 1, 1)
    others = [item for item in body["items"] if item["id"] != mia.id]
    assert [set(item) for item in others] == [{"id", "name"}] * 3
    own = next(item for item in body["items"] if item["id"] == mia.id)
    assert own == {"id": mia.id, "name": "Mia", "email": mia.email, "instance_role": "member", "auth_source": "local",
                   "disabled": False, "last_login_at": None, "api_keys_override": None}
    for key in ("owner", "admin", "otto"):
        assert people[key].email not in response.text


def test_a_member_does_not_read_a_disabled_account(world):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    names = [item["name"] for item in sign_in(client, people["mia"]).get("/api/v1/users").json()["items"]]
    assert names == ["Adam", "Mia", "Olivia"]
    assert "Otto" in [item["name"] for item in sign_in(client, people["admin"]).get("/api/v1/users").json()["items"]]


@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_owners_and_admins_read_every_detail_of_the_accounts(world, actor):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["otto"].id).api_keys_override = "deny"
    items = sign_in(client, people[actor]).get("/api/v1/users").json()["items"]
    assert [set(item) for item in items] == [FULL_USER] * 4
    otto = items[3]
    assert otto == {"id": people["otto"].id, "name": "Otto", "email": people["otto"].email, "instance_role": "member",
                    "auth_source": "local", "disabled": False, "last_login_at": "2026-11-20T08:30:00+00:00",
                    "api_keys_override": "deny"}


def test_a_member_reads_only_the_names_of_the_groups(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    assert client.get("/api/v1/groups").json() == {"items": [{"id": ids["support"], "name": "Support"}], "total": 1,
                                                   "page": 1, "pages": 1}
    assert client.get(f"/api/v1/groups/{ids['support']}").json() == {"id": ids["support"], "name": "Support"}
    assert _answer(client.get(f"/api/v1/groups/{ids['support']}/members")) == _forbidden(MEMBERS_HIDDEN)


def test_an_admin_reads_the_groups_and_their_members(world):
    client, people, ids = world
    sign_in(client, people["admin"])
    (group,) = client.get("/api/v1/groups").json()["items"]
    assert set(group) == FULL_GROUP
    assert {key: group[key] for key in ("id", "name", "description", "may_have_api_keys", "member_count")} == \
        {"id": ids["support"], "name": "Support", "description": "Helpdesk", "may_have_api_keys": False,
         "member_count": 1}
    assert datetime.fromisoformat(group["created_at"]).utcoffset().total_seconds() == 0
    assert client.get(f"/api/v1/groups/{ids['support']}").json() == group
    assert client.get(f"/api/v1/groups/{ids['support']}/members").json()["items"] == [
        {"id": people["otto"].id, "name": "Otto", "email": people["otto"].email, "group_admin": False}]


# --- accounts -------------------------------------------------------------------------------------

def test_an_admin_creates_an_account(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["admin"]).post(
        "/api/v1/users", json={"name": " Nina ", "email": "nina@example.com", "password": PASSWORD}, headers=API)
    assert response.status_code == 201
    body = response.json()
    assert body == {"id": body["id"], "name": "Nina", "email": "nina@example.com", "instance_role": "member",
                    "auth_source": "local", "disabled": False, "last_login_at": None, "api_keys_override": None}
    assert accounts.verify_password(PASSWORD, _user(client, body["id"]).password_hash)
    assert events_after(database, last)[0] == ("user.created", people["admin"].id, "user", str(body["id"]),
                                               {"email": "nina@example.com", "name": "Nina", "role": "member",
                                                "via": "admin"}, "testclient")
    assert _actions(database, last) == ["user.created", "project.created"]


def test_every_problem_of_a_new_account_is_listed(world):
    client, people, _ids = world
    response = sign_in(client, people["owner"]).post(
        "/api/v1/users", json={"name": "", "email": "nobody", "role": "boss", "password": "short"}, headers=API)
    assert _answer(response) == (422, {"error": "invalid", "problems": [
        {"field": "name", "message": "Enter a name."},
        {"field": "email", "message": "Enter a valid email address."},
        {"field": "role", "message": "Choose one of the roles."},
        {"field": "password", "message": f"Password must have at least {accounts.MIN_PASSWORD_LENGTH} characters."}]})
    assert _refused_by_shape(client.post("/api/v1/users", json={"name": "Nina", "email": "n@example.com"}, headers=API))


def test_a_member_changes_no_account(world):
    """Mia owns a project, but no account: 403 with the sentence of accounts, before the id is
    even looked up (999999), also for a change that names nothing; nothing changes."""
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    otto = people["otto"].id
    sign_in(client, people["mia"])
    for response in (client.post("/api/v1/users", json={"name": "Nina", "email": "nina@example.com",
                                                        "password": PASSWORD}, headers=API),
                     client.patch(f"/api/v1/users/{otto}", json={"role": "admin"}, headers=API),
                     client.patch(f"/api/v1/users/{otto}", json={}, headers=API),
                     client.patch("/api/v1/users/999999", json={}, headers=API),
                     client.delete(f"/api/v1/users/{otto}", headers=API)):
        assert _answer(response) == _forbidden(ACCOUNT_FORBIDDEN)
    assert (_user(client, otto).instance_role, _user(client, otto).disabled) == ("member", False)
    assert events_after(database, last) == []


def test_the_refusal_is_in_the_readers_language(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).language = "cs"
    sign_in(client, people["mia"])
    response = client.patch(f"/api/v1/users/{people['otto'].id}", json={"role": "admin"}, headers=API)
    assert _answer(response) == _forbidden("Tenhle účet měnit nemůžeš.")
    assert _answer(client.post("/api/v1/groups", json={"name": "X"}, headers=API)) == \
        _forbidden("Skupiny měnit nemůžeš.")
    set_role(client.app.state.database, ids["finance"], people["mia"], "editor")
    assert _answer(client.delete(f"/api/v1/projects/{ids['finance']}", headers=API)) == \
        _forbidden("Na tohle nemáš v projektu oprávnění. Požádej vlastníka projektu.")


def test_an_admin_changes_an_account_one_value_at_a_time(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    path = f"/api/v1/users/{people['otto'].id}"
    sign_in(client, people["admin"])
    for body, field, value in (({"role": "admin"}, "instance_role", "admin"), ({"disabled": True}, "disabled", True),
                               ({"disabled": False}, "disabled", False),
                               ({"api_keys_override": "deny"}, "api_keys_override", "deny"),
                               ({"api_keys_override": None}, "api_keys_override", None),
                               ({}, "instance_role", "admin"), ({"role": None}, "instance_role", "admin")):
        response = client.patch(path, json=body, headers=API)
        assert (response.status_code, response.json()[field]) == (200, value), body
        assert set(response.json()) == FULL_USER | CHANGE_REPORT
    assert client.patch(path, json={"password": "another-password-2"}, headers=API).status_code == 200
    assert accounts.verify_password("another-password-2", _user(client, people["otto"].id).password_hash)
    assert _actions(database, last) == ["user.role_changed", "user.disabled", "user.enabled",
                                        "user.api_keys_override_changed", "user.api_keys_override_changed",
                                        "user.password_set_by_admin"]


def test_a_change_says_which_sessions_it_ended_and_which_projects_lost_their_owner(world):
    """As the page names the projects left without an owner (P2) before and after, the answer of
    PATCH says it too."""
    client, people, _ids = world
    database = client.app.state.database
    mia = people["mia"]
    with database.session() as db:
        marketing = projects.create_team(db, db.get(User, people["admin"].id), name="Marketing", color="#5fd0ae",
                                         description="")
        db.execute(update(ProjectMember).where(ProjectMember.project_id == marketing.id).values(user_id=mia.id))
        for _ in range(2):
            web_sessions.create_session(db, db.get(User, mia.id), max_age=timedelta(hours=1), ip=None, user_agent=None)
    path = f"/api/v1/users/{mia.id}"
    sign_in(client, people["admin"])
    answer = client.patch(path, json={"disabled": True}, headers=API).json()
    assert (answer["disabled"], answer["sessions_ended"], answer["projects_left_without_owner"]) == (True, 2, ["Marketing"])
    answer = client.patch(path, json={"disabled": True}, headers=API).json()  # the same: nothing more
    assert (answer["sessions_ended"], answer["projects_left_without_owner"]) == (0, [])
    with database.session() as db:
        web_sessions.create_session(db, db.get(User, mia.id), max_age=timedelta(hours=1), ip=None, user_agent=None)
    answer = client.patch(path, json={"disabled": False, "role": "admin", "password": "another-password-3"},
                          headers=API).json()
    assert (answer["instance_role"], answer["sessions_ended"], answer["projects_left_without_owner"]) == ("admin", 1, [])


def test_an_account_from_a_directory_gets_no_exception_for_api_keys(world):
    client, people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        db.get(User, people["otto"].id).auth_source = "ldap"
    last = last_event(database)
    path = f"/api/v1/users/{people['otto'].id}"
    sign_in(client, people["admin"])
    assert _answer(client.patch(path, json={"api_keys_override": "allow"}, headers=API)) == \
        _forbidden("Accounts from a directory can't have API keys of their own yet.")
    assert client.patch(path, json={"api_keys_override": None}, headers=API).status_code == 200
    assert _user(client, people["otto"].id).api_keys_override is None
    assert events_after(database, last) == []


def test_the_problems_of_a_change_come_together_and_nothing_changes(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    response = sign_in(client, people["admin"]).patch(
        f"/api/v1/users/{people['otto'].id}",
        json={"role": "boss", "disabled": True, "password": "short", "api_keys_override": "maybe"}, headers=API)
    assert _answer(response) == (422, {"error": "invalid", "problems": [
        {"field": "api_keys_override", "message": "Choose one of the options."},
        {"field": "password", "message": f"Password must have at least {accounts.MIN_PASSWORD_LENGTH} characters."},
        {"field": "role", "message": "Choose one of the roles."}]})
    otto = _user(client, people["otto"].id)
    assert (otto.instance_role, otto.disabled, otto.api_keys_override) == ("member", False, None)
    assert events_after(database, last) == []


def test_an_admin_changes_another_admin_but_not_themselves(world):
    """W1: the admins are equal; nobody deletes themselves."""
    client, people, _ids = world
    olivia = people["owner"].id
    with client.app.state.database.session() as db:
        db.get(User, people["admin"].id).password_hash = HASH  # so Olivia is not the last local admin
    sign_in(client, people["admin"])
    assert client.patch(f"/api/v1/users/{olivia}", json={"role": "member"}, headers=API).status_code == 200
    assert _user(client, olivia).instance_role == "member"
    assert _answer(client.delete(f"/api/v1/users/{people['admin'].id}", headers=API)) == \
        _forbidden(ACCOUNT_FORBIDDEN)


def test_owner_is_no_role_of_the_instance(world):
    client, people, _ids = world
    sign_in(client, people["admin"])
    response = client.patch(f"/api/v1/users/{people['mia'].id}", json={"role": "owner"}, headers=API)
    assert response.status_code == 422 and response.json()["problems"][0]["field"] == "role"


def test_the_last_local_admin_keeps_the_role(world):
    client, people, _ids = world
    sign_in(client, people["owner"]).patch(f"/api/v1/users/{people['admin'].id}", json={"role": "member"},
                                           headers=API)
    response = client.patch(f"/api/v1/users/{people['owner'].id}", json={"role": "member"}, headers=API)
    assert _answer(response) == (422, {"error": "invalid", "problems": [
        {"field": "role", "message": "The instance must keep at least one active local admin with a password."}]})


def test_an_admin_deletes_an_account(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    otto = people["otto"]
    sign_in(client, people["admin"])
    assert client.delete(f"/api/v1/users/{otto.id}", headers=API).status_code == 204
    assert _user(client, otto.id) is None
    assert events_after(database, last) == [("user.deleted", people["admin"].id, "user", str(otto.id),
                                             {"email": otto.email, "name": "Otto", "role": "member",
                                              "projects_left_without_owner": []}, "testclient")]
    assert "Otto" not in [item["name"] for item in client.get("/api/v1/users").json()["items"]]
    assert _answer(client.delete(f"/api/v1/users/{otto.id}", headers=API)) == (404, {"error": "not_found"})


@pytest.mark.parametrize("user_id", ["0", "-1", "999999", str(2**40)])
def test_an_unknown_account_is_not_found(world, user_id):
    client, people, _ids = world
    sign_in(client, people["owner"])
    assert _answer(client.patch(f"/api/v1/users/{user_id}", json={}, headers=API)) == (404, {"error": "not_found"})
    assert client.patch(f"/api/v1/users/{user_id}", json={"role": "admin"}, headers=API).status_code == 404
    assert client.delete(f"/api/v1/users/{user_id}", headers=API).status_code == 404


# --- groups ---------------------------------------------------------------------------------------

def test_an_admin_creates_changes_and_deletes_a_group(world):
    client, people, _ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    sign_in(client, people["admin"])
    response = client.post("/api/v1/groups", json={"name": "Night shift"}, headers=API)
    assert response.status_code == 201
    created = response.json()
    assert {key: created[key] for key in FULL_GROUP - {"id", "created_at", "updated_at"}} == \
        {"name": "Night shift", "description": "", "may_have_api_keys": False, "member_count": 0}
    path = f"/api/v1/groups/{created['id']}"
    changed = client.patch(path, json={"may_have_api_keys": True}, headers=API).json()
    assert (changed["name"], changed["may_have_api_keys"]) == ("Night shift", True)
    assert _answer(client.post("/api/v1/groups", json={"name": "NIGHT  SHIFT"}, headers=API)) == \
        (422, {"error": "invalid", "problems": [{"field": "name", "message": "A group with this name exists already."}]})
    assert _refused_by_shape(client.patch(path, json={"may_have_api_keys": "yes"}, headers=API))
    assert client.delete(path, headers=API).status_code == 204
    assert client.get(path).status_code == 404
    assert _actions(database, last) == ["group.created", "group.updated", "group.deleted"]


def test_the_members_of_a_group(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    path, mia = f"/api/v1/groups/{ids['support']}/members", people["mia"]
    sign_in(client, people["owner"])
    response = client.post(path, json={"user_id": mia.id}, headers=API)
    assert _answer(response) == (201, {"id": mia.id, "name": "Mia", "email": mia.email, "group_admin": False})
    assert [item["name"] for item in client.get(path).json()["items"]] == ["Mia", "Otto"]
    assert _answer(client.post(path, json={"user_id": mia.id}, headers=API)) == \
        (422, {"error": "invalid", "problems": [{"field": "user_id", "message": "Already a member of the group."}]})
    assert _answer(client.post(path, json={"user_id": 999999}, headers=API)) == \
        (422, {"error": "invalid", "problems": [{"field": "user_id", "message": "This user does not exist."}]})
    assert _refused_by_shape(client.post(path, json={"user_id": str(mia.id)}, headers=API))
    assert client.delete(f"{path}/{mia.id}", headers=API).status_code == 204
    assert _answer(client.delete(f"{path}/{mia.id}", headers=API)) == (404, {"error": "not_found"})
    assert _actions(database, last) == ["group.member_added", "group.member_removed"]


def test_a_member_changes_no_group(world):
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    group, mia = ids["support"], people["mia"].id
    sign_in(client, people["mia"])
    for response in (client.post("/api/v1/groups", json={"name": "Mine"}, headers=API),
                     client.patch(f"/api/v1/groups/{group}", json={"may_have_api_keys": True}, headers=API),
                     client.patch(f"/api/v1/groups/{group}", json={}, headers=API),
                     client.delete(f"/api/v1/groups/{group}", headers=API),
                     client.post(f"/api/v1/groups/{group}/members", json={"user_id": mia}, headers=API),
                     client.delete(f"/api/v1/groups/{group}/members/{people['otto'].id}", headers=API)):
        assert _answer(response) == _forbidden(GROUPS_FORBIDDEN)
    with database.session() as db:
        assert db.get(Group, group).may_have_api_keys is False
        assert list(db.scalars(select(GroupMember.user_id).where(GroupMember.group_id == group))) == \
            [people["otto"].id]
    assert events_after(database, last) == []


@pytest.mark.parametrize("group_id", ["0", "-1", "999999", str(2**40)])
def test_an_unknown_group_is_not_found(world, group_id):
    client, people, _ids = world
    sign_in(client, people["admin"])
    path = f"/api/v1/groups/{group_id}"
    for response in (client.get(path), client.patch(path, json={"name": "X"}, headers=API),
                     client.delete(path, headers=API), client.get(f"{path}/members"),
                     client.post(f"{path}/members", json={"user_id": people["mia"].id}, headers=API)):
        assert _answer(response) == (404, {"error": "not_found"})


# --- members of projects --------------------------------------------------------------------------

def test_every_member_reads_the_members_of_a_project(world):
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "viewer")
    with database.session() as db:
        db.add(ProjectMember(project_id=ids["finance"], group_id=ids["support"], role="runner"))
    response = sign_in(client, people["otto"]).get(f"/api/v1/projects/{ids['finance']}/members")
    assert [(item["kind"], item["principal_id"], item["name"], item["role"]) for item in response.json()["items"]] == [
        ("user", people["mia"].id, "Mia", "owner"), ("user", people["owner"].id, "Olivia", "owner"),
        ("user", people["otto"].id, "Otto", "viewer"), ("group", ids["support"], "Support", "runner")]
    assert set(response.json()["items"][0]) == {"id", "kind", "principal_id", "name", "role"}
    assert response.json()["total"] == 4


def test_a_disabled_member_is_listed_only_to_the_owners_and_admins_of_the_instance(world):
    """R16, as GET /api/v1/users: Mia, Finance's owner and no admin, does not see Otto, a disabled
    owner of it, and reads no state; the admin sees him with "disabled" (a group has no state)."""
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "owner")
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
        db.add(ProjectMember(project_id=ids["finance"], group_id=ids["support"], role="runner"))
    path = f"/api/v1/projects/{ids['finance']}/members"
    answer = sign_in(client, people["mia"]).get(path).json()
    assert [(item["name"], item["role"]) for item in answer["items"]] == [
        ("Mia", "owner"), ("Olivia", "owner"), ("Support", "runner")]
    assert answer["total"] == 3
    assert all(set(item) == {"id", "kind", "principal_id", "name", "role"} for item in answer["items"])
    answer = sign_in(client, people["admin"]).get(path).json()
    assert [(item["name"], item.get("disabled")) for item in answer["items"]] == [
        ("Mia", False), ("Olivia", False), ("Otto", True), ("Support", None)]
    assert "disabled" not in answer["items"][-1] and answer["total"] == 4


def test_a_disabled_account_answers_as_an_unknown_id_to_an_owner_who_is_no_admin(world):
    """R16: Mia, Finance's owner and no admin, names Otto (a disabled editor of Finance) or Nell (a
    disabled account in no project) and gets exactly the answer of an unknown id, without a name;
    nothing changes. The admin still adds, changes and removes them."""
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = True
        nell = User(email="nell@example.com", name="Nell", instance_role="member", disabled=True)
        db.add(nell)
        db.flush()
        nell = nell.id
        otto = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"],
                                                        ProjectMember.user_id == people["otto"].id))
    path, last = f"/api/v1/projects/{ids['finance']}/members", last_event(database)
    sign_in(client, people["mia"])
    for body in ({"role": "viewer"}, {"role": "boss"}):
        unknown = _answer(client.post(path, json={"user_id": 999999, **body}, headers=API))
        assert unknown[0] == 422
        for user_id in (people["otto"].id, nell):
            response = client.post(path, json={"user_id": user_id, **body}, headers=API)
            assert _answer(response) == unknown and "Otto" not in response.text and "Nell" not in response.text
    for method, body in (("PATCH", {"role": "viewer"}), ("PATCH", {"role": "boss"}), ("DELETE", None)):
        unknown = _answer(client.request(method, f"{path}/999999", json=body, headers=API))
        assert unknown == (404, {"error": "not_found"})
        assert _answer(client.request(method, f"{path}/{otto}", json=body, headers=API)) == unknown, method
    assert _actions(database, last) == []
    sign_in(client, people["admin"])
    assert client.post(path, json={"user_id": nell, "role": "viewer"}, headers=API).status_code == 201
    assert client.patch(f"{path}/{otto}", json={"role": "runner"}, headers=API).status_code == 200
    assert client.delete(f"{path}/{otto}", headers=API).status_code == 204


def test_an_admin_reads_the_state_in_the_answer_of_a_change_too(world):
    """The answers of POST and PATCH show a member as the list does to the same reader."""
    client, people, ids = world
    path = f"/api/v1/projects/{ids['finance']}/members"
    sign_in(client, people["admin"])
    added = client.post(path, json={"user_id": people["otto"].id, "role": "viewer"}, headers=API).json()
    assert (added["name"], added["disabled"]) == ("Otto", False)
    with client.app.state.database.session() as db:
        db.get(User, people["otto"].id).disabled = True
    changed = client.patch(f"{path}/{added['id']}", json={"role": "editor"}, headers=API).json()
    assert changed == {**added, "role": "editor", "disabled": True}
    group = client.post(path, json={"group_id": ids["support"], "role": "viewer"}, headers=API).json()
    assert "disabled" not in group


def test_an_owner_of_the_project_manages_its_members(world):
    """Mia owns Finance without being an admin of the instance."""
    client, people, ids = world
    database, last = client.app.state.database, last_event(client.app.state.database)
    path = f"/api/v1/projects/{ids['finance']}/members"
    sign_in(client, people["mia"])
    response = client.post(path, json={"user_id": people["otto"].id, "role": "viewer"}, headers=API)
    assert response.status_code == 201
    otto = response.json()
    assert otto == {"id": otto["id"], "kind": "user", "principal_id": people["otto"].id, "name": "Otto",
                    "role": "viewer"}
    group = client.post(path, json={"group_id": ids["support"], "role": "editor"}, headers=API).json()
    assert (group["kind"], group["principal_id"], group["name"], group["role"]) == \
        ("group", ids["support"], "Support", "editor")
    changed = client.patch(f"{path}/{otto['id']}", json={"role": "owner"}, headers=API)
    assert _answer(changed) == (200, {**otto, "role": "owner"})
    assert client.delete(f"{path}/{group['id']}", headers=API).status_code == 204
    assert _actions(database, last) == ["project.member_added", "project.member_added",
                                        "project.member_role_changed", "project.member_removed"]
    assert events_after(database, last)[0][1:4] == (people["mia"].id, "project", str(ids["finance"]))


def test_adding_a_group_gives_its_people_the_role_at_once(world):
    client, people, ids = world
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/projects/{ids['finance']}").status_code == 404
    sign_in(client, people["mia"]).post(f"/api/v1/projects/{ids['finance']}/members",
                                        json={"group_id": ids["support"], "role": "editor"}, headers=API)
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/projects/{ids['finance']}").status_code == 200
    assert client.patch(f"/api/v1/workflows/{ids['Invoices']}", json={"description": "Paid"},
                        headers=API).status_code == 200


@pytest.mark.parametrize("role", ["viewer", "runner", "editor"])
def test_a_member_below_owner_reads_the_members_but_changes_none(world, role):
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], role)
    with database.session() as db:
        olivia = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"],
                                                          ProjectMember.user_id == people["owner"].id))
    last, path = last_event(database), f"/api/v1/projects/{ids['finance']}/members"
    sign_in(client, people["otto"])
    assert client.get(path).status_code == 200
    for response in (client.post(path, json={"group_id": ids["support"], "role": "owner"}, headers=API),
                     client.patch(f"{path}/{olivia}", json={"role": "viewer"}, headers=API),
                     client.delete(f"{path}/{olivia}", headers=API)):
        assert _answer(response) == _forbidden(ROLE_TOO_LOW)
    assert events_after(database, last) == []


def test_who_does_not_see_the_project_gets_not_found(world):
    client, people, ids = world
    path = f"/api/v1/projects/{ids['finance']}/members"
    sign_in(client, people["otto"])
    for response in (client.get(path), client.post(path, json={"user_id": people["otto"].id, "role": "owner"},
                                                   headers=API),
                     client.patch(f"{path}/1", json={"role": "owner"}, headers=API),
                     client.delete(f"{path}/1", headers=API), client.get("/api/v1/projects/999999/members")):
        assert _answer(response) == (404, {"error": "not_found"})


def test_the_problems_of_a_member_are_listed(world):
    client, people, ids = world
    database = client.app.state.database
    path = f"/api/v1/projects/{ids['finance']}/members"
    with database.session() as db:
        rows = {user_id: row_id for row_id, user_id in db.execute(
            select(ProjectMember.id, ProjectMember.user_id).where(ProjectMember.project_id == ids["finance"]))}
    sign_in(client, people["mia"])
    assert _answer(client.post(path, json={"role": "boss"}, headers=API)) == (422, {"error": "invalid", "problems": [
        {"field": "user_id", "message": "Choose a user or a group."},
        {"field": "role", "message": "Choose one of the roles."}]})
    assert _refused_by_shape(client.post(path, json={"user_id": people["otto"].id}, headers=API))
    assert client.delete(f"{path}/{rows[people['owner'].id]}", headers=API).status_code == 204
    assert _answer(client.delete(f"{path}/{rows[people['mia'].id]}", headers=API)) == (422, {
        "error": "invalid", "problems": [{"field": None, "message": "The project must keep at least one owner."}]})
    assert _answer(client.patch(f"{path}/999999", json={"role": "owner"}, headers=API)) == \
        (404, {"error": "not_found"})


def test_a_personal_project_takes_no_members(world):
    client, people, ids = world
    path = f"/api/v1/projects/{ids['otto']}/members"
    sign_in(client, people["otto"])
    assert client.get(path).json()["items"] == []
    assert _answer(client.post(path, json={"user_id": people["mia"].id, "role": "viewer"}, headers=API)) == \
        (422, {"error": "invalid", "problems": [{"field": None,
                                                 "message": "A personal project cannot have other members."}]})


# --- the 403 page ---------------------------------------------------------------------------------

def test_the_403_page_says_the_sentence_of_the_refusal(world):
    """A refusal carries its own sentence (roles.Forbidden.message); the page shows it, the
    project's sentence being only the default."""
    client, people, _ids = world

    @client.app.get("/test-refused")
    def refused() -> None:
        raise roles.Forbidden("You can't change this account.")

    @client.app.get("/test-refused-in-project")
    def refused_in_project() -> None:
        raise roles.Forbidden()

    sign_in(client, people["mia"])
    page = client.get("/test-refused")
    assert page.status_code == 403
    assert ACCOUNT_FORBIDDEN.replace("'", "&#39;") in page.text and "Ask the project" not in page.text
    page = client.get("/test-refused-in-project")
    assert (page.status_code, ROLE_TOO_LOW.replace("'", "&#39;") in page.text) == (403, True)
