# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log of API requests (flowyard.api_log, web.api_log_middleware) and the description of the
API (GET /api/v1/openapi.json); design of users and API keys, R9 and R10.

- Every request with a key that exists is written to api_requests after its answer has gone out,
  also a refused one (a missing scope, a write, a disabled key, a key whose owner may not have keys,
  a body over the limit). Nothing is written without a key or for a key that does not exist.
- The path is kept without the query string, never with a key in it, cut to 300 characters.
- The rows older than api.log_retention_days are deleted by the write, at most once an hour.
- A write that fails is only logged: the answer stays as it was.
- The description of the API is for a signed-in session and for any valid key, never for nobody."""
# Adapted from Jellyscope (jellyscope/web/__init__.py: ApiUsageLog, same author): written after the
# answer in a pure ASGI step, refused requests too, and a failed write that breaks nothing.
import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

import flowyard
from flowyard import api_keys, api_log, instance_settings, users_admin, workflows
from flowyard.models import ApiKey, ApiRequest, User, utcnow
from flowyard.roles import Forbidden
from tests._world import API, build, sign_in
from tests.conftest import write_lock

ADDRESS = "203.0.113.7"
UNAUTHENTICATED = (401, {"error": "unauthenticated"}, "Bearer")
LOG_FORBIDDEN = "Only the admins of the instance see how the API is used."


@pytest.fixture
def world(make_client):
    """tests/_world.build on a client at ADDRESS: Olivia (owner), Adam (admin), Mia and Otto."""
    client = make_client(address=ADDRESS)
    people, ids = build(client.app.state.database)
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


def key_id(client, token) -> int:
    with client.app.state.database.session() as db:
        return db.scalar(select(ApiKey.id).where(ApiKey.token_hash == api_keys.fingerprint(token)))


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def rows(client) -> list[ApiRequest]:
    with client.app.state.database.session() as db:
        return list(db.scalars(select(ApiRequest).order_by(ApiRequest.id)))


def logged(client) -> list[tuple]:
    """(method, path, status, key id, key name, owner id, client address) of every row."""
    return [(row.method, row.path, row.status, row.key_id, row.key_name, row.owner_id, row.client_ip)
            for row in rows(client)]


def add_row(database, at: datetime, *, key: ApiKey | None = None, name: str = "Old") -> int:
    with database.session() as db:
        row = ApiRequest(at=at, key_id=key.id if key else None, key_name=key.name if key else name,
                         owner_id=key.user_id if key else None, method="GET", path="/api/v1/workflows",
                         status=200, client_ip=ADDRESS, duration_ms=3)
        db.add(row)
        db.flush()
        return row.id


def row_ids(database) -> set[int]:
    with database.session() as db:
        return set(db.scalars(select(ApiRequest.id)))


def _answer(response) -> tuple:
    return response.status_code, response.json(), response.headers.get("www-authenticate")


def call_app(app, token: str, send) -> None:
    """GET /api/v1/tags with the key, calling the ASGI app directly with `send`."""
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": "/api/v1/tags", "raw_path": b"/api/v1/tags", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), (b"authorization", f"Bearer {token}".encode())],
             "client": (ADDRESS, 50000), "server": ("testserver", 80)}
    asyncio.run(app(scope, receive, send))


# --- what is written --------------------------------------------------------------------------------

def test_a_request_with_a_service_key_is_logged(world, monkeypatch):
    client, _people, _ids = world
    token = service_key(client, ["workflows:read"])
    listing = workflows.list_visible

    def slow_listing(*args, **kwargs):
        time.sleep(0.15)
        return listing(*args, **kwargs)

    monkeypatch.setattr(workflows, "list_visible", slow_listing)
    before = utcnow()
    response = client.get("/api/v1/workflows", headers=bearer(token))
    after = utcnow()
    assert response.status_code == 200, response.text
    assert logged(client) == [("GET", "/api/v1/workflows", 200, key_id(client, token), "Grafana", None, ADDRESS)]
    [row] = rows(client)
    assert before <= row.at <= after
    assert 150 <= row.duration_ms < 10_000


def test_a_request_with_a_personal_key_is_logged_with_its_owner(world):
    client, people, _ids = world
    token = personal_key(client, people["owner"], name="Laptop")
    assert client.get("/api/v1/projects", headers=bearer(token)).status_code == 200
    assert logged(client) == [("GET", "/api/v1/projects", 200, key_id(client, token), "Laptop", people["owner"].id,
                               ADDRESS)]


def test_the_address_is_the_one_a_trusted_proxy_names(make_client):
    """The log sits inside SecurityMiddleware: it sees the client a trusted proxy forwards for."""
    client = make_client(address="10.0.0.2", trusted_proxies=("10.0.0.0/8",))
    build(client.app.state.database)
    token = service_key(client)
    response = client.get("/api/v1/tags", headers={**bearer(token), "X-Forwarded-For": "198.51.100.4"})
    assert response.status_code == 200
    assert [row.client_ip for row in rows(client)] == ["198.51.100.4"]


def test_a_request_refused_for_its_scope_is_logged(world):
    client, _people, _ids = world
    token = service_key(client, ["users:read"])
    response = client.get("/api/v1/workflows", headers=bearer(token))
    assert response.json() == {"error": "forbidden", "missing_scope": "workflows:read"}
    assert logged(client) == [("GET", "/api/v1/workflows", 403, key_id(client, token), "Grafana", None, ADDRESS)]


def test_a_write_with_a_key_is_logged(world):
    """Refused by SessionMiddleware before the route (R11), and still written down; a method too
    long for the column is cut to 10 characters."""
    client, people, _ids = world
    token = personal_key(client, people["owner"])
    response = client.post("/api/v1/projects", headers={**bearer(token), **API}, json={"name": "Sales"})
    assert (response.status_code, response.json()) == (403, {"error": "session_required"})
    client.request("VERYLONGMETHOD", "/api/v1/projects", headers=bearer(token))
    client.get("/api/v1/me", headers=bearer(token))
    owner = people["owner"].id
    assert logged(client) == [("POST", "/api/v1/projects", 403, key_id(client, token), "Laptop", owner, ADDRESS),
                              ("VERYLONGME", "/api/v1/projects", 403, key_id(client, token), "Laptop", owner, ADDRESS),
                              ("GET", "/api/v1/me", 403, key_id(client, token), "Laptop", owner, ADDRESS)]


def test_a_disabled_key_is_logged(world):
    client, people, _ids = world
    token = service_key(client)
    with client.app.state.database.session() as db:
        api_keys.disable(db, db.get(User, people["owner"].id), key_id(client, token))
    assert _answer(client.get("/api/v1/workflows", headers=bearer(token))) == UNAUTHENTICATED
    assert logged(client) == [("GET", "/api/v1/workflows", 401, key_id(client, token), "Grafana", None, ADDRESS)]


def test_the_key_of_a_disabled_account_is_logged(world):
    client, people, _ids = world
    token = personal_key(client, people["admin"], name="Adam's laptop")
    with client.app.state.database.session() as db:
        users_admin.disable(db, db.get(User, people["owner"].id), people["admin"].id)
    assert _answer(client.get("/api/v1/workflows", headers=bearer(token))) == UNAUTHENTICATED
    assert logged(client) == [("GET", "/api/v1/workflows", 401, key_id(client, token), "Adam's laptop",
                               people["admin"].id, ADDRESS)]


def test_a_key_whose_owner_may_not_have_keys_is_logged(world):
    client, people, _ids = world
    token = personal_key(client, people["admin"])
    with client.app.state.database.session() as db:
        users_admin.set_api_keys_override(db, db.get(User, people["owner"].id), people["admin"].id, "deny")
        users_admin.set_role(db, db.get(User, people["owner"].id), people["admin"].id, "member")
    response = client.get("/api/v1/workflows", headers=bearer(token))
    assert (response.status_code, response.json()) == (403, {"error": "key_not_allowed"})
    assert logged(client) == [("GET", "/api/v1/workflows", 403, key_id(client, token), "Laptop", people["admin"].id,
                               ADDRESS)]


def test_a_request_refused_before_the_key_is_looked_up_is_logged(world):
    """A body over the limit is refused (413) before SessionMiddleware looks the key up; the log
    looks it up itself."""
    client, _people, _ids = world
    token = service_key(client)
    response = client.post("/api/v1/projects", headers={**bearer(token), **API}, content=b"x" * (3 * 1024 * 1024))
    assert response.status_code == 413
    assert logged(client) == [("POST", "/api/v1/projects", 413, key_id(client, token), "Grafana", None, ADDRESS)]


def test_an_error_of_the_route_is_logged_as_500(world, monkeypatch):
    client, _people, _ids = world
    token = service_key(client)

    def broken(*_args, **_kwargs):
        raise RuntimeError("broken on purpose")

    monkeypatch.setattr(workflows, "list_visible", broken)
    response = client.get("/api/v1/workflows", headers=bearer(token))
    assert (response.status_code, response.json()) == (500, {"error": "server_error"})
    assert [(row.path, row.status) for row in rows(client)] == [("/api/v1/workflows", 500)]


def test_an_error_after_the_answer_began_is_logged_and_passed_on(world):
    """The client goes away while the body is sent: the error goes on to the server, and the row
    keeps the status the client was told."""
    client, _people, _ids = world
    token = service_key(client)

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("the client went away")

    with pytest.raises(OSError, match="went away"):
        call_app(client.app, token, send)
    assert [(row.path, row.status) for row in rows(client)] == [("/api/v1/tags", 200)]


# --- what is not written ----------------------------------------------------------------------------

@pytest.mark.parametrize("header", [None, "Basic b2xpdmlhOnB3", "Bearer", "Bearer fy_unknown",
                                    "Bearer fy_" + "A" * 43])
def test_nothing_is_logged_without_a_key_that_exists(world, header):
    client, people, _ids = world
    service_key(client)
    sign_in(client, people["owner"])  # the cookie is no key
    response = client.get("/api/v1/workflows", headers={} if header is None else {"Authorization": header})
    assert response.status_code in (200, 401)
    assert rows(client) == []


def test_nothing_is_logged_for_two_authorization_headers(world):
    """Two headers are no key (SessionMiddleware), even when each holds one that exists."""
    client, _people, _ids = world
    token = service_key(client)
    response = client.get("/api/v1/workflows", headers=[("Authorization", f"Bearer {token}"),
                                                        ("Authorization", f"Bearer {token}")])
    assert _answer(response) == UNAUTHENTICATED
    assert rows(client) == []


def test_static_files_are_not_logged(world):
    """Static files are answered without looking a key up, also by the log."""
    client, _people, _ids = world
    token = service_key(client)
    assert client.get("/static/css/app.css", headers=bearer(token)).status_code == 200
    assert rows(client) == []


# --- the path: no query string, no key (Review Focus 5) --------------------------------------------

def test_the_path_is_kept_without_the_query_string(world):
    client, _people, _ids = world
    token = service_key(client)
    response = client.get(f"/api/v1/workflows?q=secret&token={token}&access_token={token}", headers=bearer(token))
    assert response.status_code == 200
    assert [row.path for row in rows(client)] == ["/api/v1/workflows"]


def test_no_key_is_kept_in_the_path(world):
    """A key put into the path by mistake is hidden: the request's own key, its part after the
    prefix, and anything else that looks like a key."""
    client, _people, _ids = world
    token = service_key(client)
    other = "fy_" + "B" * 43
    for path in (f"/api/v1/workflows/{token}", f"/api/v1/workflows/{token[3:]}", f"/api/v1/workflows/{other}/x"):
        client.get(path, headers=bearer(token))
    assert [row.path for row in rows(client)] == ["/api/v1/workflows/[hidden key]",
                                                  "/api/v1/workflows/[hidden key]",
                                                  "/api/v1/workflows/[hidden key]/x"]


def test_no_column_holds_the_key(world):
    client, _people, _ids = world
    token = service_key(client)
    client.get(f"/api/v1/workflows/{token}?token={token}", headers=bearer(token))
    client.post(f"/api/v1/projects/{token}", headers=bearer(token))
    found = rows(client)
    assert len(found) == 2
    for row in found:
        values = [str(getattr(row, column.key)) for column in ApiRequest.__table__.columns]
        assert not [value for value in values if token[3:] in value or api_keys.fingerprint(token) in value]


def test_a_long_path_is_cut_to_300_characters(world):
    client, _people, _ids = world
    token = service_key(client)
    path = "/api/v1/workflows/" + "a" * 400
    client.get(path, headers=bearer(token))
    [row] = rows(client)
    assert row.path == path[:300]
    assert len(row.path) == 300


def test_characters_that_are_not_printable_do_not_lose_the_row(world):
    """PostgreSQL refuses a NUL in text: such a path would be kept with "?" instead, on both databases. Since the
    audit of 5. 12. a path with a control character is refused before the API (400), so nothing is logged."""
    client, _people, _ids = world
    token = service_key(client)
    assert client.get("/api/v1/tags%00x%0Ay%09z", headers=bearer(token)).status_code == 400
    assert rows(client) == []
    assert api_log.clean_path("/api/v1/tags\x00x\ny\tz", None) == "/api/v1/tags?x?y?z"


@pytest.mark.parametrize(("path", "token", "expected"), [
    ("/api/v1/tags", None, "/api/v1/tags"),
    ("/api/v1/fy_" + "x" * 16, None, "/api/v1/[hidden key]"),
    ("/api/v1/fy_" + "x" * 15, None, "/api/v1/fy_" + "x" * 15),
    ("/api/v1/abc" + "Q" * 40, "fy_abc" + "Q" * 40, "/api/v1/[hidden key]"),
    ("/api/v1/\u00e9\u200b", None, "/api/v1/\u00e9?"),  # a zero-width space is not printable
])
def test_clean_path(path, token, expected):
    assert api_log.clean_path(path, token) == expected


# --- after the answer, and never breaking it ---------------------------------------------------------

def test_the_row_is_written_after_the_answer_has_gone_out(world, monkeypatch):
    client, _people, _ids = world
    token = service_key(client)
    events = []
    record = api_log.record

    def recording(*args, **kwargs):
        events.append("write")
        return record(*args, **kwargs)

    monkeypatch.setattr(api_log, "record", recording)

    async def send(message):
        events.append((message["type"], message.get("more_body", False)))

    call_app(client.app, token, send)
    assert events[0] == ("http.response.start", False)
    assert events[-2:] == [("http.response.body", False), "write"]
    assert len(rows(client)) == 1


def test_a_failed_write_does_not_break_the_answer(world, monkeypatch, caplog):
    client, _people, _ids = world
    token = service_key(client)
    expected = client.get("/api/v1/tags", headers=bearer(token)).json()

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(api_log, "record", broken)
    with caplog.at_level(logging.DEBUG, logger="flowyard"):
        response = client.get("/api/v1/tags", headers=bearer(token))
        second = client.get("/api/v1/tags", headers=bearer(token))
    assert (response.status_code, response.json()) == (200, expected)
    assert second.status_code == 200
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING
                and "API request" in record.getMessage()]
    assert len(warnings) == 1  # the next failures only at DEBUG for a while
    assert len(rows(client)) == 1  # only the first request's


def test_a_locked_database_does_not_hold_the_answer(world):
    client, _people, _ids = world
    token = service_key(client)
    database = client.app.state.database
    with write_lock(database, "api_keys", key_id(client, token)):
        started = time.monotonic()
        response = client.get("/api/v1/tags", headers=bearer(token))
        elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 2
    assert client.get("/api/v1/tags", headers=bearer(token)).status_code == 200
    assert rows(client)[-1].path == "/api/v1/tags"


# --- retention ----------------------------------------------------------------------------------------

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


def test_prune_deletes_the_rows_older_than_the_retention(database):
    add_row(database, NOW - timedelta(days=30, minutes=1))
    edge = add_row(database, NOW - timedelta(days=29, hours=23))
    recent = add_row(database, NOW - timedelta(hours=1))
    with database.session() as db:
        assert api_log.prune(db, NOW) == 1
    assert row_ids(database) == {edge, recent}
    with database.session() as db:
        instance_settings.set(db, instance_settings.API_LOG_RETENTION_DAYS_KEY, "7")
    with database.session() as db:
        assert api_log.prune(db, NOW) == 1
    assert row_ids(database) == {recent}
    with database.session() as db:
        assert api_log.prune(db, NOW) == 0


def test_a_retention_of_zero_days_keeps_nothing_older_than_now(database):
    add_row(database, NOW - timedelta(seconds=1))
    later = add_row(database, NOW + timedelta(seconds=1))
    with database.session() as db:
        instance_settings.set(db, instance_settings.API_LOG_RETENTION_DAYS_KEY, "0")
    with database.session() as db:
        assert api_log.prune(db, NOW) == 1
    assert row_ids(database) == {later}


def _actor(database, user) -> User:
    with database.session() as db:
        return db.get(User, user.id)


def test_the_log_is_for_the_owners_and_admins(world):
    client, people, _ids = world
    database = client.app.state.database
    for key in ("owner", "admin"):
        with database.session() as db:
            assert api_log.page(db, db.get(User, people[key].id)).items == []
    for key in ("mia", "otto"):
        with database.session() as db, pytest.raises(Forbidden) as refused:
            api_log.page(db, db.get(User, people[key].id))
        assert refused.value.message == LOG_FORBIDDEN
    with database.session() as db:
        users_admin.disable(db, db.get(User, people["owner"].id), people["admin"].id)
    with database.session() as db, pytest.raises(Forbidden):
        api_log.page(db, db.get(User, people["admin"].id))


def test_the_log_shows_the_newest_first_and_filters_by_key(world):
    client, people, _ids = world
    database = client.app.state.database
    grafana, laptop = service_key(client), personal_key(client, people["admin"])
    with database.session() as db:
        service = db.get(ApiKey, key_id(client, grafana))
        personal = db.get(ApiKey, key_id(client, laptop))
    first = add_row(database, NOW - timedelta(minutes=3), key=service)
    second = add_row(database, NOW - timedelta(minutes=2), key=personal)
    third = add_row(database, NOW - timedelta(minutes=1), key=service)
    with database.session() as db:
        found = api_log.page(db, db.get(User, people["owner"].id))
    assert [row.id for row in found.items] == [third, second, first]
    assert (found.total, found.page, found.pages) == (3, 1, 1)
    shown = found.items[1]
    assert (shown.at, shown.key_id, shown.key_name, shown.owner_id, shown.owner_name, shown.method, shown.path,
            shown.status, shown.client_ip, shown.duration_ms) == \
        (NOW - timedelta(minutes=2), personal.id, "Laptop", people["admin"].id, "Adam", "GET", "/api/v1/workflows",
         200, ADDRESS, 3)
    assert found.items[0].owner_name is None
    with database.session() as db:
        by_key = api_log.page(db, db.get(User, people["owner"].id), key_id=service.id)
    assert [row.id for row in by_key.items] == [third, first]


def test_the_log_is_paged_by_25(world):
    client, people, _ids = world
    database = client.app.state.database
    for minute in range(26):
        add_row(database, NOW - timedelta(minutes=minute))
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        first, second = api_log.page(db, owner), api_log.page(db, owner, page=2)
        before, after = api_log.page(db, owner, page=0), api_log.page(db, owner, page=9)
    assert (len(first.items), first.total, first.page, first.pages) == (25, 26, 1, 2)
    assert (len(second.items), second.page) == (1, 2)
    assert second.items[0].at == NOW - timedelta(minutes=25)
    assert (before.page, after.page) == (1, 2)


def test_a_revoked_key_leaves_its_rows_with_its_name(world):
    client, people, _ids = world
    database = client.app.state.database
    token = service_key(client, name="Old dashboard")
    client.get("/api/v1/tags", headers=bearer(token))
    revoked = key_id(client, token)
    with database.session() as db:
        api_keys.revoke(db, db.get(User, people["owner"].id), revoked)
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        found = api_log.page(db, owner)
        by_revoked, by_huge = api_log.page(db, owner, key_id=revoked), api_log.page(db, owner, key_id=2 ** 63)
    assert [(row.key_id, row.key_name) for row in found.items] == [(None, "Old dashboard")]
    assert (by_revoked.items, by_huge.items, by_huge.total) == ([], [], 0)


def _gone_before_the_write(monkeypatch, database, take_away) -> None:
    """The key (or its owner) goes between the lookup and the write: `take_away(db, key)` runs once,
    committed, right before the row is first added."""
    record, done = api_log.record, []

    def meanwhile(db, key, **kwargs):
        if not done:
            done.append(key.id)
            with database.session() as other:
                take_away(other, key)
        return record(db, key, **kwargs)

    monkeypatch.setattr(api_log, "record", meanwhile)


def test_a_key_revoked_before_the_write_keeps_its_row(world, monkeypatch):
    """R9: every request with a key that existed is written; the row keeps the name it had."""
    client, people, _ids = world
    token = service_key(client, name="Short-lived")
    owner = people["owner"]
    _gone_before_the_write(monkeypatch, client.app.state.database,
                           lambda db, key: api_keys.revoke(db, db.get(User, owner.id), key.id))
    assert client.get("/api/v1/tags", headers=bearer(token)).status_code == 200
    assert logged(client) == [("GET", "/api/v1/tags", 200, None, "Short-lived", None, ADDRESS)]


def test_a_key_whose_owner_is_deleted_before_the_write_keeps_its_row(world, monkeypatch):
    client, people, _ids = world
    token = personal_key(client, people["admin"], name="Adam's script")
    owner = people["owner"]
    _gone_before_the_write(monkeypatch, client.app.state.database,
                           lambda db, key: users_admin.delete(db, db.get(User, owner.id), key.owner_id))
    assert client.get("/api/v1/tags", headers=bearer(token)).status_code == 200
    assert logged(client) == [("GET", "/api/v1/tags", 200, None, "Adam's script", None, ADDRESS)]


# --- the description of the API (R10) -----------------------------------------------------------------

def _refs(value) -> set[str]:
    """The names of the schemas `value` refers to, at any depth."""
    if isinstance(value, dict):
        found = {value["$ref"].rsplit("/", 1)[-1]} if isinstance(value.get("$ref"), str) else set()
        return found.union(*(_refs(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_refs(item) for item in value))
    return set()


def test_the_description_of_the_api_needs_a_sign_in(world):
    client, people, _ids = world
    disabled = service_key(client, name="Off")
    with client.app.state.database.session() as db:
        api_keys.disable(db, db.get(User, people["owner"].id), key_id(client, disabled))
    for headers in ({}, {"Authorization": "Bearer fy_unknown"}, bearer(disabled)):
        assert _answer(client.get("/api/v1/openapi.json", headers=headers)) == UNAUTHENTICATED


def test_a_session_reads_the_description_of_the_api(world):
    client, people, _ids = world
    sign_in(client, people["otto"])
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    description = response.json()
    assert (description["info"]["title"], description["info"]["version"]) == ("Flowyard", flowyard.__version__)
    assert {"/api/v1/workflows", "/api/v1/projects/{project_id}", "/api/v1/openapi.json"} <= set(description["paths"])
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("scopes", [["users:read"], ["executions:read"], ["*"]])
def test_any_valid_key_reads_the_description_of_the_api(world, scopes):
    client, _people, _ids = world
    token = service_key(client, scopes)
    response = client.get("/api/v1/openapi.json", headers=bearer(token))
    assert response.status_code == 200
    assert "/api/v1/workflows" in response.json()["paths"]


def test_a_personal_key_reads_the_description_unless_its_owner_may_not_have_keys(world):
    client, people, _ids = world
    token = personal_key(client, people["admin"])
    assert client.get("/api/v1/openapi.json", headers=bearer(token)).status_code == 200
    with client.app.state.database.session() as db:
        users_admin.set_api_keys_override(db, db.get(User, people["owner"].id), people["admin"].id, "deny")
        users_admin.set_role(db, db.get(User, people["owner"].id), people["admin"].id, "member")
    response = client.get("/api/v1/openapi.json", headers=bearer(token))
    assert (response.status_code, response.json()) == (403, {"error": "key_not_allowed"})


def test_the_description_shows_the_api_and_nothing_else(world):
    """Only the paths under /api/ and the schemas they use: no page, no form of a page."""
    client, people, _ids = world
    sign_in(client, people["owner"])
    description = client.get("/api/v1/openapi.json").json()
    assert [path for path in description["paths"] if not path.startswith("/api/")] == []
    schemas = description["components"]["schemas"]
    assert "NewProject" in schemas
    assert "Body_login_submit_login_post" not in schemas
    used = _refs(description["paths"])
    pending = list(used)
    while pending:
        more = _refs(schemas[pending.pop()]) - used
        used |= more
        pending.extend(more)
    assert set(schemas) == used
    assert json.loads(json.dumps(description)) == description
