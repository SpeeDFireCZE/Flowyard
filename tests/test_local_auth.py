# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in with a local account (flowyard.accounts.authenticate)."""
import pytest
from sqlalchemy import select

from flowyard import accounts
from flowyard.login_throttle import LoginThrottle
from flowyard.models import AuditEvent, User

PASSWORD = "correct-horse-battery"


def add_user(database, email="ann@example.com", **fields):
    with database.session() as session:
        user = User(email=email, name="Ann", password_hash=accounts.hash_password(PASSWORD), **fields)
        session.add(user)
    return user


def login(database, email, password, throttle=None, ip="10.0.0.1"):
    with database.session() as session:
        user = accounts.authenticate(session, throttle or LoginThrottle(), email=email, password=password, ip=ip)
        return user.email if user else None


def events(database):
    with database.session() as session:
        return [(e.action, e.actor_email, e.details) for e in session.scalars(select(AuditEvent).order_by(AuditEvent.id))]


def test_mixed_case_email_signs_in(database):
    add_user(database)
    assert login(database, "  ANN@Example.com ", PASSWORD) == "ann@example.com"
    with database.session() as session:
        assert session.scalar(select(User.last_login_at)) is not None
    assert events(database)[-1][0] == "user.login"


def test_failed_login_audited_without_password(database):
    add_user(database)
    assert login(database, "ann@example.com", "wrong-password-123") is None
    assert login(database, "nobody@example.com", "wrong-password-123") is None
    recorded = events(database)
    assert [e[0] for e in recorded] == ["user.login_failed", "user.login_failed"]
    assert [e[1] for e in recorded] == ["ann@example.com", "nobody@example.com"]
    assert "wrong-password-123" not in repr(recorded)


def test_throttled_login_refused_even_with_right_password(database):
    add_user(database)
    throttle = LoginThrottle()
    for _ in range(5):  # each wrong password counts once: five tries before the limit
        assert login(database, "ann@example.com", "wrong-password", throttle) is None
    with database.session() as session, pytest.raises(accounts.SignInThrottled):
        accounts.authenticate(session, throttle, email="ann@example.com", password=PASSWORD, ip="10.0.0.1")
    assert [event[0] for event in events(database)] == ["user.login_failed"] * 5  # the page records the refusal, once


def test_attempt_is_counted_before_the_password_is_checked(database, monkeypatch):
    """Otherwise parallel guesses all pass the check before the first one is counted."""
    add_user(database)
    throttle, counted, check = LoginThrottle(), [], accounts.verify_password

    def verify(password, stored):
        counted.append(throttle.by_ip.has_hits("10.0.0.1"))
        return check(password, stored)

    monkeypatch.setattr(accounts, "verify_password", verify)
    assert login(database, "ann@example.com", PASSWORD, throttle) == "ann@example.com"
    assert counted == [True]
    assert not throttle.by_ip.has_hits("10.0.0.1")  # the right password took its attempt back


def test_disabled_and_non_local_accounts_refused(database):
    add_user(database, disabled=True)
    add_user(database, email="ldap@example.com", auth_source="ldap")
    assert login(database, "ann@example.com", PASSWORD) is None
    assert login(database, "ldap@example.com", PASSWORD) is None


def test_rehash_on_login(database, monkeypatch):
    add_user(database)
    with database.session() as session:
        old_hash = session.scalar(select(User.password_hash))
    monkeypatch.setattr(accounts, "needs_rehash", lambda stored: True)
    assert login(database, "ann@example.com", PASSWORD) == "ann@example.com"
    with database.session() as session:
        new_hash = session.scalar(select(User.password_hash))
    assert new_hash != old_hash and accounts.verify_password(PASSWORD, new_hash)
