# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side sessions: created at sign-in, looked up on every request, ended at sign-out
and whenever an account change must end them (disable, delete, role or password change).

The cookie holds a random token; the table stores only its SHA-256, so neither a database
dump nor a log contains a usable session.

A session of an account from LDAP or OpenID Connect lasts at most external_max_age
(FLOWYARD_EXTERNAL_SESSION_HOURS, design of sign-in through LDAP and OpenID Connect, S6): without a
periodic sync of the directory, a person removed from it would otherwise keep their rights for as
long as a local session lasts.

Looking a session up only reads. Its last use (last_seen_at) is written apart with touch(), in
a transaction of its own that may fail: a busy database must not sign anybody out."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .config import DEFAULT_EXTERNAL_SESSION_HOURS
from .models import User, UserSession, utcnow

# last_seen_at is written at most this often, so reading a page does not always write.
TOUCH_INTERVAL = timedelta(seconds=60)
# The longest session of an account from a directory or an identity provider, unless configured.
DEFAULT_EXTERNAL_MAX_AGE = timedelta(hours=DEFAULT_EXTERNAL_SESSION_HOURS)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def lifetime(user: User, *, max_age: timedelta, external_max_age: timedelta = DEFAULT_EXTERNAL_MAX_AGE) -> timedelta:
    """How long a new session of the account lasts: max_age, for an account from a directory or an
    identity provider at most external_max_age."""
    return max_age if user.auth_source == "local" else min(max_age, external_max_age)


def create_session(db: Session, user: User, *, max_age: timedelta, ip: str | None, user_agent: str | None,
                   external_max_age: timedelta = DEFAULT_EXTERNAL_MAX_AGE) -> str:
    """Add a session (the caller's transaction commits it) and return the cookie token. It lasts
    lifetime()."""
    max_age = lifetime(user, max_age=max_age, external_max_age=external_max_age)
    now = utcnow()
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))  # housekeeping
    token = secrets.token_urlsafe(32)
    db.add(UserSession(id=secrets.token_hex(16), token_hash=_hash(token), user_id=user.id,
                       created_at=now, last_seen_at=now, expires_at=now + max_age,
                       ip=(ip or "")[:64] or None, user_agent=(user_agent or "")[:500] or None))
    return token


def resolve(db: Session, token: str | None, *, now: datetime | None = None) -> tuple[User, UserSession] | None:
    """The signed-in user and their session, or None (unknown, expired, user disabled).
    Writes nothing."""
    if not token:
        return None
    now = now or utcnow()
    row = db.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is None or row.expires_at <= now:
        return None
    user = row.user
    if user is None or user.disabled:
        return None
    return user, row


def needs_touch(row: UserSession, now: datetime) -> bool:
    """Whether the session's last use is old enough to be written again."""
    return now - row.last_seen_at >= TOUCH_INTERVAL


def touch(db: Session, session_id: str, now: datetime) -> None:
    """Record the session's last use. The condition repeats needs_touch in the database, so
    requests arriving together write it once and an older time never replaces a newer one."""
    db.execute(update(UserSession)
               .where(UserSession.id == session_id, UserSession.last_seen_at <= now - TOUCH_INTERVAL)
               .values(last_seen_at=now).execution_options(synchronize_session=False))


def revoke(db: Session, session_id: str) -> None:
    db.execute(delete(UserSession).where(UserSession.id == session_id))


def revoke_token(db: Session, token: str) -> None:
    """End the session a cookie token belongs to, without looking it up first (sign-out when the
    lookup failed)."""
    db.execute(delete(UserSession).where(UserSession.token_hash == _hash(token)))


def count_others(db: Session, user_id: int, session_id: str | None, *, now: datetime | None = None) -> int:
    """The user's sessions still good besides `session_id` (My account: sign out everywhere else)."""
    query = select(func.count()).select_from(UserSession).where(UserSession.user_id == user_id,
                                                                UserSession.expires_at > (now or utcnow()))
    if session_id is not None:
        query = query.where(UserSession.id != session_id)
    return db.scalar(query) or 0


def revoke_user_sessions(db: Session, user_id: int, *, keep_session_id: str | None = None) -> int:
    """End every session of a user (optionally except the current one)."""
    query = delete(UserSession).where(UserSession.user_id == user_id)
    if keep_session_id is not None:
        query = query.where(UserSession.id != keep_session_id)
    return db.execute(query).rowcount or 0
