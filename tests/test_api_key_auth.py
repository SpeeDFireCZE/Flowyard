# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in with an API key (flowyard.web.api_auth, SessionMiddleware, base.require_principal)
and the API that manages the keys (flowyard.web.api.keys); design of users and API keys, R7, R11-R13
and R16.

- Only `Authorization: Bearer`; with it the session cookie is not read at all. A missing, unknown or
  disabled key and a key of a disabled or deleted account get the same 401.
- Keys only read: a request with a key that is not a GET is refused with 403 session_required
  before its body is read, and nothing changes (Review Focus 3); a GET route that does not ask
  for a key (require_principal) answers a key the same.
- A route asks for a scope; a key without it gets 403 with the missing scope. A personal key reads
  what its owner may, read at every request: the owner who loses the permission for keys gets
  403 key_not_allowed (Review Focus 2), a demoted admin a weaker key. A service key never sees a
  personal project (R12). Through a key the directory gives names only (R16).
- The keys are managed only by a signed-in session: the whole key is in the answer to POST, never
  in a list."""
# Adapted from Jellyscope (tests/test_api_keys.py, same author): one 401 for every bad key, the
# owner's rights read at every request, the key only in the header.
import asyncio
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from flowyard import accounts, api_keys, groups, users_admin, web_sessions
from flowyard.models import ApiKey, ApiRequest, Group, ProjectMember, User, utcnow
from flowyard.models.base import Base
from flowyard.principals import ServiceKeyViewer
from flowyard.web import api_auth
from tests._routes import WEBHOOKS, api_writes, dependency_calls, flat_routes, page_writes
from tests._world import API, build, sign_in
from tests.conftest import write_lock

TOKEN = re.compile(r"fy_[A-Za-z0-9_-]{43}")
UNAUTHENTICATED = (401, {"error": "unauthenticated"}, "Bearer")
SESSION_REQUIRED = {"error": "session_required"}
KEY_NOT_ALLOWED = {"error": "key_not_allowed"}
OWN_KEYS_FORBIDDEN = "Your account may not have API keys of its own."
KEYS_FORBIDDEN = "Only the admins of the instance manage its API keys."
OWN_KEY_LIMIT = "You have as many API keys of your own as an account may have (limit: 1). Revoke one first."


PASSWORD = "a-good-password-1"


def _with_password(client, person):
    """The person, with a password to make a key of their own with."""
    with client.app.state.database.session() as db:
        db.get(User, person.id).password_hash = accounts.hash_password(PASSWORD)
    return person


@pytest.fixture
def world(client):
    """tests/_world.build, and the group Keys (may have keys of their own) with Mia in it."""
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        keys = groups.create(db, owner, name="Keys", description="", may_have_api_keys=True)
        groups.add_member(db, owner, keys.id, people["mia"].id)
        ids["keys"] = keys.id
        ids["mia_member"] = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"],
                                                                     ProjectMember.user_id == people["mia"].id))
    return client, people, ids


def personal_key(client, user, name="Laptop") -> str:
    with client.app.state.database.session() as db:
        _key, token = api_keys.create_personal(db, db.get(User, user.id), name=name)
    return token


def service_key(client, scopes=("*",), name="Grafana") -> str:
    with client.app.state.database.session() as db:
        actor = db.scalar(select(User).where(User.instance_role == "admin").order_by(User.id).limit(1))
        _key, token = api_keys.create_service(db, actor, name=name, scopes=list(scopes))
    return token


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _labels(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["label"] for item in response.json()["items"]]


def _names(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["name"] for item in response.json()["items"]]


def _answer(response) -> tuple:
    return response.status_code, response.json(), response.headers.get("www-authenticate")


def _as_admin(client, change, *args):
    """Run a users_admin or groups change as the instance's owner."""
    with client.app.state.database.session() as db:
        change(db, db.scalar(select(User).where(User.instance_role == "admin").order_by(User.id).limit(1)), *args)


def _key_row(client, token) -> ApiKey:
    with client.app.state.database.session() as db:
        return db.scalar(select(ApiKey).where(ApiKey.token_hash == api_keys.fingerprint(token)))


# --- api_auth.resolve -------------------------------------------------------------------------------

@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer    ", "Basic b2xpdmlhOnB3"])
def test_no_key_is_missing(world, header):
    client, _people, _ids = world
    with client.app.state.database.session() as db:
        assert api_auth.resolve(db, header) == api_auth.KeyResolution(None, None, "missing")


@pytest.mark.parametrize("header", ["Bearer fy_unknown", "Bearer " + "x" * 5000, "Bearer fy_a fy_b"])
def test_an_unknown_key_is_invalid(world, header):
    client, _people, _ids = world
    with client.app.state.database.session() as db:
        assert api_auth.resolve(db, header) == api_auth.KeyResolution(None, None, "invalid")


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_a_personal_key_is_its_owner(world, scheme):
    client, people, _ids = world
    token = personal_key(client, people["mia"])
    with client.app.state.database.session() as db:
        found = api_auth.resolve(db, f"{scheme} {token}")
        assert (found.error, type(found.principal), found.principal.id, found.key.name) == \
            (None, User, people["mia"].id, "Laptop")


def test_a_service_key_is_nobody(world):
    client, _people, _ids = world
    token = service_key(client, ["users:read", "projects:read"])
    with client.app.state.database.session() as db:
        found = api_auth.resolve(db, f"Bearer {token}")
        assert found.error is None
        assert found.principal == ServiceKeyViewer(found.key.id, "Grafana", frozenset({"projects:read", "users:read"}))


def test_a_disabled_key_or_owner_and_a_lost_permission(world):
    client, people, _ids = world
    disabled, of_disabled, not_allowed = (personal_key(client, people[who]) for who in ("owner", "mia", "mia"))
    _as_admin(client, lambda db, actor: api_keys.disable(db, actor, _key_row(client, disabled).id))
    with client.app.state.database.session() as db:
        found = api_auth.resolve(db, f"Bearer {disabled}")
        assert (found.principal, found.key.id, found.error) == (None, _key_row(client, disabled).id, "disabled")
    _as_admin(client, users_admin.set_api_keys_override, people["mia"].id, "deny")
    with client.app.state.database.session() as db:
        found = api_auth.resolve(db, f"Bearer {not_allowed}")
        assert (found.principal, found.key.name, found.error) == (None, "Laptop", "key_not_allowed")
    _as_admin(client, users_admin.disable, people["mia"].id)
    with client.app.state.database.session() as db:
        found = api_auth.resolve(db, f"Bearer {of_disabled}")
        assert (found.principal, found.key.name, found.error) == (None, "Laptop", "disabled")


# --- Bearer instead of the cookie ----------------------------------------------------------------

def test_a_key_reads_without_a_cookie(world):
    client, people, _ids = world
    token = personal_key(client, people["mia"])
    response = client.get("/api/v1/projects", headers=bearer(token))
    assert _labels(response) == ["Personal", "Finance"]
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"


def test_with_a_key_the_cookie_is_not_read(world, monkeypatch):
    """Olivia is signed in, but the request carries a service key: it reads as the key, and the
    session is never looked up."""
    client, people, _ids = world
    sign_in(client, people["owner"])
    assert _labels(client.get("/api/v1/projects?all=1"))[:2] == ["Personal", "Finance"]
    token = service_key(client)
    lookups = []
    original = web_sessions.resolve

    def recorded(*args, **kwargs):
        lookups.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(web_sessions, "resolve", recorded)
    assert _labels(client.get("/api/v1/projects?all=1", headers=bearer(token))) == ["Finance"]
    assert client.get("/api/v1/me", headers=bearer(token)).json() == SESSION_REQUIRED
    assert client.get("/api/v1/projects", headers={"Authorization": "Bearer fy_nothing"}).status_code == 401
    assert lookups == []
    assert client.get("/api/v1/me").status_code == 200 and len(lookups) == 1  # the check of the check


def test_another_authorization_scheme_leaves_the_cookie(world):
    """A reverse proxy with Basic sign-in in front of Flowyard sends Authorization: Basic on every
    request: that is not a key, the session goes on."""
    client, people, _ids = world
    sign_in(client, people["mia"])
    response = client.get("/api/v1/projects", headers={"Authorization": "Basic b2xpdmlhOnB3"})
    assert _labels(response) == ["Personal", "Finance"]


def test_every_refused_key_gets_the_same_401(world):
    """Missing, unknown, disabled, of a disabled account, of a deleted account, in the address:
    one answer, so nobody learns which keys exist."""
    client, people, ids = world
    _allow(client, people["otto"])
    disabled, of_disabled, of_deleted = (personal_key(client, people[who]) for who in ("owner", "mia", "otto"))
    _as_admin(client, lambda db, actor: api_keys.disable(db, actor, _key_row(client, disabled).id))
    _as_admin(client, users_admin.disable, people["mia"].id)
    _as_admin(client, users_admin.delete, people["otto"].id)
    attempts = [{}, {"Authorization": "Bearer"}, {"Authorization": "Bearer "}, {"Authorization": "Bearer fy_nothing"},
                bearer("fy_" + "A" * 43), bearer(disabled), bearer(of_disabled), bearer(of_deleted)]
    for path in ("/api/v1/projects", f"/api/v1/workflows/{ids['Invoices']}", "/api/v1/users"):
        for headers in attempts:
            assert _answer(client.get(path, headers=headers)) == UNAUTHENTICATED, (path, headers)
        assert _answer(client.get(f"{path}?token={disabled}&access_token={disabled}")) == UNAUTHENTICATED


def _allow(client, user) -> bool:
    _as_admin(client, users_admin.set_api_keys_override, user.id, "allow")
    return True


# --- the owner's permission, read at every request (Review Focus 2, R13) -------------------------

def test_leaving_the_group_stops_the_key_and_coming_back_starts_it(world):
    client, people, ids = world
    token = personal_key(client, people["mia"])
    assert client.get("/api/v1/projects", headers=bearer(token)).status_code == 200
    _as_admin(client, groups.remove_member, ids["keys"], people["mia"].id)
    for path in ("/api/v1/projects", "/api/v1/workflows", "/api/v1/users"):
        response = client.get(path, headers=bearer(token))
        assert (response.status_code, response.json()) == (403, KEY_NOT_ALLOWED)
    _as_admin(client, groups.add_member, ids["keys"], people["mia"].id)
    assert client.get("/api/v1/projects", headers=bearer(token)).status_code == 200
    with client.app.state.database.session() as db:
        db.get(Group, ids["keys"]).may_have_api_keys = False
    assert client.get("/api/v1/projects", headers=bearer(token)).json() == KEY_NOT_ALLOWED


def test_the_exception_deny_stops_the_key(world):
    client, people, _ids = world
    _allow(client, people["otto"])
    token = personal_key(client, people["otto"])
    assert _labels(client.get("/api/v1/projects", headers=bearer(token))) == ["Personal"]
    _as_admin(client, users_admin.set_api_keys_override, people["otto"].id, "deny")
    assert client.get("/api/v1/projects", headers=bearer(token)).json() == KEY_NOT_ALLOWED
    _as_admin(client, users_admin.set_api_keys_override, people["otto"].id, None)  # Otto is in no group
    assert client.get("/api/v1/projects", headers=bearer(token)).json() == KEY_NOT_ALLOWED
    _as_admin(client, users_admin.set_api_keys_override, people["otto"].id, "allow")
    assert client.get("/api/v1/projects", headers=bearer(token)).status_code == 200
    assert client.get("/api/v1/projects", headers=bearer(token)).status_code == 200


def test_a_demoted_admin_in_a_group_has_a_weaker_key(world):
    client, people, ids = world
    token = personal_key(client, people["admin"])
    everything = ["Personal", "Finance", "Personal: Mia", "Personal: Olivia", "Personal: Otto"]
    assert _labels(client.get("/api/v1/projects?all=1", headers=bearer(token))) == everything
    assert client.get(f"/api/v1/workflows/{ids['Notes']}", headers=bearer(token)).status_code == 200
    _as_admin(client, groups.add_member, ids["keys"], people["admin"].id)
    _as_admin(client, users_admin.set_role, people["admin"].id, "member")
    assert _labels(client.get("/api/v1/projects?all=1", headers=bearer(token))) == ["Personal"]
    assert client.get(f"/api/v1/workflows/{ids['Notes']}", headers=bearer(token)).status_code == 404
    assert client.get(f"/api/v1/projects/{ids['finance']}", headers=bearer(token)).status_code == 404


def test_a_demoted_admin_without_a_group_loses_the_key(world):
    client, people, _ids = world
    token = personal_key(client, people["admin"])
    _as_admin(client, users_admin.set_role, people["admin"].id, "member")
    assert client.get("/api/v1/projects", headers=bearer(token)).json() == KEY_NOT_ALLOWED


# --- what a key reads -------------------------------------------------------------------------------

def test_a_service_key_never_sees_a_personal_project(world):
    """R12, also for "everything": only the team projects and their workflows."""
    client, _people, ids = world
    headers = bearer(service_key(client))
    assert _labels(client.get("/api/v1/projects?all=1", headers=headers)) == ["Finance"]
    assert _names(client.get("/api/v1/workflows", headers=headers)) == ["Invoices"]
    assert client.get("/api/v1/tags", headers=headers).json()["items"] == ["money", "shared"]
    assert client.get(f"/api/v1/projects/{ids['finance']}", headers=headers).json()["label"] == "Finance"
    for personal in ("owner", "admin", "mia", "otto"):
        for path in (f"/api/v1/projects/{ids[personal]}", f"/api/v1/workflows?project={ids[personal]}",
                     f"/api/v1/tags?project={ids[personal]}"):
            assert client.get(path, headers=headers).status_code == 404, path
    for workflow in ("Plan", "Notes", "List"):
        assert client.get(f"/api/v1/workflows/{ids[workflow]}", headers=headers).status_code == 404


def test_a_personal_key_reads_what_its_owner_sees(world):
    client, people, ids = world
    headers = bearer(personal_key(client, people["mia"]))
    assert _names(client.get("/api/v1/workflows", headers=headers)) == \
        _names(sign_in(client, people["mia"]).get("/api/v1/workflows"))
    client.cookies.clear()
    assert client.get(f"/api/v1/workflows/{ids['Notes']}", headers=headers).json()["project"]["label"] == "Personal"
    assert client.get(f"/api/v1/workflows/{ids['Plan']}", headers=headers).status_code == 404


@pytest.mark.parametrize(("scopes", "path", "missing"), [
    (["users:read"], "/api/v1/projects", "projects:read"),
    (["users:read"], "/api/v1/projects/{finance}", "projects:read"),
    (["users:read", "projects:read"], "/api/v1/workflows", "workflows:read"),
    (["users:read"], "/api/v1/workflows/{Invoices}", "workflows:read"),
    (["projects:read"], "/api/v1/tags", "workflows:read"),
    (["projects:read", "workflows:read", "executions:read", "insights:read"], "/api/v1/users", "users:read"),
    (["workflows:read"], "/api/v1/groups", "users:read"),
    (["workflows:read"], "/api/v1/groups/{keys}", "users:read"),
])
def test_a_key_without_the_scope_is_refused(world, scopes, path, missing):
    client, _people, ids = world
    response = client.get(path.format(**ids), headers=bearer(service_key(client, scopes)))
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "missing_scope": missing})


def test_a_key_reads_with_its_scope(world):
    client, _people, ids = world
    headers = bearer(service_key(client, ["workflows:read"]))
    assert _names(client.get("/api/v1/workflows", headers=headers)) == ["Invoices"]
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}", headers=headers).status_code == 200
    assert client.get("/api/v1/projects", headers=headers).json()["missing_scope"] == "projects:read"
    headers = bearer(service_key(client, ["projects:read"]))
    assert _labels(client.get("/api/v1/projects", headers=headers)) == ["Finance"]


def test_through_a_key_the_directory_gives_names_only(world):
    """R16: an admin's own key too, and one's own entry too."""
    client, people, ids = world
    for token in (personal_key(client, people["owner"]), service_key(client, ["users:read"])):
        users = client.get("/api/v1/users", headers=bearer(token)).json()["items"]
        assert sorted(users, key=lambda item: item["id"]) == \
            sorted(({"id": person.id, "name": person.name} for person in people.values()), key=lambda item: item["id"])
        assert client.get("/api/v1/groups", headers=bearer(token)).json()["items"] == [{"id": ids["keys"], "name": "Keys"}]
        assert client.get(f"/api/v1/groups/{ids['keys']}", headers=bearer(token)).json() == \
            {"id": ids["keys"], "name": "Keys"}
        assert client.get(f"/api/v1/groups/{ids['keys']}/members", headers=bearer(token)).json() == SESSION_REQUIRED
    assert "email" in sign_in(client, people["owner"]).get("/api/v1/users").json()["items"][0]


# --- keys only read (R11, Review Focus 3) -------------------------------------------------------------

def _path(name: str, ids: dict) -> str:
    values = {"project_id": ids["finance"], "workflow_id": ids["Invoices"], "member_id": ids["mia_member"],
              "user_id": ids["otto_id"], "group_id": ids["keys"], "key_id": ids["key_id"], "kind": "workflow",
              "item_id": ids["Invoices"], "provider_id": 1, "run_id": 1, "node_id": "m", "file_id": "f",
              "credential_id": 1, "store_id": 1, "path": "orders", "name": "flowyard-20260101-000000.sqlite",
              "channel": "ntfy", "token": "x" * 43, "variable_id": 1, "row_id": 1, "draft_id": 1, "step_id": "community.cloudflare"}
    path = re.sub(r"\{(\w+)(?::\w+)?\}", lambda match: str(values[match.group(1)]), name.split(" ", 1)[1])
    assert "{" not in path
    return path


def _snapshot(client) -> dict:
    """Every row of every table but the log of API requests, which records the refused writes (R9)."""
    with client.app.state.database.session() as db:
        return {table.name: sorted(repr(tuple(row)) for row in db.execute(select(table)))
                for table in Base.metadata.sorted_tables if table.name != ApiRequest.__tablename__}


def _logged_after(client, last: int) -> list[tuple]:
    with client.app.state.database.session() as db:
        found = db.scalars(select(ApiRequest).where(ApiRequest.id > last).order_by(ApiRequest.id))
        return [(row.method, row.path, row.status) for row in found]


@pytest.mark.parametrize("kind", ["owner's own key", "service key with everything", "unknown key"])
def test_no_key_changes_anything(world, kind):
    """Every write of the app - the API's and the pages' - with every kind of key, while the owner's
    session cookie is there too: 403 session_required, and no row of any table changes; only the
    log of API requests holds each refused write of a key that exists."""
    client, people, ids = world
    token = {"owner's own key": lambda: personal_key(client, people["owner"]),
             "service key with everything": lambda: service_key(client),
             "unknown key": lambda: "fy_" + "B" * 43}[kind]()
    ids.update(otto_id=people["otto"].id, key_id=_key_row(client, personal_key(client, people["admin"])).id)
    sign_in(client, people["owner"])
    client.get("/api/v1/projects", headers=bearer(token))  # its first use is recorded now, not below
    before = _snapshot(client)
    with client.app.state.database.session() as db:
        last_logged = db.scalar(select(func.max(ApiRequest.id))) or 0
    # The webhooks are the public door of the triggers: they read no key and no session, whatever the
    # caller sends (its Authorization is theirs, dropped from the item; web/webhooks.py) - below.
    writes = api_writes(client.app) + [name for name in page_writes(client.app) if name not in WEBHOOKS]
    assert len(writes) > 30
    expected = []
    for name in writes:
        method, path = name.split(" ", 1)[0], _path(name, ids)
        response = client.request(method, path, headers={**bearer(token), **API}, json={"name": "Changed"})
        assert (response.status_code, response.json()) == (403, SESSION_REQUIRED), name
        response = client.request(method, path, headers=bearer(token), data={"name": "Changed"})
        assert (response.status_code, response.json()) == (403, SESSION_REQUIRED), name
        expected += [(method, path, 403)] * 2
    answer = client.post("/webhook/nobody/holds/this", headers={**bearer(token), **API}, json={"name": "Changed"})
    assert (answer.status_code, answer.json()) == (404, {"error": "not_found"})
    assert _snapshot(client) == before
    assert _logged_after(client, last_logged) == ([] if kind == "unknown key" else expected)


def test_a_write_with_a_key_is_refused_before_anything_else(world):
    """No X-Flowyard header, another content type, a body that is no JSON, an Origin of another site:
    the refusal is the same, before GuardMiddleware looks."""
    client, people, ids = world
    token = personal_key(client, people["owner"])
    for headers in ({}, {"Content-Type": "text/plain"}, {"Origin": "https://evil.example"}):
        response = client.post("/api/v1/projects", headers={**bearer(token), **headers}, content=b"not json")
        assert (response.status_code, response.json()) == (403, SESSION_REQUIRED)
    response = client.request("OPTIONS", "/api/v1/projects", headers=bearer(token))
    assert (response.status_code, response.json()) == (403, SESSION_REQUIRED)


def _call_app(app, method: str, headers: list[tuple[bytes, bytes]]) -> tuple[int, dict, list]:
    """Call the ASGI app directly with a body it may read; returns the status, the JSON answer and
    the times the body was read."""
    reads, sent = [], []

    async def receive():
        reads.append(1)
        return {"type": "http.request", "body": b'{"name": "Sales"}', "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": "/api/v1/projects", "raw_path": b"/api/v1/projects", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                         (b"content-length", b"17"), (b"x-flowyard", b"1"), *headers],
             "client": ("testclient", 50000), "server": ("testserver", 80)}
    asyncio.run(app(scope, receive, send))
    body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
    return sent[0]["status"], json.loads(body), reads


def test_the_body_of_a_write_with_a_key_is_never_read(world):
    client, people, _ids = world
    token = personal_key(client, people["owner"])
    status, answer, reads = _call_app(client.app, "POST", [(b"authorization", f"Bearer {token}".encode())])
    assert (status, answer, reads) == (403, SESSION_REQUIRED, [])
    # The check of the check: without a key the same request reads its body (and needs a session).
    status, answer, reads = _call_app(client.app, "POST", [])
    assert (status, reads) == (401, [1])


def _session_only_reads(app) -> list[str]:
    from flowyard.web.base import PrincipalRequirement

    names = []
    for route in flat_routes(app):
        if getattr(route, "methods", None) and "GET" in route.methods and route.path.startswith("/api/") \
                and not any(isinstance(call, PrincipalRequirement) for call in dependency_calls(route)):
            names.append(f"GET {route.path}")
    return sorted(names)


def test_a_read_that_does_not_ask_for_a_key_refuses_one(world):
    client, people, ids = world
    ids.update(otto_id=people["otto"].id, key_id=_key_row(client, personal_key(client, people["admin"])).id)
    token = personal_key(client, people["owner"])
    reads = _session_only_reads(client.app)
    assert {"GET /api/v1/me", "GET /api/v1/me/api-keys", "GET /api/v1/api-keys", "GET /api/v1/projects/{project_id}/members",
            "GET /api/v1/groups/{group_id}/members"} <= set(reads)
    for name in reads:
        response = client.get(_path(name, ids), headers=bearer(token))
        assert (response.status_code, response.json()) == (403, SESSION_REQUIRED), name
    sign_in(client, people["owner"])  # the cookie is there, but not read
    # The start page too: a key is no session, whatever page it asks for.
    for page in ("/", "/?fragment=list", "/account", "/settings", f"/projects/{ids['finance']}",
                 f"/workflows/{ids['Invoices']}"):
        assert client.get(page, headers=bearer(token)).status_code == 403, page


# --- the last use --------------------------------------------------------------------------------------

def _last_used(client, token):
    return _key_row(client, token).last_used_at


def _set_last_used(client, token, when) -> None:
    with client.app.state.database.session() as db:
        db.scalar(select(ApiKey).where(ApiKey.token_hash == api_keys.fingerprint(token))).last_used_at = when


def test_the_last_use_is_written_at_most_once_a_minute(world):
    client, people, _ids = world
    token = personal_key(client, people["mia"])
    before = utcnow()
    client.get("/api/v1/projects", headers=bearer(token))
    first = _last_used(client, token)
    assert first is not None and first >= before
    recent = utcnow() - timedelta(seconds=30)
    _set_last_used(client, token, recent)
    client.get("/api/v1/projects", headers=bearer(token))
    assert _last_used(client, token) == recent
    old = utcnow() - timedelta(seconds=61)
    _set_last_used(client, token, old)
    client.get("/api/v1/projects", headers=bearer(token))
    assert _last_used(client, token) > old + timedelta(seconds=30)


def test_a_refused_key_records_no_use(world):
    client, people, _ids = world
    token = personal_key(client, people["mia"])
    _as_admin(client, users_admin.set_api_keys_override, people["mia"].id, "deny")
    client.get("/api/v1/projects", headers=bearer(token))
    _as_admin(client, users_admin.set_api_keys_override, people["mia"].id, None)
    _as_admin(client, lambda db, actor: api_keys.disable(db, actor, _key_row(client, token).id))
    client.get("/api/v1/projects", headers=bearer(token))
    assert _last_used(client, token) is None


def test_a_locked_database_does_not_stop_a_key(world):
    """The last use waits for a lock only briefly and is skipped when it cannot be written."""
    client, people, _ids = world
    token = personal_key(client, people["mia"])
    database, key_id = client.app.state.database, _key_row(client, token).id
    with ThreadPoolExecutor(1) as worker, write_lock(database, "api_keys", key_id):
        started = time.monotonic()
        response = worker.submit(client.get, "/api/v1/projects", headers=bearer(token)).result(timeout=10)
        elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 2
    assert _last_used(client, token) is None  # the write gave up
    client.get("/api/v1/projects", headers=bearer(token))
    assert _last_used(client, token) is not None


# --- the API of the keys (session only) ----------------------------------------------------------------

def test_a_new_key_of_ones_own_is_shown_once(world):
    client, people, _ids = world
    sign_in(client, _with_password(client, people["mia"]))
    response = client.post("/api/v1/me/api-keys", headers=API, json={"name": "Laptop", "current_password": PASSWORD})
    assert response.status_code == 201, response.text
    created = response.json()
    token = created.pop("token")
    assert TOKEN.fullmatch(token)
    key_id = created["id"]
    assert created.pop("created_at") and created == {
        "id": key_id, "kind": "personal", "name": "Laptop", "preview": token[:9], "scopes": None,
        "owner": {"id": people["mia"].id, "name": "Mia"}, "disabled": False, "limited": False, "selection": None,
        "last_used_at": None}
    listed = client.get("/api/v1/me/api-keys")
    assert [item["id"] for item in listed.json()["items"]] == [key_id]
    assert "token" not in listed.json()["items"][0] and token not in listed.text and token[9:] not in listed.text
    assert listed.headers["cache-control"] == "no-store"
    client.cookies.clear()
    assert _labels(client.get("/api/v1/projects", headers=bearer(token))) == ["Personal", "Finance"]
    admin = sign_in(client, people["owner"]).get("/api/v1/api-keys")
    assert token not in admin.text and token[9:] not in admin.text


def test_who_may_not_have_keys_gets_403(world):
    client, people, _ids = world
    response = sign_in(client, people["otto"]).post("/api/v1/me/api-keys", headers=API, json={"name": "Laptop"})
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "message": OWN_KEYS_FORBIDDEN})
    assert client.get("/api/v1/me/api-keys").json()["items"] == []


def test_the_limit_on_keys_of_ones_own(world):
    client, people, _ids = world
    from flowyard import instance_settings

    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.API_OWN_KEY_LIMIT_KEY, "1")
    sign_in(client, _with_password(client, people["mia"]))
    own = {"current_password": PASSWORD}  # review of the audit: a key of one's own asks for the password
    assert client.post("/api/v1/me/api-keys", headers=API, json={"name": "One", **own}).status_code == 201
    response = client.post("/api/v1/me/api-keys", headers=API, json={"name": "Two", **own})
    assert (response.status_code, response.json()) == \
        (422, {"error": "invalid", "problems": [{"field": None, "message": OWN_KEY_LIMIT}]})
    response = client.post("/api/v1/me/api-keys", headers=API, json={"name": "", **own})
    assert response.json()["problems"][0]["field"] == "name"


def test_one_revokes_ones_own_key_and_no_other(world):
    client, people, _ids = world
    token, olivias = personal_key(client, people["mia"]), personal_key(client, people["owner"])
    sign_in(client, people["mia"])
    assert client.delete(f"/api/v1/me/api-keys/{_key_row(client, olivias).id}", headers=API).status_code == 404
    assert client.delete(f"/api/v1/me/api-keys/{_key_row(client, token).id}", headers=API).status_code == 204
    assert _key_row(client, token) is None and _key_row(client, olivias) is not None
    client.cookies.clear()
    assert _answer(client.get("/api/v1/projects", headers=bearer(token))) == UNAUTHENTICATED


def test_owners_and_admins_manage_every_key(world):
    client, people, ids = world
    mias = personal_key(client, people["mia"])
    sign_in(client, people["admin"])
    response = client.post("/api/v1/api-keys", headers=API, json={"name": "Grafana", "scopes": ["workflows:read"]})
    assert response.status_code == 201, response.text
    created = response.json()
    token = created.pop("token")
    assert (created["kind"], created["scopes"], created["owner"], created["preview"]) == \
        ("service", ["workflows:read"], None, token[:9])
    listed = client.get("/api/v1/api-keys").json()["items"]
    assert [(item["name"], item["kind"]) for item in listed] == [("Grafana", "service"), ("Laptop", "personal")]
    mia_id = _key_row(client, mias).id
    response = client.patch(f"/api/v1/api-keys/{mia_id}", headers=API, json={"disabled": True})
    assert (response.status_code, response.json()["disabled"]) == (200, True)
    assert _answer(client.get("/api/v1/projects", headers=bearer(mias))) == UNAUTHENTICATED
    assert client.patch(f"/api/v1/api-keys/{mia_id}", headers=API, json={"disabled": False}).json()["disabled"] is False
    assert client.get("/api/v1/projects", headers=bearer(mias)).status_code == 200
    response = client.patch(f"/api/v1/api-keys/{created['id']}", headers=API, json={"scopes": ["*"]})
    assert response.json()["scopes"] == ["*"]
    assert client.patch(f"/api/v1/api-keys/{created['id']}", headers=API, json={}).json()["scopes"] == ["*"]
    response = client.patch(f"/api/v1/api-keys/{created['id']}", headers=API, json={"scopes": ["all"]})
    assert (response.status_code, response.json()["problems"][0]["field"]) == (422, "scopes")
    assert client.patch(f"/api/v1/api-keys/{mia_id}", headers=API, json={"scopes": ["*"]}).status_code == 422
    assert client.delete(f"/api/v1/api-keys/{created['id']}", headers=API).status_code == 204
    assert _answer(client.get("/api/v1/projects", headers=bearer(token))) == UNAUTHENTICATED
    assert client.delete(f"/api/v1/api-keys/{created['id']}", headers=API).status_code == 404
    assert client.patch("/api/v1/api-keys/999999", headers=API, json={}).status_code == 404


def test_a_member_manages_no_key_of_the_instance(world):
    client, people, _ids = world
    mias = _key_row(client, personal_key(client, people["mia"])).id
    sign_in(client, people["mia"])
    refused = (403, {"error": "forbidden", "message": KEYS_FORBIDDEN})
    assert _answer(client.get("/api/v1/api-keys"))[:2] == refused
    assert _answer(client.post("/api/v1/api-keys", headers=API, json={"name": "X", "scopes": ["*"]}))[:2] == refused
    for body in ({}, {"disabled": True}):
        assert _answer(client.patch(f"/api/v1/api-keys/{mias}", headers=API, json=body))[:2] == refused
        assert _answer(client.patch("/api/v1/api-keys/999999", headers=API, json=body))[:2] == refused
    assert _answer(client.delete(f"/api/v1/api-keys/{mias}", headers=API))[:2] == refused
    assert [(item["id"], item["disabled"]) for item in client.get("/api/v1/me/api-keys").json()["items"]] == \
        [(mias, False)]


def test_the_api_of_the_keys_needs_a_session(world):
    client, _people, _ids = world
    for method, path in (("GET", "/api/v1/me/api-keys"), ("POST", "/api/v1/me/api-keys"),
                         ("DELETE", "/api/v1/me/api-keys/1"), ("GET", "/api/v1/api-keys"),
                         ("POST", "/api/v1/api-keys"), ("PATCH", "/api/v1/api-keys/1"),
                         ("DELETE", "/api/v1/api-keys/1")):
        response = client.request(method, path, headers=API, json={})
        assert _answer(response) == UNAUTHENTICATED, (method, path)
