# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side sessions."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard import web_sessions
from flowyard.models import User, UserSession, utcnow
from tests._speed import slower
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login, sign_in_cookie, write_lock

AGE = timedelta(hours=1)


def make_user(session, email="ann@example.com", **fields):
    user = User(email=email, name="Ann", **fields)
    session.add(user)
    session.flush()
    return user


def test_token_stored_only_as_hash(database):
    with database.session() as session:
        token = web_sessions.create_session(session, make_user(session), max_age=AGE)
    with database.session() as session:
        row = session.scalar(select(UserSession))
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in (row.id, row.token_hash)


def test_resolve_returns_user_and_session(database):
    with database.session() as session:
        token = web_sessions.create_session(session, make_user(session), max_age=AGE)
    with database.session() as session:
        user, row = web_sessions.resolve(session, token)
    assert user.email == "ann@example.com" and row.user_id == user.id


def test_resolve_unknown_expired_and_disabled_return_none(database, monkeypatch):
    with database.session() as session:
        user = make_user(session)
        token = web_sessions.create_session(session, user, max_age=AGE)
    with database.session() as session:
        assert web_sessions.resolve(session, None) is None
        assert web_sessions.resolve(session, "not-a-token") is None
        with monkeypatch.context() as later:
            later.setattr(web_sessions, "utcnow", lambda: utcnow() + AGE + timedelta(seconds=1))
            assert web_sessions.resolve(session, token) is None
        session.get(User, user.id).disabled = True
    with database.session() as session:
        assert web_sessions.resolve(session, token) is None


def test_page_is_served_signed_in_while_the_database_is_locked(client, owner):
    """Looking a session up only reads: a locked database must not sign anybody out, nor keep a page waiting."""
    user, _ = owner
    sign_in_cookie(client, user.id)
    database = client.app.state.database
    with database.session() as session:
        session_id = session.scalar(select(UserSession.id).where(UserSession.user_id == user.id))
    # The request runs in a worker: if it got stuck on the lock, the test fails after 10 s, lets
    # the lock go and then waits for the request (leaving the executor), instead of hanging.
    with ThreadPoolExecutor(1) as worker, write_lock(database, "user_sessions", session_id):
        started = time.monotonic()
        response = worker.submit(client.get, "/account").result(timeout=10)
        elapsed = time.monotonic() - started
    assert response.status_code == 200, response.headers.get("location")  # signed in, not sent to /login
    assert elapsed < 5 * slower()  # stuck on the lock it is 10 s; a slow runner of GitHub took 2.1 s to serve it (1.2.0)


def test_another_cookie_goes_on_as_the_old_one_would_have(database):
    with database.session() as session:
        old = web_sessions.create_session(session, make_user(session), max_age=AGE)
    with database.session() as session:
        _, row = web_sessions.resolve(session, old)
        new, left = web_sessions.renew(session, row.id)
    assert AGE - timedelta(minutes=1) < left <= AGE
    with database.session() as session:
        assert web_sessions.resolve(session, old) is None
        assert web_sessions.resolve(session, new)[1].id == row.id


def test_static_files_skip_the_session_lookup(client, owner, monkeypatch):
    user, _ = owner
    sign_in_cookie(client, user.id)
    calls = []

    def broken(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("the session lookup must not run for static files")

    monkeypatch.setattr(web_sessions, "resolve", broken)
    response = client.get("/static/css/app.css")
    assert response.status_code == 200
    assert calls == []


def test_revoke_and_revoke_all_but_current(database):
    with database.session() as session:
        user = make_user(session)
        tokens = [web_sessions.create_session(session, user, max_age=AGE) for _ in range(3)]
    with database.session() as session:
        _, current = web_sessions.resolve(session, tokens[0])
        assert web_sessions.revoke_user_sessions(session, user.id, keep_session_id=current.id) == 2
    with database.session() as session:
        assert web_sessions.resolve(session, tokens[0]) is not None
        assert web_sessions.resolve(session, tokens[1]) is None
        web_sessions.revoke(session, current.id)
    with database.session() as session:
        assert web_sessions.resolve(session, tokens[0]) is None


def test_expired_sessions_are_cleaned_up_on_create(database):
    with database.session() as session:
        user = make_user(session)
        session.add(UserSession(id="0" * 32, token_hash="a" * 64, user_id=user.id,
                                expires_at=utcnow() - timedelta(days=1)))
    with database.session() as session:
        web_sessions.create_session(session, session.get(User, user.id), max_age=AGE)
    with database.session() as session:
        assert session.get(UserSession, "0" * 32) is None


WEEK = timedelta(hours=168)


def _left(database, user_id) -> timedelta:
    with database.session() as session:
        return session.scalar(select(UserSession.expires_at).where(UserSession.user_id == user_id)) - utcnow()


def test_a_session_from_a_directory_lasts_at_most_the_external_hours():
    """S6: an account from LDAP or OpenID Connect keeps a session at most
    FLOWYARD_EXTERNAL_SESSION_HOURS, so a person removed from the directory loses it soon; a local
    account keeps the whole max_age, a shorter max_age wins for both."""
    for source, external, expected in (("local", 3, WEEK), ("ldap", 3, timedelta(hours=3)), ("oidc", 3, timedelta(hours=3)),
                                       ("ldap", 500, WEEK)):
        assert web_sessions.lifetime(User(auth_source=source), max_age=WEEK,
                                     external_max_age=timedelta(hours=external)) == expected


@pytest.mark.parametrize("hours", [4, 48])
def test_the_sign_in_gives_a_directory_account_the_configured_hours(make_client, hours):
    """The sign-in pages start sessions with the configured FLOWYARD_EXTERNAL_SESSION_HOURS, and the
    cookie lasts as long as the session (more than 12 hours were 12; audit of 24. 12. 2026)."""
    from starlette.requests import Request

    from flowyard.web import login

    app = make_client(external_session_hours=hours).app
    with app.state.database.session() as session:
        lena = make_user(session, "lena@example.com", auth_source="ldap", external_id="uid=lena,dc=example,dc=com")
        request = Request({"type": "http", "app": app, "method": "POST", "path": "/login", "headers": [],
                           "query_string": b"", "scheme": "http", "server": ("testserver", 80),
                           "client": ("10.0.0.1", 50000), "state": {"session_id": None}})
        response = login.start_session(request, session, lena, "/")
    assert f"Max-Age={hours * 3600}" in response.headers["set-cookie"]
    assert timedelta(hours=hours, minutes=-1) < _left(app.state.database, lena.id) <= timedelta(hours=hours)


# --- when, from where, in what (plan 86) ------------------------------------------------------------------------------

def _row(client):
    with client.app.state.database.session() as db:
        return db.scalar(select(UserSession))


def test_a_sign_in_keeps_when_from_where_and_in_what(client, owner):
    client.headers["user-agent"] = "Agent/1.0 " + "x" * 400
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    row = _row(client)
    assert abs(row.created_at - utcnow()) < timedelta(minutes=1) and row.seen_at == row.created_at
    assert row.ip == "testclient" and row.agent == ("Agent/1.0 " + "x" * 400)[:300]


def test_when_it_was_seen_is_written_now_and_then(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)

    def used_by(agent, seen_at):
        """The session, last seen then, after a request of another browser."""
        with client.app.state.database.session() as db:
            db.scalar(select(UserSession)).seen_at = seen_at
        assert client.get("/account", headers={"user-agent": agent}).status_code == 200
        return _row(client)

    assert used_by("too soon", utcnow() - web_sessions.SEEN_EVERY + timedelta(seconds=20)).agent != "too soon"
    row = used_by("later", utcnow() - web_sessions.SEEN_EVERY - timedelta(seconds=1))
    assert abs(row.seen_at - utcnow()) < timedelta(minutes=1) and row.agent == "later"
    assert used_by("begun before", None).agent == "begun before"  # it says who it is as it is used


def test_requests_at_one_moment_write_it_once(client, owner):
    """The editor asks for several things at once."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    row, now = _row(client), utcnow() + web_sessions.SEEN_EVERY
    with client.app.state.database.session() as db:
        web_sessions.seen(db, row.id, now, ip="192.0.2.1", agent="first")
        web_sessions.seen(db, row.id, now + timedelta(seconds=1), ip="192.0.2.2", agent="second")
        web_sessions.seen(db, row.id, now - timedelta(minutes=9), ip="192.0.2.3", agent="late")
    assert (_row(client).ip, _row(client).agent) == ("192.0.2.1", "first")


def test_a_database_that_cannot_be_written_shows_the_page_all_the_same(client, owner, monkeypatch):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    with client.app.state.database.session() as db:
        db.scalar(select(UserSession)).seen_at = None
    monkeypatch.setattr(web_sessions, "seen", lambda *_given, **_more: (_ for _ in ()).throw(RuntimeError("locked")))
    assert client.get("/account").status_code == 200 and _row(client).seen_at is None


@pytest.mark.parametrize(("agent", "said"), [
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
     "Edge on Windows"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", "Firefox on Linux"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
     "Safari on macOS"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1",
     "Chrome on iPhone"),
    ("Mozilla/5.0 (Linux; Android 14; SM-S921B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/27.0 Chrome/125.0.0.0 Mobile Safari/537.36",
     "Samsung Internet on Android"),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 OPR/117.0.0.0",
     "Opera on ChromeOS"),
    ("Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/133.0 Mobile/15E148 Safari/605.1.15",
     "Firefox on iPad"),
    ("curl/8.11.0", "curl"), ("Mozilla/5.0 (compatible)", "Unknown browser"), ("", "Unknown browser"), (None, "Unknown browser"),
    ("Something on Windows", "Something on Windows"), ("x" * 300, "x" * 40)])
def test_a_browser_by_its_name(agent, said):
    from flowyard.web import agents

    assert agents.name_of(agent) == said
