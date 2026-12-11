# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side sessions."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select

from flowyard import web_sessions
from flowyard.models import User, UserSession, utcnow
from tests.conftest import sign_in_cookie, write_lock

AGE = timedelta(hours=1)


def make_user(session, email="ann@example.com", **fields):
    user = User(email=email, name="Ann", **fields)
    session.add(user)
    session.flush()
    return user


def test_token_stored_only_as_hash(database):
    with database.session() as session:
        token = web_sessions.create_session(session, make_user(session), max_age=AGE, ip="10.0.0.1",
                                            user_agent="Test/1")
    with database.session() as session:
        row = session.scalar(select(UserSession))
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in (row.id, row.token_hash)
    assert (row.ip, row.user_agent, row.mfa_passed) == ("10.0.0.1", "Test/1", False)


def test_resolve_returns_user_and_session(database):
    with database.session() as session:
        token = web_sessions.create_session(session, make_user(session), max_age=AGE, ip=None, user_agent=None)
    with database.session() as session:
        user, row = web_sessions.resolve(session, token)
    assert user.email == "ann@example.com" and row.user_id == user.id


def test_resolve_unknown_expired_and_disabled_return_none(database):
    with database.session() as session:
        user = make_user(session)
        token = web_sessions.create_session(session, user, max_age=AGE, ip=None, user_agent=None)
    with database.session() as session:
        assert web_sessions.resolve(session, None) is None
        assert web_sessions.resolve(session, "not-a-token") is None
        assert web_sessions.resolve(session, token, now=utcnow() + AGE + timedelta(seconds=1)) is None
        session.get(User, user.id).disabled = True
    with database.session() as session:
        assert web_sessions.resolve(session, token) is None


def test_resolve_does_not_write(database):
    with database.session() as session:
        token = web_sessions.create_session(session, make_user(session), max_age=AGE, ip=None, user_agent=None)
    old = utcnow() - timedelta(minutes=5)
    with database.session() as session:
        session.scalar(select(UserSession)).last_seen_at = old
    with database.session() as session:
        assert web_sessions.resolve(session, token) is not None
    with database.session() as session:
        assert session.scalar(select(UserSession.last_seen_at)) == old


def test_last_seen_moves_at_most_once_a_minute(database):
    with database.session() as session:
        web_sessions.create_session(session, make_user(session), max_age=AGE, ip=None, user_agent=None)
    with database.session() as session:
        row = session.scalar(select(UserSession))
    first = row.last_seen_at
    assert not web_sessions.needs_touch(row, first + timedelta(seconds=59))
    assert web_sessions.needs_touch(row, first + timedelta(seconds=60))
    with database.session() as session:  # too soon: the condition of the UPDATE keeps the old value
        web_sessions.touch(session, row.id, first + timedelta(seconds=30))
    with database.session() as session:
        assert session.scalar(select(UserSession.last_seen_at)) == first
        web_sessions.touch(session, row.id, first + timedelta(seconds=61))
    with database.session() as session:
        assert session.scalar(select(UserSession.last_seen_at)) == first + timedelta(seconds=61)
        web_sessions.touch(session, row.id, first + timedelta(seconds=10))  # never moves back
    with database.session() as session:
        assert session.scalar(select(UserSession.last_seen_at)) == first + timedelta(seconds=61)


def _last_seen(database, session_id):
    with database.session() as session:
        return session.get(UserSession, session_id).last_seen_at


def test_page_is_served_signed_in_while_the_database_is_locked(client, owner):
    """Recording the last use waits for a lock only briefly and is skipped when it cannot:
    a locked database must not sign anybody out."""
    user, _ = owner
    sign_in_cookie(client, user.id)
    database = client.app.state.database
    old = utcnow() - timedelta(minutes=5)  # due for a new last_seen_at
    with database.session() as session:
        row = session.scalar(select(UserSession).where(UserSession.user_id == user.id))
        row.last_seen_at, session_id = old, row.id
    # The request runs in a worker: if it got stuck on the lock, the test fails after 10 s, lets
    # the lock go and then waits for the request (leaving the executor), instead of hanging.
    with ThreadPoolExecutor(1) as worker, write_lock(database, "user_sessions", session_id):
        started = time.monotonic()
        response = worker.submit(client.get, "/account").result(timeout=10)
        elapsed = time.monotonic() - started
    assert response.status_code == 200, response.headers.get("location")  # signed in, not sent to /login
    assert elapsed < 5  # stuck on the lock it is 10 s; a slow runner of GitHub took 2.1 s to serve it (1.2.0)
    assert _last_seen(database, session_id) == old  # the write gave up
    assert client.get("/account").status_code == 200  # the lock is gone: now it is written
    assert _last_seen(database, session_id) > old + timedelta(minutes=4)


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
        tokens = [web_sessions.create_session(session, user, max_age=AGE, ip=None, user_agent=None) for _ in range(3)]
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
        web_sessions.create_session(session, session.get(User, user.id), max_age=AGE, ip=None, user_agent=None)
    with database.session() as session:
        assert session.get(UserSession, "0" * 32) is None


WEEK = timedelta(hours=168)


def _lifetimes(database, user_id) -> list[timedelta]:
    with database.session() as session:
        return [row.expires_at - row.created_at for row in session.scalars(
            select(UserSession).where(UserSession.user_id == user_id).order_by(UserSession.expires_at))]


def test_a_session_from_a_directory_lasts_at_most_the_external_hours(database):
    """S6: an account from LDAP or OpenID Connect keeps a session at most
    FLOWYARD_EXTERNAL_SESSION_HOURS (12 unless given), so a person removed from the directory loses
    it soon; a local account keeps the whole max_age, a shorter max_age wins for both."""
    with database.session() as session:
        local = make_user(session)
        lena = make_user(session, "lena@example.com", auth_source="ldap", external_id="uid=lena,dc=example,dc=com")
        nora = make_user(session, "nora@example.com", auth_source="oidc", external_id="https://idp.example.com|1")
        for user in (local, lena, nora):
            web_sessions.create_session(session, user, max_age=WEEK, ip=None, user_agent=None)
        web_sessions.create_session(session, lena, max_age=WEEK, external_max_age=timedelta(hours=2), ip=None,
                                    user_agent=None)
        web_sessions.create_session(session, lena, max_age=AGE, ip=None, user_agent=None)
    assert web_sessions.DEFAULT_EXTERNAL_MAX_AGE == timedelta(hours=12)
    assert _lifetimes(database, local.id) == [WEEK]
    assert _lifetimes(database, lena.id) == [AGE, timedelta(hours=2), timedelta(hours=12)]
    assert _lifetimes(database, nora.id) == [timedelta(hours=12)]
    assert web_sessions.lifetime(lena, max_age=WEEK, external_max_age=timedelta(hours=3)) == timedelta(hours=3)
    assert web_sessions.lifetime(local, max_age=WEEK, external_max_age=timedelta(hours=3)) == WEEK


def test_the_sign_in_gives_a_directory_account_the_configured_hours(make_client):
    """The sign-in pages start sessions with the configured FLOWYARD_EXTERNAL_SESSION_HOURS, and the
    cookie lasts as long as the session."""
    from starlette.requests import Request

    from flowyard.web import login

    app = make_client(external_session_hours=4).app
    with app.state.database.session() as session:
        lena = make_user(session, "lena@example.com", auth_source="ldap", external_id="uid=lena,dc=example,dc=com")
        request = Request({"type": "http", "app": app, "method": "POST", "path": "/login", "headers": [],
                           "query_string": b"", "scheme": "http", "server": ("testserver", 80),
                           "client": ("10.0.0.1", 50000), "state": {"session_id": None}})
        response = login.start_session(request, session, lena, "/")
    assert "Max-Age=14400" in response.headers["set-cookie"]
    assert _lifetimes(app.state.database, lena.id) == [timedelta(hours=4)]
